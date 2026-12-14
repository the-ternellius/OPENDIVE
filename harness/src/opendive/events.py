"""Events the harness streams to the UI (and to the console in headless mode)."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import Callable
from typing import Any

Event = dict[str, Any]


class EventBus:
    """Fan-out of JSON events to any number of async subscribers."""

    def __init__(self) -> None:
        self.queues: set[asyncio.Queue[Event]] = set()
        self.taps: list[Callable[[Event], None]] = []

    def subscribe(self) -> asyncio.Queue[Event]:
        queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=1000)
        self.queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Event]) -> None:
        self.queues.discard(queue)

    def tap(self, handler: Callable[[Event], None]) -> None:
        self.taps.append(handler)

    def emit(self, type_: str, **fields: Any) -> None:
        event = {"type": type_, "t": round(time.time(), 3), **fields}
        for handler in self.taps:
            handler(event)
        for queue in list(self.queues):
            if queue.full():
                queue.get_nowait()  # a slow UI loses the oldest event, never blocks the run
            queue.put_nowait(event)


def encode(event: Event) -> str:
    return json.dumps(event, ensure_ascii=False, separators=(",", ":"))


def console_printer(event: Event) -> None:
    kind = event["type"]
    if kind == "cursor":
        return
    detail = {k: v for k, v in event.items() if k not in ("type", "t")}
    print(f"\033[36m{kind:>10}\033[0m {json.dumps(detail, ensure_ascii=False)}", file=sys.stderr, flush=True)
