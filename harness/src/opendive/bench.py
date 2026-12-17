"""`opendive bench`: OPENDIVE's reaction test in one command, timed the way other open-source agents publish theirs.

It opens the native 16 x 16 test window (opendive/reaction_test.py), asks the running harness (the OPENDIVE app, with
the Dexter server for the first click) to click the blue square again and again for the given time, and prints the
result. Clocks: "command" (from the draw command: Nexting's), "paint" (from the paint: Rikinshah787's), "flush" (after
drawing and flushing the square: AshtonVaughan's).

The test takes the screen for the run: hands off the mouse and keyboard. A key press closes the test at once; moving
the mouse stops the vision hand. Close other apps first for the best number (the window server's load from them
delays every click).
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

RESULT = Path.home() / "Library" / "Logs" / "OPENDIVE" / "reaction-test.json"
HARNESS = "ws://127.0.0.1:8777"
TITLE = "Reaction test"


async def _front(ws) -> str:
    await ws.send(json.dumps({"type": "debug_context"}))
    while True:
        event = json.loads(await ws.recv())
        if event.get("type") == "debug_context":
            return next((line for line in event["text"].splitlines() if line.startswith("Frontmost app")), "")


async def _drive(seconds: float, record: str | None = None) -> str:
    from websockets.asyncio.client import connect

    async with connect(HARNESS, max_size=2**24) as ws:
        await ws.recv()
        if record:  # a film of the run: the app's recorder, from the window's first frame to its result
            await ws.send(json.dumps({"type": "debug_record", "seconds": seconds + 14, "path": record}))
        await ws.send(json.dumps({"type": "prewarm"}))
        front = ""
        for _ in range(100):  # until the test window is in front and has started (its title counts hits)
            front = await _front(ws)
            if TITLE in front and "hits" in front:
                break
            await asyncio.sleep(0.1)
        else:
            return f"the test window did not come to the front: {front}"
        app = _app_name(front)
        await ws.send(json.dumps({"type": "debug_pointer_loop", "instruction": "Click the blue square",
                                  "seconds": seconds, "app": app}))  # fmt: skip
        while True:
            event = json.loads(await asyncio.wait_for(ws.recv(), seconds + 90))
            if event.get("type") == "debug_pointer_loop":
                return str(event.get("detail") or event)


def _app_name(front: str) -> str:
    """The app in 'Frontmost app: <name> - window "<title>"' (opendive/context.py)."""
    name = front.split("Frontmost app:", 1)[-1]
    for end in (' - window "', " - no window"):
        name = name.split(end, 1)[0]
    return name.strip() or "python"


def _key_pressed_since(started: float) -> bool:
    import Quartz

    since = Quartz.CGEventSourceSecondsSinceLastEventType(Quartz.kCGEventSourceStateHIDSystemState,
                                                          Quartz.kCGEventKeyDown)  # fmt: skip
    return since < time.monotonic() - started


def run(seconds: float = 60, clock: str = "command", python: str = sys.executable, record: str | None = None) -> int:
    print(f"OPENDIVE reaction test: {seconds:g} s, clock from the {clock}. Hands off the mouse and keyboard; a key "
          "press stops it.", flush=True)  # fmt: skip
    before = RESULT.stat().st_mtime if RESULT.exists() else 0.0
    test = subprocess.Popen([python, "-m", "opendive.reaction_test", "--seconds", str(seconds), "--grid", "16",
                             "--start-after", "4", "--clock", clock],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    started = time.monotonic()
    loop = asyncio.new_event_loop()
    driving = loop.create_task(_drive(seconds, record))
    try:
        while not driving.done():
            loop.run_until_complete(asyncio.wait([driving], timeout=0.2))
            if _key_pressed_since(started):
                driving.cancel()
                test.terminate()
                print("a key was pressed: the test is stopped")
                return 1
        try:
            detail = driving.result()
        except Exception as error:  # noqa: BLE001
            test.terminate()
            print(f"could not reach the OPENDIVE harness at {HARNESS} (is the app running?): {error}")
            return 1
    finally:
        loop.close()
    print("vision hand:", detail)
    if "time is up" not in detail:
        test.terminate()
        print("stopped before the time was up: no result")
        return 1
    for _ in range(100):  # the window writes its result when its time is up
        if RESULT.exists() and RESULT.stat().st_mtime > before:
            break
        time.sleep(0.1)
    try:
        test.wait(timeout=15)
    except subprocess.TimeoutExpired:
        test.terminate()
    if not RESULT.exists() or RESULT.stat().st_mtime <= before:
        print("no result was written")
        return 1
    result = json.loads(RESULT.read_text())
    print(f"hits {result['hits']}, misses {result['misses']} | average {result['avg_ms']} ms, median "
          f"{result['median_ms']} ms, p90 {result['p90_ms']} ms (after {result.get('warm_up_skipped', 0)} warm-up hits) | "
          f"{result.get('refresh_hz')} Hz display; frames per reaction {result.get('frames')}")  # fmt: skip
    print(f"full result: {RESULT}")
    return 0
