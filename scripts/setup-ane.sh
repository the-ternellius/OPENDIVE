#!/bin/zsh
# Puts Dexter-1's frame encoder on the Apple Neural Engine (optional, once, a few minutes):
# builds the small Core ML bridge and converts the vision tower for this display's frame grid into ~/.opendive/ane.
# The Dexter server (harness/src/opendive/dexter_fast.py) then encodes frames there (~87 ms instead of ~200 ms on a
# base M3, alongside the GPU) and falls back to MLX for anything else. OPENDIVE_DEXTER_ANE=0 turns it off.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$HOME/.opendive/ane"
mkdir -p "$OUT"

echo "building the Core ML bridge"
xcrun clang -O2 -fobjc-arc -dynamiclib -framework Foundation -framework CoreML \
  "$ROOT/dexter_ane/ane_bridge.m" -o "$OUT/libane_bridge.dylib"

SRC=$(cd "$ROOT/harness" && uv run --quiet python -c "from opendive.config import DEXTER_SERVER_SOURCE as s; print(s)")
DISPLAY_SIZE=$(cd "$ROOT/harness" && uv run --quiet python -c "
import Quartz
b = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
print(f'{int(b.size.width)}x{int(b.size.height)}')")
echo "converting the vision tower for a ${DISPLAY_SIZE} display (a few minutes)"
HF_HUB_OFFLINE=1 uv tool run --quiet --python 3.13 --from "$SRC" --with "coremltools==9.0" \
  python "$ROOT/dexter_ane/convert.py" --display "$DISPLAY_SIZE" --out "$OUT"

echo "compiling it for the Neural Engine (the first load takes ~45 s)"
uv tool run --quiet --python 3.13 --from "$SRC" python - "$OUT" <<'PY'
import ctypes, glob, sys, time
out = sys.argv[1]
lib = ctypes.CDLL(f"{out}/libane_bridge.dylib")
lib.ane_load.restype = ctypes.c_void_p
lib.ane_load.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
for path in glob.glob(f"{out}/frame_*.mlmodelc"):
    err = ctypes.create_string_buffer(512)
    t = time.time()
    if not lib.ane_load(path.encode(), 3, err, len(err)):
        raise SystemExit(f"could not load {path}: {err.value.decode()}")
    print(f"ready: {path} ({time.time() - t:.0f} s)")
PY
echo "done: restart the Dexter server (uv run opendive dexter-server) to use it"
