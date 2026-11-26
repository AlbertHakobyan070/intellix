"""M5-3's compiler rules (docs/contracts/M5a.md sections 4.2 and 9.1, as amended by Revision 16's M5-3 rulings).

The content root is tests/fixtures/cookbooks/compile, built through tests/plan/test_compiler.py's helpers, so a variant names
exactly the one thing it changes. Part 1: at T2 and T3 a compile-time tie with no recorded choice gives `NeedsChoice` once the
plan validates, its records sorted by `choice_id` (ruling 13); a recorded choice on a tie must be `tables.resolved` of the built
(or M3a-D39) record, a `replan` record may change only `selected.test`, to its row's `out.fallback`, and every rationale has its
`decided_by`'s form (9.1's amendment of M3a 4.3, ruling 5; Revision 4); `method.select` joins V015 and V016 on a T2 or T3
`tables.evaluate` step (ruling 17). T1 keeps M3a's rules. Part 2: C012 for `stat.srm`, `leak.*` and `stat.prereg_followed`
(9.2, ruling 7); C010 and C011 for an output named `claims` or `checks` (ruling 15); C013 (Revision 13 ruling 23 with S1);
at T2 and T3 the `claims` and `checks` outputs with no schema id and `critic.grounding`'s inputs and outputs (4.2, rulings 2 and
14, Revisions 6 and 7; Revision 18's M5-4 ruling 11 for a tool step with a critic);
at every tier the `prereg.deviate` grant and the gating `stat.prereg_followed` entry (rulings 1 and 7,
M5-2 ruling 20); `Pins.prompts` (ruling 16); no shipped or fixture cookbook gives C013 (ruling 19). No network, no LLM."""
from __future__ import annotations

import copy
import dataclasses
from functools import lru_cache

import pytest
from pydantic import TypeAdapter, ValidationError

from ds_agents.agents.prompts import used_prompts
from ds_agents.engine.state import Fact, lock_revision
from ds_agents.engines.schema import EngineSpec, EnginesSnapshot
from ds_agents.plan.catalogue import Catalogue, load_catalogue
from ds_agents.plan.compiler import Compiled, CompileRequest, CompileResult, NeedsAnswers, NeedsChoice, ParamQuestion
from ds_agents.plan.content import sha256_hex
from ds_agents.plan.ir import CheckSpec, MethodChoice
from ds_agents.plan.skills import CheckInfo
from ds_agents.plan.tables import evaluate_table, parse_table, resolved

from .test_compiler import (
    AB,
    DB,
    FIXTURES,
    ML,
    ROOT,
    SHA,
    SNAPSHOT,
    TS,
    ab_request,
    codes,
    compile_,
    compiled,
    db_request,
    fixture_catalogue,
    free_step,
    ids,
    make_context,
    make_request,
    plan_step,
    recorded,
    run_input,
    select,
    step_of,
    ts_request,
    variant,
)

GATE = "gate_" + "0" * 26
OWNER = f"owner:{GATE}"
LLM = "llm:method.select@" + "a" * 64
TIMEOUT = f"timeout_default:{GATE}"
SELECT = f"{DB}.select:engine.csv"


def tie_request(tier: str = "T2", **extra) -> CompileRequest:
    """db.select_engine with 500 000 rows and high latency: engine.csv's `default` row, a tie between postgres and duckdb."""
    return db_request(tier, params={"latency": "high"} | extra.pop("params", {}), **extra)


def open_tie(**extra) -> MethodChoice:
    result = compile_(tie_request(**extra))
    assert isinstance(result, NeedsChoice), result
    (tie,) = result.choices
    return tie


def olap(**extra) -> CompileRequest:
    """Two million rows at T2: rule `olap`, whose alternatives are `latency_first` and the `default` tie row."""
    return db_request("T2", rows=2_000_000, **extra)


def built_olap() -> MethodChoice:
    (choice,) = compiled(olap()).plan.choices
    assert (choice.rule_id, [a["rule_id"] for a in choice.alternatives]) == ("olap", ["latency_first", "default"])
    return choice


LATENCY_FIRST = {"rule_id": "latency_first", "selected": {"engine": "postgres", "tie": "false", "options": "*"},
                 "why_not": "latency decides", "source": "E3"}
DEFAULT_ROW = {"rule_id": "default", "why_not": "the shape is unknown: the owner picks", "source": "-", "tie": True,
               "options": ("postgres", "duckdb")}


# --- 9.1: NeedsChoice after validation (ruling 13) ---------------------------------------------------------------------------


def test_a_t2_or_t3_compile_time_tie_needs_a_choice_and_a_t1_tie_compiles_with_the_tie():
    result = compile_(tie_request())
    assert isinstance(result, NeedsChoice) and result.model_dump(mode="json")["status"] == "needs_choice"
    (tie,) = result.choices
    assert (tie.choice_id, tie.rule_id, tie.tie, tie.decided_by, tie.chosen) == (SELECT, "default", True, "table", None)
    assert tie.selected == {"engine": "tie", "tie": "true", "options": "{postgres,duckdb}"}
    assert tie.options == ("postgres", "duckdb")
    t3 = compile_(tie_request("T3"))
    assert isinstance(t3, NeedsChoice) and t3.choices == result.choices
    t1 = compiled(tie_request("T1"))
    assert t1.plan.choices == (tie,)                                       # kept in the plan as built
    assert plan_step(t1.plan, f"{DB}.select").args["choice_id"] == SELECT


def test_needs_choice_is_a_compile_result_member_with_at_least_one_choice():
    result = compile_(tie_request())
    adapter = TypeAdapter(CompileResult)
    assert adapter.validate_json(adapter.dump_json(result)) == result
    with pytest.raises(ValidationError):
        NeedsChoice(choices=())


@pytest.mark.parametrize("decided_by, rationale", [("llm", LLM), ("owner", OWNER), ("timeout_default", TIMEOUT)])
def test_a_recompile_with_a_resolved_choice_compiles_three_times_to_one_digest(decided_by, rationale):
    pick = resolved(open_tie(), chosen="duckdb", decided_by=decided_by, rationale=rationale)
    results = [compiled(tie_request(choices=(pick,))) for _ in range(3)]
    assert len({r.digest for r in results}) == 1
    assert results[0].plan.choices == (pick,)
    assert pick.selected["engine"] == pick.chosen == "duckdb"             # a lock over selected.<k> reads the chosen method
    assert plan_step(results[0].plan, f"{DB}.select").args["choice_id"] == SELECT


def test_validation_comes_before_the_choice(monkeypatch):
    from ds_agents import llm
    monkeypatch.setattr(llm, "driver_for", lambda *a, **k: pytest.fail("the compiler made a model call"))
    ghost = variant(DB, lambda d: step_of(d, "adr")["acceptance"][0].update(check="cmp.ghost"))
    assert codes(compile_(tie_request(), ghost)) == ["V009"]                # no NeedsChoice for a plan that would be refused
    tie = open_tie()
    pick = resolved(tie, chosen="postgres", decided_by="owner", rationale=OWNER)
    assert compiled(tie_request(choices=(pick,))).plan.choices == (pick,)


def test_two_compile_time_ties_come_back_sorted_by_choice_id_and_are_resolved_one_at_a_time():
    def edit(d):
        extra = copy.deepcopy(step_of(d, "select"))
        extra.update(id="aselect", depends_on=["select"])
        extra["outputs"][0]["name"] = "db_choice2"
        d["steps"].insert(1, extra)
    catalogue = variant(DB, edit)
    assert ids(compiled(tie_request("T1"), catalogue=catalogue).plan)[:2] == [f"{DB}.select", f"{DB}.aselect"]
    result = compile_(tie_request(), catalogue)
    assert isinstance(result, NeedsChoice)
    assert [c.choice_id for c in result.choices] == [f"{DB}.aselect:engine.csv", SELECT]
    first = resolved(result.choices[0], chosen="duckdb", decided_by="owner", rationale=OWNER)
    again = compile_(tie_request(choices=(first,)), catalogue)
    assert isinstance(again, NeedsChoice) and [c.choice_id for c in again.choices] == [SELECT]
    both = (first, resolved(again.choices[0], chosen="postgres", decided_by="owner", rationale=OWNER))
    assert compiled(tie_request(choices=both), catalogue=catalogue).plan.choices == both


# --- 9.1's amendment of M3a 4.3 (ruling 5; Revision 4) ---------------------------------------------------------------------


def test_t2_an_owners_rule_override_with_a_gate_rationale_compiles():
    override = recorded(built_olap(), decided_by="owner", rule_or_rationale=OWNER, **LATENCY_FIRST)
    assert compiled(olap(choices=(override,))).plan.choices == (override,)


def test_t2_a_d39_pick_of_the_tie_row_compiles_in_resolved_form_only():
    good = recorded(built_olap(), decided_by="owner", chosen="duckdb", rule_or_rationale=OWNER,
                    selected={"engine": "duckdb", "tie": "true", "options": "{postgres,duckdb}"}, **DEFAULT_ROW)
    (choice,) = compiled(olap(choices=(good,))).plan.choices
    assert choice == good and choice.selected["engine"] == choice.chosen == "duckdb"
    still_tie = recorded(good, selected={"engine": "tie", "tie": "true", "options": "{postgres,duckdb}"})
    result = compile_(olap(choices=(still_tie,)))
    assert codes(result) == ["C007"] and "selected" in result.violations[0].message


@pytest.mark.parametrize("change", [
    {"rule_or_rationale": "the owner prefers duckdb"},                   # not owner:<gate id>
    {"rule_or_rationale": "owner:123456789"},                            # an owner's user id, not a gate id
    {"chosen": "mysql"},                                                 # not one of the options
    {"decided_by": "llm"},                                               # an owner's rationale under llm
    {"decided_by": "replan"},                                            # a replan picks no option
])
def test_t2_a_pick_that_resolved_refuses_is_c007_and_raises_nothing(change):
    pick = resolved(open_tie(), chosen="duckdb", decided_by="owner", rationale=OWNER)
    assert codes(compile_(tie_request(choices=(recorded(pick, **change),)))) == ["C007"]


def test_t2_a_tie_row_with_no_output_valued_tie_cannot_be_resolved():
    base = fixture_catalogue()
    table = base.tables["engine.csv"]
    rows = tuple({**r, "out.engine": "postgres"} if r["rule_id"] == "default" else r for r in table.rows)
    plain = dataclasses.replace(base, tables={**base.tables, "engine.csv": table.model_copy(update={"rows": rows})})
    result = compile_(tie_request(), plain)
    assert isinstance(result, NeedsChoice)
    pick = recorded(result.choices[0], decided_by="owner", chosen="duckdb", rule_or_rationale=OWNER)
    assert codes(compile_(tie_request(choices=(pick,)), plain)) == ["C007"]


@pytest.mark.parametrize("decided_by, rationale", [
    ("llm", LLM), ("timeout_default", TIMEOUT),
    ("llm", OWNER), ("timeout_default", OWNER),                          # passes the owner form: only ruling 5's branch refuses
])
def test_t2_an_llm_or_timeout_default_record_without_chosen_is_c007(decided_by, rationale):
    built = built_olap()
    assert codes(compile_(olap(choices=(recorded(built, decided_by=decided_by, rule_or_rationale=rationale),)))) == ["C007"]
    override = recorded(built, decided_by=decided_by, rule_or_rationale=rationale, **LATENCY_FIRST)
    assert codes(compile_(olap(choices=(override,)))) == ["C007"]


@pytest.mark.parametrize("rationale", ["latency matters more", "owner:123456789", "owner:" + GATE + " please", LLM])
def test_t2_an_owners_rule_override_needs_a_gate_rationale(rationale):
    override = recorded(built_olap(), decided_by="owner", rule_or_rationale=rationale, **LATENCY_FIRST)
    assert codes(compile_(olap(choices=(override,)))) == ["C007"]


def olap3(**extra) -> CompileRequest:
    """`olap` one tier up: ruling 5 amends M3a 4.3 at T2 and T3."""
    return db_request("T3", rows=2_000_000, **extra)


@pytest.mark.parametrize("decided_by, rationale", [
    ("llm", LLM), ("timeout_default", TIMEOUT), ("llm", OWNER), ("timeout_default", OWNER)])
def test_t3_an_llm_or_timeout_default_record_without_chosen_is_c007(decided_by, rationale):
    (built,) = compiled(olap3()).plan.choices
    assert codes(compile_(olap3(choices=(recorded(built, decided_by=decided_by, rule_or_rationale=rationale),)))) == ["C007"]
    override = recorded(built, decided_by=decided_by, rule_or_rationale=rationale, **LATENCY_FIRST)
    assert codes(compile_(olap3(choices=(override,)))) == ["C007"]


def test_t3_a_resolved_pick_compiles_and_an_m3a_pick_with_the_owners_user_id_is_c007():
    tie = open_tie(tier="T3")
    pick = resolved(tie, chosen="duckdb", decided_by="owner", rationale=OWNER)
    assert compiled(tie_request("T3", choices=(pick,))).plan.choices == (pick,)
    m3a = recorded(tie, decided_by="owner", chosen="duckdb", rule_or_rationale="owner:123456789")
    assert codes(compile_(tie_request("T3", choices=(m3a,)))) == ["C007"]


FALLBACK = ("rule_id,task.rows,out.test,out.fallback,out.tie,out.options,why_not,source\n"
            'small,<1000,exact_test,approx_test,false,*,"few rows: the exact test",F1\n'
            'default,*,approx_test,none,false,*,"enough rows for the approximation",F2\n')
REPLAN = f"replan:{DB}.adr:2"


def fallback_catalogue() -> Catalogue:
    """db.select_engine reading a table whose rows carry `out.test` and `out.fallback` (none of the fixture's tables does)."""
    path = "skills/cmp.core/tables/fallback.csv"
    table = parse_table(FALLBACK, pack="cmp.core", path=path, digest=sha256_hex(FALLBACK.encode("utf-8")))
    base = fixture_catalogue()
    with_table = dataclasses.replace(base, tables={**base.tables, "fallback.csv": table})
    return variant(DB, lambda d: step_of(d, "select")["args"].update(table=path), with_table)


def test_t2_a_replan_record_may_change_only_selected_test_to_its_rows_fallback():
    catalogue = fallback_catalogue()
    (built,) = compiled(db_request("T2", rows=10), catalogue=catalogue).plan.choices
    assert (built.rule_id, built.selected["test"], built.selected["fallback"]) == ("small", "exact_test", "approx_test")
    replan = recorded(built, decided_by="replan", rule_or_rationale=REPLAN, selected={**built.selected, "test": "approx_test"})
    assert compiled(db_request("T2", rows=10, choices=(replan,)), catalogue=catalogue).plan.choices == (replan,)
    for change in (
            {"selected": {**built.selected, "test": "other_test"}},                       # not the row's out.fallback
            {"selected": built.selected},                                                  # test unchanged
            {"selected": {**built.selected, "test": "approx_test", "fallback": "none"}},  # a second key changed
            {"why_not": "the exact test failed"},                                          # any other field
            {"rule_or_rationale": "the analyze step failed"},                              # free text
            {"rule_or_rationale": f"replan:{DB}.adr:0"},                                   # not a positive attempt
            {"rule_or_rationale": "replan:a." + "b" * 127 + ":2"},                         # a step id over 128 characters
    ):
        result = compile_(db_request("T2", rows=10, choices=(recorded(replan, **change),)), catalogue)
        assert codes(result) == ["C007"], change
    # the default row's fallback is `none`: no alternative, so no replan record is valid
    (other,) = compiled(db_request("T2", rows=5000), catalogue=catalogue).plan.choices
    none = recorded(other, decided_by="replan", rule_or_rationale=REPLAN, selected={**other.selected, "test": "none"})
    assert codes(compile_(db_request("T2", rows=5000, choices=(none,)), catalogue)) == ["C007"]
    # T1 keeps M3a's rule: the changed selected is C007 (T1 has no replanner yet)
    assert codes(compile_(db_request("T1", rows=10, choices=(replan,)), catalogue)) == ["C007"]


def test_t1_keeps_m3a_rule_a_pick_leaves_selected_as_built():
    tie = open_tie()
    m3a = recorded(tie, decided_by="owner", chosen="duckdb", rule_or_rationale="the owner prefers duckdb")
    (choice,) = compiled(tie_request("T1", choices=(m3a,))).plan.choices
    assert choice == m3a and choice.selected["engine"] == "tie"
    pick = resolved(tie, chosen="duckdb", decided_by="owner", rationale=OWNER)
    assert codes(compile_(tie_request("T1", choices=(pick,)))) == ["C007"]     # T1 compares selected with the built record
    assert codes(compile_(tie_request(choices=(m3a,)))) == ["C007"]            # and T2 refuses M3a's form


def test_the_request_takes_prompt_digests_by_name_and_defaults_to_empty():
    assert CompileRequest.model_fields["prompts"].default == {}
    assert tie_request(prompts={"protocol": SHA}).prompts == {"protocol": SHA}
    with pytest.raises(ValidationError):
        tie_request(prompts={"protocol": "not a digest"})


# --- V015 and V016 see method.select on a T2 or T3 table step (ruling 17) --------------------------------------------------


def method_select_on(provider: str, model: str = "m") -> EnginesSnapshot:
    binding = SNAPSHOT.roles["method.select"].model_copy(update={"primary": EngineSpec(provider=provider, model=model)})
    return SNAPSHOT.model_copy(update={"roles": {**SNAPSHOT.roles, "method.select": binding}})


def test_v015_and_v016_see_method_select_on_a_t2_table_step():
    # the ADR step is the data engineer's, so the table step is the only step whose roles can hold method.select
    catalogue = variant(DB, lambda d: step_of(d, "adr").update(agent="data_engineer"))
    cloud = method_select_on("nas")
    found = compile_(db_request("T2", data_policy="local_only", engines=cloud), catalogue)
    assert [(v.code, v.step, v.message) for v in found.violations] == [
        ("V015", f"{DB}.select", "no local engine for role method.select")]
    assert isinstance(compile_(db_request("T1", data_policy="local_only", engines=cloud), catalogue), Compiled)
    assert isinstance(compile_(db_request("T2", engines=cloud), catalogue), Compiled)
    fable = method_select_on("lm", "claude-fable-5")
    kept = compile_(db_request("T2", engines=fable), catalogue, make_context(no_retention=True))
    assert [(v.code, v.step) for v in kept.violations] == [("V016", f"{DB}.select")]
    assert isinstance(compile_(db_request("T1", engines=fable), catalogue, make_context(no_retention=True)), Compiled)


# === part 2 ==================================================================================================================

D8 = "must gate (CONSENSUS D8: SRM and leakage flags gate at any tier)"
LOCKED = "stat.prereg_followed must gate (the pre-registration is locked)"
SUMMARY = {"name": "summary", "kind": "result.json"}
PLATFORM_ENTRY = CheckSpec(id="stat.prereg_followed", args={}, on_fail="gate")
RUNTIME = ("claims", "checks")


def triples(result) -> list[tuple]:
    assert not isinstance(result, Compiled | NeedsAnswers | NeedsChoice), result
    return [(v.code, v.step, v.message) for v in result.violations]


def authored(entry: dict, catalogue: Catalogue | None = None) -> Catalogue:
    """db.select_engine whose `adr` (its one analyst step) also authors the acceptance entry `entry`."""
    return variant(DB, lambda d: step_of(d, "adr")["acceptance"].append(entry), catalogue)


def prereg_db(*outputs: dict) -> Catalogue:
    """db.select_engine with a confirmatory pre-registration, so `adr`, its one analyst step, is the lock step at every tier;
    `outputs` are added to `adr`'s own `adr` (report.md)."""
    def edit(d):
        d["preregistration"] = {"confirmatory_when": "true", "primary_metric": "rows"}
        step_of(d, "adr")["outputs"].extend(outputs)
    return variant(DB, edit)


def with_checks(catalogue: Catalogue, *check_ids: str) -> Catalogue:
    """`catalogue` that also knows `check_ids` (cmp.core, no defaults): the compile fixture holds no stat.* or leak.* check."""
    return dataclasses.replace(catalogue, checks={**catalogue.checks, **{i: CheckInfo(id=i, pack="cmp.core") for i in check_ids}})


def flags(plan, step_id: str) -> tuple[bool, bool, bool]:
    """(confirmatory, holds the prereg.deviate grant, holds a stat.prereg_followed entry)."""
    step = plan_step(plan, step_id)
    return (step.confirmatory, any(g.name == "prereg.deviate" for g in step.tools),
            any(c.id == "stat.prereg_followed" for c in step.checks))


# --- 9.2 C012 at every tier, for cookbook and free steps (ruling 7) ---------------------------------------------------------


@pytest.mark.parametrize("tier", ["T1", "T2"])
@pytest.mark.parametrize("entry", [
    {"check": "stat.srm", "on_fail": "warn"},
    {"check": "leak.temporal_split", "on_fail": "abort"},
    {"check": "stat.srm", "on_fail": "gate", "blocking": False},       # M3a 4.4: blocking false makes it a warning
    {"check": "leak.split_disjoint"},                                   # no on_fail and no default: retry
], ids=["srm_warn", "temporal_abort", "srm_not_blocking", "leak_retry"])
def test_c012_an_srm_or_leakage_check_that_does_not_gate(tier, entry):
    assert triples(compile_(db_request(tier), authored(entry))) == [("C012", f"{DB}.adr", f"{DB}.adr: {entry['check']} {D8}")]


@pytest.mark.parametrize("tier", ["T1", "T2"])
def test_srm_and_leakage_checks_that_gate_compile_with_no_c012(tier):
    catalogue = with_checks(fixture_catalogue(), "stat.srm", "leak.temporal_split")
    for check in ("stat.srm", "leak.temporal_split"):
        catalogue = authored({"check": check, "on_fail": "gate"}, catalogue)
    adr = plan_step(compiled(db_request(tier), catalogue=catalogue).plan, f"{DB}.adr")
    assert [(c.id, c.on_fail) for c in adr.checks] == [
        ("cmp.soft", "warn"), ("stat.srm", "gate"), ("leak.temporal_split", "gate")]


@pytest.mark.parametrize("tier", ["T1", "T2"])
@pytest.mark.parametrize("entry", [
    {"check": "stat.prereg_followed", "on_fail": "warn"},
    {"check": "stat.prereg_followed", "on_fail": "gate", "blocking": False},
], ids=["warn", "not_blocking"])
def test_c012_an_authored_prereg_check_that_does_not_gate(tier, entry):
    result = compile_(db_request(tier), authored(entry, prereg_db(SUMMARY)))
    assert triples(result) == [("C012", f"{DB}.adr", f"{DB}.adr: {LOCKED}")]


@pytest.mark.parametrize("tier", ["T1", "T2"])
def test_an_authored_gating_prereg_check_compiles_and_is_not_appended_again(tier):
    first = variant(DB, lambda d: step_of(d, "adr")["acceptance"].insert(0, {"check": "stat.prereg_followed", "on_fail": "gate"}),
                    prereg_db(SUMMARY))
    adr = plan_step(compiled(db_request(tier), catalogue=first).plan, f"{DB}.adr")
    assert [(c.id, c.on_fail) for c in adr.checks] == [("stat.prereg_followed", "gate"), ("cmp.soft", "warn")]


@pytest.mark.parametrize("tier", ["T1", "T2"])
def test_an_authored_prereg_check_its_own_when_drops_leaves_the_platform_entry_last(tier):
    dropped = {"check": "stat.prereg_followed", "on_fail": "gate", "args": {"authored": True}, "when": "params.rows > 99999999"}
    adr = plan_step(compiled(db_request(tier), catalogue=authored(dropped, prereg_db(SUMMARY))).plan, f"{DB}.adr")
    assert [c.id for c in adr.checks] == ["cmp.soft", "stat.prereg_followed"] and adr.checks[-1] == PLATFORM_ENTRY


@pytest.mark.parametrize("tier", ["T1", "T2"])
@pytest.mark.parametrize("check, message", [("stat.prereg_followed", LOCKED), ("stat.srm", f"stat.srm {D8}")])
def test_c012_holds_for_a_free_step(tier, check, message):
    step = free_step(depends_on=[f"{DB}.adr"], outputs=[SUMMARY], acceptance=[{"check": check, "on_fail": "warn"}])
    result = compile_(make_request(select((DB, {"rows": 10}), tier=tier, free=(step,))), prereg_db(SUMMARY))
    assert triples(result) == [("C012", "free.extra", f"free.extra: {message}")]


# --- the prereg.deviate grant and the stat.prereg_followed entry at every tier (rulings 1 and 7; M5-2 ruling 20) -------------


@pytest.mark.parametrize("tier", ["T1", "T2"])
def test_a_confirmatory_analyst_step_gets_the_grant_and_the_gating_prereg_check_last(tier):
    plan = compiled(db_request(tier), catalogue=prereg_db(SUMMARY)).plan
    adr = plan_step(plan, f"{DB}.adr")
    assert adr.confirmatory and adr.requires_lock
    assert [(g.name, g.level) for g in adr.tools if g.name == "prereg.deviate"] == [("prereg.deviate", "L0")]
    assert [g.name for g in adr.tools] == sorted(g.name for g in adr.tools)
    assert adr.checks[-1] == PLATFORM_ENTRY and [c.id for c in adr.checks].count("stat.prereg_followed") == 1


def test_a_confirmatory_free_analyst_step_with_a_result_gets_both_and_a_reporter_or_an_unlocked_step_neither():
    step = free_step(depends_on=[f"{DB}.adr"], outputs=[SUMMARY])
    plan = compiled(make_request(select((DB, {"rows": 10}), tier="T2", free=(step,))), catalogue=prereg_db(SUMMARY)).plan
    assert flags(plan, "free.extra") == (True, True, True) and plan_step(plan, "free.extra").checks[-1] == PLATFORM_ENTRY
    ab = compiled(ab_request()).plan
    assert flags(ab, f"{AB}.analyze") == (True, True, True)
    assert flags(ab, f"{AB}.memo") == (True, False, False)               # a reporter step: neither
    assert flags(ab, "critic.grounding") == (True, False, False)         # the critic: neither
    assert flags(ab, f"{AB}.srm") == (False, False, False)               # above the lock: not confirmatory


def test_a_confirmatory_analyst_step_with_no_result_of_its_own_gets_the_grant_only():
    # M5-2 ruling 20: `claims` and `checks` never count as a result.json output
    plan = compiled(db_request("T2"), catalogue=prereg_db({"name": "figure", "kind": "figure.png"})).plan
    adr = plan_step(plan, f"{DB}.adr")
    assert sorted(o.name for o in adr.outputs) == ["adr", "checks", "claims", "figure"]
    assert flags(plan, f"{DB}.adr") == (True, True, False)
    ml = compiled(make_request(select((ML, {"target": "y"})), inputs=(run_input(),))).plan
    assert flags(ml, f"{ML}.fit") == (True, True, False)                 # the lock step outputs a table.parquet only
    assert flags(ml, f"{ML}.evaluate") == (True, True, True)


def test_shipped_hypothesis_test_compiles_at_t1_and_is_v009_on_a_catalogue_without_the_platform_ids():
    # ruling 1: the entry is never conditional on the catalogue knowing the id
    catalogue = real_catalogue()
    plan = compiled(hypothesis_request(), catalogue=catalogue).plan
    analyze = plan_step(plan, "stats.hypothesis_test.analyze")
    assert (analyze.checks[-1].id, analyze.checks[-1].on_fail) == ("stat.prereg_followed", "gate")
    assert any(g.name == "prereg.deviate" for g in analyze.tools)
    bare = dataclasses.replace(catalogue, checks={k: v for k, v in catalogue.checks.items() if v.pack != "platform"})
    found = triples(compile_(hypothesis_request(), bare))
    assert {code for code, _, _ in found} == {"V009"}
    assert ("V009", "stats.hypothesis_test.analyze", "check stat.prereg_followed is not in the catalogue") in found


# --- C010 and C011: outputs only the runtime writes (ruling 15) -------------------------------------------------------------


@pytest.mark.parametrize("tier", ["T1", "T2"])
@pytest.mark.parametrize("name", RUNTIME)
def test_a_cookbook_output_named_claims_or_checks_is_c010_at_every_tier(tier, name):
    catalogue = variant(DB, lambda d: step_of(d, "adr")["outputs"].append({"name": name, "kind": "result.json"}))
    found = triples(compile_(db_request(tier), catalogue))
    assert [(code, step) for code, step, _ in found] == [("C010", f"{DB}.adr")] and name in found[0][2]


@pytest.mark.parametrize("name", RUNTIME)
def test_a_free_step_output_named_claims_or_checks_is_c011(name):
    step = free_step(outputs=[{"name": name, "kind": "result.json"}])
    found = triples(compile_(make_request(select((DB, {"rows": 10}), tier="T2", free=(step,)))))
    assert [(code, step) for code, step, _ in found] == [("C011", "free.extra")] and name in found[0][2]


# --- 4.2 at T2 and T3: claims, checks and critic.grounding (rulings 2 and 14; Revisions 6 and 7) ----------------------------


@pytest.mark.parametrize("tier", ["T2", "T3"])
def test_t2_and_t3_add_claims_and_checks_with_no_schema_id_and_t1_adds_none(tier):
    plan = compiled(ab_request(tier=tier)).plan
    added = {s.id: [o.name for o in s.outputs if o.name in RUNTIME] for s in plan.steps}
    assert added == {f"{AB}.profile": ["checks"], f"{AB}.srm": ["checks", "claims"], f"{AB}.select": [],
                     f"{AB}.analyze": ["checks", "claims"], f"{AB}.memo": ["checks", "claims"], "critic.grounding": []}
    shapes = {(o.kind, o.schema_id, o.optional, o.deliverable) for s in plan.steps for o in s.outputs if o.name in RUNTIME}
    assert shapes == {("result.json", None, True, False)}              # ruling 2: the runtime builds them; no V010
    ml = compiled(make_request(select((ML, {"target": "y"}), tier=tier), inputs=(run_input(),))).plan
    assert [o.name for o in plan_step(ml, f"{ML}.tune").outputs if o.name in RUNTIME] == ["checks", "claims"]   # a map step
    ts = compiled(make_request(select((TS, {"use_argus": True}), tier=tier), inputs=(run_input("series"),))).plan
    assert [o.name for o in plan_step(ts, f"{TS}.research").outputs] == ["evidence_refs"]                               # knowledge
    for t1 in (compiled(db_request("T1")).plan, compiled(db_request("T1"), catalogue=prereg_db(SUMMARY)).plan):
        assert not any(o.name in RUNTIME for s in t1.steps for o in s.outputs) and "critic.grounding" not in ids(t1)


def tool_critic(cid: str = AB) -> Catalogue:
    """Cookbook `cid` whose tool step `select` (no acceptance checks) also holds stats.ab_test's `check: critic` entry. Built with
    `model_copy`: `StepSpec` refuses a critic on a tool step (L004), so no loaded cookbook holds one yet (Revision 18, M5-4
    ruling 11: "no shipped cookbook has a tool step with a critic")."""
    catalogue = fixture_catalogue()
    loaded = catalogue.cookbooks[cid]
    steps = {s.id: s for s in loaded.spec.steps}
    critic = next(a for s in catalogue.cookbooks[AB].spec.steps for a in s.acceptance if a.check == "critic")
    assert steps["select"].kind == "tool" and not steps["select"].acceptance
    steps["select"] = steps["select"].model_copy(update={"acceptance": (critic,)})
    spec = loaded.spec.model_copy(update={"steps": tuple(steps.values())})
    return dataclasses.replace(catalogue, cookbooks={**catalogue.cookbooks, cid: loaded.model_copy(update={"spec": spec})})


@pytest.mark.parametrize("tier", ["T2", "T3"])
def test_a_tool_step_with_a_critic_and_no_acceptance_checks_gets_the_checks_output(tier):
    # Revision 18, M5-4 ruling 11 (amends 4.2's tool-step clause): "acceptance checks or a critic"
    results = [compiled(ab_request(tier=tier), catalogue=tool_critic()) for _ in range(3)]
    assert len({r.digest for r in results}) == 1
    plan, base = results[0].plan, compiled(ab_request(tier=tier)).plan
    select = plan_step(plan, f"{AB}.select")
    assert (select.kind, select.checks) == ("tool", ()) and select.critic == plan_step(plan, f"{AB}.analyze").critic
    assert [(o.name, o.kind, o.schema_id, o.optional, o.deliverable) for o in select.outputs if o.name in RUNTIME] == [
        ("checks", "result.json", None, True, False)]                  # `checks` only: a tool step makes no claims
    # the same step with no critic keeps none, and every other step (agent-run ones and the tool step with checks) is as built
    assert [o.name for o in plan_step(base, f"{AB}.select").outputs] == ["method"]
    for step in base.steps:
        if step.id not in (f"{AB}.select", "critic.grounding"):
            assert plan_step(plan, step.id) == step
    # 4.2: `checks_<k>` for each ancestor that declares `checks`, in plan order; the new one is the only change
    sources = [i.source for i in plan_step(plan, "critic.grounding").inputs if i.name.startswith("checks_")]
    before = [i.source for i in plan_step(base, "critic.grounding").inputs if i.name.startswith("checks_")]
    assert f"{AB}.select.checks" in sources and [s for s in sources if s != f"{AB}.select.checks"] == before


def test_a_t1_tool_step_with_a_critic_gets_no_checks_output():
    plan = compiled(db_request("T1"), catalogue=tool_critic(DB)).plan
    assert plan_step(plan, f"{DB}.select").critic is not None
    assert not any(o.name in RUNTIME for s in plan.steps for o in s.outputs)


def test_v010_still_refuses_a_cookbook_output_with_an_unknown_schema():
    ghost = {"name": "x", "kind": "result.json", "schema": "ghost.v1"}
    catalogue = variant(AB, lambda d: step_of(d, "analyze")["outputs"].append(ghost))
    assert triples(compile_(ab_request(), catalogue)) == [
        ("V010", f"{AB}.analyze", "output x has schema ghost.v1, which is not in the catalogue")]


def two_reports() -> Catalogue:
    """db.select_engine at T2 with three deliverables: the tool step's `db_choice`, `adr`, and `memo2` from `aaa_memo`, which
    runs after `adr` in plan order but sorts before it by id."""
    def edit(d):
        d["produces"][0]["deliverable"] = True
        d["produces"].append({"name": "memo2", "kind": "report.md", "deliverable": True})
        d["steps"].append({"id": "aaa_memo", "kind": "agent_task", "agent": "reporter", "depends_on": ["adr"],
                           "inputs": [{"name": "adr", "from": "adr.adr"}], "outputs": [{"name": "memo2", "kind": "report.md"}],
                           "tools": ["artifact.read"], "budget": {"usd": 0.05, "tokens": 20000, "wall_s": 60, "tool_calls": 3}})
    return variant(DB, edit)


def test_grounding_numbers_claims_and_checks_in_plan_order_and_a_tool_deliverable_gets_no_claims():
    results = [compiled(db_request("T2"), catalogue=two_reports()) for _ in range(3)]
    assert len({r.digest for r in results}) == 1
    plan = results[0].plan
    assert ids(plan) == [f"{DB}.select", f"{DB}.adr", f"{DB}.aaa_memo", "critic.grounding"]
    grounding = plan_step(plan, "critic.grounding")
    assert grounding.depends_on == (f"{DB}.select", f"{DB}.adr", f"{DB}.aaa_memo")   # the deliverable producers only
    assert [(i.name, i.source, i.optional) for i in grounding.inputs] == [
        ("adr", f"{DB}.adr.adr", False), ("checks_1", f"{DB}.adr.checks", True), ("checks_2", f"{DB}.aaa_memo.checks", True),
        ("claims_1", f"{DB}.adr.claims", True), ("claims_2", f"{DB}.aaa_memo.claims", True),
        ("db_choice", f"{DB}.select.db_choice", False), ("memo2", f"{DB}.aaa_memo.memo2", False)]
    assert [(o.name, o.kind, o.schema_id, o.optional) for o in grounding.outputs] == [
        ("adr_grounded", "report.md", None, True), ("adr_verify", "result.json", None, True),
        ("grounding", "result.json", None, False), ("memo2_grounded", "report.md", None, True),
        ("memo2_verify", "result.json", None, True)]


def test_an_analyst_step_with_no_acceptance_and_no_critic_feeds_a_checks_input():
    # Revision 6: TS's diagnostics has neither, and is an ancestor of the deliverable producers
    grounding = plan_step(compiled(ts_request()).plan, "critic.grounding")
    assert ("checks_1", f"{TS}.diagnostics.checks") in [(i.name, i.source) for i in grounding.inputs]


def test_grounding_has_no_runtime_output_no_input_of_its_own_and_ignores_a_free_side_branch():
    # Revision 7: a free analyst step that feeds no deliverable compiles (no V003) and gets no checks_<k> on critic.grounding
    plan = compiled(make_request(select((DB, {"rows": 10}), tier="T2", free=(free_step(),)))).plan
    assert [o.name for o in plan_step(plan, "free.extra").outputs] == ["checks", "claims"]
    grounding = plan_step(plan, "critic.grounding")
    assert grounding.depends_on == (f"{DB}.adr",)
    assert [(i.name, i.source) for i in grounding.inputs] == [
        ("adr", f"{DB}.adr.adr"), ("checks_1", f"{DB}.adr.checks"), ("claims_1", f"{DB}.adr.claims")]
    assert not set(RUNTIME) & {o.name for o in grounding.outputs}
    assert not any(i.source.startswith("critic.grounding.") for i in grounding.inputs)


# --- Pins.prompts (ruling 16) ----------------------------------------------------------------------------------------------


def test_pins_prompts_are_the_used_prompt_names_the_request_holds_and_empty_without():
    digests = {"protocol": "1" * 64, "charter:analyst": "2" * 64, "critic:grounding": "3" * 64, "charter:planner": "4" * 64}
    plan = compiled(ab_request(prompts=digests)).plan
    used = used_prompts(plan)
    assert used == ("charter:analyst", "charter:reporter", "critic:grounding", "critic:results", "desk:analyst.statistics",
                    "protocol")
    assert plan.pins.prompts == tuple((n, digests[n]) for n in used if n in digests) == (
        ("charter:analyst", "2" * 64), ("critic:grounding", "3" * 64), ("protocol", "1" * 64))
    bare = compiled(ab_request())
    assert bare.plan.pins.prompts == () and compiled(ab_request(prompts={})).digest == bare.digest


# --- C013: a decision table reads only $params, $profile and literals (Revision 13 ruling 23 with S1) ------------------------


NOTE = {"id": "note", "kind": "agent_task", "agent": "analyst", "outputs": [{"name": "note", "kind": "result.json"}],
        "tools": ["artifact.write"], "budget": {"usd": 0.01, "tokens": 1000, "wall_s": 10, "tool_calls": 1}}


def c013(step: str, read: str) -> tuple[str, str, str]:
    return ("C013", step, f"{step}: a decision table reads {read}; only $params and $profile may feed one (ADR-0015 residual 6)")


def db_table_reads(value: object) -> Catalogue:
    """db.select_engine whose table step also reads `value`; an agent step `note` (no link to the table step) is there to read."""
    def edit(d):
        d["steps"].insert(0, copy.deepcopy(NOTE))
        step_of(d, "select")["args"]["inputs"]["task"]["extra"] = value
    return variant(DB, edit)


@pytest.mark.parametrize("tier", ["T1", "T2"])
@pytest.mark.parametrize("value, read", [
    ("$steps.note.note.x", f"$steps.{DB}.note.note.x"), ("$inputs.d", "$inputs.d"), ("$run.r", "$run.r"),
    ("$prereg.alpha", "$prereg.alpha"), ("$project.x", "$project.x")], ids=["steps", "inputs", "run", "prereg", "project"])
def test_c013_a_table_input_that_is_no_params_or_profile_reference(tier, value, read):
    assert triples(compile_(db_request(tier), db_table_reads(value))) == [c013(f"{DB}.select", read)]


def string_latency(d: dict) -> None:
    d["params"]["latency"].pop("values")
    d["params"]["latency"]["type"] = "string"


@pytest.mark.parametrize("value", ["$steps.a.b", "x $steps.a.b"])
def test_c013_a_string_param_holding_a_reference_bound_into_a_table(value):
    result = compile_(db_request(params={"latency": value}), variant(DB, string_latency))
    assert triples(result) == [c013(f"{DB}.select", "$steps.a.b")]


PROFILE_FORM = f"$steps.{TS}.profile.profile.n_rows"                     # what `$profile.n_rows` compiles to


@pytest.mark.parametrize("kind, value", [("string", PROFILE_FORM), ("json", {"rows": PROFILE_FORM})])
def test_c013_a_param_holding_the_compiled_profile_form(kind, value):
    # S1: the exemption needs an authored `$profile` reference, never a `$params` value of the same shape
    def edit(d):
        d["params"]["probe"] = {"type": kind, "default": None}
        step_of(d, "pick")["args"]["inputs"]["season"]["probe"] = "$params.probe"
    result = compile_(ts_request(params={"probe": value}), variant(TS, edit))
    assert triples(result) == [c013(f"{TS}.pick", PROFILE_FORM)]


@pytest.mark.parametrize("path", ["arms", "arms.counts", "arms.counts.control"])
def test_c013_a_table_may_not_read_the_arm_labels(path):
    catalogue = variant(AB, lambda d: step_of(d, "select")["args"]["inputs"]["design"].update(arms=f"$profile.{path}"))
    message = f"{AB}.select: a decision table reads {path}; arm labels may not feed one (ADR-0015 residual 6)"
    assert triples(compile_(ab_request(), catalogue)) == [("C013", f"{AB}.select", message)]


def test_c013_a_profile_read_with_no_profiler_step():
    def edit(d):
        step = step_of(d, "profile")
        step.update(tool="data.sql_write", side_effect_max="L3")
        step["args"] = {"outcome_blind": True}
    assert triples(compile_(ab_request(), variant(AB, edit))) == [
        c013(f"{AB}.select", "$profile.arms.k"), c013(f"{AB}.select", "$profile.arms.n_min")]


def test_params_profile_literals_and_arithmetic_feed_a_table():
    plan = compiled(ab_request()).plan                                   # $profile.arms.k and $profile.arms.n_min
    inputs = plan_step(plan, f"{AB}.select").args["inputs"]
    assert (inputs["design"]["groups"], inputs["profile"]["arms"]["n_min"]) == (
        f"$steps.{AB}.profile.profile.arms.k", f"$steps.{AB}.profile.profile.arms.n_min")
    def edit(d):
        step_of(d, "pick")["args"]["inputs"]["season"].update(
            horizon="$params.horizon", window="$params.horizon * 2", shape="additive", label="every $params.freq")
    season = plan_step(compiled(ts_request(params={"freq": "W-MON"}), catalogue=variant(TS, edit)).plan,
                       f"{TS}.pick").args["inputs"]["season"]
    assert season == {"length": PROFILE_FORM, "horizon": 7, "window": 14, "shape": "additive", "label": "every W-MON"}


@lru_cache(maxsize=1)
def real_catalogue() -> Catalogue:
    return load_catalogue(ROOT)


def hypothesis_request(**extra) -> CompileRequest:
    params = {"paired": False, "layout": "long", "outcome_type": "continuous", "arm_column": "arm", "outcome_column": "y"}
    return make_request(select(("stats.hypothesis_test", params), tier="T1"), inputs=(run_input("data"),), **extra)


SAMPLE = {"string": "x", "column_ref": "x", "table_ref": "x", "int": 1, "float": 0.5, "bool": True, "date": "2026-01-02",
          "duration": "P1D", "json": [], "column_list": ["x"]}
TIERS = ("T1", "T2", "T3")


def sample(question: ParamQuestion):
    """An answer that passes stage 2: the default, else the first enum value, else a value of the type."""
    if question.has_default:
        return question.default
    if question.options:
        return question.options[0]
    return [SAMPLE[question.type[5:-1]]] if question.type.startswith("list[") else SAMPLE[question.type]


@pytest.mark.parametrize("root", ["shipped", "compile", "basic", "cookbook_cli"])
def test_no_shipped_or_fixture_cookbook_gives_c013(root):
    # ruling 19: only that no violation is C013 (shipped ml.tabular_classification is C012 until M5-7 rewrites its leak.* entries)
    catalogue = real_catalogue() if root == "shipped" else load_catalogue(
        FIXTURES if root == "compile" else ROOT / "tests" / "fixtures" / "cookbooks" / root)
    checked = 0
    for cid, loaded in sorted(catalogue.cookbooks.items()):
        spec = loaded.spec
        inputs = tuple(run_input(r.name, r.kind) for r in spec.requires)
        for tier in TIERS[TIERS.index(spec.tier_min):]:
            answers: dict = {}
            for _ in range(6):
                chosen = {"mode": "analyze"} if cid == "stats.ab_test" else {}     # keeps ab_test's table step
                request = make_request(select((cid, chosen), tier=tier), inputs=inputs, answers={cid: answers} if answers else {},
                                       allow_draft=True)
                result = compile_(request, catalogue)
                if not isinstance(result, NeedsAnswers):
                    break
                answers = answers | {q.param: sample(q) for q in result.questions}
            found = [v.code for v in getattr(result, "violations", ())]
            assert not isinstance(result, NeedsAnswers) and not {"C001", "C002", "C003", "C004"} & set(found), (cid, tier, result)
            assert "C013" not in found, (cid, tier, result)
            checked += 1
    assert checked >= len(catalogue.cookbooks)


def test_a_lock_over_selected_test_of_a_resolved_tie_locks_the_chosen_method():
    # 13's M5-3 row: `resolved` sets the key valued tie, so the lock's `$steps.<select>.<output>.selected.test` reads the pick
    table = real_catalogue().tables["test_selector.csv"]
    tie = MethodChoice(**evaluate_table(table, {}), choice_id=f"{AB}.select:{table.key}", inputs={}, decided_by="table")
    assert tie.tie and tie.selected["test"] == "tie"
    pick = resolved(tie, chosen="mann_whitney_u", decided_by="llm", rationale=LLM)
    plan = compiled(ab_request()).plan
    assert plan.preregistration.hypotheses[0].family == f"$steps.{AB}.select.method.selected.test"
    locked = lock_revision(plan, [Fact(step_id=f"{AB}.select", output="method", value=pick.model_dump(mode="json"))], revision=2)
    assert locked.preregistration.hypotheses[0].family == "mann_whitney_u"
