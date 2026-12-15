#!/bin/zsh
# Puts Dexter-1's frame encoder on the Apple Neural Engine (optional, once, a few minutes):
# builds the small Core ML bridge and converts the vision tower for every frame grid the server uses into
# ~/.opendive/ane.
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
# The server fits every view (the whole display, or an app's window for "area":"window") to one of four frame sizes:
# 864x576, 800x608, 896x544 and 960x512 pixels, patch grids 36x54, 38x50, 34x56 and 32x60. One model per grid puts
# every view on the Neural Engine (a new screen: ~0.9 s instead of ~1.4 s on a base M3).
for GRID in 36x54 38x50 34x56 32x60; do
  if [ -d "$OUT/frame_$GRID.mlmodelc" ]; then echo "grid $GRID: already converted"; continue; fi
  echo "converting the vision tower for grid $GRID (about two minutes)"
  HF_HUB_OFFLINE=1 uv tool run --quiet --python 3.13 --from "$SRC" --with "coremltools==9.0" \
    python "$ROOT/dexter_ane/convert.py" --grid "$GRID" --out "$OUT"
done

echo "compiling them for the Neural Engine (the first load of each takes ~45-60 s)"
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
