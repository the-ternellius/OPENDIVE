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


def test_the_default_name_is_peep_and_old_spellings_still_count():
    from opendive import persona, prompts

    persona.set_name(None)
    assert persona.name() == "Peep"
    for text in ["Peep, open Safari", "Пип, открой Сафари", "pip open safari"]:
        assert judge(text) is Verdict.FOR_ME, text
    assert strip_name("Peep, open Safari") == "open Safari"
    assert "The user calls you Peep;" in prompts.system_prompt()


def test_a_name_the_user_picks_is_the_one_that_counts():
    from opendive import persona, prompts

    try:
        assert persona.set_name("  Nova  ") is True
        assert persona.name() == "Nova"
        assert judge("Nova, open Safari") is Verdict.FOR_ME
        assert judge("pip open safari") is Verdict.ASK_PLANNER  # the old name is just a word now
        assert strip_name("Nova: open Safari") == "open Safari"
        assert "The user calls you Nova;" in prompts.system_prompt()
        assert persona.set_name("Nova") is False
    finally:
        persona.set_name(None)
