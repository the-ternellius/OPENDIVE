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


def _offer(slot, pixels, captured_at) -> None:
    if _share.pop("offered", False):
        return  # already shared straight from the capture buffer (_copy below)
    captured_at = _share.get("pts") or captured_at  # when ScreenCaptureKit captured it, not when it reached us
    try:
        writer = _share.get("writer")
        if writer is None:
            from opendive import frame_share

            writer = _share["writer"] = frame_share.Writer(frame_share.name_for(os.getppid()), *pixels.shape[:2])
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
        # share the frame from ScreenCaptureKit's own buffer first, before the client's copy: the reflex gets it ~1 ms
        # sooner, and nothing is copied twice for it
        try:
            writer = _share.get("writer")
            if writer is not None:
                import numpy as np

                width, height = capture.Quartz.CVPixelBufferGetWidth(image), capture.Quartz.CVPixelBufferGetHeight(image)
                row = capture.Quartz.CVPixelBufferGetBytesPerRow(image)
                base = capture.Quartz.CVPixelBufferGetBaseAddress(image)
                view = np.frombuffer(base.as_buffer(row * height), dtype=np.uint8).reshape(height, row)[:, : width * 4]
                if writer.offer(view.reshape(height, width, 4), _share.get("pts") or 0.0):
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
    config = _stock_configure(self, display)
    config.setShowsCursor_(False)
    return config


capture.SckStream.configure = _configure

if __name__ == "__main__":
    capture.main()
