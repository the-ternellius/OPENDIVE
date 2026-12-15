"""How often the screen is captured: fast while Pip acts, slow while it waits.

The capture child copies every frame ScreenCaptureKit delivers. At 120 fps that costs ~15% of a core (measured on an M3
while the user worked, Pip idle), for frames nothing reads: the reflex, which needs the freshest frame, only runs while
Pip acts. So the rate drops to IDLE_FPS a few seconds after the last action and goes back up the moment a request
arrives (planning takes far longer than the switch, which lands within a frame or two).

The wanted rate is a uint32 in the frame-share header (RATE_AT) that the child reads on each frame.
OPENDIVE_IDLE_FPS=0 keeps the capture at full rate.
"""

from __future__ import annotations

import os
import struct
import time

from opendive import frame_share

FAST_FPS = int(float(os.environ.get("OPENDIVE_CAPTURE_FPS", "120")))
IDLE_FPS = min(int(float(os.environ.get("OPENDIVE_IDLE_FPS", "30"))), FAST_FPS)
IDLE_AFTER_S = 4.0
REWRITE_S = 2.0  # the child may have restarted with a fresh header: say it again now and then


class CaptureRate:
    def __init__(self, name: str | None = None) -> None:
        self.name = name or frame_share.name_for(os.getpid())
        self.wanted = 0  # what was last written (0: nothing yet)
        self.fast_until = time.monotonic() + IDLE_AFTER_S
        self.written_at = 0.0

    @property
    def enabled(self) -> bool:
        return IDLE_FPS > 0 and IDLE_FPS < FAST_FPS

    def fast(self, hold_s: float = IDLE_AFTER_S) -> None:
        """Pip is about to act: full rate now, and for `hold_s` after."""
        self.fast_until = max(self.fast_until, time.monotonic() + hold_s)
        if self.enabled and self.wanted != FAST_FPS:
            self._write(FAST_FPS)

    def tick(self, busy: bool) -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        if busy:
            self.fast_until = max(self.fast_until, now + IDLE_AFTER_S)
        wanted = FAST_FPS if now < self.fast_until else IDLE_FPS
        if wanted != self.wanted or now - self.written_at > REWRITE_S:
            self._write(wanted)

    def _write(self, fps: int) -> None:
        from multiprocessing import shared_memory

        try:
            shm = shared_memory.SharedMemory(name=self.name)
        except (FileNotFoundError, OSError, ValueError):
            return  # no capture yet: nothing to slow down
        try:
            frame_share._untrack(shm)  # noqa: SLF001
            struct.pack_into("<I", shm.buf, frame_share.RATE_AT, fps)
            self.wanted, self.written_at = fps, time.monotonic()
        finally:
            shm.close()


RATE = CaptureRate()
