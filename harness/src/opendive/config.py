"""Settings, read from OPENDIVE_* environment variables (and ~/.opendive/env if present)."""

from __future__ import annotations

from typing import Any

import os
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

ENV_FILE = Path.home() / ".opendive" / "env"
DEFAULT_DEXTER_URL = "ws://127.0.0.1:8765/ws"
DEFAULT_PORT = 8777
DEXTER_REV = "959f53a545d23359ad28ee374ba9b7fcd1718692"
DEXTER_SERVER_SOURCE = f"git+https://github.com/Steelman-Labs/dexter@{DEXTER_REV}#subdirectory=server"


class ModelSpeed(str, Enum):
    """Mirrors Skydive's "Model speed": Default and Fastest."""

    DEFAULT = "default"
    FASTEST = "fastest"


class ActionSpeed(str, Enum):
    """Mirrors Skydive's "Action speed": Deliberate, Balanced and Fast."""

    DELIBERATE = "deliberate"
    BALANCED = "balanced"
    FAST = "fast"


@dataclass(frozen=True)
class Pace:
    settle_s: float  # after each action: wait until the screen stops changing, at most this long
    type_chunk: int  # UTF-16 units per synthetic key event
    type_gap_s: float  # gap between typing chunks
    app_wait_s: float  # longest wait for an app to come to the front
    # Pip's own pointer moves (clicks by pixels or points) glide to the target over this long for 600 points, timed by
    # the logarithm of the distance like a hand (Skydive's ClickPacing); 0 jumps there at once, as Skydive's Fast does
    glide_600_s: float = 0.0


PACES = {
    ActionSpeed.DELIBERATE: Pace(settle_s=1.2, type_chunk=1, type_gap_s=0.02, app_wait_s=4.0, glide_600_s=0.45),
    ActionSpeed.BALANCED: Pace(settle_s=0.4, type_chunk=8, type_gap_s=0.004, app_wait_s=3.0, glide_600_s=0.15),
    # Fast settles too, now that a settle costs ~50-90 ms (raw frames): the next step then sees what this one did,
    # instead of the planner guessing a wait
    ActionSpeed.FAST: Pace(settle_s=0.25, type_chunk=20, type_gap_s=0.0, app_wait_s=2.5, glide_600_s=0.0),
}


def glide_seconds(distance: float, at_600: float) -> float:
    """How long a pointer move of `distance` points takes: logarithmic in the distance (a short hop is slower per
    point than a long sweep), calibrated so 600 points take `at_600`."""
    import math

    if at_600 <= 0 or distance < 2:
        return 0.0
    return at_600 * math.log2(1 + distance / 40) / math.log2(1 + 600 / 40)


def load_env_file(path: Path = ENV_FILE) -> None:
    """KEY=VALUE lines; real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


@dataclass(frozen=True)
class Settings:
    # Planner ("brain"): "anthropic" (official SDK) or "openai" (any OpenAI-compatible server: ollama, LM Studio,
    # OpenRouter, Groq, Cerebras, OpenAI ...).
    brain: str | None = None  # a preset id from brains.py, when chosen in the app's Settings
    provider: str = "anthropic"
    model: str = "claude-opus-5-5"
    model_fastest: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    effort: str = "low"
    # the model a failed step (and the third round of a long task) is replanned with: Sonnet 5.5 answers at once with
    # thinking off, Opus 5.5 always thinks first (2-33 s); "off" keeps every round on the chosen model
    escalate_model: str = "claude-sonnet-5-5"
    # start a safe first step from half a sentence with a local model (opendive/intents.py); off by default: it keeps
    # a 0.6B model on the GPU, which the vision hand and the capture share
    instant: bool = False
    reasoning_effort: str | None = None  # openai provider: e.g. "none" for Cerebras/Groq Qwen (reasoning is on by default)
    extra_body: tuple[tuple[str, Any], ...] = ()  # openai provider: provider-specific request fields (DeepSeek thinking off)
    vision: bool = True
    max_rounds: int = 60  # an outer cap; long tasks stop earlier when they stall (agent.MAX_IDLE_ROUNDS)
    reflexes: bool = True  # zero-model fast path for one-step commands
    app_launch: str = "launchservices"  # or "spotlight": open apps the way Skydive does (slower, visible)
    # Hands: Dexter-1 VLA server. None disables the VLA (fast paths only).
    dexter_url: str | None = DEFAULT_DEXTER_URL
    dexter_key: str | None = None
    # UI link
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    model_speed: ModelSpeed = ModelSpeed.DEFAULT
    action_speed: ActionSpeed = ActionSpeed.BALANCED

    @property
    def pace(self) -> Pace:
        return PACES[self.action_speed]

    def with_speeds(self, model_speed: str | None, action_speed: str | None) -> Settings:
        return replace(
            self,
            model_speed=ModelSpeed(model_speed) if model_speed else self.model_speed,
            action_speed=ActionSpeed(action_speed) if action_speed else self.action_speed,
        )

    @classmethod
    def from_env(cls) -> Settings:
        load_env_file()
        provider = _env("OPENDIVE_PROVIDER", "anthropic").lower()
        default_model = "claude-opus-5-5" if provider == "anthropic" else "llama3.2"
        base_url = _env("OPENDIVE_BASE_URL")
        if provider == "openai" and base_url is None and _env("OPENAI_API_KEY") is None:
            base_url = "http://127.0.0.1:11434/v1"  # a local ollama needs no key
        dexter = _env("OPENDIVE_DEXTER_URL", DEFAULT_DEXTER_URL)
        return cls(
            provider=provider,
            model=_env("OPENDIVE_MODEL", default_model),
            model_fastest=_env("OPENDIVE_MODEL_FASTEST"),
            base_url=base_url,
            api_key=_env("OPENDIVE_API_KEY"),
            effort=_env("OPENDIVE_EFFORT", "low"),
            reasoning_effort=_env("OPENDIVE_REASONING_EFFORT"),
            vision=_env("OPENDIVE_VISION", "1") not in ("0", "false", "no"),
            max_rounds=int(_env("OPENDIVE_MAX_ROUNDS", "60")),
            reflexes=_env("OPENDIVE_REFLEXES", "1") not in ("0", "false", "no"),
            app_launch=_env("OPENDIVE_APP_LAUNCH", "launchservices"),
            dexter_url=None if dexter in ("off", "none", "0") else dexter,
            dexter_key=_env("OPENDIVE_DEXTER_KEY"),
            host=_env("OPENDIVE_HOST", "127.0.0.1"),
            port=int(_env("OPENDIVE_PORT", str(DEFAULT_PORT))),
            model_speed=ModelSpeed(_env("OPENDIVE_MODEL_SPEED", "default")),
            action_speed=ActionSpeed(_env("OPENDIVE_ACTION_SPEED", "balanced")),
        )
