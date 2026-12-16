"""Runs plan actions, cheapest reliable path first.

press:   AX press (~10 ms) -> click on the element's AX frame (~5 ms) -> Dexter-1 VLA from the live video
pointer: Dexter-1 VLA
everything else: native macOS calls (LaunchServices, CGEvent unicode typing, AX menus)
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import threading
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from opendive import capture_rate, privacy
from opendive.config import ActionSpeed, Settings, glide_seconds
from opendive.events import EventBus
from opendive.plan import Action
from opendive.safety import review_label, review_reason

log = logging.getLogger(__name__)


def _straighten(points: list[tuple[float, float]]) -> tuple[list[tuple[float, float]], bool]:
    """A two-point drag within STRAIGHT_DEG of horizontal or vertical is made exactly so: aimed from a screenshot, a
    line meant to be straight landed a few pixels off and came out slanted, over and over (an arrow in Excalidraw)."""
    import math

    if len(points) != 2:
        return points, False
    (x0, y0), (x1, y1) = points
    dx, dy = x1 - x0, y1 - y0
    if abs(dx) < 8 and abs(dy) < 8:
        return points, False  # a nudge, not a line
    angle = math.degrees(math.atan2(abs(dy), abs(dx)))
    if 0 < angle < STRAIGHT_DEG:
        return [(x0, y0), (x1, y0)], True
    if 90 - STRAIGHT_DEG < angle < 90:
        return [(x0, y0), (x0, y1)], True
    return points, False


def _normalize(name: str) -> str:
    from opendive.desktop import normalize

    return normalize(name)
PRESS_EFFECT_S = 0.6
STRAIGHT_DEG = 4.0  # a two-point drag this close to horizontal or vertical is meant to be straight
NEAR_PT = 60  # the area around a pressed element (in points each way) that is compared at full resolution
TOGGLE_ROLES = frozenset({"checkbox", "radiobutton", "switch", "toggle", "menuitemcheckbox", "disclosuretriangle"})  # an app answers a press within this (a list switches, a menu opens) or it did nothing

IDLE_BEFORE_RESUME_S = 1.0
TAKEOVER_SIGNAL_S = 0.3
HAND_GRACE_S = 4.0
REPEAT_STEP_TIMEOUT_S = 5.0  # one gesture of a pointer repeat
STALE_WINDOW_PT = 6.0  # a window that moved or resized by more than this since the screenshot makes sx/sy stale
SNAP_PT = 160  # a checked click moves onto its named target if it is this close (Rikinshah787's radius)
REFLEX = os.environ.get("OPENDIVE_REFLEX", "1") != "0"  # repeats by the reflex (opendive/reflex.py); 0 turns it off
# The reflex's own in-process window stream (reflex_capture.py): measured slower than the capture child's frames
# (13x13 click test: 486 hits, 115 ms avg vs 885 hits, 60 ms), its frame copies compete with the reflex for the
# interpreter. Off unless OPENDIVE_REFLEX_STREAM=1.
REFLEX_STREAM = os.environ.get("OPENDIVE_REFLEX_STREAM", "0") == "1"
REFLEX_SHM = os.environ.get("OPENDIVE_FRAME_SHARE", "1") != "0"  # frames through shared memory (frame_share.py)
# The reflex runs in the capture child, on each frame as it arrives (capture_child._Reflex), with this process keeping
# its guard: on the reaction test 72-74% of reactions took 3 screen frames, against 67-68% from this process (27.0 vs
# 27.5 ms on average). 0 keeps it in this process.
REFLEX_CHILD = os.environ.get("OPENDIVE_REFLEX_CHILD", "1") != "0"
# How the reflex clicks. Measured on the native reaction test (time from the click to the window receiving it):
# move + down + up through the HID stream 9.8 ms, down + up through HID 7.4, through the session stream 6.7;
# straight to the app (pid) was ignored by the window. full | hid | session | pid
REFLEX_CLICK = os.environ.get("OPENDIVE_REFLEX_CLICK", "session")
# Labels shown on screen but missing from the accessibility tree are read with macOS's text recognition
# (opendive/text_finder.py) for press and wait_for; 0 turns it off.
TEXT_FINDER = os.environ.get("OPENDIVE_TEXT_FINDER", "1") != "0"
HAND_READY_WAIT_S = 1.0  # how long a pointer step waits for a Dexter session that is not up  # beyond a pointer action's own timeout, before OPENDIVE gives up on the VLA
LOOKUP_WAIT_S = {"deliberate": 2.0, "balanced": 1.2, "fast": 0.8}

Confirm = Callable[[str, str, str], Awaitable[bool]]  # (id, step label, reason) -> approved


@dataclass
class StepResult:
    ok: bool
    detail: str
    declined: bool = False
    stopped: bool = False


class StepFailed(RuntimeError):
    pass


SETTLE_POLL_S = 0.035  # about one frame of the 30 fps live stream
SETTLE_FALLBACK_S = 0.08  # without a live stream: a short fixed pause
SETTLE_MIN_S = 0.04  # always give the app this long to start reacting
SETTLE_STILL_S = 0.05  # raw frames: no new frame for this long (6 refreshes at 120 Hz) is a still screen
SETTLE_RAW = os.environ.get("OPENDIVE_SETTLE_RAW", "1") != "0"
MENU_BAR_PT = 37.0  # clicks above this are in the menu bar
WAIT_STILL_S = 3.0
WAIT_SETTLED_S = 0.4  # a planned wait ends once the screen has been still this long  # wait_for gives up early once the screen has been still this long without what it waits for


def _look(pixels) -> "np.ndarray":
    """A frame sampled every 8 pixels, green channel (~23k values): enough to tell a still screen from a moving one."""
    import numpy as np

    return np.asarray(pixels[::8, ::8, 1], dtype=np.int16)


def _looks_same(a, b, level: int = 10, share: float = 0.002) -> bool:
    """As _same: at most `share` of the samples moved by more than `level`."""
    import numpy as np

    if a.shape != b.shape:
        return False
    return int(np.count_nonzero(np.abs(a - b) > level)) <= share * a.size


def scroll_shift(before, after, vertical: bool, step: int = 4) -> int | None:
    """How far the content moved between two crops of the same place, in pixels (+: down or right on screen); 0 when
    nothing moved; None when it cannot tell (the content changed rather than moved, or moved more than 60% of the
    crop). Candidate shifts come from an FFT cross-correlation of column strips (every shift, to the pixel, in a few
    ms); the best few are then checked pixel by pixel, so a list of look-alike rows still lines up only one way."""
    import numpy as np

    if before.shape != after.shape:
        return None
    a = np.asarray(before[..., 1], dtype=np.float32)
    b = np.asarray(after[..., 1], dtype=np.float32)
    if not vertical:
        a, b = a.T, b.T
    rows, cols = a.shape
    if rows < 32 or cols < 16:
        return None
    still = float(np.mean(np.abs(a[:, ::step] - b[:, ::step])))
    if still < 0.5:
        return 0
    strips = min(64, cols // 2)
    width = cols // strips
    sa = a[:, : strips * width].reshape(rows, strips, width).mean(axis=2)
    sb = b[:, : strips * width].reshape(rows, strips, width).mean(axis=2)
    sa, sb = sa - sa.mean(axis=0), sb - sb.mean(axis=0)
    size = 1 << (2 * rows - 1).bit_length()
    corr = np.fft.irfft(np.sum(np.conj(np.fft.rfft(sa, size, axis=0)) * np.fft.rfft(sb, size, axis=0), axis=1), size)
    limit = (rows * 6) // 10
    shifts = np.arange(-limit, limit + 1)
    score = corr[shifts % size] / (rows - np.abs(shifts))  # per overlapping row: no pull toward small shifts
    candidates = shifts[np.argsort(score)[-4:]]

    def error(shift: int) -> float:
        x, y = (a[: rows - shift], b[shift:]) if shift >= 0 else (a[-shift:], b[: rows + shift])
        return float(np.mean(np.abs(x[:, ::step] - y[:, ::step])))

    best = min((int(s) for s in candidates), key=error)
    if best == 0 or error(best) > 0.5 * still or error(best) > 10:
        return None
    return best


def _fingerprint(jpeg: bytes) -> bytes:
    import io

    from PIL import Image

    image = Image.open(io.BytesIO(jpeg))
    image.draft("L", (64, 40))
    return image.convert("L").resize((64, 40)).tobytes()


def _same(a: bytes, b: bytes, level: int = 10, share: float = 0.002) -> bool:
    """Two small grey frames are the same screen when at most `share` of their pixels moved more than `level`."""
    if len(a) != len(b):
        return False
    changed = sum(1 for x, y in zip(a, b) if abs(x - y) > level)
    return changed <= share * len(a)


CLICKING_KINDS = frozenset({"pointer", "click"})  # steps that press at a place
# steps that act on whatever app is in front: each is checked against the app the plan was made for first. Keys and
# text once went to Safari during a Blender task (Cmd+N opened a Safari window): a keystroke lands in the front app,
# not in the one the planner looked at.
FRONT_APP_KINDS = CLICKING_KINDS | {"paste", "key", "type", "menu", "press", "game", "drag"}
SELF_APP_NAMES = frozenset({"OPENDIVE"})
MOUSE_KINDS = frozenset({"pointer", "click", "scroll", "game", "drag"})  # steps that move or use the mouse


class _OwnPids:
    """Equal to OPENDIVE's own pids: the watch below compares each event's source pid with `own_pid`, and the reflex
    in the capture child clicks from that child's pid."""

    def __init__(self, pid: int) -> None:
        self.pids = {pid}

    def __eq__(self, other: object) -> bool:
        return other in self.pids

    def __ne__(self, other: object) -> bool:
        return other not in self.pids

    __hash__ = None


class UserMouse:
    """Notices the user's own mouse (events from other processes) so OPENDIVE can step aside, like Skydive."""

    def __init__(self) -> None:
        self.last = 0.0
        self.streak_start = 0.0
        self.watch = None
        self.listeners: list[Callable[[], None]] = []

    def start(self) -> None:
        try:
            from dexter_client.session import MacUserMouse

            self.watch = MacUserMouse(self._seen)
            if isinstance(getattr(self.watch, "own_pid", None), int):
                self.watch.own_pid = _OwnPids(self.watch.own_pid)
            self.watch.start()
        except Exception as error:  # noqa: BLE001 - needs Accessibility; without it there is no takeover detection
            log.warning("user mouse watch is off: %s", error)

    def _seen(self, at: float) -> None:
        if at - self.last > TAKEOVER_SIGNAL_S:
            self.streak_start = at
        self.last = at
        if at - self.streak_start >= TAKEOVER_SIGNAL_S:  # a deliberate move, not a bumped desk
            for listener in list(self.listeners):
                listener()

    def own(self, pid: int) -> None:
        """Count events from `pid` (a child process of OPENDIVE that clicks) as OPENDIVE's, not the user's."""
        pids = getattr(self.watch, "own_pid", None)
        if isinstance(pids, _OwnPids) and pid > 0:
            pids.pids.add(pid)

    def owns(self, pid: int) -> bool:
        pids = getattr(self.watch, "own_pid", None)
        return isinstance(pids, _OwnPids) and pid in pids.pids

    def taking_over(self) -> bool:
        recent = time.monotonic() - self.last < IDLE_BEFORE_RESUME_S
        return recent and self.last - self.streak_start >= TAKEOVER_SIGNAL_S

    def idle_for(self) -> float:
        return time.monotonic() - self.last

    def stop(self) -> None:
        if self.watch is not None:
            self.watch.stop()


def _windows_with_layers() -> list[dict]:
    """On-screen windows front to back, with their layer (0: ordinary windows; the Dock, menus and panels above)."""
    import Quartz

    options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    out = []
    for info in Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []:
        bounds = info.get("kCGWindowBounds") or {}
        out.append({"id": int(info.get("kCGWindowNumber", 0)), "owner": str(info.get("kCGWindowOwnerName") or ""),
                    "layer": int(info.get("kCGWindowLayer", 0)), "alpha": float(info.get("kCGWindowAlpha", 1.0)),
                    "x": float(bounds.get("X", 0)), "y": float(bounds.get("Y", 0)),
                    "w": float(bounds.get("Width", 0)), "h": float(bounds.get("Height", 0))})  # fmt: skip
    return out


class _WindowWatch:
    """The on-screen window list while a reflex runs. Every `every` s it reads just the window ids (~0.1 ms); the full
    list (5-20 ms, holding the interpreter, which delayed the reflex's frames) only when the ids change, and every 5 s
    for windows that moved."""

    def __init__(self, every: float = 0.05, full_every: float = 5.0) -> None:
        self.windows = _windows_with_layers()
        self.done = threading.Event()
        self.every, self.full_every = every, full_every
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        import Quartz

        options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        last_ids, last_full = None, time.monotonic()
        while not self.done.wait(self.every):
            with contextlib.suppress(Exception):
                ids = tuple(Quartz.CGWindowListCreate(options, Quartz.kCGNullWindowID) or ())
                if ids != last_ids or time.monotonic() - last_full >= self.full_every:
                    self.windows, last_ids, last_full = _windows_with_layers(), ids, time.monotonic()

    def stop(self) -> None:
        self.done.set()


def _blocked_rects(windows: list[dict], app: str, known: set) -> list[tuple[float, float, float, float]]:
    """Where a reflex click may not land, for a reflex that runs in the capture child: the windows in front of the
    app's window that the in-process guard (Executor._reflex's click) refuses, as rects in points."""
    rects = []
    for window in windows:  # front to back
        if window["owner"] in SELF_APP_NAMES or window["alpha"] <= 0.01:
            continue
        if window["owner"] == app and window["layer"] == 0:
            break  # clicks stay inside the app's window (the search region): what is behind it does not matter
        if window["layer"] == 0 or window["id"] not in known:
            rects.append((window["x"], window["y"], window["x"] + window["w"], window["y"] + window["h"]))
    return rects


def _rounded(region: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = (float(round(v)) for v in region)
    return (x0, y0, x1 - x0, y1 - y0)


def _inside(window: dict, x: float, y: float) -> bool:
    return window["x"] <= x < window["x"] + window["w"] and window["y"] <= y < window["y"] + window["h"]


def _top_window_at(windows: list[dict], x: float, y: float, display: tuple[float, float]) -> dict | None:
    """The window the user sees at (x, y): the frontmost one there, not counting OPENDIVE's own and the invisible
    system layers that span the whole display (the Dock keeps a transparent full-screen window above every app, which
    made every app look covered). A menu, popover or notification over the point still counts."""
    width, height = display
    for window in windows:  # front to back
        if window["owner"] in SELF_APP_NAMES or window["alpha"] <= 0.01 or not _inside(window, x, y):
            continue
        spans = window["x"] <= 0 and window["y"] <= 0 and window["w"] >= width - 1 and window["h"] >= height - 1
        if window["layer"] > 0 and spans:
            continue
        return window
    return None


def _bare(word: str) -> str:
    return word.lower().strip(".,!?;:\"'«»“”")


def merge_live(old: str, wanted: str) -> str:
    """The whole text a field should hold, from what Pip typed while the user spoke (`old`) and a plan's type text.
    A plan should give the whole text, but one written after the first words were typed sometimes gives only the
    rest: " milk" after "buy", "it works." after "record the video of how it", once with a stray fragment before it
    ("s how it works"). Those continue the field, joined where they repeat its last words. A text that starts like
    the field is the whole text again; any other is a replacement ("no, call mom")."""
    if not old.strip() or not wanted.strip():
        return wanted
    have, new = old.split(), wanted.split()
    if _bare(new[0]) == _bare(have[0]):
        return wanted
    for k in range(min(len(have), len(new)), 0, -1):
        tail = [_bare(w) for w in have[-k:]]
        for at in (0, 1):  # right at the start, or after one stray fragment when two or more words join
            if (at == 0 or k >= 2) and [_bare(w) for w in new[at:at + k]] == tail:
                rest = new[at + k:]
                return old.rstrip() + (" " + " ".join(rest) if rest else "")
    if wanted[:1].isspace():
        return old.rstrip() + " " + wanted.strip()
    return wanted


class Executor:
    def __init__(
        self,
        settings: Settings,
        desktop: Any,
        hand: Any | None,
        bus: EventBus,
        confirm: Confirm,
        user_mouse: UserMouse | None = None,
    ) -> None:
        self.settings = settings
        self.desktop = desktop
        self.hand = hand
        self.bus = bus
        self.confirm = confirm
        self.user_mouse = user_mouse
        self.stopped = threading.Event()
        self.focus: tuple[float, float] | None = None  # where the agent last worked: captions appear here
        self.points_per_pixel: tuple[float, float] | None = None  # of the screenshot the planner last saw
        self.planned_window: tuple[float, float, float, float] | None = None  # its focused window, then
        self.elements: list[Any] = []
        self.step_app: str | None = None  # the app the running step was planned on
        self.pointer_app: str | None = None  # where the vision hand may press (None: anywhere)
        self.repeat_ms: list[int] = []
        self._reflex_stream = None  # opendive.reflex_capture.RegionStream while a pointer repeat runs
        self._frame_reader = None  # opendive.frame_share.Reader while a pointer repeat runs
        self.pointer_window_only = False  # the vision hand sees only the app's front window (pointer "area":"window")  # how long each gesture of the last pointer repeat took, settle included
        self.ids = itertools.count(1)
        self.annotation_ids = itertools.count(1)
        self.dictation_starter: Any = None  # set by the agent: switches voice into dictation mode
        self.watch_starter: Any = None  # set by the agent: a background wait that runs a follow-up task
        self.drawings: dict[str, dict] = {}  # what is drawn on screen now, by id
        self.drawings_app: str | None = None  # the app the drawings were made over
        self.current_task = 0  # counted by the agent, one per request
        self.drawings_task = -1  # the request that made the drawings
        self.notes: dict[str, dict] = {}  # cards kept on screen (to-do lists), by id
        self.pointer_interrupted = threading.Event()
        self.spotlight_live = False  # Spotlight was opened while the user was still talking
        self.work_app: str | None = None  # the app the task last worked in (set by the agent)
        self.selected_all = False  # the last step was select all: the next text replaces everything
        self.refused_targets: set[str] = set()  # checked clicks refused once (the planner may insist after a look)
        self.scroll_inverted: dict[str, bool] = {}  # apps that read wheel lines the other way round (measured)
        self.live_typed = ""  # what live typing (while the user spoke) has put in the field, to replace by difference
        self.active = 0  # steps running now
        self.player: Callable[[str, float, list[str], threading.Event], Awaitable[str]] | None = None  # set by Agent
        if user_mouse is not None:
            user_mouse.listeners.append(self._user_moved)

    # -- control

    def reset(self, elements: list[Any]) -> None:
        self.stopped.clear()
        self.elements = elements

    def stop(self) -> None:
        self.stopped.set()

    def _user_moved(self) -> None:
        self.pointer_interrupted.set()

    async def _wait_user_idle(self) -> None:
        if self.user_mouse is None or not self.user_mouse.taking_over():
            return
        self.bus.emit("state", state="paused", detail="You have the mouse - waiting")
        while self.user_mouse.idle_for() < IDLE_BEFORE_RESUME_S and not self.stopped.is_set():
            await asyncio.sleep(0.05)
        self.bus.emit("state", state="acting")

    # -- running one action

    async def run(self, action: Action, frontmost: str | None) -> StepResult:
        self.active += 1  # while any step runs (a task's, Live's or a test's), the capture stays at full rate
        try:
            return await self._run(action, frontmost)
        finally:
            self.active -= 1
            if action.kind != "key":
                self.selected_all = False  # only the step right after select all replaces everything

    async def _run(self, action: Action, frontmost: str | None) -> StepResult:
        step_id = f"s{next(self.ids)}"
        capture_rate.RATE.fast()  # acting: the freshest frames (the capture slows down again when Pip waits)
        reason = review_reason(action, frontmost)
        if reason is None and action.kind == "click":  # a click on "Send" by its pixels is still a send
            label_at = getattr(self.desktop, "label_at", None)
            if label_at is not None:
                with contextlib.suppress(Exception):
                    x, y = self._click_point(action.args)
                    reason = review_label(await asyncio.to_thread(label_at, x, y))
        if reason is not None:
            seen = await asyncio.to_thread(self._screen_state)
            self.bus.emit("state", state="confirming", detail=action.label)
            approved = await self.confirm(step_id, action.label, reason)
            self.bus.emit("state", state="acting")
            if not approved:
                return StepResult(False, "the user declined this step", declined=True)
            # an approval is for the screen the user saw when asked (SkydiveKit's rule): if the window or its title
            # changed while they decided (another draft, another chat), the step no longer is what they approved
            changed = self._changed_since(seen, await asyncio.to_thread(self._screen_state, seen))
            if changed:
                return StepResult(False, f"the screen changed while the user was deciding ({changed}): nothing was done; "
                                         "look again and ask again if it is still wanted")  # fmt: skip
        if action.kind in MOUSE_KINDS:  # keyboard and accessibility steps never fight the user's mouse
            await self._wait_user_idle()
        self.step_app = frontmost
        # presses of this step stay in its app; a press that falls back to the vision hand must not keep the app of
        # an older step (it once checked a Blender dialog against Safari, from a click test before it)
        self.pointer_app = None if action.args.get("outside") else frontmost
        self.pointer_window_only = bool(action.args.get("window_only"))
        if action.kind in FRONT_APP_KINDS and frontmost and not action.args.get("outside"):
            front = await asyncio.to_thread(self.desktop.frontmost_app)
            if front is not None and front.name != frontmost and front.name not in SELF_APP_NAMES:
                done = {"type": "typed", "paste": "pasted", "key": "pressed", "menu": "chosen",
                        "game": "played"}.get(action.kind, "clicked")  # fmt: skip
                return StepResult(False, f"{front.name} is in front, not {frontmost}: nothing was {done} (the screen "
                                         "is not the one this step was planned on)")  # fmt: skip
        if self.stopped.is_set():
            return StepResult(False, "stopped", stopped=True)
        self.bus.emit("step", id=step_id, label=action.label, kind=action.kind, status="start")
        started = time.monotonic()
        try:
            detail = await getattr(self, f"do_{action.kind}")(action.args)
            result = StepResult(True, detail)
        except StepFailed as error:
            result = StepResult(False, str(error), stopped=self.stopped.is_set())
        except Exception as error:  # noqa: BLE001 - every failure goes back to the planner
            log.exception("step %s failed", action.kind)
            result = StepResult(False, f"{type(error).__name__}: {error}", stopped=self.stopped.is_set())
        ms = round((time.monotonic() - started) * 1000)
        log.info("step %s %s in %d ms: %s - %s", action.kind, "ok" if result.ok else "FAILED", ms,
                 privacy.shown(action.label, 80), privacy.shown(result.detail))  # fmt: skip
        self.bus.emit("step", id=step_id, label=action.label, status="ok" if result.ok else "fail", ms=ms,
                      detail=result.detail)  # fmt: skip
        if result.ok and self.settings.pace.settle_s:
            await self._settle(self.settings.pace.settle_s)
        return result

    # -- helpers

    async def _settle(self, longest_s: float) -> None:
        """Wait until the screen stops changing after a step (two fresh frames in a row look the same), at most
        longest_s. A quick UI costs a frame or two (~70 ms); a slow one gets the time it needs to finish drawing."""
        raw = getattr(self.hand, "frame_pixels", None) if self.hand is not None else None
        if raw is not None and SETTLE_RAW:
            done = await asyncio.to_thread(self._settle_raw, raw, longest_s)
            if done:
                return
        frames = getattr(self.hand, "frame_jpeg", None) if self.hand is not None else None
        if frames is None:
            if self.settings.action_speed != ActionSpeed.FAST:  # Fast settles only on frames it can look at
                await asyncio.sleep(min(longest_s, SETTLE_FALLBACK_S))
            return
        deadline = time.monotonic() + longest_s
        await asyncio.sleep(SETTLE_MIN_S)  # let the app start reacting before judging stillness
        previous, last_bytes = None, None
        while time.monotonic() < deadline and not self.stopped.is_set():
            await asyncio.sleep(SETTLE_POLL_S)
            jpeg = await asyncio.to_thread(frames, 256, 50)
            if jpeg is None:
                await asyncio.sleep(min(longest_s, SETTLE_FALLBACK_S))
                return
            if jpeg is last_bytes:
                continue  # not a new frame yet
            last_bytes = jpeg
            current = await asyncio.to_thread(_fingerprint, jpeg)
            if previous is not None and _same(previous, current):
                return
            previous = current

    def _screen_look(self):
        """A sampled look at the live screen (see _look), or None without a live stream."""
        frames = getattr(self.hand, "frame_pixels", None) if self.hand is not None else None
        try:
            frame = frames() if frames is not None else None
        except Exception:  # noqa: BLE001
            return None
        return _look(frame.pixels) if frame is not None else None

    def _settle_raw(self, frames, longest_s: float) -> bool:
        """_settle on the live stream's raw frames: no JPEG encode and decode per look (13 ms of CPU each before; a
        sampled diff costs ~0.1 ms), and every frame of the 120 fps stream is seen instead of one in 35 ms.
        ScreenCaptureKit sends a frame only when the screen changed, so a screen that sent none for SETTLE_STILL_S, or
        two new frames that look the same, has settled. False when there are no frames to judge by."""
        started = time.monotonic()
        deadline = started + longest_s
        time.sleep(SETTLE_MIN_S)  # let the app start reacting before judging stillness
        frame = frames()
        if frame is None:
            return False
        number, look, changed_at = frame.number, _look(frame.pixels), time.monotonic()
        while not self.stopped.is_set():
            now = time.monotonic()
            if now >= deadline or now - changed_at >= SETTLE_STILL_S:
                return True
            time.sleep(0.004)
            frame = frames()
            if frame is None:
                return False
            if frame.number == number:
                continue
            current = _look(frame.pixels)
            number = frame.number
            if _looks_same(look, current):
                return True
            look, changed_at = current, time.monotonic()
        return True

    def _cursor(self, x: float, y: float, action: str) -> None:
        self.focus = (x, y)
        self.bus.emit("cursor", x=round(x, 1), y=round(y, 1), action=action)

    async def _find(self, target: str, role: str | None) -> Any | None:
        element = self.desktop.find(target, role, self.elements) if self.elements else None
        if element is not None:
            return element
        deadline = time.monotonic() + LOOKUP_WAIT_S[self.settings.action_speed.value]
        while not self.stopped.is_set():
            element = await asyncio.to_thread(self.desktop.find, target, role, None)
            if element is not None or time.monotonic() >= deadline:
                return element
            await asyncio.sleep(0.08)
        return None

    async def _pointer(self, instruction: str, timeout_s: float, end: str) -> str:
        if self.hand is None:
            raise StepFailed("no vision hand: Dexter-1 is off (set OPENDIVE_DEXTER_URL)")
        if hasattr(self.hand, "ready") and not self.hand.ready():
            # fail in a second rather than wait for a server that is down: the planner then clicks by screenshot
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.to_thread(self.hand.ensure_open), HAND_READY_WAIT_S)
            deadline = time.monotonic() + HAND_READY_WAIT_S
            while not self.hand.ready() and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            if not self.hand.ready():
                raise StepFailed(f"the vision hand (Dexter-1) is not ready ({self.hand.phase()}); "
                                 "click what you see with sx/sy instead")  # fmt: skip
        for attempt in range(2):
            self.pointer_interrupted.clear()
            stop = threading.Event()

            hard_deadline = time.monotonic() + timeout_s + HAND_GRACE_S
            timed_out = threading.Event()

            def relay(stop: threading.Event = stop) -> None:
                while not stop.is_set():
                    if self.stopped.is_set() or (self.user_mouse is not None and self.pointer_interrupted.is_set()):
                        stop.set()
                        return
                    if time.monotonic() > hard_deadline:  # the VLA client can wait on reconnects past timeout_s
                        timed_out.set()
                        stop.set()
                        return
                    time.sleep(0.02)

            self.bus.emit("cursor", action="follow")
            with contextlib.suppress(Exception):  # the gesture's pace follows the action speed (Fast plays it 2x)
                from opendive import vla

                vla.set_pace(self.settings.action_speed.value)
            relay_thread = threading.Thread(target=relay, daemon=True)
            relay_thread.start()
            try:
                extra = {"window_only": True} if self.pointer_window_only and self.pointer_app else {}
                ok, how = await asyncio.to_thread(self.hand.pointer, instruction, timeout_s, end, stop,
                                                  *([self.pointer_app] if self.pointer_app else []), **extra)  # fmt: skip
            finally:
                stop.set()
                self.bus.emit("cursor", action="idle")
                try:
                    self.focus = self.desktop.mouse_position()  # the VLA moved the real pointer: caption goes there
                except Exception:  # noqa: BLE001
                    pass
            if self.stopped.is_set():
                raise StepFailed("stopped")
            if timed_out.is_set():
                raise StepFailed(f"the vision hand did not finish within {timeout_s + HAND_GRACE_S:g} s (Dexter-1 server too slow?)")
            if self.pointer_interrupted.is_set() and attempt == 0 and self.user_mouse is not None:
                await self._wait_user_idle()  # the user grabbed the mouse; replay once they let go
                continue
            if not ok:
                raise StepFailed(f"vision hand: {how}")
            return f"vision hand: {how}"
        raise StepFailed("interrupted by the user's mouse twice")

    # -- actions

    async def do_open_app(self, a: dict) -> str:
        via_spotlight = self.settings.app_launch == "spotlight"
        app = await asyncio.to_thread(self.desktop.open_app, a["app"], self.settings.pace.app_wait_s, via_spotlight)
        self.elements = []
        return f"{app.name} is in front" if app is not None else "opened"

    async def do_spotlight(self, a: dict) -> str:
        # live (while the user is still talking): Spotlight opens once and shows the words so far; later words
        # replace them, and Enter waits for the final request (a second shortcut would close Spotlight again)
        open_now = self.spotlight_live
        probe = getattr(self.desktop, "keyboard_focus", None)
        if probe is not None:
            # what the screen says wins: Spotlight left open by the last request must not get the shortcut again
            # (it would close it, and the words would go to the app behind), and one the user closed must reopen
            with contextlib.suppress(Exception):
                focus = await asyncio.to_thread(probe)
                if focus and focus.get("app"):
                    open_now = focus["app"] == "Spotlight"
        if open_now and not a["query"]:
            self.spotlight_live = self.spotlight_live or bool(a.get("live"))
            return "Spotlight is open"  # already up: its shortcut would close it
        app = await asyncio.to_thread(self.desktop.spotlight, a["query"], a["enter"], self.settings.pace.type_chunk,
                                      self.settings.pace.app_wait_s, open_now)  # fmt: skip
        self.spotlight_live = bool(a.get("live")) and not a["enter"]
        self.elements = []
        if not a["query"]:
            return "Spotlight is open"
        return f"{app.name} is in front" if app is not None else "typed into Spotlight"

    async def do_focus_window(self, a: dict) -> str:
        detail = await asyncio.to_thread(self.desktop.focus_window, a.get("title"), a.get("app"))
        self.elements = []
        return f"in front: {detail}"

    async def do_arrange_window(self, a: dict) -> str:
        detail = await asyncio.to_thread(self.desktop.arrange_window, a.get("title"), a.get("app"), a["display"],
                                         a["position"])  # fmt: skip
        self.elements = []
        return detail

    async def do_play(self, a: dict) -> str:
        if self.player is None:
            raise StepFailed("no game loop available")
        detail = await self.player(a["goal"], a["seconds"], a["keys"], self.stopped)
        self.elements = []
        return detail

    async def do_game(self, a: dict) -> str:
        """The game hand (opendive/game_hand.py): the Open-P2P policy plays the app in front from its live frames
        until the time is up, the user takes the mouse or keyboard, Esc, or another app comes to the front."""
        from opendive import game_hand

        self.pointer_interrupted.clear()
        self.bus.emit("cursor", action="idle")  # the real pointer is the game's: no overlay pointer chasing it
        try:
            report = await asyncio.to_thread(game_hand.play, a["seconds"], self.stopped, desktop=self.desktop,
                                             hand=self.hand, user_mouse=self.user_mouse,
                                             interrupted=self.pointer_interrupted if self.user_mouse else None)  # fmt: skip
        except game_hand.GameHandUnavailable as error:
            raise StepFailed(f"game hand: {error}") from error
        self.elements = []
        if self.stopped.is_set():
            raise StepFailed("stopped")
        if report.steps == 0:
            raise StepFailed(f"the game hand did not play: {report.reason}" + (f" ({report.error})" if report.error else ""))
        if report.reason.startswith("time is up"):
            # the game still holds the pointer (pointer lock): free it, so the user is not left without a cursor.
            # Esc pauses a game and releases its pointer; a browser asks for it twice. Not when the user took over.
            browser, freed = False, True
            with contextlib.suppress(Exception):
                front = await asyncio.to_thread(self.desktop.frontmost_app)
                browser = front is not None and game_hand.page_area(front.pid) is not None
            try:
                for _ in range(2 if browser else 1):
                    await asyncio.to_thread(self.desktop.press_keys, ["escape"])
                    await asyncio.sleep(0.15)
            except Exception:  # noqa: BLE001 - freeing the pointer is a courtesy, never a failure of the game
                freed = False
            return report.summary() + ("; then Esc to pause the game and give the pointer back" if freed else "")
        return report.summary()

    async def do_drag(self, a: dict) -> str:
        if "spath" in a:
            if self.points_per_pixel is None:
                raise StepFailed("no screenshot to map spath from; use path in screen points")
            self._still_where_seen(a)
            sx, sy = self.points_per_pixel
            points = [(x * sx, y * sy) for x, y in a["spath"]]
        else:
            points = [(x, y) for x, y in a["path"]]
        await asyncio.to_thread(self._in_planned_app, *points[0])
        points, straightened = _straighten(points)
        self._cursor(*points[0], "click")
        await asyncio.to_thread(self.desktop.drag, points, a["seconds"], a["keys"])
        self.elements = []
        (x0, y0), (x1, y1) = points[0], points[-1]
        return (f"dragged from {round(x0)},{round(y0)} to {round(x1)},{round(y1)} points through {len(points)} points"
                + (" (made exactly straight)" if straightened else ""))

    async def do_hold(self, a: dict) -> str:
        await asyncio.to_thread(self.desktop.hold_keys, a["keys"], a["seconds"], self.stopped)
        self.elements = []
        return "held"

    async def do_open_url(self, a: dict) -> str:
        browser = a.get("browser") or await asyncio.to_thread(self._browser_in_use)
        if browser:
            detail = await asyncio.to_thread(self.desktop.open_url, a["url"], 4.0, browser)
        else:
            detail = await asyncio.to_thread(self.desktop.open_url, a["url"])
        self.elements = []
        return detail or "opened"

    def _browser_in_use(self) -> str | None:
        """The browser the user is working in (in front, or the app Pip last worked in), so a page opens there and not
        in the system's default browser: Pip once left Safari for Dia mid-task."""
        browsers = getattr(self.desktop, "web_browsers", None)
        if browsers is None:
            return None
        with contextlib.suppress(Exception):
            known = browsers()
            front = self.desktop.frontmost_app()
            for name in (front.name if front is not None else None, self.work_app):
                if name and _normalize(name) in known:
                    return name
        return None

    async def do_quit_app(self, a: dict) -> str:
        detail = await asyncio.to_thread(self.desktop.quit_app, a["app"])
        self.elements = []
        return detail

    async def do_press(self, a: dict) -> str:
        # the accessibility tree first; when it has nothing at once, the screen's text is read while it is still
        # watched (an app without a tree, like Blender or a game, waited the whole lookup time for nothing first)
        lookup = asyncio.create_task(self._find(a["target"], a.get("role")))
        await asyncio.wait({lookup}, timeout=0.15)
        text_read = not lookup.done()
        if text_read:
            seen = await asyncio.to_thread(self._text_target, a)
            if seen is not None and not (lookup.done() and lookup.result() is not None):
                lookup.cancel()
                self.elements = []
                return await asyncio.to_thread(self._click_text, a, *seen)
        element = await lookup
        if element is not None and element.center is not None:
            x, y = element.center
            before = self._screen_mark(element)  # before Pip's own cursor flies in: it must not count as a change
            self._cursor(x, y, "click")
            real_click = getattr(self.desktop, "prefers_real_click", lambda e: False)
            value_of = getattr(self.desktop, "current_value", None)
            value_before = None
            with contextlib.suppress(Exception):
                value_before = await asyncio.to_thread(value_of, element) if value_of is not None else None
            if element.short_role in TOGGLE_ROLES and str(value_before) in ("1", "True", "true") \
                    and a["target"].casefold() not in self.refused_targets:  # fmt: skip
                # already on: a press turns it off. Pressed again to "use" a mode it undid it (Create images went
                # off and the prompt became a web search). Refused once; pressed again, it is meant
                self.refused_targets.add(a["target"].casefold())
                raise StepFailed(f'{element.short_role} "{element.label}" is already on: pressing it turns it off, so '
                                 "it was not pressed. To use it, act inside it (type into its field). Press it again "
                                 "only to turn it off")  # fmt: skip
            if a["count"] == 1 and not await asyncio.to_thread(real_click, element) \
                    and await asyncio.to_thread(self.desktop.press, element):  # fmt: skip
                self.elements = []
                pressed = f'pressed {element.short_role} "{element.label}" via accessibility'
                if element.short_role in TOGGLE_ROLES or value_before is not None:
                    # a checkbox, a switch: pressing it again would undo it. Its own value tells whether it took
                    # (a ticked reminder's circle is too small a change on screen to judge by pixels)
                    value_after = None
                    with contextlib.suppress(Exception):
                        await asyncio.sleep(0.05)
                        value_after = await asyncio.to_thread(value_of, element) if value_of is not None else None
                    if element.short_role in TOGGLE_ROLES:
                        changed = value_after is not None and value_after != value_before
                        return pressed + (f" (now {value_after})" if changed else "")
                if before is None or await self._screen_changed(before):
                    return pressed
                # one step, one physical action: a second click (to make sure) undid toggles and pressed already
                # selected rows twice. Say what was seen and let the next look decide
                return (f"{pressed}, but nothing visible changed: if it was not the control the user meant, find that "
                        "in the screenshot and click it there (sx/sy)")
            await asyncio.to_thread(self.desktop.click, x, y, "left", a["count"])
            self.elements = []
            return f'clicked {element.short_role} "{element.label}" at {round(x)},{round(y)}'
        if element is not None and await asyncio.to_thread(self.desktop.press, element):
            self.elements = []
            return f'pressed {element.short_role} "{element.label}" via accessibility'
        seen = None if text_read else await asyncio.to_thread(self._text_target, a)
        if seen is not None:
            self.elements = []
            return await asyncio.to_thread(self._click_text, a, *seen)
        if self.hand is not None:
            instruction = a.get("fallback") or f'Click the "{a["target"]}" {a.get("role") or "button"}'
            detail = await self._pointer(instruction, 12.0, "release")
            self.elements = []
            return f"not in the accessibility tree; {detail}"
        raise StepFailed(f'no element labelled "{a["target"]}" and no vision hand')

    def _screen_mark(self, element=None):
        """The newest live frame, to tell whether a step changed anything: the whole screen coarsely, and the area
        around the element at full resolution (a ticked box or a focus ring is too small for the coarse grid).
        None without frames."""
        if self.hand is None or not hasattr(self.hand, "frame_pixels"):
            return None
        with contextlib.suppress(Exception):
            frame = self.hand.frame_pixels()
            if frame is not None:
                area = None
                if element is not None and element.center is not None:
                    cx, cy = frame.to_pixels(*element.center)
                    rx, ry = frame.to_pixels(element.center[0] + NEAR_PT, element.center[1] + NEAR_PT)
                    half_w, half_h = max(4, int(rx - cx)), max(4, int(ry - cy))
                    area = (max(0, int(cy) - half_h), max(0, int(cx) - half_w), int(cy) + half_h, int(cx) + half_w)
                near = frame.pixels[area[0]:area[2], area[1]:area[3], :3].astype("int16") if area else None
                return frame.number, frame.pixels[::16, ::16, :3].astype("int16"), area, near
        return None

    async def _screen_changed(self, mark, timeout_s: float = PRESS_EFFECT_S) -> bool:
        """Did the screen change after a step (a new frame differing in more than a few spots: Pip's own cursor and
        a blinking caret are a few cells of the coarse grid)?"""
        number, before, area, near_before = mark
        deadline = time.monotonic() + timeout_s
        newer = 0
        while time.monotonic() < deadline:
            await asyncio.sleep(0.03)
            frame = self.hand.frame_pixels() if self.hand is not None else None
            if frame is None:
                return True  # cannot tell: as before, trust the press
            if frame.number == number:
                continue
            newer += 1
            now = frame.pixels[::16, ::16, :3].astype("int16")
            if now.shape != before.shape:
                return True
            if area is not None and near_before is not None and near_before.size:
                near_now = frame.pixels[area[0]:area[2], area[1]:area[3], :3].astype("int16")
                if near_now.shape == near_before.shape and (abs(near_now - near_before).max(axis=2) > 24).mean() > 0.01:
                    log.info("press effect: the area around the element changed")
                    return True
            diff = abs(now - before).max(axis=2) > 24
            changed = diff.mean()
            if changed > 0.003:
                rows, cols = diff.nonzero()
                log.info("press effect: %.1f%% of the screen changed after %d ms (rows %d-%d, cols %d-%d of %dx%d)",
                         changed * 100, (time.monotonic() - deadline + timeout_s) * 1000, rows.min(), rows.max(),
                         cols.min(), cols.max(), diff.shape[0], diff.shape[1])  # fmt: skip
                return True
        if newer < 2:
            # no fresh frame to judge by (the capture slows down when the screen is still): as before, trust it
            log.info("press effect: no new frames in %d ms, taken as done", timeout_s * 1000)
            return True
        log.info("press effect: nothing changed in %d ms (%d new frames)", timeout_s * 1000, newer)
        return False

    def read_ahead(self) -> None:
        """Read the front window's text in the background (a window drawn without accessibility): a press by the
        words the user says then finds them at once instead of reading for ~0.8 s."""
        if not TEXT_FINDER or self.hand is None or not hasattr(self.hand, "frame_pixels"):
            return
        with contextlib.suppress(Exception):
            where = self._text_region()
            frame = self.hand.frame_pixels() if where is not None else None
            if frame is not None:
                from opendive import text_finder

                started = time.monotonic()
                text_finder.read_ahead(frame, where[1])
                log.info("read the window's text ahead in %d ms", (time.monotonic() - started) * 1000)

    def _text_region(self) -> tuple[str, tuple[float, float, float, float]] | None:
        """The app this step acts in and its front window (left, top, right, bottom in points), for reading text."""
        app = self.step_app
        if app is None:
            front = self.desktop.frontmost_app()
            app = front.name if front is not None else None
        if not app or app in SELF_APP_NAMES:
            return None
        for window in _windows_with_layers():  # front to back
            if window["owner"] == app and window["layer"] == 0 and window["w"] > 80 and window["h"] > 80:
                return app, (window["x"], window["y"], window["x"] + window["w"], window["y"] + window["h"])
        return None

    def _text_matches(self, target: str, whole_line_only: bool):
        """Where target's words show in the step app's front window: (frame, (app, window), matches), or None when
        there is no frame or no window to read."""
        if not TEXT_FINDER or self.hand is None or not hasattr(self.hand, "frame_pixels"):
            log.info("text search: no live frames to read")
            return None
        where = self._text_region()
        frame = self.hand.frame_pixels() if where is not None else None
        if frame is None:
            log.info("text search: %s", "no window of the step's app" if where is None else "no frame")
            return None
        from opendive import text_finder

        started = time.monotonic()
        matches = text_finder.find_on_screen(frame, target, where[1], whole_line_only)
        log.info("text search: %d match(es) in a %dx%d px frame (window %s) in %d ms", len(matches),
                 frame.pixels.shape[1], frame.pixels.shape[0], tuple(round(v) for v in where[1]),
                 (time.monotonic() - started) * 1000)  # fmt: skip
        return frame, where, matches

    def _press_by_text(self, a: dict) -> str | None:
        """Press a label that is not in the accessibility tree but is shown on screen (Blender, games, canvases):
        read the app's window and click the words, if they show in exactly one place and nothing covers them."""
        seen = self._text_target(a)
        return self._click_text(a, *seen) if seen is not None else None

    def _text_target(self, a: dict) -> tuple[float, float, str] | None:
        """Where the label shows on screen (points) and how it reads, if in exactly one place and not covered."""
        try:
            found = self._text_matches(a["target"], whole_line_only=False)
        except Exception:  # noqa: BLE001 - reading text is a shortcut; the vision hand is the fallback
            log.warning("reading the screen's text failed", exc_info=True)
            return None
        if not found:
            return None
        frame, (app, _), matches = found
        if len(matches) != 1:
            if matches:
                log.info('"%s" shows in %d places on screen: the vision hand decides', privacy.shown(a["target"], 60),
                         len(matches))  # fmt: skip
            return None
        x, y = frame.to_points(*matches[0].center)
        top = _top_window_at(_windows_with_layers(), x, y, self.desktop.main_display_size())
        if top is None or top["owner"] != app:  # what is under the words must be the app's own window
            log.info("text search: the words are under %s, not %s: not clicked", top and top["owner"], app)
            return None
        return x, y, matches[0].text

    def _click_text(self, a: dict, x: float, y: float, text: str) -> str:
        self._cursor(x, y, "click")
        self.desktop.click(x, y, "left", a.get("count", 1))
        return f'clicked "{text}" at {round(x)},{round(y)} (read on screen: not in the accessibility tree)'

    async def do_wait_for(self, a: dict) -> str:
        """Wait for something the plan expects (a title, an element, an app in front) instead of a check round."""
        started = time.monotonic()
        deadline = started + a["timeout_s"]
        detail = "waiting"
        look, still_since = None, started
        while not self.stopped.is_set():
            met, detail = await asyncio.to_thread(self._condition, a)
            if met:
                self.elements = []
                return f"{detail} after {round((time.monotonic() - started) * 1000)} ms"
            now = time.monotonic()
            if now >= deadline:
                raise StepFailed(f"still not there after {a['timeout_s']:g} s: {detail}")
            # a screen that has stopped changing will not bring it: say so now rather than at the deadline (a wait
            # for a "Play" button that a finished page never showed held the user up for 15 s)
            seen = await asyncio.to_thread(self._screen_look)
            if seen is None or look is None or not _looks_same(look, seen):
                look, still_since = seen, now
            elif now - still_since >= WAIT_STILL_S:
                raise StepFailed(f"not there, and the screen has not changed for {WAIT_STILL_S:g} s: {detail}")
            await asyncio.sleep(0.06)
        raise StepFailed("stopped")

    def _condition(self, a: dict) -> tuple[bool, str]:
        def norm(text: str | None) -> str:
            return " ".join((text or "").lower().split())

        front = self.desktop.frontmost_app()
        if a.get("app") and (front is None or norm(a["app"]) not in norm(front.name)):
            return False, f"{front.name if front else 'nothing'} is in front"
        if a.get("title"):
            title = self.desktop.window_title(front.pid) if front is not None else ""
            if norm(a["title"]) not in norm(title):
                # a panel or a second window of the app counts too (TextEdit's Fonts panel is not its front window)
                others = []
                with contextlib.suppress(Exception):
                    others = [w.title for w in getattr(self.desktop, "list_windows", lambda: [])()
                              if front is not None and w.app == front.name and w.on_screen]  # fmt: skip
                if not any(norm(a["title"]) in norm(t) for t in others):
                    return False, f'the window is "{title}"'
        if a.get("element") or a.get("gone"):
            elements = self.desktop.snapshot(front.pid) if front is not None else []
            if a.get("element") and self.desktop.find(a["element"], a.get("role"), elements) is None \
                    and not self._text_shows(a["element"]):  # fmt: skip
                return False, f'no "{a["element"]}" yet'
            if a.get("gone") and (self.desktop.find(a["gone"], a.get("role"), elements) is not None
                                  or self._text_shows(a["gone"])):  # fmt: skip
                return False, f'"{a["gone"]}" is still there'
        return True, "there"

    def _text_shows(self, label: str) -> bool:
        """Whether a line of the step app's window reads exactly `label` (for apps without an accessibility tree)."""
        try:
            found = self._text_matches(label, whole_line_only=True)
        except Exception:  # noqa: BLE001
            return False
        return bool(found and found[2])

    async def do_pointer(self, a: dict) -> str:
        self.pointer_app = None if a.get("outside") else self.step_app  # presses stay in the planned app
        if a.get("repeat_s"):
            return await self._pointer_repeat(a)
        detail = await self._pointer(a["instruction"], a["timeout_s"], a["end"])
        self.elements = []
        return detail

    async def _pointer_repeat(self, a: dict) -> str:
        """Play one instruction again and again, each time from a fresh look at the live screen, until repeat_s is
        up, the "until" condition is met, or the hand finds nothing to do twice in a row."""
        started = time.monotonic()
        deadline = started + a["repeat_s"]
        until = a.get("until")
        done, misses, why = 0, 0, "time is up"
        unchanged = 0  # presses in a row after which the screen looked the same
        self.repeat_ms = []
        self.reflex_clicks = 0
        while not self.stopped.is_set():
            if until:
                met, _ = await asyncio.to_thread(self._condition, until)
                if met:
                    why = "the end condition is met"
                    break
            left = deadline - time.monotonic()
            if left <= 0.3:
                break
            if self.step_app is not None and self.pointer_app is not None:
                front = await asyncio.to_thread(self.desktop.frontmost_app)
                if front is not None and front.name != self.pointer_app and front.name not in SELF_APP_NAMES:
                    why = f"{front.name} came to the front"
                    break
            begun = time.monotonic()
            recorder = self._reflex_recorder(a)
            before = await asyncio.to_thread(self._screen_look)
            try:
                if recorder is not None:
                    with recorder:
                        await self._pointer(a["instruction"], min(REPEAT_STEP_TIMEOUT_S, max(1.0, left)), a["end"])
                else:
                    await self._pointer(a["instruction"], min(REPEAT_STEP_TIMEOUT_S, max(1.0, left)), a["end"])
                done, misses = done + 1, 0
                if self.settings.pace.settle_s:  # as after any step: the next look must see what this click did
                    await self._settle(self.settings.pace.settle_s)
                self.repeat_ms.append(round((time.monotonic() - begun) * 1000))
                after = await asyncio.to_thread(self._screen_look)
                unchanged = unchanged + 1 if before is not None and after is not None and _looks_same(before, after) else 0
                if unchanged >= 2:  # pressing where nothing happens, again and again: the hand is off target
                    why = "two presses in a row changed nothing on screen"
                    break
                if recorder is not None:  # the model found it once: now the reflex finds it again, click after click
                    clicks, reason = await self._reflex(recorder, deadline, until)
                    if clicks:
                        unchanged = 0
                    done += len(clicks)
                    self.repeat_ms.extend(clicks)
                    self.reflex_clicks += len(clicks)
                    if not reason.startswith(("lost the target", "time to look again", "no target learned", "time is up")):
                        why = reason
                        break
            except StepFailed as failure:
                if str(failure) == "stopped" or "is in front" in str(failure) or "interrupted" in str(failure):
                    raise
                misses += 1
                if misses >= 2:
                    why = f"twice nothing to do ({failure})"
                    break
        await asyncio.to_thread(self._stop_reflex_stream)
        if self.stopped.is_set():
            raise StepFailed("stopped")
        self.elements = []
        if done == 0:
            raise StepFailed(f"vision hand: not once in {time.monotonic() - started:.1f} s; {why}")
        reflexes = f" ({self.reflex_clicks} of them by reflex)" if self.reflex_clicks else ""
        return f"vision hand: {done} times{reflexes} in {time.monotonic() - started:.1f} s; stopped because {why}"

    def _stop_reflex_stream(self) -> None:
        stream, self._reflex_stream = self._reflex_stream, None
        if stream is not None:
            stream.stop()
        reader, self._frame_reader = self._frame_reader, None
        if reader is not None:
            reader.close()

    def _reflex_recorder(self, a: dict):
        """A frame recorder for the next gesture when the reflex may take over the repeats: Fast or Balanced pace,
        a plain click gesture in the planned app, and a live stream with raw frames."""
        if not REFLEX or a["end"] != "release" or self.pointer_app is None or self.hand is None:
            return None
        if self.settings.action_speed.value == "deliberate" or not hasattr(self.hand, "frame_pixels"):
            return None
        from opendive import reflex

        return reflex.Recorder(self.hand.frame_pixels)

    async def _reflex(self, recorder, deadline: float, until: dict | None) -> tuple[list[float], str]:
        """Learn what the vision hand just clicked and click it again wherever it shows up, until it is lost."""
        from opendive import reflex
        from opendive.vla import on_screen_windows

        final = await asyncio.to_thread(self.hand.frame_pixels)
        if final is None:
            return [], "no target learned"
        press = self.hand.last_press() if hasattr(self.hand, "last_press") else None
        if press is not None and press[0] >= recorder.started:
            _, x, y = press  # where and when the vision hand pressed
            before = recorder.frame_before(press[0]) or recorder.look_before(final, x, y)
        else:
            x, y = await asyncio.to_thread(self.desktop.mouse_position)
            before = recorder.look_before(final, x, y)
        px, py = before.to_pixels(x, y)
        learned_at = time.monotonic()
        target = await asyncio.to_thread(reflex.learn, before.pixels, px, py)
        if os.environ.get("OPENDIVE_REFLEX_DEBUG") == "1":  # what it learned from: the frame around the press
            with contextlib.suppress(Exception):
                from pathlib import Path

                from PIL import Image

                folder = Path.home() / "Library/Logs/OPENDIVE/frames"
                privacy.prune(folder)  # debug pictures of the screen: only the newest stay
                crop = before.pixels[max(0, int(py) - 60):int(py) + 60, max(0, int(px) - 60):int(px) + 60, 2::-1]
                Image.fromarray(crop.copy()).save(folder / f"reflex_{int(time.time() * 1000) % 10**8}_{target.width if target else 0}.png")
        if target is None:
            return [], "no target learned"
        app = self.pointer_app
        state: dict = {"windows": [], "seen": 0.0, "reason": None}

        def windows() -> list[dict]:
            if time.monotonic() - state["seen"] > 0.3:
                state["windows"], state["seen"] = on_screen_windows(), time.monotonic()
            return state["windows"]

        own = next((w for w in windows() if w["owner"] == app and w["w"] > 80 and w["h"] > 80), None)
        region = (own["x"], own["y"], own["x"] + own["w"], own["y"] + own["h"]) if own else None

        # The slower checks (the app in front, the step's end condition) run on their own thread and leave a reason:
        # on the reflex's thread each one could hold a frame past its click (Fable's review of the click logs).
        def watch_checks() -> None:
            while not watch.done.wait(0.25):
                with contextlib.suppress(Exception):
                    front = self.desktop.frontmost_app()  # None (a moment the system could not say) is not a change
                    if front is not None and front.name != app and front.name not in SELF_APP_NAMES:
                        state["reason"] = f"{front.name} came to the front"
                        return
                    if until and self._condition(until)[0]:
                        state["reason"] = "the end condition is met"
                        return

        def check() -> str | None:
            if self.stopped.is_set():
                return "stopped"
            if self.user_mouse is not None and self.pointer_interrupted.is_set():
                return "interrupted by the user's mouse"
            return state.get("reason")

        watch = _WindowWatch()
        known = {w["id"] for w in watch.windows}
        threading.Thread(target=watch_checks, daemon=True).start()  # stops with the window watch (watch.done)
        front_now = await asyncio.to_thread(self.desktop.frontmost_app)
        app_pid = getattr(front_now, "pid", None) if front_now is not None and front_now.name == app else None

        def click(cx: float, cy: float) -> None:
            # as the vision hand's guard: only into the planned app. The point must be in the app's window (the search
            # region), no other ordinary window may be over it, and no window that appeared since the reflex began.
            # The window list is refreshed in the background (a listing costs ~20 ms); the target itself was seen at
            # this point in a frame a few ms old, so nothing covered it then.
            for window in watch.windows:  # front to back
                if window["owner"] in SELF_APP_NAMES or window["alpha"] <= 0.01 or not _inside(window, cx, cy):
                    continue
                if window["owner"] == app and window["layer"] == 0:
                    break
                if window["layer"] == 0 or window["id"] not in known:
                    raise reflex.Refused(f"the click would land in {window['owner']}, outside {app}")
            if REFLEX_CLICK != "full" and hasattr(self.desktop, "quick_click"):
                self.desktop.quick_click(cx, cy, REFLEX_CLICK, app_pid)
            else:
                self.desktop.click(cx, cy, "left", 1)
            self.focus = (cx, cy)  # no overlay pointer per reflex click: at ~30 clicks a second it trailed the real
            # pointer and redrew the full-screen overlay for nothing; the real pointer shows where it clicks

        frames = self.hand.frame_pixels
        if REFLEX_SHM and self._frame_reader is None:  # frames from the capture child through shared memory
            with contextlib.suppress(Exception):
                from opendive import frame_share

                width, height = await asyncio.to_thread(self.desktop.main_display_size)
                self._frame_reader = frame_share.Reader(frame_share.name_for(os.getpid()), (0.0, 0.0, width, height))
                first = await asyncio.to_thread(self._frame_reader.next, 0.3)  # the child starts writing on request
                if first is None or first.pixels.shape[:2] != final.pixels.shape[:2]:
                    self._frame_reader.close()
                    self._frame_reader = None
        if self._frame_reader is not None:
            frames = self._frame_reader.next
            if region is not None:  # the writer copies just the app's window (frames are in points here: 1x)
                with contextlib.suppress(Exception):
                    (l, t), (r, b) = final.to_pixels(region[0], region[1]), final.to_pixels(region[2], region[3])
                    self._frame_reader.look_at((l - 4, t - 4, r + 4, b + 4))
        if REFLEX_STREAM and region is not None:  # frames of just the app's window, by event, in this process
            if self._reflex_stream is None or self._reflex_stream.region != _rounded(region):
                await asyncio.to_thread(self._stop_reflex_stream)
                with contextlib.suppress(Exception):
                    from opendive.reflex_capture import RegionStream

                    width, height = await asyncio.to_thread(self.desktop.main_display_size)
                    box = (region[0], region[1], region[2] - region[0], region[3] - region[1])
                    self._reflex_stream = await asyncio.to_thread(RegionStream, box, (0.0, 0.0, width, height))
            if self._reflex_stream is not None:
                frames = self._reflex_stream.next
        in_child = (REFLEX_CHILD and self._frame_reader is not None and self._frame_reader.runs_jobs()
                    and self._child_clicks_are_ours())  # fmt: skip
        self.pointer_interrupted.clear()
        self.bus.emit("cursor", action="idle")  # hide Pip's pointer while the reflex clicks (see click above)
        try:
            if in_child:
                clicks, reason = await asyncio.to_thread(self._reflex_in_child, target, final, region, deadline, check,
                                                         watch, known, app, app_pid)  # fmt: skip
            else:
                clicks, reason = await asyncio.to_thread(reflex.run, frames, click, target, final, deadline, check,
                                                         region)  # fmt: skip
        finally:
            watch.stop()
        stats = {k: (sorted(v)[len(v) // 2] if v else None) for k, v in reflex.STATS.items() if k != "clicks"}
        if os.environ.get("OPENDIVE_REFLEX_DEBUG") == "1":  # every click's times, to line up with a test's own log
            with contextlib.suppress(Exception):
                from pathlib import Path

                log_file = Path.home() / "Library/Logs/OPENDIVE/reflex-clicks.jsonl"
                with log_file.open("a") as out:
                    out.write(json.dumps(reflex.STATS.get("clicks", [])) + "\n")
        log.info("reflex timings (median ms)%s: %s", " in the capture child" if in_child else "", stats)
        if not clicks and os.environ.get("OPENDIVE_REFLEX_DEBUG") == "1":  # what the hand had pressed on, whole
            with contextlib.suppress(Exception):
                from pathlib import Path

                from PIL import Image

                folder = Path.home() / "Library/Logs/OPENDIVE/frames"
                privacy.prune(folder)  # debug pictures of the screen: only the newest stay
                image = Image.fromarray(before.pixels[::2, ::2, 2::-1].copy())
                image.save(folder / f"reflex_lost_{int(time.time() * 1000) % 10**8}.jpg", quality=80)
        restarts = 0
        with contextlib.suppress(Exception):
            restarts = len(self.hand.session.capture_restarts())
        log.info("reflex: %d clicks, %s (target %dx%d px, %s, frame %s, press %s; learned from a frame %.0f ms before "
                 "the press, the newest was %.0f ms old; %d capture restarts)", len(clicks), reason, target.width,
                 target.height, "flat" if target.flat else "box", before.pixels.shape, press,
                 ((press[0] if press else time.monotonic()) - before.at) * 1000, (learned_at - final.at) * 1000,
                 restarts)  # fmt: skip
        return clicks, reason

    def _child_clicks_are_ours(self) -> bool:
        """The user-mouse watch takes events from other processes for the user's hand: it must know the capture
        child's pid before the child clicks, or the first click would stop the reflex as the user's."""
        mouse = self.user_mouse
        if mouse is None or getattr(mouse, "watch", None) is None:
            return True  # no watch: nothing to take them for the user's
        pid = self._frame_reader.child_pid()
        mouse.own(pid)
        return mouse.owns(pid)

    def _reflex_in_child(self, target, final, region, until: float, check, watch, known: set, app: str,
                         app_pid: int | None) -> tuple[list[float], str]:  # fmt: skip
        """The reflex as a job for the capture child: this side keeps the guard current (where clicks may not land,
        from the window watch), stops the job on the same checks as the in-process loop, and reads the click log."""
        from opendive import reflex

        reader = self._frame_reader
        started = time.monotonic()
        deadline = min(until, started + reflex.VERIFY_S)
        height, width = final.pixels.shape[:2]
        bounds = (0.0, 0.0, float(width), float(height))
        if region is not None:
            (l, t), (r, b) = final.to_pixels(region[0], region[1]), final.to_pixels(region[2], region[3])
            bounds = (l, t, r, b)
        windows = watch.windows
        reader.block(_blocked_rects(windows, app, known))
        job = reader.arm(target, bounds, final.display, deadline, app_pid, REFLEX_CLICK, reflex.LOST_S,
                         reflex.ANSWER_WAIT_S)  # fmt: skip
        reason, count, last_change = None, 0, started
        try:
            while reason is None:
                time.sleep(0.002)
                reason = check()
                if reason:
                    break
                if watch.windows is not windows:  # the watch saw the window list change
                    windows = watch.windows
                    reader.block(_blocked_rects(windows, app, known))
                clicks, why, taken = reader.job_state(job)
                now = time.monotonic()
                if why:
                    reason = "time to look again" if why == "time is up" and deadline < until else why
                elif clicks != count:
                    count, last_change = clicks, now
                elif now - last_change > reflex.LOST_S + 0.5:  # the child is not working on it
                    reason = "lost the target" if taken else "the capture child did not take the job"
                elif now > deadline + 0.5:
                    reason = "time is up"
        finally:
            reader.disarm()
            reader.block([])
        log_ = reader.clicks(reader.job_state(job)[0])
        gaps, previous = [], started
        for *_, clicked in log_:
            gaps.append(round((clicked - previous) * 1000, 1))
            previous = clicked
        reflex.STATS.clear()
        reflex.STATS.update(age=[round((got - captured) * 1000, 1) for captured, got, *_ in log_],
                            work=[round((clicked - got) * 1000, 1) for _, got, _, clicked, _ in log_],
                            find=[round((found - got) * 1000, 1) for _, got, found, *_ in log_],
                            find_copy=[round(copy_s * 1000, 2) for *_, copy_s in log_],
                            guard=[round((clicked - found) * 1000, 1) for _, _, found, clicked, _ in log_],
                            clicks=[(captured, got, clicked) for captured, got, _, clicked, _ in log_])  # fmt: skip
        return gaps, reason

    def _click_point(self, a: dict) -> tuple[float, float]:
        if "sx" in a:
            if self.points_per_pixel is None:
                raise StepFailed("no screenshot to map sx/sy from; use x/y in screen points")
            self._still_where_seen(a)
            return a["sx"] * self.points_per_pixel[0], a["sy"] * self.points_per_pixel[1]
        return a["x"], a["y"]

    def _screen_state(self, like: dict | None = None) -> dict | None:
        """The front app, its window title and frame (of the same app as `like` when Pip's own panel is in front)."""
        try:
            front = self.desktop.frontmost_app()
            if front is None:
                return None
            pid, name = front.pid, front.name
            if name in SELF_APP_NAMES and like is not None:
                pid, name = like["pid"], like["app"]  # the user answered on Pip's card: look at the app they were in
            frame = getattr(self.desktop, "window_frame", lambda p: None)(pid)
            return {"app": name, "pid": pid, "title": self.desktop.window_title(pid) or "",
                    "frame": tuple(round(v) for v in frame) if frame else None}  # fmt: skip
        except Exception:  # noqa: BLE001 - an unreadable screen never blocks an approved step
            return None

    @staticmethod
    def _changed_since(seen: dict | None, now: dict | None) -> str | None:
        if seen is None or now is None:
            return None
        if now["app"] != seen["app"]:
            return f"{now['app']} is in front, not {seen['app']}"
        if now["title"] != seen["title"]:
            return f'the window is now "{now["title"][:60]}", not "{seen["title"][:60]}"'
        if seen["frame"] and now["frame"] and max(abs(a - b) for a, b in zip(seen["frame"], now["frame"])) > STALE_WINDOW_PT:
            return "the window moved"
        return None

    def _still_where_seen(self, a: dict) -> None:
        """A pixel click is aimed from the screenshot: if the window it was planned on has moved or changed size since,
        the pixels point somewhere else now (Freefall and computah refuse such stale targets too)."""
        if a.get("outside") or self.planned_window is None or not hasattr(self.desktop, "window_frame"):
            return
        try:
            front = self.desktop.frontmost_app()
            now = self.desktop.window_frame(front.pid) if front is not None else None
        except Exception:  # noqa: BLE001 - a failed check never blocks the click
            return
        if now is None:
            return
        if max(abs(p - q) for p, q in zip(now, self.planned_window)) > STALE_WINDOW_PT:
            raise StepFailed("the window moved or changed size since the screenshot: nothing was clicked (look again)")

    async def do_click(self, a: dict) -> str:
        x, y = self._click_point(a)
        note = ""
        if y < MENU_BAR_PT and not a.get("outside"):
            await asyncio.to_thread(self._not_a_status_icon, x, y)
        elif not a.get("outside"):
            await asyncio.to_thread(self._in_planned_app, x, y)
        if a.get("target"):
            x, y, note = await asyncio.to_thread(self._checked_point, a["target"], x, y)
        at_600 = self.settings.pace.glide_600_s
        if at_600 > 0 and hasattr(self.desktop, "glide"):  # steerable, like Skydive's Balanced and Deliberate
            with contextlib.suppress(Exception):
                x0, y0 = await asyncio.to_thread(self.desktop.mouse_position)
                seconds = glide_seconds(((x - x0) ** 2 + (y - y0) ** 2) ** 0.5, at_600)
                self.bus.emit("cursor", action="follow")  # Pip's pointer rides on the real one while it glides
                await asyncio.to_thread(self.desktop.glide, x, y, seconds)
        self._cursor(x, y, "click")
        await asyncio.to_thread(self.desktop.click, x, y, a["button"], a["count"])
        self.elements = []
        return f"clicked at {round(x)},{round(y)} points{note}"

    def _in_planned_app(self, x: float, y: float) -> None:
        """A pixel click must land in the app it was planned for: one aimed at TextEdit's print sheet hit the Claude
        window beside it, closed the dialog and brought Claude forward (the reflex and the vision hand had this
        guard; plain clicks did not)."""
        app_at = getattr(self.desktop, "app_at", None)
        if app_at is None:
            return
        try:
            owner = app_at(x, y)
            front = self.desktop.frontmost_app()
        except Exception:  # noqa: BLE001 - a failed check never blocks the click
            return
        if owner and front is not None and owner != front.name and owner not in SELF_APP_NAMES:
            raise StepFailed(f"the point {round(x)},{round(y)} is on {owner}, not {front.name}: nothing was clicked; "
                             "look again")  # fmt: skip

    def _not_a_status_icon(self, x: float, y: float) -> None:
        """A click in the menu bar on an icon that is not the front app's (input source, Wi-Fi, sound, Control Center)
        changes the Mac's settings: refused unless the step says the user asked ("outside": true). A planner once
        switched the keyboard layout from there because typing seemed not to arrive."""
        app_at = getattr(self.desktop, "app_at", None)
        if app_at is None:
            return
        try:
            owner = app_at(x, y)
            front = self.desktop.frontmost_app()
        except Exception:  # noqa: BLE001
            return
        if owner and front is not None and owner != front.name and owner not in SELF_APP_NAMES:
            raise StepFailed(f"that is a menu bar icon of {owner} (a Mac setting), not {front.name}'s menu: nothing "
                             'was clicked. Only when the user asked about it: add "outside":true')  # fmt: skip

    def _checked_point(self, target: str, x: float, y: float) -> tuple[float, float, str]:
        """A click aimed from pixels, checked against what it should hit (Rikinshah787's checked clicks): models name
        the right button but aim a few hundred points beside it. What is under the point (accessibility) must be
        the target; else the target nearby (accessibility, then text on screen) takes the click; else, if
        something else is plainly there, the click is refused once so the planner looks again."""
        def same(label: str | None) -> bool:
            a, b = " ".join((label or "").casefold().split()), " ".join(target.casefold().split())
            return bool(a and b) and (b in a or a in b)

        label_at = getattr(self.desktop, "label_at", None)
        under = None
        with contextlib.suppress(Exception):
            under = label_at(x, y) if label_at is not None else None
        if same(under):
            return x, y, ""
        near = [(e, ((e.center[0] - x) ** 2 + (e.center[1] - y) ** 2) ** 0.5) for e in self.elements
                if e.center is not None and same(e.label)]  # fmt: skip
        near = [(e, d) for e, d in near if d <= SNAP_PT]
        if near:
            element, distance = min(near, key=lambda pair: pair[1])
            cx, cy = element.center
            return cx, cy, f' (moved {round(distance)} pt onto "{element.label[:60]}")'
        with contextlib.suppress(Exception):
            found = self._text_matches(target, whole_line_only=False)
            if found:
                frame, _, matches = found
                points = [frame.to_points(*m.center) for m in matches]
                points = [(px, py) for px, py in points if ((px - x) ** 2 + (py - y) ** 2) ** 0.5 <= SNAP_PT]
                if len(points) == 1:
                    return points[0][0], points[0][1], f' (moved onto "{target[:60]}" read on screen)'
        if under and target.casefold() not in self.refused_targets:
            self.refused_targets.add(target.casefold())
            # a field shows what it holds ("16/12/2026"), not the name the plan gives it ("Start date"): two clicks
            # right on a date field were refused, the planner renamed the target each time and gave up. Saying how to
            # insist lets it click there; a click aimed at a button that hit the search field is still stopped once
            raise StepFailed(f'the point {round(x)},{round(y)} is on "{under[:80]}", not "{target[:80]}", and no '
                             f'"{target[:80]}" is within {SNAP_PT} pt: nothing was clicked. Look again; if that is the '
                             "place (a field shows its value, not its name), send the same click with the same target "
                             "again and it goes through")  # fmt: skip
        return x, y, ""  # nothing to check against (a canvas, a game), or the planner insisted after looking again

    async def _refuse_password_field(self) -> None:
        secure = getattr(self.desktop, "focused_is_secure", None)
        is_secure = False
        with contextlib.suppress(Exception):
            is_secure = bool(await asyncio.to_thread(secure)) if secure is not None else False
        if is_secure:
            raise StepFailed("the keyboard focus is in a password field: nothing was typed. Pip never types or pastes "
                             "into password fields; the user enters passwords themselves")  # fmt: skip

    async def do_type(self, a: dict) -> str:
        await self._refuse_password_field()
        pace = self.settings.pace
        if a.get("replace"):
            # words typed live while the user spoke: change only what Pip itself typed, by the difference (keep the
            # common start, erase the rest with backspace, type the new end). Selecting all first, as before, would
            # have wiped a whole note or document when the field was not a fresh one.
            old, wanted = self.live_typed, a["text"]
            if self.selected_all:
                # select all just came before: what is typed replaces the selection, so it is the whole text, not
                # the difference (that left only " of how it works" in a reminder)
                old = ""
            wanted = merge_live(old, wanted)
            keep = 0
            while keep < min(len(old), len(wanted)) and old[keep] == wanted[keep]:
                keep += 1
            for _ in range(len(old) - keep):
                await asyncio.to_thread(self.desktop.press_keys, ["backspace"])
            self.live_typed = wanted
            a = {**a, "text": wanted[keep:]}
            if not a["text"]:
                if a["enter"]:
                    await asyncio.to_thread(self.desktop.press_keys, ["enter"])
                self.elements = []
                return "the words were already typed while you spoke" + (" ; pressed Enter" if a["enter"] else "")
        takes = getattr(self.desktop, "focused_takes_text", None)
        field = None
        with contextlib.suppress(Exception):
            field = await asyncio.to_thread(takes) if takes is not None else None
        if field is False:
            # nothing in focus takes text: a popover or sheet that just opened may hold the one field the text is
            # for (Calendar's quick event). Focus it first; only with no such field is the text pasted blind
            lone = getattr(self.desktop, "lone_text_field", None)
            with contextlib.suppress(Exception):
                found = await asyncio.to_thread(lone) if lone is not None else None
                if found is not None and await asyncio.to_thread(self.desktop.press, found):
                    await asyncio.sleep(0.05)
                    field = await asyncio.to_thread(takes) if takes is not None else None
        if field is False and len(a["text"]) > 1:
            # no text field in focus: an app that draws its own (Blender's console) takes no typed characters, but a
            # paste lands. The planner once spent a minute (and switched the keyboard layout) finding that out.
            await asyncio.to_thread(self.desktop.paste_text, a["text"])
            if a["enter"]:
                await asyncio.to_thread(self.desktop.press_keys, ["enter"])
            self.elements = []
            return (f"pasted {len(a['text'])} characters" + (" and pressed Enter" if a["enter"] else "")
                    + " (no text field in focus takes typed characters here, so it was pasted)")  # fmt: skip
        await asyncio.to_thread(self.desktop.type_text, a["text"], pace.type_chunk, pace.type_gap_s)
        landed = await asyncio.to_thread(self._where_typed, a["text"])  # before Enter: a sent message clears its field
        if a["enter"]:
            await asyncio.to_thread(self.desktop.press_keys, ["enter"])
        self.elements = []
        return f"typed {len(a['text'])} characters" + (" and pressed Enter" if a["enter"] else "") + landed

    def _where_typed(self, text: str) -> str:
        """Where the typed text went, from the focused field (Rikinshah787 reports it too): without this the planner
        learned only that keys were sent, not that a field took them."""
        read = getattr(self.desktop, "focused_text", None)
        if read is None:
            return ""
        try:
            value = read()
        except Exception:  # noqa: BLE001
            return ""
        if value is None:
            return "; no text field in focus reports its text (a canvas, a web page or a game may still have it)"
        tail = text.strip()[-40:]

        def shows(current: str | None) -> bool:
            return bool(current) and (tail in current or " ".join(tail.split()) in " ".join(current.split()))

        if not tail or shows(value):
            return "; the focused field shows it"
        time.sleep(0.08)  # fields report their value a moment late (Safari's address bar, a web text editor)
        with contextlib.suppress(Exception):
            if shows(read()):
                return "; the focused field shows it"
        takes = getattr(self.desktop, "focused_takes_text", None)
        try:
            is_field = takes() if takes is not None else True
        except Exception:  # noqa: BLE001
            is_field = None
        if is_field is not True:  # not plainly a text field: no claim either way (a false alarm costs a whole round)
            return ""
        return "; the focused field does NOT show it: the caret was likely elsewhere - look before going on"

    async def do_paste(self, a: dict) -> str:
        await self._refuse_password_field()
        await asyncio.to_thread(self.desktop.paste_text, a["text"])
        read = getattr(self.desktop, "focused_text", None)
        unseen = ""
        with contextlib.suppress(Exception):
            if read is not None and await asyncio.to_thread(read) is None:
                unseen = " (no text field in focus reports it: look whether it took effect)"
        if a["enter"]:
            await asyncio.to_thread(self.desktop.press_keys, ["enter"])
        self.elements = []
        return f"pasted {len(a['text'])} characters" + (" and pressed Enter" if a["enter"] else "") + unseen

    async def do_key(self, a: dict) -> str:
        keys = {k.lower().replace("control", "ctrl").replace("option", "alt") for k in a["keys"]}
        if keys in ({"ctrl", "space"}, {"ctrl", "alt", "space"}) and not a.get("outside"):
            # macOS switches the keyboard layout with these: a planner that thought typing failed once did that,
            # and left the user typing in another script
            raise StepFailed("that shortcut switches the keyboard layout: not unless the user asked for it (paste "
                             "text that does not arrive)")  # fmt: skip
        await asyncio.to_thread(self.desktop.press_keys, a["keys"])
        self.selected_all = keys == {"cmd", "a"} or keys == {"command", "a"}
        self.elements = []
        return "pressed"

    async def do_menu(self, a: dict) -> str:
        await asyncio.to_thread(self.desktop.choose_menu, a["path"])
        self.elements = []
        return "chosen"

    async def do_scroll(self, a: dict) -> str:
        if a.get("until"):
            if self.hand is not None:
                return await self._pointer(f'Scroll {a["direction"]} until "{a["until"]}" is visible', 15.0, "status")
            log.info("no vision hand; plain scroll instead of scroll-until")
        # wheel lines go to whatever is under the pointer: put it on the part to scroll first. Without that a scroll
        # meant for a chat list went to the pane the pointer happened to be over.
        point, area = await self._scroll_place(a)
        if point is not None:
            await asyncio.to_thread(self.desktop.move, *point)
        front = await asyncio.to_thread(self.desktop.frontmost_app)
        app = front.name if front is not None else ""
        before = await asyncio.to_thread(self._crop, area, point)
        inverted = self.scroll_inverted.get(app, False)
        await asyncio.to_thread(self._wheel, a["direction"], a["amount"], inverted, point)
        self.elements = []
        if before is None:
            return "scrolled"
        await self._settle(0.4)
        after = await asyncio.to_thread(self._crop, area, point)
        vertical = a["direction"] in ("up", "down")
        moved = scroll_shift(before, after, vertical) if after is not None else None
        log.info("scroll at %s in %s: content moved %s px", point and tuple(round(v) for v in point),
                 area and tuple(round(v) for v in area), moved)  # fmt: skip
        if moved is None:
            return "scrolled"
        if moved == 0:
            return ("nothing moved: already at the end in that direction, or nothing scrolls there (give target or "
                    "x/y on the part to scroll)")  # fmt: skip
        wanted = -1 if a["direction"] in ("down", "right") else 1  # scrolling down moves the content up
        if (moved > 0) == (wanted > 0):
            return f"scrolled {a['direction']} ({abs(moved)} px)"
        # the app reads the wheel the other way round (natural scrolling applied to synthetic lines, as in Telegram):
        # undo and go the way asked, and remember it for this app
        self.scroll_inverted[app] = not inverted
        log.info("%s scrolls the other way round: corrected and remembered", app or "this app")
        await asyncio.to_thread(self._wheel, a["direction"], a["amount"] * 2, not inverted, point)
        return f"scrolled {a['direction']} (this app reads the wheel the other way round: corrected)"

    def _wheel(self, direction: str, amount: int, inverted: bool, point: tuple[float, float] | None) -> None:
        if point is None:
            self.desktop.scroll(direction, amount, inverted)
        else:
            self.desktop.scroll(direction, amount, inverted, at=point)

    async def _scroll_place(self, a: dict) -> tuple[tuple[float, float] | None, tuple | None]:
        """The point to scroll at and the scrolling part it is in (left, top, right, bottom points), from target, x/y
        or sx/sy; with none of them, the largest scrolling part of the front window. (None, None) when unknown: the
        wheel then goes where the pointer is."""
        point = None
        if a.get("target"):
            element = await self._find(a["target"], None)
            if element is not None and element.frame is not None:
                fx, fy, fw, fh = element.frame
                point = (fx + fw / 2, fy + fh / 2)
            else:
                raise StepFailed(f'nothing labelled "{a["target"]}" to scroll at; give x/y on the part to scroll')
        elif "sx" in a or "x" in a:
            point = self._click_point(a)
        front = await asyncio.to_thread(self.desktop.frontmost_app)
        areas_of = getattr(self.desktop, "scroll_areas", None)
        areas = []
        if front is not None and areas_of is not None and front.name not in SELF_APP_NAMES:
            with contextlib.suppress(Exception):
                areas = await asyncio.to_thread(areas_of, front.pid)
        if point is not None:
            inside = [r for r in areas if r[0] <= point[0] <= r[2] and r[1] <= point[1] <= r[3]]
            area = min(inside, key=lambda r: (r[2] - r[0]) * (r[3] - r[1])) if inside else None  # the innermost
            return point, area
        if not areas:
            return None, None
        area = max(areas, key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
        return ((area[0] + area[2]) / 2, (area[1] + area[3]) / 2), area

    def _crop(self, area: tuple | None, point: tuple[float, float] | None):
        """The live frame's pixels over `area` (or a box around `point`, or around the pointer), or None."""
        frames = getattr(self.hand, "frame_pixels", None) if self.hand is not None else None
        try:
            frame = frames() if frames is not None else None
        except Exception:  # noqa: BLE001
            return None
        if frame is None:
            return None
        if area is None:
            x, y = point if point is not None else self.desktop.mouse_position()
            area = (x - 250, y - 300, x + 250, y + 300)
        (x0, y0), (x1, y1) = frame.to_pixels(area[0], area[1]), frame.to_pixels(area[2], area[3])
        height, width = frame.pixels.shape[:2]
        x0, y0 = max(0, int(x0)), max(0, int(y0))
        x1, y1 = min(width, int(x1)), min(height, int(y1))
        if x1 - x0 < 40 or y1 - y0 < 40:
            return None
        return frame.pixels[y0:y1, x0:x1].copy()

    async def do_wait(self, a: dict) -> str:
        """Wait until the screen has settled, at most `seconds`. Planners put fixed waits after steps that are long
        done (2 s after code that ran at once: 10 s of dead time in one Blender run); the screen says when the thing
        waited for is over. A wait that sees the screen still for WAIT_SETTLED_S ends there."""
        started = time.monotonic()
        deadline = started + a["seconds"]
        look, still_since = None, started
        while time.monotonic() < deadline and not self.stopped.is_set():
            await asyncio.sleep(0.03)
            seen = await asyncio.to_thread(self._screen_look)
            now = time.monotonic()
            if seen is None:
                continue  # no live frames: the full wait
            if look is None or not _looks_same(look, seen):
                look, still_since = seen, now
            elif now - still_since >= WAIT_SETTLED_S:
                return f"the screen settled after {round((now - started) * 1000)} ms"
        return "waited"

    async def do_annotate(self, a: dict) -> str:
        rect = a.get("rect")
        if rect is None and a.get("srect") is not None:
            if self.points_per_pixel is None:
                raise StepFailed("no screenshot to map sx/sy from; use x/y in screen points")
            sx, sy = self.points_per_pixel
            rect = [a["srect"][0] * sx, a["srect"][1] * sy, a["srect"][2] * sx, a["srect"][3] * sy]
        if rect is None:
            element = await self._find(a["target"], None)
            if element is None or element.frame is None:
                raise StepFailed(f'nothing labelled "{a["target"]}" to point at; give x/y instead')
            rect = list(element.frame)
        annotation_id = a.get("id") or f"a{next(self.annotation_ids)}"
        drawing = {"shape": a["shape"], "rect": [round(v, 1) for v in rect], "text": a.get("text"),
                   "color": a.get("color", "coral"), "to": a.get("to")}  # fmt: skip
        self.drawings[annotation_id] = drawing  # same id = a new version of that drawing (edit in place)
        front = await asyncio.to_thread(self.desktop.frontmost_app)
        self.drawings_app = front.name if front is not None else None
        self.drawings_task = self.current_task
        self.focus = (rect[0] + rect[2] / 2, rect[1] + rect[3])
        self.bus.emit("annotate", id=annotation_id, **drawing)
        return f"drew {a['shape']} {annotation_id}"

    def _drawing_ids(self, a: dict) -> list[str]:
        if a.get("id"):
            ids = [a["id"]] if a["id"] in self.drawings or a["id"] in self.notes else []
        else:
            wanted = a["text"].lower()
            ids = [i for i, d in self.drawings.items() if wanted in (d.get("text") or "").lower()]
        if not ids:
            raise StepFailed(f'no drawing {a.get("id") or a.get("text")!r} on screen; see "Your drawings"')
        return ids

    async def do_erase(self, a: dict) -> str:
        ids = self._drawing_ids(a)
        for drawing_id in ids:
            self.drawings.pop(drawing_id, None)
            self.notes.pop(drawing_id, None)
            self.bus.emit("erase_annotation", id=drawing_id)
        return "erased " + ", ".join(ids)

    async def do_recolor(self, a: dict) -> str:
        ids = [i for i in self._drawing_ids(a) if i in self.drawings]
        for drawing_id in ids:
            self.drawings[drawing_id]["color"] = a["color"]
            self.bus.emit("annotate", id=drawing_id, **self.drawings[drawing_id])
        return f"recolored {', '.join(ids)} {a['color']}"

    async def do_when(self, a: dict) -> str:
        if self.watch_starter is None:
            raise StepFailed("background waits are not available here")
        self.watch_starter(a)
        return f"waiting in the background, then: {a['then']}"

    async def do_dictate(self, a: dict) -> str:
        if self.dictation_starter is None:
            raise StepFailed("dictation is not available here")
        self.dictation_starter(a.get("translate_to"), a.get("style"))
        return "dictation on: the user's next phrases are typed into the focused field"

    async def do_note(self, a: dict) -> str:
        note = {key: a[key] for key in ("title", "items", "done", "corner")}
        self.notes[a["id"]] = note
        self.bus.emit("note", id=a["id"], **note)
        return f'note {a["id"]}: {len(a["items"])} items, {len(a["done"])} done'

    async def do_clear_annotations(self, a: dict) -> str:
        self.drawings.clear()
        self.notes.clear()
        self.drawings_app = None
        self.bus.emit("clear_annotations")
        return "cleared drawings and notes"

    def clear_drawings_only(self) -> None:
        """Drawings sit on the screen in fixed places: once the user leaves that app they point at the wrong things."""
        if self.drawings:
            self.drawings.clear()
            self.bus.emit("clear_annotations", keep_notes=True)
        self.drawings_app = None

    def drawings_digest(self) -> list[str]:
        """What Pip has drawn and keeps on screen, so the planner can edit, recolor or erase one piece of it."""
        lines = []
        for drawing_id, d in self.drawings.items():
            x, y, w, h = d["rect"]
            text = f' text "{d["text"][:60]}"' if d.get("text") else ""
            lines.append(f'{d["shape"]} id "{drawing_id}" {d["color"]} @{round(x)},{round(y)} {round(w)}x{round(h)}{text}')
        for note_id, n in self.notes.items():
            items = "; ".join(f"{i}. {'[done] ' if i in n['done'] else ''}{item[:60]}" for i, item in enumerate(n["items"]))
            lines.append(f'note id "{note_id}" "{n["title"]}" ({n["corner"]}): {items}')
        return lines
