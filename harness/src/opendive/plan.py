"""The planner's output language: one JSON object per line (JSONL).

The planner streams lines; every complete line becomes a plan item the moment its
newline arrives, so the first action starts while the model is still writing the rest.
That pipelining is the single biggest latency win of the harness.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

MAX_WAIT_S = 10.0
MAX_POINTER_TIMEOUT_S = 60.0
MAX_REPEAT_S = 600.0
MAX_GAME_S = 120.0  # one game hand step; the game hand itself caps any run at game_hand.MAX_SECONDS
MAX_SCROLL = 30
SHAPES = ("circle", "box", "arrow", "label", "underline", "highlight", "text", "line")
COLORS = ("coral", "red", "yellow", "green", "blue", "purple", "teal", "white", "black")
CORNERS = ("top-right", "top-left", "bottom-right", "bottom-left")
SCROLL_DIRECTIONS = ("up", "down", "left", "right")
URL_SCHEMES = ("http://", "https://", "mailto:")


class PlanError(ValueError):
    """A line looked like an instruction but broke the contract."""


@dataclass(frozen=True)
class Action:
    kind: str
    args: dict[str, Any] = field(default_factory=dict)
    sensitive: bool = False

    @property
    def label(self) -> str:
        return describe(self)


@dataclass(frozen=True)
class Title:
    """A 2-4 word name for the task, shown in the pill (like Skydive's "Draw usage diagram")."""

    text: str


@dataclass(frozen=True)
class Say:
    text: str


@dataclass(frozen=True)
class Ask:
    text: str


@dataclass(frozen=True)
class Ignore:
    """The utterance was not addressed to OPENDIVE (talking to a chat, a call, someone in the room)."""

    reason: str


@dataclass(frozen=True)
class Remember:
    """A fact to keep in long-term memory across sessions."""

    fact: str


@dataclass(frozen=True)
class Progress:
    """The planner's working checklist for a long task (kept by the agent and shown back every round)."""

    text: str


@dataclass(frozen=True)
class Check:
    reason: str


@dataclass(frozen=True)
class Done:
    summary: str


PlanItem = Action | Title | Say | Ask | Remember | Progress | Ignore | Check | Done


def _text(raw: dict, name: str, *, required: bool = True, limit: int = 2000) -> str | None:
    value = raw.get(name)
    if value is None:
        if required:
            raise PlanError(f"missing {name!r}")
        return None
    if not isinstance(value, str) or (required and not value.strip()):
        raise PlanError(f"{name!r} must be a non-empty string")
    return value[:limit]


def _number(raw: dict, name: str, default: float, low: float, high: float) -> float:
    value = raw.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise PlanError(f"{name!r} must be a number")
    return float(min(max(value, low), high))


def _str_list(raw: dict, name: str) -> list[str]:
    value = raw.get(name)
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value):
        raise PlanError(f"{name!r} must be a non-empty list of strings")
    return value


def _validate(kind: str, raw: dict) -> dict[str, Any]:
    match kind:
        case "open_app":
            return {"app": _text(raw, "app", limit=200)}
        case "open_url":
            url = _text(raw, "url")
            if not url.lower().startswith(URL_SCHEMES):
                raise PlanError("open_url takes http(s) or mailto URLs only")
            browser = _text(raw, "browser", required=False, limit=100)
            return {"url": url, **({"browser": browser.strip()} if browser and browser.strip() else {})}
        case "quit_app":
            return {"app": _text(raw, "app", limit=100)}
        case "press":
            return {
                "target": _text(raw, "target", limit=300),
                "role": _text(raw, "role", required=False, limit=40),
                "fallback": _text(raw, "fallback", required=False, limit=400),
                "count": int(_number(raw, "count", 1, 1, 3)),
            }
        case "pointer":
            end = raw.get("end", "release")
            if end not in ("release", "status"):
                raise PlanError("pointer end must be 'release' or 'status'")
            args = {
                "instruction": _text(raw, "instruction", limit=400),
                "end": end,
                "timeout_s": _number(raw, "timeout_s", 15.0, 1.0, MAX_POINTER_TIMEOUT_S),
                "outside": bool(raw.get("outside", False)),
            }
            area = raw.get("area")
            if area not in (None, "screen", "window"):
                raise PlanError('pointer "area" is "window" (only the app\'s front window) or "screen"')
            if area == "window":
                args["window_only"] = True
            # "repeat_s": play the instruction again and again for that long, each time from a fresh look at the
            # live screen (a target that moves or changes after each click); "until" ends it early (as in wait_for)
            if "repeat_s" in raw:
                args["repeat_s"] = _number(raw, "repeat_s", 10.0, 1.0, MAX_REPEAT_S)
                until = raw.get("until")
                if until is not None:
                    if not isinstance(until, dict):
                        raise PlanError('pointer "until" takes {"title"|"element"|"gone": text}')
                    args["until"] = {key: _text(until, key, required=False, limit=200) for key in ("title", "element", "gone")}
                    if not any(args["until"].values()):
                        raise PlanError('pointer "until" needs a title, an element or a gone element')
            return args
        case "click":
            button = raw.get("button", "left")
            if button not in ("left", "right"):
                raise PlanError("click button must be 'left' or 'right'")
            common = {"button": button, "count": int(_number(raw, "count", 1, 1, 3)),
                      "outside": bool(raw.get("outside", False))}  # fmt: skip
            target = _text(raw, "target", required=False, limit=200)
            if target and target.strip():  # what the click must hit: checked before the mouse moves
                common["target"] = target.strip()
            if "sx" in raw or "sy" in raw:  # pixels of the attached screenshot; the harness maps them to points
                return {"sx": _number(raw, "sx", 0, 0, 100000), "sy": _number(raw, "sy", 0, 0, 100000), **common}
            if "x" not in raw or "y" not in raw:
                raise PlanError("click needs sx/sy (screenshot pixels) or x/y (screen points)")
            return {"x": _number(raw, "x", 0, -100000, 100000), "y": _number(raw, "y", 0, -100000, 100000), **common}
        case "paste":
            text = raw.get("text")
            if not isinstance(text, str) or text == "":
                raise PlanError("paste needs non-empty 'text'")
            return {"text": text[:200000], "enter": bool(raw.get("enter", False))}
        case "type":
            text = raw.get("text")
            if not isinstance(text, str) or text == "":
                raise PlanError("type needs non-empty 'text'")
            out = {"text": text[:20000], "enter": bool(raw.get("enter", False))}
            follows = _text(raw, "follows", required=False, limit=200)
            if follows and follows.strip():  # live: the words after these in the spoken request
                out["follows"] = follows.strip()
            return out
        case "key":
            out = {"keys": [k.lower() for k in _str_list(raw, "keys")]}
            if raw.get("outside"):  # the user asked for a system shortcut (e.g. to switch the keyboard layout)
                out["outside"] = True
            return out
        case "menu":
            return {"path": _str_list(raw, "path")}
        case "drag":  # press, move through the points, release: draw a shape, move an object, select an area
            pixels = "spath" in raw
            path = raw.get("spath" if pixels else "path")
            if not isinstance(path, list) or not 2 <= len(path) <= 200:
                raise PlanError("drag needs spath (screenshot pixels) or path (points): 2 to 200 [x, y] pairs")
            try:
                points = [[float(p[0]), float(p[1])] for p in path]
            except (TypeError, ValueError, IndexError) as error:
                raise PlanError("drag points must be [x, y] pairs of numbers") from error
            keys = [k.lower() for k in raw.get("keys", []) if isinstance(k, str) and k.lower() in ("shift", "alt",
                                                                                                    "option", "cmd")]
            return {"spath" if pixels else "path": points, "seconds": _number(raw, "seconds", 0.25, 0.05, 5.0),
                    "keys": keys}  # fmt: skip
        case "scroll":
            direction = raw.get("direction", "down")
            if direction not in SCROLL_DIRECTIONS:
                raise PlanError(f"scroll direction must be one of {SCROLL_DIRECTIONS}")
            out = {
                "direction": direction,
                "amount": int(_number(raw, "amount", 5, 1, MAX_SCROLL)),
                "until": _text(raw, "until", required=False, limit=300),
            }
            # where: what to scroll (a label in it), or a point in it; none = the window's main scrolling part
            target = _text(raw, "target", required=False, limit=200)
            if target and target.strip():
                out["target"] = target.strip()
            elif "sx" in raw and "sy" in raw:
                out.update(sx=_number(raw, "sx", 0, 0, 100000), sy=_number(raw, "sy", 0, 0, 100000))
            elif "x" in raw and "y" in raw:
                out.update(x=_number(raw, "x", 0, -100000, 100000), y=_number(raw, "y", 0, -100000, 100000))
            return out
        case "wait":
            return {"seconds": _number(raw, "seconds", 0.5, 0.0, MAX_WAIT_S)}
        case "spotlight":  # an empty query only opens Spotlight (the words follow once the user says them)
            out = {"query": _text(raw, "query", required=False, limit=200) or "", "enter": bool(raw.get("enter", True))}
            follows = _text(raw, "follows", required=False, limit=200)
            if follows and follows.strip():
                out["follows"] = follows.strip()
            return out
        case "focus_window":
            title = _text(raw, "title", required=False, limit=200)
            app = _text(raw, "app", required=False, limit=100)
            if not title and not app:
                raise PlanError("focus_window needs a title or an app")
            return {"title": title, "app": app}
        case "arrange_window":
            position = raw.get("position", "center")
            if position not in ("center", "maximize", "left", "right", "top", "bottom"):
                raise PlanError("arrange_window position: center, maximize, left, right, top or bottom")
            display = raw.get("display", "current")
            if not (display in ("main", "current") or (isinstance(display, int) and not isinstance(display, bool))):
                raise PlanError("arrange_window display: main, current or a display number")
            return {"title": _text(raw, "title", required=False, limit=200),
                    "app": _text(raw, "app", required=False, limit=100), "display": display, "position": position}
        case "play":
            keys = [k.lower() for k in raw.get("keys", ["left", "right", "up", "down", "space"]) if isinstance(k, str)]
            return {"goal": _text(raw, "goal", limit=300), "seconds": _number(raw, "seconds", 20, 1, 120),
                    "keys": keys or ["left", "right", "space"]}
        case "game":  # the game hand (opendive/game_hand.py): a game-playing policy on the live frames
            return {"goal": _text(raw, "goal", required=False, limit=300) or "",
                    "seconds": _number(raw, "seconds", 60, 1, MAX_GAME_S)}  # fmt: skip
        case "hold":
            keys = [k.lower() for k in _str_list(raw, "keys")]
            return {"keys": keys, "seconds": _number(raw, "seconds", 0.5, 0.05, MAX_WAIT_S)}
        case "annotate":
            shape = raw.get("shape", "circle")
            if shape not in SHAPES:
                raise PlanError(f"annotate shape must be one of {SHAPES}")
            color = raw.get("color", "coral")
            if color not in COLORS:
                raise PlanError(f"annotate color must be one of {COLORS}")
            args: dict[str, Any] = {
                "shape": shape,
                "target": _text(raw, "target", required=False, limit=300),
                "text": _text(raw, "text", required=False, limit=500),
                "id": _text(raw, "id", required=False, limit=40),
                "color": color,
            }
            if all(k in raw for k in ("x", "y")):
                args["rect"] = [
                    _number(raw, "x", 0, -100000, 100000),
                    _number(raw, "y", 0, -100000, 100000),
                    _number(raw, "w", 80, 1, 100000),
                    _number(raw, "h", 80, 1, 100000),
                ]
            elif all(k in raw for k in ("sx", "sy")):  # screenshot pixels, mapped to points by the executor
                args["srect"] = [
                    _number(raw, "sx", 0, -100000, 100000),
                    _number(raw, "sy", 0, -100000, 100000),
                    _number(raw, "sw", 80, 1, 100000),
                    _number(raw, "sh", 80, 1, 100000),
                ]
            if isinstance(raw.get("to"), list) and len(raw["to"]) == 2:
                args["to"] = [_number({"v": raw["to"][0]}, "v", 0, -100000, 100000),
                              _number({"v": raw["to"][1]}, "v", 0, -100000, 100000)]  # fmt: skip
            if args["target"] is None and "rect" not in args and "srect" not in args:
                raise PlanError("annotate needs 'target', x/y or sx/sy")
            return args
        case "erase":
            args = {"id": _text(raw, "id", required=False, limit=40), "text": _text(raw, "text", required=False, limit=200)}
            if not args["id"] and not args["text"]:
                raise PlanError("erase needs the drawing's id or some of its text")
            return args
        case "recolor":
            color = raw.get("color")
            if color not in COLORS:
                raise PlanError(f"recolor color must be one of {COLORS}")
            return {"id": _text(raw, "id", required=False, limit=40), "text": _text(raw, "text", required=False, limit=200),
                    "color": color}  # fmt: skip
        case "when":
            condition = {key: _text(raw, key, required=False, limit=300) for key in ("file", "title", "element", "gone", "app")}
            if not any(condition.values()):
                raise PlanError("when needs a condition: file, title, element, gone or app")
            return {**condition, "then": _text(raw, "then", limit=400),
                    "timeout_s": _number(raw, "timeout_s", 900.0, 5.0, 7200.0)}  # fmt: skip
        case "dictate":
            return {"translate_to": _text(raw, "translate_to", required=False, limit=40),
                    "style": _text(raw, "style", required=False, limit=80)}  # fmt: skip
        case "note":
            items = raw.get("items", [])
            if not isinstance(items, list) or not all(isinstance(i, str) for i in items) or len(items) > 30:
                raise PlanError("note items must be a list of up to 30 strings")
            done = raw.get("done", [])
            if not isinstance(done, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in done):
                raise PlanError("note done must be a list of item indexes")
            corner = raw.get("corner", "top-right")
            if corner not in CORNERS:
                raise PlanError(f"note corner must be one of {CORNERS}")
            return {"id": _text(raw, "id", required=False, limit=40) or "note",
                    "title": _text(raw, "title", required=False, limit=80) or "",
                    "items": [i[:200] for i in items], "done": [i for i in done if 0 <= i < len(items)],
                    "corner": corner}  # fmt: skip
        case "clear_annotations":
            return {}
        case "wait_for":
            args = {key: _text(raw, key, required=False, limit=200) for key in ("title", "element", "gone", "app")}
            if not any(args.values()):
                raise PlanError("wait_for needs a title, an element, a gone element or an app")
            args["role"] = _text(raw, "role", required=False, limit=40)
            args["timeout_s"] = _number(raw, "timeout_s", 3.0, 0.2, 15.0)
            return args
    raise PlanError(f"unknown action {kind!r}")


ACTION_KINDS = (
    "drag",
    "open_app",
    "open_url",
    "quit_app",
    "press",
    "pointer",
    "click",
    "type",
    "paste",
    "key",
    "menu",
    "scroll",
    "wait",
    "spotlight",
    "focus_window",
    "arrange_window",
    "play",
    "game",
    "hold",
    "annotate",
    "clear_annotations",
    "wait_for",
    "erase",
    "recolor",
    "note",
    "dictate",
    "when",
)


def parse_item(raw: Any) -> PlanItem:
    if not isinstance(raw, dict):
        raise PlanError("a plan line must be a JSON object")
    if "ask" in raw and len(raw) != 1:
        raise PlanError("a question must be the only item on its line")
    if "do" in raw:
        kind = raw["do"]
        if not isinstance(kind, str):
            raise PlanError("'do' must be a string")
        return Action(kind, _validate(kind, raw), sensitive=bool(raw.get("sensitive", False)))
    if "title" in raw:
        return Title(_text(raw, "title", limit=60))
    if "ask" in raw:
        return Ask(_text(raw, "ask", limit=600))
    if "say" in raw:
        return Say(_text(raw, "say", limit=600))
    if "ignore" in raw:
        reason = raw["ignore"]
        return Ignore(reason if isinstance(reason, str) else "not addressed to me")
    if "remember" in raw:
        return Remember(_text(raw, "remember", limit=300))
    if "progress" in raw:
        value = raw["progress"]
        if isinstance(value, list):  # a list of lines is the same checklist
            raw = {"progress": "\n".join(str(line) for line in value)}
        return Progress(_text(raw, "progress", limit=2000))
    if "check" in raw:
        reason = raw["check"]
        return Check(reason if isinstance(reason, str) else "verify the screen")
    if "done" in raw:
        summary = raw["done"]
        return Done(summary if isinstance(summary, str) else "")
    raise PlanError(f"unrecognised line keys {sorted(raw)}")


_FENCE = re.compile(r"^```")


def parse_line(line: str) -> PlanItem | None:
    """Parse one streamed line; returns None for blank lines, fences and chatter."""
    line = line.strip().rstrip(",")
    if not line or _FENCE.match(line) or not line.startswith("{"):
        return None
    try:
        raw = json.loads(line)
    except json.JSONDecodeError as error:
        raise PlanError(f"not JSON: {error.msg}") from error
    return parse_item(raw)


class LineSplitter:
    """Turns a stream of text chunks into complete lines as soon as each newline arrives."""

    def __init__(self) -> None:
        self.buffer = ""

    def feed(self, chunk: str) -> list[str]:
        self.buffer += chunk
        if "\n" not in self.buffer:
            return []
        *lines, self.buffer = self.buffer.split("\n")
        return lines

    def flush(self) -> list[str]:
        rest, self.buffer = self.buffer, ""
        return [rest] if rest.strip() else []


def _short(text: str, limit: int = 40) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe(action: Action) -> str:
    a = action.args
    match action.kind:
        case "open_app":
            return f"Open {a['app']}"
        case "open_url":
            return f"Open {_short(a['url'], 48)}"
        case "quit_app":
            return f"Quit “{_short(a['app'])}”"
        case "press":
            return f"Click “{_short(a['target'])}”"
        case "pointer":
            if a.get("repeat_s"):
                return f"{_short(a['instruction'], 48)}, again for {a['repeat_s']:g} s"
            return _short(a["instruction"], 60)
        case "click":
            if "sx" in a:
                return f"Click at {round(a['sx'])}, {round(a['sy'])} px"
            return f"Click at {round(a['x'])}, {round(a['y'])}"
        case "type":
            return f"Type “{_short(a['text'])}”"
        case "paste":
            return f"Paste {len(a['text'])} characters"
        case "key":
            return "Press " + "+".join(a["keys"])
        case "menu":
            return " › ".join(a["path"])
        case "drag":
            points = a.get("spath") or a.get("path") or []
            unit = " px" if "spath" in a else ""
            return (f"Drag from {round(points[0][0])}, {round(points[0][1])} to {round(points[-1][0])}, "
                    f"{round(points[-1][1])}{unit}")
        case "scroll":
            return f"Scroll {a['direction']}" + (f" to “{_short(a['until'])}”" if a.get("until") else "")
        case "wait":
            return f"Wait {a['seconds']:g}s"
        case "spotlight":
            return f"Spotlight “{_short(a['query'])}”" if a["query"] else "Open Spotlight"
        case "focus_window":
            return f"Switch to “{_short(a.get('title') or a.get('app') or 'window')}”"
        case "hold":
            return "Hold " + "+".join(a["keys"]) + f" {a['seconds']:g}s"
        case "arrange_window":
            return f"Move “{_short(a.get('title') or a.get('app') or 'window')}” {a['position']}"
        case "wait_for":
            what = a.get("element") or a.get("title") or a.get("app") or f"{a.get('gone')} to go"
            return f"Wait for “{_short(what)}”"
        case "play":
            return f"Play: {_short(a['goal'])}"
        case "game":
            return f"Game hand: {_short(a['goal'])}" if a["goal"] else f"Game hand for {a['seconds']:g} s"
        case "annotate":
            return f"Mark {_short(a.get('target') or a.get('text') or 'area')}"
        case "clear_annotations":
            return "Clear drawings"
        case "erase":
            return f"Erase “{_short(a.get('id') or a.get('text') or 'drawing')}”"
        case "recolor":
            return f"Color “{_short(a.get('id') or a.get('text') or 'drawing')}” {a['color']}"
        case "note":
            return f"Note “{_short(a.get('title') or a['id'])}”"
        case "dictate":
            return "Dictation" + (f" → {a['translate_to']}" if a.get("translate_to") else "")
        case "when":
            what = a.get("file") or a.get("title") or a.get("element") or a.get("app") or f"{a.get('gone')} gone"
            return f"When “{_short(what, 30)}”: {_short(a['then'], 40)}"
    return action.kind
