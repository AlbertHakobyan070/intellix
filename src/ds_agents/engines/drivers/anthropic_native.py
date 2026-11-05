"""Native Claude driver: the official ``anthropic`` SDK (Messages API).

ARGUS reached Claude through Anthropic's OpenAI-compatible layer ("positioned
for testing and comparison"); DS Agents uses the native API instead, so
Claude-only features work: ``output_config.effort``, prompt caching
(``cache_control``), server-side refusal ``fallbacks`` (beta), usage with
cache-read/write and thinking tokens, ``stop_details`` on a refusal.

Rules (from the Claude API reference, cached 2026-10-06):
- ``temperature`` is never sent: from API version 2026-10-21 the Messages API
  rejects sampling parameters on every model, and Opus 5.5 / Sonnet 5.5 /
  Fable 5.1 already do.
- Thinking is not configured here: Opus 5.5 and Fable 5.1 always think
  (``{"type": "disabled"}`` is a 400); depth is ``EngineSpec.effort``. Only
  ``text`` blocks make the reply; thinking blocks are ignored.
- JSON mode has no schema-free Messages-API switch; JSON roles rely on the
  facade's validate hook and its one "reply with only the JSON" nudge.
- System messages become the top-level ``system`` string; the first remaining
  message must be from the user.
- Budgets above ``STREAM_ABOVE`` stream and collect the final message, so a
  long reply never hits the SDK's HTTP timeout.
- ``extra_body["betas"]`` routes the call through ``client.beta.messages``
  with those betas; every other ``extra_body`` field goes into the request
  body (e.g. ``"fallbacks": "default"``, ``"cache_control"``).
- One client per (provider, base URL) with ``max_retries=0``: the facade owns
  every retry.
"""
from __future__ import annotations

import threading
from typing import Any

import anthropic

from .. import registry
from ..schema import EngineSpec, ProviderSpec
from .base import DriverError, DriverResponse, usage

DEFAULT_MAX_TOKENS = 16000          # non-streaming default when nothing sets a budget
STREAM_ABOVE = 16000                # larger budgets stream (avoids HTTP timeouts on long replies)
_FINISH = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length",
           "model_context_window_exceeded": "length", "tool_use": "tool_use", "pause_turn": "pause"}
_KEPT_PREFIXES = ("anthropic-ratelimit-",)
_KEPT_HEADERS = frozenset({"retry-after", "request-id"})


def split_system(provider: ProviderSpec, messages: list[dict]) -> tuple[str, list[dict]]:
    """System messages → one top-level system string (in order); the rest stay."""
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    rest = [m for m in messages if m["role"] != "system"]
    if not rest or rest[0]["role"] != "user":
        raise DriverError(f"provider {provider.name}: the first non-system message must be from the user",
                          kind="config")
    return system, rest


def _sdk_error(provider: ProviderSpec, e: anthropic.APIError) -> DriverError:
    if isinstance(e, anthropic.APITimeoutError):     # a subclass of APIConnectionError: test it first
        return DriverError(f"provider {provider.name}: timed out ({e})", kind="timeout")
    if isinstance(e, anthropic.APIConnectionError):
        return DriverError(f"provider {provider.name}: connection failed ({e})", kind="connection")
    if isinstance(e, anthropic.APIStatusError):      # 429 rate limit, 529 overloaded, 5xx → transient
        return DriverError(f"provider {provider.name}: HTTP {e.status_code}: {e.message}", kind="status",
                           code=e.status_code, headers=e.response.headers)
    return DriverError(f"provider {provider.name}: {type(e).__name__}: {e}", kind="status")


def _kept(headers: Any) -> dict:
    if not headers:
        return {}
    return {k: v for k, v in headers.items() if k in _KEPT_HEADERS or k.startswith(_KEPT_PREFIXES)}


_DROPPED_BEFORE_FALLBACK = frozenset({"thinking", "redacted_thinking", "connector_text", "tool_use"})


def _echo(blocks: list[dict]) -> list[dict]:
    """The fallback echo rule: before the last ``fallback`` block, drop the declined model's thinking,
    ``connector_text``, client ``tool_use`` and any ``server_tool_use`` whose result is not also before it."""
    last = max((i for i, b in enumerate(blocks) if b.get("type") == "fallback"), default=None)
    if last is None:
        return blocks
    answered = {b["tool_use_id"] for b in blocks[:last] if "tool_use_id" in b}
    return [b for i, b in enumerate(blocks)
            if i >= last or not (b.get("type") in _DROPPED_BEFORE_FALLBACK
                                 or (b.get("type") == "server_tool_use" and b.get("id") not in answered))]


class AnthropicDriver:
    def __init__(self) -> None:
        self._clients: dict[tuple[str, str], anthropic.Anthropic] = {}
        self._lock = threading.Lock()

    def _client(self, provider: ProviderSpec) -> anthropic.Anthropic:
        url = registry.base_url(provider)
        key = (provider.name, url)
        with self._lock:
            client = self._clients.get(key)
            if client is None:
                client = anthropic.Anthropic(api_key=registry.api_key(provider), base_url=url,
                                             timeout=provider.timeout_s, max_retries=0,
                                             default_headers=provider.headers or None)
                self._clients[key] = client
        return client

    def request(self, engine: EngineSpec, provider: ProviderSpec, messages: list[dict], *,
                max_tokens: int | None) -> tuple[Any, dict, bool]:
        """The request kwargs, the API namespace's beta list, and whether it streams."""
        system, msgs = split_system(provider, messages)
        budget = max_tokens or engine.max_tokens or provider.default_max_tokens or DEFAULT_MAX_TOKENS
        extra = {**provider.extra_body, **engine.extra_body}
        betas = extra.pop("betas", None)
        output_config = dict(extra.pop("output_config", None) or {})
        if engine.effort:
            output_config["effort"] = engine.effort
        kwargs: dict[str, Any] = {"model": engine.model, "max_tokens": budget, "messages": msgs}
        if system:
            kwargs["system"] = system
        if output_config:
            kwargs["output_config"] = output_config
        if betas:
            kwargs["betas"] = list(betas)
        if extra:
            kwargs["extra_body"] = extra
        return betas, kwargs, budget > STREAM_ABOVE

    def complete(self, engine: EngineSpec, provider: ProviderSpec, messages: list[dict], *,
                 temperature: float | None, max_tokens: int | None, json_mode: bool) -> DriverResponse:
        if not engine.model:
            raise DriverError(f"provider {provider.name}: no model resolved for this engine", kind="config")
        betas, kwargs, streams = self.request(engine, provider, messages, max_tokens=max_tokens)
        client = self._client(provider)
        api = client.beta.messages if betas else client.messages
        headers: Any = {}
        try:
            if streams:
                with api.stream(**kwargs) as stream:
                    message = stream.get_final_message()
            else:
                raw = api.with_raw_response.create(**kwargs)
                headers = raw.headers
                message = raw.parse()
        except anthropic.APIError as e:
            raise _sdk_error(provider, e) from e
        return self._response(provider, engine, message, headers)

    def _response(self, provider: ProviderSpec, engine: EngineSpec, message: Any, headers: Any) -> DriverResponse:
        stop = getattr(message, "stop_reason", None) or ""
        if stop == "refusal":
            details = getattr(message, "stop_details", None)
            category = getattr(details, "category", None)
            raise DriverError(f"provider {provider.name}: {engine.model} declined the request "
                              f"(refusal{f': {category}' if category else ''})", kind="refusal", headers=headers)
        blocks = getattr(message, "content", None)
        if not isinstance(blocks, list):
            raise DriverError(f"provider {provider.name}: the response has no content list")
        text = "".join(b.text for b in blocks
                       if getattr(b, "type", None) == "text" and isinstance(getattr(b, "text", None), str))
        u = getattr(message, "usage", None)
        details = getattr(u, "output_tokens_details", None)
        switches = [f"{getattr(getattr(b, 'from_', None), 'model', '?')}->{getattr(getattr(b, 'to', None), 'model', '?')}"
                    for b in blocks if getattr(b, "type", None) == "fallback"]
        extra: dict = {}
        if switches:
            extra["fallback_switches"] = switches
        transformed = message.to_dict(mode="json", warnings=False).get("input_transformations")
        if transformed:
            extra["input_transformations"] = transformed
        request_id = (headers.get("request-id") if headers else None) or getattr(message, "_request_id", None)
        if request_id:
            extra["request_id"] = request_id
        served = getattr(message, "model", None)
        return DriverResponse(
            text=text,
            served_model=served if isinstance(served, str) else "",
            routed_via="anthropic" + (f"/fallback:{switches[-1]}" if switches else ""),
            finish_reason=_FINISH.get(stop, stop),
            usage=usage(prompt=getattr(u, "input_tokens", 0) or 0,
                        completion=getattr(u, "output_tokens", 0) or 0,
                        reasoning=getattr(details, "thinking_tokens", 0) or 0,
                        cache_read=getattr(u, "cache_read_input_tokens", 0) or 0,
                        cache_write=getattr(u, "cache_creation_input_tokens", 0) or 0),
            headers=_kept(headers),
            raw=message,
            extra=extra,
            content=_echo([b.to_dict(mode="json", warnings=False) for b in blocks]))
