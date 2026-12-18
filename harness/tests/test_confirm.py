import asyncio
import time

import pytest

import opendive.server as server_module
from opendive import addressing
from opendive.server import LinkServer
from test_agent import make


def make_server():
    agent, _, _, events, _ = make([])
    link = LinkServer(agent.settings, agent, agent.bus, store=object(), demo=True)
    link.clients.add(object())
    return link, events


async def review(link):
    waiting = asyncio.create_task(link.confirm("s1", "Click “Send”", "it would send"))
    await asyncio.sleep(0)
    assert "s1" in link.pending
    return waiting


async def test_silence_never_sends(monkeypatch):
    monkeypatch.setattr(server_module, "CONFIRM_TIMEOUT_S", .01)
    link, events = make_server()
    assert await link.confirm("s1", "Click “Send”", "it would send") is False
    assert next(e for e in events if e["type"] == "confirm_request")["countdown_s"] is None
    assert events[-1]["type"] == "confirm_closed"
    assert not link.pending


@pytest.mark.parametrize("reply", ["нет", "No.", "не отправляй", "Peep, no!", "Пип, отмена", "don't send"])
async def test_voice_refusal_is_handled_before_addressing_or_fragment_join(reply):
    link, _ = make_server()
    waiting = await review(link)
    link.agent.fragment = ("send", time.monotonic())
    await link.dispatch({"type": "task", "source": "voice", "text": reply})
    assert await asyncio.wait_for(waiting, 1) is False
    assert link.agent.fragment is None
    assert not link.agent.busy() and not link.agent.pending


@pytest.mark.parametrize("reply", ["Пип, отправляй!", "Peep, send it", "hey Pip, confirm", "OpenPeep, yes"])
async def test_named_confirmation_only(reply):
    link, _ = make_server()
    waiting = await review(link)
    for words in ["да", "send", "отправляй", "yes", "confirm", "guys, send it", "Peep, yes but wait", "Peep, send?"]:
        await link.dispatch({"type": "task", "source": "voice", "text": words})
        assert not link.pending["s1"].done()
    assert not link.agent.busy() and not link.agent.pending
    await link.dispatch({"type": "task", "source": "voice", "text": reply})
    assert await asyncio.wait_for(waiting, 1) is True


async def test_review_uses_the_configured_name(monkeypatch):
    monkeypatch.setattr(addressing, "NAMES", "nova")
    link, _ = make_server()
    waiting = await review(link)
    link.voice_answer("Peep, send it")
    assert not link.pending["s1"].done()
    link.voice_answer("Nova, send it")
    assert await asyncio.wait_for(waiting, 1) is True


@pytest.mark.parametrize("label", ["Click “Delete”", "Click “Send payment”", "Отправить перевод"])
async def test_named_send_does_not_confirm_a_different_action(label):
    link, _ = make_server()
    waiting = asyncio.create_task(link.confirm("s1", label, "sensitive"))
    await asyncio.sleep(0)
    link.voice_answer("Peep, send it")
    assert not link.pending["s1"].done()
    link.voice_answer("No")
    assert await waiting is False


@pytest.mark.parametrize("answer", ["нет", "Peep, send it"])
async def test_confirmation_through_the_real_agent_and_fake_desktop(answer):
    link, events = make_server()
    agent = link.agent
    agent.executor.confirm = link.confirm
    agent.planner.rounds = [['{"do":"press","target":"Send"}', '{"done":"ok"}']]
    agent.planner.delay_s = 0
    await link.dispatch({"type": "task", "text": "Reply to the message"})
    async with asyncio.timeout(2):
        while not link.pending:
            await asyncio.sleep(.002)
    await link.dispatch({"type": "task", "source": "voice", "text": "Send"})
    assert not agent.desktop.log and not agent.pending
    await link.dispatch({"type": "task", "source": "voice", "text": answer})
    await asyncio.wait_for(agent.running, 2)
    assert [step for _, step in agent.desktop.log] == ([] if answer == "нет" else ["press Send"])
    assert len([e for e in events if e["type"] == "confirm_closed"]) == 1
    assert not link.pending and not link.send_reviews


@pytest.mark.parametrize("approve", [True, False, "false", 1, None])
async def test_ui_needs_the_current_ticket_and_literal_approval(approve):
    link, _ = make_server()
    waiting = await review(link)
    await link.dispatch({"type": "confirm", "id": "stale", "approve": True})
    assert not link.pending["s1"].done()
    await link.dispatch({"type": "confirm", "id": "s1", "approve": approve})
    assert await waiting is (approve is True)


@pytest.mark.parametrize("message", [{"type": "stop"}, {"type": "cancel_partials"},
                                     {"type": "assist", "mode": "ask", "text": "2 + 2"}])
async def test_cancel_stops_pending_screen_reads_and_instant_actions(message):
    link, events = make_server()
    agent = link.agent
    reading, embedding = asyncio.Event(), asyncio.Event()

    async def blocked_context(*args, **kwargs):
        reading.set()
        await asyncio.Event().wait()

    class Instant:
        async def step(self, *args):
            embedding.set()
            await asyncio.Event().wait()

    agent._context = blocked_context
    agent.instant = Instant()
    await link.dispatch({"type": "speculate", "text": "write a note about Venice", "pause": True})
    await asyncio.wait_for(asyncio.gather(reading.wait(), embedding.wait()), 2)
    jobs = list(agent.partial_jobs)
    assert len(jobs) >= 2
    await link.dispatch(message)
    if link.companion.job:
        await link.companion.job
    await asyncio.wait_for(asyncio.gather(*jobs, return_exceptions=True), 1)
    assert all(job.cancelled() for job in jobs)
    assert not agent.partial_jobs and not agent.speculation and not agent.desktop.log
    assert not any(e["type"] == "early_step" for e in events)


async def test_last_ui_disconnect_during_send_declines_and_stops(monkeypatch):
    link, _ = make_server()
    link.clients.clear()
    link.status = lambda: {}
    link.settings = link.store = None
    link.live.on = True
    monkeypatch.setattr(server_module.brains, "describe", lambda *_: {})

    class Client:
        async def send(self, data):
            pass

        async def __aiter__(self):
            self.review = asyncio.create_task(link.confirm("s1", "Send", "it would send"))
            await asyncio.sleep(0.01)
            assert "s1" in link.pending
            return
            yield

    client = Client()
    await link.handle(client)
    assert await client.review is False
    assert link.agent.stop_requested and not link.live.on
    assert not link.pending and not link.clients and not link.bus.queues


async def test_failed_hello_does_not_leave_a_subscriber(monkeypatch):
    link, _ = make_server()
    link.clients.clear()
    link.status = lambda: {}

    class Client:
        async def send(self, data):
            raise OSError("disconnected")

    with pytest.raises(OSError):
        await link.handle(Client())
    assert not link.clients and not link.bus.queues
