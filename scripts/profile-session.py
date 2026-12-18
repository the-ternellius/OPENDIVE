"""Offline context growth probe. Optional journal summary reads numeric fields only.

Run with harness/.venv/bin/python scripts/profile-session.py [--journal DIR] [--hours 6].
Each fixture advances a synthetic clock. No UI, provider, microphone or disk memory.
"""
import argparse
import asyncio
import gc
import json
import math
import platform
import statistics
import tempfile
import time
import tracemalloc
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from opendive.memory import SessionMemory, TaskRecord
from opendive.planner import Turn


def distribution(values):
    data = sorted(v for v in values if isinstance(v, (int, float)))
    if not data:
        return {"n": 0}
    return {"n": len(data), "p50": statistics.median(data), "p95": data[math.ceil(0.95 * len(data)) - 1],
            "max": data[-1]}


def journals(folder):
    for path in sorted(folder.glob("*.jsonl")):
        rows, invalid = [], 0
        with path.open() as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                    rows.append((row.get("round"), row.get("steps"), bool(row.get("failed")),
                                 row.get("look_ms"), row.get("timing_ms", {}).get("first_token")))
                except (ValueError, AttributeError):
                    invalid += 1
        yield {"day": path.stem, "rounds": len(rows), "invalid": invalid,
               "first_rounds": sum(r == 1 for r, *_ in rows),
               "max_round": max((row[0] or 0 for row in rows), default=0),
               "steps": sum(row[1] or 0 for row in rows), "failed_rounds": sum(row[2] for row in rows),
               "look_ms": distribution(row[3] for row in rows), "ttft_ms": distribution(row[4] for row in rows)}


def example(i):
    request = f"Label sample {i:04d} in project P{i % 10}"
    text = f"Frontmost app: Notes\n\n## User request\nTyped:\n{request}"
    plan = '{"do":"press","target":"New"}\n{"do":"type","text":"' + str(i) + '"}\n{"done":"added"}'
    return TaskRecord(request, [Turn("user", text), Turn("assistant", plan)], "added", 1700000000 + 15 * i)


def sessions(requests=1440):
    memory = SessionMemory()
    for i in range(1, requests + 1):  # four requests per simulated minute
        memory.add(example(i))
        if i not in (60, 240, 720, 1440, requests):
            continue
        gc.collect()
        samples = []
        for _ in range(100):
            start = time.perf_counter_ns()
            memory.history()
            samples.append(round((time.perf_counter_ns() - start) / 1000, 1))
        yield {"requests": i, "records": len(memory.tasks), "history_us": distribution(samples),
               "prompt_chars": sum(len(t.text) for t in memory.history())}


def heap(requests=1440):
    # Separate run so allocation tracing cannot distort the latency distribution.
    memory = SessionMemory()
    gc.collect()
    tracemalloc.start()
    result = {}
    for i in range(1, requests + 1):
        memory.add(example(i))
        if i in (60, 240, 720, 1440, requests):
            gc.collect()
            result[i] = tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    return result


async def single_task(rounds=720, extended=False):
    """Run the actual planner loop with synthetic screens, a scripted planner and a no-op executor."""
    from opendive import agent, companion
    from opendive.__main__ import DryDesktop
    from opendive.config import Settings
    from opendive.context import ScreenContext
    from opendive.events import EventBus
    from opendive.executor import Executor, StepResult
    from opendive.memory import LongTermMemory

    settings = Settings(max_rounds=60 if extended else rounds, dexter_url=None)
    desktop, bus = DryDesktop(), EventBus()
    executor = Executor(settings, desktop, None, bus, None)
    sample, counts = {}, []
    goal = "Keep the original file ZINNIA-42"
    correction = "Only edit copy LILAC-16"

    class Planner:
        name = "offline"
        calls = 0

        async def stream(self, turns, *args, **kwargs):
            self.calls += 1
            n = self.calls
            counts.append(sum(t.image is not None for t in turns))
            if n in (1, 60, 240, 720, rounds):
                parts = "\n".join(t.text for t in turns)
                sample[n] = dict(frames=counts[-1], chars=len(parts), goal=goal in parts,
                                 correction=correction in parts, latest=f"batch {n-1}]" in parts)
            if n == 2:
                runner.steer(correction)
            check = "[x]" if n == rounds else "[ ]"
            yield json.dumps({"progress": f"{check} [batch {n}]"}) + "\n"
            yield '{"do":"key","keys":["cmd","n"]}\n'
            yield ('{"done":"finished"}' if n == rounds else '{"check":"continue"}') + "\n"

    planner = Planner()

    async def screen(*args, **kwargs):
        return ScreenContext("Frontmost app: Finder\n" + "x" * 6000, bytes(64000), app_name="Finder")

    async def step(*args):
        return StepResult(True, "ok")

    with tempfile.TemporaryDirectory() as tmp, patch.object(agent, "JOURNAL", False):
        runner = agent.Agent(settings, planner, executor, desktop, None, bus, LongTermMemory(Path(tmp) / "memory.md"))
        runner._context, executor.run = screen, step
        clock = SimpleNamespace(monotonic=lambda: 10000 + planner.calls * 30)
        with patch.object(agent, "time", clock):
            if extended:
                request = dict(type="task", mode="act", source="typed", extended=True)
                token = companion.brief.set(companion.Brief.read(request))
                try:
                    outcome = await runner.run(goal)
                finally:
                    companion.brief.reset(token)
            else:
                with patch.object(agent, "MAX_TASK_S", rounds * 30 + 1):
                    outcome = await runner.run(goal)
        assert outcome == "finished", outcome
        return dict(rounds=planner.calls, simulated_seconds=planner.calls * 30, max_frames=max(counts),
                    total_frame_occurrences=sum(counts), samples=sample,
                    next_request_chars=sum(len(t.text) for t in runner.memory.history()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path)
    parser.add_argument("--hours", type=int, default=6, help="simulated hours, not wall time")
    parser.add_argument("--long-mode", action="store_true", help="use actual /long budgets with a simulated clock")
    args = parser.parse_args()
    if args.long_mode and args.hours > 8:
        parser.error("/long is limited to eight simulated hours")
    if args.hours < 1:
        parser.error("--hours must be positive")
    requests = args.hours * 240
    report = {"python": platform.python_version(), "arch": platform.machine(), "history": list(sessions(requests)),
              "traced_bytes": heap(requests), "single_task": asyncio.run(single_task(args.hours * 120, args.long_mode))}
    if args.journal:
        report["journal"] = list(journals(args.journal))
    print(json.dumps(report, indent=2))
