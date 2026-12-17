#!/bin/zsh
# Builds build/OpenPeeP-<version>.dmg: the app with its brain inside, so a Mac needs no Python, uv or Terminal.
#   - a standalone CPython 3.12 (python-build-standalone, the one uv installs) in Contents/Resources/runtime
#   - the harness and its runtime libraries in Contents/Resources/site
#   - signed ad-hoc: a public build carries no personal certificate (and without a Developer ID it cannot be
#     notarized anyway, so the first open goes through System Settings → Privacy & Security → Open Anyway)
# Optional parts stay out and come on demand: the fast speech recognizer (GPL, scripts/setup-asr.sh; Apple's
# recognizer works without it) and the Dexter-1 hands server.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/harness/pyproject.toml" | head -1)"
STAGE="$ROOT/build/dmg"
APP="$STAGE/OpenPeeP.app"
DMG="$ROOT/build/OpenPeeP-$VERSION.dmg"
PYVER="3.12"

# 1. the app itself (the developer build keeps its own signature; only this copy is re-signed ad-hoc in step 4)
"$ROOT/scripts/build-app.sh"
rm -rf "$STAGE"; mkdir -p "$STAGE"
cp -R "$ROOT/build/OPENDIVE.app" "$APP"
/usr/libexec/PlistBuddy -c "Delete :OPENDIVEHarnessPath" "$APP/Contents/Info.plist"  # no source tree on other Macs
RES="$APP/Contents/Resources"
cp "$ROOT/LICENSE" "$RES/LICENSE"
# Drop the local build paths from the Swift debug map before signing the distribution copy.
strip -S "$APP/Contents/MacOS/OPENDIVE"

# 2. a standalone Python
uv python install "$PYVER" > /dev/null
PYBIN="$(uv python find --managed-python "$PYVER")"
PYHOME="$(cd "$(dirname "$PYBIN")/.." && pwd)"
mkdir -p "$RES/runtime"
rsync -a --exclude 'lib/python3.*/test' --exclude 'lib/python3.*/idlelib' --exclude 'lib/python3.*/tkinter' \
  --exclude 'lib/python3.*/turtledemo' --exclude 'lib/python3.*/ensurepip' --exclude 'lib/python3.*/lib2to3' \
  --exclude 'lib/tcl*' --exclude 'lib/tk*' --exclude 'lib/itcl*' --exclude 'lib/thread*' --exclude 'include' \
  --exclude 'share' --exclude '__pycache__' --exclude 'bin/idle*' --exclude 'bin/pydoc*' --exclude 'bin/2to3*' \
  "$PYHOME/" "$RES/runtime/"
[[ -x "$RES/runtime/bin/python3" ]] || ln -s "python$PYVER" "$RES/runtime/bin/python3"
install_name_tool -id "@rpath/libpython$PYVER.dylib" "$RES/runtime/lib/libpython$PYVER.dylib"
# uv patches sysconfig for the developer's install. Resolve that prefix at runtime on the destination Mac.
"$PYBIN" - "$RES/runtime/lib/python$PYVER" "$PYHOME" <<'PY'
import pathlib, sys
config, = pathlib.Path(sys.argv[1]).glob("_sysconfigdata_*.py")
source = config.read_text()
if sys.argv[2] in source:
    config.write_text(source.replace(sys.argv[2], "@RUNTIME@") + """
import sys
for key, value in build_time_vars.items():
    if isinstance(value, str):
        build_time_vars[key] = value.replace("@RUNTIME@", sys.base_prefix)
""")
PY

# 3. the harness and its runtime libraries at the versions in uv.lock, with the Dexter client (Apache-2.0): its
#    ScreenCaptureKit stream feeds the reflex clicks and the live frames, so without it the app is much slower.
#    No dev tools.
uv export --project "$ROOT/harness" --frozen --no-default-groups --group dexter --no-emit-project --no-hashes \
  --quiet -o "$STAGE/requirements.txt"
uv pip install --quiet --python "$RES/runtime/bin/python3" --target "$RES/site" -r "$STAGE/requirements.txt"
uv pip install --quiet --python "$RES/runtime/bin/python3" --target "$RES/site" --no-deps "$ROOT/harness"
find "$RES/site" -type d \( -name tests -o -name test -o -name __pycache__ \) -prune -exec rm -rf {} +
rm -rf "$RES/site/bin"
rm -f "$RES/site/opendive-$VERSION.dist-info/direct_url.json"

# 4. sign every Mach-O inside, then the app (ad-hoc)
find "$RES/runtime" "$RES/site" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) -print0 |
  while IFS= read -r -d '' f; do
    if file -b "$f" | grep -q 'Mach-O'; then codesign --force --sign - "$f" > /dev/null 2>&1; fi
  done
PYTHONPATH="$RES/site" "$RES/runtime/bin/python3" -Bs -c 'import sysconfig, opendive.server, opendive.planner, opendive.vla, vla_client.mac.capture; sysconfig.get_config_vars(); print("brain imports fine")'
codesign --force --deep --sign - "$APP" > /dev/null
codesign --verify --deep --strict "$APP" && echo "signature ok (ad-hoc)"

# 5. the installer window, drawn by the app
"$APP/Contents/MacOS/OPENDIVE" --snapshot "$STAGE/art" > /dev/null
tiffutil -cathidpicheck "$STAGE/art/dmg-background.png" "$STAGE/art/dmg-background@2x.png" -out "$STAGE/background.tiff" > /dev/null
rm -f "$DMG"
uvx --from 'dmgbuild==1.6.5' dmgbuild -s "$ROOT/scripts/dmg-settings.py" \
  -D app="$APP" -D background="$STAGE/background.tiff" -D icon="$RES/AppIcon.icns" "OpenPeeP" "$DMG"
(cd "$ROOT/build" && shasum -a 256 "$(basename "$DMG")" > SHA256SUMS)
echo "Built $DMG ($(du -h "$DMG" | cut -f1)); $(cat "$ROOT/build/SHA256SUMS")"
