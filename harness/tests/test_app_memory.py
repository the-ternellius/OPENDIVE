"""What worked in each app is remembered, and every hint is checked against the current screen."""

from opendive.memory import AppMemory, TaskRecord
from opendive.planner import Turn

SCREEN = 'Frontmost app: Notes\nMenu bar: Notes, File, Edit\n## Elements\nbutton "New Note" [10,10]'


def _record(succeeded=True) -> TaskRecord:
    return TaskRecord(
        "export this note as PDF",
        [
            Turn("user", "## Screen\n...\n## User request\nexport this note as PDF"),
            Turn("assistant", '{"title":"Export"}\n{"do":"press","target":"Export"}\n{"check":"see"}'),
            Turn("user", '## Results so far\n- Click “Export”: FAILED - no element "Export"\n\n## Screen\n...'),
            Turn("assistant", '{"do":"menu","path":["File","Export as PDF…"]}\n{"do":"key","keys":["enter"]}\n{"done":"ok"}'),
        ],
        "Exported",
        apps=["Notes"],
        succeeded=succeeded,
    )


def test_a_successful_task_teaches_a_recipe_and_a_lesson(tmp_path):
    memory = AppMemory(tmp_path / "apps.json")
    assert memory.learn(_record())
    notes = memory.load()["Notes"]
    assert notes["recipes"][0]["steps"] == ['{"do":"menu","path":["File","Export as PDF…"]}', '{"do":"key","keys":["enter"]}']
    assert "FAILED" in notes["lessons"][0]["failed"] and notes["lessons"][0]["instead"][0].startswith('{"do":"menu"')


def test_nothing_is_learned_from_a_failed_task_and_repeats_replace_old_recipes(tmp_path):
    memory = AppMemory(tmp_path / "apps.json")
    assert not memory.learn(_record(succeeded=False)) and memory.load() == {}
    memory.learn(_record())
    memory.learn(_record())
    assert len(memory.load()["Notes"]["recipes"]) == 1


def test_hints_say_whether_what_they_need_is_on_screen_now(tmp_path):
    memory = AppMemory(tmp_path / "apps.json")
    memory.learn(_record())
    block = memory.block(["Notes", None], SCREEN)
    assert block.startswith("## Memory for Notes") and "a hint, not a fact" in block
    assert "[menu 'File' is on screen now]" in block
    gone = memory.block(["Notes"], "Frontmost app: Notes\nMenu bar: Notes, Edit")
    assert "[menu 'File' NOT on screen now]" in gone
    assert memory.block(["Safari"], SCREEN) == ""
