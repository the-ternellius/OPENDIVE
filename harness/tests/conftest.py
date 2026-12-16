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
