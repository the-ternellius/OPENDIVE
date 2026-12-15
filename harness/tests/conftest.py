import pytest


@pytest.fixture(autouse=True)
def _no_task_journal(monkeypatch):
    """The agent's task journal writes to ~/Library/Logs; tests must not."""
    from opendive import agent

    monkeypatch.setattr(agent, "JOURNAL", False)
