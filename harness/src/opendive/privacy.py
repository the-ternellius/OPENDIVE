"""What OPENDIVE may write to disk about what the user does.

By default the logs hold timings, step kinds and outcomes: not the text of requests, of what was typed or of the
screen, and no pictures. A log is something people paste into a bug report; what they asked their computer to do,
and what was on it, stays out of it unless they turn it on: OPENDIVE_LOG_TEXT=1 (for working out why a task went
wrong on your own machine).
"""

from __future__ import annotations

import logging
import os
import re

LOG_TEXT = os.environ.get("OPENDIVE_LOG_TEXT", "0") == "1"

REDACTED = "[key hidden]"
_SECRETS: set[str] = set()
_SECRET_ENV = ("_API_KEY", "_KEY", "_TOKEN", "_SECRET")
# Key-shaped text, whoever's key it is: "sk-…" style keys, a bearer token, a key or token handed over as a
# parameter, and long mixed-case letter-and-digit tokens (pure hex such as hashes, and ids such as UUIDs, stay).
_KEY_SHAPES = re.compile(
    r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{16,}"
    r"|(?i:bearer)\s+[A-Za-z0-9._~+/\-]{16,}=*"
    r"|(?<![A-Za-z0-9_\-])(?=[A-Za-z0-9_\-]*[A-Z])(?=[A-Za-z0-9_\-]*[a-z])(?=[A-Za-z0-9_\-]*\d)"
    r"[A-Za-z0-9_\-]{32,}(?![A-Za-z0-9_\-])"
)
_KEY_PARAMS = re.compile(
    r"(?i)(\b(?:x-)?(?:api[_-]?key|access[_-]?token|auth[_-]?token|secret|password)[\"']?\s*[=:]\s*[\"']?"
    r"|[?&](?:key|token)=)[^\s\"'&,;)]{6,}"
)


class RedactingFormatter(logging.Formatter):
    """Log lines, tracebacks included, with every key hidden."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def remember_secret(value: str | None) -> None:
    """A key OPENDIVE holds: it is never shown or logged, whatever an error message around it says."""
    if value and len(value.strip()) >= 8:
        _SECRETS.add(value.strip())


def redact(text: object) -> str:
    """`text` with every key in it hidden: keys OPENDIVE holds, keys in the environment and key-shaped strings.

    Errors from a model provider are shown to the user and logged, and some providers quote the key they were sent.
    """
    value = str(text if text is not None else "")
    if not value:
        return value
    secrets = set(_SECRETS)
    secrets.update(v.strip() for k, v in os.environ.items() if k.upper().endswith(_SECRET_ENV) and len(v.strip()) >= 8)
    for secret in sorted(secrets, key=len, reverse=True):
        if secret in value:
            value = value.replace(secret, REDACTED)
    value = _KEY_PARAMS.sub(lambda match: match.group(1) + REDACTED, value)
    return _KEY_SHAPES.sub(REDACTED, value)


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
