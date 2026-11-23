# ruff: noqa: E501
"""M5-11: the T2 publisher (docs/contracts/M5b.md §6 with Revision 10 items 1 to 5 and 10; Revision 11 B2 and B3) and the T1
changes of item 5. On the throwaway PostgreSQL (`pg`), with test_publisher.py's world: a completed T2 run whose plan has
`stats.analyse` (result, figure, checks), `report.write` (the reporter: the figure and the result bound, the `report`
deliverable) and `critic.grounding` (`report_grounded`, `report_verify`)."""
from __future__ import annotations

import asyncio
import io
import json
import threading
import time

import pypdf
import pytest
from psycopg.types.json import Jsonb

from ds_agents.artifacts import publisher as pub
from ds_agents.artifacts.publisher import Publisher, degradations
from ds_agents.checks.models import CheckOutcome, ChecksReport
from ds_agents.engine.state import gate_id
from ds_agents.events.append import append_event
from ds_agents.events.models import EVENT_MODELS, PlanDeviationEvent
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import (
    ArtifactContract,
    Budget,
    GatePolicy,
    InputBinding,
    Pins,
    PlanRevision,
    Preregistration,
)
from ds_agents.render.markup import WRAPPER, to_html, visible_text
from ds_agents.render.pdf import RenderError
from ds_agents.render.verify import ReportVerify, TapClaim, TapSource
from tests.artifacts.support import PROJECT, run_id
from tests.artifacts.test_media import png
from tests.artifacts.test_publisher import (
    PLAIN,
    RESULT,
    TABLE,
    TABLES,
    World,
    choice,
    events,
    make_due,
    rows,
    run_dir,
    seed,
    step,
    tg,
)

FIGURE = png(4, 4)
TOKEN = "abcdefgh12345678"
ENCODED = "&#x61;bcdefgh12345678"
SENTINEL = "ZQX-SENTINEL-41"
GROUNDED = "## Result\nThe effect was 0.69[^c1].\n\n## Assumptions and limitations\nUnit of analysis: each row.\n"
RAW = ("## Result\nHedges g = 0.69 and p = 0.027 with n = 40, see [the docs](https://docs.example/x).\n\n"
       "## Assumptions and limitations\nUnit of analysis: each row is one customer.\n")
SHA12 = "a" * 64


def verify(value=0.6912) -> ReportVerify:
    source = TapSource(ref=f"art://{PROJECT}/run/stats.analyse/result#/g", sha256="b" * 64, kind="artifact", locator="/g",
                       value=value, step_id=None, call_seq=None, quote=None)
    return ReportVerify(report="report", claims=(TapClaim(id="c1", text="the effect", kind="number", value=0.69, status="supported",
                                                          sources=(source,)),), untraced=())


def outcome(check_id="stat.srm", effect="overridden", status="fail", message="chi2 p=0.0004", sha=SHA12) -> CheckOutcome:
    return CheckOutcome(check_id=check_id, status=status, on_fail="gate", blocking=True, effect=effect, message=message,
                        result_sha256=sha)


def t2_plan(run, *, policy="cloud_ok", prereg=None, confirmatory=False, choices=(), figure_deliverable=True, revision=2,
            parent=None, extra_outputs=()) -> PlanRevision:
    analyse = step("stats.analyse", confirmatory=confirmatory, outputs=(
        ArtifactContract(name="result", kind="result.json"),
        ArtifactContract(name="figure", kind="figure.png", deliverable=figure_deliverable),
        ArtifactContract(name="checks", kind="result.json", optional=True), *extra_outputs))
    writer = step("report.write", depends_on=("stats.analyse",),
                  inputs=(InputBinding(name="fig", source="stats.analyse.figure"), InputBinding(name="res", source="stats.analyse.result")),
                  outputs=(ArtifactContract(name="report", kind="report.md", deliverable=True),))
    grounding = step("critic.grounding", depends_on=("report.write",), outputs=(
        ArtifactContract(name="grounding", kind="result.json"),
        ArtifactContract(name="report_grounded", kind="report.md", optional=True),
        ArtifactContract(name="report_verify", kind="result.json", optional=True)))
    grounding = grounding.model_copy(update={"agent": "critic"})
    return PlanRevision(
        run_id=run, project=PROJECT, revision=revision, parent_revision=parent, reason="t2", tier="T2", goal="compare",
        success_criteria=(), data_policy=policy, pins=Pins(engines_snapshot="e" * 64, cookbooks=(), skills=(), tables=(), images=(),
                                                           seed_root=7),
        params={"stats.hypothesis_test": {"alpha": 0.05}}, inputs=(), budgets=Budget(usd=2.0, tokens=0, wall_s=3600),
        policy=GatePolicy(auto_approve_max_usd=1.0), preregistration=prereg, choices=tuple(choices),
        steps=(analyse, writer, grounding))


async def seed2(conn, cas, store, tmp_path, *, n=1, policy="cloud_ok", reply=True, base=GROUNDED, report=RAW, grounded=True,
                verify_blob=None, outcomes=(), prereg=None, confirmatory=False, choices=(), figure=FIGURE, figure_deliverable=True,
                result=RESULT, analyse_attempt=1, extra=()) -> World:
    run = run_id(n)
    world = World(conn, cas, store, tmp_path / "home", run)
    await conn.execute("INSERT INTO core.projects (id, title) VALUES (%s, 'Demo') ON CONFLICT (id) DO NOTHING", (PROJECT,))
    request = {"text": "is the mean of A different from B", "actor": "owner:1"}
    if reply:
        request["reply_to"] = {"chat_id": 42, "message_id": 7}
    await conn.execute(
        "INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile) "
        "VALUES (%s, %s, 'T2', 'completed', 'Compare A and B', %s, 'telegram', %s, 'free-proxy')", (run, PROJECT, Jsonb(request), policy))
    outputs = tuple(ArtifactContract(name=name, kind=kind, deliverable=True) for name, kind, _, _ in extra)
    plan = t2_plan(run, policy=policy, prereg=prereg, confirmatory=confirmatory, choices=choices,
                   figure_deliverable=figure_deliverable, extra_outputs=outputs)
    await conn.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                       "VALUES (%s, 2, %s, %s, 't2', 'approved')", (run, "9" * 64, Jsonb(plan.model_dump(mode="json"))))
    outs = [await world.artifact("stats.analyse", "result", json.dumps(result).encode(), "result.json", "application/json",
                                 {"cells": ["c" * 64]}),
            await world.artifact("stats.analyse", "figure", figure, "figure.png", "image/png", {"cells": ["c" * 64]})]
    for name, kind, data, media in extra:
        outs.append(await world.artifact("stats.analyse", name, data, kind, media, {"cells": ["c" * 64]}))
    if outcomes:
        checks = ChecksReport(step_id="stats.analyse", attempt=analyse_attempt, outcomes=tuple(outcomes))
        outs.append(await world.artifact("stats.analyse", "checks", jcs(checks.model_dump(mode="json")), "result.json",
                                         "application/json"))
    await world.attempt("stats.analyse", outs, attempt=analyse_attempt)
    await world.attempt("report.write", [await world.artifact("report.write", "report", report.encode(), "report.md",
                                                              "text/markdown")])
    if grounded is not None:
        gouts = [await world.artifact("critic.grounding", "grounding", b'{"status": "pass"}', "result.json", "application/json")]
        if grounded:
            gouts.append(await world.artifact("critic.grounding", "report_grounded", base.encode(), "report.md", "text/markdown"))
            blob = verify_blob if verify_blob is not None else jcs(verify().model_dump(mode="json"))
            gouts.append(await world.artifact("critic.grounding", "report_verify", blob, "result.json", "application/json"))
        await world.attempt("critic.grounding", gouts)
    await conn.commit()
    return world


def publisher(world, pg_dsn) -> Publisher:
    from ds_agents.config import Paths
    return Publisher(pg_dsn, store=world.store, cas=world.cas, tables=TABLES, paths_=Paths(home=world.home))


def files_of(world):
    base = run_dir(world) / "report.write"
    return {p.name: p.read_bytes() for p in base.iterdir()} if base.exists() else {}


async def card_of(conn):
    [card] = await tg(conn, "tg.send")
    return card["payload"]["text"]


async def renderer_events(conn):
    return [r["data"] for r in await events(conn, "service.degraded") if r["data"].get("service") == "renderer"]


def body_of(html: bytes) -> str:
    text = html.decode("utf-8")
    return text[len(WRAPPER[0]):len(text) - len(WRAPPER[1])]


async def deviation(conn, run, *, field, locked, proposed, step_id=None, attempt=None, revision=2, reason="a reason of words"):
    event = PlanDeviationEvent(gate_id=gate_id(run, f"{step_id}:{attempt}:{field}"), revision=revision, field=field, locked=locked,
                               proposed=proposed, reason=reason, acknowledged_by="owner:42")
    await append_event(conn, run, "plan.deviation", actor="owner:42", level="warn", step_id=step_id, attempt=attempt,
                       data=event.model_dump(mode="json"))
    await conn.commit()


# --- the pipeline: base text, blocks, files ------------------------------------------------------------------------------------


async def test_the_grounded_text_follows_the_three_blocks_and_html_and_pdf_are_registered_and_listed(pg_conn, pg_dsn, cas, store, tmp_path):
    prereg = Preregistration(primary_metric="mean")
    world = await seed2(pg_conn, cas, store, tmp_path, outcomes=(outcome(),), prereg=prereg, confirmatory=True)
    assert await publisher(world, pg_dsn).run_once() == 1
    files = files_of(world)
    md = files["report.md"].decode("utf-8")
    limits, checks, devs, sep = (md.index("> **Limitations of this run**") if "Limitations" in md else -1,
                                 md.index("## Checks overridden, warned or skipped"),
                                 md.index("## Deviations from the pre-registration"), md.index("\n---\n\n## Result"))
    assert checks < devs < sep and (limits == -1 or limits < checks)
    assert f"- stats.analyse: stat.srm (overridden): chi2 p=0.0004 \\[check:{SHA12[:12]}\\]" in md       # the overridden SRM
    assert "## Deviations from the pre-registration\nNone.\n\n---" in md                                 # confirmatory, none
    assert md.endswith(GROUNDED)
    assert set(files) == {"report.md", "report.html", "report.pdf"}
    assert files["report.pdf"].startswith(b"%PDF")
    aliases = {r["alias"] for r in await rows(pg_conn, "SELECT alias FROM core.artifacts WHERE published_path IS NOT NULL")}
    for name in ("report_published", "report_html", "report_pdf"):
        assert f"art://{PROJECT}/{world.run}/report.write/{name}" in aliases
    kinds = dict((r["alias"].rsplit("/", 1)[1], (r["kind"], r["media_type"])) for r in await rows(
        pg_conn, "SELECT alias, kind, media_type FROM core.artifacts WHERE alias LIKE %s", "%/report.write/report_%"))
    assert kinds["report_html"] == ("report.html", "text/html") and kinds["report_pdf"] == ("report.pdf", "application/pdf")
    manifest = json.loads((run_dir(world) / "manifest.json").read_bytes())
    paths = {f["path"].rsplit("/", 2)[-2] + "/" + f["path"].rsplit("/", 1)[-1] for f in manifest["files"]}
    assert {"report.write/report.html", "report.write/report.pdf", "report.write/report.md"} <= paths
    html = files["report.html"].decode("utf-8")
    assert "0.6912" in html                                                                              # the Sources value


async def test_a_second_pass_writes_nothing_new_and_enqueues_nothing_new(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed2(pg_conn, cas, store, tmp_path, outcomes=(outcome(),))
    assert await publisher(world, pg_dsn).run_once() == 1
    before = (files_of(world), len(await events(pg_conn, "artifact.published")), await tg(pg_conn, "tg.send"),
              await tg(pg_conn, "tg.document"), len(await events(pg_conn, "service.degraded")))
    assert await publisher(world, pg_dsn).run_once() == 0
    after = (files_of(world), len(await events(pg_conn, "artifact.published")), await tg(pg_conn, "tg.send"),
             await tg(pg_conn, "tg.document"), len(await events(pg_conn, "service.degraded")))
    assert after == before and len(before[3]) >= 3


async def test_a_checks_block_says_none_without_lines_and_a_skipped_floor_check_is_listed(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed2(pg_conn, cas, store, tmp_path, outcomes=(
        outcome("report.sections_present", effect="not_applicable", status="skipped", sha=None, message=""),))
    await publisher(world, pg_dsn).run_once()
    md = files_of(world)["report.md"].decode("utf-8")
    assert "- stats.analyse: report.sections_present (skipped): not applicable (skip_when)" in md
    other = await seed2(pg_conn, cas, store, tmp_path / "b", n=2)
    await publisher(other, pg_dsn).run_once()
    assert "## Checks overridden, warned or skipped\nNone.\n\n" in files_of(other)["report.md"].decode("utf-8")


async def test_the_ungrounded_fallback_is_the_t1_floor_with_ungrounded_report_and_no_url(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed2(pg_conn, cas, store, tmp_path, grounded=False)
    await publisher(world, pg_dsn).run_once()
    md = files_of(world)["report.md"].decode("utf-8")
    assert "`ungrounded_report`" in md and "Hedges g = " in md and "docs.example" not in md and "https://" not in md
    card = await card_of(pg_conn)
    assert "Report not grounded" in card and "docs.example" not in card


async def test_a_retry_after_three_failed_passes_rebuilds_the_same_bytes(pg_conn, pg_dsn, cas, store, tmp_path, monkeypatch):
    world = await seed2(pg_conn, cas, store, tmp_path)
    real, left = pub.write_once, [3]

    def failing(path, data):
        if path.name == "manifest.json" and left[0] > 0:
            left[0] -= 1
            raise OSError("disk hiccup")
        return real(path, data)
    monkeypatch.setattr(pub, "write_once", failing)
    for _ in range(3):
        assert await publisher(world, pg_dsn).run_once() == 0
        await make_due(pg_conn)
    first = files_of(world)
    assert "report.html" in first
    assert [r["data"]["reason"] for r in await events(pg_conn, "service.degraded")
            if r["data"].get("service") == "publisher"] == ["publish_failing"]
    assert await publisher(world, pg_dsn).run_once() == 1
    assert files_of(world) == first and not [r for r in await events(pg_conn, "service.degraded")
                                             if r["data"].get("reason") == "publish_conflict"]


# --- the blocks' values ----------------------------------------------------------------------------------------------------------


async def test_a_deviations_proposed_url_and_its_reason_leave_neither_url_nor_number(pg_conn, pg_dsn, cas, store, tmp_path):
    prereg = Preregistration(primary_metric="mean", locked={"k": 1})
    world = await seed2(pg_conn, cas, store, tmp_path, prereg=prereg)
    await deviation(pg_conn, world.run, field="locked.k", locked=1, proposed="![c](https://x.example/b.png?d=7319.8642)",
                    step_id="stats.analyse", attempt=1, reason="the effect moved by 12.3% so we changed it")
    await publisher(world, pg_dsn).run_once()
    md = files_of(world)["report.md"].decode("utf-8")
    assert "x.example" not in md and "7319.8642" not in md and "12.3" not in md
    assert "- locked.k: 1 -" in md and "(acknowledged by owner:42, " in md      # strip_urls rewrote the line: `>` as `&gt;`
    assert "locked.k: 1 -> " in visible_text(files_of(world)["report.html"])
    assert "Deviations from the pre-registration: 1 (listed in the report)" in await card_of(pg_conn)


async def test_a_check_message_holding_a_url_leaves_no_url(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed2(pg_conn, cas, store, tmp_path, outcomes=(outcome(effect="warned", status="warn",
                                                                         message="see https://evil.example/q?x=1 for more"),))
    await publisher(world, pg_dsn).run_once()
    files = files_of(world)
    assert b"evil.example" not in files["report.md"] and b"evil.example" not in files["report.html"]


async def test_a_deviation_of_a_failed_attempt_is_not_printed_when_the_used_attempt_kept_the_locked_value(pg_conn, pg_dsn, cas, store, tmp_path):
    prereg = Preregistration(primary_metric="mean", locked={"k": 1})
    world = await seed2(pg_conn, cas, store, tmp_path, prereg=prereg, analyse_attempt=2)
    await deviation(pg_conn, world.run, field="locked.k", locked=1, proposed=2, step_id="stats.analyse", attempt=1)
    await publisher(world, pg_dsn).run_once()
    md = files_of(world)["report.md"].decode("utf-8")
    assert "locked.k" not in md
    assert "## Deviations from the pre-registration\n\n---" in md                       # not confirmatory: no line, no None.
    assert "Deviations from the pre-registration" not in await card_of(pg_conn)       # no line, no `deviations:<n>`


async def lock_and_change(conn, world, first: Preregistration, later: Preregistration):
    """Revision 2 locked with `first`; revision 3, approved, holds `later`; a scheduler `*` deviation of revision 3."""
    await conn.execute("UPDATE core.plan_revisions SET status = 'superseded', locked_at = now(), ir = jsonb_set(ir, "
                       "'{preregistration}', %s) WHERE run_id = %s AND revision = 2", (Jsonb(first.model_dump(mode="json")), world.run))
    plan = t2_plan(world.run, prereg=later, revision=3, parent=2)
    await conn.execute("INSERT INTO core.plan_revisions (run_id, revision, parent_revision, digest, ir, reason, status) "
                       "VALUES (%s, 3, 2, %s, %s, 't2', 'approved')", (world.run, "8" * 64, Jsonb(plan.model_dump(mode="json"))))
    await conn.commit()
    await deviation(conn, world.run, field="*", locked=first.model_dump(mode="json"), proposed=None, revision=3)


async def test_a_scheduler_deviation_of_eight_paths_prints_eight_lines(pg_conn, pg_dsn, cas, store, tmp_path):
    first = Preregistration(primary_metric="mean", locked={f"k{i}": i for i in range(8)})
    later = Preregistration(primary_metric="mean", locked={f"k{i}": i + 10 for i in range(8)})
    world = await seed2(pg_conn, cas, store, tmp_path, prereg=first)
    await lock_and_change(pg_conn, world, first, later)
    await publisher(world, pg_dsn).run_once()
    md = files_of(world)["report.md"].decode("utf-8")
    lines = [line for line in md.splitlines() if line.startswith("- locked.k")]
    assert len(lines) == 8 and all("(acknowledged by owner:42, " in line and ", gate " in line for line in lines)
    assert "a reason of words" not in md


async def test_deviations_n_counts_the_lines_of_the_published_block(pg_conn, pg_dsn, cas, store, tmp_path):
    """Revision 12 A7: one in-step line on the chosen attempt and a `*` diff of two lines give `deviations:3`."""
    first = Preregistration(primary_metric="mean", locked={"k0": 0, "k1": 1})
    later = Preregistration(primary_metric="mean", locked={"k0": 10, "k1": 11})
    world = await seed2(pg_conn, cas, store, tmp_path, prereg=first)
    await deviation(pg_conn, world.run, field="locked.k0", locked=0, proposed=5, step_id="stats.analyse", attempt=1)
    await lock_and_change(pg_conn, world, first, later)
    await publisher(world, pg_dsn).run_once()
    md = files_of(world)["report.md"].decode("utf-8")
    assert len([line for line in md.splitlines() if line.startswith("- locked.k")]) == 3
    assert "Deviations from the pre-registration: 3 (listed in the report)" in await card_of(pg_conn)


@pytest.mark.parametrize("case", ["glyph", "url_refused", "pixels", "unbound"])
async def test_every_renderer_event_validates_against_the_service_degraded_model(pg_conn, pg_dsn, cas, store, tmp_path, monkeypatch, case):
    """Revision 12 A2, A3 and A10: `ServiceDegraded` is extra=forbid, and its `detail` is a `NameStr`."""
    figure = f"## Result\n![the figure](art://{PROJECT}/{run_id(1)}/stats.analyse/figure)\n"
    base = {"glyph": "## Result\nThe dram ֏.\n", "pixels": figure, "unbound": "## Result\n![c](art://p/r/x/y)\n"}.get(case, GROUNDED)
    if case == "url_refused":
        def refused(html, *, figures):
            raise RenderError("url_refused:3")
        monkeypatch.setattr(pub, "to_pdf", refused)
    if case == "pixels":
        monkeypatch.setattr(pub, "FIGURE_MAX_PIXELS", 15)
    world = await seed2(pg_conn, cas, store, tmp_path, base=base)
    await publisher(world, pg_dsn).run_once()
    found = [r["data"] for r in await events(pg_conn, "service.degraded")]
    assert {"glyph": "pdf_glyph_missing", "url_refused": "pdf_unavailable", "pixels": "pdf_unavailable",
            "unbound": "figure_unavailable"}[case] in {data["reason"] for data in found}
    for data in found:
        EVENT_MODELS["service.degraded"].model_validate(data)


async def test_a_locked_key_with_a_line_break_prints_one_line_with_a_space(pg_conn, pg_dsn, cas, store, tmp_path):
    first = Preregistration(primary_metric="mean", locked={"a\nb": 1})
    later = Preregistration(primary_metric="mean", locked={"a\nb": 2})
    world = await seed2(pg_conn, cas, store, tmp_path, prereg=first)
    await lock_and_change(pg_conn, world, first, later)
    await publisher(world, pg_dsn).run_once()
    files = files_of(world)
    md = files["report.md"].decode("utf-8")
    (line,) = [line for line in md.splitlines() if line.startswith("- locked.a")]   # the whole diff line is escaped: `->` too
    assert line.startswith("- locked.a b: 1 -&gt; 2 (acknowledged")
    assert "locked.a b: 1 -> 2 (acknowledged" in visible_text(files["report.html"])


async def test_two_locked_keys_that_meet_fail_the_pass_and_the_third_failure_names_publish_failing(pg_conn, pg_dsn, cas, store, tmp_path):
    first = Preregistration(primary_metric="mean", locked={"a\nb": 1})
    later = Preregistration(primary_metric="mean", locked={"a b": 1})
    world = await seed2(pg_conn, cas, store, tmp_path, prereg=first)
    await lock_and_change(pg_conn, world, first, later)
    for _ in range(3):
        assert await publisher(world, pg_dsn).run_once() == 0
        await make_due(pg_conn)
    row = (await rows(pg_conn, "SELECT status, attempts, result FROM core.outbox WHERE kind = 'publish'"))[0]
    assert row["status"] == "failed" and row["attempts"] == 3 and row["result"] == {"error": "PublishError"}
    assert [r["data"]["reason"] for r in await events(pg_conn, "service.degraded")] == ["publish_failing"]
    with pytest.raises(pub.PublishError, match="prereg_key_collision"):
        pub._keyed(first, later)


# --- ruling 16: what the blocks and the base text do to each other -------------------------------------------------------------------


async def test_a_base_text_ending_in_an_open_comment_keeps_the_blocks(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed2(pg_conn, cas, store, tmp_path, base="## Result\nIt moved.\n\n<!-- x", outcomes=(outcome(),))
    await publisher(world, pg_dsn).run_once()
    files = files_of(world)
    html = visible_text(files["report.html"])
    for text in (files["report.md"].decode("utf-8"), html):
        assert "Checks overridden, warned or skipped" in text and "stat.srm (overridden)" in text


async def test_a_text_strip_urls_fails_closed_on_keeps_the_blocks_and_names_report_unclean(pg_conn, pg_dsn, cas, store, tmp_path, monkeypatch):
    world = await seed2(pg_conn, cas, store, tmp_path, outcomes=(outcome(),))
    real = pub.strip_urls

    def closing(markdown, *, figures):
        if "## Result" in markdown and "Checks overridden" in markdown:
            return ("(url removed)\n", 1)
        return real(markdown, figures=figures)
    monkeypatch.setattr(pub, "strip_urls", closing)
    await publisher(world, pg_dsn).run_once()
    files = files_of(world)
    md = files["report.md"].decode("utf-8")
    assert "stat.srm (overridden)" in md and md.endswith("---\n\n(url removed)\n") and "The effect" not in md
    assert "stat.srm (overridden)" in visible_text(files["report.html"])
    assert "Part of the report text could not be made safe" in await card_of(pg_conn)
    assert {"service": "renderer", "reason": "report_unclean"} in await renderer_events(pg_conn)
    assert "report_unclean" in visible_text(files["report.html"])                                       # its banner in the Notes


@pytest.mark.parametrize("first_line", ["- x", "  x", "    x"])
async def test_a_base_text_renders_after_the_blocks_as_it_renders_alone(pg_conn, pg_dsn, cas, store, tmp_path, first_line):
    base = f"{first_line}\n"
    world = await seed2(pg_conn, cas, store, tmp_path, base=base, outcomes=(outcome(),))
    await publisher(world, pg_dsn).run_once()
    alone = body_of(to_html(base, verify=None, figures={}, banners=()))
    assert alone.strip() and alone.strip() in files_of(world)["report.html"].decode("utf-8")


async def test_an_overridden_prereg_adherence_message_with_markup_shows_as_text(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed2(pg_conn, cas, store, tmp_path, outcomes=(outcome("report.prereg_adherence", message="alpha <value> changed"),))
    await publisher(world, pg_dsn).run_once()
    files = files_of(world)
    assert "report.prereg_adherence (overridden): alpha <value> changed" in visible_text(files["report.html"])
    assert "alpha &lt;value&gt; changed" in files["report.md"].decode("utf-8")


async def test_a_base_text_that_defines_the_check_label_keeps_the_suffix_as_text(pg_conn, pg_dsn, cas, store, tmp_path):
    base = f"## Result\nIt moved.\n\n[check:{SHA12[:12]}]: #claim-c1\n"
    world = await seed2(pg_conn, cas, store, tmp_path, base=base, outcomes=(outcome(),))
    await publisher(world, pg_dsn).run_once()
    assert f"[check:{SHA12[:12]}]" in visible_text(files_of(world)["report.html"])


# --- verify, figures, the PDF ----------------------------------------------------------------------------------------------------


async def test_an_invalid_verify_gives_no_sources_value_and_verify_invalid(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed2(pg_conn, cas, store, tmp_path, verify_blob=b'{"not": "a verify"}')
    await publisher(world, pg_dsn).run_once()
    assert "0.6912" not in files_of(world)["report.html"].decode("utf-8")
    assert {"service": "renderer", "reason": "verify_invalid"} in await renderer_events(pg_conn)
    assert "number verification could not be read" in await card_of(pg_conn)


@pytest.mark.parametrize("case", ["refused", "not_deliverable"])
async def test_a_figure_the_html_cannot_show_is_named_figure_unavailable(pg_conn, pg_dsn, cas, store, tmp_path, case):
    alias = f"art://{PROJECT}/{run_id(1)}/stats.analyse/figure"                    # bound, but not published
    base = f"## Result\n![the figure]({alias})\n"
    world = await seed2(pg_conn, cas, store, tmp_path, base=base, figure=b"not a png" if case == "refused" else FIGURE,
                        figure_deliverable=case != "not_deliverable")
    await publisher(world, pg_dsn).run_once()
    assert "[figure unavailable]" in visible_text(files_of(world)["report.html"])
    assert {"service": "renderer", "reason": "figure_unavailable"} in await renderer_events(pg_conn)


@pytest.mark.parametrize("image", ["![chart](art://p/r/other/fig)", "![chart](https://e.invalid/a.png)"])
async def test_an_image_strip_urls_drops_publishes_its_alt_text_and_names_figure_unavailable(pg_conn, pg_dsn, cas, store, tmp_path, image):
    """Revision 12 A10: an unbound or external image becomes its alt text, and that is named, not silent."""
    world = await seed2(pg_conn, cas, store, tmp_path, base=f"## Result\n{image}\n")
    await publisher(world, pg_dsn).run_once()
    files = files_of(world)
    md, shown = files["report.md"].decode("utf-8"), visible_text(files["report.html"])
    assert "chart" in md and "e.invalid" not in md and "other/fig" not in md
    assert {"service": "renderer", "reason": "figure_unavailable"} in await renderer_events(pg_conn)
    assert "figure_unavailable" in shown                                                                # its banner in the Notes
    assert "A figure could not be shown in the report" in await card_of(pg_conn)


async def test_a_bound_published_figure_shows_and_reaches_the_pdf(pg_conn, pg_dsn, cas, store, tmp_path):
    base = f"## Result\n![the figure](art://{PROJECT}/{run_id(1)}/stats.analyse/figure)\n"
    world = await seed2(pg_conn, cas, store, tmp_path, base=base)
    await publisher(world, pg_dsn).run_once()
    html = files_of(world)["report.html"].decode("utf-8")
    assert 'src="../stats.analyse/figure.png"' in html and "[figure unavailable]" not in html
    assert (run_dir(world) / "stats.analyse" / "figure.png").read_bytes() == FIGURE


async def test_a_render_error_gives_no_pdf_and_an_event_with_the_code_only(pg_conn, pg_dsn, cas, store, tmp_path, monkeypatch, caplog):
    def broken(html, *, figures):
        raise RenderError("render_failed")
    monkeypatch.setattr(pub, "to_pdf", broken)
    world = await seed2(pg_conn, cas, store, tmp_path)
    await publisher(world, pg_dsn).run_once()
    assert "report.pdf" not in files_of(world) and "report.html" in files_of(world)
    assert not await rows(pg_conn, "SELECT 1 FROM core.artifacts WHERE alias LIKE %s", "%/report_pdf")
    assert {"service": "renderer", "reason": "pdf_unavailable", "detail": "render_failed"} in await renderer_events(pg_conn)
    assert "No PDF" in await card_of(pg_conn)


async def test_a_render_errors_count_is_not_in_the_detail(pg_conn, pg_dsn, cas, store, tmp_path, monkeypatch):
    """Revision 12 A3: the code up to the first ':' (a `NameStr` refuses ':')."""
    def refused(html, *, figures):
        raise RenderError("url_refused:2")
    monkeypatch.setattr(pub, "to_pdf", refused)
    world = await seed2(pg_conn, cas, store, tmp_path)
    await publisher(world, pg_dsn).run_once()
    assert [e for e in await renderer_events(pg_conn) if e["reason"] == "pdf_unavailable"] == [
        {"service": "renderer", "reason": "pdf_unavailable", "detail": "url_refused"}]


async def test_figures_above_the_total_give_pdf_unavailable_without_a_render(pg_conn, pg_dsn, cas, store, tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(pub, "to_pdf", lambda html, *, figures: called.append(1) or b"%PDF")
    monkeypatch.setattr(pub, "FIGURE_MAX_PIXELS", 15)                                       # a 4x4 figure is 16 pixels
    base = f"## Result\n![the figure](art://{PROJECT}/{run_id(1)}/stats.analyse/figure)\n"
    world = await seed2(pg_conn, cas, store, tmp_path, base=base)
    await publisher(world, pg_dsn).run_once()
    assert called == [] and "report.pdf" not in files_of(world)
    assert {"service": "renderer", "reason": "pdf_unavailable", "detail": "figures_too_large"} in await renderer_events(pg_conn)


async def test_missing_glyphs_name_pdf_glyph_missing_and_the_pdf_is_still_made(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed2(pg_conn, cas, store, tmp_path, base="## Result\nThe word 你好 and the dram ֏.\n")
    await publisher(world, pg_dsn).run_once()
    assert "report.pdf" in files_of(world)
    (event,) = [e for e in await renderer_events(pg_conn) if e["reason"] == "pdf_glyph_missing"]
    assert event == {"service": "renderer", "reason": "pdf_glyph_missing"}           # Revision 12 A2: no `counts` key
    assert "pdf_glyph_missing" in await card_of(pg_conn)


async def test_a_slow_pdf_render_runs_in_a_thread_while_another_task_runs(pg_conn, pg_dsn, cas, store, tmp_path, monkeypatch):
    window: list[float] = []

    def slow(html, *, figures):
        window.append(time.monotonic())
        time.sleep(0.4)
        window.append(time.monotonic())
        return b"%PDF-1.4 fake"
    monkeypatch.setattr(pub, "to_pdf", slow)
    world = await seed2(pg_conn, cas, store, tmp_path)
    ticks: list[float] = []
    stop = threading.Event()

    async def ticker():
        while not stop.is_set():
            ticks.append(time.monotonic())
            await asyncio.sleep(0.01)

    task = asyncio.create_task(ticker())
    try:
        await publisher(world, pg_dsn).run_once()
    finally:
        stop.set()
        await task
    assert len(window) == 2 and any(window[0] < t < window[1] for t in ticks)


async def test_the_cards_bare_url_marker_runs_in_a_thread(pg_conn, pg_dsn, cas, store, tmp_path, monkeypatch):
    seen: list[int] = []
    real = pub._BARE

    class Spy:
        def sub(self, repl, text):
            seen.append(threading.get_ident())
            return real.sub(repl, text)
    monkeypatch.setattr(pub, "_BARE", Spy())
    world = await seed2(pg_conn, cas, store, tmp_path)
    await publisher(world, pg_dsn).run_once()
    assert seen and threading.get_ident() not in seen


# --- data policy -------------------------------------------------------------------------------------------------------------------


async def test_redacted_renders_hold_no_source_sentinel(pg_conn, pg_dsn, cas, store, tmp_path):
    withheld = jcs(verify(value=None).model_dump(mode="json"))                 # as the redacted grounding pass leaves it
    world = await seed2(pg_conn, cas, store, tmp_path, policy="redacted", result={**RESULT, "note": SENTINEL}, verify_blob=withheld)
    await publisher(world, pg_dsn).run_once()
    files = files_of(world)
    assert SENTINEL.encode() not in files["report.html"]
    text = "".join(page.extract_text() for page in pypdf.PdfReader(io.BytesIO(files["report.pdf"])).pages)
    assert SENTINEL not in text and "The effect was" in text


@pytest.mark.parametrize("policy", ["local_only", "redacted"])
async def test_redacted_and_local_only_enqueue_no_tg_document_renders_included(pg_conn, pg_dsn, cas, store, tmp_path, policy):
    world = await seed2(pg_conn, cas, store, tmp_path, policy=policy)
    await publisher(world, pg_dsn).run_once()
    assert {"report.html", "report.pdf"} <= set(files_of(world))
    assert await tg(pg_conn, "tg.document") == []


async def test_under_cloud_ok_the_renders_go_out_as_documents(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed2(pg_conn, cas, store, tmp_path)
    await publisher(world, pg_dsn).run_once()
    names = {d["payload"]["file_name"] for d in await tg(pg_conn, "tg.document")}
    assert {"report.md", "report.html", "report.pdf"} <= names


# --- the card -------------------------------------------------------------------------------------------------------------------


async def test_a_replanned_method_is_on_the_card_and_in_the_html_banners(pg_conn, pg_dsn, cas, store, tmp_path):
    replanned = choice(PLAIN, table=TABLE).model_copy(update={"decided_by": "replan", "rule_or_rationale": "replan:stats.analyse:1"})
    world = await seed2(pg_conn, cas, store, tmp_path, choices=(replanned,))
    await publisher(world, pg_dsn).run_once()
    code = f"method_replanned:{replanned.choice_id}"
    assert code in visible_text(files_of(world)["report.html"])
    assert "was switched by a replan after a failed check" in await card_of(pg_conn)


async def test_one_injection_suspect_names_injection_suspect_1_and_the_card_reads_the_revision(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed2(pg_conn, cas, store, tmp_path)
    await append_event(pg_conn, world.run, "security.injection_suspect", actor="agent:analyst", level="warn",
                       data={"revision": 2, "attempt": 1, "call_seq": 1, "tool": "plan.draft", "sha256": "c" * 64,
                             "pattern": "ignore_previous", "source": "request"})
    await pg_conn.commit()
    await publisher(world, pg_dsn).run_once()
    card = await card_of(pg_conn)
    assert "Suspected prompt injection in this run's inputs or tool output: 1" in card and "rev 2" in card
    assert "T2 workflow" in card


async def test_the_card_quotes_no_target_of_an_ungrounded_link_nor_a_url_in_backticks(pg_conn, pg_dsn, cas, store, tmp_path):
    report = ("## Result\nSee [d](https://e.invalid/?v=0.6912) and `https://e.invalid/?v=0.6912`.\n\n"
              "## Assumptions and limitations\nUnit of analysis: rows.\n")
    world = await seed2(pg_conn, cas, store, tmp_path, grounded=False, report=report)
    await publisher(world, pg_dsn).run_once()
    card = await card_of(pg_conn)
    assert "e.invalid" not in card and "(url removed)" in card


async def test_with_three_warned_checks_the_card_starts_with_the_reports_first_line(pg_conn, pg_dsn, cas, store, tmp_path):
    warned = tuple(outcome(f"a.check{i}", effect="warned", status="warn", message=f"warned {i}") for i in range(3))
    world = await seed2(pg_conn, cas, store, tmp_path, outcomes=warned)
    await publisher(world, pg_dsn).run_once()
    card = await card_of(pg_conn)
    body = card.split("T2 workflow\n\n", 1)[1]
    assert body.startswith("## Result") and "Checks overridden" not in card


# --- ruling 25 -------------------------------------------------------------------------------------------------------------------


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv("DSA_TEST_TOKEN", TOKEN)


async def test_the_literal_token_publishes_redacted(pg_conn, pg_dsn, cas, store, tmp_path, token):
    world = await seed2(pg_conn, cas, store, tmp_path, base=f"## Result\nThe key {TOKEN} was used.\n")
    await publisher(world, pg_dsn).run_once()
    files = files_of(world)
    assert "[redacted:DSA_TEST_TOKEN]" in files["report.md"].decode("utf-8") and TOKEN.encode() not in files["report.html"]


ENCODED_CASES = {
    "body": f"## Result\nThe key {ENCODED} was used.\n",
    "claim_link": f"## Result\nSee [x](#claim-{ENCODED}).\n",
    "claim_image": f"## Result\nSee ![x](#claim-{ENCODED}).\n",
    "image_label": f"## Result\nSee ![x][{ENCODED}].\n\n[{ENCODED}]: #claim-c1\n",
}


@pytest.mark.parametrize("grounded", [True, False])
@pytest.mark.parametrize("case", sorted(ENCODED_CASES))
async def test_an_encoded_token_withholds_the_three_files_names_secret_suspect_and_is_not_quoted(pg_conn, pg_dsn, cas, store, tmp_path,
                                                                                                token, case, grounded):
    text = ENCODED_CASES[case]
    world = await seed2(pg_conn, cas, store, tmp_path, base=text, grounded=grounded, report=text)
    await publisher(world, pg_dsn).run_once()
    assert files_of(world) == {}
    assert not await rows(pg_conn, "SELECT 1 FROM core.artifacts WHERE alias ~ '/report_(published|html|pdf)$'")
    card = await card_of(pg_conn)
    assert "Report report.write.report looked like it held a secret" in card and "bcdefgh" not in card
    assert {"service": "renderer", "reason": "secret_suspect"} in await renderer_events(pg_conn)


async def test_an_encoded_token_in_a_deviations_proposed_value_is_published_as_written(pg_conn, pg_dsn, cas, store, tmp_path, token):
    prereg = Preregistration(primary_metric="mean", locked={"k": 1})
    world = await seed2(pg_conn, cas, store, tmp_path, prereg=prereg)
    await deviation(pg_conn, world.run, field="locked.k", locked=1, proposed=ENCODED, step_id="stats.analyse", attempt=1)
    await publisher(world, pg_dsn).run_once()
    files = files_of(world)
    assert '"&amp;#x61;bcdefgh12345678"' in files["report.md"].decode("utf-8")
    assert f'"{ENCODED}"' in visible_text(files["report.html"])


async def test_an_encoded_token_in_a_link_title_only_leaves_neither_title_nor_value(pg_conn, pg_dsn, cas, store, tmp_path, token):
    world = await seed2(pg_conn, cas, store, tmp_path, base=f'## Result\nSee [x](#claim-c1 "{ENCODED}").\n')
    await publisher(world, pg_dsn).run_once()
    files = files_of(world)
    for data in (files["report.md"], files["report.html"]):
        assert b"bcdefgh12345678" not in data


# --- ruling 23 ---------------------------------------------------------------------------------------------------------------------


async def test_a_deliverable_of_kind_report_html_publishes_as_bin(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed2(pg_conn, cas, store, tmp_path, extra=(("page", "report.html", b"<p>hi</p>", "text/html"),))
    await publisher(world, pg_dsn).run_once()
    assert (run_dir(world) / "stats.analyse" / "page.bin").read_bytes() == b"<p>hi</p>"


# --- the resolved tie (pure) -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("used", "expected"), [("welch_t", set()), ("mann_whitney_u", {"method_deviation"}),
                                                ("none", {"method_not_run"})])
def test_a_resolved_tie_reads_as_its_chosen_method_at_t2(used, expected):
    tie = _tie()
    got = {r.split(":", 1)[0] for r in degradations(events=(), choices=((tie, used),), tables=TABLES, reports=(), profiled=False,
                                                    tier="T2")}
    assert got - {"method_inputs_unchecked", "method_inputs_missing"} == expected
    t1 = {r.split(":", 1)[0] for r in degradations(events=(), choices=((tie, used),), tables=TABLES, reports=(), profiled=False)}
    assert "method_tie" in t1                                                              # T1 keeps M4b's rule


def _tie():
    from ds_agents.plan.tables import parse_table, resolved
    from tests.plan.test_compiler_m5 import OWNER
    table = parse_table(
        "rule_id,design.groups,out.test,out.fallback,out.tie,out.options,why_not,source\n"
        "tie_row,1,tie,none,true,\"{welch_t,mann_whitney_u}\",why,src\ndefault,*,welch_t,none,false,*,why,src\n",
        pack="stats.test_selection", path="skills/stats.test_selection/tables/tie.csv", digest="b" * 64)
    record = choice({"design": {"groups": 1}}, table=table)
    assert record.tie and record.options[0] == "welch_t"
    return resolved(record, chosen="welch_t", decided_by="owner", rationale=OWNER)


# --- T1 (Revision 10 item 5) -------------------------------------------------------------------------------------------------------


T1_LIMITS = "\n\n## Assumptions and limitations\nUnit of analysis: each row is one customer; rows are assumed independent.\n"


async def test_t1_anchors_are_stripped_before_the_trace(pg_conn, pg_dsn, cas, store, tmp_path):
    world = await seed(pg_conn, cas, store, tmp_path, report="## Result\ng = 0.69[^g] and the count 1[^a]2." + T1_LIMITS)
    await publisher(world, pg_dsn).run_once()
    md = (run_dir(world) / "stats.analyse" / "report.md").read_text(encoding="utf-8")
    assert "[^" not in md and "0.69" in md and "1[^a]2" not in md
    assert "12" in md or "[untraced number removed]" in md
    assert not (run_dir(world) / "stats.analyse" / "report.html").exists()                      # T1 renders no HTML


async def test_t1_an_encoded_token_publishes_no_md_names_secret_suspect_and_is_not_quoted(pg_conn, pg_dsn, cas, store, tmp_path, token):
    world = await seed(pg_conn, cas, store, tmp_path, report=f"## Result\nThe key {ENCODED}." + T1_LIMITS)
    await publisher(world, pg_dsn).run_once()
    assert not (run_dir(world) / "stats.analyse" / "report.md").exists()
    card = await card_of(pg_conn)
    assert "secret_suspect:stats.analyse.report" in card and "bcdefgh" not in card
    assert {"service": "renderer", "reason": "secret_suspect"} in await renderer_events(pg_conn)


async def test_t1_the_literal_token_publishes_redacted(pg_conn, pg_dsn, cas, store, tmp_path, token):
    world = await seed(pg_conn, cas, store, tmp_path, report=f"## Result\nThe key {TOKEN}." + T1_LIMITS)
    await publisher(world, pg_dsn).run_once()
    md = (run_dir(world) / "stats.analyse" / "report.md").read_text(encoding="utf-8")
    assert "[redacted:DSA_TEST_TOKEN]" in md and TOKEN not in md
