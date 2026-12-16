"""When the words a user is still saying are worth a request to the planner.

Planning on every partial transcript sent about one request per word (10-16 for one spoken request, ~150 a minute
while talking): the API turned requests away (429) and the request the user waited for came 5-14 s late. A new
plan is only worth it when the words can change it:

- a pause, or the recognizer ending a phrase (a comma, a full stop): a command may be complete;
- between those, enough new words for the pace of speech: every second word when the user speaks slowly, every
  third at a normal pace, every fourth when they speak fast; at most one plan per MIN_GAP_S, and new words wait no
  longer than MAX_WAIT_S;
- a request budget for these optional requests (speech-time plans, cache warm-ups) that refills at a steady rate
  and slows down after a 429. The request for the final words never waits for it.

Nothing here knows a language: words are counted, punctuation is the recognizer's.
"""

from __future__ import annotations

import re
import time
from collections import deque
from collections.abc import Callable

MIN_GAP_S = 0.35  # two speech-time plans never start closer than this
MAX_WAIT_S = 1.2  # new words wait at most this long for a plan
SLOW_WPS, FAST_WPS = 1.8, 3.2  # words per second: slow speech plans every word, fast every third
BUDGET = 5.0  # optional requests that may go at once
REFILL_PER_S = 0.8  # ...and then this many a second (48 a minute at most, besides the final requests)
COOLING_REFILL_PER_S = 0.3  # for a minute after a 429
COOLING_S = 60.0
CACHE_WARM_S = 270.0  # the prompt cache lives 5 minutes from its last use: within this, a warm-up is wasted

_PHRASE_END = re.compile(r"[,.!?;:…。、，！？](?=\s|$)")  # the recognizer's punctuation ends a phrase


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


class Pacer:
    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 last_rate_limit: Callable[[], float] = lambda: 0.0) -> None:  # fmt: skip
        self.clock = clock
        self.last_rate_limit = last_rate_limit
        self.heard_at: deque[tuple[float, int]] = deque(maxlen=24)  # (when, words) of recent partials
        self.planned_words: list[str] = []
        self.planned_ends = 0  # phrase ends in the words last planned
        self.planned_at = 0.0
        self.tokens = BUDGET
        self.tokens_at = clock()
        self.last_request_at = 0.0
        # per utterance, for the log
        self.plans = self.warmups = self.skipped = 0

    # -- speech rate

    def heard(self, text: str) -> None:
        count = len(_words(text))
        if not self.heard_at or self.heard_at[-1][1] != count:
            self.heard_at.append((self.clock(), count))

    def rate(self) -> float:
        """Words per second over the last ~2 s of partials (2.5 until there is enough to tell)."""
        now = self.clock()
        recent = [(t, n) for t, n in self.heard_at if now - t <= 2.0]
        if len(recent) < 2 or recent[-1][0] - recent[0][0] < 0.4:
            return 2.5
        (t0, n0), (t1, n1) = recent[0], recent[-1]
        return max(0.0, (n1 - n0) / (t1 - t0))

    # -- the budget

    def _refill(self) -> None:
        now = self.clock()
        per_s = COOLING_REFILL_PER_S if self.cooling() else REFILL_PER_S
        self.tokens = min(BUDGET, self.tokens + (now - self.tokens_at) * per_s)
        self.tokens_at = now

    def cooling(self) -> bool:
        return self.clock() - self.last_rate_limit() < COOLING_S

    def can_spend(self, amount: float = 1.0) -> bool:
        self._refill()
        return self.tokens >= amount

    def spend(self) -> None:
        self._refill()
        self.tokens = max(0.0, self.tokens - 1.0)
        self.last_request_at = self.clock()

    def wait_for_token(self) -> float:
        self._refill()
        per_s = COOLING_REFILL_PER_S if self.cooling() else REFILL_PER_S
        return max(0.05, (1.0 - self.tokens) / per_s + 0.01)

    # -- decisions

    def decide(self, text: str, pause: bool = False) -> tuple[bool, float | None]:
        """(plan now?, else seconds until it is worth looking again, or None if these words need no plan)."""
        words = _words(text)
        rewritten = words[:len(self.planned_words)] != self.planned_words  # the recognizer changed earlier words
        new = max(1, len(words) - len(self.planned_words)) if rewritten else len(words) - len(self.planned_words)
        if new <= 0:
            return False, None
        since = self.clock() - self.planned_at
        if since < MIN_GAP_S:
            return False, MIN_GAP_S - since
        if not self.can_spend():
            self.skipped += 1
            return False, self.wait_for_token()
        if pause or rewritten or len(_PHRASE_END.findall(text)) > self.planned_ends or not self.planned_words:
            return True, None  # a pause, or a phrase ended since the last plan: a command may be complete
        rate = self.rate()
        # between pauses and phrase ends (which plan at once), new words alone plan less often
        enough = 2 if rate < SLOW_WPS else 3 if rate < FAST_WPS else 4
        if new >= enough or since >= MAX_WAIT_S:
            return True, None
        return False, MAX_WAIT_S - since

    def planned(self, text: str) -> None:
        self.planned_words = _words(text)
        self.planned_ends = len(_PHRASE_END.findall(text))
        self.planned_at = self.clock()
        self.plans += 1
        self.spend()

    def may_overlap(self) -> bool:
        """A second plan alongside one still being written: only with budget to spare."""
        return not self.cooling() and self.can_spend(2.0)

    def warm_up_worth_it(self) -> bool:
        """A cache warm-up only helps when the cache has gone cold and there is budget for it."""
        if self.clock() - self.last_request_at < CACHE_WARM_S or not self.can_spend(2.0):
            return False
        self.warmups += 1
        self.spend()
        return True

    def new_utterance(self) -> None:
        self.planned_words, self.planned_ends, self.planned_at = [], 0, 0.0
        self.heard_at.clear()
        self.plans = self.warmups = self.skipped = 0

    def summary(self) -> str:
        return (f"{self.plans} speech-time plans, {self.warmups} cache warm-ups, {self.skipped} waits for budget, "
                f"{self.rate():.1f} words/s, budget {self.tokens:.1f}{' (cooling after a 429)' if self.cooling() else ''}")
