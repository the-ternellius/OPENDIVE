"""The Dexter client's screen-capture child process, with the mouse cursor left out of the frames.

The stock child draws the cursor into every frame. Measured offline on 24 visible-text targets (smaller input), Dexter
hit 16 with the cursor drawn in the frame, 18 with it only in the fovea, and 20 with no cursor at all. A frame without
the cursor also stays the same while the cursor flies, so the frame cache is not dropped after every big jump (two full
encodes per click before). The cursor's place still reaches the model through its cursor history.

Started by the client as `python -m opendive.capture_child ...` in place of `vla_client.mac.capture` (see vla.py);
OPENDIVE_CURSOR_IN_FRAME=1 keeps the stock child.
"""

from vla_client.mac import capture

_stock_configure = capture.SckStream.configure


def _configure(self, display):
    config = _stock_configure(self, display)
    config.setShowsCursor_(False)
    return config


capture.SckStream.configure = _configure

if __name__ == "__main__":
    capture.main()
