"""What the planner knows about the screen: a compact accessibility digest plus (optionally) one frame."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import contextlib
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)
SPARSE_ELEMENTS = 25  # fewer than this in a whole window: the app draws its own UI

MAX_ELEMENTS = 140
MAX_TEXTS = 40


@dataclass
class ScreenContext:
    text: str
    image: bytes | None = None
    elements: list[Any] = field(default_factory=list)
    app_name: str | None = None
    taken_at: float = field(default_factory=time.monotonic)
    points_per_pixel: tuple[float, float] | None = None  # screenshot pixel -> screen point scale
    # text[:stable_len] only changes when the screen does; the rest (recent changes with their ages, the mouse
    # position) changes by itself every second. The planner caches the stable part (and the frame) as a prompt
    # prefix and sends the rest after it.
    stable_len: int | None = None
    window_frame: tuple[float, float, float, float] | None = None  # the focused window when the screenshot was taken
    previews: list[tuple[str, bytes]] = field(default_factory=list)  # (caption, JPEG) of the other displays

    def age(self) -> float:
        return time.monotonic() - self.taken_at

    @property
    def stable(self) -> str:
        return self.text if self.stable_len is None else self.text[: self.stable_len]

    @property
    def live(self) -> str:
        return "" if self.stable_len is None else self.text[self.stable_len :]


SAME_SCREEN_MAX_AGE_S = 240.0  # the prompt cache lives 5 minutes; an older context is not worth keeping
SAME_PIXEL_DIFF = 24  # grey levels: a pixel of the small comparison frame that moved more than this changed
SAME_MAX_CHANGED = 12  # changed pixels (of 192x124) still counted as the same screen: about a cursor's worth


def _grey(jpeg: bytes) -> list[int]:
    from PIL import Image

    image = Image.open(io.BytesIO(jpeg))
    image.draft("L", (384, 248))
    return list(image.convert("L").resize((192, 124)).tobytes())


def same_screen(old: ScreenContext, new: ScreenContext) -> bool:
    """True when `new` shows what `old` showed: identical stable digest and (nearly) identical frame. Then the old
    context's exact bytes can be sent again, so the planner's prompt cache hits."""
    if old.age() > SAME_SCREEN_MAX_AGE_S or old.stable != new.stable:
        return False
    if (old.image is None) != (new.image is None):
        return False
    if old.image is None or old.image == new.image:
        return True
    try:
        a, b = _grey(old.image), _grey(new.image)
    except Exception:  # noqa: BLE001 - an unreadable frame is not the same screen
        return False
    changed = sum(1 for x, y in zip(a, b) if abs(x - y) > SAME_PIXEL_DIFF)
    return changed <= SAME_MAX_CHANGED


def reuse(old: ScreenContext, new: ScreenContext) -> ScreenContext:
    """The old context's stable digest and frame with the new one's live lines and elements."""
    return ScreenContext(old.stable + new.live, old.image, new.elements, new.app_name, new.taken_at,
                         new.points_per_pixel, old.stable_len, new.window_frame, old.previews)  # fmt: skip


def _frame(frame: tuple[float, float, float, float] | None) -> str:
    if frame is None:
        return ""
    x, y, w, h = (round(v) for v in frame)
    return f" @{x},{y} {w}x{h}"


def describe_elements(elements: list[Any]) -> list[str]:
    interactive = [e for e in elements if e.short_role not in ("text", "heading", "image")]
    texts = [e for e in elements if e.short_role in ("text", "heading", "image")][:MAX_TEXTS]
    chosen = (interactive + texts)[:MAX_ELEMENTS]
    chosen.sort(key=lambda e: (e.frame[1], e.frame[0]) if e.frame else (1e9, 1e9))
    lines = []
    for e in chosen:
        value = f' = "{e.value}"' if e.value and e.value != e.label else ""
        disabled = " (disabled)" if not e.enabled else ""
        lines.append(f'{e.short_role} "{e.label}"{value}{_frame(e.frame)}{disabled}')
    return lines


def _image_size(jpeg: bytes) -> tuple[int, int] | None:
    try:
        from PIL import Image

        return Image.open(io.BytesIO(jpeg)).size
    except Exception:  # noqa: BLE001
        return None


MAX_WORK_ELEMENTS = 40


def _work_window(desktop: Any, work_app: str, front: Any) -> list[str]:
    """The window Pip last worked in, when another app (a chat, a terminal) is now in front."""
    if front is not None and front.name == work_app:
        return []
    pid = getattr(desktop, "running_pid", lambda name: None)(work_app)
    if pid is None:
        return []
    title = desktop.window_title(pid)
    described = describe_elements(desktop.snapshot(pid))[:MAX_WORK_ELEMENTS]
    first = ({"do": "focus_window", "app": work_app, "title": title[:60]} if title
             else {"do": "open_app", "app": work_app})  # fmt: skip
    lines = [f"## Where you last worked: {work_app}" + (f' - window "{title}"' if title else "") + " (behind the "
             "frontmost app)",
             f"If the request continues that work, begin with {json.dumps(first, ensure_ascii=False)} and act there "
             "in the same plan. Its elements (valid once it is in front):"]  # fmt: skip
    return lines + (described or ["(no accessibility elements)"])


def build(desktop: Any, hand: Any | None, *, with_image: bool, work_app: str | None = None,
          recent: list[str] | None = None, drawings: list[str] | None = None,
          waiting: list[str] | None = None) -> ScreenContext:
    started = time.monotonic()
    screens = _displays(desktop)
    previews = _start_previews(desktop, screens) if with_image and len(screens) > 1 else None
    app = desktop.frontmost_app()
    # the parts of a look ask different processes (the app's accessibility tree, the window server, the frame
    # encoder): read them side by side, not one after another - each look sits between two bursts of actions
    import concurrent.futures

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=6)
    pid = app.pid if app is not None else None

    def later(fn, *args, default=None):
        def run():
            try:
                return fn(*args)
            except Exception:  # noqa: BLE001 - a part that cannot be read is left out
                return default
        return pool.submit(run)

    f_elements = later(desktop.snapshot, pid, default=[]) if pid is not None else None
    f_title = later(desktop.window_title, pid) if pid is not None else None
    f_menus = later(desktop.menu_titles, pid, default=[]) if pid is not None else None
    f_running = later(desktop.running_apps, default=[])
    f_windows = later(getattr(desktop, "list_windows", lambda: []), default=[])
    window_frame = getattr(desktop, "window_frame", None)
    f_frame = later(window_frame, pid) if with_image and pid is not None and window_frame is not None else None
    f_image = later(hand.frame_jpeg) if with_image and hand is not None else None
    f_focus = later(getattr(desktop, "keyboard_focus", lambda: None))
    pool.shutdown(wait=False)
    elements = f_elements.result() if f_elements is not None else []
    width, height = desktop.main_display_size()
    mouse = desktop.mouse_position()
    lines = ["## Screen", f"Display: {round(width)}x{round(height)} points, origin top-left"]
    if len(screens) > 1:
        lines[-1] = f"Main display: {round(width)}x{round(height)} points, origin top-left (the screenshot)"
        lines.append(f"{len(screens)} displays, in global points (index for arrange_window):")
        for index, (x, y, w, h) in enumerate(screens):
            lines.append(f"- display {index}{' (main)' if index == 0 else ''}: {round(w)}x{round(h)} at "
                         f"{round(x)},{round(y)}")  # fmt: skip
        lines.append("Pixel clicks (sx/sy) and the vision hand act on the main display. On another display act by "
                     "element, keys or x/y points, or move the window to the main one (arrange_window display 0).")
    if app is not None:
        title = f_title.result()
        lines.append(f"Frontmost app: {app.name}" + (f' - window "{title}"' if title else " - no window"))
        menus = f_menus.result() or []
        if menus:
            lines.append("Menu bar: " + ", ".join(menus))
    others = [name for name in (f_running.result() or []) if app is None or name != app.name]
    if others:
        lines.append("Other running apps: " + ", ".join(others))
    windows = f_windows.result() or []
    if windows:
        lines.append("## Open windows (front to back)")
        for window in windows[:25]:
            where = "" if window.on_screen else " (hidden: other Space or minimized)"
            if len(screens) > 1 and window.on_screen:
                where = f" (display {_display_of(screens, getattr(window, 'bounds', None))})"
            lines.append(f'{window.app} - "{window.title}"{where}')
    if waiting:
        lines.append("## Waiting in the background (each runs its follow-up by itself when it happens)")
        lines.extend(waiting)
    if drawings:
        lines.append("## Your drawings and notes on screen (edit by id: annotate with the same id, recolor, erase)")
        lines.extend(drawings)
    image = None
    if with_image:
        image = f_image.result() if f_image is not None else None
        if image is None:
            image = desktop.screenshot_jpeg()
        size = _image_size(image) if image else None
        frame = f_frame.result() if f_frame is not None else None  # pixel clicks are refused if it moves
        if size:
            scale = (width / size[0], height / size[1])
            lines.append(f"Screenshot attached: {size[0]}x{size[1]} px (click with sx/sy in these pixels)")
    shots: list[tuple[str, bytes]] = []
    if previews is not None:
        shots = _finish_previews(previews)
        if shots:
            lines.append("Previews of the other displays are attached after the screenshot (for reading only).")
    described = describe_elements(elements)
    lines.append(f"## Elements of the focused window ({len(described)} shown)")
    lines.extend(described or ["(no accessibility elements - use the screenshot and the vision hand)"])
    if 0 < len(described) < SPARSE_ELEMENTS:
        # an app that draws most of its window itself (Telegram, Qt and game UIs): what the user names is often only
        # in the screenshot, and a listed control with a similar name is not it
        lines.append(f"(only {len(described)} elements: most of this window is drawn without accessibility. What the "
                     "user names may show only in the screenshot: press it by the words as they show there (they are "
                     "found on screen), or click it by sx/sy. A listed control with a similar name is not it.)")
    if work_app:
        try:
            lines.extend(_work_window(desktop, work_app, app))
        except Exception:  # noqa: BLE001 - the work window is a hint, never a blocker
            log.debug("work window %r not readable", work_app)
    stable = "\n".join(lines)
    live: list[str] = []
    if recent:
        live.append("## Recent screen changes (oldest first)")
        live.extend(recent)
    focus = f_focus.result() if f_focus is not None else None
    if focus and (focus.get("app") or focus.get("text")):
        # where typing goes now: a panel like Spotlight's is not in the window list, and its text is what an edit
        # ("remove 'bot'") is about
        where = focus.get("app") or "?"
        what = focus.get("role") or "element"
        label = f' "{focus["label"]}"' if focus.get("label") else ""
        text = f', its text: "{focus["text"]}"' if focus.get("text") else ", empty"
        live.append(f"Keyboard focus: {where} - {what}{label}{text}")
    live.append(f"Mouse at: {round(mouse[0])},{round(mouse[1])}")
    log.debug("context built in %.0f ms", (time.monotonic() - started) * 1000)
    scale = locals().get("scale")
    text = stable + "\n" + "\n".join(live)
    return ScreenContext(text, image, elements, app.name if app else None, points_per_pixel=scale,
                         stable_len=len(stable) + 1, window_frame=locals().get("frame"), previews=shots)  # fmt: skip


def _displays(desktop: Any) -> list[tuple[float, float, float, float]]:
    try:
        return list(getattr(desktop, "displays", lambda: [])()) or []
    except Exception:  # noqa: BLE001 - one display is the safe guess
        return []


def _display_of(screens: list[tuple[float, float, float, float]], bounds) -> int:
    if not bounds:
        return 0
    cx, cy = bounds[0] + bounds[2] / 2, bounds[1] + bounds[3] / 2
    return next((i for i, (x, y, w, h) in enumerate(screens) if x <= cx < x + w and y <= cy < y + h), 0)


def _start_previews(desktop: Any, screens: list) -> list:
    """Small pictures of the displays other than the main one, taken in the background while the rest of the
    context is read (a capture takes ~0.2 s)."""
    import concurrent.futures

    grab = getattr(desktop, "display_preview", None)
    if grab is None:
        return []
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(screens) - 1))
    jobs = [(index, pool.submit(grab, index)) for index in range(1, min(len(screens), 4))]
    pool.shutdown(wait=False)
    return jobs


def _finish_previews(jobs: list) -> list[tuple[str, bytes]]:
    shots = []
    for index, job in jobs:
        with contextlib.suppress(Exception):
            jpeg = job.result(timeout=1.5)
            if jpeg:
                shots.append((f"Preview of display {index} (for reading; not for pixel clicks)", jpeg))
    return shots


async def build_async(desktop: Any, hand: Any | None, *, with_image: bool, work_app: str | None = None,
                      recent: list[str] | None = None, drawings: list[str] | None = None,
                      waiting: list[str] | None = None) -> ScreenContext:
    return await asyncio.to_thread(build, desktop, hand, with_image=with_image, work_app=work_app, recent=recent,
                                   drawings=drawings, waiting=waiting)

