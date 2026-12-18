"""Synthetic AX rows and app activation. Never open a window or change system focus."""

from types import SimpleNamespace

import pytest

from opendive import desktop


def results(stem="invoice result"):
    return [desktop.Element(n, "AXButton", f"{stem} {n}", None, (10, 30 * n, 130, 24), True)
            for n in (1, 2, 3)]


@pytest.mark.parametrize(("query", "number"), [
    ("first result", 1), ("second result", 2), ("third search result", 3), ("last result", 3),
    ("первый результат", 1), ("второй результат поиска", 2), ("последний результат", 3),
])
def test_ordinal_uses_top_to_bottom_screen_order(query, number):
    rows = results("результат" if "результат" in query else "invoice result")
    assert desktop.find(query, role="button", elements=rows[::-1]) is rows[number - 1]
    assert desktop.find(query, role="link", elements=rows) is None


@pytest.mark.parametrize("change", [
    {"frame": None}, {"frame": (10, 35, 100, 25)}, {"frame": (250, 60, 100, 30)}, {"enabled": False},
    {"label": "Delete result 2"}, {"label": "invoice result 4"}, {"label": "photo result 2"}, {"role": "AXLink"},
])
def test_ordinal_declines_ambiguous_disabled_and_unrelated_rows(change):
    rows = results()
    for key, value in change.items():
        setattr(rows[1], key, value)
    assert desktop.find("second result", elements=rows) is None


def test_ordinal_never_renumbers_after_skipping_a_row():
    rows = results()
    rows[0].enabled = False
    assert desktop.find("second result", elements=rows) is rows[1]
    assert desktop.find("second result", elements=rows[1:]) is None
    assert desktop.find("fourth result", elements=rows) is None
    assert desktop.find("", elements=rows) is None


def test_ordinal_respects_exact_label_and_duplicate_ambiguity():
    rows = results()
    rows[0].label = "Second result"
    assert desktop.find("second result", elements=rows) is rows[0]
    rows[2].label = "Second result"
    assert desktop.find("second result", elements=rows) is None


@pytest.fixture
def workspace(monkeypatch):
    target = desktop.AppInfo("Example", 42, "org.example.app")
    state = SimpleNamespace(now=0.0, front=None, target=target, calls=[])

    def sleep(seconds):
        state.now += seconds

    def launch(args, **kwargs):
        state.calls.append(args)
        state.front = state.target
        return SimpleNamespace(returncode=0)

    def unavailable(*args, **kwargs):
        pytest.fail("Attempted to use an unavailable Accessibility service")

    running = SimpleNamespace(isHidden=lambda: False, bundleURL=lambda: SimpleNamespace(path=lambda: "/Example.app"))
    apps = SimpleNamespace(runningApplicationWithProcessIdentifier_=lambda _: running)
    monkeypatch.setattr(desktop, "NSRunningApplication", apps)
    monkeypatch.setattr(desktop, "time", SimpleNamespace(monotonic=lambda: state.now, sleep=sleep))
    monkeypatch.setattr(desktop, "subprocess", SimpleNamespace(run=launch))
    monkeypatch.setattr(desktop, "frontmost_app", lambda: state.front)
    monkeypatch.setattr(desktop, "running_pid", lambda name: 42)
    monkeypatch.setattr(desktop, "is_trusted", lambda: False)
    for attr in ("app_element", "_press_dock", "focused_window", "spotlight", "window_title"):
        monkeypatch.setattr(desktop, attr, unavailable)
    return state


def test_untrusted_activation_skips_ax_waits_but_verifies_focus(workspace):
    assert desktop.open_app("Example") is workspace.target
    assert workspace.calls == [["open", "-a", "/Example.app"]]
    assert workspace.now == 0


def test_untrusted_browser_does_not_query_the_ax_title(workspace, monkeypatch):
    workspace.front = workspace.target
    monkeypatch.setattr(desktop, "default_app_for", lambda url: "/Example.app")
    assert desktop.open_url("https://example.com") == "opened"
    assert workspace.calls == [["open", "-a", "/Example.app", "https://example.com"]]
    assert workspace.now == 0


def test_untrusted_activation_rejects_another_process_with_the_same_name(workspace):
    workspace.target.pid = 43
    with pytest.raises(desktop.DesktopError, match="did not come to the front"):
        desktop.open_app("Example")


def test_untrusted_cold_launch_checks_the_foreground_without_ax(workspace, monkeypatch):
    monkeypatch.setattr(desktop, "running_pid", lambda name: None)
    assert desktop.open_app("Example") is workspace.target
    assert workspace.calls == [["open", "-a", "Example"]]
    assert workspace.now == 0


def test_failed_ax_call_uses_dock_without_waiting_for_it_to_succeed(workspace, monkeypatch):
    def dock(pid):
        assert pid == 42
        workspace.front = workspace.target
        return True

    monkeypatch.setattr(desktop, "is_trusted", lambda: True)
    monkeypatch.setattr(desktop, "app_element", lambda pid: pid)
    monkeypatch.setattr(desktop, "AXUIElementSetAttributeValue", lambda *args: -25211)
    monkeypatch.setattr(desktop, "_press_dock", dock)
    monkeypatch.setattr(desktop, "focused_window", lambda pid: 1)
    assert desktop.open_app("Example") is workspace.target
    assert not workspace.calls and workspace.now == 0


def test_trusted_activation_waits_for_the_window(workspace, monkeypatch):
    def set_front(pid, attribute, value):
        assert (pid, attribute, value) == (42, "AXFrontmost", True)
        workspace.front = workspace.target
        return 0

    monkeypatch.setattr(desktop, "is_trusted", lambda: True)
    monkeypatch.setattr(desktop, "app_element", lambda pid: pid)
    monkeypatch.setattr(desktop, "AXUIElementSetAttributeValue", set_front)
    monkeypatch.setattr(desktop, "focused_window", lambda pid: 1 if workspace.now >= 0.1 else None)
    assert desktop.open_app("Example") is workspace.target
    assert workspace.calls == [] and 0.1 <= workspace.now < 0.15
