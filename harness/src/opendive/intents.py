"""Instant intents: Pip starts a safe first step from half a sentence, before any cloud model answers.

"Open Spotlight and…" opened Spotlight about a second after the word, the time the planner takes to its first line.
A local multilingual embedding model (opendive/intents_server.py, ~20 ms a phrase) tells which of a few safe first
steps the words begin with, and the words themselves name the target: an installed app, or Spotlight. Both must
agree, and only opening steps run this way (Spotlight, an app, a new tab in the browser in front). The planner still
plans the whole request; a step done here is not done again (see agent.voice_early).

No word lists per language: the embedding model is multilingual, and names are matched on the words as heard and
in Latin letters ("телеграм" -> "telegram"). OPENDIVE_INSTANT=0 turns it off.
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import json
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from opendive.intent_labels import APP, CHAT, LABELS, SPOTLIGHT, TAB
from opendive.plan import Action, parse_item

log = logging.getLogger(__name__)

ENABLED = os.environ.get("OPENDIVE_INSTANT", "1") != "0"
SOCKET = Path.home() / ".opendive" / "run" / "intents.sock"
LOG = Path.home() / "Library" / "Logs" / "OPENDIVE" / "intents-server.log"
PACKAGES = ("torch==2.15.0", "transformers", "tokenizers")
TIMEOUT_S = 0.7  # later than this the planner's own early steps are as soon (a phrase: ~150-200 ms on a busy M3)
BROWSERS = ("safari", "chrome", "dia", "arc", "firefox", "brave", "edge", "opera", "orion", "zen")

_CYRILLIC = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                     ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s",
                      "t", "u", "f", "h", "ts", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"]))  # fmt: skip


def latin(text: str) -> str:
    """The text in Latin letters (Cyrillic transliterated; other scripts as they are)."""
    out = []
    for c in text:
        letters = _CYRILLIC.get(c.lower())
        out.append(c if letters is None else letters.capitalize() if c.isupper() else letters)
    return "".join(out)


def find_name(text: str, names: list[str]) -> str | None:
    """The target the words name: an app (or "Spotlight") whose name matches one to three of the words, as heard or
    in Latin letters, closely enough. Short names must match exactly."""
    words = re.findall(r"[\w'.-]+", latin(text).lower())
    best, best_at, best_score = None, len(words), 0.0
    for name in names:
        wanted = name.lower()
        size = len(wanted.split())
        for i in range(len(words)):
            chunk = " ".join(words[i:i + size])
            if not chunk:
                continue
            score = 1.0 if chunk == wanted else difflib.SequenceMatcher(None, chunk, wanted).ratio()
            needed = 1.0 if len(wanted) < 5 else 0.7
            # the first name said is what the opening words are about ("open Spotlight and type Calculator": the
            # target is Spotlight, Calculator is the text); a closer match only wins at the same place
            if score >= needed and (i < best_at or (i == best_at and score > best_score)):
                best, best_at, best_score = name, i, score
            if score >= needed:
                break
    return best


def decide(scores: dict[str, float], name: str | None, front_app: str | None) -> Action | None:
    """The one safe first step the words already ask for, or None. Each needs the meaning to point there clearly and,
    for an app or Spotlight, its name in the words."""
    if not scores:
        return None
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top, top_score = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    chat = scores.get(CHAT, 0.0)
    opening = max(scores.get(SPOTLIGHT, 0.0), scores.get(APP, 0.0))
    if top == CHAT:
        return None
    if name == "Spotlight" and top in (SPOTLIGHT, APP) and opening >= 0.78 and opening - chat >= 0.04:
        return parse_item({"do": "spotlight", "query": "", "enter": False})
    if top == SPOTLIGHT and top_score >= 0.85 and top_score - second >= 0.08:
        return parse_item({"do": "spotlight", "query": "", "enter": False})
    if top == APP and name and name != "Spotlight" and top_score >= 0.78 and top_score - chat >= 0.05:
        return parse_item({"do": "open_app", "app": name})
    browser = (front_app or "").lower()
    if top == TAB and top_score >= 0.85 and top_score - second >= 0.08 and any(b in browser for b in BROWSERS):
        return parse_item({"do": "key", "keys": ["cmd", "t"]})
    return None


def installed_apps() -> list[str]:
    """App names on this Mac, plus Spotlight (a system surface, opened like an app)."""
    names = {"Spotlight"}
    for folder in ("/Applications", "/System/Applications", "/System/Applications/Utilities",
                   str(Path.home() / "Applications")):  # fmt: skip
        with contextlib.suppress(OSError):
            names.update(p.stem for p in Path(folder).glob("*.app"))
    return sorted(names)


def stop_server() -> None:
    """Ask the embedding process to exit (whoever started it), freeing the GPU memory it holds."""
    import socket

    if not SOCKET.exists():
        return
    with contextlib.suppress(OSError):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(0.5)
            conn.connect(str(SOCKET))
            conn.sendall(b'{"exit": true}\n')


def _answers(path: Path) -> bool:
    """Whether an embedding process listens on the socket now."""
    import socket

    if not path.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.2)
            probe.connect(str(path))
        return True
    except OSError:
        return False


class Instant:
    """The harness's side: starts the embedding process once, asks it about each partial transcript."""

    def __init__(self) -> None:
        self.process: subprocess.Popen | None = None
        self.names = installed_apps()
        self.ready = False
        self.inflight = False
        self.pending: str | None = None
        self.warmed_at = 0.0

    def start(self) -> None:
        """Start the embedding process in the background, unless one already answers: it outlives the harness (a
        harness restart would otherwise mean ~30 s of loading and warming without instant steps) and exits after
        30 idle minutes."""
        if not ENABLED or (self.process is not None and self.process.poll() is None) or _answers(SOCKET):
            return
        uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
        if not Path(uv).exists():
            log.info("instant intents off: uv not found")
            return
        root = Path(__file__).resolve().parent.parent
        withs = [part for package in PACKAGES for part in ("--with", package)]
        command = [uv, "run", "--offline", "--no-project", "--python", "3.12", *withs, "python", "-m",
                   "opendive.intents_server", "--socket", str(SOCKET)]  # fmt: skip
        env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH")}
        env["PYTHONPATH"] = str(root)
        SOCKET.parent.mkdir(parents=True, exist_ok=True)
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "ab") as out:
            out.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')}\n".encode())
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                            env=env, cwd=str(root), start_new_session=True)  # fmt: skip

    async def scores(self, text: str) -> dict[str, float] | None:
        """Label scores for the words, or None when the process is not up or too slow."""
        if not ENABLED or not SOCKET.exists():
            return None
        try:
            async with asyncio.timeout(TIMEOUT_S):
                reader, writer = await asyncio.open_unix_connection(str(SOCKET))
                try:
                    writer.write((json.dumps({"texts": [text]}) + "\n").encode())
                    await writer.drain()
                    reply = json.loads(await reader.readline())
                finally:
                    writer.close()
        except (TimeoutError, OSError, ValueError):
            return None
        scores = reply.get("scores")
        if not isinstance(scores, dict):
            return None
        self.ready = True
        return {label: float(scores.get(label, 0.0)) for label in LABELS}

    async def step(self, text: str, front_app: str | None) -> Action | None:
        name = find_name(text, self.names)
        if len(text.split()) < 2:
            self.warm()  # one word says nothing yet, but the user has started: wake the GPU for the next words
            return None
        if self.inflight:
            self.pending = text  # one phrase at a time (~150 ms each): the newest words are asked right after
            return None
        self.inflight = True
        try:
            while True:
                scores = await self.scores(text)
                action = decide(scores, name, front_app) if scores is not None else None
                newer, self.pending = self.pending, None
                if action is not None or newer is None or newer == text:
                    return action
                text, name = newer, find_name(newer, self.names)
        finally:
            self.inflight = False

    def warm(self) -> None:
        """Wake the model when the user starts talking: a first request after a quiet spell takes ~0.5 s longer."""
        if self.inflight or not SOCKET.exists() or time.monotonic() - self.warmed_at < 5.0:
            return
        self.warmed_at = time.monotonic()

        async def ping() -> None:
            with contextlib.suppress(Exception):
                await self.scores("open")

        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(ping())

    def close(self) -> None:
        if self.process is not None and self.process.poll() is None:
            with contextlib.suppress(Exception):
                self.process.terminate()


def describe(scores: dict[str, Any]) -> str:
    return ", ".join(f"{k}={v:.2f}" for k, v in sorted(scores.items(), key=lambda kv: -kv[1])[:3])
