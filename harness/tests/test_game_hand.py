"""The game hand, offline: fake frames, a scripted policy, a fake clock and a poster that only records. Nothing here
captures the screen or posts input."""

import tempfile
import threading
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from opendive import game_hand, p2p
from opendive.game_hand import Action, FrontWatch, GameHand, Hands, UserKeys, game_window
from opendive.p2p import frames as p2p_frames
from opendive.p2p import protocol, server, vocab

WINDOW = (100.0, 100.0, 900.0, 700.0)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += max(seconds, 0.0)


class Poster:
    """Records what the game hand would post."""

    def __init__(self, at=(500.0, 400.0)) -> None:
        self.at = at
        self.events: list[tuple] = []
        self.fail_on: str | None = None  # its release fails
        self.fail_down_on: str | None = None  # its press fails after it went down

    def position(self):
        return self.at

    def key(self, name, down, shift):
        if not down and name == self.fail_on:
            raise RuntimeError("the window server said no")
        self.events.append(("key", name, down, shift))
        if down and name == self.fail_down_on:
            raise RuntimeError("the window server choked after the press")

    def button(self, name, down, x, y):
        self.events.append(("button", name, down, round(x), round(y)))

    def move(self, x, y, dx, dy, buttons):
        self.events.append(("move", round(x), round(y), dx, dy, tuple(sorted(buttons))))

    def held(self):
        keys, buttons = set(), set()
        for event in self.events:
            if event[0] == "key":
                (keys.add if event[2] else keys.discard)(event[1])
            elif event[0] == "button":
                (buttons.add if event[2] else buttons.discard)(event[1])
        return keys, buttons


class Frame:
    def __init__(self, width=1000, height=800) -> None:
        self.pixels = np.zeros((height, width, 4), np.uint8)

    def to_pixels(self, x, y):
        return x, y  # one point is one pixel here


class Policy:
    """Scripted actions, each step taking `step_s` on the fake clock; `on_step(n)` runs before step n answers."""

    def __init__(self, clock, actions, step_s=0.02, on_step=None) -> None:
        self.clock, self.actions, self.step_s, self.on_step = clock, actions, step_s, on_step
        self.steps = 0
        self.resets = 0
        self.frames: list[np.ndarray] = []

    def reset(self, instruction):
        assert instruction is None
        self.resets += 1

    def step(self, frame):
        assert frame.shape == (192, 192, 3) and frame.dtype == np.uint8
        self.frames.append(frame)
        self.clock.t += self.step_s
        if self.on_step is not None:
            self.on_step(self.steps)
        action = self.actions[self.steps % len(self.actions)]
        self.steps += 1
        return action


class Watch:
    def __init__(self) -> None:
        self.reason = None
        self.window = WINDOW


class Mouse:
    last = 0.0


def make(actions, *, step_s=0.02, on_step=None, frames=None, keys=None, user_mouse=None, interrupted=None):
    clock = Clock()
    poster = Poster()
    policy = Policy(clock, actions, step_s, on_step)
    watch = Watch()
    hands = Hands(poster, WINDOW, 1.0, clock=clock)
    frame = Frame()
    game = GameHand(policy, frames or (lambda: frame), hands, watch, keys=keys, user_mouse=user_mouse,
                    interrupted=interrupted, clock=clock, sleep=clock.sleep)
    return game, poster, policy, watch, clock


WALK = Action(frozenset({"w"}), frozenset(), 3, -2, 20.0)
WALK_AND_SHOOT = Action(frozenset({"w", "LeftShift"}), frozenset({"0"}), 0, 0, 21.0)


# ---------------------------------------------------------------- Hands


def test_keys_and_buttons_change_only_when_the_policy_changes_them():
    poster = Poster()
    hands = Hands(poster, WINDOW, 1.0)
    hands.apply(Action(frozenset({"w", "a"})))
    hands.apply(Action(frozenset({"w", "a"})))  # still held: nothing posted again
    hands.apply(Action(frozenset({"w", "d"}), frozenset({"1"})))
    keys = [e for e in poster.events if e[0] == "key"]
    assert keys == [("key", "a", True, False), ("key", "w", True, False), ("key", "a", False, False),
                    ("key", "d", True, False)]
    assert poster.held() == ({"w", "d"}, {"1"})


def test_shift_goes_down_before_letters_and_up_after_them():
    poster = Poster()
    hands = Hands(poster, WINDOW, 1.0)
    hands.apply(Action(frozenset({"w", "LeftShift"})))
    hands.apply(Action(frozenset()))
    assert [e[1:] for e in poster.events] == [("LeftShift", True, True), ("w", True, True), ("w", False, True),
                                              ("LeftShift", False, False)]


def test_the_pointer_stays_inside_the_game_window_and_moves_scaled():
    poster = Poster(at=(5.0, 5.0))  # the user's pointer was outside the window (on the Dock, a menu)
    hands = Hands(poster, WINDOW, 0.5)
    hands.apply(Action(dx=10, dy=4))
    assert poster.events[-1] == ("move", 113, 110, 5, 2, ())
    hands.apply(Action(dx=5000, dy=5000))
    assert poster.events[-1][1:3] == (892, 692)  # clamped EDGE_PT inside; the delta still carries the full move
    hands.apply(Action(buttons=frozenset({"0"})))
    assert poster.events[-1] == ("button", "0", True, 892, 692)


def test_moving_with_a_button_held_is_a_drag():
    poster = Poster()
    hands = Hands(poster, WINDOW, 1.0)
    hands.apply(Action(buttons=frozenset({"0"})))
    hands.apply(Action(buttons=frozenset({"0"}), dx=7))
    assert poster.events[-1] == ("move", 507, 400, 7, 0, ("0",))


def test_unknown_keys_from_the_policy_are_never_posted():
    poster = Poster()
    Hands(poster, WINDOW, 1.0).apply(Action(frozenset({"cmd", "w"}), frozenset({"9"})))
    assert poster.held() == ({"w"}, set())


def test_release_all_releases_everything_even_when_one_release_fails():
    poster = Poster()
    hands = Hands(poster, WINDOW, 1.0)
    hands.apply(WALK_AND_SHOOT)
    hands.apply(Action(frozenset({"w", "a", "LeftShift"}), frozenset({"0", "1"})))
    poster.fail_on = "a"
    released = hands.release_all()
    assert set(released) == {"w", "LeftShift", "left button", "right button"}
    assert poster.held() == ({"a"}, set())  # the one the system refused stays down in this fake only
    assert not hands.keys and not hands.buttons


def test_a_press_that_fails_half_way_is_still_released():
    poster = Poster()
    hands = Hands(poster, WINDOW, 1.0)
    poster.fail_down_on = "d"
    with pytest.raises(RuntimeError):
        hands.apply(Action(frozenset({"d", "w"})))
    assert hands.keys == {"d"}  # tracked although its press raised; "w" never went out
    hands.release_all()
    assert poster.held() == (set(), set())


def test_keys_held_when_the_process_exits_are_released():
    poster = Poster()
    hands = Hands(poster, WINDOW, 1.0)
    hands.apply(WALK_AND_SHOOT)
    game_hand._release_active()  # what atexit runs
    assert poster.held() == (set(), set())


def test_the_quartz_events_are_built_right_without_posting_any():
    import Quartz as Q

    class Desk:  # stands in for opendive.desktop: records instead of posting
        def __init__(self):
            self.posted = []

        def _post(self, event):
            self.posted.append(event)

        def mouse_position(self):
            return (300.0, 200.0)

    poster = game_hand.QuartzPoster()
    poster.desktop = Desk()
    poster.key("LeftShift", True, True)
    poster.key("w", True, True)
    poster.button("1", True, 320, 210)
    poster.move(330, 215, 10, 5, frozenset({"1"}))
    poster.move(331, 216, 1, 1, frozenset())
    shift, w, right, drag, move = poster.desktop.posted

    def field(event, name):
        return Q.CGEventGetIntegerValueField(event, name)

    assert Q.CGEventGetType(shift) == Q.kCGEventFlagsChanged and field(shift, Q.kCGKeyboardEventKeycode) == 56
    assert Q.CGEventGetFlags(shift) & Q.kCGEventFlagMaskShift
    assert Q.CGEventGetType(w) == Q.kCGEventKeyDown and field(w, Q.kCGKeyboardEventKeycode) == 13
    assert Q.CGEventGetType(right) == Q.kCGEventRightMouseDown
    assert tuple(Q.CGEventGetLocation(right)) == (320, 210)
    assert Q.CGEventGetType(drag) == Q.kCGEventRightMouseDragged
    assert (field(drag, Q.kCGMouseEventDeltaX), field(drag, Q.kCGMouseEventDeltaY)) == (10, 5)
    assert Q.CGEventGetType(move) == Q.kCGEventMouseMoved


def test_key_codes_are_desktops():
    from opendive import desktop

    for name, code in game_hand.KEY_CODES.items():
        alias = {"Space": "space", "DownArrow": "down", "UpArrow": "up", "LeftArrow": "left",
                 "RightArrow": "right"}.get(name, name)
        if name not in game_hand.MODIFIER_KEYS:
            assert desktop.KEYCODES[alias] == code, name
    assert set(game_hand.KEY_CODES) == set(vocab.KEY_NAMES) - {"_no_key"}


# ---------------------------------------------------------------- the loop


def test_it_plays_at_20_hz_until_the_time_is_up_and_releases_everything():
    game, poster, policy, _, _ = make([WALK, WALK_AND_SHOOT])
    report = game.run(2.0, threading.Event())
    assert report.reason == "time is up"
    assert 39 <= report.steps <= 41 and policy.resets == 1
    assert abs(report.rate - 20.0) < 1.0 and report.late == 0
    assert poster.held() == (set(), set())
    assert report.key_steps["w"] == report.steps and report.moves == report.steps // 2 + report.steps % 2
    assert "time is up" in report.summary() and "w 100%" in report.summary()


def test_the_frame_is_the_game_windows_part():
    frame = Frame()
    frame.pixels[100:700, 100:900] = (0, 0, 255, 255)  # BGRA red inside the window, black outside
    game, _, policy, _, _ = make([WALK], frames=lambda: frame)
    game.run(0.2, threading.Event())
    assert (policy.frames[0] == (255, 0, 0)).all()


def test_a_stop_ends_it_at_once():
    stop = threading.Event()
    game, poster, policy, _, _ = make([WALK_AND_SHOOT], on_step=lambda n: n == 5 and stop.set())
    report = game.run(10.0, stop)
    assert report.reason == "stopped" and report.steps == 5  # the answer to step 6 is not applied
    assert poster.held() == (set(), set()) and "left button" in report.released


def test_the_users_mouse_stops_it_before_the_next_action():
    clock_box = {}
    mouse = Mouse()

    def user_moves(n):
        if n == 3:
            mouse.last = clock_box["clock"]()

    game, poster, _, _, clock = make([WALK_AND_SHOOT], on_step=user_moves, user_mouse=mouse)
    clock_box["clock"] = clock
    report = game.run(10.0, threading.Event())
    assert report.reason == "you used the mouse" and report.steps == 3
    assert poster.held() == (set(), set())


def test_mouse_use_before_the_start_does_not_count():
    mouse = Mouse()
    mouse.last = 999.0  # the user clicked the game window to bring it forward, just before
    game, _, _, _, _ = make([WALK], user_mouse=mouse)
    assert game.run(1.0, threading.Event()).reason == "time is up"


def test_the_takeover_signal_stops_it():
    interrupted = threading.Event()
    game, poster, _, _, _ = make([WALK], on_step=lambda n: n == 2 and interrupted.set(), interrupted=interrupted)
    report = game.run(10.0, threading.Event())
    assert report.reason == "you used the mouse" and poster.held() == (set(), set())


def test_a_key_or_esc_from_the_user_stops_it():
    for esc in (False, True):
        clock = {}
        keys = UserKeys(own_pid=1, esc_down=lambda: False, last_key_at=lambda: None)
        keys.clock = lambda: clock["clock"]()
        game, poster, _, _, game_clock = make([WALK], on_step=lambda n, esc=esc: n == 4 and keys.saw_key(esc), keys=keys)
        clock["clock"] = game_clock
        report = game.run(10.0, threading.Event())
        assert report.reason == ("you pressed Esc" if esc else "you pressed a key") and report.steps == 4
        assert poster.held() == (set(), set())


def test_esc_held_on_the_keyboard_stops_it_without_the_tap():
    down = {"esc": False}
    keys = UserKeys(own_pid=1, esc_down=lambda: down["esc"], last_key_at=lambda: None)
    game, poster, _, _, _ = make([WALK], on_step=lambda n: n == 2 and down.update(esc=True), keys=keys)
    assert game.run(10.0, threading.Event()).reason == "you pressed Esc"
    assert poster.held() == (set(), set())


def test_without_the_tap_its_own_presses_are_not_taken_for_the_users():
    keyboard = {"at": None}
    keys = UserKeys(own_pid=1, esc_down=lambda: False, last_key_at=lambda: keyboard["at"])
    assert keys.reason(since=10.0, own_key_at=12.0) is None
    keyboard["at"] = 12.0005  # the keyboard's last press is this process's own (at 12.0)
    assert keys.reason(since=10.0, own_key_at=12.0) is None
    keyboard["at"] = 12.5  # newer than any of its own
    assert keys.reason(since=10.0, own_key_at=12.0) == "you pressed a key"
    keyboard["at"] = 9.0  # before the game started
    assert keys.reason(since=10.0, own_key_at=0.0) is None


def test_no_keyboard_tap_is_tried_without_input_monitoring():
    keys = UserKeys(own_pid=1, esc_down=lambda: False, last_key_at=lambda: None, listen_allowed=lambda: False)
    assert keys.start() is False and keys.thread is None and keys.tap is None  # no permission prompt over the game


def test_another_app_in_front_stops_it():
    holder = {}
    game, poster, _, watch, _ = make([WALK_AND_SHOOT], on_step=lambda n: n == 6 and setattr(holder["w"], "reason",
                                                                                              "Safari came to the front"))
    holder["w"] = watch
    report = game.run(10.0, threading.Event())
    assert report.reason == "Safari came to the front" and report.steps == 6
    assert poster.held() == (set(), set())


def test_the_front_watch():
    class App:
        def __init__(self, name, pid):
            self.name, self.pid = name, pid

    front = {"app": App("Minecraft", 42)}
    watch = FrontWatch(App("Minecraft", 42), lambda: front["app"], lambda: WINDOW)
    watch.check()
    assert watch.reason is None and watch.window == WINDOW
    front["app"] = None  # a moment the system could not say
    watch.check()
    front["app"] = App("OPENDIVE", 7)  # Pip's own panel took the keyboard: the game is still behind it
    watch.check()
    assert watch.reason is None
    front["app"] = App("Safari", 43)
    watch.check()
    assert watch.reason == "Safari came to the front"


def test_an_error_still_releases_everything():
    def broken(n):
        if n == 3:
            raise ConnectionResetError("the policy process went away")

    game, poster, _, _, _ = make([WALK_AND_SHOOT], on_step=broken)
    report = game.run(10.0, threading.Event())
    assert report.reason == "an error" and "ConnectionResetError" in report.error
    assert poster.held() == (set(), set()) and report.steps == 3


def test_no_frames_for_a_second_stops_it():
    game, poster, policy, _, _ = make([WALK], frames=lambda: None)
    report = game.run(10.0, threading.Event())
    assert report.reason == "no frames from the screen capture" and policy.steps == 0
    assert report.seconds < 1.5


def test_the_hard_cap_holds_whatever_is_asked():
    small = Frame(120, 120)  # 6000 steps: a small frame keeps the test quick
    game, poster, _, _, _ = make([WALK], frames=lambda: small)
    report = game.run(10_000.0, threading.Event())
    assert report.reason == "time is up"
    assert game_hand.MAX_SECONDS - 0.1 <= report.seconds <= game_hand.MAX_SECONDS + 0.1
    assert poster.held() == (set(), set())


def test_a_slow_policy_plays_slower_but_never_in_bursts():
    game, poster, policy, _, _ = make([WALK], step_s=0.08)
    report = game.run(2.0, threading.Event())
    assert report.late == report.steps - 1 or report.late == report.steps
    assert 23 <= report.steps <= 26  # one step per 80 ms, none squeezed in to catch up


# ---------------------------------------------------------------- frames, windows, vocabulary


class Reader:
    def __init__(self, frames):
        self.frames = list(frames)
        self.looked: list = []
        self.closed = False

    def next(self, timeout_s):
        assert timeout_s == 0.0  # the newest frame now; never a wait inside the 50 ms tick
        return self.frames.pop(0) if self.frames else None

    def look_at(self, region):
        self.looked.append(region)

    def close(self):
        self.closed = True


def test_frames_come_from_shared_memory_first_then_the_stream():
    shared, streamed = Frame(), Frame()
    reader = Reader([shared])
    calls = {"stream": 0}

    def stream():
        calls["stream"] += 1
        if calls["stream"] > 1:
            raise RuntimeError("capture lost")
        return streamed

    frames = game_hand.Frames(reader, stream)
    assert frames() is shared
    assert frames() is streamed  # shared memory has nothing new written (a still screen)
    assert frames() is None  # the stream failed: a missing frame, not an error
    frames.look_at((100, 128, 900, 700))
    frames.look_at((100, 128, 900, 700))
    assert reader.looked == [(96, 124, 904, 704)]  # once per region, with a margin


def test_the_vision_hands_live_capture_is_used_when_it_runs(monkeypatch):
    frame = Frame()

    class Hand:
        def frame_pixels(self):
            return frame

        def ensure_open(self):
            raise AssertionError("already live: nothing to open")

    reader = Reader([])
    monkeypatch.setattr(game_hand, "_open_reader", lambda display, wait_s: reader)
    with game_hand.frame_source(Hand(), (0.0, 0.0, 1512.0, 982.0)) as frames:
        assert frames() is frame  # no frame in shared memory yet: the hand's own newest frame
    assert reader.closed


def test_prepare_stretches_the_region_to_192_rgb():
    pixels = np.zeros((400, 600, 4), np.uint8)
    pixels[:, :300] = (255, 0, 0, 255)  # BGRA blue on the left
    pixels[:, 300:] = (0, 255, 0, 255)  # green on the right
    left = p2p_frames.prepare(pixels, (0, 0, 300, 400))
    assert left.shape == (192, 192, 3) and (left == (0, 0, 255)).all()
    whole = p2p_frames.prepare(pixels)
    assert (whole[:, :90] == (0, 0, 255)).all() and (whole[:, 102:] == (0, 255, 0)).all()
    assert p2p_frames.crop_box(pixels.shape, (595, 395, 700, 500)) == (0, 0, 600, 400)  # too small: everything


def test_the_game_window_without_its_title_bar():
    windows = [
        {"pid": 9, "layer": 0, "alpha": 1.0, "x": 0, "y": 0, "w": 1512, "h": 982},  # another app in front
        {"pid": 42, "layer": 3, "alpha": 1.0, "x": 0, "y": 0, "w": 300, "h": 300},  # its panel, not a window
        {"pid": 42, "layer": 0, "alpha": 1.0, "x": 200, "y": 100, "w": 800, "h": 600},
    ]
    display = (0.0, 0.0, 1512.0, 982.0)
    assert game_window(42, display, lambda: windows) == (200, 100 + game_hand.TITLE_BAR_PT, 1000, 700)
    full = [{"pid": 42, "layer": 0, "alpha": 1.0, "x": 0, "y": 0, "w": 1512, "h": 982}]
    assert game_window(42, display, lambda: full) == display  # full screen: no title bar to cut
    off = [{"pid": 42, "layer": 0, "alpha": 1.0, "x": 1600, "y": 0, "w": 800, "h": 600}]
    assert game_window(42, display, lambda: off) is None  # on another display


def test_the_vocabulary():
    action = vocab.indices_to_action([11, 1, 0, 11, 1, 0, 21, 0], approach="mean")
    assert action.keys == ["Space", "w"] and action.mouse_buttons == ["0"]
    assert (action.mouse_dx, action.mouse_dy) == (322, -151)
    rng = np.random.default_rng(0)
    for bin_idx in range(1, vocab.N_DX - 1):
        lb, ub = vocab._bounds(vocab.MOUSE_X_BIN_EDGES[bin_idx - 1], vocab.MOUSE_X_BIN_EDGES[bin_idx])
        for _ in range(20):
            value = vocab.bin_to_pixels(bin_idx, vocab.MOUSE_X_BIN_EDGES, vocab.MOUSE_X_STD, rng=rng)
            assert min(lb, ub) - 0.5 <= value <= max(lb, ub) + 0.5


# ---------------------------------------------------------------- the policy process's socket


class FakeRunnerPolicy:
    def __init__(self) -> None:
        self.info = {"model": "fake", "device": "cpu", "dtype": "fp32", "hz": 20.0}
        self.instruction = False
        self.resets = 0
        self.seen: list[np.ndarray] = []

    def reset(self, instruction):
        self.resets += 1

    def step(self, frame):
        self.seen.append(frame.copy())
        return {"keys": ["w"], "buttons": ["0"], "dx": 5, "dy": -1, "indices": [11, 0, 0, 0, 1, 0, 13, 7]}


def test_the_policy_socket_round_trip():
    folder = Path(tempfile.mkdtemp(prefix="odgh"))
    path = folder / "p.sock"
    policy = FakeRunnerPolicy()
    ready = threading.Event()
    done = {}
    thread = threading.Thread(target=lambda: done.update(code=server.serve(policy, path, 0.5, ready.set)), daemon=True)
    thread.start()
    assert ready.wait(5)
    client = game_hand.PolicyClient(path)
    info = client.connect()
    assert info["model"] == "fake" and info["instruction"] is False
    client.reset()
    frame = np.full((192, 192, 3), 7, np.uint8)
    action = client.step(frame)
    assert action.keys == frozenset({"w"}) and action.buttons == frozenset({"0"}) and (action.dx, action.dy) == (5, -1)
    assert (policy.seen[0] == 7).all() and policy.resets == 1
    result = client.bench(5)
    assert result["steps"] == 5 and result["median_ms"] >= 0
    with pytest.raises(protocol.ProtocolError, match="192x192x3"):
        protocol.request(client.sock, {"op": "step"}, b"short")
    with pytest.raises(protocol.ProtocolError, match="unknown op"):
        protocol.request(client.sock, {"op": "dance"})
    assert client.step(frame).dx == 5  # still serving after the errors
    client.close()
    thread.join(5)
    assert done.get("code") == 0 and not path.exists()  # idle exit removes its socket


def test_a_second_policy_process_does_not_take_over_a_live_socket():
    folder = Path(tempfile.mkdtemp(prefix="odgh"))
    path = folder / "p.sock"
    ready = threading.Event()
    thread = threading.Thread(target=lambda: server.serve(FakeRunnerPolicy(), path, 1.0, ready.set), daemon=True)
    thread.start()
    assert ready.wait(5)
    assert server.answering(path)
    assert server.serve(FakeRunnerPolicy(), path, 0.1) == 1
    thread.join(5)


def test_connect_says_how_to_get_the_weights(monkeypatch):
    monkeypatch.setattr(p2p, "WEIGHTS", Path(tempfile.mkdtemp()) / "none.safetensors")
    with pytest.raises(game_hand.GameHandUnavailable, match="game-hand-weights"):
        game_hand.connect(Path(tempfile.mkdtemp(prefix="odgh")) / "p.sock")


def test_the_policy_process_runs_outside_the_harness_environment(monkeypatch):
    monkeypatch.setenv("VIRTUAL_ENV", "/somewhere/harness/.venv")
    monkeypatch.setattr(game_hand.shutil, "which", lambda name: "/usr/local/bin/uv")
    command = game_hand.server_command("--bench", "3")
    assert command[:3] == ["/usr/local/bin/uv", "run", "--no-project"]
    for package in p2p.PACKAGES:
        assert command[command.index(package) - 1] == "--with"
    assert command[-5:] == ["python", "-m", "opendive.p2p.server", "--bench", "3"]
    env = game_hand.server_env()
    assert "VIRTUAL_ENV" not in env and env["PYTHONPATH"] == str(p2p.import_root())
    assert (p2p.import_root() / "opendive" / "p2p" / "server.py").exists()


# ---------------------------------------------------------------- the plan step


def test_the_game_step_in_a_plan():
    from opendive.plan import parse_line

    item = parse_line('{"do":"game","seconds":500,"goal":"chop a tree"}')
    assert item.kind == "game" and item.args == {"goal": "chop a tree", "seconds": 120.0}
    assert item.label == "Game hand: chop a tree"
    bare = parse_line('{"do":"game"}')
    assert bare.args == {"goal": "", "seconds": 60.0} and bare.label == "Game hand for 60 s"


def test_the_game_step_needs_the_real_desktop():
    with pytest.raises(game_hand.GameHandUnavailable, match="real desktop"):
        game_hand.play(5, threading.Event(), desktop=object())


async def test_the_executor_runs_the_game_hand_and_reports(monkeypatch):
    from opendive.config import Settings
    from opendive.events import EventBus
    from opendive.executor import Executor, StepFailed
    from opendive.plan import Action as PlanAction

    calls = {}

    def fake_play(seconds, stop, **kwargs):
        calls.update(seconds=seconds, **kwargs)
        report = game_hand.Report(seconds=seconds, steps=int(seconds * 20), reason="time is up", app="Minecraft")
        report.key_steps.update({"w": report.steps})
        return report

    async def confirm(*args):
        return True

    settings = replace(Settings(), dexter_url=None, vision=False)
    executor = Executor(settings, object(), None, EventBus(), confirm)
    monkeypatch.setattr(game_hand, "play", fake_play)
    result = await executor.run(PlanAction("game", {"goal": "", "seconds": 3.0}), None)
    assert result.ok and "60 steps" in result.detail and "w 100%" in result.detail
    assert calls["seconds"] == 3.0 and calls["interrupted"] is None  # no mouse watch, no takeover signal

    def unavailable(*args, **kwargs):
        raise game_hand.GameHandUnavailable("the game hand's weights are not at ...")

    monkeypatch.setattr(game_hand, "play", unavailable)
    with pytest.raises(StepFailed, match="weights"):
        await executor.do_game({"goal": "", "seconds": 3.0})

    monkeypatch.setattr(game_hand, "play", lambda *a, **k: game_hand.Report(reason="you used the mouse"))
    with pytest.raises(StepFailed, match="did not play: you used the mouse"):
        await executor.do_game({"goal": "", "seconds": 3.0})


def test_a_browser_game_is_played_on_the_page_only():
    display = (0.0, 0.0, 1512.0, 982.0)
    browser = [{"pid": 42, "owner": "Safari", "layer": 0, "alpha": 1.0, "x": 0.0, "y": 0.0, "w": 1512.0, "h": 982.0}]
    page = lambda pid: (0.0, 88.0, 1512.0, 982.0)  # noqa: E731 - under the tabs and the address bar
    assert game_window(42, display, lambda: browser, page=page) == (0.0, 88.0, 1512.0, 982.0)
    assert game_window(42, display, lambda: browser, page=lambda pid: None) == display  # not a browser
    tiny = lambda pid: (10.0, 10.0, 40.0, 40.0)  # noqa: E731 - a stray web view is not the game
    assert game_window(42, display, lambda: browser, page=tiny) == display


def test_the_keyboard_tap_is_never_switched_back_on_once_stopped():
    import Quartz as Q

    from opendive.game_hand import UserKeys

    keys = UserKeys(listen_allowed=lambda: False)
    assert keys.tap is None  # stopped (or never started): these must not reach macOS with a NULL tap
    assert keys._seen(None, Q.kCGEventTapDisabledByUserInput, None, None) is None
    assert keys._seen(None, Q.kCGEventTapDisabledByTimeout, None, None) is None
