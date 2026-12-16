"""Open-P2P (Elefant AI's Pixel2Play 150M, MIT): a small policy that plays 3D games from screen frames at 20 Hz.

A clean-room port of the online inference path (conv tokenizer, 10-layer trunk with a ring-buffer KV cache,
3-layer autoregressive action decoder), measured at ~22 ms a step on an M3 (MPS, bf16, pipeline + trim + compile).
Each step it sees one 192x192 RGB frame and answers keys (W A S D, Space, 1-4, E F Q Z, arrows, Shift), mouse
buttons and a relative mouse move.

Torch stays out of the harness: the policy runs in its own process (`opendive game-hand-server`, see server.py),
in an environment uv builds on first use from the pins below. Modules here:
    vocab.py     the action vocabulary and the bin -> pixel mapping (numpy only)
    frames.py    a captured BGRA frame -> the policy's 192x192 RGB input (numpy + Pillow, harness side)
    protocol.py  length-prefixed JSON messages over a Unix socket (stdlib)
    model.py     the policy itself (torch)
    server.py    the policy process (torch)
    convert.py   upstream checkpoint -> model.safetensors (torch)

Text instructions: the model can take a 768-d instruction vector (EmbeddingGemma-300M, see model.py
P2PRunner.set_instruction). That encoder is gated on Hugging Face and not shipped, so OPENDIVE runs the policy in
no-instruction mode (its learned "no text" embedding).
"""

from __future__ import annotations

import os
from pathlib import Path

HOME = Path.home() / ".opendive"
WEIGHTS = Path(os.environ.get("OPENDIVE_P2P_WEIGHTS", HOME / "models" / "open-p2p" / "model.safetensors"))
SOCKET = Path(os.environ.get("OPENDIVE_P2P_SOCKET", HOME / "run" / "game-hand.sock"))
LOG = Path.home() / "Library" / "Logs" / "OPENDIVE" / "game-hand-server.log"

# The upstream checkpoint on Hugging Face (MIT), and where `hf download` / huggingface_hub put it
HF_REPO = "elefantai/open-p2p"
HF_FILE = "150M/checkpoint-step=00500000.ckpt"
HF_CACHE_GLOB = "models--elefantai--open-p2p/snapshots/*/" + HF_FILE

# The policy process's environment (uv builds it once, then reuses its cache). These are the versions it was
# measured with; OPENDIVE_P2P_PYTHON / OPENDIVE_P2P_PACKAGES (space-separated) override them.
PYTHON = os.environ.get("OPENDIVE_P2P_PYTHON", "3.12")
PACKAGES = tuple(os.environ.get("OPENDIVE_P2P_PACKAGES", "torch==2.15.0 numpy==2.5.5 safetensors==0.8.0").split())

HZ = 20.0  # the rate the policy was trained at: one step per 50 ms
FRAME_SIDE = 192  # its input: 192x192 RGB, the game's frame stretched (no letterbox)
FRAME_BYTES = FRAME_SIDE * FRAME_SIDE * 3


def import_root() -> Path:
    """The folder that holds the `opendive` package: on the policy process's PYTHONPATH, so it imports this
    package without the harness's own environment."""
    return Path(__file__).resolve().parent.parent.parent


def uv_command(uv: str, module: str, *args: str, extra: tuple[str, ...] = ()) -> list[str]:
    """`uv run` of one of this package's modules in the policy's own environment (torch, safetensors, numpy)."""
    withs = [part for package in (*PACKAGES, *extra) for part in ("--with", package)]
    return [uv, "run", "--no-project", "--python", PYTHON, *withs, "python", "-m", module, *args]
