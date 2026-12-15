"""Memory: what OPENDIVE remembers between requests.

Session memory - the whole conversation of this session as text turns (requests, screen digests, plans, results,
answers), so "is the music still playing?" knows what was open ten minutes ago. Old tasks are folded into one-line
summaries so the context stays small and the cached prefix stays stable.

Long-term memory - short facts kept across sessions in ~/.opendive/memory.md: written by the planner with
{"remember": "..."} lines (or by hand), read into every request.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from opendive.planner import Turn

LONG_TERM_FILE = Path.home() / ".opendive" / "memory.md"
MAX_FACTS = 60
KEEP_FULL_TASKS = 8  # at least the newest 8 tasks stay verbatim; older ones become one line each ...
FOLD_BLOCK = 8  # ... folded 8 at a time, so the start of the conversation (a cached prompt prefix) rarely changes
MAX_DIGEST_CHARS = 2500  # screen digests stored in history are trimmed to this


@dataclass
class TaskRecord:
    request: str
    turns: list[Turn]
    outcome: str
    started: float = field(default_factory=time.time)
    apps: list[str] = field(default_factory=list)

    def one_line(self) -> str:
        clock = time.strftime("%H:%M", time.localtime(self.started))
        where = f" (in {', '.join(self.apps[:3])})" if self.apps else ""
        return f"[{clock}] user: {self.request[:160]} -> {self.outcome[:200]}{where}"


def _trim(text: str) -> str:
    if len(text) <= MAX_DIGEST_CHARS:
        return text
    return text[:MAX_DIGEST_CHARS] + "\n… (older screen digest trimmed)"


class SessionMemory:
    def __init__(self) -> None:
        self.tasks: list[TaskRecord] = []

    def add(self, record: TaskRecord) -> None:
        # stored turns are text-only and trimmed: images and huge digests are only useful once
        record.turns = [Turn(t.role, _trim(t.text) if t.role == "user" else t.text) for t in record.turns]
        self.tasks.append(record)

    def history(self) -> list[Turn]:
        """Prior conversation to put before the new request (alternating user/assistant turns)."""
        if not self.tasks:
            return []
        folded = max(0, (len(self.tasks) - KEEP_FULL_TASKS) // FOLD_BLOCK * FOLD_BLOCK)
        older, recent = self.tasks[:folded], self.tasks[folded:]
        turns: list[Turn] = []
        if older:
            summary = "\n".join(record.one_line() for record in older)
            turns += [Turn("user", f"## Earlier in this session (summary)\n{summary}"),
                      Turn("assistant", '{"say":"Noted."}\n{"done":"noted"}')]  # fmt: skip
        for record in recent:
            if not record.turns or record.turns[-1].role != "assistant":
                record.turns.append(Turn("assistant", f'{{"done":{_json(record.outcome)}}}'))
            turns.extend(record.turns)
        return turns

    def clear(self) -> None:
        self.tasks.clear()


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
