import json
from pathlib import Path

import pytest

from ds_agents import llm
from ds_agents.engines import registry

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ROOT / "ds_agents_engines.json"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    """No quota latch, no real sleeps, and no keys from the developer's shell
    leak into a test (each test sets exactly the env it needs)."""
    llm._quota_out.clear()
    sleeps: list[float] = []
    monkeypatch.setattr(llm, "_sleep", sleeps.append)
    for name in ("ANTHROPIC_API_KEY", "FREELLMAPI_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY",
                 "OPENROUTER_API_KEY", "GROQ_API_KEY", "RAG_API_TOKEN", "NOETRIX_BASE_URL",
                 "ANTHROPIC_BASE_URL", "FREELLMAPI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    yield sleeps
    llm._quota_out.clear()


@pytest.fixture
def sleeps(_isolated):
    return _isolated


TEST_CONFIG = {
    "version": 1,
    "active_profile": "test",
    "providers": {
        "p1": {"name": "p1", "base_url": "http://p1.invalid/v1", "api_key_env": "P1_KEY",
               "models_endpoint": False, "known_models": ["m1", "m1b"], "supports_json_mode": True},
        "p2": {"name": "p2", "base_url": "http://p2.invalid/v1", "models_endpoint": False,
               "known_models": ["m2"]},
        "nx": {"name": "nx", "kind": "noetrix", "base_url": "http://noetrix.invalid", "api_key_env": "RAG_API_TOKEN",
               "api_key_optional": True, "models_endpoint": False, "known_models": ["default"]},
    },
    "profiles": {
        "test": {
            "name": "test",
            "tiers": {
                "cheap": {"provider": "p1", "model": "m1"},
                "strong": {"provider": "p1", "model": "m1"},
                "frontier": {"provider": "p1", "model": "m1b"},
                "judge": {"provider": "p2", "model": "m2"},
            },
            "roles": {
                "chat.answer": {"primary": {"provider": "p1", "model": "m1"},
                                "fallbacks": [{"provider": "p2", "model": "m2"}]},
                "util.extract": {"primary": {"provider": "p1", "model": "m1"},
                                 "fallbacks": [{"provider": "p2", "model": "m2"}], "on_exhausted": "skip_item"},
                "knowledge.synthesize": {"primary": {"provider": "p1", "model": "m1"},
                                         "grounding": {"provider": "nx", "top_k": 3}},
            },
        },
    },
    "pricing": {"models": {"p1/m1": {"input_per_mtok": 2.0, "output_per_mtok": 10.0, "prices_as_of": "2026-10-06"}}},
}


@pytest.fixture
def test_config(tmp_path, monkeypatch):
    monkeypatch.setenv("P1_KEY", "sk-test-p1-secret")
    path = tmp_path / "engines.json"
    path.write_text(json.dumps(TEST_CONFIG), encoding="utf-8")
    cfg = registry.load_config_sync([path, tmp_path / "missing.local.json"])
    return cfg


@pytest.fixture
async def snapshot(test_config):
    return await registry.resolve_snapshot(test_config, "test")
