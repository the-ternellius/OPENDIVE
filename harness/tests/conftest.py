import pytest


@pytest.fixture(autouse=True)
def _no_task_journal(monkeypatch):
    """The agent's task journal writes to ~/Library/Logs; tests must not."""
    from opendive import agent

    monkeypatch.setattr(agent, "JOURNAL", False)


@pytest.fixture(autouse=True)
def _no_instant_intents(monkeypatch):
    """Tests never start the embedding process."""
    from opendive import intents

    monkeypatch.setattr(intents.Instant, "start", lambda self: None)
    monkeypatch.setattr(intents, "SOCKET", intents.Path("/nonexistent/intents.sock"))


@pytest.fixture(autouse=True)
def _fresh_text_reading(monkeypatch):
    """Stubbed screens change their text without changing their pixels: no reading is reused between reads."""
    from opendive import text_finder

    monkeypatch.setattr(text_finder, "_read_cached", lambda part, where: text_finder.read(part))
