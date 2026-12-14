"""Streaming planners ("the brain").

Two providers:
- anthropic: the official Anthropic SDK. Default model claude-opus-5-5 at low effort; the Fastest tier adds
  fast mode (speed="fast", up to ~2.5x output tokens/s). The static system prompt is cached and pre-warmed.
- openai: any OpenAI-compatible endpoint (a local ollama / LM Studio, OpenRouter, Groq, Cerebras, OpenAI ...).
"""

from __future__ import annotations

import base64
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from opendive.config import ModelSpeed, Settings
from opendive.prompts import SYSTEM_PROMPT

log = logging.getLogger(__name__)

MAX_TOKENS = 8192
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Fast mode (speed="fast") exists only on these models; sending it to others is a 400.
FAST_MODE_MODELS = ("claude-opus-5-5", "claude-fable-5-2", "claude-mythos-5-2")
# Server-side refusal fallbacks are not offered for Haiku models.
NO_FALLBACK_PREFIXES = ("claude-haiku",)


def supports_fast_mode(model: str) -> bool:
    return model in FAST_MODE_MODELS


def supports_fallbacks(model: str) -> bool:
    return not model.startswith(NO_FALLBACK_PREFIXES)


class PlannerError(RuntimeError):
    pass


@dataclass
class Turn:
    role: str  # "user" | "assistant"
    text: str
    image: bytes | None = None  # JPEG, user turns only
    raw: Any = None  # provider-native assistant content, passed back unchanged


@dataclass
class StreamResult:
    """Filled in while a stream runs; read it after the stream ends."""

    text: str = ""
    raw: Any = None
    stop_reason: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)


class Planner(Protocol):
    name: str

    def stream(self, turns: list[Turn], speed: ModelSpeed, result: StreamResult) -> AsyncIterator[str]: ...

    async def quick(self, system: str, text: str, image: bytes | None, speed: ModelSpeed) -> str: ...

    async def prewarm(self, speed: ModelSpeed) -> None: ...


def _b64(jpeg: bytes) -> str:
    return base64.b64encode(jpeg).decode()


class AnthropicPlanner:
    def __init__(self, settings: Settings) -> None:
        import anthropic

        self.anthropic = anthropic
        self.settings = settings
        kwargs: dict[str, Any] = {"max_retries": 1}
        if settings.api_key:
            kwargs["api_key"] = settings.api_key
        if settings.base_url:
            kwargs["base_url"] = settings.base_url
        self.client = anthropic.AsyncAnthropic(**kwargs)
        self.use_fallbacks = True
        self.fast_ok = True
        self.name = f"anthropic:{settings.model}"

    def system(self) -> list[dict]:
        return [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}]

    def messages(self, turns: list[Turn]) -> list[dict]:
        out: list[dict] = []
        for turn in turns:
            if turn.role == "assistant":
                out.append({"role": "assistant", "content": turn.raw if turn.raw is not None else turn.text})
                continue
            content: list[dict] = []
            if turn.image is not None and self.settings.vision:
                content.append(
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _b64(turn.image)}}
                )
            content.append({"type": "text", "text": turn.text})
            out.append({"role": "user", "content": content})
        return out

    def params(self, turns: list[Turn], speed: ModelSpeed, max_tokens: int) -> dict[str, Any]:
        model = self.settings.model_fastest if speed is ModelSpeed.FASTEST and self.settings.model_fastest else self.settings.model
        params: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": self.system(),
            "messages": self.messages(turns),
            "output_config": {"effort": self.settings.effort},
        }
        if speed is ModelSpeed.FASTEST and self.fast_ok and supports_fast_mode(model):
            params["speed"] = "fast"
        if self.use_fallbacks and supports_fallbacks(model):
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    def relax(self, error: Exception) -> bool:
        """Drop an optional feature the endpoint refused; True if a retry makes sense."""
        text = str(error).lower()
        if self.use_fallbacks and "fallback" in text:
            self.use_fallbacks = False
            return True
        if self.fast_ok and ("speed" in text or "fast" in text):
            self.fast_ok = False
            return True
        return False

    async def stream(self, turns: list[Turn], speed: ModelSpeed, result: StreamResult) -> AsyncIterator[str]:
        anthropic = self.anthropic
        for attempt in range(3):
            emitted = False
            try:
                async with self.client.beta.messages.stream(**self.params(turns, speed, MAX_TOKENS)) as stream:
                    async for text in stream.text_stream:
                        emitted = True
                        result.text += text
                        yield text
                    final = await stream.get_final_message()
                result.raw = [block.model_dump(exclude_none=True) for block in final.content]
                result.stop_reason = final.stop_reason
                result.usage = final.usage.model_dump(exclude_none=True) if final.usage else {}
                if final.stop_reason == "refusal":
                    raise PlannerError("the model declined this request")
                return
            except anthropic.RateLimitError as error:
                fast_sent = speed is ModelSpeed.FASTEST and self.fast_ok and supports_fast_mode(self.settings.model)
                if emitted or not fast_sent:
                    raise PlannerError(f"rate limited: {error}") from error
                log.warning("fast mode is rate limited, falling back to standard speed")
                self.fast_ok = False
            except anthropic.BadRequestError as error:
                if emitted or attempt == 2 or not self.relax(error):
                    raise PlannerError(f"bad request: {error.message}") from error
                log.warning("retrying without an optional feature: %s", error.message)
            except anthropic.AuthenticationError as error:
                raise PlannerError(
                    "Anthropic credentials missing or invalid: run `ant auth login` or set ANTHROPIC_API_KEY"
                ) from error
            except anthropic.APIConnectionError as error:
                raise PlannerError(f"network error: {error}") from error
            except anthropic.APIStatusError as error:
                raise PlannerError(f"API error {error.status_code}: {error.message}") from error

    async def quick(self, system: str, text: str, image: bytes | None, speed: ModelSpeed) -> str:
        """One short reply (the game loop): no streaming, a few tokens."""
        content: list[dict] = []
        if image is not None and self.settings.vision:
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _b64(image)}})
        content.append({"type": "text", "text": text})
        model = self.settings.model_fastest if speed is ModelSpeed.FASTEST and self.settings.model_fastest else self.settings.model
        params: dict[str, Any] = {
            "model": model,
            "max_tokens": 1024,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": content}],
            "output_config": {"effort": "low"},
        }
        if speed is ModelSpeed.FASTEST and self.fast_ok and supports_fast_mode(model):
            params["speed"] = "fast"
        try:
            message = await self.client.messages.create(**params)
        except self.anthropic.APIError as error:
            raise PlannerError(f"game step failed: {error}") from error
        return "".join(block.text for block in message.content if block.type == "text")

    async def prewarm(self, speed: ModelSpeed) -> None:
        """Write the system prompt into the prompt cache (max_tokens=0) so the first real request starts hot."""
        params = self.params([Turn("user", "warmup")], speed, 0)
        try:
            await self.client.beta.messages.create(**params)
        except Exception as error:  # noqa: BLE001 - best effort
            log.info("prewarm skipped: %s", error)


class OpenAICompatPlanner:
    def __init__(self, settings: Settings) -> None:
        import openai

        self.settings = settings
        self.client = openai.AsyncOpenAI(base_url=settings.base_url, api_key=settings.api_key or "not-needed")
        self.vision = settings.vision
        self.name = f"openai:{settings.model}@{settings.base_url or 'api.openai.com'}"

    def model(self, speed: ModelSpeed) -> str:
        if speed is ModelSpeed.FASTEST and self.settings.model_fastest:
            return self.settings.model_fastest
        return self.settings.model

    def extra(self) -> dict[str, Any]:
        """Provider-specific knobs, e.g. reasoning_effort=none on Cerebras/Groq so the first token comes at once."""
        if self.settings.reasoning_effort:
            return {"extra_body": {"reasoning_effort": self.settings.reasoning_effort}}
        return {}

    def messages(self, turns: list[Turn]) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
        # only the newest frame: fewer image tokens (faster) and within per-request image caps (Cerebras trial: 2)
        last_image = max((i for i, t in enumerate(turns) if t.image is not None), default=-1)
        for index, turn in enumerate(turns):
            if turn.role == "assistant" or turn.image is None or not self.vision or index != last_image:
                out.append({"role": turn.role, "content": turn.text})
                continue
            out.append(
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{_b64(turn.image)}"}},
                        {"type": "text", "text": turn.text},
                    ],
                }
            )
        return out

    async def stream(self, turns: list[Turn], speed: ModelSpeed, result: StreamResult) -> AsyncIterator[str]:
        import openai

        for attempt in range(2):
            emitted = False
            try:
                response = await self.client.chat.completions.create(
                    model=self.model(speed),
                    messages=self.messages(turns),
                    stream=True,
                    temperature=0,
                    max_tokens=MAX_TOKENS,
                    **self.extra(),
                )
                async for chunk in response:
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    if choice.delta and choice.delta.content:
                        emitted = True
                        result.text += choice.delta.content
                        yield choice.delta.content
                    if choice.finish_reason:
                        result.stop_reason = choice.finish_reason
                return
            except openai.BadRequestError as error:
                if emitted or attempt or not self.vision:
                    raise PlannerError(f"bad request: {error}") from error
                log.warning("the model refused the image, continuing text-only: %s", error)
                self.vision = False
            except openai.APIConnectionError as error:
                raise PlannerError(f"cannot reach {self.settings.base_url}: {error}") from error
            except openai.APIStatusError as error:
                raise PlannerError(f"API error {error.status_code}: {error}") from error

    async def quick(self, system: str, text: str, image: bytes | None, speed: ModelSpeed) -> str:
        import openai

        content: Any = text
        if image is not None and self.vision:
            content = [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{_b64(image)}"}},
                       {"type": "text", "text": text}]  # fmt: skip
        try:
            response = await self.client.chat.completions.create(
                model=self.model(speed),
                messages=[{"role": "system", "content": system}, {"role": "user", "content": content}],
                max_tokens=60,
                temperature=0,
                **self.extra(),
            )
        except openai.APIError as error:
            raise PlannerError(f"game step failed: {error}") from error
        return response.choices[0].message.content or ""

    async def prewarm(self, speed: ModelSpeed) -> None:
        """Load the model and its prompt prefix (local servers keep both hot)."""
        try:
            await self.client.chat.completions.create(
                model=self.model(speed),
                messages=[{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": "warmup"}],
                max_tokens=1,
            )
        except Exception as error:  # noqa: BLE001 - best effort
            log.info("prewarm skipped: %s", error)


class DemoPlanner:
    """A canned plan for trying the UI without any model (OPENDIVE_PROVIDER=demo, used with --dry-run)."""

    name = "demo"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.moves = 0

    async def quick(self, system: str, text: str, image: bytes | None, speed: ModelSpeed) -> str:
        import asyncio

        await asyncio.sleep(0.15)
        self.moves += 1
        return '{"hold":["%s"],"ms":200}' % ("left" if self.moves % 2 else "right")

    async def prewarm(self, speed: ModelSpeed) -> None:
        return None

    async def stream(self, turns: list[Turn], speed: ModelSpeed, result: StreamResult) -> AsyncIterator[str]:
        import asyncio
        import json

        task = turns[-1].text.rsplit("## User request\n", 1)[-1].strip().splitlines()[-1]
        lines = [
            {"title": "Demo: " + " ".join(task.split()[:3])},
            {"say": "This is OPENDIVE demo mode - nothing on your screen is touched"},
            {"do": "click", "x": 520, "y": 300},
            {"do": "annotate", "shape": "circle", "x": 470, "y": 260, "w": 120, "h": 80, "text": "I would click here"},
            {"do": "wait", "seconds": 1.2},
            {"do": "click", "x": 900, "y": 520},
            {"do": "annotate", "shape": "box", "x": 840, "y": 480, "w": 140, "h": 80},
            {"do": "type", "text": task},
            {"say": f"Request was: {task[:80]}"},
            {"do": "wait", "seconds": 1.5},
            {"do": "clear_annotations"},
            {"done": "Demo finished"},
        ]
        for line in lines:
            await asyncio.sleep(0.25)
            text = json.dumps(line, ensure_ascii=False, separators=(",", ":")) + "\n"
            if "say" in line:  # stream subtitles word by word, like a real model
                head, _, rest = text.partition('":"')
                pieces = [head + '":"'] + [word + " " for word in rest.split(" ")]
                pieces[-1] = pieces[-1].rstrip(" ")
                for piece in pieces:
                    await asyncio.sleep(0.06)
                    result.text += piece
                    yield piece
                continue
            result.text += text
            yield text
        result.raw = result.text


def make_planner(settings: Settings) -> Planner:
    if settings.provider == "demo":
        return DemoPlanner(settings)
    if settings.provider == "anthropic":
        return AnthropicPlanner(settings)
    if settings.provider == "openai":
        return OpenAICompatPlanner(settings)
    raise ValueError(f"unknown planner provider {settings.provider!r} (use anthropic or openai)")
