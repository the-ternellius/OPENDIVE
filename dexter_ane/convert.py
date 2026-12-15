"""Convert Dexter-1's vision tower to a Core ML model for the Neural Engine, for one patch grid.

Run inside the Dexter server's environment with coremltools added (scripts/setup-ane.sh does this):
    python convert.py --grid 36x54 --out ~/.opendive/ane

It reads the vision weights from the Dexter-1 checkpoint (through the server's MLX loader), builds the tower in
Apple's Neural Engine layout (1x1 convolutions, heads split, attention in chunks of 256 queries, rotary and position
tables as constants), checks it against the MLX tower on random patches, converts it to an fp16 mlprogram and
compiles it to frame_<H>x<W>.mlmodelc. The first load on this Mac then compiles it for the Neural Engine (~45 s).
"""

import argparse
import os
import shutil
import sys
import tempfile
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def vision_weights() -> dict:
    """The vision tower's parameters as numpy arrays, named like dexter_mlx's VisionTower."""
    import mlx.core as mx
    from mlx.utils import tree_flatten

    from dexter_server.config import CAPTURE_SIZES
    from dexter_server.mlx_runner import MlxRunner
    from dexter_server.runner import download_model_dir

    runner = MlxRunner.load(download_model_dir(), mx.float32, CAPTURE_SIZES)
    return {k: np.array(v.astype(mx.float32)) for k, v in tree_flatten(runner.backbone.visual.parameters())}, runner


def frame_grid(runner, display_w: int, display_h: int) -> tuple[int, int]:
    """The frame's patch grid for the capture size the Dexter client uses on a display of this shape."""
    import io

    from PIL import Image

    from dexter_server.config import CAPTURE_SIZES
    from dexter_server.runner import Fire

    size = min(CAPTURE_SIZES, key=lambda c: (abs(c.width / c.height - display_w / display_h), abs(c.width - display_w)))
    buffer = io.BytesIO()
    Image.new("RGB", (size.width, size.height), (200, 200, 200)).save(buffer, format="JPEG")
    cfg = runner.model_config
    states = [[0.5, 0.5, 0.0, 0.0, 0.0][: cfg.action_dim]] * cfg.n_history_cursor_states
    fire = Fire(jpegs=[buffer.getvalue()] * 2, states=states, times=[t / 30 for t in range(cfg.n_history_cursor_states)],
                instruction_start=0, task="Click")
    frame = runner.prepare(fire).inputs.frame
    print(f"capture size {size.width}x{size.height}", flush=True)
    return frame.height, frame.width


def main() -> None:
    import coremltools as ct
    import torch

    from ane_vision import Tower

    parser = argparse.ArgumentParser()
    parser.add_argument("--grid", help="patch grid HxW, e.g. 36x54")
    parser.add_argument("--display", help="display size in points WxH, e.g. 1512x982: the grid is worked out from it")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = os.path.expanduser(args.out)
    os.makedirs(out, exist_ok=True)
    weights, runner = vision_weights()
    if args.grid:
        height, width = (int(v) for v in args.grid.lower().split("x"))
    else:
        height, width = frame_grid(runner, *(int(v) for v in args.display.lower().split("x")))
    print(f"frame grid {height}x{width}", flush=True)
    torch.set_grad_enabled(False)
    tower = Tower(weights, height, width, "ane", query_chunks=-256).eval()
    patches = np.random.default_rng(0).uniform(-1, 1, (height * width, 1536)).astype(np.float32)
    # check the PyTorch tower against the MLX one before converting
    import mlx.core as mx

    reference = np.array(runner.backbone.visual(mx.array(patches), height, width).astype(mx.float32))
    ours = tower(torch.tensor(patches)).numpy()
    error = np.abs(ours - reference).max() / (np.abs(reference).max() + 1e-9)
    print(f"PyTorch tower vs MLX: max relative error {error:.2e}", flush=True)
    if error > 1e-3:
        raise SystemExit("the PyTorch tower does not match the MLX tower; not converting")
    started = time.time()
    traced = torch.jit.trace(tower, torch.tensor(patches))
    model = ct.convert(
        traced,
        convert_to="mlprogram",
        inputs=[ct.TensorType(name="patches", shape=patches.shape, dtype=np.float16)],
        outputs=[ct.TensorType(name="tokens", dtype=np.float16)],
        compute_precision=ct.precision.FLOAT16,
        minimum_deployment_target=ct.target.macOS15,
        compute_units=ct.ComputeUnit.CPU_AND_NE,
    )
    with tempfile.TemporaryDirectory() as work:
        package = os.path.join(work, "frame.mlpackage")
        model.save(package)
        compiled = ct.models.utils.compile_model(package)
        target = os.path.join(out, f"frame_{height}x{width}.mlmodelc")
        shutil.rmtree(target, ignore_errors=True)
        shutil.move(str(compiled), target)
    print(f"converted and compiled in {time.time() - started:.0f} s -> {target}", flush=True)


if __name__ == "__main__":
    main()
