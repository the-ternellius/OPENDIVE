"""Live mode against a fake Gemini Live server (no network)."""

import asyncio
import base64
import json
import struct

from opendive import live
from opendive.executor import StepResult


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def send(self, text: str) -> None:
        self.sent.append(json.loads(text))

    def push(self, message: dict) -> None:
        self.incoming.put_nowait(json.dumps(message))

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.incoming.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def close(self) -> None:
        self.closed = True
        self.incoming.put_nowait(None)


class FakeExecutor:
    def __init__(self) -> None:
        self.ran: list[str] = []
        self.current_task = 0
        self.stopped = False

    def reset(self, elements) -> None:
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True

    async def run(self, action, frontmost):
        self.ran.append(action.kind)
        return StepResult(action.kind != "fail_me", f"did {action.kind}")

    def drawings_digest(self):
        return None


class FakeApp:
    name = "Notes"


class FakeDesktop:
    def frontmost_app(self):
        return FakeApp()

    def screenshot_jpeg(self, side):
        return None


class FakeMemory:
    def __init__(self) -> None:
        self.facts: list[str] = []

    def remember(self, fact: str) -> bool:
        self.facts.append(fact)
        return True


class FakeAgent:
    def __init__(self) -> None:
        self.executor = FakeExecutor()
        self.desktop = FakeDesktop()
        self.hand = None
        self.long_term = FakeMemory()
        self.running = None
        self.stopped = 0
        self.ran: list[str] = []

    def busy(self) -> bool:
        return self.running is not None and not self.running.done()

    def stop(self) -> None:
        self.stopped += 1

    async def run(self, task: str, source: str = "typed") -> str:
        self.ran.append(task)
        return f"finished {task}"


def _pcm(level: int, samples: int = 1600) -> bytes:
    return struct.pack(f"<{samples}h", *([level, -level] * (samples // 2)))


def test_setup_asks_for_voice_transcripts_tools_and_resumption():
    setup = live.setup_message("gemini-4-live")["setup"]
    assert setup["model"] == "models/gemini-4-live"
    assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert {f["name"] for f in setup["tools"][0]["functionDeclarations"]} == {"act", "look", "task", "stop"}
    assert setup["sessionResumption"] == {} and "slidingWindow" in setup["contextWindowCompression"]
    assert "inputAudioTranscription" in setup and "outputAudioTranscription" in setup
    assert live.setup_message("gemini-4-live", "h1")["setup"]["sessionResumption"] == {"handle": "h1"}
    text = setup["systemInstruction"]["parts"][0]["text"]
    assert '{"do":"open_app"' in text and "sensitive" in text and "Never type passwords" in text


def test_audio_gate_skips_silence_and_keeps_a_preroll():
    gate = live.AudioGate()
    quiet, loud = _pcm(10), _pcm(3000)
    sent, paused = gate.push(quiet * 5, 0.0)
    assert sent == [] and not paused  # nothing said yet: nothing is sent (or paid for)
    sent, _ = gate.push(loud, 0.1)
    assert len(sent) == 1 + live.PREROLL_CHUNKS and sent[-1] == loud  # the words just before are kept
    sent, paused = gate.push(quiet, 0.2)
    assert sent == [quiet] and not paused  # short pauses inside speech still go through
    sent, paused = gate.push(quiet, 0.2 + live.SILENCE_PAUSE_S + 0.1)
    assert paused  # a long silence pauses the stream
    assert gate.push(quiet, 5.0) == ([], False)


async def _started(agent=None):
    agent = agent or FakeAgent()
    events: list[tuple] = []
    sockets: list[FakeSocket] = []

    async def connect(url):
        assert "key=test-key" in url
        socket = FakeSocket()
        sockets.append(socket)
        return socket

    mode = live.LiveMode(agent, lambda kind, **f: events.append((kind, f)), lambda: "test-key", connect=connect)
    await mode.start()
    for _ in range(50):
        if sockets and sockets[0].sent:
            break
        await asyncio.sleep(0.01)
    sockets[0].push({"setupComplete": {}})
    await asyncio.wait_for(mode.ready.wait(), 1)
    return mode, agent, events, sockets


async def _until(condition, timeout=2.0):
    for _ in range(int(timeout / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not met")


def test_without_a_key_live_mode_does_not_start():
    async def main():
        events = []
        mode = live.LiveMode(FakeAgent(), lambda kind, **f: events.append((kind, f)), lambda: None)
        assert await mode.start() == "no key"
        assert not mode.on and events[-1][0] == "live_state" and "key" in events[-1][1]["detail"]

    asyncio.run(main())


def test_voice_and_transcripts_reach_the_app():
    async def main():
        mode, agent, events, sockets = await _started()
        socket = sockets[0]
        socket.push({"serverContent": {"inputTranscription": {"text": "open notes"}}})
        socket.push({"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000",
                                                                               "data": "AAAA"}}]}}})  # fmt: skip
        socket.push({"serverContent": {"outputTranscription": {"text": "Opening "}}})
        socket.push({"serverContent": {"outputTranscription": {"text": "Notes"}}})
        socket.push({"serverContent": {"turnComplete": True}})
        await _until(lambda: any(kind == "say" for kind, _ in events))
        kinds = [kind for kind, _ in events]
        assert "live_heard" in kinds and "live_audio" in kinds and "say_partial" in kinds
        assert [f["text"] for kind, f in events if kind == "say"] == ["Opening Notes"]
        socket.push({"serverContent": {"interrupted": True}})
        await _until(lambda: any(kind == "live_interrupted" for kind, _ in events))
        await mode.stop()
        assert socket.closed and events[-1] == ("live_state", {"on": False, "detail": "off"})

    asyncio.run(main())


def test_act_runs_steps_through_the_executor_and_answers_the_call():
    async def main():
        mode, agent, events, sockets = await _started()
        socket = sockets[0]
        steps = '{"do":"open_app","app":"Notes"}\n{"remember":"Anna likes tea"}\n{"do":"key","keys":["cmd","n"]}'
        socket.push({"toolCall": {"functionCalls": [{"id": "c1", "name": "act", "args": {"steps": steps}}]}})
        await _until(lambda: any("toolResponse" in m for m in socket.sent))
        response = next(m for m in socket.sent if "toolResponse" in m)["toolResponse"]["functionResponses"][0]
        assert response["id"] == "c1" and response["name"] == "act"
        assert agent.executor.ran == ["open_app", "key"] and agent.long_term.facts == ["Anna likes tea"]
        assert response["response"]["result"].count(": ok - ") == 2
        await mode.stop()

    asyncio.run(main())


def test_a_failed_step_stops_the_rest_and_bad_lines_are_reported():
    async def main():
        mode, agent, events, sockets = await _started()
        result = await mode._act('{"do":"key","keys":["cmd","n"]}\nnot json at all\n{"do":"key","keys":["a"]}')
        assert agent.executor.ran == ["key", "key"]  # a line that is not JSON is skipped like planner chatter
        result = await mode._act('{"do":"type","text":"x"}\n{"do":"nope"}\n{"do":"key","keys":["a"]}')
        assert "bad line" in result and agent.executor.ran[-1] == "type"
        await mode.stop()

    asyncio.run(main())


def test_task_hands_off_to_the_planner_and_reports_back():
    async def main():
        mode, agent, events, sockets = await _started()
        socket = sockets[0]
        assert (await mode._task("write a summary")).startswith("started")
        await _until(lambda: any("clientContent" in m for m in socket.sent))
        report = next(m for m in socket.sent if "clientContent" in m)["clientContent"]
        assert "finished write a summary" in report["turns"][0]["parts"][0]["text"] and report["turnComplete"]
        assert agent.ran == ["write a summary"]
        await mode.stop()

    asyncio.run(main())


def test_audio_goes_out_in_chunks_and_pauses_in_silence():
    async def main():
        mode, agent, events, sockets = await _started()
        socket = sockets[0]
        await mode.audio(_pcm(3000) * 2)
        audio = [m for m in socket.sent if "realtimeInput" in m and "audio" in m["realtimeInput"]]
        assert len(audio) == 2 and audio[0]["realtimeInput"]["audio"]["mimeType"] == "audio/pcm;rate=16000"
        assert base64.b64decode(audio[0]["realtimeInput"]["audio"]["data"]) == _pcm(3000)
        mode.gate.silent_since = -100.0  # pretend the silence started long ago
        await mode.audio(_pcm(5))
        assert socket.sent[-1] == {"realtimeInput": {"audioStreamEnd": True}}
        await mode.stop()

    asyncio.run(main())


def test_go_away_reconnects_with_the_resumption_handle():
    async def main():
        mode, agent, events, sockets = await _started()
        sockets[0].push({"sessionResumptionUpdate": {"newHandle": "h-42", "resumable": True}})
        sockets[0].push({"goAway": {"timeLeft": "5s"}})
        await _until(lambda: len(sockets) == 2 and sockets[1].sent)
        assert sockets[1].sent[0]["setup"]["sessionResumption"] == {"handle": "h-42"}
        await mode.stop()

    asyncio.run(main())


def test_a_cancelled_tool_call_stops_the_executor():
    async def main():
        agent = FakeAgent()
        gate = asyncio.Event()

        async def slow_run(action, frontmost):
            await gate.wait()
            return StepResult(True, "late")

        agent.executor.run = slow_run
        mode, agent, events, sockets = await _started(agent)
        sockets[0].push({"toolCall": {"functionCalls": [{"id": "c9", "name": "act",
                                                         "args": {"steps": '{"do":"key","keys":["a"]}'}}]}})  # fmt: skip
        await _until(lambda: "c9" in mode.tool_tasks)
        sockets[0].push({"toolCallCancellation": {"ids": ["c9"]}})
        await _until(lambda: agent.executor.stopped and "c9" not in mode.tool_tasks)
        await mode.stop()

    asyncio.run(main())


def test_a_step_that_changes_the_screen_a_lot_holds_the_rest_and_a_dead_click_is_named():
    import asyncio

    from opendive import live

    shades = iter([10, 10, 10, 200, 200, 200])

    class Mode(live.LiveMode):
        def __init__(self):
            pass

    mode = Mode.__new__(Mode)

    async def thumb():
        return [next(shades)] * 1536

    mode._thumb = thumb
    first, second = asyncio.run(mode._thumb()), asyncio.run(mode._thumb())
    assert live.changed(first, second) < live.FRAME_CHANGE  # a dead click: nothing moved
    assert live.changed(asyncio.run(mode._thumb()), asyncio.run(mode._thumb())) >= live.HOLD_CHANGE  # a new page
