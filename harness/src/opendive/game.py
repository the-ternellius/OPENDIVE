"""Real-time play: a tight see -> decide -> hold-keys loop for games (Skydive steers by timed key holds).

The planner is too slow and too verbose for steering, so `play` runs its own loop with one-line decisions on a
small frame. The next decision is requested while the current key hold is still running (action chunking), so the
loop rate is roughly one model round trip, not round trip + hold.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any

log = logging.getLogger(__name__)

GAME_SYSTEM = """You steer a real-time game from its live screen. You see the newest frame.
Reply with exactly ONE JSON object on one line and nothing else:
{"hold":["left"],"ms":250}   hold keys for 50-1500 ms (steer, walk, accelerate)
{"tap":["space"]}            press keys once (jump, start, confirm)
{"wait":true}                do nothing for this frame
{"stop":"why"}               the goal is reached or cannot be reached
Use only the allowed keys. Prefer short holds (150-400 ms) for fine steering."""

MAX_STEPS = 600

Decide = Callable[[str, str, bytes | None], Awaitable[str]]
Frame = Callable[[], bytes | None]


def parse_decision(text: str, allowed: list[str]) -> dict[str, Any]:
    for line in text.strip().splitlines():
        line = line.strip().strip("`")
        if not line.startswith("{"):
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(raw, dict):
            continue
        if "stop" in raw:
            return {"stop": str(raw["stop"])}
        for kind in ("hold", "tap"):
            keys = raw.get(kind)
            if isinstance(keys, str):
                keys = [keys]
            if isinstance(keys, list):
                keys = [k.lower() for k in keys if isinstance(k, str) and k.lower() in allowed]
                if keys:
                    ms = raw.get("ms", 250)
                    ms = 250 if isinstance(ms, bool) or not isinstance(ms, int | float) else ms
                    return {kind: keys, "ms": min(max(float(ms), 50.0), 1500.0)}
        return {"wait": True}
    return {"wait": True}


async def play(decide: Decide, frame: Frame, desktop: Any, goal: str, seconds: float, keys: list[str],
               stopped: threading.Event, on_step: Callable[[dict], None] | None = None) -> str:  # fmt: skip
    started = time.monotonic()
    deadline = started + seconds
    last = "none yet"
    steps = 0
    latencies: list[float] = []

    async def ask(note: str) -> tuple[dict, float]:
        shot = await asyncio.to_thread(frame)
        asked = time.monotonic()
        prompt = f"Goal: {goal}\nAllowed keys: {', '.join(keys)}\nElapsed: {time.monotonic() - started:.1f}s\nLast action: {note}"
        text = await decide(GAME_SYSTEM, prompt, shot)
        return parse_decision(text, keys), time.monotonic() - asked

    pending = asyncio.create_task(ask(last))
    reason = "time is up"
    try:
        while time.monotonic() < deadline and not stopped.is_set() and steps < MAX_STEPS:
            decision, latency = await pending
            latencies.append(latency)
            if "stop" in decision:
                reason = decision["stop"] or "goal reached"
                pending = None
                break
            last = json.dumps(decision)
            pending = asyncio.create_task(ask(last))  # think about the next move while this one plays
            if on_step is not None:
                on_step(decision)
            if "hold" in decision:
                await asyncio.to_thread(desktop.hold_keys, decision["hold"], decision["ms"] / 1000, stopped)
            elif "tap" in decision:
                await asyncio.to_thread(desktop.press_keys, decision["tap"])
            else:
                await asyncio.sleep(0.05)
            steps += 1
        else:
            if stopped.is_set():
                reason = "stopped"
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
    rate = steps / max(time.monotonic() - started, 0.001)
    mean_ms = 1000 * sum(latencies) / len(latencies) if latencies else 0
    return f"played {steps} moves in {time.monotonic() - started:.0f} s ({rate:.1f}/s, decision {mean_ms:.0f} ms): {reason}"
