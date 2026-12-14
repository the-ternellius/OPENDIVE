import pytest

from opendive.addressing import Verdict, judge, strip_name


@pytest.mark.parametrize(
    ("said", "verdict"),
    [
        # the lines from the Skydive stream recordings
        ("Yeah chat do you guys do you guys want me to keep going with skydive or do you want me to?", Verdict.NOT_FOR_ME),
        ("Do you want me to keep going with skydive or do you want me to check out only up guys?", Verdict.NOT_FOR_ME),
        ("Am I the only one that's not getting this?", Verdict.ASK_PLANNER),
        ("Maybe yeah, find only up and close that out", Verdict.ASK_PLANNER),
        ("Open up the paint tool tab again. And then clear out ironman.", Verdict.ASK_PLANNER),
        # explicit address
        ("Pip, open Safari", Verdict.FOR_ME),
        ("пип открой телеграм", Verdict.FOR_ME),
        ("ребята, как вам схема?", Verdict.NOT_FOR_ME),
        ("чат, что думаете", Verdict.NOT_FOR_ME),
        ("ну да", Verdict.NOT_FOR_ME),
        ("стоп", Verdict.STOP),
        ("Pip, stop", Verdict.STOP),
        ("подожди", Verdict.STOP),
    ],
)
def test_judge(said, verdict):
    assert judge(said) is verdict


def test_strip_name():
    assert strip_name("Pip, open Safari") == "open Safari"
    assert strip_name("эй пип: открой почту") == "открой почту"
    assert strip_name("open Safari") == "open Safari"
