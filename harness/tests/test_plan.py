import pytest

from opendive.plan import Action, Check, Done, LineSplitter, PlanError, Say, Title, parse_line
from opendive.safety import review_reason


def test_splitter_emits_lines_as_soon_as_newlines_arrive():
    splitter = LineSplitter()
    assert splitter.feed('{"do":"open_app",') == []
    assert splitter.feed('"app":"Mail"}\n{"do":') == ['{"do":"open_app","app":"Mail"}']
    assert splitter.feed('"key","keys":["cmd","n"]}') == []
    assert splitter.flush() == ['{"do":"key","keys":["cmd","n"]}']


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ('{"title":"Reply to Anna"}', Title("Reply to Anna")),
        ('{"say":"Opening Mail"}', Say("Opening Mail")),
        ('{"check":"see results"}', Check("see results")),
        ('{"done":"Sent"}', Done("Sent")),
        ("", None),
        ("```json", None),
        ("Sure, here is the plan:", None),
    ],
)
def test_control_lines(line, expected):
    assert parse_line(line) == expected


def test_actions_are_validated_and_labelled():
    item = parse_line('{"do":"press","target":"Send","role":"button","sensitive":true}')
    assert isinstance(item, Action)
    assert item.sensitive
    assert item.args["count"] == 1
    assert item.label == "Click “Send”"
    pointer = parse_line('{"do":"pointer","instruction":"Drag the \\"Price\\" slider to $200","timeout_s":500}')
    assert pointer.args["timeout_s"] == 60.0
    assert pointer.args["end"] == "release"


@pytest.mark.parametrize(
    "line",
    [
        '{"do":"teleport"}',
        '{"do":"open_url","url":"file:///etc/passwd"}',
        '{"do":"key","keys":[]}',
        '{"do":"type","text":""}',
        '{"do":"annotate","shape":"circle"}',
        '{"do":"open_app"',
    ],
)
def test_bad_lines_raise(line):
    with pytest.raises(PlanError):
        parse_line(line)


@pytest.mark.parametrize(
    ("line", "app", "asks"),
    [
        ('{"do":"press","target":"Send"}', "Mail", True),
        ('{"do":"press","target":"Отправить"}', "Telegram", True),
        ('{"do":"pointer","instruction":"Click the \\"Delete\\" button"}', None, True),
        ('{"do":"key","keys":["cmd","enter"]}', "Mail", True),
        ('{"do":"key","keys":["enter"]}', "Telegram", True),
        ('{"do":"key","keys":["enter"]}', "Safari", False),
        ('{"do":"type","text":"hi","enter":true}', "Messages", True),
        ('{"do":"press","target":"Inbox"}', "Mail", False),
        ('{"do":"menu","path":["File","Move to Trash"]}', "Finder", True),
        ('{"do":"open_app","app":"Notes","sensitive":true}', None, True),
    ],
)
def test_review_rules(line, app, asks):
    assert (review_reason(parse_line(line), app) is not None) is asks


def test_window_steps_can_name_just_the_app():
    from opendive.plan import parse_line

    focus = parse_line('{"do":"focus_window","app":"Dia"}')
    assert focus.args == {"title": None, "app": "Dia"}
    arrange = parse_line('{"do":"arrange_window","app":"Dia","position":"right"}')
    assert arrange.args["app"] == "Dia" and arrange.args["title"] is None
