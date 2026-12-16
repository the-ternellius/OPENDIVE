"""Shortcuts that work in any keyboard layout.

Apps that read keys through the current layout (Blender, games, some cross-platform toolkits) took Cmd+V as Cmd+"м"
while a Russian layout was on: the paste never happened, and typed letters came out in Cyrillic. For the moment a
shortcut is pressed, the harness switches to an enabled Latin layout (ABC, U.S.) and back again; the user's own layout
is what is left. Text itself is typed or pasted as characters, so it needs no switch.
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import threading
import time
from collections.abc import Iterator

log = logging.getLogger(__name__)

_lock = threading.Lock()
_api: dict = {}


def _load() -> dict | None:
    with _lock:
        if _api:
            return _api if _api.get("ok") else None
        try:
            import objc

            hi = ctypes.cdll.LoadLibrary(
                "/System/Library/Frameworks/Carbon.framework/Frameworks/HIToolbox.framework/HIToolbox")
            hi.TISCopyCurrentKeyboardInputSource.restype = ctypes.c_void_p
            hi.TISGetInputSourceProperty.restype = ctypes.c_void_p
            hi.TISGetInputSourceProperty.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            hi.TISCreateInputSourceList.restype = ctypes.c_void_p
            hi.TISCreateInputSourceList.argtypes = [ctypes.c_void_p, ctypes.c_bool]
            hi.TISSelectInputSource.restype = ctypes.c_int32
            hi.TISSelectInputSource.argtypes = [ctypes.c_void_p]
            _api.update(hi=hi, objc=objc, ok=True)
            return _api
        except Exception:  # noqa: BLE001 - without it, shortcuts are pressed as before
            log.info("input sources unavailable: shortcuts go in the current layout", exc_info=True)
            _api["ok"] = False
            return None


def _prop(api: dict, source: int, name: str):
    key = ctypes.c_void_p.in_dll(api["hi"], name)
    ptr = api["hi"].TISGetInputSourceProperty(source, key)
    return api["objc"].objc_object(c_void_p=ptr) if ptr else None


def _latin(api: dict) -> int | None:
    """An enabled, selectable keyboard layout that types Latin letters (ABC, U.S. ...), cached."""
    if api.get("latin"):
        return api["latin"]
    sources = api["objc"].objc_object(c_void_p=api["hi"].TISCreateInputSourceList(None, False))
    api["sources"] = sources  # keeps the sources alive
    for item in sources:
        ptr = api["objc"].pyobjc_id(item)
        if (_prop(api, ptr, "kTISPropertyInputSourceCategory") == "TISCategoryKeyboardInputSource"
                and _prop(api, ptr, "kTISPropertyInputSourceIsASCIICapable")
                and _prop(api, ptr, "kTISPropertyInputSourceIsSelectCapable")):  # fmt: skip
            api["latin"] = ptr
            return ptr
    return None


def current_id() -> str | None:
    api = _load()
    if api is None:
        return None
    source = api["hi"].TISCopyCurrentKeyboardInputSource()
    return str(_prop(api, source, "kTISPropertyInputSourceID")) if source else None


@contextlib.contextmanager
def latin_layout(hold_s: float = 0.08) -> Iterator[None]:
    """Within the block, a Latin layout is on if the user's is not; the user's comes back `hold_s` after, once the app
    has handled the keys (it reads them with the layout in effect when it gets to them)."""
    api = _load()
    original = None
    try:
        if api is not None:
            current = api["hi"].TISCopyCurrentKeyboardInputSource()
            if current and not _prop(api, current, "kTISPropertyInputSourceIsASCIICapable"):
                latin = _latin(api)
                if latin and api["hi"].TISSelectInputSource(latin) == 0:
                    original = current
    except Exception:  # noqa: BLE001
        log.debug("could not switch to a Latin layout", exc_info=True)
    try:
        yield
    finally:
        if original is not None:
            time.sleep(hold_s)
            with contextlib.suppress(Exception):
                api["hi"].TISSelectInputSource(original)
