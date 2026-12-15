"""After a step the executor waits until the screen stops changing, at most the pace's limit."""

import asyncio
import io
import time

from PIL import Image

from opendive import executor as ex


def _jpeg(shade: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (256, 166), (shade, shade, shade)).save(out, format="JPEG")
    return out.getvalue()


class Hand:
    def __init__(self, shades):
        self.shades = list(shades)
        self.calls = 0

    def frame_jpeg(self, max_side=1280, quality=60):
        shade = self.shades[min(self.calls, len(self.shades) - 1)]
        self.calls += 1
        return _jpeg(shade)


class Stub:
    def __init__(self, hand):
        from opendive.config import ActionSpeed

        self.hand = hand
        self.stopped = asyncio.Event()
        self.settings = type("Settings", (), {"action_speed": ActionSpeed.BALANCED})()


def _settle(hand, longest):
    stub = Stub(hand)

    async def main():
        started = time.monotonic()
        await ex.Executor._settle(stub, longest)
        return time.monotonic() - started

    return asyncio.run(main())


def test_a_still_screen_settles_after_two_frames():
    hand = Hand([128])
    took = _settle(hand, 1.0)
    assert hand.calls == 2 and took < 0.3


def test_a_changing_screen_is_waited_for_until_it_stops():
    hand = Hand([0, 60, 120, 180, 180])
    _settle(hand, 2.0)
    assert hand.calls == 5


def test_the_wait_never_exceeds_the_limit():
    hand = Hand(list(range(0, 250, 10)))  # keeps changing
    took = _settle(hand, 0.25)
    assert took < 0.45


def test_without_a_live_stream_it_is_a_short_fixed_pause():
    took = _settle(None, 1.0)
    assert 0.05 < took < 0.3
