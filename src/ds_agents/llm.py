"""LLM facade: ``complete()`` / ``acomplete()``, ``CallRecord``,
``strip_reasoning()`` — ported from ARGUS ``llm.py`` (v4 spec §2.3).

Every call names a role; its binding (primary, fallbacks, failure policy,
optional Noetrix grounding) comes from an ``EnginesSnapshot``. The driver is
chosen by the provider's ``kind`` (OpenAI-compatible, native Claude, Noetrix).

On each engine: connection errors, 5xx and 429 (also as the code of an error
object in a 200 body) get up to three tries with backoff, honouring
``Retry-After`` up to the provider's ``retry_after_cap_s``; a 429 then keeps
waiting (≤ 30 s a step) while the provider's ``quota_wait_s`` lasts; a timeout
is retried at most ``timeout_retry_max`` times; any other error (a refusal
included) fails that engine (SDKs never retry: ``max_retries=0``). Then tagged
reasoning blocks are stripped; a JSON role cut off at the token limit gets one
retry with double the budget (cap ``_TRUNCATION_CAP``); a reply the
``validate`` hook rejects gets one retry with "Reply with only the JSON
object." (JSON role) or "Reply with only the complete markdown text."
(markdown role), named in ``LLMResult.nudge``. Then the next fallback, then the binding's ``on_exhausted``:
``raise`` → ``EngineError``, ``skip_item`` → ``EngineSkipped``, ``degrade`` →
``EngineDegraded``, each with "role <id>: every engine failed after <n>
attempts (last: …)" — unless every engine ended on a 429: then
``QuotaExhausted`` whatever the policy (the run pauses), and each such
provider is latched out for ``_QUOTA_LATCH_S``.

Every attempt is a ``CallRecord`` (requested vs served model, routing, tokens
incl. cache and reasoning, priced USD, retry reason, grounding outcome);
``observer`` receives each one as it is recorded (the run's event log).
Recorded and logged errors never contain a provider's key.

Native tool carriage (ADR-0014): ``tools=`` declares Messages-API tools. An engine whose provider is not ``anthropic`` is
refused before any request (a recorded, failed attempt). A reply with ``tool_use`` blocks is handed to ``validate`` (and
returned as ``LLMResult.text``) as the canonical ``{"tool_calls": [{"name", "input"}, ...]}`` JSON, without
``strip_reasoning``/``strip_fence``; a reply without them takes the text path. The one nudge is ``_TOOL_NUDGE``.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from .engines import registry
from .engines.drivers import AnthropicDriver, DriverError, NoetrixDriver, OpenAICompatDriver, normalize_messages
from .engines.grounding import GroundingUnavailable, ground
from .engines.registry import EngineConfigError  # noqa: F401  (re-export: llm.EngineConfigError)
from .engines.roles import DEGRADABLE_ROLES, JSON_ROLES, ROLES
from .engines.schema import DataPolicy, EngineSpec, EnginesSnapshot, ProviderSpec, ResolvedBinding

logger = logging.getLogger("ds_agents.llm")


@dataclass
class CallRecord:
    """One attempt's provenance; ``model_dump()`` is the flat dict a run
    appends to its ``model_calls`` and its event log."""
    role: str
    tier: str
    profile: str
    provider: str
    requested_model: str
    served_model: str
    routed_via: str
    attempt: int = 1
    fallback_rank: int = 0
    ok: bool = True
    error: str = ""
    latency_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    usd: float = 0.0
    finish_reason: str = ""
    json_mode: bool = False
    retry_reason: str = ""          # "transient" | "timeout" | "retry_after" | "quota_wait" | "truncated" | "unparseable"
    item: str = ""
    run_id: str = ""
    step_id: str = ""
    started_at: str = ""            # UTC ISO time the attempt was sent
    extra: dict = field(default_factory=dict)

    def model_dump(self) -> dict:
        return dataclasses.asdict(self)


NOT_VALIDATED = object()            # LLMResult.parsed when no validate() was given


@dataclass
class LLMResult:
    text: str
    parsed: Any
    record: CallRecord              # the attempt that succeeded
    records: list[CallRecord]       # every attempt, failed fallbacks included
    grounding: dict | None = None   # what the grounding step did, if the binding has one
    content: list[dict] | None = None   # the successful attempt's content blocks (Claude), JSON-safe; None for other drivers
    stream_unmerged: bool = False       # the driver could not merge a streamed block (M3b-D10): the turn is not replayable
    nudge: str | None = None            # the user message the validate retry appended to the request that gave this reply: a
    #                                     replayed history carries it before the reply, as a thinking block is bound to the
    #                                     exact prefix it was produced under (Anthropic's preserved-thinking check, L-170)


class EngineError(RuntimeError):
    """Every engine of a role failed (``on_exhausted == "raise"``)."""

    def __init__(self, message: str, *, role: str, attempts: list[CallRecord]):
        super().__init__(message)
        self.role = role
        self.attempts = attempts


class EngineSkipped(EngineError):
    """``on_exhausted == "skip_item"``: caught only by per-item call sites."""


class EngineDegraded(EngineError):
    """``on_exhausted == "degrade"``: caught only by the owning step, which
    applies exactly ``degradation``."""

    def __init__(self, message: str, *, role: str, attempts: list[CallRecord], degradation: str):
        super().__init__(message, role=role, attempts=attempts)
        self.degradation = degradation


class QuotaExhausted(EngineError):
    """Every engine of a role ended on a 429: caught only by the run driver,
    which pauses the run at the step."""


_REASONING_BLOCK = re.compile(r"<(think|thinking|reasoning|analysis)>.*?</\1>", re.IGNORECASE | re.DOTALL)


def strip_reasoning(text: str) -> str:
    """Remove tagged ``<think>``/``<thinking>``/``<reasoning>``/``<analysis>``
    blocks, nothing else (untagged reasoning is the validate hook's job)."""
    return _REASONING_BLOCK.sub("", text or "").strip()


_WHOLE_FENCE = re.compile(r"\A```[a-zA-Z]*\s*(.*?)\s*```\Z", re.DOTALL)


def strip_fence(text: str) -> str:
    """A JSON role's reply wrapped whole in one code fence, unwrapped; anything else unchanged (Claude has no JSON mode, L-62)."""
    match = _WHOLE_FENCE.match(text)
    return match.group(1) if match else text


_PLANNING_LINE = re.compile(
    r"(?:okay|ok|alright|hmm|so)\b[,.!]?\s+(?:let(?:'|’)?s|let me|i\b|we\b|the user|first|now)"
    r"|let(?:'|’)?s (?:tackle|extract|start by|begin by|see|check|think|look closer|re-?evaluate)"
    r"|let me\b|i need to\b|i should\b|i must\b|we need\b|we must\b"
    r"|the user (?:wants|asks|is asking|has asked|provided|requested)\b", re.IGNORECASE)
_REASONING_OPEN = re.compile(r"\s*<(?:think|thinking|reasoning|analysis)>", re.IGNORECASE)
# Markdown roles whose caller handles a preamble itself.
_OWN_PREAMBLE_ROLES: frozenset[str] = frozenset()


def reject_reasoning(text: str) -> None:
    """Raise ValueError when a markdown reply is a reasoning trace: its first
    line opens like one, or three of its lines do (prompt-agnostic heuristic)."""
    if _REASONING_OPEN.match(text):
        raise ValueError(f"unclosed reasoning block in the reply: {text.strip()[:120]!r}")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    hits = [ln for ln in lines if _PLANNING_LINE.match(ln)]
    if hits and (hits[0] is lines[0] or len(hits) >= 3):
        raise ValueError(f"untagged reasoning trace in the reply: {hits[0][:120]!r}")


_TRANSIENT_TRIES = 3
_QUOTA_STEP_S = 30.0
_QUOTA_LATCH_S = 60.0
_quota_out: dict[str, float] = {}   # provider name -> time.monotonic() its latch ends
_TRUNCATION_CAP = 8192
_NUDGE = "Reply with only the JSON object."
_MD_NUDGE = "Reply with only the complete markdown text."
_TOOL_NUDGE = "Reply by calling the declared tools; to finish, call submit."
_DRIVERS: dict[str, Any] = {"openai_compatible": OpenAICompatDriver(), "anthropic": AnthropicDriver(),
                            "noetrix": NoetrixDriver()}
_sleep = time.sleep
_NO_TRAINING_POLICIES = ("redacted",)  # L-50: these never reach a provider that trains on prompts
_CLOUD_SUFFIXES = (":cloud", "-cloud")      # a model id that a local server forwards to a cloud (L-34)


def driver_for(provider: ProviderSpec) -> Any:
    return _DRIVERS[provider.kind]


class _RateLimiter:
    """``ProviderSpec.rpm_limit``: at most that many requests per provider in
    any 60 s window; thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sent: dict[str, deque] = {}

    def wait(self, provider: ProviderSpec) -> None:
        if not provider.rpm_limit:
            return
        while True:
            with self._lock:
                sent = self._sent.setdefault(provider.name, deque())
                now = time.monotonic()
                while sent and now - sent[0] >= 60.0:
                    sent.popleft()
                if len(sent) < provider.rpm_limit:
                    sent.append(now)
                    return
                delay = 60.0 - (now - sent[0])
            _sleep(delay)


_limiter = _RateLimiter()


def price(provider: str, model: str, usage: dict) -> float:
    """USD for one attempt from the engines file's dated prices (0.0 when the
    model has no price — free proxies and local servers)."""
    p = registry.price_for(provider, model)
    if p is None:
        return 0.0
    cache_read = p.cache_read_per_mtok if p.cache_read_per_mtok is not None else p.input_per_mtok * 0.1
    cache_write = p.cache_write_per_mtok if p.cache_write_per_mtok is not None else p.input_per_mtok * 1.25
    return round((usage.get("prompt_tokens", 0) * p.input_per_mtok
                  + usage.get("completion_tokens", 0) * p.output_per_mtok
                  + usage.get("cache_read_tokens", 0) * cache_read
                  + usage.get("cache_write_tokens", 0) * cache_write) / 1_000_000, 8)


def complete(role: str, messages: Iterable[Any], *, engines: EnginesSnapshot,
             max_tokens: int | None = None, temperature: float | None = None,
             json_mode: bool | None = None, expect_json: bool | None = None,
             validate: Callable[[str], Any] | None = None, item: str = "",
             run_id: str = "", step_id: str = "", grounding_query: str | None = None,
             sub_questions: list[str] | None = None, data_policy: DataPolicy, strict: bool = False,
             observer: Callable[[CallRecord], None] | None = None, skip_grounding: bool = False,
             tools: list[dict] | None = None) -> LLMResult:
    """Whatever a provider answers, this raises only ``EngineError`` (or its
    subclasses, by policy), never a provider's own exception; ``ValueError``
    only for an unknown or unbound role, malformed messages or an unknown data
    policy; and ``GroundingUnavailable`` when a ``required`` grounding step fails.

    ``strict`` is the project's L-50 setting beside ``data_policy`` (not a fourth value): like ``redacted`` it refuses
    a provider that trains on prompts, a recorded attempt, and a grounding provider that does.

    ``data_policy`` is the project's (docs/TRD.md §Data policy): under
    ``local_only`` every engine whose provider is not ``locality: local`` is
    refused before any request (a recorded, failed attempt), so the call can
    only be served by a local fallback. ``redacted`` and ``cloud_ok`` allow
    cloud engines; redaction itself happens upstream, where data enters a prompt. It has no default: a caller that does not
    name the policy gets a ``TypeError`` (L-34). The policy is checked before grounding: under ``local_only`` a grounding
    provider that is not ``locality: local`` is refused whatever its ``required`` (a required one raises
    ``GroundingUnavailable``). ``skip_grounding`` skips the step (a step runtime that grounded once, durably, at the start of
    its conversation). ``tools`` (ADR-0014) declares native tools; see the module docstring."""
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}")
    if data_policy not in ("cloud_ok", "redacted", "local_only"):
        raise ValueError(f"unknown data policy {data_policy!r}")
    binding = engines.roles.get(role)
    if binding is None:
        raise ValueError(f"role {role} is not bound in the engines snapshot (profile {engines.profile})")
    msgs = normalize_messages(messages)
    grounding_info = None
    if binding.grounding is not None and not skip_grounding:
        refusal = grounding_refusal(binding.grounding.provider, data_policy, strict=strict)
        if refusal is not None:                     # the policy first, before any request to Noetrix
            if binding.grounding.required:
                raise GroundingUnavailable(refusal)
            grounding_info = {"status": "unavailable", "error": refusal}
        else:
            try:
                msgs, grounding_info = ground(msgs, binding.grounding, data_policy=data_policy, query=grounding_query,
                                              sub_questions=sub_questions)
            except GroundingUnavailable:
                raise
            except EngineConfigError as e:             # an unknown or misconfigured noetrix provider
                if binding.grounding.required:
                    raise GroundingUnavailable(str(e)) from e
                grounding_info = {"status": "unavailable", "error": str(e)[:300]}
    if expect_json is None:
        expect_json = role in JSON_ROLES
    records: list[CallRecord] = []
    out_of_quota: list[int] = []
    chain = [binding.primary, *binding.fallbacks]
    ctx = _Ctx(role=role, binding=binding, profile=engines.profile, records=records, out_of_quota=out_of_quota,
               item=item, run_id=run_id, step_id=step_id, grounding=grounding_info, observer=observer,
               data_policy=data_policy, strict=strict, tools=tools)
    for rank, engine in enumerate(chain):
        result = _on_engine(ctx, engine, rank, msgs, temperature=temperature, max_tokens=max_tokens,
                            json_mode=json_mode, expect_json=expect_json, validate=validate)
        if result is not None:
            result.grounding = grounding_info
            return result
    n = len(records)
    attempts = f"{n} attempt{'s' if n != 1 else ''} (last: {records[-1].error})"
    if len(out_of_quota) == len(chain):
        msg = f"role {role}: every engine is out of quota after {attempts}"
        logger.warning("llm %s", msg)
        raise QuotaExhausted(msg, role=role, attempts=records)
    msg = f"role {role}: every engine failed after {attempts}"
    logger.warning("llm %s", msg)
    if binding.on_exhausted == "skip_item":
        raise EngineSkipped(msg, role=role, attempts=records)
    if binding.on_exhausted == "degrade":
        raise EngineDegraded(msg, role=role, attempts=records, degradation=DEGRADABLE_ROLES[role])
    raise EngineError(msg, role=role, attempts=records)


async def acomplete(role: str, messages: Iterable[Any], *, data_policy: DataPolicy, strict: bool = False,
                    **kwargs: Any) -> LLMResult:
    """``complete`` in a worker thread, for async graph nodes and handlers; ``data_policy`` is required, as there."""
    msgs = list(messages)
    return await asyncio.to_thread(lambda: complete(role, msgs, data_policy=data_policy, strict=strict, **kwargs))


@dataclass
class _Ctx:
    role: str
    binding: ResolvedBinding
    profile: str
    records: list[CallRecord]
    out_of_quota: list[int]
    item: str
    run_id: str
    step_id: str
    grounding: dict | None
    observer: Callable[[CallRecord], None] | None
    data_policy: str = "cloud_ok"
    strict: bool = False
    tools: list[dict] | None = None


def _on_engine(ctx: _Ctx, engine: EngineSpec, rank: int, messages: list[dict], *,
               temperature: float | None, max_tokens: int | None, json_mode: bool | None,
               expect_json: bool, validate: Callable[[str], Any] | None) -> LLMResult | None:
    """Every attempt on one engine: its LLMResult, or None when it failed
    (``rank`` appended to ``out_of_quota`` when it ended on a 429)."""
    started = [_now()]

    def record(**kw) -> CallRecord:
        rec = CallRecord(**{"role": ctx.role, "tier": ctx.binding.tier, "profile": ctx.profile,
                            "provider": engine.provider, "requested_model": engine.model or "",
                            "served_model": "", "routed_via": "", "fallback_rank": rank,
                            "item": ctx.item, "run_id": ctx.run_id, "step_id": ctx.step_id,
                            "started_at": started[0], **kw})
        if ctx.grounding is not None:
            rec.extra = {**rec.extra, "grounding": {k: v for k, v in ctx.grounding.items() if k != "labels"}}
        ctx.records.append(rec)
        return rec

    def emit(rec: CallRecord) -> None:
        if ctx.observer is not None:
            try:
                ctx.observer(rec)
            except Exception:                        # an observer must never break a call
                logger.exception("llm observer failed")

    try:
        provider = registry.provider(engine.provider)
    except EngineConfigError as e:
        emit(record(ok=False, error=str(e)))
        return None
    if ctx.data_policy == "local_only" and provider.locality != "local":
        emit(record(ok=False, error=f"refused by data policy local_only: provider {provider.name} is "
                                    f"{provider.locality}"))
        return None
    if ctx.data_policy == "local_only" and (engine.model or "").endswith(_CLOUD_SUFFIXES):
        emit(record(ok=False, error=f"refused by data policy local_only: model {engine.model} on provider {provider.name} "
                                    "runs in the cloud"))
        return None
    if (ctx.strict or ctx.data_policy in _NO_TRAINING_POLICIES) and provider.trains_on_prompts:
        cause = "strict" if ctx.strict else ctx.data_policy
        emit(record(ok=False, error=f"refused by data policy {cause}: provider {provider.name} trains on prompts"))
        return None
    if ctx.tools and provider.kind != "anthropic":   # structural capability, not the live native_tools flag (ADR-0014)
        emit(record(ok=False, error=f"refused: native tool carriage needs an anthropic provider: provider {provider.name}"))
        return None
    if provider.kind != "anthropic":                 # only Claude takes the content blocks of a replayed turn (M3b section 7)
        messages = [_text_projection(m) for m in messages]
    latched = _quota_out.get(provider.name, 0.0) - time.monotonic()
    if latched > 0:
        emit(record(ok=False, error=f"provider {provider.name} is out of quota (latched for {latched:.0f} s more)"))
        ctx.out_of_quota.append(rank)
        return None
    if json_mode is None:
        json_mode = (engine.json_mode if engine.json_mode is not None
                     else ctx.role in JSON_ROLES and provider.supports_json_mode)
    temperature = temperature if temperature is not None else engine.temperature
    budget = max_tokens if max_tokens is not None else engine.max_tokens
    if budget is not None and provider.min_max_tokens:
        budget = max(budget, provider.min_max_tokens)
    drv = driver_for(provider)
    msgs = list(messages)
    attempt = transient = timeouts = 0
    quota_waited = 0.0
    reason = ""
    truncated = nudged = False
    nudge: str | None = None
    while True:
        attempt += 1
        _limiter.wait(provider)
        started[0] = _now()
        t0 = time.monotonic()
        try:
            extra_kw = {"tools": ctx.tools} if ctx.tools else {}        # only the native driver takes it
            resp = drv.complete(engine, provider, msgs, temperature=temperature, max_tokens=budget,
                                json_mode=json_mode, **extra_kw)
            if not isinstance(resp.text, str):     # any driver: strip_reasoning and validate only see text
                raise DriverError(f"provider {provider.name}: unexpected content type {type(resp.text).__name__}")
        except (DriverError, EngineConfigError) as e:
            error = _redact(f"{type(e).__name__}: {e}", provider)
            emit(record(attempt=attempt, ok=False, error=error[:300], latency_ms=_ms(t0), json_mode=json_mode,
                        retry_reason=reason))
            logger.warning("llm %s %s/%s attempt %d failed: %s", ctx.role, engine.provider, engine.model,
                           attempt, error)
            if isinstance(e, EngineConfigError):
                return None
            if e.kind == "timeout":
                if timeouts < provider.timeout_retry_max:
                    timeouts += 1
                    reason = "timeout"
                    continue
                return None
            if not e.transient:
                return None
            wait = _retry_after(e, provider)
            if transient < _TRANSIENT_TRIES - 1:
                transient += 1
                reason = "transient" if wait is None else "retry_after"
                _sleep(min(8.0, 2.0 ** (transient - 1)) if wait is None else wait)
                continue
            if e.code == 429 and quota_waited < provider.quota_wait_s:   # an exhausted quota refills by waiting
                step = min(_QUOTA_STEP_S if wait is None else wait, provider.quota_wait_s - quota_waited)
                quota_waited += step
                reason = "quota_wait"
                _sleep(step)
                continue
            if e.code == 429:
                _quota_out[provider.name] = time.monotonic() + _QUOTA_LATCH_S
                ctx.out_of_quota.append(rank)
            return None
        served = resp.served_model or engine.model or ""
        rec = record(attempt=attempt, latency_ms=_ms(t0), json_mode=json_mode, retry_reason=reason,
                     served_model=resp.served_model, routed_via=resp.routed_via,
                     prompt_tokens=resp.usage.get("prompt_tokens", 0),
                     completion_tokens=resp.usage.get("completion_tokens", 0),
                     reasoning_tokens=resp.usage.get("reasoning_tokens", 0),
                     cache_read_tokens=resp.usage.get("cache_read_tokens", 0),
                     cache_write_tokens=resp.usage.get("cache_write_tokens", 0),
                     usd=price(provider.name, served, resp.usage),
                     finish_reason=resp.finish_reason,
                     extra={k: v for k, v in {"headers": dict(resp.headers) if resp.headers else None,
                                              **resp.extra}.items() if v})
        calls = [b for b in (resp.content or []) if b.get("type") == "tool_use"] if ctx.tools else []
        if calls:                       # canonical form of the tool_use blocks; the strip_* regexes could rewrite code in input
            text = json.dumps({"tool_calls": [{"name": b["name"], "input": b["input"]} for b in calls]},
                              sort_keys=True, ensure_ascii=False)
        else:
            text = strip_reasoning(resp.text)
            if expect_json:
                text = strip_fence(text)
        if (expect_json and resp.finish_reason == "length" and ctx.binding.retry_on_truncation
                and not truncated and (budget is None or budget < _TRUNCATION_CAP)):
            rec.ok, rec.error = False, "truncated (finish_reason=length)"
            emit(rec)
            truncated, reason = True, "truncated"
            budget = _TRUNCATION_CAP if budget is None else min(budget * 2, _TRUNCATION_CAP)
            continue
        try:
            if not expect_json and ctx.role not in _OWN_PREAMBLE_ROLES:   # a reasoning trace is never the answer
                reject_reasoning(text)
            if calls and resp.finish_reason == "length":   # a cut-off tool_use input never runs as a complete call
                raise ValueError("truncated tool_use (finish_reason=length)")
            parsed = NOT_VALIDATED if validate is None else validate(text)
        except Exception as e:   # the hook rejecting a reply is an outcome: recorded, retried, then on_exhausted
            rec.ok, rec.error = False, f"unparseable: {type(e).__name__}: {e}"[:300]
            emit(rec)
            if nudged:
                return None
            nudged, reason = True, "unparseable"
            nudge = _TOOL_NUDGE if ctx.tools else _NUDGE if expect_json else _MD_NUDGE
            msgs = [*messages, {"role": "user", "content": nudge}]
            continue
        emit(rec)
        return LLMResult(text=text, parsed=parsed, record=rec, records=list(ctx.records), content=resp.content,
                         stream_unmerged=bool(resp.extra.get("stream_unmerged")), nudge=nudge)


def grounding_refusal(provider_name: str, data_policy: str, strict: bool = False) -> str | None:
    """Why ``data_policy`` refuses grounding through ``provider_name``, else None. An unconfigured provider counts as cloud."""
    if data_policy == "cloud_ok" and not strict:
        return None
    try:
        prov = registry.provider(provider_name)
        locality, trains = prov.locality, prov.trains_on_prompts
    except EngineConfigError:
        locality, trains = "cloud", False
    if data_policy == "local_only":
        if locality == "local":
            return None
        return f"refused by data policy local_only: grounding provider {provider_name} is {locality}"
    if trains:
        cause = "strict" if strict else data_policy
        return f"refused by data policy {cause}: grounding provider {provider_name} trains on prompts"
    return None


def _text_projection(message: dict) -> dict:
    """The message with a list content as the concatenated ``text`` blocks (for an engine that is not Anthropic's)."""
    content = message["content"]
    if isinstance(content, str):
        return message
    text = "".join(b["text"] for b in content if b.get("type") == "text" and isinstance(b.get("text"), str))
    return {**message, "content": text}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _redact(text: str, provider: ProviderSpec) -> str:
    key = os.environ.get(provider.api_key_env) if provider.api_key_env else None
    return text.replace(key, "***") if key else text


def _retry_after(e: DriverError, provider: ProviderSpec) -> float | None:
    headers = e.headers or {}
    value = headers.get("retry-after") if hasattr(headers, "get") else None
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
        except (TypeError, ValueError):
            return None
    return max(0.0, min(seconds, provider.retry_after_cap_s))


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)
