"""M6-7, the librarian (docs/contracts/M6.md §8, §13 M6-7, Erratum 3 §19.4): `pg` tests.

A sweep over an ended run writes one episode per decided gate of the four kinds, per settled question and one summary, each
`summary_status: "skipped"`, with no LLM call; a second sweep writes nothing; a running run is skipped. `memory.search` finds
an episode by a title word and keeps other projects' episodes out unless all three policies are `cloud_ok`. Only an owner's
answer and an `owner:` decision become `owner` evidence. `decisions()` and `episodes()` read the same table. `pin_memory`
writes one `pin` per ref of the project and refuses any other ref. No episode holds a planted secret.
"""
from __future__ import annotations

import asyncio
import hashlib
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.types.json import Jsonb

from ds_agents import llm
from ds_agents.db.pool import make_pool
from ds_agents.engine import commands
from ds_agents.engine.commands import CommandRow
from ds_agents.knowledge.evidence import EvidenceItem
from ds_agents.services import librarian
from ds_agents.tools import registry as tool_registry

SHA = "a" * 64


def rid(n: int) -> str:
    return f"run_{n:026d}"


def gid(n: int) -> str:
    return f"gate_{n:026d}"


def qid(n: int) -> str:
    return f"q_{n:026d}"


@pytest.fixture
def db(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        for project, policy in (("demo", "cloud_ok"), ("other", "cloud_ok"), ("secret-lab", "local_only")):
            conn.execute("INSERT INTO core.projects (id, title, data_policy) VALUES (%s, %s, %s)", (project, project, policy))
        yield conn


@pytest.fixture
async def pool(pg_dsn):
    p = make_pool(pg_dsn, name="dsa-librarian-test", min_size=1, max_size=2)
    await p.open()
    try:
        yield p
    finally:
        await p.close()


@pytest.fixture
def registered(pool, monkeypatch):
    # private copies without this module's names, so a registration another test left behind is never the one under test
    monkeypatch.setattr(tool_registry, "_IMPLS", {k: v for k, v in tool_registry._IMPLS.items() if k not in librarian.TOOLS})
    monkeypatch.setattr(commands, "_HANDLERS", {k: v for k, v in commands._HANDLERS.items() if k != "pin_memory"})
    librarian.register(pool=pool)
    librarian.register_commands(pool=pool)
    return pool


@pytest.fixture
def no_llm(monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("the librarian makes no LLM call (M6-D43)")

    monkeypatch.setattr(llm, "complete", refuse)
    monkeypatch.setattr(llm, "acomplete", refuse)


def run(db, n: int, *, project="demo", status="completed", policy="cloud_ok", text="Compare the two checkout flows",
        title="", finished="2026-05-01T10:00:00Z") -> str:
    run_id = rid(n)
    db.execute("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile, "
               "current_revision, finished_at) VALUES (%s, %s, 'T2', %s, %s, %s, 'cli', %s, 'free-proxy', 1, %s)",
               (run_id, project, status, title, Jsonb({"text": text, "actor": "cli"}), policy, finished))
    db.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) VALUES (%s, 1, %s, %s, 'r', "
               "'approved')", (run_id, SHA, Jsonb({"pins": {"cookbooks": [["stats.ab_test", "1.0.0", SHA]]}})))
    return run_id


def gate(db, run_id: str, n: int, *, kind="method_choice", status="approved", action="choose", option="welch_t",
         decided_by="owner:7", at="2026-05-01T09:00:00Z", step="analysis.test") -> str:
    gate_id = gid(n)
    decision = None if status in ("open", "cancelled") else {"gate_id": gate_id, "action": action, "decided_by": decided_by,
                                                              "payload_sha256": SHA, **({"option": option} if option else {})}
    db.execute("INSERT INTO core.gates (id, run_id, revision, step_id, kind, status, payload, payload_sha256, default_action, "
               "decision, decided_by, decided_at) VALUES (%s, %s, 1, %s, %s, %s, '{}', %s, 'approve', %s, %s, %s)",
               (gate_id, run_id, step, kind, status, SHA, None if decision is None else Jsonb(decision),
                None if decision is None else decided_by, None if decision is None else at))
    return gate_id


def question(db, run_id: str, n: int, *, text="Which metric counts as a conversion?", status="answered", option="paid",
             value="paid", answered_by="owner:7", at="2026-05-01T08:00:00Z", options=None) -> str:
    question_id = qid(n)
    opts = [{"id": "paid", "label": "A paid order"}, {"id": "click", "label": "A click"}] if options is None else options
    answer = None if status in ("open", "cancelled") else {"option": option, "value": value}
    db.execute("INSERT INTO core.questions (id, batch_id, run_id, step_id, question, options, default_option, status, answer, "
               "answered_by, answered_at) VALUES (%s, 'b_1', %s, 'intake.ask', %s, %s, 'click', %s, %s, %s, %s)",
               (question_id, run_id, text, Jsonb(opts), status, None if answer is None else Jsonb(answer),
                answered_by if status == "answered" else None, None if answer is None else at))
    return question_id


def event(db, run_id: str, kind: str, data: dict) -> None:
    db.execute("SELECT core.append_event(%s, %s, 'system', %s)", (run_id, kind, Jsonb(data)))


def rows(db, sql: str = "", params: tuple = ()) -> list[tuple]:
    return db.execute("SELECT kind, key, title, facts, summary, summary_status, refs, data_policy, run_id, project_id, "
                      "created_at FROM core.memory_episodes " + sql + " ORDER BY kind, key", params).fetchall()


async def search(pool, q: str, *, project="demo", policy="cloud_ok", **args) -> dict:
    impl = tool_registry.implementation("memory.search")
    ctx = SimpleNamespace(run=SimpleNamespace(project_id=project, data_policy=policy))
    out = await impl.run(tool_registry.ToolCall(ctx=ctx, args=impl.args_model(q=q, **args), call_seq=1))
    assert isinstance(out.text, str) and out.text
    return out.data


async def pin(pool, payload: dict, actor="console:7"):
    handler = commands.handler_for("pin_memory")
    row = CommandRow(id=1, kind="pin_memory", run_id=None, payload=payload, actor=actor, dedupe_key=None, created_ms=0)
    async with pool.connection() as conn, conn.transaction():
        return (await handler(None, conn, row)).result


# --- the sweep (§8.4) -------------------------------------------------------------------------------------------------------


def full_run(db) -> str:
    run_id = run(db, 1)
    gate(db, run_id, 1, kind="plan", action="approve", option=None)
    gate(db, run_id, 2)                                                       # method_choice, owner's option
    gate(db, run_id, 3, kind="deviation", status="expired", action="reject", option=None, decided_by="timeout")
    gate(db, run_id, 4, kind="argus_plan", action="approve", option=None, decided_by="auto:policy")
    gate(db, run_id, 5, kind="report", action="approve", option=None)          # not one of the four kinds
    gate(db, run_id, 6, kind="method_choice", status="open")                   # not decided
    gate(db, run_id, 7, kind="plan", status="cancelled")                       # not decided
    question(db, run_id, 1)
    question(db, run_id, 2, text="Which window?", status="defaulted", option="click", value="click")
    question(db, run_id, 3, status="cancelled")
    question(db, run_id, 4, status="open")
    event(db, run_id, "step.completed", {"revision": 1, "attempt": 1, "resource": "batch", "duration_ms": 5,
                                         "outputs": [{"name": "summary", "alias": f"art://demo/{run_id}/eda.profile/summary",
                                                      "sha256": SHA}]})
    event(db, run_id, "step.degraded", {"revision": 1, "attempt": 1, "degradation": "rules_routing"})
    event(db, run_id, "service.degraded", {"service": "noetrix", "reason": "noetrix_unavailable"})
    conflict = {"bundle_id": "eb_" + "0" * 26, "bundle_sha256": SHA, "rule": "method", "items": ["nx001", "wb001"]}
    event(db, run_id, "knowledge.conflict", {**conflict, "conflict_id": "c1", "status": "open"})
    event(db, run_id, "knowledge.conflict", {**conflict, "conflict_id": "c2", "status": "open"})
    event(db, run_id, "knowledge.conflict", {**conflict, "conflict_id": "c2", "status": "resolved", "winner": "nx001"})
    return run_id


@pytest.mark.pg
async def test_a_sweep_writes_one_episode_per_decided_gate_per_settled_question_and_one_summary(db, pool, no_llm):
    run_id = full_run(db)
    assert await librarian.sweep_once(pool) == (run_id,)
    got = rows(db)
    assert [(k, key) for k, key, *_ in got] == sorted(
        [("decision", gid(1)), ("decision", gid(2)), ("decision", gid(3)), ("decision", gid(4)),
         ("owner_answer", qid(1)), ("owner_answer", qid(2)), ("run_summary", "summary")])
    assert all(r[4] is None and r[5] == "skipped" and r[7] == "cloud_ok" and r[8] == run_id and r[9] == "demo" for r in got)
    by_key = {r[1]: r for r in got}                                           # key -> (kind, key, title, facts, ..., refs, ...)
    assert by_key[gid(2)][3] == {"gate_kind": "method_choice", "action": "choose", "decided_by": "owner:7",
                                 "option": "welch_t", "step_id": "analysis.test"}
    assert by_key[gid(2)][6] == [gid(2)]
    assert by_key[gid(3)][3]["decided_by"] == "timeout" and by_key[gid(3)][3]["option"] is None
    assert by_key["summary"][3] == {"request": "Compare the two checkout flows", "tier": "T2", "cookbooks": ["stats.ab_test"],
                                    "status": "completed", "outputs": [f"art://demo/{run_id}/eda.profile/summary"],
                                    "degradations": ["noetrix_unavailable", "rules_routing"], "open_conflicts": 1}
    assert by_key["summary"][2] == "Compare the two checkout flows"
    for id_, kind, key in db.execute("SELECT id, kind, key FROM core.memory_episodes").fetchall():
        assert id_ == librarian.episode_id("demo", run_id, kind, key)


@pytest.mark.pg
async def test_the_owner_answer_holds_the_question_and_the_answer_text_from_core_questions(db, pool):
    run_id = run(db, 1)
    question(db, run_id, 1)
    question(db, run_id, 2, text="Name the metric column", options=[], option=None, value="revenue_eur")
    await librarian.sweep_once(pool)
    facts = dict(db.execute("SELECT key, facts FROM core.memory_episodes WHERE kind = 'owner_answer'").fetchall())
    assert facts[qid(1)] == {"question": "Which metric counts as a conversion?", "answer": "A paid order", "defaulted": False,
                             "answered_by": "owner:7"}
    assert facts[qid(2)] == {"question": "Name the metric column", "answer": "revenue_eur", "defaulted": False,
                             "answered_by": "owner:7"}


@pytest.mark.pg
async def test_a_second_sweep_writes_nothing_and_a_running_run_is_skipped(db, pool):
    done = full_run(db)
    running = run(db, 2, status="running", finished=None)
    question(db, running, 9)
    assert await librarian.sweep_once(pool) == (done,)
    before = rows(db)
    assert await librarian.sweep_once(pool) == ()
    assert rows(db) == before
    assert rows(db, "WHERE run_id = %s", (running,)) == []


@pytest.mark.pg
async def test_failed_and_cancelled_runs_are_swept_too(db, pool):
    failed, cancelled = run(db, 1, status="failed"), run(db, 2, status="cancelled", finished=None)
    assert sorted(await librarian.sweep_once(pool)) == [failed, cancelled]
    statuses = {r[8]: r[3]["status"] for r in rows(db, "WHERE kind = 'run_summary'")}
    assert statuses == {failed: "failed", cancelled: "cancelled"}


@pytest.mark.pg
async def test_the_sweep_loop_writes_episodes_and_ends_when_cancelled(db, pool, monkeypatch):
    monkeypatch.setattr(librarian, "LIBRARIAN_POLL_S", 0.05)
    run_id = run(db, 1)
    task = asyncio.create_task(librarian.sweep_loop(pool))
    for _ in range(200):
        if rows(db, "WHERE run_id = %s AND kind = 'run_summary'", (run_id,)):
            break
        await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(rows(db, "WHERE run_id = %s", (run_id,))) == 1


# --- memory.search (§8.3) ---------------------------------------------------------------------------------------------------


@pytest.mark.pg
async def test_memory_search_finds_an_episode_by_a_word_of_its_title(db, registered):
    full_run(db)
    await librarian.sweep_once(registered)
    data = await search(registered, "checkout")
    assert [e["kind"] for e in data["episodes"]] == ["run_summary"]
    hit = data["episodes"][0]
    assert set(hit) == {"id", "kind", "key", "title", "summary", "facts", "refs", "created_at"}
    assert isinstance(data["retrieved_at"], str)
    assert [e["key"] for e in (await search(registered, "welch_t", kinds=["decision"]))["episodes"]] == [gid(2)]
    assert (await search(registered, "welch_t", kinds=["owner_answer"]))["episodes"] == []
    assert len((await search(registered, "gate", limit=2))["episodes"]) == 2


def test_the_search_arguments_are_bounded():
    from pydantic import ValidationError
    for bad in ({"q": "ab"}, {"q": "x" * 201}, {"q": "abc", "limit": 0}, {"q": "abc", "limit": 11},
                {"q": "abc", "kinds": ["note"]}, {"q": "abc", "other": 1}):
        with pytest.raises(ValidationError):
            librarian.SearchArgs(**bad)
    assert librarian.SearchArgs(q="abc").limit == 5
    assert set(librarian.SearchArgs(q="abc").kinds) == {"run_summary", "decision", "owner_answer", "pin"}


def welch(db, n: int, *, project: str, policy="cloud_ok") -> str:
    run_id = run(db, n, project=project, policy=policy, text="Pick a test")
    question(db, run_id, n, text="Use the Welch test?", options=[], option=None, value="yes please")
    return run_id


@pytest.mark.pg
async def test_another_projects_episode_is_returned_only_when_all_three_policies_are_cloud_ok(db, registered):
    welch(db, 1, project="other")
    welch(db, 2, project="other", policy="redacted")      # the run's copied policy is redacted, the project's is cloud_ok
    await librarian.sweep_once(registered)
    found = await search(registered, "welch", project="demo", kinds=["owner_answer"])
    assert [e["key"] for e in found["episodes"]] == [qid(1)]
    for policy in ("redacted", "local_only"):                                    # the calling run's policy
        assert (await search(registered, "welch", project="demo", policy=policy))["episodes"] == []
    own = await search(registered, "welch", project="other", policy="local_only", kinds=["owner_answer"])
    assert sorted(e["key"] for e in own["episodes"]) == [qid(1), qid(2)]        # a project always reads its own


@pytest.mark.pg
async def test_tightening_a_project_withholds_its_older_episodes_from_every_other_project(db, registered):
    welch(db, 1, project="other")
    await librarian.sweep_once(registered)
    assert (await search(registered, "welch", project="demo"))["episodes"]
    db.execute("UPDATE core.projects SET data_policy = 'redacted' WHERE id = 'other'")
    assert (await search(registered, "welch", project="demo"))["episodes"] == []
    assert (await search(registered, "welch", project="other"))["episodes"]


@pytest.mark.pg
async def test_no_episode_of_a_local_only_project_reaches_another_project(db, registered):
    welch(db, 1, project="secret-lab", policy="local_only")
    await librarian.sweep_once(registered)
    db.execute("UPDATE core.memory_episodes SET data_policy = 'cloud_ok'")       # even a mis-copied episode stays home
    for project in ("demo", "other"):
        assert (await search(registered, "welch", project=project))["episodes"] == []
    assert (await search(registered, "welch", project="secret-lab", policy="local_only"))["episodes"]


# --- what becomes evidence (§8.3, M6-D32) -----------------------------------------------------------------------------------


@pytest.mark.pg
async def test_only_an_owners_answer_and_an_owner_decision_become_owner_items(db, registered):
    full_run(db)
    await librarian.sweep_once(registered)
    assert (await pin(registered, {"project": "demo", "ref": rid(1), "note": "the checkout run"})).ok
    data = await search(registered, "checkout OR welch_t OR conversion OR window OR deviation OR argus_plan OR plan", limit=10)
    kinds = {(e["kind"], e["key"]) for e in data["episodes"]}
    assert {("run_summary", "summary"), ("pin", hashlib.sha256(rid(1).encode()).hexdigest()), ("owner_answer", qid(2)),
            ("decision", gid(3)), ("decision", gid(4)), ("owner_answer", qid(1)), ("decision", gid(2))} <= kinds
    items = {e["key"]: librarian.owner_item(e, item_id="ow001", retrieved_at=data["retrieved_at"]) for e in data["episodes"]}
    evidence = {k for k, v in items.items() if v is not None}
    assert evidence == {qid(1), gid(2)}             # defaulted, timeout, auto:*, summary, pin and an option-less plan: none
    answer, decision = items[qid(1)], items[gid(2)]
    assert isinstance(answer, EvidenceItem) and answer.source_kind == "owner" and answer.provenance == "owner"
    assert answer.quote == "A paid order" and answer.quote_verified and answer.credibility.base == 0.9
    assert answer.locator == {"question_id": qid(1), "answered_by": "owner:7"}
    assert answer.content_sha256 == hashlib.sha256(b"A paid order").hexdigest()
    assert decision.quote == "welch_t" and decision.locator == {"question_id": gid(2), "answered_by": "owner:7"}


@pytest.mark.pg
async def test_an_owner_item_is_stale_after_180_days_at_the_results_retrieved_at(db, registered):
    run_id = run(db, 1)
    question(db, run_id, 1, at="2020-01-01T00:00:00Z")
    question(db, run_id, 2, text="Which metric counts as a conversion now?", at="2999-01-01T00:00:00Z")
    await librarian.sweep_once(registered)
    data = await search(registered, "conversion", kinds=["owner_answer"])
    flags = {e["key"]: librarian.owner_item(e, item_id="ow001", retrieved_at=data["retrieved_at"]).flags
             for e in data["episodes"]}
    assert flags == {qid(1): ("stale",), qid(2): ()}


# --- decisions() and episodes() (§8.3) --------------------------------------------------------------------------------------


@pytest.mark.pg
async def test_decisions_are_in_time_order_and_episodes_are_every_kind_newest_first(db, pool):
    run_id = run(db, 1, finished="2026-05-03T00:00:00Z")
    gate(db, run_id, 1, at="2026-05-02T00:00:00Z")
    question(db, run_id, 1, at="2026-05-01T00:00:00Z")
    gate(db, run_id, 2, kind="plan", action="approve", option=None, at="2026-05-01T12:00:00Z")
    other = run(db, 2, project="other")
    question(db, other, 2)
    await librarian.sweep_once(pool)
    async with pool.connection() as conn:
        decided = await librarian.decisions("demo", conn=conn)
        listed = await librarian.episodes("demo", conn=conn)
    assert [e.key for e in decided] == [qid(1), gid(2), gid(1)]
    assert all(isinstance(e, librarian.Episode) and e.project_id == "demo" for e in listed)
    assert [e.kind for e in listed] == ["run_summary", "decision", "decision", "owner_answer"]
    assert [e.created_at for e in listed] == sorted((e.created_at for e in listed), reverse=True)


# --- pin_memory (§8.1, M6-D40) ----------------------------------------------------------------------------------------------


def artifact(db, run_id: str, *, project="demo", step="eda.profile", name="summary", sha=SHA) -> str:
    alias = f"art://{project}/{run_id}/{step}/{name}"
    db.execute("INSERT INTO core.artifacts (alias, sha256, project_id, run_id, revision, attempt, kind, media_type, size_bytes, "
               "storage, location) VALUES (%s, %s, %s, %s, 1, 1, 'table.parquet', 'application/x-parquet', 1, 'cas', 'x')",
               (alias, sha, project, run_id))
    return alias


@pytest.mark.pg
async def test_pin_memory_writes_one_pin_for_a_ref_of_the_project_and_nothing_for_a_second_identical_command(db, registered):
    run_id = run(db, 1)
    alias = artifact(db, run_id)
    ref = alias.removeprefix("art://")
    first = await pin(registered, {"project": "demo", "ref": ref, "note": "the profile we trust"})
    assert first.ok and first.code == "applied" and first.run_id == run_id
    again = await pin(registered, {"project": "demo", "ref": ref, "note": "the profile we trust"})
    assert again.ok and again.code == "already"
    got = rows(db, "WHERE kind = 'pin'")
    assert len(got) == 1
    kind, key, title, facts, summary, status, refs, policy, run_of, project, _ = got[0]
    assert key == hashlib.sha256(ref.encode()).hexdigest() and title == "the profile we trust" and run_of == run_id
    assert facts == {"ref": ref, "note": "the profile we trust", "pinned_by": "owner:7"} and refs == [alias]
    assert (summary, status, policy, project) == (None, "skipped", "cloud_ok", "demo")


@pytest.mark.pg
async def test_a_pin_of_an_identity_or_a_run_of_the_project_is_written_with_the_projects_policy_and_the_ref_as_title(
        db, registered):
    run_id = run(db, 1)
    artifact(db, run_id, sha="b" * 64)
    db.execute("UPDATE core.projects SET data_policy = 'redacted' WHERE id = 'demo'")
    identity = f"demo/sha256/{'b' * 64}"
    assert (await pin(registered, {"project": "demo", "ref": identity})).ok
    assert (await pin(registered, {"project": "demo", "ref": run_id})).ok
    got = {r[3]["ref"]: r for r in rows(db, "WHERE kind = 'pin'")}
    assert got[identity][2] == identity[:120] and got[identity][7] == "redacted" and got[identity][8] == run_id
    assert got[run_id][2] == run_id and got[run_id][8] == run_id and got[run_id][6] == [run_id]


@pytest.mark.pg
async def test_pin_memory_fails_for_a_ref_of_another_project_or_no_artifact_and_writes_nothing(db, registered):
    mine, theirs = run(db, 1), run(db, 2, project="other")
    alias = artifact(db, theirs, project="other")
    artifact(db, theirs, project="other", name="other_copy", sha="c" * 64)
    for ref in (alias.removeprefix("art://"),                        # another project's alias
                f"demo/{mine}/eda.profile/missing",                   # no artifact
                f"other/sha256/{'c' * 64}",                           # another project's identity
                f"demo/sha256/{'c' * 64}",                            # an identity no row of the project binds
                theirs,                                               # another project's run
                rid(99),                                              # no run
                "not a ref"):
        result = await pin(registered, {"project": "demo", "ref": ref})
        assert not result.ok and result.code == "not_found", ref
    assert not (await pin(registered, {"project": "nope", "ref": mine})).ok
    assert rows(db, "WHERE kind = 'pin'") == []


@pytest.mark.pg
async def test_register_and_register_commands_double_nothing(registered):
    impl, handler = tool_registry.implementation("memory.search"), commands.handler_for("pin_memory")
    assert impl is not None and handler is not None
    librarian.register(pool=registered)
    librarian.register_commands(pool=registered)
    assert tool_registry.implementation("memory.search") is impl and commands.handler_for("pin_memory") is handler


# --- no secret in an episode (§1.4 rule 4) ----------------------------------------------------------------------------------


@pytest.mark.pg
async def test_no_episode_holds_a_planted_secret(db, registered, monkeypatch):
    planted = "pl4nted-s3cret-value-0042"
    monkeypatch.setenv("DSA_PLANTED_TOKEN", planted)
    run_id = run(db, 1, text=f"Use key {planted} for the checkout", title=f"Checkout {planted}")
    gate(db, run_id, 1, option=f"opt-{planted}")
    question(db, run_id, 1, text=f"Paste {planted}?", options=[], option=None, value=f"here {planted}")
    alias = artifact(db, run_id)
    assert (await pin(registered, {"project": "demo", "ref": alias.removeprefix("art://"), "note": f"note {planted}"})).ok
    await librarian.sweep_once(registered)
    text = db.execute("SELECT string_agg(title || facts::text || refs::text || coalesce(summary, ''), ' ') "
                      "FROM core.memory_episodes").fetchone()[0]
    assert planted not in text and text.count("[redacted:DSA_PLANTED_TOKEN]") >= 6


# --- review findings (w33b) -------------------------------------------------------------------------------------------------

RAW = "customer 4411 balance 90017 raw row"


@pytest.mark.pg
@pytest.mark.parametrize("caller", ["cloud_ok", "redacted"])
async def test_loosening_a_project_never_hands_its_local_only_episodes_to_a_looser_run(db, registered, caller):
    db.execute("UPDATE core.projects SET data_policy = 'local_only' WHERE id = 'demo'")
    r1 = run(db, 1, policy="local_only", text="Score the churn table")
    question(db, r1, 1, text=f"Is this the row to drop: {RAW}?", options=[], option=None, value="yes drop it")
    await librarian.sweep_once(registered)
    db.execute("UPDATE core.projects SET data_policy = 'cloud_ok' WHERE id = 'demo'")   # the owner loosens the project
    assert (await search(registered, "balance", project="demo", policy=caller))["episodes"] == []
    assert (await search(registered, "balance", project="demo", policy="local_only"))["episodes"]


@pytest.mark.pg
async def test_an_older_cloud_ok_run_never_reads_a_newer_local_only_episode_of_its_project(db, registered):
    db.execute("UPDATE core.projects SET data_policy = 'local_only' WHERE id = 'demo'")  # tightened while an older run runs
    r_new = run(db, 2, policy="local_only")
    question(db, r_new, 2, text=f"Confirm {RAW}?", options=[], option=None, value="confirmed")
    await librarian.sweep_once(registered)
    assert (await search(registered, "balance", project="demo", policy="cloud_ok"))["episodes"] == []


@pytest.mark.pg
async def test_a_run_continued_after_a_resumable_cancel_is_swept_again_when_it_ends(db, pool):
    run_id = run(db, 1, status="cancelled")
    gate(db, run_id, 1, kind="method_choice", status="open")                    # kept open for /continue (M3a-D29)
    assert await librarian.sweep_once(pool) == (run_id,)
    db.execute("UPDATE core.runs SET status = 'completed', finished_at = now() WHERE id = %s", (run_id,))
    db.execute("UPDATE core.gates SET status = 'approved', decision = %s, decided_by = 'owner:7', decided_at = now() "
               "WHERE id = %s", (Jsonb({"gate_id": gid(1), "action": "choose", "decided_by": "owner:7", "payload_sha256": SHA,
                                        "option": "welch_t"}), gid(1)))
    assert await librarian.sweep_once(pool) == (run_id,)
    got = rows(db)
    assert [(r[0], r[1]) for r in got] == [("decision", gid(1)), ("run_summary", "summary")]
    assert got[1][3]["status"] == "completed"
    assert await librarian.sweep_once(pool) == ()


@pytest.mark.pg
async def test_a_second_identical_identity_pin_after_a_later_binding_changes_nothing(db, registered):
    r1, r2 = run(db, 1), run(db, 2)
    artifact(db, r1, sha="b" * 64)
    ref = "demo/sha256/" + "b" * 64
    assert (await pin(registered, {"project": "demo", "ref": ref})).code == "applied"
    db.execute("UPDATE core.artifacts SET bound_at = now() - interval '1 day'")
    artifact(db, r2, step="eda.other", sha="b" * 64)                            # the same bytes bound again by a later run
    assert (await pin(registered, {"project": "demo", "ref": ref})).code == "already"
    assert [r[8] for r in rows(db, "WHERE kind = 'pin'")] == [r1]


@pytest.mark.pg
async def test_a_pin_carries_its_refs_strictest_policy_and_a_looser_run_never_finds_it(db, registered):
    db.execute("UPDATE core.projects SET data_policy = 'local_only' WHERE id = 'demo'")
    run_id = run(db, 1, policy="local_only")
    alias = artifact(db, run_id)
    db.execute("UPDATE core.projects SET data_policy = 'cloud_ok' WHERE id = 'demo'")    # loosened before the pin
    assert (await pin(registered, {"project": "demo", "ref": alias.removeprefix("art://"), "note": "the churn rows"})).ok
    assert [r[7] for r in rows(db, "WHERE kind = 'pin'")] == ["local_only"]
    for caller in ("cloud_ok", "redacted"):
        assert (await search(registered, "churn", project="demo", policy=caller, kinds=["pin"]))["episodes"] == []
    assert (await search(registered, "churn", project="demo", policy="local_only", kinds=["pin"]))["episodes"]


@pytest.mark.pg
@pytest.mark.parametrize("newest", ["cloud_ok", "redacted"])
async def test_an_identity_pin_carries_the_strictest_policy_of_every_run_that_binds_it(db, registered, newest):
    older = "redacted" if newest == "cloud_ok" else "cloud_ok"
    r_old, r_new = run(db, 1, policy=older), run(db, 2, policy=newest)
    artifact(db, r_old, sha="b" * 64)
    db.execute("UPDATE core.artifacts SET bound_at = now() - interval '1 day'")
    artifact(db, r_new, step="eda.other", sha="b" * 64)                         # the newest binding is r_new's
    assert (await pin(registered, {"project": "demo", "ref": "demo/sha256/" + "b" * 64})).ok
    assert [(r[7], r[8]) for r in rows(db, "WHERE kind = 'pin'")] == [("redacted", r_new)]


@pytest.mark.pg
async def test_a_free_text_answer_by_default_is_stored_as_its_value(db, pool):
    run_id = run(db, 1)
    # what questions.answer's use_defaults stores for a free-text parameter whose default is the string "revenue"
    question(db, run_id, 1, text="stats.ab_test.metric: Value for metric (str)", options=[], option='"revenue"', value="revenue")
    await librarian.sweep_once(pool)
    answer = db.execute("SELECT facts ->> 'answer' FROM core.memory_episodes WHERE kind = 'owner_answer'").fetchone()[0]
    assert answer == "revenue"
