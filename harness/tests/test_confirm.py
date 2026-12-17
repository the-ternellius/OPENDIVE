import asyncio

import opendive.server as server_module
from opendive.events import EventBus
from opendive.server import LinkServer, countdown_for


class NoAgent:
    hand = None


def make_server(monkeypatch, countdown=0.2):
    monkeypatch.setattr(server_module, "SEND_COUNTDOWN_S", countdown)
    bus = EventBus()
    events = []
    bus.tap(events.append)
    link = LinkServer.__new__(LinkServer)  # no settings or Keychain needed for the review gate
    link.bus, link.pending, link.held, link.clients = bus, {}, set(), {object()}
    return link, events


def test_sending_gets_a_countdown_but_deleting_does_not():
    assert countdown_for("it would send") is not None
    assert countdown_for("Enter sends the message in Telegram") is not None
    assert countdown_for("it would delete") is None
    assert countdown_for("it would pay") is None
    assert countdown_for("the plan marked this step as sensitive", "Click “Send”") is not None
    assert countdown_for("the plan marked this step as sensitive", "Click “Send payment”") is None
    assert countdown_for("it would send", "Click “Отправить перевод”") is None


async def test_a_send_goes_by_itself_when_nobody_objects(monkeypatch):
    link, events = make_server(monkeypatch)
    assert await link.confirm("s1", "Click “Send”", "it would send") is True
    request = next(e for e in events if e["type"] == "confirm_request")
    assert request["countdown_s"] == 0.2


async def test_saying_send_approves_at_once(monkeypatch):
    link, events = make_server(monkeypatch, countdown=5)
    waiting = asyncio.create_task(link.confirm("s1", "Click “Send”", "it would send"))
    await asyncio.sleep(0.02)
    assert link.voice_answer("Отправляй!") is True
    assert await asyncio.wait_for(waiting, 1) is True


async def test_other_speech_pauses_the_countdown_until_an_answer(monkeypatch):
    link, events = make_server(monkeypatch, countdown=0.1)
    waiting = asyncio.create_task(link.confirm("s1", "Click “Send”", "it would send"))
    await asyncio.sleep(0.02)
    assert link.voice_answer("wait, change the greeting to hi") is False
    await asyncio.sleep(0.3)  # past the countdown: still waiting, not sent
    assert not waiting.done()
    assert any(e["type"] == "confirm_hold" for e in events)
    link.pending["s1"].set_result(False)  # Esc
    assert await waiting is False


async def test_a_delete_never_goes_by_itself(monkeypatch):
    link, events = make_server(monkeypatch, countdown=0.05)
    waiting = asyncio.create_task(link.confirm("s1", "Click “Delete”", "it would delete"))
    await asyncio.sleep(0.2)
    assert not waiting.done()
    link.pending["s1"].set_result(True)
    assert await waiting is True


async def test_last_ui_disconnect_during_send_cancels_the_countdown(monkeypatch):
    link, events = make_server(monkeypatch, countdown=0.1)
    link.clients.clear()
    link.status = lambda: {}
    link.settings = link.store = None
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
    assert not link.pending and not link.clients and not link.bus.queues


async def test_failed_hello_does_not_leave_a_subscriber(monkeypatch):
    import pytest

    link, _ = make_server(monkeypatch)
    link.clients.clear()
    link.status = lambda: {}

    class Client:
        async def send(self, data):
            raise OSError("disconnected")

    with pytest.raises(OSError):
        await link.handle(Client())
    assert not link.clients and not link.bus.queues
