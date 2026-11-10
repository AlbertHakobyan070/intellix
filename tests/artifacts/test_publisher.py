# ruff: noqa: E501
"""M4-5p: the publisher (docs/contracts/M4b.md sections 6.2-6.4). The pure halves (degradations, `decisive_nulls`, write-once,
`params_defaulted`) are hermetic; the claim, the savepoint, the cards and the files run on the throwaway PostgreSQL (`pg`)."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path

import nbformat
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ds_agents.artifacts import publisher as pub
from ds_agents.artifacts.publisher import (
    PublishConflict,
    Publisher,
    QuestionRow,
    decisive_nulls,
    degradations,
    ext_of,
    limitations_block,
    params_defaulted,
    write_once,
)
from ds_agents.config import Paths
from ds_agents.engine.state import question_id
from ds_agents.engine.substrate_reconciler import _OVERDUE
from ds_agents.events.append import append_event
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import (
    ArtifactContract,
    Budget,
    GatePolicy,
    MethodChoice,
    Origin,
    Pins,
    PlanRevision,
    Step,
)
from ds_agents.plan.tables import evaluate_table, parse_table
from tests.artifacts.support import PROJECT, run_id, sha

TABLE_TEXT = """rule_id,profile.skew_severe,design.paired,out.test,out.fallback,out.tie,out.options,why_not,source
t_skew,true,*,sign_test,none,false,*,why,src
default,*,*,welch_t,none,false,*,why,src
TIE_ROW_PLACEHOLDER
"""
TABLE = parse_table(TABLE_TEXT.replace("TIE_ROW_PLACEHOLDER\n", ""), pack="stats.test_selection",
                    path="skills/stats.test_selection/tables/t.csv", digest="a" * 64)
TIE_TABLE = parse_table(
    "rule_id,design.groups,out.test,out.fallback,out.tie,out.options,why_not,source\n"
    "tie_row,1,tie,none,true,\"{a,b}\",why,src\ndefault,*,welch_t,none,false,*,why,src\n",
    pack="stats.test_selection", path="skills/stats.test_selection/tables/tie.csv", digest="b" * 64)
TABLES = {"t.csv": TABLE, "tie.csv": TIE_TABLE}
NOT_AVAILABLE = "check not available until M5-2"


def choice(inputs, *, table=TABLE, step="stats.select", **override) -> MethodChoice:
    record = evaluate_table(table, inputs)
    return MethodChoice(**{**record, "choice_id": f"{step}:{table.key}", "inputs": inputs, "decided_by": "table", **override})


# --- pure: write-once, extensions, the block ------------------------------------------------------------------------------------


def test_write_once_writes_then_treats_the_same_bytes_as_a_no_op_and_refuses_other_bytes(tmp_path):
    target = tmp_path / "deep" / "a.md"
    assert write_once(target, b"one") is True and target.read_bytes() == b"one"
    assert write_once(target, b"one") is False
    with pytest.raises(PublishConflict) as raised:
        write_once(target, b"two")
    assert raised.value.path == target and target.read_bytes() == b"one"
    assert [p.name for p in target.parent.iterdir()] == ["a.md"]                 # no temporary file is left behind


def test_extensions_come_from_the_media_type():
    assert [ext_of(m) for m in ("text/markdown", "image/png", "application/json; charset=utf-8", "application/x-ipynb+json")] == [
        ".md", ".png", ".json", ".ipynb"]
    assert ext_of("application/x-unheard-of") == ".bin"


def test_the_limitations_block_lists_one_line_per_reason_and_is_empty_without_any():
    assert limitations_block(()) == ""
    block = limitations_block(("a", "b:c"))
    assert "> - `a`" in block and "> - `b:c`" in block and block.endswith("\n\n")


# --- pure: decisive_nulls and the method reasons --------------------------------------------------------------------------------


def test_decisive_nulls_names_the_null_that_alone_kept_a_row_above_the_winner_from_matching():
    assert decisive_nulls(TABLE, {"profile": {"skew_severe": None}, "design": {"paired": False}}) == ("profile.skew_severe",)
    assert decisive_nulls(TABLE, {"profile": {"skew_severe": False}, "design": {"paired": False}}) == ()
    assert decisive_nulls(TABLE, {"profile": {"skew_severe": True}, "design": {"paired": False}}) == ()   # the row won


def test_decisive_nulls_on_the_shipped_selector_table():
    from ds_agents.plan.tables import load_table

    root = Path(__file__).resolve().parents[2]
    table = load_table(root / "skills/stats.test_selection/tables/test_selector.csv", root=root, pack="stats.test_selection")
    design = {"groups": 2, "paired": False}
    cont = {"profile": {"outcome": {"type": "continuous"}, "n_min": 15, "skew_severe": None, "min_expected_count": 9}, "design": design}
    binary = {"profile": {"outcome": {"type": "binary"}, "n_min": 30, "skew_severe": False, "min_expected_count": 9}, "design": design}
    assert decisive_nulls(table, cont) == ("profile.skew_severe",)
    assert decisive_nulls(table, binary) == ()
    binary["profile"]["min_expected_count"] = None
    assert decisive_nulls(table, binary) == ("profile.min_expected_count",)


def degrade(choices, *, events=(), reports=(), profiled=False, defaulted=(), untraced=0):
    return degradations(events=events, choices=choices, tables=TABLES, reports=reports, profiled=profiled, defaulted=defaulted,
                        untraced=untraced)


NULL_SKEW = {"profile": {"skew_severe": None}, "design": {"paired": False}}
PLAIN = {"profile": {"skew_severe": False}, "design": {"paired": False}}


def test_a_null_input_that_blocked_a_row_gives_method_inputs_missing_with_its_path():
    c = choice(NULL_SKEW)
    assert degrade([(c, "welch_t")]) == ("method_inputs_missing:stats.select:t.csv:profile.skew_severe",)


def test_an_unchecked_choice_never_also_gives_method_inputs_missing():
    c = choice(PLAIN, digest="c" * 64, missing_inputs=("design.paired",))
    assert degrade([(c, "welch_t")]) == ("method_inputs_unchecked:stats.select:t.csv",)
    absent = choice(PLAIN, missing_inputs=("design.paired",))
    assert degradations(events=(), choices=[(absent, "welch_t")], tables={}, reports=(), profiled=False) == (
        "method_inputs_unchecked:stats.select:t.csv",)


def test_a_clean_choice_that_ran_its_test_gives_no_reason():
    assert degrade([(choice(PLAIN), "welch_t")]) == ()


def test_missing_inputs_of_the_record_join_the_decisive_nulls():
    c = choice({"profile": {"skew_severe": None}})                       # design.paired is absent, skew_severe is null
    assert c.missing_inputs == ("design.paired",)
    assert degrade([(c, "welch_t")]) == (
        "method_inputs_missing:stats.select:t.csv:design.paired,profile.skew_severe",)


def test_a_table_whose_digest_differs_is_unchecked_instead_of_guessed():
    c = choice(PLAIN, digest="c" * 64)
    assert degrade([(c, "welch_t")]) == ("method_inputs_unchecked:stats.select:t.csv",)


def test_a_tie_gets_method_tie_and_no_other_method_reason_when_no_test_ran():
    c = choice({"design": {"groups": 1}}, table=TIE_TABLE)
    assert c.tie
    assert degrade([(c, "none")]) == ("method_tie:stats.select:tie.csv",)
    assert degrade([(c, None)]) == ("method_tie:stats.select:tie.csv",)                      # no result.json
    assert degrade([(c, "welch_t")]) == ("method_deviation:stats.select:tie.csv", "method_tie:stats.select:tie.csv")


def test_a_non_tie_choice_whose_fallback_is_none_and_whose_method_used_is_none_gets_method_not_run_only():
    assert degrade([(choice(PLAIN), "none")]) == ("method_not_run:stats.select:t.csv",)


def test_a_fallback_other_than_none_that_was_used_gets_method_fallback_and_another_method_gets_method_deviation():
    fallback = choice(PLAIN, selected={"test": "welch_t", "fallback": "mann_whitney_u", "tie": "false", "options": "*"})
    assert degrade([(fallback, "mann_whitney_u")]) == ("method_fallback:stats.select:t.csv",)
    assert degrade([(fallback, "welch_t")]) == ()
    assert degrade([(fallback, "sign_test")]) == ("method_deviation:stats.select:t.csv",)
    assert degrade([(fallback, None)]) == ("method_deviation:stats.select:t.csv",)            # no result.json: the run is unproven
    assert degrade([(choice(PLAIN), "mann_whitney_u")]) == ("method_deviation:stats.select:t.csv",)


def test_the_run_events_give_checks_not_run_not_reviewed_and_every_non_publisher_service_reason():
    events = [("check.warn", {"check_id": "stat.effect_ci_present", "detail": NOT_AVAILABLE}),
              ("check.warn", {"check_id": "repro.seeded", "detail": NOT_AVAILABLE}),
              ("check.warn", {"check_id": "critic", "detail": NOT_AVAILABLE}),
              ("check.warn", {"check_id": "column_ref", "detail": "columns unknown until a DataProfile supplies them"}),
              ("service.degraded", {"service": "sandbox", "reason": "kernel_recreated"}),
              ("service.degraded", {"service": "publisher", "reason": "publish_failing"}),
              ("question.defaulted", {"question_id": "q"})]
    assert degrade([], events=events) == ("checks_not_run:repro.seeded,stat.effect_ci_present", "kernel_recreated", "not_reviewed")


def test_numbers_untraced_and_params_defaulted_are_named():
    assert degrade([], untraced=2, defaulted=("paired", "alpha")) == ("numbers_untraced:2", "params_defaulted:alpha,paired")


ASSUMPTIONS = "## Result\nx\n\n## Assumptions and limitations\nUnit of analysis: each row is one customer.\n"


def test_a_report_without_the_assumptions_heading_gets_limitations_missing():
    assert degrade([], reports=["## Result\nx\n"]) == ("limitations_missing",)
    assert degrade([], reports=[ASSUMPTIONS]) == ()


def test_in_a_profiled_run_the_section_also_needs_a_unit_of_analysis_line():
    thin = "## Assumptions and limitations\nRows are independent.\n\n## Appendix\nUnit of analysis: elsewhere.\n"
    assert degrade([], reports=[thin], profiled=True) == ("limitations_missing",)
    assert degrade([], reports=[thin], profiled=False) == ()
    assert degrade([], reports=[ASSUMPTIONS], profiled=True) == ()


def test_params_defaulted_reads_only_the_selected_cookbooks_batch():
    run = run_id(1)
    mine = QuestionRow(question_id(run, "stats.intake:1:t1_params:stats.hypothesis_test:paired"), "stats.intake", 1, "x")
    other = QuestionRow(question_id(run, "stats.intake:1:t1_params:stats.ab_test:alpha"), "stats.intake", 1, "x")
    by_text = QuestionRow("q_" + "0" * 26, "stats.intake", 1, "stats.hypothesis_test.layout: wide or long?")
    params = {"stats.hypothesis_test": ["alpha", "layout", "paired"]}
    assert params_defaulted(run, params, [mine, other, by_text]) == ("paired",)       # the card's wording is no slot
    assert params_defaulted(run, {"stats.ab_test": ["alpha"]}, [mine]) == ()


# --- the world a publish runs over ----------------------------------------------------------------------------------------------

RESULT = {"p": 0.0268, "g": 0.6912, "n": 40, "method_used": "welch_t"}
REPORT = ("## Result\nHedges g = 0.71 and p = 0.027 with n = 40.\n\n"
          "## Assumptions and limitations\nUnit of analysis: each row is one customer; rows are assumed independent.\n")
FIGURE = b"\x89PNG-figure-bytes"
RESPONSE = {"status": "ok", "outputs": [{"output_type": "stream", "name": "stdout", "text": "p 0.0268\n"}], "execution_count": 1,
            "image_digest": "sha256:" + "d" * 64, "profile": "small", "kernel_seq": 0, "setup_code": "DSA_SEED = 1"}


def step(sid, kind="agent_task", **fields) -> Step:
    base = dict(id=sid, title=sid, kind=kind, budget=Budget(usd=1.0, tokens=1000, wall_s=600), **fields)
    if kind == "agent_task":
        base["agent"] = "analyst"
    return Step(**base)


def make_plan(run, *, policy="cloud_ok", params=None, profiler=True) -> PlanRevision:
    steps = [
        step("stats.profile", kind="tool", tool="profiler.profile", outputs=(ArtifactContract(name="profile", kind="profile.json"),)),
        step("stats.select", kind="tool", tool="tables.evaluate", depends_on=("stats.profile",),
             outputs=(ArtifactContract(name="method", kind="method_choice.json"),)),
        step("stats.analyse", depends_on=("stats.select",),
             origin=Origin(cookbook="stats.hypothesis_test", version="1.0.0", step="analyse"),
             outputs=(ArtifactContract(name="result", kind="result.json"),
                      ArtifactContract(name="report", kind="report.md", deliverable=True),
                      ArtifactContract(name="figure", kind="figure.png", deliverable=True)))]
    if not profiler:
        steps = steps[2:]
    return PlanRevision(
        run_id=run, project=PROJECT, revision=2, parent_revision=None, reason="t1", tier="T1", goal="compare", success_criteria=(),
        data_policy=policy, pins=Pins(engines_snapshot="e" * 64, cookbooks=(), skills=(), tables=(), images=(), seed_root=7),
        params=params or {"stats.hypothesis_test": {"alpha": 0.05}}, inputs=(), budgets=Budget(usd=2.0, tokens=0, wall_s=3600),
        policy=GatePolicy(auto_approve_max_usd=1.0), preregistration=None, steps=tuple(steps))


@dataclass
class World:
    conn: object
    cas: object
    store: object
    home: Path
    run: str

    async def attempt(self, step_id, outputs=(), rev=2, attempt=1):
        await self.conn.execute(
            "INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, resource, outputs) "
            "VALUES (%s, %s, %s, %s, %s, 'succeeded', 'x', 'batch', %s)",
            (self.run, rev, step_id, attempt, sha(step_id.encode()), Jsonb([{"name": n, "alias": a, "sha256": s} for n, a, s in outputs])))

    async def artifact(self, step_id, name, data, kind, media_type, lineage=None):
        alias = f"art://{PROJECT}/{self.run}/{step_id}/{name}"
        row = await self.store.put(self.conn, data=data, alias=alias, kind=kind, media_type=media_type, revision=2, attempt=1,
                                   lineage=lineage or {})
        return name, alias, row.sha256

    async def call(self, step_id, seq, name, request, body):
        key = sha(f"{self.run}:{step_id}:{seq}".encode())
        req, resp = await self.cas.put_bytes(jcs(request)), await self.cas.put_bytes(jcs(body))
        await self.conn.execute(
            "INSERT INTO core.journal (call_key, run_id, revision, step_id, attempt, call_seq, kind, name, side_effect, "
            "request_sha256, response_sha256, status, epoch, finished_at) VALUES (%s, %s, 2, %s, 1, %s, 'sandbox', %s, 'L1', %s, %s, "
            "'ok', 1, now())", (key, self.run, step_id, seq, name, req, resp))
        return key

    async def event(self, kind, data, step_id=None):
        await append_event(self.conn, self.run, kind, actor="agent:analyst", data=data, level="warn")


async def seed(conn, cas, store, tmp_path, *, n=1, tier="T1", status="completed", policy="cloud_ok", reply=True, report=REPORT,
               result=RESULT, profiler=True, params=None, choice_inputs=PLAIN, choice_table=TABLE, profile_response=RESPONSE) -> World:
    run = run_id(n)
    world = World(conn, cas, store, tmp_path / "home", run)
    await conn.execute("INSERT INTO core.projects (id, title) VALUES (%s, 'Demo') ON CONFLICT (id) DO NOTHING", (PROJECT,))
    request = {"text": "is the mean of A different from B", "actor": "owner:1"}
    if reply:
        request["reply_to"] = {"chat_id": 42, "message_id": 7}
    await conn.execute(
        "INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile) "
        "VALUES (%s, %s, %s, %s, 'Compare A and B', %s, 'telegram', %s, 'free-proxy')",
        (run, PROJECT, tier, status, Jsonb(request), policy))
    plan = make_plan(run, policy=policy, params=params, profiler=profiler)
    await conn.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                       "VALUES (%s, 2, %s, %s, 't1', 'approved')", (run, "9" * 64, Jsonb(plan.model_dump(mode="json"))))
    if profiler:
        await world.attempt("stats.profile", [await world.artifact("stats.profile", "profile", b'{"n_rows": 40}', "profile.json",
                                                                   "application/json")])
        picked = choice(choice_inputs, table=choice_table).model_dump(mode="json")
        await world.attempt("stats.select", [await world.artifact("stats.select", "method", jcs(picked), "method_choice.json",
                                                                  "application/json")])
        await world.call("stats.profile", 1, "profiler.profile", {"tool": "profiler.profile", "args": {}, "call_id": "t1"},
                                {"text": "profile", "data": {"code": "profile_cell()", "response": profile_response}})
    outs = [await world.artifact("stats.analyse", "result", result if isinstance(result, bytes) else json.dumps(result).encode(), "result.json", "application/json",
                                 {"cells": ["c" * 64]}),
            await world.artifact("stats.analyse", "report", report.encode(), "report.md", "text/markdown", {"cells": ["c" * 64]}),
            await world.artifact("stats.analyse", "figure", FIGURE, "figure.png", "image/png", {"cells": ["c" * 64]})]
    await world.attempt("stats.analyse", outs)
    await world.call("stats.analyse", 1, "sandbox.exec",
                     {"tool": "sandbox.exec", "args": {"code": "print(p)"}, "call_id": "t1"},
                     {"text": "ran", "data": {"response": RESPONSE, "kernel_id": "k1"}})
    await conn.commit()
    return world


def publisher(world, pg_dsn, *, home=None) -> Publisher:
    return Publisher(pg_dsn, store=world.store, cas=world.cas, tables=TABLES, paths_=Paths(home=home or world.home))


def run_dir(world, home=None) -> Path:
    return (home or world.home) / "workspace" / "projects" / PROJECT / "runs" / world.run


async def rows(conn, query, *args):
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, args)
        return await cur.fetchall()


async def tg(conn, kind):
    return await rows(conn, "SELECT dedupe_key, payload FROM core.outbox WHERE kind = %s ORDER BY id", kind)


async def publish_row(conn):
    return (await rows(conn, "SELECT status, attempts, result, next_attempt_at, now() AS now FROM core.outbox WHERE kind = 'publish'"))[0]


async def make_due(conn):
    await conn.execute("UPDATE core.outbox SET next_attempt_at = now() - interval '1 second' WHERE kind = 'publish'")
    await conn.commit()


async def events(conn, kind, run=None):
    return await rows(conn, "SELECT data FROM core.events WHERE kind = %s AND (%s::text IS NULL OR run_id = %s) ORDER BY seq",
                      kind, run, run)


# --- publishing ------------------------------------------------------------------------------------------------------------------


async def test_a_completed_t1_run_is_published_with_files_events_a_card_and_documents(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path)
    assert await publisher(world, pg_dsn).run_once() == 1
    base = run_dir(world)
    report = (base / "stats.analyse" / "report.md").read_text(encoding="utf-8")
    assert report.startswith("> **Limitations of this run**") and "numbers_untraced:1" in report
    assert "Hedges g = [untraced number removed]" in report and "p = 0.027" in report
    assert "## Numbers removed" in report and report.rstrip().endswith("- 0.71")
    assert (base / "stats.analyse" / "figure.png").read_bytes() == FIGURE
    assert not (base / "stats.analyse" / "result.json").exists()                    # not a deliverable
    for step_id, source in (("stats.analyse", "print(p)"), ("stats.profile", "profile_cell()")):
        nb = nbformat.reads((base / "notebooks" / f"{step_id}.ipynb").read_text(encoding="utf-8"), as_version=4)
        nbformat.validate(nb)
        assert [c.source for c in nb.cells] == ["DSA_SEED = 1", source]
    manifest = json.loads((base / "manifest.json").read_bytes())
    assert manifest["run_id"] == world.run and manifest["revision"] == 2 and manifest["digest"] == "9" * 64
    assert manifest["degradations"] == ["numbers_untraced:1"]
    paths = {f["path"]: f for f in manifest["files"]}
    assert set(paths) == {f"projects/demo/runs/{world.run}/{p}" for p in (
        "stats.analyse/report.md", "stats.analyse/figure.png", "notebooks/stats.analyse.ipynb", "notebooks/stats.profile.ipynb")}
    published = await rows(pg_conn, "SELECT alias, published_path FROM core.artifacts WHERE published_path IS NOT NULL ORDER BY alias")
    assert {r["published_path"] for r in published} == set(paths)
    assert f"art://demo/{world.run}/stats.analyse/report_published" in {r["alias"] for r in published}
    original = await rows(pg_conn, "SELECT published_path FROM core.artifacts WHERE alias = %s",
                          f"art://demo/{world.run}/stats.analyse/report")
    assert original[0]["published_path"] is None                                   # the original stays as written
    assert len(await events(pg_conn, "artifact.published")) == 4
    row = await publish_row(pg_conn)
    assert row["status"] == "done" and row["result"] == {"files": 4}
    [card] = await tg(pg_conn, "tg.send")
    assert card["dedupe_key"] == f"{world.run}:result:t1"
    text = card["payload"]["text"]
    assert "p = 0.027" in text and "Limitations of this run" not in text and "Numbers removed" in text
    assert f"Files: workspace\\projects\\demo\\runs\\{world.run}\\" in text and "⚠️ numbers_untraced:1" in text
    assert card["payload"]["reply_to_message_id"] == 7 and card["payload"]["chat_id"] == 42
    documents = await tg(pg_conn, "tg.document")
    assert len(documents) == 4 and all(d["dedupe_key"].startswith(f"{world.run}:doc:") for d in documents)
    assert {d["payload"]["published_path"] for d in documents} == set(paths)
    assert [d["payload"].get("as_photo", False) for d in documents if d["payload"]["file_name"] == "figure.png"] == [True]
    # a second pass is a no-op
    assert await publisher(world, pg_dsn).run_once() == 0
    assert len(await events(pg_conn, "artifact.published")) == 4 and len(await tg(pg_conn, "tg.document")) == 4


async def test_the_result_documents_are_capped_by_the_setting(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path)
    await pg_conn.execute("UPDATE core.settings SET value = '2'::jsonb WHERE key = 't1.result_documents_max'")
    await pg_conn.commit()
    await publisher(world, pg_dsn).run_once()
    assert len(await tg(pg_conn, "tg.document")) == 2


async def test_t0_and_unfinished_runs_are_not_published_and_a_run_without_reply_to_gets_files_but_no_cards(pg_conn, pg_dsn, cas, store,
                                                                                                           tmp_path):
    t0 = await seed(pg_conn, cas, store, tmp_path / "a", n=1, tier="T0")
    running = await seed(pg_conn, cas, store, tmp_path / "b", n=2, status="running")
    quiet = await seed(pg_conn, cas, store, tmp_path / "c", n=3, reply=False)
    p = Publisher(pg_dsn, store=store, cas=cas, tables=TABLES, paths_=Paths(home=quiet.home))
    assert await p.run_once() == 1
    assert [r["run_id"] for r in await rows(pg_conn, "SELECT run_id FROM core.outbox WHERE kind = 'publish'")] == [quiet.run]
    assert (run_dir(quiet) / "manifest.json").exists()
    assert not run_dir(t0).exists() and not run_dir(running).exists()
    assert await tg(pg_conn, "tg.send") == [] and await tg(pg_conn, "tg.document") == []


async def test_two_loops_claim_and_publish_once(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path)
    done = await asyncio.gather(publisher(world, pg_dsn).run_once(), publisher(world, pg_dsn).run_once())
    assert sum(done) == 1
    assert len(await rows(pg_conn, "SELECT 1 FROM core.outbox WHERE kind = 'publish'")) == 1
    assert len(await events(pg_conn, "artifact.published")) == 4 and len(await tg(pg_conn, "tg.send")) == 1


async def test_the_publish_row_is_never_in_flight_and_the_reconcilers_overdue_query_selects_nothing(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path)
    query = f"SELECT r.id FROM core.runs r WHERE r.id = %s AND {_OVERDUE}"
    seen: list[str] = []
    original = pub.Publisher._publish

    async def watch(self, conn, run_id, settings):
        seen.append((await (await conn.execute("SELECT status FROM core.outbox WHERE kind = 'publish'")).fetchone())[0])
        return await original(self, conn, run_id, settings)

    pub.Publisher._publish = watch
    try:
        await publisher(world, pg_dsn).run_once()
    finally:
        pub.Publisher._publish = original
    assert seen == ["pending"]                                                      # in flight is never written
    for status in ("pending", "failed", "done"):
        await pg_conn.execute("UPDATE core.outbox SET status = %s, lease_until = NULL WHERE kind = 'publish'", (status,))
        await pg_conn.commit()
        assert await rows(pg_conn, query, world.run) == []


async def test_other_bytes_at_a_target_are_a_named_conflict_that_skips_only_that_file(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path)
    target = run_dir(world) / "stats.analyse" / "report.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"someone else's report")
    await publisher(world, pg_dsn).run_once()
    assert target.read_bytes() == b"someone else's report"
    assert (run_dir(world) / "stats.analyse" / "figure.png").read_bytes() == FIGURE
    degraded = [e["data"] for e in await events(pg_conn, "service.degraded")]
    assert {"service": "publisher", "reason": "publish_conflict", "path": "stats.analyse/report.md"} in degraded
    assert len(await events(pg_conn, "artifact.published")) == 3
    manifest = json.loads((run_dir(world) / "manifest.json").read_bytes())
    assert len(manifest["files"]) == 3 and "publish_conflict" not in json.dumps(manifest["degradations"])
    assert manifest["conflicts"] == ["stats.analyse/report.md"]
    text = (await tg(pg_conn, "tg.send"))[0]["payload"]["text"]
    assert "⚠️ publish_conflict" in text and "publish_conflict:" not in text
    assert "p = 0.027" not in text and "Numbers removed" not in text            # a report skipped by the conflict is not quoted
    assert (await publish_row(pg_conn))["status"] == "done"


async def test_a_later_report_is_quoted_when_an_earlier_one_was_skipped_by_a_conflict(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path)
    ir = (await rows(pg_conn, "SELECT ir FROM core.plan_revisions WHERE run_id = %s", world.run))[0]["ir"]
    [analyse] = [st for st in ir["steps"] if st["id"] == "stats.analyse"]
    analyse["outputs"].append({"name": "notes", "kind": "report.md", "deliverable": True})
    await pg_conn.execute("UPDATE core.plan_revisions SET ir = %s WHERE run_id = %s", (Jsonb(ir), world.run))
    second = await world.artifact("stats.analyse", "notes", b"SECONDMARK p = 0.027", "report.md", "text/markdown", {"cells": ["c" * 64]})
    await pg_conn.execute(
        "UPDATE core.step_attempts SET outputs = outputs || %s WHERE run_id = %s AND step_id = 'stats.analyse'",
        (Jsonb([{"name": second[0], "alias": second[1], "sha256": second[2]}]), world.run))
    await pg_conn.commit()
    target = run_dir(world) / "stats.analyse" / "report.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"someone else's report")
    await publisher(world, pg_dsn).run_once()
    assert (run_dir(world) / "stats.analyse" / "notes.md").exists()
    text = (await tg(pg_conn, "tg.send"))[0]["payload"]["text"]
    assert "SECONDMARK" in text and "someone else" not in text


async def test_other_bytes_at_the_manifest_are_a_named_conflict_and_the_row_is_done(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path)
    run_dir(world).mkdir(parents=True)
    (run_dir(world) / "manifest.json").write_bytes(b"someone else's manifest")
    await publisher(world, pg_dsn).run_once()
    assert (run_dir(world) / "manifest.json").read_bytes() == b"someone else's manifest"
    degraded = [e["data"] for e in await events(pg_conn, "service.degraded")]
    assert {"service": "publisher", "reason": "publish_conflict", "path": "manifest.json"} in degraded
    assert "⚠️ publish_conflict" in (await tg(pg_conn, "tg.send"))[0]["payload"]["text"]
    assert (await publish_row(pg_conn))["status"] == "done"


async def test_a_synced_folder_is_refused_at_once_with_the_banner_and_a_card_without_files(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path / "OneDrive" / "x")
    p = publisher(world, pg_dsn)
    assert await p.run_once() == 0
    row = await publish_row(pg_conn)
    assert row["status"] == "failed" and row["attempts"] == 1 and row["result"] == {"error": "SyncedFolderError"}
    assert [e["data"] for e in await events(pg_conn, "service.degraded")] == [{"service": "publisher", "reason": "publish_failing"}]
    [card] = await tg(pg_conn, "tg.send")
    assert "Files: not published yet" in card["payload"]["text"] and "⚠️ publish_failing" in card["payload"]["text"]
    assert not run_dir(world).exists() and await events(pg_conn, "artifact.published") == []
    await make_due(pg_conn)
    await p.run_once()                                                              # the banner is appended once
    assert len(await events(pg_conn, "service.degraded")) == 1 and (await publish_row(pg_conn))["attempts"] == 2


async def test_the_manifest_is_the_same_bytes_in_two_homes(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path)
    await publisher(world, pg_dsn).run_once()
    await pg_conn.execute("UPDATE core.outbox SET status = 'pending' WHERE kind = 'publish'")
    await pg_conn.commit()
    other = tmp_path / "home2"
    await publisher(world, pg_dsn, home=other).run_once()
    assert (run_dir(world) / "manifest.json").read_bytes() == (run_dir(world, other) / "manifest.json").read_bytes()
    assert (run_dir(world) / "stats.analyse" / "report.md").read_bytes() == (
        run_dir(world, other) / "stats.analyse" / "report.md").read_bytes()
    assert len(await tg(pg_conn, "tg.send")) == 1 and len(await tg(pg_conn, "tg.document")) == 4        # cards and documents deduped


async def test_under_local_only_no_document_is_enqueued_and_the_card_has_no_report_text(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path, policy="local_only")
    await publisher(world, pg_dsn).run_once()
    assert await tg(pg_conn, "tg.document") == []
    [card] = await tg(pg_conn, "tg.send")
    text = card["payload"]["text"]
    assert "p = 0.027" not in text and "Hedges" not in text and "Files: workspace" in text and "numbers_untraced:1" in text
    assert (run_dir(world) / "stats.analyse" / "report.md").exists()                # the files are still written


async def test_the_degradations_reach_the_card_the_manifest_and_the_top_of_the_report(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path)
    await world.event("check.warn", {"check_id": "stat.effect_ci_present", "detail": NOT_AVAILABLE})
    await world.event("check.warn", {"check_id": "repro.seeded", "detail": NOT_AVAILABLE})
    await world.event("check.warn", {"check_id": "critic", "detail": NOT_AVAILABLE})
    await world.event("service.degraded", {"service": "sandbox", "reason": "kernel_recreated"})
    await pg_conn.commit()
    await publisher(world, pg_dsn).run_once()
    reasons = ["checks_not_run:repro.seeded,stat.effect_ci_present", "kernel_recreated", "not_reviewed", "numbers_untraced:1"]
    assert json.loads((run_dir(world) / "manifest.json").read_bytes())["degradations"] == reasons
    top = (run_dir(world) / "stats.analyse" / "report.md").read_text(encoding="utf-8").split("## Result")[0]
    assert all(f"`{r}`" in top for r in reasons)
    text = (await tg(pg_conn, "tg.send"))[0]["payload"]["text"]
    assert all(f"⚠️ {r}" in text for r in reasons) and text.count("⚠️ not_reviewed") == 1


async def test_method_defaults_and_limitations_reasons_come_from_the_runs_records(pg_conn, pg_dsn, cas, store, tmp_path):
    thin = "## Result\np = 0.027 with n = 40.\n"
    world = await seed(pg_conn, cas, store, tmp_path, report=thin, choice_inputs=NULL_SKEW,
                       result={**RESULT, "method_used": "none"},
                       params={"stats.hypothesis_test": {"alpha": 0.05, "paired": False}})
    no_event = question_id(world.run, "stats.intake:1:t1_params:stats.hypothesis_test:paired")
    await pg_conn.execute(
        "INSERT INTO core.questions (id, batch_id, run_id, step_id, question, default_option, status, owner_attempt) "
        "VALUES (%s, 'b_x', %s, 'stats.intake', 'q', 'x', 'defaulted', 1)", (no_event, world.run))     # a row, but no event
    asked = question_id(world.run, "stats.intake:1:t1_params:stats.hypothesis_test:alpha")
    other = question_id(world.run, "stats.intake:1:t1_params:stats.ab_test:alpha")
    for qid in (asked, other):
        await pg_conn.execute(
            "INSERT INTO core.questions (id, batch_id, run_id, step_id, question, default_option, status, owner_attempt) "
            "VALUES (%s, 'b_x', %s, 'stats.intake', 'q', 'x', 'defaulted', 1)", (qid, world.run))
        await append_event(pg_conn, world.run, "question.defaulted", actor="system", level="warn",
                           data={"question_id": qid, "batch_id": "b_x", "option": "x"})
    await pg_conn.commit()
    await publisher(world, pg_dsn).run_once()
    reasons = json.loads((run_dir(world) / "manifest.json").read_bytes())["degradations"]
    assert reasons == ["limitations_missing", "method_inputs_missing:stats.select:t.csv:profile.skew_severe",
                       "method_not_run:stats.select:t.csv", "params_defaulted:alpha"]


# --- the savepoint ---------------------------------------------------------------------------------------------------------------


async def test_a_check_violation_while_registering_rolls_back_and_backs_off_and_the_third_failure_is_named_once(pg_conn, pg_dsn, cas,
                                                                                                              store, tmp_path,
                                                                                                              monkeypatch):
    world = await seed(pg_conn, cas, store, tmp_path)
    original = store.put

    async def put(conn, **kw):
        if kw["alias"].endswith("report_published"):
            await conn.execute("INSERT INTO core.artifacts (alias, sha256, project_id, run_id, revision, attempt, kind, media_type, "
                               "size_bytes, storage, location) VALUES ('not-an-alias', %s, 'demo', %s, 1, 1, 'report.md', 'x', 1, "
                               "'cas', 'x')", ("a" * 64, world.run))
        return await original(conn, **kw)

    monkeypatch.setattr(store, "put", put)
    p = publisher(world, pg_dsn)
    for attempt in (1, 2, 3):
        await p.run_once()
        row = await publish_row(pg_conn)
        assert row["status"] == "failed" and row["attempts"] == attempt
        assert (row["next_attempt_at"] - row["now"]).total_seconds() > 5 * attempt           # publish.poll_s (10) x attempts
        assert len(await events(pg_conn, "artifact.published")) == 0                          # nothing of the pass stays
        assert await rows(pg_conn, "SELECT 1 FROM core.artifacts WHERE alias LIKE '%%report_published'") == []
        await make_due(pg_conn)
    banners = [e for e in await events(pg_conn, "service.degraded") if e["data"].get("reason") == "publish_failing"]
    assert len(banners) == 1
    [card] = await tg(pg_conn, "tg.send")
    assert "Files: not published yet" in card["payload"]["text"]


async def test_an_os_error_after_the_first_artifact_published_leaves_one_event_per_file_after_the_success(pg_conn, pg_dsn, cas, store,
                                                                                                         tmp_path, monkeypatch):
    world = await seed(pg_conn, cas, store, tmp_path)
    real, calls = pub.write_once, []

    def flaky(path, data):
        calls.append(path.name)
        if len(calls) == 2:
            raise OSError("disk went away")
        return real(path, data)

    monkeypatch.setattr(pub, "write_once", flaky)
    p = publisher(world, pg_dsn)
    await p.run_once()
    assert (await publish_row(pg_conn))["status"] == "failed" and await events(pg_conn, "artifact.published") == []
    assert (run_dir(world) / "stats.analyse" / "report.md").exists()                        # the first file stays
    await make_due(pg_conn)
    assert await p.run_once() == 1
    published = [e["data"]["alias"] for e in await events(pg_conn, "artifact.published")]
    assert len(published) == 4 and len(set(published)) == 4
    assert await events(pg_conn, "service.degraded") == []                                   # a conflict would have been named


async def test_three_failures_after_the_files_were_written_then_a_success_give_no_conflict_and_no_publisher_reason(
        pg_conn, pg_dsn, cas, store, tmp_path, monkeypatch):
    world = await seed(pg_conn, cas, store, tmp_path)
    real = pub.enqueue_tg

    async def flaky(conn, message, **kw):
        if "Files: workspace" in getattr(message, "text", ""):
            raise OSError("the card cannot be queued")
        return await real(conn, message, **kw)

    monkeypatch.setattr(pub, "enqueue_tg", flaky)
    p = publisher(world, pg_dsn)
    for _ in range(3):
        await p.run_once()
        await make_due(pg_conn)
    assert (run_dir(world) / "stats.analyse" / "report.md").exists() and (run_dir(world) / "manifest.json").exists()
    assert (await publish_row(pg_conn))["attempts"] == 3
    monkeypatch.setattr(pub, "enqueue_tg", real)
    assert await p.run_once() == 1
    reasons = [e["data"]["reason"] for e in await events(pg_conn, "service.degraded")]
    assert reasons == ["publish_failing"]                                                    # no publish_conflict
    for name in ("stats.analyse/report.md", "manifest.json"):
        assert "publisher" not in (run_dir(world) / name).read_text(encoding="utf-8")
        assert "publish_failing" not in (run_dir(world) / name).read_text(encoding="utf-8")
    assert len(await tg(pg_conn, "tg.send")) == 1                                            # the failure card; no second one
    assert len(await events(pg_conn, "artifact.published")) == 4


async def test_a_failing_banner_or_card_never_stops_the_backoff(pg_conn, pg_dsn, cas, store, tmp_path, monkeypatch):
    world = await seed(pg_conn, cas, store, tmp_path)
    original, real = store.put, pub.enqueue_tg

    async def put(conn, **kw):
        if kw["alias"].endswith("report_published"):
            raise RuntimeError("cannot register")
        return await original(conn, **kw)

    async def flaky(conn, message, **kw):
        if "not published yet" in getattr(message, "text", ""):
            raise RuntimeError("failure card cannot be queued")
        return await real(conn, message, **kw)

    monkeypatch.setattr(store, "put", put)
    monkeypatch.setattr(pub, "enqueue_tg", flaky)
    p = publisher(world, pg_dsn)
    for attempt in (1, 2, 3, 4):
        assert await p.run_once() == 0                                       # run_once does not raise
        row = await publish_row(pg_conn)
        assert row["status"] == "failed" and row["attempts"] == attempt
        assert (row["next_attempt_at"] - row["now"]).total_seconds() > 5 * attempt
        await make_due(pg_conn)


def test_each_unreadable_collected_artifact_is_named_once_and_sorted():
    reasons = degradations(events=(), choices=(), tables={}, reports=(), profiled=False,
                           unreadable=["s2.fit/model", "s1.load/meta"])
    assert reasons == ("collected_unreadable:s1.load/meta", "collected_unreadable:s2.fit/model")


async def test_a_collected_json_artifact_that_does_not_parse_is_a_named_degradation_and_the_run_still_publishes(
        pg_conn, pg_dsn, cas, store, tmp_path):
    # lead, M4b Revision 14 (L-82): the CAS bytes never change, so failing the pass would retry forever; the artifact is no
    # number source (which can only remove numbers) and the card, manifest and report name it
    world = await seed(pg_conn, cas, store, tmp_path, result=b"{not json")
    await publisher(world, pg_dsn).run_once()
    row = await publish_row(pg_conn)
    assert row["status"] == "done"
    reasons = json.loads((run_dir(world) / "manifest.json").read_bytes())["degradations"]
    assert "collected_unreadable:stats.analyse/result" in reasons


async def test_a_result_json_with_a_media_type_parameter_still_counts_as_a_source(pg_conn, pg_dsn, cas, store, tmp_path):
    clean = "## Result\np < 0.05 with n = 40.\n\n## Assumptions and limitations\nUnit of analysis: each row is one customer.\n"
    world = await seed(pg_conn, cas, store, tmp_path, report=clean)
    await pg_conn.execute("UPDATE core.artifacts SET media_type = 'Application/JSON; charset=utf-8' WHERE alias = %s",
                          (f"art://{PROJECT}/{world.run}/stats.analyse/result",))
    await pg_conn.commit()
    await publisher(world, pg_dsn).run_once()
    assert json.loads((run_dir(world) / "manifest.json").read_bytes())["degradations"] == []


async def test_a_tie_whose_result_json_lacks_method_used_is_a_method_deviation(pg_conn, pg_dsn, cas, store, tmp_path):
    clean = "## Result\nn = 40.\n\n## Assumptions and limitations\nUnit of analysis: each row is one customer.\n"
    world = await seed(pg_conn, cas, store, tmp_path, report=clean, choice_table=TIE_TABLE, choice_inputs={"design": {"groups": 1}},
                       result={"p": 0.0268, "n": 40})
    await publisher(world, pg_dsn).run_once()
    reasons = json.loads((run_dir(world) / "manifest.json").read_bytes())["degradations"]
    assert reasons == ["method_deviation:stats.select:tie.csv", "method_tie:stats.select:tie.csv"]


async def test_only_sandbox_exec_outputs_are_number_sources_not_the_profilers(pg_conn, pg_dsn, cas, store, tmp_path):
    only_profile = {**RESPONSE, "outputs": [{"output_type": "stream", "name": "stdout", "text": "mean 123.45\n"}]}
    report = "## Result\nmean 123.45 and n = 40.\n\n## Assumptions and limitations\nUnit of analysis: each row is one customer.\n"
    world = await seed(pg_conn, cas, store, tmp_path, report=report, profile_response=only_profile)
    await publisher(world, pg_dsn).run_once()
    text = (run_dir(world) / "stats.analyse" / "report.md").read_text(encoding="utf-8")
    assert "mean [untraced number removed]" in text
    assert "numbers_untraced:1" in json.loads((run_dir(world) / "manifest.json").read_bytes())["degradations"]
    nb = nbformat.reads((run_dir(world) / "notebooks" / "stats.profile.ipynb").read_text(encoding="utf-8"), as_version=4)
    assert "123.45" in json.dumps(nb)                                                     # the notebook still gets it


async def test_serve_wakes_on_a_run_event_not_only_on_its_poll(pg_conn, pg_dsn, cas, store, tmp_path):
    first = await seed(pg_conn, cas, store, tmp_path, n=1)
    await pg_conn.execute("UPDATE core.settings SET value = '60'::jsonb WHERE key = 'publish.poll_s'")
    await pg_conn.commit()
    stop = asyncio.Event()
    task = asyncio.create_task(publisher(first, pg_dsn).serve(stop))

    async def wait_done(n):
        for _ in range(60):
            if len(await rows(pg_conn, "SELECT 1 FROM core.outbox WHERE kind = 'publish' AND status = 'done'")) >= n:
                return True
            await asyncio.sleep(0.1)
        return False

    try:
        assert await wait_done(1)                                                         # the pass before the first wait
        await asyncio.sleep(0.5)                                                          # now serve waits on its listener
        second = await seed(pg_conn, cas, store, tmp_path, n=2)
        await append_event(pg_conn, second.run, "check.warn", actor="system", data={"check_id": "x", "detail": "y"})
        await pg_conn.commit()                                                            # NOTIFY run_events fires here
        assert await wait_done(2)                                                         # poll_s is 60: only the NOTIFY woke it
    finally:
        stop.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
