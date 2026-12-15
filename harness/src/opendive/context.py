"""What the planner knows about the screen: a compact accessibility digest plus (optionally) one frame."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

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

    def age(self) -> float:
        return time.monotonic() - self.taken_at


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
    app = desktop.frontmost_app()
    elements = desktop.snapshot(app.pid) if app is not None else []
    width, height = desktop.main_display_size()
    mouse = desktop.mouse_position()
    lines = ["## Screen", f"Display: {round(width)}x{round(height)} points, origin top-left"]
    if app is not None:
        title = desktop.window_title(app.pid)
        lines.append(f"Frontmost app: {app.name}" + (f' - window "{title}"' if title else " - no window"))
        menus = desktop.menu_titles(app.pid)
        if menus:
            lines.append("Menu bar: " + ", ".join(menus))
    others = [name for name in desktop.running_apps() if app is None or name != app.name]
    if others:
        lines.append("Other running apps: " + ", ".join(others))
    windows = getattr(desktop, "list_windows", lambda: [])()
    if windows:
        lines.append("## Open windows (front to back)")
        for window in windows[:25]:
            where = "" if window.on_screen else " (hidden: other Space or minimized)"
            lines.append(f'{window.app} - "{window.title}"{where}')
    if recent:
        lines.append("## Recent screen changes (oldest first)")
        lines.extend(recent)
    if waiting:
        lines.append("## Waiting in the background (each runs its follow-up by itself when it happens)")
        lines.extend(waiting)
    if drawings:
        lines.append("## Your drawings and notes on screen (edit by id: annotate with the same id, recolor, erase)")
        lines.extend(drawings)
    lines.append(f"Mouse at: {round(mouse[0])},{round(mouse[1])}")
    image = None
    if with_image:
        image = hand.frame_jpeg() if hand is not None else None
        if image is None:
            image = desktop.screenshot_jpeg()
        size = _image_size(image) if image else None
        if size:
            scale = (width / size[0], height / size[1])
            lines.append(f"Screenshot attached: {size[0]}x{size[1]} px (click with sx/sy in these pixels)")
    described = describe_elements(elements)
    lines.append(f"## Elements of the focused window ({len(described)} shown)")
    lines.extend(described or ["(no accessibility elements - use the screenshot and the vision hand)"])
    if work_app:
        try:
            lines.extend(_work_window(desktop, work_app, app))
        except Exception:  # noqa: BLE001 - the work window is a hint, never a blocker
            log.debug("work window %r not readable", work_app)
    log.debug("context built in %.0f ms", (time.monotonic() - started) * 1000)
    scale = locals().get("scale")
    return ScreenContext("\n".join(lines), image, elements, app.name if app else None, points_per_pixel=scale)


async def build_async(desktop: Any, hand: Any | None, *, with_image: bool, work_app: str | None = None,
                      recent: list[str] | None = None, drawings: list[str] | None = None,
                      waiting: list[str] | None = None) -> ScreenContext:
    return await asyncio.to_thread(build, desktop, hand, with_image=with_image, work_app=work_app, recent=recent,
                                   drawings=drawings, waiting=waiting)
