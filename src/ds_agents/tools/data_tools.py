"""The light-web tools (docs/contracts/M6.md §4, §6, §10; M6-4): ``web.search`` and ``web.fetch`` over ``knowledge/light_web.py``.
``data.fetch_url`` and ``data.api_pull`` stay ``not_implemented``: they are the data engineer's (M6-D45).

Contract:
- ``web.search {q, recency?, max_results?, providers?}`` queries DDGS and arXiv (the providers of ``core.settings``
  ``knowledge.web``); ``web.fetch {url}`` fetches ONE url that an earlier ``web.search`` result of the attempt returned (§6.6).
  Both are L2, reach ``cloud``, not data-derived: ``local_only`` refuses them before the thunk (``check_call``).
- The query (and the url) pass ``query_guard`` first: a secret, or under ``redacted`` a flagged column or label name, is
  ``query_blocked`` and nothing leaves.
- Ledger (M6-D16): ``web_searches`` reserves one per provider named, ``web_fetches`` one per fetch; each commits what was actually
  sent (a refused or skipped fetch that went out the door still counts; ``url_not_from_results`` and ``bad_args`` count 0). The
  hooks never release: the runtime's tool ledger runs first in the chain and closes the issue's reservation.
- A ``Refused``, ``Skipped``, ``ParseLimit`` or ``ExtractUnavailable`` propagates: the runtime journals it as an error whose text
  starts with its code.
- ``register`` takes keyword-only test seams (``transport``, ``resolve``, ``providers``, ``env``) with production defaults.
"""
from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from ds_agents.knowledge import light_web, require_pool
from ds_agents.knowledge.query_guard import query_guard
from ds_agents.plan.ir import Json
from ds_agents.tools import registry as tool_registry
from ds_agents.tools.builtin import ToolError

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

    from ds_agents.knowledge.noetrix import NoetrixGate

TOOLS: tuple[str, ...] = ("web.search", "web.fetch")
_ALL_PROVIDERS = ("ddgs", "arxiv")


class SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: Annotated[str, StringConstraints(min_length=1, max_length=400)]
    recency: Literal["d", "w", "m", "y"] | None = None
    max_results: Annotated[int, Field(ge=1, le=10)] = 8
    providers: tuple[Literal["ddgs", "arxiv"], ...] | None = None

    @field_validator("providers")
    @classmethod
    def _non_empty_unique(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if value is not None and (not value or len(set(value)) != len(value)):
            raise ValueError("providers is non-empty and has no duplicates")
        return value


class FetchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: Annotated[str, StringConstraints(min_length=1, max_length=2048)]


class _Spend:
    """Reserve ``reserve`` of ``kind`` at issue; commit what the thunk set in ``spent`` (also after an error)."""

    def __init__(self, call: tool_registry.ToolCall, kind: str, reserve: int | Callable[[], Awaitable[int]]) -> None:
        self.call, self.kind, self.reserve = call, kind, reserve
        self.spent = 0

    async def on_issue(self, conn: Any, spec: Any, issue: int) -> None:
        if not isinstance(self.reserve, int):
            self.reserve = await self.reserve()
        await self.call.ctx.ledger.reserve(conn, run_id=spec.run_id, step_id=spec.step_id, call_key=spec.call_key, issue=issue,
                                           estimate={self.kind: self.reserve})

    async def on_reissue(self, conn: Any, spec: Any, prior_issue: int, uncommitted: bool) -> None:
        return None

    async def _settle(self, conn: Any, spec: Any, issue: int) -> None:
        if self.spent > 0:
            await self.call.ctx.ledger.commit(conn, run_id=spec.run_id, step_id=spec.step_id, call_key=spec.call_key, issue=issue,
                                              actual={self.kind: self.spent})

    async def on_commit(self, conn: Any, spec: Any, issue: int, result: Json) -> None:
        await self._settle(conn, spec, issue)

    async def on_error(self, conn: Any, spec: Any, issue: int, exc: Exception) -> None:
        await self._settle(conn, spec, issue)


async def _flagged(call: tool_registry.ToolCall) -> frozenset[str]:
    # ponytail: duplicated from noetrix.register; lift into query_guard.py when the lead consolidates
    if call.ctx.run.data_policy != "redacted":
        return frozenset()
    from ds_agents.engine.runtime import _flag_sets
    columns, labels, cause = await _flag_sets(call.ctx)
    if cause is not None:
        raise ToolError(f"query_blocked: the data profile is not readable ({cause}), so redaction cannot be checked")
    return frozenset(columns | labels)


def _guarded(call: tool_registry.ToolCall, flagged: frozenset[str], text: str, limit: int) -> None:
    verdict = query_guard(text, data_policy=call.ctx.run.data_policy, flagged=flagged, limit=limit)
    if not isinstance(verdict, str):
        raise ToolError(f"query_blocked: {verdict.message}")


async def _enabled_providers(pool: AsyncConnectionPool | None) -> tuple[str, ...]:
    pool = require_pool(pool)
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT value FROM core.settings WHERE key = 'knowledge.web'")).fetchone()
    if row is None:
        raise LookupError("knowledge.web is not seeded (0060)")
    return tuple(row[0]["providers"])


def _render_search(data: dict) -> str:
    blocks = [f"[{n}] {h['title']}\n{h['url']}\n{h['snippet']}" for n, h in enumerate(data["hits"], 1)] or ["no results"]
    blocks += [f"{s['provider']}: skipped ({s['error']})" for s in data["skipped"]]
    return "\n\n".join(blocks)


def register(*, gate: NoetrixGate | None = None, pool: AsyncConnectionPool | None = None, transport: Any = None,
             resolve: light_web.Resolver | None = None, providers: Callable[[], Iterable[Any]] | None = None,
             env: Callable[[], Mapping[str, str]] | None = None) -> None:
    """Registers ``web.search`` and ``web.fetch`` when missing. ``gate`` is unused (the registration signature is shared)."""
    in_flight = asyncio.Semaphore(light_web.WEB_FETCHES_IN_FLIGHT)

    def provider_values() -> Iterable[Any]:
        if providers is not None:
            return providers()
        from ds_agents.engines import registry
        return registry.current_config().providers.values()

    async def search(call: tool_registry.ToolCall) -> tool_registry.ToolOutput:
        args = call.args
        _guarded(call, await _flagged(call), args.q, 400)
        enabled = await _enabled_providers(pool)
        chosen = args.providers or tuple(p for p in _ALL_PROVIDERS if p in enabled)
        for name in chosen:
            if name not in enabled:
                raise ToolError(f"bad_args: provider {name} is not enabled in knowledge.web")
        call.hooks.spent = len(chosen)                                          # type: ignore[union-attr]
        data, _ = await light_web.search(args.q, recency=args.recency, max_results=args.max_results, providers=chosen,
                                         transport=transport)
        return tool_registry.ToolOutput(text=_render_search(data), data=data)

    async def fetch(call: tool_registry.ToolCall) -> tool_registry.ToolOutput:
        args = call.args
        _guarded(call, await _flagged(call), args.url, 2048)
        refusal = light_web.fetch_permitted(args.url, results=call.results, request_text=call.ctx.plan.goal,
                                            data_policy=call.ctx.run.data_policy)
        if refusal is not None:
            raise ToolError(f"{refusal.code}: {refusal.message}")
        call.hooks.spent = 1                                                    # type: ignore[union-attr]
        environment = (env or (lambda: os.environ))()
        own = light_web.own_endpoints(environment, [light_web.provider_url(p, environment) for p in provider_values()])
        async with in_flight:
            data = await light_web.fetch(args.url, own=own, resolve=resolve or light_web._resolve, transport=transport)
        return tool_registry.ToolOutput(text=f"{data['title'] or ''}\n{data['canonical_url']}\n\n{data['text']}", data=data)

    async def _default_reserve() -> int:
        enabled = await _enabled_providers(pool)
        return len([p for p in _ALL_PROVIDERS if p in enabled])

    table = {"web.search": (SearchArgs, search, "web_searches"), "web.fetch": (FetchArgs, fetch, "web_fetches")}
    for name in TOOLS:
        if tool_registry.implementation(name) is None:
            model, run, kind = table[name]

            def hooks(call: tool_registry.ToolCall, kind: str = kind, name: str = name) -> _Spend:
                reserve: Any = 1
                if name == "web.search":                     # omitted: the knowledge.web providers
                    reserve = len(call.args.providers) if call.args.providers else _default_reserve
                return _Spend(call, kind, reserve)
            tool_registry.register(tool_registry.ToolImpl(name, model, run, hooks=hooks))
