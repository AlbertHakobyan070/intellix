"""The console's command handlers: `set_setting` and `set_project` (docs/contracts/M7.md sections 3.5 and 11; M7-13).

Contract:
- Importing this module registers both handlers with `commands.register_handler`, each with its payload model
  (`SetSetting`, `SetProject`), as `engine.gates` registers its own; `engine.orchestrator` imports it. `send_artifact` is not
  this module's yet.
- `async def check_setting(conn, key, value) -> None` is section 11's table, shared by the api's `PUT /api/settings` (before
  it writes a command) and the handler: `console.appearance` validates as `Appearance` (a copy of `api.models.Appearance`);
  `budget.daily_usd` and `budget.monthly_usd` are an int or a float (not a bool), >= 0; `gates.auto_approve` is what
  `orchestrator.gate_policy_of` accepts (exactly its four keys, each typed as its `GatePolicy` field); the four
  `*.timeout_s` are an int (not a bool), 1 to `MAX_TIMEOUT_S` (30 days: Postgres' `make_interval` in engine/gates.py and
  engine/questions.py cannot hold an unbounded one, and a longer timeout is a tightening the tunnel may set);
  `projects.default` is a str naming a `core.projects` row (the one statement it runs, `SQL_PROJECT`). Any other key, or a
  value outside its rule, raises `SettingInvalid(key, message)`; the message names the key and the rule, never the value.
- Compare-and-set (S3-2): each handler applies its command only while the stored value (a setting's value, a project's
  `data_policy`), or its absence as null, equals the payload's `expect` under `plan.canonical.digest`; otherwise it settles
  `rejected` with `conflict` and `CONFLICT`, writing nothing. The row is read `FOR UPDATE` in the pump's transaction.
- `set_setting`: an invalid value is `invalid_payload` naming the key; else `INSERT ... ON CONFLICT (key) DO UPDATE` with
  `updated_by` = the command's actor and `updated_at = now()`. The result's message is `applies(key)`: "applies now" for
  `budget.*`, `projects.default` and `console.appearance`; "applies at the next orchestrator start" for the three M5
  timeouts and `gates.auto_approve` (M5b-D7); section 11's split sentence for `questions.timeout_s` (M7-D19; FC-5).
- `set_project`: an absent project is created (`title` required, else `invalid_payload` naming `title`; `goal` defaults to
  "" and `data_policy` to `cloud_ok`, 0001_core_tables.sql:6-8); a present one gets only the fields given, plus
  `updated_at`. A run keeps its own `core.runs.data_policy` (TRD.md:1095): nothing here touches runs. The locality rule of
  section 3.5 is the api's: a handler cannot tell where a command came from.
- No result message and no log line holds a setting's value or a project's title or goal.
- The engine never imports the api package (tests/api/test_models.py): `SettableKey` and `Appearance` here are copies of
  `api.models`', pinned equal by tests/engine/test_console_commands.py.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal, get_args

from psycopg.types.json import Jsonb
from pydantic import Field, ValidationError

from ds_agents.engine.commands import Applied, CommandRow, PumpContext, register_handler
from ds_agents.payloads import CommandResult, SetProject, SetSetting
from ds_agents.plan.canonical import digest
from ds_agents.plan.ir import Frozen

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.plan.ir import Json

__all__ = ["CONFLICT", "MAX_TIMEOUT_S", "SQL_PROJECT", "SettingInvalid", "applies", "check_setting", "handle_set_project",
           "handle_set_setting"]

ThemeId = Annotated[str, Field(pattern=r"^[a-z0-9-]{1,40}$")]
SettableKey = Literal["console.appearance", "budget.daily_usd", "budget.monthly_usd", "gates.auto_approve",
                      "questions.timeout_s", "method_choice.timeout_s", "deviation.timeout_s", "check_gate.timeout_s",
                      "projects.default"]


class Appearance(Frozen):                    # api.models.Appearance's copy
    mode: Literal["follow_telegram", "pinned"] = "follow_telegram"
    light: ThemeId = "lab-day"
    dark: ThemeId = "lab-night"
    pinned: ThemeId | None = None
    studio_quality: Literal["auto", "high", "medium", "low", "2d"] = "auto"


SETTABLE = frozenset(get_args(SettableKey))
MAX_TIMEOUT_S = 30 * 86400
BUDGETS = ("budget.daily_usd", "budget.monthly_usd")
TIMEOUTS = ("questions.timeout_s", "method_choice.timeout_s", "deviation.timeout_s", "check_gate.timeout_s")
AT_START = ("method_choice.timeout_s", "deviation.timeout_s", "check_gate.timeout_s", "gates.auto_approve")   # M5b-D7
CONFLICT = "changed since you looked: reload"
NOW = "applies now"
SPLIT = ("applies now to the scheduler's questions; to T1's parameter questions and agents' questions at the next "
         "orchestrator start")

SQL_PROJECT = "SELECT data_policy FROM core.projects WHERE id = %s"
_SETTING_ROW = "SELECT value FROM core.settings WHERE key = %s FOR UPDATE"
_UPSERT = ("INSERT INTO core.settings (key, value, updated_by) VALUES (%s, %s, %s) ON CONFLICT (key) DO UPDATE "
           "SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()")
_PROJECT_ROW = SQL_PROJECT + " FOR UPDATE"
_CREATE = ("INSERT INTO core.projects (id, title, goal, data_policy) VALUES (%s, %s, %s, %s) "
           "ON CONFLICT (id) DO NOTHING RETURNING id")
_UPDATE = ("UPDATE core.projects SET title = coalesce(%s, title), goal = coalesce(%s, goal), "
           "data_policy = coalesce(%s, data_policy), updated_at = now() WHERE id = %s")


class SettingInvalid(ValueError):
    """A value outside its key's rule (section 11): `key` is the setting, `message` the rule; neither holds the value."""

    def __init__(self, key: str, message: str) -> None:
        super().__init__(f"{key}: {message}")
        self.key, self.message = key, message


def _number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


async def check_setting(conn: AsyncConnection, key: str, value: Json) -> None:
    """Section 11's rule for `key`; raises `SettingInvalid`. Only `projects.default` reads the database."""
    if key not in SETTABLE:
        raise SettingInvalid("key", "not a setting the console sets")
    if key == "console.appearance":
        try:
            Appearance.model_validate(value)
        except ValidationError:
            raise SettingInvalid(key, "not a console appearance") from None
    elif key in BUDGETS:
        if not _number(value) or value < 0:
            raise SettingInvalid(key, "a number of USD, at least 0")
    elif key == "gates.auto_approve":
        from ds_agents.engine.orchestrator import gate_policy_of  # here: the orchestrator imports this module

        try:
            gate_policy_of(value)
        except ValueError:                                          # OrchestratorConfigError and ValidationError alike
            raise SettingInvalid(key, "an object of max_usd, max_level, confirmatory and report_auto_window_s") from None
    elif key in TIMEOUTS:
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_TIMEOUT_S:
            raise SettingInvalid(key, f"a whole number of seconds, 1 to {MAX_TIMEOUT_S}")
    elif not isinstance(value, str) or await (await conn.execute(SQL_PROJECT, (value,))).fetchone() is None:
        raise SettingInvalid(key, "the id of an existing project")              # projects.default


def applies(key: str) -> str:
    """When a written setting takes effect (section 11)."""
    if key == "questions.timeout_s":
        return SPLIT
    return "applies at the next orchestrator start" if key in AT_START else NOW


def _conflict() -> Applied:
    return Applied(CommandResult(ok=False, code="conflict", message=CONFLICT))


async def handle_set_setting(ctx: PumpContext, conn: AsyncConnection, row: CommandRow) -> Applied:
    payload = SetSetting.model_validate(row.payload)
    try:
        await check_setting(conn, payload.key, payload.value)
    except SettingInvalid as err:
        message = f"The setting {err.key} is invalid: {err.message}."
        return Applied(CommandResult(ok=False, code="invalid_payload", message=message))
    found = await (await conn.execute(_SETTING_ROW, (payload.key,))).fetchone()
    if digest(None if found is None else found[0]) != digest(payload.expect):
        return _conflict()
    value = payload.model_dump(mode="json")["value"]                # JSON lists, not the model's tuples
    await conn.execute(_UPSERT, (payload.key, Jsonb(value), row.actor))
    return Applied(CommandResult(ok=True, code="applied", message=applies(payload.key)))


async def handle_set_project(ctx: PumpContext, conn: AsyncConnection, row: CommandRow) -> Applied:
    payload = SetProject.model_validate(row.payload)
    found = await (await conn.execute(_PROJECT_ROW, (payload.project_id,))).fetchone()
    if digest(None if found is None else found[0]) != digest(payload.expect):
        return _conflict()
    if found is None:
        if payload.title is None:
            return Applied(CommandResult(ok=False, code="invalid_payload", message="A new project needs a title."))
        created = await (await conn.execute(_CREATE, (payload.project_id, payload.title, payload.goal or "",
                                                      payload.data_policy or "cloud_ok"))).fetchone()
        if created is None:                                         # another writer created it since the read
            return _conflict()
        return Applied(CommandResult(ok=True, code="applied", message=f"Created project {payload.project_id}."))
    await conn.execute(_UPDATE, (payload.title, payload.goal, payload.data_policy, payload.project_id))
    return Applied(CommandResult(ok=True, code="applied", message=f"Saved project {payload.project_id}: it applies to new runs."))


register_handler("set_setting", handle_set_setting, SetSetting)
register_handler("set_project", handle_set_project, SetProject)
