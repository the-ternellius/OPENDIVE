"""Frames from the capture child to the reflex through shared memory.

Through the client's pipe, a frame is asked for and then copied whole (1512x982, ~6 MB): about 7 ms from capture to
the reflex. Here the capture child (opendive/capture_child.py) writes each new frame into one of two buffers in a
shared memory block and bumps a counter; the reflex reads the counter in microseconds and works on the newest frame in
place. The child writes only while the reflex has asked for frames within the last second (a timestamp in the
header), so it costs nothing the rest of the time.

Layout: a header block (HEADER_BYTES: the fields below, then a reflex job, see JOB), then two frame buffers of
height x width x 4 (BGRA).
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
HEADER_BYTES = 1 << 20  # the header, a reflex job and its click log; the two frame buffers follow
WANTED_AT = 24  # byte offset of `wanted` in the header
REGION = struct.Struct("<IIII")  # x, y, w, h in frame pixels: the part the reader looks at (0 0 0 0: all of it)
REGION_AT = 32
WANT_S = 1.0


# A reflex job, run by the capture child in its own frame callback (opendive/capture_child.py), so a click leaves
# ~1.5 ms sooner than through the harness: no frame copy, no wake-up of another process. The harness writes the job,
# keeps the guard up to date (where a click may not land) and stops it; the child finds the target in each new frame,
# clicks, and logs each click.
CAPS_AT = 48  # uint32 written by the child: 1 when it runs reflex jobs
CHILD_PID_AT = 52  # uint32: the child's pid (its clicks are OPENDIVE's own, not the user's mouse)
RATE_AT = 56  # uint32 written by the harness: the capture rate it wants (0: leave it), see opendive.capture_rate
JOB = struct.Struct("<9I5i7d")
JOB_AT = 64
# id, armed, method (METHODS), scale, width, height, flat, patch_h, patch_w; left, top, right, bottom (the search
# region, frame px), app pid; deadline (time.monotonic), lost_s, answer_s, then the frame's display x, y, w, h (points)
DONE = struct.Struct("<IIIId")  # clicks, why (WHY), finished, the job id it has taken up, last click: by the child
DONE_AT = 192
WHY = {0: "time is up", 1: "lost the target", 2: "the guard held the click back"}
GUARD_AT = 224  # uint32 generation (odd while the harness writes), uint32 count, then MAX_BLOCKED x 4 float64
MAX_BLOCKED = 8  # rects (x0, y0, x1, y1 in points) where a click may not land: windows over the app's window
PATCH_AT = 512  # float32 patch_h x patch_w x 3
CLICKS_AT = 131072  # (captured, got, found, clicked, the search's copy s), 5 x float64
MAX_CLICKS = (HEADER_BYTES - CLICKS_AT) // 40
METHODS = {"session": 0, "hid": 1, "pid": 2}
METHOD_NAMES = {v: k for k, v in METHODS.items()}


class Job:
    """The capture child's side of a reflex job."""

    def __init__(self, buf) -> None:
        self.buf = buf
        self.id = 0
        self.target = None
        import os

        struct.pack_into("<II", buf, CAPS_AT, 1, os.getpid())

    def current(self) -> dict | None:
        """The armed job (its target rebuilt only when the job is new), or None."""
        from opendive.reflex import Target

        values = JOB.unpack_from(self.buf, JOB_AT)
        job_id, armed, method, scale, width, height, flat, ph, pw = values[:9]
        if not armed or not ph or not pw:
            return None
        if job_id != self.id:
            patch = np.ndarray((ph, pw, 3), np.float32, self.buf, PATCH_AT).copy()
            self.target, self.id = Target(patch, scale, width, height, bool(flat)), job_id
            DONE.pack_into(self.buf, DONE_AT, 0, 0, 0, job_id, 0.0)
        left, top, right, bottom, pid = values[9:14]
        deadline, lost_s, answer_s, dx, dy, dw, dh = values[14:]
        return {"id": job_id, "method": METHOD_NAMES.get(method, "session"), "target": self.target, "pid": pid or None,
                "region": (left, top, right, bottom), "deadline": deadline, "lost_s": lost_s, "answer_s": answer_s,
                "display": (dx, dy, dw, dh)}  # fmt: skip

    def may_click(self, x: float, y: float) -> bool:
        """Outside every rect the harness's guard has blocked (read whole: not while the harness rewrites them)."""
        generation, count = struct.unpack_from("<II", self.buf, GUARD_AT)
        if generation % 2:
            return False
        rects = [struct.unpack_from("<4d", self.buf, GUARD_AT + 8 + 32 * i) for i in range(min(count, MAX_BLOCKED))]
        if struct.unpack_from("<I", self.buf, GUARD_AT)[0] != generation:
            return False
        return not any(x0 <= x < x1 and y0 <= y < y1 for x0, y0, x1, y1 in rects)

    def report_click(self, n: int, captured: float, got: float, found: float, clicked: float, copy_s: float = 0.0) -> None:
        if n <= MAX_CLICKS:
            struct.pack_into("<5d", self.buf, CLICKS_AT + (n - 1) * 40, captured, got, found, clicked, copy_s)
        DONE.pack_into(self.buf, DONE_AT, n, 0, 0, self.id, clicked)

    def finish(self, n: int, why: int, last: float) -> None:
        struct.pack_into("<I", self.buf, JOB_AT + 4, 0)  # disarmed first: the harness may arm the next one at once
        DONE.pack_into(self.buf, DONE_AT, n, why, 1, self.id, last)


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

    def runs_jobs(self) -> bool:
        """Whether the capture child at the other end runs reflex jobs (an older child does not)."""
        return struct.unpack_from("<I", self.shm.buf, CAPS_AT)[0] == 1

    def child_pid(self) -> int:
        return struct.unpack_from("<I", self.shm.buf, CHILD_PID_AT)[0]

    def arm(self, target, region_px, display, deadline: float, pid: int | None, method: str, lost_s: float,
            answer_s: float) -> int:  # fmt: skip
        """Hand a reflex job to the capture child (it starts on its next frame); returns the job's id."""
        patch = np.ascontiguousarray(target.patch, dtype=np.float32)
        ph, pw = patch.shape[:2]
        if PATCH_AT + patch.nbytes > CLICKS_AT:
            raise ValueError("the target's look is too big to share")
        np.ndarray(patch.shape, np.float32, self.shm.buf, PATCH_AT)[:] = patch
        job_id = JOB.unpack_from(self.shm.buf, JOB_AT)[0] + 1
        DONE.pack_into(self.shm.buf, DONE_AT, 0, 0, 0, 0, 0.0)
        left, top, right, bottom = (int(round(v)) for v in region_px)
        JOB.pack_into(self.shm.buf, JOB_AT, job_id, 1, METHODS.get(method, 0), target.scale, target.width,
                      target.height, int(target.flat), ph, pw, left, top, right, bottom, int(pid or 0), deadline,
                      lost_s, answer_s, *display)  # fmt: skip
        return job_id

    def block(self, rects: list[tuple[float, float, float, float]] | None) -> None:
        """Where a click may not land (screen points); None holds every click back."""
        generation = struct.unpack_from("<I", self.shm.buf, GUARD_AT)[0]
        struct.pack_into("<I", self.shm.buf, GUARD_AT, generation + 1 if generation % 2 == 0 else generation)
        if rects is None or len(rects) > MAX_BLOCKED:
            rects = [(-1e9, -1e9, 1e9, 1e9)]
        for i, rect in enumerate(rects):
            struct.pack_into("<4d", self.shm.buf, GUARD_AT + 8 + 32 * i, *rect)
        struct.pack_into("<I", self.shm.buf, GUARD_AT + 4, len(rects))
        struct.pack_into("<I", self.shm.buf, GUARD_AT, (generation | 1) + 1)  # even again: complete

    def disarm(self) -> None:
        struct.pack_into("<I", self.shm.buf, JOB_AT + 4, 0)

    def job_state(self, job_id: int) -> tuple[int, str | None, bool]:
        """(clicks, why it ended or None, whether the child has taken up job `job_id`)."""
        clicks, why, finished, taken, _ = DONE.unpack_from(self.shm.buf, DONE_AT)
        if taken != job_id:
            return 0, None, False
        return clicks, WHY.get(why, "stopped") if finished else None, True

    def clicks(self, n: int) -> list[tuple[float, float, float, float, float]]:
        """(captured, got, found, clicked: time.monotonic; how long the search's copy took, s) per click."""
        return [struct.unpack_from("<5d", self.shm.buf, CLICKS_AT + i * 40) for i in range(min(n, MAX_CLICKS))]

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
