"""The game hand's policy process: loads Open-P2P once, warms it up, then answers steps over a Unix socket.

It runs in its own uv environment (torch, safetensors, numpy: opendive.p2p.PACKAGES), never in the harness's:
`opendive game-hand-server` runs it in the foreground; the harness starts it on first use with --idle-exit, so a
process it started does not outlive its use by long. One game at a time: the policy keeps the last 200 steps of the
game in its KV cache, and every new connection's "reset" starts a new episode.

    python -m opendive.p2p.server --socket ~/.opendive/run/game-hand.sock --weights <model.safetensors>
    python -m opendive.p2p.server --bench 300      N steps on a dummy frame in this process (no socket), then exit

Torch is imported only to load the policy, so the socket loop itself is tested with a fake policy in the harness.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import socket
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

from opendive.p2p import FRAME_BYTES, FRAME_SIDE, HZ, SOCKET, WEIGHTS, protocol

WARM_STEPS = 40  # compiles every graph the steps use (first frame, merged passes) before the first game


def log(text: str) -> None:
    print(f"game hand: {text}", file=sys.stderr, flush=True)


class Policy:
    """The P2P runner behind the socket (bf16 on MPS, pipeline + last-layer trim + compiled layer math)."""

    def __init__(self, weights: Path, device: str = "auto", dtype: str = "bf16", compile_: bool = True,
                 seed: int | None = None) -> None:  # fmt: skip
        import torch

        from opendive.p2p import model

        if device == "auto":
            device = "mps" if torch.backends.mps.is_available() else "cpu"
        self.torch = torch
        self.rng = np.random.default_rng(seed)
        started = time.monotonic()
        policy = model.load_policy(str(weights))
        torch_dtype = torch.bfloat16 if dtype == "bf16" else torch.float32
        self.runner = model.P2PRunner(policy, device, torch_dtype, pipeline=True, trim_last_layer=True,
                                      compile=compile_, seed=seed)  # fmt: skip
        self.instruction = False
        self.info = {"model": "open-p2p-150M", "device": device, "dtype": dtype, "compile": compile_, "hz": HZ,
                     "weights": str(weights), "torch": torch.__version__, "python": sys.executable}  # fmt: skip
        log(f"loaded {weights} on {device} ({dtype}) in {time.monotonic() - started:.1f} s")

    def warm(self, steps: int = WARM_STEPS) -> None:
        started = time.monotonic()
        frame = np.zeros((FRAME_SIDE, FRAME_SIDE, 3), np.uint8)
        for _ in range(steps):
            self.runner.step(frame)
        self.reset(None)
        log(f"warmed up in {time.monotonic() - started:.1f} s ({steps} steps)")

    def reset(self, instruction: list[float] | None) -> None:
        self.runner.reset()
        vector = None if instruction is None else self.torch.tensor(instruction, dtype=self.torch.float32)
        self.runner.set_instruction(vector)
        self.instruction = vector is not None

    def step(self, frame: np.ndarray) -> dict[str, Any]:
        from opendive.p2p.vocab import indices_to_action

        result = self.runner.step(frame)
        action = indices_to_action(result.indices, rng=self.rng)
        return {"keys": action.keys, "buttons": action.mouse_buttons, "dx": action.mouse_dx, "dy": action.mouse_dy,
                "indices": action.indices}  # fmt: skip


def bench(policy: Any, steps: int) -> dict[str, Any]:
    """`steps` policy steps on one dummy frame (noise), timed end to end in this process; the episode restarts."""
    frame = np.random.default_rng(0).integers(0, 256, (FRAME_SIDE, FRAME_SIDE, 3), dtype=np.uint8)
    policy.reset(None)
    times = []
    for _ in range(max(1, steps)):
        started = time.perf_counter()
        policy.step(frame)
        times.append((time.perf_counter() - started) * 1000)
    policy.reset(None)
    ordered = sorted(times)

    def pct(p: float) -> float:
        return round(ordered[min(len(ordered) - 1, int(p * len(ordered)))], 2)

    budget = 1000 / HZ
    return {"steps": len(times), "median_ms": round(statistics.median(times), 2), "p95_ms": pct(0.95),
            "p99_ms": pct(0.99), "max_ms": round(ordered[-1], 2), "mean_ms": round(statistics.fmean(times), 2),
            "over_budget": sum(t > budget for t in times)}  # fmt: skip


def _session(policy: Any, conn: socket.socket) -> None:
    """Answer one client's requests until it hangs up."""
    while True:
        try:
            header, payload = protocol.recv(conn)
        except (EOFError, ConnectionError, OSError, protocol.ProtocolError, ValueError):
            return
        op = header.get("op")
        try:
            if op == "hello":
                answer = {"ok": True, "pid": os.getpid(), "instruction": policy.instruction, **policy.info}
            elif op == "reset":
                instruction = header.get("instruction")
                if instruction is not None and (not isinstance(instruction, list) or len(instruction) != 768):
                    raise ValueError("an instruction is a 768-d EmbeddingGemma vector, or null")
                policy.reset(instruction)
                answer = {"ok": True}
            elif op == "step":
                if len(payload) != FRAME_BYTES:
                    raise ValueError(f"a step takes {FRAME_SIDE}x{FRAME_SIDE}x3 RGB bytes, got {len(payload)}")
                frame = np.frombuffer(payload, np.uint8).reshape(FRAME_SIDE, FRAME_SIDE, 3)
                started = time.perf_counter()
                answer = {"ok": True, **policy.step(frame), "ms": round((time.perf_counter() - started) * 1000, 2)}
            elif op == "bench":
                answer = {"ok": True, **bench(policy, int(header.get("steps", 300)))}
            else:
                answer = {"ok": False, "error": f"unknown op {op!r}"}
        except Exception as error:  # noqa: BLE001 - the client gets the reason, the process keeps serving
            answer = {"ok": False, "error": f"{type(error).__name__}: {error}"}
        try:
            protocol.send(conn, answer)
        except OSError:
            return


def answering(path: Path, timeout_s: float = 0.5) -> bool:
    """Whether a policy process already answers on `path`."""
    with contextlib.suppress(OSError, EOFError, protocol.ProtocolError, ValueError):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout_s)
            sock.connect(str(path))
            protocol.request(sock, {"op": "hello"})
            return True
    return False


def serve(policy: Any, path: Path, idle_exit_s: float | None = None, ready: Any = None) -> int:
    """Answer clients on `path` one at a time; returns after `idle_exit_s` without a client (None: never)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.exists() and answering(path):
        log(f"another policy process already answers on {path}")
        return 1
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    os.chmod(path, 0o600)
    inode = path.stat().st_ino
    server.listen(4)
    log(f"ready on {path}" + (f" (exits after {idle_exit_s:g} s without a game)" if idle_exit_s else ""))
    if ready is not None:
        ready()
    try:
        while True:
            server.settimeout(idle_exit_s)
            try:
                conn, _ = server.accept()
            except TimeoutError:
                log(f"no game for {idle_exit_s:g} s: exiting")
                return 0
            conn.settimeout(None)
            with conn:
                _session(policy, conn)
    finally:
        server.close()
        with contextlib.suppress(OSError):
            if path.stat().st_ino == inode:  # still ours (not a newer process's socket)
                path.unlink()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="opendive.p2p.server", description=__doc__.split("\n\n")[0])
    parser.add_argument("--socket", type=Path, default=SOCKET)
    parser.add_argument("--weights", type=Path, default=WEIGHTS)
    parser.add_argument("--device", default="auto", choices=("auto", "mps", "cpu"))
    parser.add_argument("--dtype", default="bf16", choices=("bf16", "fp32"))
    parser.add_argument("--no-compile", action="store_true")
    parser.add_argument("--idle-exit", type=float, default=0.0, help="exit after this many seconds with no game")
    parser.add_argument("--bench", type=int, default=0, help="time this many steps in this process, then exit")
    parser.add_argument("--seed", type=int)
    args = parser.parse_args(argv)
    if not args.weights.exists():
        log(f"no weights at {args.weights}: run `opendive game-hand-weights` first")
        return 2
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # the socket file is removed on the way out
    policy =Policy(args.weights, args.device, args.dtype, not args.no_compile, args.seed)
    policy.warm()
    if args.bench:
        result = bench(policy, args.bench)
        print(" ".join(f"{k}={v}" for k, v in {**policy.info, **result}.items()), flush=True)
        return 0
    return serve(policy, args.socket, args.idle_exit or None)


if __name__ == "__main__":
    sys.exit(main())
