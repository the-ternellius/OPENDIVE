"""The Dexter client's screen-capture child process, with the mouse cursor left out of the frames.

The stock child draws the cursor into every frame. Measured offline on 24 visible-text targets (smaller input), Dexter
hit 16 with the cursor drawn in the frame, 18 with it only in the fovea, and 20 with no cursor at all. A frame without
the cursor also stays the same while the cursor flies, so the frame cache is not dropped after every big jump (two full
encodes per click before). The cursor's place still reaches the model through its cursor history.

Pip's own windows (the agent pointer, click ripples, captions, the panel) are left out too, the way Skydive and
DeskDive keep their HUD out of what the model sees: a coral ring where Pip just clicked is not part of the user's
screen, and it once taught the reflex an empty cell as the target. OPENDIVE_OVERLAY_IN_FRAME=1 keeps them.

Started by the client as `python -m opendive.capture_child ...` in place of `vla_client.mac.capture` (see vla.py);
OPENDIVE_CURSOR_IN_FRAME=1 keeps the stock child.
"""

import os

from vla_client.mac import capture

OWN_BUNDLES = {"dev.opendive.app"}
_content: dict = {}
_stock_match = capture.match_display


def _match(content, display):
    _content["last"] = content  # the shareable content the screen came from: it also lists the running apps
    return _stock_match(content, display)


def _without_pip(screen):
    content = _content.get("last")
    apps = [app for app in (content.applications() if content is not None else [])
            if str(app.bundleIdentifier() or "") in OWN_BUNDLES]  # fmt: skip
    return capture.SCK.SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_(screen, apps, [])


# Frames for the reflex through shared memory (opendive/frame_share.py), written only while it asks for them.
_share: dict = {}


class _Reflex:
    """Reflex jobs run right here, on each frame as ScreenCaptureKit hands it over (frame_share.JOB): find the target,
    check the harness's guard, click. Through the harness each click also waited for the frame to be copied out and
    for the harness to wake up and see it (~1.5 ms); a frame that arrives ~4.75 ms after it was captured or later
    misses the next refresh, so that time decides whether a reaction takes 3 screen frames or 4."""

    def __init__(self, buf) -> None:
        import numpy as np

        from opendive import desktop, frame_share, reflex

        self.np, self.reflex, self.quick_click = np, reflex, desktop.quick_click
        self.job = frame_share.Job(buf)
        self.running = None
        reflex.native_search()  # built now (once per version), not on the first frame of a job
        # The search first copies the rows it samples, each in one sweep, into ordinary memory: ScreenCaptureKit's
        # buffer is slow to read in the scattered steps of a search (find took 1.6 ms here, 1.0 ms on a copy)
        self.copy = os.environ.get("OPENDIVE_REFLEX_CHILD_COPY", "1") != "0"
        self.region_buffer = None
        self.copy_s = 0.0  # how long the last search's copy out of the capture buffer took

    def step(self, view, captured: float) -> None:
        import gc
        import time

        job = self.job.current()
        if job is None:
            if self.running is not None:
                self.running = None
                gc.enable()
            return
        now = time.monotonic()
        if job["id"] != self.running:  # a new job: the clock for "lost" starts now
            self.running, self.clicks, self.last, self.answer, self.held = job["id"], 0, now, None, None
            gc.disable()  # no collector pauses while it reacts
        try:
            self._step(job, view, captured, now)
        except Exception:  # noqa: BLE001 - never break the capture: end the job, the harness looks again
            self._finish(3)

    def _step(self, job: dict, view, captured: float, now: float) -> None:
        import time

        r, np = self.reflex, self.np
        if now > job["deadline"]:
            return self._finish(0)
        if self.answer is not None and now - self.answer[2] < job["answer_s"]:
            box, look, _ = self.answer
            if float(np.abs(r.look_in(view, box) - look).mean()) <= r.CHANGE_LEVEL:
                return  # captured before the screen answered the last click
        target = job["target"]
        match = self._find(view, target, job["region"])
        found = time.monotonic()
        if not r.sure(match) or not r.same_element(view, match, target):
            if now - self.last > job["lost_s"]:
                self._finish(1)
            return
        dx, dy, dw, dh = job["display"]
        x, y = dx + match.x * dw / view.shape[1], dy + match.y * dh / view.shape[0]
        if not self.job.may_click(x, y):  # a window the guard does not trust is over the target
            self.held = self.held or now
            if now - self.held > job["lost_s"]:
                self._finish(2)
            return
        self.held = None
        self.quick_click(x, y, job["method"], job["pid"])
        clicked = time.monotonic()
        self.clicks += 1
        self.job.report_click(self.clicks, captured, now, found, clicked, self.copy_s)
        box = r.box_around(view.shape, match.x, match.y, target.width, target.height)
        self.answer = (box, r.look_in(view, box), clicked) if box is not None else None
        self.last = clicked

    def _find(self, view, target, region):
        if not self.copy:
            return self.reflex.find(view, target, region)
        height, width = view.shape[:2]
        left, top = max(0, int(region[0])), max(0, int(region[1]))
        right, bottom = min(width, int(region[2])), min(height, int(region[3]))
        if right <= left or bottom <= top:
            return None
        s = target.scale
        rows = view[top:bottom:s, left:right]  # just the rows the search samples, each read in one sweep
        if self.region_buffer is None or self.region_buffer.shape[0] < rows.shape[0] or self.region_buffer.shape[1] != width:
            self.region_buffer = self.np.empty((height, width, 4), self.np.uint8)
        part = self.region_buffer[:rows.shape[0], :rows.shape[1]]
        import time

        started = time.monotonic()
        self.np.copyto(part, rows)
        self.copy_s = time.monotonic() - started
        return self.reflex.search_sampled(part[:, ::s], target, left, top)

    def _finish(self, why: int) -> None:
        import gc

        self.job.finish(self.clicks, why, self.last)
        self.running = None
        gc.enable()


def _offer(slot, pixels, captured_at) -> None:
    if _share.pop("offered", False):
        return  # already shared straight from the capture buffer (_copy below)
    captured_at = _share.get("pts") or captured_at  # when ScreenCaptureKit captured it, not when it reached us
    try:
        writer = _share.get("writer")
        if writer is None:
            from opendive import frame_share

            writer = _share["writer"] = frame_share.Writer(frame_share.name_for(os.getppid()), *pixels.shape[:2])
            if os.environ.get("OPENDIVE_REFLEX_CHILD", "1") != "0":
                _share["reflex"] = _Reflex(writer.shm.buf)
        writer.offer(pixels, captured_at)
    except Exception:  # noqa: BLE001 - sharing is an extra; the client's own frames never depend on it
        _share["writer"] = _share.get("writer")


if os.environ.get("OPENDIVE_FRAME_SHARE", "1") != "0":
    from vla_client import screen as _screen

    _stock_put = _screen.FrameSlot.put

    def _put(self, pixels, captured_at):
        _stock_put(self, pixels, captured_at)
        _offer(self, pixels, captured_at)

    _screen.FrameSlot.put = _put

    _stock_read = capture.read_complete_frame

    def _read(sample_buffer):
        try:  # the frame's own presentation time, on the host clock that time.monotonic() also reads
            import CoreMedia

            _share["pts"] = CoreMedia.CMTimeGetSeconds(CoreMedia.CMSampleBufferGetPresentationTimeStamp(sample_buffer))
        except Exception:  # noqa: BLE001
            _share["pts"] = None
        return _stock_read(sample_buffer)

    capture.read_complete_frame = _read

    _stock_copy = capture.copy_pixels

    def _copy(image):
        # a reflex job and the shared frame both work on ScreenCaptureKit's own buffer, before the client's copy: the
        # reflex gets the frame ~1 ms sooner, and nothing is copied twice for it
        try:
            writer = _share.get("writer")
            if writer is not None:
                import numpy as np

                width, height = capture.Quartz.CVPixelBufferGetWidth(image), capture.Quartz.CVPixelBufferGetHeight(image)
                row = capture.Quartz.CVPixelBufferGetBytesPerRow(image)
                base = capture.Quartz.CVPixelBufferGetBaseAddress(image)
                view = np.frombuffer(base.as_buffer(row * height), dtype=np.uint8).reshape(height, row)[:, : width * 4]
                view = view.reshape(height, width, 4)
                _follow_rate(writer)
                reflex = _share.get("reflex")
                if reflex is not None and view.shape == (writer.height, writer.width, 4):
                    reflex.step(view, _share.get("pts") or 0.0)
                if writer.offer(view, _share.get("pts") or 0.0):
                    _share["offered"] = True
        except Exception:  # noqa: BLE001
            pass
        return _stock_copy(image)

    capture.copy_pixels = _copy

# ScreenCaptureKit hands frames over on this process's dispatch queue: give it the user-interactive service class
# (the class of the UI's own threads), so a busy Mac does not delay the frames the reflex waits for.
_stock_queue_create = capture.libdispatch.dispatch_queue_create


def _queue_create(label, attr):
    if attr is None:
        try:
            attr = capture.libdispatch.dispatch_queue_attr_make_with_qos_class(None, 0x21, 0)  # QOS_CLASS_USER_INTERACTIVE
        except Exception:  # noqa: BLE001
            attr = None
    return _stock_queue_create(label, attr)


capture.libdispatch.dispatch_queue_create = _queue_create

if os.environ.get("OPENDIVE_OVERLAY_IN_FRAME", "0") != "1":
    capture.match_display = _match
    capture.whole_display_filter = _without_pip

_stock_configure = capture.SckStream.configure


def _configure(self, display):
    _share["sck"], _share["display"] = self, display  # kept so the rate can change while the stream runs
    config = _stock_configure(self, display)
    config.setShowsCursor_(False)
    return config


def _follow_rate(writer) -> None:
    """Capture at the rate the harness asks for (opendive.capture_rate): full while Pip acts, slow while it waits."""
    import struct

    from opendive import frame_share

    fps = struct.unpack_from("<I", writer.shm.buf, frame_share.RATE_AT)[0]
    sck = _share.get("sck")
    if not fps or sck is None or getattr(sck, "stream", None) is None or round(sck.fps) == fps:
        return
    from vla_client import config as client_config

    sck.fps = float(fps)
    watch = getattr(sck, "watch", None)
    if watch is not None:  # fewer frames: allow a longer quiet spell before the stream counts as stalled
        watch.limit_s = max(watch.limit_s, client_config.SILENT_FRAME_INTERVALS / fps)
    sck.stream.updateConfiguration_completionHandler_(sck.configure(_share["display"]), lambda error: None)


capture.SckStream.configure = _configure

if __name__ == "__main__":
    capture.main()
