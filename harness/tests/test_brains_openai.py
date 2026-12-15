"""GPT-6 Luna and DeepSeek Flash presets, and the OpenAI-style planner adapting to what an API accepts."""

import asyncio
from types import SimpleNamespace

import httpx
import openai

from opendive import brains
from opendive.config import ModelSpeed, Settings
from opendive.planner import OpenAICompatPlanner, StreamResult, Turn


class MemoryKeys:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def get(self, account):
        return self.data.get(account)

    def set(self, account, secret):
        if secret:
            self.data[account] = secret


def _settings(brain_id: str, tmp_path) -> Settings:
    store = brains.Store(tmp_path / "settings.json", MemoryKeys())
    store.keys.set(brain_id, "test-key")
    return brains.settings_for(Settings(), store, brain_id)


def test_presets_turn_off_reasoning_for_speed(tmp_path):
    luna = _settings("openai", tmp_path)
    assert (luna.provider, luna.model, luna.base_url, luna.reasoning_effort) == ("openai", "gpt-6-luna", None, "none")
    deepseek = _settings("deepseek", tmp_path)
    assert deepseek.model == "deepseek-flash" and deepseek.base_url == "https://api.deepseek.com"
    assert dict(deepseek.extra_body) == {"thinking": {"type": "disabled"}} and deepseek.vision
    assert {"openai", "deepseek"} <= {item["id"] for item in brains.describe(luna, brains.Store(tmp_path / "s.json", MemoryKeys()))["items"]}


def _chunk(text, finish=None):
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text), finish_reason=finish)])


class FakeCompletions:
    def __init__(self, refuse: set[str]) -> None:
        self.calls: list[dict] = []
        self.refuse = refuse

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        for name in self.refuse:
            if name in kwargs:
                request = httpx.Request("POST", "https://example.invalid")
                raise openai.BadRequestError(f"Unsupported parameter: '{name}'", response=httpx.Response(400, request=request), body=None)

        async def stream():
            yield _chunk('{"done":"ok"}', "stop")

        return stream()


def _run(planner: OpenAICompatPlanner) -> str:
    async def main():
        result = StreamResult()
        return "".join([piece async for piece in planner.stream([Turn("user", "hi")], ModelSpeed.DEFAULT, result)])

    return asyncio.run(main())


def test_the_planner_switches_to_max_completion_tokens_and_drops_temperature_when_refused(tmp_path):
    planner = OpenAICompatPlanner(_settings("openai", tmp_path))
    fake = FakeCompletions({"max_tokens", "temperature"})
    planner.client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
    assert _run(planner) == '{"done":"ok"}'
    first, last = fake.calls[0], fake.calls[-1]
    assert "max_tokens" in first and "temperature" in first
    assert "max_completion_tokens" in last and "max_tokens" not in last and "temperature" not in last
    assert last["extra_body"] == {"reasoning_effort": "none"}
    assert _run(planner) and len(fake.calls) == 4  # it remembers: the next request goes right the first time


def test_deepseek_requests_carry_thinking_off(tmp_path):
    planner = OpenAICompatPlanner(_settings("deepseek", tmp_path))
    fake = FakeCompletions(set())
    planner.client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
    _run(planner)
    assert fake.calls[0]["extra_body"] == {"thinking": {"type": "disabled"}} and fake.calls[0]["model"] == "deepseek-flash"
