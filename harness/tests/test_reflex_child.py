"""The reflex as a job for the capture child: the shared job area, the child's per-frame step, and the guard.

No real clicks: the child's click is replaced by a recorder in every test."""

import os
import time

import numpy as np
import pytest

from opendive import frame_share, reflex
from opendive.capture_child import _Reflex
from opendive.executor import UserMouse, _blocked_rects, _OwnPids

H, W = 200, 300
BACKGROUND = (30, 30, 34)
BLUE = (255, 140, 46)  # BGR of the square


def frame_with_square(x: int, y: int, side: int = 30) -> np.ndarray:
    pixels = np.zeros((H, W, 4), np.uint8)
    pixels[..., :3] = BACKGROUND
    pixels[..., 3] = 255
    pixels[y:y + side, x:x + side, :3] = BLUE
    return pixels


@pytest.fixture
def shared():
    name = frame_share.name_for(900000 + os.getpid() % 90000)
    writer = frame_share.Writer(name, H, W)
    reader = frame_share.Reader(name, (0.0, 0.0, W / 2, H / 2))  # points: a 2x frame
    child = _Reflex(writer.shm.buf)
    clicks: list = []
    child.quick_click = lambda x, y, how, pid: clicks.append((round(x, 1), round(y, 1), how, pid))
    yield writer, reader, child, clicks
    reader.close()
    writer.shm.close()
    import _posixshmem

    _posixshmem.shm_unlink("/" + name)


def learned() -> reflex.Target:
    target = reflex.learn(frame_with_square(40, 50), 55, 65)
    assert target is not None and target.flat
    return target


def arm(reader, target, deadline_s: float = 5.0, region=(0, 0, W, H)) -> int:
    return reader.arm(target, region, (0.0, 0.0, W / 2, H / 2), time.monotonic() + deadline_s, 4242, "session",
                      reflex.LOST_S, reflex.ANSWER_WAIT_S)


def test_child_runs_jobs_flag(shared):
    _, reader, _, _ = shared
    assert reader.runs_jobs()


def test_child_clicks_the_target_where_it_moved_in_points(shared):
    _, reader, child, clicks = shared
    job = arm(reader, learned())
    child.step(frame_with_square(200, 120), time.monotonic())
    (x, y, how, pid), = clicks
    assert 100 < x < 115 and 60 < y < 75 and (how, pid) == ("session", 4242)  # on the square (200-230 px, a 2x frame)
    count, why, taken = reader.job_state(job)
    assert (count, why, taken) == (1, None, True)
    captured, got, found, clicked, cpu = reader.clicks(1)[0]
    assert captured <= got <= found <= clicked and cpu >= 0


def test_child_waits_for_the_screen_to_answer_a_click(shared):
    _, reader, child, clicks = shared
    arm(reader, learned())
    same = frame_with_square(200, 120)
    child.step(same, time.monotonic())
    child.step(same.copy(), time.monotonic())  # captured before the click changed anything: not clicked again
    assert len(clicks) == 1
    child.step(frame_with_square(20, 20), time.monotonic())  # the square jumped: the screen answered
    assert len(clicks) == 2


def test_child_stays_inside_the_search_region(shared):
    _, reader, child, clicks = shared
    arm(reader, learned(), region=(0, 0, 150, H))
    child.step(frame_with_square(200, 120), time.monotonic())  # outside the region: no sure match there
    assert clicks == []


def test_guard_holds_clicks_under_a_blocked_window(shared):
    _, reader, child, clicks = shared
    reader.block([(100.0, 60.0, 120.0, 80.0)])  # points, over the square (100-115, 60-75)
    job = arm(reader, learned())
    child.step(frame_with_square(200, 120), time.monotonic())
    assert clicks == []
    reader.block([])
    child.step(frame_with_square(200, 121), time.monotonic())
    assert len(clicks) == 1
    reader.block(None)  # hold everything
    child.step(frame_with_square(20, 20), time.monotonic())
    assert len(clicks) == 1
    assert reader.job_state(job)[1] is None  # held, not ended yet


def test_guard_held_too_long_ends_the_job(shared):
    _, reader, child, clicks = shared
    reader.block(None)
    job = arm(reader, learned())
    child.step(frame_with_square(200, 120), time.monotonic())
    child.held = time.monotonic() - reflex.LOST_S - 0.1
    child.step(frame_with_square(200, 121), time.monotonic())
    assert reader.job_state(job)[1] == "the guard held the click back"
    assert clicks == []


def test_lost_target_ends_the_job(shared):
    _, reader, child, clicks = shared
    job = arm(reader, learned())
    empty = frame_with_square(0, 0, side=0)
    child.step(empty, time.monotonic())
    assert reader.job_state(job)[1] is None
    child.last = time.monotonic() - reflex.LOST_S - 0.1
    child.step(empty.copy(), time.monotonic())
    assert reader.job_state(job)[1] == "lost the target"
    child.step(frame_with_square(200, 120), time.monotonic())  # disarmed: no more clicks
    assert clicks == []


def test_deadline_and_disarm(shared):
    _, reader, child, clicks = shared
    job = arm(reader, learned(), deadline_s=-1.0)
    child.step(frame_with_square(200, 120), time.monotonic())
    assert reader.job_state(job)[1] == "time is up" and clicks == []
    job = arm(reader, learned())
    reader.disarm()
    child.step(frame_with_square(200, 120), time.monotonic())
    assert clicks == [] and reader.job_state(job)[2] is False  # never taken up


def test_a_failing_step_ends_the_job_without_breaking_capture(shared):
    _, reader, child, clicks = shared

    def broken(*_):
        raise RuntimeError("no click")

    child.quick_click = broken
    job = arm(reader, learned())
    child.step(frame_with_square(200, 120), time.monotonic())  # no exception escapes into the capture callback
    assert reader.job_state(job)[1] == "stopped"


def test_a_new_job_gets_a_new_target(shared):
    _, reader, child, clicks = shared
    arm(reader, learned())
    child.step(frame_with_square(200, 120), time.monotonic())
    other = frame_with_square(0, 0, side=0)
    other[20:60, 20:100, :3] = (40, 200, 40)  # a green bar
    bar = reflex.learn(other, 60, 40)
    job = arm(reader, bar)
    moved = frame_with_square(0, 0, side=0)
    moved[120:160, 150:230, :3] = (40, 200, 40)
    child.step(moved, time.monotonic())
    x, y = clicks[-1][:2]
    assert 75 < x < 115 and 60 < y < 80 and reader.job_state(job)[0] == 1  # on the bar (150-230, 120-160 px)


def test_blocked_rects_mirror_the_in_process_guard():
    windows = [
        {"owner": "OPENDIVE", "alpha": 1, "layer": 25, "id": 1, "x": 0, "y": 0, "w": 50, "h": 50},  # Pip: never
        {"owner": "Dock", "alpha": 1, "layer": 20, "id": 2, "x": 0, "y": 900, "w": 1500, "h": 80},  # known, not 0
        {"owner": "Notes", "alpha": 1, "layer": 0, "id": 3, "x": 100, "y": 100, "w": 200, "h": 200},  # another app
        {"owner": "Popup", "alpha": 1, "layer": 101, "id": 9, "x": 400, "y": 400, "w": 60, "h": 30},  # new since
        {"owner": "Faded", "alpha": 0, "layer": 0, "id": 4, "x": 0, "y": 0, "w": 900, "h": 900},  # invisible
        {"owner": "Game", "alpha": 1, "layer": 0, "id": 5, "x": 50, "y": 50, "w": 800, "h": 600},  # the app
        {"owner": "Behind", "alpha": 1, "layer": 0, "id": 6, "x": 0, "y": 0, "w": 1500, "h": 900},  # behind it
    ]
    assert _blocked_rects(windows, "Game", {1, 2, 3, 4, 5, 6}) == [(100, 100, 300, 300), (400, 400, 460, 430)]


def test_child_pid_is_shared_and_counts_as_own(shared):
    _, reader, _, _ = shared
    assert reader.child_pid() == os.getpid()  # the "child" is this process in the test
    own = _OwnPids(111)
    assert not (111 != own) and 222 != own  # the watch's check: event pid != own_pid means the user
    mouse = UserMouse()

    class Watch:
        own_pid = own

    mouse.watch = Watch()
    mouse.own(333)
    assert mouse.owns(333) and mouse.owns(111) and not mouse.owns(222)


def test_search_on_a_copy_matches_the_search_in_place(shared):
    _, reader, child, clicks = shared
    frame = frame_with_square(200, 120)
    target = learned()
    for region in ((0, 0, W, H), (150, 90, W, H), (0, 0, 150, H)):
        child.copy = True
        copied = child._find(frame, target, region)
        child.copy = False
        direct = child._find(frame, target, region)
        if direct is None or copied is None:
            assert direct is copied
        else:
            assert (copied.x, copied.y, copied.rmse) == (direct.x, direct.y, direct.rmse)
