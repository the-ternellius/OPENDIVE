"""Which actions pause for the user's review before they run (like Skydive's review pause).

Two independent signals: the planner's own "sensitive": true, and a local rule check that does not trust the
planner - so a plan that forgets to flag "Send" still stops.
"""

from __future__ import annotations

import re

from opendive.plan import Action

WORDS = re.compile(
    r"\b(send|submit|post|publish|tweet|reply all|delete|remove|erase|trash|empty (?:the )?(?:trash|bin|basket)|"
    r"wipe|format (?:the )?(?:disk|drive|volume|card|partition)|uninstall|"
    r"pay|buy|purchase|order|checkout|check out|subscribe|transfer|withdraw|donate|sign(?!\s*(?:in|up|out)\b)|agree|accept|confirm|"
    r"place order|book|reserve|share|invite|"
    r"отправ\w*|опубликов\w*|удал\w*|стере\w*|очист\w*|оплат\w*|купи\w*|покуп\w*|заказ\w*|перевес\w*|перевод\w*|"
    r"подтверд\w*|подпис\w*|соглас\w*|принять|забронир\w*|поделит\w*)\b",
    re.IGNORECASE,
)
MESSAGING_APPS = ("messages", "mail", "telegram", "slack", "whatsapp", "discord", "signal", "teams", "outlook")
SEND_KEYS = ({"cmd", "enter"}, {"cmd", "return"}, {"cmd", "shift", "d"})
DESTRUCTIVE_KEYS = ({"cmd", "backspace"}, {"cmd", "delete"}, {"cmd", "shift", "backspace"}, {"cmd", "shift", "delete"})


def review_reason(action: Action, frontmost_app: str | None) -> str | None:
    """A short reason to ask the user first, or None."""
    if action.sensitive:
        return "the plan marked this step as sensitive"
    a = action.args
    match action.kind:
        case "press" | "pointer" | "menu":
            text = " ".join(
                str(v) for v in (a.get("target"), a.get("fallback"), a.get("instruction"), *a.get("path", [])) if v
            )
            if (match := WORDS.search(text)) is not None:
                return f"it would {match.group(0).lower()}"
        case "key":
            keys = {"cmd" if k in ("command", "meta") else "alt" if k == "option" else k for k in a["keys"]}
            if keys in SEND_KEYS:
                return "the shortcut sends or submits"
            if keys in DESTRUCTIVE_KEYS:
                return "the shortcut deletes"
            app = (frontmost_app or "").lower()
            if keys <= {"enter", "return"} and any(name in app for name in MESSAGING_APPS):
                return f"Enter sends the message in {frontmost_app}"
        case "type":
            app = (frontmost_app or "").lower()
            if a.get("enter") and any(name in app for name in MESSAGING_APPS):
                return f"Enter sends the message in {frontmost_app}"
    return None


def review_label(label: str | None) -> str | None:
    """Review a click by the label of what is under it ("Send", "Delete"), for clicks given as coordinates."""
    if label and (match := WORDS.search(label)) is not None:
        return f"it would {match.group(0).lower()}"
    return None
