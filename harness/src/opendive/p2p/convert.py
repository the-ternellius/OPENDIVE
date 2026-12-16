"""The upstream checkpoint -> the game hand's model.safetensors (torch; runs in the policy's own environment).

`opendive game-hand-weights` runs it. The source is the 150M Lightning checkpoint of Open-P2P on Hugging Face
(elefantai/open-p2p, MIT), found in the Hugging Face cache, given with --checkpoint, or fetched with --download.
It is read only with torch.load(weights_only=True): tensors, no code. The optimizer state is dropped, and so is the
second copy of the ConvTokenizer (upstream registers the module twice; the copies are checked to be bit-identical):
378 tensors, 183.2 M parameters, 733 MB, in their original dtypes (fp32, bf16 where upstream declares bf16).
"""

from __future__ import annotations

import argparse
import glob
import os
import sys
from pathlib import Path

from opendive.p2p import HF_CACHE_GLOB, HF_FILE, HF_REPO, WEIGHTS

ALIAS = "bc_transformer.image_tokenizer."  # the duplicate registration of image_tokenizer.*


def hf_cache() -> Path:
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"])
    return Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub"


def find_checkpoint() -> Path | None:
    found = sorted(glob.glob(str(hf_cache() / HF_CACHE_GLOB)))
    return Path(found[-1]) if found else None


def download() -> Path:
    from huggingface_hub import hf_hub_download  # only in the environment `--download` runs in

    return Path(hf_hub_download(HF_REPO, HF_FILE))


def convert(source: Path, target: Path) -> tuple[int, int]:
    """Write the model's tensors of `source` to `target` (atomically); returns (tensors, parameters)."""
    import torch
    from safetensors.torch import save_file

    checkpoint = torch.load(source, weights_only=True, map_location="cpu", mmap=True)
    state = checkpoint["state_dict"]
    out = {}
    for key, value in state.items():
        if key.startswith(ALIAS):
            twin = "image_tokenizer." + key[len(ALIAS):]
            if twin not in state or not torch.equal(state[twin], value):
                raise ValueError(f"{key} is not an identical copy of {twin}")
            continue
        out[key] = value.contiguous().clone()
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    save_file(out, str(partial), metadata={"source": source.name, "global_step": str(checkpoint.get("global_step"))})
    partial.replace(target)
    return len(out), sum(v.numel() for v in out.values())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="opendive game-hand-weights", description=__doc__.split("\n\n")[0])
    parser.add_argument("--checkpoint", type=Path, help="the upstream .ckpt (default: the Hugging Face cache)")
    parser.add_argument("--download", action="store_true", help=f"fetch {HF_REPO}/{HF_FILE} (2.2 GB) first")
    parser.add_argument("--out", type=Path, default=WEIGHTS)
    parser.add_argument("--force", action="store_true", help="convert again even if the weights are there")
    args = parser.parse_args(argv)
    if args.out.exists() and not args.force:
        print(f"the game hand's weights are already at {args.out} (--force converts again)")
        return 0
    source = args.checkpoint or (download() if args.download else find_checkpoint())
    if source is None or not Path(source).exists():
        print(f"no Open-P2P checkpoint found in {hf_cache()}.\nFetch it (2.2 GB, MIT) with\n"
              f"    opendive game-hand-weights --download\nor `hf download {HF_REPO} {HF_FILE}`, "
              "then run this again (or pass --checkpoint).", file=sys.stderr)  # fmt: skip
        return 1
    print(f"converting {source} ...", flush=True)
    tensors, parameters = convert(Path(source), args.out)
    print(f"wrote {args.out}: {tensors} tensors, {parameters / 1e6:.1f} M parameters, "
          f"{args.out.stat().st_size / 1e6:.0f} MB")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
