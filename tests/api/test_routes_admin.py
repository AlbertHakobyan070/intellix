"""The engines, ops and settings routes (docs/contracts/M7.md sections 3.2, 3.5 and 11; docs/contracts/M8.md section 4.3;
M7-2b's acceptance, section 13).

The hermetic tests drive the app over `test_routes_core.Db` (canned answers by statement text; any other statement fails the
request). `pg` tests run the api as `dsa_api` on a migrated clone and the real `CommandPump` with `engine.console_commands`'
handlers. Section 3.5's red team: a loosening through the tunnel (`Host: console.example.invalid` with `Cf-Ray`) from a
Telegram-minted session is 403 `policy` with no command; from a `dsa_local` session on a local request (`Host:
127.0.0.1:8794`, no proxy header) it is 202; from a Telegram session on that local request it is 403 (S2-1, S3-4, R8-5)."""
from __future__ import annotations

import json
import logging
from collections import deque
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, get_args

import httpx
import pytest

from ds_agents.api import auth
from ds_agents.api.models import Accepted, OpsView, SettableKey, SettingsView
from ds_agents.api.routes import admin, core
from ds_agents.engine import console_commands
from ds_agents.engines import registry
from ds_agents.health.status import ComponentHealth
from ds_agents.payloads import SetProject, SetSetting
from tests.api import support
from tests.api.support import EDGE_HOST, LOCAL_HOST, OWNER_ID, client_for, make_deps, pg_deps
from tests.api.test_routes_core import TOKEN, Db, Pg, get, make_plan, pump_once, refusal

IDEM = "settings-action-0001"
MS = 1_780_000_000_000
SENTINEL = "ZQX-ADMIN-SENTINEL"
TUNNEL = {"Host": EDGE_HOST, "Cf-Ray": "8f0000000000-AMS"}
LOCAL = {"Host": LOCAL_HOST}
POLICY_TEXT = "loosen it in the console on the PC"
AUTO = {"max_usd": 3.0, "max_level": "L1", "confirmatory": False, "report_auto_window_s": 0}
TIMEOUTS = ("questions.timeout_s", "method_choice.timeout_s", "deviation.timeout_s", "check_gate.timeout_s")
SQL_PROJECT = console_commands.SQL_PROJECT


@pytest.fixture(autouse=True)
def watch(caplog) -> Iterator[list[str]]:
    caplog.set_level(logging.DEBUG)
    values: list[str] = [TOKEN, SENTINEL]
    yield values
    assert support.leaks(caplog, values) == []


async def put(client, path: str, body: Any, *, idem: str | None = IDEM, **headers: str) -> tuple[int, Any]:
    head = {"Authorization": f"Bearer {TOKEN}"} | ({} if idem is None else {"Idempotency-Key": idem}) | headers
    response = await client.put(path, headers=head, json=body)
    return response.status, await response.json()


def answers(**canned: Any) -> dict[str, Any]:
    """Canned rows by statement: a list answers every call, a list of lists one call each (a deque)."""
    names = {"setting": core.SQL_SETTING, "project": SQL_PROJECT, "dedupe": core.SQL_DEDUPE, "insert": core.SQL_INSERT}
    return {names[name]: deque(rows) if rows and isinstance(rows[0], list) else rows for name, rows in canned.items()}


# --- GET /api/settings ---------------------------------------------------------------------------------------------------------


async def test_settings_view_lists_present_keys_and_exactly_the_five_restart_keys():
    rows = [("budget.monthly_usd", 100), ("projects.default", "chat"), ("gates.auto_approve", AUTO)]
    db = Db({admin.SQL_SETTINGS: rows})
    async with client_for(make_deps(db)) as client:
        status, body = await get(client, "/api/settings")
    view = SettingsView.model_validate(body)
    assert status == 200 and view.values == dict(rows)                   # settings.js render(): only what is present
    assert view.applies_at_restart == ("questions.timeout_s", "method_choice.timeout_s", "deviation.timeout_s",
                                       "check_gate.timeout_s", "gates.auto_approve")
    assert db.calls == [(admin.SQL_SETTINGS, (sorted(get_args(SettableKey)),))]


# --- PUT /api/settings: validation -------------------------------------------------------------------------------------------


async def test_put_settings_refuses_a_key_outside_settable_key_and_writes_nothing():
    db = Db()
    async with client_for(make_deps(db)) as client:
        answer = await put(client, "/api/settings", {"key": "sandbox.poll_s", "value": 2}, **LOCAL)
    assert refusal(answer) == (400, "bad_request") and answer[1]["error"]["message"] == "invalid or unknown field: key"
    assert db.queries() == []


@pytest.mark.parametrize(("key", "value"), [
    ("budget.daily_usd", -1), ("budget.monthly_usd", True), ("questions.timeout_s", 0), ("deviation.timeout_s", 1.5),
    ("check_gate.timeout_s", True), ("gates.auto_approve", {k: v for k, v in AUTO.items() if k != "confirmatory"}),
    ("gates.auto_approve", AUTO | {SENTINEL: 1}), ("projects.default", SENTINEL.lower()),
    ("console.appearance", {"light": SENTINEL}),
    *[(key, 30 * 86400 + 1) for key in TIMEOUTS], ("questions.timeout_s", 2**53 - 1)])
async def test_put_settings_refuses_an_invalid_value_naming_value(key, value, watch):
    watch.append(SENTINEL.lower())
    db = Db({SQL_PROJECT: []})
    async with client_for(make_deps(db)) as client:
        answer = await put(client, "/api/settings", {"key": key, "value": value}, **TUNNEL)
    assert refusal(answer) == (400, "bad_request") and answer[1]["error"]["message"] == "invalid or unknown field: value"
    assert SENTINEL not in json.dumps(answer) and SENTINEL.lower() not in json.dumps(answer)
    assert core.SQL_DEDUPE not in db.queries() and core.SQL_INSERT not in db.queries()        # no command


async def test_put_settings_writes_set_setting_with_expect():
    db = Db(answers(setting=[(100,)], dedupe=[], insert=[(7, MS)]))
    async with client_for(make_deps(db)) as client:
        answer = await put(client, "/api/settings", {"key": "budget.monthly_usd", "value": 50}, **TUNNEL)
    assert answer == (202, {"command_id": 7, "kind": "set_setting", "run_id": None})
    assert db.queries() == [core.SQL_SETTING, core.SQL_DEDUPE, core.SQL_INSERT]
    kind, run, payload, actor, dedupe = db.calls[-1][1]
    assert (kind, run, actor, dedupe) == ("set_setting", None, f"console:{OWNER_ID}", f"api:{IDEM}")
    assert payload.obj == {"reply_to": None, "key": "budget.monthly_usd", "value": 50, "expect": 100}
    assert SetSetting.model_validate(payload.obj).expect == 100


async def test_lowering_the_monthly_budget_works_through_the_tunnel():
    db = Db(answers(setting=[(100,)], dedupe=[], insert=[(8, MS)]))
    async with client_for(make_deps(db)) as client:
        status, body = await put(client, "/api/settings", {"key": "budget.monthly_usd", "value": 50}, **TUNNEL)
    assert status == 202 and Accepted.model_validate(body).kind == "set_setting"


# --- section 3.5: loosening needs the PC ---------------------------------------------------------------------------------------

LOOSENINGS = [
    pytest.param("/api/projects/demo", {"data_policy": "cloud_ok"}, {"project": [("local_only",)]}, id="project-policy"),
    pytest.param("/api/settings", {"key": "gates.auto_approve", "value": AUTO | {"max_usd": 1.0}}, {"setting": [(AUTO,)]},
                 id="auto-approve"),
    pytest.param("/api/settings", {"key": "budget.daily_usd", "value": 20}, {"setting": [(10,)]}, id="daily"),
    pytest.param("/api/settings", {"key": "budget.monthly_usd", "value": 100.5}, {"setting": [(100,)]}, id="monthly"),
    *[pytest.param("/api/settings", {"key": key, "value": 60}, {"setting": [(86400,)]}, id=key) for key in TIMEOUTS],
    pytest.param("/api/settings", {"key": "projects.default", "value": "open"},
                 {"setting": [("safe",)], "project": [[("cloud_ok",)], [("cloud_ok",)], [("local_only",)]]}, id="default"),
]


@pytest.mark.parametrize(("path", "body", "canned"), LOOSENINGS)
async def test_loosening_needs_local(path, body, canned):
    rows = {"dedupe": [], "insert": [(9, MS)]}
    db = Db(answers(**canned, **rows))                                   # (a) a Telegram session through the tunnel
    async with client_for(make_deps(db)) as client:
        answer = await put(client, path, body, **TUNNEL)
    assert refusal(answer) == (403, "policy") and answer[1]["error"]["message"] == POLICY_TEXT
    assert core.SQL_INSERT not in db.queries()                           # no core.commands row
    db = Db(answers(**canned, **rows), local=True)                       # (b) a dsa_local session on a local request
    async with client_for(make_deps(db)) as client:
        assert (await put(client, path, body, **LOCAL))[0] == 202
    assert core.SQL_INSERT in db.queries()
    db = Db(answers(**canned, **rows), local=True)                       # its token through the tunnel: 401 (R8-5)
    async with client_for(make_deps(db)) as client:
        assert refusal(await put(client, path, body, **TUNNEL)) == (401, "expired")
    db = Db(answers(**canned, **rows))                                   # (c) a Telegram session on the local request
    async with client_for(make_deps(db)) as client:
        assert refusal(await put(client, path, body, **LOCAL)) == (403, "policy")
    assert core.SQL_INSERT not in db.queries()


TIGHTENINGS = [
    pytest.param("/api/projects/demo", {"data_policy": "local_only"}, {"project": [("cloud_ok",)]}, id="project-policy"),
    pytest.param("/api/projects/fresh", {"title": "New", "data_policy": "cloud_ok"}, {"project": []}, id="project-create"),
    pytest.param("/api/settings", {"key": "budget.daily_usd", "value": 5}, {"setting": [(10,)]}, id="daily"),
    pytest.param("/api/settings", {"key": "budget.monthly_usd", "value": 100}, {"setting": [(100,)]}, id="monthly-equal"),
    pytest.param("/api/settings", {"key": "gates.auto_approve", "value": dict(reversed(AUTO.items()))},
                 {"setting": [(AUTO,)]}, id="auto-approve-equal"),
    *[pytest.param("/api/settings", {"key": key, "value": 90000}, {"setting": [(86400,)]}, id=key) for key in TIMEOUTS],
    pytest.param("/api/settings", {"key": "projects.default", "value": "safe"},
                 {"setting": [("open",)], "project": [[("local_only",)], [("local_only",)], [("cloud_ok",)]]}, id="default"),
    pytest.param("/api/settings", {"key": "console.appearance", "value": {"mode": "pinned", "pinned": "lab-day"}},
                 {"setting": []}, id="appearance"),
]


@pytest.mark.parametrize(("path", "body", "canned"), TIGHTENINGS)
async def test_a_tightening_an_equal_value_and_a_create_work_through_the_tunnel_from_the_telegram_session(path, body, canned):
    db = Db(answers(**canned, dedupe=[], insert=[(10, MS)]))
    async with client_for(make_deps(db)) as client:
        status, accepted = await put(client, path, body, **TUNNEL)
    assert status == 202 and accepted["kind"] == ("set_project" if path.startswith("/api/projects") else "set_setting")


@pytest.mark.parametrize("key", ["budget.daily_usd", "budget.monthly_usd", "gates.auto_approve", *TIMEOUTS, "projects.default"])
async def test_an_absent_current_value_counts_as_a_loosening(key):
    value = {"gates.auto_approve": AUTO, "projects.default": "open"}.get(key, 3600 if key in TIMEOUTS else 1)
    db = Db(answers(setting=[], project=[("local_only",)], dedupe=[], insert=[(11, MS)]))
    async with client_for(make_deps(db)) as client:
        assert refusal(await put(client, "/api/settings", {"key": key, "value": value}, **TUNNEL)) == (403, "policy")
    assert core.SQL_INSERT not in db.queries()


async def test_a_missing_current_default_project_counts_as_a_loosening():
    db = Db(answers(setting=[("gone",)], project=[[("local_only",)], [("local_only",)], []], dedupe=[], insert=[(12, MS)]))
    async with client_for(make_deps(db)) as client:
        answer = await put(client, "/api/settings", {"key": "projects.default", "value": "safe"}, **TUNNEL)
    assert refusal(answer) == (403, "policy")


async def test_a_refused_loosening_replays_a_command_its_key_already_wrote():
    payload = SetSetting(key="budget.daily_usd", value=20, expect=10).model_dump(mode="json")
    db = Db(answers(setting=[(10,)], dedupe=[(13, "set_setting", None, payload, MS)]))    # written from the PC, unapplied
    async with client_for(make_deps(db)) as client:
        answer = await put(client, "/api/settings", {"key": "budget.daily_usd", "value": 20}, **TUNNEL)
    assert answer == (202, {"command_id": 13, "kind": "set_setting", "run_id": None})


# --- pg: replays and queued tightenings (S3-2) ---------------------------------------------------------------------------------


@pytest.fixture()
def pg(pg_dsn) -> Iterator[Pg]:
    hands = Pg(pg_dsn)
    hands.session()
    hands.project("demo")
    hands.project("safe", "local_only")
    try:
        yield hands
    finally:
        hands.conn.close()


def setting(pg: Pg, key: str) -> Any:
    rows = pg.x("SELECT value FROM core.settings WHERE key = %s", (key,))
    return rows[0][0] if rows else None


async def test_replay_of_an_applied_setting_gives_the_same_command_id(pg, pg_dsn):
    body = {"key": "budget.monthly_usd", "value": 50}
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        status, first = await put(client, "/api/settings", body, **TUNNEL)
        assert status == 202
        assert await pump_once(pg_dsn) == 1
        assert pg.x("SELECT value, updated_by FROM core.settings WHERE key = 'budget.monthly_usd'") == [
            (50, f"console:{OWNER_ID}")]
        assert await put(client, "/api/settings", body, **TUNNEL) == (202, first)          # expect is now 50: still a replay
        assert refusal(await put(client, "/api/settings", body | {"value": 40}, **TUNNEL)) == (409, "conflict")
        assert pg.x("SELECT count(*) FROM core.commands") == [(1,)]


QUEUED = [
    ("budget.daily_usd", 10, 5), ("budget.monthly_usd", 100, 50), ("questions.timeout_s", 14400, 28800),
    ("method_choice.timeout_s", 14400, 28800), ("deviation.timeout_s", 86400, 90000), ("check_gate.timeout_s", 86400, 90000),
    ("gates.auto_approve", AUTO, AUTO | {"max_usd": 1.0}), ("projects.default", "chat", "safe"),
]


@pytest.mark.parametrize(("key", "old", "new"), QUEUED)
async def test_queued_tightening_holds(pg, pg_dsn, key, old, new):
    assert setting(pg, key) == old
    first = pg.command("set_setting", SetSetting(key=key, value=new, expect=old).model_dump(mode="json"))[0]
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        status, second = await put(client, "/api/settings", {"key": key, "value": old}, **TUNNEL)    # equal: not a loosening
    assert status == 202
    assert await pump_once(pg_dsn) == 2
    statuses = pg.x("SELECT id, status, result ->> 'code' FROM core.commands ORDER BY id")
    assert statuses == [(first, "done", "applied"), (second["command_id"], "rejected", "conflict")]
    assert setting(pg, key) == new


async def test_queued_tightening_holds_for_a_project_policy_and_a_project_created_twice(pg, pg_dsn):
    first = pg.command("set_project", SetProject(project_id="demo", expect="cloud_ok", data_policy="local_only")
                       .model_dump(mode="json"))[0]
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        status, second = await put(client, "/api/projects/demo", {"data_policy": "cloud_ok"}, **TUNNEL)
        assert status == 202
        _, third = await put(client, "/api/projects/twice", {"title": "One"}, idem="create-twice-0000001", **TUNNEL)
        _, fourth = await put(client, "/api/projects/twice", {"title": "Two"}, idem="create-twice-0000002", **TUNNEL)
    assert await pump_once(pg_dsn) == 4
    statuses = dict((row[0], row[1:]) for row in pg.x("SELECT id, status, result ->> 'code' FROM core.commands"))
    assert statuses == {first: ("done", "applied"), second["command_id"]: ("rejected", "conflict"),
                        third["command_id"]: ("done", "applied"), fourth["command_id"]: ("rejected", "conflict")}
    assert pg.x("SELECT id, title, data_policy FROM core.projects WHERE id IN ('demo', 'twice') ORDER BY id") == [
        ("demo", "Project demo", "local_only"), ("twice", "One", "cloud_ok")]


# --- GET and PUT /api/engines (M7-D25) ---------------------------------------------------------------------------------------

TIERS = ("cheap", "strong", "frontier", "judge")


def engines_file(active: str) -> dict:
    gpt, lm = {"provider": "cloud", "model": "gpt-5"}, {"provider": "lm", "model": "qwen3-8b"}
    return {
        "providers": {
            "lm": {"name": "lm", "locality": "local", "base_url": "http://127.0.0.1:1234/v1", "models_endpoint": False,
                   "known_models": ["qwen3-8b"]},
            "cloud": {"name": "cloud", "base_url": "https://cloud.example.invalid/v1", "api_key_env": "ZQX_ADMIN_TEST_KEY",
                      "models_endpoint": False, "known_models": ["gpt-5", "claude-x"]}},
        "profiles": {
            "mixed": {"name": "mixed", "tiers": {t: lm if t == "cheap" else gpt for t in TIERS},
                      "roles": {"plan.draft": {"primary": {"provider": "cloud", "model": "claude-x"},
                                               "fallbacks": [{"provider": "lm", "model": "qwen3-8b"}]}}},
            "cloudy": {"name": "cloudy", "tiers": {t: gpt for t in TIERS}}},
        "active_profile": active}


@pytest.fixture()
def engines(tmp_path, monkeypatch):
    """The mounted engines file (compose's DS_AGENTS_ENGINES_FILE), no local layer, the registry's state put back after,
    no network and no key read."""
    monkeypatch.setattr(registry, "_state", registry._State())
    monkeypatch.setenv("DS_AGENTS_ENGINES_LOCAL_FILE", str(tmp_path / "absent.local.json"))
    monkeypatch.delenv("ZQX_ADMIN_TEST_KEY", raising=False)

    def no_network(*args, **kwargs):
        raise AssertionError("GET /api/engines used the network")

    def no_key(*args, **kwargs):
        raise AssertionError("GET /api/engines read a key")

    monkeypatch.setattr(httpx.Client, "send", no_network)
    monkeypatch.setattr(httpx.AsyncClient, "send", no_network)
    monkeypatch.setattr(registry, "api_key", no_key)

    def write(content: dict | str) -> None:
        path = tmp_path / "ds_agents_engines.json"
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        monkeypatch.setenv("DS_AGENTS_ENGINES_FILE", str(path))

    return write


async def test_get_engines_reads_the_mounted_file_without_network_or_keys(engines):
    engines(engines_file("mixed"))
    db = Db()
    async with client_for(make_deps(db)) as client:
        status, view = await get(client, "/api/engines")
    assert status == 200 and db.queries() == []
    assert (view["profile"], view["profiles"]) == ("mixed", ["cloudy", "mixed"])
    assert view["tiers"] == {"cheap": ["lm/qwen3-8b"], "strong": ["cloud/gpt-5"], "frontier": ["cloud/gpt-5"],
                             "judge": ["cloud/gpt-5"]}
    assert view["roles"]["plan.draft"] == "cloud/claude-x > lm/qwen3-8b"            # fallback order
    assert view["roles"]["intake.classify"] == "lm/qwen3-8b" and view["roles"]["plan.review"] == "cloud/gpt-5"
    assert set(view["roles"]) == set(registry.ROLES)
    judges = sorted(registry.JUDGE_ROLES)
    assert view["warnings"] == [f"judge role {role} shares the openai family with a writer role" for role in judges]

    engines(engines_file("cloudy"))
    async with client_for(make_deps(Db())) as client:
        _, view = await get(client, "/api/engines")
    assert view["warnings"][-1] == "profile cloudy has no local engine: a local_only project's model calls cannot run"


@pytest.mark.parametrize("content", ["{", json.dumps({"providers": {}}), json.dumps(engines_file("missing"))])
async def test_a_broken_engines_file_is_503(engines, content):
    engines(content)
    async with client_for(make_deps(Db())) as client:
        answer = await get(client, "/api/engines")
    assert refusal(answer) == (503, "unavailable") and "ds_agents_engines" not in answer[1]["error"]["message"]


@pytest.mark.parametrize("body", [None, {}, {"profile": "cloudy"}])
async def test_put_engines_is_503(body):
    db = Db()
    async with client_for(make_deps(db)) as client:
        answer = await put(client, "/api/engines", body, **LOCAL)
    assert refusal(answer) == (503, "unavailable")
    assert answer[1]["error"]["message"] == "engines are read-only in the console: use the control panel"
    assert db.queries() == []


# --- GET /api/ops (M8 section 4.3) -------------------------------------------------------------------------------------------

AT = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
COUNTS = [(2, 30.5, 1, 1, 12.0, 3, 4)]


@pytest.fixture()
def ops(monkeypatch) -> list[dict]:
    """`read_health` with the api's own beat, and `ops_metrics` recording its call (the `pg` test runs the real one)."""
    calls: list[dict] = []

    async def read_health(conn):
        return [ComponentHealth("api", "up", 1.5, "api-1", None), ComponentHealth("gateway", "down", 99.0, "gw", None)], AT

    async def ops_metrics(conn, *, days, health):
        calls.append({"days": days, "health": health})
        return None

    monkeypatch.setattr(admin, "read_health", read_health)
    monkeypatch.setattr(admin, "ops_metrics", ops_metrics)
    return calls


async def test_ops_health_carries_the_api_live_polling_detail(ops):
    deps = make_deps(Db({admin.SQL_OPS: COUNTS}))
    deps.counters.update({"live_polling:ios": 3, "live_polling:failures": 1})
    async with client_for(deps) as client:
        status, body = await get(client, "/api/ops")
    view = OpsView.model_validate(body)
    assert status == 200 and view.at == AT
    assert [(h.name, h.state, h.detail) for h in view.health] == [("api", "up", "live_polling:ios=3,live_polling:failures=1"),
                                                                 ("gateway", "down", "")]
    assert (view.commands_new, view.commands_oldest_s, view.outbox_pending, view.outbox_failed, view.outbox_oldest_s,
            view.runs_active, view.steps_running) == (2, 30.5, 1, 1, 12.0, 3, 4)
    assert ops == [{"days": 7, "health": view.health}]                   # ops.js sends no days: the default


@pytest.mark.parametrize("query", ["days=0", "days=91", "days=1&days=2", "days=x"])
async def test_ops_days_is_checked(ops, query):
    db = Db({admin.SQL_OPS: COUNTS})
    async with client_for(make_deps(db)) as client:
        answer = await get(client, f"/api/ops?{query}")
    assert refusal(answer) == (400, "bad_request") and answer[1]["error"]["message"] == "invalid or unknown field: days"
    assert ops == [] and db.queries() == []
    async with client_for(make_deps(db)) as client:
        assert (await get(client, "/api/ops?days=90"))[0] == 200
    assert ops[0]["days"] == 90


async def test_ops_a_failing_metrics_query_is_500_and_never_partial(ops, monkeypatch):
    async def failing(conn, *, days, health):
        raise RuntimeError("a metrics query failed")

    monkeypatch.setattr(admin, "ops_metrics", failing)
    async with client_for(make_deps(Db({admin.SQL_OPS: COUNTS}))) as client:
        answer = await get(client, "/api/ops")
    assert refusal(answer) == (500, "internal") and set(answer[1]) == {"error"}


async def test_ops_counts_fixture_rows(pg, pg_dsn):
    pg.x("DELETE FROM core.heartbeats")
    run = pg.run(1)
    pg.run(2, status="completed")
    pg.plan(make_plan(run))
    pg.attempt(run, "stats.profile", status="running")
    for _ in range(2):
        pg.x("INSERT INTO core.commands (kind, payload, actor, created_at) VALUES ('cancel', '{}', 'cli', "
             "now() - interval '60 seconds')")
    pg.x("INSERT INTO core.commands (kind, payload, actor, status) VALUES ('cancel', '{}', 'cli', 'done')")
    for n, status in enumerate(("pending", "pending", "failed", "done", "in_flight")):
        pg.x("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, payload, status, created_at) "
             "VALUES (%s, 'tg.send', 'L1', 'gateway', '{}', %s, now() - interval '120 seconds')", (f"ops-{n}", status))
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        status, body = await get(client, "/api/ops?days=3")
    view = OpsView.model_validate(body)
    assert status == 200 and view.metrics is not None and view.metrics.days == 3
    assert (view.commands_new, view.outbox_pending, view.outbox_failed, view.runs_active, view.steps_running) == (2, 2, 1, 1, 1)
    assert view.commands_oldest_s >= 60 and view.outbox_oldest_s >= 120
    assert [h.name for h in view.health if h.name == "api"] == ["api"]


def test_the_policy_message_is_the_consoles_words():
    assert admin.POLICY_MESSAGE == POLICY_TEXT
    assert auth.PROXY_HEADERS[0] == "Cf-Ray"                             # the tunnel's header the red team sends
