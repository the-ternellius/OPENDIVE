"""Streaming planners ("the brain").

Two providers:
- anthropic: the official Anthropic SDK. Default model claude-opus-5-5 at low effort; the Fastest tier adds
  fast mode (speed="fast", up to ~2.5x output tokens/s). The static system prompt is cached and pre-warmed.
- openai: any OpenAI-compatible endpoint (a local ollama / LM Studio, OpenRouter, Groq, Cerebras, OpenAI ...).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from opendive import privacy
from opendive.config import ModelSpeed, Settings
from opendive.prompts import system_prompt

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
    """A model call failed. Its message is shown and logged, so any key a provider quoted in it is hidden."""

    def __init__(self, *args: object) -> None:
        super().__init__(*(privacy.redact(arg) for arg in args))


@dataclass
class Turn:
    role: str  # "user" | "assistant"
    text: str
    image: bytes | None = None  # JPEG, user turns only
    raw: Any = None  # provider-native assistant content, passed back unchanged
    previews: list = field(default_factory=list)  # (caption, JPEG) of other displays: the newest user turn only
    # text[:head] is a stable prefix (memory and the screen digest): it goes first, then the image, then the rest,
    # so providers can cache everything up to the request. None: the image goes first, then the text.
    head: int | None = None


@dataclass
class StreamResult:
    """Filled in while a stream runs; read it after the stream ends."""

    text: str = ""
    raw: Any = None
    stop_reason: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)


class Planner(Protocol):
    name: str

    def stream(self, turns: list[Turn], speed: ModelSpeed, result: StreamResult,
               strong: bool = False) -> AsyncIterator[str]: ...

    async def quick(self, system: str, text: str, image: bytes | None, speed: ModelSpeed) -> str: ...

    async def prewarm(self, speed: ModelSpeed) -> None: ...


ESCALATE_MODEL = "claude-opus-5-5"
CACHE = {"type": "ephemeral"}
# Cache the session so far and the current screen as a prompt prefix (and warm it while the user talks).
# OPENDIVE_PREFIX_CACHE=0 caches only the system prompt, as before.
PREFIX_CACHE = os.environ.get("OPENDIVE_PREFIX_CACHE", "1") != "0"
CACHEABLE_BLOCKS = {"text", "image", "tool_use", "tool_result", "document"}


def _mark_last_block(message: dict) -> None:
    """Put a cache breakpoint on the last cacheable block of a message (a copy: raw content is never modified)."""
    content = message["content"]
    if isinstance(content, str):
        message["content"] = [{"type": "text", "text": content, "cache_control": CACHE}]
        return
    blocks = [dict(block) if isinstance(block, dict) else block for block in content]
    for index in range(len(blocks) - 1, -1, -1):
        block = blocks[index]
        if isinstance(block, dict) and block.get("type") in CACHEABLE_BLOCKS and block.get("text", "x") != "":
            blocks[index] = {**block, "cache_control": CACHE}
            break
    message["content"] = blocks


def _rate_limited(error: Exception) -> str:
    """A short, readable line for the card (the full API error goes to the log)."""
    log.warning("rate limited: %s", error)
    if "concurrent" in str(error).lower():
        return "Claude's API is busy: too many requests at once on this key. Try again in a moment."
    return "Claude's API is rate-limiting this key right now. Try again in a moment."


def _log_usage(what: str, usage: dict) -> None:
    if usage:
        log.info("%s tokens: input %s new + %s from cache + %s written to cache, output %s", what,
                 usage.get("input_tokens", 0), usage.get("cache_read_input_tokens", 0),
                 usage.get("cache_creation_input_tokens", 0), usage.get("output_tokens", 0))  # fmt: skip


def _b64(jpeg: bytes) -> str:
    return base64.b64encode(jpeg).decode()


# Flow over pauses: the everyday planner answers without thinking first, so its first step comes in well under a
# second even for a long plan (a 13-step Blender plan waited 10 s for adaptive thinking before its first line). The
# stronger model a failed step escalates to keeps thinking: that is the occasional pause to think, when it is needed.
# OPENDIVE_THINK=1 lets the everyday planner think too.
THINK_OFF = os.environ.get("OPENDIVE_THINK", "0") != "1"


def thinking_off(model: str) -> dict | None:
    """The request field that turns thinking off for `model`, or None where it cannot be turned off (there the model
    thinks adaptively, as little as its effort setting asks)."""
    name = model.lower()
    if "haiku" in name and "4-5" not in name:
        return {"type": "disabled"}
    if "sonnet-5-5" in name:
        return {"type": "between_tools"}
    if any(word in name for word in ("opus-5-5", "fable", "mythos")):
        return None
    if "opus-5" in name or "opus-4-8" in name or "opus-4-7" in name:
        return {"type": "disabled"}
    return None


FIRST_TEXT_S = 8.0  # the main model's first words come in ~0.5-1.5 s: past this the request hangs, and is asked again
FIRST_TEXT_STRONG_S = 45.0  # the model for hard steps may think first
LAST_RATE_LIMIT = 0.0  # time.monotonic() of the last 429: speech-time planning slows down for a while after it
LAST_REQUEST_AT = 0.0  # time.monotonic() of the last answer: the prompt cache is warm for 5 minutes after it


async def _log_rate_limit(response: Any) -> None:
    """A 429 costs a retry pause the user feels: log which limit it was (limits only, no content)."""
    global LAST_RATE_LIMIT, LAST_REQUEST_AT
    import time

    LAST_REQUEST_AT = time.monotonic()
    if response.status_code != 429:
        return
    LAST_RATE_LIMIT = time.monotonic()
    headers = response.headers
    names = ("retry-after", "anthropic-ratelimit-requests-remaining", "anthropic-ratelimit-input-tokens-remaining",
             "anthropic-ratelimit-output-tokens-remaining", "anthropic-ratelimit-tokens-remaining")
    log.warning("rate limited (429): %s", ", ".join(f"{n.removeprefix('anthropic-ratelimit-')}={headers[n]}"
                                                       for n in names if n in headers) or "no limit headers")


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
        with contextlib.suppress(Exception):  # an SDK without event hooks just logs less
            kwargs["http_client"] = anthropic.DefaultAsyncHttpxClient(event_hooks={"response": [_log_rate_limit]})
        self.client = anthropic.AsyncAnthropic(**kwargs)
        self.think_off = THINK_OFF  # flow: plan without a thinking pause (the escalation model still thinks)
        self.use_fallbacks = True
        self.fast_ok = True
        self.name = f"anthropic:{settings.model}"
        # after a failed step the replan goes to a stronger model (slower to start, but a wrong replan costs a whole
        # extra round); OPENDIVE_ESCALATE_MODEL=off keeps every round on the chosen model
        escalate = os.environ.get("OPENDIVE_ESCALATE_MODEL") or settings.escalate_model or ESCALATE_MODEL
        self.escalate_model = None if escalate in ("", "off", "0", settings.model) else escalate

    def system(self) -> list[dict]:
        return [{"type": "text", "text": system_prompt(), "cache_control": {"type": "ephemeral"}}]

    def messages(self, turns: list[Turn]) -> list[dict]:
        """Turns as Messages API content, with prompt-cache breakpoints (the system prompt holds the first):
        - the end of everything before the newest user message (the session so far, earlier rounds);
        - in the newest user message, its stable head (memory, screen digest) and then the frame.
        Only the live screen lines and the request itself are new to the model on each call."""
        out: list[dict] = []
        last_user = max((i for i, t in enumerate(turns) if t.role == "user"), default=-1)
        for index, turn in enumerate(turns):
            if turn.role == "assistant":
                out.append({"role": "assistant", "content": turn.raw if turn.raw is not None else turn.text})
                continue
            image = None
            if turn.image is not None and self.settings.vision:
                image = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _b64(turn.image)}}
            content: list[dict] = []
            if turn.head is not None and index == last_user:
                head, tail = turn.text[: turn.head], turn.text[turn.head :]
                if head:
                    content.append({"type": "text", "text": head, "cache_control": CACHE})
                if image is not None:
                    content.append({**image, "cache_control": CACHE})
                if tail:
                    content.append({"type": "text", "text": tail})
            else:
                if image is not None:
                    content.append(image)
                content.append({"type": "text", "text": turn.text})
            if index == last_user and self.settings.vision:  # the other displays, small, after everything cached
                for caption, jpeg in turn.previews:
                    content.append({"type": "text", "text": caption})
                    content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                                "data": _b64(jpeg)}})  # fmt: skip
            out.append({"role": "user", "content": content})
        if last_user >= 1 and PREFIX_CACHE:
            _mark_last_block(out[last_user - 1])
        return out

    def params(self, turns: list[Turn], speed: ModelSpeed, max_tokens: int, model: str | None = None) -> dict[str, Any]:
        model = model or (self.settings.model_fastest if speed is ModelSpeed.FASTEST and self.settings.model_fastest
                          else self.settings.model)  # fmt: skip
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
        off = thinking_off(model) if self.think_off else None
        if off is not None:
            params["thinking"] = off
        return params

    def relax(self, error: Exception) -> bool:
        """Drop an optional feature the endpoint refused; True if a retry makes sense."""
        text = str(error).lower()
        if self.think_off and "thinking" in text:
            self.think_off = False
            return True
        if self.use_fallbacks and "fallback" in text:
            self.use_fallbacks = False
            return True
        if self.fast_ok and ("speed" in text or "fast" in text):
            self.fast_ok = False
            return True
        return False

    async def stream(self, turns: list[Turn], speed: ModelSpeed, result: StreamResult,
               strong: bool = False) -> AsyncIterator[str]:
        anthropic = self.anthropic
        for attempt in range(3):
            emitted = False
            try:
                model = self.escalate_model if strong else None
                if model:
                    log.info("replanning after a failure with %s", model)
                async with self.client.beta.messages.stream(**self.params(turns, speed, MAX_TOKENS, model)) as stream:
                    texts = stream.text_stream.__aiter__()
                    limit = FIRST_TEXT_STRONG_S if model else FIRST_TEXT_S
                    try:
                        # a request that hangs before its first word is asked again: one answered after 35 s while a
                        # fresh one answers in under a second
                        first = await asyncio.wait_for(texts.__anext__(), timeout=limit)
                    except asyncio.TimeoutError:
                        if attempt < 2:
                            log.warning("no answer within %.0f s: asking again", limit)
                            continue
                        raise PlannerError(f"the model did not answer within {limit:.0f} s") from None
                    except StopAsyncIteration:
                        first = None
                    if first is not None:
                        emitted = True
                        result.text += first
                        yield first
                    async for text in texts:
                        emitted = True
                        result.text += text
                        yield text
                    final = await stream.get_final_message()
                result.raw = [block.model_dump(exclude_none=True) for block in final.content]
                result.stop_reason = final.stop_reason
                result.usage = final.usage.model_dump(exclude_none=True) if final.usage else {}
                _log_usage("planner", result.usage)
                if final.stop_reason == "refusal":
                    raise PlannerError("the model declined this request")
                return
            except anthropic.RateLimitError as error:
                fast_sent = speed is ModelSpeed.FASTEST and self.fast_ok and supports_fast_mode(self.settings.model)
                if emitted or not fast_sent:
                    raise PlannerError(_rate_limited(error)) from error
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

    async def quick(self, system: str, text: str, image: bytes | None, speed: ModelSpeed,
                    *, strong: bool = False) -> str:
        """A single read-only reply or a game decision."""
        content: list[dict] = []
        if image is not None and self.settings.vision:
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _b64(image)}})
        content.append({"type": "text", "text": text})
        model = self.settings.model_fastest if speed is ModelSpeed.FASTEST and self.settings.model_fastest else self.settings.model
        if strong and self.escalate_model:
            model = self.escalate_model
        params: dict[str, Any] = {
            "model": model,
            "max_tokens": 2048 if strong else 1024,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": content}],
            "output_config": {"effort": "high" if strong else "low"},
        }
        if speed is ModelSpeed.FASTEST and self.fast_ok and supports_fast_mode(model):
            params["speed"] = "fast"
        try:
            message = await self.client.messages.create(**params)
        except self.anthropic.APIError as error:
            raise PlannerError(f"model request failed: {error}") from error
        return "".join(block.text for block in message.content if block.type == "text")

    async def prewarm(self, speed: ModelSpeed) -> None:
        """Write the system prompt into the prompt cache (max_tokens=0) so the first real request starts hot."""
        params = self.params([Turn("user", "warmup")], speed, 0)
        try:
            await self.client.beta.messages.create(**params)
        except Exception as error:  # noqa: BLE001 - best effort
            log.info("prewarm skipped: %s", error)

    async def prewarm_turns(self, turns: list[Turn], speed: ModelSpeed) -> None:
        """Write a whole prefix (the session so far plus the current screen, without the request) into the prompt
        cache while the user is still talking; the real request then only adds the request to it."""
        params = self.params(turns, speed, 0)
        try:
            message = await self.client.beta.messages.create(**params)
            _log_usage("prewarm", message.usage.model_dump(exclude_none=True) if message.usage else {})
        except Exception as error:  # noqa: BLE001 - best effort
            log.info("prefix prewarm skipped: %s", error)


class OpenAICompatPlanner:
    def __init__(self, settings: Settings) -> None:
        import openai

        self.settings = settings
        self.client = openai.AsyncOpenAI(base_url=settings.base_url, api_key=settings.api_key or "not-needed")
        self.vision = settings.vision
        self.completion_tokens = False  # send max_completion_tokens instead of max_tokens
        self.temperature = True  # send temperature=0
        self.name = f"openai:{settings.model}@{settings.base_url or 'api.openai.com'}"

    def model(self, speed: ModelSpeed) -> str:
        if speed is ModelSpeed.FASTEST and self.settings.model_fastest:
            return self.settings.model_fastest
        return self.settings.model

    def extra(self) -> dict[str, Any]:
        """Provider-specific knobs: reasoning_effort=none (Cerebras/Groq Qwen, GPT-6 Luna) or thinking off (DeepSeek)
        so the first token comes at once; max_tokens or max_completion_tokens, and temperature, as the API takes."""
        body: dict[str, Any] = dict(self.settings.extra_body)
        if self.settings.reasoning_effort:
            body["reasoning_effort"] = self.settings.reasoning_effort
        params: dict[str, Any] = {"extra_body": body} if body else {}
        params["max_completion_tokens" if self.completion_tokens else "max_tokens"] = MAX_TOKENS
        if self.temperature:
            params["temperature"] = 0
        return params

    def adapt(self, error: Exception) -> bool:
        """A parameter this API does not take (reasoning models want max_completion_tokens and no temperature):
        drop or rename it and retry. True if something changed."""
        text = str(error).lower()
        if "max_tokens" in text and not self.completion_tokens:
            self.completion_tokens = True
            return True
        if "temperature" in text and self.temperature:
            self.temperature = False
            return True
        return False

    def messages(self, turns: list[Turn]) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": system_prompt()}]
        # only the newest frame: fewer image tokens (faster) and within per-request image caps (Cerebras trial: 2)
        last_image = max((i for i, t in enumerate(turns) if t.image is not None), default=-1)
        for index, turn in enumerate(turns):
            if turn.role == "assistant" or turn.image is None or not self.vision or index != last_image:
                out.append({"role": turn.role, "content": turn.text})
                continue
            picture = {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{_b64(turn.image)}"}}
            if turn.head is not None:  # stable head first: providers with automatic prefix caching reuse it
                parts = [{"type": "text", "text": turn.text[: turn.head]}, picture,
                         {"type": "text", "text": turn.text[turn.head :]}]  # fmt: skip
                content = [part for part in parts if part.get("text", "x")]
            else:
                content = [picture, {"type": "text", "text": turn.text}]
            out.append({"role": "user", "content": content})
        return out

    async def stream(self, turns: list[Turn], speed: ModelSpeed, result: StreamResult,
               strong: bool = False) -> AsyncIterator[str]:
        import openai

        for attempt in range(4):
            emitted = False
            try:
                response = await self.client.chat.completions.create(
                    model=self.model(speed),
                    messages=self.messages(turns),
                    stream=True,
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
                if not emitted and attempt < 3 and self.adapt(error):
                    log.info("retrying without a parameter the API refused: %s", error)
                    continue
                if emitted or not self.vision:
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
        for attempt in range(3):
            try:
                response = await self.client.chat.completions.create(
                    model=self.model(speed),
                    messages=[{"role": "system", "content": system}, {"role": "user", "content": content}],
                    **self.extra(),
                )
                return response.choices[0].message.content or ""
            except openai.APIError as error:
                if isinstance(error, openai.BadRequestError) and attempt < 2 and self.adapt(error):
                    continue
                raise PlannerError(f"model request failed: {error}") from error
        raise PlannerError("No compatible model response")

    async def prewarm(self, speed: ModelSpeed) -> None:
        """Load the model and its prompt prefix (local servers keep both hot)."""
        try:
            await self.client.chat.completions.create(
                model=self.model(speed),
                messages=[{"role": "system", "content": system_prompt()}, {"role": "user", "content": "warmup"}],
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

    async def stream(self, turns: list[Turn], speed: ModelSpeed, result: StreamResult,
               strong: bool = False) -> AsyncIterator[str]:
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
