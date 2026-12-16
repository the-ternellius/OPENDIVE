"""Reflexes: common one-step commands answered with zero model calls.

"открой телеграм", "open Safari", "найди погоду в Москве", "go to github.com", "прокрути вниз" are recognised locally
and executed in tens of milliseconds. Anything else (or a reflex that fails) goes to the planner as usual.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote_plus

from opendive.plan import Action

SEARCH_URL = "https://www.google.com/search?q={}"

_OPEN = r"(?:open|launch|start|switch to|go to|открой|откройте|запусти|включи|перейди в|переключись на)"
_SEARCH = r"(?:search(?: the web)?(?: for)?|google|look up|найди(?: в интернете| в гугле)?|загугли|поищи)"
_URL = re.compile(r"^(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/\S*)?$", re.IGNORECASE)
_SCROLL = {
    "down": r"(?:scroll down|прокрути вниз|листай вниз|ниже)",
    "up": r"(?:scroll up|прокрути вверх|листай вверх|выше)",
}
# spoken app names -> real app names
APP_ALIASES = {
    "телеграм": "Telegram", "телеграмм": "Telegram", "телегу": "Telegram", "telegram": "Telegram",
    "сафари": "Safari", "хром": "Google Chrome", "chrome": "Google Chrome", "гугл хром": "Google Chrome",
    "почту": "Mail", "почта": "Mail", "mail": "Mail", "заметки": "Notes", "notes": "Notes",
    "календарь": "Calendar", "calendar": "Calendar", "сообщения": "Messages", "messages": "Messages",
    "терминал": "Terminal", "terminal": "Terminal", "финдер": "Finder", "finder": "Finder",
    "настройки": "System Settings", "settings": "System Settings", "system settings": "System Settings",
    "музыку": "Music", "music": "Music", "spotify": "Spotify", "спотифай": "Spotify", "слак": "Slack",
    "slack": "Slack", "зум": "zoom.us", "zoom": "zoom.us", "фигму": "Figma", "figma": "Figma",
    "vs code": "Visual Studio Code", "вс код": "Visual Studio Code", "vscode": "Visual Studio Code",
    "калькулятор": "Calculator", "calculator": "Calculator", "фото": "Photos", "photos": "Photos",
}  # fmt: skip


# spoken site names -> URLs ("открой ютуб" is a website, not an app)
SITES = {
    "youtube": "https://www.youtube.com", "ютуб": "https://www.youtube.com", "ютьюб": "https://www.youtube.com",
    "google": "https://www.google.com", "гугл": "https://www.google.com", "gmail": "https://mail.google.com",
    "github": "https://github.com", "гитхаб": "https://github.com", "vk": "https://vk.com", "вк": "https://vk.com",
    "вконтакте": "https://vk.com", "яндекс": "https://ya.ru", "yandex": "https://ya.ru",
    "википедию": "https://ru.wikipedia.org", "википедия": "https://ru.wikipedia.org", "wikipedia": "https://www.wikipedia.org",
    "chatgpt": "https://chatgpt.com", "чатгпт": "https://chatgpt.com", "reddit": "https://www.reddit.com",
    "реддит": "https://www.reddit.com", "twitter": "https://x.com", "твиттер": "https://x.com",
    "hacker news": "https://news.ycombinator.com", "хакер ньюс": "https://news.ycombinator.com",
}  # fmt: skip
BROWSER_WORDS = {"браузер", "browser", "the browser", "web browser"}


def _installed(app: str) -> bool:
    """True when an app with this name is installed (LaunchServices knows it)."""
    try:
        from AppKit import NSWorkspace

        return NSWorkspace.sharedWorkspace().fullPathForApplication_(app) is not None
    except Exception:  # noqa: BLE001 - not on macOS
        return False


def _default_browser() -> str | None:
    try:
        from opendive.desktop import default_app_for

        path = default_app_for("https://example.com")
    except Exception:  # noqa: BLE001
        return None
    return path.rsplit("/", 1)[-1].removesuffix(".app") if path else None


@dataclass(frozen=True)
class Reflex:
    title: str
    action: Action


def _clean(text: str) -> str:
    text = text.strip().strip(".!?").strip()
    text = re.sub(r"^(?:please|пожалуйста|ну|эй|hey|ok|окей)[,\s]+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"[,\s]+(?:please|пожалуйста)$", "", text, flags=re.IGNORECASE)
    return text.strip()


def match(task: str, partial: bool = False) -> Reflex | None:
    """partial: words still being said. "Open the browser…" may go on with the browser's name, so only an app named
    by its own name opens before the user has finished."""
    text = _clean(task)
    low = text.lower()
    if len(low) > 80 or any(word in low for word in (" and ", " и ", " then ", " потом ", " затем ", ",")):
        return None  # several steps: that is the planner's job

    for direction, pattern in _SCROLL.items():
        if re.fullmatch(pattern, low):
            return Reflex(f"Scroll {direction}", Action("scroll", {"direction": direction, "amount": 8, "until": None}))

    found = re.fullmatch(rf"{_SEARCH}\s+(.+)", text, flags=re.IGNORECASE)
    if found:
        query = found.group(1).strip()
        return Reflex(f"Search “{query[:30]}”", Action("open_url", {"url": SEARCH_URL.format(quote_plus(query))}))

    found = re.fullmatch(rf"{_OPEN}\s+(.+)", text, flags=re.IGNORECASE)
    if found:
        target = found.group(1).strip().strip("\"'«»")
        target = re.sub(r"^(?:the |app |приложение |сайт |site )", "", target, flags=re.IGNORECASE)
        key = target.lower()
        if key in SITES:
            return Reflex(f"Open {target[:30]}", Action("open_url", {"url": SITES[key]}))
        if _URL.match(target):
            url = target if target.lower().startswith("http") else f"https://{target}"
            return Reflex(f"Open {target[:30]}", Action("open_url", {"url": url}))
        if key in BROWSER_WORDS:
            if partial:
                return None
            browser = _default_browser()
            return Reflex(f"Open {browser}", Action("open_app", {"app": browser})) if browser else None
        app = APP_ALIASES.get(key)
        if app is None and re.fullmatch(r"[A-Za-z0-9 .+-]{2,40}", target) and _installed(target):
            app = target  # a Latin app name that is really installed: "open Arc", "launch Xcode"
        if app is not None:
            return Reflex(f"Open {app}", Action("open_app", {"app": app}))
    return None
