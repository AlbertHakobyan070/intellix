"""OpenAI-compatible driver (ported from ARGUS ``engines/llm_openai.py``).

One client per (provider, model), built with ``max_retries=0`` (the facade
owns every retry) and never with ``api_key=None`` (a keyless provider gets
the placeholder "none"). A request uses the provider's token parameter, sends
``temperature`` only when the model accepts it and ``response_format`` only
in JSON mode, and merges the engine's ``extra_body`` over the provider's.
From the raw response it keeps the served model, ``routed_via`` (header
``x-routed-via``, else body ``_routed_via`` / ``x_groq``), the finish reason,
token usage including reasoning tokens, and the rate-limit headers.

A response that is not a usable completion — an error object in the body
(often with HTTP 200), no choices, a body that is not a chat completion, or a
field of the wrong type (the SDK builds its models without validating) —
raises ``DriverError(kind="body")``. SDK exceptions become ``DriverError``
with ``kind`` timeout / connection / status.
"""
from __future__ import annotations

import threading
from typing import Any

import openai
from openai import OpenAI
from openai.types import CompletionUsage
from openai.types.chat import ChatCompletion, ChatCompletionMessage
from openai.types.chat.chat_completion import Choice
from openai.types.completion_usage import CompletionTokensDetails

from .. import registry
from ..schema import EngineSpec, ProviderSpec
from .base import DriverError, DriverResponse, usage

_KEPT_HEADERS = frozenset({"retry-after", "x-fallback-attempts", "x-request-id"})


def _body_error(provider: ProviderSpec, error: Any, headers: Any) -> DriverError:
    message, code = (error.get("message") or error, error.get("code")) if isinstance(error, dict) else (error, None)
    try:
        code = int(code) if code is not None else None
    except (TypeError, ValueError):     # a symbolic code ("rate_limit_exceeded") is not a status
        code = None
    return DriverError(f"provider {provider.name}: error in the response body: {message}", kind="body",
                       code=code, headers=headers)


def _typed(provider: ProviderSpec, field: str, value: Any, kind: type, empty: Any) -> Any:
    """A field the provider controls: of ``kind``, or None (→ ``empty``);
    any other type is a DriverError naming the shape."""
    if value is None:
        return empty
    if not isinstance(value, kind):
        raise DriverError(f"provider {provider.name}: unexpected {field} type {type(value).__name__}")
    return value


def _choice_message(provider: ProviderSpec, completion: ChatCompletion) -> tuple[Choice, ChatCompletionMessage]:
    choices = completion.choices
    if choices is not None and not isinstance(choices, list):
        raise DriverError(f"provider {provider.name}: unexpected choices type {type(choices).__name__}")
    if not choices:
        raise DriverError(f"provider {provider.name}: the response has no choices")
    choice = choices[0]
    if not isinstance(choice, Choice):
        raise DriverError(f"provider {provider.name}: unexpected choice type {type(choice).__name__}")
    if choice.message is None:
        raise DriverError(f"provider {provider.name}: the response has no message")
    if not isinstance(choice.message, ChatCompletionMessage):
        raise DriverError(f"provider {provider.name}: unexpected message type {type(choice.message).__name__}")
    return choice, choice.message


def _routed_via(headers, extra: dict) -> str:
    if headers.get("x-routed-via"):
        return headers["x-routed-via"]
    body = extra.get("_routed_via")
    if isinstance(body, str) and body:
        return body
    if isinstance(body, dict):
        parts = [str(body[k]) for k in ("platform", "model") if body.get(k)]
        if parts:
            return "/".join(parts)
    return "groq" if extra.get("x_groq") else ""


def _sdk_error(provider: ProviderSpec, e: openai.APIError) -> DriverError:
    if isinstance(e, openai.APITimeoutError):        # a subclass of APIConnectionError: test it first
        return DriverError(f"provider {provider.name}: timed out ({e})", kind="timeout")
    if isinstance(e, openai.APIConnectionError):
        return DriverError(f"provider {provider.name}: connection failed ({e})", kind="connection")
    if isinstance(e, openai.APIStatusError):
        return DriverError(f"provider {provider.name}: HTTP {e.status_code}: {e.message}", kind="status",
                           code=e.status_code, headers=e.response.headers)
    return DriverError(f"provider {provider.name}: {type(e).__name__}: {e}", kind="status")


class OpenAICompatDriver:
    def __init__(self) -> None:
        self._clients: dict[tuple[str, str], OpenAI] = {}
        self._lock = threading.Lock()

    def _client(self, engine: EngineSpec, provider: ProviderSpec) -> OpenAI:
        key = (provider.name, engine.model or "")
        with self._lock:
            client = self._clients.get(key)
            if client is None:
                client = OpenAI(base_url=registry.base_url(provider), api_key=registry.api_key(provider) or "none",
                                timeout=provider.timeout_s, max_retries=0, default_headers=provider.headers)
                self._clients[key] = client
        return client

    def complete(self, engine: EngineSpec, provider: ProviderSpec, messages: list[dict], *,
                 temperature: float | None, max_tokens: int | None, json_mode: bool) -> DriverResponse:
        if not engine.model:
            raise DriverError(f"provider {provider.name}: no model resolved for this engine", kind="config")
        kwargs: dict[str, Any] = {"model": engine.model, "messages": messages}
        if max_tokens is not None:
            kwargs[provider.token_param] = max_tokens
        accepts_temperature = (provider.supports_temperature if engine.supports_temperature is None
                               else engine.supports_temperature)
        if temperature is not None and accepts_temperature:
            kwargs["temperature"] = temperature
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        extra = {**provider.extra_body, **engine.extra_body}
        if extra:
            kwargs["extra_body"] = extra
        try:
            raw = self._client(engine, provider).chat.completions.with_raw_response.create(**kwargs)
        except openai.APIError as e:
            raise _sdk_error(provider, e) from e
        try:
            completion = raw.parse()
        except ValueError as e:           # a JSON content type whose body is not JSON
            raise DriverError(f"provider {provider.name}: the response body is not JSON ({e})",
                              headers=raw.headers) from e
        if not isinstance(completion, ChatCompletion):    # the SDK hands back a non-JSON body as text
            raise DriverError(f"provider {provider.name}: the response is not a chat completion: "
                              f"{str(completion)[:200]!r}", headers=raw.headers)
        error = (completion.model_extra or {}).get("error")
        if error:
            raise _body_error(provider, error, raw.headers)
        choice, message = _choice_message(provider, completion)
        u = _typed(provider, "usage", completion.usage, CompletionUsage, None)
        details = _typed(provider, "completion_tokens_details",
                         u.completion_tokens_details if u else None, CompletionTokensDetails, None)
        return DriverResponse(
            text=_typed(provider, "content", message.content, str, ""),       # None → "": still a length cut-off
            served_model=_typed(provider, "model", completion.model, str, ""),
            routed_via=_routed_via(raw.headers, completion.model_extra or {}),
            finish_reason=_typed(provider, "finish_reason", choice.finish_reason, str, ""),
            usage=usage(prompt=_typed(provider, "prompt_tokens", u.prompt_tokens if u else None, int, 0),
                        completion=_typed(provider, "completion_tokens", u.completion_tokens if u else None, int, 0),
                        reasoning=_typed(provider, "reasoning_tokens",
                                         details.reasoning_tokens if details else None, int, 0)),
            headers={k: v for k, v in raw.headers.items()
                     if k in _KEPT_HEADERS or k.startswith("x-ratelimit-")},
            raw=completion)
