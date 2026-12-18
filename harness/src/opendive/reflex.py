"""Reflex: once the vision hand has found a target, find it again by its look in a few milliseconds.

Repeating a gesture ("keep clicking the blue square") does not need a model for every click. The first click is
grounded by the vision hand (Dexter-1), which decides WHAT to click. The reflex remembers how that place looked and
finds it again in each new frame by template matching, then clicks there at once (like Skydive's Fast pace, which
moves the pointer immediately). It acts only on a match that is both close and unique; anything else goes back to the
vision hand, which looks again and teaches the reflex anew. Nothing here knows any app, color or word: the look comes
from the frame at the moment the model clicked.

Pure numpy: an FFT correlation at a reduced scale (a few ms for a whole window).
"""

from __future__ import annotations

import contextlib
import os
import threading
from dataclasses import dataclass

import numpy as np

MAX_RMSE = 22.0  # a match differs from the remembered look by at most this much per channel (0-255, RMS)
UNIQUE_RATIO = 2.0  # ... and the best place elsewhere is at least this many times further off (or beyond MAX_RMSE * 2)
COLOR_TOLERANCE = 26  # pixels of one element: within this of the clicked pixel's color (per channel)
SEARCH_PX = 220  # the element under the click is looked for within this box (full-resolution pixels)
MIN_SIDE, MAX_SIDE = 8, 200  # an element smaller or bigger than this is not a flat element: a fixed box instead
FIXED_SIDE = 48  # the box remembered around the click for anything that is not a flat element
MARGIN = 0  # no surroundings: the background around an element differs from place to place (grid lines, rows)


@dataclass
class Target:
    patch: np.ndarray  # float32 RGB, at `scale`
    scale: int
    width: int  # the remembered box, full-resolution pixels
    height: int
    flat: bool  # a flat element (found by its color) rather than a fixed box
    one_color: tuple[float, float, float] | None = None  # its color when the patch is one color (set on first search)
    checked: bool = False

    def color_if_one(self) -> tuple[float, float, float] | None:
        """The patch's color when it is one color (within COLOR_TOLERANCE), worked out once per target."""
        if not self.checked:
            color = self.patch.reshape(-1, 3).mean(axis=0)
            if float(np.abs(self.patch - color).max()) <= COLOR_TOLERANCE:
                self.one_color = (float(color[0]), float(color[1]), float(color[2]))
            self.checked = True
        return self.one_color


@dataclass
class Match:
    x: float  # the centre of the match, full-resolution frame pixels
    y: float
    rmse: float
    second: float  # the best rmse at a place away from this one


def rgb(bgra: np.ndarray) -> np.ndarray:
    return bgra[..., 2::-1]


def element_box(bgra: np.ndarray, x: int, y: int, search: int = SEARCH_PX) -> tuple[int, int, int, int, bool]:
    """(left, top, right, bottom, flat) of the element under (x, y): the pixels of about the clicked color that touch
    it, when they make a compact element; otherwise a fixed box around the point. `search` bounds the box looked in."""
    SEARCH_PX = search  # noqa: N806
    height, width = bgra.shape[:2]
    x, y = min(max(int(x), 0), width - 1), min(max(int(y), 0), height - 1)
    x0, y0 = max(0, x - SEARCH_PX // 2), max(0, y - SEARCH_PX // 2)
    x1, y1 = min(width, x + SEARCH_PX // 2), min(height, y + SEARCH_PX // 2)
    window = rgb(bgra[y0:y1, x0:x1]).astype(np.int16)
    cy, cx = y - y0, x - x0
    near = window[max(0, cy - 2):cy + 3, max(0, cx - 2):cx + 3].reshape(-1, 3)
    color = np.median(near, axis=0)
    mask = np.all(np.abs(window - color) <= COLOR_TOLERANCE, axis=2)
    region = np.zeros_like(mask)
    region[cy, cx] = mask[cy, cx]
    for _ in range(SEARCH_PX):  # grow from the click through pixels of its color
        grown = region.copy()
        grown[1:] |= region[:-1]
        grown[:-1] |= region[1:]
        grown[:, 1:] |= region[:, :-1]
        grown[:, :-1] |= region[:, 1:]
        grown &= mask
        if (grown == region).all():
            break
        region = grown
    rows, cols = np.nonzero(region)
    if rows.size:
        top, bottom, left, right = rows.min(), rows.max() + 1, cols.min(), cols.max() + 1
        w, h = right - left, bottom - top
        touches_edge = top == 0 or left == 0 or bottom == region.shape[0] or right == region.shape[1]
        if MIN_SIDE <= w <= MAX_SIDE and MIN_SIDE <= h <= MAX_SIDE and region.sum() >= 0.5 * w * h and not touches_edge:
            return (max(0, x0 + left - MARGIN), max(0, y0 + top - MARGIN), min(width, x0 + right + MARGIN),
                    min(height, y0 + bottom + MARGIN), True)  # fmt: skip
    half = FIXED_SIDE // 2
    return max(0, x - half), max(0, y - half), min(width, x + half), min(height, y + half), False


def learn(bgra: np.ndarray, x: float, y: float) -> Target | None:
    """Remember the look of what is at (x, y) in this frame (full-resolution pixels)."""
    left, top, right, bottom, flat = element_box(bgra, int(round(x)), int(round(y)))
    w, h = right - left, bottom - top
    if w < MIN_SIDE or h < MIN_SIDE:
        return None
    scale = int(min(4, max(1, min(w, h) // 10)))
    if flat:  # keep to the inside: the frame is searched every `scale` pixels, so its grid rarely meets the edges
        # one colour needs no detail: ~6 samples a side find it as surely, with a quarter of the work or less
        scale = int(min(8, max(1, min(w, h) // 6)))
        left, top, right, bottom = left + scale, top + scale, right - scale, bottom - scale
    patch = rgb(bgra[top:bottom:scale, left:right:scale]).astype(np.float32)
    if patch.shape[0] < 3 or patch.shape[1] < 3:
        return None
    return Target(patch, scale, w, h, flat)


def fast_len(n: int) -> int:
    """The smallest length >= n with no prime factor above 5: FFTs of such lengths are fast; a prime length (a 499
    pixel wide window searched every 3 pixels) took ~10x longer."""
    best = None
    f5 = 1
    while f5 < 2 * n:
        f35 = f5
        while f35 < 2 * n:
            f235 = f35
            while f235 < n:
                f235 *= 2
            best = f235 if best is None or f235 < best else best
            f35 *= 3
        f5 *= 5
    return best or n


def _box_sums(values: np.ndarray, h: int, w: int) -> np.ndarray:
    """Sums of every h x w window (valid positions only)."""
    integral = np.zeros((values.shape[0] + 1, values.shape[1] + 1), dtype=np.float64)
    integral[1:, 1:] = values.cumsum(0).cumsum(1)
    return integral[h:, w:] - integral[:-h, w:] - integral[h:, :-w] + integral[:-h, :-w]


def find(bgra: np.ndarray, target: Target, region: tuple[int, int, int, int] | None = None) -> Match | None:
    """The place in this frame that looks most like the target, with how sure that is; None when nothing fits.
    `region` (left, top, right, bottom, full-resolution pixels) limits the search, e.g. to the planned app's window."""
    s = target.scale
    height, width = bgra.shape[:2]
    left, top, right, bottom = region or (0, 0, width, height)
    left, top = max(0, int(left)), max(0, int(top))
    right, bottom = min(width, int(right)), min(height, int(bottom))
    return search_sampled(bgra[top:bottom:s, left:right:s], target, left, top)


NATIVE = os.environ.get("OPENDIVE_REFLEX_NATIVE", "1") != "0"  # the C search for flat targets (reflex_find.c)
_native_state: dict = {}
_buffers = threading.local()


def native_search():
    """The compiled flat search, built on first use into ~/Library/Caches/OPENDIVE (once per version of the source);
    None without developer tools, so the reflex keeps the numpy search. Never starts the tools' install prompt."""
    if "search" in _native_state:
        return _native_state["search"]
    _native_state["search"] = None
    if not NATIVE:
        return None
    import ctypes
    import hashlib
    import subprocess
    import tempfile
    from pathlib import Path

    temporary = None
    try:
        source = Path(__file__).with_name("reflex_find.c")
        folder = Path.home() / "Library/Caches/OPENDIVE"
        library = folder / f"reflex_find_{hashlib.sha256(source.read_bytes()).hexdigest()[:16]}.dylib"
        if not library.exists():
            # `cc` without the developer tools would open macOS's install dialog: ask where they are first
            tools = subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, text=True, timeout=10)
            if tools.returncode != 0 or not Path(tools.stdout.strip()).is_dir():
                return None
            folder.mkdir(parents=True, exist_ok=True)
            handle, temporary = tempfile.mkstemp(suffix=".dylib", dir=folder)
            os.close(handle)
            subprocess.run(["/usr/bin/cc", "-O3", "-shared", "-o", temporary, str(source)], check=True,
                           capture_output=True, timeout=120)  # fmt: skip
            os.replace(temporary, library)
            temporary = None
        search = ctypes.CDLL(str(library)).opendive_find_flat
        search.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_long, ctypes.c_int, ctypes.c_int, ctypes.c_double,
                           ctypes.c_double, ctypes.c_double, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                           ctypes.c_void_p]  # fmt: skip
        search.restype = ctypes.c_int
        _native_state["search"] = search
    except Exception:  # noqa: BLE001 - the numpy search does the same, only slower
        pass
    finally:
        if temporary is not None:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
    return _native_state["search"]


def _work(size: int) -> np.ndarray:
    buffer = getattr(_buffers, "work", None)
    if buffer is None or buffer.size < size:
        buffer = _buffers.work = np.empty(max(size, 1 << 16), np.float64)
        _buffers.out = np.empty(4, np.float64)
    return buffer


def search_sampled(sub: np.ndarray, target: Target, left: int, top: int) -> Match | None:
    """The search on `sub`, BGRA already sampled at the target's scale (a view or a copy), whose first pixel is frame
    pixel (left, top). A flat target goes to the C search when it is built; anything else to match_coarse."""
    if target.flat and sub.dtype == np.uint8 and sub.ndim == 3 and sub.strides[2] == 1 and min(sub.strides[:2]) > 0:
        search = native_search()
        color = target.color_if_one() if search is not None else None
        if color is not None:
            th, tw = target.patch.shape[:2]
            ih, iw = sub.shape[:2]
            if ih < th or iw < tw:
                return None
            work = _work((ih + 1) * (iw + 1) + (ih - th + 1) * (iw - tw + 1))
            out = _buffers.out
            search(sub.ctypes.data, sub.strides[0], sub.strides[1], ih, iw, *color, th, tw, work.ctypes.data,
                   out.ctypes.data)  # fmt: skip
            row, col, best, second = (float(v) for v in out)
            s = target.scale
            return Match(left + (col + tw / 2) * s, top + (row + th / 2) * s, best, second)
    return match_coarse(rgb(sub).astype(np.float32), target, left, top)


def match_coarse(image: np.ndarray, target: Target, left: int, top: int) -> Match | None:
    """find's search on `image`: the region's RGB at the target's scale (float32), whose first pixel is frame pixel
    (left, top)."""
    s = target.scale
    th, tw = target.patch.shape[:2]
    ih, iw = image.shape[:2]
    if ih < th or iw < tw:
        return None
    color = target.patch.reshape(-1, 3).mean(axis=0)
    if target.flat and float(np.abs(target.patch - color).max()) <= COLOR_TOLERANCE:
        # one color: the distance of each window to it is a box sum of per-pixel distances (no FFT, ~1 ms)
        ssd = _box_sums(((image - color) ** 2).sum(axis=2, dtype=np.float64), th, tw)
    else:
        shape = (fast_len(ih), fast_len(iw))  # zero padding: the valid positions read below are unchanged
        correlation = np.zeros((ih - th + 1, iw - tw + 1), dtype=np.float64)
        for c in range(3):
            spectrum = np.fft.rfft2(image[..., c], shape) * np.conj(np.fft.rfft2(target.patch[..., c], shape))
            correlation += np.fft.irfft2(spectrum, shape)[: ih - th + 1, : iw - tw + 1]  # (padded: no wrap-around)
        energy = _box_sums((image.astype(np.float64) ** 2).sum(axis=2), th, tw)
        ssd = energy - 2 * correlation + float((target.patch.astype(np.float64) ** 2).sum())
    rmse = np.sqrt(np.maximum(ssd, 0) / (th * tw * 3))
    best = np.unravel_index(int(np.argmin(rmse)), rmse.shape)
    best_rmse = float(rmse[best])
    away = rmse.copy()
    away[max(0, best[0] - th):best[0] + th + 1, max(0, best[1] - tw):best[1] + tw + 1] = np.inf
    second = float(away.min()) if np.isfinite(away).any() else float("inf")
    x = left + (best[1] + tw / 2) * s
    y = top + (best[0] + th / 2) * s
    return Match(x, y, best_rmse, second)


def sure(match: Match | None) -> bool:
    """Close to the remembered look, and nothing else on screen is nearly as close."""
    if match is None or match.rmse > MAX_RMSE:
        return False
    return match.second >= max(match.rmse * UNIQUE_RATIO, MAX_RMSE * 2) or match.second == float("inf")


def _run_length(line: np.ndarray, start: int, color: np.ndarray, limit: int) -> int:
    """Count matching pixels in each direction, capped at the visible part of the frame."""
    close = np.all(np.abs(line.astype(np.int16) - color) <= COLOR_TOLERANCE, axis=-1)
    if not close[start]:
        return 0
    right = close[start:start + limit + 1]
    left = close[max(0, start - limit):start + 1][::-1]
    run_right = int(np.argmin(right)) if not right.all() else len(right)
    run_left = int(np.argmin(left)) if not left.all() else len(left)
    return run_left + run_right - 1


def _size_matches(line: np.ndarray, start: int, color: np.ndarray, reach: int, expected: int, tolerance: float) -> bool:
    visible = _run_length(line, start, color, reach)
    if visible == expected:
        return True
    if abs(visible - expected) > tolerance * expected + 2:
        return False
    # At a frame edge the rest of a larger banner may be out of view. Don't apply the normal
    # size tolerance when a segment ends against that edge. An identical visible crop is indistinguishable.
    if start < reach and np.all(np.abs(line[:start + 1].astype(np.int16) - color) <= COLOR_TOLERANCE):
        return False
    if len(line) - 1 - start < reach and np.all(np.abs(line[start:].astype(np.int16) - color) <= COLOR_TOLERANCE):
        return False
    return True


def same_element(bgra: np.ndarray, match: Match, target: Target, tolerance: float = 0.25) -> bool:
    """For a flat element: what was found is an element of about the same size, not a patch of a bigger area of the
    same color (an icon, a banner). Measured along the row and the column through the match (well under a ms)."""
    if not target.flat:
        return True
    height, width = bgra.shape[:2]
    x, y = min(max(int(round(match.x)), 0), width - 1), min(max(int(round(match.y)), 0), height - 1)
    color = rgb(bgra[y, x]).astype(np.int16)
    reach_w, reach_h = int(target.width * 1.6), int(target.height * 1.6)
    x0, y0 = max(0, x - reach_w - 1), max(0, y - reach_h - 1)  # only the stretch it can measure: reading a whole
    row = rgb(bgra[y, x0:x + reach_w + 2])  #                    column of a capture buffer costs ~0.3 ms
    column = rgb(bgra[y0:y + reach_h + 2, x])
    return (_size_matches(row, x - x0, color, reach_w, target.width, tolerance)
            and _size_matches(column, y - y0, color, reach_h, target.height, tolerance))


CHANGE_LEVEL = 12.0  # mean abs difference (0-255) of a box that counts as a change: the screen answered a click


def box_around(shape, x: float, y: float, w: int, h: int) -> tuple[int, int, int, int] | None:
    """The w x h box around (x, y), clipped to a frame of `shape`: (x0, y0, x1, y1), or None when nothing is left."""
    height, width = shape[:2]
    x0, y0 = max(0, int(x - w / 2)), max(0, int(y - h / 2))
    x1, y1 = min(width, int(x + w / 2) + 1), min(height, int(y + h / 2) + 1)
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def look_in(bgra: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
    """Every second pixel of the box, to compare with the same box in a later frame."""
    x0, y0, x1, y1 = box
    return rgb(bgra[y0:y1:2, x0:x1:2]).astype(np.int16)


def changed_at(before: np.ndarray, after: np.ndarray, x: float, y: float, w: int, h: int,
               level: float = CHANGE_LEVEL) -> bool:  # fmt: skip
    """Whether the box of w x h around (x, y) looks different in `after` than in `before` (mean abs difference)."""
    box = box_around(before.shape, x, y, w, h)
    if box is None or after.shape[:2] != before.shape[:2]:
        return True
    return float(np.abs(look_in(before, box) - look_in(after, box)).mean()) > level


# -- the loop: frames in, clicks out


class Refused(Exception):
    """A click the guard would not let through: the loop ends with this reason."""



@dataclass
class Frame:
    pixels: np.ndarray  # BGRA
    at: float  # when it was captured (time.monotonic)
    number: int
    display: tuple[float, float, float, float]  # x, y, w, h of what it shows, in screen points

    def to_points(self, x: float, y: float) -> tuple[float, float]:
        dx, dy, dw, dh = self.display
        return dx + x * dw / self.pixels.shape[1], dy + y * dh / self.pixels.shape[0]

    def to_pixels(self, x: float, y: float) -> tuple[float, float]:
        dx, dy, dw, dh = self.display
        return (x - dx) * self.pixels.shape[1] / dw, (y - dy) * self.pixels.shape[0] / dh


STATS: dict = {}  # timings of the last run (ms): frame age on arrival, matching work, guard and click
ANSWER_WAIT_S = 0.25  # after a click, wait this long at most for the screen to change where it clicked
LOST_S = 0.6  # no sure match for this long after the last click: the target is gone, look again with the model
# The model looks again (and teaches the reflex anew) after VERIFY_S, and whenever the reflex is unsure. Not after a
# count of clicks: at ~30 clicks a second a count fired mid-run and its one-second look stalled the clicking.
VERIFY_EVERY = 10**9
VERIFY_S = 120.0


class Recorder:
    """Keeps the last few distinct frames while the vision hand works, to see what the target looked like just
    before it was clicked."""

    def __init__(self, frames, keep: int = 10) -> None:
        import collections
        import threading

        import time

        self.frames, self.kept = frames, collections.deque(maxlen=keep)
        self.started = time.monotonic()
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> Recorder:
        self.thread.start()
        return self

    def __exit__(self, *_) -> None:
        self.done.set()
        self.thread.join(timeout=0.5)

    def _run(self) -> None:
        while not self.done.is_set():
            frame = self.frames()
            if frame is not None and (not self.kept or self.kept[-1].number != frame.number):
                self.kept.append(frame)
            self.done.wait(0.008)

    def frame_before(self, moment: float, lead: float = 0.02) -> Frame | None:
        """The newest kept frame captured at least `lead` s before `moment` (a press): what the target looked like."""
        return next((frame for frame in reversed(self.kept) if frame.at <= moment - lead), None)

    def look_before(self, final: Frame, x: float, y: float, side: int = 24) -> Frame:
        """The newest kept frame in which (x, y) still looked different from `final` (the target was there before the
        click moved it); `final` itself when the place did not change (a button that stays)."""
        px, py = final.to_pixels(x, y)
        for frame in reversed(self.kept):
            if frame.number < final.number and changed_at(frame.pixels, final.pixels, px, py, side, side):
                return frame
        return final


QOS_CLASS_USER_INTERACTIVE = 0x21


def user_interactive() -> int:
    """Run this thread at macOS's user-interactive service class (the class of the UI's own threads; no special
    rights needed), so a busy Mac (a build, tests) does not make the reflex wait for a core. 0 when it worked."""
    try:
        import ctypes

        return int(ctypes.CDLL("/usr/lib/libSystem.dylib").pthread_set_qos_class_self_np(QOS_CLASS_USER_INTERACTIVE, 0))
    except Exception:  # noqa: BLE001
        return -1


def qos_class() -> int:
    """This thread's service class (0x21 user-interactive, 0x19 user-initiated, 0x15 default, 0x11 utility...)."""
    try:
        import ctypes

        system = ctypes.CDLL("/usr/lib/libSystem.dylib")
        system.pthread_self.restype = ctypes.c_void_p  # a pointer: the default int would cut it to 32 bits
        system.pthread_get_qos_class_np.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint),
                                                    ctypes.POINTER(ctypes.c_int)]  # fmt: skip
        qos, relative = ctypes.c_uint(0), ctypes.c_int(0)
        system.pthread_get_qos_class_np(system.pthread_self(), ctypes.byref(qos), ctypes.byref(relative))
        return qos.value
    except Exception:  # noqa: BLE001
        return -1


def run(frames, click, target: Target, start: Frame, until: float, check, region=None, clock=None) -> tuple[list[float], str]:
    """Click the target wherever it shows up next, frame after frame, until `until` (time.monotonic), as long as
    `check()` returns None (else its reason ends the loop). `region` (screen points) bounds where it may click.
    Returns the times between clicks (ms) and why it stopped."""
    import time

    import gc

    user_interactive()
    collecting = gc.isenabled()
    gc.disable()  # no collector pauses while it reacts (reference counting still frees everything it makes)
    try:
        return _run(frames, click, target, start, until, check, region, clock or time.monotonic)
    finally:
        if collecting:
            gc.enable()


def _run(frames, click, target: Target, start: Frame, until: float, check, region, now) -> tuple[list[float], str]:
    import time

    gaps: list[float] = []
    STATS.clear()
    STATS.update(age=[], work=[], guard=[], find=[], clicks=[])
    last_number, before, clicked = start.number, start.pixels, None  # clicked: (x px, y px, when)
    last_click = began = now()
    while now() < until:
        reason = check()
        if reason:
            return gaps, reason
        frame = frames()
        if frame is None:
            return gaps, "no frames"
        if frame.number == last_number:
            time.sleep(0.002)
            continue
        last_number = frame.number
        got = now()
        if clicked is not None and now() - clicked[2] < ANSWER_WAIT_S and not changed_at(
                before, frame.pixels, clicked[0], clicked[1], target.width, target.height):  # fmt: skip
            continue  # this frame was captured before the screen answered the click
        bounds = None
        if region is not None:
            (l, t), (r, b) = frame.to_pixels(region[0], region[1]), frame.to_pixels(region[2], region[3])
            bounds = (l, t, r, b)
        match = find(frame.pixels, target, bounds)
        searched = now()
        if not sure(match) or not same_element(frame.pixels, match, target):
            if now() - last_click > LOST_S:
                seen = f"best {match.rmse:.0f}, next {match.second:.0f}" if match is not None else "no match"
                return gaps, f"lost the target ({seen})"
            continue
        x, y = frame.to_points(match.x, match.y)
        found = now()
        try:
            click(x, y)
        except Refused as refused:
            return gaps, str(refused)
        t = now()
        STATS["age"].append(round((got - frame.at) * 1000, 1))  # how old the frame was when it reached us
        STATS["work"].append(round((found - got) * 1000, 1))  # matching and checks
        STATS["find"].append(round((searched - got) * 1000, 1))
        STATS["clicks"].append((frame.at, got, t))  # captured, reached the reflex, clicked (time.monotonic)
        STATS["guard"].append(round((t - found) * 1000, 1))  # the app check and the click itself
        gaps.append(round((t - last_click) * 1000, 1))
        # a copy, made after the click so it costs the click nothing: shared frames are written over later
        last_click, before, clicked = t, frame.pixels.copy(), (match.x, match.y, t)
        if len(gaps) >= VERIFY_EVERY or t - began >= VERIFY_S:
            return gaps, "time to look again"
    return gaps, "time is up"
