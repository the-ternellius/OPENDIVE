import pytest

from opendive import desktop


def test_typing_stops_when_another_app_comes_to_the_front(monkeypatch):
    posted = []
    monkeypatch.setattr(desktop, "_post_unicode", lambda piece, *a: posted.append(piece))
    monkeypatch.setattr(desktop, "press_keys", lambda keys: posted.append("<enter>"))
    pids = iter([100] + [100] * 3 + [200] * 50)
    with pytest.raises(desktop.TypingInterrupted):
        desktop.type_text("a" * 200 + "\nsend", front_pid=lambda: next(pids))
    assert "<enter>" not in posted and len(posted) < 200


def test_typing_runs_through_when_the_app_stays():
    posted = []
    import opendive.desktop as d

    original_post, original_press = d._post_unicode, d.press_keys
    d._post_unicode, d.press_keys = (lambda piece, *a: posted.append(piece)), (lambda keys: posted.append("<enter>"))
    try:
        d.type_text("hello\nworld", front_pid=lambda: 7)
    finally:
        d._post_unicode, d.press_keys = original_post, original_press
    assert "".join(p for p in posted if p != "<enter>") == "helloworld" and posted.count("<enter>") == 1
