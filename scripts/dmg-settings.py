# dmgbuild settings for the OpenPeeP installer (used by scripts/build-dmg.sh): the app on the left, Applications on the
# right, over the background the app renders itself (Snapshots.dmgBackground).
import os.path

app = defines["app"]  # noqa: F821 (dmgbuild passes `defines`)
background = defines["background"]  # noqa: F821
icon = defines["icon"]  # noqa: F821

format = "UDZO"
filesystem = "HFS+"
files = [app]
symlinks = {"Applications": "/Applications"}
icon_locations = {os.path.basename(app): (170, 226), "Applications": (490, 226)}
window_rect = ((200, 140), (660, 420))
default_view = "icon-view"
show_status_bar = False
show_tab_view = False
show_toolbar = False
show_pathbar = False
show_sidebar = False
icon_size = 112
text_size = 13
