"""Intake: the T0 path (docs/contracts/M2b.md §8; M2b-D12 to D15, D21, D23).

Contract:
- `IntakeProgram` is the `RunProgram` (engine/program.py) the orchestrator runs in M2b. `bootstrap` resolves the run's engines
  snapshot, stores it in the CAS without `resolved_at` (defaults excluded; its digest is `Pins.engines_snapshot`) and returns the
  one-step intake revision (§8.1); the same run gives the same digest. `schedule` is §8.2's table, pure.
- `run_step` classifies (`intake.classify`, call_seq 1, unless `request.tier_forced`), then answers (`chat.answer`, call_seq 2)
  with a route label that is always present (§8.3). Both are durable `llm` calls, L2, retryable on `QuotaExhausted`, with the
  ledger hooks and D23's fixed estimates. A degraded classify (`EngineDegraded`, also when recorded) falls back to
  `rules_classification`. A request above T0 fails with `tier_unavailable:<tier>` and `/ask` guidance (D13). A quota pause is
  D15: `pause_quota` once, then retry at each wake or every 120 s; a drain ends the attempt `cancelled` (`drained`).
- Everything besides the calls is written in the driver's finish transaction (D14): both artifacts, `run.classified`, the
  tier, `service.degraded` when the vault was unavailable, and the result card (dedupe `<run>:result:<seq>`) when the request
  has `reply_to`.
- `rules_classification` is deterministic, never T3, confidence 0.5, `degraded`; the model's route hints and risk flags are
  filtered to `ROUTE_HINTS` and `RISK_FLAGS`, an unknown value listed in `signals["dropped"]`.
"""
from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ds_agents import llm
from ds_agents.artifacts import registry as artifacts
from ds_agents.engine.actions import CompleteRun, FailRun, StartStep
from ds_agents.engine.lifecycle import LIVE_ATTEMPT
from ds_agents.engine.program import Bootstrap, RunSnapshot, StepResult
from ds_agents.engine.substrate import CallSpec, RecordedCallError
from ds_agents.engines import registry
from ds_agents.engines.schema import EnginesSnapshot
from ds_agents.events.append import append_event
from ds_agents.events.calls import CallCollector, LedgerEventHooks
from ds_agents.events.models import AttemptError, OutputEntry
from ds_agents.gateway.cards import RunView, result_t0_card
from ds_agents.outbox import enqueue_tg
from ds_agents.plan.canonical import digest, jcs, nfc, step_key
from ds_agents.plan.ir import ArtifactContract, Budget, GatePolicy, Pins, PlanRevision, RetryPolicy, Step
from ds_agents.plan.selection import Classification

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.engine.program import StepContext
    from ds_agents.plan.ir import Json

__all__ = ["EST", "INTAKE_STEP", "RISK_FLAGS", "ROUTE_HINTS", "STEP_ID", "IntakeProgram", "features", "route_label",
           "rules_classification"]

STEP_ID = "intake.t0"         # M2b-D24: M1's STEP_ID pattern needs a dot, so the step is not "intake"
ROUTE_HINTS = ("empirical", "method", "procedure", "definition", "current_fact", "literature", "owner_context",
               "derivation", "tooling")                       # CONSENSUS D9's question kinds
RISK_FLAGS = ("srm", "leakage", "pii", "external_write", "destructive")   # D8 (SRM, leakage gate at any tier), D17 L3/L4
EST = {"intake.classify": 0.01, "chat.answer": 0.02}          # ponytail: fixed T0 estimates (D23); M3-4's estimator replaces
QUOTA_WAIT_S = 120.0
BUDGET = Budget(usd=0.03, tokens=8000, wall_s=30, tool_calls=0)

INTAKE_STEP = Step(id=STEP_ID, title="Classify and answer", kind="agent_task", agent="intake", resource="interactive",
                   budget=BUDGET, retry=RetryPolicy(max_attempts=1), on_exhausted="abort",
                   outputs=(ArtifactContract(name="classification", kind="spec.json", schema_id="classification.v1"),
                            ArtifactContract(name="answer", kind="report.md", deliverable=True)),
                   side_effect_max="L2")

# --- rules (§8.4) ---------------------------------------------------------------------------------------------------------------
_T1 = ("csv", "excel", "spreadsheet", "dataset", "this data", "my data", "attached", "plot", "chart", "compute", "calculate")
_T2 = ("a/b test", "ab test", "experiment", "causal", "forecast", "train a model", "build a model", "pipeline", "dashboard",
       "report on", "analysis of", "analyse", "analyze")
_HINTS = {
    "empirical": ("data", "dataset", "measured", "observed", "sample"),
    "method": ("which test", "which method", "what method", "approach", "should i use"),
    "procedure": ("how do i", "how to", "steps to"),
    "definition": ("what is", "what are", "define", "meaning of", "difference between"),
    "current_fact": ("latest", "today", "current", "this week", "news", "price of"),
    "literature": ("paper", "studies", "literature", "citation", "research on"),
    "owner_context": ("my project", "our project", "my team", "we use", "our data"),
    "derivation": ("derive", "proof", "prove", "formula for"),
    "tooling": ("python", "pandas", "sql", "numpy", "library", "package", "install", "docker"),
}
_FLAGS = {
    "srm": ("sample ratio", "srm", "a/b", "split traffic"),
    "leakage": ("leak", "leakage", "future data"),
    "pii": ("email address", "phone number", "ssn", "home address", "personal data", "passport"),
    "external_write": ("send an email", "post to", "publish", "upload to", "email them"),
    "destructive": ("delete", "drop table", "wipe", "truncate"),
}
_QUESTION = re.compile(r"^\s*(?:what|why|how|when|where|which|who|is|are|can|does|do|should)\b", re.IGNORECASE)


def _matches(text: str, words: tuple[str, ...]) -> list[str]:
    low = text.lower()
    return [w for w in words if w in low]


def features(text: str, attachments: int = 0) -> dict[str, Json]:
    """chars, lines, attachments, question and the matched keywords (the rules' signals)."""
    matched = {"t1": _matches(text, _T1), "t2": _matches(text, _T2),
               **{f"hint:{k}": _matches(text, v) for k, v in _HINTS.items()},
               **{f"flag:{k}": _matches(text, v) for k, v in _FLAGS.items()}}
    return {"chars": len(text), "lines": text.count("\n") + 1 if text else 0, "attachments": attachments,
            "question": text.rstrip().endswith("?") or _QUESTION.match(text) is not None,
            "matched": {k: v for k, v in matched.items() if v}}


def rules_classification(text: str, attachments: int = 0) -> Classification:
    """T1 for an attachment or a T1 keyword, T2 for a T2 keyword, T0 otherwise; never T3 (D8)."""
    tier = "T1" if attachments or _matches(text, _T1) else "T2" if _matches(text, _T2) else "T0"
    return Classification(tier=tier, confidence=0.5, degraded=True, signals=features(text, attachments),
                          route_hints=tuple(k for k in ROUTE_HINTS if _matches(text, _HINTS[k])),
                          risk_flags=tuple(k for k in RISK_FLAGS if _matches(text, _FLAGS[k])))


def _classification_json(text: str) -> dict[str, Any]:
    """The classifier's validate hook: a reply without a usable tier is nudged once, then degrades to the rules (L-62)."""
    body = json.loads(text)
    _from_model(body, "", 0)
    return body


def _from_model(reply: Mapping[str, Any], text: str, attachments: int) -> Classification:
    """The model's JSON, its vocabularies filtered (unknown values listed in signals["dropped"])."""
    hints = [h for h in reply.get("route_hints", ()) if isinstance(h, str)]
    flags = [f for f in reply.get("risk_flags", ()) if isinstance(f, str)]
    dropped = [v for v in hints if v not in ROUTE_HINTS] + [v for v in flags if v not in RISK_FLAGS]
    signals: dict[str, Json] = {**features(text, attachments)}
    if isinstance(reply.get("signals"), dict):
        signals["model"] = reply["signals"]
    if dropped:
        signals["dropped"] = dropped
    return Classification(tier=reply["tier"], confidence=reply.get("confidence", 0.5),
                          route_hints=tuple(dict.fromkeys(h for h in hints if h in ROUTE_HINTS)),
                          risk_flags=tuple(dict.fromkeys(f for f in flags if f in RISK_FLAGS)), signals=signals)


def route_label(grounding: Mapping[str, Any] | None, profile: str, *, degraded: bool) -> str:
    """§8.3's label; always present (M2a §8.5)."""
    if grounding is None:
        label = f"🧠 Model knowledge ({profile} has no vault grounding)"
    elif grounding.get("status") == "ok":
        label = f"📚 From your vault (Noetrix, {grounding.get('count', 0)} excerpts)"
    elif grounding.get("status") == "empty":
        label = "🧠 Model knowledge: your vault had nothing on this"
    else:
        label = "🧠 Model knowledge: the vault (Noetrix) was unavailable"
    return label + (" · classified by rules" if degraded else "")


class _Drained(Exception):
    """The run drains while the step waits out a quota pause."""


class IntakeProgram:
    def __init__(self, *, acomplete: Callable[..., Awaitable[llm.LLMResult]] = llm.acomplete) -> None:
        self._acomplete = acomplete

    async def bootstrap(self, run: RunSnapshot, blobs: BlobStore) -> Bootstrap:
        """§8.1: the engines snapshot pinned and stored, and the one-step intake revision."""
        snapshot = await registry.resolve_snapshot(registry.current_config(), run.engines_profile)
        pinned = nfc(snapshot.model_dump(mode="json", exclude={"resolved_at"}, exclude_defaults=True))
        sha = await blobs.put_bytes(jcs(pinned))                 # == digest(pinned): M3a §4.7's engines_pin
        goal = str(run.request.get("text", ""))
        revision = PlanRevision(
            run_id=run.run_id, project=run.project_id, revision=1, parent_revision=None, reason="intake", tier=run.tier,
            goal=goal, success_criteria=(), data_policy=run.data_policy,
            pins=Pins(engines_snapshot=sha, cookbooks=(), skills=(), tables=(), images=(),
                      seed_root=int(digest({"goal": goal, "inputs": [], "success_criteria": []})[:13], 16)),
            params={}, inputs=(), budgets=BUDGET, policy=GatePolicy(auto_approve_max_usd=0.03), preregistration=None,
            steps=(INTAKE_STEP,))
        return Bootstrap(revision, f"art://{run.project_id}/sha256/{sha}")

    def schedule(self, run: RunSnapshot) -> tuple:
        """§8.2's table, pure."""
        rev = run.revision
        if rev is None:
            return ()
        mine = [a for a in run.attempts if a.step_id == STEP_ID]

        def start(attempt: int) -> StartStep:
            return StartStep(step_id=STEP_ID, revision=1, attempt=attempt, resource="interactive",
                             step_key=step_key(plan=rev, step_id=STEP_ID, inputs={}, image=None), inputs=(), image=None)

        if not mine:
            return (start(1),)
        a = mine[-1]
        if a.status in LIVE_ATTEMPT:
            if a.substrate_ref in run.attached:
                return ()
            return (StartStep(step_id=STEP_ID, revision=a.revision, attempt=a.attempt, resource=a.resource,
                              step_key=a.step_key, inputs=(), image=None, resume=True),)
        if a.status == "succeeded":
            return (CompleteRun(revision=1, status="completed", reason="answered"),)
        if a.status == "failed":
            return (FailRun(revision=1, reason=f"abort:{STEP_ID}:{a.error.failure if a.error else 'error'}", step_id=STEP_ID),)
        if a.status == "cancelled" and run.status != "draining" and not run.drain_requested:
            return (start(a.attempt + 1),)
        return ()

    async def run_step(self, ctx: StepContext) -> StepResult:
        """§8.3: classify, refuse above T0, answer with a route label; the writes go to the finish transaction (D14)."""
        run = ctx.run
        text = str(run.request.get("text", ""))
        attachments = len(run.request.get("attachments") or ())
        engines = await self._engines(ctx)
        try:
            forced = run.request.get("tier_forced")
            if forced:
                cls = Classification(tier=forced, confidence=1.0, forced=True, signals=features(text, attachments))
            else:
                cls = await self._classify(ctx, engines, text, attachments)
            if cls.tier != "T0":
                message = (f"tier_unavailable:{cls.tier}: this request needs a {cls.tier} run, which is not built yet; "
                           "/ask <question> answers it directly")
                return StepResult("failed", error=AttemptError(failure="error", message=message),
                                  finish=self._classified(ctx, cls))
            messages: list[dict[str, str]] = [{"role": "user", "content": text}]
            if cls.degraded:
                messages.insert(0, {"role": "system", "content": "Begin with one line saying the request was classified by "
                                                                 "rules because the classifier was unavailable."})
            reply = await self._call(ctx, engines, "chat.answer", 2, messages)
        except _Drained:
            return StepResult("cancelled", error=AttemptError(failure="drained", message="drained while paused for quota"))
        grounding = reply.get("grounding")
        label = route_label(grounding, engines.profile, degraded=cls.degraded)
        answer = str(reply.get("text", ""))
        cls_bytes = jcs(nfc(cls.model_dump(mode="json")))
        answer_bytes = f"{answer}\n\n— {label}".encode()
        shas = {"classification": await ctx.blobs.put_bytes(cls_bytes), "answer": await ctx.blobs.put_bytes(answer_bytes)}
        sizes = {"classification": len(cls_bytes), "answer": len(answer_bytes)}
        base = f"art://{run.project_id}/{run.run_id}/{STEP_ID}"
        outputs = tuple(OutputEntry(name=name, alias=f"{base}/{name}", sha256=shas[name])
                        for name in ("classification", "answer"))
        unavailable = grounding is not None and grounding.get("status") not in ("ok", "empty")
        classified = self._classified(ctx, cls)

        async def finish(conn: AsyncConnection, seq: int) -> None:
            for out, kind, media in zip(outputs, ("spec.json", "report.md"), ("application/json", "text/markdown"), strict=True):
                await artifacts.register(conn, alias=out.alias, sha256=out.sha256, kind=kind, media_type=media,
                                         size_bytes=sizes[out.name], revision=1, attempt=ctx.attempt, storage="cas",
                                         location=f"sha256/{out.sha256[:2]}/{out.sha256[2:4]}/{out.sha256}", actor="agent:intake")
            await classified(conn, seq)
            if unavailable:
                await append_event(conn, run.run_id, "service.degraded", actor="agent:intake", level="warn",
                                   data={"service": "noetrix", "reason": str(grounding.get("error", "unavailable"))[:300]})
            reply_to = run.request.get("reply_to")
            if reply_to:
                view = RunView(id=run.run_id, title=run.title, tier=cls.tier, status="completed")
                card = result_t0_card(reply_to["chat_id"], view, answer=answer, route_label=label, console_url=None,
                                      reply_to_message_id=reply_to["message_id"])
                await enqueue_tg(conn, card, dedupe_key=f"{run.run_id}:result:{seq}", run_id=run.run_id)

        return StepResult("succeeded", outputs=outputs, finish=finish)

    @staticmethod
    def _classified(ctx: StepContext, cls: Classification) -> Callable[[AsyncConnection, int], Awaitable[None]]:
        async def finish(conn: AsyncConnection, seq: int) -> None:
            await append_event(conn, ctx.run.run_id, "run.classified", actor="agent:intake",
                               data=cls.model_dump(mode="json"), step_id=STEP_ID, attempt=ctx.attempt)
            await conn.execute("UPDATE core.runs SET tier = %s, updated_at = now() WHERE id = %s", (cls.tier, ctx.run.run_id))
        return finish

    @staticmethod
    async def _engines(ctx: StepContext) -> EnginesSnapshot:
        """The run's snapshot, read back from the CAS; it was stored without resolved_at (B-9)."""
        ref = ctx.run.engines_snapshot or ""
        data = json.loads(await ctx.blobs.get_bytes(ref.rsplit("/", 1)[-1]))
        return EnginesSnapshot.model_validate({**data, "resolved_at": ""})

    async def _classify(self, ctx: StepContext, engines: EnginesSnapshot, text: str, attachments: int) -> Classification:
        charter = (Path(__file__).parent / "charters" / "intake.md").read_text(encoding="utf-8")
        messages = [{"role": "system", "content": charter}, {"role": "user", "content": text}]
        try:
            reply = await self._call(ctx, engines, "intake.classify", 1, messages, validate=_classification_json)
        except llm.EngineDegraded:
            return rules_classification(text, attachments)
        except RecordedCallError as error:              # a re-drive of a degraded classify: the journal recorded it
            if error.error.get("type") == "EngineDegraded":
                return rules_classification(text, attachments)
            raise
        body = reply.get("parsed")
        if not isinstance(body, dict):
            body = json.loads(str(reply.get("text", "")))
        return _from_model(body, text, attachments)

    async def _call(self, ctx: StepContext, engines: EnginesSnapshot, role: str, seq: int,
                    messages: list[dict[str, str]], validate: Callable[[str], Any] | None = None) -> dict[str, Any]:
        """One durable llm call; QuotaExhausted pauses the run once and retries at each wake or every 120 s (D15)."""
        run = ctx.run
        spec = CallSpec(run_id=run.run_id, revision=ctx.plan.revision, step_id=STEP_ID, attempt=ctx.attempt, call_seq=seq,
                        step_key=ctx.step_key, kind="llm", name=role, side_effect="L2",
                        request={"role": role, "messages": messages, "profile": engines.profile, "data_policy": run.data_policy},
                        retryable=(llm.QuotaExhausted,))
        paused = False
        while True:
            collector = CallCollector()

            async def thunk(collector: CallCollector = collector) -> Json:
                result = await self._acomplete(role, messages, engines=engines, data_policy=run.data_policy,
                                               run_id=run.run_id, step_id=STEP_ID, observer=collector, validate=validate)
                parsed = result.parsed if isinstance(result.parsed, dict | list) else None
                return {"text": result.text, "parsed": parsed, "grounding": result.grounding}

            hooks = LedgerEventHooks(ctx.ledger, collector, ctx.blobs, estimate={"llm_usd": EST[role], "llm_calls": 1})
            try:
                reply = await ctx.durable_call(spec, thunk, hooks=hooks)
            except llm.QuotaExhausted as error:
                if not paused:
                    await ctx.pause_quota(f"{role}: every engine is out of quota ({error})"[:500])
                    paused = True
                if await ctx.wait_run(QUOTA_WAIT_S) == "draining":
                    raise _Drained() from error
                continue                                # running (/continue) or the timeout: retry
            if paused:
                await ctx.resume_quota()
            return reply
