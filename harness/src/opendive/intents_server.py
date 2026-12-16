"""The instant-intent process: Qwen3-Embedding-0.6B (multilingual, from the local Hugging Face cache) scores a
half-said request against the safe first steps in opendive.intent_labels, in ~20 ms. It runs in its own uv
environment (torch, transformers), never in the harness's, and talks newline-delimited JSON over a Unix socket:

    {"texts": ["open Spotlight and", "..."]}  ->  {"scores": {"open Spotlight search": 0.97, ...}, "ms": 18}

Each label's score is its best match over the texts (the request as heard, and in Latin letters). The process exits
when its parent (the harness) is gone, or after --idle-exit seconds without a request.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import socket
import threading
import time

from opendive.intent_labels import LABELS, PREFIX

SEQ = 48  # tokens: the instruction (~15) and a spoken phrase
MODEL_GLOB = os.path.expanduser("~/.cache/huggingface/hub/models--Qwen--Qwen3-Embedding-0.6B/snapshots/*/")


def load():
    import torch
    from transformers import AutoModel, AutoTokenizer

    paths = glob.glob(MODEL_GLOB)
    if not paths:
        raise SystemExit("Qwen3-Embedding-0.6B is not in the Hugging Face cache")
    device = "mps" if torch.backends.mps.is_available() else "cpu"
    print(f"intents: device {device}, torch {torch.__version__}", flush=True)
    tok = AutoTokenizer.from_pretrained(paths[0], local_files_only=True, padding_side="left")
    model = AutoModel.from_pretrained(paths[0], local_files_only=True, dtype=torch.float16).to(device).eval()

    def embed_one(text: str):
        ids = tok(PREFIX + text, truncation=True, max_length=SEQ, return_tensors="pt")["input_ids"].to(device)
        with torch.no_grad():
            out = model(input_ids=ids).last_hidden_state[:, -1]  # last-token pooling, as Qwen3-Embedding is trained
        return torch.nn.functional.normalize(out.float(), dim=-1)

    def embed(texts: list[str]):
        # one phrase at a time, unpadded: padding made every request ~200 ms on the GPU (masked attention), against
        # ~15 ms for a phrase alone
        return torch.cat([embed_one(t) for t in texts])

    labels = embed(list(LABELS))
    # the GPU prepares its kernels once per input length (200-300 ms each): do it now for every length a spoken
    # phrase can have, so no request pays it later
    for length in range(4, SEQ + 1):
        with torch.no_grad():
            model(input_ids=torch.full((1, length), 1000, dtype=torch.long, device=device))

    def score(texts: list[str]) -> dict[str, float]:
        sims = (embed(texts) @ labels.T).max(dim=0).values.tolist()
        return {label: round(sim, 4) for label, sim in zip(LABELS, sims)}

    return score


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--socket", required=True)
    p.add_argument("--parent", type=int, default=0)
    p.add_argument("--idle-exit", type=float, default=1800.0)
    args = p.parse_args()
    started = time.monotonic()
    last = [time.monotonic()]
    # every GPU call from one thread: torch on the Mac's GPU sets itself up per calling thread, and a request
    # handled on its connection's new thread took ~250 ms instead of ~15
    import queue

    jobs: queue.Queue = queue.Queue()

    ready = threading.Event()

    def worker() -> None:
        score = load()  # loaded and warmed on the thread that serves: the GPU's per-thread setup is paid here
        ready.set()
        while True:
            texts, done = jobs.get()
            try:
                done.append(score(texts))
            except Exception as error:  # noqa: BLE001
                done.append(error)
            done_event = done[0]
            done_event.set()

    threading.Thread(target=worker, daemon=True).start()
    ready.wait()
    print(f"intents: ready in {time.monotonic() - started:.1f} s", flush=True)

    def watch() -> None:
        while True:
            time.sleep(2)
            if args.parent and os.getppid() != args.parent and not _alive(args.parent):
                os._exit(0)
            if time.monotonic() - last[0] > args.idle_exit:
                print("intents: idle, exiting", flush=True)
                os._exit(0)

    threading.Thread(target=watch, daemon=True).start()
    if os.path.exists(args.socket):
        os.unlink(args.socket)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(args.socket)
    os.chmod(args.socket, 0o600)
    server.listen(4)

    def serve(conn: socket.socket) -> None:
        with conn, conn.makefile("rwb") as stream:
            for raw in stream:
                try:
                    request = json.loads(raw)
                    if request.get("exit"):
                        print("intents: asked to exit", flush=True)
                        os._exit(0)
                    t = time.monotonic()
                    done: list = [threading.Event()]
                    jobs.put(([str(x)[:300] for x in request.get("texts", [])][:4] or [""], done))
                    done[0].wait(5.0)
                    if len(done) < 2 or isinstance(done[1], Exception):
                        raise RuntimeError(str(done[1]) if len(done) > 1 else "no answer in 5 s")
                    reply = {"scores": done[1], "ms": round((time.monotonic() - t) * 1000)}
                except Exception as error:  # noqa: BLE001 - a bad request gets an error, the process goes on
                    reply = {"error": f"{type(error).__name__}: {error}"}
                last[0] = time.monotonic()
                stream.write((json.dumps(reply) + "\n").encode())
                stream.flush()

    while True:
        conn, _ = server.accept()
        threading.Thread(target=serve, args=(conn,), daemon=True).start()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


if __name__ == "__main__":
    main()
