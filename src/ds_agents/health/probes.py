"""Health probes of the services DS Agents depends on (docs/contracts/M2a.md §10.5).

Contract:
- Synchronous (``httpx.Client``, ``TIMEOUT_S`` per request), so ``dsa doctor`` calls them directly and the orchestrator (M2b)
  runs them with ``asyncio.to_thread`` in a task of their own. Each returns a ``ProbeResult``; none raises for a failed probe.
- ``probe_noetrix``: ``GET /health`` of a provider of kind ``noetrix``. ``probe_argus``: ``GET {base}/``, any 2xx is ok (the
  console page; ARGUS's API needs a token). ``probe_provider``: ``GET {base_url}/models`` with the provider's key, for a provider
  that lists models (``openai_compatible`` with ``models_endpoint``); a 401 or 403 is "key rejected".
- ``detail`` never holds a key, a token, a URL or a response body: it is built from a status code, an exception type or a
  variable name, then passed through ``redact.scrub_text`` and cut to 200 characters.
- ``at`` is the host clock (UTC): the contract's one exception to database time, as a probe result is telemetry and the doctor
  probes without a database (§10.5).
"""
from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

import httpx

from ds_agents.engines import registry
from ds_agents.engines.noetrix_client import NoetrixClient, NoetrixError
from ds_agents.engines.schema import ProviderSpec
from ds_agents.payloads import ProbeResult
from ds_agents.redact import scrub_text

__all__ = ["ARGUS_DEFAULT_URL", "TIMEOUT_S", "argus_base_url", "probe_argus", "probe_noetrix", "probe_provider"]

TIMEOUT_S = 5.0
ARGUS_DEFAULT_URL = "http://127.0.0.1:8787"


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
