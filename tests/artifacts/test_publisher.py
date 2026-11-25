# ruff: noqa: E501
"""M4-5p: the publisher (docs/contracts/M4b.md sections 6.2-6.4). The pure halves (degradations, `decisive_nulls`, write-once,
`params_defaulted`) are hermetic; the claim, the savepoint, the cards and the files run on the throwaway PostgreSQL (`pg`)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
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
    limitations_block,
    params_defaulted,
    write_once,
)
from ds_agents.config import Paths
from ds_agents.engine.state import question_id
from ds_agents.engine.substrate_reconciler import _OVERDUE
from ds_agents.events.append import append_event
from ds_agents.events.models import EVENT_MODELS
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
from tests.artifacts.support import PARQUET, PROJECT, run_id, sha
from tests.artifacts.test_media import JPEG, SVG, chunk, png, png_head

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


# --- pure: write-once, the block ------------------------------------------------------------------------------------------------


def test_write_once_writes_then_treats_the_same_bytes_as_a_no_op_and_refuses_other_bytes(tmp_path):
    target = tmp_path / "deep" / "a.md"
    assert write_once(target, b"one") is True and target.read_bytes() == b"one"
    assert write_once(target, b"one") is False
    with pytest.raises(PublishConflict) as raised:
        write_once(target, b"two")
    assert raised.value.path == target and target.read_bytes() == b"one"
    assert [p.name for p in target.parent.iterdir()] == ["a.md"]                 # no temporary file is left behind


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


def test_the_eta_services_degradation_is_not_a_limitation_of_the_deliverable():
    events = [("service.degraded", {"service": "eta", "reason": "eta_beyond_support"}),
              ("service.degraded", {"service": "sandbox", "reason": "kernel_recreated"})]
    assert degradations(events=events, choices=(), tables={}, reports=(), profiled=False) == ("kernel_recreated",)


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
FIGURE = png(4, 4)                                  # a real PNG: a figure that fails png_ok is not published (M5a Revision 17)
RESPONSE = {"status": "ok", "outputs": [{"output_type": "stream", "name": "stdout", "text": "p 0.0268\n"}], "execution_count": 1,
            "image_digest": "sha256:" + "d" * 64, "profile": "small", "kernel_seq": 0, "setup_code": "DSA_SEED = 1"}


def step(sid, kind="agent_task", **fields) -> Step:
    base = dict(id=sid, title=sid, kind=kind, budget=Budget(usd=1.0, tokens=1000, wall_s=600), **fields)
    if kind == "agent_task":
        base["agent"] = "analyst"
    return Step(**base)


def make_plan(run, *, policy="cloud_ok", params=None, profiler=True, figure_name="figure") -> PlanRevision:
    steps = [
        step("stats.profile", kind="tool", tool="profiler.profile", outputs=(ArtifactContract(name="profile", kind="profile.json"),)),
        step("stats.select", kind="tool", tool="tables.evaluate", depends_on=("stats.profile",),
             outputs=(ArtifactContract(name="method", kind="method_choice.json"),)),
        step("stats.analyse", depends_on=("stats.select",),
             origin=Origin(cookbook="stats.hypothesis_test", version="1.0.0", step="analyse"),
             outputs=(ArtifactContract(name="result", kind="result.json"),
                      ArtifactContract(name="report", kind="report.md", deliverable=True),
                      ArtifactContract(name=figure_name, kind="figure.png", deliverable=True)))]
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
               result=RESULT, profiler=True, params=None, choice_inputs=PLAIN, choice_table=TABLE, profile_response=RESPONSE,
               report_media="text/markdown", figure=FIGURE, figure_media="image/png", figure_name="figure") -> World:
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
    plan = make_plan(run, policy=policy, params=params, profiler=profiler, figure_name=figure_name)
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
            await world.artifact("stats.analyse", "report", report.encode(), "report.md", report_media, {"cells": ["c" * 64]}),
            await world.artifact("stats.analyse", figure_name, figure, "figure.png", figure_media, {"cells": ["c" * 64]})]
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
    degraded = await rows(pg_conn, "SELECT level, data FROM core.events WHERE kind = 'service.degraded'")
    assert {"level": "warn", "data": {"service": "publisher", "reason": "publish_conflict", "path": "stats.analyse/report.md"}} in degraded
    for row in degraded:
        EVENT_MODELS["service.degraded"].model_validate(row["data"])               # M4b Revision 28
    assert len(await events(pg_conn, "artifact.published")) == 3
    manifest = json.loads((run_dir(world) / "manifest.json").read_bytes())
    assert len(manifest["files"]) == 3 and "publish_conflict" not in json.dumps(manifest["degradations"])
    assert manifest["conflicts"] == ["stats.analyse/report.md"]
    text = (await tg(pg_conn, "tg.send"))[0]["payload"]["text"]
    assert "⚠️ publish_conflict" in text and "publish_conflict:" not in text
    assert "p = 0.027" not in text and "Numbers removed" not in text            # a report skipped by the conflict is not quoted
    assert "kept on the PC" not in text                                         # cloud_ok keeps no file back (round 4, A3-7)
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
    degraded = await rows(pg_conn, "SELECT level, data FROM core.events WHERE kind = 'service.degraded'")
    assert {"level": "warn", "data": {"service": "publisher", "reason": "publish_conflict", "path": "manifest.json"}} in degraded
    for row in degraded:
        EVENT_MODELS["service.degraded"].model_validate(row["data"])               # M4b Revision 28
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
    await deliver(world, extra=(("data", "dataset.tabular", b"arm,y\nA,1.5\n", "text/csv"),
                                ("table", "table.parquet", b"PAR1 rows PAR1", PARQUET)))
    await publisher(world, pg_dsn).run_once()
    assert await tg(pg_conn, "tg.document") == []
    [card] = await tg(pg_conn, "tg.send")
    text = card["payload"]["text"]
    assert "p = 0.027" not in text and "Hedges" not in text and "numbers_untraced:1" in text
    # round 4, A3-7 and B3-5: the Files line is the folder alone; no count of kept files under local_only
    assert f"Files: workspace\\projects\\demo\\runs\\{world.run}\\" in text.splitlines() and "kept on the PC" not in text
    assert (run_dir(world) / "stats.analyse" / "report.md").exists() and len(manifest_files(world)) == 9      # still written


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


# --- M5a Revision 17 (finding S2): the published name and type come from the kind, never from the registered type ----------------


def step_files(world) -> list[str]:
    return sorted(p.name for p in (run_dir(world) / "stats.analyse").iterdir())


async def document(conn, stem):
    [found] = [d["payload"] for d in await tg(conn, "tg.document") if d["payload"]["file_name"].startswith(f"{stem}.")]
    return found


async def test_a_report_registered_as_html_publishes_as_markdown_and_its_document_says_text_markdown(pg_conn, pg_dsn, cas, store,
                                                                                                     tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path, report_media="text/html")
    await publisher(world, pg_dsn).run_once()
    assert step_files(world) == ["figure.png", "report.md"]
    doc = await document(pg_conn, "report")
    assert doc["file_name"] == "report.md" and doc["media_type"] == "text/markdown"
    assert doc["published_path"] == f"projects/demo/runs/{world.run}/stats.analyse/report.md"
    assert f"projects/demo/runs/{world.run}/stats.analyse/report.md" in {
        f["path"] for f in json.loads((run_dir(world) / "manifest.json").read_bytes())["files"]}
    assert await rows(pg_conn, "SELECT media_type FROM core.artifacts WHERE alias = %s",
                      f"art://demo/{world.run}/stats.analyse/report_published") == [{"media_type": "text/markdown"}]


@pytest.mark.parametrize(("figure", "media", "name"), [
    pytest.param(SVG, "image/svg+xml", "figure", id="svg"),
    pytest.param(SVG, "image/png", "figure", id="svg_registered_as_png"),               # png_ok runs whatever was registered
    pytest.param(png_head(50_000, 50_000) + chunk(b"IEND", b""), "image/png", "figure", id="png_signature_over_the_bound"),
    pytest.param(JPEG, "image/png", "chart", id="jpeg_not_named_figure")])               # the check is keyed on the kind
async def test_a_figure_failing_png_ok_is_neither_written_nor_sent_and_the_run_names_figure_invalid(figure, media, name, pg_conn,
                                                                                                    pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path, figure=figure, figure_media=media, figure_name=name)
    assert await publisher(world, pg_dsn).run_once() == 1
    assert step_files(world) == ["report.md"]
    manifest = json.loads((run_dir(world) / "manifest.json").read_bytes())
    assert sorted(manifest) == ["degradations", "digest", "files", "revision", "run_id"]          # the structure is unchanged
    assert not [f for f in manifest["files"] if name in f["path"]] and "figure_invalid" not in json.dumps(manifest)
    reason = f"figure_invalid:stats.analyse.{name}"
    assert await rows(pg_conn, "SELECT level, data FROM core.events WHERE kind = 'service.degraded'") == [
        {"level": "warn", "data": {"service": "publisher", "reason": reason}}]     # warn: the level publish_conflict uses
    assert f"⚠️ {reason}" in (await tg(pg_conn, "tg.send"))[0]["payload"]["text"]
    documents = await tg(pg_conn, "tg.document")
    assert len(documents) == 3 and not [d for d in documents if d["payload"]["file_name"].startswith(name)]
    assert len(await events(pg_conn, "artifact.published")) == 3 and (await publish_row(pg_conn))["status"] == "done"


@pytest.mark.parametrize("registered", ["image/png", "image/svg+xml"])
async def test_a_real_png_figure_publishes_as_png_with_image_png_whatever_type_was_registered(registered, pg_conn, pg_dsn, cas, store,
                                                                                               tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path, figure_media=registered)
    await publisher(world, pg_dsn).run_once()
    assert step_files(world) == ["figure.png", "report.md"]
    assert (run_dir(world) / "stats.analyse" / "figure.png").read_bytes() == FIGURE
    doc = await document(pg_conn, "figure")
    assert doc["file_name"] == "figure.png" and doc["media_type"] == "image/png" and doc.get("as_photo") is True
    assert await events(pg_conn, "service.degraded") == []


async def test_under_local_only_the_report_and_figure_shapes_still_send_no_document(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path, policy="local_only", report_media="text/html", figure=SVG,
                       figure_media="image/svg+xml")
    await publisher(world, pg_dsn).run_once()
    assert await tg(pg_conn, "tg.document") == []
    text = (await tg(pg_conn, "tg.send"))[0]["payload"]["text"]
    assert "⚠️ figure_invalid:stats.analyse.figure" in text and "p = 0.027" not in text and "Hedges" not in text
    assert step_files(world) == ["report.md"]


async def test_a_run_without_reply_to_still_gets_the_figure_invalid_event(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path, reply=False, figure=SVG, figure_media="image/svg+xml")
    assert await publisher(world, pg_dsn).run_once() == 1
    assert [e["data"] for e in await events(pg_conn, "service.degraded")] == [
        {"service": "publisher", "reason": "figure_invalid:stats.analyse.figure"}]
    assert await tg(pg_conn, "tg.send") == [] and await tg(pg_conn, "tg.document") == [] and step_files(world) == ["report.md"]


# --- the lead's security fix of 2026-11-17 (finding A3): the published report.md holds no raw HTML and no image ------------------

K5 = {"stats.hypothesis_test": {"alpha": 0.05, "k": 5}}                     # a source for the 5 of `x <- 5`
ORDINARY = ("## Result\n**Welch's t-test**: p = 0.027 (p < 0.05, p<0.05) with n = 40 & Hedges g = 0.69 > 0; see "
            "[the method](https://example.org/welch?a=b&c=d) and x <- 5.\n\n> A note: `y <- mean(a)` and a <= b!\n\n"
            "| arm | n |\n|---|---|\n| A | 40 |\n\n"
            "## Assumptions and limitations\nUnit of analysis: each row is one customer; rows are assumed independent.\n")
HOSTILE = ("<img src=https://h/?v=1>\n<iframe>\n<svg onload=x>\n![c](https://h/?v=1)\n" r"\\![x](//h/q)" "\n![x][r]\n\n"
           "[r]: https://h\n\n<https://h>\n<!-- c -->\n<?x ?>\n</p>\n!12(https://h/n)\n"      # the 12 is untraced: ![...](...)
           'text <IMG SRC="https://h/?v=1"> and <Svg OnLoad="x"> inline\n<IMG SRC=https://h/?v=1>\n')   # mid-line, any case


async def test_an_ordinary_report_is_published_byte_for_byte(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path, report=ORDINARY, params=K5)
    await publisher(world, pg_dsn).run_once()
    assert (run_dir(world) / "stats.analyse" / "report.md").read_bytes() == ORDINARY.encode("utf-8")


@pytest.mark.parametrize("policy", ["cloud_ok", "local_only"])
async def test_the_published_report_holds_no_raw_html_and_no_image_and_its_document_is_those_bytes(policy, pg_conn, pg_dsn, cas,
                                                                                                    store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path, policy=policy, report=ORDINARY + HOSTILE, params=K5)
    await publisher(world, pg_dsn).run_once()
    data = (run_dir(world) / "stats.analyse" / "report.md").read_bytes()
    text = data.decode("utf-8")
    assert re.search(r"<[A-Za-z/!?]", text) is None and "![" not in text
    assert ORDINARY in text and r"!&#91;untraced number removed]\(https://h/n)" in text      # neutralised after the tracing
    sent = {(d["dedupe_key"], d["payload"]["published_path"]) for d in await tg(pg_conn, "tg.document")
            if d["payload"]["file_name"] == "report.md"}
    assert sent == (set() if policy == "local_only" else {(f"{world.run}:doc:{hashlib.sha256(data).hexdigest()[:16]}",
                                                           f"projects/demo/runs/{world.run}/stats.analyse/report.md")})


# --- the lead's security fix of 2026-11-17, round 4 ruling 2 and rounds 3-4 ruling 1: a redacted run sends no file, a CSV no formula ---


async def deliver(world, *, names=("profile", "method", "result"), extra=()):
    """Make the plan's outputs `names` deliverables and add `extra` ((name, kind, bytes, media type)) to stats.analyse."""
    ir = (await rows(world.conn, "SELECT ir FROM core.plan_revisions WHERE run_id = %s", world.run))[0]["ir"]
    for st in ir["steps"]:
        for out in st["outputs"]:
            out["deliverable"] = out["deliverable"] or out["name"] in names
        if st["id"] == "stats.analyse":
            st["outputs"] += [{"name": name, "kind": kind, "deliverable": True} for name, kind, _, _ in extra]
    await world.conn.execute("UPDATE core.plan_revisions SET ir = %s WHERE run_id = %s", (Jsonb(ir), world.run))
    added = [await world.artifact("stats.analyse", name, data, kind, media) for name, kind, data, media in extra]
    await world.conn.execute(
        "UPDATE core.step_attempts SET outputs = outputs || %s WHERE run_id = %s AND step_id = 'stats.analyse'",
        (Jsonb([{"name": n, "alias": a, "sha256": s} for n, a, s in added]), world.run))
    await world.conn.commit()


def manifest_files(world, home=None) -> dict[str, dict]:
    files = json.loads((run_dir(world, home) / "manifest.json").read_bytes())["files"]
    return {f["path"].removeprefix(f"projects/demo/runs/{world.run}/"): f for f in files}


ROW_LEAK = "Row: alice@example.com, ZQX-ROW-SENTINEL\n"                # what an analyst's cell may write into its report


@pytest.mark.parametrize("conflict", [False, True])
async def test_under_redacted_no_document_is_sent_the_card_has_no_text_and_names_every_file_kept_on_the_pc(
        conflict, pg_conn, pg_dsn, cas, store, tmp_path):
    # round 4, ruling 2 (A3-5): report.md, result.json and figure.png are a cell's output too, so the chat fails closed as under
    # local_only; B3-5: a file skipped by publish_conflict is not published, so it is not counted
    world = await seed(pg_conn, cas, store, tmp_path, policy="redacted", report=REPORT + ROW_LEAK)
    await deliver(world, extra=(("data", "dataset.tabular", b"arm,y\nA,1.5\n", "text/csv"),
                                ("table", "table.parquet", b"PAR1 rows PAR1", PARQUET)))
    taken = "notebooks/stats.profile.ipynb"
    if conflict:
        (run_dir(world) / "notebooks").mkdir(parents=True)
        (run_dir(world) / taken).write_bytes(b"someone else's notebook")
    assert await publisher(world, pg_dsn).run_once() == 1
    written = {"stats.profile/profile.json", "stats.select/method.json", "stats.analyse/result.json", "stats.analyse/report.md",
               "stats.analyse/figure.png", "stats.analyse/data.csv", "stats.analyse/table.parquet",
               "notebooks/stats.analyse.ipynb", taken} - ({taken} if conflict else set())
    assert set(manifest_files(world)) == written and all((run_dir(world) / path).is_file() for path in written)
    assert json.loads((run_dir(world) / "manifest.json").read_bytes()).get("conflicts") == ([taken] if conflict else None)
    assert len(await events(pg_conn, "artifact.published")) == len(written)
    assert "ZQX-ROW-SENTINEL" in (run_dir(world) / "stats.analyse" / "report.md").read_text(encoding="utf-8")  # on the PC only
    assert await tg(pg_conn, "tg.document") == []
    [card] = await tg(pg_conn, "tg.send")
    lines = card["payload"]["text"].splitlines()
    assert not [line for line in lines if "ZQX" in line or "alice" in line or "p = 0.027" in line or "Hedges" in line]
    assert lines[:4] == [lines[0], "✅ Compare A and B · T1 · done", "",
                         f"Files: workspace\\projects\\demo\\runs\\{world.run}\\ (kept on the PC under redacted: {len(written)} files)"]
    assert lines[4:] == ["⚠️ numbers_untraced:1", *(["⚠️ publish_conflict"] if conflict else [])]


FORMULAS = b"v,n\n=1+1,1\n@a,2\n-x,3\n-2,4\n+3.5,5\n"
NEUTRALISED = b"v,n\n'=1+1,1\n'@a,2\n'-x,3\n-2,4\n+3.5,5\n"                # the line-start rule applies to the first field


async def test_a_csv_is_written_and_sent_without_its_formulas_as_its_own_registered_bytes(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path)
    await deliver(world, names=(), extra=(("data", "dataset.tabular", FORMULAS, "text/csv"),))
    await publisher(world, pg_dsn).run_once()
    assert (run_dir(world) / "stats.analyse" / "data.csv").read_bytes() == NEUTRALISED
    alias, digest = f"art://demo/{world.run}/stats.analyse/data", hashlib.sha256(NEUTRALISED).hexdigest()
    path = f"projects/demo/runs/{world.run}/stats.analyse/data.csv"
    # as a neutralised report.md: the published bytes are registered as <name>_published, and the manifest, the event and the
    # document's dedupe key carry their sha256; the original keeps its bytes and no published_path
    assert manifest_files(world)["stats.analyse/data.csv"] == {"alias": f"{alias}_published", "sha256": digest, "path": path}
    assert {"alias": f"{alias}_published", "sha256": digest, "published_path": path} in [
        e["data"] for e in await events(pg_conn, "artifact.published")]
    assert [(d["dedupe_key"], d["payload"]["media_type"]) for d in await tg(pg_conn, "tg.document")
            if d["payload"]["file_name"] == "data.csv"] == [(f"{world.run}:doc:{digest[:16]}", "text/csv")]
    assert await rows(pg_conn, "SELECT alias, sha256, kind, media_type, meta, published_path FROM core.artifacts "
                               "WHERE alias LIKE %s ORDER BY alias", f"{alias}%") == [
        {"alias": alias, "sha256": sha(FORMULAS), "kind": "dataset.tabular", "media_type": "text/csv", "meta": {},
         "published_path": None},
        {"alias": f"{alias}_published", "sha256": digest, "kind": "dataset.tabular", "media_type": "text/csv",
         "meta": {"published_from": alias}, "published_path": path}]
    assert await store.get(pg_conn, alias) == FORMULAS
    # deterministic: a re-publish after a crash finds the same bytes, so no conflict and no second document
    documents = await tg(pg_conn, "tg.document")
    await pg_conn.execute("UPDATE core.outbox SET status = 'pending' WHERE kind = 'publish'")
    await pg_conn.commit()
    assert await publisher(world, pg_dsn).run_once() == 1
    assert await events(pg_conn, "service.degraded") == [] and await tg(pg_conn, "tg.document") == documents


OPAQUE_BIN = ("data.bin", "application/octet-stream")


@pytest.mark.parametrize(("data", "registered", "published"), [
    pytest.param(b"v,n\nA,1.5\nB,-2\n", "text/csv", ("data.csv", "text/csv"), id="no_formula"),
    pytest.param(b"caf\xe9,1\n", "text/csv", OPAQUE_BIN, id="not_utf_8"),
    # round 4: a NUL (a BOM-less UTF-16 or UTF-32 file), a hint naming the apostrophe or "=", a hint without its character
    pytest.param("x,=1+1".encode("utf-16-le"), "text/csv", OPAQUE_BIN, id="utf_16_le_without_a_bom"),
    pytest.param("x,=1+1".encode("utf-16-be"), "text/csv", OPAQUE_BIN, id="utf_16_be_without_a_bom"),
    pytest.param(b"sep='\n=1+1\n", "text/csv", OPAQUE_BIN, id="apostrophe_hint"),
    pytest.param(b"sep==\na,=1+1\n", "text/csv", OPAQUE_BIN, id="equals_hint"),
    pytest.param(b"SEP==\nx;=WEBSERVICE(1)\n", "text/csv", OPAQUE_BIN, id="upper_case_equals_hint"),
    pytest.param(b"sep=\n=1+1\n", "text/csv", OPAQUE_BIN, id="hint_without_a_character"),
    # A3-7: a Parquet table is routed by its registered type, never through csv_neutral (which would refuse its NUL)
    pytest.param(b"PAR1\x00\x15=1+1,@x\nPAR1", PARQUET, ("data.parquet", PARQUET), id="parquet")])
async def test_a_table_without_a_formula_or_refused_by_csv_neutral_keeps_its_bytes_and_its_alias(data, registered, published, pg_conn,
                                                                                                  pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path)
    await deliver(world, names=(), extra=(("data", "dataset.tabular", data, registered),))
    await publisher(world, pg_dsn).run_once()
    name, media = published
    assert step_files(world) == sorted(["figure.png", "report.md", name])
    assert (run_dir(world) / "stats.analyse" / name).read_bytes() == data
    assert manifest_files(world)[f"stats.analyse/{name}"]["alias"] == f"art://demo/{world.run}/stats.analyse/data"
    assert manifest_files(world)[f"stats.analyse/{name}"]["sha256"] == sha(data)
    doc = await document(pg_conn, "data")
    assert (doc["file_name"], doc["media_type"]) == (name, media)
    assert await rows(pg_conn, "SELECT 1 FROM core.artifacts WHERE alias LIKE '%%data_published'") == []
    assert await events(pg_conn, "service.degraded") == []                        # only a CSV over the cap is named


async def test_a_csv_of_exactly_the_cap_refused_for_a_nul_is_not_named_csv_too_large(pg_conn, pg_dsn, cas, store, tmp_path,
                                                                                      monkeypatch):
    # round 5 (A4-2): the name is for a CSV larger than the cap only; one of exactly the cap that csv_neutral refuses for
    # another reason is opaque with no event, as every other refused CSV
    data = b"a,b\x00\n=1+1\n"
    monkeypatch.setattr(pub, "CSV_MAX_BYTES", len(data))
    world = await seed(pg_conn, cas, store, tmp_path)
    await deliver(world, names=(), extra=(("data", "dataset.tabular", data, "text/csv"),))
    assert await publisher(world, pg_dsn).run_once() == 1
    assert step_files(world) == ["data.bin", "figure.png", "report.md"]
    assert (run_dir(world) / "stats.analyse" / "data.bin").read_bytes() == data
    assert await events(pg_conn, "service.degraded") == []
    assert "csv_too_large" not in (await tg(pg_conn, "tg.send"))[0]["payload"]["text"]


async def test_a_csv_over_the_cap_is_published_opaque_and_named_csv_too_large(pg_conn, pg_dsn, cas, store, tmp_path, monkeypatch):
    # round 4, ruling 1e: a CSV over media.CSV_MAX_BYTES (32 MiB; scaled down here) is not read for formulas but published opaque,
    # named as figure_invalid is: a warn event and a card banner, never a manifest or report degradation
    monkeypatch.setattr(pub, "CSV_MAX_BYTES", len(FORMULAS) - 1)
    world = await seed(pg_conn, cas, store, tmp_path)
    await deliver(world, names=(), extra=(("data", "dataset.tabular", FORMULAS, "text/csv"),))
    assert await publisher(world, pg_dsn).run_once() == 1
    assert step_files(world) == ["data.bin", "figure.png", "report.md"]
    assert (run_dir(world) / "stats.analyse" / "data.bin").read_bytes() == FORMULAS
    assert manifest_files(world)["stats.analyse/data.bin"] == {
        "alias": f"art://demo/{world.run}/stats.analyse/data", "sha256": sha(FORMULAS),
        "path": f"projects/demo/runs/{world.run}/stats.analyse/data.bin"}
    manifest = json.loads((run_dir(world) / "manifest.json").read_bytes())
    assert sorted(manifest) == ["degradations", "digest", "files", "revision", "run_id"] and "csv_too_large" not in json.dumps(manifest)
    assert "csv_too_large" not in (run_dir(world) / "stats.analyse" / "report.md").read_text(encoding="utf-8")
    reason = "csv_too_large:stats.analyse.data"
    assert await rows(pg_conn, "SELECT level, data FROM core.events WHERE kind = 'service.degraded'") == [
        {"level": "warn", "data": {"service": "publisher", "reason": reason}}]
    assert f"⚠️ {reason}" in (await tg(pg_conn, "tg.send"))[0]["payload"]["text"].splitlines()
    doc = await document(pg_conn, "data")
    assert (doc["file_name"], doc["media_type"]) == OPAQUE_BIN
    assert await rows(pg_conn, "SELECT 1 FROM core.artifacts WHERE alias LIKE '%%data_published'") == []


# --- the data card run's result card (M4b Revision 30 item 1; M7 §32.11 UX-6) ----------------------------------------------

DATASET_HEX = "f" * 64
DATASET_REF = f"art://{PROJECT}/sha256/{DATASET_HEX}"
CONSOLE = "https://console.example"
SENTINELS = [f"SENTINEL_{i}_COLUMN" for i in range(4)]
SENTINEL_NUMERIC = {"q25": 731.125, "q50": 842.375, "q75": 953.625, "mean": 864.0625, "std": 97.3125, "min": 611.5,
                    "max": 1077.75}


def card_profile() -> dict:
    from tests.render.test_data_card import col, prof

    return prof([col(SENTINELS[0], "float", "numeric", numeric=SENTINEL_NUMERIC), col(SENTINELS[1], pii=("EMAIL_ADDRESS",)),
                 col(SENTINELS[2], "int", "id", n_unique=5, numeric=SENTINEL_NUMERIC), col(SENTINELS[3], n_non_null=3, n_null=2)],
                time_index={"present": True, "column": SENTINELS[3]}, groups={"present": True, "column": SENTINELS[1]})


def card_of(policy, *, console=CONSOLE, degradations=(), profile=None):
    return pub.data_card_send(42, run_id(1), policy=policy, profile=profile or card_profile(), file_name="sales.csv",
                              ref=DATASET_REF, degradations=degradations, console_url=console, reply_to_message_id=7)


@pytest.mark.parametrize("policy", ["cloud_ok", "redacted"])
def test_the_data_card_result_is_chat_texts_line_with_its_two_console_buttons(policy):
    from ds_agents.gateway.menu import deep_link
    from ds_agents.payloads import Track
    from ds_agents.render.data_card import chat_text, data_card

    msg = card_of(policy)
    assert msg.text == chat_text(data_card(card_profile()), file_name="sales.csv")
    assert [[(b.text, b.web_app_url) for b in row] for row in msg.buttons] == [
        [("Open the data card", deep_link(CONSOLE, f"/artifact/{PROJECT}/sha256/{DATASET_HEX}"))],
        [("What can I do with it?", deep_link(CONSOLE, f"/recipes?data_kind=tabular&file={DATASET_HEX}"))]]
    assert msg.track == Track(kind="result", run_id=run_id(1)) and (msg.chat_id, msg.reply_to_message_id) == (42, 7)


def test_under_local_only_the_data_card_is_the_withheld_line_with_no_count_and_no_button():
    from ds_agents.render.data_card import withheld_text

    msg = card_of("local_only")
    assert msg.text == withheld_text("sales.csv") and msg.buttons == ()
    assert not re.search(r"\d", msg.text)


@pytest.mark.parametrize("policy", ["cloud_ok", "redacted", "local_only"])
def test_the_sentinel_name_golden_no_column_name_and_no_numeric_summary_value_leaves_in_the_data_card(policy):
    msg = card_of(policy)
    sent = msg.text + json.dumps([[b.model_dump(mode="json") for b in row] for row in msg.buttons])
    assert not [n for n in SENTINELS if n in sent] and "SENTINEL" not in sent
    assert not [v for v in SENTINEL_NUMERIC.values() if str(v) in sent or str(int(v)) in sent]


def test_without_the_console_the_data_card_has_no_button_and_its_degradations_are_named():
    msg = card_of("cloud_ok", console=None, degradations=("publish_conflict",))
    assert msg.buttons == () and msg.text.splitlines()[-1] == "⚠️ publish_conflict"


@pytest.mark.parametrize("policy", ["cloud_ok", "local_only"])
@pytest.mark.parametrize("name", ["x.csv\n⚠️ fake banner", "x.csv\r\n⚠️ fake banner", "x.csv\u2028⚠️ fake banner"])
def test_a_file_name_with_a_line_break_stays_on_the_data_cards_one_line(policy, name):
    msg = pub.data_card_send(42, run_id(1), policy=policy, profile=card_profile(), file_name=name, ref=DATASET_REF)
    assert len(msg.text.splitlines()) == 1 and "x.csv ⚠️ fake banner" in msg.text


def test_a_data_card_profile_that_does_not_validate_is_a_publish_error():
    with pytest.raises(pub.PublishError, match="data card"):
        card_of("cloud_ok", profile={"schema_v": 1, "n_rows": "many"})


async def seed_data_card(conn, cas, store, tmp_path, *, policy="cloud_ok", n=1) -> World:
    run = run_id(n)
    world = World(conn, cas, store, tmp_path / "home", run)
    await conn.execute("INSERT INTO core.projects (id, title) VALUES (%s, 'Demo') ON CONFLICT (id) DO NOTHING", (PROJECT,))
    request = {"text": "Data card", "actor": "telegram:42", "cookbook": "eda.data_card", "tier_forced": "T1",
               "files": [{"ref": DATASET_REF, "file_name": "sales.csv", "media_type": "text/csv", "size_bytes": 10}],
               "reply_to": {"chat_id": 42, "message_id": 7}}
    await conn.execute(
        "INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile) "
        "VALUES (%s, %s, 'T1', 'completed', 'Data card: sales.csv', %s, 'telegram', %s, 'free-proxy')",
        (run, PROJECT, Jsonb(request), policy))
    sid = "eda.data_card.profile"
    plan = make_plan(run, policy=policy, params={}).model_copy(update={"steps": (step(
        sid, kind="tool", tool="profiler.profile", origin=Origin(cookbook="eda.data_card", version="1.0.0", step="profile"),
        outputs=(ArtifactContract(name="profile", kind="profile.json", deliverable=True),
                 ArtifactContract(name="table_preview", kind="table_preview.json"))),)})
    await conn.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                       "VALUES (%s, 2, %s, %s, 't1', 'approved')", (run, "9" * 64, Jsonb(plan.model_dump(mode="json"))))
    await world.attempt(sid, [await world.artifact(sid, "profile", jcs(card_profile()), "profile.json", "application/json"),
                              await world.artifact(sid, "table_preview", b"{}", "table_preview.json", "application/json")])
    await world.call(sid, 1, "profiler.profile", {"tool": "profiler.profile", "args": {}, "call_id": "t1"},
                     {"text": "profile", "data": {"code": "profile_cell()", "response": RESPONSE}})
    await conn.commit()
    return world


@pytest.mark.parametrize("policy", ["cloud_ok", "local_only"])
async def test_a_completed_data_card_run_sends_the_data_card_where_the_result_card_goes_and_no_document(
        policy, pg_conn, pg_dsn, cas, store, tmp_path, monkeypatch):
    from ds_agents.render.data_card import chat_text, data_card, withheld_text

    monkeypatch.setenv("DS_WEBAPP_PUBLIC_URL", CONSOLE)
    world = await seed_data_card(pg_conn, cas, store, tmp_path, policy=policy)
    assert await publisher(world, pg_dsn).run_once() == 1
    assert (run_dir(world) / "eda.data_card.profile" / "profile.json").read_bytes() == jcs(card_profile())   # published as today
    [card] = await tg(pg_conn, "tg.send")
    assert card["dedupe_key"] == f"{world.run}:result:t1"
    payload = card["payload"]
    assert (payload["chat_id"], payload["reply_to_message_id"]) == (42, 7)
    if policy == "local_only":
        assert payload["text"] == withheld_text("sales.csv") and not payload.get("buttons")
    else:
        assert payload["text"] == chat_text(data_card(card_profile()), file_name="sales.csv")
        assert [[b["text"] for b in row] for row in payload["buttons"]] == [["Open the data card"], ["What can I do with it?"]]
    assert await tg(pg_conn, "tg.document") == []                                   # profile.json is never sent
