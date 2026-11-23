"""Health probes of the services DS Agents depends on (docs/contracts/M2a.md §10.5).

Contract:
- Synchronous (``httpx.Client``, ``TIMEOUT_S`` per request), so ``dsa doctor`` calls them directly and the orchestrator (M2b)
  runs them with ``asyncio.to_thread`` in a task of their own. Each returns a ``ProbeResult``; none raises for a failed probe.
- ``probe_noetrix``: ``GET /health`` of a provider of kind ``noetrix``. ``probe_argus``: ``GET {base}/``, any 2xx is ok (the
  console page; ARGUS's API needs a token). ``probe_provider``: ``GET {base_url}/models`` with the provider's key, for a provider
  that lists models (``openai_compatible`` with ``models_endpoint``); a 401 or 403 is "key rejected".
- ``probe_sandboxd``: sandboxd's ``GET /v1/health`` with ``DSA_SANDBOXD_TOKEN``; ok when it answers the ``Health`` contract, its
  ``security_options`` hold seccomp and ``disk_low`` is false (docs/contracts/M4a.md §8). ``probe_host_snapshot`` reads the same
  route and never the snapshot file: ``host_state=<state> host_age_s=<int or null>`` in its detail, ok while the state is
  ``fresh``; when sandboxd does not answer it is not ok, with state ``unknown`` (this probe's member only) and age ``null``.
  ``host_state_of`` reads that state back from a stored ``ProbeResult`` (the orchestrator's host-state notice).
- ``probe_tunnel`` (the public URL), ``probe_phoenix`` (the origin of the OTLP traces URL) and ``probe_mlflow`` (its base URL):
  ``GET /`` without following redirects; up while the status is below 500 (any answer proves the service is reachable).
- ``detail`` never holds a key, a token, a URL or a response body: it is built from a status code, an exception type or a
  variable name, then passed through ``redact.scrub_text`` and cut to 200 characters.
- ``at`` is the host clock (UTC): the contract's one exception to database time, as a probe result is telemetry and the doctor
  probes without a database (§10.5).
"""
from __future__ import annotations

import os
import re
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx

from ds_agents.engines import registry
from ds_agents.engines.noetrix_client import NoetrixClient, NoetrixError
from ds_agents.engines.schema import ProviderSpec
from ds_agents.payloads import ProbeResult
from ds_agents.redact import scrub_text
from ds_agents.sandboxd.contract import Health

__all__ = ["ARGUS_DEFAULT_URL", "SANDBOXD_DEFAULT_URL", "TIMEOUT_S", "argus_base_url", "host_state_of", "probe_argus",
           "probe_host_snapshot", "probe_mlflow", "probe_noetrix", "probe_phoenix", "probe_provider", "probe_sandboxd",
           "probe_sandboxd_and_host", "probe_tunnel", "sandboxd_url"]

TIMEOUT_S = 5.0
ARGUS_DEFAULT_URL = "http://127.0.0.1:8787"
SANDBOXD_DEFAULT_URL = "http://sandboxd:8791"
_HOST_STATE = re.compile(r"^host_state=(\w+)\b")


def argus_base_url(env: Mapping[str, str] | None = None) -> str:
    """``ARGUS_API_URL``, else ARGUS's default on the host."""
    return ((os.environ if env is None else env).get("ARGUS_API_URL") or ARGUS_DEFAULT_URL).rstrip("/")


def _result(ok: bool, started: float, detail: str = "") -> ProbeResult:
    return ProbeResult(ok=ok, ms=round((time.monotonic() - started) * 1000), detail=scrub_text(detail)[:200],
                       at=datetime.now(UTC).isoformat())


def _get(url: str, headers: dict[str, str], transport: httpx.BaseTransport | None,
         status_detail: Callable[[int], str]) -> ProbeResult:
    started = time.monotonic()
    try:
        with httpx.Client(timeout=TIMEOUT_S, transport=transport) as client:
            r = client.get(url, headers=headers)
    except httpx.TimeoutException:
        return _result(False, started, f"timed out after {TIMEOUT_S:g} s")
    except httpx.HTTPError as e:
        return _result(False, started, f"cannot connect ({type(e).__name__})")
    if r.is_success:
        return _result(True, started)
    return _result(False, started, status_detail(r.status_code))


def _reachable(url: str | Callable[[], str], transport: httpx.BaseTransport | None) -> ProbeResult:
    started = time.monotonic()
    try:
        with httpx.Client(timeout=TIMEOUT_S, transport=transport, follow_redirects=False) as client:
            r = client.get(url() if callable(url) else url)
    except httpx.TimeoutException:
        return _result(False, started, f"timed out after {TIMEOUT_S:g} s")
    except (httpx.InvalidURL, ValueError):
        return _result(False, started, "invalid URL")
    except httpx.HTTPError as e:
        return _result(False, started, f"cannot connect ({type(e).__name__})")
    return _result(r.status_code < 500, started, "" if r.status_code < 500 else f"HTTP {r.status_code}")


def probe_tunnel(url: str, *, transport: httpx.BaseTransport | None = None) -> ProbeResult:
    return _reachable(url.rstrip("/") + "/", transport)


def probe_phoenix(traces_url: str, *, transport: httpx.BaseTransport | None = None) -> ProbeResult:
    return _reachable(lambda: urlsplit(traces_url)._replace(path="/", query="", fragment="").geturl(), transport)


def probe_mlflow(base_url: str, *, transport: httpx.BaseTransport | None = None) -> ProbeResult:
    return _reachable(base_url.rstrip("/") + "/", transport)


def _http(code: int) -> str:
    return f"HTTP {code}"


def probe_noetrix(prov: ProviderSpec, *, transport: httpx.BaseTransport | None = None) -> ProbeResult:
    """``GET /health`` of a Noetrix provider, with its token when one is configured."""
    if prov.kind != "noetrix":
        raise ValueError(f"provider {prov.name} is of kind {prov.kind}, not noetrix")
    started = time.monotonic()
    try:
        token = registry.api_key(prov) if prov.api_key_env else ""
    except registry.EngineConfigError:
        return _result(False, started, f"{prov.api_key_env} is not set")
    client = NoetrixClient(registry.base_url(prov), token=token, timeout_s=TIMEOUT_S, transport=transport)
    try:
        client.health()
    except NoetrixError as e:
        detail = {"timeout": f"timed out after {TIMEOUT_S:g} s", "connection": "cannot connect",
                  "status": f"HTTP {e.code}"}.get(e.kind, "the response is not JSON")
        return _result(False, started, detail)
    return _result(True, started)


def probe_argus(base_url: str, *, transport: httpx.BaseTransport | None = None) -> ProbeResult:
    """``GET {base_url}/``: any 2xx is ok."""
    return _get(base_url.rstrip("/") + "/", {}, transport, _http)


def probe_provider(prov: ProviderSpec, *, transport: httpx.BaseTransport | None = None) -> ProbeResult:
    """``GET {base_url}/models`` with the provider's key (as the engines registry sends it)."""
    if not (prov.kind == "openai_compatible" and prov.models_endpoint):
        raise ValueError(f"provider {prov.name} has no models endpoint to probe")
    try:
        key = registry.api_key(prov)
    except registry.EngineConfigError:
        return _result(False, time.monotonic(), f"{prov.api_key_env} is not set")
    headers = dict(prov.headers)
    if key and key != "none":
        headers["Authorization"] = f"Bearer {key}"
    return _get(registry.base_url(prov).rstrip("/") + "/models", headers, transport,
                lambda code: f"key rejected (HTTP {code})" if code in (401, 403) else _http(code))


def sandboxd_url(env: Mapping[str, str] | None = None) -> str:
    """``DSA_SANDBOXD_URL``, else the stack's ``sandboxd`` service."""
    return ((os.environ if env is None else env).get("DSA_SANDBOXD_URL") or SANDBOXD_DEFAULT_URL).rstrip("/")


def _health(url: str, token: str, transport: httpx.BaseTransport | None) -> tuple[Health | None, str, int]:
    """(sandboxd's ``Health``, or None with the failure's detail, and the elapsed ms). The token goes only in the header."""
    started = time.monotonic()

    def ms() -> int:
        return round((time.monotonic() - started) * 1000)

    if not token:
        return None, "DSA_SANDBOXD_TOKEN is not set", ms()
    try:
        with httpx.Client(timeout=TIMEOUT_S, transport=transport) as client:
            r = client.get(url.rstrip("/") + "/v1/health", headers={"Authorization": f"Bearer {token}"})
    except httpx.TimeoutException:
        return None, f"timed out after {TIMEOUT_S:g} s", ms()
    except httpx.HTTPError as e:
        return None, f"cannot connect ({type(e).__name__})", ms()
    if r.status_code in (401, 403):
        return None, f"token rejected (HTTP {r.status_code})", ms()
    if not r.is_success:
        return None, f"HTTP {r.status_code}", ms()
    try:
        return Health.model_validate_json(r.content), "", ms()
    except ValueError:                                  # pydantic's ValidationError is one; the body is never echoed
        return None, "the health body is not the contract's", ms()


def _timed(ok: bool, ms: int, detail: str) -> ProbeResult:
    return ProbeResult(ok=ok, ms=ms, detail=scrub_text(detail)[:200], at=datetime.now(UTC).isoformat())


def probe_sandboxd(url: str, token: str, *, transport: httpx.BaseTransport | None = None) -> ProbeResult:
    """``GET /v1/health``: ok when it answers, ``security_options`` holds seccomp and ``disk_low`` is false."""
    return _sandboxd_result(*_health(url, token, transport))


def probe_sandboxd_and_host(url: str, token: str, *,
                            transport: httpx.BaseTransport | None = None) -> tuple[ProbeResult, ProbeResult]:
    """(``sandboxd`` probe, ``host_snapshot`` probe) from ONE ``GET /v1/health``, so they agree and a round costs one timeout."""
    answer = _health(url, token, transport)
    return _sandboxd_result(*answer), _host_result(*answer)


def _sandboxd_result(health: Health | None, failure: str, ms: int) -> ProbeResult:
    if health is None:
        return _timed(False, ms, failure)
    if not any("seccomp" in option for option in health.security_options):
        return _timed(False, ms, "seccomp is not in security_options")
    if health.disk_low:
        return _timed(False, ms, "disk_low")
    return _timed(True, ms, "")


def probe_host_snapshot(url: str, token: str, *, transport: httpx.BaseTransport | None = None) -> ProbeResult:
    """sandboxd's view of the host snapshot (``host_state``, ``host_age_s``); never the snapshot file (M4a §8)."""
    return _host_result(*_health(url, token, transport))


def _host_result(health: Health | None, _failure: str, ms: int) -> ProbeResult:
    state, age = ("unknown", None) if health is None else (health.host_state, health.host_age_s)
    return _timed(state == "fresh", ms, f"host_state={state} host_age_s={'null' if age is None else age}")


def host_state_of(result: ProbeResult | None) -> str | None:
    """The ``host_state`` in a ``host_snapshot`` probe's detail: None for no probe, ``unknown`` when the detail has none."""
    if result is None:
        return None
    found = _HOST_STATE.match(result.detail)
    return found.group(1) if found else "unknown"
