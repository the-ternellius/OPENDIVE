"""The planner ("brain") presets the app's Settings window switches between.

The choice and per-brain model ids live in ~/.opendive/settings.json; API keys live in the macOS Keychain
(service "OPENDIVE"), never in files and never sent back to the UI.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from opendive import privacy
from opendive.config import Settings

log = logging.getLogger(__name__)

SETTINGS_FILE = Path.home() / ".opendive" / "settings.json"
KEYCHAIN_SERVICE = "OPENDIVE"


@dataclass(frozen=True)
class ModelOption:
    id: str
    label: str
    note: str


CLAUDE_MODELS = (
    ModelOption("claude-opus-5-5", "Opus 5.5", "$4 / $20 per 1M tokens. Default: strong and fast; Fastest adds fast mode ($8 / $40)."),
    ModelOption("claude-sonnet-5-5", "Sonnet 5.5", "$2 / $10 per 1M tokens. Cheaper everyday model; no fast mode."),
    ModelOption("claude-haiku-5-5", "Haiku 5.5", "$0.10 / $0.50 per 1M tokens. Cheapest and lightest; no fast mode."),
    ModelOption("claude-fable-5-2", "Fable 5.2", "$8 / $40 per 1M tokens. Most capable, slower per request; Fastest adds fast mode ($16 / $80)."),
)


@dataclass(frozen=True)
class Brain:
    id: str
    label: str
    provider: str  # "anthropic" | "openai"
    model: str
    base_url: str | None
    reasoning_effort: str | None
    vision: bool
    needs_key: bool
    key_env: tuple[str, ...]
    key_url: str | None
    note: str
    models: tuple[ModelOption, ...] = ()
    extra_body: tuple[tuple[str, Any], ...] = ()  # provider-specific request fields


BRAINS: dict[str, Brain] = {
    "claude": Brain(
        id="claude",
        label="Claude (Anthropic)",
        provider="anthropic",
        model="claude-opus-5-5",
        base_url=None,
        reasoning_effort=None,
        vision=True,
        needs_key=False,  # `ant auth login` works without a key
        key_env=("ANTHROPIC_API_KEY",),
        key_url="https://platform.claude.com",
        note="Paid API. Best understanding. A key here, or “ant auth login” in a terminal.",
        models=CLAUDE_MODELS,
    ),
    "cerebras": Brain(
        id="cerebras",
        label="Cerebras · Qwen3.8-27B",
        provider="openai",
        model="qwen-3.8-27b",
        base_url="https://api.cerebras.ai/v1",
        reasoning_effort="none",
        vision=True,
        needs_key=True,
        key_env=("CEREBRAS_API_KEY",),
        key_url="https://cloud.cerebras.ai",
        note="Paid: $0.99 / $1.49 per million tokens. $5 trial credit for 30 days (needs a payment method). "
        "~1,850 tokens/s. The trial allows 2 images per request.",
        models=(ModelOption("qwen-3.8-27b", "Qwen3.8-27B", "Sees images; reasoning turned off for speed."),),
    ),
    "openai": Brain(
        id="openai",
        label="OpenAI · GPT-6 Luna",
        provider="openai",
        model="gpt-6-luna",
        base_url=None,
        reasoning_effort="none",
        vision=True,
        needs_key=True,
        key_env=("OPENAI_API_KEY",),
        key_url="https://platform.openai.com/api-keys",
        note="Paid: $0.10 / $0.50 per million tokens ($0.01 cached). OpenAI's fastest model; sees images; "
        "reasoning turned off for speed.",
        models=(ModelOption("gpt-6-luna", "GPT-6 Luna", "Fast, cheap, sees images."),),
    ),
    "deepseek": Brain(
        id="deepseek",
        label="DeepSeek · V4.1 Flash",
        provider="openai",
        model="deepseek-flash",
        base_url="https://api.deepseek.com",
        reasoning_effort=None,
        vision=True,
        needs_key=True,
        key_env=("DEEPSEEK_API_KEY",),
        key_url="https://platform.deepseek.com/api_keys",
        note="Paid: $0.15 / $0.60 per million tokens off-peak, twice that at peak hours; cached input almost free. "
        "deepseek-flash is V4.1-Flash-1214 (Dec 14, 2026), tuned for agents and computer use; thinking turned off "
        "for speed.",
        models=(ModelOption("deepseek-flash", "V4.1 Flash 1214", "Sees images; thinking off."),),
        extra_body=(("thinking", {"type": "disabled"}),),
    ),
    "ollama": Brain(
        id="ollama",
        label="Local · Ollama",
        provider="openai",
        model="llama3.2",
        base_url="http://127.0.0.1:11434/v1",
        reasoning_effort=None,
        vision=False,
        needs_key=False,
        key_env=(),
        key_url="https://ollama.com",
        note="Free, runs on this Mac. Slower and much less capable; competes with Dexter-1 for memory on 16 GB.",
    ),
}


class KeyStore(Protocol):
    def get(self, account: str) -> str | None: ...

    def set(self, account: str, secret: str | None) -> None: ...


class KeychainStore:
    def get(self, account: str) -> str | None:
        try:
            import keyring

            return keyring.get_password(KEYCHAIN_SERVICE, account)
        except Exception:  # noqa: BLE001 - no keychain: behave as "no key"
            log.warning("keychain unavailable", exc_info=True)
            return None

    def set(self, account: str, secret: str | None) -> None:
        import keyring

        if secret:
            keyring.set_password(KEYCHAIN_SERVICE, account, secret)
        elif keyring.get_password(KEYCHAIN_SERVICE, account) is not None:
            keyring.delete_password(KEYCHAIN_SERVICE, account)


class Store:
    """settings.json plus the key store."""

    def __init__(self, path: Path = SETTINGS_FILE, keys: KeyStore | None = None) -> None:
        self.path = path
        self.keys = keys or KeychainStore()

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2))

    def key_for(self, brain: Brain) -> str | None:
        stored = self.keys.get(brain.id)
        if stored:
            privacy.remember_secret(stored)
            return stored
        found = next((os.environ[name] for name in brain.key_env if os.environ.get(name)), None)
        privacy.remember_secret(found)
        return found

    def has_key(self, brain: Brain) -> bool:
        return bool(self.key_for(brain))


def current_id(settings: Settings) -> str:
    if settings.brain in BRAINS:
        return settings.brain
    return "claude" if settings.provider == "anthropic" else "custom"


ESCALATE_OPTIONS = (
    ModelOption("claude-sonnet-5-5", "Sonnet 5.5", "Answers at once (thinking off): hard steps without a pause."),
    ModelOption("claude-opus-5-5", "Opus 5.5", "Thinks before it answers (2-30 s): the deepest, with a visible pause."),
    ModelOption("off", "Off", "Every round on the main model."),
)


def apply(settings: Settings, store: Store) -> Settings:
    """Overlay the saved brain choice (if any) and other saved settings on env-based settings."""
    data = store.load()
    brain_id = data.get("brain")
    if data.get("escalate_model"):
        settings = replace(settings, escalate_model=data["escalate_model"])
    if "instant" in data:
        settings = replace(settings, instant=bool(data["instant"]))
    if "dexter_url" in data:
        url = data["dexter_url"]
        settings = replace(settings, dexter_url=url or None)
    for name in ("model_speed", "action_speed"):
        if data.get(name):
            settings = settings.with_speeds(data.get("model_speed"), data.get("action_speed"))
            break
    if brain_id not in BRAINS:
        return settings
    return settings_for(settings, store, brain_id)


def settings_for(settings: Settings, store: Store, brain_id: str, model: str | None = None) -> Settings:
    brain = BRAINS[brain_id]
    model = model or (store.load().get("models") or {}).get(brain_id) or brain.model
    return replace(
        settings,
        brain=brain_id,
        provider=brain.provider,
        model=model,
        model_fastest=None,
        base_url=brain.base_url,
        api_key=store.key_for(brain),
        reasoning_effort=brain.reasoning_effort,
        extra_body=brain.extra_body,
        vision=brain.vision,
    )


def choose(store: Store, brain_id: str, model: str | None = None, api_key: str | None = None) -> None:
    if brain_id not in BRAINS:
        raise ValueError(f"unknown brain {brain_id!r}")
    data = store.load()
    data["brain"] = brain_id
    if model:
        data.setdefault("models", {})[brain_id] = model.strip()
    store.save(data)
    if api_key is not None and api_key.strip():
        store.keys.set(brain_id, api_key.strip())


def remember_settings(store: Store, **values: Any) -> None:
    data = store.load()
    data.update({k: v for k, v in values.items() if v is not None})
    store.save(data)


def describe(settings: Settings, store: Store) -> dict[str, Any]:
    """What the Settings window shows. Never includes key values."""
    models = store.load().get("models") or {}
    return {
        "instant": settings.instant,
        "escalate": {"current": settings.escalate_model,
                     "options": [{"id": m.id, "label": m.label, "note": m.note} for m in ESCALATE_OPTIONS]},
        "current": current_id(settings),
        "items": [
            {
                "id": b.id,
                "label": b.label,
                "model": models.get(b.id) or b.model,
                "has_key": store.has_key(b),
                "needs_key": b.needs_key,
                "key_url": b.key_url,
                "note": b.note,
                "models": [{"id": m.id, "label": m.label, "note": m.note} for m in b.models],
            }
            for b in BRAINS.values()
        ],
    }


async def check(settings: Settings) -> tuple[bool, str]:
    """A free call that proves the key and model work (model lookup / model list)."""
    if settings.provider == "anthropic":
        import anthropic

        try:
            client = anthropic.AsyncAnthropic(api_key=settings.api_key) if settings.api_key else anthropic.AsyncAnthropic()
            await client.with_options(timeout=10.0, max_retries=0).models.retrieve(settings.model)
            return True, f"{settings.model} is ready"
        except anthropic.AuthenticationError:
            return False, "the key was refused"
        except anthropic.NotFoundError:
            return False, f"model {settings.model} not found"
        except anthropic.APIConnectionError:
            return False, "no connection to the Anthropic API"
        except Exception as error:  # noqa: BLE001 - missing credentials raise before any request
            return False, f"no Anthropic credentials ({type(error).__name__})"
    import openai

    try:
        client = openai.AsyncOpenAI(base_url=settings.base_url, api_key=settings.api_key or "not-needed", timeout=10.0,
                                    max_retries=0)  # fmt: skip
        ids = [model.id async for model in client.models.list()]
    except openai.AuthenticationError:
        return False, "the key was refused"
    except openai.APIConnectionError:
        return False, f"cannot reach {settings.base_url}"
    except openai.APIError as error:
        return False, privacy.redact(f"API error: {error}")
    if settings.model not in ids and f"{settings.model}:latest" not in ids:  # ollama tags plain names :latest
        sample = ", ".join(ids[:6]) or "none"
        return False, f"model {settings.model} not offered here (available: {sample})"
    return True, f"{settings.model} is ready"
