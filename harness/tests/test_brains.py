import json

from opendive import brains
from opendive.config import Settings
from opendive.planner import OpenAICompatPlanner, Turn


class DictKeys:
    def __init__(self):
        self.data = {}

    def get(self, account):
        return self.data.get(account)

    def set(self, account, secret):
        if secret:
            self.data[account] = secret
        else:
            self.data.pop(account, None)


def make_store(tmp_path):
    return brains.Store(tmp_path / "settings.json", DictKeys())


def test_choosing_cerebras_sets_provider_url_key_and_no_reasoning(tmp_path, monkeypatch):
    monkeypatch.delenv("CEREBRAS_API_KEY", raising=False)
    store = make_store(tmp_path)
    brains.choose(store, "cerebras", api_key="csk-secret")
    settings = brains.apply(Settings(), store)
    assert settings.provider == "openai"
    assert settings.base_url == "https://api.cerebras.ai/v1"
    assert settings.model == "qwen-3.8-27b"
    assert settings.api_key == "csk-secret"
    assert settings.reasoning_effort == "none"
    saved = (tmp_path / "settings.json").read_text()
    assert "csk-secret" not in saved  # keys live in the key store, not in the file


def test_describe_never_leaks_keys_and_reports_env_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEY", "csk-from-env")
    store = make_store(tmp_path)
    info = brains.describe(Settings(), store)
    assert "csk-from-env" not in json.dumps(info)
    by_id = {item["id"]: item for item in info["items"]}
    assert by_id["cerebras"]["has_key"] is True
    assert by_id["ollama"]["needs_key"] is False
    assert info["current"] == "claude"


def test_model_override_and_speeds_persist(tmp_path):
    store = make_store(tmp_path)
    brains.choose(store, "ollama", model="gemma4:e4b")
    brains.remember_settings(store, model_speed="fastest", action_speed="fast", dexter_url="")
    settings = brains.apply(Settings(), store)
    assert settings.model == "gemma4:e4b" and settings.vision is False
    assert settings.model_speed.value == "fastest" and settings.action_speed.value == "fast"
    assert settings.dexter_url is None


async def test_link_server_switches_the_brain_live(tmp_path, monkeypatch):
    monkeypatch.delenv("CEREBRAS_API_KEY", raising=False)
    from test_agent import make

    from opendive.server import LinkServer

    agent, desktop, planner, events, _ = make([])
    link = LinkServer(agent.settings, agent, agent.bus, store=make_store(tmp_path))
    link.prewarm_on_configure = False  # no network in tests
    await link.configure({"brain": "cerebras", "api_key": "csk-1"})
    assert isinstance(agent.planner, OpenAICompatPlanner)
    assert agent.planner.settings.base_url == "https://api.cerebras.ai/v1"
    brains_events = [e for e in events if e["type"] == "brains"]
    assert brains_events and brains_events[-1]["current"] == "cerebras"
    assert "csk-1" not in json.dumps(events)


def test_openai_requests_carry_only_the_newest_frame():
    planner = OpenAICompatPlanner(Settings(provider="openai", base_url="http://127.0.0.1:1/v1"))
    turns = [Turn("user", "a", b"jpeg1"), Turn("assistant", "x"), Turn("user", "b", b"jpeg2")]
    messages = planner.messages(turns)
    images = [m for m in messages if isinstance(m["content"], list)]
    assert len(images) == 1 and images[0]["content"][1]["text"] == "b"


def test_claude_models_get_only_the_features_they_support():
    from opendive.config import ModelSpeed
    from opendive.planner import AnthropicPlanner

    def params(model):
        planner = AnthropicPlanner(Settings(model=model, api_key="sk-test"))
        return planner.params([Turn("user", "hi")], ModelSpeed.FASTEST, 100)

    opus, sonnet, haiku, fable = (params(m) for m in ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5",
                                                      "claude-fable-5-2"))
    assert opus["speed"] == "fast" and opus["fallbacks"] == "default"
    assert "speed" not in sonnet and sonnet["fallbacks"] == "default"
    assert "speed" not in haiku and "fallbacks" not in haiku and "betas" not in haiku
    assert fable["speed"] == "fast"


def test_describe_lists_claude_models():
    info = brains.describe(Settings(), brains.Store(keys=DictKeys()))
    claude = next(item for item in info["items"] if item["id"] == "claude")
    assert [m["id"] for m in claude["models"]] == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5",
                                                   "claude-fable-5-2"]
