"""A live log of what changes on screen, so the planner knows what happened between requests.

Skydive's model watches a continuous video of the desktop. The Claude API takes pictures per request, so OPENDIVE
keeps watching in the background instead and hands the planner the gist as text: which app came forward, which
windows opened or closed, what a window's title changed to (a new page, a new document, a song).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

POLL_S = 0.25
KEEP = 30
MERGE_TITLE_S = 3.0  # quick successive title changes of one window (a page loading) are one change
SELF_APPS = frozenset({"OPENDIVE"})


@dataclass(frozen=True)
class Change:
    at: float
    text: str
    app: str
    kind: str  # front | title | open | close
    version: int = 0


def _ago(seconds: float) -> str:
    return f"{seconds:.0f}s ago" if seconds < 90 else f"{seconds / 60:.0f} min ago"


class ScreenWatcher:
    """Polls the front app, its window title and the window list a few times a second (a few ms each)."""

    def __init__(self, desktop: Any, poll_s: float = POLL_S) -> None:
        self.desktop = desktop
        self.active = lambda: True
        self.poll_s = poll_s
        self.changes: deque[Change] = deque(maxlen=KEEP)
        self.version = 0
        self._front: tuple[int, str] | None = None
        self._title: str | None = None
        self._windows: dict[tuple[int, str], str] | None = None
        self._lock = threading.Lock()
        self._poll_lock = threading.Lock()  # the background thread and the agent (right after a step) both poll
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.listeners: list[Any] = []  # called with each Change (from the watcher's thread)

    def start(self) -> ScreenWatcher:
        self._thread = threading.Thread(target=self._run, name="screen-watcher", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self.poll_s):
            try:
                if self.active():
                    self.poll()
                elif self._front is not None:
                    # Do not reconstruct changes made between two separate desktop sessions.
                    with self._poll_lock:
                        self._front = self._title = self._windows = None
                        with self._lock:
                            self.changes.clear()
            except Exception:  # noqa: BLE001 - a missed tick is harmless
                log.debug("screen watcher tick failed", exc_info=True)

    def poll(self, now: float | None = None) -> None:
        with self._poll_lock:
            self._poll(time.monotonic() if now is None else now)

    def _poll(self, now: float) -> None:
        front = self.desktop.frontmost_app()
        if front is not None and front.name not in SELF_APPS:
            if self._front is None or front.pid != self._front[0]:
                if self._front is not None:
                    self._add(now, f"{front.name} came to the front", front.name, "front")
                self._front, self._title = (front.pid, front.name), None
            title = self.desktop.window_title(front.pid) or ""
            if self._title is not None and title and title != self._title:
                self._add(now, f'{front.name} window is now "{title[:100]}"', front.name, "title")
            self._title = title
        listing = getattr(self.desktop, "list_windows", None)
        if listing is None:
            return
        windows = {(w.pid, w.title): w.app for w in listing(40) if w.app not in SELF_APPS}
        if self._windows is not None:
            opened = [key for key in windows if key not in self._windows]
            closed = [key for key in self._windows if key not in windows]
            renamed = {windows[key] for key in opened} & {self._windows[key] for key in closed}  # same app: a title
            for key in opened:
                if windows[key] not in renamed:
                    self._add(now, f'{windows[key]} opened a window "{key[1][:100]}"', windows[key], "open")
            for key in closed:
                if self._windows[key] not in renamed:
                    self._add(now, f'{self._windows[key]} closed the window "{key[1][:100]}"', self._windows[key],
                              "close")  # fmt: skip
        self._windows = windows

    def _add(self, at: float, text: str, app: str, kind: str) -> None:
        with self._lock:
            last = self.changes[-1] if self.changes else None
            self.version += 1
            change = Change(at, text, app, kind, self.version)
            if kind == "title" and last is not None and last.kind == "title" and last.app == app \
                    and at - last.at < MERGE_TITLE_S:  # fmt: skip
                self.changes[-1] = change
            else:
                self.changes.append(change)
        for listener in list(self.listeners):
            try:
                listener(change)
            except Exception:  # noqa: BLE001
                log.debug("watch listener failed", exc_info=True)

    def since(self, version: int) -> list[Change]:
        """Changes logged after `version` (the value of .version at some earlier moment)."""
        with self._lock:
            return [c for c in self.changes if c.version > version]

    def recent(self, within_s: float = 180.0, limit: int = 10, now: float | None = None) -> list[str]:
        """The latest changes, oldest first, as lines for the planner."""
        now = time.monotonic() if now is None else now
        with self._lock:
            items = [c for c in self.changes if now - c.at <= within_s][-limit:]
        return [f"{_ago(now - c.at)}: {c.text}" for c in items]
