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
    cache.note_step("Click OK", (0.55, 0.52))
    assert cache.fresh_enough()
    cache.note_step("Click OK", (0.95, 0.1))  # the cursor jumped across the screen
    assert not cache.fresh_enough()
    cache.note_step("Click Cancel", (0.5, 0.5))  # another instruction
    assert not cache.fresh_enough()
    cache.note_step("Click OK", (0.5, 0.5))
    cache.reused = fast.MAX_REUSE
    assert not cache.fresh_enough()
