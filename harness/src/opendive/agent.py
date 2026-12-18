"""The OPENDIVE loop: screen digest -> streaming plan -> actions executed while the plan is still being written.

Plus what makes it feel like Skydive in a live setting:
- memory: every request sees recent work (memory.py) and long-term facts;
- addressing: voice that is not meant for OPENDIVE is dropped (addressing.py + the planner's {"ignore"} line), and
  chatter while a task runs never cancels it;
- captions: "say" text streams word by word next to where the agent is working.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
from pathlib import Path
import time
from dataclasses import dataclass, field
from collections.abc import AsyncIterator, Coroutine
from typing import Any

from opendive import addressing, game, reflexes, companion
from opendive import context as screen
from opendive.config import Settings
from opendive.events import EventBus
from opendive import capture_rate, intents, pacing, privacy
from opendive.executor import Executor, StepResult
from opendive.memory import AppMemory, LongTermMemory, SessionMemory, TaskRecord, TaskWindow
from opendive.plan import (
    Action,
    Ask,
    Check,
    Done,
    Progress,
    Ignore,
    LineSplitter,
    PlanError,
    Remember,
    Say,
    Title,
    parse_line,
)
from opendive.planner import Planner, PlannerError, StreamResult, Turn
from opendive.planner import PREFIX_CACHE
from opendive.prompts import results_message, task_parts
from opendive.safety import review_reason

log = logging.getLogger(__name__)

PREFETCH_MAX_AGE_S = 1.5
MAX_PENDING = 3
FRAGMENT_JOIN_S = 6.0  # a phrase cut off by a pause joins the next one said within this time
EARLY_KINDS = frozenset({"open_app", "open_url", "focus_window"})  # safe to start before the user finishes
# Shortcuts that only open or focus something (a tab, a window, the address bar, find, Spotlight): safe to press
# while the user is still talking. What gets typed into what they open follows the words live (see early_form).
EARLY_KEY_SETS = frozenset(frozenset(keys) for keys in (("cmd", "t"), ("cmd", "n"), ("cmd", "l"), ("cmd", "f"),
                                                         ("cmd", "shift", "n"), ("cmd", "space")))  # fmt: skip
# Steps of a command the user has finished saying (later words began another) run while they talk, like a person
# doing each thing as it is said. Steps that ask for a yes, quit or drag wait for the final words.
# Shortcuts that close or quit (a tab, a window, the app) wait for the final words: "close the…" may end in "tab".
CLOSING_KEY_SETS = frozenset(frozenset(keys) for keys in (("cmd", "w"), ("cmd", "q"), ("cmd", "shift", "w"),
                                                          ("cmd", "alt", "w"), ("cmd", "alt", "q")))  # fmt: skip
STREAM_KINDS = frozenset({"key", "press", "click", "type", "paste", "spotlight", "scroll", "arrange_window", "menu"})
UTTERANCE_GAP_S = 6.0
LEAK_LOOKBACK = 30  # earlier requests whose text must not reappear in a new one unasked  # speech-time steps older than this belong to an earlier request
HEAD_WORDS = 2  # the text to type starting within the first words of the request may still be the command
ANSWER_WAIT_S = 90.0  # how long the user's next words count as the answer to a question Pip asked
QUESTION_MARKS = ("?", "？", "؟")
SPECULATE_MIN_WORDS = 2  # "open Spotlight" is enough to start opening it
SPECULATE_MIN_GAP_S = 0.2
# A plan takes ~0.6 s to its first step. Waiting for one before starting the next left each command acting 1-1.5 s
# after it was said; a plan in flight this long gets a second one on the newer words alongside it (two at most).
SPECULATE_OVERLAP_S = 0.3
# After a 429 (too many requests) the API answered 5-14 s late: for a minute, speech-time plans go one at a time and
# less often, and the prompt cache is not warmed by extra requests, so the request the user waits for gets through.
RATE_COOLDOWN_S = 60.0
COOLING_GAP_S = 0.6  # partial transcripts arrive every ~100 ms: plan on the latest five times a second
SELF_APPS = frozenset({"OPENDIVE"})
CHATTER_STREAK = 2  # after this many voice phrases in a row that were not for Pip...
ACTIVE_WINDOW_S = 30.0  # ...plan ahead only at pauses, unless Pip was spoken to within this time or by name
SWITCHING_KINDS = frozenset({"open_app", "open_url", "focus_window", "arrange_window", "spotlight", "key", "menu"})
_UNFINISHED = re.compile(r"incomplete|unfinished|cut off|still (?:speaking|talking)|fragment|not finished", re.I)


DICTATION_SYSTEM = """You turn one spoken phrase into an action on text the user is dictating into a text field.
Reply with exactly one JSON object and nothing else:
{"text": "..."}   the phrase as written text: fix punctuation and capitalization, drop filler words ("um", "ну",
                  "типа"), keep the meaning and the user's own wording. {translate} If it continues the text so
                  far, begin with a space.
{"edit": {"find": "...", "replace": "..."}}   the user changes something already written ("at the beginning,
                  write Dear Anna instead", "replace Friday with Monday", "delete the last sentence" = replace with
                  ""). Copy "find" exactly, character for character, from the text so far. Write "replace" in the
                  same language as the text around it.
{"newline": true}   a new line or paragraph.
{"end": true}     the user is done dictating ("stop dictating", "that's it", "хватит", "готово").
{"command": "..."}   the user now gives the computer a command ("send it", "open Safari"): copy the command."""


WATCH_POLL_S = 1.0
# Long tasks: no fixed small number of rounds; a task stops when MAX_IDLE_ROUNDS rounds in a row got nothing done, or
# after MAX_TASK_S (the user can stop it any time). settings.max_rounds stays an outer cap.
MAX_IDLE_ROUNDS = 3
MAX_TASK_S = float(os.environ.get("OPENDIVE_MAX_TASK_S", "900"))
LONG_TASK_ROUND = 2  # this round (0-based) of a long task is planned by the stronger model, once: it thinks before
# answering (2-10 s, once 33 s in a table), so every third round, as before, broke the flow again and again
LONG_TASK_STRONG = os.environ.get("OPENDIVE_LONG_TASK_STRONG", "1") != "0"
REFUSED_HINT = "nothing was clicked; look again"
UNSEEN_TEXT = "no text field in focus"  # a type or paste whose landing place reports nothing
RESUME_KEEP_S = 8 * 3600
PROGRESS_KEEP_S = 1800.0  # a checklist is offered to the next requests for this long (the work may continue)
JOURNAL = os.environ.get("OPENDIVE_JOURNAL", "1") != "0"
JOURNAL_DIR = Path.home() / "Library" / "Logs" / "OPENDIVE" / "tasks"
PARTIAL_DOWNLOADS = (".crdownload", ".download", ".part", ".partial", ".tmp")


@dataclass
class Watch:
    """Something slow Pip waits for in the background (a download, an export), and what to do when it happens."""

    condition: dict
    then: str
    started: float
    deadline: float

    def describe(self, now: float) -> str:
        what = next(f"{key} {value!r}" for key, value in self.condition.items() if value)
        return f"until {what} ({round(now - self.started)} s so far), then: {self.then}"


def file_ready(pattern: str) -> bool:
    """A file matching the pattern exists, is not a partial download, and its size has stopped changing."""
    import glob
    import os

    for path in glob.glob(os.path.expanduser(pattern)):
        if path.endswith(PARTIAL_DOWNLOADS) or any(os.path.exists(path + s) for s in PARTIAL_DOWNLOADS):
            continue
        try:
            size = os.path.getsize(path)
            time.sleep(0.3)
            if os.path.getsize(path) == size:
                return True
        except OSError:
            continue
    return False


@dataclass
class Dictation:
    """Voice goes into a text field instead of becoming tasks (Skydive's dictation, edits by voice included)."""

    translate_to: str | None
    style: str | None
    typed: str = ""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def _first_json(text: str) -> dict | None:
    start = text.find("{")
    while start >= 0:
        for end in range(len(text), start, -1):
            if text[end - 1] == "}":
                try:
                    value = json.loads(text[start:end])
                except json.JSONDecodeError:
                    continue
                return value if isinstance(value, dict) else None
        start = text.find("{", start + 1)
    return None


_PARTIAL_SAY = re.compile(r'^\s*\{\s*"say"\s*:\s*"((?:[^"\\]|\\.)*)')


@dataclass
class Metrics:
    started: float = field(default_factory=time.monotonic)
    first_token: float | None = None
    first_action: float | None = None
    actions: int = 0
    failures: int = 0
    rounds: int = 0
    early: int = 0  # steps that ran before the user finished talking
    via: str = "planner"
    context_ms: list[int] = field(default_factory=list)

    def ms(self, at: float | None) -> int | None:
        return None if at is None else round((at - self.started) * 1000)


@dataclass
class RoundOutcome:
    text: str = ""
    prose: bool = False  # the planner wrote words that were no plan line
    prose_words: list[str] = field(default_factory=list)  # ... those words
    results: list[str] = field(default_factory=list)
    done: str | None = None
    check: str | None = None
    question: str | None = None
    ignored: str | None = None
    said: list[str] = field(default_factory=list)
    timing: dict = field(default_factory=dict)  # when this round started, got its first token and its whole plan
    failed: bool = False
    declined: bool = False
    stopped: bool = False
    refused: bool = False  # the failure was a guard holding a step back, not the step going wrong
    bad_lines: int = 0  # plan lines that could not be read
    actions: int = 0


def partial_say(buffer: str) -> str | None:
    """The visible part of a "say" line that is still being written (for live captions)."""
    match = _PARTIAL_SAY.match(buffer)
    if match is None:
        return None
    raw = match.group(1)
    if raw.endswith("\\") and not raw.endswith("\\\\"):
        raw = raw[:-1]
    try:
        return json.loads(f'"{raw}"')
    except json.JSONDecodeError:
        return None


def _key(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def _opening(item: Action) -> bool:
    """A step that only opens or focuses something: safe to run before the user finishes, and done once."""
    if item.kind in EARLY_KINDS:
        return True
    return item.kind == "key" and frozenset(item.args.get("keys", ())) in EARLY_KEY_SETS


def _after_anchor(text: str, anchor: str) -> str:
    """The words of `text` after the last place `anchor` occurs (case and spacing ignored), without the punctuation a
    recognizer ends a phrase with. "" when the anchor is not there."""
    import re

    words = re.findall(r"\w[\w'’\-.@/]*", anchor.casefold())
    if not words:
        return ""
    pattern = r"\W+".join(re.escape(w) for w in words)
    matches = list(re.finditer(pattern, text.casefold()))
    if not matches:
        return ""
    tail = text[matches[-1].end():]
    tail = re.split(r"[,.!?;:…。、，！？](?:\s|$)", tail.strip(), maxsplit=1)[0]  # a phrase ends: maybe a new command
    return tail.strip().strip(" ,.!?;:…").strip()


def _words_of(text: str) -> list[str]:
    return re.findall(r"\w+", (text or "").casefold())


def _typed_text(item: Action) -> str:
    return str(item.args.get("text") or item.args.get("query") or "") if item.kind in ("type", "paste", "spotlight") \
        else ""


def _share(words: list[str], pool: str) -> float:
    """How much of `words` occurs in `pool` (0..1): a word counts when it is there or nearly so (an edit turns
    "Telegarm" into "Telegram"; a recognizer spells a name a little differently)."""
    if not words:
        return 1.0
    import difflib

    have = set(_words_of(pool))

    def found(word: str) -> bool:
        return word in have or (len(word) >= 4 and any(
            len(other) >= 4 and difflib.SequenceMatcher(None, word, other).ratio() >= 0.75 for other in have))

    return sum(1 for w in words if found(w)) / len(words)


def _closing(item: Action) -> bool:
    """A shortcut that closes or quits: never before the final words."""
    return item.kind == "key" and frozenset(
        "cmd" if k in ("command", "meta") else "alt" if k == "option" else k for k in item.args.get("keys", ())
    ) in CLOSING_KEY_SETS


def _cooling() -> bool:
    """The API turned a request away as too many lately: send fewer of the optional ones."""
    from opendive import planner as planner_module

    return time.monotonic() - planner_module.LAST_RATE_LIMIT < RATE_COOLDOWN_S


def _canonical(item: Action) -> Action:
    """One form for steps that mean the same: opening Spotlight as an app, by its shortcut or as an empty query is
    one step, done once (its shortcut pressed again would close it)."""
    keys = frozenset(item.args.get("keys", ())) if item.kind == "key" else frozenset()
    if (item.kind == "open_app" and str(item.args.get("app", "")).strip().lower() == "spotlight") or \
            keys == frozenset(("cmd", "space")):
        return Action("spotlight", {"query": "", "enter": False}, item.sensitive)
    return item


def _anchor_fits(heard: str, item: Action) -> bool:
    """A step's "follows" must sit right before its text in the words it was planned from: an anchor named a few
    words too early ("then" in "then open Spotlight") would type the user's next command into the field."""
    typed = (item.args.get("text") or item.args.get("query") or "").casefold().strip()
    if not typed:  # no word of the text heard yet: the next words may as well be another command
        return False
    return _after_anchor(heard, item.args.get("follows", "")).casefold().startswith(typed)


def _step_key(item: Action) -> str:
    return json.dumps([item.kind, item.args], sort_keys=True, ensure_ascii=False)


class Speculation:
    """A plan started from a partial transcript, while the user is still talking.

    Model output is buffered for replay. Safe first steps (open an app or a page, bring a window forward) start at
    once, like a person reaching for the app while still listening; everything else waits for the final words.
    """

    def __init__(self, agent: Agent, text: str, turns: list[Turn], ctx: screen.ScreenContext,
                 pause: bool = False) -> None:  # fmt: skip
        self.agent = agent
        self.text = text
        self.key = _key(text)
        self.pause = pause  # planned on a pause: the words may be a whole command
        self.unfinished_end = False  # the plan ended in "the request is not finished"
        self.turns = turns
        self.ctx = ctx
        self.started = time.monotonic()
        self.result = StreamResult()
        self.chunks: list[str] = []
        self.finished = False
        self.error: Exception | None = None
        self.new = asyncio.Event()
        self.adopted = False
        self.cancelled = False
        self.early: list[tuple[str, asyncio.Task]] = []  # action lines started before the final transcript
        self._early_closed = False
        # an early step opened something to type into (a tab, Spotlight, a field), in this plan or an earlier one
        self._opened = bool(agent.voice_early) or agent.executor.spotlight_live
        self._held: tuple[str, Action] | None = None  # a step waiting to see whether its command is finished
        self._began = False  # this plan's first early step started (the executor is reset once per plan)
        self._type_starts: set[str] = set()  # the first word of each text this plan would type
        self._prior_starts = frozenset(agent.voice_type_starts)  # ... and those of the plans before this one
        self._waits = False  # a step of this plan was held back: the ones after it wait too
        self._title: str | None = None
        self._splitter = LineSplitter()
        self.task = asyncio.create_task(self._pull(agent.planner, agent.settings.model_speed))

    def _early_feed(self, chunk: str) -> None:
        if self._early_closed or self.adopted or self.cancelled:
            return
        for line in self._splitter.feed(chunk):
            if not self._early_line(line):
                return

    def _early_end(self) -> None:
        """The plan ended: its last line may have had no newline, and a held step is the unfinished command's."""
        if not (self._early_closed or self.adopted or self.cancelled):
            for line in self._splitter.flush():
                if not self._early_line(line):
                    return
        self._close_early()

    def _early_line(self, line: str) -> bool:
        """Start what one plan line allows while the user talks; False once nothing more may start.

        Words may hold several commands said in a row. A step followed by another step belongs to a command the user
        has finished (the plan went on to the next), so it runs as planned, Enter included. The step right before the
        "not finished" check belongs to the command still being said: it runs only in its safe form (an opening, or
        the words so far without Enter). A step is therefore held until the next line shows which it is."""
        try:
            item = parse_line(line)
        except PlanError:
            self._close_early()
            return False
        if item is None or isinstance(item, Say):
            return True
        if isinstance(item, Title):
            self._title = item.text
            return True
        if isinstance(item, Action) and item.kind in ("type", "paste", "spotlight") and _words_of(_typed_text(item)):
            self._type_starts.add(_words_of(_typed_text(item))[0])
        if not isinstance(item, Action) or item.sensitive or self.agent.busy() or self.agent.voice_halted:
            if isinstance(item, Check) and _UNFINISHED.search(item.reason or ""):
                self.unfinished_end = True
            # a check ("not finished"), done, ignore: what follows waits for the final words. A pause plan that ends
            # in done planned a whole command: its last step runs as planned
            self._close_early(whole=self.pause and isinstance(item, Done))
            return False
        if self._held is not None:
            held_line, held = self._held
            self._held = None
            if not self.pause:
                # still talking: a step followed by another is not proof by itself ("press Create images, wait for
                # it" is one command; pressed early on a mode already on, it turned it off). It runs once two plans
                # in a row, on the growing words, chose it: the reading has settled. Else it waits
                key = _step_key(Action(held.kind, {k: v for k, v in held.args.items() if k != "follows"}))
                stable = key in self.agent.voice_seen
                self.agent.voice_seen.add(key)
                if not stable or _closing(held) or review_reason(held, self.ctx.app_name) is not None:
                    self._held = (held_line, held)
                    self._close_early()
                    return False
                if not self._start(held_line, held, True):
                    self._close_early()
                    return False
            elif not self._start(held_line, held, review_reason(held, self.ctx.app_name) is None):
                self._close_early()
                return False
        if _opening(item):
            self._start(line, item, True)
            return True
        if item.kind in STREAM_KINDS and not _closing(item):
            self._held = (line, item)
            return True
        self._close_early()  # a quit, a drag, the vision hand: waits for the final words
        return False

    def _close_early(self, whole: bool = False) -> None:
        if self._early_closed:
            return
        self._early_closed = True
        self.agent.voice_type_starts |= self._type_starts  # what this plan would type, for the next plan to confirm
        if self._held is not None and whole:
            line, item = self._held
            self._held = None
            if not self._start(line, item, review_reason(item, self.ctx.app_name) is None and not _closing(item)):
                self._held = (line, item)  # a send, a delete, a close: its safe form below, the rest at the end
        if self._held is not None:  # the command still being said: only its safe form, if it has one
            line, item = self._held
            self._held = None
            early = self.agent.early_form(item, self._opened)
            if early is not None:
                # not the planned line itself (an Enter may be missing): the final plan still runs that line
                same = early == item or not item.args.get("enter")  # it did all the line asks: no Enter dropped
                self._queue(line if same else line + "\u0000safe form", early)

    def _start(self, line: str, item: Action, full: bool) -> bool:
        """Queue a step of a finished command as planned (full) or, failing review, stop; True if it was queued."""
        if not full:
            return False
        if item.kind in ("type", "spotlight", "paste"):
            self.agent.live_follow = None  # that field's words are settled: later words are other commands
        self._queue(line, item)
        return True

    def _queue(self, line: str, item: Action) -> None:
        # one queue for every plan of this utterance: two plans in flight never act at the same time
        previous = self.agent.early_tail if self.agent.early_tail is not None and not self.agent.early_tail.done() \
            else None
        task = self.agent.queue_partial(self._run_early(item, previous))
        self.agent.early_tail = task
        self.early.append((line, task))
        if _opening(item) or item.kind in ("spotlight", "press", "click"):
            self._opened = True  # a field was opened or pressed: the words so far may go into it

    async def _run_early(self, item: Action, previous: asyncio.Task | None) -> Any:
        try:
            if previous is not None:
                await previous
            if self.cancelled or self.agent.busy() or self.agent.voice_halted or self._waits:
                return None  # a step before this one failed or waits: the rest waits for the final words
            if not self._began:
                self._began = True
                if previous is None:
                    self.agent.executor.reset([])
                if self._title:
                    self.agent.bus.emit("title", text=self._title)
            item = self.agent.into_open_spotlight(_canonical(item))
            typed = _words_of(_typed_text(item))
            heard = f"{self.text} {self.agent.voice_focus_before or ''}"  # the words, and the field they may edit
            if typed and (_share(typed, heard) < 0.6 or self.agent._from_earlier_request(item, heard)):
                # while the user talks, only words they have said go in: a plan that fills in the rest (a reminder
                # typed from an earlier request before the user said what to write) waits for the final words
                self.agent.voice_halted = True
                log.info("a speech-time step would type words not heard yet; the rest waits for the final words")
                return None
            said = _words_of(self.text)
            at = said.index(typed[0]) if typed and typed[0] in said else None  # where the text starts in the words
            if item.kind in ("type", "paste", "spotlight") and typed and not self.agent.voice_typed and at is not None and (
                    at == 0 or (at <= HEAD_WORDS and not self.pause and typed[0] not in self._prior_starts)):  # fmt: skip
                # the first words typed while the user talks: never the command itself, from its first word ("Create
                # a reminder record" went into a reminder). Text that starts among the command's first words ("Reminder"
                # in "Create a reminder", typed as a placeholder before the content was said) goes in only once the
                # next plan starts it the same way, or at a pause. Words said later ("go to wikipedia") go in at once
                self._waits = True  # the rest of this plan waits; the next plan may type it once it is settled
                log.info("a speech-time step would type the command or an unsettled text; it waits")
                return None
            if item.kind == "type" and self.agent.voice_typed and not item.args.get("replace"):
                # the words were typed live (or by the plan before a pause): change them, never type them twice
                item = Action("type", {**item.args, "replace": True}, item.sensitive)
            if item.kind == "spotlight" and not item.args.get("query") and self.agent.executor.spotlight_live:
                return StepResult(True, "Spotlight is open already")  # opening it again would wipe the words in it
            key = _step_key(Action(item.kind, {k: v for k, v in item.args.items() if k != "follows"}))
            if key in self.agent.voice_claimed or (_opening(item) and _step_key(item) in self.agent.voice_early):
                return StepResult(True, "done while you were speaking")  # an earlier plan already did it
            self.agent.voice_claimed.add(key)
            if item.kind in ("type", "spotlight") and item.args.get("follows") and _anchor_fits(self.text, item):
                # from now on the words after `follows` go into the field as the user says them, with no model call
                self.agent.live_follow = {"anchor": item.args["follows"], "kind": item.kind,
                                          "typed": item.args.get("text") or item.args.get("query") or ""}  # fmt: skip
            self.agent.bus.emit("early_step", label=item.label)
            if item.kind in ("type", "spotlight", "paste"):
                async with self.agent.live_lock:  # not interleaved with words typed live
                    result = await self.agent.executor.run(item, None)
            else:
                result = await self.agent.executor.run(item, None)
            if result.ok:
                self.agent.voice_at = time.monotonic()
                self.agent.voice_did(item)
                if _opening(item):
                    self.agent.voice_early[_step_key(item)] = self.agent.voice_at
                elif item.kind in ("type", "spotlight") and not item.args.get("enter"):
                    self.agent.voice_typed = True  # live text: the final words replace it rather than add to it
            else:
                # a step that failed while the user talks is not tried again by the next partial's plan (twice in a
                # row on the user's drawing): the rest waits for the final words and a fresh look
                self.agent.voice_halted = True
                log.info("a speech-time step failed; the rest waits for the final words")
            return result
        except Exception:  # noqa: BLE001 - an early step is an optimisation; the adopted plan runs it again
            log.exception("early step failed: %s", privacy.shown(item.label, 80))
            return None

    async def _pull(self, planner: Planner, speed) -> None:
        try:
            async for chunk in planner.stream(self.turns, speed, self.result):
                self.chunks.append(chunk)
                self.new.set()
                self._early_feed(chunk)
        except Exception as error:  # noqa: BLE001 - surfaced on replay
            self.error = error
        finally:
            self.finished = True
            self.new.set()
            with contextlib.suppress(Exception):
                self._early_end()
            with contextlib.suppress(Exception):
                kinds = []
                for line in "".join(self.chunks).splitlines():
                    with contextlib.suppress(PlanError):
                        item = parse_line(line)
                        if item is not None:
                            kinds.append(item.kind if isinstance(item, Action) else type(item).__name__.lower())
                log.info("speech-time plan%s %.0f ms: %s", " (pause)" if self.pause else "",
                         (time.monotonic() - self.started) * 1000, ", ".join(kinds) or "nothing")
            if privacy.LOG_TEXT:
                log.info("speech-time plan %.0f ms for %r: %s", (time.monotonic() - self.started) * 1000, self.text,
                         " | ".join("".join(self.chunks).split("\n"))[:600])

    async def replay(self, result: StreamResult) -> AsyncIterator[str]:
        index = 0
        while True:
            while index < len(self.chunks):
                chunk = self.chunks[index]
                index += 1
                result.text += chunk
                yield chunk
            if self.finished:
                if self.error is not None:
                    raise self.error if isinstance(self.error, PlannerError) else PlannerError(str(self.error))
                return
            self.new.clear()
            if index < len(self.chunks) or self.finished:
                continue
            await self.new.wait()

    def matches(self, final_text: str) -> bool:
        return _key(final_text) == self.key and time.monotonic() - self.started < 20

    def cancel(self) -> None:
        if not self.adopted:
            self.cancelled = True  # queued early steps do not start; one already running finishes
        if not self.task.done():
            self.task.cancel()


_text_reading_warm = False


def _warm_text_reading() -> None:
    """Load macOS's text recognition once (~0.8 s the first time), so the first press by text does not pay it."""
    global _text_reading_warm
    if _text_reading_warm:
        return
    _text_reading_warm = True
    try:
        import numpy as np

        from opendive import text_finder

        text_finder.read(np.full((32, 64, 4), 255, np.uint8))
    except Exception:  # noqa: BLE001
        pass


class Agent:
    def __init__(self, settings: Settings, planner: Planner, executor: Executor, desktop: Any, hand: Any | None,
                 bus: EventBus, long_term: LongTermMemory | None = None, watcher: Any | None = None) -> None:  # fmt: skip
        self.watcher = watcher  # live log of screen changes (watcher.ScreenWatcher)
        self.loop: asyncio.AbstractEventLoop | None = None
        if watcher is not None:
            watcher.listeners.append(self._on_screen_change)
        self.settings = settings
        self.planner = planner
        self.executor = executor
        self.desktop = desktop
        self.hand = hand
        self.bus = bus
        self.memory = SessionMemory()
        self.long_term = long_term or LongTermMemory()
        self.app_memory = AppMemory(self.long_term.path.parent / "apps.json")  # next to the long-term memory
        self.prefetched: screen.ScreenContext | None = None
        self.cache_ctx: screen.ScreenContext | None = None  # the screen the planner's prompt cache holds
        self.running: asyncio.Task | None = None
        self.stop_requested = False
        self.pending: list[str] = []
        self.last_reply_at: float | None = None
        # a question Pip asked at the end of a request ("What should the text say?"), the request, and when: the
        # user's next words are most likely the answer. Taken as a new request on their own, they read as chatter
        # and were ignored ("Not for me?"), and Pip asked again
        self.asked: tuple[str, str, float] | None = None
        # the user just opened Pip or finished setup: the next words are for Pip (why, since when, until when)
        self.attention: tuple[str, float, float] | None = None
        self.progress: str | None = None  # the planner's checklist of the current (or last) long task
        self.progress_at = 0.0
        self.progress_goal = ""
        self.question_handler = None
        self.round_goal = ""
        self.round_corrections: tuple[str, ...] = ()
        self.progress_corrections: tuple[str, ...] = ()
        self.progress_app: str | None = None  # the app that checklist's work is in
        self.say_ids = 0
        self.partial_jobs: set[asyncio.Task] = set()
        self.speculation: Speculation | None = None
        self.voice_early: dict[str, float] = {}  # opening steps already run while the user spoke (step -> when)
        self.voice_typed = False  # words were typed live into what those steps opened
        # what Pip did while the user spoke, in order (kind, label): the next plan goes on from it
        self.voice_done: list[tuple[str, str]] = []
        self.voice_at = 0.0
        self.live_follow: dict | None = None  # live text: the words after an anchor in the request go into a field
        self.live_lock = asyncio.Lock()
        self.spec_next: tuple[str, bool] | None = None  # the newest words (and pause), waiting for the plan in flight
        self.spec_overlap: Speculation | None = None  # an older plan still running alongside the newest one
        self._reading_ahead = False  # a window's text is being read in the background
        from opendive import planner as planner_module

        # when the words a user is still saying are worth a request (see opendive/pacing.py)
        self.pacer = pacing.Pacer(last_rate_limit=lambda: planner_module.LAST_RATE_LIMIT)
        self.early_tail: asyncio.Task | None = None  # the last speech-time step queued, by any plan
        self.voice_claimed: set[str] = set()  # steps started while the user spoke (by key): never run twice
        self.voice_seen: set[str] = set()  # steps speech-time plans chose: chosen again by the next one, they run
        self.voice_type_starts: set[str] = set()  # first words of texts earlier speech-time plans would type
        self.voice_focus_before: str | None = None  # the "Keyboard focus" line when this request began
        self.voice_halted = False  # a speech-time step failed: the rest waits for the final words
        self.current_request = ""  # the request being run (the guard against text from earlier requests)
        self.steering: list[str] = []  # what the user said or typed to the task while it ran
        # instant intents: a local embedding model starts a safe first step from half a sentence (opendive/intents.py)
        self.instant = intents.Instant() if intents.ENABLED and settings.instant else None
        self.instant_for = ""  # the words an instant step was already taken for (one per utterance)
        self.last_context_ms = 0  # the last look at the screen (the journal keeps it per round)
        self.spec_started_at = 0.0
        self.spec_latest: str | None = None
        self.spec_timer: asyncio.Task | None = None
        self.fragment: tuple[str, float] | None = None  # a voice phrase cut off by a pause, waiting for the rest
        self.fragment_timer: asyncio.Task | None = None
        self.work_app: str | None = None  # the app Pip last acted in
        self.dictation: Dictation | None = None
        executor.dictation_starter = self.start_dictation
        self.watches: list[Watch] = []
        self.watch_loop: asyncio.Task | None = None
        executor.watch_starter = self.add_watch
        self.voice_answer: Any | None = None  # set by the UI server: speech that answers a pending review
        self.chatter_streak = 0  # voice phrases in a row that were not for Pip
        self.last_accepted_at = 0.0
        executor.player = self._play

    async def _play(self, goal: str, seconds: float, keys: list[str], stopped) -> str:
        """The real-time game loop behind {"do":"play"}."""

        async def decide(system: str, text: str, image: bytes | None) -> str:
            return await self.planner.quick(system, text, image, self.settings.model_speed)

        def frame() -> bytes | None:
            if not self.settings.vision:
                return None
            shot = self.hand.frame_jpeg(max_side=640) if self.hand is not None else None
            return shot if shot is not None else self.desktop.screenshot_jpeg(640)

        self.bus.emit("cursor", action="follow")
        try:
            return await game.play(decide, frame, self.desktop, goal, seconds, keys, stopped,
                                   on_step=lambda d: self.bus.emit("game_step", **d))  # fmt: skip
        finally:
            self.bus.emit("cursor", action="idle")

    # -- warm-up (called the moment the user starts talking)

    async def prewarm(self) -> None:
        if self.instant is None:
            intents.stop_server()  # switched off: a process left from before frees the graphics chip
        else:
            with contextlib.suppress(Exception):
                self.instant.start()  # loads in the background (~10 s); until it answers, no instant steps
        # one request at a time: with the prefix cache on, warming the whole prefix also warms the system prompt
        jobs = [self._prefetch()]
        if not (PREFIX_CACHE and hasattr(self.planner, "prewarm_turns")):
            jobs.append(self.planner.prewarm(self.settings.model_speed))
        if self.hand is not None:
            jobs.append(asyncio.to_thread(self.hand.ensure_open))
            jobs.append(asyncio.to_thread(_warm_text_reading))
        await asyncio.gather(*jobs, return_exceptions=True)

    async def _prefetch(self) -> None:
        built = await screen.build_async(self.desktop, self.hand, with_image=self.settings.vision,
                                         work_app=self.work_app, recent=self._recent(),
                                         drawings=self.executor.drawings_digest(), waiting=self._waiting())
        self.prefetched = self._same_as_cached(built)
        from opendive import planner as planner_module

        self.pacer.last_request_at = max(self.pacer.last_request_at, planner_module.LAST_REQUEST_AT)
        if self.pacer.warm_up_worth_it():
            await self._warm_prefix(self.prefetched)

    def _same_as_cached(self, built: screen.ScreenContext) -> screen.ScreenContext:
        """The context the planner last cached, if the screen still looks the same (so its exact bytes go again and
        the prompt cache hits); otherwise the new one, which becomes the one to keep."""
        cached = self.cache_ctx
        if cached is not None and screen.same_screen(cached, built):
            built = screen.reuse(cached, built)
        else:
            self.cache_ctx = built
        return built

    def _first_turn(self, task: str, ctx: screen.ScreenContext, source: str, final: bool = False,
                    pause: bool = False) -> Turn:  # fmt: skip
        since = None if self.last_reply_at is None else time.monotonic() - self.last_reply_at
        progress = self._open_progress(ctx.app_name, task if final else "")
        head, tail = task_parts(task, ctx.stable, source=source, since_reply_s=since, memory=self._memory(ctx),
                                live=ctx.live, progress=progress)  # fmt: skip
        if source == "voice" and self.voice_focus_before is None and not self.voice_done:
            self.voice_focus_before = next((line.strip() for line in (ctx.live or "").splitlines()
                                            if line.startswith("Keyboard focus:")), "")  # fmt: skip
        if guidance := companion.brief.get().guidance():
            tail = "\n\n" + guidance + "\n\n" + tail
        tail += self._voice_done_block()
        question = self._open_question()
        if question is not None:
            asked, request, ago = question
            tail += (f'\n\nYou asked the user {ago:.0f} s ago: "{asked}" (after their request "{request}"). If these '
                     "words answer it, use them to finish that request; if they are a new request, do that. Either way "
                     "they are meant for you: never ignore them.")
        attending = self._attending() if source == "voice" else None
        if attending is not None:
            reason, ago = attending
            tail += (f"\n\nThe user {reason} {ago:.0f} s ago and is now talking to you: these words are meant for you, "
                     "never ignore them. A greeting or a question gets one short spoken reply; a request, its steps.")
        if final and source == "voice":
            tail += "\n\nThe user has stopped talking: these words are the whole request, not a cut-off sentence."
        elif pause and source == "voice":
            tail += ("\n\nThe user paused here. If these words are a whole command, plan all of it and end with done: "
                     "its steps run now (a send, a delete or a close still waits for their final words). If the "
                     "command plainly goes on, plan its start and end with the not-finished check. Never type words "
                     "they have not said: if what to write is not said yet, stop before typing (not-finished check).")
        if self.executor.spotlight_live and time.monotonic() - self.voice_at < UTTERANCE_GAP_S:
            # Spotlight is a panel the screenshot and the front app may not show: say it is open and waiting
            tail += ("\n\nSpotlight is open now, waiting for a query: you opened it for the user's last words. "
                     'Words to find go into it: {"do":"spotlight","query":"…"} (not the browser).')
        return Turn("user", head + tail, ctx.image, head=len(head) if PREFIX_CACHE else None, previews=ctx.previews)

    def attend(self, reason: str, seconds: float) -> None:
        """The user turned to Pip (finished setup, pressed the shortcut): the next voice words are meant for Pip,
        whoever they seem to be said to. The room-talk mode ends, and the planner is told not to ignore them."""
        now = time.monotonic()
        self.attention = (reason.strip()[:120] or "turned to you", now, now + max(1.0, min(seconds, 600.0)))
        self.chatter_streak = 0
        self.last_accepted_at = now

    def _attending(self) -> tuple[str, float] | None:
        if self.attention is None:
            return None
        reason, since, until = self.attention
        if time.monotonic() > until:
            self.attention = None
            return None
        return reason, time.monotonic() - since

    def _open_question(self) -> tuple[str, str, float] | None:
        if self.asked is None:
            return None
        asked, request, at = self.asked
        ago = time.monotonic() - at
        return (asked, request, ago) if ago <= ANSWER_WAIT_S else None

    def _open_parts(self, since: float) -> list[str]:
        """The [ ] lines of the checklist written during this task."""
        if not self.progress or self.progress_at < since:
            return []
        return [line.strip() for line in self.progress.splitlines() if line.strip().startswith("[ ]")]

    @staticmethod
    def _continuation(task: str) -> bool:
        text = " ".join(task.casefold().strip(" .!?,。！").split())
        text = re.sub(r"^(please|пожалуйста)[, ]+|[, ]+(please|пожалуйста)$", "", text)
        return text in {
            "continue", "resume", "resume the task", "continue the task", "resume editing", "keep going",
            "продолжи", "продолжай", "продолжи задачу", "продолжи с того места, где остановились",
            "продолжай с того места, где остановились", "continua", "continúa", "weiter", "继续", "続けて",
        }

    def _open_progress(self, app: str | None = None, task: str = "") -> str | None:
        """Only an explicit continuation in the same known app can revive an old checklist."""
        resume = app and app == self.progress_app and self._continuation(task)
        lifetime = RESUME_KEEP_S if resume else PROGRESS_KEEP_S
        if not self.progress or time.monotonic() - self.progress_at >= lifetime \
                or not re.search(r"\[[ -]\]", self.progress):  # no open or deferred part left  # fmt: skip
            return None
        if app and self.progress_app and app != self.progress_app:
            return None
        if resume and self.progress_goal:
            notes = "\n".join(self.progress_corrections)
            return (f"{self.progress}\nOriginal request: {self.progress_goal}"
                    + (f"\nUser corrections in order:\n{notes}" if notes else "")
                    + "\nVerify the current document and results before continuing. Ask if the target is unclear.")
        return self.progress

    def _memory(self, ctx: screen.ScreenContext) -> str:
        """Long-term facts, plus what worked before in the apps in play (checked against this screen)."""
        parts = [self.long_term.block()]
        with contextlib.suppress(Exception):
            parts.append(self.app_memory.block([ctx.app_name, self.work_app], ctx.stable))
        return "\n\n".join(part for part in parts if part)

    async def _warm_prefix(self, ctx: screen.ScreenContext) -> None:
        """While the user talks: put the session so far and this screen into the planner's prompt cache, so the
        request itself is the only new part when it comes."""
        warm = getattr(self.planner, "prewarm_turns", None)
        if warm is None or not PREFIX_CACHE:
            return
        head, _ = task_parts("", ctx.stable, memory=self._memory(ctx))
        await warm([*self.memory.history(), Turn("user", head, ctx.image, head=len(head))], self.settings.model_speed)

    def _on_screen_change(self, change: Any) -> None:
        """(watcher thread) Another app came forward: drawings made over the old one would point at the wrong
        things now, so they go (notes stay: they are not tied to a place)."""
        executor = self.executor
        if change.kind != "front" or not executor.drawings or change.app == executor.drawings_app:
            return
        if self.busy() and executor.drawings_task == executor.current_task:
            return  # the plan in progress drew them and is moving between apps on purpose
        loop = self.loop
        if loop is not None:
            loop.call_soon_threadsafe(executor.clear_drawings_only)

    def _recent(self) -> list[str] | None:
        return self.watcher.recent() if self.watcher is not None else None

    async def _context(self, metrics: Metrics, *, fresh: bool = False) -> screen.ScreenContext:
        cached = self.prefetched
        self.prefetched = None
        if not fresh and cached is not None and cached.age() < PREFETCH_MAX_AGE_S:
            front = await asyncio.to_thread(self.desktop.frontmost_app)
            if front is not None and front.name == cached.app_name:
                self.last_context_ms = 0
                metrics.context_ms.append(0)
                return cached
        started = time.monotonic()
        built = await screen.build_async(self.desktop, self.hand, with_image=self.settings.vision,
                                         work_app=self.work_app, recent=self._recent(),
                                         drawings=self.executor.drawings_digest(), waiting=self._waiting())
        self.last_context_ms = round((time.monotonic() - started) * 1000)
        metrics.context_ms.append(self.last_context_ms)
        return built if fresh else await asyncio.to_thread(self._same_as_cached, built)

    # -- control

    def queue_partial(self, work: Coroutine[Any, Any, Any]) -> asyncio.Task:
        # Keep handles even while no Speculation object exists yet (screen read or local intent).
        job = asyncio.create_task(work)
        self.partial_jobs.add(job)
        job.add_done_callback(self.partial_jobs.discard)
        return job

    def cancel_partials(self) -> None:
        for job in self.partial_jobs:
            job.cancel()
        self.spec_next = self.spec_latest = None
        self.prefetched = None
        self.instant_for = ""
        for plan in (self.speculation, self.spec_overlap):
            if plan is not None:
                plan.cancel()
        self.speculation = self.spec_overlap = None
        for timer in (self.spec_timer, self.fragment_timer, self.early_tail):
            if timer is not None and not timer.done():
                timer.cancel()
        self.fragment = None
        self.spec_timer = self.fragment_timer = self.early_tail = None
        self._voice_reset()

    def stop(self) -> None:
        self.stop_requested = True
        self.pending.clear()
        self.steering.clear()
        self.asked = None
        self.cancel_partials()
        self.executor.stop()
        if self.running is not None and not self.running.done():
            self.running.cancel()
        else:  # nothing runs here, but the app may still show a step as working (one run outside a task, e.g. by
            self.bus.emit("state", state="stopped", detail="")  # opendive bench): stop always brings it back

    def busy(self) -> bool:
        return self.running is not None and not self.running.done()

    def _with_fragment(self, text: str) -> str:
        if self.fragment is not None and time.monotonic() - self.fragment[1] < FRAGMENT_JOIN_S:
            return f"{self.fragment[0]} {text}".strip()
        return text

    def chatting(self) -> bool:
        """The room is talking, not to Pip: several phrases in a row were not for him and none was lately."""
        return (self.chatter_streak >= CHATTER_STREAK
                and time.monotonic() - self.last_accepted_at > ACTIVE_WINDOW_S)  # fmt: skip

    async def speculate(self, text: str, pause: bool = False) -> None:
        """Plan ahead from a partial voice transcript; called on every partial, a few plans a second at most.

        While the room is just talking (see chatting()), only pauses and phrases that name Pip are planned ahead,
        so background conversation does not cost a model call per word.
        """
        capture_rate.RATE.fast()  # the user is talking: Pip may act on the words any moment
        text = self._with_fragment(text)
        if self.instant is not None and self.dictation is None and not self.busy() and self.live_follow is None:
            self.queue_partial(self._instant_step(text))  # tens of ms, alongside the planner's speech-time plan
        if self.live_follow is not None and not self.busy():
            await self._follow_live(text)  # every partial, ~10 a second: the field keeps up with the words
            # and the planner keeps listening: once the words move on to another command, its plan settles the
            # field's text (ending the live words) and starts the next command while the user still talks
        if self.dictation is not None or self.busy() or len(_key(text).split()) < SPECULATE_MIN_WORDS:
            return
        if self.chatting() and not pause and addressing.judge(text) is not addressing.Verdict.FOR_ME:
            return
        if self.voice_at and time.monotonic() - self.voice_at > UTTERANCE_GAP_S:
            self._voice_reset()  # a new request: what an earlier one opened is not this one's to skip
        self.pacer.heard(text)
        reflex = reflexes.match(addressing.strip_name(text), partial=True) if self.settings.reflexes else None
        if reflex is not None:
            action = _canonical(reflex.action)
            if action.kind in ("open_app", "spotlight") and not action.args.get("query"):
                # "open Safari…", "open Spotlight…": known words, no model needed; open it at once, on every partial
                self._reflex_early(action)
        await self._maybe_plan(text, pause)

    async def _maybe_plan(self, text: str, pause: bool = False) -> None:
        """Start a speech-time plan if these words are worth a request now (pacing.Pacer), else look again later."""
        if self.busy():
            return
        now, wait = self.pacer.decide(text, pause)
        if now:
            await self._start_speculation(text, pause)
            return
        if wait is not None:
            self.spec_latest = (text, pause)
            if self.spec_timer is None or self.spec_timer.done():
                self.spec_timer = self.queue_partial(self._speculate_later(wait))

    async def _speculate_later(self, wait: float) -> None:
        await asyncio.sleep(wait)
        self.spec_timer = None  # this timer is over: a "not yet" below may set the next one
        latest, self.spec_latest = self.spec_latest, None
        if latest and not self.busy():
            await self._maybe_plan(*latest)

    async def _start_speculation(self, text: str, pause: bool = False) -> None:
        verdict = addressing.judge(text)
        if verdict is addressing.Verdict.STOP or (verdict is addressing.Verdict.NOT_FOR_ME
                                                  and self._open_question() is None):  # fmt: skip
            return
        if self.speculation is not None and pause and not self.speculation.pause:
            # the user stopped: plan these words as possibly whole, in place of the plan written for "still talking"
            # (its started steps finish; the rest give way to the pause plan)
            self.speculation.cancel()
            self.speculation = None
        if self.speculation is not None:
            if self.speculation.key == _key(text):
                return
            current = self.speculation
            overlap = self.spec_overlap
            if (not current.finished and not current.cancelled and _key(text).startswith(current.key)
                    and time.monotonic() - current.started >= SPECULATE_OVERLAP_S and self.pacer.may_overlap()
                    and (overlap is None or overlap.finished or overlap.cancelled)):
                # the plan in flight is a while old: start one on the newer words alongside it; it goes on, its
                # steps still start (both feed one queue, and no step runs twice)
                self.spec_overlap = current
                self.speculation = None
            elif not current.finished and not current.cancelled and _key(text).startswith(current.key):
                # the user goes on with the same sentence: let the plan being written finish (its first steps open
                # things while the user talks), then plan again on the newest words. Cancelling it on every partial
                # (~3 a second, while the model needs ~0.7 s to its first step) meant nothing ran before the end.
                self.spec_next = (text, pause)
                if not getattr(current, "chained", False):
                    current.chained = True
                    self.queue_partial(self._after_speculation(current))
                return
            if self.speculation is not None:
                self.speculation.cancel()
        if self.voice_at and time.monotonic() - self.voice_at > UTTERANCE_GAP_S:
            self._voice_reset()  # a new request: what an earlier one opened is not this one's to skip
        reflex = reflexes.match(addressing.strip_name(text)) if self.settings.reflexes else None
        if reflex is not None:
            action = _canonical(reflex.action)
            if not (action.kind in ("open_app", "spotlight") and not action.args.get("query")):
                self.speculation = None  # scrolling, a search: instant on the final words anyway
                return
            # an opening ran at once in speculate(); the planner follows the rest of the sentence
        self.spec_started_at = time.monotonic()
        self.pacer.planned(text)
        ctx = await self._context(Metrics())
        if "drawn without accessibility" in ctx.text and not self._reading_ahead:
            # the user may name something only the screenshot shows: read the window's words while they talk
            self._reading_ahead = True
            asyncio.create_task(self._read_ahead())
        self.prefetched = ctx  # the final request starts from the same screen bytes (a prompt-cache hit)
        task = addressing.strip_name(text)
        first = self._first_turn(task, ctx, "voice", pause=pause)
        self.speculation = Speculation(self, text, [*self.memory.history(), first], ctx, pause=pause)
        self.bus.emit("speculating", text=text)

    def early_form(self, item: Action, opened: bool) -> Action | None:
        """The form a planned step may take while the user is still talking, or None to wait for the final words.
        Opening steps run as they are. Spotlight opens and shows the words so far, without Enter. Text typed right
        after an opening step follows the words live, replacing what an earlier partial typed; Enter waits."""
        if _opening(item):
            return item
        if item.kind == "spotlight":
            return Action("spotlight", {**item.args, "enter": False, "live": True})
        if item.kind == "type" and opened:
            return Action("type", {**item.args, "enter": False, "replace": True})
        return None

    async def _read_ahead(self) -> None:
        try:
            await asyncio.to_thread(self.executor.read_ahead)
        finally:
            self._reading_ahead = False

    def _reflex_early(self, action: Action) -> None:
        key = _step_key(action)
        if key in self.voice_claimed or key in self.voice_early or self.busy():
            return
        self.voice_claimed.add(key)
        previous = self.early_tail if self.early_tail is not None and not self.early_tail.done() else None
        self.early_tail = self.queue_partial(self._run_reflex_early(action, previous))

    async def _run_reflex_early(self, action: Action, previous: asyncio.Task | None) -> None:
        with contextlib.suppress(Exception):
            if previous is not None:
                await previous
            if self.busy():
                return
            if previous is None:
                self.executor.reset([])
            self.bus.emit("early_step", label=action.label)
            log.info("opened from half a sentence, no model: %s", action.kind)
            result = await self.executor.run(action, None)
            if result.ok:
                self.voice_at = time.monotonic()
                self.voice_did(action)
                self.voice_early[_step_key(action)] = self.voice_at

    def into_open_spotlight(self, item: Action) -> Action:
        """While the user speaks into a Spotlight opened for them, typing is its query: one plan typing the words into
        "the field" after another put them in Spotlight would enter them twice."""
        if item.kind == "type" and self.executor.spotlight_live:
            args = {"query": item.args.get("text", ""), "enter": bool(item.args.get("enter")), "live": True}
            if item.args.get("follows"):
                args["follows"] = item.args["follows"]
            return Action("spotlight", args, item.sensitive)
        return item

    def voice_did(self, item: Action) -> None:
        """Note a step done while the user speaks. Live text replaces the note of the text it changed."""
        live = item.kind in ("type", "spotlight") and not item.args.get("enter")
        if live and self.voice_done and self.voice_done[-1][0] == f"live {item.kind}":
            self.voice_done[-1] = (f"live {item.kind}", item.label)
        else:
            self.voice_done.append((f"live {item.kind}" if live else item.kind, item.label))

    def _voice_done_block(self) -> str:
        if not self.voice_done or time.monotonic() - self.voice_at > UTTERANCE_GAP_S:
            return ""
        before = ""
        if self.voice_focus_before:
            # an edit ("put an e after tel", "swap the last two letters") done while the user spoke must not be
            # done again on its own result: the request is about the text they saw when they began
            before = (f"\nWhen the user began this request: {self.voice_focus_before}. An edit they ask for applies "
                      "to that text: write the whole new text once (select all and type it, or a new spotlight query); "
                      "if the field already holds that result, the edit is done.")
        steps = "; ".join(f"{n}. {label}" for n, (_, label) in enumerate(self.voice_done[-12:], 1))
        return ("\n\nWhile the user was speaking you already did, in order (it is on the screen now): " + steps
                + ". Go on from there: plan only what comes after, never these again. If the newer words change one "
                "(\"no, not Telegram, …\"), fix it in place: a new spotlight query, or new text in the same field. If "
                "the whole request shows they went the wrong way (it names another app or another kind of item than "
                "they started: a calendar event, not a reminder), leave that (escape, or undo an empty item they made) "
                "and do the request where it belongs. "
                "A type or spotlight step for text already typed gives the whole text the field should hold, from its "
                "first word (\"buy milk\", never \" milk\" or \"milk\"); Pip itself types only what changed."
                + before)

    def _from_earlier_request(self, item: Action, request: str) -> bool:
        """Text to type that is plainly an earlier request's, not this one's: Pip twice filled a new reminder with
        the text of one asked for minutes before, while the user had not said what to write yet."""
        words = _words_of(_typed_text(item))
        if len(words) < 3 or _share(words, request) >= 0.5:
            return False
        earlier = [record.request for record in self.memory.tasks[-LEAK_LOOKBACK:]]
        return any(_share(words, old) >= 0.8 for old in earlier if old)

    def _voice_reset(self) -> None:
        if self.pacer.plans or self.pacer.warmups:
            log.info("utterance: %s", self.pacer.summary())
        self.pacer.new_utterance()
        self.voice_early.clear()
        self.voice_typed = False
        self.voice_done = []
        self.voice_claimed = set()
        self.voice_seen = set()
        self.voice_type_starts = set()
        self.voice_focus_before = None
        self.voice_halted = False
        self.voice_at = 0.0  # no step yet in the next utterance: its partials must not reset it again
        self.executor.spotlight_live = False
        self.executor.live_typed = ""
        self.live_follow = None

    def _final_form(self, item: Action) -> tuple[Action, StepResult | None]:
        """A step of the final plan after speech-time steps: one they already did is not done again (a second ⌘T
        would open another tab, a second Spotlight shortcut would close it); typed words are replaced, not added."""
        item = _canonical(item)
        if item.kind == "spotlight" and not item.args.get("query") and self.voice_claimed:
            spotlight_key = _step_key(Action("spotlight", {"query": "", "enter": False}))
            if spotlight_key in self.voice_claimed:
                return item, StepResult(True, "done while you were speaking")
        if not self.voice_early and not self.voice_typed:
            return item, None
        if _opening(item) and _step_key(item) in self.voice_early:
            return item, StepResult(True, "done while you were speaking")
        if self.voice_typed and item.kind == "type":
            return Action("type", {**item.args, "replace": True}, item.sensitive), None
        if item.kind == "spotlight":
            return Action("spotlight", {**item.args, "live": True}, item.sensitive), None
        return item, None

    def set_instant(self, on: bool) -> None:
        """Turn the local half-sentence model on (it starts loading) or off (its process exits, freeing the GPU)."""
        if on and intents.ENABLED:
            if self.instant is None:
                self.instant = intents.Instant()
            with contextlib.suppress(Exception):
                self.instant.start()
        else:
            if self.instant is not None:
                self.instant.close()
            intents.stop_server()
            self.instant = None

    async def _instant_step(self, text: str) -> None:
        """Start the one safe first step the half-said words already ask for, before any cloud model answers (the
        planner's first line comes ~0.6 s after the words; the embedding model answers in ~20 ms)."""
        words = _key(text)
        if not words or (self.instant_for and words.startswith(self.instant_for)):
            return  # this utterance already got its instant step
        with contextlib.suppress(Exception):
            front = await asyncio.to_thread(self.desktop.frontmost_app)
            action = await self.instant.step(text, front.name if front is not None else None)
            if action is None or self.busy() or (self.instant_for and words.startswith(self.instant_for)):
                return
            early = self.early_form(action, opened=False)
            if early is None or _step_key(action) in self.voice_early or _step_key(action) in self.voice_claimed:
                return
            self.voice_claimed.add(_step_key(action))
            self.instant_for = words
            self.bus.emit("early_step", label=early.label)
            log.info("instant step from half a sentence: %s", early.kind)
            result = await self.executor.run(early, None)
            if result.ok:
                self.voice_at = time.monotonic()
                self.voice_early[_step_key(action)] = self.voice_at

    async def _after_speculation(self, spec: Speculation) -> None:
        with contextlib.suppress(Exception):
            await spec.task
            for _, step in list(spec.early):  # the next plan is told what these did, so it does not redo them
                await step
        latest, self.spec_next = self.spec_next, None
        if latest and self.speculation is spec and not self.busy():
            await self._maybe_plan(*latest)

    async def _follow_live(self, text: str) -> None:
        """Keep the field opened while the user talks in step with their words: what follows the anchor the plan
        named goes in at once, replacing what an earlier partial put there (Skydive's live typing: text arrives in
        deltas before the request is complete)."""
        follow = self.live_follow
        if follow is None or self.live_lock.locked():
            return
        tail = _after_anchor(text, follow["anchor"])
        if not tail or tail == follow["typed"]:
            return
        async with self.live_lock:
            follow["typed"] = tail
            if follow["kind"] == "spotlight":
                action = Action("spotlight", {"query": tail, "enter": False, "live": True})
            else:
                action = Action("type", {"text": tail, "enter": False, "replace": True})
            with contextlib.suppress(Exception):
                result = await self.executor.run(action, None)
                if result.ok:
                    self.voice_typed, self.voice_at = True, time.monotonic()
                    self.voice_did(action)

    def _take_speculation(self, final_text: str) -> Speculation | None:
        older, self.spec_overlap = self.spec_overlap, None
        if older is not None and older is not self.speculation:
            older.cancel()  # its steps that ran are known; the final plan does the rest
        spec, self.speculation = self.speculation, None
        if spec is None:
            return None
        # A partial "continue ..." is not permission to bring back a paused task.
        if self.progress and self._continuation(addressing.strip_name(final_text)):
            spec.cancel()
            return None
        if spec.matches(final_text) and not (spec.finished and spec.unfinished_end and not spec.pause):
            return spec
        # (a plan that ended "the request is not finished" would only cost a round: plan the final words afresh)
        spec.cancel()
        return None

    async def submit(self, task: str, source: str = "typed") -> None:
        """Entry point for every request. Voice goes through the addressing check first."""
        self.loop = asyncio.get_running_loop()
        # A plain "no" is a refusal on a review card, even though addressing normally
        # filters it out. Never combine a review answer with an earlier partial.
        if source == "voice" and self.voice_answer is not None and self.voice_answer(task):
            self.fragment = None
            if self.fragment_timer is not None:
                self.fragment_timer.cancel()
            return
        if source == "voice" and self.dictation is not None:
            await self._dictate(task)
            return
        if source == "voice":
            joined = self._with_fragment(task)
            self.fragment = None
            if self.fragment_timer is not None:
                self.fragment_timer.cancel()
            # a phrase cut off mid-sentence is not held back by its last word (a word list per language): the
            # planner says so ("ignore: unfinished"), and the words then wait to join the next phrase (see _run)
            task = joined
        await self._submit_now(task, source)

    async def _submit_now(self, task: str, source: str) -> None:
        spec = self._take_speculation(task) if source == "voice" else None
        if spec is None and self.speculation is not None:
            self.speculation.cancel()
            self.speculation = None
        if source == "voice":
            verdict = addressing.judge(task)
            if verdict is addressing.Verdict.NOT_FOR_ME and self._open_question() is not None:
                verdict = addressing.Verdict.ASK_PLANNER  # "yes", "ok": the answer to Pip's own question
            self.bus.emit("heard", text=task, verdict=verdict.value)
            if verdict is addressing.Verdict.NOT_FOR_ME:
                return
            if verdict is addressing.Verdict.STOP and self.busy():
                self.stop()
                return
            # idle: "pause it" / "stop the music" is a request about the screen, so the planner decides
            if verdict is addressing.Verdict.FOR_ME:
                task = addressing.strip_name(task)
                if self.busy():
                    self.steer(task)  # "Pip, use the other window": the task goes on, adjusted
                    return
            elif self.busy():
                # chatter while working must not cancel the task: decide about it afterwards. The user repeating
                # the request because Pip was slow is not a second request (it made two identical reminders)
                if not self._repeats(task, [self.current_request, *self.pending]):
                    self.pending = (self.pending + [task])[-MAX_PENDING:]
                return
        if self.busy() and source == "typed":
            self.steer(task)  # typing while it works adjusts the task (zicojiao's steering): stop is the stop button
            return
        if self.busy():
            self.stop()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.running
        if spec is not None and not self.busy():
            spec.adopted = True
            self.bus.emit("speculation_used", text=task, head_start_ms=round((time.monotonic() - spec.started) * 1000))
        elif spec is not None:
            spec.cancel()
            spec = None
        self.running = asyncio.create_task(self._run_then_pending(task, source, spec))

    @staticmethod
    def _repeats(task: str, earlier: list[str]) -> bool:
        """Is `task` the same request again (its words, near matches counted, are mostly in one already in hand)?
        One that adds words (what the reminder should say) is a request of its own."""
        words = _words_of(task)
        return bool(words) and any(old and _share(words, old) >= 0.8 for old in earlier)

    def steer(self, text: str) -> None:
        """A correction for the running task. The step in progress finishes, the rest of its batch is dropped, and the
        next round plans with these words and a fresh look, without starting the task over."""
        self.steering.append(text.strip())
        if self.progress and self.progress_goal == self.round_goal:
            self.progress_corrections = (*self.progress_corrections, text.strip())
        self.bus.emit("steered", text=text.strip())
        log.info("steered: %s", privacy.shown(text.strip(), 120))

    async def _run_then_pending(self, task: str, source: str, spec: Speculation | None = None) -> None:
        self.executor.refused_targets.clear()  # a checked click may be refused once per task
        try:
            await self.run(task, source, spec)
        finally:
            # the request is over. Spotlight still open and waiting means the words for it may come as the next
            # phrase (the recognizer often splits "open Spotlight … and type Telegram" in two): keep it for that
            if not self.executor.spotlight_live:
                self._voice_reset()
            self.live_follow = None
            self.instant_for = ""
        if self.steering and not self.stop_requested:  # came in as the task ended: do them next
            self.pending, self.steering = [*self.steering, *self.pending], []
        while self.pending and not self.stop_requested:
            nxt = self.pending.pop(0)
            if self._repeats(nxt, [self.current_request]):
                log.info("a repeat of the request just done: not run again")
                continue
            token = companion.brief.set(companion.Brief())
            try:
                await self.run(nxt, "voice")
            finally:
                companion.brief.reset(token)

    # -- one task

    async def run(self, task: str, source: str = "typed", spec: Speculation | None = None) -> str:
        metrics = Metrics()
        self.stop_requested = False
        self.executor.current_task += 1
        accepted_before = self.last_accepted_at
        self.executor.focus = None
        self.bus.emit("task", text=task, source=source)
        self.bus.emit("state", state="thinking", detail=task)
        record = TaskRecord(task, [], "")
        state, summary = "done", ""
        try:
            summary = await self._run(task, source, metrics, record, spec)
            if summary == "Stopped" or summary.startswith("Stopped:") or summary == "Stopped after too many rounds":
                state = "stopped"
            if summary.startswith("ignored:"):
                state = "ignored"
                if source == "voice":
                    self.chatter_streak += 1
                if source == "voice" and _UNFINISHED.search(summary):
                    self.fragment = (task, time.monotonic())
        except asyncio.CancelledError:
            state, summary = "stopped", "Stopped"
        except PlannerError as error:
            state, summary = "error", " ".join(privacy.redact(error).split())[:280]
        except Exception as error:
            log.exception("the task failed")
            state, summary = "error", privacy.redact(f"{type(error).__name__}: {error}")
        finally:
            if state != "ignored":
                if source == "voice":
                    self.attention = None
                self.chatter_streak = 0
                self.last_accepted_at = max(time.monotonic(), accepted_before)
                record.outcome = record.outcome or summary
                with contextlib.suppress(Exception):  # learning is best effort, never a reason to fail a task
                    if self.app_memory.learn(record):
                        log.info("learned how a request went in %s: %s", record.apps[0], privacy.shown(record.request, 60))
                self.memory.add(record)
            self.bus.emit("state", state=state, detail=summary)
            log.info("task: %s, first token %s ms, first action %s ms, total %s ms, %d rounds, %d steps (%d failed, %d "
                     "early), context %s ms", state, metrics.ms(metrics.first_token), metrics.ms(metrics.first_action),
                     metrics.ms(time.monotonic()), metrics.rounds, metrics.actions, metrics.failures, metrics.early,
                     metrics.context_ms)  # fmt: skip
            self.bus.emit(
                "metrics",
                ttft_ms=metrics.ms(metrics.first_token),
                first_action_ms=metrics.ms(metrics.first_action),
                total_ms=metrics.ms(time.monotonic()),
                actions=metrics.actions,
                failures=metrics.failures,
                rounds=metrics.rounds,
                early_steps=metrics.early,
                context_ms=metrics.context_ms,
                planner=self.planner.name if metrics.via == "planner" else "reflex (no model call)",
                model_speed=self.settings.model_speed.value,
                action_speed=self.settings.action_speed.value,
                ignored=state == "ignored",
            )
        return summary

    async def _run(self, task: str, source: str, metrics: Metrics, record: TaskRecord,
                   spec: Speculation | None = None) -> str:  # fmt: skip
        self.current_request = task
        options = companion.brief.get()
        reflex = reflexes.match(task) if self.settings.reflexes and spec is None and not options.reference and not options.think else None
        if reflex is not None:
            self.executor.reset([])
            self.bus.emit("title", text=reflex.title)
            metrics.first_action = time.monotonic()
            self.bus.emit("state", state="acting")
            action, result = self._final_form(reflex.action)
            if result is None:
                result = await self.executor.run(action, reflex.app)
            metrics.actions += 1
            if result.ok:
                metrics.via = "reflex"
                record.turns = [Turn("user", f"## User request\n{task}"),
                                Turn("assistant", f'{{"title":{json.dumps(reflex.title)}}}\n{{"done":"ok"}}')]  # fmt: skip
                record.outcome = reflex.title
                return reflex.title
            if result.declined or result.stopped or self.stop_requested:
                return "Stopped"
            log.info("reflex %r failed (%s); asking the planner", reflex.title, privacy.shown(result.detail))
            self.bus.emit("state", state="thinking", detail=task)

        if spec is not None:
            ctx, turns, first = spec.ctx, list(spec.turns), spec.turns[-1]
            self.last_context_ms = 0
            metrics.context_ms.append(0)
        else:
            ctx = await self._context(metrics)
            first = self._first_turn(task, ctx, source, final=True)
            turns = [*self.memory.history(), first]
        window = TaskWindow(record, turns)
        record.apps = [ctx.app_name] if ctx.app_name else []
        frontmost = ctx.app_name
        strong = options.think
        started_task, idle_rounds, pushed_back = time.monotonic(), 0, False
        # Keep a resumed task's original constraints even if intermediate requests rotated out of history.
        resuming = bool(frontmost and frontmost == self.progress_app and self._continuation(task)
                        and self._open_progress(frontmost, task))
        goal = (self.progress_goal or task) if resuming else task
        prior = self.progress_corrections if resuming else ()
        verified_blind = asked_again = False
        max_rounds, max_time = self.settings.max_rounds, MAX_TASK_S
        # The typed /long command grants a larger budget to this task alone.
        # Deliberately configured harness limits still take precedence.
        if options.extended and source == "typed":
            if "OPENDIVE_MAX_TASK_S" not in os.environ and max_time == 900:
                max_time = 8 * 3600
            if "OPENDIVE_MAX_ROUNDS" not in os.environ and max_rounds == 60:
                max_rounds = 1920
        for round_index in range(max_rounds):
            if time.monotonic() - started_task >= max_time:
                return f"Stopped: the task ran for {max_time // 60:.0f} minutes"
            if idle_rounds >= MAX_IDLE_ROUNDS:
                return f"Stopped: {MAX_IDLE_ROUNDS} rounds in a row got nothing done"
            # Escalate once on the third round. Repeated thinking pauses break the flow.
            # only for work the planner itself called long by writing a checklist for it (a three-box flowchart
            # paid a 6.5 s thinking pause on its sixth round for nothing)
            long_task = self.progress is not None and self.progress_at >= started_task
            strong = strong or (LONG_TASK_STRONG and long_task and round_index == LONG_TASK_ROUND)
            metrics.rounds = round_index + 1
            self.executor.reset(ctx.elements)
            self.executor.points_per_pixel = ctx.points_per_pixel
            self.executor.planned_window = ctx.window_frame
            replay = spec if round_index == 0 else None
            self.round_goal = goal
            self.round_corrections = (*prior, *record.corrections)
            outcome = await self._round(turns, frontmost, metrics, replay, strong)
            if self.progress_at >= started_task or resuming:
                self.progress_goal = goal
                self.progress_corrections = (*prior, *record.corrections, *self.steering)
            self._log_round(round_index, outcome, strong, replay is not None)
            self._journal(task, round_index, outcome)
            strong = outcome.failed and not outcome.refused
            idle_rounds = 0 if outcome.actions and not outcome.failed else idle_rounds + 1
            assistant = Turn("assistant", outcome.text or '{"done":""}')
            record.turns.append(assistant)
            if outcome.said:
                self.last_reply_at = time.monotonic()
            if outcome.ignored is not None and replay is not None and source == "voice" \
                    and _UNFINISHED.search(outcome.ignored):  # fmt: skip
                # a plan written while the user was still talking ignored the words as unfinished ("cut off
                # mid-sentence"), and the final words were the same: they are finished now, so they are planned
                # again as such. Replaying that ignore made the user repeat a request two or three times
                log.info("the speech-time plan ignored the words as unfinished; planning the final words again")
                ctx = await self._context(metrics)
                first = self._first_turn(task, ctx, source, final=True)
                turns = [*self.memory.history(), first]
                window = TaskWindow(record, turns)
                frontmost = ctx.app_name
                continue
            if outcome.ignored is not None:
                return f"ignored: {outcome.ignored}"
            if outcome.stopped or self.stop_requested:
                return "Stopped"
            if outcome.declined:
                return "Stopped: you declined a step"
            if outcome.question:
                if self.question_handler is None:
                    self.asked = (outcome.question, task[:200], time.monotonic())
                    return outcome.question
                reply = await self.question_handler(outcome.question)
                if not reply or self.stop_requested:
                    return "Stopped: no answer"
                # Preserve the question and reply through history folding and subsequent interruptions.
                self.steer(f"Answer to {outcome.question!r}: {reply}")
                outcome.check = "the user answered your question"
                idle_rounds = 0
                self.bus.emit("state", state="thinking", detail=outcome.check)
            if self.steering and not outcome.failed:  # words came in while it finished: one more round for them
                outcome.done, outcome.check = None, outcome.check or "the user added to the request"
            if outcome.done is not None and not outcome.failed and not verified_blind and any(
                    UNSEEN_TEXT in line for line in outcome.results):  # fmt: skip
                # text went where no field reports it (an app's own console, a canvas): "done" is a guess until the
                # screen is seen. A Blender console stuck on an unfinished block once swallowed a script, and the
                # planner said done. One look, once per task.
                verified_blind = True
                # worded as a look, not a doubt: "check it took effect (output, errors)" made the planner, on a web
                # prompt box whose text was plainly there, decide the typing failed, go back and search the web
                outcome.done, outcome.check = None, (
                    "one look before done: the typed text went into a field that does not report its text (a web "
                    "page, a canvas, a console). If the screenshot shows it where the user wanted it, the request is "
                    "done: answer done. Only if it is missing or stuck (a console waiting on an unfinished block), fix "
                    "that. Do nothing the user did not ask for.")
            open_parts = self._open_parts(started_task)
            if outcome.done is not None and not outcome.failed and open_parts and not pushed_back \
                    and not any(t.rstrip().endswith(QUESTION_MARKS) for t in (outcome.done, *outcome.said[-1:])):
                # "done" with parts still open on its own checklist (Freefall verifies a done claim too): once per task
                pushed_back = True
                ctx = await self._context(metrics, fresh=True)
                follow = Turn("user", results_message(outcome.results, ctx.text, self.progress) + "\n\nYour checklist "
                              "still has open parts:\n" + "\n".join(open_parts) + "\nFinish them now, or update the "
                              "checklist if they are no longer needed, then end with done.", ctx.image)  # fmt: skip
                turns = window.advance(follow, outcome.results, [])
                frontmost = ctx.app_name
                continue
            if outcome.done is not None and not outcome.failed:
                self.last_reply_at = time.monotonic()
                # the request ended on a question: in its done line, or in the last thing it said ("What should the
                # text say?" then done "Waiting for the text")
                asked = next((text.strip() for text in [outcome.done, *outcome.said[-1:]]
                              if text and text.rstrip().endswith(QUESTION_MARKS)), None)  # fmt: skip
                self.asked = (asked[:200], task[:200], time.monotonic()) if asked else None
                if asked:
                    self.bus.emit("follow_up", text=asked)
                record.succeeded = outcome.actions > 0
                summary = outcome.done or "Done"
                record.outcome = " / ".join([*outcome.said, summary])[:400]
                return summary
            if outcome.check is None and not outcome.failed and outcome.bad_lines:
                # a line could not be read (JSON broken by the code or text inside it): the plan lost steps, so the
                # request is not done. Before, the round ended as "Done" after the lines that did parse.
                outcome.check = "some plan lines could not be read: write them again as valid JSON"
            if outcome.check is None and not outcome.failed and outcome.actions == 0 and not outcome.said \
                    and (round_index > 0 or outcome.prose) and not asked_again:
                # an empty answer in the middle of a task: ask once more rather than end it with an error
                asked_again = True
                outcome.check = "your last answer had no action and no done line: answer with the next action lines"
            if outcome.check is None and not outcome.failed:
                if outcome.actions == 0 and not outcome.said:
                    words = " ".join(line for line in outcome.prose_words if not line.startswith(("[", "```")))
                    if outcome.prose and words:
                        # asked again and still words, not steps: they are its answer (why it is stuck, what it
                        # needs). Shown to the user instead of "the planner returned no usable plan"
                        record.outcome = words[:400]
                        return words[:300]
                    raise PlannerError("the planner returned no usable plan")
                record.succeeded = outcome.actions > 0
                return "Done"
            self.bus.emit("state", state="thinking", detail=outcome.check or "Re-checking")
            ctx = await self._context(metrics, fresh=True)
            frontmost = ctx.app_name
            if ctx.app_name and ctx.app_name not in record.apps:
                record.apps.append(ctx.app_name)
            progress = self.progress if self.progress_at >= started_task else None
            if resuming:
                # The eight-hour limit governs admission, not continuity inside an already accepted task.
                progress = f"{self.progress}\nOriginal request: {goal}"
                if prior:
                    progress += "\nEarlier user corrections:\n" + "\n".join(prior)
            message = results_message(outcome.results, ctx.text, progress)
            said, self.steering = self.steering, []
            if said:
                message += ("\n\n## The user added, while you were working\n" + "\n".join(f"- {s}" for s in said)
                            + "\nFollow this from here on: it changes the request; keep what is already done if it "
                            "still fits.")  # fmt: skip
            follow = Turn("user", message, ctx.image, previews=ctx.previews)
            turns = window.advance(follow, outcome.results, said)
            if self.progress_at >= started_task or resuming:
                self.progress_corrections = (*prior, *record.corrections)
        return "Stopped after too many rounds"

    def _journal(self, task: str, round_index: int, outcome: RoundOutcome) -> None:
        """One line per planner round in ~/Library/Logs/OPENDIVE/tasks/<day>.jsonl: its timings and outcome, and with
        OPENDIVE_LOG_TEXT=1 also the request, what the planner wrote and what came of it. Local only; the last 14
        days are kept."""
        if not JOURNAL:
            return
        with contextlib.suppress(Exception):
            folder = JOURNAL_DIR
            folder.mkdir(parents=True, exist_ok=True)
            day = time.strftime("%Y-%m-%d")
            start = outcome.timing.get("started")
            entry = {"at": time.strftime("%H:%M:%S"), "round": round_index + 1, "steps": outcome.actions,
                     "look_ms": self.last_context_ms,
                     "done": outcome.done is not None, "check": outcome.check is not None, "failed": outcome.failed,
                     "timing_ms": {k: (round((v - start) * 1000) if v and start else None)
                                   for k, v in outcome.timing.items() if k != "started"}}  # fmt: skip
            if privacy.LOG_TEXT:  # the request, the plan and the results only when the user turned text logging on
                entry.update(task=task[:300], plan=outcome.text[:6000], results=outcome.results[:60],
                             done_text=outcome.done, check_text=outcome.check, progress=self.progress)
            with (folder / f"{day}.jsonl").open("a", encoding="utf-8") as out:
                out.write(json.dumps(entry, ensure_ascii=False) + "\n")
            for old in sorted(folder.glob("*.jsonl"))[:-14]:
                old.unlink()

    # -- background waits ("download it, and unzip it when it is done" while doing other things)

    def add_watch(self, a: dict) -> None:
        condition = {key: a.get(key) for key in ("file", "title", "element", "gone", "app") if a.get(key)}
        now = time.monotonic()
        self.watches.append(Watch(condition, a["then"], now, now + a["timeout_s"]))
        self.bus.emit("watch", text=self.watches[-1].describe(now))
        if self.watch_loop is None or self.watch_loop.done():
            self.watch_loop = asyncio.create_task(self._watch_loop())

    def _waiting(self) -> list[str]:
        now = time.monotonic()
        return [w.describe(now) for w in self.watches]

    def _watch_met(self, condition: dict) -> bool:
        if condition.get("file"):
            return file_ready(condition["file"])
        met, _ = self.executor._condition(condition)
        return met

    async def _watch_loop(self) -> None:
        while self.watches:
            await asyncio.sleep(WATCH_POLL_S)
            for watch in list(self.watches):
                if time.monotonic() > watch.deadline:
                    self.watches.remove(watch)
                    self.bus.emit("say", id=f"watch-{id(watch)}", text=f"Stopped waiting: {watch.then}"[:200])
                    continue
                try:
                    met = await asyncio.to_thread(self._watch_met, watch.condition)
                except Exception:  # noqa: BLE001 - a failed look is retried next second
                    log.debug("watch check failed", exc_info=True)
                    continue
                if met:
                    self.watches.remove(watch)
                    self.bus.emit("watch_done", text=watch.then)
                    self._run_follow_up(watch.then)

    def _run_follow_up(self, text: str) -> None:
        """Run a background wait's follow-up now, or right after the task in progress."""
        if self.busy():
            self.pending.append(text)
        else:
            self.running = asyncio.create_task(self._run_then_pending(text, "typed"))

    # -- dictation

    def start_dictation(self, translate_to: str | None = None, style: str | None = None) -> None:
        self.dictation = Dictation(translate_to, style)
        label = "Dictating" + (f" → {translate_to}" if translate_to else "")
        self.bus.emit("title", text=label)
        self.bus.emit("dictation", active=True, translate_to=translate_to)

    def stop_dictation(self) -> None:
        if self.dictation is not None:
            self.dictation = None
            self.bus.emit("dictation", active=False)
            self.bus.emit("state", state="done", detail="Dictation finished")

    async def _dictate(self, phrase: str) -> None:
        """One spoken phrase while dictating: typed (translated, cleaned up), an edit of earlier text, or the end."""
        dictation = self.dictation
        if dictation is None:
            return
        async with dictation.lock:  # phrases arrive faster than the model answers: keep their order
            started = time.monotonic()
            translate = (f"Translate it into {dictation.translate_to} if it is in another language."
                         if dictation.translate_to else "Keep the language the user speaks.")  # fmt: skip
            system = DICTATION_SYSTEM.replace("{translate}", translate)
            if dictation.style:
                system += f"\nStyle of the text: {dictation.style}."
            prompt = f"Text so far (its end):\n{dictation.typed[-1500:]}\n\nSpoken phrase:\n{phrase}"
            try:
                reply = await self.planner.quick(system, prompt, None, self.settings.model_speed)
            except Exception as error:  # noqa: BLE001
                self.bus.emit("say", id="dictation-error", text=privacy.redact(f"Dictation failed: {error}")[:200])
                return
            action = _first_json(reply) or {"text": reply.strip()}
            if action.get("end"):
                self.stop_dictation()
                return
            if action.get("command"):
                self.stop_dictation()
                await self.submit(str(action["command"]), "voice")
                return
            if isinstance(action.get("edit"), dict):
                find, replace = str(action["edit"].get("find", "")), str(action["edit"].get("replace", ""))
                done = await asyncio.to_thread(self.desktop.replace_text, find, replace)
                if done:
                    dictation.typed = dictation.typed.replace(find, replace, 1)
                else:
                    self.bus.emit("say", id="dictation-edit", text=f"I could not find “{find[:60]}” in the text")
                self.bus.emit("dictated", kind="edit", find=find, replace=replace, ok=done,
                              ms=round((time.monotonic() - started) * 1000))  # fmt: skip
                return
            text = "\n" if action.get("newline") else str(action.get("text", ""))
            if not text:
                return
            if dictation.typed and not dictation.typed.endswith((" ", "\n")) and not text.startswith((" ", "\n")) \
                    and text[0] not in ".,!?;:)»”":  # fmt: skip
                text = " " + text
            await asyncio.to_thread(self.desktop.type_text, text)
            dictation.typed += text
            self.bus.emit("dictated", kind="text", text=text, ms=round((time.monotonic() - started) * 1000))

    def _surprise(self, item: Action, frontmost: str | None, version: int) -> str | None:
        """A change the step should not have caused: another app jumping forward, a window from a third app."""
        for change in self.watcher.since(version):
            if change.app in SELF_APPS:
                continue
            if change.kind == "front" and item.kind not in SWITCHING_KINDS and change.app != frontmost:
                return change.text
            if change.kind == "open" and change.app not in (frontmost, self.work_app) \
                    and item.kind not in ("open_app", "open_url", "spotlight"):  # fmt: skip
                return change.text
        return None

    def _caption_anchor(self) -> dict[str, float]:
        point = self.executor.focus
        if point is None:
            try:
                point = self.desktop.mouse_position()
            except Exception:  # noqa: BLE001
                return {}
        return {"x": round(point[0], 1), "y": round(point[1], 1)}

    def _log_round(self, index: int, outcome: RoundOutcome, strong: bool, replayed: bool) -> None:
        """One line per planner round: where a task's seconds went (the planner's first token, its whole plan, the
        steps), so a slow task can be read from the log."""
        t = outcome.timing
        started = t.get("started")
        if started is None:
            return

        def ms(at: float | None) -> str:
            return "-" if at is None else f"{(at - started) * 1000:.0f}"

        ending = ("done" if outcome.done is not None else "check" if outcome.check is not None else
                  "ignored" if outcome.ignored is not None else "failed" if outcome.failed else "steps")  # fmt: skip
        model = getattr(self.planner, "escalate_model", None) if strong else None
        log.info("round %d: %s%s, first token %s ms, plan %s ms, round %s ms, %d steps, ended: %s", index + 1,
                 "replayed speculation" if replayed else self.planner.name, f" (stronger: {model})" if model else "",
                 ms(t.get("first_token")), ms(t.get("streamed")), ms(time.monotonic()), outcome.actions, ending)  # fmt: skip

    async def _round(self, turns: list[Turn], frontmost: str | None, metrics: Metrics,
                     spec: Speculation | None = None, strong: bool = False) -> RoundOutcome:  # fmt: skip
        outcome = RoundOutcome()
        outcome.timing = {"started": time.monotonic(), "first_token": None, "streamed": None}
        stream_result = StreamResult()
        queue: asyncio.Queue[Any] = asyncio.Queue()
        consumed_lines: list[str] = []
        idle = asyncio.Event()  # the consumer has caught up: live captions may show
        live = {"id": None, "text": ""}

        def stream_caption(buffer: str) -> None:
            if not idle.is_set() or not queue.empty():
                return
            text = partial_say(buffer)
            if not text or text == live["text"]:
                return
            if live["id"] is None:
                self.say_ids += 1
                live["id"] = f"c{self.say_ids}"
            live["text"] = text
            self.bus.emit("say_partial", id=live["id"], text=text, **self._caption_anchor())

        async def produce() -> None:
            splitter = LineSplitter()
            try:
                source = spec.replay(stream_result) if spec is not None else self.planner.stream(
                    turns, self.settings.model_speed, stream_result, **({"strong": True} if strong else {}))
                async for chunk in source:
                    if outcome.timing["first_token"] is None:
                        outcome.timing["first_token"] = time.monotonic()
                    if metrics.first_token is None:
                        metrics.first_token = time.monotonic()
                    for line in splitter.feed(chunk):
                        await queue.put(line)
                    stream_caption(splitter.buffer)
                for line in splitter.flush():
                    await queue.put(line)
            except PlannerError as error:
                await queue.put(error)
            finally:
                outcome.timing["streamed"] = time.monotonic()
                await queue.put(None)
                if spec is not None:
                    spec.cancel()

        early = list(spec.early) if spec is not None else []
        early_index = 0
        seen_version = self.watcher.version if self.watcher is not None else 0
        producer = asyncio.create_task(produce())
        try:
            while True:
                idle.set()
                line = await queue.get()
                idle.clear()
                if line is None:
                    break
                if isinstance(line, PlannerError):
                    if outcome.actions == 0 and outcome.done is None:
                        raise line
                    outcome.results.append(f"planner stream broke: {line}")
                    outcome.failed = True
                    break
                try:
                    item = parse_line(line)
                except PlanError as error:
                    outcome.results.append(f"ignored a bad line ({error}): {line[:120]}")
                    outcome.bad_lines += 1
                    consumed_lines.append(line)
                    continue
                if item is None:
                    if line.strip():
                        outcome.prose = True  # words outside the plan's lines: an answer that forgot the format
                        outcome.prose_words.append(line.strip())
                    continue
                consumed_lines.append(line)
                if isinstance(item, Ignore):
                    if not consumed_lines[:-1]:
                        outcome.ignored = item.reason
                        break
                elif isinstance(item, Title):
                    self.bus.emit("title", text=item.text)
                elif isinstance(item, Say):
                    caption_id = live["id"]
                    if caption_id is None:
                        self.say_ids += 1
                        caption_id = f"c{self.say_ids}"
                    live["id"], live["text"] = None, ""
                    outcome.said.append(item.text)
                    self.bus.emit("say", id=caption_id, text=item.text, **self._caption_anchor())
                elif isinstance(item, Remember):
                    if self.long_term.remember(item.fact):
                        self.bus.emit("remembered", text=item.fact)
                elif isinstance(item, Progress):
                    self.progress, self.progress_at = item.text, time.monotonic()
                    self.progress_app = frontmost
                    # Commit the whole checkpoint before a cancellable step in this same round.
                    self.progress_goal = self.round_goal
                    self.progress_corrections = self.round_corrections
                    self.bus.emit("progress", text=item.text)
                elif isinstance(item, Ask):
                    outcome.question = item.text
                    break
                elif isinstance(item, Check):
                    outcome.check = item.reason
                    break
                elif isinstance(item, Done):
                    outcome.done = item.summary
                    break
                elif isinstance(item, Action):
                    if metrics.first_action is None:
                        metrics.first_action = time.monotonic()
                        self.bus.emit("state", state="acting")
                    result = None
                    if early_index < len(early) and line == early[early_index][0]:
                        result = await early[early_index][1]  # already started while the user was talking
                        early_index += 1
                        if result is not None:
                            metrics.early += 1
                    else:
                        for _, pending in early[early_index:]:
                            await pending
                        early_index = len(early)
                    if result is None and self._from_earlier_request(item, self.current_request):
                        result = StepResult(False, "not typed: this text belongs to an earlier request, not to this "
                                                   "one. Type only what the user asks for now; if they have not said "
                                                   "what to write, ask them")  # fmt: skip
                    if result is None:
                        item, result = self._final_form(item)
                    if result is None:
                        result = await self.executor.run(item, frontmost)
                    outcome.actions += 1
                    metrics.actions += 1
                    outcome.results.append(f"{item.label}: {'ok' if result.ok else 'FAILED'} - {result.detail}")
                    if self.steering and result.ok:  # the user redirected the task: plan the rest anew
                        outcome.check = "the user added to the request"
                        outcome.results.append("STOPPED here: the user added to the request (below)")
                        break
                    front = await asyncio.to_thread(self.desktop.frontmost_app)
                    if front is not None and front.name not in SELF_APPS:
                        self.work_app = self.executor.work_app = front.name
                    if self.watcher is not None and result.ok:
                        await asyncio.to_thread(self.watcher.poll)
                        surprise = self._surprise(item, frontmost, seen_version)
                        seen_version = self.watcher.version
                        if surprise is not None:  # do not press on blindly: look again and replan at once
                            outcome.check = f"the screen changed unexpectedly: {surprise}"
                            outcome.results.append(f"STOPPED before the next step: {outcome.check}")
                            break
                    if item.kind in ("open_app", "open_url", "spotlight", "focus_window"):
                        frontmost = front.name if front is not None else frontmost
                    if not result.ok:
                        metrics.failures += 1
                        outcome.failed = True
                        # a guard that held a step back ("nothing was clicked; look again") needs a fresh look, not
                        # the slower, thinking model: the everyday planner sees the new screen and goes on
                        outcome.refused = (REFUSED_HINT in result.detail or "the screen is not the one" in result.detail
                                           or item.kind == "wait_for")  # a wait that did not see it: look, not think
                        outcome.declined = result.declined
                        outcome.stopped = result.stopped
                        break
        finally:
            if not producer.done():
                producer.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await producer
        outcome.text = "\n".join(consumed_lines)
        return outcome
