"""Health probes (docs/contracts/M2a.md §10.5) over `httpx.MockTransport`: no network. A probe never raises for a failed
service, and its detail never holds a key, a token, a URL or a response body."""
from datetime import datetime

import httpx
import pytest

from ds_agents.engines.schema import ProviderSpec
from ds_agents.health import probes
from ds_agents.health.probes import ARGUS_DEFAULT_URL, argus_base_url, probe_argus, probe_noetrix, probe_provider

KEY = "sk-probe-secret-value-0123456789abcdef0123456789"
PROVIDER = ProviderSpec(name="groq", base_url="https://api.groq.invalid/openai/v1/", api_key_env="GROQ_API_KEY")
NOETRIX = ProviderSpec(name="nx", kind="noetrix", base_url="http://noetrix.invalid/", api_key_env="RAG_API_TOKEN",
                       api_key_optional=True, models_endpoint=False, known_models=["default"])


def transport(status: int = 200, body: object = None, *, raises: Exception | None = None, seen: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if raises is not None:
            raise raises
        return httpx.Response(status, json={} if body is None else body)
    return httpx.MockTransport(handler)


def test_argus_ok_any_2xx_and_its_request():
    seen: list[httpx.Request] = []
    r = probe_argus("http://argus.invalid:8787/", transport=transport(204, seen=seen))
    assert r.ok and r.detail == "" and r.ms is not None and r.ms >= 0
    assert str(seen[0].url) == "http://argus.invalid:8787/" and seen[0].method == "GET"
    assert datetime.fromisoformat(r.at).tzinfo is not None


@pytest.mark.parametrize(("kw", "detail"), [
    ({"status": 503}, "HTTP 503"),
    ({"raises": httpx.ReadTimeout("slow")}, "timed out after 5 s"),
    ({"raises": httpx.ConnectError("refused")}, "cannot connect (ConnectError)"),
])
def test_argus_failures(kw, detail):
    r = probe_argus(ARGUS_DEFAULT_URL, transport=transport(**kw))
    assert not r.ok and r.detail == detail


def test_argus_base_url_from_the_environment():
    assert argus_base_url({}) == ARGUS_DEFAULT_URL
    assert argus_base_url({"ARGUS_API_URL": "http://argus:8787/"}) == "http://argus:8787"


def test_provider_sends_its_key_and_lists_models(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    seen: list[httpx.Request] = []
    r = probe_provider(PROVIDER, transport=transport(200, {"data": [{"id": "m"}]}, seen=seen))
    assert r.ok
    assert str(seen[0].url) == "https://api.groq.invalid/openai/v1/models"
    assert seen[0].headers["Authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize(("status", "detail"), [(401, "key rejected (HTTP 401)"), (403, "key rejected (HTTP 403)"),
                                                (500, "HTTP 500")])
def test_provider_rejections_never_echo_the_key_or_the_body(monkeypatch, status, detail):
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    r = probe_provider(PROVIDER, transport=transport(status, {"error": f"bad key {KEY} at {PROVIDER.base_url}"}))
    assert not r.ok and r.detail == detail
    assert KEY not in r.model_dump_json() and "groq.invalid" not in r.detail


def test_provider_timeout_and_a_missing_key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    assert probe_provider(PROVIDER, transport=transport(raises=httpx.ConnectTimeout("slow"))).detail == "timed out after 5 s"
    monkeypatch.delenv("GROQ_API_KEY")
    seen: list = []
    r = probe_provider(PROVIDER, transport=transport(seen=seen))
    assert not r.ok and r.detail == "GROQ_API_KEY is not set" and seen == []


def test_a_keyless_provider_sends_no_authorization_and_one_without_models_is_refused():
    seen: list[httpx.Request] = []
    local = ProviderSpec(name="ollama", base_url="http://127.0.0.1:11434/v1", locality="local")
    assert probe_provider(local, transport=transport(seen=seen)).ok
    assert "Authorization" not in seen[0].headers
    with pytest.raises(ValueError, match="no models endpoint"):
        probe_provider(ProviderSpec(name="fixed", base_url="http://x.invalid", models_endpoint=False, known_models=["m"]))
    with pytest.raises(ValueError, match="no models endpoint"):
        probe_provider(ProviderSpec(name="claude", kind="anthropic", base_url="https://api.anthropic.invalid"))


def test_noetrix_health_with_and_without_its_token(monkeypatch):
    seen: list[httpx.Request] = []
    assert probe_noetrix(NOETRIX, transport=transport(200, {"status": "ok"}, seen=seen)).ok
    assert str(seen[0].url) == "http://noetrix.invalid/health" and "Authorization" not in seen[0].headers
    monkeypatch.setenv("RAG_API_TOKEN", "noetrix-token-0123456789")
    probe_noetrix(NOETRIX, transport=transport(200, {"status": "ok"}, seen=seen))
    assert seen[1].headers["Authorization"] == "Bearer noetrix-token-0123456789"


@pytest.mark.parametrize(("kw", "detail"), [
    ({"status": 502, "body": {"error": "upstream at http://u:pw@internal"}}, "HTTP 502"),
    ({"raises": httpx.ReadTimeout("slow")}, "timed out after 5 s"),
    ({"raises": httpx.ConnectError("refused")}, "cannot connect"),
])
def test_noetrix_failures(kw, detail):
    r = probe_noetrix(NOETRIX, transport=transport(**kw))
    assert not r.ok and r.detail == detail


def test_noetrix_a_body_that_is_not_json_and_the_wrong_kind():
    not_json = httpx.MockTransport(lambda request: httpx.Response(200, text="<html>"))
    assert probe_noetrix(NOETRIX, transport=not_json).detail == "the response is not JSON"
    with pytest.raises(ValueError, match="not noetrix"):
        probe_noetrix(PROVIDER)


def test_a_required_noetrix_token_that_is_missing(monkeypatch):
    required = NOETRIX.model_copy(update={"api_key_optional": False})
    seen: list = []
    r = probe_noetrix(required, transport=transport(seen=seen))
    assert not r.ok and r.detail == "RAG_API_TOKEN is not set" and seen == []


def test_detail_is_scrubbed_and_cut(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    r = probes._result(False, 0.0, f"x {KEY} " + "y" * 500)
    assert KEY not in r.detail and len(r.detail) == 200
