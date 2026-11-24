"""The console's command handlers `set_setting` and `set_project` (docs/contracts/M7.md sections 3.5 and 11; M7-13's acceptance).

Hermetic: `check_setting`'s rule for each `SettableKey` and its refusal (`SettingInvalid` naming the key, never the value),
and the handlers' registration. `pg`: the real `CommandPump` applies each command on a migrated clone: the result's message
for each key (section 11, FC-5), compare-and-set for every `SettableKey` (S3-2), `set_project`'s create and update, a run that
keeps its own policy, and `updated_by` = the command's actor."""
from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any, get_args

import pytest
from psycopg.types.json import Jsonb

from ds_agents.api.models import SettableKey
from ds_agents.engine import commands, console_commands
from ds_agents.engine.commands import CommandPump, PumpContext
from ds_agents.engine.console_commands import SQL_PROJECT, SettingInvalid, check_setting
from ds_agents.payloads import SetProject, SetSetting
from tests.api.test_routes_core import Pg

ACTOR = "console:4242"
SENTINEL = "ZQX-SETTING-SENTINEL"
AUTO = {"max_usd": 3.0, "max_level": "L1", "confirmatory": False, "report_auto_window_s": 0}
NOW_MSG = "applies now"
START_MSG = "applies at the next orchestrator start"
SPLIT_MSG = ("applies now to the scheduler's questions; to T1's parameter questions and agents' questions at the next "
             "orchestrator start")
CONFLICT = "changed since you looked: reload"


class _Rows:
    def __init__(self, rows: list[tuple]) -> None:
        self._rows = rows

    async def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None


class _Conn:
    """The one statement `check_setting` runs (for `projects.default`), over a set of project ids."""

    def __init__(self, projects: dict[str, str]) -> None:
        self.projects, self.statements = projects, []

    async def execute(self, sql: str, params: tuple = ()) -> _Rows:
        assert sql == SQL_PROJECT, sql
        self.statements.append(params)
        return _Rows([(self.projects[params[0]],)] if params[0] in self.projects else [])


VALID: list[tuple[str, Any]] = [
    ("console.appearance", {}), ("console.appearance", {"mode": "pinned", "pinned": "lab-night", "studio_quality": "2d"}),
    ("budget.daily_usd", 0), ("budget.daily_usd", 2.5), ("budget.monthly_usd", 50),
    ("gates.auto_approve", AUTO), ("gates.auto_approve", AUTO | {"max_level": "L2", "report_auto_window_s": None}),
    *[(key, n) for key in ("questions.timeout_s", "method_choice.timeout_s", "deviation.timeout_s", "check_gate.timeout_s")
      for n in (1, 86400, 30 * 86400)],
    ("projects.default", "demo"),
]
INVALID: list[tuple[str, Any]] = [
    ("console.appearance", {"light": f"BAD {SENTINEL}"}), ("console.appearance", {"unknown": SENTINEL}),
    ("console.appearance", SENTINEL),
    ("budget.daily_usd", -1), ("budget.daily_usd", True), ("budget.monthly_usd", SENTINEL), ("budget.monthly_usd", None),
    ("gates.auto_approve", {k: v for k, v in AUTO.items() if k != "max_usd"}), ("gates.auto_approve", AUTO | {SENTINEL: 1}),
    ("gates.auto_approve", AUTO | {"max_level": "L3"}), ("gates.auto_approve", [SENTINEL]),
    *[(key, bad) for key in ("questions.timeout_s", "method_choice.timeout_s", "deviation.timeout_s", "check_gate.timeout_s")
      for bad in (0, 1.5, True, -60, "60", 30 * 86400 + 1, 2**53 - 1)],
    ("projects.default", SENTINEL.lower()), ("projects.default", 5),
]


@pytest.mark.parametrize(("key", "value"), VALID)
async def test_check_setting_accepts_each_keys_own_value(key, value):
    await check_setting(_Conn({"demo": "cloud_ok"}), key, value)


@pytest.mark.parametrize(("key", "value"), INVALID)
async def test_check_setting_refuses_naming_the_key_and_never_the_value(key, value):
    with pytest.raises(SettingInvalid) as caught:
        await check_setting(_Conn({"demo": "cloud_ok"}), key, value)
    assert caught.value.key == key and key in str(caught.value)
    assert SENTINEL not in str(caught.value) and SENTINEL.lower() not in str(caught.value)


async def test_check_setting_refuses_a_key_that_is_not_settable_and_reads_a_project_only_for_the_default():
    conn = _Conn({"demo": "cloud_ok"})
    with pytest.raises(SettingInvalid):
        await check_setting(conn, "sandbox.poll_s", 2)
    for key, value in VALID:
        await check_setting(conn, key, value)
    assert conn.statements == [("demo",)]                                # only projects.default queries


def test_the_engines_copies_of_settable_key_and_appearance_match_the_api_models():
    """The engine keeps its own copies so it never imports the api package (tests/api/test_models.py's layering rule)."""
    from ds_agents.api import models

    assert console_commands.SETTABLE == frozenset(get_args(models.SettableKey))
    assert console_commands.Appearance.model_json_schema() == models.Appearance.model_json_schema()
    assert console_commands.Appearance().model_dump() == models.Appearance().model_dump()


def test_both_handlers_are_registered_with_their_payload_models():
    assert commands.handler_for("set_setting") is console_commands.handle_set_setting
    assert commands.handler_for("set_project") is console_commands.handle_set_project
    assert commands._HANDLERS["set_setting"][1] is SetSetting and commands._HANDLERS["set_project"][1] is SetProject
    assert commands.handler_for("send_artifact") is console_commands.handle_send_artifact   # M7-6 (Revision 13 B1)


def test_each_key_has_its_section_11_message():
    assert {key: console_commands.applies(key) for key in get_args(SettableKey)} == {
        "console.appearance": NOW_MSG, "budget.daily_usd": NOW_MSG, "budget.monthly_usd": NOW_MSG,
        "projects.default": NOW_MSG, "gates.auto_approve": START_MSG, "method_choice.timeout_s": START_MSG,
        "deviation.timeout_s": START_MSG, "check_gate.timeout_s": START_MSG, "questions.timeout_s": SPLIT_MSG}


# --- pg: through the real pump -----------------------------------------------------------------------------------------------


class _Substrate:
    async def reconcile(self, run: str) -> None:
        pass

    async def cancel_step(self, ref: str, reason: str) -> None:
        pass


async def pump_once(dsn: str) -> int:
    pump = CommandPump(PumpContext(dsn, _Substrate(), lambda: "free-proxy"))
    try:
        return await pump.run_once()
    finally:
        await pump.close()


class Hands(Pg):
    def command(self, kind: str, payload: dict, *, actor: str = ACTOR, **_: Any) -> int:      # type: ignore[override]
        return self.x("INSERT INTO core.commands (kind, payload, actor) VALUES (%s, %s, %s) RETURNING id",
                      (kind, Jsonb(payload), actor))[0][0]

    def setting(self, key: str) -> tuple | None:
        rows = self.x("SELECT value, updated_by FROM core.settings WHERE key = %s", (key,))
        return rows[0] if rows else None

    def settled(self, command: int) -> tuple[str, dict]:
        return self.x("SELECT status, result FROM core.commands WHERE id = %s", (command,))[0]

    def put(self, key: str, value: Any) -> None:
        self.x("INSERT INTO core.settings (key, value, updated_by) VALUES (%s, %s, 'test') "
               "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = 'test'", (key, Jsonb(value)))


@pytest.fixture()
def pg(pg_dsn) -> Iterator[Hands]:
    hands = Hands(pg_dsn)
    hands.project("demo")
    hands.project("safe", "local_only")
    try:
        yield hands
    finally:
        hands.conn.close()


def set_setting(key: str, value: Any, expect: Any) -> dict:
    return SetSetting(key=key, value=value, expect=expect).model_dump(mode="json")


# a new value per key, and the value it replaces (seeded by the migrations, or put by the test)
CHANGES: dict[str, tuple[Any, Any]] = {
    "console.appearance": ({"mode": "follow_telegram"}, {"mode": "pinned", "pinned": "lab-day"}),
    "budget.daily_usd": (10, 4.5), "budget.monthly_usd": (100, 50), "gates.auto_approve": (AUTO, AUTO | {"max_usd": 1.0}),
    "questions.timeout_s": (14400, 28800), "method_choice.timeout_s": (14400, 28800), "deviation.timeout_s": (86400, 90000),
    "check_gate.timeout_s": (86400, 90000), "projects.default": ("chat", "safe"),
}
assert set(CHANGES) == set(get_args(SettableKey))


async def test_pg_each_setting_applies_once_with_its_message_and_updated_by_the_actor(pg, pg_dsn):
    pg.put("console.appearance", CHANGES["console.appearance"][0])
    for key, (old, new) in CHANGES.items():
        assert pg.setting(key)[0] == old
        command = pg.command("set_setting", set_setting(key, new, old))
        assert await pump_once(pg_dsn) == 1
        status, result = pg.settled(command)
        assert (status, result["ok"], result["code"], result["message"]) == ("done", True, "applied",
                                                                              console_commands.applies(key)), key
        assert pg.setting(key) == (new, ACTOR)


@pytest.mark.parametrize("key", sorted(CHANGES))
async def test_pg_compare_and_set_refuses_a_stale_expect_a_value_for_an_absent_key_and_null_for_a_present_one(pg, pg_dsn, key):
    old, new = CHANGES[key]
    pg.put(key, old)
    for expect in (new, None):                                           # differs; null for a present key
        command = pg.command("set_setting", set_setting(key, new, expect))
        assert await pump_once(pg_dsn) == 1
        status, result = pg.settled(command)
        assert (status, result["code"], result["message"]) == ("rejected", "conflict", CONFLICT)
        assert pg.setting(key) == (old, "test")                          # nothing changed
    pg.x("DELETE FROM core.settings WHERE key = %s", (key,))
    command = pg.command("set_setting", set_setting(key, new, old))     # a value for an absent key
    assert await pump_once(pg_dsn) == 1
    assert pg.settled(command)[1]["code"] == "conflict" and pg.setting(key) is None
    command = pg.command("set_setting", set_setting(key, new, None))    # absent, and null expected: applies
    assert await pump_once(pg_dsn) == 1
    assert pg.settled(command)[0] == "done" and pg.setting(key) == (new, ACTOR)


async def test_pg_an_invalid_value_is_invalid_payload_naming_the_key_and_writes_nothing(pg, pg_dsn):
    for key, value in INVALID:
        stored = pg.setting(key)
        command = pg.command("set_setting", set_setting(key, value, None if stored is None else stored[0]))
        assert await pump_once(pg_dsn) == 1
        status, result = pg.settled(command)
        assert (status, result["code"]) == ("rejected", "invalid_payload") and key in result["message"], (key, value)
        assert SENTINEL not in json.dumps(result) and SENTINEL.lower() not in json.dumps(result)
        assert pg.setting(key) == stored


def set_project(project: str, expect: str | None, **fields: Any) -> dict:
    return SetProject(project_id=project, expect=expect, **fields).model_dump(mode="json")


def project(pg: Hands, slug: str) -> tuple | None:
    rows = pg.x("SELECT title, goal, data_policy FROM core.projects WHERE id = %s", (slug,))
    return rows[0] if rows else None


async def test_pg_set_project_creates_and_updates_and_an_older_run_keeps_its_policy(pg, pg_dsn):
    created = pg.command("set_project", set_project("fresh", None, title="Fresh"))
    assert await pump_once(pg_dsn) == 1
    assert pg.settled(created)[0] == "done" and project(pg, "fresh") == ("Fresh", "", "cloud_ok")
    run = pg.run(1, "fresh", data_policy="cloud_ok")
    tightened = pg.command("set_project", set_project("fresh", "cloud_ok", data_policy="local_only"))
    goal = pg.command("set_project", set_project("fresh", "local_only", goal="A goal"))
    assert await pump_once(pg_dsn) == 2
    assert [pg.settled(c)[0] for c in (tightened, goal)] == ["done", "done"]
    assert project(pg, "fresh") == ("Fresh", "A goal", "local_only")    # only the fields given change
    assert pg.x("SELECT data_policy FROM core.runs WHERE id = %s", (run,)) == [("cloud_ok",)]    # the run keeps its copy
    stamp = pg.x("SELECT updated_at > created_at FROM core.projects WHERE id = 'fresh'")
    assert stamp == [(True,)]


async def test_pg_set_project_compare_and_set_and_a_create_without_a_title(pg, pg_dsn):
    cases = [
        (set_project("demo", None, title="Again"), "conflict"),               # a create of a project that exists
        (set_project("demo", "local_only", data_policy="redacted"), "conflict"),   # a stale policy
        (set_project("nope", "cloud_ok", title="Absent"), "conflict"),        # an update of a project that does not exist
        (set_project("nope", None, goal="no title"), "invalid_payload"),      # a create needs a title
    ]
    for payload, code in cases:
        command = pg.command("set_project", payload)
        assert await pump_once(pg_dsn) == 1
        status, result = pg.settled(command)
        assert (status, result["code"]) == ("rejected", code), payload
        if code == "conflict":
            assert result["message"] == CONFLICT
        else:
            assert "title" in result["message"]
    assert project(pg, "demo") == ("Project demo", "A goal", "cloud_ok") and project(pg, "nope") is None


async def test_pg_a_created_project_is_written_with_its_policy(pg, pg_dsn):
    command = pg.command("set_project", set_project("kept", None, title="Kept", goal="g", data_policy="redacted"))
    assert await pump_once(pg_dsn) == 1
    assert pg.settled(command)[0] == "done" and project(pg, "kept") == ("Kept", "g", "redacted")

