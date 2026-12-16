import pytest

from opendive import pacing


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def real_budget():
    yield


def speak(pacer: pacing.Pacer, clock: Clock, words: list[str], wps: float, partials_per_word: int = 2) -> list[int]:
    """Feed partials as a recognizer does; return how many words each planned partial had."""
    planned = []
    for n in range(1, len(words) + 1):
        for _ in range(partials_per_word):
            clock.now += 1 / wps / partials_per_word
            text = " ".join(words[:n])
            pacer.heard(text)
            if n >= 2:
                now, _ = pacer.decide(text)
                if now:
                    pacer.planned(text)
                    planned.append(n)
    return planned


WORDS = "open safari then a new tab then spotlight type telegram then open blender and the notes app".split()


def test_slow_speech_plans_on_every_word_fast_speech_on_every_third(real_budget):
    clock = Clock()
    slow = speak(pacing.Pacer(clock), clock, WORDS, wps=1.2)
    clock = Clock()
    normal = speak(pacing.Pacer(clock), clock, WORDS, wps=2.5)
    clock = Clock()
    fast = speak(pacing.Pacer(clock), clock, WORDS, wps=4.5)
    assert len(slow) > len(normal) > len(fast) >= 4  # still several plans: steps start while the user talks
    assert len(normal) <= len(WORDS) // 3 + 1  # at most every third word, not one request per word
    assert all(b - a >= 3 for a, b in zip(normal[1:], normal[2:]))


def test_a_pause_or_a_phrase_end_plans_at_once(real_budget):
    clock = Clock()
    pacer = pacing.Pacer(clock)
    pacer.planned("open safari")
    clock.now += 0.5
    assert pacer.decide("open safari and")[0] is False  # one new word at a normal pace: wait for more
    assert pacer.decide("open safari and", pause=True)[0] is True
    assert pacer.decide("open safari, then")[0] is True  # the recognizer ended a phrase


def test_new_words_never_wait_longer_than_max_wait(real_budget):
    clock = Clock()
    pacer = pacing.Pacer(clock)
    pacer.planned("open safari")
    clock.now += 0.4
    now, wait = pacer.decide("open safari and")
    assert not now and wait == pytest.approx(pacing.MAX_WAIT_S - 0.4)
    clock.now += wait
    assert pacer.decide("open safari and")[0] is True


def test_plans_never_start_closer_than_min_gap(real_budget):
    clock = Clock()
    pacer = pacing.Pacer(clock)
    pacer.planned("open safari")
    clock.now += 0.1
    now, wait = pacer.decide("open safari, then open notes.")
    assert not now and wait == pytest.approx(pacing.MIN_GAP_S - 0.1)
    assert pacer.decide("open safari, then open notes.", pause=True)[0]  # a pause is its own event


def test_many_plans_never_hold_back_a_pause(real_budget):
    clock = Clock()
    pacer = pacing.Pacer(clock)
    text = "a b"
    for _ in range(12):  # a long phrase planned every half second
        clock.now += 0.5
        text += " c d e"
        assert pacer.decide(text)[0]
        pacer.planned(text)
    assert pacer.decide(text, pause=True) == (True, None)  # the user stopped: plan now, same words or not


def test_after_a_429_plans_wait_for_pauses_and_phrase_ends_and_never_overlap(real_budget):
    clock = Clock()
    limited = {"at": 0.0}
    pacer = pacing.Pacer(clock, last_rate_limit=lambda: limited["at"])
    assert pacer.may_overlap()
    pacer.planned("open safari")
    limited["at"] = clock.now
    clock.now += 0.5
    assert not pacer.may_overlap()
    assert pacer.decide("open safari and then a new")[0] is False  # new words alone: wait
    assert pacer.decide("open safari and then a new", pause=True)[0] is True
    assert pacer.decide("open safari, then a new")[0] is True  # a phrase end


def test_a_warm_up_only_when_the_cache_went_cold(real_budget):
    clock = Clock()
    pacer = pacing.Pacer(clock)
    assert pacer.warm_up_worth_it()  # nothing sent yet
    clock.now += 30
    assert not pacer.warm_up_worth_it()  # the request just sent warmed it
    clock.now += pacing.CACHE_WARM_S
    assert pacer.warm_up_worth_it()


def test_a_recognizer_rewriting_earlier_words_counts_as_new_words(real_budget):
    clock = Clock()
    pacer = pacing.Pacer(clock)
    pacer.planned("open safari then")
    clock.now += 0.6
    assert pacer.decide("open sofa read then")[0] is True
