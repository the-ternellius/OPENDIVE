"""OPENDIVE's Dexter-1 speedup: what can be reused, and how the server is started (no model needed)."""

import importlib.util
import sys
from pathlib import Path

from opendive import vla

SEGMENTS = {"TEXT": 0, "STATE": 1, "FOVEA": 2, "HEAD": 4, "FRAME": 5}
FAST = Path(vla.__file__).with_name("dexter_fast.py")


def load_fast():
    spec = importlib.util.spec_from_file_location("dexter_fast_under_test", FAST)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


def test_the_leading_text_and_frame_tokens_are_reusable():
    fast = load_fast()
    row = [0] * 10 + [5] * 486 + [0] * 2 + [2] * 441 + [0, 1] + [4] * 4
    assert fast.reusable_length(row, SEGMENTS) == 498  # up to the fovea, which follows the cursor


def test_nothing_is_reused_without_a_leading_frame():
    fast = load_fast()
    assert fast.reusable_length([0] * 5 + [2] * 10 + [5] * 20, SEGMENTS) == 0
    assert fast.reusable_length([1, 0, 5], SEGMENTS) == 0


def test_the_launcher_does_not_import_opendive():
    # it runs inside the Dexter server's own environment, where OPENDIVE is not installed
    text = FAST.read_text()
    assert "from opendive" not in text and "import opendive" not in text


def test_the_server_starts_through_the_fast_launcher_unless_turned_off(monkeypatch):
    fast_command = vla.server_command("uv", 8767)
    assert fast_command[fast_command.index("--from") + 2:fast_command.index("serve")] == ["python", str(FAST)]
    monkeypatch.setenv("OPENDIVE_DEXTER_FAST", "0")
    stock = vla.server_command("uv", 8767)
    assert "dexter-server" in stock and str(FAST) not in stock
    assert stock[stock.index("serve"):] == fast_command[fast_command.index("serve"):]  # the same server arguments


def test_install_respects_the_off_switch(monkeypatch):
    fast = load_fast()
    monkeypatch.setenv("OPENDIVE_DEXTER_FAST", "0")
    assert fast.install() is False


def test_a_cached_frame_goes_stale_when_the_cursor_jumps_or_the_task_changes():
    fast = load_fast()
    cache = fast.PrefixCache()
    cache.computed_at = fast.time.monotonic()
    cache.computed_task, cache.computed_cursor = "Click OK", (0.5, 0.5)
    cache.note_step("Click OK", (0.95, 0.1))
    assert cache.fresh_enough()  # OPENDIVE's frames leave the cursor out: a jump changes nothing in them
    fast.MAX_CURSOR_MOVE = 0.25  # with the cursor drawn in the frame (OPENDIVE_CURSOR_IN_FRAME=1) ...
    cache.computed_at = fast.time.monotonic()
    cache.computed_task, cache.computed_cursor = "Click OK", (0.5, 0.5)
    cache.note_step("Click OK", (0.55, 0.52))
    assert cache.fresh_enough()
    cache.note_step("Click OK", (0.95, 0.1))  # the cursor jumped across the screen
    assert not cache.fresh_enough()
    cache.note_step("Click Cancel", (0.5, 0.5))  # another instruction
    assert not cache.fresh_enough()
    cache.note_step("Click OK", (0.5, 0.5))
    cache.reused = fast.MAX_REUSE
    assert not cache.fresh_enough()


def _reference_gated_delta(mixed, log_decay, beta, state, hk, dk, hv, dv):
    """The gated-delta recurrence written out step by step in numpy (float64)."""
    import numpy as np

    mixed = np.asarray(mixed, dtype=np.float64)
    batch, length, _ = mixed.shape
    q = mixed[..., : hk * dk].reshape(batch, length, hk, dk)
    k = mixed[..., hk * dk : 2 * hk * dk].reshape(batch, length, hk, dk)
    v = mixed[..., 2 * hk * dk :].reshape(batch, length, hv, dv)
    q = q / np.sqrt((q * q).sum(-1, keepdims=True) + 1e-6) / np.sqrt(dk)
    k = k / np.sqrt((k * k).sum(-1, keepdims=True) + 1e-6)
    s = np.array(state, dtype=np.float64)
    y = np.zeros((batch, length, hv, dv))
    for b in range(batch):
        for h in range(hv):
            g = h // (hv // hk)
            for t in range(length):
                s[b, h] *= np.exp(log_decay[b, t, h])
                delta = (v[b, t, h] - s[b, h] @ k[b, t, g]) * beta[b, t, h]
                s[b, h] += np.outer(delta, k[b, t, g])
                y[b, t, h] = s[b, h] @ q[b, t, g]
    return y, s


def test_the_fused_gated_delta_kernel_matches_the_recurrence():
    import numpy as np
    import pytest

    mx = pytest.importorskip("mlx.core")
    fast = load_fast()
    rng = np.random.default_rng(0)
    hk, dk, hv, dv = 2, 64, 4, 16  # grouped value heads, two lanes' worth of key dimension per lane
    for length in (1, 3, 37):
        mixed = rng.normal(size=(1, length, 2 * hk * dk + hv * dv)).astype(np.float32)
        log_decay = -np.abs(rng.normal(size=(1, length, hv))).astype(np.float32) * 0.3
        beta = (1 / (1 + np.exp(-rng.normal(size=(1, length, hv))))).astype(np.float32)
        state = (rng.normal(size=(1, hv, dv, dk)) * 0.1).astype(np.float32)
        assert fast.fused_delta_fits(hk, dk, hv, dv)
        y, new_state = fast.fused_gated_delta(mx.array(mixed), mx.array(log_decay), mx.array(beta), mx.array(state),
                                              hk, dk, hv, dv)  # fmt: skip
        ref_y, ref_state = _reference_gated_delta(mixed, log_decay, beta, state, hk, dk, hv, dv)
        assert np.abs(np.array(y) - ref_y).max() <= 1e-4 * np.abs(ref_y).max()
        assert np.abs(np.array(new_state) - ref_state).max() <= 1e-4 * np.abs(ref_state).max()


def test_the_fused_kernel_has_an_off_switch_and_layout_limits(monkeypatch):
    fast = load_fast()
    assert fast.fused_delta_fits(16, 128, 16, 128)
    assert not fast.fused_delta_fits(16, 100, 16, 128)  # the key dimension must split over 32 lanes
    assert not fast.fused_delta_fits(16, 128, 24, 128)  # value heads must group over key heads
    monkeypatch.setenv("OPENDIVE_DEXTER_FUSED_DELTA", "0")
    assert not load_fast().fused_delta_fits(16, 128, 16, 128)


def test_without_a_neural_engine_model_frames_stay_on_mlx(tmp_path):
    fast = load_fast()
    ane = fast.AneFrames(folder=str(tmp_path), enabled=True)  # no bridge, no models: nothing loads

    class Image:
        height, width, patches = 36, 54, None

    assert ane.models == {} and ane.encode(Image(), None) is None


def test_a_small_change_away_from_the_cursor_is_a_new_screen():
    import numpy as np

    fast = load_fast()
    height, width = 36, 54

    class Frame:
        def __init__(self, patches):
            self.patches, self.height, self.width = patches, height, width

    def index_of(row, col):  # inverse of patch_position
        group = (row // 2) * (width // 2) + col // 2
        return group * 4 + (row % 2) * 2 + col % 2

    assert all(fast.patch_position(index_of(r, c), height, width) == (r, c) for r in range(height) for c in range(width))
    base = np.zeros((height * width, 4), dtype=np.float32)
    cache = fast.PrefixCache()
    cache.frame_patches = base.copy()
    cache.computed_at = fast.time.monotonic()
    cache.computed_task = cache.task = "Click the blue square"
    cache.cursor = cache.computed_cursor = (0.5, 0.5)  # the cursor sits at row 18, column 27
    near = base.copy()
    near[[index_of(18, 27), index_of(19, 28)]] = 1.0  # the drawn cursor
    assert cache.same_frame(Frame(near))
    far = base.copy()
    far[[index_of(3, 4), index_of(3, 5), index_of(4, 4)]] = 1.0  # a small square that appeared elsewhere
    assert not cache.same_frame(Frame(far))


def test_a_ticking_counter_away_from_the_aim_keeps_the_frame_but_a_jumped_target_does_not():
    import numpy as np

    fast = load_fast()
    height, width = 36, 54

    class Frame:
        def __init__(self, patches):
            self.patches, self.height, self.width = patches, height, width

    def index_of(row, col):
        group = (row // 2) * (width // 2) + col // 2
        return group * 4 + (row % 2) * 2 + col % 2

    base = np.zeros((height * width, 4), dtype=np.float32)
    cache = fast.PrefixCache()
    cache.frame_patches = base.copy()
    cache.computed_at = fast.time.monotonic()
    cache.computed_task = cache.task = "Click the blue square"
    cache.cursor = cache.computed_cursor = (0.1, 0.9)  # row 32, column 5
    cache.note_target("Click the blue square", (0.5, 0.5))  # heading for the square at row 18, column 27
    counter = base.copy()
    counter[[index_of(33, 40), index_of(33, 41)]] = 1.0  # "Clicks / min" ticking, far from cursor and square
    assert cache.same_frame(Frame(counter)) and cache.same_frame(Frame(counter))
    assert not cache.same_frame(Frame(counter))  # only MAX_FAR_REUSE steps in a row
    cache.far_reuse = 0
    jumped = counter.copy()
    jumped[[index_of(18, 27), index_of(18, 28)]] = 1.0  # the square left the place the hand was heading for
    assert not cache.same_frame(Frame(jumped))
    cache.note_target("Click something else", (0.5, 0.5))  # an aim from another instruction protects nothing
    cache.cursor = cache.computed_cursor = None
    assert not cache.same_frame(Frame(counter))
