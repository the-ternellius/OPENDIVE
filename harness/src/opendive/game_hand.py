"""The game hand: Open-P2P (opendive/p2p) plays the game in front from its live frames, 20 times a second.

Each tick (50 ms, the rate the policy was trained at): the newest frame from the capture child's shared memory
(frame_share.Reader), the game window's part of it stretched to 192x192 -> one step of the policy in its own process
(p2p/server.py, over a Unix socket) -> its keys and mouse buttons held or released through Quartz, and its mouse move
posted as a relative move. Nothing here knows any game: the policy decides everything from the pixels.

Safety (each checked every tick, and between ticks while it waits):
- it plays only while the app that was in front at the start stays in front (read on its own thread every 0.1 s);
- the user's own mouse or keyboard (events from other processes) stops it at once, and so does Esc;
- time up, with a hard cap of MAX_SECONDS whatever was asked;
- every key and mouse button it holds is released when it stops, on an error too;
- the pointer stays inside the game's window, below its title bar, so a click cannot land in another app.

The policy follows no text: the model can take an EmbeddingGemma-300M instruction vector, but that encoder is not
shipped, so it plays in no-instruction mode and a step's "goal" is only shown to the user.

realtime.py is the older loop behind the debug_realtime message (scripted acts, no model, none of the guards above);
this is the guarded loop for a policy.
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import os
import shutil
import signal
import socket
import statistics
import subprocess
import threading
import time
import weakref
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from opendive import p2p
from opendive.p2p import frames as p2p_frames
from opendive.p2p import protocol

log = logging.getLogger(__name__)

TICK_S = 1.0 / p2p.HZ
MAX_SECONDS = 300.0  # the hard cap on one run, whatever was asked
STEP_TIMEOUT_S = 2.0  # a step that takes longer means the policy process is stuck: stop (and release)
SERVER_START_S = 300.0  # its first start: uv builds the environment, then loading and compiling (~10-60 s after)
SERVER_IDLE_EXIT_S = 900.0  # a policy process the harness started exits after this long without a game
FIRST_FRAME_S = 2.0
NO_FRAME_S = 1.0  # this long without any frame: the capture is gone
CAPTURE_FPS = 60.0  # of a capture the game hand starts itself; 3 frames per policy step
TITLE_BAR_PT = 28.0  # a window that does not fill the display loses this much at the top: its title bar
EDGE_PT = 8.0  # the pointer stays this far inside the window (off the edges that reveal the Dock and menu bar)
MIN_WINDOW_PT = 120.0
FRONT_EVERY_S = 0.1
WINDOW_EVERY_S = 1.0
MOUSE_SCALE = float(os.environ.get("OPENDIVE_GAME_MOUSE_SCALE", "1.0"))  # policy pixels -> points (game sensitivity)
SELF_APP_NAMES = frozenset({"OPENDIVE"})

# The policy's keys -> macOS virtual key codes (the same as desktop.KEYCODES, plus the two Shift keys)
KEY_CODES = {
    "Space": 49, "1": 18, "2": 19, "3": 20, "4": 21, "a": 0, "d": 2, "e": 14, "f": 3, "q": 12, "w": 13, "s": 1,
    "z": 6, "DownArrow": 125, "UpArrow": 126, "LeftArrow": 123, "RightArrow": 124, "LeftShift": 56, "RightShift": 60,
}  # fmt: skip
MODIFIER_KEYS = frozenset({"LeftShift", "RightShift"})
BUTTON_NAMES = {"0": "left", "1": "right", "2": "middle"}
ESC = 53

Rect = tuple[float, float, float, float]  # x0, y0, x1, y1 in screen points


class GameHandUnavailable(RuntimeError):
    """The game hand cannot play here (no weights, no policy process, no game window, no screen capture)."""


@dataclass(frozen=True)
class Action:
    """One policy step as the harness applies it."""

    keys: frozenset[str] = frozenset()
    buttons: frozenset[str] = frozenset()  # "0" left, "1" right, "2" middle
    dx: int = 0  # relative move, policy pixels
    dy: int = 0
    ms: float = 0.0  # the step's time in the policy process


# ---------------------------------------------------------------- the policy process


class PolicyClient:
    """The harness's end of the policy process's socket (one game at a time)."""

    def __init__(self, path=p2p.SOCKET, timeout_s: float = STEP_TIMEOUT_S) -> None:
        self.path = path
        self.timeout_s = timeout_s
        self.sock: socket.socket | None = None
        self.info: dict = {}

    def connect(self, timeout_s: float = 1.0) -> dict:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout_s)
        try:
            sock.connect(str(self.path))
            self.info = protocol.request(sock, {"op": "hello"})
        except BaseException:
            sock.close()
            raise
        sock.settimeout(self.timeout_s)
        self.sock = sock
        return self.info

    def _ask(self, header: dict, payload: bytes = b"") -> dict:
        if self.sock is None:
            raise GameHandUnavailable("not connected to the policy process")
        return protocol.request(self.sock, header, payload)

    def reset(self, instruction: list[float] | None = None) -> None:
        self._ask({"op": "reset", "instruction": instruction})

    def step(self, frame: np.ndarray) -> Action:
        answer = self._ask({"op": "step"}, np.ascontiguousarray(frame, dtype=np.uint8).tobytes())
        return Action(frozenset(answer.get("keys") or ()), frozenset(answer.get("buttons") or ()),
                      int(answer.get("dx", 0)), int(answer.get("dy", 0)), float(answer.get("ms", 0.0)))  # fmt: skip

    def bench(self, steps: int) -> dict:
        assert self.sock is not None
        self.sock.settimeout(max(self.timeout_s, steps * 1.0))
        try:
            return self._ask({"op": "bench", "steps": steps})
        finally:
            self.sock.settimeout(self.timeout_s)

    def close(self) -> None:
        sock, self.sock = self.sock, None
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.close()


def server_env() -> dict[str, str]:
    """The policy process's environment: this package importable, nothing of the harness's own virtualenv."""
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH")}
    env["PYTHONPATH"] = str(p2p.import_root())
    return env


def server_command(*args: str, module: str = "opendive.p2p.server", extra: tuple[str, ...] = ()) -> list[str]:
    uv = shutil.which("uv")
    if uv is None:
        raise GameHandUnavailable("uv is needed to run the game hand's policy: https://docs.astral.sh/uv/")
    return p2p.uv_command(uv, module, *args, extra=extra)


def start_server(path=p2p.SOCKET, idle_exit_s: float = SERVER_IDLE_EXIT_S) -> subprocess.Popen:
    """The policy process in the background (its output goes to p2p.LOG); it exits after idle_exit_s unused."""
    command = server_command("--socket", str(path), "--weights", str(p2p.WEIGHTS), "--idle-exit", f"{idle_exit_s:g}")
    p2p.LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(p2p.LOG, "ab") as out:
        out.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(command)}\n".encode())
        out.flush()
        return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                env=server_env(), cwd=str(p2p.import_root()), start_new_session=True)  # fmt: skip


def _log_tail(lines: int = 6) -> str:
    with contextlib.suppress(OSError):
        text = p2p.LOG.read_text(errors="replace").strip().splitlines()
        return " | ".join(line.strip() for line in text[-lines:])
    return ""


def connect(path=p2p.SOCKET, start: bool = True, wait_s: float = SERVER_START_S,
            on_wait: Callable[[float], None] | None = None) -> PolicyClient:  # fmt: skip
    """A connection to the policy process; starts one (and waits until it is warm) when none answers."""
    client = PolicyClient(path)
    with contextlib.suppress(OSError, EOFError, protocol.ProtocolError):
        client.connect()
        return client
    if not start:
        raise GameHandUnavailable(f"no game hand policy process answers on {path}")
    if not p2p.WEIGHTS.exists():
        raise GameHandUnavailable(f"the game hand's weights are not at {p2p.WEIGHTS}: run `opendive game-hand-weights`")
    process = start_server(path)
    started = time.monotonic()
    noted = started
    while time.monotonic() - started < wait_s:
        if process.poll() is not None:
            raise GameHandUnavailable(f"the game hand's policy process stopped (exit {process.returncode}): "
                                      f"{_log_tail()} (log: {p2p.LOG})")  # fmt: skip
        with contextlib.suppress(OSError, EOFError, protocol.ProtocolError):
            client.connect()
            log.info("game hand: policy process %s ready after %.1f s", client.info.get("pid"), time.monotonic() - started)
            return client
        if on_wait is not None and time.monotonic() - noted >= 5.0:
            noted = time.monotonic()
            on_wait(noted - started)
        time.sleep(0.25)
    raise GameHandUnavailable(f"the game hand's policy process did not answer within {wait_s:g} s (log: {p2p.LOG})")


# ---------------------------------------------------------------- input: what the game hand posts


class QuartzPoster:
    """Posts the game hand's events through Quartz, from the reflex's event source (which never holds the user's own
    input back after an event, so taking over stays instant)."""

    def __init__(self) -> None:
        import Quartz

        from opendive import desktop

        self.Q, self.desktop = Quartz, desktop
        self.source = desktop._quick_source()  # noqa: SLF001

    def position(self) -> tuple[float, float]:
        return self.desktop.mouse_position()

    def key(self, name: str, down: bool, shift: bool) -> None:
        Q = self.Q
        event = Q.CGEventCreateKeyboardEvent(self.source, KEY_CODES[name], down)
        if name in MODIFIER_KEYS:
            Q.CGEventSetType(event, Q.kCGEventFlagsChanged)  # as a real Shift key sends it
        Q.CGEventSetFlags(event, Q.kCGEventFlagMaskShift if shift else 0)
        self.desktop._post(event)  # noqa: SLF001

    def button(self, name: str, down: bool, x: float, y: float) -> None:
        Q = self.Q
        kinds = {"0": (Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp, Q.kCGMouseButtonLeft),
                 "1": (Q.kCGEventRightMouseDown, Q.kCGEventRightMouseUp, Q.kCGMouseButtonRight),
                 "2": (Q.kCGEventOtherMouseDown, Q.kCGEventOtherMouseUp, Q.kCGMouseButtonCenter)}  # fmt: skip
        down_kind, up_kind, which = kinds[name]
        event = Q.CGEventCreateMouseEvent(self.source, down_kind if down else up_kind, (x, y), which)
        Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventClickState, 1)
        self.desktop._post(event)  # noqa: SLF001

    def move(self, x: float, y: float, dx: int, dy: int, buttons: frozenset[str]) -> None:
        Q = self.Q
        if "0" in buttons:
            kind, which = Q.kCGEventLeftMouseDragged, Q.kCGMouseButtonLeft
        elif "1" in buttons:
            kind, which = Q.kCGEventRightMouseDragged, Q.kCGMouseButtonRight
        elif "2" in buttons:
            kind, which = Q.kCGEventOtherMouseDragged, Q.kCGMouseButtonCenter
        else:
            kind, which = Q.kCGEventMouseMoved, Q.kCGMouseButtonLeft
        event = Q.CGEventCreateMouseEvent(self.source, kind, (x, y), which)
        # games that capture the pointer read the deltas, not the place (which stays inside the window)
        Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventDeltaX, int(dx))
        Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventDeltaY, int(dy))
        self.desktop._post(event)  # noqa: SLF001


class Hands:
    """What the game hand holds: applies each step as changes (keys and buttons pressed or released, a relative move),
    keeps the pointer inside `bounds`, and releases everything on release_all. The poster does the posting."""

    def __init__(self, poster: Any, bounds: Rect, scale: float = MOUSE_SCALE, clock: Callable[[], float] = time.monotonic) -> None:
        self.poster = poster
        self.bounds = bounds
        self.scale = scale
        self.clock = clock
        self.keys: set[str] = set()
        self.buttons: set[str] = set()
        self.pos: tuple[float, float] | None = None
        self.key_down_at = 0.0  # when this process last pressed a key (to tell its presses from the user's)
        _ACTIVE.add(self)  # released at exit too, should the process end while it plays

    def _shift(self) -> bool:
        return bool(self.keys & MODIFIER_KEYS)

    def _key(self, key: str, down: bool) -> None:
        """Press or release one key. A key is tracked before its press goes out and forgotten only after its release
        did, so release_all still releases it when posting fails half-way."""
        after = self.keys | {key} if down else self.keys - {key}
        if down:
            self.keys.add(key)
        self.poster.key(key, down, bool(after & MODIFIER_KEYS))
        if down:
            self.key_down_at = self.clock()
        else:
            self.keys.discard(key)

    def _button(self, button: str, down: bool, x: float, y: float) -> None:
        if down:
            self.buttons.add(button)
        self.poster.button(button, down, x, y)
        if not down:
            self.buttons.discard(button)

    def _clamp(self, x: float, y: float) -> tuple[float, float]:
        x0, y0, x1, y1 = self.bounds
        return min(max(x, x0 + EDGE_PT), x1 - EDGE_PT), min(max(y, y0 + EDGE_PT), y1 - EDGE_PT)

    def _where(self) -> tuple[float, float]:
        if self.pos is None:
            try:
                x, y = self.poster.position()
            except Exception:  # noqa: BLE001
                x0, y0, x1, y1 = self.bounds
                x, y = (x0 + x1) / 2, (y0 + y1) / 2
            self.pos = self._clamp(x, y)
        return self.pos

    def apply(self, action: Action) -> None:
        unknown = [k for k in action.keys if k not in KEY_CODES] + [b for b in action.buttons if b not in BUTTON_NAMES]
        if unknown:
            log.debug("game hand: ignoring %s", unknown)
        keys = {k for k in action.keys if k in KEY_CODES}
        buttons = {b for b in action.buttons if b in BUTTON_NAMES}
        # releases first (letters before Shift), then presses (Shift before letters): a letter goes up and down with
        # the Shift state it was meant with
        for key in sorted(self.keys - keys, key=lambda k: (k in MODIFIER_KEYS, k)):
            self._key(key, False)
        for key in sorted(keys - self.keys, key=lambda k: (k not in MODIFIER_KEYS, k)):
            self._key(key, True)
        x, y = self._where()
        for button in sorted(self.buttons - buttons):
            self._button(button, False, x, y)
        dx, dy = round(action.dx * self.scale), round(action.dy * self.scale)
        if dx or dy:
            x, y = self._clamp(x + dx, y + dy)
            self.pos = (x, y)
            self.poster.move(x, y, dx, dy, frozenset(self.buttons))
        for button in sorted(buttons - self.buttons):
            self._button(button, True, x, y)

    def set_bounds(self, bounds: Rect) -> None:
        self.bounds = bounds
        if self.pos is not None:
            self.pos = self._clamp(*self.pos)

    def release_all(self) -> list[str]:
        """Release every key and button held; each on its own, so one failure never leaves another held."""
        released = []
        for key in sorted(self.keys, key=lambda k: (k in MODIFIER_KEYS, k)):
            self.keys.discard(key)
            try:
                self.poster.key(key, False, self._shift())
                released.append(key)
            except Exception:  # noqa: BLE001
                log.exception("game hand: could not release %s", key)
        x, y = self.pos if self.pos is not None else self._where()
        for button in sorted(self.buttons):
            self.buttons.discard(button)
            try:
                self.poster.button(button, False, x, y)
                released.append(f"{BUTTON_NAMES[button]} button")
            except Exception:  # noqa: BLE001
                log.exception("game hand: could not release the %s button", BUTTON_NAMES[button])
        return released


_ACTIVE: weakref.WeakSet[Hands] = weakref.WeakSet()


@atexit.register
def _release_active() -> None:
    """A process that ends while the game hand plays still lets go of every key and button it pressed."""
    for hands in list(_ACTIVE):
        with contextlib.suppress(Exception):
            hands.release_all()


# ---------------------------------------------------------------- what stops it


class UserKeys:
    """The user's own keyboard while the game hand plays: key presses from other processes, seen by a listen-only
    event tap (as UserMouse sees the mouse). The tap needs Input Monitoring access; without it no tap is tried (that
    would put a permission prompt over the game), and other keys are noticed from the time of the keyboard's last key
    press when it is newer than this process's own. Esc is read from the keyboard's state either way (the game hand
    never presses Esc)."""

    KEYS_SLACK_S = 0.01  # the keyboard's last press this close after the game hand's own is taken for its own

    def __init__(self, own_pid: int | None = None, clock: Callable[[], float] = time.monotonic,
                 esc_down: Callable[[], bool] | None = None, last_key_at: Callable[[], float | None] | None = None,
                 listen_allowed: Callable[[], bool] | None = None) -> None:  # fmt: skip
        self.own_pid = os.getpid() if own_pid is None else own_pid
        self.clock = clock
        self.esc_down = esc_down if esc_down is not None else _esc_down
        self.last_key_at = last_key_at if last_key_at is not None else _last_key_at
        self.listen_allowed = listen_allowed if listen_allowed is not None else _listen_allowed
        self.pressed_at = 0.0
        self.esc_at = 0.0
        self.tap = None
        self.loop = None
        self.ready = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> bool:
        """Start the tap; whether it runs."""
        if not self._safe(self.listen_allowed, False):
            log.info("game hand: no Input Monitoring access, so no keyboard tap: Esc, the keyboard's last press time "
                     "and the mouse stop it")  # fmt: skip
            return False
        self.thread = threading.Thread(target=self._run, name="game-hand-keys", daemon=True)
        self.thread.start()
        self.ready.wait(3.0)
        if self.tap is None:
            log.warning("game hand: macOS refused the keyboard tap; Esc, the keyboard's last press time and the mouse "
                        "stop it")  # fmt: skip
        return self.tap is not None

    def _run(self) -> None:
        import Quartz as Q

        mask = Q.CGEventMaskBit(Q.kCGEventKeyDown) | Q.CGEventMaskBit(Q.kCGEventFlagsChanged)
        tap = Q.CGEventTapCreate(Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap, Q.kCGEventTapOptionListenOnly, mask,
                                 self._seen, None)  # fmt: skip
        if tap is None:
            self.ready.set()
            return
        loop = Q.CFRunLoopGetCurrent()
        Q.CFRunLoopAddSource(loop, Q.CFMachPortCreateRunLoopSource(None, tap, 0), Q.kCFRunLoopCommonModes)
        Q.CGEventTapEnable(tap, True)
        self.tap, self.loop = tap, loop
        self.ready.set()
        Q.CFRunLoopRun()

    def _seen(self, proxy, event_type, event, refcon):
        import Quartz as Q

        if event_type == Q.kCGEventTapDisabledByUserInput:
            return event  # it was switched off on purpose (stop() does that): never on again
        if event_type == Q.kCGEventTapDisabledByTimeout:
            # macOS paused a slow tap: on again, unless it is being stopped. Re-enabling a tap stop() had already
            # dropped passed NULL to macOS and crashed the harness each time a game ended (four times in one evening).
            tap = self.tap
            if tap is not None:
                Q.CGEventTapEnable(tap, True)
            return event
        if event is not None and Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUnixProcessID) != self.own_pid:
            self.saw_key(event_type == Q.kCGEventKeyDown
                         and Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode) == ESC)  # fmt: skip
        return event

    def saw_key(self, esc: bool = False) -> None:
        now = self.clock()
        self.pressed_at = now
        if esc:
            self.esc_at = now

    def reason(self, since: float, own_key_at: float = 0.0) -> str | None:
        """Why to stop: the user pressed Esc or another key at or after `since`; None while they have not."""
        if self.esc_at >= since or self._safe(self.esc_down, False):
            return "you pressed Esc"
        if self.pressed_at >= since:
            return "you pressed a key"
        if self.tap is None:
            at = self._safe(self.last_key_at, None)
            if at is not None and at > since and at > own_key_at + self.KEYS_SLACK_S:
                return "you pressed a key"
        return None

    @staticmethod
    def _safe(fn: Callable, default: Any) -> Any:
        try:
            return fn()
        except Exception:  # noqa: BLE001
            return default

    def stop(self) -> None:
        tap, loop = self.tap, self.loop
        self.tap = self.loop = None
        if tap is not None:
            import Quartz as Q

            with contextlib.suppress(Exception):
                Q.CGEventTapEnable(tap, False)
                Q.CFMachPortInvalidate(tap)
                Q.CFRunLoopStop(loop)


def _listen_allowed() -> bool:
    import Quartz as Q

    return bool(Q.CGPreflightListenEventAccess())  # a check only: it never shows a prompt


def _esc_down() -> bool:
    import Quartz as Q

    return bool(Q.CGEventSourceKeyState(Q.kCGEventSourceStateHIDSystemState, ESC))


def _last_key_at() -> float:
    import Quartz as Q

    since = Q.CGEventSourceSecondsSinceLastEventType(Q.kCGEventSourceStateHIDSystemState, Q.kCGEventKeyDown)
    return time.monotonic() - since


def windows_by_pid() -> list[dict]:
    """On-screen windows front to back: owner pid and name, layer, alpha, bounds (points)."""
    import Quartz as Q

    options = Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements
    out = []
    for info in Q.CGWindowListCopyWindowInfo(options, Q.kCGNullWindowID) or []:
        bounds = info.get("kCGWindowBounds") or {}
        out.append({"pid": int(info.get("kCGWindowOwnerPID", 0)), "owner": str(info.get("kCGWindowOwnerName") or ""),
                    "layer": int(info.get("kCGWindowLayer", 0)), "alpha": float(info.get("kCGWindowAlpha", 1.0)),
                    "x": float(bounds.get("X", 0)), "y": float(bounds.get("Y", 0)),
                    "w": float(bounds.get("Width", 0)), "h": float(bounds.get("Height", 0))})  # fmt: skip
    return out


WEB_AREA_DEPTH = 9  # how deep in a window to look for its web page (Safari's sits at about 7)
WEB_AREA_NODES = 600


def page_area(pid: int) -> Rect | None:
    """The web page in the app's focused window (its largest AXWebArea), or None for an app without one. A game in a
    browser is played on the page: the policy sees the game, not the tabs and the address bar, and the pointer never
    wanders onto them (a click there could leave the game)."""
    from opendive import desktop

    app = desktop.AXUIElementCreateApplication(pid)
    window = desktop._attr(app, "AXFocusedWindow") or desktop._attr(app, "AXMainWindow")  # noqa: SLF001
    if window is None:
        return None
    best: tuple[float, Rect] | None = None
    queue, seen = [(window, 0)], 0
    while queue and seen < WEB_AREA_NODES:
        node, depth = queue.pop(0)
        seen += 1
        if desktop._attr(node, "AXRole") == "AXWebArea":  # noqa: SLF001
            origin = desktop._point(desktop._attr(node, "AXPosition"))  # noqa: SLF001
            size = desktop._size(desktop._attr(node, "AXSize"))  # noqa: SLF001
            if origin and size and size[0] >= MIN_WINDOW_PT and size[1] >= MIN_WINDOW_PT:
                if best is None or size[0] * size[1] > best[0]:
                    best = (size[0] * size[1], (origin[0], origin[1], origin[0] + size[0], origin[1] + size[1]))
            continue  # never into the page itself: its elements are the site's
        if depth < WEB_AREA_DEPTH:
            queue.extend((child, depth + 1) for child in (desktop._attr(node, "AXChildren") or []))  # noqa: SLF001
    return best[1] if best else None


class PageCache:
    """page_area at most every `every` seconds: asking a browser for its tree takes it a moment, and a game runs in
    it."""

    def __init__(self, find: Callable[[int], Rect | None] = page_area, every: float = 5.0) -> None:
        self.find, self.every = find, every
        self.at, self.value = -1e9, None

    def __call__(self, pid: int) -> Rect | None:
        if time.monotonic() - self.at >= self.every:
            self.at = time.monotonic()
            self.value = self.find(pid)
        return self.value


def game_window(pid: int, display: Rect, windows: Callable[[], list[dict]] = windows_by_pid,
                page: Callable[[int], Rect | None] | None = None) -> Rect | None:  # fmt: skip
    """The part of the app's front window the game shows in, on the main display (x0, y0, x1, y1 points): the
    window without its title bar, or the whole window when it fills the display; with `page` (a browser), only the
    web page in it. None when it has none there."""
    area = _window_area(pid, display, windows)
    if area is None or page is None:
        return area
    try:
        web = page(pid)
    except Exception:  # noqa: BLE001 - no page found: the window it is
        web = None
    if web is None:
        return area
    x0, y0, x1, y1 = max(area[0], web[0]), max(area[1], web[1]), min(area[2], web[2]), min(area[3], web[3])
    if x1 - x0 < MIN_WINDOW_PT or y1 - y0 < MIN_WINDOW_PT:
        return area
    return (x0, y0, x1, y1)


def _window_area(pid: int, display: Rect, windows: Callable[[], list[dict]]) -> Rect | None:
    dx0, dy0, dx1, dy1 = display
    for w in windows():  # front to back
        if w["pid"] != pid or w["layer"] != 0 or w["alpha"] <= 0.01:
            continue
        x0, y0 = max(w["x"], dx0), max(w["y"], dy0)
        x1, y1 = min(w["x"] + w["w"], dx1), min(w["y"] + w["h"], dy1)
        if x1 - x0 < MIN_WINDOW_PT or y1 - y0 < MIN_WINDOW_PT:
            continue
        fills = w["x"] <= dx0 + 1 and w["y"] <= dy0 + 1 and w["x"] + w["w"] >= dx1 - 1 and w["y"] + w["h"] >= dy1 - 1
        if not fills and y1 - (y0 + TITLE_BAR_PT) >= MIN_WINDOW_PT / 2:
            y0 = max(y0, w["y"] + TITLE_BAR_PT)
        return (x0, y0, x1, y1)
    return None


class FrontWatch:
    """The app in front and the game's window, read on their own thread: an accessibility call can take a while, and
    the game's 50 ms tick must not wait for it. `reason` is set once another app comes to the front."""

    def __init__(self, app: Any, front: Callable[[], Any], window: Callable[[], Rect | None],
                 every: float = FRONT_EVERY_S, window_every: float = WINDOW_EVERY_S) -> None:  # fmt: skip
        self.app, self.front, self.window_of = app, front, window
        self.every, self.window_every = every, window_every
        self.reason: str | None = None
        self.window: Rect | None = window()
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._run, name="game-hand-front", daemon=True)

    def start(self) -> FrontWatch:
        self.thread.start()
        return self

    def check(self) -> None:
        try:
            front = self.front()
        except Exception:  # noqa: BLE001 - a moment the system could not say is not a change
            return
        if front is None or front.name in SELF_APP_NAMES:
            return
        if front.pid != self.app.pid:
            self.reason = f"{front.name} came to the front"

    def _run(self) -> None:
        window_at = time.monotonic()
        while not self.done.wait(self.every) and self.reason is None:
            self.check()
            if time.monotonic() - window_at >= self.window_every:
                window_at = time.monotonic()
                with contextlib.suppress(Exception):
                    self.window = self.window_of() or self.window

    def stop(self) -> None:
        self.done.set()


# ---------------------------------------------------------------- the loop


@dataclass
class Report:
    seconds: float = 0.0
    steps: int = 0
    reason: str = ""
    error: str | None = None
    app: str = ""
    late: int = 0  # ticks that started late: the step before took longer than 50 ms
    step_ms: list[float] = field(default_factory=list)  # frame -> action, round trip through the policy process
    policy_ms: list[float] = field(default_factory=list)  # the policy's own time, in its process
    frame_ms: list[float] = field(default_factory=list)  # crop and resize
    key_steps: Counter = field(default_factory=Counter)  # steps each key was held
    button_steps: Counter = field(default_factory=Counter)
    combos: Counter = field(default_factory=Counter)
    moves: int = 0  # steps with a mouse move
    abs_dx: int = 0
    abs_dy: int = 0
    released: list[str] = field(default_factory=list)

    @property
    def rate(self) -> float:
        return self.steps / self.seconds if self.seconds > 0 else 0.0

    def count(self, action: Action) -> None:
        self.steps += 1
        self.key_steps.update(action.keys)
        self.button_steps.update(BUTTON_NAMES.get(b, b) for b in action.buttons)
        self.combos["+".join(sorted(action.keys)) or "(no key)"] += 1
        if action.dx or action.dy:
            self.moves += 1
            self.abs_dx += abs(action.dx)
            self.abs_dy += abs(action.dy)

    def _share(self, n: int) -> str:
        return f"{100 * n / self.steps:.0f}%" if self.steps else "0%"

    def summary(self) -> str:
        """One line for the planner."""
        keys = ", ".join(f"{k} {self._share(n)}" for k, n in self.key_steps.most_common(6)) or "none"
        buttons = ", ".join(f"{b} {self._share(n)}" for b, n in self.button_steps.most_common()) or "none"
        where = f" in {self.app}" if self.app else ""
        error = f" ({self.error})" if self.error else ""
        return (f"game hand played{where} for {self.seconds:.1f} s: {self.steps} steps ({self.rate:.1f}/s), stopped "
                f"because {self.reason}{error}; keys held: {keys}; mouse buttons: {buttons}; mouse moved in "
                f"{self._share(self.moves)} of steps")  # fmt: skip

    def table(self) -> str:
        """The full spread, for the terminal."""

        def ms(values: list[float]) -> str:
            if not values:
                return "-"
            ordered = sorted(values)
            p95 = ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]
            return f"median {statistics.median(ordered):.1f} ms, p95 {p95:.1f} ms"

        def spread(counter: Counter, most: int | None = None) -> str:
            return ", ".join(f"{name} {self._share(n)}" for name, n in counter.most_common(most)) or "none"

        mouse = f"{self._share(self.moves)} of steps"
        if self.moves:
            mouse += f", mean |dx| {self.abs_dx / self.moves:.0f} px, |dy| {self.abs_dy / self.moves:.0f} px"
        rows = [("steps per second", f"{self.rate:.2f} (target {p2p.HZ:g}); late ticks: {self.late}"),
                ("frame -> action", ms(self.step_ms)),
                ("policy step (its process)", ms(self.policy_ms)),
                ("crop + resize", ms(self.frame_ms)),
                ("keys held (share of steps)", spread(self.key_steps)),
                ("mouse buttons held", spread(self.button_steps)),
                ("mouse moves", mouse),
                ("top key combos", spread(self.combos, 5)),
                ("released at the end", ", ".join(self.released) or "nothing was held")]  # fmt: skip
        return "\n".join([self.summary(), ""] + [f"{name + ':':28s}{value}" for name, value in rows])


class GameHand:
    """The 20 Hz loop: frame -> policy -> input, until something stops it; everything held is released at the end."""

    def __init__(self, policy: Any, frames: Callable[[], Any], hands: Hands, watch: Any, *,
                 keys: UserKeys | None = None, user_mouse: Any = None, interrupted: threading.Event | None = None,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 tick_s: float = TICK_S) -> None:  # fmt: skip
        self.policy, self.frames, self.hands, self.watch = policy, frames, hands, watch
        self.keys, self.user_mouse, self.interrupted = keys, user_mouse, interrupted
        self.clock, self.sleep, self.tick_s = clock, sleep, tick_s
        self.started = 0.0
        self.deadline = 0.0

    def stop_reason(self, stop: threading.Event) -> str | None:
        if stop.is_set():
            return "stopped"
        if self.interrupted is not None and self.interrupted.is_set():
            return "you used the mouse"
        if self.user_mouse is not None and getattr(self.user_mouse, "last", 0.0) >= self.started:
            return "you used the mouse"
        if self.keys is not None:
            reason = self.keys.reason(self.started, self.hands.key_down_at)
            if reason:
                return reason
        if getattr(self.watch, "reason", None):
            return self.watch.reason
        if self.clock() >= self.deadline:
            return "time is up"
        return None

    def _wait_until(self, at: float, stop: threading.Event) -> str | None:
        while (left := at - self.clock()) > 0:
            reason = self.stop_reason(stop)
            if reason:
                return reason
            self.sleep(min(left, 0.005))
        return None

    def _region(self, frame: Any) -> tuple[float, float, float, float] | None:
        window = getattr(self.watch, "window", None)
        if window is None:
            return None
        if window != self.hands.bounds:
            self.hands.set_bounds(window)
        (x0, y0), (x1, y1) = frame.to_pixels(window[0], window[1]), frame.to_pixels(window[2], window[3])
        look_at = getattr(self.frames, "look_at", None)
        if look_at is not None:
            look_at((x0, y0, x1, y1))
        return x0, y0, x1, y1

    def run(self, seconds: float, stop: threading.Event) -> Report:
        report = Report()
        self.started = self.clock()
        self.deadline = self.started + min(max(float(seconds), 0.0), MAX_SECONDS)
        reason: str | None = None
        last_frame = self.started
        try:
            self.policy.reset(None)
            self.started = self.clock()  # the user's input counts from here (the reset above may take a moment)
            self.deadline = self.started + min(max(float(seconds), 0.0), MAX_SECONDS)
            next_tick = self.started
            while reason is None:
                reason = self.stop_reason(stop)
                if reason:
                    break
                frame = self.frames()
                if frame is None:
                    if self.clock() - last_frame > NO_FRAME_S:
                        reason = "no frames from the screen capture"
                        break
                    reason = self._wait_until(self.clock() + self.tick_s / 5, stop)
                    continue
                last_frame = began = self.clock()
                image = p2p_frames.prepare(frame.pixels, self._region(frame))
                prepared = self.clock()
                action = self.policy.step(image)
                answered = self.clock()
                reason = self.stop_reason(stop)  # the step took a while: the user may have taken over meanwhile
                if reason:
                    break
                self.hands.apply(action)
                report.count(action)
                report.frame_ms.append((prepared - began) * 1000)
                report.step_ms.append((answered - began) * 1000)
                report.policy_ms.append(action.ms)
                next_tick += self.tick_s
                if next_tick < self.clock():  # late: start the next step now, never a burst of steps to catch up
                    report.late += 1
                    next_tick = self.clock()
                reason = self._wait_until(next_tick, stop)
        except KeyboardInterrupt:
            reason = "interrupted (Ctrl+C)"
        except Exception as error:  # noqa: BLE001 - reported; the keys are released below either way
            log.exception("game hand failed")
            reason = "an error"
            report.error = f"{type(error).__name__}: {error}"
        finally:
            report.released = self.hands.release_all()
            report.seconds = max(self.clock() - self.started, 0.0)
            report.reason = reason or "stopped"
        log.info("%s", report.summary())
        return report


# ---------------------------------------------------------------- frames


def _frame_of_stream(stream_frame: Any) -> Any:
    from opendive.reflex import Frame

    rect = stream_frame.display
    return Frame(stream_frame.pixels, stream_frame.captured_at, stream_frame.number, (rect.x, rect.y, rect.w, rect.h))


def _open_reader(display: Rect, wait_s: float) -> Any:
    """The capture child's shared frames (opendive/frame_share.py), once its block exists; None if it never does."""
    from opendive import frame_share

    x0, y0, x1, y1 = display
    deadline = time.monotonic() + wait_s
    while True:
        try:
            return frame_share.Reader(frame_share.name_for(os.getpid()), (x0, y0, x1 - x0, y1 - y0))
        except (FileNotFoundError, OSError):
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.05)


class Frames:
    """The newest frame: from shared memory (no copy) when it has one, else the capture stream's own newest frame (a
    still screen sends no new frames to shared memory)."""

    def __init__(self, reader: Any, stream: Callable[[], Any]) -> None:
        self.reader, self.stream = reader, stream
        self.region: tuple[float, float, float, float] | None = None

    def __call__(self) -> Any:
        if self.reader is not None:
            frame = self.reader.next(0.0)
            if frame is not None:
                return frame
        try:
            return self.stream()
        except Exception:  # noqa: BLE001 - counted as a missing frame; NO_FRAME_S of them stop the game
            return None

    def look_at(self, region: tuple[float, float, float, float]) -> None:
        """Have the capture child copy only the game's window into shared memory (frame pixels)."""
        if self.reader is None or region == self.region:
            return
        self.region = region
        left, top, right, bottom = region
        with contextlib.suppress(Exception):
            self.reader.look_at((left - 4, top - 4, right + 4, bottom + 4))


@contextlib.contextmanager
def frame_source(hand: Any, display: Rect) -> Iterator[Frames]:
    """Frames of the main display: from the vision hand's capture child when its session is live, else from a capture
    child of the game hand's own, for as long as it plays."""
    capture = None
    stream: Callable[[], Any] | None = None
    if hand is not None and hasattr(hand, "frame_pixels"):
        if hand.frame_pixels() is None:
            with contextlib.suppress(Exception):
                hand.ensure_open()
                hand.wait_ready(5.0)
        if hand.frame_pixels() is not None:
            stream = hand.frame_pixels
    if stream is None:
        from opendive.hands import dexter_client_installed

        if not dexter_client_installed():
            raise GameHandUnavailable("the screen capture comes with the Dexter-1 client, which is not installed")
        import vla_client.mac as mac
        from vla_protocol import Rect as ViewRect

        from opendive.vla import _capture_without_cursor

        _capture_without_cursor()  # OPENDIVE's capture child: no cursor, frames in shared memory
        x0, y0, x1, y1 = display
        capture = mac.ChildCapture(CAPTURE_FPS)
        try:
            capture.start(ViewRect(int(x0), int(y0), int(x1 - x0), int(y1 - y0)))
        except Exception as error:
            raise GameHandUnavailable(f"screen capture did not start (Screen Recording access?): {error}") from error

        def stream() -> Any:
            return _frame_of_stream(capture.latest())

    reader = _open_reader(display, FIRST_FRAME_S)
    try:
        yield Frames(reader, stream)
    finally:
        if reader is not None:
            reader.close()
        if capture is not None:
            with contextlib.suppress(Exception):
                capture.stop()


# ---------------------------------------------------------------- entry points


@contextlib.contextmanager
def _session(app: Any, desktop: Any, hand: Any, user_mouse: Any, interrupted: threading.Event | None,
             mouse_scale: float, policy: PolicyClient) -> Iterator[GameHand]:  # fmt: skip
    width, height = desktop.main_display_size()
    display = (0.0, 0.0, float(width), float(height))
    page = PageCache()
    window = game_window(app.pid, display, page=page)
    if window is None:
        raise GameHandUnavailable(f"{app.name} has no window on the main display to play in")
    keys = UserKeys()
    watch = FrontWatch(app, desktop.frontmost_app, lambda: game_window(app.pid, display, page=page))
    with frame_source(hand, display) as frames:
        keys.start()
        watch.start()
        try:
            hands = Hands(QuartzPoster(), watch.window or window, mouse_scale)
            yield GameHand(policy, frames, hands, watch, keys=keys, user_mouse=user_mouse, interrupted=interrupted)
        finally:
            watch.stop()
            keys.stop()


def play(seconds: float, stop: threading.Event, *, desktop: Any, hand: Any = None, user_mouse: Any = None,
         interrupted: threading.Event | None = None, mouse_scale: float = MOUSE_SCALE) -> Report:  # fmt: skip
    """The game hand on the app in front, for the planner's {"do":"game"} step (blocking: run it in a thread)."""
    if getattr(desktop, "__name__", "") != "opendive.desktop":
        raise GameHandUnavailable("the game hand needs the real desktop (this is a dry run)")
    policy = connect()  # the first start takes a while: the game in front is read after it
    try:
        app = desktop.frontmost_app()
        if app is None or app.name in SELF_APP_NAMES:
            raise GameHandUnavailable("no game in front")
        with _session(app, desktop, hand, user_mouse, interrupted, mouse_scale, policy) as game:
            report = game.run(seconds, stop)
            report.app = app.name
            return report
    finally:
        policy.close()


def bench(steps: int = 300, policy: PolicyClient | None = None) -> str:
    """Time the policy through its socket on a dummy frame: the round trip the loop sees, and the policy's own time
    in its process. Nothing is captured or posted."""
    own = policy is None
    policy = policy or connect(on_wait=lambda waited: print(f"  waiting for the policy process: {waited:.0f} s", flush=True))
    try:
        frame = np.random.default_rng(0).integers(0, 256, (p2p.FRAME_SIDE, p2p.FRAME_SIDE, 3), dtype=np.uint8)
        policy.reset(None)
        trips, inside = [], []
        for _ in range(max(1, steps)):
            began = time.perf_counter()
            action = policy.step(frame)
            trips.append((time.perf_counter() - began) * 1000)
            inside.append(action.ms)
        policy.reset(None)
    finally:
        if own:
            policy.close()

    def line(values: list[float]) -> str:
        ordered = sorted(values)
        return (f"median {statistics.median(ordered):.1f} ms, p95 {ordered[int(0.95 * (len(ordered) - 1))]:.1f} ms, "
                f"max {ordered[-1]:.1f} ms")  # fmt: skip

    over = sum(t > TICK_S * 1000 for t in trips)
    info = policy.info
    return (f"{len(trips)} steps on a dummy frame ({info.get('device')}, {info.get('dtype')}, torch {info.get('torch')})\n"
            f"  round trip (frame -> action): {line(trips)}; {over} over {TICK_S * 1000:.0f} ms\n"
            f"  policy step in its process:   {line(inside)}")  # fmt: skip


def cli(seconds: float, countdown: float = 3.0, mouse_scale: float = MOUSE_SCALE, any_app: bool = False) -> int:
    """`opendive game`: play the game in front after a countdown, then print how it went."""
    from opendive import desktop
    from opendive.executor import UserMouse

    seconds = min(max(seconds, 1.0), MAX_SECONDS)
    if not desktop.is_trusted():
        print("game hand: this terminal needs Accessibility access to press keys and to notice your mouse "
              "(System Settings → Privacy & Security → Accessibility)")  # fmt: skip
        return 1
    if not desktop.screen_capture_allowed():
        print("game hand: this terminal needs Screen Recording access to see the game "
              "(System Settings → Privacy & Security → Screen & System Audio Recording)")  # fmt: skip
        return 1
    print("game hand: starting the policy process (its first start builds a torch environment and compiles: "
          "a minute or two)", flush=True)  # fmt: skip
    try:
        policy = connect(on_wait=lambda waited: print(f"  still starting: {waited:.0f} s", flush=True))
    except GameHandUnavailable as error:
        print(f"game hand: {error}")
        return 1
    info = policy.info
    print(f"game hand: policy ready ({info.get('device')}, {info.get('dtype')}; no text instruction)", flush=True)

    def terminated(*_: Any) -> None:
        raise KeyboardInterrupt  # the game loop releases every key and button on its way out

    signal.signal(signal.SIGTERM, terminated)
    user_mouse = UserMouse()
    user_mouse.start()
    if user_mouse.watch is None:
        print("game hand: the mouse watch is off (Accessibility?); Esc and other keys still stop it")
    before = desktop.frontmost_app()
    try:
        print(f"Switch to the game now. It plays for {seconds:g} s; move the mouse, press any key or Esc to stop.")
        left = countdown
        while left > 0:
            print(f"  {left:.0f}...", flush=True)
            time.sleep(min(1.0, left))
            left -= 1.0
        app = desktop.frontmost_app()
        if app is None or app.name in SELF_APP_NAMES:
            print("game hand: no game in front; nothing was played")
            return 1
        if before is not None and app.pid == before.pid and not any_app:
            print(f"game hand: {app.name} is still in front: switch to the game during the countdown "
                  "(or pass --any-app); nothing was played")  # fmt: skip
            return 1
        try:
            with _session(app, desktop, None, user_mouse, None, mouse_scale, policy) as game:
                watch = "every key" if game.keys is not None and game.keys.tap is not None else \
                    "Esc and the keyboard's last press (Input Monitoring for this terminal watches every key)"  # fmt: skip
                print(f"game hand: playing {app.name}; keyboard watch: {watch}", flush=True)
                report = game.run(seconds, threading.Event())
                report.app = app.name
        except GameHandUnavailable as error:
            print(f"game hand: {error}")
            return 1
    except KeyboardInterrupt:
        print("game hand: interrupted")
        return 1
    finally:
        policy.close()
        user_mouse.stop()
    print(report.table())
    return 0 if report.error is None else 1
