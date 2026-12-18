"""macOS fast paths: the reflexes that need no model at all.

Pressing a control through the Accessibility API takes ~5-30 ms, typing a whole sentence as unicode key events takes
a few ms, and launching an app or URL is one LaunchServices call. The VLA hand is only used when none of these apply.

Coordinates are global screen POINTS with the origin at the top-left of the main display (CoreGraphics / AX space).
"""

from __future__ import annotations

import contextlib
import io
import logging
import plistlib
import re
import threading
import subprocess
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import Quartz
from AppKit import NSPasteboard, NSPasteboardTypeString, NSRunningApplication, NSURL, NSWorkspace
from ApplicationServices import (
    AXIsProcessTrusted,
    AXUIElementCopyElementAtPosition,
    AXUIElementCopyAttributeValue,
    AXUIElementCopyMultipleAttributeValues,
    AXUIElementCreateApplication,
    AXUIElementCreateSystemWide,
    AXUIElementIsAttributeSettable,
    AXUIElementGetPid,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    AXUIElementSetMessagingTimeout,
    AXValueCreate,
    AXValueGetType,
    AXValueGetValue,
    kAXValueAXErrorType,
    kAXValueCFRangeType,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)

log = logging.getLogger(__name__)

AX_TIMEOUT_S = 0.3
SNAPSHOT_BUDGET_S = 0.35
SNAPSHOT_MAX_NODES = 2500
SNAPSHOT_MAX_DEPTH = 40
INTERACTIVE_ROLES = {
    "AXButton",
    "AXMenuButton",
    "AXPopUpButton",
    "AXCheckBox",
    "AXRadioButton",
    "AXTextField",
    "AXSecureTextField",
    "AXTextArea",
    "AXSearchField",
    "AXComboBox",
    "AXLink",
    "AXMenuItem",
    "AXMenuBarItem",
    "AXSlider",
    "AXIncrementor",
    "AXDisclosureTriangle",
    "AXTab",
    "AXCell",
    "AXRow",
    "AXDockItem",
}
TEXT_ROLES = {"AXStaticText", "AXHeading", "AXImage"}
FOCUS_ROLES = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXSecureTextField"}
ATTRS = ["AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXValue", "AXPlaceholderValue", "AXHelp",
         "AXIdentifier", "AXPosition", "AXSize", "AXEnabled", "AXChildren"]  # fmt: skip

KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
    "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
    "enter": 36, "return": 36, "tab": 48, "space": 49, "backspace": 51, "delete": 51, "esc": 53, "escape": 53,
    "forward_delete": 117, "del": 117, "home": 115, "end": 119, "pageup": 116, "page_up": 116, "pagedown": 121,
    "page_down": 121, "left": 123, "right": 124, "down": 125, "up": 126, "f1": 122, "f2": 120, "f3": 99,
    "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}  # fmt: skip
MODIFIER_KEYCODES = {  # the left-hand keys, in the order they go down
    Quartz.kCGEventFlagMaskControl: 59,
    Quartz.kCGEventFlagMaskAlternate: 58,
    Quartz.kCGEventFlagMaskShift: 56,
    Quartz.kCGEventFlagMaskCommand: 55,
}
MODIFIERS = {
    "cmd": Quartz.kCGEventFlagMaskCommand,
    "command": Quartz.kCGEventFlagMaskCommand,
    "meta": Quartz.kCGEventFlagMaskCommand,
    "shift": Quartz.kCGEventFlagMaskShift,
    "alt": Quartz.kCGEventFlagMaskAlternate,
    "option": Quartz.kCGEventFlagMaskAlternate,
    "opt": Quartz.kCGEventFlagMaskAlternate,
    "ctrl": Quartz.kCGEventFlagMaskControl,
    "control": Quartz.kCGEventFlagMaskControl,
    "fn": Quartz.kCGEventFlagMaskSecondaryFn,
}


class DesktopError(RuntimeError):
    pass


@dataclass
class Element:
    ref: Any
    role: str
    label: str
    value: str | None
    frame: tuple[float, float, float, float] | None
    enabled: bool

    @property
    def short_role(self) -> str:
        return short_role(self.role)

    @property
    def center(self) -> tuple[float, float] | None:
        if self.frame is None:
            return None
        x, y, w, h = self.frame
        return x + w / 2, y + h / 2


@dataclass
class AppInfo:
    name: str
    pid: int
    bundle_id: str | None


@dataclass
class WindowInfo:
    app: str
    title: str
    pid: int
    bounds: tuple[float, float, float, float]
    on_screen: bool


def short_role(role: str) -> str:
    return {"AXStaticText": "text", "AXRadioButton": "radio", "AXPopUpButton": "popup"}.get(
        role, role.removeprefix("AX").lower()
    )


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.replace("…", "").replace("...", "")
    text = re.sub(r"[\"'“”«»‘’`]", "", text)
    return " ".join(text.split())


# ---------------------------------------------------------------- AX plumbing


def _attr(element: Any, name: str) -> Any:
    error, value = AXUIElementCopyAttributeValue(element, name, None)
    return value if error == 0 else None


def _point(value: Any) -> tuple[float, float] | None:
    if value is None:
        return None
    ok, point = AXValueGetValue(value, kAXValueCGPointType, None)
    return (point.x, point.y) if ok else None


def _size(value: Any) -> tuple[float, float] | None:
    if value is None:
        return None
    ok, size = AXValueGetValue(value, kAXValueCGSizeType, None)
    return (size.width, size.height) if ok else None


def _clean(value: Any) -> Any:
    try:
        if value is not None and AXValueGetType(value) == kAXValueAXErrorType:
            return None
    except Exception:  # noqa: BLE001 - not an AXValue at all
        pass
    return value


def _string(value: Any, limit: int = 120) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return f"{value:g}"
    try:
        text = str(value)
    except Exception:  # noqa: BLE001
        return None
    text = " ".join(text.split())
    if not text or text.startswith("<AXUIElement"):
        return None
    return text[:limit]


def is_trusted() -> bool:
    return bool(AXIsProcessTrusted())


def screen_capture_allowed() -> bool:
    return bool(Quartz.CGPreflightScreenCaptureAccess())


def main_display_size() -> tuple[float, float]:
    bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    return bounds.size.width, bounds.size.height


def frontmost_app() -> AppInfo | None:
    system = AXUIElementCreateSystemWide()
    app = _attr(system, "AXFocusedApplication")
    pid = None
    if app is not None:
        error, pid = AXUIElementGetPid(app, None)
        if error != 0:
            pid = None
    if pid is None:
        front = NSWorkspace.sharedWorkspace().frontmostApplication()
        if front is None:
            return None
        pid = front.processIdentifier()
    running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if running is None:
        return None
    if running.bundleIdentifier() == SELF_BUNDLE:  # our own panel took the keyboard (a review card): look past it
        behind = _app_behind_self()
        if behind is not None:
            return behind
    return AppInfo(str(running.localizedName() or ""), int(pid), running.bundleIdentifier())


SELF_BUNDLE = "dev.opendive.app"


def _app_behind_self() -> AppInfo | None:
    """The app of the frontmost normal window that is not OPENDIVE's."""
    options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    for info in Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []:
        if info.get("kCGWindowLayer", 1) != 0:
            continue
        pid = int(info.get("kCGWindowOwnerPID", 0))
        running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if running is None or running.bundleIdentifier() == SELF_BUNDLE or running.activationPolicy() != 0:
            continue
        return AppInfo(str(running.localizedName() or ""), pid, running.bundleIdentifier())
    return None


def running_apps(limit: int = 20) -> list[str]:
    apps = NSWorkspace.sharedWorkspace().runningApplications()
    names = [str(a.localizedName()) for a in apps if a.activationPolicy() == 0 and a.localizedName()]
    return names[:limit]


def app_element(pid: int) -> Any:
    element = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(element, AX_TIMEOUT_S)
    return element


def window_frame(pid: int) -> tuple[float, float, float, float] | None:
    """(x, y, w, h) in points of the app's focused window, or None."""
    window = focused_window(pid)
    if window is None:
        return None
    origin, size = _point(_attr(window, "AXPosition")), _size(_attr(window, "AXSize"))
    return (*origin, *size) if origin is not None and size is not None else None


def focused_window(pid: int) -> Any:
    app = app_element(pid)
    return _attr(app, "AXFocusedWindow") or _attr(app, "AXMainWindow")


def window_title(pid: int) -> str | None:
    window = focused_window(pid)
    return _string(_attr(window, "AXTitle")) if window is not None else None


def menu_titles(pid: int) -> list[str]:
    bar = _attr(app_element(pid), "AXMenuBar")
    items = (_attr(bar, "AXChildren") or []) if bar is not None else []
    titles = [_string(_attr(item, "AXTitle")) for item in items]
    return [t for t in titles if t][1:]  # the first item is the Apple menu


def collect(root: Any, *, budget_s: float = SNAPSHOT_BUDGET_S, max_nodes: int = SNAPSHOT_MAX_NODES) -> list[Element]:
    """Breadth-first walk of an AX subtree with a time and node budget (web pages can be huge)."""
    deadline = time.monotonic() + budget_s
    found: list[Element] = []
    queue: list[tuple[Any, int]] = [(root, 0)]
    visited = 0
    while queue and visited < max_nodes and time.monotonic() < deadline:
        element, depth = queue.pop(0)
        visited += 1
        error, values = AXUIElementCopyMultipleAttributeValues(element, ATTRS, 0, None)
        if error != 0 or values is None:
            continue
        role, subrole, title, desc, value, placeholder, help_, ident, pos, size, enabled, children = (
            _clean(v) for v in values
        )
        role = str(role) if role else ""
        if subrole == "AXTabButton":
            role = "AXTab"
        if children and depth < SNAPSHOT_MAX_DEPTH:
            queue.extend((child, depth + 1) for child in children)
        if role not in INTERACTIVE_ROLES and role not in TEXT_ROLES:
            continue
        point, extent = _point(pos), _size(size)
        frame = (point[0], point[1], extent[0], extent[1]) if point and extent else None
        if frame is not None and (frame[2] < 2 or frame[3] < 2):
            continue
        label = next(
            (s for s in (_string(title), _string(desc), _string(placeholder), _string(help_)) if s),
            None,
        )
        value_text = _string(value, 200)
        if label is None and role in TEXT_ROLES:
            label, value_text = value_text, None
        if label is None:
            label = _string(ident) or ""
        if not label and role not in FOCUS_ROLES:
            continue
        found.append(Element(element, role, label, value_text, frame, enabled is not False))
    return found


CHROMIUM_BUNDLES = ("com.google.chrome", "company.thebrowser.", "com.brave.", "com.microsoft.edgemac",
                    "com.vivaldi.", "com.operasoftware.", "org.chromium.")  # fmt: skip
_web_accessibility_on: set[int] = set()


def _enable_web_accessibility(pid: int) -> None:
    """Chromium browsers expose a page's elements only to assistive apps that ask (AXManualAccessibility).

    Without it a web page is one opaque area, so buttons and links on it cannot be found or pressed by name.
    """
    if pid in _web_accessibility_on:
        return
    _web_accessibility_on.add(pid)
    running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    bundle = str(running.bundleIdentifier() or "").lower() if running is not None else ""
    if bundle.startswith(CHROMIUM_BUNDLES):
        error = AXUIElementSetAttributeValue(app_element(pid), "AXManualAccessibility", True)
        log.info("web accessibility for %s: %s", bundle, "on" if error == 0 else f"error {error}")


def is_chromium(pid: int) -> bool:
    running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    bundle = str(running.bundleIdentifier() or "").lower() if running is not None else ""
    return bundle.startswith(CHROMIUM_BUNDLES)


def prefers_real_click(element: Element) -> bool:
    """Chromium reports AXPress on web buttons as done without running the page's click handler: click instead."""
    if element.frame is None or element.role in FOCUS_ROLES:
        return False
    error, pid = AXUIElementGetPid(element.ref, None)
    if error != 0 or not is_chromium(int(pid)):
        return False
    x, y = element.center
    width, height = main_display_size()
    return 0 <= x < width and MENU_BAR_H <= y < height  # visible on the main display


def label_at(x: float, y: float) -> str | None:
    """The accessibility label of whatever is under a screen point (to review a click by its target)."""
    error, element = AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), float(x), float(y), None)
    if error != 0 or element is None:
        return None
    if _attr(element, "AXRole") in ("AXWindow", "AXApplication"):
        # the point hits the bare window: an app that draws its own interface (Blender, a game, a canvas) has no
        # element there to check a click against. Its title is not what is under the point: a click aimed at
        # Blender's console was refused as landing on "* Untitled - Blender", and the retry cost a 15 s replan.
        return None
    parts = [_string(_attr(element, name), 200) for name in ("AXTitle", "AXDescription", "AXValue")]
    label = " ".join(part for part in parts if part)
    return label or None


def app_at(x: float, y: float) -> str | None:
    """The app that owns whatever is under a screen point, by accessibility hit-testing (the same routing a click
    takes): the front app's own menu bar items belong to it; the Dock, status items and other windows do not."""
    from AppKit import NSRunningApplication

    error, element = AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), float(x), float(y), None)
    if error != 0 or element is None:
        return None
    error, pid = AXUIElementGetPid(element, None)
    if error != 0 or not pid:
        return None
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    return str(app.localizedName()) if app is not None and app.localizedName() else None


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2  # accessibility text ranges count UTF-16 units


def _select(element: Any, start: int, length: int) -> bool:
    from CoreFoundation import CFRangeMake

    value = AXValueCreate(kAXValueCFRangeType, CFRangeMake(start, length))
    return AXUIElementSetAttributeValue(element, "AXSelectedTextRange", value) == 0


TEXT_ROLES = frozenset({"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"})


def focused_is_secure() -> bool:
    """Whether the keyboard focus is in a password field (AXSecureTextField): nothing is ever typed or pasted there.
    Safari's "Private Browsing Is Locked" screen once took a typed URL in its password field."""
    element = _attr(AXUIElementCreateSystemWide(), "AXFocusedUIElement")
    if element is None:
        return False
    return "AXSecureTextField" in (str(_attr(element, "AXRole") or ""), str(_attr(element, "AXSubrole") or ""))


def focused_takes_text() -> bool | None:
    """Whether what has the keyboard focus takes typed text: True for a text field (or anything with a settable
    value), False when nothing in focus is reported or it is plainly no field (Blender draws its own console: typed
    characters never reach it, while a paste does), None for web content that may hold an editable part."""
    element = _attr(AXUIElementCreateSystemWide(), "AXFocusedUIElement")
    if element is None:
        return False
    role = _attr(element, "AXRole")
    if role in TEXT_ROLES:
        return True
    try:
        error, settable = AXUIElementIsAttributeSettable(element, "AXValue", None)
        if error == 0 and settable:
            return True
    except Exception:  # noqa: BLE001
        pass
    if role in ("AXWebArea", "AXGroup", "AXScrollArea"):
        return None
    return False


POPUP_ROLES = frozenset({"AXPopover", "AXSheet", "AXDialog"})
_INPUT_ROLES = frozenset(FOCUS_ROLES - {"AXSecureTextField"})  # a password field is never filled by Pip


def _popups(root: Any, depth: int = 4) -> list[Any]:
    """Popovers and sheets inside a window (a shallow walk), newest first as far as the tree tells."""
    found, layer = [], [root]
    for _ in range(depth):
        nxt = []
        for element in layer:
            for child in _attr(element, "AXChildren") or []:
                if _attr(child, "AXRole") in POPUP_ROLES or _attr(child, "AXSubrole") in POPUP_ROLES:
                    found.append(child)
                else:
                    nxt.append(child)
        layer = nxt[:200]
    return list(reversed(found))


def lone_text_field() -> Element | None:
    """The one text field typing is plainly meant for when nothing in focus takes text: the only field of a popover,
    sheet or small window that just opened, else the only field of the front window. Calendar's "+" shows a
    quick-event field without focusing it: the phrase was typed into nothing and Return closed the popover."""
    app = frontmost_app()
    if app is None:
        return None
    app_el = app_element(app.pid)
    main = focused_window(app.pid)
    roots = popup_windows(app.pid, main)  # popover windows
    if main is not None:
        roots += _popups(main) + [main]
    for root in roots:
        fields = [e for e in collect(root, budget_s=0.12) if e.role in _INPUT_ROLES and e.enabled]
        if len(fields) == 1:
            return fields[0]
        if fields:
            return None  # two or more: which one is a guess
    return None


def keyboard_focus() -> dict | None:
    """Where typing goes now: the app that owns the focused element (Spotlight's panel included, which is no
    ordinary window), its role and the text it holds. A follow-up such as "remove 'bot'" or "write it again in
    Spotlight" needs to know that the text sits in Spotlight's field, not in the browser behind it."""
    from AppKit import NSRunningApplication

    element = _attr(AXUIElementCreateSystemWide(), "AXFocusedUIElement")
    if element is None:
        return None
    error, pid = AXUIElementGetPid(element, None)
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid) if error == 0 and pid else None
    return {"app": str(app.localizedName()) if app is not None and app.localizedName() else None,
            "role": short_role(str(_attr(element, "AXRole") or "")),
            "label": _string(_attr(element, "AXTitle"), 80) or _string(_attr(element, "AXDescription"), 80),
            "text": _string(_attr(element, "AXValue"), 300)}  # fmt: skip


def focused_text() -> str | None:
    """The text of the focused field, if it exposes one."""
    element = _attr(AXUIElementCreateSystemWide(), "AXFocusedUIElement")
    return _string(_attr(element, "AXValue"), 200000) if element is not None else None


def replace_text(find: str, replace: str) -> bool:
    """Select `find` in the focused field, type `replace` over it (or delete it), and put the caret back at the end.

    This is how dictation edits text that is already written ("at the beginning, write Dear Anna instead").
    """
    element = _attr(AXUIElementCreateSystemWide(), "AXFocusedUIElement")
    value = _string(_attr(element, "AXValue"), 200000) if element is not None else None
    if not value or not find:
        return False
    index = value.find(find)
    if index < 0:
        index = value.lower().find(find.lower())
    if index < 0:
        return False
    if not _select(element, _utf16_len(value[:index]), _utf16_len(value[index:index + len(find)])):
        return False
    time.sleep(0.03)
    if replace:
        type_text(replace)
    else:
        press_keys(["backspace"])
    time.sleep(0.03)
    after = _string(_attr(element, "AXValue"), 200000) or ""
    _select(element, _utf16_len(after), 0)
    return True


def _window_area(window: Any) -> float:
    size = _size(_attr(window, "AXSize"))
    return size[0] * size[1] if size else 0.0


def popup_windows(pid: int, main: Any) -> list[Any]:
    """The app's small windows on top of its focused one: a popover, a sheet or a panel that opened from it (Calendar's
    "+" popover with "Create Quick Event"). Their elements are what the user works with right then, and a look at
    the focused window alone missed them: a wait for the quick-event field timed out after 3 s."""
    if main is None:
        return []
    main_area = _window_area(main) or float("inf")
    return [w for w in (_attr(app_element(pid), "AXWindows") or [])[:4]
            if w is not None and w != main and 0 < _window_area(w) < 0.6 * main_area]  # fmt: skip


def snapshot(pid: int) -> list[Element]:
    _enable_web_accessibility(pid)
    window = focused_window(pid)
    if window is None:
        return []
    found: list[Element] = []
    for popup in popup_windows(pid, window):
        found += collect(popup, budget_s=0.1)
    return found + collect(window)


def _score(element: Element, target: str, role: str | None) -> int:
    label = normalize(element.label)
    if not label:
        return 0
    if label == target or (", " in label and label.split(", ", 1)[0] == target):
        # a control is named by its label up to the first comma: web pages append descriptions ("see more,
        # visually reveals content which is already detected by screen readers") that must not make it a worse match
        score = 100
    elif label.startswith(target) or (target.startswith(label) and len(label) > 3):
        score = 70
    elif re.search(rf"(?<!\w){re.escape(target)}(?!\w)", label):
        score = 55  # the target as whole words inside a longer label
    elif all(re.search(rf"(?<!\w){re.escape(word)}(?!\w)", label) for word in target.split()):
        score = 40
    else:
        return 0  # "play" must not match "multiplayer"
    if role and (role in element.short_role or element.short_role in role):
        score += 15
    if element.role in INTERACTIVE_ROLES:
        score += 10
    if not element.enabled:
        score -= 30
    if element.frame is None:
        score -= 5
    return score


_ORDINAL = {
    "first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "last": -1,
    "первый": 0, "второй": 1, "третий": 2, "четвёртый": 3, "четвертый": 3, "пятый": 4, "последний": -1,
}
_RESULT_ROW = re.compile(r"(?<!\w)(?:result|результат)(?!\w)")


def _ordered_result(elements: list[Element], index: int, role: str | None) -> Element | None:
    """Resolve an ordinal only in a single unambiguous column of labelled results."""
    from opendive.safety import review_label

    rows = [e for e in elements if e.role in {"AXButton", "AXLink", "AXRow", "AXCell"}
            and _RESULT_ROW.search(normalize(e.label))]
    if not rows or len(rows) <= index or len({e.role for e in rows}) != 1:
        return None
    if role and role != rows[0].short_role:
        return None
    # Avoid interpreting an adjacent action like "Delete result" as another result.
    if any(review_label(e.label) for e in rows):
        return None
    # A missing frame, overlapping rows or a second column makes the ordinal uncertain.
    # Count disabled results in reading order, but never substitute an enabled neighbour.
    if any(not e.frame or e.frame[2] <= 0 or e.frame[3] <= 0 for e in rows):
        return None
    rows.sort(key=lambda e: e.frame[1])
    if any(b.frame[1] < a.frame[1] + a.frame[3] for a, b in zip(rows, rows[1:])):
        return None
    if max(e.frame[0] for e in rows) >= min(e.frame[0] + e.frame[2] for e in rows):
        return None
    labels = [normalize(e.label).split(": ", 1)[0] for e in rows]
    stem = re.sub(r"\s+#?\d+$", "", labels[0])
    if not stem.endswith(("result", "результат")):
        return None
    if any(s != stem for s in labels) and not all(
        s in (f"{stem} {n}", f"{stem} #{n}") for n, s in enumerate(labels, 1)
    ):
        return None  # incomplete, reordered or mixed lists
    return rows[index] if rows[index].enabled else None


def find(target: str, role: str | None = None, elements: list[Element] | None = None) -> Element | None:
    if elements is None:
        app = frontmost_app()
        if app is None:
            return None
        elements = snapshot(app.pid)
    wanted, wanted_role = normalize(target), normalize(role) if role else None
    if not wanted:
        return None
    first, _, rest = wanted.partition(" ")
    if first in _ORDINAL and rest in ("result", "search result", "результат", "результат поиска"):
        named = [e for e in elements if normalize(e.label) == wanted]
        if named:
            if len(named) != 1 or not named[0].enabled or (wanted_role and named[0].short_role != wanted_role):
                return None
            return named[0]
        return _ordered_result(elements, _ORDINAL[first], wanted_role)
    best, best_score = None, 39
    for element in elements:
        score = _score(element, wanted, wanted_role)
        if score > best_score:
            best, best_score = element, score
    return best


def press(element: Element) -> bool:
    """AX press (or focus, for text inputs). False when the element does not support it."""
    if element.role in FOCUS_ROLES:
        return AXUIElementSetAttributeValue(element.ref, "AXFocused", True) == 0
    return AXUIElementPerformAction(element.ref, "AXPress") == 0


def current_value(element: Element) -> str | None:
    """The element's value now (a checkbox's 0/1, a field's text): read fresh, not from the snapshot."""
    value = _attr(element.ref, "AXValue")
    return None if value is None else str(value)


def _match_child(children: list[Any], title: str) -> Any:
    wanted = normalize(title)
    best = None
    for child in children or []:
        text = normalize(_string(_attr(child, "AXTitle"), 200) or "")
        if text == wanted:
            return child
        if best is None and text and (text.startswith(wanted) or wanted in text):
            best = child
    return best


def choose_menu(path: list[str], pid: int | None = None) -> None:
    if pid is None:
        app = frontmost_app()
        if app is None:
            raise DesktopError("no frontmost app")
        pid = app.pid
    node = _attr(app_element(pid), "AXMenuBar")
    if node is None:
        raise DesktopError("the app has no menu bar")
    for index, title in enumerate(path):
        item = _match_child(_attr(node, "AXChildren"), title)
        if item is None:
            raise DesktopError(f"menu item {title!r} not found")
        if index == len(path) - 1:
            if AXUIElementPerformAction(item, "AXPress") != 0:
                raise DesktopError(f"menu item {title!r} did not respond")
            return
        submenus = _attr(item, "AXChildren") or []
        if not submenus:
            raise DesktopError(f"{title!r} has no submenu")
        node = submenus[0]


# ---------------------------------------------------------------- synthetic input


def _post(event: Any) -> None:
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)


def mouse_position() -> tuple[float, float]:
    point = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    return point.x, point.y


def move(x: float, y: float) -> None:
    _post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, (x, y), Quartz.kCGMouseButtonLeft))


def glide(x: float, y: float, seconds: float) -> None:
    """Move the pointer to (x, y) over `seconds`, easing out, in ~8 ms steps; at once when seconds is 0."""
    if seconds <= 0:
        move(x, y)
        return
    x0, y0 = mouse_position()
    steps = max(2, int(seconds / 0.008))
    started = time.monotonic()
    for step in range(1, steps + 1):
        t = step / steps
        ease = 1 - (1 - t) ** 3
        move(x0 + (x - x0) * ease, y0 + (y - y0) * ease)
        wait = started + seconds * t - time.monotonic()
        if wait > 0:
            time.sleep(wait)


_reflex_source: dict = {}


def _quick_source():
    """The event source of the reflex's clicks. Events made with no source get macOS's default: the user's own mouse and
    keys are held back for 0.25 s after each one. During a burst of reflex clicks (30 a second) the user's mouse then
    barely moved, so taking over was harder than it should be. This source holds nothing back."""
    if "source" not in _reflex_source:
        source = None
        try:
            source = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
            if source is not None:
                Quartz.CGEventSourceSetLocalEventsSuppressionInterval(source, 0.0)
        except Exception:  # noqa: BLE001 - the default source still clicks
            source = None
        _reflex_source["source"] = source
    return _reflex_source["source"]


def quick_click(x: float, y: float, how: str = "hid", pid: int | None = None) -> None:
    """One left click for the reflex, as fast as macOS delivers it. how: "hid" (the system's input stream, like
    click), "session" (the login session's stream, one stage later), "pid" (straight to the app's own queue; the
    pointer is moved separately so the user still sees it)."""
    if how == "pid" and pid:
        move(x, y)
        for kind in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
            event = Quartz.CGEventCreateMouseEvent(None, kind, (x, y), Quartz.kCGMouseButtonLeft)
            Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, 1)
            Quartz.CGEventPostToPid(pid, event)
        return
    tap = Quartz.kCGSessionEventTap if how == "session" else Quartz.kCGHIDEventTap
    source = _quick_source()
    for kind in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):  # a press carries its place: no separate move
        event = Quartz.CGEventCreateMouseEvent(source, kind, (x, y), Quartz.kCGMouseButtonLeft)
        Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, 1)
        Quartz.CGEventPost(tap, event)


def click(x: float, y: float, button: str = "left", count: int = 1) -> None:
    if button == "right":
        down, up, which = Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp, Quartz.kCGMouseButtonRight
    else:
        down, up, which = Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp, Quartz.kCGMouseButtonLeft
    move(x, y)
    for state in range(1, count + 1):
        for kind in (down, up):
            event = Quartz.CGEventCreateMouseEvent(None, kind, (x, y), which)
            Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, state)
            _post(event)


def drag(points: list[tuple[float, float]], seconds: float = 0.25, keys: list[str] | None = None) -> None:
    """Press the left button at the first point, move through the others in `seconds`, release at the last: a shape
    drawn, an object moved, an area selected. `keys` (shift, alt, cmd) are held throughout, as real keys."""
    if len(points) < 2:
        raise DesktopError("a drag needs at least two points")
    held = 0
    masks = [MODIFIERS[k] for k in (keys or []) if k in MODIFIERS]
    left = Quartz.kCGMouseButtonLeft
    try:
        for mask in masks:
            held |= mask
            _post_modifier(next(c for m, c in MODIFIER_KEYCODES.items() if m == mask), held)
        move(*points[0])
        time.sleep(0.02)
        down = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseDown, points[0], left)
        Quartz.CGEventSetFlags(down, held)
        _post(down)
        lengths = [((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 for a, b in zip(points, points[1:])]
        total = sum(lengths) or 1.0
        steps_total = max(len(points), int(max(seconds, 0.05) / 0.008))
        last = points[0]
        for (a, b), length in zip(zip(points, points[1:]), lengths):
            steps = max(1, round(steps_total * length / total))
            for i in range(1, steps + 1):
                t = i / steps
                last = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
                event = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseDragged, last, left)
                Quartz.CGEventSetFlags(event, held)
                _post(event)
                time.sleep(seconds / steps_total)
        up = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseUp, last, left)
        Quartz.CGEventSetFlags(up, held)
        _post(up)
    finally:
        for mask in reversed(masks):
            held &= ~mask
            _post_modifier(next(c for m, c in MODIFIER_KEYCODES.items() if m == mask), held)


def scroll(direction: str, amount: int, inverted: bool = False, at: tuple[float, float] | None = None) -> None:
    """Wheel lines at `at` (or at the pointer). `inverted`: the other way round, for an app that reads them so (the
    executor checks which way the content really moved)."""
    sign = -1 if inverted else 1
    dy = {"up": 3, "down": -3}.get(direction, 0) * sign
    dx = {"left": 3, "right": -3}.get(direction, 0) * sign
    for _ in range(amount):
        event = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 2, dy, dx)
        if at is not None:  # the place goes with the event, so it never lands where the pointer was a moment ago
            Quartz.CGEventSetLocation(event, at)
        _post(event)
        time.sleep(0.004)


SCROLL_ROLES = ("AXScrollArea", "AXWebArea")


def scroll_areas(pid: int, limit: int = 500, depth: int = 12, clip: bool = True) -> list[tuple[float, float, float, float]]:
    """The scrolling parts of the app's focused window (scroll areas and web pages), as (left, top, right, bottom)
    points, in tree order. A web page's own elements are not searched."""
    app = AXUIElementCreateApplication(pid)
    window = _attr(app, "AXFocusedWindow") or _attr(app, "AXMainWindow")
    if window is None:
        return []
    # an area's frame can be its whole content (Safari's web page reports the document): keep the part in the window,
    # or a scroll aimed at its middle lands far below the screen
    w_origin, w_size = _point(_attr(window, "AXPosition")), _size(_attr(window, "AXSize"))
    visible = (w_origin[0], w_origin[1], w_origin[0] + w_size[0], w_origin[1] + w_size[1]) if w_origin and w_size \
        and clip else (-1e9, -1e9, 1e9, 1e9)
    found: list[tuple[float, float, float, float]] = []
    queue, seen = [(window, 0)], 0
    while queue and seen < limit:
        node, level = queue.pop(0)
        seen += 1
        role = _attr(node, "AXRole")
        if role in SCROLL_ROLES:
            origin, size = _point(_attr(node, "AXPosition")), _size(_attr(node, "AXSize"))
            if origin and size:
                x0, y0 = max(origin[0], visible[0]), max(origin[1], visible[1])
                x1, y1 = min(origin[0] + size[0], visible[2]), min(origin[1] + size[1], visible[3])
                if x1 - x0 >= 60 and y1 - y0 >= 60:
                    found.append((x0, y0, x1, y1))
            if role == "AXWebArea":
                continue
        if level < depth:
            queue.extend((child, level + 1) for child in (_attr(node, "AXChildren") or []))
    return found


def press_keys(keys: list[str]) -> None:
    flags = 0
    codes: list[int] = []
    for key in keys:
        name = key.strip().lower()
        if name in MODIFIERS:
            flags |= MODIFIERS[name]
        elif name in KEYCODES:
            codes.append(KEYCODES[name])
        elif len(name) == 1:
            raise DesktopError(f"no key code for {key!r}; type it instead")
        else:
            raise DesktopError(f"unknown key {key!r}")
    if not codes:
        raise DesktopError("a key line needs at least one non-modifier key")
    # the modifiers go down and up as keys of their own, as on a real keyboard: apps that track them from those
    # events (Blender, games, SDL and Qt apps) saw Cmd+V as a plain "v" when only the flags were set on the key
    held = 0
    masks = [mask for mask in MODIFIER_KEYCODES if flags & mask]
    # a shortcut with a character key (Cmd+V, Ctrl+C) means that letter whatever the user's layout: apps that read
    # keys through the layout took Cmd+V as Cmd+"м" with a Russian layout on (see opendive/layouts.py)
    shortcut = bool(flags & (Quartz.kCGEventFlagMaskCommand | Quartz.kCGEventFlagMaskControl)) and any(
        len(key.strip()) == 1 for key in keys)
    switch = _latin_layout() if shortcut else contextlib.nullcontext()
    with switch:
        try:
            for mask in masks:
                held |= mask
                _post_modifier(MODIFIER_KEYCODES[mask], held)
            for code in codes:
                for down in (True, False):
                    event = Quartz.CGEventCreateKeyboardEvent(None, code, down)
                    Quartz.CGEventSetFlags(event, flags)
                    _post(event)
        finally:
            for mask in reversed(masks):
                held &= ~mask
                _post_modifier(MODIFIER_KEYCODES[mask], held)


def _latin_layout():
    from opendive import layouts

    return layouts.latin_layout()


def _post_modifier(code: int, flags: int) -> None:
    event = Quartz.CGEventCreateKeyboardEvent(None, code, bool(flags))
    Quartz.CGEventSetType(event, Quartz.kCGEventFlagsChanged)
    Quartz.CGEventSetFlags(event, flags)
    _post(event)


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _chunks(text: str, size: int) -> list[str]:
    chunks, current = [], ""
    for char in text:
        if current and _utf16_len(current + char) > size:
            chunks.append(current)
            current = ""
        current += char
    if current:
        chunks.append(current)
    return chunks


SHIFTED = {
    "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8", "(": "9", ")": "0",
    "_": "-", "+": "=", "{": "[", "}": "]", "|": "\\", ":": ";", '"': "'", "<": ",", ">": ".", "?": "/", "~": "`",
}  # fmt: skip


def ascii_key(char: str) -> tuple[int, int] | None:
    """(US key code, flags) for a printable ASCII character, so apps that read key codes (Calculator, games,
    terminals) get real keys; the event also carries the character itself, so any keyboard layout types it right."""
    if char == " ":
        return KEYCODES["space"], 0
    if char.isascii() and char.isalpha():
        return KEYCODES[char.lower()], Quartz.kCGEventFlagMaskShift if char.isupper() else 0
    if char in KEYCODES and len(char) == 1:
        return KEYCODES[char], 0
    if char in SHIFTED:
        return KEYCODES[SHIFTED[char]], Quartz.kCGEventFlagMaskShift
    return None


def _post_unicode(piece: str, code: int = 0, flags: int = 0) -> None:
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(event, flags)
        Quartz.CGEventKeyboardSetUnicodeString(event, _utf16_len(piece), piece)
        _post(event)


class TypingInterrupted(RuntimeError):
    """Another app came to the front while typing: the rest was not typed."""


def _front_pid() -> int | None:
    front = NSWorkspace.sharedWorkspace().frontmostApplication()
    return int(front.processIdentifier()) if front is not None else None


TYPE_CHECK_EVERY = 40  # characters between checks that the same app is still in front


def type_text(text: str, chunk: int = 20, gap_s: float = 0.0, front_pid=_front_pid) -> None:
    """ASCII goes key by key with real key codes (plus the character); other scripts (Cyrillic, emoji...) go as
    whole unicode strings in chunks. No clipboard is touched. If another app comes to the front while typing (a
    dialog, the user switching apps), typing stops before the next piece and before any Enter, so the rest never
    lands in the wrong window."""
    start = front_pid()
    typed = 0

    def still_there(next_count: int) -> None:
        nonlocal typed
        if next_count // TYPE_CHECK_EVERY != typed // TYPE_CHECK_EVERY or next_count == -1:
            now = front_pid()
            if start is not None and now is not None and now != start:
                raise TypingInterrupted(f"another app came to the front: typing stopped after {typed} characters")
        if next_count >= 0:
            typed = next_count

    lines = text.split("\n")
    for index, line in enumerate(lines):
        pending = ""
        for char in line:
            key = ascii_key(char)
            if key is None:
                pending += char
                continue
            for piece in _chunks(pending, max(1, chunk)):
                still_there(typed + len(piece))
                _post_unicode(piece)
            pending = ""
            still_there(typed + 1)
            _post_unicode(char, *key)
            if gap_s:
                time.sleep(gap_s / 4)
        for piece in _chunks(pending, max(1, chunk)):
            still_there(typed + len(piece))
            _post_unicode(piece)
            if gap_s:
                time.sleep(gap_s)
        if index < len(lines) - 1:
            still_there(-1)  # never press Enter into another app
            press_keys(["enter"])


_PASTE_LOCK = threading.Lock()
_PASTE = {"saved": None, "pending": False, "generation": 0}


def paste_text(text: str, restore_after_s: float = 0.6) -> None:
    """Put text on the clipboard, press cmd+v, and put the user's clipboard back (plain text, which is what most
    clipboards hold) `restore_after_s` later, in the background: the app reads the clipboard when it handles cmd+v,
    but the next step need not wait for that (a 10-line Blender script spent 6 s here). Pastes in a row keep the
    user's own clipboard from before the first and put it back once, after the last."""
    board = NSPasteboard.generalPasteboard()
    with _PASTE_LOCK:
        if not _PASTE["pending"]:
            _PASTE["saved"], _PASTE["pending"] = board.stringForType_(NSPasteboardTypeString), True
        _PASTE["generation"] += 1
        generation = _PASTE["generation"]
        board.clearContents()
        board.setString_forType_(text, NSPasteboardTypeString)
    time.sleep(0.02)
    press_keys(["cmd", "v"])

    def restore() -> None:
        time.sleep(restore_after_s)
        with _PASTE_LOCK:
            if _PASTE["generation"] != generation:
                return  # a later paste puts it back after itself
            board.clearContents()
            if _PASTE["saved"] is not None:
                board.setString_forType_(_PASTE["saved"], NSPasteboardTypeString)
            _PASTE["saved"], _PASTE["pending"] = None, False

    threading.Thread(target=restore, name="clipboard-restore", daemon=True).start()


def press_code(code: int, flags: int = 0) -> None:
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(event, flags)
        _post(event)


def hold_keys(keys: list[str], seconds: float, stop: threading.Event | None = None) -> None:
    """Hold keys down for a while: walking in games (w, a, s, d, space, arrows)."""
    flags, codes = 0, []
    for key in keys:
        name = key.strip().lower()
        if name in MODIFIERS:
            flags |= MODIFIERS[name]
        elif name in KEYCODES:
            codes.append(KEYCODES[name])
        else:
            raise DesktopError(f"unknown key {key!r}")
    if not codes:
        raise DesktopError("hold needs at least one non-modifier key")
    for code in codes:
        event = Quartz.CGEventCreateKeyboardEvent(None, code, True)
        Quartz.CGEventSetFlags(event, flags)
        _post(event)
    try:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and not (stop is not None and stop.is_set()):
            time.sleep(0.01)
    finally:
        for code in reversed(codes):
            event = Quartz.CGEventCreateKeyboardEvent(None, code, False)
            Quartz.CGEventSetFlags(event, flags)
            _post(event)


# ---------------------------------------------------------------- windows (the instant version of the Window menu)


def list_windows(limit: int = 30) -> list[WindowInfo]:
    """Normal app windows, front to back, on every Space. Titles need Screen Recording access."""
    options = Quartz.kCGWindowListOptionAll | Quartz.kCGWindowListExcludeDesktopElements
    raw = Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []
    windows: list[WindowInfo] = []
    for info in raw:
        if info.get("kCGWindowLayer", 1) != 0:
            continue
        title = str(info.get("kCGWindowName") or "").strip()
        app = str(info.get("kCGWindowOwnerName") or "")
        bounds = info.get("kCGWindowBounds") or {}
        w, h = float(bounds.get("Width", 0)), float(bounds.get("Height", 0))
        if not title or w < 120 or h < 80 or app in ("Window Server", "Dock", "OPENDIVE"):
            continue
        windows.append(
            WindowInfo(app, title[:160], int(info.get("kCGWindowOwnerPID", 0)),
                       (float(bounds.get("X", 0)), float(bounds.get("Y", 0)), w, h),
                       bool(info.get("kCGWindowIsOnscreen", False)))  # fmt: skip
        )
        if len(windows) >= limit:
            break
    return windows


def _find_window(title: str | None, app: str | None) -> tuple[int, str, Any, str]:
    """(pid, app name, AX window, window title). No title: that app's main window, or the frontmost app's."""
    if not title and app:  # "the browser", "Dia": the app's own focused (or first) window, wherever it is
        pid = running_pid(app)
        if pid is None:
            raise DesktopError(f"{app} is not running")
        window = focused_window(pid) or next(iter(_attr(app_element(pid), "AXWindows") or []), None)
        if window is None:
            raise DesktopError(f"{app} has no window")
        running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        name = str(running.localizedName()) if running is not None else app
        return pid, name, window, _string(_attr(window, "AXTitle"), 300) or ""
    if not title:
        front = frontmost_app()
        if front is None or (app and normalize(app) not in normalize(front.name)):
            raise DesktopError("no window to work with; name its title")
        window = focused_window(front.pid)
        if window is None:
            raise DesktopError(f"{front.name} has no window")
        return front.pid, front.name, window, _string(_attr(window, "AXTitle"), 300) or ""
    wanted = normalize(title)
    wanted_app = normalize(app) if app else None
    candidates: list[tuple[int, str]] = []
    seen: set[int] = set()
    windows = [w for w in list_windows(60) if not wanted_app or wanted_app in normalize(w.app)]
    # apps whose window titles already match go first: only they get the (slow) per-app AX walk in most cases
    windows.sort(key=lambda w: wanted not in normalize(w.title))
    for window in windows:
        if window.pid in seen:
            continue
        seen.add(window.pid)
        candidates.append((window.pid, window.app))
    if not candidates:  # no Screen Recording access: fall back to every regular app
        for running in NSWorkspace.sharedWorkspace().runningApplications():
            if running.activationPolicy() == 0:
                name = str(running.localizedName() or "")
                if not wanted_app or wanted_app in normalize(name):
                    candidates.append((int(running.processIdentifier()), name))
    for pid, app_name in candidates:
        for window in _attr(app_element(pid), "AXWindows") or []:
            window_title = _string(_attr(window, "AXTitle"), 300) or ""
            if wanted in normalize(window_title):
                return pid, app_name, window, window_title
    raise DesktopError(f'no window titled like "{title}"')


def focus_window(title: str | None, app: str | None = None) -> str:
    """Bring the window whose title contains `title` to the front (AX raise + activate)."""
    pid, app_name, window, window_title = _find_window(title, app)
    if _attr(window, "AXMinimized"):
        AXUIElementSetAttributeValue(window, "AXMinimized", False)
    AXUIElementPerformAction(window, "AXRaise")
    AXUIElementSetAttributeValue(window, "AXMain", True)
    _activate(pid)
    _wait_front(lambda front: front.pid == pid, 1.5)
    return f'{app_name} - "{window_title}"'


def _dock_item(pid: int) -> Any:
    """The app's icon in the Dock (every running regular app has one), as an accessibility element."""
    running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    name = str(running.localizedName() or "") if running is not None else ""
    dock = next((app for app in NSWorkspace.sharedWorkspace().runningApplications()
                 if app.bundleIdentifier() == "com.apple.dock"), None)  # fmt: skip
    if not name or dock is None:
        return None
    for group in _attr(app_element(int(dock.processIdentifier())), "AXChildren") or []:
        for item in _attr(group, "AXChildren") or []:
            if _string(_attr(item, "AXTitle")) == name:
                return item
    return None


def _press_dock(pid: int) -> bool:
    """What the user does when an app will not come forward: click its Dock icon. The Dock may switch apps when a
    background process may not, and it opens a window for an app that has none (Calendar was running windowless,
    and Pip waited 2.5 s for it, failed, and had to click the Dock on the next round)."""
    item = _dock_item(pid)
    return item is not None and AXUIElementPerformAction(item, "AXPress") == 0


def _activate(pid: int, *, trusted: bool | None = None) -> None:
    """Bring an app forward from a background process.

    macOS (cooperative activation) can refuse to switch apps while the user works in another one, and `open -a`
    alone then leaves the target behind. So: the Accessibility "frontmost" attribute first (instant; window
    switchers use it), then LaunchServices.
    """
    running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if running is None:
        return
    if running.isHidden():
        running.unhide()
    if trusted is None:
        trusted = is_trusted()
    if trusted:
        try:
            status = AXUIElementSetAttributeValue(app_element(pid), "AXFrontmost", True)
            if status == 0 and _wait_front(lambda front: front.pid == pid, 0.3):
                return
        except Exception:  # noqa: BLE001 - fall back to LaunchServices
            log.debug("AXFrontmost failed for pid %s", pid)
        with contextlib.suppress(Exception):
            if _press_dock(pid) and _wait_front(lambda front: front.pid == pid, 0.3):
                log.info("an app came forward from its Dock icon")
                return
    bundle = running.bundleURL()
    if bundle is not None:
        # Without Accessibility go straight to LaunchServices. The caller still verifies the foreground PID.
        subprocess.run(["open", "-a", str(bundle.path())], capture_output=True, timeout=10, check=False)
    else:
        running.activateWithOptions_(0)


BROWSER_WORDS = {"browser", "the browser", "web browser", "браузер"}


def running_pid(name: str) -> int | None:
    """Pid of a running regular app by its name (exact match first, then a containing one); "browser" = the default."""
    if normalize(name) in BROWSER_WORDS:
        path = default_app_for("https://example.com")
        name = Path(path).stem if path else name
    wanted = normalize(name)
    if not wanted:
        return None
    loose = None
    for running in NSWorkspace.sharedWorkspace().runningApplications():
        if running.activationPolicy() != 0:
            continue
        label = normalize(str(running.localizedName() or ""))
        if label == wanted:
            return int(running.processIdentifier())
        if loose is None and label and (wanted in label or label in wanted):
            loose = int(running.processIdentifier())
    return loose


def displays() -> list[tuple[float, float, float, float]]:
    """Display frames in points (main display first), top-left origin."""
    error, ids, count = Quartz.CGGetActiveDisplayList(16, None, None)
    if error != 0 or not ids:
        ids = [Quartz.CGMainDisplayID()]
    main = Quartz.CGMainDisplayID()
    ordered = sorted(ids[: count or len(ids)], key=lambda d: d != main)
    frames = []
    for display in ordered:
        b = Quartz.CGDisplayBounds(display)
        frames.append((b.origin.x, b.origin.y, b.size.width, b.size.height))
    return frames


MENU_BAR_H = 38  # menu bar plus a little air


def arrange_window(title: str | None, app: str | None, display: str | int = "current", position: str = "center") -> str:
    """Move/resize a window: center, maximize, left, right, top, bottom - on the main, current or Nth display."""
    pid, app_name, window, window_title = _find_window(title, app)
    origin, size = _point(_attr(window, "AXPosition")), _size(_attr(window, "AXSize"))
    if origin is None or size is None:
        raise DesktopError("the window cannot be moved")
    screens = displays()
    if display == "main":
        target = screens[0]
    elif isinstance(display, int) or str(display).isdigit():
        index = int(display)
        if not 0 <= index < len(screens):
            raise DesktopError(f"there are {len(screens)} displays")
        target = screens[index]
    else:  # the display the window is on now
        cx, cy = origin[0] + size[0] / 2, origin[1] + size[1] / 2
        target = next((d for d in screens if d[0] <= cx < d[0] + d[2] and d[1] <= cy < d[1] + d[3]), screens[0])
    dx, dy, dw, dh = target
    dy, dh = dy + MENU_BAR_H, dh - MENU_BAR_H
    w, h = min(size[0], dw), min(size[1], dh)
    frames = {
        "center": (dx + (dw - w) / 2, dy + (dh - h) / 2, w, h),
        "maximize": (dx, dy, dw, dh),
        "left": (dx, dy, dw / 2, dh),
        "right": (dx + dw / 2, dy, dw / 2, dh),
        "top": (dx, dy, dw, dh / 2),
        "bottom": (dx, dy + dh / 2, dw, dh / 2),
    }
    if position not in frames:
        raise DesktopError(f"position must be one of {', '.join(frames)}")
    x, y, w, h = frames[position]
    AXUIElementSetAttributeValue(window, "AXPosition", AXValueCreate(kAXValueCGPointType, Quartz.CGPoint(x, y)))
    AXUIElementSetAttributeValue(window, "AXSize", AXValueCreate(kAXValueCGSizeType, Quartz.CGSize(w, h)))
    AXUIElementSetAttributeValue(window, "AXPosition", AXValueCreate(kAXValueCGPointType, Quartz.CGPoint(x, y)))
    AXUIElementPerformAction(window, "AXRaise")
    _activate(pid)
    return f'{app_name} - "{window_title}" {position} on display {screens.index(target)}'


# ---------------------------------------------------------------- Spotlight

SYMBOLIC_HOTKEYS = Path.home() / "Library" / "Preferences" / "com.apple.symbolichotkeys.plist"
SPOTLIGHT_HOTKEY_ID = "64"


def spotlight_shortcut() -> tuple[int, int]:
    """The user's real Spotlight shortcut (many Russian layouts move ⌘Space to input switching)."""
    try:
        with SYMBOLIC_HOTKEYS.open("rb") as handle:
            entry = plistlib.load(handle)["AppleSymbolicHotKeys"][SPOTLIGHT_HOTKEY_ID]
    except (OSError, KeyError, plistlib.InvalidFileException):
        return KEYCODES["space"], int(Quartz.kCGEventFlagMaskCommand)
    if not entry.get("enabled", True):
        raise DesktopError("the Spotlight shortcut is turned off in Keyboard settings")
    _, code, modifiers = entry["value"]["parameters"]
    return int(code), int(modifiers)  # NSEvent modifier bits == CGEventFlags bits


def spotlight(query: str, enter: bool = True, chunk: int = 20, app_wait_s: float = 3.0,
              already_open: bool = False) -> AppInfo | None:
    """Open Spotlight, type `query` and (with enter) open the top hit. already_open: Spotlight is up from words typed
    while the user was still talking; select what is there and type over it instead of pressing the shortcut, which
    would close it. An empty query only opens it."""
    before = frontmost_app()
    if already_open:
        press_keys(["cmd", "a"])
    else:
        code, flags = spotlight_shortcut()
        press_code(code, flags)
        time.sleep(0.22)  # the Spotlight panel animates in
    if query:
        type_text(query, chunk)
    if not enter or not query:
        return None
    time.sleep(0.45)  # results settle (the top hit changes while typing)
    press_keys(["enter"])
    moved = lambda app: before is None or app.pid != before.pid  # noqa: E731
    # an app coming forward takes a moment; a hit that opens in the app already in front (a file, a web search, a
    # setting) never changes it, and waiting the full time for that stalled the next step by 3 s
    if not _wait_front(moved, min(0.8, app_wait_s)) and app_wait_s > 0.8 and _launching():
        _wait_front(moved, app_wait_s - 0.8)
    return frontmost_app()


def _launching() -> bool:
    """Is an app still starting (a cold launch from Spotlight can take seconds to come forward)?"""
    try:
        return any(not app.isFinishedLaunching() and app.activationPolicy() == 0  # a regular app with windows
                   for app in NSWorkspace.sharedWorkspace().runningApplications())
    except Exception:  # noqa: BLE001 - unknown: wait as before
        return True


# ---------------------------------------------------------------- apps and URLs


def _wait_front(predicate, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app = frontmost_app()
        if app is not None and predicate(app):
            return True
        time.sleep(0.02)
    return False


RAISE_WAIT_S = 1.0  # a running app that has not come forward by then will not: Spotlight opens it instead


def open_app(name: str, timeout_s: float = 3.0, via_spotlight: bool = False) -> AppInfo:
    """LaunchServices first (fastest); Spotlight when the name is localized or unknown, or when asked to."""
    wanted = normalize(name)
    if via_spotlight:
        app = spotlight(name, app_wait_s=timeout_s)
        if app is None:
            raise DesktopError(f"Spotlight did not open {name!r}")
        return app
    def matches(app: AppInfo) -> bool:
        return wanted in normalize(app.name) or normalize(app.name) in wanted

    trusted = is_trusted()
    pid = running_pid(name)
    if pid is not None:  # already running: raise it (works even while the user is in another app)
        _activate(pid, trusted=trusted)
        if not _wait_front(lambda app: app.pid == pid, min(timeout_s, RAISE_WAIT_S)):
            if not trusted:
                raise DesktopError(f"{name} did not come to the front and Spotlight needs Accessibility")
            # some apps will not come forward for a background process (Calendar, twice: 2.5 s lost, then a failed
            # step and a replan with the stronger model). Spotlight opens them as the user would, in under a second
            log.info("%s did not come to the front; opening it from Spotlight", name)
            app = spotlight(name, app_wait_s=timeout_s)
            if app is None or not (app.pid == pid or matches(app)):
                raise DesktopError(f"{name} is running but did not come to the front, not even from Spotlight")
    else:
        result = subprocess.run(["open", "-a", name], capture_output=True, text=True, timeout=10, check=False)
        if result.returncode != 0:
            if not trusted:
                raise DesktopError(f"cannot open {name!r} and Spotlight needs Accessibility")
            log.info("open -a %r failed (%s); trying Spotlight", name, result.stderr.strip())
            app = spotlight(name, app_wait_s=timeout_s)
            if app is None:
                raise DesktopError(f"cannot open {name!r}")
            return app
        if not _wait_front(matches, timeout_s):
            raise DesktopError(f"{name} did not come to the front within {timeout_s:g} s")
    app = frontmost_app()
    if app is None or not (app.pid == pid if pid is not None else matches(app)):
        raise DesktopError(f"{name} lost focus before the launch was confirmed")
    if not trusted:
        return app  # focus verified above. AXFocusedWindow is inaccessible without the permission.
    window = focused_window(app.pid)
    deadline = time.monotonic() + timeout_s
    reopened = pid is None  # a running app in front with no window: its Dock icon opens one, as for the user
    while window is None and time.monotonic() < deadline:  # a freshly launched app needs a moment for a window
        time.sleep(0.03)
        window = focused_window(app.pid)
        if window is None and not reopened and time.monotonic() > deadline - timeout_s + 0.3:
            reopened = True
            with contextlib.suppress(Exception):
                _press_dock(app.pid)
    return app


def default_app_for(url: str) -> str | None:
    """Path of the app that opens this URL (the default browser for http/https)."""
    target = NSWorkspace.sharedWorkspace().URLForApplicationToOpenURL_(NSURL.URLWithString_(url))
    return str(target.path()) if target is not None else None


def _wait_title_settles(pid: int, before: str | None, timeout_s: float, settle_s: float = 0.3) -> str | None:
    """Wait until the front window's title changes from `before` and stops changing (the page has loaded)."""
    deadline = time.monotonic() + timeout_s
    last, stable_since = None, time.monotonic()
    while time.monotonic() < deadline:
        title = window_title(pid)
        if title != last:
            last, stable_since = title, time.monotonic()
        elif title and title != before and time.monotonic() - stable_since >= settle_s:
            return title
        time.sleep(0.05)
    return last


_BROWSERS: set[str] | None = None


def web_browsers() -> set[str]:
    """Names (normalized) of the apps macOS can open a web link in: whatever the user has installed, no list."""
    global _BROWSERS
    if _BROWSERS is None:
        import tempfile

        def openers(url) -> set[str]:
            return {normalize(Path(str(app.path())).stem)
                    for app in NSWorkspace.sharedWorkspace().URLsForApplicationsToOpenURL_(url) or []}

        names: set[str] = set()
        with contextlib.suppress(Exception), tempfile.TemporaryDirectory() as folder:
            page = Path(folder) / "page.html"
            page.write_text("<html></html>")
            # a browser opens web links and web pages: a terminal or a chat app may claim links but not pages
            names = openers(NSURL.URLWithString_("https://example.com")) & openers(NSURL.fileURLWithPath_(str(page)))
        _BROWSERS = names
    return _BROWSERS


def open_url(url: str, timeout_s: float = 4.0, browser: str | None = None) -> str:
    """Open a URL in its default app (or in `browser`, an app by name) and bring that app forward.

    A plain `open URL` from a background process lets macOS (cooperative activation) load the page in the background
    without raising the browser, so the planner would look at the wrong app. `open -a <browser> URL` activates it.
    """
    front = frontmost_app()
    app_path = _app_path(browser) if browser and normalize(browser) not in BROWSER_WORDS else default_app_for(url)
    if browser and app_path is None and normalize(browser) not in BROWSER_WORDS:
        raise DesktopError(f'no app called "{browser}" to open {url} in')
    command = ["open", "-a", app_path, url] if app_path else ["open", url]
    result = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
    if result.returncode != 0:
        raise DesktopError(f"cannot open {url}: {result.stderr.strip()}")
    app_name = normalize(Path(app_path).stem) if app_path else None
    if app_name and not _wait_front(lambda app: normalize(app.name) == app_name, 0.5):
        pid = running_pid(Path(app_path).stem)
        if pid is not None:  # the page opened behind the app the user is in: raise the browser ourselves
            _activate(pid)
        _wait_front(lambda app: normalize(app.name) == app_name, min(1.5, timeout_s))
    browser = frontmost_app()
    if browser is None:
        return "opened"
    if not is_trusted():
        return "opened"  # LaunchServices accepted the request. AX cannot confirm the title or page readiness.
    before = window_title(browser.pid) if front is None or front.pid == browser.pid else None
    title = _wait_title_settles(browser.pid, before, timeout_s)
    return f'{browser.name} - "{title}"' if title else f"{browser.name} - page opened"


def _app_path(name: str) -> str | None:
    """The path of an installed app by its name ("Safari", "Google Chrome", "Dia"), or None."""
    path = NSWorkspace.sharedWorkspace().fullPathForApplication_(name)
    return str(path) if path else None


def quit_app(name: str, timeout_s: float = 5.0) -> str:
    """Ask a running app to quit, the way ⌘Q or its Dock menu does: it may still ask to save, and it decides. Never
    force-quits. OPENDIVE itself is never quit."""
    pid = running_pid(name)
    if pid is None:
        return f"{name} is not running"
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    label = str(app.localizedName() or name) if app is not None else name
    if app is None or normalize(label) in {"opendive"}:
        raise DesktopError(f"will not quit {label}")
    app.terminate()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if app.isTerminated():
            return f"{label} quit"
        time.sleep(0.1)
    return f"{label} was asked to quit and is still open (it may be asking to save)"


def display_preview(index: int, max_side: int = 768, quality: int = 50) -> bytes | None:
    """A small JPEG of display `index` (as in displays(): 0 is the main one), for the planner to read."""
    from PIL import Image

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "display.png"
        result = subprocess.run(["screencapture", "-x", "-D", str(index + 1), str(path)], capture_output=True,
                                timeout=10, check=False)  # fmt: skip
        if result.returncode != 0 or not path.exists():
            return None
        image = Image.open(path).convert("RGB")
    image.thumbnail((max_side, max_side))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def screenshot_jpeg(max_side: int = 1280, quality: int = 60) -> bytes | None:
    """Fallback screenshot when the VLA's live stream is not running."""
    from PIL import Image

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "screen.png"
        result = subprocess.run(["screencapture", "-x", "-m", str(path)], capture_output=True, timeout=10, check=False)
        if result.returncode != 0 or not path.exists():
            return None
        image = Image.open(path).convert("RGB")
    image.thumbnail((max_side, max_side))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()
