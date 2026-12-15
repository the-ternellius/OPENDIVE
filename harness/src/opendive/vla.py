"""The VLA hand: a hot Dexter-1 session.

Opening a Dexter session costs a websocket handshake, a view negotiation, a warm-up frame and a server-side session
begin - hundreds of milliseconds to seconds. OPENDIVE opens it as soon as the user starts talking (or at launch) and
keeps it alive with keepalives, so the first pointer action of a task starts on the next frame. The live 30 fps
ScreenCaptureKit stream the session runs is also the source of the planner's screenshots: no extra capture cost.
"""

from __future__ import annotations

import io
import logging
import os

from opendive import privacy
import shutil
import threading
import time
from dataclasses import replace
from typing import Any, Callable
from pathlib import Path

from dexter_client.session import KeyStatus, LiveBackend
from dexter_client.setup import LocalServer, ServerAddress
from vla_client.session import ENDED_PHASES, EndRule, Phase, PointerHow, Refused

from opendive.config import DEXTER_SERVER_SOURCE

log = logging.getLogger(__name__)

KEEPALIVE_S = 10.0
LOG_DIR = Path.home() / "Library" / "Logs" / "OPENDIVE"


class VlaUnavailable(RuntimeError):
    pass


# The Dexter client plays the model's trajectory at its control rate (30 Hz) and asks for the next step when a chunk is
# nearly played; on the fast path the model answers in ~75 ms. A faster client clock plays the same trajectory in
# less time (the server skips the rows that went by while it was thinking). Measured on the click test: 2x took 55
# to 72 clicks a minute with the same hits; 3x was worse (the client then asks faster than the model answers).
# The pace follows the action speed (Fast: 2x); OPENDIVE_DEXTER_CLOCK fixes it.
CLOCK_BY_SPEED = {"deliberate": 1.0, "balanced": 1.0, "fast": 2.0}
_CLOCK_ENV = os.environ.get("OPENDIVE_DEXTER_CLOCK")
_clock = {"factor": float(_CLOCK_ENV) if _CLOCK_ENV else 1.0}


def set_pace(action_speed: str) -> None:
    """The clock factor for the gestures that start from now on."""
    if not _CLOCK_ENV:
        _clock["factor"] = CLOCK_BY_SPEED.get(action_speed, 1.0)


CURSOR_IN_FRAME = os.environ.get("OPENDIVE_CURSOR_IN_FRAME", "0") == "1"  # see capture_child.py


# Frames per second of the screen capture. The model still samples it at its own 30 Hz; a faster capture only makes
# the newest frame fresher, which the reflex (opendive/reflex.py) needs: a target seen 16 ms sooner is clicked sooner.
# ScreenCaptureKit delivers at most the display's rate and only when something changes: 120 on ProMotion screens
# (60 capped a 120 Hz MacBook Pro at half its refresh); a still screen costs nothing either way.
CAPTURE_FPS = float(os.environ.get("OPENDIVE_CAPTURE_FPS", "120"))


def _capture_without_cursor() -> None:
    """Have the client start OPENDIVE's capture child, which leaves the cursor (and Pip) out of the frames, at
    CAPTURE_FPS."""
    import vla_client.mac as mac

    for cls in (mac.SckFrameSource, mac.ChildCapture):  # their fps default was bound when the class was defined
        defaults = list(cls.__init__.__defaults__ or ())
        if defaults:
            defaults[0] = CAPTURE_FPS
            cls.__init__.__defaults__ = tuple(defaults)
    if CURSOR_IN_FRAME:
        return
    mac.CHILD_MODULE = "opendive.capture_child"


def _install_view_log() -> None:
    """Log each view the Dexter server fits (the screen part the model sees, and what it captures for it): a model
    that pressed again and again beside its target once saw a view that did not match the screen."""
    import vla_client.session as session

    stock = session.ThinSession.fit_view
    if getattr(stock, "opendive_logged", False):
        return

    def fit_view(self, link, wanted):
        capture = stock(self, link, wanted)
        log.info("the server's view: wanted %s, captured %s", wanted, capture)
        return capture

    fit_view.opendive_logged = True
    session.ThinSession.fit_view = fit_view


def _install_no_request_after_ending() -> None:
    """Once a status (complete, impossible) ends a pointer action, ask the server for no more model calls: the play
    only finishes that step's rows and never reads another answer, but the server ran the call anyway (~0.7-1 s), and
    the next pointer action waited for it. Steelman-Labs/dexter fixed it in their client (PR #22, e881129) after the
    version pinned here; this is the same change on the pinned client."""
    import vla_client.session as session

    player, play = session.StepPlayer, session.Play
    if getattr(player, "opendive_patched", False):
        return
    stock_due, stock_note = player.request_due, play.note_ending

    def request_due(self, frame):
        return False if getattr(self, "opendive_ended", False) else stock_due(self, frame)

    def note_ending(self, message, step):
        stock_note(self, message, step)
        if self.ending is not None:
            self.player.opendive_ended = True

    player.request_due, play.note_ending = request_due, note_ending
    player.opendive_patched = True


def _install_clock() -> None:
    import vla_client.session as session

    stock = session.LiveClock
    if getattr(stock, "opendive_paced", False):
        return

    class PacedClock(stock):  # type: ignore[misc, valid-type]
        opendive_paced = True

        def __init__(self, hz, *args, **kwargs):
            super().__init__(max(1, round(hz * _clock["factor"])), *args, **kwargs)

    session.LiveClock = PacedClock


PRESS_GUARD = os.environ.get("OPENDIVE_PRESS_GUARD", "1") != "0"  # see PressGuard
OWN_WINDOWS = {"OPENDIVE"}
# A press while the cursor is still flying toward a target is premature: the model decided from a frame where the
# cursor was elsewhere. If the cursor moved more than SETTLE_PX points within SETTLE_S before a press, the press is
# held back (the gesture goes on, and the model presses again once the cursor has arrived). 0 turns it off.
SETTLE_PX = float(os.environ.get("OPENDIVE_SETTLE_PX", "16"))
SETTLE_S = 0.15  # our overlay, captions and panel are click-through: never a cover


def on_screen_windows() -> list[dict]:
    """On-screen windows front to back: id, owner, title, bounds."""
    import Quartz

    options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    out = []
    for info in Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []:
        bounds = info.get("kCGWindowBounds") or {}
        out.append({"id": int(info.get("kCGWindowNumber", 0)), "owner": str(info.get("kCGWindowOwnerName") or ""),
                    "title": str(info.get("kCGWindowName") or ""), "alpha": float(info.get("kCGWindowAlpha", 1.0)),
                    "x": float(bounds.get("X", 0)), "y": float(bounds.get("Y", 0)),
                    "w": float(bounds.get("Width", 0)), "h": float(bounds.get("Height", 0))})  # fmt: skip
    return out


def top_window_at(windows: list[dict], x: float, y: float) -> dict | None:
    for window in windows:  # front to back
        if window["owner"] in OWN_WINDOWS or window["alpha"] <= 0.01:
            continue
        if window["x"] <= x < window["x"] + window["w"] and window["y"] <= y < window["y"] + window["h"]:
            return window
    return None


class PressGuard:
    """Wraps the Dexter client's desktop output. The model decides to press from a frame that is a few hundred
    milliseconds old; if in that time a window that was not there when the gesture started (a dialog, a sheet, a
    notification, a popover) came over the point, the press is not posted and the gesture is stopped, so the step
    fails with the reason instead of clicking something nobody saw. Windows the gesture's own earlier presses opened
    are fine: the set of known windows is renewed after every release."""

    def __init__(self, inner: Any, windows: Callable[[], list[dict]] = on_screen_windows,
                 clock: Callable[[], float] = time.monotonic, settle_px: float | None = None,
                 app_at: Callable[[float, float], str | None] | None = None) -> None:  # fmt: skip
        self.inner = inner
        self.windows = windows
        self.app_at = app_at if app_at is not None else _app_at
        self.app: str | None = None  # presses must land in this app (None: anywhere)
        self.clock = clock
        self.settle_px = SETTLE_PX if settle_px is None else settle_px
        self.known: set[int] | None = None
        self.blocked: str | None = None
        self.halt: threading.Event | None = None
        self.trail: list[tuple[float, float, float]] = []  # (time, x, y) of recent commands
        self.held_back = 0  # presses held back while the cursor was still moving (this gesture)
        self.pressed: tuple[float, float, float] | None = None  # (time, x, y) of the last press that went through

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def arm(self, halt: threading.Event, app: str | None = None) -> None:
        self.known = {w["id"] for w in self.windows()}
        self.blocked = None
        self.halt = halt
        self.app = app
        self.trail = []
        self.held_back = 0

    def moving(self, x: float, y: float, now: float) -> bool:
        """Did the cursor travel more than settle_px within the last SETTLE_S, up to (x, y)?"""
        recent = [(px, py) for t, px, py in self.trail if now - t <= SETTLE_S]
        return any(((px - x) ** 2 + (py - y) ** 2) ** 0.5 > self.settle_px for px, py in recent)

    def disarm(self) -> None:
        self.known = None
        self.halt = None
        self.app = None

    def apply(self, command: Any) -> None:
        pressing = command.left_down and not getattr(self.inner, "left_down", False)
        releasing = not command.left_down and getattr(self.inner, "left_down", False)
        now = self.clock()
        x, y = command.position.x, command.position.y
        if pressing and self.known is not None and self.settle_px > 0 and self.moving(x, y, now):
            self.held_back += 1
            log.info("press held back: the cursor is still moving")
            command = replace(command, left_down=False)
            pressing = False
        self.trail = [p for p in self.trail if now - p[0] <= SETTLE_S] + [(now, x, y)]
        if pressing and self.known is not None and self.app:
            try:
                owner = self.app_at(x, y)
            except Exception:  # noqa: BLE001 - a failed check never blocks the click
                owner = None
            if owner is not None and owner != self.app and owner not in OWN_WINDOWS:
                self.blocked = (f"the click would land in {owner}, outside {self.app} (a step meant for the Dock "
                                "or another app needs \"outside\":true)")  # fmt: skip
                log.warning("press held back: a window came over the target (%s)", privacy.shown(self.blocked))
                if self.halt is not None:
                    self.halt.set()
                command = replace(command, left_down=False)
                pressing = False
        if pressing and self.known is not None:
            try:
                top = top_window_at(self.windows(), command.position.x, command.position.y)
            except Exception:  # noqa: BLE001 - a failed check never blocks the click
                top = None
            if top is not None and top["id"] not in self.known:
                name = top["title"] or top["owner"] or "a window"
                self.blocked = f'"{name}" ({top["owner"]}) came over the target just before the click'
                log.warning("press held back: %s", self.blocked)
                if self.halt is not None:
                    self.halt.set()
                command = replace(command, left_down=False)
        self.inner.apply(command)
        if pressing and command.left_down:
            self.pressed = (now, x, y)
        if releasing and self.known is not None:
            try:
                self.known = {w["id"] for w in self.windows()}
            except Exception:  # noqa: BLE001
                pass


class VlaHand:
    def __init__(self, url: str, key: str | None = None) -> None:
        _install_clock()
        _install_view_log()
        _install_no_request_after_ending()
        _capture_without_cursor()
        self.url = url
        self.address = ServerAddress(url, key)
        self.backend = LiveBackend(self.address, KeyStatus(), takeover_s=1.0)
        self.session = None
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.keepalive_thread: threading.Thread | None = None
        self.last_error: str | None = None  # why the last session could not start (shown in the UI)

    # -- lifecycle

    def ensure_open(self) -> None:
        """Start a session in the background if none is live. Never blocks on the network."""
        with self.lock:
            if self.session is not None and self.session.state().phase not in ENDED_PHASES:
                return
            if self.session is not None:
                self._close_quietly(self.session)
            session = self.backend.new_session()
            if PRESS_GUARD and hasattr(session, "desktop") and not isinstance(session.desktop, PressGuard):
                session.desktop = PressGuard(session.desktop)
            try:
                session.open()
            except Exception as error:
                self.last_error = " ".join(str(error).split())[:200]
                raise
            self.last_error = None
            self.session = session
            self.closed.clear()
            if self.keepalive_thread is None or not self.keepalive_thread.is_alive():
                self.keepalive_thread = threading.Thread(target=self._keepalive, name="vla-keepalive", daemon=True)
                self.keepalive_thread.start()

    def _keepalive(self) -> None:
        while not self.closed.wait(KEEPALIVE_S):
            session = self.session
            if session is not None:
                try:
                    session.keepalive()
                except Exception:  # noqa: BLE001
                    log.debug("keepalive failed", exc_info=True)

    def phase(self) -> str:
        session = self.session
        if session is None:
            return f"failed: {self.last_error}" if self.last_error else "closed"
        state = session.state()
        return state.phase.value if state.detail is None else f"{state.phase.value}: {state.detail}"

    def ready(self) -> bool:
        session = self.session
        return session is not None and session.state().phase is Phase.READY

    def model_name(self) -> str | None:
        session = self.session
        return session.state().model if session is not None else None

    def wait_ready(self, timeout_s: float) -> bool:
        deadline = threading.Event()
        timer = threading.Timer(timeout_s, deadline.set)
        timer.start()
        try:
            while not deadline.is_set():
                session = self.session
                if session is None:
                    return False
                phase = session.state().phase
                if phase is Phase.READY:
                    return True
                if phase in ENDED_PHASES:
                    return False
                deadline.wait(0.02)
            return False
        finally:
            timer.cancel()

    def close(self) -> None:
        self.closed.set()
        with self.lock:
            session, self.session = self.session, None
        if session is not None:
            self._close_quietly(session)

    @staticmethod
    def _close_quietly(session) -> None:
        try:
            session.close()
        except Exception:  # noqa: BLE001
            log.debug("closing the VLA session failed", exc_info=True)

    # -- actions

    def pointer(self, instruction: str, timeout_s: float, end: str, stopped: threading.Event,
                app: str | None = None, window_only: bool = False) -> tuple[bool, str]:  # fmt: skip
        """Play one instruction. Presses land only in `app` when it is given. With window_only, the model sees only
        that app's front window (as Steelman-Labs' own open-skydive scopes Dexter): the Dock and other apps are out of
        its view. Returns (succeeded, how)."""
        self.ensure_open()
        if not self.wait_ready(min(30.0, timeout_s + 15.0)):
            raise VlaUnavailable(f"the Dexter-1 session is not ready ({self.phase()})")
        assert self.session is not None
        rule = EndRule.STATUS if end == "status" else EndRule.RELEASE
        guard = getattr(self.session, "desktop", None)
        guard = guard if isinstance(guard, PressGuard) else None
        halt = threading.Event()  # set by the user's stop or by the guard
        relay = threading.Thread(target=_relay, args=(stopped, halt), daemon=True)
        relay.start()
        if guard is not None:
            guard.arm(halt, app)
        view = _window_of(app) if window_only and app else None
        if view != getattr(self, "_last_view", None):  # which part of the screen the model sees, when it changes
            self._last_view = view
            log.info("the hand's view: %s", f"{app}'s window {view}" if view is not None else "the whole screen")
        if view is not None:
            _cursor_into(view)
        try:
            result = self.session.play_pointer(instruction, view, timeout_s, halt, rule)
        except Refused as error:
            raise VlaUnavailable(str(error)) from error
        finally:
            blocked = guard.blocked if guard is not None else None
            if guard is not None:
                guard.disarm()
            halt.set()
        if blocked:
            return False, f"stopped before clicking: {blocked}"
        ok = result.how in (PointerHow.RELEASED, PointerHow.COMPLETE)
        return ok, f"{result.how.value} after {result.seconds:g} s"

    def last_press(self) -> tuple[float, float, float] | None:
        """(time.monotonic, x, y) of the vision hand's last press, from its press guard."""
        guard = getattr(self.session, "desktop", None)
        return guard.pressed if isinstance(guard, PressGuard) else None

    def frame_pixels(self):
        """The newest raw frame of the live stream (an opendive.reflex.Frame), without encoding it: for the reflex,
        which must see a new frame within milliseconds."""
        session = self.session
        if session is None or session.state().phase in ENDED_PHASES:
            return None
        try:
            return _frame_of(session.frames.stream.latest())
        except Exception:  # noqa: BLE001
            return None

    def frame_jpeg(self, max_side: int = 1280, quality: int = 60) -> bytes | None:
        """The newest frame of the live stream, scaled for the planner."""
        session = self.session
        if session is None or session.state().phase in ENDED_PHASES:
            return None
        try:
            jpeg = session.frame(None)
        except Exception:  # noqa: BLE001
            return None
        from PIL import Image

        image = Image.open(io.BytesIO(jpeg)).convert("RGB")
        if max(image.size) <= max_side:
            return jpeg
        image.thumbnail((max_side, max_side))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=quality)
        return buffer.getvalue()


def _cursor_into(view) -> None:
    """Start a gesture with the cursor inside the hand's view. The model knows where the cursor is only from its cursor
    history, in the view's coordinates: one outside the view (on the Dock, on another screen) was off its training,
    and the hand then pressed again and again along the bottom edge of the view (3 of ~40 test runs, every press
    missed). The cursor goes to the view's centre; the gesture moves it from there anyway."""
    try:
        from opendive import desktop

        x, y = desktop.mouse_position()
        if view.x + 4 <= x < view.x + view.w - 4 and view.y + 4 <= y < view.y + view.h - 4:
            return
        desktop.move(view.x + view.w / 2, view.y + view.h / 2)
        time.sleep(0.03)  # the next captured frame and the cursor history start from there
        log.info("cursor moved into the hand's view from %.0f,%.0f", x, y)
    except Exception:  # noqa: BLE001 - never a reason not to play the gesture
        pass


def _window_of(app: str):
    """The app's front ordinary window, clipped to the main display, as the model's view (a vla_protocol.Rect);
    None (the whole screen) when there is none. A rect rather than the window's number: the client refuses a window
    that reaches past the screen's edge by a few points."""
    try:
        from opendive import desktop
        from vla_protocol import Rect

        width, height = desktop.main_display_size()
        for w in on_screen_windows():  # front to back
            if w["owner"] != app or w["alpha"] <= 0.01 or w["w"] < 120 or w["h"] < 120:
                continue
            x0, y0 = max(0.0, w["x"]), max(0.0, w["y"])
            x1, y1 = min(width, w["x"] + w["w"]), min(height, w["y"] + w["h"])
            if x1 - x0 >= 120 and y1 - y0 >= 120:
                return Rect(int(x0), int(y0), int(x1 - x0), int(y1 - y0))
    except Exception:  # noqa: BLE001
        pass
    return None


def _frame_of(stream_frame):
    from opendive.reflex import Frame

    rect = stream_frame.display
    return Frame(stream_frame.pixels, stream_frame.captured_at, stream_frame.number, (rect.x, rect.y, rect.w, rect.h))


def _app_at(x: float, y: float) -> str | None:
    from opendive import desktop

    return desktop.app_at(x, y)


def _relay(source: threading.Event, target: threading.Event) -> None:
    """Pass the user's stop on to one gesture's stop event, until that gesture is over."""
    while not target.is_set():
        if source.wait(0.05):
            target.set()


def local_server(port: int = 8765) -> LocalServer:
    """The Dexter-1 server on this Mac (MLX). First start downloads the server and the 0.8B weights."""
    uv = shutil.which("uv")
    if uv is None:
        raise VlaUnavailable("uv is needed to run the Dexter-1 server: https://docs.astral.sh/uv/")
    return LocalServer(server_command(uv, port), LOG_DIR, url=f"ws://127.0.0.1:{port}/ws")


def server_command(uv: str, port: int, fast: bool | None = None) -> list[str]:
    """The command that runs the Dexter-1 server on this Mac.

    By default it goes through dexter_fast.py (our load-time patch: the unchanged frame and text tokens are reused
    between steps, about 2x faster while the pointer moves over a still screen). OPENDIVE_DEXTER_FAST=0 runs the
    stock `dexter-server` command instead.
    """
    if fast is None:
        fast = os.environ.get("OPENDIVE_DEXTER_FAST", "1") != "0"
    launcher = [str(Path(__file__).with_name("dexter_fast.py"))] if fast else []
    program = ["python", *launcher] if fast else ["dexter-server"]
    return [uv, "tool", "run", "--python", "3.13", "--from", DEXTER_SERVER_SOURCE, *program,
            "serve", "--host", "127.0.0.1", "--port", str(port), "--device", "mlx"]  # fmt: skip
