"""Frames from the capture child to the reflex through shared memory.

Through the client's pipe, a frame is asked for and then copied whole (1512x982, ~6 MB): about 7 ms from capture to
the reflex. Here the capture child (opendive/capture_child.py) writes each new frame into one of two buffers in a
shared memory block and bumps a counter; the reflex reads the counter in microseconds and works on the newest frame in
place. The child writes only while the reflex has asked for frames within the last second (a timestamp in the
header), so it costs nothing the rest of the time.

Layout: a 64-byte header, then two frame buffers of height x width x 4 (BGRA).
    seq      uint64   frames written so far (the newest is in buffer seq % 2)
    at       float64  time.monotonic() when the newest frame arrived from ScreenCaptureKit
    height   uint32
    width    uint32
    wanted   float64  time.monotonic() until which the reader wants frames
"""

from __future__ import annotations

import struct
import time

import numpy as np

HEADER = struct.Struct("<QdIId")
HEADER_BYTES = 64
WANTED_AT = 24  # byte offset of `wanted` in the header
REGION = struct.Struct("<IIII")  # x, y, w, h in frame pixels: the part the reader looks at (0 0 0 0: all of it)
REGION_AT = 32
WANT_S = 1.0


def name_for(harness_pid: int) -> str:
    return f"opendive_frames_{harness_pid}"


def _untrack(shm) -> None:
    """The block outlives either process; Python's resource tracker must not unlink it when one of them exits."""
    try:
        from multiprocessing import resource_tracker

        resource_tracker.unregister(shm._name, "shared_memory")  # noqa: SLF001
    except Exception:  # noqa: BLE001
        pass


class Writer:
    """In the capture child: offer each new frame, written only while a reader wants frames."""

    def __init__(self, name: str, height: int, width: int) -> None:
        from multiprocessing import shared_memory

        size = HEADER_BYTES + 2 * height * width * 4
        try:  # a block left by an earlier child of the same harness
            import _posixshmem

            _posixshmem.shm_unlink("/" + name)
        except (FileNotFoundError, ImportError, OSError):
            pass
        self.shm = shared_memory.SharedMemory(name=name, create=True, size=size)
        _untrack(self.shm)
        self.height, self.width, self.seq = height, width, 0
        HEADER.pack_into(self.shm.buf, 0, 0, 0.0, height, width, 0.0)
        frame = height * width * 4
        self.buffers = [np.ndarray((height, width, 4), np.uint8, self.shm.buf, HEADER_BYTES + k * frame) for k in (0, 1)]

    def offer(self, pixels: np.ndarray, at: float) -> bool:
        """Write the frame if a reader wants frames now; whether it was written."""
        wanted = HEADER.unpack_from(self.shm.buf, 0)[4]
        if time.monotonic() > wanted or pixels.shape != (self.height, self.width, 4):
            return False
        seq = self.seq + 1
        x, y, w, h = REGION.unpack_from(self.shm.buf, REGION_AT)
        if w and h:  # only the part the reader looks at: an app's window is often a fraction of the screen
            x, y = min(x, self.width), min(y, self.height)
            w, h = min(w, self.width - x), min(h, self.height - y)
            np.copyto(self.buffers[seq % 2][y:y + h, x:x + w], pixels[y:y + h, x:x + w])
        else:
            np.copyto(self.buffers[seq % 2], pixels)
        struct.pack_into("<dII", self.shm.buf, 8, at, self.height, self.width)
        struct.pack_into("<Q", self.shm.buf, 0, seq)  # last: a reader that sees seq finds the frame complete
        self.seq = seq
        return True


class Reader:
    """In the harness: the newest shared frame, as an opendive.reflex.Frame over the shared buffer (no copy)."""

    def __init__(self, name: str, display: tuple[float, float, float, float]) -> None:
        from multiprocessing import shared_memory

        self.shm = shared_memory.SharedMemory(name=name)
        _untrack(self.shm)
        self.display = display
        self.last = 0
        self.want()

    def want(self) -> None:
        self._keep_wanting(time.monotonic())

    def look_at(self, region: tuple[float, float, float, float] | None) -> None:
        """Ask the writer to copy only this part (left, top, right, bottom in frame pixels; None: everything)."""
        if region is None:
            REGION.pack_into(self.shm.buf, REGION_AT, 0, 0, 0, 0)
            return
        left, top, right, bottom = (int(round(v)) for v in region)
        REGION.pack_into(self.shm.buf, REGION_AT, max(0, left), max(0, top), max(0, right - left), max(0, bottom - top))

    def next(self, timeout_s: float = 0.1):
        from opendive.reflex import Frame

        deadline = time.monotonic() + timeout_s
        wanted_at = 0.0
        while True:
            now = time.monotonic()
            if now - wanted_at > 0.25:
                self._keep_wanting(now)
                wanted_at = now
            seq, at, height, width, _ = HEADER.unpack_from(self.shm.buf, 0)
            if seq > self.last or now > deadline:
                break
            time.sleep(0.0002)
        if seq == 0:
            return None
        self.last = seq
        frame = height * width * 4
        pixels = np.ndarray((height, width, 4), np.uint8, self.shm.buf, HEADER_BYTES + (seq % 2) * frame)
        return Frame(pixels, at, int(seq), self.display)

    def _keep_wanting(self, now: float) -> None:
        struct.pack_into("<d", self.shm.buf, WANTED_AT, now + WANT_S)  # only this field: the writer owns the rest

    def stale(self, frame) -> bool:
        """Whether the buffer under `frame` may have been written over since it was read (two newer frames)."""
        return HEADER.unpack_from(self.shm.buf, 0)[0] >= frame.number + 2

    def close(self) -> None:
        try:
            struct.pack_into("<d", self.shm.buf, WANTED_AT, 0.0)
            REGION.pack_into(self.shm.buf, REGION_AT, 0, 0, 0, 0)
            self.shm.close()
        except Exception:  # noqa: BLE001
            pass
