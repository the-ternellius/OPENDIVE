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
