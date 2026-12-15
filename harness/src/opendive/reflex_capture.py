"""An in-process screen stream of one region (the planned app's window) for the reflex.

The vision hand's frames come from a capture child process: each one is asked for over a pipe and copied whole
(1512x982, ~6 MB), and the reflex had to poll for them. Here ScreenCaptureKit hands every new frame of just the app's
window to this process the moment it is composed, at the display's rate, and the reflex waits on it instead of
polling. Like the child, it leaves out the mouse cursor and Pip's own windows. It reuses the Dexter client's stream
code (vla_client.mac.capture) with a source rectangle.
"""

from __future__ import annotations

import logging
import time

log = logging.getLogger("opendive.reflex_capture")

FPS = 120.0  # ScreenCaptureKit delivers at most the display's own rate (60 Hz on most Macs)


class RegionStream:
    def __init__(self, region: tuple[float, float, float, float], display: tuple[float, float, float, float]) -> None:
        """region and display: x, y, w, h in screen points; the region must lie on that display."""
        import opendive.capture_child  # noqa: F401 - no cursor, no Pip (patches the stream code in this process)
        from vla_client.mac import capture
        from vla_protocol import Rect

        x, y, w, h = (int(round(v)) for v in region)
        dx, dy, dw, dh = (int(round(v)) for v in display)
        x, y = max(x, dx), max(y, dy)
        w, h = min(w, dx + dw - x), min(h, dy + dh - y)
        self.region = (float(x), float(y), float(w), float(h))
        local = (x - dx, y - dy, w, h)  # sourceRect is in the display's own points

        class Stream(capture.SckStream):
            def configure(self, rect):
                config = super().configure(rect)
                import Quartz

                config.setSourceRect_(Quartz.CGRectMake(*local))
                config.setWidth_(w)
                config.setHeight_(h)
                config.setQueueDepth_(3)  # fewer frames waiting in the pipeline: the newest one sooner
                return config

        self.stream = Stream(FPS)
        started = time.monotonic()
        self.stream.start(Rect(dx, dy, dw, dh))
        self.last = 0
        log.info("reflex stream of %s started in %.0f ms", self.region, (time.monotonic() - started) * 1000)

    def next(self, timeout_s: float = 0.1):
        """The next frame newer than the last one returned (an opendive.reflex.Frame), or the newest one when none
        came within timeout_s (the screen is still), or None if the stream failed."""
        from opendive.reflex import Frame

        slot = self.stream.slot
        with slot.changed:
            slot.changed.wait_for(lambda: slot.error is not None or (slot.frame is not None and slot.frame.number > self.last),
                                  timeout_s)  # fmt: skip
            frame = slot.frame
        if slot.error is not None or frame is None:
            return None
        self.last = frame.number
        return Frame(frame.pixels, frame.captured_at, frame.number, self.region)

    def stop(self) -> None:
        try:
            self.stream.stop()
        except Exception:  # noqa: BLE001
            log.debug("reflex stream stop failed", exc_info=True)
