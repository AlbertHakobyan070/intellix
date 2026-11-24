"""The engines, ops and settings routes (docs/contracts/M7.md sections 3.2, 3.5 and 11, M7-D25; docs/contracts/M8.md section
4.3; M7-2b).

Contract:
- `routes`, mounted by `api.routes.add_routes` (section 3.1); no `setup`. Bearer on every route. Requests are checked with
  `api.routes.core`'s helpers (`_query`, `_body`, `_dedupe_key`): a refused field is 400 naming its path, never its value.
- `GET /api/engines` -> `EnginesView`, from the mounted engines file (`registry.load_config_sync()` in a worker thread: the
  files of `DS_AGENTS_ENGINES_FILE` and `DS_AGENTS_ENGINES_LOCAL_FILE`, no library layer, no network, no key read). `profile`
  is the active profile, `profiles` every profile by name; `tiers` the active profile's tier engines (its overrides
  merged); `roles` each role's binding as engine ids in fallback order, joined by " > "; an engine id is
  `<provider>/<model>`, or `<provider>/preferences:<name>` for a model the provider's preferences pick at resolution.
  `warnings`: each judge role whose model family (`registry.family`) is a writer role's, then a profile with no engine of
  a `local` provider (a `local_only` project's calls reach only a local engine). An unreadable or invalid file is 503
  `unavailable`. `PUT /api/engines` is 503 `unavailable` whatever the body (M7-D25: the control panel is the one writer).
- `GET /api/ops?days=` -> `OpsView`: `read_health` and the queue counts (`SQL_OPS`: new commands and the oldest one's age,
  pending and failed outbox rows and the oldest undelivered row's age, runs not terminal, attempts running) on one
  connection, the health items as Home builds them (`core._health`, the api's item with its `live_polling` detail, LR5),
  then `ops_metrics(conn, days=, health=)` on a second connection, whose first statement opens its read-only snapshot.
  `days` is 1..90, default 7, else 400 naming `days`. A failed metrics query propagates: 500, never a partial view.
- `GET /api/settings` -> `SettingsView`: every `SettableKey` present in `core.settings`; `applies_at_restart` is exactly the
  four timeouts and `gates.auto_approve` (questions.timeout_s applies at restart in part, M7-D19).
- `PUT /api/settings` -> 202 `Accepted` (`set_setting`). In order: `SettingIn` (a key outside `SettableKey` is 400 naming
  `key`); `console_commands.check_setting` (a refusal is 400 naming `value`, no command); in the one transaction that
  inserts, the stored value (absent: null) becomes `SetSetting.expect`; section 3.5's loosening rule is `_write`'s refusal
  (403 `policy`, `POLICY_MESSAGE`), judged unless `owner.local and is_local(request)`: a higher `budget.*`, any change to
  `gates.auto_approve` (its canonical digest differs), a shorter `*.timeout_s`, a `projects.default` whose project's
  `data_policy` is looser than the current default project's (a missing current project counts as looser), and an absent
  current value for any of these keys. `console.appearance` never loosens; an equal value is no loosening and is still
  written (compare-and-set, S3-2). The pump applies the command (`engine.console_commands`); this module writes only the
  `core.commands` row, through `core._write` (section 3.1's order: a replay replays before any refusal).
- No answer and no log line holds a setting's value.
"""
from __future__ import annotations

import asyncio
from typing import Any, get_args

from aiohttp import web
from psycopg import AsyncConnection
from pydantic import Field

from ds_agents.api import DEPS, policy
from ds_agents.api.auth import is_local
from ds_agents.api.models import EnginesView, OpsView, SettableKey, SettingIn, SettingsView
from ds_agents.api.routes import core
from ds_agents.api.routes.ops_data import DAYS_DEFAULT, DAYS_MAX, DAYS_MIN, ops_metrics
from ds_agents.api.server import ApiFailure
from ds_agents.engine import console_commands
from ds_agents.engines import registry
from ds_agents.engines.schema import EnginesConfig, EngineSpec
from ds_agents.health.status import read_health
from ds_agents.payloads import SetSetting
from ds_agents.plan.canonical import digest as canonical_digest
from ds_agents.plan.ir import Frozen

__all__ = ["POLICY_MESSAGE", "RESTART", "SQL_OPS", "SQL_SETTINGS", "routes"]

routes = web.RouteTableDef()

SETTABLE = tuple(sorted(get_args(SettableKey)))
RESTART = ("questions.timeout_s", "method_choice.timeout_s", "deviation.timeout_s", "check_gate.timeout_s", "gates.auto_approve")
POLICY_MESSAGE = "loosen it in the console on the PC"                           # section 3.5
SQL_SETTINGS = "SELECT key, value FROM core.settings WHERE key = ANY(%s)"
SQL_OPS = """
SELECT (SELECT count(*) FROM core.commands WHERE status = 'new'),
       (SELECT extract(epoch FROM now() - min(created_at)) FROM core.commands WHERE status = 'new'),
       (SELECT count(*) FROM core.outbox WHERE status = 'pending'),
       (SELECT count(*) FROM core.outbox WHERE status = 'failed'),
       (SELECT extract(epoch FROM now() - min(created_at)) FROM core.outbox WHERE status IN ('pending', 'failed')),
       (SELECT count(*) FROM core.runs WHERE status NOT IN ('completed', 'failed', 'cancelled')),
       (SELECT count(*) FROM core.step_attempts WHERE status = 'running')"""


# --- engines (M7-D25) ------------------------------------------------------------------------------------------------------


def _engine(spec: EngineSpec) -> str:
    return f"{spec.provider}/{spec.model or f'preferences:{spec.model_from_preferences}'}"


def _model(cfg: EnginesConfig, spec: EngineSpec) -> str | None:
    """The model id a spec names, or the first concrete id its provider prefers; None when only resolution can tell."""
    if spec.model is not None:
        return spec.model
    wanted = cfg.providers[spec.provider].model_preferences.get(spec.model_from_preferences or "", [])
    return next((m for m in wanted if m != "auto"), None)


def _engines_view() -> EnginesView:
    cfg = registry.load_config_sync()
    active = cfg.active_profile
    bound = registry.bindings(cfg, active)                               # EngineConfigError for an unknown profile
    profile, overrides = cfg.profiles[active], cfg.overrides.get(active)
    tiers = {**profile.tiers, **(overrides.tiers if overrides else {})}
    specs = {role: (b.primary, *b.fallbacks) for role, (_tier, b) in bound.items()}
    writers = {registry.family(m) for role in registry.WRITER_ROLES if role in bound
               if (m := _model(cfg, bound[role][1].primary)) is not None}
    warnings = [f"judge role {role} shares the {fam} family with a writer role" for role in sorted(registry.JUDGE_ROLES)
                if role in bound and (m := _model(cfg, bound[role][1].primary)) is not None
                and (fam := registry.family(m)) in writers]
    if not any(cfg.providers[s.provider].locality == "local" for chain in specs.values() for s in chain):
        warnings.append(f"profile {active} has no local engine: a local_only project's model calls cannot run")
    return EnginesView(profile=active, profiles=tuple(sorted(cfg.profiles)),
                       tiers={tier: (_engine(spec),) for tier, spec in tiers.items()},
                       roles={role: " > ".join(map(_engine, chain)) for role, chain in specs.items()},
                       warnings=tuple(warnings))


@routes.get("/api/engines")
async def engines(request: web.Request) -> web.Response:
    core._query(request, core._NoQuery)
    try:
        view = await asyncio.to_thread(_engines_view)
    except (registry.EngineConfigError, ValueError, KeyError):           # the message names paths: never answered
        raise ApiFailure("unavailable", "the engines file is not readable or not valid") from None
    return core._json(view)


@routes.put("/api/engines")
async def set_engines(request: web.Request) -> web.Response:
    raise ApiFailure("unavailable", "engines are read-only in the console: use the control panel")


# --- ops (M8 section 4.3) --------------------------------------------------------------------------------------------------


class _OpsQuery(Frozen):
    days: int = Field(default=DAYS_DEFAULT, ge=DAYS_MIN, le=DAYS_MAX)


def _seconds(value: Any) -> float | None:
    return None if value is None else float(value)


@routes.get("/api/ops")
async def ops(request: web.Request) -> web.Response:
    query = core._query(request, _OpsQuery)
    deps = request.app[DEPS]
    async with deps.pool.connection() as conn:
        components, now = await read_health(conn)
        new, new_age, pending, failed, outbox_age, runs, steps = await (await conn.execute(SQL_OPS)).fetchone()
    health = core._health(components, now, deps.counters)
    async with deps.pool.connection() as conn:                           # a fresh transaction: ops_metrics' snapshot
        metrics = await ops_metrics(conn, days=query.days, health=health)
    return core._json(OpsView(at=now, health=health, commands_new=new, commands_oldest_s=_seconds(new_age),
                              outbox_pending=pending, outbox_failed=failed, outbox_oldest_s=_seconds(outbox_age),
                              runs_active=runs, steps_running=steps, metrics=metrics))


# --- settings (sections 3.5 and 11) ----------------------------------------------------------------------------------------


@routes.get("/api/settings")
async def settings(request: web.Request) -> web.Response:
    core._query(request, core._NoQuery)
    async with request.app[DEPS].pool.connection() as conn:
        rows = await (await conn.execute(SQL_SETTINGS, (list(SETTABLE),))).fetchall()
    return core._json(SettingsView(values=dict(rows), applies_at_restart=RESTART))


async def _project_policy(conn: AsyncConnection, project_id: object) -> str | None:
    if not isinstance(project_id, str):
        return None
    row = await (await conn.execute(console_commands.SQL_PROJECT, (project_id,))).fetchone()
    return None if row is None else row[0]


async def _loosens(conn: AsyncConnection, key: str, current: Any, value: Any) -> bool:
    """Section 3.5 for a valid `value` of `key` against the stored `current` (None when absent)."""
    if key == "console.appearance":
        return False
    if current is None:
        return True
    if key in console_commands.BUDGETS:
        return not console_commands._number(current) or value > current
    if key == "gates.auto_approve":
        return canonical_digest(value) != canonical_digest(current)
    if key in console_commands.TIMEOUTS:
        return not console_commands._number(current) or value < current
    new, old = await _project_policy(conn, value), await _project_policy(conn, current)       # projects.default
    return new is None or old is None or policy.strictest(new, old) != new


@routes.put("/api/settings")
async def set_setting(request: web.Request) -> web.Response:
    core._query(request, core._NoQuery)
    dedupe_key = core._dedupe_key(request)
    body = await core._body(request, SettingIn)
    owner = request["owner"]
    async with request.app[DEPS].pool.connection() as conn:              # one transaction: the read and the insert
        try:
            await console_commands.check_setting(conn, body.key, body.value)
        except console_commands.SettingInvalid:
            raise core._fields(["value"]) from None
        current = await core._setting(conn, body.key)
        local = owner.local and is_local(request)
        loosens = not local and await _loosens(conn, body.key, current, body.value)
        refusal = ApiFailure("policy", POLICY_MESSAGE) if loosens else None
        command = SetSetting(key=body.key, value=body.value, expect=current)
        return await core._write(request, conn, dedupe_key, "set_setting", command, None, refusal)
