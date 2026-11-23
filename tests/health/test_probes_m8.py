"""The M8 reachability probes and `obs.tasks.m8_probes` (docs/contracts/M8.md section 9.3; M8-3). Hermetic."""
import httpx
import pytest

from ds_agents.health import probes
from ds_agents.obs import tasks

TUNNEL = "https://tunnel.example.invalid/"


def transport(status=200, headers=None, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, headers=headers)
    return httpx.MockTransport(handler)


@pytest.mark.parametrize("probe", [probes.probe_tunnel, probes.probe_phoenix, probes.probe_mlflow])
def test_200_and_a_redirect_are_up_and_the_redirect_is_not_followed(probe):
    assert probe(TUNNEL, transport=transport(200)).ok
    seen = []
    result = probe(TUNNEL, transport=transport(302, {"location": "https://elsewhere.example.invalid/"}, seen))
    assert result.ok and len(seen) == 1 and seen[0].url.host == "tunnel.example.invalid"


@pytest.mark.parametrize("code", [502, 530])
def test_5xx_is_down_with_the_code(code):
    result = probes.probe_tunnel(TUNNEL, transport=transport(code))
    assert not result.ok and result.detail == f"HTTP {code}"


@pytest.mark.parametrize("error", [httpx.ReadTimeout("t"), httpx.ConnectError("c")])
def test_timeouts_and_connection_errors_are_down_without_the_url(error):
    def handler(request):
        raise error
    result = probes.probe_mlflow("http://mlflow-secret-host:5000", transport=httpx.MockTransport(handler))
    assert not result.ok and "mlflow-secret-host" not in result.detail and "5000" not in result.detail


def test_the_detail_never_holds_the_url():
    result = probes.probe_tunnel("https://tunnel.example.invalid/x", transport=transport(502))
    assert "example" not in result.detail and "http" not in result.detail


def test_probe_phoenix_requests_the_origin_root():
    seen = []
    probes.probe_phoenix("http://phoenix:6006/v1/traces?x=1", transport=transport(200, seen=seen))
    assert str(seen[0].url) == "http://phoenix:6006/" and seen[0].url.path == "/"


def test_m8_probes_by_variable(monkeypatch):
    called = []
    for name in ("tunnel", "phoenix", "mlflow"):
        monkeypatch.setattr(probes, f"probe_{name}", lambda url, n=name: called.append((n, url)) or n)
    variables = {"DS_WEBAPP_PUBLIC_URL": "tunnel", "DSA_OTEL_TRACES_URL": "phoenix", "DSA_MLFLOW_URL": "mlflow"}
    for v in variables:
        monkeypatch.delenv(v, raising=False)
    assert tasks.m8_probes() == {}
    for v, key in variables.items():
        monkeypatch.setenv(v, "  http://x:1  ")
        assert tasks.m8_probes() == {key: key}
        monkeypatch.setenv(v, "   ")
        assert tasks.m8_probes() == {}
        monkeypatch.delenv(v)
    assert called == [("tunnel", "http://x:1"), ("phoenix", "http://x:1"), ("mlflow", "http://x:1")]


@pytest.mark.parametrize("probe", [probes.probe_tunnel, probes.probe_phoenix, probes.probe_mlflow])
def test_a_malformed_url_is_a_down_result_not_an_exception(probe):
    result = probe("http://[::1", transport=transport(200))
    assert not result.ok and result.detail == "invalid URL"
