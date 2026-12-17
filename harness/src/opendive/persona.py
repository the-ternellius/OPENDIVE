"""The assistant's name: Peep, unless the user picks another one in setup or in Settings.

The planner's prompt, the live voice and the instant "is this for me?" check (addressing.py) all use it, so calling
the assistant by its name works whatever it is called.
"""

from __future__ import annotations

DEFAULT = "Peep"
_name = DEFAULT


def name() -> str:
    return _name


def set_name(value: str | None) -> bool:
    """Use `value` (trimmed, at most 32 characters; empty means the default). True when the name changed."""
    global _name
    from opendive import addressing  # here, not at the top: addressing must not depend on the prompts

    clean = " ".join(str(value or "").split())[:32] or DEFAULT
    changed = clean != _name
    _name = clean
    addressing.set_name(clean)
    return changed
