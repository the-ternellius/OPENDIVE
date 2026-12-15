"""The Dexter-1 hand is optional: OPENDIVE runs on its fast paths (accessibility, keys, menus, apps) without it.

The Dexter-1 client is not on PyPI, so `pip install opendive` does not bring it; install it with
    pip install "dexter-client @ git+https://github.com/Steelman-Labs/dexter@959f53a545d23359ad28ee374ba9b7fcd1718692#subdirectory=client_mac" \
                "dexter-interfaces[mac] @ git+https://github.com/Steelman-Labs/dexter@959f53a545d23359ad28ee374ba9b7fcd1718692#subdirectory=interfaces"
(a development checkout installs it with `uv sync`).
"""

from __future__ import annotations

import importlib.util
import logging
from typing import Any

from opendive.config import DEXTER_REV

log = logging.getLogger(__name__)

DEXTER_INSTALL_HINT = (
    "pip install \"dexter-client @ git+https://github.com/Steelman-Labs/dexter@"
    f"{DEXTER_REV}#subdirectory=client_mac\" \"dexter-interfaces[mac] @ "
    f"git+https://github.com/Steelman-Labs/dexter@{DEXTER_REV}#subdirectory=interfaces\""
)


def dexter_client_installed() -> bool:
    return importlib.util.find_spec("dexter_client") is not None and importlib.util.find_spec("vla_client") is not None


def make_hand(url: str | None, key: str | None) -> Any | None:
    """A hot Dexter-1 session for `url`, or None (Dexter off, or its client not installed)."""
    if not url:
        return None
    if not dexter_client_installed():
        log.warning("the Dexter-1 client is not installed: fast paths only (to add it: %s)", DEXTER_INSTALL_HINT)
        return None
    from opendive.vla import VlaHand

    return VlaHand(url, key)
