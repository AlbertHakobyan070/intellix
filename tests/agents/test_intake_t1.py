"""M4-7b's acceptance tests (docs/contracts/M4b.md §3.1, §3.2, §3.3 and the M4-7 row of §11): the T1 path of `agents/intake.py`.

Hermetic, no pg: `IntakeProgram(acomplete=Fake(...), t1=T1Support(...))` over a stub `StepContext` whose `questions` is scripted.
The content tree is a copy of `tests/fixtures/cookbooks/compile` with variants written by text substitution, so each case names
what it changes: `stats.hypothesis_test` (a stand-in with a required `paired` and `rows`), `stats.ab_test` made T1 (it fails C005
without an input), `db.asks_first` (asks, then fails C005 after its answers), `db.draft_one` (draft) and the fixture's T2
cookbook.
The finish transaction is run over a recording connection with `artifacts.register`, `append_event`, `open_plan_gate` and
`enqueue_tg` patched, so its order and arguments are what is asserted (its SQL is M4-7w's `pg` flow).
"""
from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from ds_agents import llm
from ds_agents.agents import intake
from ds_agents.agents.intake import (
    INTAKE_STEP,
    STEP_ID,
    IntakeProgram,
    T1Support,
    input_name,
    input_names,
    kind_for,
    match_candidates,
    rules_classification,
    t1_candidates,
    t1_catalogue_block,
)
from ds_agents.agents.prompts import prompt_digests
from ds_agents.engine import gates
from ds_agents.engine.actions import CompleteRun, FailRun
from ds_agents.engine.plan_program import PlanProgram, PlanSnapshot
from ds_agents.engine.program import AttemptRow, QuestionAnswer
from ds_agents.engine.questions import batch_id, param_ask
from ds_agents.engine.state import question_id
from ds_agents.events.models import AttemptError, OutputEntry
from ds_agents.payloads import DROP_MEDIA_TYPES
from ds_agents.plan.canonical import plan_digest
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.compiler import Compiled, CompileRequest, NeedsAnswers, ParamQuestion, compile_plan
from ds_agents.plan.ir import NAME, RUN_ALIAS, RunInput
from ds_agents.plan.selection import Classification, CookbookCandidate, PlannerSelection
from tests.agents.test_intake import Fake, StubCtx, engines, ok, snap  # noqa: F401  (engines is a fixture)
from tests.engine.support import MemoryBlobs, run_id
from tests.plan.test_compiler import CONTEXT, FIXTURES, IMAGE, SNAPSHOT

RUN = run_id(1)
HYP = "stats.hypothesis_test"
AB = "stats.ab_test"
ASKS = "db.asks_first"
DRAFT = "db.draft_one"
SHA = "c" * 64
FILE = {"ref": f"art://demo/sha256/{SHA}", "file_name": "2024 sales.csv", "media_type": "text/csv", "size_bytes": 120}


# --- the content tree -------------------------------------------------------------------------------------------------------

def build_tree(root: Path) -> Path:
    shutil.copytree(FIXTURES, root)
    cooks = root / "cookbooks"
    ab = cooks / "stats" / "ab_test.md"
    ab.write_text(ab.read_text(encoding="utf-8").replace("tier_min: T2", "tier_min: T1"), encoding="utf-8")
    base = (cooks / "db" / "select_engine.md").read_text(encoding="utf-8")
    paired = ('  paired: {type: bool, required: true, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}\n'
              "  latency:")

    def variant(cookbook_id: str, area: str, name: str, *, status: str = "stable", requires: bool = False) -> None:
        text = (base.replace("id: db.select_engine", f"id: {cookbook_id}").replace("area: db", f"area: {area}")
                .replace("status: stable", f"status: {status}").replace("  latency:", paired))
        if requires:
            text = text.replace("requires: []", "requires:\n  - {name: events, kind: dataset.tabular}")
        (cooks / area).mkdir(exist_ok=True)
        (cooks / area / f"{name}.md").write_text(text, encoding="utf-8")

    variant(HYP, "stats", "hypothesis_test")
    variant(ASKS, "db", "asks_first", requires=True)
    variant(DRAFT, "db", "draft_one", status="draft")
    return root


@pytest.fixture(scope="module")
def tree(tmp_path_factory) -> Path:
    return build_tree(tmp_path_factory.mktemp("t1") / "content")


@pytest.fixture(scope="module")
def catalogue(tree):
    cat = load_catalogue(tree)
    assert cat.issues == ()
    return cat


def support(catalogue, **kw) -> T1Support:
    return T1Support(catalogue=catalogue, policy=CONTEXT, images=lambda: {"ds-py": IMAGE}, **kw)


def classify_reply(*candidates: str, params: dict | None = None, tier: str = "T1") -> llm.LLMResult:
    body = {"tier": tier, "confidence": 0.9, "route_hints": [], "risk_flags": [],
            "cookbook_candidates": [{"id": c, "score": round(0.9 - 0.1 * n, 1)} for n, c in enumerate(candidates)],
            "params": params or {}}
    return ok(parsed=body)


# --- a stub context with scripted questions ---------------------------------------------------------------------------------

class T1Ctx(StubCtx):
    def __init__(self, run, blobs, answer=None) -> None:
        super().__init__(run, blobs)
        self.batches, self._answer = [], answer

    async def questions(self, batch):
        self.batches.append(batch)
        if self._answer is not None:
            return tuple(self._answer(batch))
        return tuple(QuestionAnswer(i.question_id, "defaulted", i.default_option, i.default_option) for i in batch.items)


def name_of(item) -> str:
    return item.text.split(":", 1)[0].rsplit(".", 1)[1]


def answers(**values):
    """Answer each item of a batch by its param name: a string is an option, anything else is a typed value."""
    def fn(batch):
        for item in batch.items:
            value = values[name_of(item)]
            yield (QuestionAnswer(item.question_id, "answered", value, value) if isinstance(value, str)
                   else QuestionAnswer(item.question_id, "answered", None, value))
    return fn


def pick(option: str):
    return lambda batch: [QuestionAnswer(i.question_id, "answered", option, option) for i in batch.items]


@pytest.fixture(autouse=True)
def _snapshot(monkeypatch):
    async def resolve(cfg, profile):
        return SNAPSHOT
    monkeypatch.setattr(intake.registry, "resolve_snapshot", resolve)
    monkeypatch.setattr(intake.registry, "current_config", lambda: None)


async def stub(fake, catalogue, *, request=None, answer=None, tier="T1", **kw):
    program = IntakeProgram(acomplete=fake, t1=support(catalogue, **kw))
    blobs = MemoryBlobs()
    first = snap(request=request or {"text": "compare the two groups", "files": [FILE]}, tier=tier)
    boot = await program.bootstrap(first, blobs)
    return program, T1Ctx(replace(first, engines_snapshot=boot.engines_snapshot, revision=boot.revision), blobs, answer)


def stored(ctx, result, name):
    out = next(o for o in result.outputs if o.name == name)
    return json.loads(ctx.blobs.blobs[out.sha256])


class Conn:
    def __init__(self) -> None:
        self.sql = []

    async def execute(self, sql, params=()):
        self.sql.append((sql, params))


class Recorder:
    """The finish transaction's writes, in order."""

    def __init__(self, monkeypatch, gate="auto") -> None:
        self.calls: list[tuple] = []
        self.conn = Conn()

        async def register(conn, **kw):
            self.calls.append(("register", kw["alias"], kw["revision"], kw["attempt"], kw["kind"], kw["media_type"]))

        async def append_event(conn, run, kind, **kw):
            self.calls.append(("event", kind, kw.get("data"), kw.get("actor")))

        async def open_plan_gate(conn, run, plan, *, tier, parent):
            self.calls.append(("gate", plan, tier, parent))
            return gate

        async def enqueue_tg(conn, card, **kw):
            self.calls.append(("card", card, kw))

        monkeypatch.setattr(intake.artifacts, "register", register)
        monkeypatch.setattr(intake, "append_event", append_event)
        monkeypatch.setattr(intake.gates, "open_plan_gate", open_plan_gate)
        monkeypatch.setattr(intake, "enqueue_tg", enqueue_tg)

    async def run(self, result, seq=7):
        await result.finish(self.conn, seq)
        return self

    def of(self, kind):
        return [c for c in self.calls if c[0] == kind]

    @property
    def plan(self):
        return self.of("gate")[0][1]


# --- pure helpers -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("file_name", "name"), [
    ("2024 sales.csv", "f_2024_sales"), ("данные.csv", "file"), ("Sales Q3 (final).XLSX", "sales_q3_final"), ("café.csv", "cafe"),
    ("__x__.csv", "x"), ("archive.tar.gz", "archive_tar"), ("noext", "noext"), (".csv", "csv"), ("-.csv", "file"),
    ("a" * 80 + ".csv", "a" * 36), ("1" * 80 + ".csv", ("f_" + "1" * 80)[:36])])
def test_input_name(file_name, name):
    import re

    got = input_name(file_name)
    assert got == name
    assert re.fullmatch(NAME, got) and len(got) <= 36
    RunInput(name=got, kind="file.blob", sha256=SHA, alias=f"art://demo/{RUN}/_run/{got}")
    assert re.fullmatch(RUN_ALIAS, f"art://demo/{RUN}/_run/{got}")


def test_input_name_numbers_the_nth_file_with_that_name_from_two():
    assert input_name("a.csv", 1) == "a" and input_name("a.csv", 2) == "a_2" and input_name("a.csv", 3) == "a_3"
    assert input_name("a" * 80, 2) == "a" * 36 + "_2"                      # cut first, then the suffix


def test_input_names_number_repeats_and_never_collide():
    assert input_names(["a.csv", "a.tsv", "b.csv", "a.xlsx"]) == ["a", "a_2", "b", "a_3"]
    got = input_names(["a_2.csv", "a.csv", "a.csv"])                         # "a_2" is taken by the first file
    assert len(set(got)) == 3 and got[0] == "a_2"


def test_kind_for_maps_the_drop_media_types():
    csv, tsv, xlsx, parquet = (DROP_MEDIA_TYPES[s] for s in (".csv", ".tsv", ".xlsx", ".parquet"))
    assert [kind_for(m) for m in (csv, tsv, xlsx)] == ["dataset.tabular"] * 3
    assert kind_for(parquet) == "table.parquet"
    for other in (DROP_MEDIA_TYPES[".json"], DROP_MEDIA_TYPES[".txt"], DROP_MEDIA_TYPES[".pdf"], "application/octet-stream", ""):
        assert kind_for(other) == "file.blob"


def test_the_t1_catalogue_block_lists_stable_t1_cookbooks_sorted_with_keywords_and_params(catalogue):
    block = t1_catalogue_block(catalogue)
    assert block == t1_catalogue_block(catalogue)                           # a pure function of the catalogue
    ids = [json.loads(line)["id"] for line in block.splitlines() if line.startswith("{")]
    assert ids == sorted(ids) and set(ids) == {ASKS, "db.select_engine", HYP, AB}
    assert DRAFT not in block and "ml.tabular_classification" not in block and "ts.forecast_univariate" not in block
    entry = next(json.loads(line) for line in block.splitlines() if line.startswith("{") and f'"{AB}"' in line)
    assert entry["keywords"] == ["a/b", "ab test"]
    by_name = {p["name"]: p for p in entry["params"]}
    assert by_name["mode"] == {"name": "mode", "type": "enum", "required": True, "default": None}
    assert by_name["metric"]["required"] is True                              # required_if counts as required
    assert by_name["alpha"] == {"name": "alpha", "type": "float", "required": False, "default": 0.05}


def test_the_block_changes_with_the_catalogue(catalogue):
    only = replace(catalogue, cookbooks={k: v for k, v in catalogue.cookbooks.items() if k == HYP})
    assert [json.loads(line)["id"] for line in t1_catalogue_block(only).splitlines() if line.startswith("{")] == [HYP]


def test_t1_candidates_keeps_the_classifications_order_and_drops_what_t1_selection_would_not_accept(catalogue):
    cls = Classification(tier="T1", confidence=0.9, cookbook_candidates=tuple(
        CookbookCandidate(id=i, score=0.5) for i in (DRAFT, "no.such_thing", "ml.tabular_classification", HYP, AB)))
    assert t1_candidates(cls, catalogue) == (HYP, AB)
    assert t1_candidates(Classification(tier="T1", confidence=1), catalogue) == ()


def test_match_candidates_scores_keyword_hits_ties_by_id_and_is_pure(catalogue):
    got = match_candidates("is the a/b ab test result real? choose a database engine", catalogue)
    assert got == match_candidates("is the a/b ab test result real? choose a database engine", catalogue)
    assert [c.id for c in got][0] == AB and AB in {c.id for c in got}
    assert all(0 < c.score <= 1 for c in got)
    assert [(-c.score, c.id) for c in got] == sorted((-c.score, c.id) for c in got)
    assert match_candidates("what is a p-value?", catalogue) == ()
    assert DRAFT not in {c.id for c in match_candidates("database engine", catalogue)}
    tied = [c.id for c in match_candidates("pick a database engine", catalogue)]
    assert tied == [ASKS, "db.select_engine", HYP]                                           # equal scores: id order


def test_rules_classification_with_a_catalogue_carries_the_candidates(catalogue):
    cls = rules_classification("run an a/b test on my csv", 0, catalogue)
    assert cls.degraded and cls.tier == "T1" and cls.cookbook_candidates[0].id == AB
    assert rules_classification("run an a/b test on my csv", 0).cookbook_candidates == ()


def test_the_intake_step_makes_answer_optional_and_adds_an_optional_selection():
    outs = {o.name: o for o in INTAKE_STEP.outputs}
    assert list(outs) == ["classification", "answer", "selection"]
    assert (outs["classification"].optional, outs["answer"].optional, outs["selection"].optional) == (False, True, True)
    assert (outs["selection"].kind, outs["selection"].schema_id) == ("spec.json", "planner_selection.v1")
    assert outs["answer"].deliverable is True


# --- classification ---------------------------------------------------------------------------------------------------------

async def test_classify_gets_the_charter_then_the_catalogue_block_and_the_candidates_are_kept(catalogue):
    fake = Fake(classify=[classify_reply(HYP, params={HYP: {"rows": 5, "paired": True}})])
    program, ctx = await stub(fake, catalogue)
    await program.run_step(ctx)
    system = fake.calls[0]["messages"][0]
    assert system["role"] == "system"
    charter = (Path(intake.__file__).parent / "charters" / "intake.md").read_text(encoding="utf-8")
    assert system["content"] == charter + "\n" + t1_catalogue_block(catalogue)
    assert fake.calls[0]["messages"][1] == {"role": "user", "content": "compare the two groups"}


async def test_the_classification_records_candidates_params_and_drops_malformed_ones(catalogue):
    reply = {"tier": "T1", "confidence": 0.8, "cookbook_candidates": [{"id": HYP, "score": 0.9}, {"id": HYP, "score": 0.1},
                                                                       {"id": "x.y", "score": 7}, "junk"],
             "params": {HYP: {"rows": 5, "paired": False}}, "missing_params": [f"{HYP}.layout"]}
    program, ctx = await stub(Fake(classify=[ok(parsed=reply)]), catalogue)
    cls = stored(ctx, await program.run_step(ctx), "classification")
    assert [c["id"] for c in cls["cookbook_candidates"]] == [HYP]
    assert cls["params"] == {HYP: {"rows": 5, "paired": False}} and cls["missing_params"] == [f"{HYP}.layout"]
    assert len(cls["signals"]["dropped"]) == 3


async def test_forced_t1_still_classifies_and_the_tier_stays_forced(catalogue):
    fake = Fake(classify=[classify_reply(HYP, params={HYP: {"rows": 5, "paired": True}, }, tier="T0")])
    program, ctx = await stub(fake, catalogue, request={"text": "x", "tier_forced": "T1"})
    result = await program.run_step(ctx)
    assert fake.roles == ["intake.classify"] and result.status == "succeeded"
    cls = stored(ctx, result, "classification")
    assert (cls["tier"], cls["forced"], cls["confidence"]) == ("T1", True, 1.0)
    assert [c["id"] for c in cls["cookbook_candidates"]] == [HYP]


async def test_forced_t0_makes_no_classify_call_even_with_t1_enabled(catalogue):
    fake = Fake()
    program, ctx = await stub(fake, catalogue, request={"text": "what is a p-value?", "tier_forced": "T0"})
    result = await program.run_step(ctx)
    assert fake.roles == ["chat.answer"] and [o.name for o in result.outputs] == ["classification", "answer"]


async def test_t0_is_unchanged_when_t1_is_enabled(catalogue):
    fake = Fake()
    program, ctx = await stub(fake, catalogue, request={"text": "what is a p-value?"}, tier="T0")
    result = await program.run_step(ctx)
    assert fake.roles == ["intake.classify", "chat.answer"] and [o.name for o in result.outputs] == ["classification", "answer"]


async def test_a_degraded_classify_uses_the_rules_and_the_catalogue_matches(catalogue):
    degraded = llm.EngineDegraded("down", role="intake.classify", attempts=[], degradation="rules_classification")
    fake = Fake(classify=[degraded])
    program, ctx = await stub(fake, catalogue, request={"text": "a/b ab test", "files": [FILE], "tier_forced": "T1"},
                              answer=pick("cancel"))
    result = await program.run_step(ctx)
    cls = stored(ctx, result, "classification")
    assert cls["degraded"] is True and cls["tier"] == "T1" and cls["cookbook_candidates"][0]["id"] == AB


async def test_a_degraded_unforced_classify_counts_files_as_attachments(catalogue):
    degraded = llm.EngineDegraded("down", role="intake.classify", attempts=[], degradation="rules_classification")
    program, ctx = await stub(Fake(classify=[degraded]), catalogue, request={"text": "look at this", "files": [FILE]},
                              answer=pick("cancel"))
    cls = stored(ctx, await program.run_step(ctx), "classification")
    assert cls["degraded"] is True and cls["tier"] == "T1" and cls["signals"]["attachments"] == 1


async def test_without_t1_support_a_t1_request_still_fails_as_in_m2b():
    program = IntakeProgram(acomplete=Fake(classify=[classify_reply(HYP)]))
    result = await program.run_step(await _t0_ctx(program))
    assert result.status == "failed" and result.error.message.startswith("tier_unavailable:T1:")


async def _t0_ctx(program):
    blobs = MemoryBlobs()
    first = snap(request={"text": "x"})
    boot = await program.bootstrap(first, blobs)
    return StubCtx(replace(first, engines_snapshot=boot.engines_snapshot, revision=boot.revision), blobs)


# --- select by compiling ----------------------------------------------------------------------------------------------------

AB_PARAMS = {"mode": "analyze", "metric": "converted", "control_arm": "control"}


async def test_the_first_candidate_that_compiles_wins_and_the_rationale_records_the_rejections(catalogue):
    fake = Fake(classify=[classify_reply(AB, HYP, params={AB: AB_PARAMS, HYP: {"rows": 5, "paired": True}})])
    program, ctx = await stub(fake, catalogue, request={"text": "compare"})
    result = await program.run_step(ctx)
    assert result.status == "succeeded" and [o.name for o in result.outputs] == ["classification", "selection"]
    assert fake.roles == ["intake.classify"]                                  # no answer is bought and no compile calls a model
    selection = PlannerSelection.model_validate(stored(ctx, result, "selection"))
    assert [c.id for c in selection.cookbooks] == [HYP] and selection.tier == "T1"
    assert f"{AB}:C005" in selection.rationale and f"t1:{HYP}" in selection.rationale
    assert ctx.batches == []                                                  # everything was given: no card


async def test_the_aliases_of_the_outputs(catalogue):
    program, ctx = await stub(Fake(classify=[classify_reply(HYP, params={HYP: {"rows": 5, "paired": True}})]), catalogue)
    result = await program.run_step(ctx)
    assert [(o.name, o.alias) for o in result.outputs] == [
        ("classification", f"art://demo/{RUN}/{STEP_ID}/classification"), ("selection", f"art://demo/{RUN}/{STEP_ID}/selection")]


async def test_a_recompile_from_the_recorded_selection_gives_the_same_digest(catalogue, monkeypatch):
    program, ctx = await stub(Fake(classify=[classify_reply(HYP)]), catalogue, answer=answers(rows=5, paired="true"))
    result = await program.run_step(ctx)
    plan = (await Recorder(monkeypatch).run(result)).plan
    selection = PlannerSelection.model_validate(stored(ctx, result, "selection"))
    assert selection.cookbooks[0].params == {"rows": 5, "paired": True}        # the answers are in the record
    again = compile_plan(CompileRequest(
        run_id=RUN, project="demo", revision=2, parent_revision=1, reason="t1", goal="compare the two groups",
        data_policy="cloud_ok", prompts=prompt_digests(Path(intake.__file__).parent / "charters"),   # M5b Revision 10 item 5
        selection=selection, inputs=plan.inputs, images={"ds-py": IMAGE}, engines=SNAPSHOT), catalogue, CONTEXT)
    assert isinstance(again, Compiled) and plan_digest(again.plan) == plan_digest(plan)


async def test_a_second_candidate_that_asks_opens_its_own_card_and_its_answers_reach_the_plan(catalogue):
    """`db.asks_first` asks `paired` and `rows`, is answered `false`, then fails C005; the stand-in asks the same names."""
    def answer(batch):
        paired = "false" if ASKS in batch.items[0].text else "true"
        yield from answers(rows=5, paired=paired)(batch)

    fake = Fake(classify=[classify_reply(ASKS, HYP)])
    program, ctx = await stub(fake, catalogue, answer=answer, request={"text": "compare"})
    result = await program.run_step(ctx)
    assert result.status == "succeeded"
    assert [b.batch_id for b in ctx.batches] == [batch_id(RUN, f"{STEP_ID}:1:t1_params:{c}") for c in (ASKS, HYP)]
    assert len({b.batch_id for b in ctx.batches}) == 2
    for batch, cookbook in zip(ctx.batches, (ASKS, HYP), strict=True):
        slot = f"{STEP_ID}:1:t1_params:{cookbook}"
        assert batch.timeout_s == 14400
        assert {i.question_id for i in batch.items} == {question_id(RUN, f"{slot}:{p}") for p in ("paired", "rows")}
    selection = PlannerSelection.model_validate(stored(ctx, result, "selection"))
    assert selection.cookbooks[0].id == HYP and selection.cookbooks[0].params["paired"] is True       # not the fixture's false
    assert f"{ASKS}:C005" in selection.rationale


async def test_the_params_item_has_its_options_and_the_not_sure_sentinel(catalogue):
    program, ctx = await stub(Fake(classify=[classify_reply(HYP)]), catalogue)
    result = await program.run_step(ctx)                                       # defaults every item: not_sure
    (batch,) = ctx.batches
    paired = next(i for i in batch.items if name_of(i) == "paired")
    assert paired.options == ("true", "false", "not_sure") and paired.default_option == "not_sure"
    assert paired.consequence == "The run stops here; nothing more is spent. Start again when you know."      # M7 §32.2
    assert paired.ask == param_ask(catalogue.cookbooks[HYP], "paired") and paired.ask.values == ("true", "false")
    rows = next(i for i in batch.items if name_of(i) == "rows")                # free text: no options to append to
    assert rows.options == () and rows.default_option == "not_sure"
    assert result.status == "failed" and result.error.message.startswith("t1_params_unanswered")


async def test_only_the_params_still_missing_are_asked(catalogue):
    program, ctx = await stub(Fake(classify=[classify_reply(HYP, params={HYP: {"paired": True}})]), catalogue)
    await program.run_step(ctx)
    (batch,) = ctx.batches
    assert [name_of(i) for i in batch.items] == ["rows"]                       # paired was given; latency has a default
    assert batch.items[0].default_option == "not_sure"


async def test_a_picked_not_sure_fails_the_attempt_before_any_recompile(catalogue):
    program, ctx = await stub(Fake(classify=[classify_reply(HYP)]), catalogue, answer=answers(rows=5, paired="not_sure"))
    result = await program.run_step(ctx)
    assert result.status == "failed" and result.outputs == () and result.error.failure == "error"
    assert result.error.message.startswith("t1_params_unanswered") and "paired" in result.error.message
    assert result.finish is not None                                           # run.classified is still recorded


async def test_a_not_sure_typed_for_a_free_text_param_fails_too(catalogue):
    program, ctx = await stub(Fake(classify=[classify_reply(HYP)]), catalogue, answer=answers(rows="not_sure", paired="true"))
    result = await program.run_step(ctx)
    assert result.status == "failed" and result.error.message.startswith("t1_params_unanswered")


async def test_a_round_that_asks_an_answered_param_again_fails_t1_params_unsettled(catalogue, monkeypatch):
    """Revision 29 ruling 1: a re-asked param is a compiler defect, refused before its card opens."""
    program, ctx = await stub(Fake(classify=[classify_reply(HYP)]), catalogue, answer=answers(rows=5, paired="true"))
    real = intake.compile_plan
    calls = []

    def compile_(request, cat, context):
        calls.append(request.answers)
        if request.answers:                                                    # the second compile asks rows again
            return NeedsAnswers(questions=(ParamQuestion(cookbook=HYP, param="rows", type="int"),))
        return real(request, cat, context)

    monkeypatch.setattr(intake, "compile_plan", compile_)
    result = await program.run_step(ctx)
    assert result.status == "failed" and result.error.message == f"t1_params_unsettled: {HYP}.rows was asked again"
    assert len(calls) == 2 and len(ctx.batches) == 1


async def test_a_defaulted_answer_with_a_real_default_is_accepted(catalogue):
    """A question with a default that the machinery defaulted at its deadline: the default is the answer."""
    def fn(batch):
        for item in batch.items:
            if name_of(item) == "rows":
                yield QuestionAnswer(item.question_id, "defaulted", "5", 5)
            else:
                yield QuestionAnswer(item.question_id, "defaulted", "true", "true")

    program, ctx = await stub(Fake(classify=[classify_reply(HYP)]), catalogue, answer=fn)
    result = await program.run_step(ctx)
    assert result.status == "succeeded"
    assert PlannerSelection.model_validate(stored(ctx, result, "selection")).cookbooks[0].params == {"rows": 5, "paired": True}


# --- t1_none ----------------------------------------------------------------------------------------------------------------

async def test_with_only_ab_test_listed_the_t1_none_card_opens_and_cancel_ends_the_attempt_without_a_selection(catalogue):
    program, ctx = await stub(Fake(classify=[classify_reply(AB, params={AB: AB_PARAMS})]), catalogue, answer=pick("cancel"),
                              none_timeout_s=3600)
    result = await program.run_step(ctx)
    (batch,) = ctx.batches
    assert batch.batch_id == batch_id(RUN, f"{STEP_ID}:1:t1_none") and batch.timeout_s == 3600
    (item,) = batch.items
    assert item.question_id == question_id(RUN, f"{STEP_ID}:1:t1_none")
    assert item.options == ("ask", "cancel") and item.default_option == "cancel"
    assert item.text.startswith("I can't do this as a quick task: ") and f"{AB}: " in item.text
    assert "Multi-step analyses (T2) arrive with M5." in item.text
    assert "C005" not in item.text and "V0" not in item.text                   # no code reaches the owner
    assert result.status == "succeeded" and [o.name for o in result.outputs] == ["classification"]
    assert result.finish is not None


async def test_the_none_card_without_any_candidate_says_so(catalogue):
    program, ctx = await stub(Fake(classify=[classify_reply()]), catalogue, answer=pick("cancel"))
    await program.run_step(ctx)
    assert ctx.batches[0].items[0].text.startswith("I can't do this as a quick task: no quick-task cookbook matches")


async def test_the_none_timeout_defaults_to_cancel(catalogue):
    program, ctx = await stub(Fake(classify=[classify_reply()]), catalogue)    # the scripted default
    result = await program.run_step(ctx)
    assert [o.name for o in result.outputs] == ["classification"] and ctx.batches[0].timeout_s == 3600


async def test_ask_answers_at_t0_and_records_the_route(catalogue, monkeypatch):
    fake = Fake(classify=[classify_reply(AB, params={AB: AB_PARAMS})], answer=[ok("It is a test of means.")])
    program, ctx = await stub(fake, catalogue, answer=pick("ask"))
    rec = Recorder(monkeypatch)
    result = await program.run_step(ctx)
    assert fake.roles == ["intake.classify", "chat.answer"]
    assert [o.name for o in result.outputs] == ["classification", "answer"]
    cls = stored(ctx, result, "classification")
    assert cls["tier"] == "T0" and cls["signals"]["route"] == "t1_none:ask"
    assert (await rec.run(result)).of("gate") == []                           # no plan is proposed
    tier_updates = [p for s, p in rec.conn.sql if "SET tier" in s]
    assert tier_updates == [("T0", RUN)]
    assert [c[1] for c in rec.of("register")] == [f"art://demo/{RUN}/{STEP_ID}/{n}" for n in ("classification", "answer")]


async def test_no_v_code_ever_fails_the_run(catalogue):
    """Every candidate invalid: the card, never a failed attempt."""
    def answer(batch):
        yield from (pick("cancel") if "I can't" in batch.items[0].text else answers(rows=5, paired="true"))(batch)

    program, ctx = await stub(Fake(classify=[classify_reply(AB, ASKS, params={AB: AB_PARAMS})]), catalogue, answer=answer,
                              request={"text": "compare"})                     # no file: a sole CSV binds (Revision 29 ruling 2)
    result = await program.run_step(ctx)
    assert result.status == "succeeded" and len(ctx.batches) == 2              # ASKS' params card, then the t1_none card
    assert ctx.batches[-1].batch_id == batch_id(RUN, f"{STEP_ID}:1:t1_none")


# --- the finish (§3.1 step 5) -----------------------------------------------------------------------------------------------

async def hyp_result(catalogue, monkeypatch, *, gate="auto", request=None, **kw):
    program, ctx = await stub(Fake(classify=[classify_reply(HYP, params={HYP: {"rows": 5, "paired": True}})]), catalogue,
                              request=request or {"text": "compare the two groups", "files": [FILE],
                                                  "reply_to": {"chat_id": 77, "message_id": 5}}, **kw)
    result = await program.run_step(ctx)
    return program, ctx, result, await Recorder(monkeypatch, gate).run(result)


async def test_the_finish_writes_in_the_fenced_order(catalogue, monkeypatch):
    _, ctx, result, rec = await hyp_result(catalogue, monkeypatch)
    kinds = [c[0] if c[0] != "event" else c[1] for c in rec.calls]
    assert kinds == ["register", "register", "register", "run.classified", "plan.revision_proposed", "gate", "card"]
    reg = rec.of("register")
    assert reg[0][1:] == (f"art://demo/{RUN}/{STEP_ID}/classification", 1, 1, "spec.json", "application/json")
    assert reg[1][1:] == (f"art://demo/{RUN}/{STEP_ID}/selection", 1, 1, "spec.json", "application/json")
    assert reg[2][1:] == (f"art://demo/{RUN}/_run/f_2024_sales", 0, 0, "dataset.tabular", "text/csv")
    proposed = next(c for c in rec.calls if c[:2] == ("event", "plan.revision_proposed"))[2]
    assert proposed == {"revision": 2, "digest": plan_digest(rec.plan), "parent_revision": 1, "reason": "t1"}
    _, plan, tier, parent = rec.of("gate")[0]
    assert tier == "T1" and parent is ctx.plan and parent.revision == 1
    assert (plan.revision, plan.parent_revision, plan.reason, plan.tier) == (2, 1, "t1", "T1")
    assert [(i.name, i.kind, i.sha256) for i in plan.inputs] == [("f_2024_sales", "dataset.tabular", SHA)]
    assert plan.inputs[0].alias == f"art://demo/{RUN}/_run/f_2024_sales"
    assert [p for s, p in rec.conn.sql if "SET tier" in s] == [("T1", RUN)]


async def test_auto_with_reply_to_enqueues_the_accepted_card_once(catalogue, monkeypatch):
    _, ctx, _, rec = await hyp_result(catalogue, monkeypatch)
    ((_, card, kw),) = rec.of("card")
    assert "Quick task: stats.hypothesis_test" in card.text and "ETA ~" in card.text and "Budget cap" in card.text
    assert (card.chat_id, card.reply_to_message_id) == (77, 5) and card.track.kind == "notice"
    assert kw == {"dedupe_key": f"{RUN}:notice:7", "run_id": RUN}


async def test_a_gated_plan_or_no_reply_to_gets_no_accepted_card(catalogue, monkeypatch):
    _, _, _, gated = await hyp_result(catalogue, monkeypatch, gate="opened")
    assert gated.of("card") == []
    _, _, _, silent = await hyp_result(catalogue, monkeypatch, request={"text": "compare", "files": [FILE]})
    assert silent.of("card") == [] and len(silent.of("gate")) == 1


async def test_two_files_with_one_name_become_two_inputs(catalogue, monkeypatch):
    second = {**FILE, "ref": f"art://demo/sha256/{'d' * 64}", "file_name": "2024 sales.xlsx",
              "media_type": DROP_MEDIA_TYPES[".xlsx"]}
    program, ctx, result, rec = await hyp_result(catalogue, monkeypatch, request={"text": "x", "files": [FILE, second]})
    assert [i.name for i in rec.plan.inputs] == ["f_2024_sales", "f_2024_sales_2"]
    assert [c[1].rsplit("/", 1)[1] for c in rec.of("register")[2:]] == ["f_2024_sales", "f_2024_sales_2"]


async def test_run_inputs_pair_with_their_own_file_when_names_are_out_of_sorted_order(catalogue, monkeypatch):
    zeta = {**FILE, "file_name": "zeta.csv", "media_type": "text/csv"}
    alpha = {**FILE, "ref": f"art://demo/sha256/{'d' * 64}", "file_name": "alpha.parquet",
             "media_type": DROP_MEDIA_TYPES[".parquet"]}
    program, ctx, result, rec = await hyp_result(catalogue, monkeypatch, request={"text": "x", "files": [zeta, alpha]})
    got = {c[1].rsplit("/", 1)[1]: (c[4], c[5]) for c in rec.of("register")[2:]}
    assert got == {"alpha": ("table.parquet", DROP_MEDIA_TYPES[".parquet"]), "zeta": ("dataset.tabular", "text/csv")}


async def test_the_cancel_path_registers_no_run_inputs_and_proposes_nothing(catalogue, monkeypatch):
    program, ctx = await stub(Fake(classify=[classify_reply()]), catalogue, answer=pick("cancel"),
                              request={"text": "x", "files": [FILE]})
    rec = await Recorder(monkeypatch).run(await program.run_step(ctx))
    assert rec.of("gate") == [] and [c[1] for c in rec.of("register")] == [f"art://demo/{RUN}/{STEP_ID}/classification"]


# --- schedule (§3.3) --------------------------------------------------------------------------------------------------------

@pytest.fixture
async def rev(catalogue):
    return (await IntakeProgram(t1=support(catalogue)).bootstrap(snap(), MemoryBlobs())).revision


def attempt(status="succeeded", outputs=("classification", "selection"), n=1, error=None):
    return AttemptRow(revision=1, step_id=STEP_ID, attempt=n, status=status, step_key="a" * 64, resource="interactive",
                      substrate_ref=f"{RUN}:1:{STEP_ID}:{n}", error=error, started_at=None, finished_at=None,
                      outputs=tuple(OutputEntry(name=o, alias=f"art://demo/{RUN}/{STEP_ID}/{o}", sha256="e" * 64)
                                    for o in outputs))


def sched(rev, tier, proposal, **kw):
    run = PlanSnapshot(**{**snap(revision=rev, tier=tier, attempts=(attempt(**kw),)).__dict__, "proposal": proposal})
    return IntakeProgram().schedule(run)


@pytest.mark.parametrize(("tier", "proposal", "outputs", "expected"), [
    ("T0", "none", ("classification", "answer"), (CompleteRun(revision=1, status="completed", reason="answered"),)),
    ("T0", "gated", ("classification", "answer"), (CompleteRun(revision=1, status="completed", reason="answered"),)),
    ("T1", "none", ("classification",), (CompleteRun(revision=1, status="cancelled", reason="no_t1_cookbook"),)),
    ("T1", "gated", ("classification", "selection"), ()),
    ("T1", "gated", ("classification",), ()),
    ("T1", "rejected", ("classification", "selection"), (CompleteRun(revision=1, status="cancelled", reason="plan_rejected"),)),
    ("T1", "none", ("classification", "selection"), ())])
async def test_the_schedule_table(rev, tier, proposal, outputs, expected):
    assert sched(rev, tier, proposal, outputs=outputs) == expected


async def test_a_failed_t1_attempt_still_fails_the_run(rev):
    error = AttemptError(failure="error", message="t1_params_unanswered: paired")
    assert sched(rev, "T1", "none", status="failed", outputs=(), error=error) == (
        FailRun(revision=1, reason=f"abort:{STEP_ID}:error", step_id=STEP_ID),)


async def test_a_plain_run_snapshot_reads_as_proposal_none(rev):
    run = snap(revision=rev, tier="T1", attempts=(attempt(outputs=("classification",)),))
    assert IntakeProgram().schedule(run) == (CompleteRun(revision=1, status="cancelled", reason="no_t1_cookbook"),)


# --- PlanSnapshot.proposal (§3.3) -------------------------------------------------------------------------------------------

class Cur:
    def __init__(self, row) -> None:
        self.row = row

    async def fetchone(self):
        return self.row


class ProposalConn:
    def __init__(self, status) -> None:
        self.status, self.sql = status, []

    async def execute(self, sql, params=()):
        self.sql.append((sql, params))
        return Cur(None if self.status is None else (self.status,))


@pytest.mark.parametrize(("status", "expected"), [
    (None, "none"), ("draft", "none"), ("approved", "none"), ("superseded", "none"), ("gated", "gated"),
    ("rejected", "rejected")])
async def test_load_state_reads_the_proposal_of_an_intake_revision(rev, status, expected):
    program = PlanProgram(None, intake=IntakeProgram())
    conn = ProposalConn(status)
    state = await program.load_state(conn, snap(revision=rev, tier="T1"), None, MemoryBlobs())
    assert isinstance(state, PlanSnapshot) and state.proposal == expected and state.state is None
    (sql, params), = conn.sql
    assert "revision > %s" in sql and "ORDER BY revision DESC" in sql and params == (RUN, 1)


async def test_load_state_without_a_revision_asks_nothing():
    conn = ProposalConn("gated")
    state = await PlanProgram(None, intake=IntakeProgram()).load_state(conn, snap(revision=None), None, MemoryBlobs())
    assert state.proposal == "none" and conn.sql == []


# --- the gate's ETA lines (§3.2) --------------------------------------------------------------------------------------------

async def test_the_plan_gate_payload_fills_the_eta_lines_from_the_priors(catalogue, monkeypatch):
    _, _, _, rec = await hyp_result(catalogue, monkeypatch)
    plan = rec.plan
    payload = gates.plan_gate_payload(plan, None)
    priors = [s.eta_prior for s in plan.steps if s.eta_prior is not None]
    assert priors and payload.body.eta_s == sum(p.p50_s for p in priors)
    assert payload.body.eta_p80_s == sum(p.p80_s for p in priors) and payload.body.eta_p80_s >= payload.body.eta_s
    assert payload.body.eta_source == "prior" and payload.body.budget_usd == plan.budgets.usd


async def test_the_eta_lines_are_none_when_no_step_has_a_prior(catalogue, monkeypatch):
    _, _, _, rec = await hyp_result(catalogue, monkeypatch)
    bare = rec.plan.model_copy(update={"steps": tuple(s.model_copy(update={"eta_prior": None}) for s in rec.plan.steps)})
    body = gates.plan_gate_payload(bare, None).body
    assert body.eta_s is None and body.eta_p80_s is None


async def test_the_compile_reads_the_pin_files_current_images_and_the_engines_snapshot(catalogue, monkeypatch):
    seen = []
    real = intake.compile_plan
    monkeypatch.setattr(intake, "compile_plan", lambda request, cat, context: seen.append(request) or real(request, cat, context))
    program, ctx = await stub(Fake(classify=[classify_reply(HYP, params={HYP: {"rows": 5, "paired": True}})]), catalogue)
    await program.run_step(ctx)
    (request,) = seen
    assert request.images == {"ds-py": IMAGE} and request.engines.roles == SNAPSHOT.roles
    assert (request.revision, request.parent_revision, request.reason, request.goal) == (2, 1, "t1", "compare the two groups")
    assert request.data_policy == "cloud_ok" and [i.name for i in request.inputs] == ["f_2024_sales"]


# --- Revision 29: the live runs (docs/contracts/M4b.md, Revision 29 rulings 1 to 3) -----------------------------------------

VIZ = "viz.chart"
SALES = {"ref": f"art://demo/sha256/{SHA}", "file_name": "01-sales.csv", "media_type": "text/csv", "size_bytes": 120}
AVB = {"ref": f"art://demo/sha256/{SHA}", "file_name": "02-a-vs-b.csv", "media_type": "text/csv", "size_bytes": 120}
VIZ_ANSWERS = {"question_kind": "trend", "x_column": "order_date", "y_column": "amount", "time_grain": "month"}
VIZ_REQUEST = {"text": "plot sales by month", "files": [SALES]}


@pytest.fixture(scope="module")
def real():
    """The shipped content tree (its known loader gaps are tests/content/test_wave1.py's LOADER_GAPS)."""
    return load_catalogue(Path(__file__).parents[2])


def slot(cookbook: str, r: int = 0) -> str:
    return f"{STEP_ID}:1:t1_params:{cookbook}" + (f":{r}" if r else "")


def profile_of(plan, cookbook: str):
    return next(s for s in plan.steps if s.id == f"{cookbook}.profile")


async def viz_run(real, **values):
    """43BEYV: "plot sales by month" with 01-sales.csv, no params from the classifier, the owner's answers by name."""
    program, ctx = await stub(Fake(classify=[classify_reply(VIZ)]), real, request=VIZ_REQUEST,
                              answer=answers(**{**VIZ_ANSWERS, **values}))
    return ctx, await program.run_step(ctx)


async def test_43beyv_a_chained_required_if_is_asked_in_a_second_round(real, monkeypatch):
    ctx, result = await viz_run(real)
    assert result.status == "succeeded", result.error
    assert [b.batch_id for b in ctx.batches] == [batch_id(RUN, slot(VIZ)), batch_id(RUN, slot(VIZ, 1))]
    assert [{name_of(i) for i in b.items} for b in ctx.batches] == [{"question_kind", "x_column"}, {"time_grain", "y_column"}]
    assert {i.question_id for i in ctx.batches[1].items} == {question_id(RUN, f"{slot(VIZ, 1)}:{p}")
                                                             for p in ("time_grain", "y_column")}
    selection = PlannerSelection.model_validate(stored(ctx, result, "selection"))
    assert {k: selection.cookbooks[0].params[k] for k in VIZ_ANSWERS} == VIZ_ANSWERS
    plan = (await Recorder(monkeypatch).run(result)).plan
    assert [i.source for i in profile_of(plan, VIZ).inputs] == ["run.f_01_sales"]


async def test_rpc57g_a_sole_csv_binds_to_the_cookbooks_requires_entry(real, monkeypatch):
    program, ctx = await stub(Fake(classify=[classify_reply(VIZ, params={VIZ: VIZ_ANSWERS})]), real, answer=pick("cancel"),
                              request={"text": "trend of total amount by order_date per month", "files": [SALES]})
    result = await program.run_step(ctx)
    assert ctx.batches == [], [b.items[0].text for b in ctx.batches]
    assert result.status == "succeeded"
    assert f"t1:{VIZ}" in PlannerSelection.model_validate(stored(ctx, result, "selection")).rationale
    plan = (await Recorder(monkeypatch).run(result)).plan
    assert [i.source for i in profile_of(plan, VIZ).inputs] == ["run.f_01_sales"]


async def test_9p0jp9_a_wide_layout_asks_value_columns_and_a_typed_list_reaches_the_profile(real, monkeypatch):
    pytest.importorskip("pandas")
    first = {"paired": "true", "layout": "wide", "outcome_type": "continuous"}

    def answer(batch):
        if {name_of(i) for i in batch.items} == {"value_columns"}:
            return [QuestionAnswer(i.question_id, "answered", None, "A, B") for i in batch.items]   # the reply parser's text
        return list(answers(**first)(batch))

    program, ctx = await stub(Fake(classify=[classify_reply(HYP)]), real, answer=answer,
                              request={"text": "is the difference real", "files": [AVB]})
    result = await program.run_step(ctx)
    assert [{name_of(i) for i in b.items} for b in ctx.batches] == [set(first), {"value_columns"}]
    assert result.status == "succeeded", result.error
    args = profile_of((await Recorder(monkeypatch).run(result)).plan, HYP).args
    assert list(args["value_columns"]) == ["A", "B"]                          # the frozen plan holds a list as a tuple
    assert (args["arm_column"], args["outcome_column"], args["unit_column"]) == (None, None, None)
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "design_9p0jp9", Path(__file__).parents[2] / "images" / "ds-py" / "dsa_kernel" / "design.py")
    design = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(design)
    assert design.check_layout(args) == "wide"


async def test_two_csvs_are_never_guessed_and_the_t1_none_card_names_both(real):
    program, ctx = await stub(Fake(classify=[classify_reply(VIZ, params={VIZ: VIZ_ANSWERS})]), real, answer=pick("cancel"),
                              request={"text": "plot it", "files": [SALES, AVB]})
    result = await program.run_step(ctx)
    (batch,) = ctx.batches
    assert batch.batch_id == batch_id(RUN, f"{STEP_ID}:1:t1_none") and result.status == "succeeded"
    text = batch.items[0].text
    assert "f_01_sales" in text and "f_02_a_vs_b" in text and "C005" not in text


async def test_with_two_csvs_the_next_candidates_rationale_records_viz_c005(real):
    design = {"mode": "design", "mde": 0.02, "metric_type": "binary", "baseline_rate": 0.1, "daily_units": 1000}
    program, ctx = await stub(Fake(classify=[classify_reply(VIZ, AB, params={VIZ: VIZ_ANSWERS, AB: design})]), real,
                              answer=pick("cancel"), request={"text": "plot it", "files": [SALES, AVB]})
    result = await program.run_step(ctx)
    assert result.status == "succeeded" and ctx.batches == [], result.error
    assert f"{VIZ}:C005" in PlannerSelection.model_validate(stored(ctx, result, "selection")).rationale


# --- Revision 29: the rounds rules ------------------------------------------------------------------------------------------

async def test_the_rounds_are_capped_at_three(real, monkeypatch):
    asked = ["question_kind", "x_column", "y_column", "time_grain"]
    calls = []

    def compile_(request, cat, context):                                       # each compile asks one new param
        calls.append(dict(request.answers.get(VIZ, {})))
        return NeedsAnswers(questions=(ParamQuestion(cookbook=VIZ, param=asked[len(calls) - 1], type="string"),))

    monkeypatch.setattr(intake, "compile_plan", compile_)
    assert intake.T1_MAX_PARAM_ROUNDS == 3
    ctx, result = await viz_run(real)
    assert [b.batch_id for b in ctx.batches] == [batch_id(RUN, slot(VIZ, r)) for r in range(3)]
    assert result.status == "failed"
    assert result.error.message == f"t1_params_unsettled: {VIZ} still needs time_grain after 3 rounds"
    assert calls[-1] == {k: VIZ_ANSWERS[k] for k in asked[:3]}                 # the answers build up over the rounds


async def test_a_re_drive_opens_the_same_batch_ids(real):
    first, _ = await viz_run(real)
    second, _ = await viz_run(real)
    assert len(first.batches) == 2
    assert [b.batch_id for b in first.batches] == [b.batch_id for b in second.batches]
    assert [[i.question_id for i in b.items] for b in first.batches] == [[i.question_id for i in b.items] for b in second.batches]


async def test_a_two_round_selection_recompiled_from_the_record_gives_the_same_digest(real, monkeypatch):
    ctx, result = await viz_run(real)
    assert len(ctx.batches) == 2
    plan = (await Recorder(monkeypatch).run(result)).plan
    selection = PlannerSelection.model_validate(stored(ctx, result, "selection"))
    again = compile_plan(CompileRequest(
        run_id=RUN, project="demo", revision=2, parent_revision=1, reason="t1", goal=VIZ_REQUEST["text"],
        data_policy="cloud_ok", prompts=prompt_digests(Path(intake.__file__).parent / "charters"),
        selection=selection, inputs=plan.inputs, images={"ds-py": IMAGE}, engines=SNAPSHOT), real, CONTEXT)
    assert isinstance(again, Compiled) and plan_digest(again.plan) == plan_digest(plan)


async def test_a_not_sure_in_round_one_still_fails_t1_params_unanswered(real):
    ctx, result = await viz_run(real, y_column="not_sure")
    assert len(ctx.batches) == 2 and result.status == "failed"
    assert result.error.message == f"t1_params_unanswered: {VIZ}.y_column was not answered"


def test_typed_answer_splits_a_typed_column_list_and_keeps_everything_else():
    from ds_agents.agents.intake import typed_answer
    cols = ParamQuestion(cookbook=HYP, param="value_columns", type="column_list")
    assert typed_answer(cols, "A, B") == ["A", "B"] and typed_answer(cols, " A,, B ,") == ["A", "B"]
    assert typed_answer(cols, ["A", "B"]) == ["A", "B"]
    assert typed_answer(ParamQuestion(cookbook=HYP, param="arm_column", type="column_ref"), "x") == "x"


def test_typed_answer_keeps_a_column_list_with_no_item_as_its_text():
    from ds_agents.agents.intake import typed_answer
    cols = ParamQuestion(cookbook=HYP, param="value_columns", type="column_list")
    assert typed_answer(cols, ",") == "," and typed_answer(cols, " , ") == " , " and typed_answer(cols, "") == ""


@pytest.mark.parametrize("typed", [",", " , "])
async def test_a_typed_column_list_with_no_item_never_compiles_and_the_t1_none_card_names_c003(real, typed):
    first = {"paired": "true", "layout": "wide", "outcome_type": "continuous"}

    def answer(batch):
        if batch.batch_id == batch_id(RUN, f"{STEP_ID}:1:t1_none"):
            return pick("cancel")(batch)
        if {name_of(i) for i in batch.items} == {"value_columns"}:
            return [QuestionAnswer(i.question_id, "answered", None, typed) for i in batch.items]
        return list(answers(**first)(batch))

    program, ctx = await stub(Fake(classify=[classify_reply(HYP)]), real, answer=answer,
                              request={"text": "is the difference real", "files": [AVB]})
    result = await program.run_step(ctx)
    assert [b.batch_id for b in ctx.batches] == [batch_id(RUN, slot(HYP)), batch_id(RUN, slot(HYP, 1)),
                                                 batch_id(RUN, f"{STEP_ID}:1:t1_none")]
    assert "a list of strings is expected" in ctx.batches[-1].items[0].text
    assert result.status == "succeeded" and [o.name for o in result.outputs] == ["classification"]   # no plan is proposed
