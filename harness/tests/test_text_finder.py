"""Pressing and waiting for labels read on screen (opendive/text_finder.py) when the accessibility tree lacks them.

These run macOS's text recognition on rendered images: no screen is read and nothing is clicked for real."""

import time

import numpy as np
import pytest

from opendive import executor as executor_module
from opendive import text_finder
from opendive.reflex import Frame

FONT = "/System/Library/Fonts/Supplemental/Arial.ttf"


def screen_with(labels: dict[tuple[int, int], str], size=(1512, 982)) -> Frame:
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.truetype(FONT, 13)
    width, height = size
    image = Image.new("RGB", size, (40, 40, 44))
    draw = ImageDraw.Draw(image)
    for (x, y), text in labels.items():
        draw.text((x, y), text, fill=(235, 235, 235), font=font)
    bgra = np.zeros((height, width, 4), np.uint8)
    bgra[..., :3] = np.array(image)[..., ::-1]
    bgra[..., 3] = 255
    return Frame(bgra, time.monotonic(), 1, (0.0, 0.0, float(width), float(height)))


def test_retina_tiles_keep_both_small_controls_and_cyrillic_seam_label():
    frame = screen_with({(812, 515): "Сохранить", (1300, 805): "Save", (1900, 1150): "Save"}, (2560, 1600))
    lines = text_finder.read(frame.pixels)
    assert len(text_finder.find(lines, "Save")) == 2
    assert len(text_finder.find(lines, "Сохранить")) == 1


def test_play_icon_is_optional_only_next_to_a_label():
    assert text_finder.normalize("▶ Watch the demo") == text_finder.normalize("• Watch the demo")
    assert text_finder.normalize("▶") == "▶"
    assert text_finder.normalize("Next ▶") != text_finder.normalize("Next")


def test_labels_are_found_in_any_language_and_ambiguity_is_kept():
    frame = screen_with({(10, 6): "File   Edit   Render", (600, 300): "Сохранить", (900, 500): "Save",
                         (900, 540): "Save"})
    (match,) = text_finder.find_on_screen(frame, "сохранить")
    assert match.whole_line and abs(match.center[0] - 632) < 25 and abs(match.center[1] - 309) < 8
    (edit,) = text_finder.find_on_screen(frame, "Edit")  # a word inside the menu line
    assert not edit.whole_line and 30 < edit.center[0] < 110
    assert len(text_finder.find_on_screen(frame, "Save")) == 2
    assert text_finder.find_on_screen(frame, "Export") == []
    assert text_finder.find_on_screen(frame, "Edit", whole_line_only=True) == []


class TextHand:
    def __init__(self, frame):
        self.frame, self.pointer_calls = frame, 0

    def ready(self):
        return True

    def frame_pixels(self):
        return self.frame

    def pointer(self, instruction, timeout_s, end, stop, app=None):
        self.pointer_calls += 1
        return True, "clicked by the vision hand"


def executor_with(frame, windows, monkeypatch):
    from test_agent import make

    agent, desktop, *_ = make([])
    executor = agent.executor
    executor.hand = TextHand(frame)
    executor.reset([])
    desktop.front.name = "Blender"
    desktop.find = lambda target, role=None, elements=None: None  # nothing in the accessibility tree
    monkeypatch.setattr(executor_module, "_windows_with_layers", lambda: windows)
    return executor, desktop


BLENDER = {"owner": "Blender", "layer": 0, "alpha": 1.0, "id": 1, "x": 0, "y": 0, "w": 1512, "h": 982}


async def test_press_clicks_a_label_that_only_shows_on_screen(monkeypatch):
    from opendive.plan import Action

    executor, desktop = executor_with(screen_with({(600, 340): "Add Mesh"}), [BLENDER], monkeypatch)
    result = await executor.run(Action("press", {"target": "Add Mesh", "count": 1}), "Blender")
    assert result.ok and "read on screen" in result.detail, result.detail
    clicks = [what for _, what in desktop.log if what.startswith("click")]
    assert clicks and executor.hand.pointer_calls == 0


async def test_an_ambiguous_label_goes_to_the_vision_hand(monkeypatch):
    from opendive.plan import Action

    executor, desktop = executor_with(screen_with({(900, 500): "Save", (900, 540): "Save"}), [BLENDER], monkeypatch)
    result = await executor.run(Action("press", {"target": "Save", "count": 1}), "Blender")
    assert result.ok and executor.hand.pointer_calls == 1 and "read on screen" not in result.detail


async def test_a_label_under_another_apps_window_is_not_clicked(monkeypatch):
    from opendive.plan import Action

    cover = {"owner": "Notes", "layer": 0, "alpha": 1.0, "id": 2, "x": 550, "y": 300, "w": 300, "h": 100}
    executor, desktop = executor_with(screen_with({(600, 340): "Add Mesh"}), [cover, BLENDER], monkeypatch)
    result = await executor.run(Action("press", {"target": "Add Mesh", "count": 1}), "Blender")
    assert executor.hand.pointer_calls == 1 and "read on screen" not in result.detail


async def test_wait_for_sees_a_label_on_screen(monkeypatch):
    from opendive.plan import Action

    executor, desktop = executor_with(screen_with({(700, 400): "Render finished"}), [BLENDER], monkeypatch)
    result = await executor.run(Action("wait_for", {"element": "Render finished", "timeout_s": 2.0}), "Blender")
    assert result.ok, result.detail
    result = await executor.run(Action("wait_for", {"gone": "Render finished", "timeout_s": 0.3}), "Blender")
    assert not result.ok and "still there" in result.detail


def test_text_finder_can_be_turned_off(monkeypatch):
    monkeypatch.setattr(executor_module, "TEXT_FINDER", False)
    executor, _ = executor_with(screen_with({(600, 340): "Add Mesh"}), [BLENDER], monkeypatch)
    assert executor._text_matches("Add Mesh", False) is None


pytestmark = pytest.mark.skipif(not __import__("pathlib").Path(FONT).exists(), reason="no system font to render")


def test_a_label_across_a_tile_edge_is_read_once_and_whole():
    for x, y in ((720, 485), (700, 470), (760, 495), (690, 10)):
        lines = [line.text for line in text_finder.read(screen_with({(x, y): "Across the seam"}).pixels)]
        assert lines == ["Across the seam"], (x, y, lines)


def test_a_window_read_ahead_is_not_read_again_while_it_looks_the_same(monkeypatch):
    import numpy as np

    from opendive import text_finder

    calls = []
    monkeypatch.setattr(text_finder, "read", lambda part: calls.append(1) or [])
    monkeypatch.setattr(text_finder, "_cache", None)
    part = np.zeros((100, 200, 4), np.uint8)
    real = text_finder._real_read_cached  # the real one: conftest stubs _read_cached out
    assert real is not None
    real(part, (0, 0, 200, 100))
    real(part.copy(), (0, 0, 200, 100))
    assert len(calls) == 1  # the same pixels: the reading is reused
    changed = part.copy()
    changed[:, :100] = 255
    real(changed, (0, 0, 200, 100))
    assert len(calls) == 2
