"""Text on the screen, read with macOS's own text recognition (Vision), for apps without an accessibility tree.

Pressing a named control asks the app's accessibility tree first. Blender, games, canvases and many cross-platform
apps have no tree, so the planner could not name a target there: it clicked from a screenshot, then spent a check
round to see what happened. Here the frame the vision hand already has is read (65-200 ms for a window, on device,
any language Vision knows, Cyrillic included), and a label shown on screen is found by its words.

A label is matched as a whole line first ("File", "Сохранить"), then as whole words inside a line. Several places
showing the same words are an ambiguity, never a guess: the caller falls back to the vision hand or asks again.
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any

import threading

import numpy as np

log = logging.getLogger(__name__)

MIN_CONFIDENCE = 0.3  # Vision's own confidence for a line (0-1): below this a line is not trusted


@dataclass
class Line:
    text: str
    box: tuple[float, float, float, float]  # x, y, w, h in the pixels of the image that was read
    confidence: float
    candidate: Any = None  # Vision's VNRecognizedText, for the box of part of the line
    image: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)  # x, y, w, h of the image (tile) it was read in


@dataclass
class Match:
    text: str  # the words that matched, as read
    box: tuple[float, float, float, float]  # x, y, w, h in frame pixels
    whole_line: bool

    @property
    def center(self) -> tuple[float, float]:
        x, y, w, h = self.box
        return x + w / 2, y + h / 2


def normalize(text: str) -> str:
    """Case, width and spacing folded; the dots and colons a label may end with dropped."""
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"[\s ]+", " ", text).strip()
    # Vision sometimes reads a leading play icon as a bullet, or omits it. Keep an icon-only control intact.
    text = re.sub(r"^[▶▷►]\ufe0f? (?=\w)", "", text)
    return text.strip(" .:…·•-–—\"'«»“”()[]")


_api: dict = {}
_api_lock = __import__("threading").Lock()


def _resolve() -> dict:
    """The Quartz and Vision names used here, looked up once: PyObjC resolves them lazily, and two threads asking for
    the same name at once raised KeyError."""
    with _api_lock:
        if not _api:
            import Quartz
            import Vision

            for name in ("CFDataCreate", "CGDataProviderCreateWithCFData", "CGImageCreate", "CGColorSpaceCreateDeviceRGB",
                         "kCGBitmapByteOrder32Little", "kCGImageAlphaPremultipliedFirst", "kCGRenderingIntentDefault"):
                _api[name] = getattr(Quartz, name)
            for name in ("VNRecognizeTextRequest", "VNImageRequestHandler", "VNRequestTextRecognitionLevelAccurate"):
                _api[name] = getattr(Vision, name)
        return _api


def _image(bgra: np.ndarray):
    q = _resolve()
    height, width = bgra.shape[:2]
    data = np.ascontiguousarray(bgra).tobytes()
    provider = q["CGDataProviderCreateWithCFData"](q["CFDataCreate"](None, data, len(data)))
    info = q["kCGBitmapByteOrder32Little"] | q["kCGImageAlphaPremultipliedFirst"]  # BGRA in memory
    return q["CGImageCreate"](width, height, 8, 32, width * 4, q["CGColorSpaceCreateDeviceRGB"](), info, provider, None,
                              False, q["kCGRenderingIntentDefault"])  # fmt: skip


TILE = (760, 500)  # Vision reads a big image at a reduced size: a lone 13 px label in a 1512x982 frame was missed
OVERLAP = (100, 24)  # tiles overlap by 200 x 48 px: any label up to 200 px wide lies whole in some tile
LARGE_TILE_HEIGHT = 800  # keep narrow columns for small labels, but read more rows per Vision request


def read(bgra: np.ndarray) -> list[Line]:
    """Every line of text Vision reads in a BGRA image, with its box in that image's pixels. A large image is read in
    overlapping tiles (a 1512x982 frame: 2 x 2, ~0.2 s); a line cut by a tile's edge and read whole in the next tile
    is kept once, whole."""
    height, width = bgra.shape[:2]
    if height < 8 or width < 8:
        return []
    started = time.monotonic()
    _resolve()
    # Taller tiles reduce repeated OCR startup on Retina. A full-height strip can lose one of two
    # identical 13 px controls, falsely making the other look unique. Cap the height and keep the overlap.
    cols, rows = max(1, round(width / TILE[0])), max(1, round(height / TILE[1]))
    if width >= 2000 and height >= 1300:
        rows = (height + LARGE_TILE_HEIGHT - 1) // LARGE_TILE_HEIGHT
    tile_w, tile_h = -(-width // cols), -(-height // rows)
    lines: list[Line] = []
    for i in range(rows):  # one after another: Vision ran tiles in parallel threads no faster, and twice as slow
        for j in range(cols):
            x0, y0 = max(0, j * tile_w - OVERLAP[0]), max(0, i * tile_h - OVERLAP[1])
            x1, y1 = min(width, (j + 1) * tile_w + OVERLAP[0]), min(height, (i + 1) * tile_h + OVERLAP[1])
            for line in _read_one(bgra[y0:y1, x0:x1]):
                x, y, w, h = line.box
                line.box = (x + x0, y + y0, w, h)
                line.image = (float(x0), float(y0), float(x1 - x0), float(y1 - y0))
                lines.append(line)
    if rows * cols > 1:
        lines = _whole_lines(lines)
    log.debug("read %d lines in %d tiles in %.0f ms", len(lines), rows * cols, (time.monotonic() - started) * 1000)
    return lines


def _inside_share(a: tuple, b: tuple) -> float:
    """How much of box a lies inside box b (0-1)."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    w = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    h = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    return w * h / max(aw * ah, 1e-6)


def _whole_lines(lines: list[Line]) -> list[Line]:
    """Drop a line read twice in an overlap, and the pieces of a line that a tile's edge cut, keeping the fullest."""
    kept: list[Line] = []
    for line in sorted(lines, key=lambda l: (-l.box[2], -l.confidence)):  # the widest, surest readings first
        if any(_inside_share(line.box, k.box) > 0.6 for k in kept):  # lines of text never overlap: a piece of k
            continue
        kept.append(line)
    return sorted(kept, key=lambda l: (round(l.box[1] / 4), l.box[0]))


def _read_one(bgra: np.ndarray) -> list[Line]:
    v = _resolve()
    height, width = bgra.shape[:2]
    request = v["VNRecognizeTextRequest"].alloc().init()
    request.setRecognitionLevel_(v["VNRequestTextRecognitionLevelAccurate"])  # the fast level reads no Cyrillic
    request.setUsesLanguageCorrection_(False)  # labels, not prose: no "corrections" of names
    if hasattr(request, "setAutomaticallyDetectsLanguage_"):
        request.setAutomaticallyDetectsLanguage_(True)
    handler = v["VNImageRequestHandler"].alloc().initWithCGImage_options_(_image(bgra), {})
    ok, error = handler.performRequests_error_([request], None)
    if not ok:
        log.warning("text recognition failed: %s", error)
        return []
    lines = []
    for observation in request.results() or []:
        candidates = observation.topCandidates_(1)
        if not candidates:
            continue
        candidate = candidates[0]
        if candidate.confidence() < MIN_CONFIDENCE:
            continue
        b = observation.boundingBox()  # normalized, origin at the bottom left
        box = (b.origin.x * width, (1 - b.origin.y - b.size.height) * height, b.size.width * width,
               b.size.height * height)  # fmt: skip
        lines.append(Line(str(candidate.string()), box, float(candidate.confidence()), candidate,
                          (0.0, 0.0, float(width), float(height))))  # fmt: skip
    return lines


def _part_box(line: Line, start: int, length: int) -> tuple[float, float, float, float]:
    """The box of characters [start, start + length) of a line, or the whole line's box when Vision cannot say."""
    try:
        from Foundation import NSMakeRange

        result = line.candidate.boundingBoxForRange_error_(NSMakeRange(start, length), None)
        rect = result[0] if isinstance(result, tuple) else result
        if rect is not None:
            b = rect.boundingBox()  # normalized in the tile the line was read in
            x0, y0, width, height = line.image
            return (x0 + b.origin.x * width, y0 + (1 - b.origin.y - b.size.height) * height, b.size.width * width,
                    b.size.height * height)  # fmt: skip
    except Exception:  # noqa: BLE001
        pass
    return line.box


def find(lines: list[Line], target: str, whole_line_only: bool = False) -> list[Match]:
    """Where the target's words show: lines that are exactly the target if there are any, else (unless
    whole_line_only) whole-word occurrences inside lines. More than one result is an ambiguity for the caller."""
    wanted = normalize(target)
    if not wanted:
        return []
    exact = [Match(line.text, line.box, True) for line in lines if normalize(line.text) == wanted]
    if exact or whole_line_only:
        return exact
    found = []
    pattern = re.compile(r"(?<!\w)" + re.escape(wanted) + r"(?!\w)")
    for line in lines:
        folded = unicodedata.normalize("NFKC", line.text).casefold()
        for hit in pattern.finditer(folded):  # NFKC and casefold keep most strings' length; the box is a best effort
            start, end = hit.span()
            found.append(Match(line.text[start:end] if len(folded) == len(line.text) else line.text,
                               _part_box(line, start, end - start), False))  # fmt: skip
    return found


_cache: tuple[tuple[int, int, int, int], np.ndarray, list[Line]] | None = None
_cache_lock = threading.Lock()


def _read_cached(part: np.ndarray, where: tuple[int, int, int, int]) -> list[Line]:
    """read(), reusing the last reading when the same region looks the same (reading a window takes ~0.8 s; the
    agent reads it ahead while the user is still talking, so a press by the words finds them at once)."""
    global _cache
    mark = part[::8, ::8, :3].astype(np.int16)
    with _cache_lock:
        cached = _cache
    if cached is not None and cached[0] == where and cached[1].shape == mark.shape \
            and (np.abs(cached[1] - mark).max(axis=2) > 24).mean() < 0.002:  # fmt: skip
        return cached[2]
    lines = read(part)
    with _cache_lock:
        _cache = (where, mark, lines)
    return lines


_real_read_cached = _read_cached  # kept for tests, which stub _read_cached out


def read_ahead(frame, region_points: tuple[float, float, float, float]) -> None:
    """Read a window's text now, so that a press by its words right after is instant."""
    find_on_screen(frame, "\u0000", region_points)


def find_on_screen(frame, target: str, region_points: tuple[float, float, float, float] | None = None,
                   whole_line_only: bool = False) -> list[Match]:  # fmt: skip
    """find() on an opendive.reflex.Frame, optionally only inside region_points (left, top, right, bottom in screen
    points, e.g. the app's window). Match boxes come back in the frame's pixels; frame.to_points maps them."""
    pixels = frame.pixels
    height, width = pixels.shape[:2]
    left, top, right, bottom = 0, 0, width, height
    if region_points is not None:
        (l, t), (r, b) = frame.to_pixels(region_points[0], region_points[1]), frame.to_pixels(region_points[2],
                                                                                               region_points[3])
        left, top = max(0, int(l)), max(0, int(t))
        right, bottom = min(width, int(r) + 1), min(height, int(b) + 1)
        if right - left < 8 or bottom - top < 8:
            return []
    part = pixels[top:bottom, left:right]
    matches = find(_read_cached(part, (left, top, right, bottom)), target, whole_line_only)
    for match in matches:
        x, y, w, h = match.box
        match.box = (x + left, y + top, w, h)
    return matches
