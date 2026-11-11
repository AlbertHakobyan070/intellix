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
  (``{"type": "disabled"}`` is a 400); depth is ``EngineSpec.effort``.
- The reply: ``text`` is the joined ``text`` blocks; ``content`` carries every block as API JSON,
  verbatim and in position, a ``fallback`` block included (contract M3a section 7, M3a-D50); a
  non-empty ``input_transformations`` goes to ``extra``.
- On the stream path the driver reads the events too: a delta the SDK accumulator does not merge (a block type
  it does not know) is named in ``extra["stream_unmerged"]`` as ``{"index", "type"}`` per block, never with its
  text (M3a-D51).
- ``tools`` (ADR-0014) is sent as the ``tools`` kwarg only when given; ``tool_choice``, ``thinking`` and ``strict`` are
  never sent.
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
# (block type, delta type) pairs the SDK 1.17.0 stream accumulators merge into the snapshot; any other delta is
# dropped (M3a-D51). Plain: anthropic/lib/streaming/_messages.py:498-528 (isinstance TRACKS_TOOL_INPUT, line 458,
# is tool_use + server_tool_use). Beta: _beta_messages.py:523-561 (TRACKS_TOOL_INPUT, line 473, adds mcp_tool_use;
# compaction_delta is beta only). A test feeds every pair through the real accumulators.
_MERGED_PLAIN = frozenset({("text", "text_delta"), ("text", "citations_delta"),
                           ("tool_use", "input_json_delta"), ("server_tool_use", "input_json_delta"),
                           ("thinking", "thinking_delta"), ("thinking", "signature_delta")})
_MERGED_BETA = _MERGED_PLAIN | {("mcp_tool_use", "input_json_delta"), ("compaction", "compaction_delta")}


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
                max_tokens: int | None, tools: list[dict] | None = None) -> tuple[Any, dict, bool]:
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
        if tools:                       # ADR-0014: never tool_choice, thinking or strict
            kwargs["tools"] = tools
        if output_config:
            kwargs["output_config"] = output_config
        if betas:
            kwargs["betas"] = list(betas)
        if extra:
            kwargs["extra_body"] = extra
        return betas, kwargs, budget > STREAM_ABOVE

    def complete(self, engine: EngineSpec, provider: ProviderSpec, messages: list[dict], *,
                 temperature: float | None, max_tokens: int | None, json_mode: bool,
                 tools: list[dict] | None = None) -> DriverResponse:
        if not engine.model:
            raise DriverError(f"provider {provider.name}: no model resolved for this engine", kind="config")
        betas, kwargs, streams = self.request(engine, provider, messages, max_tokens=max_tokens, tools=tools)
        client = self._client(provider)
        api = client.beta.messages if betas else client.messages
        headers: Any = {}
        unmerged: list[dict] | None = None
        try:
            if streams:
                merged = _MERGED_BETA if betas else _MERGED_PLAIN
                marked: set[tuple[int, str]] = set()
                with api.stream(**kwargs) as stream:
                    for event in stream:        # MessageStream.__iter__ yields the events (_messages.py:73)
                        if event.type == "content_block_delta":
                            btype = stream.current_message_snapshot.content[event.index].type
                            if (btype, event.delta.type) not in merged:
                                marked.add((event.index, btype))
                    message = stream.get_final_message()
                unmerged = [{"index": i, "type": t} for i, t in sorted(marked)]
            else:
                raw = api.with_raw_response.create(**kwargs)
                headers = raw.headers
                message = raw.parse()
        except anthropic.APIError as e:
            raise _sdk_error(provider, e) from e
        return self._response(provider, engine, message, headers, unmerged)

    def _response(self, provider: ProviderSpec, engine: EngineSpec, message: Any, headers: Any,
                  unmerged: list[dict] | None = None) -> DriverResponse:
        stop = getattr(message, "stop_reason", None) or ""
        if stop == "refusal":
            details = getattr(message, "stop_details", None)
            category = getattr(details, "category", None)
            raise DriverError(f"provider {provider.name}: {engine.model} declined the request "
                              f"(refusal{f': {category}' if category else ''})", kind="refusal", headers=headers)
        blocks = getattr(message, "content", None)
        if not isinstance(blocks, list) or not all(isinstance(b, anthropic.BaseModel) for b in blocks):
            raise DriverError(f"provider {provider.name}: the response has no content list of blocks")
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
        if unmerged:
            extra["stream_unmerged"] = unmerged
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
            content=[b.to_dict(mode="json", warnings=False) for b in blocks])
