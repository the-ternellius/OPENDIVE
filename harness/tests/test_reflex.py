import time

import numpy as np

from opendive import reflex


def board(square_at=None, extra=None):
    """A BGRA frame like the click test: a dark grid, a blue square of 43 px in one cell."""
    frame = np.zeros((982, 1512, 4), dtype=np.uint8)
    frame[..., :3] = (40, 24, 20)  # BGR: a dark navy page
    frame[::46, 400:1000, :3] = 70  # grid lines
    frame[:, 400:1000:46, :3] = 70
    for x, y in [p for p in (square_at, extra) if p]:
        frame[y - 21:y + 22, x - 21:x + 22, :3] = (250, 140, 60)  # BGR of a bright blue
    return frame


def test_a_learned_square_is_found_again_where_it_jumped():
    target = reflex.learn(board((600, 300)), 603, 296)  # the press was a little off its centre
    assert target is not None and target.flat and 43 <= target.width <= 52
    match = reflex.find(board((830, 610)), target)
    assert reflex.sure(match)
    assert abs(match.x - 830) <= 4 and abs(match.y - 610) <= 4


def test_two_places_that_look_alike_are_not_sure():
    target = reflex.learn(board((600, 300)), 600, 300)
    match = reflex.find(board((830, 610), extra=(500, 200)), target)
    assert not reflex.sure(match)


def test_nothing_like_it_is_not_sure():
    target = reflex.learn(board((600, 300)), 600, 300)
    assert not reflex.sure(reflex.find(board(), target))


def test_a_search_can_be_kept_inside_a_window():
    target = reflex.learn(board((600, 300)), 600, 300)
    match = reflex.find(board((830, 610)), target, region=(0, 0, 700, 982))  # the square is outside the region
    assert not reflex.sure(match)


def test_textured_targets_get_a_fixed_box():
    rng = np.random.default_rng(1)
    frame = rng.integers(0, 255, (982, 1512, 4), dtype=np.uint8)
    target = reflex.learn(frame, 700, 500)
    assert target is not None and not target.flat and target.width == reflex.FIXED_SIDE
    match = reflex.find(frame, target)
    assert reflex.sure(match) and abs(match.x - 700) <= 4 and abs(match.y - 500) <= 4


def test_finding_is_fast_enough_for_a_reflex():
    target = reflex.learn(board((600, 300)), 600, 300)
    frame = board((830, 610))
    reflex.find(frame, target)
    started = time.perf_counter()
    for _ in range(5):
        reflex.find(frame, target, region=(0, 0, 1512, 900))
    took_ms = (time.perf_counter() - started) / 5 * 1000
    assert took_ms < 40, took_ms


def test_a_change_at_the_clicked_place_is_seen():
    before, after = board((600, 300)), board((830, 610))
    assert reflex.changed_at(before, after, 600, 300, 43, 43)
    assert not reflex.changed_at(before, board((600, 300)), 600, 300, 43, 43)


class Page:
    """A click test in memory: the square jumps to the next cell when a click lands on it."""

    def __init__(self, spots):
        self.spots, self.index, self.number, self.hits, self.misses = spots, 0, 1, 0, 0

    def frame(self):
        return reflex.Frame(board(self.spots[self.index % len(self.spots)]), 0.0, self.number, (0, 0, 1512, 982))

    def click(self, x, y):
        sx, sy = self.spots[self.index % len(self.spots)]
        if abs(x - sx) <= 21 and abs(y - sy) <= 21:
            self.hits += 1
            self.index += 1
        else:
            self.misses += 1
        self.number += 1


def test_the_reflex_follows_a_jumping_square_and_never_misses():
    page = Page([(600, 300), (830, 610), (450, 120), (980, 820), (700, 450)] * 4)
    start = page.frame()
    target = reflex.learn(start.pixels, 600, 300)
    page.click(600, 300)  # the vision hand's own click
    frames = iter(range(10_000))

    def frames_source():
        next(frames)
        return page.frame()

    clicks, why = reflex.run(frames_source, page.click, target, start, time.monotonic() + 1, lambda: None)
    assert page.misses == 0 and page.hits == 1 + len(clicks) and len(clicks) >= 20
    assert why in ("time to look again", "time is up")


def test_a_click_the_guard_refuses_ends_the_reflex():
    page = Page([(600, 300), (830, 610)])
    start = page.frame()
    target = reflex.learn(start.pixels, 600, 300)
    page.click(600, 300)

    def refuse(x, y):
        raise reflex.Refused("the click would land in Dock, outside Safari")

    clicks, why = reflex.run(page.frame, refuse, target, start, time.monotonic() + 5, lambda: None)
    assert clicks == [] and "Dock" in why


def test_a_bigger_area_of_the_same_color_is_not_the_element():
    target = reflex.learn(board((600, 300)), 600, 300)
    frame = board()
    frame[500:700, 1100:1400, :3] = (250, 140, 60)  # a big banner of the square's blue, and no square
    match = reflex.find(frame, target)
    assert not (reflex.sure(match) and reflex.same_element(frame, match, target))


def test_native_search_matches_numpy():
    from opendive import reflex

    if reflex.native_search() is None:
        import pytest

        pytest.skip("no developer tools to build the C search")
    rng = np.random.default_rng(7)
    for trial in range(30):
        frame = rng.integers(0, 256, (300, 420, 4), dtype=np.uint8)
        frame[..., :3] //= 4  # a dark, noisy background
        side = int(rng.integers(20, 70))
        x0, y0 = int(rng.integers(0, 420 - side)), int(rng.integers(0, 300 - side))
        color = rng.integers(80, 256, 3, dtype=np.uint8)
        frame[y0:y0 + side, x0:x0 + side, :3] = color
        target = reflex.learn(frame, x0 + side / 2, y0 + side / 2)
        assert target is not None and target.flat
        moved = rng.integers(0, 256, (300, 420, 4), dtype=np.uint8)
        moved[..., :3] //= 4
        x1, y1 = int(rng.integers(0, 420 - side)), int(rng.integers(0, 300 - side))
        moved[y1:y1 + side, x1:x1 + side, :3] = color
        region = (0, 0, 420, 300) if trial % 2 else (10, 5, 400, 290)
        s = target.scale
        left, top, right, bottom = region
        native = reflex.search_sampled(moved[top:bottom:s, left:right:s], target, left, top)
        numpy = reflex.match_coarse(reflex.rgb(moved[top:bottom:s, left:right:s]).astype(np.float32), target, left,
                                    top)  # fmt: skip
        assert abs(native.x - numpy.x) <= s and abs(native.y - numpy.y) <= s  # equal, or a tie one cell apart
        assert abs(native.rmse - numpy.rmse) < 0.01
        assert abs(native.second - numpy.second) < 0.01 or native.second == numpy.second
        assert reflex.sure(native) == reflex.sure(numpy)
