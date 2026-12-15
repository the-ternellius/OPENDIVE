import asyncio
from dataclasses import dataclass

from opendive.watcher import ScreenWatcher
from test_agent import FakeApp, FakeElement, make


@dataclass
class Win:
    app: str
    title: str
    pid: int


class ScreenScript:
    def __init__(self):
        self.front = FakeApp("Finder", pid=1)
        self.title = "Desktop"
        self.windows = [Win("Finder", "Desktop", 1)]

    def frontmost_app(self):
        return self.front

    def window_title(self, pid):
        return self.title

    def list_windows(self, limit=30):
        return self.windows


def test_watcher_logs_app_switches_new_windows_and_titles():
    screen = ScreenScript()
    watcher = ScreenWatcher(screen)
    watcher.poll(now=0.0)
    assert watcher.recent(now=0.0) == []  # the first look is the baseline, not a change
    screen.front, screen.title = FakeApp("Dia", pid=2), "New tab"
    screen.windows = [Win("Dia", "New tab", 2), *screen.windows]
    watcher.poll(now=1.0)
    screen.title = "lo-fi beats - YouTube"
    screen.windows = [Win("Dia", "lo-fi beats - YouTube", 2), Win("Finder", "Desktop", 1)]
    watcher.poll(now=2.0)
    lines = watcher.recent(now=10.0)
    assert lines[0] == "9s ago: Dia came to the front"
    assert any('Dia opened a window "New tab"' in line for line in lines)
    assert lines[-1] == '8s ago: Dia window is now "lo-fi beats - YouTube"'
    assert not any("closed" in line for line in lines)  # a title change is not a closed window


def test_quick_title_changes_merge_into_one():
    screen = ScreenScript()
    watcher = ScreenWatcher(screen)
    watcher.poll(now=0.0)
    for i, title in enumerate(["Loading", "Loading…", "Search results"]):
        screen.title = title
        watcher.poll(now=1.0 + i * 0.3)
    titles = [line for line in watcher.recent(now=5.0) if "window is now" in line]
    assert titles == ['3s ago: Finder window is now "Search results"']


async def test_wait_for_returns_as_soon_as_the_element_appears():
    agent, desktop, planner, events, _ = make([['{"title":"Mail"}',
                                                 '{"do":"wait_for","element":"Compose","timeout_s":2}',
                                                 '{"do":"press","target":"Compose"}', '{"done":"ok"}']])
    compose = FakeElement(object(), "AXButton", "Compose", None, (10, 10, 40, 20))
    polls = {"n": 0}

    def snapshot(pid):
        polls["n"] += 1
        return [compose] if polls["n"] >= 3 else []

    desktop.snapshot = snapshot
    desktop.find = lambda target, role=None, elements=None: next(
        (e for e in (elements if elements is not None else snapshot(1)) if e.label == target), None)
    await agent.run("open compose")
    steps = [e for e in events if e["type"] == "step" and e.get("status") == "ok"]
    assert steps[0]["label"] == "Wait for “Compose”" and "after" in steps[0]["detail"]
    assert [what for _, what in desktop.log] == ["press Compose"]
    assert planner.calls == 1  # no check round


async def test_wait_for_gives_up_after_its_timeout():
    agent, desktop, planner, events, _ = make([['{"title":"X"}', '{"do":"wait_for","title":"Never","timeout_s":0.3}',
                                                 '{"done":"x"}'], ['{"title":"X"}', '{"done":"gave up"}']])
    await asyncio.wait_for(agent.run("wait for never"), 3)
    fails = [e for e in events if e["type"] == "step" and e.get("status") == "fail"]
    assert fails and "still not there" in fails[0]["detail"]


def test_window_steps_without_a_title_have_readable_labels():
    from opendive.plan import parse_line

    assert parse_line('{"do":"focus_window","app":"Dia"}').label == "Switch to “Dia”"
    assert parse_line('{"do":"arrange_window","app":"Dia","position":"right"}').label == "Move “Dia” right"
