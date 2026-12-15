import struct
from multiprocessing import shared_memory

from opendive import capture_rate, frame_share


def test_fast_while_acting_slow_after_idle(monkeypatch):
    shm = shared_memory.SharedMemory(create=True, size=frame_share.HEADER_BYTES)
    try:
        now = [100.0]
        monkeypatch.setattr(capture_rate.time, "monotonic", lambda: now[0])
        monkeypatch.setattr(capture_rate, "FAST_FPS", 120)
        monkeypatch.setattr(capture_rate, "IDLE_FPS", 30)
        rate = capture_rate.CaptureRate(shm.name)
        read = lambda: struct.unpack_from("<I", shm.buf, frame_share.RATE_AT)[0]  # noqa: E731
        rate.tick(busy=False)
        assert read() == 120  # just started: full rate for a few seconds
        now[0] += capture_rate.IDLE_AFTER_S + 0.1
        rate.tick(busy=False)
        assert read() == 30
        rate.fast()
        assert read() == 120  # at once, not on the next tick
        rate.tick(busy=True)
        now[0] += 60
        rate.tick(busy=True)
        assert read() == 120  # a long task stays fast
        now[0] += capture_rate.IDLE_AFTER_S + 0.1
        rate.tick(busy=False)
        assert read() == 30
    finally:
        shm.close()
        shm.unlink()


def test_no_capture_yet_is_fine():
    rate = capture_rate.CaptureRate("opendive_frames_no_such_block")
    rate.fast()
    rate.tick(busy=False)
    assert rate.wanted == 0
