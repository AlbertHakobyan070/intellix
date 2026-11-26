"""Intake: the T0 path (docs/contracts/M2b.md §8; M2b-D12 to D15, D21, D23) and the T1 path (docs/contracts/M4b.md §3.1, §3.3).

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
- T1 (M4b §3.1) is on when `IntakeProgram(t1=T1Support(...))` is given; without it a request above T0 fails `tier_unavailable`
  as in M2b. The classify call's system message is the charter, then `t1_catalogue_block(catalogue)`. A T1 request is selected by
  compiling: each of `t1_candidates(cls, catalogue)` is compiled (revision 2, no model call); `NeedsAnswers` opens a params batch
  per round (M4b Revision 29 ruling 1), at most `T1_MAX_PARAM_ROUNDS` = 3 per candidate: slot
  `<step>:<attempt>:t1_params:<cookbook>` for round 0 and `...:<cookbook>:<r>` for round r >= 1, sentinel `not_sure` (M4b-D4);
  each compile gets every answer so far. A `not_sure` fails `t1_params_unanswered`; a round that asks an answered param, or a
  compile that still asks after round 3, fails `t1_params_unsettled`. `typed_answer` turns a typed `column_list` answer into its
  comma-separated items (T1 and T2); a text with no item left stays text, refused C003. `Invalid` goes to
  `selection.rationale` as `<id>:<code>`, and when none compiles the `t1_none` card asks `ask` (a T0 answer, route
  `t1_none:ask`) or `cancel`. A `json` param is never asked (M4b Revision 31 F1): when a candidate's compile (any round) asks
  one, intake asks nothing for it and tries no other candidate. With `T2Support` and no pin, the same attempt continues on the
  T2 path below (blob check, `plan_t2`, call_seq 2 on; the T1 path made no call after classify), its classification T2 with
  `signals["escalated"] = "t1_param_unaskable:<cookbook>.<param>"` in `run.classified` and `<cookbook>.<param>` in its
  `missing_params` (once), and the stored selection's rationale starts `<cookbook>:t1_param_unaskable:<param>; `; its plan
  gate is opened manually (`open_plan_gate(..., manual=True)`, never auto-approved: the owner approves the planner-written
  claims, which lock at the gate) with the card line `ESCALATED_NOTE` (`notes`), and no accepted card (L-164 R1 to R3).
  Without `T2Support`, for a pin, or for a forced T1 (`/task`, `tier_forced` T1, L-164 R6: the owner chose T1's caps), the
  step fails `error` `t1_param_unaskable: <cookbook>.<param> needs the planner (/plan)`. A defaulted param is never asked.
  A compiled plan is proposed in the finish transaction: outputs and the `_run` aliases at (0, 0), `run.classified`,
  `plan.revision_proposed`, `open_plan_gate`, and for an auto-approved plan with `reply_to` the accepted card, except for
  `eda.data_card` (`engine.ingest.DATA_CARD`), whose result card is the data card (M4b Revision 30 item 1).
  `schedule` then waits for the gate (§3.3).
  A pinned request (`RunRequest.cookbook`, M7 §32.6; ADR-0018 3.2) skips classification: no rules and no model call; its
  `Classification` is T1, forced, the pin as its one candidate and no params (under `redacted` a param may hold a flagged
  column's real name, M7 §32.4, and `run.classified` is shown by the events api), `signals` `{"selection": "owner_pinned"}`.
  A pin that is not a `stable`, `tier_min` T1 cookbook of `T1Support.catalogue` (§32.12 ruling 3) fails the step `error`
  `cookbook_unbindable: <cookbook> is not a stable T1 cookbook` before any compile. Its one selection is
  `PlannerSelection(tier="T1", cookbooks=(CookbookSelection(id=cookbook, params=RunRequest.params),), rationale=OWNER_PINNED)`,
  compiled and asked for params as above, recorded with that rationale (so the plan records `selection: owner_pinned`).
  An `Invalid` pinned compile fails the step `error`: with a C005, `cookbook_unbindable: <the first C005's message>`, else
  `<code>: <message>` of the first violation; it never falls back to classification or to the `t1_none` card.
  Without `T1Support` a pin fails `tier_unavailable:T1`, as a T1 request does.
  Neither `t1_catalogue_block` nor `t1_candidates` offers a cookbook whose `match` intents and keywords are both empty
  (`eda.data_card`): only a pin reaches it (M4b Revision 30 item 1).
  The T1 `CompileRequest` pins the prompts (M5b Revision 10 item 5): `prompts=prompt_digests(T1Support.charters_dir)`, None
  meaning the package's `agents/charters`, the folder `RuntimeDeps` reads, so a charter changed after compile fails the step
  `prompt_changed:<name>`.
- T2 (docs/contracts/M5b.md §4, Revision 10 items 6 and 9; M5a §10.2) is on when `IntakeProgram(t2=T2Support(...))` is given;
  without it a T2 request fails `tier_unavailable:T2` as before. `T2Support` is frozen: `planner` (`PlannerDeps`, whose
  `gate_policy` is the run's T2 policy: the only place it lives), `runtime` (`RuntimeDeps`, what `attempt_calls` takes; its
  catalogue is `plan_t2`'s) and `policy` (`PolicyContext`). A request classified T2, or forced T2 (`/plan`: classify still
  runs and the tier stays forced, as for T1), first checks that every `RunFile`'s blob is in the CAS (`input_missing:files.<i>:
  <BlobNotFound>` otherwise, and no call), then runs `planner.plan_t2` in this attempt with `calls =
  runtime.attempt_calls(ctx, t2.runtime, next_seq=itertools.count(2).__next__)`: one counter per drive, classify being call_seq
  1, and the order of the planner's calls a pure function of the replayed replies, so a re-drive replays every call and issues
  none. The planning calls run under `T2_PLAN_BUDGET` (M5b Revision 12 A6), and each one's fenced issue transaction first runs
  `_classified`'s tier UPDATE, before its reservation: a run created T0 (a chat request) then reserves under the T2 run caps,
  the write commits with the first plan call's issue row, and a re-drive's repeat is a no-op. Every T2 finish is the
  classified finish plus `calls.events()` (the plan pass's `critic.verdict`, `service.degraded` and
  `security.injection_suspect`), appended with `step_id` intake.t0 and this attempt. The outcome:
  - `proposed`: the outputs `classification` and `selection` (the recorded `PlannerSelection`, which `planner.catalogue_loader`
    recompiles a replan from), the `_run` inputs, `plan.revision_proposed` and `gates.open_plan_gate(..., tier="T2",
    parent=<revision 1>, review=outcome.review, notes=..., manual=...)` (idempotent: a retried finish opens no second gate;
    `notes` only for an escalated run, above; `manual` also for any plan that sets a `json` param of its cookbook, since the
    planner wrote it and the owner approves it, the review finding on the direct `/plan` route). No accepted card;
  - `none`: the output `classification` only, and with `reply_to` the `t2_none_card` (dedupe `<run>:result:<seq>`);
    `schedule` then ends the run `cancelled`, reason `t2_none`;
  - `cancelled` (a `not_sure` answer): failed `error`, `t2_params_unanswered: <cookbook>.<param>:not_sure`, as T1's;
  - `PlannerError`: failed `error` with exactly its code (`t2_engine_error:plan.draft`, M5a Revision 19 ruling 3);
    `AttemptEnded`: its own status, failure and message; `BudgetExceeded`: failed `budget`; any other `llm.EngineError`
    (`EngineDegraded`, `EngineSkipped`, `QuotaExhausted`): failed `error`; both with the journal's scrubbed message. Nothing else
    is caught: `StepCancelled`, `Fenced`, `LeaseLost`, `WorkerStopping`, a lost database, `RecordedCallError` and
    `StepKindUnavailable` propagate. T3 stays `tier_unavailable:T3`.
- Pure helpers: `input_name`, `input_names`, `kind_for`, `t1_candidates`, `match_candidates`, `t1_catalogue_block`,
  `typed_answer`.
"""
from __future__ import annotations

import itertools
import json
import os
import re
import unicodedata
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ds_agents import llm
from ds_agents.agents.prompts import prompt_digests
from ds_agents.artifacts import registry as artifacts
from ds_agents.artifacts.cas import BlobNotFound
from ds_agents.engine import gates
from ds_agents.engine.actions import CompleteRun, FailRun, StartStep
from ds_agents.engine.ingest import DATA_CARD
from ds_agents.engine.lifecycle import LIVE_ATTEMPT
from ds_agents.engine.program import Bootstrap, QuestionAnswer, QuestionBatch, QuestionItem, RunSnapshot, StepResult
from ds_agents.engine.questions import NOT_SURE_CONSEQUENCE, batch_id, default_value, param_ask
from ds_agents.engine.state import question_id
from ds_agents.engine.substrate import CallSpec, RecordedCallError, _failure
from ds_agents.engines import registry
from ds_agents.engines.ledger import BudgetExceeded
from ds_agents.engines.schema import EnginesSnapshot
from ds_agents.events.append import append_event
from ds_agents.events.calls import CallCollector, LedgerEventHooks
from ds_agents.events.models import AttemptError, OutputEntry
from ds_agents.gateway.cards import RunView, result_t0_card, t1_accepted_card, t2_none_card
from ds_agents.outbox import enqueue_tg
from ds_agents.payloads import DROP_MEDIA_TYPES, RunFile, RunRequest, cut_chars
from ds_agents.plan.canonical import digest, jcs, nfc, plan_digest, step_key
from ds_agents.plan.catalogue import Catalogue
from ds_agents.plan.compiler import OWNER_PINNED, Compiled, CompileRequest, Invalid, NeedsAnswers, ParamQuestion, compile_plan
from ds_agents.plan.ir import ArtifactContract, Budget, GatePolicy, Pins, PlanRevision, RetryPolicy, RunInput, Step
from ds_agents.plan.selection import Classification, CookbookCandidate, CookbookSelection, PlannerSelection, t1_selection

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.agents.planner import PlannerDeps, PlannerOutcome
    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.engine.program import StepContext
    from ds_agents.engine.runtime import AttemptCalls, RuntimeDeps
    from ds_agents.plan.cookbooks import CookbookSpec
    from ds_agents.plan.ir import Json
    from ds_agents.plan.policy import PolicyContext

__all__ = ["EST", "INTAKE_STEP", "NOT_SURE", "RISK_FLAGS", "ROUTE_HINTS", "STEP_ID", "T1_MAX_PARAM_ROUNDS", "T2_PLAN_BUDGET",
           "IntakeProgram", "T1Support", "T2Support",
           "features",
           "input_name", "input_names", "kind_for", "match_candidates", "route_label", "rules_classification", "t1_candidates",
           "t1_catalogue_block", "typed_answer"]

STEP_ID = "intake.t0"         # M2b-D24: M1's STEP_ID pattern needs a dot, so the step is not "intake"
ROUTE_HINTS = ("empirical", "method", "procedure", "definition", "current_fact", "literature", "owner_context",
               "derivation", "tooling")                       # CONSENSUS D9's question kinds
RISK_FLAGS = ("srm", "leakage", "pii", "external_write", "destructive")   # D8 (SRM, leakage gate at any tier), D17 L3/L4
EST = {"intake.classify": 0.01, "chat.answer": 0.02}          # ponytail: fixed T0 estimates (D23); M3-4's estimator replaces
QUOTA_WAIT_S = 120.0
NOT_SURE = "not_sure"                                         # M4b-D4's sentinel default of a question with none
ESCALATED_NOTE = "Planned (T2): this request needs claims written by the planner"   # M4b Rev 31 F1 item 2 (L-164 R3)
T1_MAX_PARAM_ROUNDS = 3                                       # M4b Revision 29 ruling 1: equal to T2's MAX_PARAM_ROUNDS
BUDGET = Budget(usd=0.03, tokens=8000, wall_s=30, tool_calls=0)
# T2 planning (draft, review and 3 repairs at frontier price, ~$0.09 reserved per draft) runs under its own budget: INTAKE_STEP's
# T0 budget is in revision 1's digest, and its $0.03 cap refuses the first frontier `plan.draft` (M5-11 review).
T2_PLAN_BUDGET = Budget(usd=1.0, tokens=400_000, wall_s=600, tool_calls=0)

INTAKE_STEP = Step(id=STEP_ID, title="Classify and answer", kind="agent_task", agent="intake", resource="interactive",
                   budget=BUDGET, retry=RetryPolicy(max_attempts=1), on_exhausted="abort",
                   outputs=(ArtifactContract(name="classification", kind="spec.json", schema_id="classification.v1"),
                            ArtifactContract(name="answer", kind="report.md", optional=True, deliverable=True),
                            ArtifactContract(name="selection", kind="spec.json", schema_id="planner_selection.v1",
                                             optional=True)),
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


def rules_classification(text: str, attachments: int = 0, catalogue: Catalogue | None = None) -> Classification:
    """T1 for an attachment or a T1 keyword, T2 for a T2 keyword, T0 otherwise; never T3 (D8). With a catalogue it also carries
    `match_candidates` (M4b §3.1 step 1)."""
    tier = "T1" if attachments or _matches(text, _T1) else "T2" if _matches(text, _T2) else "T0"
    return Classification(tier=tier, confidence=0.5, degraded=True, signals=features(text, attachments),
                          cookbook_candidates=() if catalogue is None else match_candidates(text, catalogue),
                          route_hints=tuple(k for k in ROUTE_HINTS if _matches(text, _HINTS[k])),
                          risk_flags=tuple(k for k in RISK_FLAGS if _matches(text, _FLAGS[k])))


# --- the T1 catalogue and the pure helpers (M4b §3.1) -----------------------------------------------------------------------

def _t1_specs(catalogue: Catalogue) -> list[CookbookSpec]:
    """The cookbooks a T1 run may use: `stable` with `tier_min` T1, sorted by id."""
    return [spec for _, loaded in sorted(catalogue.cookbooks.items())
            if (spec := loaded.spec).status == "stable" and spec.tier_min == "T1"]


def _classifiable(spec: CookbookSpec) -> bool:
    """Classification may pick a cookbook only when its `match` has an intent or a keyword: one with both empty (`eda.data_card`)
    is reached by a pin alone (M4b Revision 30 item 1)."""
    return bool(spec.match.intents or spec.match.keywords)


def t1_catalogue_block(catalogue: Catalogue) -> str:
    """The classify prompt's catalogue block: one JSON line per classifiable T1 cookbook (id, title, `match` keywords, params), a
    pure function of the catalogue."""
    lines = ["T1 catalogue. In `cookbook_candidates` use only these ids, best first; each line is one cookbook:"]
    for spec in filter(_classifiable, _t1_specs(catalogue)):
        params = [{"name": name, "type": p.type, "required": bool(p.required or p.required_if is not None),
                   "default": p.default if "default" in p.model_fields_set else None} for name, p in spec.params.items()]
        lines.append(json.dumps({"id": spec.id, "title": spec.title, "keywords": list(spec.match.keywords), "params": params},
                                ensure_ascii=False, sort_keys=True))
    return "\n".join(lines)


def _has_term(low: str, term: str) -> bool:
    return any(re.search(rf"(?<![a-z0-9]){re.escape(variant)}(?![a-z0-9])", low)
               for variant in {term.lower(), term.lower().replace("_", " ")})


def match_candidates(text: str, catalogue: Catalogue) -> tuple[CookbookCandidate, ...]:
    """The degraded classify's candidates: the T1 cookbooks with a keyword or intent hit in `text`, the score being the hits over
    the distinct keywords and intents, best first, ties by id."""
    low = text.lower()
    found = []
    for spec in _t1_specs(catalogue):
        terms = list(dict.fromkeys([*spec.match.keywords, *spec.match.intents]))
        hits = sum(_has_term(low, term) for term in terms)
        if hits:
            found.append(CookbookCandidate(id=spec.id, score=hits / len(terms)))
    return tuple(sorted(found, key=lambda c: (-c.score, c.id)))


def t1_candidates(cls: Classification, catalogue: Catalogue) -> tuple[str, ...]:
    """The candidates `t1_selection` would accept (in the catalogue, `stable`, `tier_min` T1) and classification may pick, in the
    classification's order."""
    usable = {spec.id for spec in _t1_specs(catalogue) if _classifiable(spec)}
    return tuple(c.id for c in cls.cookbook_candidates if c.id in usable)


def input_name(file_name: str, n: int = 1) -> str:
    """A run input's name for a file (§3.1): the stem NFKD-folded to ASCII, lower case, runs of other characters one `_`, `file`
    when empty, `f_` first when it does not start with a letter, cut to 36 characters; then `_<n>` for the n-th file (n >= 2)."""
    stem = os.path.splitext(file_name)[0]
    folded = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
    name = re.sub(r"[^a-z0-9]+", "_", folded.lower()).strip("_") or "file"
    if not re.match(r"[a-z]", name):
        name = "f_" + name
    return name[:36] + (f"_{n}" if n >= 2 else "")


def input_names(file_names: Sequence[str]) -> list[str]:
    """`input_name` over the files of a request: the n-th file of one name is numbered n, and a number already taken by another
    file's name is skipped, so the names are unique."""
    seen: dict[str, int] = {}
    taken: set[str] = set()
    names = []
    for file_name in file_names:
        base = input_name(file_name)
        n = seen.get(base, 0) + 1
        while (name := input_name(file_name, n)) in taken:
            n += 1
        seen[base] = n
        taken.add(name)
        names.append(name)
    return names


_TABULAR = {DROP_MEDIA_TYPES[suffix] for suffix in (".csv", ".tsv", ".xlsx")}


def kind_for(media_type: str) -> str:
    """The artifact kind of an input file: CSV, TSV and XLSX are `dataset.tabular`, Parquet `table.parquet`, else `file.blob`."""
    media = media_type.split(";", 1)[0].strip().lower()
    return "dataset.tabular" if media in _TABULAR else "table.parquet" if media == DROP_MEDIA_TYPES[".parquet"] else "file.blob"


@dataclass(frozen=True)
class T1Support:
    """What the T1 path needs (the orchestrator wires it): the content catalogue, the policy context the compiler reads, the pin
    file's current image ids (read when a compile starts), the two question timeouts (`questions.timeout_s`,
    `t1.none_timeout_s`), the charters folder the compile pins (None: the package's `agents/charters`), and `rows_seen`, the
    reader of M7 section 32.9's fact (`(run_id, inputs) -> names`, `artifacts.rows_viewed.rows_seen_before_lock` on its own
    connection), awaited immediately before each compile; None only where no database is wired (`dsa replay --audit`), and
    then the compile records no fact."""
    catalogue: Catalogue
    policy: PolicyContext
    images: Callable[[], Mapping[str, str]]
    params_timeout_s: int = 14400
    none_timeout_s: int = 3600
    charters_dir: Path | None = None
    rows_seen: Callable[[str, Sequence[RunInput]], Awaitable[tuple[str, ...]]] | None = None


@dataclass(frozen=True)
class T2Support:            # built by orchestrator._default_program and by cli_replay._audit (M5b Revision 10 item 6)
    planner: PlannerDeps    # agents/planner.py; its gate_policy is the run's T2 policy (Revision 10 item 9)
    runtime: RuntimeDeps    # what runtime.attempt_calls(ctx, deps, *, next_seq) takes; its catalogue is plan_t2's
    policy: PolicyContext   # orchestrator._policy_context(); plan_t2 replaces its gate_policy with planner's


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
    candidates: list[CookbookCandidate] = []
    raw = reply.get("cookbook_candidates")
    for item in raw if isinstance(raw, list) else ():
        cid, score = (item.get("id"), item.get("score")) if isinstance(item, dict) else (None, None)
        if (isinstance(cid, str) and isinstance(score, int | float) and not isinstance(score, bool) and 0 <= score <= 1
                and cid not in {c.id for c in candidates}):
            candidates.append(CookbookCandidate(id=cid, score=score))
        else:
            dropped.append(str(cid if isinstance(item, dict) else item)[:80])
    given = reply.get("params") if isinstance(reply.get("params"), dict) else {}
    params = {k: v for k, v in given.items() if isinstance(k, str) and isinstance(v, dict)}
    dropped += [str(k)[:80] for k in given if k not in params]
    missing = reply.get("missing_params")
    if dropped:
        signals["dropped"] = dropped
    return Classification(tier=reply["tier"], confidence=reply.get("confidence", 0.5), cookbook_candidates=tuple(candidates),
                          params=params,
                          missing_params=tuple(m for m in missing if isinstance(m, str)) if isinstance(missing, list) else (),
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


class _Unanswered(Exception):
    """A params answer is the `not_sure` sentinel (chosen or defaulted), or has no value: the attempt fails (M4b-D4)."""


def _answer_value(cookbook_id: str, q: ParamQuestion, answer: QuestionAnswer) -> Json:
    """What an owner's answer gives the param: `true`/`false` for a bool, the option for an enum, else the typed value (a
    defaulted free-text answer is its decoded JSON, as `questions.default_value` makes it)."""
    if answer.option == NOT_SURE or answer.value == NOT_SURE or (answer.option is None and answer.value is None):
        raise _Unanswered(f"t1_params_unanswered: {cookbook_id}.{q.param} was not answered")
    if q.type == "bool" and answer.option in ("true", "false"):
        return answer.option == "true"
    if q.options:
        return answer.option
    return typed_answer(q, answer.value if answer.value is not None else default_value((), str(answer.option)))


def typed_answer(q: ParamQuestion, value: Json) -> Json:
    """M4b Revision 29 ruling 3: a `column_list` answer typed as text (`A, B`) is its comma-separated items, each stripped, the
    empty ones dropped. A text with no item left (`,`) is kept as typed, so the compile refuses it with C003 (a list of strings
    is expected) rather than compiling an empty list; anything else is kept as given."""
    if q.type == "column_list" and isinstance(value, str):
        return [s.strip() for s in value.split(",") if s.strip()] or value
    return value


async def _register(conn: AsyncConnection, ctx: StepContext, out: OutputEntry, kind: str, media_type: str, size: int, *,
                    run_input: bool = False) -> None:
    """One artifact of the finish transaction: a step output at (1, attempt), or a `_run` input at (0, 0)."""
    await artifacts.register(conn, alias=out.alias, sha256=out.sha256, kind=kind, media_type=media_type, size_bytes=size,   # type: ignore[arg-type]
                             revision=0 if run_input else 1, attempt=0 if run_input else ctx.attempt, storage="cas",
                             location=f"sha256/{out.sha256[:2]}/{out.sha256[2:4]}/{out.sha256}", actor="agent:intake")


_SET_TIER = "UPDATE core.runs SET tier = %s, updated_at = now() WHERE id = %s"     # `_classified`'s statement


class _TierFirst:
    """`ctx.ledger` for the T2 planning calls: every reservation first runs `_SET_TIER` on the call's issue transaction (lead
    ruling on the M5-11 re-review). The substrate opens that transaction with the attempt's fence, so `PgLedger.caps` reads the
    T2 run caps, a stale worker's write is fenced out with its issue, and the write commits with the first plan call's issue row,
    before its reservation and its provider request; a re-drive's repeat is a no-op."""

    def __init__(self, ledger: Any, run_id: str, tier: str) -> None:
        self._ledger, self._run_id, self._tier = ledger, run_id, tier

    async def reserve(self, conn: AsyncConnection | None, **kw: Any) -> None:
        if conn is not None:                            # None: FakeSubstrate, which has no database (M1 §9.3)
            await conn.execute(_SET_TIER, (self._tier, self._run_id))
        await self._ledger.reserve(conn, **kw)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ledger, name)


class _PlanBudget:
    """`ctx` as the T2 planning calls see it: `step` with the T2 planning budget (what `attempt_calls` reads for its caps and wall
    rule) and `ledger` moving the run to the classification's tier first (`_TierFirst`)."""

    def __init__(self, ctx: StepContext, tier: str) -> None:
        self._ctx = ctx
        self.step = ctx.step.model_copy(update={"budget": T2_PLAN_BUDGET})
        self.ledger = _TierFirst(ctx.ledger, ctx.run.run_id, tier)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ctx, name)


class IntakeProgram:
    def __init__(self, *, acomplete: Callable[..., Awaitable[llm.LLMResult]] = llm.acomplete,
                 t1: T1Support | None = None, t2: T2Support | None = None) -> None:
        self._acomplete, self._t1, self._t2 = acomplete, t1, t2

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
            if run.tier not in ("T1", "T2"):
                return (CompleteRun(revision=1, status="completed", reason="answered"),)
            proposal = getattr(run, "proposal", "none")               # PlanSnapshot.proposal (§3.3); a plain snapshot has none
            if proposal == "rejected":
                return (CompleteRun(revision=1, status="cancelled", reason="plan_rejected"),)
            if proposal == "none" and not any(o.name == "selection" for o in a.outputs):
                # T1: the t1_none card's cancel; T2: the planner found no workflow (M5b §4, Revision 11 B5)
                reason = "t2_none" if run.tier == "T2" else "no_t1_cookbook"
                return (CompleteRun(revision=1, status="cancelled", reason=reason),)
            return ()                                                 # gated: the decision wakes the driver; or between ticks
        if a.status == "failed":
            return (FailRun(revision=1, reason=f"abort:{STEP_ID}:{a.error.failure if a.error else 'error'}", step_id=STEP_ID),)
        if a.status == "cancelled" and run.status != "draining" and not run.drain_requested:
            return (start(a.attempt + 1),)
        return ()

    async def run_step(self, ctx: StepContext) -> StepResult:
        """§8.3: classify, refuse above T0, answer with a route label; the writes go to the finish transaction (D14)."""
        run = ctx.run
        text = str(run.request.get("text", ""))
        attachments = len(run.request.get("attachments") or ()) + len(run.request.get("files") or ())
        engines = await self._engines(ctx)
        try:
            forced = run.request.get("tier_forced")
            pinned = run.request.get("cookbook")
            if pinned is not None:                                    # M7 §32.6: the owner's pin; nothing is classified
                cls = Classification(tier="T1", confidence=1.0, forced=True, signals={"selection": OWNER_PINNED},
                                     cookbook_candidates=(CookbookCandidate(id=pinned, score=1.0),))   # no params: §32.4
            elif forced == "T1" and self._t1 is not None:             # M4b-D3: classify still runs, the tier stays forced
                found = await self._classify(ctx, engines, text, attachments)
                cls = found.model_copy(update={"tier": "T1", "confidence": 1.0, "forced": True})
            elif forced == "T2" and self._t2 is not None:             # M5b §4 (/plan): as T1's forced rule
                found = await self._classify(ctx, engines, text, attachments)
                cls = found.model_copy(update={"tier": "T2", "confidence": 1.0, "forced": True})
            elif forced:
                cls = Classification(tier=forced, confidence=1.0, forced=True, signals=features(text, attachments))
            else:
                cls = await self._classify(ctx, engines, text, attachments)
            if cls.tier == "T1" and self._t1 is not None:
                chosen = await self._t1_select(ctx, cls, text, engines)
                if isinstance(chosen, StepResult):
                    return chosen
                cls = chosen                                          # the t1_none card's `ask`: answered at T0
            elif cls.tier == "T2" and self._t2 is not None:
                return await self._t2_plan(ctx, cls)
            elif cls.tier != "T0":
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
            await conn.execute(_SET_TIER, (cls.tier, ctx.run.run_id))
        return finish

    # --- the T1 path (§3.1) -----------------------------------------------------------------------------------------------

    async def _t1_select(self, ctx: StepContext, cls: Classification, text: str,
                         engines: EnginesSnapshot) -> StepResult | Classification:
        """Select by compiling: the first candidate whose compile gives a plan (asking its params in rounds when it needs them).
        A StepResult ends the attempt; a Classification (tier T0) is the `t1_none` card's `ask`."""
        t1, run = self._t1, ctx.run
        files = tuple(RunFile.model_validate(f) for f in run.request.get("files") or ())
        inputs = tuple(
            RunInput(name=name, kind=kind_for(f.media_type), sha256=f.ref.rsplit("/", 1)[-1],      # type: ignore[arg-type]
                     alias=f"art://{run.project_id}/{run.run_id}/_run/{name}")
            for name, f in zip(input_names([f.file_name for f in files]), files, strict=True))
        by_name = dict(zip(input_names([f.file_name for f in files]), files, strict=True))   # compiler sorts by name
        images = dict(t1.images())
        prompts = prompt_digests(t1.charters_dir or Path(__file__).parent / "charters")     # M5b Revision 10 item 5

        async def request(selection: PlannerSelection, answers: dict[str, dict[str, Json]] | None = None) -> CompileRequest:
            # M7 section 32.9: read right before each compile, so a view while a params question waited is in the fact
            seen = () if t1.rows_seen is None else await t1.rows_seen(run.run_id, inputs)
            return CompileRequest(run_id=run.run_id, project=run.project_id, revision=2, parent_revision=1, reason="t1",
                                  goal=text, data_policy=run.data_policy, selection=selection, answers=answers or {},
                                  inputs=inputs, images=images, engines=engines, prompts=prompts, rows_seen_before_lock=seen)

        rejected: list[tuple[str, str, str]] = []                     # (cookbook id, first violation code, its message)
        pinned = run.request.get("cookbook")
        if pinned is not None:                                        # M7 §32.6: the one selection, never a fallback
            if pinned not in {spec.id for spec in _t1_specs(t1.catalogue)}:    # §32.12 ruling 3, as the api checks it
                return self._failed(ctx, cls, f"cookbook_unbindable: {pinned} is not a stable T1 cookbook")
            params = dict(run.request.get("params") or {})
            selections = [(pinned, PlannerSelection(
                tier="T1", cookbooks=(CookbookSelection(id=pinned, params=params),), rationale=OWNER_PINNED))]
        else:
            selections = ((cookbook_id, t1_selection(cls.model_copy(update={"cookbook_candidates": tuple(
                c for c in cls.cookbook_candidates if c.id == cookbook_id)}), t1.catalogue))
                for cookbook_id in t1_candidates(cls, t1.catalogue))
        for cookbook_id, given in selections:
            result = compile_plan(await request(given), t1.catalogue, t1.policy)
            answered: dict[str, Json] = {}
            for r in range(T1_MAX_PARAM_ROUNDS + 1):                  # Revision 29 ruling 1: a chained required_if asks later
                if not isinstance(result, NeedsAnswers):
                    break
                unaskable = next((q.param for q in result.questions if q.type == "json"), None)
                if unaskable is not None:                             # Revision 31 F1: never asked, nor a worse candidate
                    return await self._t1_unaskable(ctx, cls, f"{cookbook_id}.{unaskable}",   # L-164 R6: /task as a pin
                                                    pinned=pinned is not None or run.request.get("tier_forced") == "T1")
                if r == T1_MAX_PARAM_ROUNDS:
                    break
                again = next((q.param for q in result.questions if q.param in answered), None)
                if again is not None:
                    return self._failed(ctx, cls, f"t1_params_unsettled: {cookbook_id}.{again} was asked again")
                try:
                    answered = {**answered, **await self._ask_params(ctx, cookbook_id, r, result.questions)}
                except _Unanswered as unanswered:
                    return self._failed(ctx, cls, str(unanswered))
                result = compile_plan(await request(given, {cookbook_id: answered}), t1.catalogue, t1.policy)
            if isinstance(result, NeedsAnswers):
                names = ", ".join(q.param for q in result.questions)
                return self._failed(ctx, cls,
                                    f"t1_params_unsettled: {cookbook_id} still needs {names} after {T1_MAX_PARAM_ROUNDS} rounds")
            if not isinstance(result, Compiled) and pinned is not None:
                return self._pin_failed(ctx, cls, result)
            if not isinstance(result, Compiled):                      # Invalid: the next candidate; the owner sees no code
                first = result.violations[0]
                rejected.append((cookbook_id, first.code, first.message))
                continue
            rationale = OWNER_PINNED if pinned is not None else "; ".join(
                [f"t1:{cookbook_id}", *(f"{i}:{code}" for i, code, _ in rejected)])
            recorded = PlannerSelection(
                tier="T1", rationale=rationale,
                cookbooks=(CookbookSelection(id=cookbook_id, params={**given.cookbooks[0].params, **answered}),))
            return await self._t1_planned(ctx, cls, result, recorded, by_name)
        return await self._t1_none(ctx, cls, rejected)

    async def _t1_unaskable(self, ctx: StepContext, cls: Classification, param: str, *, pinned: bool) -> StepResult:
        """M4b Revision 31 F1: a `json` param (`<cookbook>.<param>`) needs the planner. With `T2Support` and no pin (`pinned`
        is also a forced T1, L-164 R6), the same attempt plans at T2 (`_t2_plan`, the `escalated` signal in `run.classified`);
        otherwise the step fails, named."""
        if self._t2 is None or pinned:
            return self._failed(ctx, cls, f"t1_param_unaskable: {param} needs the planner (/plan)")
        missing = cls.missing_params if param in cls.missing_params else (*cls.missing_params, param)
        return await self._t2_plan(ctx, cls.model_copy(update={
            "tier": "T2", "missing_params": missing, "signals": {**cls.signals, "escalated": f"t1_param_unaskable:{param}"}}))

    @staticmethod
    def _pin_failed(ctx: StepContext, cls: Classification, result: Invalid) -> StepResult:
        """M7 §32.6: a pinned compile that is `Invalid` ends the step; a C005 is `cookbook_unbindable`."""
        unbound = next((v for v in result.violations if v.code == "C005"), None)
        first = result.violations[0]
        message = f"cookbook_unbindable: {unbound.message}" if unbound is not None else f"{first.code}: {first.message}"
        return IntakeProgram._failed(ctx, cls, message)

    @staticmethod
    def _failed(ctx: StepContext, cls: Classification, message: str) -> StepResult:
        # AttemptError.message's bound is 500
        return StepResult("failed", error=AttemptError(failure="error", message=cut_chars(message, 500)),
                          finish=IntakeProgram._classified(ctx, cls))

    def _item(self, run_id: str, slot: str, q: ParamQuestion) -> QuestionItem:
        """One params question (M4b-D4): its default as `default_option`, else the sentinel `not_sure`; its `ask` is the
        parameter as the catalogue holds it now (M7 §32.2)."""
        options = ("true", "false") if q.type == "bool" else q.options
        default = None
        if q.has_default and (q.default is not None or not options):
            default = (("true" if q.default else "false") if q.type == "bool"
                       else str(q.default) if options else json.dumps(q.default, ensure_ascii=False))
        loaded = self._t1.catalogue.cookbooks[q.cookbook]
        described = loaded.spec.params[q.param].description
        text = f"{q.cookbook}.{q.param}: {q.prompt or described or f'Value for {q.param} ({q.type})'}"
        ask = param_ask(loaded, q.param)
        if default is None:
            return QuestionItem(question_id(run_id, f"{slot}:{q.param}"), text, (*options, NOT_SURE) if options else (), NOT_SURE,
                                NOT_SURE_CONSEQUENCE, ask)
        return QuestionItem(question_id(run_id, f"{slot}:{q.param}"), text, options, default, f"Default: {default}", ask)

    async def _ask_params(self, ctx: StepContext, cookbook_id: str, r: int,
                          questions: Sequence[ParamQuestion]) -> dict[str, Json]:
        """The candidate's params batch of round `r`, once across a crash (the batch id is the slot's; round 0 keeps the slot it
        had before Revision 29); `_Unanswered` on any `not_sure`."""
        run_id = ctx.run.run_id
        slot = f"{STEP_ID}:{ctx.attempt}:t1_params:{cookbook_id}" + (f":{r}" if r else "")
        items = tuple(self._item(run_id, slot, q) for q in questions)
        answers = await ctx.questions(QuestionBatch(batch_id(run_id, slot), items, self._t1.params_timeout_s))
        return {q.param: _answer_value(cookbook_id, q, a) for q, a in zip(questions, answers, strict=True)}

    async def _t1_none(self, ctx: StepContext, cls: Classification,
                       rejected: list[tuple[str, str, str]]) -> StepResult | Classification:
        """No candidate compiles: ask whether to answer it as an explanation (T0) or cancel; default `cancel`."""
        run_id = ctx.run.run_id
        slot = f"{STEP_ID}:{ctx.attempt}:t1_none"
        reasons = "; ".join(f"{i}: {m.removeprefix(f'{i}: ')}" for i, _, m in rejected) or "no quick-task cookbook matches"
        text = f"I can't do this as a quick task: {cut_chars(reasons, 800)}. Multi-step analyses (T2) arrive with M5."
        item = QuestionItem(question_id(run_id, slot), text, ("ask", "cancel"), "cancel",
                            "ask: answered as an explanation, no computation; cancel: the run ends")
        (answer,) = await ctx.questions(QuestionBatch(batch_id(run_id, slot), (item,), self._t1.none_timeout_s))
        if answer.option == "ask":
            return cls.model_copy(update={"tier": "T0", "signals": {**cls.signals, "route": "t1_none:ask"}})
        cls_bytes = jcs(nfc(cls.model_dump(mode="json")))
        out = OutputEntry(name="classification", alias=f"art://{ctx.run.project_id}/{run_id}/{STEP_ID}/classification",
                          sha256=await ctx.blobs.put_bytes(cls_bytes))
        classified = self._classified(ctx, cls)

        async def finish(conn: AsyncConnection, seq: int) -> None:
            await _register(conn, ctx, out, "spec.json", "application/json", len(cls_bytes))
            await classified(conn, seq)

        return StepResult("succeeded", outputs=(out,), finish=finish)

    async def _t1_planned(self, ctx: StepContext, cls: Classification, compiled: Compiled, selection: PlannerSelection,
                          by_name: dict[str, RunFile]) -> StepResult:
        """§3.1 step 5: the fenced finish that records the plan and proposes revision 2."""
        run, plan = ctx.run, compiled.plan
        sel_bytes = jcs(nfc(selection.model_dump(mode="json")))
        cls_bytes = jcs(nfc(cls.model_dump(mode="json")))
        base = f"art://{run.project_id}/{run.run_id}/{STEP_ID}"
        cls_sha, sel_sha = await ctx.blobs.put_bytes(cls_bytes), await ctx.blobs.put_bytes(sel_bytes)
        outputs = (OutputEntry(name="classification", alias=f"{base}/classification", sha256=cls_sha),
                   OutputEntry(name="selection", alias=f"{base}/selection", sha256=sel_sha))
        sizes = (len(cls_bytes), len(sel_bytes))
        classified = self._classified(ctx, cls)
        reply_to = run.request.get("reply_to")

        async def finish(conn: AsyncConnection, seq: int) -> None:
            for out, size in zip(outputs, sizes, strict=True):
                await _register(conn, ctx, out, "spec.json", "application/json", size)
            for item in plan.inputs:
                file = by_name[item.name]
                out = OutputEntry(name=item.name, alias=item.alias, sha256=item.sha256)
                await _register(conn, ctx, out, item.kind, file.media_type, file.size_bytes, run_input=True)
            await classified(conn, seq)
            await append_event(conn, run.run_id, "plan.revision_proposed", actor=gates.ORCHESTRATOR,
                               data={"revision": plan.revision, "digest": plan_digest(plan), "parent_revision": 1,
                                     "reason": plan.reason[:500]})
            opened = await gates.open_plan_gate(conn, run.run_id, plan, tier="T1", parent=ctx.plan)
            if opened == "auto" and reply_to and selection.cookbooks[0].id != DATA_CARD:   # UX-6: the data card is the result
                body = gates.plan_gate_payload(plan, ctx.plan).body
                card = t1_accepted_card(reply_to["chat_id"], RunView(id=run.run_id, title=run.title, tier="T1", status="running"),
                                        cookbook=selection.cookbooks[0].id, budget_usd=plan.budgets.usd, eta_p50_s=body.eta_s,
                                        eta_p80_s=body.eta_p80_s, reply_to_message_id=reply_to["message_id"])
                await enqueue_tg(conn, card, dedupe_key=f"{run.run_id}:notice:{seq}", run_id=run.run_id)

        return StepResult("succeeded", outputs=outputs, finish=finish)

    # --- the T2 path (M5b §4; M5a §10.2) ---------------------------------------------------------------------------------

    async def _t2_plan(self, ctx: StepContext, cls: Classification) -> StepResult:
        """Plan the request with `planner.plan_t2` in this attempt and map its outcome (see the module docstring)."""
        from ds_agents.agents import planner  # inside: planner.py imports this module inside its functions
        from ds_agents.engine import runtime

        t2, run = self._t2, ctx.run
        assert t2 is not None
        request = RunRequest.model_validate(run.request)
        for i, f in enumerate(request.files):         # Lead ruling 2 (7): an absent blob fails at its read, before any call
            sha = f.ref.rsplit("/", 1)[-1]
            if not await ctx.blobs.has(sha):
                return self._failed(ctx, cls, f"input_missing:files.{i}: {BlobNotFound(sha)}")
        calls = runtime.attempt_calls(_PlanBudget(ctx, cls.tier), t2.runtime, next_seq=itertools.count(2).__next__)
        try:
            outcome = await planner.plan_t2(ctx, request=request, classification=cls, catalogue=t2.runtime.catalogue,
                                            context=t2.policy, calls=calls, deps=t2.planner)
        except planner.PlannerError as error:
            return self._t2_ended(ctx, cls, calls, "failed", "error", str(error))
        except runtime.AttemptEnded as ended:
            return self._t2_ended(ctx, cls, calls, ended.status, ended.failure, ended.message)
        except (BudgetExceeded, llm.EngineError) as error:
            failure = "budget" if isinstance(error, BudgetExceeded) else "error"
            return self._t2_ended(ctx, cls, calls, "failed", failure, _failure(error)["message"])
        if outcome.kind == "proposed":
            return await self._t2_proposed(ctx, cls, calls, outcome, request)
        if outcome.kind == "cancelled":
            return self._t2_ended(ctx, cls, calls, "failed", "error", f"t2_params_unanswered: {outcome.rejections[0]}")
        return await self._t2_none(ctx, cls, calls, outcome, request)

    @staticmethod
    def _call_events(ctx: StepContext, calls: AttemptCalls) -> Callable[[AsyncConnection, int], Awaitable[None]]:
        """The planner's `calls.events()` at the finish, as the runtime's finisher appends a driven attempt's."""
        events = calls.events()

        async def finish(conn: AsyncConnection, seq: int) -> None:
            for kind, data, level, actor in events:
                await append_event(conn, ctx.run.run_id, kind, actor=actor, data=data, step_id=STEP_ID,  # type: ignore[arg-type]
                                   attempt=ctx.attempt, level=level)  # type: ignore[arg-type]
        return finish

    def _t2_ended(self, ctx: StepContext, cls: Classification, calls: AttemptCalls, status: str, failure: str,
                  message: str) -> StepResult:
        """A T2 attempt that ends without a plan: the classified finish plus the call events."""
        classified, events = self._classified(ctx, cls), self._call_events(ctx, calls)

        async def finish(conn: AsyncConnection, seq: int) -> None:
            await classified(conn, seq)
            await events(conn, seq)

        return StepResult(status, error=AttemptError(failure=failure, message=cut_chars(message, 500)),  # type: ignore[arg-type]
                          finish=finish)

    async def _t2_none(self, ctx: StepContext, cls: Classification, calls: AttemptCalls, outcome: PlannerOutcome,
                       request: RunRequest) -> StepResult:
        """No workflow fits: the classification alone, and the `t2_none` card; `schedule` cancels the run (`t2_none`)."""
        run = ctx.run
        cls_bytes = jcs(nfc(cls.model_dump(mode="json")))
        out = OutputEntry(name="classification", alias=f"art://{run.project_id}/{run.run_id}/{STEP_ID}/classification",
                          sha256=await ctx.blobs.put_bytes(cls_bytes))
        classified, events = self._classified(ctx, cls), self._call_events(ctx, calls)
        reply_to = request.reply_to

        async def finish(conn: AsyncConnection, seq: int) -> None:
            await _register(conn, ctx, out, "spec.json", "application/json", len(cls_bytes))
            await classified(conn, seq)
            await events(conn, seq)
            if reply_to is not None:
                card = t2_none_card(reply_to.chat_id, RunView(id=run.run_id, title=run.title, tier="T2", status="cancelled"),
                                    request=request.text, rejections=outcome.rejections,
                                    reply_to_message_id=reply_to.message_id)
                await enqueue_tg(conn, card, dedupe_key=f"{run.run_id}:result:{seq}", run_id=run.run_id)

        return StepResult("succeeded", outputs=(out,), finish=finish)

    async def _t2_proposed(self, ctx: StepContext, cls: Classification, calls: AttemptCalls, outcome: PlannerOutcome,
                           request: RunRequest) -> StepResult:
        """The fenced finish that records the T2 plan and proposes revision 2, as `_t1_planned` does at T1."""
        run, plan, selection = ctx.run, outcome.plan, outcome.selection
        assert plan is not None and selection is not None and self._t2 is not None
        escalated = cls.signals.get("escalated")
        cooks = self._t2.runtime.catalogue.cookbooks
        written = any(cooks[c].spec.params[p].type == "json" for c, ps in plan.params.items() if isinstance(ps, dict)
                      for p in ps if p in cooks[c].spec.params)    # a function of the pinned plan and its catalogue
        manual = isinstance(escalated, str) or written    # L-164 R2: the owner approves the planner-written claims at the gate
        notes = (ESCALATED_NOTE,) if isinstance(escalated, str) else ()   # of the classification only: replay keeps the sha
        if isinstance(escalated, str):                # M4b Revision 31 F1 item 1; the selection is not in the plan digest
            cookbook, _, param = escalated.removeprefix("t1_param_unaskable:").rpartition(".")
            rationale = f"{cookbook}:t1_param_unaskable:{param}; {selection.rationale}"
            selection = selection.model_copy(update={"rationale": rationale})
        sel_bytes = jcs(nfc(selection.model_dump(mode="json")))
        cls_bytes = jcs(nfc(cls.model_dump(mode="json")))
        base = f"art://{run.project_id}/{run.run_id}/{STEP_ID}"
        cls_sha, sel_sha = await ctx.blobs.put_bytes(cls_bytes), await ctx.blobs.put_bytes(sel_bytes)
        outputs = (OutputEntry(name="classification", alias=f"{base}/classification", sha256=cls_sha),
                   OutputEntry(name="selection", alias=f"{base}/selection", sha256=sel_sha))
        sizes = (len(cls_bytes), len(sel_bytes))
        by_name = dict(zip(input_names([f.file_name for f in request.files]), request.files, strict=True))
        classified, events = self._classified(ctx, cls), self._call_events(ctx, calls)
        review = outcome.review

        async def finish(conn: AsyncConnection, seq: int) -> None:
            for out, size in zip(outputs, sizes, strict=True):
                await _register(conn, ctx, out, "spec.json", "application/json", size)
            for item in plan.inputs:
                file = by_name[item.name]
                out = OutputEntry(name=item.name, alias=item.alias, sha256=item.sha256)
                await _register(conn, ctx, out, item.kind, file.media_type, file.size_bytes, run_input=True)
            await classified(conn, seq)
            await append_event(conn, run.run_id, "plan.revision_proposed", actor=gates.ORCHESTRATOR,
                               data={"revision": plan.revision, "digest": plan_digest(plan), "parent_revision": 1,
                                     "reason": plan.reason[:500]})
            await gates.open_plan_gate(conn, run.run_id, plan, tier="T2", parent=ctx.plan, review=review, notes=notes,
                                       manual=manual)
            await events(conn, seq)

        return StepResult("succeeded", outputs=outputs, finish=finish)

    @staticmethod
    async def _engines(ctx: StepContext) -> EnginesSnapshot:
        """The run's snapshot, read back from the CAS; it was stored without resolved_at (B-9)."""
        ref = ctx.run.engines_snapshot or ""
        data = json.loads(await ctx.blobs.get_bytes(ref.rsplit("/", 1)[-1]))
        return EnginesSnapshot.model_validate({**data, "resolved_at": ""})

    async def _classify(self, ctx: StepContext, engines: EnginesSnapshot, text: str, attachments: int) -> Classification:
        charter = (Path(__file__).parent / "charters" / "intake.md").read_text(encoding="utf-8")
        catalogue = None if self._t1 is None else self._t1.catalogue
        system = charter if catalogue is None else charter + "\n" + t1_catalogue_block(catalogue)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": text}]
        try:
            reply = await self._call(ctx, engines, "intake.classify", 1, messages, validate=_classification_json)
        except llm.EngineDegraded:
            return rules_classification(text, attachments, catalogue)
        except RecordedCallError as error:              # a re-drive of a degraded classify: the journal recorded it
            if error.error.get("type") == "EngineDegraded":
                return rules_classification(text, attachments, catalogue)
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
