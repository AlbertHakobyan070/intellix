"""M5-2's N3: a platform check's result is byte-stable across processes (docs/contracts/M5a.md 6.4; Revision 16's N3).

Each of the 13 platform checks runs through the `CheckRunner` on fixed inputs chosen so that its result holds lists (untraced
numbers, missing headings, unresolved sources, schema errors, differing paths, noted tool results), in subprocesses with
PYTHONHASHSEED 0, 1 and 4242, run without -I and -E, on the pattern of tests/plan/test_determinism.py:86-96. The `jcs` of every
result is equal across them and equal to this process's. `schema.json` validates `hypothesis_result.v1` with
`n = {a: -1, b: -2, c: -3}`, whose extra-property errors jsonschema yields in set order."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from ds_agents.checks.models import PLATFORM_CHECK_IDS, StepClaim
from ds_agents.checks.runner import CheckRunner
from ds_agents.plan.canonical import jcs
from ds_agents.plan.catalogue import Catalogue
from ds_agents.plan.ir import CheckSpec, Claim
from ds_agents.plan.skills import load_pack
from tests.checks import test_platform_method as method
from tests.checks import test_platform_prereg as prereg
from tests.checks import test_platform_report as report
from tests.checks.support import EMPTY_CATALOGUE, Fixture, make_plan, make_step, out, selector_record
from tests.checks.test_platform_schema import SPEC, cv_record, ml

ROOT = Path(__file__).resolve().parents[2]
NOTE = "x <note>unseeded generator: use DSA_RNG</note>"


async def _result(check_id: str, fx: Fixture, args: dict | None = None, *, outputs: tuple = (), claims: tuple = (),
                  catalogue: Catalogue = EMPTY_CATALOGUE, **kw: Any) -> str:
    done = await CheckRunner(catalogue).run(CheckSpec(id=check_id, args=args or {}), ctx=fx.ctx, outputs=outputs, claims=claims,
                                            calls=None, **kw)
    return jcs(done.result.model_dump(mode="json")).decode("utf-8")


async def _results() -> dict[str, str]:
    found: dict[str, str] = {}
    fx = report.reporter()
    text = "The lift was 7319.86 and g = 0.31[^g], with 12% and 5 pp [^zz] and 0.33 in `9.99`.\n"
    found["report.numbers_traced"] = await _result("report.numbers_traced", fx, outputs=fx.written(report=text),
                                                   claims=(report.claim(fx, "g", "/g"),))
    unresolved = tuple(report.claim(fx, c, f"/{c}", problem=p) for c, p in (("p", "pointer_absent"), ("q", "unknown_artifact"),
                                                                             ("r", "bad_pointer")))
    found["report.citations_resolve"] = await _result("report.citations_resolve", fx, claims=unresolved)
    bare = tuple(StepClaim(claim=Claim(id=c, text=c, kind=k, value=1.0 if k == "number" else None), sources=())
                 for c, k in (("z", "number"), ("y", "fact"), ("x", "method")))
    found["report.claims_cited"] = await _result("report.claims_cited", fx, claims=bare)
    found["report.sections_present"] = await _result("report.sections_present", fx, {"required": ["Methods", "Result", "Zeta",
                                                                                                  "Appendix"]},
                                                     outputs=fx.written(report="## Result\nx\n"))
    found["report.limitations_present"] = await _result("report.limitations_present", fx, outputs=fx.written(report="# x\n"))
    adherence = report.reporter(prereg=report.ab_block(exploratory_allowed=False))
    found["report.prereg_adherence"] = await _result("report.prereg_adherence", adherence, outputs=adherence.written(
        report="## Exploratory B\n## Exploratory A\n## Result\nx\n"))
    adr = report.db_adr(report.graph_record())
    found["report.why_not_present"] = await _result("report.why_not_present", adr,
                                                    {"alternatives": "$steps.db.select.db_choice"},
                                                    outputs=adr.written(adr="## Alternatives considered\nnone\n"))
    pack = load_pack(ROOT / "skills" / "stats.test_selection", root=ROOT)
    schema_fx = Fixture(make_plan([make_step("ht.analyze", outputs=(out("result", "result.json"),))],
                                  skills=(("stats.test_selection", pack.digest),)), "ht.analyze")
    catalogue = Catalogue(cookbooks={}, packs={"stats.test_selection": pack}, tables={}, checks={},
                          schema_ids=frozenset(pack.schema_ids), issues=())
    found["schema.json"] = await _result("schema.json", schema_fx, {"output": "result", "schema": "hypothesis_result.v1"},
                                         outputs=schema_fx.written(result={"n": {"a": -1, "b": -2, "c": -3}}),
                                         catalogue=catalogue)
    db, tables = method.db_fixture()
    widened = method.db_record(options=["duckdb", "postgresql", "zzz"], chosen="zzz", decided_by="owner")
    found["schema.method_choice_within_options"] = await _result("schema.method_choice_within_options", db,
                                                                 outputs=db.written(db_choice=widened), catalogue=tables)
    split = ml(cv_record(time_index=True, rule="time"))
    found["schema.scheme_matches_choice"] = await _result(
        "schema.scheme_matches_choice", split, {"output": "split_spec", "choice": "$steps.ml.cv_select.cv_choice"},
        outputs=split.written(split_spec={**SPEC, "scheme": "kfold"}))
    ht = method.analysis(selector_record("cont2"), prereg=method.block())
    found["stat.method_matches_choice"] = await _result("stat.method_matches_choice", ht, method.CHOICE,
                                                        outputs=ht.written(result={"method_used": "mann_whitney_u"}))
    followed = prereg.analysis(prereg.ab_block())
    echoed = prereg.member(prereg.AB_MEMBER, guardrails=["error_rate"], multiplicity="bonferroni", zeta=1, alpha=0.2)
    found["stat.prereg_followed"] = await _result("stat.prereg_followed", followed, outputs=followed.written(result=echoed))
    tool = Fixture(make_plan([make_step("ab.analyze")]), "ab.analyze")
    noted = tuple(("sandbox.exec", tool.blobs.put(f"{NOTE} {i}")) for i in (3, 1, 2))
    found["repro.seeded"] = await _result("repro.seeded", tool, tool_results=noted)
    return found


def results() -> dict[str, str]:
    """Each platform check's result on the fixed inputs above, as its `jcs` text (the subprocesses print this)."""
    return asyncio.run(_results())


def test_every_platform_checks_result_is_byte_equal_across_hash_seeds():
    here = results()
    assert set(here) == PLATFORM_CHECK_IDS
    assert all(json.loads(v)["status"] in ("fail", "warn") for v in here.values()), here      # each result holds its lists
    assert json.loads(here["schema.json"])["details"]["count"] >= 4
    script = ("import json\nfrom tests.checks.test_check_determinism import results\n"
              "print(json.dumps(results(), sort_keys=True))\n")
    outputs = set()
    for seed in ("0", "1", "4242"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=env, capture_output=True, text=True, check=False)
        assert done.returncode == 0, done.stderr
        outputs.add(done.stdout.strip())
    assert outputs == {json.dumps(here, sort_keys=True)}
