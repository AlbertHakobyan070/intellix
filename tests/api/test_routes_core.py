"""The core routes' reads, writes and `home_view` (docs/contracts/M7.md sections 3.1 to 3.3, 4, 5.2, 5.3; M7-2a's acceptance,
section 13).

Every test runs with the log at DEBUG, and the autouse `watch` fixture fails it when a record holds a key or a value the
test named (section 14.1's secret rule). The hermetic tests drive the app over `Db`, `support.FakeDb` plus the answers a
test cans for the statements it expects: any other statement fails the request, so "an id is checked before any query"
is a statement count. The `pg` tests run as `dsa_api` on a clone that a second, admin connection fills.

Section 4 on every answer (section 14.1): `planted` builds a failed run under one policy with `ZQX-M7-SENTINEL` in each place
the sentinel rule names for it, and the tests read every M7-2a answer of it: the `local_only` fixture beside a `cloud_ok`
one that shows the same plants, a `cloud_ok` run whose project is then tightened (C7-2), the hash red-team (C6-1), the
command results (C6-2, C7-5) and the `redacted` fixture's failure text (S2-3). `watch` also names the sentinel, so no
record of any test holds it.

The fixtures and helpers of this package's tests live here: `tests/api/support.py` is M7-1's and is only imported."""
from __future__ import annotations

import contextlib
import functools
import hashlib
import hmac
import json
import logging
import re
from collections import deque
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from ds_agents import llm, tag_key
from ds_agents.agents.intake import match_candidates
from ds_agents.api import auth, policy
from ds_agents.api.models import (
    Accepted,
    CommandView,
    DryRunOut,
    GateView,
    HomeView,
    MeOut,
    PlanView,
    ProjectList,
    QuestionBatchView,
    RunDetail,
    RunPage,
    StepDetail,
)
from ds_agents.api.routes import core
from ds_agents.artifacts.cas import LocalCas
from ds_agents.budget.kinds import load_ledger_kinds
from ds_agents.checks.models import CheckOutcome, ChecksReport
from ds_agents.engine import questions as _questions  # noqa: F401 - registers the pump's `answer` handler
from ds_agents.engine.commands import CommandPump, PumpContext
from ds_agents.engine.gates import DeviationBody, GatePayload, PlanBody, PlanStepLine, ReviewBody, payload_sha256
from ds_agents.events.models import OutputEntry
from ds_agents.ids import run_id_for_command
from ds_agents.payloads import AnswerCommand, Cancel, Continue, GateDecisionCommand, StartRun
from ds_agents.plan.canonical import jcs
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.ir import (
    ArtifactContract,
    Budget,
    GatePolicy,
    InputBinding,
    Pins,
    PlanRevision,
    Preregistration,
    Step,
)
from tests.api import support
from tests.api.support import INITDATA_KEY, K_GATE, LOCAL_HOST, NOW, OWNER_ID, FakeDb, client_for, make_deps, pg_deps, sha

ROOT = Path(__file__).resolve().parents[2]
SENTINEL = "ZQX-M7-SENTINEL"
TOKEN = "core-routes-token-sentinel".ljust(43, "x")
POLICIES = ("cloud_ok", "redacted", "local_only")
STEP_A, STEP_B = "stats.profile", "stats.analyse"
HEX = "[0-9a-f]{64}"


@pytest.fixture(autouse=True)
def watch(caplog) -> Iterator[list[str]]:
    caplog.set_level(logging.DEBUG)
    values: list[str] = [TOKEN, SENTINEL]                               # no record holds a planted value either
    yield values
    assert support.leaks(caplog, values) == []


def run_id(n: int) -> str:
    return f"run_{n:026d}"


def gate_id(n: int) -> str:
    return f"gate_{n:026d}"


def batch_id(n: int) -> str:
    return f"b_{n:026d}"


def key(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def tag(digest: str, k: bytes = K_GATE) -> str:
    return hmac.new(k, digest.encode("ascii"), "sha256").hexdigest()


async def get(client, path: str, token: str = TOKEN, **headers: str) -> tuple[int, Any]:
    response = await client.get(path, headers={"Authorization": f"Bearer {token}", **headers})
    return response.status, await response.json()


async def post(client, path: str, body: Any = None, *, data: bytes | None = None, idem: str | None = None) -> tuple[int, Any]:
    kwargs = {"data": data} if data is not None else {"json": body}
    headers = {"Authorization": f"Bearer {TOKEN}"} | ({} if idem is None else {"Idempotency-Key": idem})
    response = await client.post(path, headers=headers, **kwargs)
    return response.status, await response.json()


def refusal(answer: tuple[int, Any]) -> tuple[int, str]:
    status, body = answer
    assert set(body) == {"error"} and set(body["error"]) == {"code", "message"}, body
    return status, body["error"]["code"]


# --- the fake pool: FakeDb plus canned answers -------------------------------------------------------------------------------


class _Rows:
    def __init__(self, rows: list[tuple]) -> None:
        self._rows = list(rows)

    async def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None

    async def fetchall(self) -> list[tuple]:
        return list(self._rows)


class _Conn:
    def __init__(self, inner: Any, db: Db) -> None:
        self._inner, self._db = inner, db

    def transaction(self):
        return self._inner.transaction()

    async def execute(self, sql: str, params: Any = ()) -> Any:
        if sql in self._db.answers:
            self._db.statements.append(sql)
            self._db.calls.append((sql, params))
            rows = self._db.answers[sql]
            return _Rows(rows.popleft() if isinstance(rows, deque) else rows)      # a deque: one answer per call
        return await self._inner.execute(sql, params)       # api.auth's five; any other statement fails the request

    @contextlib.asynccontextmanager
    async def cursor(self, **_: Any) -> AsyncIterator[_Conn]:
        yield self


class Db(FakeDb):
    """`FakeDb` with one signed-in session and `answers`: the rows of each statement a test expects, by its text."""

    def __init__(self, answers: dict[str, list[tuple]] | None = None, *, local: bool = False) -> None:
        super().__init__()
        self.answers = answers or {}
        self.calls: list[tuple[str, Any]] = []                           # each canned statement with its parameters
        self.sessions[sha(TOKEN)] = {"user_id": OWNER_ID, "created_at": NOW, "expires_at": NOW + timedelta(hours=1),
                                     "revoked": False, "revoked_at": None, "local": local}

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[_Conn]:
        async with super().connection() as inner:
            yield _Conn(inner, self)

    def queries(self) -> list[str]:
        """Every statement but the session check."""
        return [s for s in self.statements if s != auth.SQL_CHECK]


# --- GET /api/me (S3-4, FC-10) -----------------------------------------------------------------------------------------------


async def test_me_carries_the_upload_limit_and_local_is_false_for_a_telegram_session():
    db = Db({core.SQL_SETTING: []})
    async with client_for(make_deps(db, upload_max_bytes=12345, public_url="https://console.example.invalid")) as client:
        status, body = await get(client, "/api/me", Host=LOCAL_HOST)
    me = MeOut.model_validate(body)
    assert status == 200 and me.local is False                       # a local request, but a Telegram session (S3-4)
    assert (me.user_id, me.upload_max_bytes, me.public_url) == (OWNER_ID, 12345, "https://console.example.invalid")
    assert me.session_expires_at == NOW + timedelta(hours=1) and me.version
    assert me.appearance.model_dump() == {"mode": "follow_telegram", "light": "lab-day", "dark": "lab-night", "pinned": None,
                                          "studio_quality": "auto"}


async def test_me_is_local_only_for_a_local_session_on_a_local_request_and_reads_the_stored_appearance():
    db = Db({core.SQL_SETTING: [({"mode": "pinned", "pinned": "noetrix-ink"},)]}, local=True)
    async with client_for(make_deps(db)) as client:
        status, body = await get(client, "/api/me", Host=LOCAL_HOST)
    me = MeOut.model_validate(body)
    assert status == 200 and me.local is True and (me.appearance.mode, me.appearance.pinned) == ("pinned", "noetrix-ink")


# --- ids, queries and bodies are checked before any query (section 3.1; the lead's rulings) -------------------------------


@pytest.mark.parametrize("path", [
    "/api/runs/run_bad", "/api/runs/RUN_00000000000000000000000001", f"/api/runs/{run_id(1)}x", "/api/runs/run_bad/plan",
    f"/api/runs/{run_id(1)}/steps/Bad!", f"/api/runs/{run_id(1)}/steps/nodot", "/api/runs/run_bad/steps/stats.profile",
    f"/api/runs/{run_id(1)}/steps/{'a.' + 'b' * 127}", "/api/gates/gate_x", f"/api/gates/q_{1:026d}",
    f"/api/gates/{gate_id(1)}0", "/api/commands/abc", "/api/commands/-1", "/api/commands/1.5", f"/api/commands/{'9' * 19}"])
async def test_a_malformed_id_is_404_before_any_query(path):
    db = Db()
    async with client_for(make_deps(db)) as client:
        assert refusal(await get(client, path)) == (404, "not_found")
    assert db.queries() == []


@pytest.mark.parametrize(("path", "field"), [
    (f"/api/home?poll={SENTINEL}", "poll"), ("/api/home?poll=ios&poll=ios", "poll"), (f"/api/home?{SENTINEL}=1", "?"),
    ("/api/runs?limit=0", "limit"), ("/api/runs?limit=201", "limit"), (f"/api/runs?limit={SENTINEL}", "limit"),
    (f"/api/runs?status={SENTINEL}", "status"), (f"/api/runs?before={SENTINEL}", "before"),
    (f"/api/runs?tier={SENTINEL}", "tier"), (f"/api/runs?project={SENTINEL}", "project"), ("/api/runs?unknown=1", "unknown"),
    (f"/api/runs/{run_id(1)}/plan?revision=0", "revision"), (f"/api/runs/{run_id(1)}/plan?revision={SENTINEL}", "revision"),
    (f"/api/me?{SENTINEL}=1", "?"), ("/api/projects?x=1", "x"), (f"/api/gates/{gate_id(1)}?x=1", "x"),
    ("/api/commands/1?x=1", "x"), (f"/api/runs/{run_id(1)}?x=1", "x"), (f"/api/runs/{run_id(1)}/steps/{STEP_A}?x=1", "x")])
async def test_a_bad_query_is_400_naming_the_field_and_never_the_value(path, field):
    db = Db()
    deps = make_deps(db)
    async with client_for(deps) as client:
        status, body = await get(client, path)
    assert refusal((status, body)) == (400, "bad_request")
    message = body["error"]["message"]
    assert field in message.split(": ", 1)[1].split(", ") and SENTINEL not in message
    assert db.queries() == [] and deps.counters == {}


@pytest.mark.parametrize(("data", "field"), [
    (b"{not json", "body"), (b"[1]", "body"), (b"", "body"), (b'{"text": 1}', "text"), (b'{"text": "x", "files": []}', "files"),
    (b'{"text": "x", "attachments": 21}', "attachments"), (b'{"text": "x", "project_id": "ZQX-M7-SENTINEL"}', "project_id"),
    (b'{"text": "x", "ZQX-M7-SENTINEL": 1}', "?"), (b'{"attachments": 1}', "text"), (b'\xff\xfe', "body")])
async def test_a_bad_dry_run_body_is_400_naming_the_field_and_no_validation_error_escapes(data, field, caplog):
    db = Db()
    async with client_for(make_deps(db)) as client:
        status, body = await post(client, "/api/requests/dry_run", data=data)
    assert refusal((status, body)) == (400, "bad_request")
    message = body["error"]["message"]
    assert field in message.split(": ", 1)[1].split(", ") and SENTINEL not in message
    assert db.queries() == [] and not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_a_dry_run_body_over_64_kib_is_413():
    async with client_for(make_deps(Db())) as client:
        status, body = await post(client, "/api/requests/dry_run", {"text": "x" * 70_000})
    assert (status, body["error"]["code"]) == (413, "bad_request")


@pytest.mark.parametrize("method", ["put", "delete", "patch"])
async def test_an_unknown_method_on_a_known_path_is_404(method):
    async with client_for(make_deps(Db())) as client:
        response = await getattr(client, method)("/api/home", headers={"Authorization": f"Bearer {TOKEN}"})
        assert (response.status, (await response.json())["error"]["code"]) == (404, "not_found")


# --- POST /api/requests/dry_run (M7-D2; section 8.1's catalogue) --------------------------------------------------------------


@pytest.fixture()
def catalogue(monkeypatch):
    """The catalogue as section 8.1 mounts it: `cookbooks`, `skills` and `contracts` flat under the home, the container
    view (`load_catalogue(paths().cookbooks.parent)`, as the orchestrator loads it). No model answers."""
    monkeypatch.setenv("DS_AGENTS_HOME", str(ROOT))
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")

    def no_model(*args, **kwargs):
        raise AssertionError("the dry run called a model")

    monkeypatch.setattr(llm, "complete", no_model)
    monkeypatch.setattr(llm, "acomplete", no_model)
    core._load_catalogue.cache_clear()
    yield load_catalogue(ROOT)
    core._load_catalogue.cache_clear()


def a_t1_request(loaded) -> str:
    spec = next(c.spec for _, c in sorted(loaded.cookbooks.items()) if c.spec.status == "stable" and c.spec.tier_min == "T1"
                and c.spec.match.keywords)
    return f"please do this: {spec.match.keywords[0]}"


async def test_the_dry_run_says_rules_calls_no_model_and_its_cap_is_the_tiers_default(catalogue):
    text = a_t1_request(catalogue)
    wanted = tuple(c.id for c in match_candidates(text, catalogue))
    assert wanted
    caps = load_ledger_kinds()["llm_usd"].caps
    db = Db({core.SQL_SETTING: [("chat",)], policy._PROJECT: [("redacted",)]})
    async with client_for(make_deps(db)) as client:
        status, body = await post(client, "/api/requests/dry_run", {"text": text})
        out = DryRunOut.model_validate(body)
        assert status == 200 and (out.source, out.missing_params, out.cookbooks) == ("rules", (), wanted)
        assert body["missing_params"] == [] and out.data_policy == "redacted" and out.confidence == 0.5
        assert out.estimate.model_dump() == {"cap_usd": float(caps[out.tier]), "eta_p50_s": None, "eta_p80_s": None,
                                             "eta_source": None}
        assert db.queries() == [core.SQL_SETTING, policy._PROJECT]       # the default project, then its policy (section 4)

        for request, tier in (({"text": "hello there", "project_id": "demo"}, "T0"),
                              ({"text": "hello there", "project_id": "demo", "attachments": 1}, "T1")):
            status, body = await post(client, "/api/requests/dry_run", request)
            out = DryRunOut.model_validate(body)
            assert status == 200 and (out.tier, out.estimate.cap_usd, out.cookbooks) == (tier, float(caps[tier]), ())
        assert db.queries()[2:] == [policy._PROJECT, policy._PROJECT]    # a named project: no setting is read


async def test_the_dry_run_of_an_unknown_project_is_404_and_of_an_unmounted_catalogue_503(catalogue, monkeypatch, tmp_path):
    async with client_for(make_deps(Db({policy._PROJECT: []}))) as client:
        assert refusal(await post(client, "/api/requests/dry_run", {"text": "x", "project_id": "nope"})) == (404, "not_found")
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))                  # no cookbooks, skills or contracts there
    core._load_catalogue.cache_clear()
    async with client_for(make_deps(Db({policy._PROJECT: [("cloud_ok",)]}))) as client:
        answer = await post(client, "/api/requests/dry_run", {"text": "x", "project_id": "demo"})
    assert refusal(answer) == (503, "unavailable") and str(tmp_path) not in answer[1]["error"]["message"]


# --- GET /api/home?poll= (FC-6, F2-5) ----------------------------------------------------------------------------------------


async def test_home_calls_home_view_and_poll_counts_the_named_degradation(monkeypatch):
    seen = []

    async def builder(conn, deps):
        seen.append((conn, deps))
        return HomeView.model_validate({"at": NOW, "active": [], "recent": [], "waiting": [], "health": [],
                                        "spend": {"today_usd": 0.0, "cap_usd": None, "warn": False}})

    monkeypatch.setattr(core, "home_view", builder)                      # the one builder of both Home routes (section 5.3)
    deps = make_deps(Db())
    async with client_for(deps) as client:
        status, body = await get(client, "/api/home")
        assert status == 200 and HomeView.model_validate(body).at == NOW and deps.counters == {}      # a plain read
        for poll in ("ios", "ios", "quick_tunnel", "failures"):
            assert (await get(client, f"/api/home?poll={poll}"))[0] == 200
        assert (await get(client, "/api/home?poll="))[0] == 200          # an empty value is no value
    assert deps.counters == {"live_polling:ios": 2, "live_polling:quick_tunnel": 1, "live_polling:failures": 1}
    assert len(seen) == 6 and all(d is deps for _, d in seen)


# --- pg: the fixtures --------------------------------------------------------------------------------------------------------


def step(sid: str, kind: str = "agent_task", **fields: Any) -> Step:
    base = dict(id=sid, title=f"Title of {sid}", kind=kind, budget=Budget(usd=1.0, tokens=1000, wall_s=600), **fields)
    if kind == "agent_task":
        base["agent"] = "analyst"
    return Step(**base)


def make_plan(run: str, *, project: str = "demo", revision: int = 1, policy: str = "cloud_ok", note: str = SENTINEL,
              preregistration: Preregistration | None = None) -> PlanRevision:
    steps = (
        step(STEP_A, kind="tool", tool="profiler.profile", outputs=(ArtifactContract(name="profile", kind="profile.json"),)),
        step(STEP_B, depends_on=(STEP_A,), desk="analyst.stats", skills=("stats",),
             inputs=(InputBinding(name="profile", source=f"{STEP_A}.profile"), InputBinding(name="data", source="run.data")),
             outputs=(ArtifactContract(name="result", kind="result.json"),
                      ArtifactContract(name="report", kind="report.md", deliverable=True))))
    return PlanRevision(
        run_id=run, project=project, revision=revision, parent_revision=None if revision == 1 else revision - 1, reason="t1",
        tier="T1", goal="compare", success_criteria=(), data_policy=policy,
        pins=Pins(engines_snapshot="e" * 64, cookbooks=(), skills=(), tables=(), images=(), seed_root=7),
        params={"stats.ab_test": {"alpha": 0.05, "note": note}}, inputs=(), budgets=Budget(usd=2.0, tokens=0, wall_s=3600),
        policy=GatePolicy(auto_approve_max_usd=1.0), preregistration=preregistration, steps=steps)


def plan_gate(run: str, revision: int = 1, note: str = SENTINEL) -> GatePayload:
    body = PlanBody(steps=(PlanStepLine(id=STEP_A, title="Profile", level="L1", usd=0.2),), side_effects=(), budget_usd=1.0,
                    preregistration={"hypotheses": [note]})
    return GatePayload(kind="plan", title="Approve the plan", prompt="Approve?", run_id=run, revision=revision, step_id=None,
                       body=body)


class Pg:
    """The admin's hands on the clone: one autocommit connection that fills what the api then reads as `dsa_api`."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self.conn = psycopg.connect(dsn, autocommit=True)

    def x(self, sql: str, params: Any = ()) -> list[tuple]:
        cur = self.conn.execute(sql, params)
        return cur.fetchall() if cur.description else []

    def session(self, *, local: bool = False) -> None:
        self.x("INSERT INTO core.sessions (token_sha256, user_id, expires_at, local) "
               "VALUES (%s, %s, now() + interval '1 hour', %s)", (sha(TOKEN), OWNER_ID, local))

    def project(self, project: str = "demo", data_policy: str = "cloud_ok", age_s: int = 0) -> None:
        self.x("INSERT INTO core.projects (id, title, goal, data_policy, created_at) "
               "VALUES (%s, %s, 'A goal', %s, now() - %s * interval '1 second')",
               (project, f"Project {project}", data_policy, age_s))

    def run(self, n: int, project: str = "demo", *, tier: str = "T1", status: str = "running", data_policy: str = "cloud_ok",
            budget: dict | None = None, age_s: int = 0, origin: str = "telegram") -> str:
        self.x("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile, "
               "budget, created_at, finished_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'free-proxy', %s, "
               "now() - %s * interval '1 second', CASE WHEN %s THEN now() END)",
               (run_id(n), project, tier, status, f"Run {n}", Jsonb({"text": f"request {n}", "actor": "owner:1"}), origin,
                data_policy, Jsonb(budget or {}), age_s, status in ("completed", "failed", "cancelled")))
        return run_id(n)

    def gate(self, n: int, run: str, payload: GatePayload | None = None, *, hidden: bool = False, step: str | None = None,
             age_s: int = 0) -> tuple[str, str]:
        payload = payload or plan_gate(run)
        digest = payload_sha256(payload)
        self.x("INSERT INTO core.gates (id, run_id, revision, step_id, kind, payload, payload_sha256, default_action, "
               "deadline_at, created_at, hidden_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'approve', now() + interval '1 hour', "
               "now() - %s * interval '1 second', CASE WHEN %s THEN now() END)",
               (gate_id(n), run, payload.revision, step, payload.kind, Jsonb(payload.model_dump(mode="json")), digest, age_s,
                hidden))
        return gate_id(n), digest

    def question(self, n: int, batch: int, run: str, text: str, *, options: tuple[str, ...] = (), status: str = "open",
                 hidden: bool = False, default: str | None = None, answer: Any = None, age_s: int = 0) -> str:
        self.x("INSERT INTO core.questions (id, batch_id, run_id, question, options, default_option, consequence, status, "
               "answer, deadline_at, created_at, hidden_at) VALUES (%s, %s, %s, %s, %s, %s, 'Default applies', %s, %s, "
               "now() + interval '2 hours', now() - %s * interval '1 second', CASE WHEN %s THEN now() END)",
               (f"q_{n:026d}", batch_id(batch), run, text, Jsonb([{"id": o, "label": o.upper()} for o in options]), default,
                status, None if answer is None else Jsonb(answer), age_s, hidden))
        return f"q_{n:026d}"

    def ledger(self, run: str, call: str, phase: str, qty: str, *, step: str | None = None, yesterday: bool = False,
               model: str | None = None, usage: dict | None = None, kind: str = "llm_usd") -> None:
        self.x("INSERT INTO core.ledger (ts, run_id, step_id, call_key, kind, phase, qty, model, usage) VALUES "
               "(CASE WHEN %s THEN date_trunc('day', now(), 'UTC') - interval '1 hour' ELSE now() END, %s, %s, %s, %s, %s, %s, "
               "%s, %s)", (yesterday, run, step, call if len(call) == 64 else key(call), kind, phase, qty, model,
                           None if usage is None else Jsonb(usage)))

    def event(self, run: str, kind: str, data: dict, *, step: str | None = None, attempt: int | None = None,
              level: str = "info", summary: str = "") -> None:
        self.x("SELECT core.append_event(p_run => %s, p_kind => %s, p_actor => 'system', p_data => %s, p_step => %s, "
               "p_attempt => %s, p_level => %s, p_summary => %s)", (run, kind, Jsonb(data), step, attempt, level, summary))

    def plan(self, plan: PlanRevision, *, status: str = "approved", digest: str = "9" * 64) -> None:
        self.x("INSERT INTO core.plan_revisions (run_id, revision, parent_revision, digest, ir, reason, status, approved_by, "
               "locked_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'owner:1', now())",
               (plan.run_id, plan.revision, plan.parent_revision, digest, Jsonb(plan.model_dump(mode="json")), plan.reason,
                status))
        self.x("UPDATE core.runs SET current_revision = %s WHERE id = %s", (plan.revision, plan.run_id))

    def attempt(self, run: str, step_id: str, *, revision: int = 1, attempt: int = 1, status: str = "succeeded",
                outputs: tuple[tuple[str, str], ...] = (), degradation: str | None = None, error: dict | None = None,
                project: str = "demo") -> None:
        entries = [{"name": name, "alias": f"art://{project}/{run}/{step_id}/{name}", "sha256": digest}
                   for name, digest in outputs]
        self.x("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, resource, "
               "outputs, degradation, error, started_at, finished_at) VALUES (%s, %s, %s, %s, %s, %s, 'x', 'batch', %s, %s, %s, "
               "now() - interval '1 minute', now())",
               (run, revision, step_id, attempt, key(f"{run}{step_id}{attempt}"), status, Jsonb(entries), degradation,
                None if error is None else Jsonb(error)))

    def call(self, run: str, step_id: str, seq: int, *, kind: str, name: str, request: str, response: str | None,
             attempt: int = 1, revision: int = 1, status: str = "ok") -> str:
        call_key = key(f"{run}:{step_id}:{attempt}:{seq}")
        self.x("INSERT INTO core.journal (call_key, run_id, revision, step_id, attempt, call_seq, kind, name, side_effect, "
               "request_sha256, response_sha256, status, epoch, finished_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'L1', %s, "
               "%s, %s, 1, CASE WHEN %s THEN now() END)",
               (call_key, run, revision, step_id, attempt, seq, kind, name, request, response, status, status != "issued"))
        return call_key

    def command(self, kind: str, payload: dict, *, actor: str = f"console:{OWNER_ID}", run: str | None = None,
                status: str = "new", result: dict | None = None) -> tuple[int, int]:
        return self.x("INSERT INTO core.commands (kind, run_id, payload, actor, status, result, done_at) VALUES "
                      "(%s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END) "
                      "RETURNING id, floor(extract(epoch FROM created_at) * 1000)::bigint",
                      (kind, run, Jsonb(payload), actor, status, None if result is None else Jsonb(result),
                       status in ("done", "rejected")))[0]


@pytest.fixture()
def pg(pg_dsn) -> Iterator[Pg]:
    hands = Pg(pg_dsn)
    hands.session()
    try:
        yield hands
    finally:
        hands.conn.close()


def numbers(pg: Pg) -> str:
    """F2-10, F2-3: a default-budget T1 run with a committed call, a commit of yesterday (UTC), an open reservation and a
    released one, and two check events of one check id."""
    pg.project()
    run = pg.run(1)
    pg.plan(make_plan(run))
    pg.attempt(run, STEP_B)
    for call, phases in (("committed", ("reserve", "commit")), ("open", ("reserve",)), ("released", ("reserve", "release"))):
        for phase in phases:
            qty = {"committed": {"reserve": "0.20", "commit": "0.10"}, "open": {"reserve": "0.05"},
                   "released": {"reserve": "0.30", "release": "0.30"}}[call][phase]
            pg.ledger(run, call, phase, qty, step=STEP_B)
    pg.ledger(run, "old", "commit", "0.40", yesterday=True)
    pg.ledger(run, "calls", "commit", "3", kind="llm_calls")            # another kind: never money
    pg.ledger(run, "open-calls", "reserve", "7", kind="llm_calls")      # nor is its open reservation reserved_usd
    pg.event(run, "check.fail", {"revision": 1, "attempt": 1, "check_id": "stats.srm", "detail": "first"}, step=STEP_B, attempt=1)
    pg.event(run, "check.pass", {"revision": 1, "attempt": 1, "check_id": "stats.srm", "detail": "then"}, step=STEP_B, attempt=1)
    pg.event(run, "check.warn", {"revision": 1, "attempt": 1, "check_id": "stats.power", "detail": "low"}, step=STEP_B, attempt=1)
    return run


# --- pg: me, projects --------------------------------------------------------------------------------------------------------


async def test_pg_me_session_expires_at_is_the_session_rows(pg, pg_dsn, watch):
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        (epoch,) = pg.x("SELECT floor(extract(epoch FROM now()))::bigint")[0]
        raw = support.sign_init_data(support.init_fields(auth_date=epoch))
        watch.append(raw)
        response = await client.post("/api/session", headers={"Authorization": f"tma {raw}"})
        session = await response.json()
        watch.append(session["token"])
        status, body = await get(client, "/api/me", session["token"])
        ((expires_at, local),) = pg.x("SELECT expires_at, local FROM core.sessions WHERE token_sha256 = %s",
                                      (sha(session["token"]),))
        me = MeOut.model_validate(body)
        assert status == 200 and me.session_expires_at == expires_at and me.local is local is False       # R3-7, S3-4
        assert me.upload_max_bytes == deps.config.upload_max_bytes and me.appearance.light == "lab-day"
        pg.x("INSERT INTO core.settings (key, value, updated_by) VALUES ('console.appearance', %s, 'owner:1')",
             (Jsonb({"mode": "pinned", "pinned": "noetrix-ink", "studio_quality": "2d"}),))
        me = MeOut.model_validate((await get(client, "/api/me", session["token"]))[1])
        assert (me.appearance.pinned, me.appearance.studio_quality, me.appearance.dark) == ("noetrix-ink", "2d", "lab-night")


async def test_pg_the_project_list_reads_core_projects_and_marks_exactly_the_default(pg, pg_dsn):
    pg.project("demo", "local_only", age_s=60)
    pg.project("other", age_s=30)
    pg.x("UPDATE core.projects SET created_at = now() WHERE id = 'chat'")        # 0012's seed, dated by the template
    pg.project("bench-redacted")                                                  # bench* projects are never listed (M8-D40)
    pg.project("benchmarks", age_s=90)
    pg.run(1, "demo", age_s=50)
    pg.run(2, "demo", age_s=40)
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        status, body = await get(client, "/api/projects")
        cards = ProjectList.model_validate(body).projects
        assert status == 200 and [c.project_id for c in cards] == ["chat", "other", "demo", "benchmarks"]     # newest first
        assert [c.default for c in cards] == [True, False, False, False]                                  # 0012's seed
        demo = cards[2]
        assert (demo.title, demo.goal, demo.data_policy, demo.runs) == ("Project demo", "A goal", "local_only", 2)
        assert demo.last_run_at == pg.x("SELECT created_at FROM core.runs WHERE id = %s", (run_id(2),))[0][0]
        assert (cards[1].runs, cards[1].last_run_at) == (0, None)
        pg.x("UPDATE core.settings SET value = '\"demo\"' WHERE key = 'projects.default'")                # R3-2
        cards = ProjectList.model_validate((await get(client, "/api/projects"))[1]).projects
        assert {c.project_id: c.default for c in cards} == {"chat": False, "other": False, "demo": True, "benchmarks": False}
        pg.x("DELETE FROM core.settings WHERE key = 'projects.default'")
        cards = ProjectList.model_validate((await get(client, "/api/projects"))[1]).projects
        assert not any(c.default for c in cards)


# --- pg: Home, the numbers, needs_you (F2-10, F2-3, LR5, section 16.14) ------------------------------------------------------


async def test_pg_home_numbers_needs_you_hidden_rows_and_the_apis_health_item(pg, pg_dsn):
    run = numbers(pg)
    capped = pg.run(2, budget={"llm_usd": 1.5}, tier="T2", age_s=10)
    done = [pg.run(n, status="completed", age_s=100 + n) for n in range(3, 10)]
    shown, _ = pg.gate(1, run, age_s=30)
    pg.gate(2, run, hidden=True, age_s=40)
    pg.question(1, 1, run, "alpha: which level? " + "x" * 200, age_s=50)
    pg.question(2, 1, run, "second of the batch", age_s=50)
    pg.question(3, 2, run, "hidden", hidden=True, age_s=60)
    pg.question(4, 3, capped, "answered", status="answered", answer={"option": None, "value": 1}, age_s=70)
    caps = load_ledger_kinds()["llm_usd"].caps
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        status, body = await get(client, "/api/home")
        home = HomeView.model_validate(body)
        assert status == 200 and [c.run_id for c in home.active] == [run, capped]                         # newest first
        assert [c.run_id for c in home.recent] == done[:5]                                                # the 5 newest terminal
        card, other = home.active
        assert (card.needs_you, card.status, card.status_label) == (2, "running", "waiting for your approval")
        assert (other.needs_you, other.status_label) == (0, "running")
        assert (card.usd, card.reserved_usd, card.cap_usd) == (0.5, 0.05, float(caps["T1"]))              # the tier's default
        assert (other.usd, other.reserved_usd, other.cap_usd) == (0.0, 0.0, 1.5)                          # its own budget
        assert (card.title, card.tier, card.project_id, card.origin, card.data_policy) == ("Run 1", "T1", "demo", "telegram",
                                                                                           "cloud_ok")
        assert home.recent[0].status_label == "done" and home.recent[0].finished_at is not None and card.finished_at is None
        assert [(w.object, w.id, w.gate_kind) for w in home.waiting] == [("questions", batch_id(1), None),
                                                                         ("gate", shown, "plan")]
        batch, gate = home.waiting                                                                        # oldest first
        assert batch.title == ("alpha: which level? " + "x" * 200)[:120] and gate.title == "Approve the plan"
        assert batch.run_id == gate.run_id == run and gate.deadline_at is not None and batch.deadline_at is not None
        assert home.spend.model_dump() == {"today_usd": pytest.approx(0.15), "cap_usd": 10.0, "warn": False}
        assert [(h.name, h.state, h.detail) for h in home.health] == [
            ("gateway", "absent", ""), ("orchestrator", "absent", ""), ("api", "absent", "")]

        assert (await get(client, "/api/home?poll=ios"))[0] == 200 == (await get(client, "/api/home?poll=ios"))[0]
        deps.counters["live_polling:failures"] = 0                       # a zero counter is not named (LR5)
        deps.counters["sessions_created"] = 9                            # nor any other counter
        polled = HomeView.model_validate((await get(client, "/api/home?poll=quick_tunnel"))[1])
        assert [h.detail for h in polled.health if h.name == "api"] == ["live_polling:ios=2,live_polling:quick_tunnel=1"]

        async with deps.pool.connection() as conn:                       # the builder M7-3's stream imports: the same Home
            built = await core.home_view(conn, deps)
        assert built.model_dump(exclude={"at"}) == polled.model_dump(exclude={"at"})

        pg.x("UPDATE core.settings SET value = '0.18' WHERE key = 'budget.daily_usd'")                    # 0.15 >= 0.8 * 0.18
        spend = HomeView.model_validate((await get(client, "/api/home"))[1]).spend
        assert (spend.cap_usd, spend.warn) == (0.18, True)
        pg.x("DELETE FROM core.settings WHERE key = 'budget.daily_usd'")
        spend = HomeView.model_validate((await get(client, "/api/home"))[1]).spend
        assert (spend.cap_usd, spend.warn) == (None, False)


async def test_pg_home_health_names_services_and_the_orchestrators_probes(pg, pg_dsn):
    detail = {"version": "1", "pid": 1, "started_at": "2026-06-01T10:00:00+00:00",
              "probes": {"noetrix": {"ok": False, "ms": 12, "detail": "timeout", "at": "2026-06-01T10:00:00+00:00"},
                         "argus": {"ok": True, "at": "2026-06-01T10:00:00+00:00"}}}
    pg.x("INSERT INTO core.heartbeats (service, instance, detail) VALUES ('orchestrator', 'a', %s)", (Jsonb(detail),))
    pg.x("INSERT INTO core.heartbeats (service, instance, beat_at, detail) VALUES ('api', 'a', now() - interval '10 minutes', "
         "%s)", (Jsonb({"version": "1", "pid": 2, "started_at": "2026-06-01T10:00:00+00:00"}),))
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        deps.counters["live_polling:failures"] = 4
        health = HomeView.model_validate((await get(client, "/api/home"))[1]).health
    assert [(h.name, h.state, h.detail) for h in health] == [
        ("gateway", "absent", ""), ("orchestrator", "up", ""), ("probe:argus", "up", ""), ("probe:noetrix", "down", "timeout"),
        ("api", "down", "live_polling:failures=4")]
    assert health[0].age_s is None and 0 <= health[1].age_s < 60 and health[4].age_s >= 600 and health[3].age_s > 0



def test_the_waiting_reads_skip_every_terminal_run():
    """L-154, L-155: a resumable cancel keeps its open gates and questions for /continue (M3a-D29), so the waiting list (Home and
    a run's page) reads only the items of a run that is not terminal; the `pg` test below proves it on rows."""
    for sql in (core._WAITING_GATES, core._WAITING_BATCHES):
        assert f"r.status NOT IN {core._TERMINAL}" in sql


def test_a_terminal_runs_card_never_needs_you():
    """`needs_you` and `waiting` share one predicate (M7 section 3.3): a terminal run's card counts 0, so Home's Recent list never
    labels a cancelled run 'waiting for your approval' while its Waiting list is empty (review of L-155)."""
    assert f"CASE WHEN r.status IN {core._TERMINAL} THEN 0 ELSE" in core._CARDS


async def test_pg_waiting_never_lists_an_item_of_a_terminal_run(pg, pg_dsn):
    pg.project()
    live = pg.run(1, age_s=10)
    ended = [pg.run(n, status=s, age_s=10 + n) for n, s in ((2, "cancelled"), (3, "failed"), (4, "completed"))]
    shown, _ = pg.gate(1, live, age_s=30)
    pg.question(1, 1, live, "Step viz.chart.plot failed (error). Retry, skip or abort?", options=("retry", "skip", "abort"),
                age_s=40)
    for n, run in enumerate(ended, start=2):                     # the rows a cancel `now` left open (4 such rows live)
        pg.gate(n, run, plan_gate(run), age_s=50)
        pg.question(n, n, run, "Step viz.chart.plot failed (error). Retry, skip or abort?", options=("retry", "skip", "abort"),
                    age_s=50)
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        home = HomeView.model_validate((await get(client, "/api/home"))[1])
        assert [(w.object, w.id, w.run_id) for w in home.waiting] == [("questions", batch_id(1), live), ("gate", shown, live)]
        for run in ended:
            detail = RunDetail.model_validate((await get(client, f"/api/runs/{run}"))[1])
            assert detail.waiting == () and detail.run.needs_you == 0 and detail.run.status_label != "waiting for your approval"
        assert {c.run_id: c.needs_you for c in home.recent} == dict.fromkeys(ended, 0)
        pg.x("UPDATE core.runs SET status = 'created', finished_at = NULL WHERE id = %s", (ended[0],))   # /continue
        home = HomeView.model_validate((await get(client, "/api/home"))[1])
        assert {w.run_id for w in home.waiting} == {live, ended[0]} and len(home.waiting) == 4


# --- pg: GET /api/runs (keyset) ------------------------------------------------------------------------------------------------


async def test_pg_runs_page_by_keyset_newest_first_and_filter(pg, pg_dsn):
    pg.project()
    pg.project("other", "redacted")
    statuses = ("running", "completed", "failed", "cancelled", "awaiting_gate", "paused", "completed")
    runs = [pg.run(n, "other" if n == 4 else "demo", status=s, tier="T2" if n in (2, 3) else "T1", age_s=n * 10,
                   data_policy="local_only" if n == 7 else "cloud_ok")
            for n, s in enumerate(statuses, start=1)]
    assert core._RunsQuery().limit == 50 and (core.ACTIVE_MAX, core.RECENT_MAX) == (20, 5)                # sections 3.1, 3.3
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        async def page(query: str) -> RunPage:
            status, body = await get(client, f"/api/runs{query}")
            assert status == 200, body
            return RunPage.model_validate(body)

        whole = await page("")
        assert [c.run_id for c in whole.runs] == runs and whole.next_before is None                       # default limit 50
        assert [c.data_policy for c in whole.runs] == [                  # the stricter of the project's and the run's own
            "cloud_ok", "cloud_ok", "cloud_ok", "redacted", "cloud_ok", "cloud_ok", "local_only"]
        seen, before = [], ""
        for _ in range(4):
            got = await page(f"?limit=3{before}")
            seen += [c.run_id for c in got.runs]
            if got.next_before is None:
                break
            assert got.next_before == got.runs[-1].run_id and len(got.runs) == 3
            before = f"&before={got.next_before}"
        assert seen == runs
        assert (await page(f"?limit=200&before={runs[-1]}")).runs == ()
        assert (await page(f"?before={run_id(999)}")).runs == ()                                          # no such run: nothing
        assert [c.run_id for c in (await page("?status=active")).runs] == [runs[0], runs[4], runs[5]]
        assert [c.run_id for c in (await page("?status=completed")).runs] == [runs[1], runs[6]]
        assert [c.run_id for c in (await page("?status=failed")).runs] == [runs[2]]
        assert [c.run_id for c in (await page("?status=cancelled")).runs] == [runs[3]]
        assert [c.run_id for c in (await page("?tier=T2&status=")).runs] == [runs[1], runs[2]]
        other = (await page("?project=other")).runs
        assert [(c.run_id, c.data_policy) for c in other] == [(runs[3], "redacted")]                      # the effective one
        assert [c.run_id for c in (await page("?project=demo&tier=T1&status=completed&limit=1")).runs] == [runs[6]]


# --- pg: GET /api/runs/{run} ---------------------------------------------------------------------------------------------------


async def test_pg_run_detail_counts_a_check_once_by_its_last_event_and_names_degradations(pg, pg_dsn):
    run = numbers(pg)
    digest = key("profile")
    pg.attempt(run, STEP_A, status="degraded", outputs=(("profile", digest),), degradation="no_profile")
    pg.event(run, "service.degraded", {"service": "gateway_cards", "reason": "gate_card_no_chat"})
    pg.event(run, "service.degraded", {"service": "gateway_cards", "reason": "gate_card_no_chat"})
    pg.event(run, "service.degraded", {"service": "x", "reason": f"free text {SENTINEL}"})
    shown, _ = pg.gate(1, run)
    pg.gate(2, run, hidden=True)
    pg.x("UPDATE core.artifacts SET published_path = NULL")
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        status, body = await get(client, f"/api/runs/{run}")
        detail = RunDetail.model_validate(body)
        assert status == 200 and detail.checks.model_dump() == {"passed": 1, "warned": 1, "failed": 0}
        assert (detail.run.run_id, detail.run.needs_you, detail.run.status_label) == (run, 1, "waiting for your approval")
        assert (detail.run.usd, detail.run.reserved_usd) == (0.5, 0.05)
        assert detail.run.cap_usd == float(load_ledger_kinds()["llm_usd"].caps["T1"])
        assert (detail.request_text, detail.current_revision, detail.published_path) == ("request 1", 1, None)
        assert detail.last_seq == pg.x("SELECT last_seq FROM core.runs WHERE id = %s", (run,))[0][0] == 6
        assert [w.id for w in detail.waiting] == [shown]
        assert detail.banners == ("gate_card_no_chat", "no_profile", "unnamed_degradation") and SENTINEL not in str(body)
        first, second = detail.steps
        assert (first.step_id, first.title, first.kind, first.agent, first.depth, first.state, first.attempt) == (
            STEP_A, f"Title of {STEP_A}", "tool", None, 0, "degraded", 1)
        assert first.degradation == "no_profile" and first.outputs[0].model_dump() == {
            "name": "profile", "ref": f"demo/{run}/{STEP_A}/profile", "kind": "profile.json", "sha256": digest}
        assert (second.step_id, second.agent, second.desk, second.skills, second.depends_on, second.depth) == (
            STEP_B, "analyst", "analyst.stats", ("stats",), (STEP_A,), 1)
        assert second.inputs == (f"{STEP_A}.profile", "run.data") and second.usd == pytest.approx(0.10)
        assert [o.sha256 for o in second.outputs] == [None, None] and second.gated is False and detail.withheld == ()

        pg.x("UPDATE core.projects SET data_policy = 'local_only' WHERE id = 'demo'")                    # tightened: at once
        tight = RunDetail.model_validate((await get(client, f"/api/runs/{run}"))[1])
        assert tight.run.data_policy == "local_only" and tight.withheld == ("steps[*].outputs[*].sha256",)
        assert [o.sha256 for s in tight.steps for o in s.outputs] == [None, None, None]
        assert digest not in str(tight.model_dump())

        assert refusal(await get(client, f"/api/runs/{run_id(404)}")) == (404, "not_found")


async def test_pg_a_run_before_its_first_plan_has_no_steps_and_an_unapplied_start_run_is_404(pg, pg_dsn):
    pg.project()
    run = pg.run(1, status="created", origin="console")
    command, created_ms = pg.command("start_run", {"text": "hello"})
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        detail = RunDetail.model_validate((await get(client, f"/api/runs/{run}"))[1])
        assert (detail.steps, detail.current_revision, detail.run.status_label, detail.run.origin) == ((), None, "queued",
                                                                                                        "console")
        assert detail.checks.model_dump() == {"passed": 0, "warned": 0, "failed": 0} and detail.banners == ()
        pending = run_id_for_command(command, created_ms)                # the run the pump will create: not there yet
        assert refusal(await get(client, f"/api/runs/{pending}")) == (404, "not_found")
        assert refusal(await get(client, f"/api/runs/{pending}/plan")) == (404, "not_found")
        assert refusal(await get(client, f"/api/runs/{run}/plan")) == (404, "not_found")                 # no plan yet
        assert refusal(await get(client, f"/api/runs/{run}/steps/{STEP_A}")) == (404, "not_found")
        status, body = await get(client, f"/api/commands/{command}")
        view = CommandView.model_validate(body)
        assert status == 200 and (view.id, view.kind, view.status, view.run_id, view.result) == (command, "start_run", "new",
                                                                                               None, None)


# --- pg: GET /api/runs/{run}/plan ----------------------------------------------------------------------------------------------


async def test_pg_plan_view_under_each_policy(pg, pg_dsn):
    pg.project()
    run = pg.run(1)
    first, second = make_plan(run), make_plan(run, revision=2)
    pg.plan(first, status="superseded", digest="1" * 64)
    pg.plan(second, digest="2" * 64)
    gate, gate_digest = pg.gate(1, run, plan_gate(run, 2))
    out = key("result")
    pg.attempt(run, STEP_B, revision=2, outputs=(("result", out),))
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        for project_policy in POLICIES:
            pg.x("UPDATE core.projects SET data_policy = %s WHERE id = 'demo'", (project_policy,))
            status, body = await get(client, f"/api/runs/{run}/plan")
            view = PlanView.model_validate(body)
            assert status == 200
            assert (view.revision, view.parent_revision, view.status, view.reason) == (2, 1, "approved", "t1")
            assert view.approved_by == "owner:1" and view.locked_at is not None
            assert [s.step_id for s in view.steps] == [STEP_A, STEP_B] and view.steps[1].state == "succeeded"
            assert view.gate.gate_id == gate and view.gate.payload_sha256 == tag(gate_digest)             # M7-D10, every policy
            assert gate_digest not in str(body)
            if project_policy == "local_only":
                assert (view.digest, view.ir) == (None, None) and view.steps[1].outputs[0].sha256 is None
                assert view.withheld == ("digest", "ir", "steps[*].outputs[*].sha256")
                assert view.gate.payload["body"]["preregistration"] is None                               # section 16.32
                assert view.gate.withheld == ("body.preregistration", "body.params")    # §32.16 C.9: the params withheld too
                assert SENTINEL not in str(body) and "2" * 64 not in str(body) and out not in str(body)
            else:
                assert view.digest == "2" * 64 and body["ir"] == second.model_dump(mode="json") and view.withheld == ()
                assert view.steps[1].outputs[0].sha256 == out and view.gate.withheld == ()
                stored = plan_gate(run, 2).model_dump(mode="json")              # §32.16 C.9: plus its revision's params
                assert body["gate"]["payload"] == {**stored, "body": {**stored["body"], "params": body["ir"]["params"]}}
        pg.x("UPDATE core.projects SET data_policy = 'cloud_ok' WHERE id = 'demo'")
        older = PlanView.model_validate((await get(client, f"/api/runs/{run}/plan?revision=1"))[1])
        assert (older.revision, older.parent_revision, older.status, older.digest, older.gate) == (1, None, "superseded",
                                                                                                    "1" * 64, None)
        assert older.steps[1].state == "pending" and older.steps[1].attempt is None                       # no attempt of it yet
        assert refusal(await get(client, f"/api/runs/{run}/plan?revision=3")) == (404, "not_found")


# --- pg: GET /api/runs/{run}/steps/{step} --------------------------------------------------------------------------------------


@pytest.fixture()
async def cas(tmp_path, monkeypatch) -> LocalCas:
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))                  # the container view, as the api runs (section 8.1)
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    return LocalCas(tmp_path / "cas")


async def step_fixture(pg: Pg, cas: LocalCas) -> tuple[str, dict[str, str]]:
    """A step with two attempts, an llm call and a cell on the latest, a check event of each attempt and a ChecksReport."""
    run = numbers(pg)                                                    # attempt 1 of STEP_B, its three check events
    pg.attempt(run, STEP_B, attempt=2, status="failed", outputs=(("result", key("result")),),
               error={"failure": "check_failed", "message": f"boom {SENTINEL}"})
    pg.x("UPDATE core.step_attempts SET status = 'failed', error = %s WHERE attempt = 1 AND step_id = %s",
         (Jsonb({"failure": "timeout", "message": "slow"}), STEP_B))
    req = await cas.put_bytes(jcs({"args": {"code": "print(1)"}}))
    outputs = [{"output_type": "stream", "name": "stdout", "text": "one\n"},
               {"output_type": "execute_result", "data": {"text/plain": "2", "image/png": "AAAA"}, "execution_count": 1},
               {"output_type": "error", "ename": "ValueError", "evalue": "bad " + "y" * 5000, "traceback": []}]
    resp = await cas.put_bytes(jcs({"data": {"response": {"status": "ok", "outputs": outputs}}}))
    llm_call = pg.call(run, STEP_B, 1, kind="llm", name="analyst.task", request=key("r1"), response=key("p1"), attempt=2)
    cell = pg.call(run, STEP_B, 2, kind="sandbox", name="sandbox.exec", request=req, response=resp, attempt=2)
    pg.call(run, STEP_B, 3, kind="tool", name="tables.evaluate", request=key("r3"), response=None, attempt=2, status="issued")
    pg.call(run, STEP_B, 1, kind="sandbox", name="sandbox.exec", request=key("r0"), response=key("p0"))   # attempt 1: not shown
    pg.ledger(run, llm_call, "reserve", "0.02", step=STEP_B)
    pg.ledger(run, llm_call, "commit", "0.01", step=STEP_B, model="p1/m1", usage={"prompt": 10, "completion": 5, "x": "y"})
    pg.x("INSERT INTO core.sandbox_executions (call_key, run_id, revision, step_id, attempt, kernel_id, profile, image_digest, "
         "status, duration_ms, queued_ms, cpu_contended, oom_killed, input_bytes, inputs) VALUES (%s, %s, 1, %s, 2, 'k', "
         "'small', %s, 'error', 321, 0, false, false, 0, '[]')", (cell, run, STEP_B, "sha256:" + "d" * 64))
    pg.event(run, "check.fail", {"revision": 1, "attempt": 2, "check_id": "stats.srm", "detail": f"raw {SENTINEL}"},
             step=STEP_B, attempt=2)
    pg.event(run, "step.failed", {"revision": 1, "attempt": 2, "resource": "batch", "duration_ms": 5,
                                  "error": {"failure": "check_failed", "message": f"boom {SENTINEL}"}},
             step=STEP_B, attempt=2, level="error", summary="failed")
    report = ChecksReport(step_id=STEP_B, attempt=2, outcomes=(CheckOutcome(
        check_id="stats.srm", status="fail", on_fail="gate", blocking=True, effect="gated", message="filtered message",
        result_sha256=None),))
    report_sha = await cas.put_bytes(jcs(report.model_dump(mode="json")))
    pg.x("INSERT INTO core.artifacts (alias, sha256, project_id, run_id, revision, attempt, kind, media_type, size_bytes, "
         "storage, location) VALUES (%s, %s, 'demo', %s, 1, 2, 'result.json', 'application/json', 1, 'cas', 'x')",
         (f"art://demo/{run}/{STEP_B}/checks", report_sha, run))
    return run, {"req": req, "resp": resp, "report": report_sha, "result": key("result")}


async def test_pg_step_detail_under_each_policy(pg, pg_dsn, cas):
    run, hashes = await step_fixture(pg, cas)
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        seen = {}
        for project_policy in POLICIES:
            pg.x("UPDATE core.projects SET data_policy = %s WHERE id = 'demo'", (project_policy,))
            status, body = await get(client, f"/api/runs/{run}/steps/{STEP_B}")
            assert status == 200, body
            seen[project_policy] = (StepDetail.model_validate(body), str(body))
        for detail, _ in seen.values():                                  # what every policy shows
            assert (detail.step.step_id, detail.step.state, detail.step.attempt, detail.step.engine) == (STEP_B, "failed", 2,
                                                                                                         "p1/m1")
            assert [(a.attempt, a.status, a.error_code) for a in detail.attempts] == [(1, "failed", "timeout"),
                                                                                      (2, "failed", "check_failed")]
            assert [(c.call_seq, c.kind, c.name, c.status, c.usd, c.model, c.tokens) for c in detail.calls] == [
                (1, "llm", "analyst.task", "ok", 0.01, "p1/m1", {"prompt": 10, "completion": 5}),
                (2, "sandbox", "sandbox.exec", "ok", None, None, None),
                (3, "tool", "tables.evaluate", "issued", None, None, None)]
            assert detail.calls[2].finished_at is None and detail.calls[0].side_effect == "L1"
            assert [(c.id, c.status) for c in detail.checks] == [("stats.srm", "fail")]                   # the latest attempt's
            assert [(c.call_seq, c.status, c.ms) for c in detail.cells] == [(2, "error", 321)]
            assert [e.kind for e in detail.events] == ["check.fail", "check.pass", "check.warn", "check.fail", "step.failed"]
            assert [e.seq for e in detail.events] == sorted(e.seq for e in detail.events)
        open_, text = seen["cloud_ok"]
        assert open_.checks[0].detail == f"raw {SENTINEL}" and open_.withheld == ()
        cell = open_.cells[0]
        assert cell.code == "print(1)" and cell.output.startswith("one\n2\nValueError: bad yyy") and len(cell.output) == 4096
        assert open_.step.outputs[0].sha256 == hashes["result"]
        assert open_.events[-1].data["error"]["message"] == f"boom {SENTINEL}"
        redacted, text = seen["redacted"]
        assert redacted.checks[0].detail == "filtered message"           # the ChecksReport's, never the event's (section 4)
        assert (redacted.cells[0].code, redacted.cells[0].output) == ("print(1)", None)
        assert redacted.withheld == ("cells[*].output",) and SENTINEL not in text
        assert redacted.events[-1].withheld == ("data.error.message",) and redacted.step.outputs[0].sha256 == hashes["result"]
        local, text = seen["local_only"]
        assert local.checks[0].detail is None and (local.cells[0].code, local.cells[0].output) == (None, None)
        assert local.withheld == ("step.outputs[*].sha256", "checks[*].detail", "cells[*].code", "cells[*].output")   # ruling 21
        assert all(o.sha256 is None for o in local.step.outputs) and all(e.withheld == ("summary", "data") for e in local.events)
        assert SENTINEL not in text and not any(digest in text for digest in hashes.values())

        pg.x("DELETE FROM core.artifacts")                               # no ChecksReport: redacted has no check text
        bare = StepDetail.model_validate((await get(client, f"/api/runs/{run}/steps/{STEP_B}"))[1])       # still local_only
        assert bare.checks[0].detail is None
        pg.x("UPDATE core.projects SET data_policy = 'redacted' WHERE id = 'demo'")
        bare = StepDetail.model_validate((await get(client, f"/api/runs/{run}/steps/{STEP_B}"))[1])
        assert bare.checks[0].detail is None and bare.withheld == ("checks[*].detail", "cells[*].output")

        pending = StepDetail.model_validate((await get(client, f"/api/runs/{run}/steps/{STEP_A}"))[1])
        assert (pending.step.state, pending.attempts, pending.calls, pending.checks, pending.cells, pending.events) == (
            "pending", (), (), (), (), ())
        assert refusal(await get(client, f"/api/runs/{run}/steps/stats.nope")) == (404, "not_found")
        assert refusal(await get(client, f"/api/runs/{run_id(404)}/steps/{STEP_B}")) == (404, "not_found")


async def test_pg_a_step_keeps_only_its_last_50_events(pg, pg_dsn, cas):
    pg.project()
    run = pg.run(1)
    pg.plan(make_plan(run))
    pg.x("SELECT core.append_event(p_run => %s, p_kind => 'step.progress', p_actor => 'system', p_data => '{}', p_step => %s) "
         "FROM generate_series(1, 60)", (run, STEP_B))
    pg.event(run, "step.progress", {}, step=STEP_A)
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        detail = StepDetail.model_validate((await get(client, f"/api/runs/{run}/steps/{STEP_B}"))[1])
    assert [e.seq for e in detail.events] == list(range(11, 61))


# --- pg: GET /api/gates/{id} (M7-D10, R8-6) -------------------------------------------------------------------------------------


async def test_pg_gate_view_carries_the_keyed_tag_under_every_policy_and_never_the_digest(pg, pg_dsn):
    pg.project()
    run = pg.run(1)
    plan, plan_digest = pg.gate(1, run)
    review_payload = GatePayload(kind="review", title="Review the outputs", prompt="Accept?", run_id=run, revision=1,
                                 step_id=STEP_B, body=ReviewBody(outputs=(OutputEntry(
                                     name="result", alias=f"art://demo/{run}/{STEP_B}/result", sha256=key("result")),),
                                     findings=("a finding",)))
    review, review_digest = pg.gate(2, run, review_payload, hidden=True, step=STEP_B)
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        tags = set()
        for project_policy in POLICIES:
            pg.x("UPDATE core.projects SET data_policy = %s WHERE id = 'demo'", (project_policy,))
            status, body = await get(client, f"/api/gates/{plan}")
            view = GateView.model_validate(body)
            assert status == 200 and (view.object, view.gate_id, view.run_id, view.kind, view.status, view.hidden) == (
                "gate", plan, run, "plan", "open", False)
            assert view.payload_sha256 == tag(plan_digest) and plan_digest not in str(body)               # C6-1
            assert view.payload_sha256 != tag(plan_digest, tag_key.derive(INITDATA_KEY, tag_key.GATE))    # R8-6
            assert (view.default_action, view.decided_by, view.decided_at) == ("approve", None, None)
            assert view.deadline_at is not None and view.created_at is not None
            shown, withheld = policy.gate_payload_view(plan_gate(run).model_dump(mode="json"), project_policy,
                                                       run_policy="cloud_ok")
            withheld += ("body.params",) if project_policy == "local_only" else ()   # §32.16 C.9 (no revision row: no params)
            assert (body["payload"], view.withheld) == (shown, withheld)
            tags.add(view.payload_sha256)
        assert len(tags) == 1                                            # one code path: the policy does not change the tag
        hidden = GateView.model_validate((await get(client, f"/api/gates/{review}"))[1])                  # local_only now
        assert hidden.hidden is True and hidden.payload_sha256 == tag(review_digest)
        assert hidden.payload["body"]["outputs"] == ({"name": "result", "alias": f"art://demo/{run}/{STEP_B}/result",
                                                      "sha256": None},)
        assert hidden.withheld == ("body.outputs[*].sha256", "body.findings")      # tightened: the run's own copy (C7-2)
        assert refusal(await get(client, f"/api/gates/{gate_id(404)}")) == (404, "not_found")


async def test_pg_a_batch_id_answers_the_question_batch(pg, pg_dsn):
    pg.project("demo", "local_only")
    run = pg.run(1, data_policy="local_only")
    pg.question(2, 1, run, "which test?", options=("welch", "student"), default="welch")
    pg.question(1, 1, run, "alpha: the level?", default="0.05")
    pg.question(3, 1, run, "answered", status="answered", answer={"option": None, "value": 0.1})
    pg.question(4, 2, run, "hidden one", hidden=True)
    pg.question(5, 3, pg.run(2), "another run's")
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        status, body = await get(client, f"/api/gates/{batch_id(1)}")
        view = QuestionBatchView.model_validate(body)
        assert status == 200 and (view.object, view.batch_id, view.run_id, view.step_id, view.open) == (
            "questions", batch_id(1), run, None, True)
        assert [(q.question_id, q.name, q.text, q.status, q.hidden) for q in view.items] == [
            (f"q_{1:026d}", "alpha", "alpha: the level?", "open", False), (f"q_{2:026d}", "2", "which test?", "open", False),
            (f"q_{3:026d}", "3", "answered", "answered", False)]                                          # by question id
        assert [o.model_dump() for o in view.items[1].options] == [{"id": "welch", "label": "WELCH"},
                                                                   {"id": "student", "label": "STUDENT"}]
        assert (view.items[0].options, view.items[0].default_option, view.items[1].default_option) == ((), "0.05", "welch")
        assert view.items[2].answer == {"option": None, "value": 0.1} and view.items[0].consequence == "Default applies"
        assert view.deadline_at is not None
        closed = QuestionBatchView.model_validate((await get(client, f"/api/gates/{batch_id(2)}"))[1])
        assert closed.open is False and closed.items[0].hidden is True                                    # hidden: not open
        assert refusal(await get(client, f"/api/gates/{batch_id(404)}")) == (404, "not_found")


# --- pg: GET /api/commands/{id} (C6-2) ------------------------------------------------------------------------------------------


async def test_pg_a_command_is_shown_only_to_the_console_that_wrote_it(pg, pg_dsn):
    pg.project()
    pg.project("tight", "redacted")
    run = pg.run(1)
    failure = {"ok": False, "code": "internal_error", "message": f"KeyError: {SENTINEL}"}
    mine, _ = pg.command("cancel", {"run_ref": run}, run=run, status="done",
                         result={"ok": True, "code": "applied", "message": "Cancelling.", "run_id": run})
    ingest, _ = pg.command("ingest", {"x": 1}, actor=f"telegram:{OWNER_ID}")
    others, _ = pg.command("cancel", {"run_ref": run}, actor=f"console:{OWNER_ID + 1}", run=run)
    system, _ = pg.command("cancel", {"run_ref": run}, actor="system", run=run)
    failed, _ = pg.command("cancel", {"run_ref": run}, run=run, status="rejected", result=failure)
    by_result, _ = pg.command("start_run", {"text": "x"}, status="rejected", result=failure | {"run_id": run})
    by_project, _ = pg.command("start_run", {"text": "x", "project_id": "tight"}, status="rejected", result=failure)
    unknown_project, _ = pg.command("start_run", {"text": "x", "project_id": "nope"}, status="rejected", result=failure)
    nothing, _ = pg.command("set_setting", {"key": "k", "value": 1, "expect": None}, status="rejected", result=failure)
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        status, body = await get(client, f"/api/commands/{mine}")
        view = CommandView.model_validate(body)
        assert status == 200
        assert (view.id, view.kind, view.status, view.run_id, view.withheld) == (mine, "cancel", "done", run, ())
        assert view.result.model_dump() == {"ok": True, "code": "applied", "message": "Cancelling.", "run_id": run,
                                            "candidates": ()}
        assert view.done_at is not None and view.created_at is not None
        missing = await get(client, f"/api/commands/{mine + 1000}")
        for other in (ingest, others, system):                           # the same answer as an id that does not exist
            assert await get(client, f"/api/commands/{other}") == missing and refusal(missing) == (404, "not_found")

        async def message(command: int) -> tuple[str, str, tuple[str, ...]]:
            view = CommandView.model_validate((await get(client, f"/api/commands/{command}"))[1])
            return view.result.code, view.result.message, view.withheld

        shown = ("internal_error", f"KeyError: {SENTINEL}", ())
        blank = ("internal_error", "", ("result.message",))
        assert await message(failed) == shown and await message(by_result) == shown                       # cloud_ok
        assert await message(by_project) == blank                        # its payload's project is redacted
        assert await message(unknown_project) == blank == await message(nothing)                         # fail closed
        view = CommandView.model_validate((await get(client, f"/api/commands/{by_result}"))[1])
        assert view.run_id == run                                        # the result's run, when the column has none
        pg.x("UPDATE core.projects SET data_policy = 'local_only' WHERE id = 'demo'")
        assert await message(failed) == blank == await message(by_result)
        assert (await message(mine))[1:] == ("Cancelling.", ())          # only an internal_error's text is withheld


# --- the writes, on fakes (sections 3.1's order, 3.2, 3.4; M7-D9, M7-D10) -----------------------------------------------------

RUN = run_id(1)
IDEM = "console-action-0001"
MS = 1_780_000_000_000                                   # a command row's created_at, in ms
GATE_DIGEST = key("the gate row's payload")
WRITES = [("/api/runs", {"text": "compare the arms"}), (f"/api/runs/{RUN}/cancel", {}), (f"/api/runs/{RUN}/continue", None),
          (f"/api/runs/{RUN}/fork", {"at_step": STEP_A}),
          (f"/api/gates/{gate_id(1)}", {"action": "approve", "payload_sha256": tag(GATE_DIGEST)}),
          (f"/api/gates/{batch_id(1)}", {"action": "answer", "use_defaults": True})]


def stored(kind: str, payload: dict, run: str | None = RUN, command: int = 7) -> list[tuple]:
    """`SQL_DEDUPE`'s row of a command the key already wrote."""
    return [(command, kind, run, payload, MS)]


def message(answer: tuple[int, Any]) -> tuple[int, str, str]:
    status, code = refusal(answer)
    text = answer[1]["error"]["message"]
    assert re.search(r"[0-9a-f]{12}", text) is None                      # no digest, no tag
    return status, code, text


@pytest.mark.parametrize(("path", "body"), WRITES)
@pytest.mark.parametrize("bad", [None, "too-short-key", "k" * 65, "bad!char-0123456789"])
async def test_a_write_without_a_valid_idempotency_key_is_400_before_any_query(path, body, bad):
    db = Db()
    async with client_for(make_deps(db)) as client:
        answer = await post(client, path, body, idem=bad)
    assert refusal(answer) == (400, "bad_request") and "Idempotency-Key" in answer[1]["error"]["message"]
    assert (bad or "Idempotency-Key!") not in answer[1]["error"]["message"] and db.queries() == []


@pytest.mark.parametrize("path", [
    "/api/runs/run_1/cancel", "/api/runs/nope/continue", f"/api/runs/run_{'a' * 26}/fork", "/api/gates/gate_1",
    f"/api/gates/q_{1:026d}"])
async def test_a_malformed_id_on_a_write_is_404_before_any_query(path):
    db = Db()
    async with client_for(make_deps(db)) as client:
        assert refusal(await post(client, path, {}, idem=IDEM)) == (404, "not_found")
    assert db.queries() == []


async def test_a_new_key_inserts_one_command_and_answers_202_accepted():
    payload = Cancel(run_ref=RUN, mode="now").model_dump(mode="json")
    db = Db({core.SQL_DEDUPE: [], core.SQL_INSERT: [(7, MS)]})
    async with client_for(make_deps(db)) as client:
        answer = await post(client, f"/api/runs/{RUN}/cancel", {"mode": "now"}, idem=IDEM)
    assert answer == (202, {"command_id": 7, "kind": "cancel", "run_id": RUN})
    assert Accepted.model_validate(answer[1]).command_id == 7
    assert db.queries() == [core.SQL_DEDUPE, core.SQL_INSERT]            # section 3.1: (1) the key, then (3) the insert
    (_, looked), (_, written) = db.calls
    kind, run, written_payload, actor, dedupe = written
    assert looked == (f"api:{IDEM}",)
    assert (kind, run, written_payload.obj, actor, dedupe) == ("cancel", RUN, payload, f"console:{OWNER_ID}", f"api:{IDEM}")
    assert payload["reply_to"] is None                                   # M7-D20


async def test_the_same_key_and_body_replay_the_command_and_another_body_or_kind_is_409():
    payload = Cancel(run_ref=RUN, mode="now").model_dump(mode="json")
    db = Db({core.SQL_DEDUPE: stored("cancel", payload)})
    async with client_for(make_deps(db)) as client:
        again = await post(client, f"/api/runs/{RUN}/cancel", {"mode": "now"}, idem=IDEM)
        other_body = await post(client, f"/api/runs/{RUN}/cancel", {"mode": "drain"}, idem=IDEM)
        other_run = await post(client, f"/api/runs/{run_id(2)}/cancel", {"mode": "now"}, idem=IDEM)
        other_kind = await post(client, f"/api/runs/{RUN}/continue", idem=IDEM)
    assert again == (202, {"command_id": 7, "kind": "cancel", "run_id": RUN})
    for answer in (other_body, other_run, other_kind):
        assert message(answer)[:2] == (409, "conflict")
    assert db.queries() == [core.SQL_DEDUPE] * 4                         # nothing is inserted
    same_payload = Db({core.SQL_DEDUPE: stored("continue", payload)})    # the posted payload, stored under another kind
    async with client_for(make_deps(same_payload)) as client:
        assert message(await post(client, f"/api/runs/{RUN}/cancel", {"mode": "now"}, idem=IDEM))[:2] == (409, "conflict")
    assert same_payload.queries() == [core.SQL_DEDUPE]


async def test_a_key_that_loses_the_insert_race_is_answered_as_a_replay():
    payload = Continue(run_ref=RUN).model_dump(mode="json")
    db = Db({core.SQL_DEDUPE: deque([[], stored("continue", payload)]), core.SQL_INSERT: []})
    async with client_for(make_deps(db)) as client:
        answer = await post(client, f"/api/runs/{RUN}/continue", idem=IDEM)
    assert answer == (202, {"command_id": 7, "kind": "continue", "run_id": RUN})
    assert db.queries() == [core.SQL_DEDUPE, core.SQL_INSERT, core.SQL_DEDUPE]
    assert db.calls[1][1][2].obj == payload and db.calls[1][1][:2] == ("continue", RUN)


async def test_continue_takes_no_body_and_cancel_defaults_to_drain():
    db = Db({core.SQL_DEDUPE: [], core.SQL_INSERT: [(7, MS)]})
    async with client_for(make_deps(db)) as client:
        assert (await post(client, f"/api/runs/{RUN}/cancel", {}, idem=IDEM))[0] == 202
        assert db.calls[-1][1][2].obj == Cancel(run_ref=RUN).model_dump(mode="json") and db.calls[-1][1][2].obj["mode"] == "drain"
        assert (await post(client, f"/api/runs/{RUN}/continue", {}, idem=IDEM))[0] == 202      # an empty object is no body
        written = len(db.calls)
        assert message(await post(client, f"/api/runs/{RUN}/continue", {"mode": "now"}, idem=IDEM)) == (
            400, "bad_request", "invalid or unknown field: mode")
        assert message(await post(client, f"/api/runs/{RUN}/cancel", {"mode": SENTINEL}, idem=IDEM)) == (
            400, "bad_request", "invalid or unknown field: mode")
        assert len(db.calls) == written


async def test_many_refused_fields_are_one_400_whose_message_fits_the_error_body():
    """The lead's fix for recheck B's BR2: the joined field names are cut at a name, under ApiErrorBody's 500 characters."""
    body = {f"unknown_field_number_{i:03d}": 1 for i in range(200)}
    db = Db({core.SQL_DEDUPE: [], core.SQL_INSERT: [(7, MS)]})
    async with client_for(make_deps(db)) as client:
        status, code, text = message(await post(client, f"/api/runs/{RUN}/cancel", body, idem=IDEM))
    assert (status, code) == (400, "bad_request") and len(text) <= 500
    assert text.startswith("invalid or unknown field: unknown_field_number_000, ") and text.endswith(", ...")
    assert all(name.startswith("unknown_field_number_") for name in text[len("invalid or unknown field: "):-5].split(", "))
    assert core.SQL_INSERT not in db.queries()


async def test_start_run_answers_the_run_id_of_the_inserted_row_and_a_replay_the_same():
    payload = StartRun(text="compare the arms", tier="T1", project_id="demo").model_dump(mode="json")
    body = {"text": "compare the arms", "tier": "T1", "project_id": "demo"}
    expected = {"command_id": 7, "kind": "start_run", "run_id": run_id_for_command(7, MS)}
    db = Db({core.SQL_DEDUPE: [], core.SQL_INSERT: [(7, MS)]})
    async with client_for(make_deps(db)) as client:
        assert await post(client, "/api/runs", body, idem=IDEM) == (202, expected)
    kind, run, written_payload, actor, dedupe = db.calls[-1][1]
    assert (kind, run, written_payload.obj, actor) == ("start_run", None, payload, f"console:{OWNER_ID}")    # section 3.4
    replayed = Db({core.SQL_DEDUPE: stored("start_run", payload, run=None)})
    async with client_for(make_deps(replayed)) as client:
        assert await post(client, "/api/runs", body, idem=IDEM) == (202, expected)
        assert message(await post(client, "/api/runs", body | {"tier": "T2"}, idem=IDEM))[:2] == (409, "conflict")
        assert message(await post(client, "/api/runs", {"text": "   "}, idem=IDEM)) == (
            400, "bad_request", "invalid or unknown field: text")       # the model's own rule names its field
        assert message(await post(client, "/api/runs", {"text": "x" * 4097}, idem=IDEM)) == (
            400, "bad_request", "invalid or unknown field: text")
    assert core.SQL_INSERT not in replayed.queries()


async def test_fork_is_503_and_writes_nothing():
    db = Db()
    async with client_for(make_deps(db)) as client:
        assert message(await post(client, f"/api/runs/{RUN}/fork", {"at_step": STEP_A, "params": {"a": 1}}, idem=IDEM)) == (
            503, "unavailable", "fork has no handler yet")
        assert message(await post(client, f"/api/runs/{RUN}/fork", {}, idem=IDEM)) == (
            400, "bad_request", "invalid or unknown field: at_step")
    assert db.queries() == []


@pytest.mark.parametrize("posted", [GATE_DIGEST, "0" * 64, tag(GATE_DIGEST, tag_key.derive(INITDATA_KEY, tag_key.GATE))])
@pytest.mark.parametrize("reused", [False, True])
async def test_a_gate_decision_that_does_not_post_the_tag_is_409_under_any_key_and_writes_nothing(posted, reused):
    payload = GateDecisionCommand(gate_id=gate_id(1), action="approve", payload_sha256=GATE_DIGEST).model_dump(mode="json")
    db = Db({core.SQL_GATE_STATE: [(RUN, GATE_DIGEST, False, False)],
             core.SQL_DEDUPE: stored("gate_decision", payload) if reused else [], core.SQL_INSERT: [(7, MS)]})
    async with client_for(make_deps(db)) as client:
        answer = await post(client, f"/api/gates/{gate_id(1)}", {"action": "approve", "payload_sha256": posted}, idem=IDEM)
    assert message(answer) == (409, "conflict", "this page is out of date: reload")
    assert db.queries() == [core.SQL_GATE_STATE]                         # before (1): the key is not even looked up (C6-1)


async def test_a_gate_decision_that_posts_the_tag_writes_the_rows_own_digest():
    expected = GateDecisionCommand(gate_id=gate_id(1), action="edit", payload_sha256=GATE_DIGEST, changes={"alpha": 0.1},
                                   feedback="tighter").model_dump(mode="json")
    db = Db({core.SQL_GATE_STATE: [(RUN, GATE_DIGEST, False, False)], core.SQL_DEDUPE: [], core.SQL_INSERT: [(9, MS)]})
    body = {"action": "edit", "payload_sha256": tag(GATE_DIGEST), "changes": {"alpha": 0.1}, "feedback": "tighter"}
    async with client_for(make_deps(db)) as client:
        assert await post(client, f"/api/gates/{gate_id(1)}", body, idem=IDEM) == (
            202, {"command_id": 9, "kind": "gate_decision", "run_id": RUN})
    assert db.queries() == [core.SQL_GATE_STATE, core.SQL_DEDUPE, core.SQL_INSERT]
    kind, run, written, actor, dedupe = db.calls[-1][1]
    assert (kind, run, written.obj, actor, dedupe) == ("gate_decision", RUN, expected, f"console:{OWNER_ID}", f"api:{IDEM}")
    assert tag(GATE_DIGEST) not in str(written.obj)


@pytest.mark.parametrize(("closed", "hidden", "text"), [
    (True, False, "already decided or closed: reload"), (True, True, "already decided or closed: reload"),
    (False, True, "no longer needed: the plan changed")])
async def test_a_closed_or_hidden_gate_is_409_for_a_new_key_and_a_replay_for_its_own(closed, hidden, text):
    payload = GateDecisionCommand(gate_id=gate_id(1), action="approve", payload_sha256=GATE_DIGEST).model_dump(mode="json")
    body = {"action": "approve", "payload_sha256": tag(GATE_DIGEST)}
    state = {core.SQL_GATE_STATE: [(RUN, GATE_DIGEST, closed, hidden)]}
    fresh = Db(state | {core.SQL_DEDUPE: []})
    async with client_for(make_deps(fresh)) as client:
        assert message(await post(client, f"/api/gates/{gate_id(1)}", body, idem=IDEM)) == (409, "conflict", text)
    assert fresh.queries() == [core.SQL_GATE_STATE, core.SQL_DEDUPE]     # (2) refuses: no insert
    applied = Db(state | {core.SQL_DEDUPE: stored("gate_decision", payload)})
    async with client_for(make_deps(applied)) as client:                 # the retry of the decision that closed it
        assert await post(client, f"/api/gates/{gate_id(1)}", body, idem=IDEM) == (
            202, {"command_id": 7, "kind": "gate_decision", "run_id": RUN})
        assert message(await post(client, f"/api/gates/{gate_id(1)}", body | {"action": "reject"}, idem=IDEM))[:2] == (
            409, "conflict")


def test_the_gate_pre_check_tests_not_open_and_names_no_closed_status():
    assert "status != 'open'" in core.SQL_GATE_STATE                     # R9-5
    for status in ("approved", "edited", "rejected", "expired", "cancelled"):
        assert status not in core.SQL_GATE_STATE and status not in core.SQL_BATCH_STATE


async def test_a_gate_takes_no_answer_a_batch_only_an_answer_and_an_unknown_one_is_404():
    db = Db({core.SQL_GATE_STATE: [], core.SQL_BATCH_STATE: []})
    async with client_for(make_deps(db)) as client:
        for path, body in ((f"/api/gates/{gate_id(1)}", {"action": "answer", "use_defaults": True}),
                           (f"/api/gates/{batch_id(1)}", {"action": "approve", "payload_sha256": tag(GATE_DIGEST)})):
            assert message(await post(client, path, body, idem=IDEM)) == (400, "bad_request", "invalid or unknown field: action")
        for path, body in ((f"/api/gates/{gate_id(1)}", {"action": "approve"}),      # ruling 8: it needs payload_sha256
                           (f"/api/gates/{batch_id(1)}", {"action": "answer", "use_defaults": True, "values": {"a": 1}})):
            assert message(await post(client, path, body, idem=IDEM)) == (400, "bad_request", "invalid or unknown field: action")
        assert db.queries() == []
        assert refusal(await post(client, f"/api/gates/{gate_id(1)}", {"action": "approve", "payload_sha256": tag(GATE_DIGEST)},
                                  idem=IDEM)) == (404, "not_found")
        assert refusal(await post(client, f"/api/gates/{batch_id(1)}", {"action": "answer", "use_defaults": True},
                                  idem=IDEM)) == (404, "not_found")
    assert db.queries() == [core.SQL_GATE_STATE, core.SQL_BATCH_STATE]


@pytest.mark.parametrize(("any_open", "open_shown", "text"), [
    (True, True, None), (False, False, "already decided or closed: reload"), (True, False, "no longer needed: the plan changed")])
async def test_a_batch_answer_writes_answer_command_unless_the_batch_is_closed_or_hidden(any_open, open_shown, text):
    expected = AnswerCommand(batch_id=batch_id(1), values={"alpha": 0.05}).model_dump(mode="json")
    db = Db({core.SQL_BATCH_STATE: [(RUN, any_open, open_shown)], core.SQL_DEDUPE: [], core.SQL_INSERT: [(11, MS)]})
    async with client_for(make_deps(db)) as client:
        answer = await post(client, f"/api/gates/{batch_id(1)}", {"action": "answer", "values": {"alpha": 0.05}}, idem=IDEM)
    if text is not None:
        assert message(answer) == (409, "conflict", text) and core.SQL_INSERT not in db.queries()
        return
    assert answer == (202, {"command_id": 11, "kind": "answer", "run_id": RUN})
    kind, run, written, actor, _dedupe = db.calls[-1][1]
    assert (kind, run, written.obj, actor) == ("answer", RUN, expected, f"console:{OWNER_ID}")


# --- the writes, on pg: the rows and the real pump ------------------------------------------------------------------------------


class _Substrate:
    """What the pump nudges after a commit; the rows are the truth (M2a-D13)."""

    async def reconcile(self, run: str) -> None:
        pass

    async def cancel_step(self, ref: str, reason: str) -> None:
        pass


async def pump_once(dsn: str) -> int:
    """The real CommandPump, once, with every handler the engine registers (`engine.questions` is imported above)."""
    pump = CommandPump(PumpContext(dsn, _Substrate(), lambda: "free-proxy"))
    try:
        return await pump.run_once()
    finally:
        await pump.close()


def commands(pg: Pg) -> list[tuple]:
    return pg.x("SELECT id, kind, run_id, payload, actor, dedupe_key, status FROM core.commands ORDER BY id")


def side_writes(pg: Pg) -> tuple:
    """What the api never writes (M7-D26): events and settings."""
    return pg.x("SELECT (SELECT count(*) FROM core.events), (SELECT count(*) FROM core.settings)")[0]


async def test_pg_start_runs_run_id_is_the_run_the_real_pump_creates(pg, pg_dsn):
    pg.project()
    before = side_writes(pg)
    body = {"text": "compare the arms", "tier": "T1", "project_id": "demo"}
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        status, first = await post(client, "/api/runs", body, idem=IDEM)
        accepted = Accepted.model_validate(first)
        assert status == 202 and accepted.kind == "start_run"
        assert await post(client, "/api/runs", body, idem=IDEM) == (202, first)                # the same key and body
        assert message(await post(client, "/api/runs", body | {"text": "another"}, idem=IDEM))[:2] == (409, "conflict")
        assert message(await post(client, "/api/runs", body))[:2] == (400, "bad_request")      # no header
        assert commands(pg) == [(accepted.command_id, "start_run", None, StartRun(**body).model_dump(mode="json"),
                                 f"console:{OWNER_ID}", f"api:{IDEM}", "new")]
        assert side_writes(pg) == before                                 # the api writes only core.commands
        assert refusal(await get(client, f"/api/runs/{accepted.run_id}")) == (404, "not_found")       # unapplied yet
        assert await pump_once(pg_dsn) == 1
        assert pg.x("SELECT id, project_id, tier, origin FROM core.runs") == [(accepted.run_id, "demo", "T1", "console")]
        view = CommandView.model_validate((await get(client, f"/api/commands/{accepted.command_id}"))[1])
        assert (view.status, view.result.code, view.result.run_id) == ("done", "applied", accepted.run_id)
        assert await post(client, "/api/runs", body, idem=IDEM) == (202, first)                # a retry after it applied
        assert (await get(client, f"/api/runs/{accepted.run_id}"))[0] == 200


async def test_pg_cancel_and_continue_write_m2as_models_for_the_run(pg, pg_dsn):
    pg.project()
    run = pg.run(1)
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        _, cancel = await post(client, f"/api/runs/{run}/cancel", {"mode": "now"}, idem="cancel-key-00000001")
        _, resume = await post(client, f"/api/runs/{run}/continue", idem="continue-key-000001")
        assert (cancel["kind"], cancel["run_id"], resume["kind"], resume["run_id"]) == ("cancel", run, "continue", run)
        assert [row[1:] for row in commands(pg)] == [
            ("cancel", run, Cancel(run_ref=run, mode="now").model_dump(mode="json"), f"console:{OWNER_ID}",
             "api:cancel-key-00000001", "new"),
            ("continue", run, Continue(run_ref=run).model_dump(mode="json"), f"console:{OWNER_ID}", "api:continue-key-000001",
             "new")]
        assert message(await post(client, f"/api/runs/{run}/fork", {"at_step": STEP_A}, idem="fork-key-0000000001")) == (
            503, "unavailable", "fork has no handler yet")
        assert len(commands(pg)) == 2
        assert await pump_once(pg_dsn) == 2                              # the real handlers read both payloads
        for written in (cancel, resume):                                 # each resolved its run_ref and applied
            view = CommandView.model_validate((await get(client, f"/api/commands/{written['command_id']}"))[1])
            assert (view.status, view.result.ok, view.result.run_id, view.run_id) == ("done", True, run, run)


async def test_pg_a_gate_decision_posts_the_tag_and_a_retry_of_an_applied_one_replays(pg, pg_dsn):
    pg.project("demo", "local_only")
    run = pg.run(1, data_policy="local_only")
    gate, digest = pg.gate(1, run)
    path = f"/api/gates/{gate}"
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        shown = GateView.model_validate((await get(client, path))[1]).payload_sha256
        assert shown == tag(digest)
        for posted in (digest, "0" * 64, tag(digest, tag_key.derive(INITDATA_KEY, tag_key.GATE))):       # a new key (C6-1)
            assert message(await post(client, path, {"action": "approve", "payload_sha256": posted}, idem=IDEM)) == (
                409, "conflict", "this page is out of date: reload")
        assert commands(pg) == []
        body = {"action": "approve", "payload_sha256": shown}
        status, first = await post(client, path, body, idem=IDEM)
        assert (status, first["kind"], first["run_id"]) == (202, "gate_decision", run)
        decision = GateDecisionCommand(gate_id=gate, action="approve", payload_sha256=digest)           # the row's own digest
        assert commands(pg) == [(first["command_id"], "gate_decision", run, decision.model_dump(mode="json"),
                                 f"console:{OWNER_ID}", f"api:{IDEM}", "new")]
        for posted in (digest, "0" * 64):                                # the reused key (C6-1)
            assert message(await post(client, path, {"action": "approve", "payload_sha256": posted}, idem=IDEM)) == (
                409, "conflict", "this page is out of date: reload")
        pg.x("UPDATE core.gates SET status = 'approved', decided_by = 'owner:1', decision = '{}', decided_at = now()")
        pg.x("UPDATE core.commands SET status = 'done', done_at = now()")                     # the decision is applied
        assert await post(client, path, body, idem=IDEM) == (202, first)                       # section 3.1's order
        assert message(await post(client, path, body, idem="another-action-0001")) == (
            409, "conflict", "already decided or closed: reload")
        assert message(await post(client, path, body | {"action": "reject"}, idem=IDEM))[:2] == (409, "conflict")
        assert len(commands(pg)) == 1
        assert refusal(await post(client, f"/api/gates/{gate_id(404)}", body, idem="unknown-gate-000001")) == (404, "not_found")


@pytest.mark.parametrize("status", ["approved", "edited", "rejected", "expired", "cancelled"])
async def test_pg_a_gate_in_each_closed_status_is_409_and_writes_nothing(pg, pg_dsn, status):
    pg.project()
    run = pg.run(1)
    gate, digest = pg.gate(1, run)
    decided = status != "cancelled"
    pg.x("UPDATE core.gates SET status = %s, decided_by = CASE WHEN %s THEN 'owner:1' END, "
         "decision = CASE WHEN %s THEN '{}'::jsonb END", (status, decided, decided))
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        answer = await post(client, f"/api/gates/{gate}", {"action": "approve", "payload_sha256": tag(digest)}, idem=IDEM)
    assert message(answer) == (409, "conflict", "already decided or closed: reload") and commands(pg) == []


async def test_pg_a_hidden_gate_is_409_and_writes_nothing(pg, pg_dsn):
    pg.project()
    run = pg.run(1)
    gate, digest = pg.gate(1, run, hidden=True)
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        answer = await post(client, f"/api/gates/{gate}", {"action": "approve", "payload_sha256": tag(digest)}, idem=IDEM)
    assert message(answer) == (409, "conflict", "no longer needed: the plan changed") and commands(pg) == []


async def test_pg_a_batch_answer_keyed_by_the_views_name_answers_a_free_text_params_item(pg, pg_dsn):
    pg.project()
    run = pg.run(1)
    free = pg.question(1, 1, run, "stats.ab_test.alpha: Significance level", default="0.05")
    chosen = pg.question(2, 1, run, "which test?", options=("welch", "student"), default="welch")
    pg.question(3, 2, run, "hidden one", hidden=True)
    path = f"/api/gates/{batch_id(1)}"
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        view = QuestionBatchView.model_validate((await get(client, path))[1])
        name = view.items[0].name
        assert name == "stats.ab_test.alpha" and view.items[0].options == ()
        status, first = await post(client, path, {"action": "answer", "values": {name: 0.1}}, idem=IDEM)
        assert (status, first["kind"], first["run_id"]) == (202, "answer", run)
        assert commands(pg) == [(first["command_id"], "answer", run,
                                 AnswerCommand(batch_id=batch_id(1), values={name: 0.1}).model_dump(mode="json"),
                                 f"console:{OWNER_ID}", f"api:{IDEM}", "new")]
        assert await pump_once(pg_dsn) == 1                              # the real handle_answer
        done = CommandView.model_validate((await get(client, f"/api/commands/{first['command_id']}"))[1])
        assert (done.status, done.result.code) == ("done", "applied")
        assert pg.x("SELECT status, answer, answered_by FROM core.questions WHERE id = %s", (free,)) == [
            ("answered", {"option": None, "value": 0.1}, f"owner:{OWNER_ID}")]
        by_option = {"action": "answer", "question_id": chosen, "option": "student"}
        _, second = await post(client, path, by_option, idem="second-action-0001")
        assert commands(pg)[1][3] == AnswerCommand(batch_id=batch_id(1), question_id=chosen, option="student").model_dump(
            mode="json")
        assert await pump_once(pg_dsn) == 1
        assert await post(client, path, by_option, idem="second-action-0001") == (202, second)        # a retry, applied
        assert message(await post(client, path, {"action": "answer", "use_defaults": True}, idem="third-action-00001")) == (
            409, "conflict", "already decided or closed: reload")
        assert message(await post(client, f"/api/gates/{batch_id(2)}", {"action": "answer", "use_defaults": True},
                                  idem="fourth-action-0001")) == (409, "conflict", "no longer needed: the plan changed")
        assert refusal(await post(client, f"/api/gates/{batch_id(404)}", {"action": "answer", "use_defaults": True},
                                  idem="fifth-action-00001")) == (404, "not_found")
        assert len(commands(pg)) == 2


async def test_pg_a_body_replays_when_jsonb_hands_it_back_as_written_and_is_400_when_it_would_not(pg, pg_dsn):
    """Section 3.1 (1): the replay compares the stored payload, so the api takes only what jsonb returns as written."""
    pg.project()
    run = pg.run(1)
    pg.question(1, 1, run, "n: a number")
    path = f"/api/gates/{batch_id(1)}"
    kept = {"action": "answer", "values": {"n": float(2**53 - 1), "m": 0.1, "k": -1e15, "z": -0.0, "s": "e\u0301"}}
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        status, first = await post(client, path, kept, idem=IDEM)
        assert status == 202 and await post(client, path, kept, idem=IDEM) == (202, first)
        for n, value in enumerate((1e16, 1e22, -1e16, "a\x00")):
            answer = await post(client, path, {"action": "answer", "values": {"n": value}}, idem=f"not-as-written-{n:04d}")
            assert message(answer) == (400, "bad_request", "invalid or unknown field: values.n")
        assert message(await post(client, "/api/runs", {"text": "a\x00b", "project_id": "demo"}, idem="a-nul-in-text-0001")) == (
            400, "bad_request", "invalid or unknown field: text")
        assert [row[0] for row in commands(pg)] == [first["command_id"]]


# --- section 4 on every answer: the sentinel fixtures, the tightened run, the hash red-team (sections 4, 14.1) -----------------

FAILURE = {"ok": False, "code": "internal_error", "message": f"KeyError: {SENTINEL}"}
BLANK = ("internal_error", "", ("result.message",))
SHOWN = ("internal_error", f"KeyError: {SENTINEL}", ())
FIXED = "withheld: data_policy local_only"               # the text M5 writes where a local_only run's copy withholds
DEVIATION_PATHS = ("prompt", "body.reason", "body.locked", "body.proposed")       # C7-2, in gate_payload_view's order


async def planted(pg: Pg, cas: LocalCas, n: int, project: str, data_policy: str) -> dict[str, Any]:
    """A failed run of a new project, both under `data_policy`, holding `ZQX-M7-SENTINEL` in each place section 14.1's
    sentinel rule names for that policy, with its gates filled as M5 fills them from the run's own copy.

    Under every policy: the step's error (so also `run.failed`'s reason and the cancelled gate's and question's), a check
    event's detail, a cell's output (a kernel `evalue`) and an `internal_error` command's message. Unless `redacted`
    (which shows them): event summaries, a progress note, the cell's code, the IR's params and pre-registration (a
    revision-1 plan, whose gate has no diff; R6-4) and the plan gate's pre-registration. `local_only`: both sides of the
    deviation, flagged. `cloud_ok`: both sides, the reason and the prompt of the deviation and the review's findings,
    unflagged (the tightened run's texts; C7-2). The review gate is over the run's two bound outputs (C6-1)."""
    rich = data_policy != "redacted"
    note = SENTINEL if rich else "plain"
    pg.project(project, data_policy)
    run = pg.run(n, project, status="failed", data_policy=data_policy)
    prereg = Preregistration(primary_metric="conversion", locked={"note": note})
    plan_digest = key(f"plan {n}")
    pg.plan(make_plan(run, project=project, policy=data_policy, note=note, preregistration=prereg), digest=plan_digest)
    outputs = {"profile": key(f"profile {n}"), "result": key(f"result {n}")}
    error = {"failure": "check_failed", "message": f"boom {SENTINEL}"}
    pg.attempt(run, STEP_A, outputs=(("profile", outputs["profile"]),), project=project)
    pg.attempt(run, STEP_B, status="failed", outputs=(("result", outputs["result"]),), error=error, project=project)

    req = await cas.put_bytes(jcs({"args": {"code": f"print('{note}')"}}))
    evalue = [{"output_type": "error", "ename": "KeyError", "evalue": SENTINEL, "traceback": []}]
    resp = await cas.put_bytes(jcs({"data": {"response": {"status": "error", "outputs": evalue}}}))
    pg.call(run, STEP_B, 1, kind="sandbox", name="sandbox.exec", request=req, response=resp)
    report = ChecksReport(step_id=STEP_B, attempt=1, outcomes=(CheckOutcome(
        check_id="stats.srm", status="fail", on_fail="gate", blocking=True, effect="gated", message="filtered message",
        result_sha256=None),))
    report_sha = await cas.put_bytes(jcs(report.model_dump(mode="json")))
    pg.x("INSERT INTO core.artifacts (alias, sha256, project_id, run_id, revision, attempt, kind, media_type, size_bytes, "
         "storage, location) VALUES (%s, %s, %s, %s, 1, 1, 'result.json', 'application/json', 1, 'cas', 'x')",
         (f"art://{project}/{run}/{STEP_B}/checks", report_sha, project, run))

    local, cloud = data_policy == "local_only", data_policy == "cloud_ok"
    said = SENTINEL if local or cloud else "0.1"
    deviation = GatePayload(
        kind="deviation", title="Deviation from the pre-registration", run_id=run, revision=1, step_id=STEP_B,
        prompt=f"Change alpha to {SENTINEL}?" if cloud else "Approve the deviation?",
        body=DeviationBody(locked={"alpha": said}, proposed={"alpha": f"new {said}"}, field="alpha", locked_withheld=local,
                           proposed_withheld=local, reason=f"because {SENTINEL}" if cloud else FIXED if local else "a reason"))
    review = GatePayload(
        kind="review", title="Review the outputs", prompt="Accept?", run_id=run, revision=1, step_id=STEP_B,
        body=ReviewBody(outputs=tuple(OutputEntry(name=name, alias=f"art://{project}/{run}/{step_id}/{name}", sha256=digest)
                                      for (name, digest), step_id in zip(outputs.items(), (STEP_A, STEP_B), strict=True)),
                        findings=(f"a finding {SENTINEL}" if cloud else "a check failed",)))
    gates = {"plan": pg.gate(n * 10 + 1, run, plan_gate(run, note=note)),
             "deviation": pg.gate(n * 10 + 2, run, deviation, step=STEP_B),
             "review": pg.gate(n * 10 + 3, run, review, step=STEP_B)}
    question = pg.question(n, n, run, "which test?", options=("welch", "student"), default="welch")

    reason = f"step_failed: boom {SENTINEL}"             # the reconciler's f"{reason}: {message}" (S2-3)
    event = functools.partial(pg.event, run, step=STEP_B, attempt=1, summary=f"a summary {note}")
    event("check.fail", {"revision": 1, "attempt": 1, "check_id": "stats.srm", "detail": f"raw {SENTINEL}"})
    event("step.progress", {"note": note})
    event("gate.opened", {"gate_id": gates["review"][0], "gate_kind": "review", "revision": 1, "owner_attempt": 1,
                          "payload_sha256": gates["review"][1], "default_action": "approve", "deadline_at": None})
    event("step.failed", {"revision": 1, "attempt": 1, "resource": "batch", "duration_ms": 5, "error": error}, level="error")
    event("run.failed", {"reason": reason}, level="error")
    event("gate.cancelled", {"gate_id": gates["review"][0], "gate_kind": "review", "reason": reason})
    event("question.cancelled", {"question_id": question, "batch_id": batch_id(n), "reason": reason})

    by_column, _ = pg.command("cancel", {"run_ref": run}, run=run, status="rejected", result=FAILURE)
    by_result, _ = pg.command("start_run", {"text": "x"}, status="rejected", result=FAILURE | {"run_id": run})
    return {"run": run, "project": project, "gates": gates, "batch": batch_id(n), "commands": (by_column, by_result),
            "plan_digest": plan_digest, "outputs": outputs,
            "hashes": [plan_digest, *outputs.values(), *(digest for _, digest in gates.values()), req, resp, report_sha]}


def own_paths(fixture: dict[str, Any]) -> list[str]:
    """Every M7-2a read that names the fixture's run, a gate or a batch of it, or a command for it."""
    run = fixture["run"]
    return [f"/api/runs/{run}", f"/api/runs/{run}/plan", f"/api/runs/{run}/plan?revision=1", f"/api/runs/{run}/steps/{STEP_A}",
            f"/api/runs/{run}/steps/{STEP_B}", *(f"/api/gates/{gate}" for gate, _ in fixture["gates"].values()),
            f"/api/gates/{fixture['batch']}", *(f"/api/commands/{command}" for command in fixture["commands"])]


SHARED = ["/api/me", "/api/home", "/api/home?poll=ios", "/api/projects", "/api/runs", "/api/runs?status=failed"]


async def answers(client, paths: list[str]) -> dict[str, Any]:
    """Each path's 200 body, and its JSON text under the key `(path, "text")`."""
    got: dict[Any, Any] = {}
    for path in paths:
        status, body = await get(client, path)
        assert status == 200, (path, body)
        got[path], got[path, "text"] = body, json.dumps(body)
    return got


def texts(got: dict[Any, Any]) -> dict[str, str]:
    return {path[0]: text for path, text in got.items() if isinstance(path, tuple)}


def holding(got: dict[Any, Any], *values: str) -> list[str]:
    """The paths whose answer holds any of `values`."""
    return [path for path, text in texts(got).items() if any(value in text for value in values)]


async def test_pg_a_local_only_fixture_leaves_the_sentinel_out_of_every_answer_and_names_what_it_withholds(pg, pg_dsn, cas):
    local = await planted(pg, cas, 1, "demo", "local_only")
    control = await planted(pg, cas, 2, "open", "cloud_ok")             # the same plants, shown: the fixture is not empty
    run, gates = local["run"], local["gates"]
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        shown = await answers(client, own_paths(control))
        base = f"/api/runs/{control['run']}"
        assert set(holding(shown, SENTINEL)) == {
            f"{base}/plan", f"{base}/plan?revision=1", f"{base}/steps/{STEP_B}",
            *(f"/api/gates/{gate}" for gate, _ in control["gates"].values()),
            *(f"/api/commands/{command}" for command in control["commands"])}

        got = await answers(client, SHARED + own_paths(local))
        assert holding(got, SENTINEL) == []                              # section 4, every answer
        assert RunDetail.model_validate(got[f"/api/runs/{run}"]).withheld == ("steps[*].outputs[*].sha256",)
        assert got[f"/api/runs/{run}/plan"] == got[f"/api/runs/{run}/plan?revision=1"]
        plan = PlanView.model_validate(got[f"/api/runs/{run}/plan"])
        assert (plan.revision, plan.ir, plan.digest) == (1, None, None)
        assert plan.withheld == ("digest", "ir", "steps[*].outputs[*].sha256")
        assert [s.step_id for s in plan.steps] == [STEP_A, STEP_B]       # the steps stay
        body = plan.gate.payload["body"]                                 # section 16.32: the IR's, through the gate too
        assert body["preregistration"] is None and plan.gate.withheld == ("body.preregistration", "body.params")   # C.9
        assert body["diff"] == () and body["steps"] and plan.gate.payload["title"] == "Approve the plan"      # R6-4
        assert got[f"/api/gates/{gates['plan'][0]}"] == got[f"/api/runs/{run}/plan"]["gate"]
        deviation = GateView.model_validate(got[f"/api/gates/{gates['deviation'][0]}"])
        assert (deviation.payload["body"]["locked"], deviation.payload["body"]["proposed"]) == (policy.FLAG_NOTICE,) * 2
        assert deviation.withheld == ("body.locked", "body.proposed") and deviation.payload["body"]["reason"] == FIXED
        step = StepDetail.model_validate(got[f"/api/runs/{run}/steps/{STEP_B}"])
        assert step.withheld == ("step.outputs[*].sha256", "checks[*].detail", "cells[*].code", "cells[*].output")
        assert [e.kind for e in step.events] == ["check.fail", "step.progress", "gate.opened", "step.failed", "run.failed",
                                                 "gate.cancelled", "question.cancelled"]
        assert all((e.summary, e.data, e.withheld) == ("", {}, ("summary", "data")) for e in step.events)
        assert [(c.id, c.status, c.detail) for c in step.checks] == [("stats.srm", "fail", None)]
        assert [(c.call_seq, c.code, c.output) for c in step.cells] == [(1, None, None)]
        assert [(a.status, a.error_code) for a in step.attempts] == [("failed", "check_failed")]             # the code stays
        for command in local["commands"]:
            view = CommandView.model_validate(got[f"/api/commands/{command}"])
            assert (view.result.code, view.result.message, view.withheld, view.run_id) == (*BLANK, run)


async def test_pg_a_loosened_project_never_loosens_an_older_run(pg, pg_dsn, cas):
    """Section 4: the run's own copy counts on every route, so a `local_only` run stays one in a project made `cloud_ok`."""
    local = await planted(pg, cas, 1, "demo", "local_only")
    pg.x("UPDATE core.projects SET data_policy = 'cloud_ok' WHERE id = 'demo'")
    run = local["run"]
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        got = await answers(client, SHARED + own_paths(local))
        assert holding(got, SENTINEL) == [] and holding(got, *local["hashes"]) == []
        assert got[f"/api/runs/{run}"]["run"]["data_policy"] == "local_only"
        assert [(c["run_id"], c["data_policy"]) for c in got["/api/runs"]["runs"]] == [(run, "local_only")]
        assert got[f"/api/runs/{run}/plan"]["withheld"] == ["digest", "ir", "steps[*].outputs[*].sha256"]
        assert GateView.model_validate(got[f"/api/gates/{local['gates']['plan'][0]}"]).withheld == (
            "body.preregistration", "body.params")                                 # §32.16 C.9: the params withheld too
        for command in local["commands"]:
            view = CommandView.model_validate(got[f"/api/commands/{command}"])
            assert (view.result.code, view.result.message, view.withheld) == BLANK


async def test_pg_a_tightened_runs_gates_lose_the_texts_m5_filled_under_the_runs_own_policy(pg, pg_dsn, cas):
    """C7-2, R8-3: the payload was filled under the run's `cloud_ok` copy, so the route must pass that copy as
    `run_policy`; with the effective policy in its place nothing here would be withheld."""
    born = await planted(pg, cas, 1, "demo", "cloud_ok")
    deviation, review = (f"/api/gates/{born['gates'][name][0]}" for name in ("deviation", "review"))
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        before = await answers(client, [deviation, review])
        assert holding(before, SENTINEL) == [deviation, review]
        assert before[deviation]["withheld"] == before[review]["withheld"] == []
        assert before[deviation]["payload"] == born_payload(pg, born, "deviation")                        # whole
        for tightened in ("redacted", "local_only"):                     # stricter than the run's copy, either way
            pg.x("UPDATE core.projects SET data_policy = %s WHERE id = 'demo'", (tightened,))
            got = await answers(client, [deviation, review])
            assert holding(got, SENTINEL) == []
            view = GateView.model_validate(got[deviation])
            assert view.withheld == DEVIATION_PATHS and view.payload["prompt"] is None
            assert [view.payload["body"][side] for side in ("reason", "locked", "proposed")] == [None, None, None]
            assert (view.payload["title"], view.payload["body"]["field"]) == ("Deviation from the pre-registration", "alpha")
            view = GateView.model_validate(got[review])
            assert view.payload["body"]["findings"] is None and view.payload["title"] == "Review the outputs"
            assert view.withheld == (("body.outputs[*].sha256",) if tightened == "local_only" else ()) + ("body.findings",)
        assert pg.x("SELECT data_policy FROM core.runs") == [("cloud_ok",)]                               # its copy stays
        assert holding(await answers(client, SHARED + own_paths(born)), SENTINEL) == []                   # at once, everywhere


def born_payload(pg: Pg, fixture: dict[str, Any], name: str) -> Any:
    return pg.x("SELECT payload FROM core.gates WHERE id = %s", (fixture["gates"][name][0],))[0][0]


async def test_pg_the_local_only_fixture_holds_no_plain_hash_in_any_answer_and_a_decision_binds_by_the_tag(pg, pg_dsn, cas,
                                                                                                         watch):
    """Section 14.1's hash rule (C6-1): the 64-hex of no bound output, of no gate's payload digest and of no plan digest."""
    local = await planted(pg, cas, 1, "demo", "local_only")
    control = await planted(pg, cas, 2, "open", "cloud_ok")
    run, gates = local["run"], local["gates"]
    review, review_digest = gates["review"]
    tags = {tag(digest) for _, digest in gates.values()} | {tag(digest) for _, digest in control["gates"].values()}
    watch += [*local["hashes"], *tags]                                   # nor a log record: a hash, a posted tag
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        shown = await answers(client, own_paths(control))               # under cloud_ok the same rows show their hashes
        assert control["plan_digest"] in shown[f"/api/runs/{control['run']}/plan", "text"]
        assert all(digest in shown[f"/api/runs/{control['run']}", "text"] for digest in control["outputs"].values())
        assert holding(shown, *(digest for _, digest in control["gates"].values())) == [
            f"/api/runs/{control['run']}/steps/{STEP_B}"]                # only gate.opened's data, which binds no decision

        got = await answers(client, SHARED + own_paths(local))
        assert holding(got, *local["hashes"]) == []
        for path, text in texts(got).items():                            # any 64-hex at all is a gate's tag
            assert set(re.findall(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])", text)) <= tags, path
        for path in (f"/api/runs/{run}", f"/api/runs/{run}/plan"):       # each such field null and named
            view = got[path]
            assert [o["sha256"] for s in view["steps"] for o in s["outputs"]] == [None, None, None]
            assert [o["ref"] for o in view["steps"][0]["outputs"]] == [f"demo/{run}/{STEP_A}/profile"]    # by alias
            assert "steps[*].outputs[*].sha256" in view["withheld"]
        plan = PlanView.model_validate(got[f"/api/runs/{run}/plan"])
        assert plan.digest is None and "digest" in plan.withheld and plan.gate.payload_sha256 == tag(gates["plan"][1])
        for step_id in (STEP_A, STEP_B):
            step = StepDetail.model_validate(got[f"/api/runs/{run}/steps/{step_id}"])
            assert all(o.sha256 is None for o in step.step.outputs) and "step.outputs[*].sha256" in step.withheld
        view = GateView.model_validate(got[f"/api/gates/{review}"])
        assert view.payload["body"]["outputs"] == tuple(
            {"name": name, "alias": f"art://demo/{run}/{step_id}/{name}", "sha256": None}
            for name, step_id in (("profile", STEP_A), ("result", STEP_B)))
        assert view.withheld == ("body.outputs[*].sha256",) and view.payload_sha256 == tag(review_digest)

        path = f"/api/gates/{review}"                                    # the decision binds without the digest leaving
        refused = await post(client, path, {"action": "approve", "payload_sha256": review_digest}, idem=IDEM)
        assert message(refused) == (409, "conflict", "this page is out of date: reload")
        assert pg.x("SELECT count(*) FROM core.commands WHERE kind = 'gate_decision'") == [(0,)]
        status, accepted = await post(client, path, {"action": "approve", "payload_sha256": view.payload_sha256}, idem=IDEM)
        assert (status, accepted["kind"], accepted["run_id"]) == (202, "gate_decision", run)
        assert pg.x("SELECT payload ->> 'payload_sha256' FROM core.commands WHERE id = %s", (accepted["command_id"],)) == [
            (review_digest,)]                                            # the row's own digest, on the PC only
        after = await answers(client, [f"/api/commands/{accepted['command_id']}", path])
        assert holding(after, *local["hashes"]) == [] and review_digest not in json.dumps(accepted)


async def test_pg_an_internal_errors_text_is_shown_only_under_cloud_ok_and_a_command_with_no_policy_fails_closed(pg, pg_dsn, cas):
    """C6-2, C7-5, ruling 14: the policy is the run's (its `run_id` column, else its result's `run_id`), else its
    payload's `project_id`; no run and no known project is `local_only`."""
    local = await planted(pg, cas, 1, "demo", "local_only")
    redacted = await planted(pg, cas, 2, "red", "redacted")
    control = await planted(pg, cas, 3, "open", "cloud_ok")
    rejected = functools.partial(pg.command, status="rejected", result=FAILURE)
    closed = {
        "no run and no project": rejected("set_setting", {"key": "k", "value": SENTINEL, "expect": None})[0],
        "a start_run of no project": rejected("start_run", {"text": "x"})[0],
        "an unknown project": rejected("start_run", {"text": "x", "project_id": "nope"})[0],
        "an unknown run in the column": rejected("cancel", {"run_ref": run_id(404)}, run=run_id(404))[0],
        "an unknown run in the result": pg.command("start_run", {"text": "x", "project_id": "open"}, status="rejected",
                                                   result=FAILURE | {"run_id": run_id(404)})[0],
        "a local_only project": rejected("start_run", {"text": "x", "project_id": "demo"})[0],
        "a redacted project": rejected("start_run", {"text": "x", "project_id": "red"})[0],
        "the stricter run over a cloud_ok project": rejected("start_run", {"text": "x", "project_id": "open"},
                                                             run=local["run"])[0],
    }
    open_project = rejected("start_run", {"text": "x", "project_id": "open"})[0]
    not_a_run = rejected("cancel", {"run_ref": "latest", "project_id": "open"}, run="latest")[0]    # the column is no run id
    told = pg.command("cancel", {"run_ref": local["run"]}, run=local["run"], status="rejected",
                      result={"ok": False, "code": "invalid_state", "message": "The run is already over."})[0]
    foreign = pg.command("cancel", {"run_ref": local["run"]}, run=local["run"], status="rejected", result=FAILURE,
                         actor=f"telegram:{OWNER_ID}")[0]
    broken = pg.command("cancel", {"run_ref": local["run"]}, run=local["run"], status="rejected",
                        result={"ok": SENTINEL, "code": "internal_error", "message": SENTINEL})[0]
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        async def seen(command: int) -> tuple[str, str, tuple[str, ...]]:
            status, body = await get(client, f"/api/commands/{command}")
            view = CommandView.model_validate(body)
            assert status == 200 and (SENTINEL in json.dumps(body)) == (view.withheld == ())
            return view.result.code, view.result.message, view.withheld

        for fixture, wanted in ((local, BLANK), (redacted, BLANK), (control, SHOWN)):
            for command in fixture["commands"]:                          # by the column, then by the result's run
                assert await seen(command) == wanted, fixture["project"]
                view = CommandView.model_validate((await get(client, f"/api/commands/{command}"))[1])
                assert view.run_id == fixture["run"] and view.status == "rejected"
        for case, command in closed.items():
            assert await seen(command) == BLANK, case
        assert await seen(open_project) == SHOWN == await seen(not_a_run)
        status, body = await get(client, f"/api/commands/{told}")        # only an internal_error's text is withheld
        assert (status, body["result"]["message"], body["withheld"]) == (200, "The run is already over.", [])
        assert refusal(await get(client, f"/api/commands/{foreign}")) == (404, "not_found")              # not the console's
        answer = await get(client, f"/api/commands/{broken}")            # a result that is no CommandResult: no value out
        assert refusal(answer) == (500, "internal") and SENTINEL not in json.dumps(answer[1])
        pg.x("UPDATE core.projects SET data_policy = 'local_only' WHERE id = 'open'")                     # tightened: at once
        for command in (*control["commands"], open_project, not_a_run):
            assert await seen(command) == BLANK


async def test_pg_a_redacted_fixtures_failure_text_is_in_no_event_no_run_detail_and_no_home(pg, pg_dsn, cas):
    """S2-3: the step's error text travels on into `run.failed`'s reason and the cancelled gate's and question's."""
    fixture = await planted(pg, cas, 1, "demo", "redacted")
    run = fixture["run"]
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        got = await answers(client, SHARED + own_paths(fixture))
        assert holding(got, SENTINEL) == []
        HomeView.model_validate(got["/api/home"])
        detail = RunDetail.model_validate(got[f"/api/runs/{run}"])
        assert (detail.run.status, detail.run.data_policy, detail.withheld) == ("failed", "redacted", ())
        assert detail.waiting == () and detail.run.needs_you == 0        # a failed run's open rows wait for no one (L-155)
        step = StepDetail.model_validate(got[f"/api/runs/{run}/steps/{STEP_B}"])
        events = {e.kind: e for e in step.events}
        assert len(events) == 7
        assert (events["run.failed"].data, events["run.failed"].withheld) == ({"reason": "step_failed"}, ("data.reason",))
        for kind in ("gate.cancelled", "question.cancelled"):
            assert (events[kind].data["reason"], events[kind].withheld) == ("", ("data.reason",))
        assert events["gate.cancelled"].data["gate_id"] == fixture["gates"]["review"][0]
        assert events["step.failed"].data["error"] == {"failure": "check_failed", "message": ""}         # the code stays
        assert events["step.failed"].withheld == ("data.error.message",)
        assert (events["check.fail"].data["detail"], events["check.fail"].withheld) == ("", ("data.detail",))
        assert (events["step.progress"].data, events["step.progress"].summary) == ({"note": "plain"}, "a summary plain")
        assert [(c.detail) for c in step.checks] == ["filtered message"]                                  # CheckOutcome.message
        assert [(c.code, c.output) for c in step.cells] == [("print('plain')", None)] and step.withheld == ("cells[*].output",)
        plan = PlanView.model_validate(got[f"/api/runs/{run}/plan"])     # redacted is not local_only: these stay
        assert plan.ir is not None and plan.digest == fixture["plan_digest"] and plan.withheld == ()


DECIDE = {"action": "edit", "payload_sha256": tag(GATE_DIGEST)}


@pytest.mark.parametrize(("path", "body", "field"), [
    ("/api/runs", {"text": "x", "tier": SENTINEL}, "tier"), ("/api/runs", {"text": "x", SENTINEL: 1}, "?"),
    ("/api/runs", {"text": "x", "uploads": [SENTINEL]}, "uploads.0"), ("/api/runs", {"text": {"a": SENTINEL}}, "text"),
    (f"/api/runs/{RUN}/cancel", {"mode": "now", "why": SENTINEL}, "why"),
    (f"/api/runs/{RUN}/continue", {SENTINEL: SENTINEL}, "?"),
    (f"/api/runs/{RUN}/fork", {"at_step": STEP_A, "why": SENTINEL}, "why"),
    (f"/api/gates/{gate_id(1)}", {"action": SENTINEL}, "action"),
    (f"/api/gates/{gate_id(1)}", {"action": "approve", "payload_sha256": SENTINEL}, "payload_sha256"),
    (f"/api/gates/{batch_id(1)}", {"action": "answer", "use_defaults": SENTINEL}, "use_defaults"),
    ("/api/requests/dry_run", {"text": "x", "attachments": SENTINEL}, "attachments"),
    # what jsonb cannot store (U+0000) or hands back as another number (a float beyond 2^53 - 1): refused at the door
    ("/api/runs", {"text": "a\x00b"}, "text"), ("/api/requests/dry_run", {"text": "a\x00b"}, "text"),
    (f"/api/runs/{RUN}/cancel", {"mode": "now\x00"}, "mode"), (f"/api/runs/{RUN}/continue", {"a\x00": 1}, "?"),
    (f"/api/runs/{RUN}/fork", {"at_step": STEP_A, "params": {"n": 1e16}}, "params.n"),
    (f"/api/gates/{gate_id(1)}", DECIDE | {"action": "reject", "feedback": "a\x00b"}, "feedback"),
    (f"/api/gates/{gate_id(1)}", DECIDE | {"changes": {"k\x00": 1}}, "changes.?"),
    (f"/api/gates/{gate_id(1)}", DECIDE | {"changes": {"n": 1e16}}, "changes.n"),
    (f"/api/gates/{gate_id(1)}", DECIDE | {"changes": {"n": [0.5, {"m": -1e22}]}}, "changes.n.1.m"),
    (f"/api/gates/{batch_id(1)}", {"action": "answer", "values": {"alpha": "x\x00"}}, "values.alpha"),
    (f"/api/gates/{batch_id(1)}", {"action": "answer", "values": {"n": float(2**53)}}, "values.n"),
    (f"/api/gates/{batch_id(1)}", {"action": "answer", "question_id": "q\x00", "option": "a"}, "question_id")])
async def test_a_refused_body_names_the_field_path_and_its_value_is_in_no_answer_and_no_log(path, body, field, caplog):
    """Q-server-7: a route validates its own body, so no pydantic message, which quotes the input, reaches the log."""
    db = Db()
    async with client_for(make_deps(db)) as client:
        answer = await post(client, path, body, idem=IDEM)
    status, code, text = message(answer)
    assert (status, code) == (400, "bad_request") and field in text.split(": ", 1)[1].split(", ") and SENTINEL not in text
    assert db.queries() == [] and not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert support.leaks(caplog, [SENTINEL, "ValidationError"]) == []


class _Records:
    """`caplog`'s surface that `support.leaks` reads, over records no logger ever saw."""

    def __init__(self, texts: list[str]) -> None:
        self._records = [logging.makeLogRecord({"name": "ds_agents.api", "msg": "value=%s", "args": (text,)}) for text in texts]

    def get_records(self, when: str) -> list[logging.LogRecord]:
        return self._records if when == "call" else []


def test_the_log_watch_finds_a_planted_value_a_token_a_key_and_a_posted_tag():
    """The autouse `watch` is not blind: `support.leaks` names each kind of secret this file plants (section 14.1)."""
    posted = tag(GATE_DIGEST)
    for text in (SENTINEL, TOKEN, posted, K_GATE.hex(), repr(K_GATE)):
        assert support.leaks(_Records([f"it said {text}."]), [TOKEN, SENTINEL, posted]), text
    clean = _Records(["request method=GET route=/api/gates/{id} status=200 ms=1"])
    assert support.leaks(clean, [TOKEN, SENTINEL, posted]) == []
