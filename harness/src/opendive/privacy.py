"""What OPENDIVE may write to disk about what the user does.

By default the logs hold timings, step kinds and outcomes: not the text of requests, of what was typed or of the
screen, and no pictures. A log is something people paste into a bug report; what they asked their computer to do,
and what was on it, stays out of it unless they turn it on: OPENDIVE_LOG_TEXT=1 (for working out why a task went
wrong on your own machine).
"""

from __future__ import annotations

import os

LOG_TEXT = os.environ.get("OPENDIVE_LOG_TEXT", "0") == "1"


def shown(text: object, limit: int = 160) -> str:
    """`text` for a log line when text logging is on; otherwise only how long it was."""
    value = str(text if text is not None else "")
    if LOG_TEXT:
        return value[:limit]
    return f"<{len(value)} chars>" if value else ""


def prune(folder, keep: int = 200) -> None:
    """Keep only the newest `keep` files of a debug folder (pictures of the screen must not pile up)."""
    try:
        files = sorted((f for f in folder.iterdir() if f.is_file()), key=lambda f: f.stat().st_mtime)
        for old in files[:-keep]:
            old.unlink()
    except OSError:
        pass
