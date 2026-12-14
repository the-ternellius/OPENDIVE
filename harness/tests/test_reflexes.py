import pytest

from opendive.reflexes import match


@pytest.mark.parametrize(
    ("said", "kind", "value"),
    [
        ("открой телеграм", "open_app", "Telegram"),
        ("Открой Telegram.", "open_app", "Telegram"),
        ("open Safari", "open_app", "Safari"),
        ("пожалуйста, запусти хром", "open_app", "Google Chrome"),
        ("launch Xcode", "open_app", "Xcode"),
        ("открой github.com", "open_url", "https://github.com"),
        ("go to news.ycombinator.com", "open_url", "https://news.ycombinator.com"),
        ("найди погоду в Москве", "open_url", "https://www.google.com/search?q=%D0%BF%D0%BE%D0%B3%D0%BE%D0%B4%D1%83+%D0%B2+%D0%9C%D0%BE%D1%81%D0%BA%D0%B2%D0%B5"),
        ("search for best pizza", "open_url", "https://www.google.com/search?q=best+pizza"),
        ("прокрути вниз", "scroll", "down"),
    ],
)
def test_reflexes(said, kind, value):
    reflex = match(said)
    assert reflex is not None
    assert reflex.action.kind == kind
    assert value in reflex.action.args.values()


@pytest.mark.parametrize(
    "said",
    [
        "открой телеграм и напиши Ане привет",
        "open Mail, then reply to the last email",
        "нарисуй схему использования в Kleki",
        "открой последнее письмо от Пети",
        "what is on my screen?",
    ],
)
def test_everything_else_goes_to_the_planner(said):
    assert match(said) is None


@pytest.mark.parametrize(
    ("said", "url"),
    [("открой ютуб", "https://www.youtube.com"), ("Открой YouTube", "https://www.youtube.com"),
     ("open github", "https://github.com"), ("открой википедию", "https://ru.wikipedia.org")],
)
def test_known_sites_open_as_websites(said, url):
    reflex = match(said)
    assert reflex is not None and reflex.action.kind == "open_url" and reflex.action.args["url"] == url


def test_unknown_latin_names_are_not_apps(monkeypatch):
    import opendive.reflexes as reflexes

    monkeypatch.setattr(reflexes, "_installed", lambda name: False)
    assert match("open Fooblar") is None


def test_browser_means_the_default_browser(monkeypatch):
    import opendive.reflexes as reflexes

    monkeypatch.setattr(reflexes, "_default_browser", lambda: "Dia")
    reflex = match("открой браузер")
    assert reflex.action.kind == "open_app" and reflex.action.args["app"] == "Dia"
