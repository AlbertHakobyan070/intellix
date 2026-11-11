"""The driver contract every provider kind implements.

A driver turns one request into one ``DriverResponse`` or raises
``DriverError``; it never retries (the facade owns every retry) and never
lets a provider SDK's own exception escape. ``DriverError.kind`` tells the
facade what happened, independent of the SDK:

- ``timeout``    — the request timed out (retried ``timeout_retry_max`` times);
- ``connection`` — no answer (transient);
- ``status``     — an HTTP status (``code``; 429 and 5xx are transient);
- ``body``       — an answer that is not a usable completion (an error object
                   in a 200 body, no choices, a mistyped field); transient only
                   when the error object carries a 429/5xx code;
- ``refusal``    — the model declined (Claude ``stop_reason == "refusal"``);
- ``config``     — the engine cannot be called as configured (no model).
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..schema import EngineSpec, ProviderSpec

KINDS = ("timeout", "connection", "status", "body", "refusal", "config")


class DriverError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "body", code: int | None = None, headers: Any = None):
        if kind not in KINDS:
            raise ValueError(f"unknown DriverError kind {kind!r}")
        super().__init__(message)
        self.kind = kind
        self.code = code
        self.headers = headers if headers is not None else {}

    @property
    def transient(self) -> bool:
        if self.kind == "connection":
            return True
        return self.code is not None and (self.code == 429 or self.code >= 500)


@dataclass
class DriverResponse:
    text: str
    served_model: str
    routed_via: str
    finish_reason: str     # normalised: "stop" | "length" | "tool_use" | "pause" | provider value
    usage: dict            # prompt_tokens, completion_tokens, reasoning_tokens, cache_read_tokens, cache_write_tokens
    headers: dict          # retry-after, rate-limit headers, request ids
    raw: Any
    extra: dict = field(default_factory=dict)   # provider-specific facts worth recording (sources, request id)
    content: list[dict] | None = None   # the API's content blocks, JSON-safe and in API order; None for drivers without blocks


class Driver(Protocol):
    def complete(self, engine: EngineSpec, provider: ProviderSpec, messages: list[dict], *,
                 temperature: float | None, max_tokens: int | None, json_mode: bool) -> DriverResponse: ...


_ROLE_OF = {"system": "system", "human": "user", "user": "user", "ai": "assistant", "assistant": "assistant"}


def _is_tool_result_list(content: list) -> bool:
    """One or more ``tool_result`` blocks, optionally followed by ``text`` blocks (ADR-0014)."""
    i = 0
    while i < len(content) and isinstance(content[i], dict) and content[i].get("type") == "tool_result":
        b = content[i]
        if not isinstance(b.get("tool_use_id"), str) or not isinstance(b.get("content"), str):
            return False
        if "is_error" in b and not isinstance(b["is_error"], bool):
            return False
        i += 1
    return i > 0 and all(isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
                         for b in content[i:])


def normalize_messages(messages: Iterable[Any]) -> list[dict]:
    """``[{"role": "system"|"user"|"assistant", "content": str}]`` from dicts
    or LangChain-style message objects (``.type`` / ``.content``). An ``assistant`` message may carry ``content`` as a list of
    content blocks (a replayed Claude turn, M3b section 7): it is returned unchanged, exempt from NFC and the scrubber, since
    it was scrubbed once, at the journal. A ``user`` message may carry a list of ``tool_result`` blocks optionally followed by
    ``text`` blocks (ADR-0014), passed on as is. Any other role with a non-``str`` content raises ``ValueError``."""
    out = []
    for m in messages:
        if isinstance(m, dict):
            role, content = m.get("role"), m.get("content")
        else:
            role, content = getattr(m, "type", None), getattr(m, "content", None)
        mapped = _ROLE_OF.get(str(role))
        if mapped is None:
            raise ValueError(f"unsupported message role {role!r}")
        if mapped == "assistant" and isinstance(content, list) and all(isinstance(b, dict) for b in content):
            out.append({"role": mapped, "content": content})
            continue
        if mapped == "user" and isinstance(content, list) and _is_tool_result_list(content):
            out.append({"role": mapped, "content": content})
            continue
        if not isinstance(content, str):
            raise ValueError(f"message content must be a str (got {type(content).__name__}; an assistant message may be a "
                             "list of content blocks, a user message a list of tool_result blocks then text blocks)")
        out.append({"role": mapped, "content": content})
    return out


def usage(prompt: int = 0, completion: int = 0, reasoning: int = 0, cache_read: int = 0, cache_write: int = 0) -> dict:
    return {"prompt_tokens": int(prompt or 0), "completion_tokens": int(completion or 0),
            "reasoning_tokens": int(reasoning or 0), "cache_read_tokens": int(cache_read or 0),
            "cache_write_tokens": int(cache_write or 0)}
