"""Real-time control: a small policy model drives the keyboard and the mouse many times a second from the live screen.

The planner (Claude) is too slow for anything that moves: one decision takes about a second. Real-time game agents
such as Open Pixel2Play (Elefant AI, MIT) act 20 times a second because of a few choices, and this module brings
those choices to OPENDIVE without knowing anything about any particular game or app:

- the newest frame wins: frames that arrived while the policy was busy are dropped, never queued;
- the policy keeps its own memory across frames, so each tick only adds the new frame;
- an action is a held state (which keys and buttons are down during this tick) plus a relative mouse move, not a
  list of presses, so walking, aiming and holding a button are all the same thing;
- the actuator only sends what changed since the last tick, and releases everything when the loop ends.

The policy is any object with `reset()` and `step(frame, instruction) -> Act`: the loop does not care which model
it is.
"""

from __future__ import annotations

import io
import logging
import threading
import time
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Callable, Protocol

log = logging.getLogger(__name__)

BUTTONS = ("left", "right", "middle")


@dataclass(frozen=True)
class Act:
    """What to do during one tick."""

    keys: frozenset[str] = frozenset()  # keys held down during this tick ("w", "space", "shift", ...)
    buttons: frozenset[str] = frozenset()  # mouse buttons held down ("left", "right", "middle")
    dx: float = 0.0  # relative mouse move, in screen points
    dy: float = 0.0

    @staticmethod
    def of(keys=(), buttons=(), dx: float = 0.0, dy: float = 0.0) -> Act:
        return Act(frozenset(k.lower() for k in keys), frozenset(b.lower() for b in buttons), float(dx), float(dy))


class Policy(Protocol):
    def reset(self) -> None: ...

    def step(self, frame: Any, instruction: str | None) -> Act: ...


class Actuator:
    """Turns a stream of held states into the key and mouse events that differ from the previous tick."""

    def __init__(self, backend: Any | None = None) -> None:
        if backend is None:
            backend = QuartzInput()
        self.backend = backend
        self.keys: set[str] = set()
        self.buttons: set[str] = set()
        self.unknown: set[str] = set()  # key names the backend has no code for (reported once)

    def apply(self, act: Act) -> None:
        for key in sorted(self.keys - act.keys):
            self.backend.key(key, False)
        for key in sorted(act.keys - self.keys):
            if not self.backend.has_key(key):
                self.unknown.add(key)
                continue
            self.backend.key(key, True)
        self.keys = {key for key in act.keys if self.backend.has_key(key)}
        for button in BUTTONS:
            if button in self.buttons and button not in act.buttons:
                self.backend.button(button, False)
            elif button in act.buttons and button not in self.buttons:
                self.backend.button(button, True)
        self.buttons = {button for button in act.buttons if button in BUTTONS}
        if act.dx or act.dy:
            self.backend.move(act.dx, act.dy, self.buttons)

    def release_all(self) -> None:
        self.apply(Act())


class QuartzInput:
    """Synthetic key and mouse events through Quartz. A relative move carries its delta in the event (what games
    with a locked pointer read) and also moves the cursor by the same amount (what everything else reads)."""

    def __init__(self) -> None:
        import Quartz

        from opendive import desktop

        self.Q = Quartz
        self.codes = desktop.KEYCODES
        self.modifiers = {"shift": 56, "ctrl": 59, "control": 59, "alt": 58, "option": 58, "cmd": 55, "command": 55}
        self.post = desktop._post

    def has_key(self, key: str) -> bool:
        return key in self.codes or key in self.modifiers

    def key(self, key: str, down: bool) -> None:
        code = self.codes.get(key, self.modifiers.get(key))
        if code is None:
            return
        self.post(self.Q.CGEventCreateKeyboardEvent(None, code, down))

    def _where(self) -> tuple[float, float]:
        point = self.Q.CGEventGetLocation(self.Q.CGEventCreate(None))
        return point.x, point.y

    def button(self, button: str, down: bool) -> None:
        Q = self.Q
        kinds = {
            "left": (Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp, Q.kCGMouseButtonLeft),
            "right": (Q.kCGEventRightMouseDown, Q.kCGEventRightMouseUp, Q.kCGMouseButtonRight),
            "middle": (Q.kCGEventOtherMouseDown, Q.kCGEventOtherMouseUp, Q.kCGMouseButtonCenter),
        }
        press, release, which = kinds[button]
        self.post(Q.CGEventCreateMouseEvent(None, press if down else release, self._where(), which))

    def move(self, dx: float, dy: float, held: set[str]) -> None:
        Q = self.Q
        x, y = self._where()
        if "left" in held:
            kind, which = Q.kCGEventLeftMouseDragged, Q.kCGMouseButtonLeft
        elif "right" in held:
            kind, which = Q.kCGEventRightMouseDragged, Q.kCGMouseButtonRight
        else:
            kind, which = Q.kCGEventMouseMoved, Q.kCGMouseButtonLeft
        event = Q.CGEventCreateMouseEvent(None, kind, (x + dx, y + dy), which)
        Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventDeltaX, int(round(dx)))
        Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventDeltaY, int(round(dy)))
        self.post(event)


@dataclass
class Stats:
    ticks: int = 0
    dropped: int = 0  # ticks without a fresh frame
    policy_ms: list[float] = field(default_factory=list)
    frame_ms: list[float] = field(default_factory=list)
    keys_seen: dict[str, int] = field(default_factory=dict)

    def summary(self, seconds: float) -> str:
        if not self.ticks:
            return "no ticks"
        rate = self.ticks / max(seconds, 1e-6)
        policy = median(self.policy_ms) if self.policy_ms else 0.0
        frame = median(self.frame_ms) if self.frame_ms else 0.0
        top = sorted(self.keys_seen.items(), key=lambda kv: -kv[1])[:6]
        held = ", ".join(f"{k} {v}" for k, v in top) or "none"
        return (f"{self.ticks} ticks in {seconds:.1f} s ({rate:.1f}/s), policy {policy:.0f} ms, "
                f"frame {frame:.0f} ms, held: {held}")  # fmt: skip


def decode_frame(jpeg: bytes, crop: tuple[float, float, float, float] | None, size: tuple[int, int]) -> Any:
    """JPEG bytes -> an RGB uint8 array of `size`, cut to `crop` (x, y, w, h as shares of the frame) first."""
    import numpy as np
    from PIL import Image

    image = Image.open(io.BytesIO(jpeg))
    image.draft("RGB", (size[0] * 2, size[1] * 2))  # let the JPEG decoder skip detail we would throw away
    image = image.convert("RGB")
    if crop is not None:
        w, h = image.size
        x0, y0, cw, ch = crop
        image = image.crop((round(x0 * w), round(y0 * h), round((x0 + cw) * w), round((y0 + ch) * h)))
    return np.asarray(image.resize(size, Image.BILINEAR))


class Loop:
    """Runs a policy against the live screen at a fixed rate until time is up or `stop` is set."""

    def __init__(
        self,
        frames: Callable[[], bytes | None],
        policy: Policy,
        actuator: Actuator,
        *,
        hz: float = 20.0,
        size: tuple[int, int] = (192, 192),
        crop: tuple[float, float, float, float] | None = None,
    ) -> None:
        self.frames = frames
        self.policy = policy
        self.actuator = actuator
        self.period = 1.0 / hz
        self.size = size
        self.crop = crop

    def run(self, seconds: float, instruction: str | None = None, stop: threading.Event | None = None) -> Stats:
        stats = Stats()
        self.policy.reset()
        last_jpeg: bytes | None = None
        start = time.monotonic()
        next_tick = start
        try:
            while time.monotonic() - start < seconds and not (stop is not None and stop.is_set()):
                t0 = time.monotonic()
                jpeg = self.frames()
                if jpeg is None or jpeg is last_jpeg:
                    stats.dropped += 1
                if jpeg is None:
                    time.sleep(0.005)
                    continue
                last_jpeg = jpeg
                frame = decode_frame(jpeg, self.crop, self.size)
                t1 = time.monotonic()
                act = self.policy.step(frame, instruction)
                t2 = time.monotonic()
                self.actuator.apply(act)
                stats.ticks += 1
                stats.frame_ms.append((t1 - t0) * 1000)
                stats.policy_ms.append((t2 - t1) * 1000)
                for key in act.keys | {f"mouse {b}" for b in act.buttons}:
                    stats.keys_seen[key] = stats.keys_seen.get(key, 0) + 1
                next_tick += self.period
                pause = next_tick - time.monotonic()
                if pause > 0:
                    time.sleep(pause)
                else:
                    next_tick = time.monotonic()  # running late: never try to catch up with a burst
        finally:
            self.actuator.release_all()
        return stats


class Script:
    """A fixed list of acts, one per tick: for checking that input reaches an app (no model involved)."""

    def __init__(self, acts: list[Act]) -> None:
        self.acts = acts
        self.index = 0

    def reset(self) -> None:
        self.index = 0

    def step(self, frame: Any, instruction: str | None) -> Act:
        act = self.acts[self.index] if self.index < len(self.acts) else Act()
        self.index += 1
        return act
