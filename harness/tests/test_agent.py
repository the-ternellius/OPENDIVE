import asyncio
import time
from dataclasses import dataclass, replace

from opendive.agent import Agent
from opendive.config import ActionSpeed, Settings
from opendive.events import EventBus
from opendive.executor import Executor
from opendive.memory import LongTermMemory
from opendive.planner import StreamResult


@dataclass
class FakeApp:
    name: str
    pid: int = 1
    bundle_id: str | None = None


@dataclass
class FakeElement:
    ref: object
    role: str
    label: str
    value: str | None
    frame: tuple
    enabled: bool = True

    @property
    def short_role(self):
        return self.role.removeprefix("AX").lower()

    @property
    def center(self):
        x, y, w, h = self.frame
        return x + w / 2, y + h / 2


class FakeDesktop:
    def __init__(self):
        self.log: list[tuple[float, str]] = []
        self.front = FakeApp("Finder")
        self.send = FakeElement(object(), "AXButton", "Send", None, (100, 100, 60, 24))

    def _record(self, what):
        self.log.append((time.monotonic(), what))

    def frontmost_app(self):
        return self.front

    def snapshot(self, pid):
        return [self.send]

    def main_display_size(self):
        return 1512.0, 982.0

    def mouse_position(self):
        return 0.0, 0.0

    def window_title(self, pid):
        return "Window"

    def menu_titles(self, pid):
        return ["File"]

    def running_apps(self):
        return ["Finder", "Mail"]

    def screenshot_jpeg(self):
        return None

    def find(self, target, role=None, elements=None):
        return self.send if target.lower() == "send" else None

    def press(self, element):
        self._record(f"press {element.label}")
        return True

    def click(self, x, y, button="left", count=1):
        self._record(f"click {x},{y}")

    def open_app(self, name, timeout_s=3.0, via_spotlight=False):
        self._record(f"open {name}")
        self.front = FakeApp(name)
        return self.front

    def type_text(self, text, chunk=20, gap_s=0.0):
        self._record(f"type {text}")

    def press_keys(self, keys):
        self._record("key " + "+".join(keys))


class ScriptedPlanner:
    """Streams prepared JSONL replies slowly, one per round, to prove actions start before the stream ends."""

    name = "scripted"

    def __init__(self, rounds: list[list[str]], delay_s: float = 0.05):
        self.rounds = rounds
        self.delay_s = delay_s
        self.calls = 0
        self.stream_ended: list[float] = []
        self.seen_turns: list[list] = []
        self.strong: list[bool] = []  # per call: was it the replan after a failure (the stronger model)?

    async def prewarm(self, speed):
        pass

    async def stream(self, turns, speed, result: StreamResult, strong: bool = False):
        self.seen_turns.append(list(turns))
        self.strong.append(strong)
        lines = self.rounds[self.calls]
        self.calls += 1
        for line in lines:
            await asyncio.sleep(self.delay_s)
            text = line + "\n"
            result.text += text
            yield text
        result.raw = result.text
        self.stream_ended.append(time.monotonic())


def make(rounds, confirm_answer=True):
    settings = replace(Settings(), dexter_url=None, vision=False, action_speed=ActionSpeed.FAST)
    bus = EventBus()
    events = []
    bus.tap(events.append)
    desktop = FakeDesktop()
    planner = ScriptedPlanner(rounds)
    asked = []

    async def confirm(step_id, label, reason):
        asked.append(label)
        return confirm_answer

    executor = Executor(settings, desktop, None, bus, confirm)
    agent = Agent(settings, planner, executor, desktop, None, bus, long_term=LongTermMemory(tmp_memory_path()))
    return agent, desktop, planner, events, asked


def tmp_memory_path():
    import tempfile
    from pathlib import Path

    return Path(tempfile.mkdtemp()) / "memory.md"


async def test_first_action_runs_before_the_plan_is_finished():
    agent, desktop, planner, events, _ = make(
        [[
            '{"title":"Write a note"}',
            '{"do":"open_app","app":"Notes"}',
            '{"do":"key","keys":["cmd","n"]}',
            '{"do":"type","text":"hello"}',
            '{"say":"Done writing"}',
            '{"done":"Wrote the note"}',
        ]]
    )
    summary = await agent.run("write hello in a new note")
    assert summary == "Wrote the note"
    assert [what for _, what in desktop.log] == ["open Notes", "key cmd+n", "type hello"]
    first_action_at = desktop.log[0][0]
    assert first_action_at < planner.stream_ended[0] - 0.1  # pipelined: acted while the model was still writing
    kinds = [e["type"] for e in events]
    assert "title" in kinds and "say" in kinds and "metrics" in kinds
    metrics = next(e for e in events if e["type"] == "metrics")
    assert metrics["actions"] == 3 and metrics["rounds"] == 1


async def test_check_starts_a_second_round_with_results():
    agent, desktop, planner, events, _ = make(
        [
            ['{"title":"Search"}', '{"do":"open_app","app":"Mail"}', '{"check":"see the inbox"}'],
            ['{"do":"press","target":"Send","role":"button"}', '{"done":"ok"}'],
        ]
    )
    summary = await agent.run("send it")
    assert summary == "ok"
    assert planner.calls == 2
    second_round_user_turn = planner.seen_turns[1][-1].text
    assert "Open Mail: ok" in second_round_user_turn


async def test_sensitive_step_waits_for_the_user_and_stops_when_declined():
    agent, desktop, planner, events, asked = make(
        [['{"title":"Reply"}', '{"do":"open_app","app":"Mail"}', '{"do":"press","target":"Send"}', '{"done":"sent"}']],
        confirm_answer=False,
    )
    summary = await agent.run("reply")
    assert asked == ["Click “Send”"]
    assert "declined" in summary
    assert [what for _, what in desktop.log] == ["open Mail"]


async def test_failed_step_is_replanned():
    agent, desktop, planner, events, _ = make(
        [
            ['{"do":"press","target":"Nope"}', '{"do":"type","text":"never"}', '{"done":"x"}'],
            ['{"do":"press","target":"Send"}', '{"done":"recovered"}'],
        ]
    )
    summary = await agent.run("try")
    assert summary == "recovered"
    assert [what for _, what in desktop.log] == ["press Send"]
    assert "FAILED" in planner.seen_turns[1][-1].text
    assert planner.strong == [False, True]  # only the replan after the failure goes to the stronger model


async def test_reflex_skips_the_model_entirely():
    agent, desktop, planner, events, _ = make([])
    summary = await agent.run("открой заметки")
    assert summary == "Open Notes"
    assert planner.calls == 0
    assert [what for _, what in desktop.log] == ["open Notes"]
    metrics = next(e for e in events if e["type"] == "metrics")
    assert metrics["planner"] == "reflex (no model call)"


async def test_session_memory_carries_earlier_tasks_into_the_next_request():
    agent, desktop, planner, events, _ = make(
        [
            ['{"title":"Look"}', '{"say":"Only Up is open in Chrome"}', '{"done":"Only Up is open"}'],
            ['{"title":"Answer"}', '{"say":"It was open earlier"}', '{"done":"answered"}'],
        ]
    )
    await agent.run("what games are open?")
    await agent.run("is the game still open?")
    second_request = planner.seen_turns[1]
    assert len(second_request) == 3  # earlier user turn, earlier plan, new request
    assert "what games are open?" in second_request[0].text
    assert "Only Up is open in Chrome" in second_request[1].text


async def test_voice_not_for_me_is_dropped_without_a_model_call():
    agent, desktop, planner, events, _ = make([])
    await agent.submit("Yeah chat, do you guys want me to keep going?", "voice")
    assert agent.running is None and planner.calls == 0
    assert any(e["type"] == "heard" and e["verdict"] == "not_for_me" for e in events)


async def test_planner_can_ignore_voice_and_nothing_is_remembered():
    agent, desktop, planner, events, _ = make([['{"ignore":"talking to the stream chat"}']])
    await agent.submit("Am I the only one that's not getting this?", "voice")
    await agent.running
    states = [e["state"] for e in events if e["type"] == "state"]
    assert states[-1] == "ignored"
    assert agent.memory.tasks == [] and desktop.log == []


async def test_chatter_during_a_task_does_not_cancel_it():
    agent, desktop, planner, events, _ = make(
        [
            ['{"title":"Note"}', '{"do":"open_app","app":"Notes"}', '{"do":"type","text":"hello"}', '{"done":"ok"}'],
            ['{"ignore":"not for me"}'],
        ]
    )
    await agent.submit("write hello in notes", "typed")
    await asyncio.sleep(0.07)
    await agent.submit("that looks great, right?", "voice")  # ask-planner verdict while busy -> queued
    await agent.running
    assert [what for _, what in desktop.log] == ["open Notes", "type hello"]
    assert planner.calls == 2  # the queued utterance was judged after the task


async def test_remember_lines_persist_facts():
    agent, desktop, planner, events, _ = make([['{"remember":"The user plays Only Up in Chrome"}', '{"done":"ok"}']])
    await agent.run("remember that I play Only Up in Chrome")
    assert agent.long_term.facts() == ["The user plays Only Up in Chrome"]
    assert any(e["type"] == "remembered" for e in events)


def test_partial_say_extracts_streaming_caption_text():
    from opendive.agent import partial_say

    assert partial_say('{"say":"I can\'t hear the mu') == "I can't hear the mu"
    assert partial_say('{"say":"line\\') == "line"
    assert partial_say('{"do":"key"') is None


async def test_play_loop_steers_with_key_holds_and_thinks_ahead():
    import threading

    from opendive import game

    calls = []

    async def decide(system, text, image):
        calls.append(time.monotonic())
        await asyncio.sleep(0.05)
        return '{"hold":["left"],"ms":100}' if len(calls) < 4 else '{"stop":"passed the gate"}'

    class Keys:
        held = []

        def hold_keys(self, keys, seconds, stop=None):
            Keys.held.append((tuple(keys), seconds))
            time.sleep(seconds)

    started = time.monotonic()
    summary = await game.play(decide, lambda: None, Keys(), "pass the gate", 10, ["left", "right"], threading.Event())
    assert "passed the gate" in summary
    assert Keys.held == [(("left",), 0.1)] * 3
    assert time.monotonic() - started < 0.6  # decisions overlap with the holds


def test_game_decisions_are_sanitised():
    from opendive.game import parse_decision

    assert parse_decision('{"hold":["LEFT","f"],"ms":9999}', ["left"]) == {"hold": ["left"], "ms": 1500.0}
    assert parse_decision("```\n{\"tap\":\"space\"}\n```", ["space"]) == {"tap": ["space"], "ms": 250.0}
    assert parse_decision("I think we should go left", ["left"]) == {"wait": True}


async def test_safe_first_step_starts_while_the_user_is_still_talking():
    agent, desktop, planner, events, _ = make(
        [['{"title":"Note"}', '{"do":"open_app","app":"Notes"}', '{"do":"type","text":"pizza"}', '{"done":"ok"}']]
    )
    await agent.speculate("write a note about pizza")
    for _ in range(100):  # the model writes the first step while the user finishes the sentence (slower under load)
        if desktop.log:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)
    early = [what for _, what in desktop.log]
    assert early[0] == "open Notes" and early in (["open Notes"], ["open Notes", "type pizza"])  # words may go live
    await agent.submit("Write a note about pizza.", "voice")
    await agent.running
    assert planner.calls == 1
    # not opened twice, typed once, and never a select-all: live words are replaced by difference, not by wiping
    assert [what for _, what in desktop.log] == ["open Notes", "type pizza"]
    assert any(e["type"] == "speculation_used" for e in events)
    assert [e for e in events if e["type"] == "metrics"][-1]["early_steps"] == len(early)  # the open, and live words


async def test_steps_that_change_content_never_start_early():
    agent, desktop, planner, events, _ = make([['{"title":"Type"}', '{"do":"type","text":"hello"}', '{"done":"ok"}']])
    await agent.speculate("type hello in the note")
    await asyncio.sleep(0.15)
    assert desktop.log == []


async def test_nothing_starts_early_when_the_planner_ignores_the_words():
    agent, desktop, planner, events, _ = make([['{"ignore":"talking to chat"}']])
    await agent.speculate("chat what do you think")
    await asyncio.sleep(0.15)
    assert desktop.log == []


async def test_speculation_is_dropped_when_the_final_differs():
    agent, desktop, planner, events, _ = make(
        [
            ['{"title":"Wrong"}', '{"do":"open_app","app":"Mail"}', '{"done":"x"}'],
            ['{"title":"Right"}', '{"do":"open_app","app":"Notes"}', '{"done":"ok"}'],
        ]
    )
    await agent.speculate("write a note about")
    await asyncio.sleep(0.05)
    await agent.submit("write a note about pizza", "voice")
    await agent.running
    assert planner.calls == 2
    assert [what for _, what in desktop.log][-1:] == ["open Notes"]  # the final words decide; nothing repeats


async def test_a_phrase_cut_off_by_a_pause_joins_the_next_one():
    agent, desktop, planner, events, _ = make([
        ['{"ignore":"the request is cut off mid-sentence"}'],
        ['{"title":"Video"}', '{"say":"Opening it"}', '{"done":"ok"}'],
    ])
    await agent.submit("Nice, could you please open the", "voice")  # no word list: the planner tells it is cut off
    await agent.running
    await agent.submit("first video", "voice")
    await agent.running
    assert planner.calls == 2
    assert "Nice, could you please open the first video" in planner.seen_turns[1][-1].text


async def test_partial_transcripts_are_planned_a_few_times_a_second_not_on_every_word():
    agent, desktop, planner, events, _ = make([['{"title":"A"}', '{"done":"a"}'], ['{"title":"B"}', '{"done":"b"}']])
    for text in ["open the video", "open the video about", "open the video about whales"]:
        await agent.speculate(text)
    await asyncio.sleep(0.05)
    assert planner.calls == 1  # the first one started; two more words wait (see opendive/pacing.py)
    from opendive import pacing

    await asyncio.sleep(pacing.MAX_WAIT_S + 0.15)
    assert planner.calls == 2
    assert agent.speculation.text == "open the video about whales"  # the latest words win


async def test_pip_remembers_the_app_it_worked_in():
    agent, desktop, planner, events, _ = make([['{"title":"Notes"}', '{"do":"open_app","app":"Notes"}', '{"done":"ok"}']])
    await agent.run("open notes and wait")
    assert agent.work_app == "Notes"


def test_context_shows_the_last_work_window_when_another_app_is_in_front():
    from opendive import context as screen

    desktop = FakeDesktop()
    desktop.front = FakeApp("Claude", pid=7)
    desktop.running_pid = lambda name: 42 if name == "Dia" else None
    ctx = screen.build(desktop, None, with_image=False, work_app="Dia")
    assert "Where you last worked: Dia" in ctx.text
    assert '"do": "focus_window", "app": "Dia"' in ctx.text
    same = screen.build(desktop, None, with_image=False, work_app="Claude")
    assert "Where you last worked" not in same.text


async def test_keyboard_and_app_steps_do_not_wait_for_the_users_mouse():
    agent, desktop, planner, events, _ = make([['{"title":"Calc"}', '{"do":"open_app","app":"Calculator"}',
                                                 '{"do":"type","text":"12*12"}', '{"done":"ok"}']])

    class BusyMouse:  # the user keeps moving the mouse the whole time
        listeners = []

        def taking_over(self):
            return True

        def idle_for(self):
            return 0.0

    agent.executor.user_mouse = BusyMouse()
    await asyncio.wait_for(agent.run("open calculator and type"), 2)
    assert [what for _, what in desktop.log] == ["open Calculator", "type 12*12"]


async def test_pause_when_idle_is_a_request_not_a_stop():
    agent, desktop, planner, events, _ = make([['{"title":"Pause"}', '{"do":"key","keys":["k"]}', '{"done":"paused"}']])
    await agent.submit("Pause it", "voice")
    await agent.running
    assert planner.calls == 1
    assert [what for _, what in desktop.log] == ["key k"]


def test_labels_match_whole_words_only():
    from opendive.desktop import _score

    tab = FakeElement(object(), "AXRadioButton", "SkyDive Pro 500: Building a Multiplayer Game", None, (0, 0, 10, 10))
    play = FakeElement(object(), "AXButton", "Play (k)", None, (0, 0, 10, 10))
    assert _score(tab, "play", "button") == 0
    assert _score(play, "play", "button") > 39


async def test_background_talk_stops_planning_on_every_word():
    agent, desktop, planner, events, _ = make([['{"ignore":"chat"}'], ['{"ignore":"chat"}'],
                                                ['{"title":"Notes"}', '{"done":"ok"}']] * 2)
    for phrase in ["we played that game all night", "and then the boss came back"]:
        await agent.submit(phrase, "voice")
        await agent.running
    calls = planner.calls
    assert agent.chatting()
    await agent.speculate("so anyway the next level is hard")
    await asyncio.sleep(0.05)
    assert planner.calls == calls  # chatter: no plan per word
    await agent.speculate("so anyway the next level is hard", pause=True)
    await asyncio.sleep(0.05)
    assert planner.calls == calls + 1  # a pause still plans ahead
    agent.speculation.cancel()
    agent.spec_started_at = agent.pacer.planned_at = 0
    await agent.speculate("Pip, open my notes please")
    await asyncio.sleep(0.05)
    assert planner.calls == calls + 2  # naming Pip always plans ahead


async def test_an_unexpected_app_jumping_forward_stops_the_plan_and_replans():
    from opendive.watcher import ScreenWatcher

    agent, desktop, planner, events, _ = make([
        ['{"title":"Save"}', '{"do":"press","target":"Send"}', '{"do":"type","text":"after"}', '{"done":"x"}'],
        ['{"title":"Save"}', '{"say":"A security prompt appeared"}', '{"done":"asked"}'],
    ])
    original_press = desktop.press

    def press_and_prompt(element):
        desktop.front = FakeApp("SecurityAgent", pid=77)  # a system prompt takes the front
        return original_press(element)

    desktop.press = press_and_prompt
    agent.watcher = ScreenWatcher(desktop)
    agent.watcher.poll()
    await agent.run("press the button and type after")
    assert [what for _, what in desktop.log] == ["press Send"]  # "type after" never ran into the prompt
    assert planner.calls == 2
    follow_up = planner.seen_turns[1][-1].text
    assert "unexpectedly" in follow_up and "SecurityAgent" in follow_up


async def test_pointer_steps_fail_fast_when_dexter_is_down():
    agent, desktop, planner, events, _ = make([['{"title":"Drag"}', '{"do":"pointer","instruction":"Drag the card"}',
                                                 '{"done":"x"}'], ['{"title":"Drag"}', '{"done":"gave up"}']])

    class DownHand:
        def ready(self):
            return False

        def ensure_open(self):
            raise RuntimeError("connection refused")

        def phase(self):
            return "failed: connection refused"

    agent.executor.hand = DownHand()
    started = time.monotonic()
    await agent.run("drag the card")
    assert time.monotonic() - started < 3  # not the half-minute wait for a server that is down
    fail = next(e for e in events if e["type"] == "step" and e.get("status") == "fail")
    assert "not ready" in fail["detail"] and "sx/sy" in fail["detail"]


async def test_a_click_by_pixels_on_send_is_still_reviewed():
    agent, desktop, planner, events, asked = make([['{"title":"Send"}', '{"do":"click","x":120,"y":110}', '{"done":"ok"}']],
                                                  confirm_answer=False)
    desktop.label_at = lambda x, y: "Send"
    await agent.run("send it")
    assert asked == ["Click at 120, 110"]  # the user was asked, and declined
    assert desktop.log == []


async def test_drawings_can_be_edited_recolored_and_erased_by_id():
    agent, desktop, planner, events, _ = make([
        ['{"title":"Mark"}', '{"do":"annotate","shape":"circle","x":10,"y":10,"w":50,"h":20,"id":"code","text":"Coding"}',
         '{"do":"annotate","shape":"text","x":100,"y":10,"text":"fast","id":"word"}', '{"done":"marked"}'],
        ['{"title":"Fix"}', '{"do":"recolor","id":"code","color":"green"}', '{"do":"erase","text":"fast"}',
         '{"do":"annotate","shape":"circle","x":10,"y":10,"w":50,"h":20,"id":"code","text":"Code"}', '{"done":"ok"}'],
    ])
    await agent.run("circle the coding results")
    assert set(agent.executor.drawings) == {"code", "word"}
    await agent.run("make it green, erase the word and rename it")
    assert set(agent.executor.drawings) == {"code"}
    assert agent.executor.drawings["code"]["text"] == "Code" and agent.executor.drawings["code"]["color"] == "coral"
    kinds = [(e["type"], e.get("id")) for e in events if e["type"] in ("annotate", "erase_annotation")]
    assert ("erase_annotation", "word") in kinds
    recolor = [e for e in events if e["type"] == "annotate" and e.get("color") == "green"]
    assert recolor and recolor[0]["id"] == "code"
    request = planner.seen_turns[1][-1].text
    assert 'id "code"' in request and 'id "word"' in request  # the planner sees what it drew


async def test_a_note_is_a_list_kept_on_screen_and_ticked_off():
    agent, desktop, planner, events, _ = make([
        ['{"title":"List"}', '{"do":"note","id":"todo","title":"To do","items":["Reply to Anna","Unzip"]}', '{"done":"ok"}'],
        ['{"title":"Tick"}', '{"do":"note","id":"todo","title":"To do","items":["Reply to Anna","Unzip","Call mom"],"done":[0]}',
         '{"done":"ok"}'],
    ])
    await agent.run("keep a to-do list")
    await agent.run("I replied to Anna, add call mom")
    notes = [e for e in events if e["type"] == "note"]
    assert notes[-1]["items"] == ["Reply to Anna", "Unzip", "Call mom"] and notes[-1]["done"] == [0]
    assert "[done] Reply to Anna" in "\n".join(agent.executor.drawings_digest())


async def test_dictation_types_phrases_edits_by_voice_and_ends():
    agent, desktop, planner, events, _ = make([['{"title":"Email"}', '{"do":"dictate","translate_to":"English"}',
                                                 '{"done":"dictating"}']])
    replies = iter(['{"text":"Hi Anna!"}', '{"text":"The demo is ready."}',
                    '{"edit":{"find":"Hi Anna!","replace":"Dear Anna,"}}', '{"end":true}'])
    prompts = []

    async def quick(system, text, image, speed):
        prompts.append((system, text))
        return next(replies)

    planner.quick = quick
    replaced = []
    desktop.replace_text = lambda find, replace: replaced.append((find, replace)) or True
    await agent.run("I'll dictate an email to Anna in English")
    assert agent.dictation is not None
    for phrase in ["Привет, Анна!", "Демо готово.", "в начале напиши лучше Dear Anna", "хватит"]:
        await agent.submit(phrase, "voice")
    assert [what for _, what in desktop.log] == ["type Hi Anna!", "type  The demo is ready."]
    assert replaced == [("Hi Anna!", "Dear Anna,")]
    assert agent.dictation is None
    assert "Translate it into English" in prompts[0][0]
    assert "Dear Anna" not in prompts[0][1] and "Hi Anna!" in prompts[1][1]  # the model sees what is written so far
    assert planner.calls == 1  # the phrases were not planned as tasks


async def test_a_command_during_dictation_ends_it_and_runs():
    agent, desktop, planner, events, _ = make([['{"title":"Note"}', '{"do":"dictate"}', '{"done":"dictating"}'],
                                                ['{"title":"Send"}', '{"do":"key","keys":["cmd","enter"]}', '{"done":"sent"}']])

    async def quick(system, text, image, speed):
        return '{"command":"send it"}'

    planner.quick = quick
    await agent.run("take a note")
    await agent.submit("ok send it", "voice")
    await agent.running
    assert agent.dictation is None and planner.calls == 2


async def test_a_background_wait_runs_its_follow_up_while_other_work_goes_on(monkeypatch, tmp_path):
    import opendive.agent as agent_module

    monkeypatch.setattr(agent_module, "WATCH_POLL_S", 0.05)
    target = tmp_path / "archive.zip"
    agent, desktop, planner, events, _ = make([
        ['{"title":"Download"}', f'{{"do":"when","file":"{tmp_path}/*.zip","then":"unzip archive.zip"}}',
         '{"done":"downloading"}'],
        ['{"title":"Reply"}', '{"do":"type","text":"hello"}', '{"done":"replied"}'],
        ['{"title":"Unzip"}', '{"do":"key","keys":["cmd","o"]}', '{"done":"unzipped"}'],
    ])
    await agent.run("download the archive and unzip it when it is done")
    assert len(agent.watches) == 1
    await agent.run("reply to the email: hello")  # other work while the download runs
    (tmp_path / "archive.zip.crdownload").write_text("x")
    await asyncio.sleep(0.2)
    assert planner.calls == 2  # a partial download is not done yet
    (tmp_path / "archive.zip.crdownload").unlink()
    target.write_text("zip")
    for _ in range(40):
        await asyncio.sleep(0.05)
        if planner.calls == 3:
            break
    await agent.running
    assert planner.calls == 3 and agent.watches == []
    assert [what for _, what in desktop.log] == ["type hello", "key cmd+o"]
    assert "Waiting in the background" in planner.seen_turns[1][-1].text


async def test_drawings_go_when_the_user_switches_to_another_app_but_notes_stay():
    from opendive.watcher import ScreenWatcher

    agent, desktop, planner, events, _ = make([['{"title":"Mark"}', '{"do":"annotate","shape":"circle","x":1,"y":1,"id":"c"}',
                                                 '{"do":"note","id":"todo","items":["a"]}', '{"done":"ok"}']])
    agent.watcher = ScreenWatcher(desktop)
    agent.watcher.listeners.append(agent._on_screen_change)
    agent.watcher.poll()
    await agent.submit("circle it and keep a note", "typed")
    await agent.running
    desktop.front = FakeApp("Claude", pid=5)  # the user goes to another app
    await asyncio.to_thread(agent.watcher.poll)
    await asyncio.sleep(0.05)
    assert agent.executor.drawings == {} and "todo" in agent.executor.notes
    clear = [e for e in events if e["type"] == "clear_annotations"]
    assert clear and clear[-1].get("keep_notes") is True


async def test_clearing_all_drawings_also_removes_notes():
    agent, desktop, planner, events, _ = make([['{"title":"Note"}', '{"do":"note","id":"todo","items":["a"]}',
                                                 '{"do":"clear_annotations"}', '{"done":"ok"}']])
    await agent.run("note then clear")
    assert agent.executor.notes == {}


async def test_a_click_is_refused_when_another_app_took_the_front():
    from opendive.plan import Action

    agent, desktop, planner, events, _ = make([])
    executor = agent.executor
    executor.reset([])
    real = desktop.frontmost_app
    desktop.frontmost_app = lambda: type("App", (), {"name": "Claude", "pid": 1, "bundle_id": None})()
    try:
        result = await executor.run(Action("click", {"x": 10, "y": 10, "button": "left", "count": 1}), "Dia")
        assert not result.ok and "Claude is in front, not Dia" in result.detail
        assert not any(what.startswith("click") for _, what in desktop.log)
    finally:
        desktop.frontmost_app = real


async def test_keys_and_text_are_refused_when_another_app_took_the_front():
    from opendive.plan import Action

    agent, desktop, planner, events, _ = make([])
    executor = agent.executor
    executor.reset([])
    real = desktop.frontmost_app
    desktop.frontmost_app = lambda: type("App", (), {"name": "Safari", "pid": 1, "bundle_id": None})()
    try:
        before = list(desktop.log)
        for action, done in ((Action("key", {"keys": ["cmd", "n"]}), "pressed"),
                             (Action("type", {"text": "snowman", "enter": False}), "typed")):
            result = await executor.run(action, "Blender")
            assert not result.ok and f"Safari is in front, not Blender: nothing was {done}" in result.detail
        assert desktop.log == before  # no key reached Safari
        result = await executor.run(Action("key", {"keys": ["cmd", "n"]}), "Safari")  # the planned app: it runs
        assert result.ok
    finally:
        desktop.frontmost_app = real


class CountingHand:
    """A vision hand that 'clicks' every time; after `done_after` clicks the window title says done."""

    def __init__(self, desktop, done_after=None, fail_from=None):
        self.desktop, self.done_after, self.fail_from, self.calls = desktop, done_after, fail_from, 0

    def ready(self):
        return True

    def pointer(self, instruction, timeout_s, end, stop, app=None):
        self.calls += 1
        if self.done_after is not None and self.calls >= self.done_after:
            self.desktop.window_title = lambda pid: "Click test · done"
        if self.fail_from is not None and self.calls >= self.fail_from:
            return False, "no target"
        return True, "clicked"


async def test_a_repeating_pointer_looks_again_each_time_and_stops_at_its_end_condition():
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    hand = CountingHand(desktop, done_after=5)
    agent.executor.hand = hand
    action = parse_item({"do": "pointer", "instruction": "Click the blue square", "repeat_s": 20,
                         "until": {"title": "done"}})  # fmt: skip
    result = await agent.executor.run(action, "Finder")
    assert result.ok and hand.calls == 5 and "5 times" in result.detail and "end condition" in result.detail


async def test_a_repeating_pointer_gives_up_when_the_hand_finds_nothing_twice():
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    hand = CountingHand(desktop, fail_from=3)
    agent.executor.hand = hand
    result = await agent.executor.run(parse_item({"do": "pointer", "instruction": "Click the blue square", "repeat_s": 20}), "Finder")
    assert result.ok and hand.calls == 4 and "2 times" in result.detail and "twice nothing" in result.detail


def test_a_pointer_until_must_name_a_condition():
    import pytest
    from opendive.plan import PlanError, parse_item

    with pytest.raises(PlanError):
        parse_item({"do": "pointer", "instruction": "Click the square", "repeat_s": 5, "until": {"colour": "red"}})
    with pytest.raises(PlanError):
        parse_item({"do": "pointer", "instruction": "Click the square", "repeat_s": 5, "until": "done"})


async def test_a_pixel_click_is_refused_when_its_window_moved_since_the_screenshot():
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    executor = agent.executor
    executor.points_per_pixel = (1.0, 1.0)
    executor.planned_window = (100.0, 100.0, 800.0, 600.0)
    desktop.window_frame = lambda pid: (100.0, 100.0, 800.0, 600.0)
    ok = await executor.run(parse_item({"do": "click", "sx": 300, "sy": 200}), "Finder")
    assert ok.ok
    desktop.window_frame = lambda pid: (340.0, 100.0, 800.0, 600.0)  # dragged aside before the click ran
    stale = await executor.run(parse_item({"do": "click", "sx": 300, "sy": 200}), "Finder")
    assert not stale.ok and "moved" in stale.detail
    outside = await executor.run(parse_item({"do": "click", "sx": 300, "sy": 950, "outside": True}), None)
    assert outside.ok  # a click meant for the Dock is not about this window


async def test_a_long_task_keeps_going_past_six_rounds_with_its_checklist_and_a_stronger_planner():
    build = [['{"title":"Build"}', '{"progress":"[x] part 1\\n[ ] part 2"}', '{"do":"key","keys":["cmd","n"]}',
              '{"check":"see it"}']]  # fmt: skip
    build += [['{"do":"key","keys":["cmd","n"]}', '{"check":"next part"}'] for _ in range(8)]
    build += [['{"progress":"[x] part 1\\n[x] part 2"}', '{"do":"key","keys":["cmd","s"]}', '{"done":"Built it"}']]
    agent, desktop, planner, events, _ = make(build)
    summary = await agent.run("build the whole thing")
    assert summary == "Built it" and planner.calls == 10  # not cut off after 6 rounds
    follow = planner.seen_turns[1][-1].text
    assert "## Your progress checklist" in follow and "[ ] part 2" in follow
    # round 3 only: the stronger model thinks once; the rest flows on the everyday one
    assert planner.strong[:2] == [False, False]
    assert planner.strong[2:] == [i == 2 for i in range(2, len(planner.strong))]


async def test_a_long_task_stops_when_rounds_get_nothing_done():
    stuck = [['{"title":"Try"}', '{"check":"look"}']] + [['{"check":"look again"}'] for _ in range(10)]
    agent, desktop, planner, events, _ = make(stuck)
    summary = await agent.run("do something impossible")
    assert "rounds in a row got nothing done" in summary and planner.calls == 3


async def test_the_next_request_sees_the_checklist_of_the_work_it_may_continue():
    rounds = [['{"title":"Snowman"}', '{"progress":"[x] body\\n[x] head\\n[-] hat (not asked for yet)"}',
               '{"do":"key","keys":["cmd","n"]}', '{"done":"Made the body and head"}'],
              ['{"do":"key","keys":["cmd","n"]}', '{"done":"Added the hat"}']]  # fmt: skip
    agent, desktop, planner, events, _ = make(rounds)
    await agent.run("make a snowman")
    await agent.run("now give him a hat")
    first = planner.seen_turns[1][-1].text
    assert "## Work in progress" in first and "[-] hat" in first


async def test_done_with_open_parts_on_the_checklist_is_sent_back_once():
    rounds = [['{"title":"Snowman"}', '{"progress":"[x] body\\n[ ] head\\n[ ] hat"}', '{"do":"key","keys":["cmd","n"]}',
               '{"done":"Made a snowman"}'],
              ['{"progress":"[x] body\\n[x] head\\n[x] hat"}', '{"do":"key","keys":["cmd","n"]}', '{"done":"Made a snowman"}']]  # fmt: skip
    agent, desktop, planner, events, _ = make(rounds)
    summary = await agent.run("make a snowman")
    assert summary == "Made a snowman" and planner.calls == 2
    pushed = planner.seen_turns[1][-1].text
    assert "still has open parts" in pushed and "[ ] head" in pushed


async def test_paste_puts_long_text_through_the_clipboard_and_a_press_keeps_its_own_app():
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    pasted = []
    desktop.paste_text = lambda text: pasted.append(text)
    result = await agent.executor.run(parse_item({"do": "paste", "text": "import bpy\nprint(1)", "enter": True}), "Finder")
    assert result.ok and pasted == ["import bpy\nprint(1)"] and "pasted 19 characters" in result.detail
    agent.executor.pointer_app = "Safari"  # left over from an older pointer step
    await agent.executor.run(parse_item({"do": "key", "keys": ["cmd", "n"]}), "Finder")
    assert agent.executor.pointer_app == "Finder"


def test_a_pointer_can_be_limited_to_the_apps_window():
    import pytest
    from opendive.plan import PlanError, parse_item

    assert parse_item({"do": "pointer", "instruction": "Click the square", "area": "window"}).args["window_only"]
    assert "window_only" not in parse_item({"do": "pointer", "instruction": "Click the square"}).args
    with pytest.raises(PlanError):
        parse_item({"do": "pointer", "instruction": "Click the square", "area": "dock"})


async def test_an_approval_holds_only_for_the_screen_the_user_saw():
    agent, desktop, planner, events, asked = make([['{"title":"Send"}', '{"do":"press","target":"Send"}', '{"done":"ok"}'],
                                                   ['{"done":"The draft changed; not sent"}']])  # fmt: skip
    title = {"now": "Reply to Anna"}
    desktop.window_title = lambda pid: title["now"]
    ask = agent.executor.confirm

    async def confirm(step_id, label, reason):
        title["now"] = "Reply to Bob"  # another draft came forward while the user decided
        return await ask(step_id, label, reason)

    agent.executor.confirm = confirm
    await agent.run("send it")
    told = planner.seen_turns[1][-1].text  # the planner hears why, and nothing was pressed
    assert "changed while the user was deciding" in told and "Reply to Bob" in told
    assert desktop.log == []


async def test_an_approval_on_an_unchanged_screen_goes_ahead():
    agent, desktop, planner, events, asked = make([['{"title":"Send"}', '{"do":"press","target":"Send"}', '{"done":"ok"}']])
    await agent.run("send it")
    assert asked and not any(e["type"] == "step" and e.get("status") == "fail" for e in events)


async def test_each_round_and_the_task_leave_a_timing_line(caplog):
    import logging

    agent, desktop, planner, events, _ = make([['{"title":"Send"}', '{"do":"press","target":"Send"}',
                                                '{"done":"sent"}']])
    with caplog.at_level(logging.INFO, logger="opendive.agent"):
        await agent.run("send it")
    lines = [r.getMessage() for r in caplog.records]
    assert any(m.startswith("round 1: ") and "first token" in m and "ended: done" in m for m in lines), lines
    assert any(m.startswith("task: ") and "first action" in m for m in lines), lines


class FrameSource:
    """Raw frames as the live stream gives them: a new number only when the screen changed."""

    def __init__(self, moving_s: float):
        import numpy as np

        self.started, self.moving_s, self.number = time.monotonic(), moving_s, 0
        self.np = np

    def __call__(self):
        from opendive.reflex import Frame

        elapsed = time.monotonic() - self.started
        if elapsed < self.moving_s:  # an animation: a new, different frame every ~8 ms
            self.number = int(elapsed / 0.008) + 1
        pixels = self.np.full((80, 120, 4), (self.number * 37) % 256, self.np.uint8)
        return Frame(pixels, time.monotonic(), self.number, (0.0, 0.0, 120.0, 80.0))


def test_settle_on_raw_frames_returns_soon_on_a_still_screen_and_waits_out_an_animation():
    agent, *_ = make([])
    executor = agent.executor
    started = time.monotonic()
    assert executor._settle_raw(FrameSource(0.0), 1.0)
    still = time.monotonic() - started
    assert still < 0.2  # SETTLE_MIN_S + SETTLE_STILL_S, not the 1 s cap
    started = time.monotonic()
    assert executor._settle_raw(FrameSource(0.3), 1.0)
    moving = time.monotonic() - started
    assert 0.3 <= moving < 0.5  # until the animation ended, then a still moment
    started = time.monotonic()
    assert executor._settle_raw(FrameSource(5.0), 0.25)
    assert time.monotonic() - started < 0.4  # never still: the cap
    assert executor._settle_raw(lambda: None, 1.0) is False  # no frames: the caller falls back


class ScreenHand(CountingHand):
    """A counting hand with a live screen: each press changes the screen only when `changes` says so."""

    def __init__(self, desktop, changes):
        super().__init__(desktop)
        import numpy as np

        self.np, self.changes, self.shade = np, changes, 0

    def pointer(self, instruction, timeout_s, end, stop, app=None):
        if self.changes(self.calls):
            self.shade = (self.shade + 90) % 256
        return super().pointer(instruction, timeout_s, end, stop, app)

    def frame_pixels(self):
        from opendive.reflex import Frame

        return Frame(self.np.full((80, 120, 4), self.shade, self.np.uint8), time.monotonic(), self.calls,
                     (0.0, 0.0, 120.0, 80.0))  # fmt: skip


async def test_a_repeating_pointer_stops_after_two_presses_that_change_nothing():
    from opendive import executor as executor_module
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    agent.executor.hand = ScreenHand(desktop, changes=lambda n: n < 3)  # three presses do something, then none
    original, executor_module.REFLEX = executor_module.REFLEX, False  # the hand alone, no reflex
    try:
        result = await agent.executor.run(parse_item({"do": "pointer", "instruction": "Click the blue square",
                                                      "repeat_s": 20}), "Finder")  # fmt: skip
    finally:
        executor_module.REFLEX = original
    assert result.ok and agent.executor.hand.calls == 5 and "changed nothing" in result.detail, result.detail


async def test_presses_that_keep_changing_the_screen_go_on():
    from opendive import executor as executor_module
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    agent.executor.hand = ScreenHand(desktop, changes=lambda n: True)
    agent.executor.hand.done_after = 6
    original, executor_module.REFLEX = executor_module.REFLEX, False
    try:
        result = await agent.executor.run(parse_item({"do": "pointer", "instruction": "Click the blue square",
                                                      "repeat_s": 20, "until": {"title": "done"}}), "Finder")  # fmt: skip
    finally:
        executor_module.REFLEX = original
    assert result.ok and agent.executor.hand.calls == 6 and "end condition" in result.detail, result.detail


async def test_a_new_tab_opens_while_the_user_talks_and_the_words_follow_live():
    agent, desktop, planner, events, _ = make([
        ['{"title":"Open page"}', '{"do":"key","keys":["cmd","t"]}', '{"check":"the request is not finished"}'],
        ['{"title":"Open page"}', '{"do":"key","keys":["cmd","t"]}', '{"do":"type","text":"wikipedia","enter":false}',
         '{"check":"the request is not finished"}'],
        ['{"title":"Open page"}', '{"do":"key","keys":["cmd","t"]}', '{"do":"type","text":"wikipedia.org","enter":true}',
         '{"done":"opened"}'],
    ])
    await agent.speculate("open a new tab and")
    await asyncio.sleep(0.2)
    assert [what for _, what in desktop.log] == ["key cmd+t"]  # the tab opens while the user is still talking
    agent.spec_started_at = agent.pacer.planned_at = 0
    await agent.speculate("open a new tab and go to wikipedia")
    await asyncio.sleep(0.25)
    assert [what for _, what in desktop.log] == ["key cmd+t", "type wikipedia"]  # no second tab
    await agent.submit("open a new tab and go to wikipedia dot org", "voice")
    await agent.running
    # the final words change the live ones by difference (no select-all that could wipe a field), then Enter
    assert [what for _, what in desktop.log] == ["key cmd+t", "type wikipedia", "type .org", "key enter"]
    assert agent.voice_early == {} and not agent.voice_typed  # the request is over: nothing carries to the next


async def test_spotlight_opens_on_its_name_and_shows_the_words_so_far():
    agent, desktop, planner, events, _ = make([
        ['{"title":"Find a file"}', '{"do":"spotlight","query":"","enter":false}', '{"check":"not finished"}'],
        ['{"title":"Find a file"}', '{"do":"spotlight","query":"budget","enter":true}', '{"done":"found"}'],
    ])
    calls = []
    desktop.spotlight = lambda query, enter=True, chunk=20, wait=3.0, already_open=False: calls.append(
        (query, enter, already_open))
    await agent.speculate("open spotlight and find")
    await asyncio.sleep(0.2)
    assert calls == [("", False, False)]  # Spotlight is up before the user says what to find
    await agent.submit("open spotlight and find budget", "voice")
    await agent.running
    assert calls == [("", False, False), ("budget", True, True)]  # typed into the open Spotlight, not reopened


async def test_a_type_with_nothing_opened_first_still_waits_for_the_final_words():
    agent, desktop, planner, events, _ = make([['{"title":"Type"}', '{"do":"type","text":"hello"}', '{"done":"ok"}']])
    await agent.speculate("type hello in the note")
    await asyncio.sleep(0.15)
    assert desktop.log == []


async def test_a_checked_click_moves_onto_its_named_target_nearby():
    from opendive.plan import Action

    agent, desktop, *_ = make([])
    executor = agent.executor
    executor.reset([desktop.send])  # "Send" at 100,100 60x24: centre 130,112
    desktop.label_at = lambda x, y: "Cancel"
    result = await executor.run(Action("click", {"x": 200, "y": 150, "button": "left", "count": 1, "target": "Send"}),
                                "Finder")  # fmt: skip
    assert result.ok and 'moved' in result.detail and '"Send"' in result.detail
    assert [what for _, what in desktop.log][-1] == "click 130.0,112.0"


async def test_a_checked_click_on_something_else_is_refused_once():
    from opendive.plan import Action

    agent, desktop, *_ = make([])
    executor = agent.executor
    executor.reset([])
    desktop.label_at = lambda x, y: "Delete account"
    click = Action("click", {"x": 600, "y": 500, "button": "left", "count": 1, "target": "Save"})
    first = await executor.run(click, "Finder")
    assert not first.ok and 'is on "Delete account", not "Save"' in first.detail
    assert not any(what.startswith("click") for _, what in desktop.log)
    second = await executor.run(click, "Finder")  # the planner looked again and insists: its call
    assert second.ok


async def test_typing_reports_whether_the_focused_field_took_the_text():
    from opendive.plan import Action

    agent, desktop, *_ = make([])
    executor = agent.executor
    executor.reset([])
    desktop.focused_text = lambda: "Dear Anna, the snowman is done"
    result = await executor.run(Action("type", {"text": "the snowman is done", "enter": False}), "Finder")
    assert result.ok and "the focused field shows it" in result.detail
    desktop.focused_text = lambda: "something else"
    result = await executor.run(Action("type", {"text": "hello there", "enter": False}), "Finder")
    assert "does NOT show it" in result.detail


def test_the_words_after_an_anchor_are_found_in_any_language():
    from opendive.agent import _after_anchor

    assert _after_anchor("Could you open, please, the spotlight and type the telegram app?", "type the") == "telegram app"
    assert _after_anchor("открой спотлайт и найди Телеграм", "и найди") == "Телеграм"
    assert _after_anchor("open the spotlight and type", "type the") == ""  # not said yet
    assert _after_anchor("type the a, then type the b", "type the") == "b"  # the latest place


async def test_spotlight_text_follows_the_words_without_waiting_for_a_model_call():
    final = ['{"do":"spotlight","query":"telegram app","enter":true}', '{"done":"ok"}']
    agent, desktop, planner, events, _ = make([
        ['{"title":"Find"}', '{"do":"spotlight","query":"tele","follows":"type the","enter":false}',
         '{"check":"not finished"}'],
        final, final,  # the planner keeps listening while the words go live (a plan that ends there has no Enter)
    ])
    calls = []
    desktop.spotlight = lambda query, enter=True, chunk=20, wait=3.0, already_open=False: calls.append(
        (query, enter, already_open))
    await agent.speculate("open the spotlight and type the tele")
    await asyncio.sleep(0.2)
    assert calls == [("tele", False, False)]
    await agent.speculate("open the spotlight and type the telegram")
    await agent.speculate("open the spotlight and type the telegram app")
    assert calls[-1] == ("telegram app", False, True)  # into the open Spotlight, as the words come
    await agent.submit("open the spotlight and type the telegram app", "voice")
    await agent.running
    assert calls[-1] == ("telegram app", True, True)  # Enter only now


async def test_the_plan_being_written_is_not_cancelled_while_the_sentence_goes_on():
    agent, desktop, planner, events, _ = make(
        [['{"title":"Tab"}', '{"do":"key","keys":["cmd","t"]}', '{"check":"not finished"}'],
         ['{"title":"Tab"}', '{"do":"key","keys":["cmd","t"]}', '{"check":"not finished"}']])
    planner.delay_s = 0.06
    await agent.speculate("open a new tab")
    first = agent.speculation
    agent.spec_started_at = agent.pacer.planned_at = 0
    await agent.speculate("open a new tab and go")  # the user goes on before the first plan is out
    assert agent.speculation is first and not first.cancelled
    await asyncio.sleep(0.5)
    assert [what for _, what in desktop.log].count("key cmd+t") == 1  # opened while talking, once


async def test_spotlight_left_open_by_one_phrase_is_known_to_the_next():
    agent, desktop, planner, events, _ = make([])
    agent.executor.spotlight_live = True
    agent.voice_at = time.monotonic()
    from opendive.agent import Metrics

    ctx = await agent._context(Metrics())
    turn = agent._first_turn("and type the telegram", ctx, "voice")
    assert "Spotlight is open now" in turn.text


async def test_typing_while_it_works_steers_the_task_instead_of_replacing_it():
    agent, desktop, planner, events, _ = make([
        ['{"title":"Notes"}', '{"do":"open_app","app":"Notes"}', '{"do":"wait","seconds":0.3}',
         '{"do":"type","text":"old plan"}', '{"done":"ok"}'],
        ['{"title":"Notes"}', '{"do":"type","text":"in the other window"}', '{"done":"ok"}'],
    ])
    await agent.submit("write a note", "typed")
    await asyncio.sleep(0.15)  # the first step ran; the wait is in progress
    await agent.submit("use the other window", "typed")
    await agent.running
    logged = [what for _, what in desktop.log]
    assert "type old plan" not in logged and "type in the other window" in logged  # the batch stopped; replanned
    assert planner.calls == 2
    assert "The user added, while you were working" in planner.seen_turns[-1][-1].text
    assert any(e["type"] == "steered" for e in events)


def test_open_url_takes_a_browser_and_quit_app_names_an_app():
    from opendive.plan import parse_item

    step = parse_item({"do": "open_url", "url": "https://example.com", "browser": "Safari"})
    assert step.args == {"url": "https://example.com", "browser": "Safari"}
    assert parse_item({"do": "open_url", "url": "https://example.com"}).args == {"url": "https://example.com"}
    quit_step = parse_item({"do": "quit_app", "app": "Telegram"})
    assert quit_step.kind == "quit_app" and quit_step.label == "Quit “Telegram”"


def test_logs_hold_no_request_or_screen_text_by_default(monkeypatch):
    from opendive import privacy

    monkeypatch.setattr(privacy, "LOG_TEXT", False)
    assert privacy.shown("send Anna the contract") == "<22 chars>"
    assert privacy.shown("") == ""
    monkeypatch.setattr(privacy, "LOG_TEXT", True)
    assert privacy.shown("send Anna the contract") == "send Anna the contract"


async def test_the_task_journal_keeps_timings_not_text(tmp_path, monkeypatch):
    from opendive import agent as agent_module, privacy

    monkeypatch.setattr(agent_module, "JOURNAL_DIR", tmp_path)
    monkeypatch.setattr(agent_module, "JOURNAL", True)
    monkeypatch.setattr(privacy, "LOG_TEXT", False)
    agent, desktop, planner, events, _ = make([['{"title":"Notes"}', '{"do":"type","text":"secret words"}',
                                                '{"done":"ok"}']])
    await agent.submit("type my secret words", "typed")
    await agent.running
    written = "".join(p.read_text() for p in tmp_path.glob("*.jsonl"))
    assert written and "secret" not in written and "timing_ms" in written


def test_app_memory_keeps_how_not_what_was_typed():
    from opendive.memory import _without_typed_text

    assert _without_typed_text('{"do":"type","text":"Anna, I am late"}') == '{"do": "type", "text": "…"}'
    assert _without_typed_text('{"do":"click","x":1,"y":2}') == '{"do":"click","x":1,"y":2}'


def test_several_displays_are_listed_and_previewed():
    from opendive import context
    from opendive.desktop import WindowInfo

    desktop = FakeDesktop()
    desktop.displays = lambda: [(0.0, 0.0, 1512.0, 982.0), (1512.0, 0.0, 1920.0, 1080.0)]
    desktop.display_preview = lambda index: b"preview-%d" % index
    desktop.list_windows = lambda: [WindowInfo("Notes", "Shopping", 1, (1600.0, 100.0, 800.0, 600.0), True)]
    ctx = context.build(desktop, None, with_image=True)
    assert "2 displays" in ctx.text and "display 1: 1920x1080 at 1512,0" in ctx.text
    assert 'Notes - "Shopping" (display 1)' in ctx.text
    assert ctx.previews == [("Preview of display 1 (for reading; not for pixel clicks)", b"preview-1")]


def test_one_display_adds_nothing():
    from opendive import context

    desktop = FakeDesktop()
    desktop.displays = lambda: [(0.0, 0.0, 1512.0, 982.0)]
    ctx = context.build(desktop, None, with_image=True)
    assert "displays" not in ctx.text and ctx.previews == []


def test_previews_reach_only_the_newest_request():
    from opendive.config import Settings
    from opendive.planner import AnthropicPlanner, Turn

    planner = AnthropicPlanner.__new__(AnthropicPlanner)
    planner.settings = Settings()
    turns = [Turn("user", "old", b"img", previews=[("Preview of display 1", b"old")]),
             Turn("assistant", "ok"), Turn("user", "new", b"img", previews=[("Preview of display 1", b"new")])]
    messages = planner.messages(turns)
    images = lambda m: [c for c in m["content"] if c.get("type") == "image"]  # noqa: E731
    assert len(images(messages[0])) == 1 and len(images(messages[2])) == 2


def _scroll_world(app_inverts: bool):
    import numpy as np

    from opendive.reflex import Frame

    rng = np.random.default_rng(7)
    rows = np.repeat(rng.integers(0, 255, size=(400, 1, 1), dtype=np.uint8), 10, axis=0)  # 4000 px of rows
    content = np.repeat(np.repeat(rows, 300, axis=1), 4, axis=2).copy()
    content[:, :40, 1] = np.repeat(rng.integers(0, 255, size=(400, 1), dtype=np.uint8), 10, axis=0)  # avatars
    state = {"top": 1500, "posted": [], "moved_to": None}

    class Hand:
        def frame_pixels(self):
            return Frame(content[state["top"]: state["top"] + 600].copy(), time.monotonic(), 1, (0.0, 0.0, 300.0, 600.0))

    def scroll(direction, amount, inverted=False, at=None):
        state["posted"].append((direction, amount, inverted))
        state["at"] = at
        sign = 1 if direction == "down" else -1
        if app_inverts != inverted:
            sign = -sign
        state["top"] = int(min(3400, max(0, state["top"] + sign * amount * 30)))

    return Hand(), scroll, state


def test_scroll_shift_tells_which_way_the_content_moved():
    import numpy as np

    from opendive.executor import scroll_shift

    rng = np.random.default_rng(1)
    page = rng.integers(0, 255, size=(1200, 200, 4), dtype=np.uint8)
    assert scroll_shift(page[400:1000], page[400:1000], True) == 0
    assert scroll_shift(page[400:1000], page[480:1080], True) == -80  # scrolled down: content went up 80 px
    assert scroll_shift(page[400:1000], page[340:940], True) == 60
    assert scroll_shift(page[400:1000], rng.integers(0, 255, size=(600, 200, 4), dtype=np.uint8), True) is None


async def test_a_scroll_that_went_the_wrong_way_is_corrected_and_remembered():
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    hand, scroll, state = _scroll_world(app_inverts=True)
    agent.executor.hand = hand
    desktop.scroll, desktop.move = scroll, lambda x, y: state.update(moved_to=(x, y))
    desktop.scroll_areas = lambda pid: [(0.0, 0.0, 300.0, 600.0), (0.0, 0.0, 80.0, 600.0)]
    start = state["top"]
    result = await agent.executor.run(parse_item({"do": "scroll", "direction": "down", "amount": 5}), "Finder")
    assert result.ok and "other way round: corrected" in result.detail
    assert state["top"] == start + 150  # further down, as asked
    assert state["moved_to"] == (150.0, 300.0)  # the window's main scrolling part, not wherever the pointer was
    result = await agent.executor.run(parse_item({"do": "scroll", "direction": "down", "amount": 2}), "Finder")
    assert result.detail == "scrolled down (60 px)" and state["posted"][-1] == ("down", 2, True)  # remembered


async def test_a_scroll_at_a_point_scrolls_the_part_under_it():
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    hand, scroll, state = _scroll_world(app_inverts=False)
    agent.executor.hand = hand
    desktop.scroll, desktop.move = scroll, lambda x, y: state.update(moved_to=(x, y))
    desktop.scroll_areas = lambda pid: [(0.0, 0.0, 300.0, 600.0)]
    result = await agent.executor.run(parse_item({"do": "scroll", "direction": "up", "x": 60, "y": 200}), "Finder")
    assert result.ok and result.detail.startswith("scrolled up") and state["moved_to"] == (60, 200)
    state["top"] = 0
    result = await agent.executor.run(parse_item({"do": "scroll", "direction": "up", "x": 60, "y": 200}), "Finder")
    assert result.detail.startswith("nothing moved")


def test_the_docks_invisible_full_screen_window_does_not_cover_apps():
    from opendive.executor import _top_window_at

    def window(owner, layer, x, y, w, h):
        return {"owner": owner, "layer": layer, "alpha": 1.0, "x": x, "y": y, "w": w, "h": h}

    windows = [window("OPENDIVE", 25, 0, 0, 1512, 982), window("Dock", 20, 0, 0, 1512, 982),
               window("Blender", 0, 0, 33, 1512, 872)]
    assert _top_window_at(windows, 400, 66, (1512, 982))["owner"] == "Blender"
    menu = window("Blender", 101, 380, 50, 200, 300)  # a real popup over the point still counts
    assert _top_window_at([window("Notes", 101, 380, 50, 200, 300), *windows], 400, 66, (1512, 982))["owner"] == "Notes"
    assert _top_window_at([menu, *windows], 400, 66, (1512, 982)) is menu


async def test_typing_where_no_field_takes_characters_pastes_instead():
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    pasted = []
    desktop.focused_takes_text = lambda: False  # Blender's console: no AX text field in focus
    desktop.paste_text = lambda text: pasted.append(text)
    result = await agent.executor.run(parse_item({"do": "type", "text": "print(123)", "enter": True}), "Finder")
    assert result.ok and pasted == ["print(123)"] and "pasted 10 characters and pressed Enter" in result.detail
    desktop.focused_takes_text = lambda: True
    result = await agent.executor.run(parse_item({"do": "type", "text": "hello"}), "Finder")
    assert result.detail.startswith("typed 5 characters") and pasted == ["print(123)"]


async def test_live_words_are_replaced_by_difference_never_by_select_all():
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    desktop.focused_takes_text = lambda: True
    run = agent.executor.run
    await run(parse_item({"do": "type", "text": "tele"}).__class__("type", {"text": "tele", "enter": False, "replace": True}), "Finder")
    await run(parse_item({"do": "type", "text": "x"}).__class__("type", {"text": "telegram", "enter": False, "replace": True}), "Finder")
    await run(parse_item({"do": "type", "text": "x"}).__class__("type", {"text": "telegraph", "enter": False, "replace": True}), "Finder")
    log = [what for _, what in desktop.log]
    assert "key cmd+a" not in log
    assert log == ["type tele", "type gram", "key backspace", "type ph"]


async def test_a_drag_goes_through_its_points_in_screen_points():
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    dragged = []
    desktop.drag = lambda points, seconds, keys: dragged.append((points, seconds, keys))
    agent.executor.points_per_pixel = (0.5, 0.5)
    step = parse_item({"do": "drag", "spath": [[100, 200], [300, 400]], "keys": ["shift"]})
    assert step.label == "Drag from 100, 200 to 300, 400 px"
    result = await agent.executor.run(step, "Finder")
    assert result.ok and dragged == [([(50.0, 100.0), (150.0, 200.0)], 0.25, ["shift"])]


def test_drawing_on_an_empty_canvas_needs_no_confirmation():
    from opendive.plan import Action
    from opendive.safety import review_reason

    draw = Action("pointer", {"instruction": "Drag from the empty canvas at the upper left to draw a box"})
    assert review_reason(draw, "Safari") is None
    assert review_reason(Action("press", {"target": "Empty Trash"}), "Finder") is not None


def test_the_everyday_planner_answers_without_a_thinking_pause():
    from opendive.planner import thinking_off

    assert thinking_off("claude-haiku-5-5") == {"type": "disabled"}
    assert thinking_off("claude-sonnet-5-5") == {"type": "between_tools"}
    assert thinking_off("claude-opus-5-5") is None  # the escalation model keeps thinking: the rare pause to think
    assert thinking_off("claude-haiku-4-5") is None


async def test_wait_for_gives_up_early_once_the_screen_is_still(monkeypatch):
    import numpy as np

    from opendive import executor as executor_module
    from opendive.plan import parse_item
    from opendive.reflex import Frame

    monkeypatch.setattr(executor_module, "WAIT_STILL_S", 0.3)
    agent, desktop, *_ = make([])

    class StillHand:
        def frame_pixels(self):
            return Frame(np.full((80, 120, 4), 200, np.uint8), time.monotonic(), 1, (0.0, 0.0, 120.0, 80.0))

    agent.executor.hand = StillHand()
    started = time.monotonic()
    result = await agent.executor.run(parse_item({"do": "wait_for", "element": "Play", "timeout_s": 10}), "Finder")
    assert not result.ok and "has not changed" in result.detail and time.monotonic() - started < 2


def test_typing_into_something_that_is_not_plainly_a_field_raises_no_false_alarm():
    agent, desktop, *_ = make([])
    desktop.focused_text = lambda: ""
    desktop.focused_takes_text = lambda: None  # web content
    assert agent.executor._where_typed("Start") == ""
    desktop.focused_takes_text = lambda: True
    assert "does NOT show it" in agent.executor._where_typed("Start")


async def test_a_click_a_guard_held_back_is_replanned_by_the_everyday_model():
    agent, desktop, planner, events, _ = make([
        ['{"title":"Send"}', '{"do":"click","x":10,"y":10,"target":"Send"}', '{"check":"sent?"}'],
        ['{"title":"Send"}', '{"done":"looked again"}'],
    ])
    desktop.label_at = lambda x, y: "Cancel"
    await agent.submit("click send", "typed")
    await agent.running
    assert planner.strong == [False, False]  # refused once: a fresh look, not the slow thinking model


async def test_the_keyboard_layout_and_status_icons_stay_untouched_unless_asked():
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    result = await agent.executor.run(parse_item({"do": "key", "keys": ["ctrl", "space"]}), "Finder")
    assert not result.ok and "keyboard layout" in result.detail and desktop.log == []
    desktop.app_at = lambda x, y: "TextInputMenuAgent"
    result = await agent.executor.run(parse_item({"do": "click", "x": 1194, "y": 16}), "Finder")
    assert not result.ok and "menu bar icon" in result.detail
    result = await agent.executor.run(parse_item({"do": "click", "x": 1194, "y": 16, "outside": True}), "Finder")
    assert result.ok  # the user asked about it


async def test_nothing_is_ever_typed_or_pasted_into_a_password_field():
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    desktop.focused_is_secure = lambda: True
    for step in ({"do": "type", "text": "excalidraw.com", "enter": True}, {"do": "paste", "text": "hello"}):
        result = await agent.executor.run(parse_item(step), "Finder")
        assert not result.ok and "password field" in result.detail
    assert desktop.log == []


def test_everyday_menus_and_sign_in_need_no_confirmation():
    from opendive.plan import Action
    from opendive.safety import review_reason

    assert review_reason(Action("menu", {"path": ["Format", "Font", "Show Fonts"]}), "TextEdit") is None
    assert review_reason(Action("press", {"target": "Sign in"}), "Safari") is None
    assert review_reason(Action("press", {"target": "Sign the document"}), "Preview") is not None
    assert review_reason(Action("press", {"target": "Format the disk"}), "Disk Utility") is not None


async def test_a_plan_with_an_unreadable_line_is_not_taken_as_done():
    agent, desktop, planner, events, _ = make([
        ['{"title":"Script"}', '{"do":"key","keys":["a"]}', '{"do":"key","keys":}'],
        ['{"title":"Script"}', '{"do":"key","keys":["b"]}', '{"done":"ran it"}'],
    ])
    await agent.submit("run a script", "typed")
    await agent.running
    assert planner.calls == 2  # the broken line was asked for again, not skipped into a false "Done"
    assert "could not be read" in planner.seen_turns[-1][-1].text or "bad line" in planner.seen_turns[-1][-1].text


async def test_a_planned_wait_ends_once_the_screen_has_settled():
    import numpy as np

    from opendive.plan import parse_item
    from opendive.reflex import Frame

    agent, desktop, *_ = make([])

    class StillHand:
        def frame_pixels(self):
            return Frame(np.full((80, 120, 4), 90, np.uint8), time.monotonic(), 1, (0.0, 0.0, 120.0, 80.0))

    agent.executor.hand = StillHand()
    started = time.monotonic()
    result = await agent.executor.run(parse_item({"do": "wait", "seconds": 2}), "Finder")
    assert result.ok and "settled" in result.detail and time.monotonic() - started < 1.0


async def test_done_after_text_that_no_field_reports_waits_for_one_look():
    agent, desktop, planner, events, _ = make([
        ['{"title":"Script"}', '{"do":"type","text":"print(1)","enter":true}', '{"done":"ran it"}'],
        ['{"done":"the console printed 1"}'],
    ])
    desktop.focused_text = lambda: None  # an app that draws its own console
    await agent.submit("run print(1) in the console", "typed")
    await agent.running
    assert planner.calls == 2  # done was held for one look at the screen


def test_a_long_label_is_named_by_its_part_before_the_first_comma():
    from opendive.desktop import Element, _score

    long_label = Element(None, "AXButton", "see more, visually reveals content which is already detected", None,
                         (0, 0, 10, 10), True)
    other = Element(None, "AXButton", "see more comments", None, (0, 0, 10, 10), True)
    assert _score(long_label, "see more", None) > _score(other, "see more", None)


async def test_a_pixel_click_that_would_land_in_another_app_is_held_back():
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    desktop.app_at = lambda x, y: "Claude"
    result = await agent.executor.run(parse_item({"do": "click", "x": 418, "y": 147}), "Finder")
    assert not result.ok and "is on Claude, not Finder" in result.detail and desktop.log == []
    desktop.app_at = lambda x, y: "Finder"
    assert (await agent.executor.run(parse_item({"do": "click", "x": 418, "y": 147}), "Finder")).ok


def test_the_look_says_where_the_keyboard_focus_is_and_what_it_holds():
    from opendive import context

    desktop = FakeDesktop()
    desktop.keyboard_focus = lambda: {"app": "Spotlight", "role": "textfield", "label": None, "text": "telegram bot"}
    ctx = context.build(desktop, None, with_image=False)
    assert 'Keyboard focus: Spotlight - textfield, its text: "telegram bot"' in ctx.text


def test_instant_intents_decide_only_clear_safe_first_steps():
    from opendive.intents import decide, find_name, latin

    names = ["Spotlight", "Telegram", "Safari", "Notes"]
    assert latin("Открой телеграм") == "Otkroy telegram"
    assert find_name("Открой телеграм и", names) == "Telegram"
    assert find_name("открой спотлайт", names) == "Spotlight"
    assert find_name("so I was telling my friend", names) is None
    open_app = {"open Spotlight search": 0.70, "open an app": 0.86, "open a new browser tab": 0.70,
                "talking to people, not a command": 0.72, "scroll the page": 0.6}
    assert decide(open_app, "Telegram", "Finder").args == {"app": "Telegram"}
    assert decide(open_app, None, "Finder") is None  # no name: the planner decides
    chat = {**open_app, "talking to people, not a command": 0.90}
    assert decide(chat, "Telegram", "Finder") is None  # talk about Telegram is not a request
    spotlight = {"open Spotlight search": 0.97, "open an app": 0.77, "talking to people, not a command": 0.5}
    assert decide(spotlight, None, "Finder").kind == "spotlight"
    tab = {"open a new browser tab": 0.90, "open an app": 0.78, "talking to people, not a command": 0.5}
    assert decide(tab, None, "Safari").args == {"keys": ["cmd", "t"]}
    assert decide(tab, None, "TextEdit") is None  # a new tab only in a browser


async def test_an_instant_step_runs_once_and_the_plan_does_not_repeat_it():
    from opendive.plan import parse_item

    agent, desktop, planner, events, _ = make(
        [['{"title":"Notes"}', '{"do":"open_app","app":"Notes"}', '{"do":"type","text":"milk"}', '{"done":"ok"}']])

    class FakeInstant:
        async def step(self, text, front):
            return parse_item({"do": "open_app", "app": "Notes"})

    agent.instant = FakeInstant()
    await agent.speculate("open notes")
    await asyncio.sleep(0.05)
    await agent.speculate("open notes and write")
    await asyncio.sleep(0.05)
    assert [w for _, w in desktop.log].count("open Notes") == 1  # once per utterance
    await agent.submit("open notes and write milk", "voice")
    await agent.running
    assert [w for _, w in desktop.log].count("open Notes") == 1  # the plan's own open_app was skipped


def test_the_first_name_said_is_the_target():
    from opendive.intents import find_name

    names = ["Spotlight", "Calculator", "Telegram"]
    assert find_name("Открой спотлайт и напиши калькулятор", names) == "Spotlight"
    assert find_name("open Telegram and search for the calculator", names) == "Telegram"


def test_instant_is_a_setting_off_by_default(tmp_path):
    from opendive import brains
    from opendive.config import Settings

    assert Settings().instant is False
    class NoKeys:
        def get(self, name):
            return None

        def set(self, name, value):
            pass

        def delete(self, name):
            pass

    store = brains.Store(tmp_path / "brains.json", NoKeys())
    brains.remember_settings(store, instant=True)
    assert brains.apply(Settings(), store).instant is True
    assert brains.describe(Settings(instant=True), store)["instant"] is True


async def test_a_speech_time_plan_without_a_title_still_starts_its_first_step():
    agent, desktop, *_ = make([['{"do":"key","keys":["cmd","t"]}', '{"check":"the request is not finished"}']])
    await agent.speculate("open a new tab and")
    await asyncio.sleep(0.2)
    assert [what for _, what in desktop.log] == ["key cmd+t"]  # the first line is the first step: it runs at once


async def test_commands_said_in_a_row_run_at_a_pause():
    agent, desktop, planner, events, _ = make([[
        '{"do":"open_app","app":"Safari"}', '{"do":"key","keys":["cmd","t"]}',
        '{"do":"type","text":"weather","enter":true}',  # finished: the plan went on to the next command
        '{"do":"open_app","app":"Blender"}',
        '{"do":"type","text":"cube","follows":"and type","enter":true}',  # still being said: no Enter yet
        '{"check":"the request is not finished"}']])
    await agent.speculate("open Safari, a new tab, search weather, then open Blender and type cube", pause=True)
    for _ in range(200):
        if len(desktop.log) >= 6:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)
    log = [what for _, what in desktop.log]
    assert log[:4] == ["open Safari", "key cmd+t", "type weather", "key enter"]  # Enter: that command is finished
    assert log[4:] == ["open Blender", "type cube"]  # the last command: its words, no Enter
    labels = [label for _, label in agent.voice_done]
    assert len(labels) == 5 and "Blender" in labels[3]


async def test_the_next_plan_is_told_what_was_done_while_the_user_spoke():
    agent, desktop, planner, events, _ = make([
        ['{"do":"spotlight","query":"telegram","follows":"type","enter":false}', '{"check":"not finished"}'],
        ['{"do":"spotlight","query":"video","enter":false}', '{"check":"not finished"}'],
    ])
    desktop.spotlight = lambda query, enter=True, chunk=20, wait=3.0, already_open=False: desktop._record(
        f"spotlight {query}")
    await agent.speculate("open spotlight and type telegram")
    await asyncio.sleep(0.2)
    agent.spec_started_at = agent.pacer.planned_at = 0
    await agent.speculate("open spotlight and type telegram, no, not telegram, find a video")
    await asyncio.sleep(0.3)
    told = planner.seen_turns[-1][-1].text
    assert "already did" in told and "telegram" in told.lower()  # the correction is planned from what is on screen
    assert [what for _, what in desktop.log][-1] == "spotlight video"


async def test_a_step_that_needs_a_yes_waits_for_the_final_words():
    agent, desktop, *_ = make([['{"do":"open_app","app":"Notes"}', '{"do":"key","keys":["cmd","backspace"]}',
                                '{"do":"open_app","app":"Blender"}', '{"check":"the request is not finished"}']])
    await agent.speculate("open notes, delete the line, then open blender")
    await asyncio.sleep(0.2)
    assert [what for _, what in desktop.log] == ["open Notes"]  # a delete never runs while the user talks


def test_live_words_stop_where_the_recognizer_ends_a_phrase():
    from opendive.agent import _after_anchor

    assert _after_anchor("введи туда Telegram, найди мне файл", "введи туда") == "Telegram"
    assert _after_anchor("go to wikipedia.org and", "go to") == "wikipedia.org and"  # a dot inside a word stays


def test_live_words_start_only_where_the_anchor_sits_right_before_the_text():
    from opendive.agent import _anchor_fits
    from opendive.plan import Action

    def step(query, follows):
        return Action("spotlight", {"query": query, "follows": follows, "enter": False})

    assert not _anchor_fits("open Safari, a new tab, then open Spotlight and type", step("", "and type"))  # wait
    assert _anchor_fits("open Spotlight and type Telegram, then", step("Telegram", "type"))
    assert not _anchor_fits("open a new tab, then open", step("", "then"))  # "open" would go into the field
    assert not _anchor_fits("open Spotlight and type", step("", "open Spotlight and"))


async def test_a_second_plan_starts_on_newer_words_while_the_first_is_still_written():
    agent, desktop, planner, events, _ = make([
        ['{"do":"open_app","app":"Safari"}', '{"do":"key","keys":["cmd","t"]}', '{"check":"not finished"}'],
        ['{"do":"open_app","app":"Safari"}', '{"do":"key","keys":["cmd","t"]}', '{"do":"open_app","app":"Blender"}',
         '{"check":"not finished"}'],
    ])
    planner.delay_s = 0.15
    await agent.speculate("open safari, a new tab")
    await asyncio.sleep(0.35)
    agent.spec_started_at = agent.pacer.planned_at = 0
    await agent.speculate("open safari, a new tab, then open blender")
    await asyncio.sleep(0.05)
    assert planner.calls == 2  # not waiting for the first plan to end
    for _ in range(200):
        if "open Blender" in [what for _, what in desktop.log]:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.2)
    assert [what for _, what in desktop.log] == ["open Safari", "key cmd+t", "open Blender"]  # each step once


async def test_closing_a_tab_or_quitting_waits_for_the_final_words():
    agent, desktop, *_ = make([['{"do":"key","keys":["cmd","w"]}', '{"do":"open_app","app":"Notes"}',
                                '{"check":"the request is not finished"}']])
    await agent.speculate("close the, then open notes")
    await asyncio.sleep(0.2)
    assert [what for _, what in desktop.log] == []  # "close the…" may end in "tab" or "app": no ⌘W while talking


async def test_an_edit_is_planned_against_the_text_seen_when_the_user_began():
    agent, desktop, planner, events, _ = make([
        ['{"do":"spotlight","query":"Telegram","enter":false}', '{"check":"the request is not finished"}'],
        ['{"do":"spotlight","query":"Telegram","enter":false}', '{"check":"the request is not finished"}'],
    ])
    field = {"text": "Telegarm"}
    desktop.keyboard_focus = lambda: {"app": "Spotlight", "role": "textfield", "text": field["text"]}
    desktop.spotlight = lambda query, enter=True, chunk=20, wait=3.0, already_open=False: field.update(text=query)
    await agent.speculate("swap r and a at the end")
    await asyncio.sleep(0.2)
    agent.spec_started_at = agent.pacer.planned_at = 0
    await agent.speculate("swap r and a at the end of it")
    await asyncio.sleep(0.2)
    told = planner.seen_turns[-1][-1].text
    assert 'When the user began this request: Keyboard focus: Spotlight - textfield, its text: "Telegarm"' in told


async def test_spotlight_left_open_by_the_last_request_is_typed_into_not_toggled():
    from opendive.plan import Action

    agent, desktop, *_ = make([])
    calls = []
    desktop.spotlight = lambda query, enter=True, chunk=20, wait=3.0, already_open=False: calls.append(
        (query, already_open))
    desktop.keyboard_focus = lambda: {"app": "Spotlight", "role": "textfield", "text": "telgram"}
    agent.executor.spotlight_live = False  # the last request ended; Spotlight is still on screen
    await agent.executor.run(Action("spotlight", {"query": "telegram", "enter": False}), "Finder")
    assert calls == [("telegram", True)]  # into the open panel: its shortcut would close it
    desktop.keyboard_focus = lambda: {"app": "Finder", "role": "outline", "text": None}
    agent.executor.spotlight_live = True  # the user closed it themselves
    await agent.executor.run(Action("spotlight", {"query": "notes", "enter": False}), "Finder")
    assert calls[-1] == ("notes", False)


async def test_open_app_words_open_it_while_the_user_goes_on_without_a_model():
    agent, desktop, planner, events, _ = make([
        ['{"do":"open_app","app":"Notes"}', '{"check":"the request is not finished"}'],
        ['{"do":"open_app","app":"Notes"}', '{"do":"type","text":"milk"}', '{"done":"ok"}'],
    ])
    planner.delay_s = 0.3  # a slow model: the words alone already open Notes
    await agent.speculate("open notes")
    await asyncio.sleep(0.05)
    assert [w for _, w in desktop.log] == ["open Notes"]
    await asyncio.sleep(0.7)
    await agent.submit("open notes and write milk", "voice")
    await agent.running
    assert [w for _, w in desktop.log].count("open Notes") == 1


async def test_every_way_of_opening_spotlight_is_one_step():
    agent, desktop, planner, events, _ = make([
        ['{"do":"key","keys":["cmd","space"]}', '{"check":"the request is not finished"}'],
    ])
    calls = []
    desktop.spotlight = lambda query, enter=True, chunk=20, wait=3.0, already_open=False: calls.append(query)
    await agent.speculate("open spotlight")  # the words open it at once; the plan's shortcut must not close it
    await asyncio.sleep(0.3)
    assert calls == [""] and not any(w == "key cmd+space" for _, w in desktop.log)


async def test_a_press_that_changes_nothing_on_screen_is_reported_not_clicked_again():
    from opendive.plan import Action

    agent, desktop, *_ = make([])

    class StillScreen(ScreenHand):  # new frames keep coming, and they all look the same
        def frame_pixels(self):
            from opendive.reflex import Frame

            self.shown = getattr(self, "shown", 0) + 1
            return Frame(self.np.full((80, 120, 4), 40, self.np.uint8), time.monotonic(), self.shown,
                         (0.0, 0.0, 120.0, 80.0))  # fmt: skip

    agent.executor.hand = StillScreen(desktop, changes=lambda n: False)
    agent.executor.reset([desktop.send])
    result = await agent.executor.run(Action("press", {"target": "Send", "count": 1}), "Finder")
    assert result.ok and "nothing visible changed" in result.detail, result.detail  # the next look decides
    assert [what for _, what in desktop.log] == ["press Send"]  # one step, one physical action


async def test_an_ignore_written_while_the_user_talked_is_not_the_answer_to_the_final_words():
    agent, desktop, planner, events, _ = make([
        ['{"ignore":"the request is cut off mid-sentence"}'],
        ['{"do":"open_app","app":"Notes"}', '{"done":"opened"}'],
    ])
    await agent.speculate("open notes please")
    await asyncio.sleep(0.2)
    await agent.submit("open notes please", "voice")
    await agent.running
    assert [w for _, w in desktop.log] == ["open Notes"]  # not "Not for me?" after the user said it plainly
    assert "stopped talking" in planner.seen_turns[-1][-1].text


async def test_an_answer_in_prose_is_asked_for_again_not_ended_as_unusable():
    agent, desktop, planner, events, _ = make([
        ["Safari is in front with its Google tab, so the tab to the left is the previous one."],
        ['{"do":"key","keys":["ctrl","shift","tab"]}', '{"done":"switched"}'],
    ])
    summary = await agent.run("switch to the tab on the left")
    assert summary == "switched" and [w for _, w in desktop.log] == ["key ctrl+shift+tab"]


async def test_after_a_429_speech_time_plans_go_one_at_a_time():
    from opendive import planner as planner_module

    agent, desktop, planner, events, _ = make([
        ['{"do":"open_app","app":"Safari"}', '{"check":"not finished"}'],
        ['{"do":"open_app","app":"Safari"}', '{"check":"not finished"}'],
    ])
    planner.delay_s = 0.4  # the first plan is still being written when the next words come
    old, planner_module.LAST_RATE_LIMIT = planner_module.LAST_RATE_LIMIT, time.monotonic()
    try:
        await agent.speculate("go to safari and")
        await asyncio.sleep(0.65)
        agent.spec_started_at = agent.pacer.planned_at = 0
        await agent.speculate("go to safari and then")
        await asyncio.sleep(0.05)
        assert planner.calls == 1  # no second plan alongside the first while the API is turning requests away
    finally:
        planner_module.LAST_RATE_LIMIT = old
        if agent.speculation is not None:
            agent.speculation.cancel()



def test_the_browser_word_alone_does_not_open_a_browser_before_the_name_comes():
    from opendive import reflexes

    assert reflexes.match("open the browser", partial=True) is None  # "…Safari" may follow



async def test_a_press_is_trusted_when_no_new_frame_came_to_judge_it():
    from opendive.plan import Action

    agent, desktop, *_ = make([])
    agent.executor.hand = ScreenHand(desktop, changes=lambda n: False)  # the capture sends no new frame
    agent.executor.reset([desktop.send])
    result = await agent.executor.run(Action("press", {"target": "Send", "count": 1}), "Finder")
    assert result.ok and [what for _, what in desktop.log] == ["press Send"]


async def test_a_failed_step_while_the_user_talks_is_not_tried_again_by_the_next_plan():
    agent, desktop, planner, events, _ = make([
        ['{"do":"press","target":"Nope"}', '{"do":"open_app","app":"Notes"}', '{"check":"not finished"}'],
        ['{"do":"press","target":"Nope"}', '{"do":"open_app","app":"Notes"}', '{"check":"not finished"}'],
    ])
    await agent.speculate("press nope, then open notes", pause=True)
    for _ in range(300):  # the element is looked for a while before the step fails
        if agent.voice_halted:
            break
        await asyncio.sleep(0.01)
    assert agent.voice_halted
    agent.spec_started_at = agent.pacer.planned_at = 0
    await agent.speculate("press nope, then open notes, then", pause=True)
    await asyncio.sleep(0.3)
    assert planner.calls == 2 and not any(w == "open Notes" for _, w in desktop.log)  # nothing more until the end


def test_history_keeps_requests_plans_and_results_not_old_screens():
    from opendive.memory import SessionMemory, TaskRecord
    from opendive.planner import Turn

    screen = "## Screen\nFrontmost app: Calendar\n## Elements of the focused window (300 shown)\n" + "x" * 6000
    record = TaskRecord(request="delete the meeting", turns=[], outcome="deleted")
    record.turns = [
        Turn("user", screen + "\n\n## User request\nVoice: delete the meeting"),
        Turn("assistant", '{"do":"key","keys":["delete"]}\n{"check":"see it is gone"}'),
        Turn("user", "## Results so far\n- Press delete: ok - pressed\n\n" + screen + "\n\nThe screenshot shows…"),
        Turn("assistant", '{"done":"deleted"}'),
    ]
    memory = SessionMemory()
    memory.add(record)
    kept = "\n".join(t.text for t in memory.history())
    assert "delete the meeting" in kept and "Press delete: ok" in kept and '{"done":"deleted"}' in kept
    assert "Elements of the focused window" not in kept and len(kept) < 600


def test_app_memory_keeps_how_a_task_went_not_what_the_user_asked_for(tmp_path):
    from opendive.memory import AppMemory, TaskRecord
    from opendive.planner import Turn

    memory = AppMemory(tmp_path / "apps.json")
    record = TaskRecord(request="create a reminder to record the video of how it works", turns=[
        Turn("user", "## User request\nVoice: create a reminder to record the video of how it works"),
        Turn("assistant", '{"title":"Create reminder"}\n{"do":"spotlight","query":"record video","enter":false}\n'
                          '{"do":"open_url","url":"https://www.google.com/search?q=video+tips"}\n'
                          '{"do":"type","text":"record the video of how it works","enter":true}\n{"done":"ok"}'),
    ], outcome="ok")
    record.apps, record.succeeded = ["Reminders"], True
    assert memory.learn(record)
    shown = memory.block(["Reminders"], "")
    assert "worked before:" in shown and "Create reminder" not in shown  # no title: it is often the content
    assert "record the video" not in shown and "video tips" not in shown and "record video" not in shown
    assert "https://www.google.com/search?…" in shown


async def test_a_ticked_box_is_never_clicked_again_to_check_it_took():
    from opendive.plan import Action

    agent, desktop, *_ = make([])
    box = FakeElement(object(), "AXCheckBox", "Mark as Completed", "0", (10, 150, 24, 24))
    values = {"now": "0"}

    def press(element):
        desktop._record(f"press {element.label}")
        values["now"] = "1"
        return True

    desktop.press = press
    desktop.current_value = lambda element: values["now"]
    desktop.find = lambda target, role=None, elements=None: box

    class StillScreen(ScreenHand):  # frames keep coming and look the same: the tick is too small to see
        def frame_pixels(self):
            from opendive.reflex import Frame

            self.shown = getattr(self, "shown", 0) + 1
            return Frame(self.np.full((80, 120, 4), 40, self.np.uint8), time.monotonic(), self.shown,
                         (0.0, 0.0, 120.0, 80.0))  # fmt: skip

    agent.executor.hand = StillScreen(desktop, changes=lambda n: False)
    agent.executor.reset([box])
    result = await agent.executor.run(Action("press", {"target": "Mark as Completed", "count": 1}), "Finder")
    assert result.ok and "(now 1)" in result.detail, result.detail
    assert [what for _, what in desktop.log] == ["press Mark as Completed"]  # a second click would untick it


def test_history_keeps_which_app_each_past_round_was_in():
    from opendive.memory import SessionMemory, TaskRecord
    from opendive.planner import Turn

    screen = '## Screen\nFrontmost app: Safari - window "Excalidraw"\n## Elements of the focused window (300 shown)\n' + "x" * 3000
    record = TaskRecord(request="open a new tab", turns=[
        Turn("user", screen + "\n\n## User request\nVoice: open a new tab"),
        Turn("assistant", '{"do":"key","keys":["cmd","t"]}\n{"done":"opened"}'),
    ], outcome="opened")
    memory = SessionMemory()
    memory.add(record)
    kept = "\n".join(t.text for t in memory.history())
    assert 'Frontmost app: Safari - window "Excalidraw"' in kept and "Elements of the focused window" not in kept


async def test_a_page_opens_in_the_browser_the_user_works_in_not_the_default_one():
    from opendive.plan import Action

    agent, desktop, *_ = make([])
    opened = []
    desktop.web_browsers = lambda: {"safari", "dia"}
    desktop.open_url = lambda url, timeout_s=4.0, browser=None: opened.append(browser) or "opened"
    desktop.front = FakeApp("Safari")
    await agent.executor.run(Action("open_url", {"url": "https://example.com"}), "Safari")
    desktop.front = FakeApp("Notes")
    agent.executor.work_app = "Safari"
    await agent.executor.run(Action("open_url", {"url": "https://example.com"}), "Notes")
    assert opened == ["Safari", "Safari"]


async def test_a_pause_plans_the_same_words_again_and_its_whole_command_runs():
    agent, desktop, planner, events, _ = make([
        ['{"do":"open_app","app":"Reminders"}', '{"do":"type","text":"milk","enter":true}',
         '{"check":"the request is not finished"}'],
        ['{"do":"open_app","app":"Reminders"}', '{"do":"type","text":"milk","enter":true}', '{"done":"created"}'],
    ])
    await agent.speculate("create the reminder milk")
    await asyncio.sleep(0.3)
    assert [w for _, w in desktop.log] == ["open Reminders", "type milk"]  # still talking: no Enter yet
    await agent.speculate("create the reminder milk", pause=True)
    await asyncio.sleep(0.3)
    assert planner.calls == 2 and "The user paused here" in planner.seen_turns[-1][-1].text
    # the whole command during the pause: Enter now, and the words are not typed a second time
    assert [w for _, w in desktop.log] == ["open Reminders", "type milk", "key enter"]


async def test_a_plan_ending_not_finished_is_not_replayed_for_the_final_words():
    agent, desktop, planner, events, _ = make([
        ['{"do":"open_app","app":"Calendar"}', '{"check":"the request is not finished"}'],
        ['{"do":"press","target":"Send"}', '{"done":"added on Friday"}'],
    ])
    await agent.speculate("put it on friday")
    await asyncio.sleep(0.3)
    await agent.submit("put it on friday", "voice")
    await agent.running
    assert planner.calls == 2 and "stopped talking" in planner.seen_turns[-1][-1].text  # planned afresh, one round


def test_text_typed_in_earlier_tasks_is_not_in_history_but_the_newest_task_is():
    from opendive.memory import SessionMemory, TaskRecord
    from opendive.planner import Turn

    memory = SessionMemory()
    for index, words in enumerate(["a picture of a red fox", "buy milk tomorrow", "call Anna at five"]):
        memory.add(TaskRecord(request=f"request {index}", turns=[
            Turn("user", f'## Screen\nFrontmost app: Notes - window "Notes"\n\n## User request\nVoice: request {index}'),
            Turn("assistant", f'{{"do":"type","text":"{words}","enter":true}}\n{{"done":"ok"}}'),
        ], outcome="ok"))
    kept = "\n".join(t.text for t in memory.history())
    assert "red fox" not in kept and "buy milk" not in kept  # earlier content stays with its request
    assert "call Anna at five" in kept  # the newest task as it went: "remove the last word" still works
    assert "steps: type" in kept and 'Frontmost app: Notes - window "Notes"' in kept


async def test_live_text_continued_with_only_its_rest_is_not_wiped():
    from opendive.plan import Action

    agent, desktop, *_ = make([])
    agent.executor.live_typed = "buy"
    await agent.executor.run(Action("type", {"text": " milk", "enter": False, "replace": True}), "Finder")
    assert [w for _, w in desktop.log] == ["type  milk"] and agent.executor.live_typed == "buy milk"
    await agent.executor.run(Action("type", {"text": "eggs", "enter": False, "replace": True}), "Finder")
    assert agent.executor.live_typed == "eggs"  # a real correction still replaces



async def test_while_talking_a_press_waits_even_when_more_steps_follow_it():
    agent, desktop, planner, events, _ = make([
        ['{"do":"press","target":"Send"}', '{"do":"wait_for","title":"Images","timeout_s":2}',
         '{"check":"the request is not finished"}'],
    ])
    await agent.speculate("generate an image of a sunny piazza")
    await asyncio.sleep(0.3)
    assert desktop.log == []  # "press, then wait" is one command: nothing pressed until a pause or the end


async def test_a_toggle_that_is_already_on_is_not_pressed_to_use_it():
    from opendive.plan import Action

    agent, desktop, *_ = make([])
    chip = FakeElement(object(), "AXCheckBox", "Create images", "1", (300, 600, 90, 30))
    desktop.find = lambda target, role=None, elements=None: chip
    desktop.current_value = lambda element: "1"
    agent.executor.reset([chip])
    first = await agent.executor.run(Action("press", {"target": "Create images", "count": 1}), "Finder")
    assert not first.ok and "already on" in first.detail and desktop.log == []
    second = await agent.executor.run(Action("press", {"target": "Create images", "count": 1}), "Finder")
    assert [w for _, w in desktop.log] == ["press Create images"]  # asked again after looking: it is meant


async def test_while_talking_only_heard_words_are_typed_not_an_earlier_request():
    from opendive.memory import TaskRecord
    from opendive.planner import Turn

    agent, desktop, planner, events, _ = make([
        ['{"do":"open_app","app":"Reminders"}', '{"do":"type","text":"Record the video of how it works"}',
         '{"done":"created"}'],
    ])
    agent.memory.add(TaskRecord("create a reminder record the video of how it works",
                                [Turn("user", "## User request\nVoice: create a reminder")], "ok"))
    await agent.speculate("create a new reminder", pause=True)
    await asyncio.sleep(0.4)
    assert [w for _, w in desktop.log] == ["open Reminders"]  # the earlier reminder's text is not typed again


async def test_a_final_plan_that_types_an_earlier_requests_text_is_refused():
    from opendive.memory import TaskRecord
    from opendive.planner import Turn

    agent, desktop, planner, events, _ = make([
        ['{"do":"type","text":"Record the video of how it works"}', '{"done":"created"}'],
        ['{"say":"What should the reminder say?"}', '{"done":"asked"}'],
    ])
    agent.memory.add(TaskRecord("create a reminder record the video of how it works",
                                [Turn("user", "## User request\nVoice: create a reminder")], "ok"))
    await agent.run("create a new reminder")
    assert not any(w.startswith("type") for _, w in desktop.log)
    assert "belongs to an earlier request" in planner.seen_turns[-1][-1].text


async def test_a_request_that_hangs_before_its_first_word_is_asked_again(monkeypatch):
    from opendive import planner as planner_module
    from opendive.config import Settings
    from opendive.planner import AnthropicPlanner, StreamResult, Turn

    monkeypatch.setattr(planner_module, "FIRST_TEXT_S", 0.1)
    calls = []

    class Final:
        content, stop_reason, usage = [], "end_turn", None

    class Stream:
        def __init__(self, hang):
            self.hang = hang

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        @property
        def text_stream(self):
            async def gen():
                if self.hang:
                    await asyncio.sleep(5)
                yield '{"done":"ok"}\\n'
            return gen()

        async def get_final_message(self):
            return Final()

    planner = AnthropicPlanner(replace(Settings(), api_key="test"))

    def stream(**params):
        calls.append(1)
        return Stream(hang=len(calls) == 1)

    planner.client.beta.messages.stream = stream
    planner.params = lambda *a, **k: {}
    started = time.monotonic()
    chunks = [c async for c in planner.stream([Turn("user", "hi")], Settings().model_speed, StreamResult())]
    assert chunks == ['{"done":"ok"}\\n'] and len(calls) == 2 and time.monotonic() - started < 1.0


def test_a_drag_meant_to_be_straight_is_made_exactly_straight():
    from opendive.executor import _straighten

    assert _straighten([(330, 190), (455, 184)]) == ([(330, 190), (455, 190)], True)  # 2.7 degrees off: level
    assert _straighten([(400, 100), (404, 300)]) == ([(400, 100), (400, 300)], True)  # nearly vertical
    assert _straighten([(100, 100), (200, 140)])[1] is False  # a real slant stays
    assert _straighten([(100, 100), (103, 102)])[1] is False  # a nudge stays
    assert _straighten([(0, 0), (10, 1), (20, 0)])[1] is False  # a path is drawn as given


async def test_a_request_repeated_while_pip_works_runs_once():
    agent, desktop, planner, events, _ = make([
        ['{"do":"open_app","app":"Reminders"}', '{"do":"type","text":"Test reminder","enter":true}', '{"done":"ok"}'],
        ['{"do":"type","text":"buy milk","enter":true}', '{"done":"ok"}'],
    ])
    planner.delay_s = 0.15
    await agent.submit("create a test reminder", "voice")
    await asyncio.sleep(0.05)
    await agent.submit("create a test reminder", "voice")  # said again: Pip seemed slow
    await agent.submit("create a reminder buy milk", "voice")  # new words: a request of its own
    await agent.running
    assert planner.calls == 2
    assert [w for _, w in desktop.log].count("type Test reminder") == 1


async def test_a_step_two_plans_in_a_row_chose_runs_while_the_user_talks():
    plan = ['{"do":"press","target":"Add Reminder"}', '{"do":"type","text":"buy milk","follows":"reminder"}',
            '{"check":"the request is not finished"}']
    agent, desktop, planner, events, _ = make([plan, plan])
    add = FakeElement(object(), "AXButton", "Add Reminder", None, (500, 40, 30, 30))
    desktop.find = lambda target, role=None, elements=None: add if "reminder" in target.lower() else None
    await agent.speculate("create a reminder buy")
    await asyncio.sleep(0.3)
    assert desktop.log == []  # one plan's reading: the press waits
    agent.spec_started_at = agent.pacer.planned_at = 0
    await agent.speculate("create a reminder buy milk and")
    await asyncio.sleep(0.4)
    log = [w for _, w in desktop.log]
    assert log[0] == "press Add Reminder"  # chosen twice: the reading settled, it runs before the user stops


async def test_after_select_all_the_whole_text_is_typed_not_the_difference():
    from opendive.plan import Action

    agent, desktop, *_ = make([])
    agent.executor.live_typed = "Record the video"
    await agent.executor.run(Action("key", {"keys": ["cmd", "a"]}), "Finder")
    await agent.executor.run(Action("type", {"text": "Record the video of how it works", "enter": False,
                                             "replace": True}), "Finder")  # fmt: skip
    assert [w for _, w in desktop.log][-1] == "type Record the video of how it works"


async def test_a_continuation_that_repeats_the_end_of_the_field_is_not_typed_twice():
    from opendive.plan import Action

    agent, desktop, *_ = make([])
    agent.executor.live_typed = "Record the video"
    await agent.executor.run(Action("type", {"text": " the video of how it", "enter": False, "replace": True}),
                             "Finder")  # fmt: skip
    assert agent.executor.live_typed == "Record the video of how it"
    assert [w for _, w in desktop.log] == ["type  of how it"]


def test_live_text_and_a_plans_text_merge_into_the_whole_text():
    from opendive.executor import merge_live

    assert merge_live("record the video", " of how it works") == "record the video of how it works"
    assert merge_live("Record the video of how it", "it works.") == "Record the video of how it works."
    assert merge_live("record the video of how it", "s how it works") == "record the video of how it works"
    assert merge_live("Record the video", " the video of how it") == "Record the video of how it"
    assert merge_live("buy", " milk") == "buy milk"
    assert merge_live("buy milk", "buy milk and eggs") == "buy milk and eggs"  # the whole text again
    assert merge_live("buy milk", "call mom") == "call mom"  # a different text replaces it
    assert merge_live("buy it", "get it done") == "get it done"  # one shared word after a stray word is no joint
    assert merge_live("", "anything") == "anything"


async def test_a_refused_click_says_how_to_click_there_anyway():
    from opendive.plan import Action

    agent, desktop, *_ = make([])
    executor = agent.executor
    executor.reset([])
    desktop.label_at = lambda x, y: "16/12/2026"  # a date field shows the date it holds, not its name
    click = Action("click", {"x": 600, "y": 500, "button": "left", "count": 1, "target": "Start date field"})
    first = await executor.run(click, "Finder")
    assert not first.ok and "send the same click with the same target again" in first.detail
    assert (await executor.run(click, "Finder")).ok  # sent again: it goes through


async def test_the_words_after_pips_question_are_its_answer():
    agent, desktop, planner, events, _ = make([
        ['{"say":"What should the text say?"}', '{"done":"Waiting for the text"}'],
        ['{"do":"type","text":"Hello world"}', '{"done":"Added the text"}'],
    ])
    await agent.submit("add a text", "voice")
    await agent.running
    assert agent._open_question() is not None
    await agent.submit("yes", "voice")  # a filler on its own would be dropped as chatter; here it is an answer
    await agent.running
    assert planner.calls == 2
    last = planner.seen_turns[-1][-1].text
    assert "You asked the user" in last and "add a text" in last
    assert agent._open_question() is None  # answered: the next words are a request of their own again


def test_remembered_steps_keep_no_screen_positions():
    from opendive.memory import _hint, _sure_failure

    assert _hint('{"do":"click","sx":1232,"sy":50,"target":"Add Reminder"}') == '{"do": "press", "target": "Add Reminder"}'
    assert _hint('{"do":"click","x":400,"y":300}') is None  # a position alone says nothing about the app
    assert _hint('{"do":"drag","spath":[[1,2],[3,4]]}') is None
    assert _hint('{"do":"press","target":"Add Reminder"}') == '{"do":"press","target":"Add Reminder"}'
    assert not _sure_failure('Click “Add Reminder”: FAILED - pressed it, but nothing on screen changed')
    assert _sure_failure("Wait for “Friday”: FAILED - still not there after 2 s")


async def test_the_command_itself_is_never_typed_while_the_user_talks():
    agent, desktop, planner, events, _ = make([
        ['{"do":"key","keys":["cmd","n"]}', '{"do":"type","text":"Create a reminder record","follows":"reminder"}',
         '{"check":"the request is not finished"}']])
    await agent.speculate("Create a reminder record", pause=True)
    await asyncio.sleep(0.4)
    assert not any(what.startswith("type") for _, what in desktop.log)  # its own words are the command, not content


async def test_a_placeholder_is_not_typed_until_a_second_plan_starts_the_text_the_same_way():
    agent, desktop, planner, events, _ = make([
        ['{"do":"key","keys":["cmd","n"]}', '{"do":"type","text":"Reminder","follows":"reminder"}',
         '{"check":"the request is not finished"}'],
        ['{"do":"key","keys":["cmd","n"]}', '{"do":"type","text":"record the video","follows":"reminder"}',
         '{"check":"the request is not finished"}']])
    await agent.speculate("Create a reminder")
    await asyncio.sleep(0.3)
    agent.spec_started_at = agent.pacer.planned_at = 0
    await agent.speculate("Create a reminder record the video")
    await asyncio.sleep(0.3)
    typed = [what for _, what in desktop.log if what.startswith("type")]
    assert typed == ["type record the video"]  # never the placeholder "Reminder"; the words said after it at once


async def test_words_instead_of_steps_twice_are_shown_as_the_answer():
    agent, desktop, planner, events, _ = make([
        ['{"do":"key","keys":["return"]}', '{"check":"see whether the event was made"}'],
        ["The quick event field closed without making the event."],
        ["The event was not created; the field closes when I press Return."],
    ])
    result = await agent.run("add a team call on friday at 4pm", "typed")
    assert "field closes" in result and "usable plan" not in result


async def test_typing_with_nothing_in_focus_goes_into_the_one_field_that_just_opened():
    from opendive.plan import parse_item

    agent, desktop, *_ = make([])
    quick = FakeElement(object(), "AXTextField", "Create Quick Event", None, (300, 140, 160, 20))
    focus = {"on": False}
    desktop.focused_takes_text = lambda: focus["on"]
    desktop.lone_text_field = lambda: quick
    pressed = []

    def press(element):
        pressed.append(element.label)
        focus["on"] = True
        return True

    desktop.press = press
    desktop.paste_text = lambda text: pressed.append("PASTE")
    result = await agent.executor.run(parse_item({"do": "type", "text": "Team meeting Friday at 4pm"}), "Finder")
    assert result.ok and pressed == ["Create Quick Event"] and result.detail.startswith("typed")


async def test_after_setup_or_the_shortcut_the_next_words_are_for_pip():
    agent, desktop, planner, events, _ = make([['{"ignore":"chat"}'], ['{"ignore":"chat"}'],
                                                ['{"title":"Hi"}', '{"say":"Yes, I hear you"}', '{"done":"ok"}'],
                                                ['{"ignore":"chat"}']])
    for phrase in ["we played that game all night", "and then the boss came back"]:
        await agent.submit(phrase, "voice")
        await agent.running
    assert agent.chatting()
    agent.attend("finished setting up Pip", 120)
    assert not agent.chatting()  # the room-talk mode ends: Pip listens for real again
    await agent.submit("hi, can you hear us?", "voice")
    await agent.running
    told = planner.seen_turns[2][-1].text
    assert "never ignore them" in told and "finished setting up Pip" in told
    assert agent.attention is None  # used up by the request that went through
    await agent.submit("and then we went home", "voice")
    await agent.running
    told = planner.seen_turns[3][-1].text
    assert "never ignore them" not in told  # later words are judged as usual


def test_long_session_keeps_aligned_log_and_releases_old_plans():
    from opendive.memory import SessionMemory, TaskRecord
    from opendive.planner import Turn

    memory = SessionMemory()
    for i in range(1, 1501):
        memory.add(TaskRecord(f"task-{i:04d}", [Turn("user", f"## User request\ntask-{i:04d}", b"jpeg"),
                                               Turn("assistant", '{"done":"ok"}')], "ok"))
        history = memory.history()
        text = "\n".join(t.text for t in history)
        start = max(0, (i - 31 + 9) // 10 * 10)
        assert f"task-{start+1:04d}" in text and f"task-{start:04d}" not in text
        assert text.count("task-") == i - start
        assert len(memory.tasks) <= 31 and not any(task.turns for task in memory.tasks[:-1])
        assert all(t.image is None for t in history)
    assert memory.tasks[-30].request == "task-1471"
    memory.clear()
    assert memory.history() == []


async def test_long_task_retains_original_request_corrections_and_current_checklist():
    from opendive.context import ScreenContext
    from opendive.executor import StepResult

    rounds = [[f'{{"progress":"[ ] batch-{i}"}}', '{"do":"key","keys":["cmd","n"]}', '{"check":"continue"}']
              for i in range(79)]
    rounds.append(['{"progress":"[x] finished"}', '{"done":"done"}'])
    agent, _, planner, events, _ = make(rounds)
    agent.settings = replace(agent.settings, max_rounds=80)
    planner.delay_s = 0

    async def screen(*args, **kwargs):
        return ScreenContext(f"Frontmost app: Finder\nstale-screen-{planner.calls:03d}", b"picture", app_name="Finder")

    async def step(*args):
        if planner.calls in (2, 6, 70):
            agent.steer(f"correction-{planner.calls:03d}")
        return StepResult(True, "ok")

    agent._context, agent.executor.run = screen, step
    assert await agent.run("build project Zeta") == "done"
    for n, turns in enumerate(planner.seen_turns):
        assert sum(t.image is not None for t in turns) <= 3
        assert all(t.role == ("assistant" if k % 2 else "user") for k, t in enumerate(turns))
        text = "\n".join(t.text for t in turns)
        assert "build project Zeta" in text
        if n:
            assert f"batch-{n-1}" in turns[-1].text
        if n >= 3:
            assert "stale-screen-000" not in text
        for at in (2, 6, 70):
            assert text.count(f"correction-{at:03d}") == int(n >= at)
    history = "\n".join(t.text for t in agent.memory.history())
    assert "build project Zeta" in history and "correction-002" in history and "stale-screen" not in history


def test_only_explicit_same_app_continuations_revive_an_old_checklist():
    agent, *_ = make([])
    agent.progress, agent.progress_app = "[ ] final layer", "Notes"
    agent.progress_at = time.monotonic() - 6 * 3600
    assert agent._open_progress("Notes", "Continue.") == agent.progress
    assert agent._open_progress("Notes", "Продолжи") == agent.progress
    assert agent._open_progress("Notes", "do something else") is None
    assert agent._open_progress("Mail", "continue") is None
    assert agent._open_progress(None, "resume") is None
    agent.progress_at -= 3 * 3600
    assert agent._open_progress("Notes", "resume") is None


async def test_resume_after_history_rollover_keeps_goal_and_corrections_through_multiple_folds():
    from opendive.context import ScreenContext
    from opendive.memory import TaskRecord

    rounds = [['{"progress":"[ ] finish the caption"}', '{"do":"key","keys":["cmd","n"]}', '{"check":"continue"}'],
              ['{"done":"waiting"}']]
    rounds.extend([['{"do":"key","keys":["cmd","n"]}', '{"check":"continue"}'] for _ in range(7)])
    rounds.append(['{"progress":"[x] finished"}', '{"done":"finished"}'])
    agent, _, planner, _, _ = make(rounds)
    planner.delay_s = 0
    agent.settings = replace(agent.settings, max_rounds=2)

    async def screen(*args, **kwargs):
        return ScreenContext("Frontmost app: Finder", b"picture", app_name="Finder")

    agent._context = screen
    agent.steer("Only edit the copy")
    await agent.run("Caption project Zinnia")
    assert agent.progress_goal == "Caption project Zinnia"
    for i in range(40):
        agent.memory.add(TaskRecord(f"unrelated {i}", [], "ok"))
    agent.progress_at -= 6 * 3600
    assert "Zinnia" not in agent._first_turn("continue", await screen(), "voice").text
    assert "Zinnia" not in agent._first_turn("other", await screen(), "typed", final=True).text
    agent.settings = replace(agent.settings, max_rounds=10)
    assert await agent.run("продолжи") == "finished"
    for turns in planner.seen_turns[2:]:
        text = "\n".join(turn.text for turn in turns)
        assert "Caption project Zinnia" in text and "Only edit the copy" in text and "finish the caption" in text
    assert agent._open_progress("Finder", "resume") is None
