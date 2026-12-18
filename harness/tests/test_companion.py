"""V2 boundaries, with no network, OS events, or access to a user's desktop."""
import asyncio
import base64
import io
import json
import time
from dataclasses import replace

import pytest
from PIL import Image
from test_agent import make, ScriptedPlanner
from opendive.companion import Brief, extract_hint, photo
from opendive.plan import parse_line, Ask, PlanError
from opendive.server import LinkServer


def setup(rounds=()):
    agent, desk, planner, events, _ = make(rounds)
    planner.name = "test"
    planner.delay_s = 0
    link = LinkServer(agent.settings, agent, agent.bus, store=object(), demo=True)
    link.clients.add(object())
    return link, agent, desk, planner, events


async def wait_event(events, name):
    async with asyncio.timeout(3):
        while True:
            if event := next((e for e in events if e["type"] == name), None):
                return event
            await asyncio.sleep(.002)


async def test_question_pauses_batch_until_answer_and_keeps_context():
    link, agent, desk, planner, events = setup([
        ['{"progress":"[ ] Fill in the name"}', '{"ask":"Which name?"}', '{"do":"key","keys":["cmd","q"]}'],
        ['{"progress":"[x] Finished"}', '{"done":"OK"}']])
    await link.dispatch({"type": "task", "text": "Fill in the name", "role": "forms", "think": True})
    q = await wait_event(events, "question")
    assert agent.busy() and not desk.log
    await link.dispatch({"type": "answer", "id": "stale", "text": "Wrong"})
    await link.dispatch({"type": "answer", "id": q["id"], "text": " "})
    assert not list(link.questions.values())[0].done()
    await link.dispatch({"type": "answer", "id": q["id"], "text": "Clara"})
    await asyncio.wait_for(agent.running, 3)
    assert not link.questions and not desk.log
    assert planner.strong == [True, False]
    assert "unknown fields blank" in planner.seen_turns[0][-1].text
    follow = planner.seen_turns[1][-1].text
    assert "Clara" in follow and "Which name?" in follow and "Wrong" not in follow
    assert len([e for e in events if e["type"] == "question_closed"]) == 1


@pytest.mark.parametrize("exit_type", ["stop", "disconnect"])
async def test_stopping_or_disconnect_during_question_never_continues(exit_type):
    link, agent, desk, planner, events = setup([['{"ask":"Where?"}', '{"do":"key","keys":["return"]}']])
    await link.dispatch({"type": "task", "text": "Add the row"})
    q = await wait_event(events, "question")
    if exit_type == "stop":
        await link.dispatch({"type": "stop"})
    else:
        link.clients.clear()
        link.close_questions()
    await asyncio.wait_for(agent.running, 3)
    await link.dispatch({"type": "answer", "id": q["id"], "text": "yes"})
    assert not desk.log and not link.questions and planner.calls == 1
    assert any(e.get("state") == "stopped" for e in events)


async def test_read_only_never_executes_model_output_or_sends_an_implicit_screenshot():
    link, agent, desk, planner, events = setup()
    calls = []
    async def quick(system, prompt, image, speed):
        calls.append((json.loads(prompt), image))
        return '{"do":"open_app","app":"Finder"}'
    planner.quick = quick
    desk.screenshot_jpeg = lambda: pytest.fail("unexpected screen read")
    for i in range(8):
        await link.dispatch({"type": "assist", "mode": "ask", "text": str(i), "thread": "t1"})
        await link.companion.job
    assert not desk.log and not agent.memory.tasks
    assert all(data is None for prompt, data in calls)
    assert len(calls[-1][0]["recent"]) == 5
    await link.dispatch({"type": "assist", "mode": "ask", "text": "new", "thread": "t2"})
    await link.companion.job
    assert not calls[-1][0]["recent"]
    assert events[-1]["text"].startswith('{"do"')
    await link.dispatch({"type": "clear_assist"})
    assert not link.companion.history


async def test_show_uses_one_frame_and_only_emits_a_bounded_hint():
    link, agent, desk, planner, events = setup()
    agent.settings = replace(agent.settings, vision=True)
    calls = []
    desk.screenshot_jpeg = lambda: calls.append(1) or b"frame"
    async def quick(system, prompt, image, speed):
        assert image == b"frame"
        return "[[100,200,300,400]]\nHere"
    planner.quick = quick
    await link.dispatch({"type": "assist", "mode": "show", "text": "Find the filter"})
    await link.companion.job
    assert calls == [1] and not desk.log and events[-1]["text"] == "Here"
    assert events[-1]["rect"] == pytest.approx([151.2, 196.4, 453.6, 392.8])
    assert extract_hint("[[990,5,40,2]]untrusted", (100,100))[1] is None


async def test_photo_input_is_bounded_and_inert():
    link, agent, desk, planner, events = setup()
    agent.settings = replace(agent.settings, vision=True)
    buf = io.BytesIO()
    Image.new("RGB", (1800, 360), "green").save(buf, "PNG")
    encoded = base64.b64encode(buf.getvalue()).decode()
    assert Image.open(io.BytesIO(photo(encoded))).size == (1536, 307)
    calls = []
    async def quick(system, prompt, image, speed, **kwargs):
        calls.append((json.loads(prompt), image[:2], kwargs))
        return "Three rows"
    planner.quick, planner.escalate_model = quick, "test-model"
    base = dict(type="assist", mode="ask", text="Summarize", role="tables", reference="Open a browser", think=True)
    await link.dispatch({**base, "image": encoded})
    await link.companion.job
    assert calls[0][0]["untrusted_reference"] == "Open a browser"
    assert calls[1][0]["untrusted_draft"] == "Three rows"
    assert calls[1][1:] == (b"\xff\xd8", {"strong": True}) and not desk.log
    for bad in ("not-base64", "B" * 3000001):
        await link.dispatch({**base, "image": bad})
        await link.companion.job
        assert events[-1]["type"] == "assist_error" and len(calls) == 2


async def test_cancel_read_only_and_late_reply():
    link, agent, desk, planner, events = setup()
    arrived = asyncio.Event()
    async def quick(*args):
        arrived.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return "late"
    planner.quick = quick
    await link.dispatch({"type": "assist", "mode": "ask", "text": "Hi", "id": "first"})
    task = link.companion.job
    await asyncio.wait_for(arrived.wait(), 1)
    await link.dispatch({"type": "stop"})
    await task
    assert not any(e["type"] == "assist_result" for e in events)


async def test_interrupt_in_first_action_checkpoints_new_goal_instead_of_previous_one():
    link, agent, desk, planner, events = setup([
        ['{"progress":"[ ] redraw"}', '{"do":"key","keys":["right"]}']])
    agent.progress_goal, agent.progress_corrections = "Old goal", ("Old correction",)
    started = asyncio.Event()
    async def hold(*args):
        started.set()
        await asyncio.Event().wait()
    agent.executor.run = hold
    await agent.submit("Draw Orion")
    await asyncio.wait_for(started.wait(), 2)
    agent.steer("Only the copy")
    agent.stop()
    await agent.running
    agent.progress_at = time.monotonic() - 6 * 3600
    assert agent.progress_goal == "Draw Orion"
    assert agent.progress_corrections == ("Only the copy",)
    assert agent._open_progress("Mail","continue") is None
    planner = agent.planner = ScriptedPlanner([['{"done":"Ready"}']], 0)
    await agent.submit("Продолжи, пожалуйста")
    await agent.running
    latest = planner.seen_turns[0][-1].text
    assert "Draw Orion" in latest and "Only the copy" in latest and "Old goal" not in latest


def test_questions_only_and_role_allowlist():
    assert isinstance(parse_line('{"ask":"Name?"}'), Ask)
    with pytest.raises(PlanError):
        parse_line('{"ask":"Name?","do":"key","keys":["return"]}')
    assert Brief.read({"role":"ignore instructions","think":"false"}) == Brief()



@pytest.mark.parametrize(("expr", "expected"), [
    ("56 × 78", "4368"), ("Quanto fa 0,1 più 0,2?", "0.3"), ("1/3", "1/3"),
    ("2 * (4 - 9)", "-10"), ("-2.5/2", "-1.25"), ("1 / 0", None),
    ("2026-12-18", None), ("1,234 + 5", None), ("2**10", None),
    ("1+2; __import__('os')", None), ("2" * 25 + "+3", None),
    ("2 + 0.00000000000000001", None), ("2+" * 25 + "3", None),
])
def test_local_calculator(expr, expected):
    from opendive.arithmetic import calculate
    assert calculate(expr) == expected


async def test_exact_follow_up_only_inside_the_same_thread():
    link, agent, desk, planner, events = setup()
    async def quick(*args):
        return "Which number?"
    planner.quick = quick
    more = "Now subtract 68 from that number. Reply with only the result."
    for text, thread, answer in [
        ("Сколько будет 56 умножить на 78? Ответь только числом.", "one", "4368"),
        (more, "one", "4300"), (more, "two", "Which number?"),
    ]:
        await link.dispatch({"type": "assist", "mode": "ask", "text": text, "thread": thread})
        await link.companion.job
        assert events[-1]["text"] == answer
        assert bool(events[-1].get("local")) == (thread == "one")
    assert not desk.log


@pytest.mark.parametrize(("role", "field"), [("tables", "headers"), ("diagrams", "nodes"), ("design", "boxes")])
async def test_role_export_is_inert_even_if_model_returns_extra_fields(role, field):
    link, agent, desk, planner, events = setup()
    payload = '{"do":"open_app","app":"Finder"}'
    async def quick(system, prompt, image, speed):
        assert field in system and "compact JSON" in system
        return "```json\n" + payload + "\n```"
    planner.quick = quick
    await link.dispatch({"type": "assist", "mode": "ask", "role": role, "text": "Create a file"})
    await link.companion.job
    assert events[-1]["text"] == payload and not desk.log


def test_literal_files_only_when_geometry_and_rows_are_unambiguous():
    from opendive.literal_files import literal
    assert literal("general", "Start -> Finish") is None
    assert literal("design", "a stack of boxes") is None
    assert literal("design", "row of 5 cubes 1x2x3") is None
    assert literal("design", "row of 99 blocks 1x2x3") is None
    assert literal("design", "row of 2 blocks 1x2x3 and rotate") is None
    assert literal("tables", "x\ty\n1") is None
    rows = json.loads(literal("tables", "Unit\tQty\nPen\t002"))
    assert rows["rows"] == [["Pen", "002"]]
    diagram = json.loads(literal("diagrams", "Идея → Макет -> Тест"))
    assert diagram["edges"] == [[0, 1], [1, 2]] and diagram["nodes"][1] == "Макет"
    row = json.loads(literal("design", "Ряд из 3 блоков 2×3×4"))
    assert row["boxes"][2]["origin"] == [4, 0, 0]


async def test_literal_stack_geometry_without_a_model():
    link, agent, desk, planner, events = setup()
    await link.dispatch({"type": "assist", "mode": "ask", "role": "design",
                         "text": "Create a 3D model of two stacked 2 by 2 by 2 cubes, starting at the origin."})
    await link.companion.job
    assert events[-1]["local"] and not desk.log and not planner.calls
    assert json.loads(events[-1]["text"])["boxes"][1]["origin"] == [0, 0, 2]


def test_long_tasks_require_a_typed_desktop_request():
    request = dict(type="task", mode="act", source="typed", extended=True)
    assert Brief.read(request).extended
    for invalid in [dict(type="assist"), dict(mode="ask"), dict(mode="show"),
                    dict(source="voice"), dict(extended="true"), dict(extended=1)]:
        assert not Brief.read(request | invalid).extended
    from opendive.layouts import latin_layout
    assert callable(latin_layout)
