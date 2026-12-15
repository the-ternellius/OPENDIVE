import io
import threading

from PIL import Image

from opendive import realtime
from opendive.realtime import Act, Actuator, Loop, Script


class FakeInput:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    def has_key(self, key: str) -> bool:
        return key in {"w", "a", "s", "d", "space", "shift"}

    def key(self, key: str, down: bool) -> None:
        self.events.append(("key", key, down))

    def button(self, button: str, down: bool) -> None:
        self.events.append(("button", button, down))

    def move(self, dx: float, dy: float, held: set[str]) -> None:
        self.events.append(("move", dx, dy, frozenset(held)))


def test_actuator_sends_only_changes():
    fake = FakeInput()
    actuator = Actuator(fake)
    actuator.apply(Act.of(["w"]))
    actuator.apply(Act.of(["w", "space"]))
    actuator.apply(Act.of(["w", "space"]))
    actuator.apply(Act.of(["space"]))
    assert fake.events == [("key", "w", True), ("key", "space", True), ("key", "w", False)]


def test_actuator_buttons_moves_and_release():
    fake = FakeInput()
    actuator = Actuator(fake)
    actuator.apply(Act.of(["w"], ["left"], dx=5, dy=-2))
    actuator.release_all()
    assert fake.events == [
        ("key", "w", True),
        ("button", "left", True),
        ("move", 5.0, -2.0, frozenset({"left"})),
        ("key", "w", False),
        ("button", "left", False),
    ]
    assert actuator.keys == set() and actuator.buttons == set()


def test_actuator_skips_unknown_keys():
    fake = FakeInput()
    actuator = Actuator(fake)
    actuator.apply(Act.of(["w", "f13"]))
    actuator.apply(Act())
    assert fake.events == [("key", "w", True), ("key", "w", False)]
    assert actuator.unknown == {"f13"}


def _jpeg(color=(10, 200, 30), size=(320, 200)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="JPEG")
    return buffer.getvalue()


def test_decode_frame_crops_and_resizes():
    frame = realtime.decode_frame(_jpeg(), (0.25, 0.0, 0.5, 1.0), (192, 192))
    assert frame.shape == (192, 192, 3)
    assert abs(int(frame[96, 96, 1]) - 200) < 10


def test_loop_runs_script_and_releases_everything():
    fake = FakeInput()
    jpeg = _jpeg()
    acts = [Act.of(["w"])] * 3 + [Act.of(["w", "space"], dx=4)]
    loop = Loop(lambda: jpeg, Script(acts), Actuator(fake), hz=200)
    stats = loop.run(len(acts) / 200 + 0.005, None, threading.Event())
    assert stats.ticks >= len(acts)
    assert ("key", "space", True) in fake.events and ("move", 4.0, 0.0, frozenset()) in fake.events
    downs = {e[1] for e in fake.events if e[0] == "key" and e[2]}
    ups = {e[1] for e in fake.events if e[0] == "key" and not e[2]}
    assert downs == ups == {"w", "space"}


def test_loop_stops_on_event():
    fake = FakeInput()
    stop = threading.Event()
    stop.set()
    stats = Loop(lambda: _jpeg(), Script([Act.of(["w"])]), Actuator(fake), hz=20).run(5.0, None, stop)
    assert stats.ticks == 0 and fake.events == []
