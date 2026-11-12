"""M2-5's acceptance tests (docs/contracts/M2b.md §12, M2-5 row): the T0 path of `agents/intake.py`.

Three layers, all hermetic (the facade is `IntakeProgram(acomplete=Fake(...))`, no network, no real LLM):
- pure: `bootstrap`'s digest, `schedule`'s table, `rules_classification`;
- `run_step` over a stub `StepContext` (`StubCtx`: its `durable_call` runs the thunk, the specs and hooks are recorded), for the
  classification, the labels, the vocabularies and the data policy;
- on `pg_dsn` with M2-4's `Worker` (the `Env` of test_substrate_runs.py): the finish transaction, the cards, the quota pause,
  `/continue`, a drain, a crash in `finish`, and a `start_run` row driven to `completed`.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import random
from dataclasses import replace
from datetime import UTC, datetime

import psycopg
import pytest

from ds_agents import llm
from ds_agents.agents import intake
from ds_agents.agents.intake import (
    INTAKE_STEP,
    RISK_FLAGS,
    ROUTE_HINTS,
    STEP_ID,
    IntakeProgram,
    rules_classification,
)
from ds_agents.db.pool import connect
from ds_agents.engine import lifecycle
from ds_agents.engine.actions import CompleteRun, FailRun, StartStep
from ds_agents.engine.commands import title_of
from ds_agents.engine.program import AttemptRow, RunSnapshot
from ds_agents.engine.substrate import RecordedCallError
from ds_agents.engines import registry
from ds_agents.engines.schema import EnginesSnapshot
from ds_agents.events.calls import LedgerEventHooks
from ds_agents.events.models import AttemptError
from ds_agents.payloads import RunRequest, TgRef
from ds_agents.plan.canonical import jcs, nfc, plan_digest, step_key
from tests.conftest import TEST_CONFIG
from tests.engine.support import MemoryBlobs, run_id
from tests.engine.test_substrate_runs import Env
from tests.events.support import record

RUN = run_id(1)
CLASSIFY_OK = {"tier": "T0", "confidence": 0.9, "route_hints": ["definition"], "risk_flags": []}


# --- the fake facade --------------------------------------------------------------------------------------------------------

def ok(text: str = "", parsed=None, grounding=None) -> llm.LLMResult:
    rec = record()
    return llm.LLMResult(text=text, parsed=parsed, record=rec, records=[rec], grounding=grounding)


def quota(role: str = "chat.answer") -> llm.QuotaExhausted:
    return llm.QuotaExhausted("every engine ended on a 429", role=role, attempts=[record(ok=False, error="429")])


def degraded() -> llm.EngineDegraded:
    return llm.EngineDegraded("classifier down", role="intake.classify", attempts=[], degradation="rules_classification")


def engine_error() -> llm.EngineError:
    return llm.EngineError("every engine failed", role="chat.answer", attempts=[record(ok=False, error="boom")])


class Fake:
    """`acomplete` of the tests: one script per role (a list of LLMResult or exception; the last item repeats)."""

    def __init__(self, classify=None, answer=None) -> None:
        self.script = {"intake.classify": list(classify or [ok(parsed=CLASSIFY_OK)]),
                       "chat.answer": list(answer or [ok("An answer.")])}
        self.calls: list[dict] = []

    @property
    def roles(self) -> list[str]:
        return [c["role"] for c in self.calls]

    async def __call__(self, role, messages, *, engines, data_policy, run_id, step_id, observer=None, validate=None):
        self.calls.append({"role": role, "messages": messages, "engines": engines, "data_policy": data_policy,
                           "run_id": run_id, "step_id": step_id, "observer": observer, "validate": validate})
        items = self.script[role]
        item = items.pop(0) if len(items) > 1 else items[0]
        if isinstance(item, BaseException):
            raise item
        if observer is not None:
            observer(item.record)
        return item


# --- fixtures ---------------------------------------------------------------------------------------------------------------

@pytest.fixture
def engines(tmp_path, monkeypatch):
    """The registry holds TEST_CONFIG plus an `intake.classify` binding (profile `test`)."""
    monkeypatch.setenv("P1_KEY", "sk-test-p1-secret")
    cfg = copy.deepcopy(TEST_CONFIG)
    cfg["profiles"]["test"]["roles"]["intake.classify"] = {
        "primary": {"provider": "p1", "model": "m1"}, "fallbacks": [], "on_exhausted": "degrade"}
    path = tmp_path / "engines.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return registry.load_config_sync([path, tmp_path / "missing.local.json"])


def snap(**fields) -> RunSnapshot:
    base = dict(run_id=RUN, project_id="demo", tier="T0", title="a run", status="running", drain_requested=False,
                draining_mode=None, data_policy="cloud_ok", engines_profile="test", engines_snapshot=None,
                request={"text": "what is a p-value?"}, last_seq=1, driver_epoch=1, now=datetime.now(UTC), revision=None,
                attempts=(), attached=frozenset())
    return RunSnapshot(**{**base, **fields})


class StubCtx:
    """A `StepContext` whose `durable_call` runs the thunk (replies pass through JSON, as the journal does)."""

    def __init__(self, run: RunSnapshot, blobs: MemoryBlobs, raises: dict | None = None) -> None:
        self.run, self.plan, self.blobs = run, run.revision, blobs
        self.step = run.revision.steps[0]
        self.attempt, self.substrate_ref, self.drive, self.ledger = 1, f"{RUN}:1:{STEP_ID}:1", "w@h:1:1", None
        self.step_key = step_key(plan=run.revision, step_id=STEP_ID, inputs={}, image=None)
        self.specs, self.hooks, self.raises = [], [], raises or {}

    async def durable_call(self, spec, thunk, *, hooks=None):
        self.specs.append(spec)
        self.hooks.append(hooks)
        if spec.name in self.raises:
            raise self.raises[spec.name]
        return json.loads(json.dumps(await thunk()))

    async def pause_quota(self, detail):
        raise AssertionError("pause_quota is not expected here")

    resume_quota = wait_run = pause_quota


async def stub(fake: Fake, *, request=None, policy="cloud_ok", raises=None) -> tuple[IntakeProgram, StubCtx]:
    program, blobs = IntakeProgram(acomplete=fake), MemoryBlobs()
    first = snap(request=request or {"text": "what is a p-value?"}, data_policy=policy)
    boot = await program.bootstrap(first, blobs)
    return program, StubCtx(replace(first, engines_snapshot=boot.engines_snapshot, revision=boot.revision), blobs, raises)


def classification_of(result, ctx: StubCtx) -> dict:
    return json.loads(ctx.blobs.blobs[result.outputs[0].sha256])


def answer_of(result, ctx: StubCtx) -> str:
    return ctx.blobs.blobs[result.outputs[1].sha256].decode()


# --- bootstrap (§8.1) -------------------------------------------------------------------------------------------------------

async def test_bootstrap_digest_is_stable_across_resolved_at_and_the_revision_is_the_contracts(engines, monkeypatch):
    real = registry.resolve_snapshot
    stamps = iter(["2026-11-05T10:00:00+00:00", "2031-01-01T00:00:00+00:00"])

    async def resolve(cfg, profile):
        return (await real(cfg, profile)).model_copy(update={"resolved_at": next(stamps)})

    monkeypatch.setattr(intake.registry, "resolve_snapshot", resolve)
    program, blobs = IntakeProgram(), MemoryBlobs()
    run = snap(request={"text": "what is a p-value?"})
    a, b = await program.bootstrap(run, blobs), await program.bootstrap(run, blobs)

    assert plan_digest(a.revision) == plan_digest(b.revision)
    assert a.revision.pins.engines_snapshot == b.revision.pins.engines_snapshot
    assert a.engines_snapshot == b.engines_snapshot == f"art://demo/sha256/{a.revision.pins.engines_snapshot}"
    sha = a.revision.pins.engines_snapshot
    stored = blobs.blobs[sha]
    assert hashlib.sha256(stored).hexdigest() == sha                  # the pin is the digest of the stored bytes
    body = json.loads(stored)
    assert "resolved_at" not in body and body["profile"] == "test" and "intake.classify" in body["roles"]
    assert len(blobs.blobs) == 1                                      # both snapshots stored the same bytes

    rev = a.revision
    assert (rev.run_id, rev.project, rev.revision, rev.parent_revision, rev.reason) == (RUN, "demo", 1, None, "intake")
    assert (rev.tier, rev.goal, rev.success_criteria, rev.data_policy) == ("T0", "what is a p-value?", (), "cloud_ok")
    assert (rev.pins.cookbooks, rev.pins.skills, rev.pins.tables, rev.pins.images) == ((), (), (), ())
    assert (rev.params, rev.inputs, rev.preregistration) == ({}, (), None)
    assert (rev.budgets.usd, rev.budgets.tokens, rev.budgets.wall_s, rev.budgets.tool_calls) == (0.03, 8000, 30, 0)
    assert rev.policy.auto_approve_max_usd == 0.03
    assert rev.steps == (INTAKE_STEP,)
    step = rev.steps[0]
    assert (step.id, step.kind, step.agent, step.resource, step.side_effect_max) == (
        "intake.t0", "agent_task", "intake", "interactive", "L2")
    assert (step.retry.max_attempts, step.on_exhausted) == (1, "abort")
    assert [(o.name, o.kind, o.deliverable) for o in step.outputs] == [
        ("classification", "spec.json", False), ("answer", "report.md", True), ("selection", "spec.json", False)]
    assert step.outputs[0].schema_id == "classification.v1"


async def test_bootstrap_digest_differs_for_another_data_policy_and_the_seed_follows_the_goal(engines):
    program = IntakeProgram()
    one = await program.bootstrap(snap(), MemoryBlobs())
    other = await program.bootstrap(snap(data_policy="local_only"), MemoryBlobs())
    asked = await program.bootstrap(snap(request={"text": "something else"}), MemoryBlobs())
    assert plan_digest(one.revision) != plan_digest(other.revision)
    assert one.revision.pins.seed_root != asked.revision.pins.seed_root


# --- schedule (§8.2), every row ---------------------------------------------------------------------------------------------

@pytest.fixture
async def rev(engines):
    return (await IntakeProgram().bootstrap(snap(), MemoryBlobs())).revision


def attempt(status: str, n: int = 1, error: AttemptError | None = None) -> AttemptRow:
    return AttemptRow(revision=1, step_id=STEP_ID, attempt=n, status=status, step_key="a" * 64, resource="interactive",
                      substrate_ref=f"{RUN}:1:{STEP_ID}:{n}", outputs=(), error=error, started_at=None, finished_at=None)


def test_schedule_no_approved_revision_is_empty():
    assert IntakeProgram().schedule(snap(status="created", revision=None)) == ()


def test_schedule_no_attempt_starts_attempt_1_with_the_plans_step_key(rev):
    key = step_key(plan=rev, step_id="intake.t0", inputs={}, image=None)
    assert IntakeProgram().schedule(snap(revision=rev)) == (
        StartStep(step_id="intake.t0", revision=1, attempt=1, resource="interactive", step_key=key, inputs=(), image=None),)


@pytest.mark.parametrize("status", ["running", "waiting_gate"])
def test_schedule_live_attempt_not_attached_resumes_with_its_own_fields(rev, status):
    a = attempt(status, n=2)
    (action,) = IntakeProgram().schedule(snap(revision=rev, attempts=(attempt("cancelled"), a)))
    assert action == StartStep(step_id="intake.t0", revision=1, attempt=2, resource="interactive", step_key=a.step_key,
                               inputs=(), image=None, resume=True)


def test_schedule_live_attempt_attached_does_nothing(rev):
    a = attempt("running")
    assert IntakeProgram().schedule(snap(revision=rev, attempts=(a,), attached=frozenset({a.substrate_ref}))) == ()


def test_schedule_succeeded_completes_the_run(rev):
    assert IntakeProgram().schedule(snap(revision=rev, attempts=(attempt("succeeded"),))) == (
        CompleteRun(revision=1, status="completed", reason="answered"),)


@pytest.mark.parametrize(("failure", "message"), [("error", "tier_unavailable:T1: x"), ("budget", "over")])
def test_schedule_failed_fails_the_run_with_the_attempts_failure(rev, failure, message):
    a = attempt("failed", error=AttemptError(failure=failure, message=message))
    assert IntakeProgram().schedule(snap(revision=rev, attempts=(a,))) == (
        FailRun(revision=1, reason=f"abort:intake.t0:{failure}", step_id="intake.t0"),)


def test_schedule_cancelled_and_not_draining_starts_the_next_attempt_new_not_resume(rev):
    a = attempt("cancelled")
    (action,) = IntakeProgram().schedule(snap(revision=rev, attempts=(a,)))
    assert action == StartStep(step_id="intake.t0", revision=1, attempt=2, resource="interactive",
                               step_key=step_key(plan=rev, step_id="intake.t0", inputs={}, image=None), inputs=(), image=None)
    assert action.resume is False


@pytest.mark.parametrize("fields", [{"status": "draining", "draining_mode": "drain"}, {"drain_requested": True}])
def test_schedule_cancelled_while_draining_does_nothing(rev, fields):
    assert IntakeProgram().schedule(snap(revision=rev, attempts=(attempt("cancelled"),), **fields)) == ()


def test_schedule_is_pure(rev):
    run = snap(revision=rev, attempts=(attempt("running"),))
    assert IntakeProgram().schedule(run) == IntakeProgram().schedule(run)


def test_the_classifier_validate_hook_rejects_what_would_otherwise_fail_the_run():
    from ds_agents.agents.intake import _classification_json

    assert _classification_json('{"tier": "T1"}') == {"tier": "T1"}
    for bad in ("not json", "[1]", "{}", '{"tier": "T9"}'):
        with pytest.raises((ValueError, TypeError, KeyError, AttributeError)):
            _classification_json(bad)


# --- rules_classification and the vocabularies (§8.4) -----------------------------------------------------------------------

def test_rules_classification_never_returns_t3_and_is_deterministic():
    words = ["csv", "excel", "dataset", "a/b test", "experiment", "causal", "forecast", "pipeline", "dashboard", "analyze",
             "train a model", "what", "is", "p-value", "delete", "email address", "leak", "srm", "publish", "derive",
             "python", "latest", "paper", "my project", "which test", "?", "\n", "T3", "full project", "end-to-end study"]
    rng = random.Random(7)
    seen = set()
    for _ in range(400):
        text = " ".join(rng.choice(words) for _ in range(rng.randint(0, 9)))
        cls = rules_classification(text, attachments=rng.choice([0, 0, 1, 3]))
        assert cls == rules_classification(text, attachments=cls.signals["attachments"])
        assert cls.tier in ("T0", "T1", "T2")
        assert (cls.confidence, cls.degraded, cls.forced) == (0.5, True, False)
        assert set(cls.route_hints) <= set(ROUTE_HINTS) and set(cls.risk_flags) <= set(RISK_FLAGS)
        seen.add(cls.tier)
    assert seen == {"T0", "T1", "T2"}


@pytest.mark.parametrize(("text", "attachments", "tier"), [
    ("what is a p-value?", 0, "T0"), ("hello", 0, "T0"), ("", 0, "T0"),
    ("hello", 1, "T1"), ("plot my csv", 0, "T1"), ("design an a/b test", 0, "T2"), ("forecast sales", 0, "T2")])
def test_rules_classification_tiers(text, attachments, tier):
    assert rules_classification(text, attachments).tier == tier


def test_rules_classification_flags_and_hints_from_the_keyword_lists():
    cls = rules_classification("What is the difference between SRM and leakage? delete the dataset")
    assert "definition" in cls.route_hints and {"srm", "leakage", "destructive"} <= set(cls.risk_flags)


@pytest.mark.parametrize("via", ["parsed", "text"])
async def test_unknown_route_hints_and_risk_flags_are_dropped_and_listed(engines, via):
    reply = {"tier": "T0", "confidence": 0.8, "route_hints": ["definition", "bogus", "definition"],
             "risk_flags": ["leakage", "hack", 7], "signals": {"why": "short question"}}
    fake = Fake(classify=[ok(parsed=reply) if via == "parsed" else ok(text=json.dumps(reply))])
    program, ctx = await stub(fake)
    result = await program.run_step(ctx)
    cls = classification_of(result, ctx)
    assert (cls["route_hints"], cls["risk_flags"]) == (["definition"], ["leakage"])
    assert cls["signals"]["dropped"] == ["bogus", "hack"]
    assert cls["signals"]["model"] == {"why": "short question"}
    assert cls["signals"]["chars"] == len("what is a p-value?")            # the rules' features are merged in
    assert (cls["confidence"], cls["degraded"], cls["forced"]) == (0.8, False, False)


async def test_a_clean_model_reply_has_no_dropped_signal(engines):
    program, ctx = await stub(Fake())
    assert "dropped" not in classification_of(await program.run_step(ctx), ctx)["signals"]


# --- run_step over the stub (§8.3) ------------------------------------------------------------------------------------------

async def test_forced_t0_makes_exactly_one_call_the_answer(engines):
    fake = Fake()
    program, ctx = await stub(fake, request={"text": "what is a p-value?", "tier_forced": "T0"})
    result = await program.run_step(ctx)
    assert result.status == "succeeded"
    assert fake.roles == ["chat.answer"]
    assert [(s.name, s.call_seq) for s in ctx.specs] == [("chat.answer", 2)]
    cls = classification_of(result, ctx)
    assert (cls["tier"], cls["confidence"], cls["forced"], cls["degraded"]) == ("T0", 1.0, True, False)


async def test_the_calls_specs_hooks_and_arguments(engines):
    fake = Fake()
    program, ctx = await stub(fake, policy="redacted")
    result = await program.run_step(ctx)
    assert result.status == "succeeded"
    assert fake.roles == ["intake.classify", "chat.answer"]
    for spec, role, seq in zip(ctx.specs, ("intake.classify", "chat.answer"), (1, 2), strict=True):
        assert (spec.kind, spec.side_effect, spec.call_seq, spec.name, spec.step_id, spec.attempt, spec.revision) == (
            "llm", "L2", seq, role, STEP_ID, 1, 1)
        assert spec.retryable == (llm.QuotaExhausted,)
        assert set(spec.request) == {"role", "messages", "profile", "data_policy"}
        assert (spec.request["role"], spec.request["profile"], spec.request["data_policy"]) == (role, "test", "redacted")
    for hooks, usd in zip(ctx.hooks, (0.01, 0.02), strict=True):
        assert isinstance(hooks, LedgerEventHooks) and hooks.estimate == {"llm_usd": usd, "llm_calls": 1}
    for call in fake.calls:                                           # data_policy and the run's snapshot reach the facade
        assert call["data_policy"] == "redacted" and (call["run_id"], call["step_id"]) == (RUN, STEP_ID)
        assert isinstance(call["engines"], EnginesSnapshot) and call["engines"].profile == "test"
        assert call["observer"] is not None
    assert fake.calls[1]["messages"][-1] == {"role": "user", "content": "what is a p-value?"}


@pytest.mark.parametrize("tier", ["T1", "T2"])
async def test_a_request_above_t0_fails_with_tier_unavailable_and_ask_guidance(engines, tier):
    fake = Fake(classify=[ok(parsed={**CLASSIFY_OK, "tier": tier})])
    program, ctx = await stub(fake)
    result = await program.run_step(ctx)
    assert fake.roles == ["intake.classify"]                          # no answer is bought for a refused request
    assert result.status == "failed" and result.outputs == () and result.finish is not None
    assert result.error.failure == "error"
    assert result.error.message.startswith(f"tier_unavailable:{tier}:") and "/ask" in result.error.message


async def test_a_forced_t2_fails_with_no_facade_call(engines):
    fake = Fake()
    program, ctx = await stub(fake, request={"text": "x", "tier_forced": "T2"})
    result = await program.run_step(ctx)
    assert fake.calls == [] and ctx.specs == []
    assert result.status == "failed" and result.error.message.startswith("tier_unavailable:T2:")


async def test_a_degraded_classify_falls_back_to_rules_with_the_banner_and_the_label_suffix(engines):
    fake = Fake(classify=[degraded()])
    program, ctx = await stub(fake)
    result = await program.run_step(ctx)
    cls = classification_of(result, ctx)
    assert (cls["degraded"], cls["confidence"], cls["tier"], cls["forced"]) == (True, 0.5, "T0", False)
    assert answer_of(result, ctx).endswith("\n\n— 🧠 Model knowledge (test has no vault grounding) · classified by rules")
    answer_messages = fake.calls[-1]["messages"]
    assert answer_messages[-1] == {"role": "user", "content": "what is a p-value?"}
    assert any(m["role"] == "system" and "rules" in m["content"] for m in answer_messages)    # the one-line banner request


async def test_a_degraded_classify_replayed_as_a_recorded_error_falls_back_the_same_way(engines):
    recorded = RecordedCallError("k" * 64, {"type": "EngineDegraded", "message": "classifier down"})
    fake = Fake()
    program, ctx = await stub(fake, raises={"intake.classify": recorded})
    result = await program.run_step(ctx)
    cls = classification_of(result, ctx)
    assert cls["degraded"] is True and cls["confidence"] == 0.5
    assert answer_of(result, ctx).endswith(" · classified by rules")
    assert fake.roles == ["chat.answer"]


async def test_another_recorded_classify_error_is_not_swallowed(engines):
    recorded = RecordedCallError("k" * 64, {"type": "EngineError", "message": "every engine failed"})
    program, ctx = await stub(Fake(), raises={"intake.classify": recorded})
    with pytest.raises(RecordedCallError):
        await program.run_step(ctx)


async def test_a_degraded_classification_above_t0_is_refused_like_any_other(engines):
    program, ctx = await stub(Fake(classify=[degraded()]), request={"text": "plot my csv"})
    result = await program.run_step(ctx)
    assert result.status == "failed" and result.error.message.startswith("tier_unavailable:T1:")


@pytest.mark.parametrize(("grounding", "label"), [
    ({"status": "ok", "count": 3}, "📚 From your vault (Noetrix, 3 excerpts)"),
    ({"status": "empty"}, "🧠 Model knowledge: your vault had nothing on this"),
    ({"status": "unavailable", "error": "503"}, "🧠 Model knowledge: the vault (Noetrix) was unavailable"),
    (None, "🧠 Model knowledge (test has no vault grounding)")])
async def test_the_route_label_follows_the_grounding(engines, grounding, label):
    program, ctx = await stub(Fake(answer=[ok("It is a probability.", grounding=grounding)]))
    result = await program.run_step(ctx)
    assert answer_of(result, ctx) == f"It is a probability.\n\n— {label}"


async def test_the_outputs_are_the_two_aliases_in_the_cas(engines):
    program, ctx = await stub(Fake())
    result = await program.run_step(ctx)
    assert [(o.name, o.alias) for o in result.outputs] == [
        ("classification", f"art://demo/{RUN}/intake.t0/classification"), ("answer", f"art://demo/{RUN}/intake.t0/answer")]
    for out in result.outputs:
        assert hashlib.sha256(ctx.blobs.blobs[out.sha256]).hexdigest() == out.sha256
    assert ctx.blobs.blobs[result.outputs[0].sha256] == jcs(nfc(json.loads(ctx.blobs.blobs[result.outputs[0].sha256])))


# --- on PostgreSQL, with M2-4's Worker --------------------------------------------------------------------------------------

@pytest.fixture
async def env(pg_dsn, engines):
    e = Env(pg_dsn)
    try:
        yield e
    finally:
        await e.close()


async def start(env: Env, n: int = 1, *, text: str = "what is a p-value?", reply: bool = True, forced: str | None = None,
                policy: str = "cloud_ok", tier: str = "T0") -> str:
    """What the pump's `start_run` does: the run `created`, `run.created` appended, request with `reply_to`, project `demo`."""
    await env.sql("INSERT INTO core.projects (id, title, data_policy) VALUES ('demo', 'Demo', %s) "
                  "ON CONFLICT (id) DO UPDATE SET data_policy = EXCLUDED.data_policy", (policy,))
    request = RunRequest(text=text, tier_forced=forced, reply_to=TgRef(chat_id=77, message_id=5) if reply else None,
                         actor="telegram:1", command_id=n)
    conn = await connect(env.dsn)
    async with conn:
        await lifecycle.create_run(conn, run_id=run_id(n), project_id="demo", request=request, origin="telegram",
                                   engines_profile="test", title=title_of(text), tier=forced or tier)
        await conn.commit()
    return run_id(n)


async def worker(env: Env, fake: Fake, program: IntakeProgram | None = None):
    return await env.worker("w-a", program or IntakeProgram(acomplete=fake), claim_poll_s=0.2, drive_poll_s=0.3)


async def outbox(env: Env, run: str) -> list[tuple[str, dict]]:
    return await env.sql("SELECT dedupe_key, payload FROM core.outbox WHERE run_id = %s ORDER BY id", (run,))


async def seq_of(env: Env, run: str, kind: str) -> int:
    return (await env.sql("SELECT seq FROM core.events WHERE run_id = %s AND kind = %s ORDER BY seq DESC", (run, kind)))[0][0]


async def attempts(env: Env, run: str) -> list[tuple]:
    return await env.sql("SELECT attempt, status, error FROM core.step_attempts WHERE run_id = %s ORDER BY attempt", (run,))


async def test_a_start_run_row_ends_completed_with_one_result_card_and_the_finish_writes(env):
    fake = Fake(answer=[ok("A p-value is a tail probability.", grounding={"status": "ok", "count": 3})])
    await worker(env, fake)
    run = await start(env, tier="T1", policy="local_only")           # created T1: the model's T0 must overwrite it
    await env.status_is(run, "completed")

    kinds = await env.event_kinds(run)
    for kind in ("run.created", "run.planned", "run.started", "run.classified", "run.completed"):
        assert kinds.count(kind) == 1, kinds
    assert kinds.index("run.planned") < kinds.index("run.started") < kinds.index("run.classified") < kinds.index("run.completed")
    assert await env.sql("SELECT tier FROM core.runs WHERE id = %s", (run,)) == [("T0",)]
    classified = (await env.kinds(run, "run.classified"))[0]
    assert (classified["tier"], classified["degraded"]) == ("T0", False)

    # the outputs are registered under the §8.1 aliases and hold the CAS bytes
    rows = await env.sql("SELECT alias, sha256, kind, revision, attempt, storage FROM core.artifacts WHERE run_id = %s "
                         "ORDER BY alias", (run,))
    assert [(a, k, rev, att, st) for a, _, k, rev, att, st in rows] == [
        (f"art://demo/{run}/intake.t0/answer", "report.md", 1, 1, "cas"),
        (f"art://demo/{run}/intake.t0/classification", "spec.json", 1, 1, "cas")]
    answer = env.blobs.blobs[rows[0][1]].decode()
    assert answer == "A p-value is a tail probability.\n\n— 📚 From your vault (Noetrix, 3 excerpts)"

    # exactly one result card, deduplicated on the step.<end> seq, replying to the owner's message
    cards = await outbox(env, run)
    assert len(cards) == 1
    key, payload = cards[0]
    ended = (await env.sql("SELECT seq FROM core.events WHERE run_id = %s AND kind IN ('step.completed', 'step.succeeded')",
                           (run,)))
    assert key == f"{run}:result:{ended[0][0]}"
    assert (payload["chat_id"], payload["reply_to_message_id"]) == (77, 5)
    assert payload["text"] == answer
    assert (await attempts(env, run))[0][:2] == (1, "succeeded")
    assert all(call["data_policy"] == "local_only" for call in fake.calls) and len(fake.calls) == 2   # the policy passed through


async def test_no_reply_to_means_no_card_at_all(env):
    await worker(env, Fake())
    run = await start(env, reply=False)
    await env.status_is(run, "completed")
    assert await outbox(env, run) == []
    assert await env.count(run, "run.classified") == 1


async def test_an_unavailable_vault_appends_service_degraded_and_shows_in_the_label(env):
    fake = Fake(answer=[ok("From memory.", grounding={"status": "unavailable", "error": "noetrix /search: 503"})])
    await worker(env, fake)
    run = await start(env)
    await env.status_is(run, "completed")
    (event,) = await env.kinds(run, "service.degraded")
    assert event["service"] == "noetrix" and "503" in event["reason"]
    ((_, payload),) = await outbox(env, run)
    assert payload["text"].endswith("— 🧠 Model knowledge: the vault (Noetrix) was unavailable")


@pytest.mark.parametrize("grounding", [{"status": "ok", "count": 1}, {"status": "empty"}, None])
async def test_service_degraded_only_when_the_vault_was_unavailable(env, grounding):
    await worker(env, Fake(answer=[ok("x", grounding=grounding)]))
    run = await start(env)
    await env.status_is(run, "completed")
    assert await env.count(run, "service.degraded") == 0


@pytest.mark.parametrize(("model_tier", "forced"), [("T1", None), ("T2", None), (None, "T2")])
async def test_t1_plus_fails_the_run_with_the_ask_guidance_a_problem_card_and_run_classified(env, model_tier, forced):
    fake = Fake(classify=[ok(parsed={**CLASSIFY_OK, "tier": model_tier})] if model_tier else None)
    await worker(env, fake)
    run = await start(env, forced=forced, text="build me a forecasting pipeline")
    await env.status_is(run, "failed")
    tier = model_tier or forced
    assert "chat.answer" not in fake.roles and (fake.roles == [] if forced else fake.roles == ["intake.classify"])

    (_, status, error) = (await attempts(env, run))[0]
    assert status == "failed" and error["failure"] == "error"
    assert error["message"].startswith(f"tier_unavailable:{tier}:") and "/ask" in error["message"]
    assert await env.count(run, "run.classified") == 1
    assert (await env.kinds(run, "run.classified"))[0]["tier"] == tier
    assert await env.sql("SELECT tier FROM core.runs WHERE id = %s", (run,)) == [(tier,)]
    assert await env.sql("SELECT count(*) FROM core.artifacts WHERE run_id = %s", (run,)) == [(0,)]
    (failed,) = await env.kinds(run, "run.failed")
    assert failed["reason"].startswith("abort:intake.t0:error: tier_unavailable:")

    ((key, payload),) = await outbox(env, run)                        # one problem card, no result card
    assert key == f"{run}:problem:{await seq_of(env, run, 'run.failed')}"
    assert "tier_unavailable" in payload["text"] and "/ask" in payload["text"]


async def test_a_t1_failure_without_reply_to_sends_no_card(env):
    await worker(env, Fake(classify=[ok(parsed={**CLASSIFY_OK, "tier": "T1"})]))
    run = await start(env, reply=False)
    await env.status_is(run, "failed")
    assert await outbox(env, run) == []


async def test_an_engine_error_on_the_answer_fails_the_attempt_and_the_run(env):
    await worker(env, Fake(answer=[engine_error()]))
    run = await start(env)
    await env.status_is(run, "failed")
    (_, status, error) = (await attempts(env, run))[0]
    assert status == "failed" and error["failure"] == "error"
    assert await env.count(run, "run.classified") == 0                # nothing from the finish transaction
    assert [k for k, _ in await outbox(env, run)] == [f"{run}:problem:{await seq_of(env, run, 'run.failed')}"]


async def test_a_quota_pause_raises_a_problem_card_then_the_timeout_retry_resumes_with_quota_returned(env, monkeypatch):
    monkeypatch.setattr(intake, "QUOTA_WAIT_S", 0.4)
    fake = Fake(answer=[quota(), ok("Back again.")])
    await worker(env, fake)
    run = await start(env)
    await env.status_is(run, "completed")

    kinds = await env.event_kinds(run)
    assert kinds.count("run.paused_quota") == 1                       # once per pause, not per retry
    assert kinds.index("run.paused_quota") < kinds.index("run.resumed") < kinds.index("run.completed")
    (resumed,) = await env.kinds(run, "run.resumed")
    assert resumed["reason"] == "quota_returned"
    assert fake.roles == ["intake.classify", "chat.answer", "chat.answer"]
    cards = dict(await outbox(env, run))
    paused_key = f"{run}:problem:{await seq_of(env, run, 'run.paused_quota')}"
    assert "paused" in cards[paused_key]["text"]
    assert [k for k in cards if ":result:" in k] == [f"{run}:result:{await seq_of(env, run, 'step.completed')}"]
    assert len(cards) == 2
    assert (await attempts(env, run))[0][:2] == (1, "succeeded")


async def test_continue_wakes_the_retry_long_before_the_120s_timeout(env):
    fake = Fake(answer=[quota(), ok("Back again.")])
    await worker(env, fake)
    run = await start(env)
    await env.status_is(run, "paused_quota")
    await asyncio.sleep(0.7)                                           # still paused: no silent early retry
    assert fake.roles.count("chat.answer") == 1
    assert await env.sql("SELECT status FROM core.runs WHERE id = %s", (run,)) == [("paused_quota",)]

    conn = await connect(env.dsn)
    async with conn:
        out = await lifecycle.resume(conn, run, actor="owner:1", reason="continue")
        await conn.commit()
    assert out.code == "applied"
    await env.status_is(run, "completed", timeout=15)                  # QUOTA_WAIT_S is 120: only the wake can do this
    assert fake.roles.count("chat.answer") == 2
    assert [r["reason"] for r in await env.kinds(run, "run.resumed")] == ["continue"]   # resume_quota found it running already


async def test_a_drain_during_the_pause_ends_the_attempt_cancelled_with_failure_drained(env):
    await worker(env, Fake(answer=[quota()]))
    run = await start(env)
    await env.status_is(run, "paused_quota")
    conn = await connect(env.dsn)
    async with conn:
        out = await lifecycle.cancel(conn, run, mode="drain", actor="owner:1", reason="cancel")
        await conn.commit()
    assert out.code == "applied"
    await env.status_is(run, "cancelled", timeout=15)
    (_, status, error) = (await attempts(env, run))[0]
    assert status == "cancelled" and error["failure"] == "drained"
    assert await env.count(run, "run.completed") == 0 and await env.count(run, "run.classified") == 0
    assert [r["resumable"] for r in await env.kinds(run, "run.cancelled")] == [True]


class FlakyFinish(IntakeProgram):
    """The first `finish` writes everything and then the database connection is lost (`OperationalError`, a lease loss): the
    transaction rolls back, the worker recovers and the attempt is re-driven. A crash, not a bug: an ordinary exception in
    `finish` fails the run instead (D16, lead review finding 2)."""

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.crashes = 0

    async def run_step(self, ctx):
        result = await super().run_step(ctx)
        real = result.finish

        async def finish(conn, seq):
            await real(conn, seq)
            if self.crashes == 0:
                self.crashes += 1
                raise psycopg.OperationalError("crash in finish: the connection was lost")

        return replace(result, finish=finish)


async def test_a_redrive_after_a_crash_in_finish_writes_one_card_and_issues_no_call_twice(env):
    fake = Fake()
    program = FlakyFinish(acomplete=fake)
    await worker(env, fake, program)
    run = await start(env)
    await env.status_is(run, "completed", timeout=30)
    assert program.crashes == 1
    assert len(await outbox(env, run)) == 1
    assert await env.count(run, "run.classified") == 1
    assert fake.roles == ["intake.classify", "chat.answer"]            # the re-drive replayed both from the journal
    assert await env.sql("SELECT count(*) FROM core.artifacts WHERE run_id = %s", (run,)) == [(2,)]
    assert [(a, s) for a, s, _ in await attempts(env, run)] == [(1, "succeeded")]

