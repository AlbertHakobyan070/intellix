"""V022: a knowledge step's args, outputs and ARGUS bound (docs/contracts/M6.md section 2.3, M6-D45; section 13 W0k-b).

A `knowledge` step's `args` parse as `{sub_questions: [SubQuestion, ...], argus: "never" | "current_fact" | "allowed"}` with
1 to `MAX_SUB_QUESTIONS` unique ids; its outputs are exactly the `evidence_<id>` names, kind `evidence.json`; and its args.argus
is not looser than its origin cookbook's `knowledge.argus` (never < allowed_for_current_fact = current_fact < allowed). The
origin cookbook is the real `db.select_engine` file (its `knowledge.argus` is `allowed_for_current_fact`)."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from ds_agents.knowledge.router import MAX_SUB_QUESTIONS
from ds_agents.plan.cookbooks import KnowledgeSpec, load_cookbook
from ds_agents.plan.ir import ArtifactContract, Origin

from . import test_validator as tv

ROOT = Path(__file__).resolve().parents[2]
SELECT_ENGINE = load_cookbook(ROOT / "cookbooks" / "db" / "select_engine.md", root=ROOT)
ID40 = "q" + "x" * 39


def sub(sid: str, text: str = "which engine fits") -> dict:
    return {"id": sid, "text": text}


def evidence(*ids: str, kind: str = "evidence.json") -> tuple[ArtifactContract, ...]:
    return tuple(ArtifactContract(name=f"evidence_{i}", kind=kind) for i in ids)


def knowledge_world(args: dict, outputs: tuple[ArtifactContract, ...] | None = None, *, bound: str | None = None,
                    origin: bool = True) -> tv.World:
    w = tv.world()
    loaded = SELECT_ENGINE
    if bound is not None:
        loaded = loaded.model_copy(update={"spec": loaded.spec.model_copy(update={"knowledge": KnowledgeSpec(argus=bound)})})
    w = replace(w, catalogue=replace(w.catalogue, cookbooks={loaded.spec.id: loaded}))
    if outputs is None:
        outputs = evidence(*(q["id"] for q in args.get("sub_questions", ()) if isinstance(q, dict) and "id" in q))
    where = Origin(cookbook="db.select_engine", version=SELECT_ENGINE.spec.version, step="research") if origin else None
    return w.add(tv.step("demo.k", kind="knowledge", agent="researcher", args=args, outputs=outputs, origin=where))


def v022(w: tv.World) -> list[tuple[str | None, str]]:
    return [(v.step, v.message) for v in tv.of(w, "V022")]


def test_the_real_cookbook_bounds_argus_at_current_fact():
    assert SELECT_ENGINE.spec.knowledge.argus == "allowed_for_current_fact"


def test_a_well_formed_knowledge_step_passes():
    w = knowledge_world({"sub_questions": [sub("engines"), sub("costs")], "argus": "current_fact"})
    assert v022(w) == []
    assert v022(knowledge_world({"sub_questions": [sub("engines")]})) == []          # argus defaults to "never"


def test_steps_of_other_kinds_are_not_checked():
    assert tv.world().run() == ()


def test_evidence_name_is_valid_for_a_40_character_id():
    assert len(ID40) == 40
    assert ArtifactContract(name=f"evidence_{ID40}", kind="evidence.json").name == f"evidence_{ID40}"
    assert v022(knowledge_world({"sub_questions": [sub(ID40)]})) == []


@pytest.mark.parametrize("args", [
    {},                                                                            # no sub_questions
    {"sub_questions": []},                                                         # fewer than 1
    {"sub_questions": [sub(f"q{i}") for i in range(MAX_SUB_QUESTIONS + 1)]},       # more than MAX_SUB_QUESTIONS
    {"sub_questions": [sub("same"), sub("same")]},                                 # ids not unique
    {"sub_questions": [sub("Bad-Id")]},                                            # id is not a NAME
    {"sub_questions": [sub(ID40 + "y")]},                                          # id longer than 40
    {"sub_questions": [sub("engines", text="hi")]},                                # text shorter than 3
    {"sub_questions": [{"id": "engines"}]},                                        # no text
    {"sub_questions": "engines"},                                                  # not a list
    {"sub_questions": ["which engine"]},                                           # an item that is not a SubQuestion
    {"sub_questions": [sub("engines")], "argus": "sometimes"},                     # argus outside its three values
    {"sub_questions": [sub("engines")], "argus": "allowed_for_current_fact"},      # the cookbook's word, not the step's
    {"sub_questions": [sub("engines")], "extra": 1},                               # a key outside the two
])
def test_v022_refuses_bad_sub_questions(args):
    found = v022(knowledge_world(args, outputs=evidence("engines")))
    assert found and all(step == "demo.k" and message.startswith("args do not parse") for step, message in found)


def test_an_unparsable_only_item_gives_one_message_not_a_false_empty_list():
    found = v022(knowledge_world({"sub_questions": ["which engine"]}, outputs=()))
    assert found == [
        ("demo.k", "args do not parse: sub_questions.0: Input should be a valid dictionary or instance of SubQuestion")]
    assert v022(knowledge_world({"sub_questions": []}, outputs=())) == [
        ("demo.k", "args do not parse: sub_questions: Tuple should have at least 1 item after validation, not 0")]


@pytest.mark.parametrize("outputs", [
    evidence("engines"),                                                           # one missing
    evidence("engines", "costs", "other"),                                         # one extra
    evidence("engines", "costs", "costs"),                                         # a duplicate
    (*evidence("engines"), ArtifactContract(name="costs", kind="evidence.json")),  # not the evidence_<id> name
    (),                                                                            # none
])
def test_v022_refuses_outputs_that_are_not_exactly_the_evidence_names(outputs):
    found = v022(knowledge_world({"sub_questions": [sub("engines"), sub("costs")]}, outputs=outputs))
    assert [step for step, _ in found] == ["demo.k"]
    assert "evidence_costs, evidence_engines" in found[0][1]


def test_v022_reports_each_output_of_the_wrong_kind_once():
    found = v022(knowledge_world({"sub_questions": [sub("engines")]}, outputs=evidence("engines", kind="result.json")))
    assert found == [("demo.k", "output evidence_engines has kind result.json, not evidence.json")]


@pytest.mark.parametrize(("bound", "argus", "refused"), [
    ("allowed_for_current_fact", "allowed", True),
    ("allowed_for_current_fact", "current_fact", False),
    ("allowed_for_current_fact", "never", False),
    ("never", "current_fact", True),
    ("never", "allowed", True),
    ("never", "never", False),
    ("allowed", "allowed", False),
    ("allowed", "current_fact", False),
])
def test_v022_args_argus_is_not_looser_than_the_cookbook(bound, argus, refused):
    found = v022(knowledge_world({"sub_questions": [sub("engines")], "argus": argus}, bound=bound))
    expected = [("demo.k", f"args.argus {argus} is looser than cookbook db.select_engine's knowledge.argus {bound}")]
    assert found == (expected if refused else [])


def test_the_real_cookbook_refuses_allowed():
    found = v022(knowledge_world({"sub_questions": [sub("engines")], "argus": "allowed"}))
    assert found == [("demo.k", "args.argus allowed is looser than cookbook db.select_engine's knowledge.argus "
                                "allowed_for_current_fact")]


def test_a_step_without_an_origin_has_no_cookbook_bound():
    assert v022(knowledge_world({"sub_questions": [sub("engines")], "argus": "allowed"}, origin=False)) == []
