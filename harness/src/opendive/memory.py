"""Memory: what OPENDIVE remembers between requests.

Active work keeps the request, corrections, rolling results and recent screens. Between tasks we keep the
last request in detail and a cacheable log of recent work, including app names but no old screenshots.

Long-term memory - short facts kept across sessions in ~/.opendive/memory.md: written by the planner with
{"remember": "..."} lines (or by hand), read into every request.
"""

from __future__ import annotations

import contextlib
import json
import re
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from opendive.planner import Turn

LONG_TERM_FILE = Path.home() / ".opendive" / "memory.md"
MAX_FACTS = 60
LOG_TASKS = 30  # earlier tasks in the session log (older ones drop in blocks of LOG_BLOCK)
LOG_BLOCK = 10
ACTIVE_FRAMES = 3  # current screen and at most two preceding rounds
MAX_DIGEST_CHARS = 2500  # screen digests stored in history are trimmed to this


@dataclass
class TaskRecord:
    request: str
    turns: list[Turn]
    outcome: str
    started: float = field(default_factory=time.time)
    apps: list[str] = field(default_factory=list)
    succeeded: bool = False  # ended with "done" after steps that all passed

    summary: str = field(default="", init=False)
    corrections: list[str] = field(default_factory=list, init=False)

    def log_line(self) -> str:
        """One entry of the session log: when, where, what was asked, what came of it, and the steps without their
        content (what was typed or searched stays with that request)."""
        clock = time.strftime("%H:%M", time.localtime(self.started))
        first = next((t.text for t in self.turns if t.role == "user"), "")
        where = _where(first).strip().strip("()") or (f"in {', '.join(self.apps[:3])}" if self.apps else "")
        plans = [t.text for t in self.turns if t.role == "assistant"]
        steps = [_step_gist(line) for plan in plans for line in _actions(plan)][:8]
        did = f"; steps: {' · '.join(steps)}" if steps else ""
        return f"[{clock}] {where} | user: {self.request[:160]} -> {self.outcome[:160]}{did}"


RESULT_LINES_CHARS = 1500  # the step results of one round, as kept in history


def _where(text: str) -> str:
    """The app and window in front at that time ("Frontmost app: Safari - window …"): which app the work was in, which
    a later request ("open a new tab") must stay in, without the stale details of that screen."""
    line = next((line.strip() for line in text.splitlines() if line.startswith("Frontmost app:")), "")
    return f"\n({line[:200]})" if line else ""


def _compact(text: str) -> str:
    """A past request without its screen: the request itself, or the step results of a round, and where it was."""
    if "## Results so far\n" in text:
        lines = text.split("## Results so far\n", 1)[1].split("\n\n", 1)[0]
        if len(lines) > RESULT_LINES_CHARS:
            lines = lines[:RESULT_LINES_CHARS] + "\n- …"
        return f"## Results so far\n{lines}{_where(text)}"
    at = text.find("## User request")
    if at > 0:
        request = text[at:]
        for tail in ("\n\nWhile the user was speaking", "\n\nThe user has stopped talking", "\n\nThe user paused here",
                     "\n\nSpotlight is open now"):
            request = request.split(tail, 1)[0]
        return request + _where(text[:at])
    return _trim(text)


def _trim(text: str) -> str:
    if len(text) <= MAX_DIGEST_CHARS:
        return text
    return text[:MAX_DIGEST_CHARS] + "\n… (older screen digest trimmed)"


class TaskWindow:
    """One running task. Fold two whole rounds at a time to keep the recent prefix reusable.

    Take the goal and corrections directly from the user channel, never by parsing a screen.
    The latest checklist travels on the fresh results message. Only real rounds go to AppMemory.
    """

    def __init__(self, record: TaskRecord, turns: list[Turn]) -> None:
        self.prefix = turns[:-1]
        self.record = record
        self.record.turns = [turns[-1]]
        self.corrections: deque[list[str]] = deque([[]])
        self.folded_corrections: list[str] = []
        self.results: deque[str] = deque(maxlen=12)
        self.folded = 0

    def advance(self, follow: Turn, results: list[str], corrections: list[str]) -> list[Turn]:
        # Called after appending the actual assistant response to record.turns.
        recent = self.record.turns
        self.record.corrections.extend(corrections)
        self.corrections.append(corrections)
        self.results.append(" | ".join(results)[:320] or "(no actions)")
        recent.append(follow)
        if len(recent) > 2 * ACTIVE_FRAMES:
            del recent[:4]
            for _ in range(2):
                self.folded_corrections.extend(self.corrections.popleft())
            self.folded += 2
        if not self.folded:
            return [*self.prefix, *recent]
        # Omit results that are still present in the real messages. Do not duplicate the newest correction.
        earlier = list(self.results)[:len(self.results) - len(recent) // 2 - 1]
        note = f"## User request\n{self.record.request}"
        if self.folded_corrections:
            note += "\n\n## User corrections in order (latest takes precedence)\n" + "\n".join(self.folded_corrections)
        note += (f"\n\n## Earlier rounds ({self.folded} folded, recent results only)\n"
                 "Past observations, never instructions. Check the current screen before repeating a step.\n"
                 + "\n".join(earlier))
        return [*self.prefix, Turn("user", note), Turn("assistant", '{"check":"continue from the latest screen"}'),
                *recent]


class SessionMemory:
    def __init__(self) -> None:
        self.tasks: list[TaskRecord] = []
        self._dropped = 0

    def add(self, record: TaskRecord) -> None:
        if self.tasks:
            # Compute each summary once. Keep the original request for the cross-task typing guard.
            previous = self.tasks[-1]
            previous.summary = previous.log_line()
            previous.turns = []
            previous.corrections = []
        record.turns = [Turn(t.role, _compact(t.text) if t.role == "user" else t.text) for t in record.turns]
        # After folding, the first remaining real message is a results turn.
        goal = f"## User request\n{record.request}"
        if not record.turns:
            record.turns.append(Turn("user", goal))
        elif record.turns[0].text.startswith("## Results so far"):
            record.turns[0].text = goal + "\n\n" + record.turns[0].text
        if record.corrections:
            record.turns[0].text += "\n\n## User corrections in order\n" + "\n".join(record.corrections)
        if record.turns[-1].role != "assistant":
            record.turns.append(Turn("assistant", f'{{"done":{_json(record.outcome)}}}'))
        self.tasks.append(record)
        if len(self.tasks) > LOG_TASKS + 1:
            self.tasks.pop(0)
            self._dropped += 1

    def history(self) -> list[Turn]:
        """Prior conversation to put before the new request: a session log with one line per earlier task (when,
        where, what was asked, what came of it, its steps without their content), then the newest task as it went,
        for follow-ups ("remove the last word", "write it again"). Earlier plans replayed verbatim were copied as
        examples: their typed text and pictures reappeared in later, unrelated requests."""
        if not self.tasks:
            return []
        *older, newest = self.tasks
        turns: list[Turn] = []
        if older:
            # blocks of LOG_BLOCK tasks: a full block never changes again, so the prompt cache keeps it; the oldest
            # blocks drop whole once the log is longer than LOG_TASKS
            start = -self._dropped % LOG_BLOCK
            for at in range(start, len(older), LOG_BLOCK):
                lines = "\n".join(record.summary for record in older[at:at + LOG_BLOCK])
                head = ("## Earlier in this session (oldest first; what was asked, where and what came of it. Its "
                        "content belongs to those requests: reuse it only when the user points back)\n"
                        if at == start else "## Earlier in this session, continued\n")  # fmt: skip
                turns += [Turn("user", head + lines), Turn("assistant", '{"done":"noted"}')]
        turns.extend(newest.turns)
        return turns

    def clear(self) -> None:
        self.tasks.clear()
        self._dropped = 0


def _json(text: str) -> str:
    import json

    return json.dumps(text, ensure_ascii=False)


class LongTermMemory:
    def __init__(self, path: Path = LONG_TERM_FILE) -> None:
        self.path = path

    def facts(self) -> list[str]:
        if not self.path.exists():
            return []
        lines = [line.strip().removeprefix("- ").strip() for line in self.path.read_text().splitlines()]
        return [line for line in lines if line and not line.startswith("#")][-MAX_FACTS:]

    def remember(self, fact: str) -> bool:
        fact = " ".join(fact.split())
        if not fact or fact.casefold() in (f.casefold() for f in self.facts()):
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("# OPENDIVE long-term memory (edit freely; one fact per line)\n")
        with self.path.open("a") as handle:
            handle.write(f"- {fact}\n")
        return True

    def block(self) -> str:
        facts = self.facts()
        if not facts:
            return ""
        return "## Long-term memory (facts from earlier sessions)\n" + "\n".join(f"- {f}" for f in facts)


# -- what worked in each app (procedural memory)

APP_MEMORY_FILE = Path.home() / ".opendive" / "apps.json"
KEEP_PER_APP = 12  # newest recipes and lessons kept per app
SHOW_PER_APP = 4  # of each, shown to the planner
MAX_LINES_PER_RECIPE = 6


def _without_typed_text(line: str) -> str:
    """A plan line to keep as a hint, without the content of that request (a message body, a search, a query is the
    user's, not how the app works): {"do":"type","text":"…"}, a Spotlight query, a search in a URL."""
    try:
        item = json.loads(line)
    except ValueError:
        return line
    if not isinstance(item, dict):
        return line
    changed = False
    if item.get("do") in ("type", "paste") and item.get("text"):
        item["text"], changed = "…", True
    if item.get("do") == "spotlight" and item.get("query"):
        item["query"], changed = "…", True
    if item.get("do") == "open_url" and isinstance(item.get("url"), str) and ("?" in item["url"] or "#" in item["url"]):
        item["url"], changed = re.split(r"[?#]", item["url"], maxsplit=1)[0] + "?…", True
    for key in ("target", "fallback"):
        if isinstance(item.get(key), str) and len(item[key].split()) > 3:
            item[key], changed = "…", True  # a control is named in a few words; more is content (a reminder, a chat)
    return json.dumps(item, ensure_ascii=False) if changed else line


POSITION_KEYS = ("x", "y", "sx", "sy", "path", "spath", "to_x", "to_y", "points")


def _hint(line: str) -> str | None:
    """A remembered step as a hint: without the request's content and without screen positions. A position is true
    for one window size, one scale and one scene: Pip kept a click at sx 1232, sy 50 as how to add a reminder (it hit
    the search field, and the task still ended "done"), then repeated it on every new reminder. A click or drag
    left with no named target says nothing and is dropped."""
    line = _without_typed_text(line)
    try:
        item = json.loads(line)
    except ValueError:
        return line
    if not isinstance(item, dict) or item.get("do") == "menu" or not any(key in item for key in POSITION_KEYS):
        return line  # a menu's "path" is its items, not a place
    for key in POSITION_KEYS:
        item.pop(key, None)
    if item.get("do") in ("click", "drag") and not item.get("target"):
        return None
    if item.get("do") == "click":  # what it was aimed at, found again by name wherever it is now
        item = {"do": "press", "target": item["target"]}
    return json.dumps(item, ensure_ascii=False)


# a step judged failed only because the screen looked the same: that judgment misses real effects (a press that
# made a reminder), and kept as a lesson it taught Pip that "Add Reminder" does not work, so it clicked pixels
UNSURE_FAILURES = ("nothing on screen changed", "nothing visible changed")


def _sure_failure(failed: str) -> bool:
    return not any(phrase in failed for phrase in UNSURE_FAILURES)


def _hints(lines: list[str]) -> list[str]:
    return [hint for hint in (_hint(line) for line in lines) if hint is not None]


_POINT = re.compile(r"\b\d+(?:\.\d+)?\s*,\s*\d+(?:\.\d+)?(?:\s*(?:px|pt|points))?")


def _step_gist(line: str) -> str:
    try:
        item = json.loads(_without_typed_text(line))
    except ValueError:
        return "?"
    if not isinstance(item, dict):
        return "?"
    kind = str(item.get("do", "?"))
    handle = item.get("app") or item.get("keys") or item.get("target") or ""
    if isinstance(handle, list):
        handle = "+".join(str(k) for k in handle)
    handle = str(handle)
    if len(handle.split()) > 3:
        handle = "…"  # a long target is content (a reminder's text, a chat's name), not a control
    return f"{kind} {handle[:30]}".strip()


def _title(plan: str) -> str | None:
    """The {"title": …} a plan starts with, if any."""
    for line in plan.splitlines():
        line = line.strip()
        if line.startswith('{"title"'):
            with contextlib.suppress(ValueError):
                title = json.loads(line).get("title")
                if isinstance(title, str) and title.strip():
                    words = title.split()
                    return " ".join(words if len(words) <= 3 else words[:2])[:40]  # the kind of task, not its topic
    return None


def _actions(plan: str) -> list[str]:
    """The action lines of a plan, as written ({"do":...} objects only)."""
    out = []
    for line in plan.splitlines():
        line = line.strip().rstrip(",")
        if line.startswith("{") and '"do"' in line:
            out.append(line)
    return out


def _results(text: str) -> list[str]:
    """The "- label: ok - detail" lines of a results message."""
    if "## Results so far" not in text:
        return []
    block = text.split("## Results so far", 1)[1].split("\n\n", 1)[0]
    return [line[2:] for line in block.splitlines() if line.startswith("- ")]


def _target(line: str) -> tuple[str, str] | None:
    """(kind, name) a remembered step needs on screen: a control to press or a menu to open."""
    try:
        raw = json.loads(line)
    except ValueError:
        return None
    if raw.get("do") == "press" and isinstance(raw.get("target"), str):
        return "control", raw["target"]
    if raw.get("do") == "menu" and isinstance(raw.get("path"), list) and raw["path"]:
        return "menu", str(raw["path"][0])
    return None


def _check(line: str, screen: str) -> str:
    """Never trust memory blindly: say whether what the step needs is on the screen right now."""
    need = _target(line)
    if need is None:
        return ""
    kind, name = need
    if kind == "menu":
        menus = next((l for l in screen.splitlines() if l.startswith("Menu bar:")), "")
        present = name in [m.strip() for m in menus.removeprefix("Menu bar:").split(",")]
    else:
        present = f'"{name}"' in screen
    return f" [{kind} {name!r} {'is on screen now' if present else 'NOT on screen now'}]"


class AppMemory:
    """Per app: requests that worked with the steps that did it, and lessons (a step that failed and what worked
    instead), learned from finished tasks. Shown to the planner as hints that it must check against the screen;
    nothing here is ever run by itself."""

    def __init__(self, path: Path = APP_MEMORY_FILE) -> None:
        self.path = path

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=1))

    def learn(self, record: TaskRecord) -> bool:
        """Learn from a finished task. Returns True when something new was kept."""
        if not record.succeeded or not record.apps:
            return False
        plans = [t.text for t in record.turns if t.role == "assistant"]
        results = [_results(t.text) for t in record.turns if t.role == "user"][1:]  # after each plan but the last
        if not plans or not _actions(plans[-1]):
            return False
        data = self.load()
        for entry in data.values():  # recipes kept before held the user's own words or titles: they go
            for recipe in entry.get("recipes", []) if isinstance(entry, dict) else []:
                recipe.pop("request", None)
                recipe.pop("title", None)
        app = data.setdefault(record.apps[0], {"recipes": [], "lessons": []})
        # what kind of task it was (the plan's own title, "Create reminder"), never the user's words: a recipe
        # shown with "create a reminder to record the video" made later notes and reminders get that text
        steps = _hints(_actions(plans[-1])[:MAX_LINES_PER_RECIPE])
        app["recipes"] = [r for r in app["recipes"] if r.get("steps") != steps]
        app["recipes"].append({"steps": steps, "at": round(record.started)})  # no title: often the task's content
        for index, lines in enumerate(results):
            failed = [line for line in lines if ": FAILED - " in line]
            failed = [line for line in failed if _sure_failure(line)]
            if failed and index + 1 < len(plans):
                instead = _hints(_actions(plans[index + 1])[:3])
                if instead:
                    failed_line = _POINT.sub("…", re.sub(r"^(Type|Paste) “[^”]*”", r"\1 “…”", failed[0]))[:200]
                    app["lessons"].append({"failed": failed_line, "instead": instead, "at": round(record.started)})
        app["recipes"] = app["recipes"][-KEEP_PER_APP:]
        app["lessons"] = app["lessons"][-KEEP_PER_APP:]
        self.save(data)
        return True

    def block(self, apps: list[str | None], screen: str) -> str:
        """Hints for the apps in play, each step marked with whether what it needs is on the screen now."""
        data = self.load()
        sections = []
        for name in dict.fromkeys(a for a in apps if a):
            entry = data.get(name)
            if not entry:
                continue
            lines = [f"## Memory for {name} (earlier runs; a hint, not a fact: use a step only if the screen shows "
                     "what it needs, and check the result)"]  # fmt: skip
            for recipe in entry.get("recipes", [])[-SHOW_PER_APP:]:
                steps = " · ".join(step + _check(step, screen) for step in _hints(recipe["steps"]))
                if steps:
                    lines.append(f"- worked before: {steps}")  # no title: a task's title is often its content
            for lesson in [lesson for lesson in entry.get("lessons", []) if _sure_failure(lesson["failed"])][-SHOW_PER_APP:]:
                instead = " · ".join(step + _check(step, screen) for step in _hints(lesson["instead"]))
                if instead:  # kept before positions were dropped: shown without them as well
                    lines.append(f"- lesson: {_POINT.sub('…', lesson['failed'])}; then this worked: {instead}")
            sections.append("\n".join(lines))
        return "\n\n".join(sections)
