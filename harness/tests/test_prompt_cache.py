"""The planner's prompt is laid out so the session so far and the current screen are a cached prefix."""

import io

from PIL import Image, ImageDraw

from opendive import context as screen
from opendive.config import Settings
from opendive.memory import SessionMemory, TaskRecord
from opendive.planner import AnthropicPlanner, Turn
from opendive.prompts import task_parts


def _planner() -> AnthropicPlanner:
    return AnthropicPlanner(Settings.from_env())


def _jpeg(cursor_at: int | None = None, text: str = "") -> bytes:
    image = Image.new("RGB", (1280, 830), (240, 240, 240))
    draw = ImageDraw.Draw(image)
    draw.rectangle((100, 100, 600, 400), fill=(30, 60, 200))
    if text:
        draw.rectangle((700, 500, 1200, 700), fill=(10, 10, 10))
    if cursor_at is not None:
        draw.polygon([(cursor_at, 300), (cursor_at, 318), (cursor_at + 12, 312)], fill=(0, 0, 0))
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=70)
    return out.getvalue()


def _cached_blocks(messages):
    return [block for m in messages if isinstance(m["content"], list) for block in m["content"]
            if "cache_control" in block]  # fmt: skip


def test_the_request_is_the_only_part_after_the_cached_prefix():
    head, tail = task_parts("open notes", "## Screen\nFrontmost app: Finder", memory="## Long-term memory\n- x",
                            live="Mouse at: 1,2")  # fmt: skip
    history = [Turn("user", "## User request\nearlier"), Turn("assistant", '{"done":"ok"}')]
    first = Turn("user", head + tail, b"\xff\xd8jpeg", head=len(head))
    messages = _planner().messages([*history, first])
    last = messages[-1]["content"]
    assert [b["type"] for b in last] == ["text", "image", "text"]
    assert "cache_control" in last[0] and "cache_control" in last[1] and "cache_control" not in last[2]
    assert last[0]["text"].startswith("## Long-term memory") and "Frontmost app" in last[0]["text"]
    assert last[2]["text"].startswith("Mouse at") and last[2]["text"].endswith("open notes")
    assert "cache_control" in messages[-2]["content"][-1]  # the session so far ends with a breakpoint
    assert len(_cached_blocks(messages)) == 3  # + the system prompt = 4, the API's maximum


def test_a_turn_without_a_head_keeps_the_image_first_and_raw_content_is_not_modified():
    raw = [{"type": "text", "text": '{"done":"ok"}'}]
    turns = [Turn("user", "a"), Turn("assistant", "x", raw=raw), Turn("user", "results", b"\xff\xd8jpeg")]
    messages = _planner().messages(turns)
    assert [b["type"] for b in messages[-1]["content"]] == ["image", "text"]
    assert "cache_control" in messages[1]["content"][-1] and "cache_control" not in raw[0]


def test_the_same_screen_is_recognised_through_a_moved_cursor_but_not_a_new_window():
    def ctx(image, digest="## Screen\nFrontmost app: Notes"):
        return screen.ScreenContext(digest + "\nMouse at: 1,1", image, stable_len=len(digest) + 1)

    base = ctx(_jpeg())
    assert screen.same_screen(base, ctx(_jpeg()))
    assert screen.same_screen(base, ctx(_jpeg(cursor_at=900)))  # only the drawn cursor moved
    assert not screen.same_screen(base, ctx(_jpeg(text="new")))  # something appeared
    assert not screen.same_screen(base, ctx(_jpeg(), "## Screen\nFrontmost app: Mail"))
    reused = screen.reuse(base, ctx(_jpeg(cursor_at=900)))
    assert reused.image == base.image and reused.stable == base.stable


def test_the_session_log_grows_in_blocks_so_the_prefix_stays_put():
    memory = SessionMemory()
    firsts = []
    for index in range(25):
        memory.add(TaskRecord(f"task {index}", [Turn("user", f"## User request\ntask {index}")], "ok"))
        firsts.append(memory.history()[0].text)
    assert "task 0" in firsts[11] and "task 9" in firsts[11] and "task 10" not in firsts[11]
    assert len(set(firsts[11:])) == 1  # once ten earlier tasks fill the first block, it never changes again
    assert memory.history()[-1].text == '{"done":"ok"}' and "task 24" in memory.history()[-2].text  # newest as it went