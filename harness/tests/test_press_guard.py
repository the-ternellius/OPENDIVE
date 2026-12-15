"""A Dexter press is held back when a window that was not there when the gesture started covers the point."""

import threading
from dataclasses import dataclass

from opendive.vla import PressGuard, top_window_at


@dataclass(frozen=True)
class Point:
    x: int
    y: int


@dataclass(frozen=True)
class Command:
    position: Point
    left_down: bool
    right_down: bool = False
    scroll_ticks: int = 0


class FakeDesktop:
    def __init__(self) -> None:
        self.left_down = False
        self.applied: list[Command] = []

    def apply(self, command: Command) -> None:
        self.applied.append(command)
        self.left_down = command.left_down


def _window(id_, owner, x, y, w, h, title=""):
    return {"id": id_, "owner": owner, "title": title, "alpha": 1.0, "x": x, "y": y, "w": w, "h": h}


APP = _window(1, "Mail", 0, 0, 1000, 800)


def test_the_top_window_skips_our_own_overlay():
    windows = [_window(9, "OPENDIVE", 0, 0, 1500, 900), APP]
    assert top_window_at(windows, 10, 10)["owner"] == "Mail"


def test_a_press_goes_through_when_nothing_new_covers_the_point():
    desktop = FakeDesktop()
    guard = PressGuard(desktop, windows=lambda: [APP])
    halt = threading.Event()
    guard.arm(halt)
    guard.apply(Command(Point(100, 100), True))
    guard.apply(Command(Point(100, 100), False))
    assert [c.left_down for c in desktop.applied] == [True, False] and not halt.is_set() and guard.blocked is None


def test_a_new_dialog_over_the_target_holds_the_press_back_and_stops_the_gesture():
    desktop = FakeDesktop()
    current = [APP]
    guard = PressGuard(desktop, windows=lambda: list(current))
    halt = threading.Event()
    guard.arm(halt)
    current.insert(0, _window(5, "Mail", 300, 200, 400, 300, title="Delete this message?"))
    guard.apply(Command(Point(400, 300), True))
    assert desktop.applied[-1].left_down is False and halt.is_set()
    assert "Delete this message?" in guard.blocked


def test_windows_opened_by_the_gesture_itself_are_fine():
    desktop = FakeDesktop()
    current = [APP]
    guard = PressGuard(desktop, windows=lambda: list(current), settle_px=0)  # the jump between presses is not the point here
    guard.arm(threading.Event())
    guard.apply(Command(Point(50, 50), True))  # first click opens a menu ...
    current.insert(0, _window(7, "Mail", 40, 60, 200, 300))
    guard.apply(Command(Point(50, 50), False))
    guard.apply(Command(Point(60, 100), True))  # ... and the second press lands in it
    assert [c.left_down for c in desktop.applied] == [True, False, True] and guard.blocked is None


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_a_press_while_the_cursor_is_still_flying_is_held_back_without_stopping_the_gesture():
    desktop, clock = FakeDesktop(), Clock()
    guard = PressGuard(desktop, windows=lambda: [APP], clock=clock, settle_px=16)
    halt = threading.Event()
    guard.arm(halt)
    for x in (100, 140, 180):  # gliding 40 pt per 33 ms frame
        clock.t += 0.033
        guard.apply(Command(Point(x, 300), False))
    clock.t += 0.033
    guard.apply(Command(Point(200, 300), True))  # the model already wants to click
    assert desktop.applied[-1].left_down is False and guard.held_back == 1 and not halt.is_set()
    for _ in range(6):  # the cursor rests on the target ...
        clock.t += 0.033
        guard.apply(Command(Point(200, 300), False))
    clock.t += 0.033
    guard.apply(Command(Point(200, 300), True))  # ... and the next press goes through
    assert desktop.applied[-1].left_down is True


def test_a_double_click_in_place_is_not_held_back():
    desktop, clock = FakeDesktop(), Clock()
    guard = PressGuard(desktop, windows=lambda: [APP], clock=clock, settle_px=16)
    guard.arm(threading.Event())
    for down in (False, True, False, True, False):
        clock.t += 0.033
        guard.apply(Command(Point(300, 300), down))
    assert [c.left_down for c in desktop.applied] == [False, True, False, True, False]


def test_a_press_outside_the_planned_app_is_held_back():
    desktop = FakeDesktop()
    owners = {"value": "Dock"}
    guard = PressGuard(desktop, windows=lambda: [APP], settle_px=0, app_at=lambda x, y: owners["value"])
    halt = threading.Event()
    guard.arm(halt, app="Dia")
    guard.apply(Command(Point(500, 960), True))  # a blue icon in the Dock
    assert desktop.applied[-1].left_down is False and halt.is_set() and "Dock" in guard.blocked
    for owner in ("Dia", "OPENDIVE", None):  # its own window or menus, our overlay, or an unknown owner: fine
        desktop, halt = FakeDesktop(), threading.Event()
        guard = PressGuard(desktop, windows=lambda: [APP], settle_px=0, app_at=lambda x, y, o=owner: o)
        guard.arm(halt, app="Dia")
        guard.apply(Command(Point(300, 300), True))
        assert desktop.applied[-1].left_down is True and not halt.is_set()


def test_without_an_app_presses_may_land_anywhere():
    desktop = FakeDesktop()
    guard = PressGuard(desktop, windows=lambda: [APP], settle_px=0, app_at=lambda x, y: "Dock")
    guard.arm(threading.Event(), app=None)  # a step marked "outside": true
    guard.apply(Command(Point(500, 960), True))
    assert desktop.applied[-1].left_down is True
