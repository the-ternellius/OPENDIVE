"""A captured frame -> the policy's input: the game window's part of it, stretched to 192x192 RGB.

Upstream stretches the game's frame to 192x192 (no letterbox) with a Hamming filter (Rust fast_image_resize); Pillow's
HAMMING is the closest equivalent. Measured on a 1200x820 crop of a 1512x982 BGRA frame: 2.8 ms (Pillow reads the
BGRA rows directly, no channel shuffle in numpy).
"""

from __future__ import annotations

import numpy as np

from opendive.p2p import FRAME_SIDE


def crop_box(shape: tuple[int, ...], region: tuple[float, float, float, float] | None) -> tuple[int, int, int, int]:
    """(left, top, right, bottom) in frame pixels, inside the frame; the whole frame when region is None or empty."""
    height, width = shape[:2]
    if region is None:
        return 0, 0, width, height
    left, top, right, bottom = (int(round(v)) for v in region)
    left, top = min(max(left, 0), width), min(max(top, 0), height)
    right, bottom = min(max(right, left), width), min(max(bottom, top), height)
    if right - left < 8 or bottom - top < 8:
        return 0, 0, width, height
    return left, top, right, bottom


def prepare(pixels: np.ndarray, region: tuple[float, float, float, float] | None = None,
            side: int = FRAME_SIDE) -> np.ndarray:  # fmt: skip
    """BGRA (or RGB) uint8 pixels -> (side, side, 3) uint8 RGB of `region` (left, top, right, bottom, frame px)."""
    from PIL import Image

    left, top, right, bottom = crop_box(pixels.shape, region)
    part = np.ascontiguousarray(pixels[top:bottom, left:right])
    height, width = part.shape[:2]
    if part.ndim == 3 and part.shape[2] == 4:
        image = Image.frombuffer("RGB", (width, height), part, "raw", "BGRX", 0, 1)
    else:
        image = Image.fromarray(part[..., :3])
    return np.asarray(image.resize((side, side), Image.HAMMING))
