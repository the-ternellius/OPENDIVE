"""Local WebSocket link between the OPENDIVE app (UI, voice, overlays) and the harness.

UI -> harness:  {"type":"task","text":...} {"type":"stop"} {"type":"prewarm"} {"type":"confirm","id":...,"approve":bool}
                {"type":"settings","model_speed":"default|fastest","action_speed":"deliberate|balanced|fast"}
                {"type":"clear_annotations"}
harness -> UI:  hello, state, task, title, say, step, cursor, annotate, clear_annotations, confirm_request,
                confirm_closed, metrics, status (see events emitted in agent.py / executor.py)
All coordinates are global screen points, origin top-left of the main display.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import base64
import contextlib
import json
import logging
import os
import re
import time
import uuid
from typing import Any

import websockets
from websockets.asyncio.server import ServerConnection, serve

from opendive import __version__
from opendive.agent import Agent
from opendive.config import Settings
from opendive import addressing, brains, capture_rate, persona, privacy, companion
from opendive.events import EventBus, encode
from opendive.planner import make_planner

log = logging.getLogger(__name__)

CONFIRM_TIMEOUT_S = 120.0
STATUS_EVERY_S = 1.0
_APPROVE = {
    "yes", "confirm", "approve", "go ahead", "do it", "да", "подтверждаю",
}
_SEND = {"send", "send it", "send now", "send it now", "отправь", "отправляй", "отправь сейчас", "отправляй сейчас"}
_SEND_STEP = re.compile(r"\b(send|sends|отправ\w*)\b", re.I)
_OTHER_STEP = re.compile(
    r"\b(pay|payment|buy|purchase|order|checkout|transfer|withdraw|donate|delete|remove|erase|trash|wipe|"
    r"uninstall|sign|agree|accept|book|reserve|subscribe)\b|оплат|купи|покуп|заказ|перевод|перевес|удал|стере|подпис", re.I,
)
_DECLINE = {
    "no", "nope", "decline", "stop", "cancel", "don't send", "do not send", "no thanks", "no thank you",
    "нет", "не надо", "не отправляй", "нет не отправляй", "отмена", "отмени", "стоп", "остановись",
}


class LinkServer:
    def __init__(self, settings: Settings, agent: Agent, bus: EventBus, store: brains.Store | None = None,
                 demo: bool = False) -> None:  # fmt: skip
        self.settings = settings
        self.agent = agent
        self.bus = bus
        self.store = store or brains.Store()
        self.companion = companion.Companion(agent, bus.emit)
        self.questions: dict[str, asyncio.Future[str | None]] = {}
        self.agent.question_handler = self.question
        self.agent.voice_answer = self.voice_answer
        self.demo = demo
        self.prewarm_on_configure = True
        self.clients: set[ServerConnection] = set()
        self.pending: dict[str, asyncio.Future[bool]] = {}
        self.send_reviews: set[str] = set()
        self.last_status: dict[str, Any] | None = None
        from opendive.live import LiveMode

        self.live = LiveMode(agent, self.bus.emit, self.live_key)
        self._live_has_key: bool | None = None  # cached: the status loop should not hit the Keychain every time

    def live_has_key(self) -> bool:
        if self._live_has_key is None:
            self._live_has_key = bool(self.live_key())
        return self._live_has_key

    def live_key(self) -> str | None:
        """The Gemini API key for Live mode: the environment first, then the Keychain."""
        from opendive.live import KEY_ACCOUNT, KEY_ENV

        for name in KEY_ENV:
            if os.environ.get(name):
                return os.environ[name]
        try:
            return self.store.keys.get(KEY_ACCOUNT)
        except Exception:  # noqa: BLE001 - no Keychain (tests, Linux)
            return None

    # -- confirmation round-trip (the executor awaits this)

    async def question(self, text: str) -> str | None:
        if not self.clients:
            return None
        ticket = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.questions[ticket] = future
        self.bus.emit("question", id=ticket, text=text)
        try:
            return await asyncio.wait_for(future, timeout=300)
        except TimeoutError:
            return None
        finally:
            self.questions.pop(ticket, None)
            self.bus.emit("question_closed", id=ticket)

    def close_questions(self) -> None:
        for future in self.questions.values():
            if not future.done():
                future.set_result(None)

    async def confirm(self, step_id: str, label: str, reason: str) -> bool:
        if not self.clients:
            log.warning("no UI connected to confirm a step (%s); declining", privacy.shown(label, 80))
            return False
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self.pending[step_id] = future
        description = f"{label} {reason}"
        if _SEND_STEP.search(description) and not _OTHER_STEP.search(description):
            self.send_reviews.add(step_id)
        self.bus.emit("confirm_request", id=step_id, label=label, reason=reason, countdown_s=None)
        try:
            return await asyncio.wait_for(future, CONFIRM_TIMEOUT_S)
        except TimeoutError:
            return False
        finally:
            self.pending.pop(step_id, None)
            self.send_reviews.discard(step_id)
            self.bus.emit("confirm_closed", id=step_id)

    def voice_answer(self, text: str) -> bool:
        """Consume speech during review so chatter cannot become a queued action.

        A refusal needs no wake word. Approval requires the configured name, a complete
        approval phrase and exactly one open card. Silence and timeouts never approve.
        """
        if not self.pending:
            return False
        words = " ".join(text.lower().replace("’", "'").split())
        command = addressing.strip_name(words)
        named = command != words
        answer = " ".join(command.strip(" .!?。").replace(",", " ").split())
        waiting = [(key, future) for key, future in self.pending.items() if not future.done()]
        if answer in _DECLINE or addressing.judge(words) is addressing.Verdict.STOP:
            for _, future in waiting:
                future.set_result(False)
        elif named and len(waiting) == 1 and self.clients and "?" not in words and "？" not in words:
            key, future = waiting[0]
            if answer in _APPROVE or (answer in _SEND and key in self.send_reviews):
                future.set_result(True)
        return True

    # -- status

    def status(self) -> dict[str, Any]:
        hand = self.agent.hand
        return {
            "planner": self.agent.planner.name,
            "vla": "off" if hand is None else hand.phase(),
            "vla_model": None if hand is None else hand.model_name(),
            "model_speed": self.settings.model_speed.value,
            "action_speed": self.settings.action_speed.value,
            "dexter_url": self.settings.dexter_url or "",
            "busy": self.agent.busy(),
            "brain": brains.current_id(self.settings),
            "permissions": self.permissions(),
            "live": self.live.on,
            "live_key": self.live_has_key(),
            "pid": os.getpid(),  # the app ignores keys this process posts (Pip's own Esc is not the user's stop)
        }

    def permissions(self) -> dict[str, bool | None]:
        if self.demo:
            return {"accessibility": None, "screen_recording": None}
        try:
            from opendive import desktop

            return {"accessibility": desktop.is_trusted(), "screen_recording": desktop.screen_capture_allowed()}
        except Exception:  # noqa: BLE001
            return {"accessibility": None, "screen_recording": None}

    async def debug_look_cost(self, sizes: list[int], repeats: int, strong: bool = False) -> None:
        """How long the planner takes to its first token for one look, by the screenshot's longest side: the same
        screen and request, sizes interleaved, a fresh nonce per request so no screenshot is served from the cache."""
        import statistics
        import uuid

        from opendive import context as screen
        from opendive.planner import StreamResult, Turn

        agent = self.agent
        ctx = await screen.build_async(agent.desktop, agent.hand, with_image=False)
        frames = {size: (agent.hand.frame_jpeg(max_side=size) if agent.hand is not None else None) for size in sizes}
        timings: dict[int, list[float]] = {size: [] for size in sizes}
        for _ in range(repeats):
            for size in sizes:
                head = f"(look {uuid.uuid4().hex})\n{ctx.stable}\n"
                tail = '## User request\nTyped (always meant for you):\nAnswer with exactly one line: {"done":"ok"}'
                turn = Turn("user", head + tail, frames[size], head=len(head))
                started = time.monotonic()
                first = None
                try:
                    async for _chunk in agent.planner.stream([turn], agent.settings.model_speed, StreamResult(),
                                                             strong=strong):  # fmt: skip
                        if first is None:
                            first = time.monotonic() - started
                except Exception as error:  # noqa: BLE001 - reported, so a refused model setting shows
                    log.warning("look cost request failed: %s", error)
                if first is not None:
                    timings[size].append(first * 1000)
        report = {size: {"median_ms": round(statistics.median(v)) if v else None, "runs": [round(x) for x in v],
                         "jpeg_kb": round(len(frames[size] or b"") / 1024)} for size, v in timings.items()}  # fmt: skip
        report["model"] = getattr(agent.planner, "escalate_model", None) if strong else agent.settings.model
        log.info("look cost by screenshot size: %s", report)
        self.bus.emit("debug_look_cost", report=report)

    async def debug_scroll_areas(self, app: str, clip: bool = True) -> None:
        from opendive import desktop

        pid = await asyncio.to_thread(desktop.running_pid, app) if app else None
        areas = await asyncio.to_thread(desktop.scroll_areas, pid, 500, 12, bool(clip)) if pid else []
        self.bus.emit("debug_scroll_areas", app=app, pid=pid, areas=[[round(v) for v in a] for a in areas],
                      display=list(await asyncio.to_thread(desktop.main_display_size)))  # fmt: skip

    async def debug_elements(self, app: str, match: str = "") -> None:
        """An app's window elements as the planner gets them (role, label, frame), read in the background without
        bringing it forward; with `match` (a regex) only the elements whose label or value matches, and counts."""
        import re

        from opendive import desktop

        pid = await asyncio.to_thread(desktop.running_pid, app) if app else None
        elements = await asyncio.to_thread(desktop.snapshot, pid) if pid else []
        roles: dict[str, int] = {}
        for e in elements:
            roles[e.short_role] = roles.get(e.short_role, 0) + 1
        pattern = re.compile(match, re.I) if match else None
        shown = [{"role": e.short_role, "label": e.label, "value": (e.value or "")[:60], "frame": [round(v) for v in e.frame]}
                 for e in elements if pattern is None or pattern.search(f"{e.label} {e.value or ''}")][:40]
        self.bus.emit("debug_elements", app=app, pid=pid, count=len(elements), roles=roles, elements=shown)

    async def debug_record(self, seconds: float, path: str) -> None:
        """Record the screen for `seconds` (with clicks shown) into `path`, under ~/Movies or ~/Library/Logs only.

        The harness runs under the app, which holds the Screen Recording permission, so the system recorder works
        here without asking anyone else for it. It is only ever started by an explicit debug request.
        """
        from pathlib import Path

        target = Path(path).expanduser().resolve()
        allowed = [Path.home() / "Movies", Path.home() / "Library" / "Logs" / "OPENDIVE"]
        if not any(target.is_relative_to(root) for root in allowed) or target.suffix != ".mov":
            self.bus.emit("debug_record", ok=False, detail="a .mov under ~/Movies or ~/Library/Logs/OPENDIVE only")
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        seconds = max(1.0, min(seconds, 600.0))
        process = await asyncio.create_subprocess_exec(
            "/usr/sbin/screencapture", "-v", "-V", f"{seconds:.0f}", "-k", "-x", str(target),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        self.bus.emit("debug_record", ok=True, started=True, path=str(target))
        _, err = await process.communicate()
        self.bus.emit("debug_record", ok=process.returncode == 0 and target.exists(), path=str(target),
                      detail=(err or b"").decode(errors="replace")[-300:])

    async def debug_context(self, save_image: bool = False) -> None:
        """What the planner would see right now: the digest text and the frame (saved next to the logs)."""
        from pathlib import Path

        from opendive import context as screen

        ctx = await screen.build_async(self.agent.desktop, self.agent.hand, with_image=save_image)
        path = Path.home() / "Library" / "Logs" / "OPENDIVE" / "last_context.jpg"
        if ctx.image and save_image:  # a picture of the screen on disk only when asked for
            path.write_bytes(ctx.image)
        self.bus.emit("debug_context", text=ctx.text, image=str(path) if ctx.image and save_image else None)

    async def debug_frames(self, count: int, every_ms: float) -> None:
        """Save a burst of live frames next to the logs (for tuning game reflexes)."""
        from pathlib import Path

        folder = Path.home() / "Library" / "Logs" / "OPENDIVE" / "frames"
        privacy.prune(folder)  # debug pictures of the screen: only the newest stay
        folder.mkdir(parents=True, exist_ok=True)
        hand = self.agent.hand
        saved = 0
        for index in range(min(count, 300)):
            session = getattr(hand, "session", None) if hand is not None else None
            try:
                jpeg = await asyncio.to_thread(session.frame, None) if session is not None else None
            except Exception:  # noqa: BLE001
                jpeg = None
            if jpeg:
                (folder / f"frame_{index:03d}.jpg").write_bytes(jpeg)
                saved += 1
            await asyncio.sleep(every_ms / 1000)
        self.bus.emit("debug_frames", saved=saved, folder=str(folder))

    async def debug_realtime(self, message: dict) -> None:
        """Play a fixed list of acts (held keys, buttons, mouse deltas) through the real-time loop against the live
        screen, to check that input reaches an app and to time the loop. No model is involved."""
        import threading

        from opendive import realtime

        hand = self.agent.hand

        def frames() -> bytes | None:
            session = getattr(hand, "session", None) if hand is not None else None
            try:
                return session.frame(None) if session is not None else None
            except Exception:  # noqa: BLE001
                return None

        if hand is not None:
            await asyncio.to_thread(hand.ensure_open)
        acts = [realtime.Act.of(a.get("keys", ()), a.get("buttons", ()), a.get("dx", 0), a.get("dy", 0))
                for a in message.get("acts", [])]  # fmt: skip
        hz = float(message.get("hz", 20))
        loop = realtime.Loop(frames, realtime.Script(acts), realtime.Actuator(), hz=hz)
        seconds = float(message.get("seconds", len(acts) / hz))
        started = time.monotonic()
        stats = await asyncio.to_thread(loop.run, seconds, None, threading.Event())
        self.bus.emit("debug_realtime", summary=stats.summary(time.monotonic() - started))

    async def debug_frame_share(self, seconds: float) -> None:
        """Read frames from the capture child through shared memory for a few seconds, as the reflex does, and report
        how many came and how old each was when read (nothing is clicked)."""
        import os

        from opendive import frame_share

        def run() -> dict:
            from opendive.reflex import user_interactive

            user_interactive()  # as the reflex's own thread
            width, height = self.agent.desktop.main_display_size()
            reader = frame_share.Reader(frame_share.name_for(os.getpid()), (0.0, 0.0, width, height))
            ages, frames, end = [], 0, time.monotonic() + seconds
            try:
                while time.monotonic() < end:
                    frame = reader.next(0.2)
                    if frame is not None and frame.number != getattr(run, "last", None):
                        run.last = frame.number
                        frames += 1
                        ages.append((time.monotonic() - frame.at) * 1000)
            finally:
                reader.close()
            ages.sort()
            return {"ok": frames > 0, "frames": frames, "fps": round(frames / seconds, 1),
                    "age_ms_median": round(ages[len(ages) // 2], 2) if ages else None,
                    "age_ms_p90": round(ages[int(len(ages) * 0.9)], 2) if ages else None,
                    "age_ms_max": round(ages[-1], 2) if ages else None}

        try:
            self.bus.emit("debug_frame_share", **(await asyncio.to_thread(run)))
        except Exception as error:  # noqa: BLE001
            self.bus.emit("debug_frame_share", ok=False, detail=privacy.redact(f"{type(error).__name__}: {error}"))

    async def debug_reflex_stream(self, seconds: float) -> None:
        """Stream the front app's window as the reflex would, for a few seconds, and report the frame rate and how
        soon each frame reached this process (nothing is clicked)."""
        from opendive.executor import _windows_with_layers
        from opendive.reflex_capture import RegionStream

        front = await asyncio.to_thread(self.agent.desktop.frontmost_app)
        own = next((w for w in _windows_with_layers() if front and w["owner"] == front.name and w["layer"] == 0
                    and w["w"] > 80 and w["h"] > 80), None)  # fmt: skip
        if own is None:
            self.bus.emit("debug_reflex_stream", ok=False, detail="no window of the front app")
            return

        def run() -> dict:
            width, height = self.agent.desktop.main_display_size()
            started = time.monotonic()
            stream = RegionStream((own["x"], own["y"], own["w"], own["h"]), (0.0, 0.0, width, height))
            opened = time.monotonic() - started
            frames, waits, shape = 0, [], None
            end = time.monotonic() + seconds
            try:
                while time.monotonic() < end:
                    frame = stream.next(0.2)
                    if frame is None:
                        break
                    if frame.number != getattr(run, "last", None):
                        run.last = frame.number
                        frames += 1
                        waits.append((time.monotonic() - frame.at) * 1000)
                        shape = frame.pixels.shape
            finally:
                stream.stop()
            waits.sort()
            return {"ok": frames > 0, "start_ms": round(opened * 1000), "frames": frames, "fps": round(frames / seconds, 1),
                    "handoff_ms_median": round(waits[len(waits) // 2], 2) if waits else None, "shape": list(shape or [])}

        try:
            self.bus.emit("debug_reflex_stream", **(await asyncio.to_thread(run)))
        except Exception as error:  # noqa: BLE001
            self.bus.emit("debug_reflex_stream", ok=False, detail=privacy.redact(f"{type(error).__name__}: {error}"))

    async def debug_pointer_loop(self, message: dict) -> None:
        """Play one pointer instruction again and again through the executor for a while (a speed test of the hand
        alone, e.g. the click test in docs/bench). Reports how many actions ran and how long each took."""
        from opendive.plan import Action

        instruction = str(message.get("instruction") or "Click the blue square")
        seconds = float(message.get("seconds", 60))
        hand = self.agent.hand
        if hand is None or self.agent.busy():
            self.bus.emit("debug_pointer_loop", ok=False, detail="no hand, or busy")
            return
        await asyncio.to_thread(hand.ensure_open)
        await asyncio.to_thread(hand.wait_ready, 30.0)
        app = message.get("app")  # the app showing the test: every click must land there, while it is in front
        if not app:
            self.bus.emit("debug_pointer_loop", ok=False, detail="say which app shows the test (\"app\")")
            return
        front = await asyncio.to_thread(self.agent.desktop.frontmost_app)
        if front is None or front.name != app:
            self.bus.emit("debug_pointer_loop", ok=False, detail=f"{front.name if front else 'nothing'} is in front, "
                                                                  f"not {app}: not starting")  # fmt: skip
            return
        executor = self.agent.executor
        executor.reset([])
        # the same repeating pointer step Pip plans for "keep clicking X", so this measures what Pip does
        result = await executor.run(Action("pointer", {"instruction": instruction, "end": "release", "timeout_s": 5.0,
                                                       "repeat_s": max(1.0, seconds), "outside": False,
                                                       "window_only": os.environ.get("OPENDIVE_DEBUG_WINDOW_ONLY", "1") == "1"}),
                                    app)  # fmt: skip
        times = list(executor.repeat_ms)
        self.bus.emit("state", state="done", detail="")  # the run went through the executor, not a task: end it in the app
        self.bus.emit("debug_pointer_loop", ok=result.ok, actions=len(times), succeeded=len(times), ms=times,
                      detail=result.detail)  # fmt: skip

    async def test_hand(self, message: dict) -> None:
        """Play one pointer instruction through the VLA and report how long it took (Settings → Hands → Test)."""
        from opendive.plan import Action

        instruction = str(message.get("instruction") or 'Move the cursor to the "File" menu in the menu bar')
        if self.agent.busy():
            self.bus.emit("hand_test", ok=False, detail="busy with a task")
            return
        hand = self.agent.hand
        if hand is None:
            self.bus.emit("hand_test", ok=False, detail="Dexter-1 is off")
            return
        started = asyncio.get_running_loop().time()
        await asyncio.to_thread(hand.ensure_open)
        ready = await asyncio.to_thread(hand.wait_ready, 30.0)
        opened_ms = round((asyncio.get_running_loop().time() - started) * 1000)
        if not ready:
            self.bus.emit("hand_test", ok=False, detail=f"session not ready: {hand.phase()}", open_ms=opened_ms)
            return
        self.agent.executor.reset([])
        end = "release" if message.get("end") == "release" else "status"
        action = Action("pointer", {"instruction": instruction, "end": end, "timeout_s": float(message.get("timeout_s", 8))})
        result = await self.agent.executor.run(action, None)
        self.bus.emit("hand_test", ok=result.ok, detail=result.detail, open_ms=opened_ms, model=hand.model_name())

    async def status_loop(self) -> None:
        while True:
            await asyncio.sleep(STATUS_EVERY_S)
            with contextlib.suppress(Exception):  # capture fast while Pip acts, slow while it waits
                capture_rate.RATE.tick(self.agent.busy() or self.live.on or self.agent.executor.active > 0)
            status = self.status()
            if status != self.last_status:
                self.last_status = status
                self.bus.emit("status", **status)

    # -- messages from the UI

    def apply_settings(self, message: dict) -> None:
        if "name" in message and persona.set_name(message.get("name")):  # what the user calls the assistant
            log.info("the assistant is called %s", persona.name())
            self.agent.prefetched = None  # planned under the old name
        settings = self.settings.with_speeds(message.get("model_speed"), message.get("action_speed"))
        escalate = message.get("escalate_model")
        if escalate is not None:
            if escalate not in {m.id for m in brains.ESCALATE_OPTIONS}:
                raise ValueError(f"unknown model for hard steps {escalate!r}")
            settings = replace(settings, escalate_model=escalate)
        instant = message.get("instant")
        if instant is not None:
            settings = replace(settings, instant=bool(instant))
        brains.remember_settings(self.store, model_speed=message.get("model_speed"),
                                 action_speed=message.get("action_speed"), escalate_model=escalate,
                                 instant=None if instant is None else bool(instant))  # fmt: skip
        self._use(settings)
        self.bus.emit("status", **self.status())

    def _use(self, settings: Settings) -> None:
        """Swap in new settings; rebuild the planner and the VLA hand only when they actually changed."""
        old = self.settings
        self.settings = settings
        self.agent.settings = settings
        self.agent.executor.settings = settings
        if old.instant != settings.instant or self.agent.instant is None and settings.instant:
            self.agent.set_instant(settings.instant)
        planner_keys = ("provider", "model", "model_fastest", "base_url", "api_key", "reasoning_effort", "vision", "effort",
                        "escalate_model")
        if not self.demo and any(getattr(old, k) != getattr(settings, k) for k in planner_keys):
            self.agent.planner = make_planner(settings)
            self.agent.prefetched = None
        if not self.demo and old.dexter_url != settings.dexter_url:
            if self.agent.hand is not None:
                self.agent.hand.close()
            from opendive.hands import make_hand

            hand = make_hand(settings.dexter_url, settings.dexter_key)
            self.agent.hand = hand
            self.agent.executor.hand = hand

    def emit_brains(self) -> None:
        self.bus.emit("brains", **brains.describe(self.settings, self.store))

    async def configure(self, message: dict) -> None:
        brain_id = str(message.get("brain") or brains.current_id(self.settings))
        if message.get("brain"):
            if brain_id not in brains.BRAINS:
                raise ValueError(f"unknown brain {brain_id!r}")
            brains.choose(self.store, brain_id, message.get("model"), message.get("api_key"))
        if "dexter_url" in message:
            brains.remember_settings(self.store, dexter_url=str(message.get("dexter_url") or "").strip())
        self._use(brains.apply(self.settings, self.store))
        self.emit_brains()
        self.bus.emit("status", **self.status())
        if not message.get("brain"):
            return
        if self.demo:
            self.bus.emit("brain_check", brain=brain_id, ok=True, detail="saved (demo mode keeps the demo planner)")
        elif self.prewarm_on_configure:
            asyncio.create_task(self.agent.planner.prewarm(self.settings.model_speed))

    async def check_brain(self, message: dict) -> None:
        brain_id = str(message.get("brain") or brains.current_id(self.settings))
        if brain_id not in brains.BRAINS:
            self.bus.emit("brain_check", brain=brain_id, ok=False, detail="unknown brain")
            return
        if message.get("api_key"):
            self.store.keys.set(brain_id, str(message["api_key"]).strip())
            self.emit_brains()
        settings = brains.settings_for(self.settings, self.store, brain_id, message.get("model"))
        self.bus.emit("brain_check", brain=brain_id, ok=None, detail="checking…")
        ok, detail = await brains.check(settings)
        self.bus.emit("brain_check", brain=brain_id, ok=ok, detail=detail)

    async def dispatch(self, message: dict) -> None:
        match message.get("type"):
            case "assist":
                if self.live.on:
                    self.bus.emit("assist_error", id=message.get("id"), text="Exit Live mode first.")
                    return
                if not self.agent.busy():
                    self.agent.cancel_partials()
                self.companion.start(message)
            case "clear_assist":
                self.companion.stop(clear=True)
            case "cancel_partials":
                if not self.agent.busy():
                    self.agent.cancel_partials()
            case "answer":
                future = self.questions.get(str(message.get("id")))
                reply = message.get("text")
                if future is not None and not future.done() and isinstance(reply, str) and reply.strip():
                    future.set_result(reply.strip()[:4000])
            case "task":
                text = str(message.get("text", "")).strip()
                if text and not self.questions:
                    self.companion.stop()
                    source = "voice" if message.get("source") == "voice" else "typed"
                    token = companion.brief.set(companion.Brief.read(message))
                    try:
                        await self.agent.submit(text, source)
                    finally:
                        companion.brief.reset(token)
            case "live":
                if message.get("on"):
                    await self.live.start()
                else:
                    await self.live.stop()
            case "live_audio":
                with contextlib.suppress(ValueError, TypeError):
                    await self.live.audio(base64.b64decode(message.get("data", "")))
            case "live_key":
                from opendive.live import KEY_ACCOUNT

                key = str(message.get("key") or "").strip()
                self.store.keys.set(KEY_ACCOUNT, key or None)
                self._live_has_key = None
                self.bus.emit("live_state", on=self.live.on, detail="key saved" if key else "key removed",
                              has_key=self.live_has_key())  # fmt: skip
            case "stop":
                self.companion.stop()
                self.close_questions()
                self.agent.stop()
                for future in self.pending.values():
                    if not future.done():
                        future.set_result(False)
            case "speculate":
                if self.pending or self.questions or (self.companion.job and not self.companion.job.done()):
                    return
                text = str(message.get("text", "")).strip()
                if text:
                    self.agent.queue_partial(self.agent.speculate(text, pause=bool(message.get("pause"))))
            case "prewarm":
                self.agent.queue_partial(self.agent.prewarm())
            case "attention":  # the user turned to Pip: setup just finished, or the shortcut showed it
                with contextlib.suppress(TypeError, ValueError):
                    self.agent.attend(str(message.get("reason") or ""), float(message.get("seconds") or 30))
            case "confirm":
                future = self.pending.get(str(message.get("id")))
                if future is not None and not future.done():
                    future.set_result(message.get("approve") is True)
            case "settings":
                try:
                    self.apply_settings(message)
                except ValueError as error:
                    self.bus.emit("state", state="error", detail=privacy.redact(f"bad settings: {error}"))
            case "configure":
                try:
                    await self.configure(message)
                except ValueError as error:
                    self.bus.emit("brain_check", brain=message.get("brain"), ok=False, detail=privacy.redact(error))
            case "check_brain":
                asyncio.create_task(self.check_brain(message))
            case "test_hand":
                asyncio.create_task(self.test_hand(message))
            case "client_log":
                log.info("app: %s", str(message.get("text", ""))[:500])
            case "debug_look_cost":  # the planner's first token by screenshot size (requests only; nothing on screen)
                asyncio.create_task(self.debug_look_cost([int(v) for v in message.get("sizes", [1280, 1024, 768])],
                                                         int(message.get("repeats", 4)), bool(message.get("strong"))))
            case "debug_scroll_areas":  # geometry only: where scroll steps would aim in an app's focused window
                asyncio.create_task(self.debug_scroll_areas(str(message.get("app", "")), message.get("clip", True)))
            case "debug_record":  # a screen recording for a benchmark film (asked for by `opendive bench --record`)
                asyncio.create_task(self.debug_record(float(message.get("seconds", 60)), str(message.get("path", ""))))
            case "debug_context":
                asyncio.create_task(self.debug_context(bool(message.get("save_image"))))
            case "debug_elements":  # an app's elements, read in the background (labels the planner would see)
                asyncio.create_task(self.debug_elements(str(message.get("app", "")), str(message.get("match", ""))))
            case "debug_log_text":  # text in the log while testing (off again when asked, and at every start)
                privacy.LOG_TEXT = bool(message.get("on"))
                log.info("text logging %s", "on" if privacy.LOG_TEXT else "off")
            case "debug_frames":
                asyncio.create_task(self.debug_frames(int(message.get("count", 30)), float(message.get("every_ms", 100))))
            case "debug_realtime":
                asyncio.create_task(self.debug_realtime(message))
            case "debug_pointer_loop":
                asyncio.create_task(self.debug_pointer_loop(message))
            case "debug_frame_share":
                asyncio.create_task(self.debug_frame_share(float(message.get("seconds", 3))))
            case "debug_reflex_stream":
                asyncio.create_task(self.debug_reflex_stream(float(message.get("seconds", 3))))
            case "clear_annotations":
                self.bus.emit("clear_annotations")
            case "ping":
                self.bus.emit("pong")
            case other:
                log.info("unknown message type %r", other)

    async def handle(self, connection: ServerConnection) -> None:
        self.clients.add(connection)
        queue = self.bus.subscribe()

        async def forward() -> None:
            while True:
                await connection.send(encode(await queue.get()))

        sender = None
        try:
            await connection.send(encode({"type": "hello", "version": __version__, **self.status()}))
            await connection.send(encode({"type": "brains", **brains.describe(self.settings, self.store)}))
            sender = asyncio.create_task(forward())
            async for raw in connection:
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(message, dict):
                    await self.dispatch(message)
        except websockets.ConnectionClosed:
            pass
        finally:
            self.bus.unsubscribe(queue)
            self.clients.discard(connection)
            if not self.clients:
                self.companion.stop(clear=True)
                self.close_questions()
                self.agent.stop()
                # No UI remains to review or stop a desktop action.
                for future in self.pending.values():
                    if not future.done():
                        future.set_result(False)
                if self.live.on:
                    await self.live.stop()
            if sender is not None:
                sender.cancel()
                with contextlib.suppress(asyncio.CancelledError, websockets.ConnectionClosed):
                    await sender

    async def serve_forever(self) -> None:
        async with serve(self.handle, self.settings.host, self.settings.port, max_size=2**22, origins=[None]) as server:
            log.info("OPENDIVE harness listening on ws://%s:%d", self.settings.host, self.settings.port)
            status = asyncio.create_task(self.status_loop())
            try:
                await server.serve_forever()
            finally:
                status.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await status

