"""M5-6b: a late-bound `choose` gate (`options_from`, M5a Revision 20 F1 to F4, B-80's platform half).

`options_from` names one of the gate step's own inputs; the compiler (C014, every tier) requires that input to be bound to a
`tables.evaluate` step's `method_choice.json` output, so the options are never an agent's text. The models refuse the field on any
other ask kind, beside static options or a default, and a gate step that has it declares exactly one `method_choice.json` output.
A static ask dumps as before (no `options_from` key), so no digest moves. No network, no LLM."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from ds_agents.plan.cookbooks import AskSpec, StepSpec
from ds_agents.plan.ir import ArtifactContract, Budget, OwnerAsk, Step

from .test_compiler import AB, DB, ab_request, codes, compile_, compiled, db_request, plan_step, variant

PICK = {"kind": "gate", "gate": {"kind": "choose", "prompt": "Which engine?", "options_from": "db_choice"},
        "outputs": [{"name": "picked", "kind": "method_choice.json", "schema": "method_choice.v1"}]}


def with_pick(source: str | None, cid: str = DB, *, extra=None, name: str = "db_choice", **gate):
    """An edit that adds the gate step `pick` reading `source` as input `name`; `extra` adds more steps first."""
    def edit(d):
        for step in extra or ():
            d["steps"].append(step)
        step = {"id": "pick", **PICK, "inputs": [{"name": name} if source is None else {"name": name, "from": source}]}
        step["gate"] = {**PICK["gate"], **gate}
        d["steps"].append(step)
    return variant(cid, edit)


@pytest.mark.parametrize("tier", ["T1", "T2"])
def test_a_late_bound_choose_ask_compiles_with_its_binding_at_t1_and_t2(tier):
    plan = compiled(db_request(tier), catalogue=with_pick("select.db_choice")).plan
    pick = plan_step(plan, f"{DB}.pick")
    assert pick.ask.options_from == "db_choice" and pick.ask.options == () and pick.ask.default is None
    assert [(i.name, i.source) for i in pick.inputs] == [("db_choice", f"{DB}.select.db_choice")]
    assert f"{DB}.select" in pick.depends_on


AGENT_RESOLVE = {"id": "resolve", "kind": "agent_task", "agent": "analyst", "desk": "statistics",
                 "outputs": [{"name": "db_choice", "kind": "method_choice.json", "schema": "method_choice.v1"}],
                 "tools": ["artifact.write"], "side_effect_max": "L1",
                 "budget": {"usd": 0.05, "tokens": 20000, "wall_s": 120, "tool_calls": 3},
                 "retry": {"max_attempts": 1, "on": ["acceptance_failed"], "fresh_context": True}, "on_exhausted": "ask_owner",
                 "eta_prior": {"p50_s": 20, "p90_s": 60}}


def one_c014(result, step: str) -> None:
    assert codes(result) == ["C014"] and result.violations[0].step == step


@pytest.mark.parametrize("tier", ["T1", "T2"])
def test_an_agent_written_method_choice_as_options_source_is_c014(tier):
    cat = with_pick("resolve.db_choice", extra=[AGENT_RESOLVE])
    one_c014(compile_(db_request(tier), cat), f"{DB}.pick")


SELECT2 = {"id": "select2", "kind": "tool", "tool": "tables.evaluate",
           "args": {"table": "skills/cmp.core/tables/engine.csv", "inputs": {"task": {"rows": "$params.rows"}}},
           "outputs": [{"name": "other", "kind": "report.md"}]}


def other_cases():
    yield "no-input", db_request("T1"), with_pick("select.db_choice", options_from="ghost")
    yield "other-kind", db_request("T1"), with_pick("select2.other", extra=[SELECT2], options_from="db_choice")


def test_any_other_source_that_is_not_a_tables_evaluate_output_is_c014():
    for label, request, cat in other_cases():
        one_c014(compile_(request, cat), f"{DB}.pick")
        assert label


@pytest.mark.parametrize("source", ["profile.profile", None])
def test_a_profiler_output_or_a_run_input_as_options_source_is_c014(source):
    name = "events" if source is None else "db_choice"
    cat = with_pick(source, AB, name=name, options_from=name)
    one_c014(compile_(ab_request(), cat), f"{AB}.pick")


def test_the_ask_rules_hold_at_load_and_in_the_ir():
    for model in (AskSpec, OwnerAsk):
        late = {"kind": "choose", "prompt": "p", "options_from": "x"}
        assert model(**late).options_from == "x"
        for bad in ({"kind": "approve", "default": "approve"}, {"kind": "question", "fields": ["f"], "default": {}},
                    {"options": ("a", "b")}, {"default": "a"}):
            with pytest.raises(ValidationError):
                model(**{**late, **bad})
    out = {"name": "picked", "kind": "method_choice.json", "schema": "method_choice.v1"}
    for contracts in ([out, {**out, "name": "again"}], [{**out, "kind": "result.json"}]):
        with pytest.raises(ValidationError):
            StepSpec(id="pick", kind="gate", gate={"kind": "choose", "prompt": "p", "options_from": "x"}, outputs=contracts)
        with pytest.raises(ValidationError):
            Step(id="x.pick", title="t", kind="gate", ask=OwnerAsk(kind="choose", prompt="p", options_from="x"), budget=Budget(),
                 outputs=tuple(ArtifactContract(name=o["name"], kind=o["kind"], schema_id=o.get("schema")) for o in contracts))
    StepSpec(id="pick", kind="gate", gate={"kind": "choose", "prompt": "p", "options_from": "x"}, outputs=[out])


def test_a_static_ask_dumps_as_before():
    dumped = OwnerAsk(kind="choose", prompt="p", options=("a", "b")).model_dump(mode="json", exclude_defaults=True)
    assert "options_from" not in dumped
