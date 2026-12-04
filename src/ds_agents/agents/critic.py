"""The critic (docs/contracts/M5a.md 11 as Revision 18 amends it: M5-4 rulings 1 to 44).

Three passes over one judge facade: `review_plan` (role `plan.review`), `ResultsCritic` (role `review.critique`) and
`GroundingPass` (role `review.grounding`).

Contract:
- Calls only through `AttemptCalls.llm`; no provider SDK is imported, and `ds_agents.llm` is used for its exceptions only.
  Each pass makes one call at a time (ruling 10): `calls` is never used concurrently. `system` is a pinned charter (through
  `runtime.pinned_text`), plus the rubric body at the results stage; `instructions` is one fixed constant per stage; every
  byte a model, a cell or the owner wrote goes in a `DataPart` (ruling 37). The module logs nothing.
- `parse_rubric(text) -> Rubric` is pure and strict (ruling 1): front matter `rubric`, `version`, `applies_to`,
  `pass_score`, `judge_role` and the optional `blocking_dimensions`; the exact header `| # | Dimension | Weight | 1 | 0.5 | 0 |`;
  weights as decimals summing exactly to 1 (`Fraction`); a `**Blocking conditions**` paragraph whose named rows
  (`dimension 2`, `dimensions 1, 2 and 3`) equal `blocking_dimensions` both ways. The judge's text is the body without the
  `**Output contract**` paragraph.
- Scoring is exact (`Fraction`), never float (ruling 2). Results stage: U is the rows the reply lists in `unseen` and the
  rows it omits; `fail` on a `blocking` quote or a blocking row not in U at 0; `revise` when the visible rows fail even if
  U scored 1; `unreviewed` when U is not empty; else `pass`, so a verdict with a non-empty U is never `pass`. Plan stage:
  an unseen or omitted row scores 0. When every output part is a policy withholding the results pass makes no call.
- A reply that holds the judge's own reply shape (`REPLY_SHAPE`), a suspect call (the runtime's `calls.suspect`) or a
  degraded judge (`llm.EngineDegraded`) gives `unreviewed`, never a score; a grounding batch in the same case is
  `unjudged` (rulings 20 and 38).
- Judge replies pass a hook (`judge_hook`, `grounding_hook`) that raises `ValueError("judge_reply_invalid")` or
  `ValueError("grounding_reply_invalid")`, fixed text, so a nudge repeats nothing of the refused reply (rulings 16, 17).
- Events are built through their models and sent through `calls.later(actor="agent:critic")` (ruling 18). Finding text
  is `scrub_text`, then `strip_urls`, then cut to 500. `same_family` is read from the pinned engines snapshot: any engine
  in the judge role's chain against any engine bound to a writer role (ruling 6); an engine with no model id is read
  by its provider.
- `GroundingPass` follows 11.3 with rulings 4, 5, 13, 14, 22, 23, 24, 28, 31 to 35, 43 and 44: tool results never reach
  a judge; labels hold batch-local ids (`claim:c<i>`, `value:c<i>:<j>`); a claim whose every source is a withholding goes
  to no batch; a report with no batch never passes (its producer joins `not_reviewed`); the cut Markdown and
  `<name>_verify` are built here and nothing is rendered.
- M6 §3.4 (M6-D44, M6-D47): the grounding pass reads every bundle of the run (`evidence.run_bundles` over this revision and the
  locked parent it continues, §3.6's rule), each parsed as an `EvidenceBundle` (a stamped output that does not parse is
  `StepKindUnavailable("critic_invalid")`, before any call). Per report, `conflicts_hidden` over the open conflicts less
  `ctx.run.state.owner_resolved` (a snapshot with no state resolves none: fail closed) and `banners_unstated` over the bundles. A
  hidden conflict gives the finding code `conflict_hidden`, an unstated banner `banner_unstated`: either keeps the status from
  `pass` (so the report gate never auto-approves) and is named in the `critic.verdict` event's `flags`, in that order. The
  report's `GroundingReport` row carries them as `conflicts_hidden` and `banners_unstated`, so the gate prompt counts them.
- M7 §32.15 B.3 (UX-9): under `redacted`, `plan_summary(plan, hidden=)` shows every whole-word occurrence of a name of
  `hidden` in any string as `data_policy.column_alias(name)` (the alias the gate fields show), wherever it stands (a param, a
  claim the compiler wrote a param into, the goal); the stored plan keeps the real name. A whole word: no letter, digit or
  `_` on either side; the longest name wins; an empty name matches nothing (`api.policy._aliased`'s rule, pinned by a parity
  test). `hidden_columns(plan, catalogue)` is that set read from no profile, failing closed as the settled card does (§32.15
  B.2): every string value of a param whose type takes columns (`engine.questions.COLUMN_TYPES`), and of a param or cookbook
  the catalogue does not know. `review_plan(..., hidden=)` passes it on.
- Catching (ruling 9): around `calls.llm` only `llm.EngineDegraded` (plan, results) and `llm.EngineSkipped` (grounding);
  reading and parsing catch `READ_ERRORS` and give the ruling's outcome or `StepKindUnavailable("critic_invalid")`; no
  handler is broader.
"""
from __future__ import annotations

import asyncio
import functools
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field

from ds_agents import llm
from ds_agents.artifacts.cas import BlobCorrupt
from ds_agents.artifacts.registry import AliasRef, IdentityRef, parse_ref
from ds_agents.checks.claims import (
    SourceValues,
    anchor_sentences,
    citations_resolve,
    locate,
    match_numbers,
    source_values,
    strip_urls,
)
from ds_agents.checks.models import (
    ChecksReport,
    CriticFinding,
    CriticRef,
    CriticVerdict,
    DeviationError,
    DeviationRef,
    GroundingReport,
    GroundingVerdict,
    JudgeDimension,
    JudgeIdentity,
    ResolvedSource,
    StepClaim,
    StepClaims,
)
from ds_agents.checks.registry import strict_json
from ds_agents.checks.report import input_kind, match_inputs
from ds_agents.engine.program import StepContext, StepResult
from ds_agents.engine.protocol import StepKindUnavailable
from ds_agents.engine.questions import COLUMN_TYPES
from ds_agents.engine.runtime import (
    FILTER_WINDOW_CHARS,
    PREVIEW_CHARS,
    PROFILE_MAX_BYTES,
    AttemptCalls,
    CheckReport,
    DataPart,
    _fit_profile,
    _prereg_sections,
    input_source,
    pinned_text,
    producer_view,
    resolve_inputs,
)
from ds_agents.engine.state import LOCK_REASON
from ds_agents.engines import registry as engine_registry
from ds_agents.engines.schema import EnginesSnapshot
from ds_agents.events.models import CriticVerdictEvent, OutputEntry, ServiceDegraded
from ds_agents.knowledge.evidence import EvidenceBundle, banners_unstated, conflicts_hidden, open_conflicts, run_bundles
from ds_agents.plan.canonical import CanonicalizationError, jcs, nfc
from ds_agents.plan.catalogue import Catalogue
from ds_agents.plan.compiler import _RUBRIC_PATH
from ds_agents.plan.content import ContentError
from ds_agents.plan.ir import Conflict, CriticSpec, Frozen, InputBinding, Json, NameStr, PlanRevision, Sha256Str, Step
from ds_agents.plan.skills import load_pack
from ds_agents.policy.data_policy import column_alias
from ds_agents.redact import scrub_text
from ds_agents.render.verify import verify_payload

__all__ = ["GROUNDING_BATCH", "GROUNDING_MAX_TOKENS", "JUDGE_MAX_TOKENS", "READ_ERRORS", "REPLY_SHAPE", "CriticFinding",
           "CriticVerdict", "GroundingEntry", "GroundingPass", "GroundingReply", "GroundingReport", "GroundingVerdict",
           "JudgeDimension", "JudgeIdentity", "JudgeReply", "ResultsCritic", "Rubric", "grounding_hook", "judge_hook",
           "parse_rubric", "plan_summary", "review_plan", "same_family", "score_plan", "score_results"]

GROUNDING_BATCH = 12                                     # claims per `review.grounding` call (12's table)
JUDGE_MAX_TOKENS = 4096                                  # `max_tokens` of a `plan.review`, `review.critique` call
GROUNDING_MAX_TOKENS = 4096                              # `max_tokens` of each `review.grounding` call (ruling 30)
REPLY_SHAPE = re.compile(r'\\?"(?:verdict|dimensions|blocking)\\?"\s*:')    # ruling 38: a quoted reply key then a colon
READ_ERRORS = (ValueError, TypeError, RecursionError, LookupError, BlobCorrupt, OSError)   # ruling 9: M5-2 ruling 14's set
ACTOR = "agent:critic"
PLAN_RUBRIC = "agents/charters/critic.plan.md"
SENT_MAX = 1000                                          # ruling 23: a claim text over this is unjudged with no call
QUOTE_MAX = 1000                                         # ruling 23: an evidence quote over this is withheld
VALUE_MAX = 200                                          # 7.7: a located value is cut to this many characters of jcs

PLAN_INSTRUCTIONS = ("Review the plan summary in the data part below against the rubric in the system message. "
                     "Reply with the one JSON object the system message describes.")
RESULTS_INSTRUCTIONS = ("Score the rubric against the step's data parts below. "
                        "Reply with the one JSON object the system message describes.")
GROUNDING_INSTRUCTIONS = ("Judge each claim below against the sources shown with it. Reply with the one JSON object the system "
                          "message describes: one entry per claim, by its id (c1, c2, ...).")

_BLIND = {"_withheld": "data_policy redacted"}           # data_policy.py's blind object (ruling 2)
_WITHHELD_EXACT = ("[withheld: profile_too_large]", "[withheld: profile_invalid]", "[withheld: input_too_large]",
                   "[withheld: egress_filter_missing]")
_MARKER = re.compile(r"\[… [0-9]+ withheld\]")           # the filter's cut marker (data_policy.py:694, :723, :748)
_JSON_KINDS = ("result.json", "spec.json", "method_choice.json")
_VIEW_KINDS = (*_JSON_KINDS, "profile.json", "report.md")
_RESULT_RULE = re.compile(r"input:(?:result|spec|method_choice)\.json:.+", re.DOTALL)
_WHOLE = re.compile(r"input:(?:result\.json|spec\.json|method_choice\.json|method_choice\.platform|report\.model):.+", re.DOTALL)
_JSON_ESCAPE = re.compile(r'\\(?:u([0-9a-fA-F]{4})|(["\\/bfnrt]))')
_SHORT = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
_BLOCK = re.compile(r"\n[ \t]*\n")
_NUMBERS = r"[0-9]+(?:(?:\s*,\s*(?:(?:or|and)\s+)?|\s+(?:or|and)\s+)[0-9]+)*"
_NAMED = re.compile(rf"\bdimensions?\s+({_NUMBERS})")
_DECIMAL = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_HEADER = ["#", "Dimension", "Weight", "1", "0.5", "0"]
_FRONT = ("rubric", "version", "applies_to", "pass_score", "judge_role", "blocking_dimensions")
_ROW = re.compile(r"d([1-9][0-9]?)")


# --- the models (11.2; ruling 2's `unseen`, ruling 17's grounding reply) ------------------------------------------------------


class JudgeReply(Frozen):                # judge_reply.v1.json: what plan.review and review.critique return
    dimensions: tuple[JudgeDimension, ...]
    unseen: tuple[Annotated[str, Field(pattern=r"^d[1-9][0-9]?$")], ...] = ()      # rows the judge could not see (ruling 2)
    blocking: tuple[Annotated[str, Field(max_length=300)], ...] = ()               # blocking conditions observed, quoted
    requests: tuple[Annotated[str, Field(max_length=300)], ...] = ()


class GroundingEntry(Frozen):
    id: NameStr
    verdict: Literal["supported", "partial", "unsupported", "unjudged"]
    note: Annotated[str, Field(max_length=300)] = ""


class GroundingReply(Frozen):            # grounding_reply.v1.json: what review.grounding returns (ruling 17)
    claims: tuple[GroundingEntry, ...]


def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in items:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def judge_hook(rows: int) -> Callable[[str], Json]:
    """The validate hook of a `plan.review` or `review.critique` call over a rubric of `rows` rows (ruling 16): no duplicate JSON
    key, no boolean score, `JudgeReply`, each id a row once, `unseen` likewise, no row both scored and unseen, at most 20
    `blocking` and 20 `requests`. Every failure is `ValueError("judge_reply_invalid")`; an omitted row is none."""
    def hook(text: str) -> Json:
        try:
            raw = json.loads(text, object_pairs_hook=_pairs)
            dims = raw.get("dimensions") if isinstance(raw, dict) else None
            if isinstance(dims, list) and any(isinstance(d, dict) and isinstance(d.get("score"), bool) for d in dims):
                raise ValueError("boolean score")
            reply = JudgeReply.model_validate(raw)
            scored = [_row(d.id) for d in reply.dimensions]
            unseen = [_row(u) for u in reply.unseen]
            if (len(set(scored)) != len(scored) or len(set(unseen)) != len(unseen) or set(scored) & set(unseen)
                    or any(not 1 <= n <= rows for n in (*scored, *unseen)) or len(reply.blocking) > 20
                    or len(reply.requests) > 20):
                raise ValueError("shape")
            return reply.model_dump(mode="json")
        except (ValueError, TypeError, RecursionError, AttributeError):
            raise ValueError("judge_reply_invalid") from None
    return hook


def grounding_hook(size: int) -> Callable[[str], Json]:
    """The validate hook of a `review.grounding` call over a batch of `size` claims (ruling 17): `GroundingReply`, no duplicate
    JSON key, every id one of `c1` to `c<size>`. Repeats are allowed here: the pass counts them unjudged."""
    ids = {f"c{i}" for i in range(1, size + 1)}

    def hook(text: str) -> Json:
        try:
            reply = GroundingReply.model_validate(json.loads(text, object_pairs_hook=_pairs))
            if any(entry.id not in ids for entry in reply.claims):
                raise ValueError("outside id")
            return reply.model_dump(mode="json")
        except (ValueError, TypeError, RecursionError):
            raise ValueError("grounding_reply_invalid") from None
    return hook


def _row(dimension_id: str) -> int:
    return int(dimension_id[1:])


# --- rubrics (11.1; rulings 1, 21) --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rubric:
    rubric: str
    version: str
    applies_to: tuple[str, ...]
    pass_score: Fraction
    judge_role: str
    blocking_dimensions: tuple[int, ...]
    weights: tuple[Fraction, ...]            # row 1 first
    body: str                                # what the judge reads: the text after the front matter, no Output contract


def parse_rubric(text: str) -> Rubric:
    """A `Rubric` from a rubric file's text; pure. `ValueError` naming the problem (ruling 1). Strict: an unknown or repeated
    front-matter key, a header other than `| # | Dimension | Weight | 1 | 0.5 | 0 |`, weights that are not decimals summing
    exactly to 1, rows not numbered from 1, or a blocking row the key and the paragraph do not both name."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---" or "---" not in [ln.strip() for ln in lines[1:]]:
        raise ValueError("the rubric has no front matter")
    end = [ln.strip() for ln in lines[1:]].index("---") + 1
    front: dict[str, str] = {}
    for line in lines[1:end]:
        key, colon, value = line.partition(":")
        if not colon or key.strip() not in _FRONT or key.strip() in front:
            raise ValueError(f"front matter line is not a known, single key: {line.strip()[:40]!r}")
        front[key.strip()] = value.strip()
    missing = [k for k in _FRONT[:5] if k not in front]
    if missing:
        raise ValueError(f"front matter lacks {', '.join(missing)}")
    if not _DECIMAL.fullmatch(front["pass_score"]) or not 0 < Fraction(front["pass_score"]) <= 1:
        raise ValueError("pass_score is a decimal in (0, 1]")
    declared = _int_list(front.get("blocking_dimensions", "[]"))
    body = "\n".join(lines[end + 1:]).strip("\n")
    weights = _weights(body.split("\n"))
    paragraphs = _BLOCK.split(body)
    blocking = [p for p in paragraphs if p.lstrip().startswith("**Blocking conditions**")]
    if len(blocking) != 1:
        raise ValueError("the rubric needs exactly one **Blocking conditions** paragraph")
    named = sorted({int(n) for m in _NAMED.finditer(blocking[0]) for n in re.findall(r"[0-9]+", m.group(1))})
    for row in named:
        if row not in declared:
            raise ValueError(f"the Blocking conditions paragraph names dimension {row}, but blocking_dimensions does not list it")
    for row in declared:
        if row not in named:
            raise ValueError(f"blocking_dimensions lists {row}, but the Blocking conditions paragraph does not name it")
        if not 1 <= row <= len(weights):
            raise ValueError(f"blocking_dimensions lists {row}, which is not a row")
    judge = "\n\n".join(p for p in paragraphs if not p.lstrip().startswith("**Output contract**")).strip()
    return Rubric(rubric=front["rubric"], version=front["version"], applies_to=tuple(_str_list(front["applies_to"])),
                  pass_score=Fraction(front["pass_score"]), judge_role=front["judge_role"], blocking_dimensions=tuple(declared),
                  weights=tuple(weights), body=judge)


def _bracketed(value: str) -> list[str]:
    if not (value.startswith("[") and value.endswith("]")):
        raise ValueError(f"front matter list {value[:40]!r} is not [a, b]")
    inner = value[1:-1].strip()
    return [] if not inner else [item.strip() for item in inner.split(",")]


def _str_list(value: str) -> list[str]:
    return _bracketed(value)


def _int_list(value: str) -> list[int]:
    items = _bracketed(value)
    if any(not re.fullmatch(r"[1-9][0-9]*", i) for i in items):
        raise ValueError("blocking_dimensions holds row numbers")
    rows = [int(i) for i in items]
    if len(set(rows)) != len(rows):
        raise ValueError("blocking_dimensions repeats a row")
    return rows


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _weights(lines: list[str]) -> list[Fraction]:
    heads = [i for i, ln in enumerate(lines) if ln.strip().startswith("|") and _cells(ln) == _HEADER]
    if len(heads) != 1:
        raise ValueError("the rubric needs exactly one table with the header | # | Dimension | Weight | 1 | 0.5 | 0 |")
    weights: list[Fraction] = []
    rows = [ln for ln in lines[heads[0] + 2:heads[0] + 2 + len(lines)]]
    for line in rows:
        if not line.strip().startswith("|"):
            break
        cells = _cells(line)
        if len(cells) != 6 or cells[0] != str(len(weights) + 1):
            raise ValueError(f"table row {len(weights) + 1} is not numbered {len(weights) + 1} with six cells")
        if not _DECIMAL.fullmatch(cells[2]):
            raise ValueError(f"row {cells[0]}: the weight is a decimal")
        weights.append(Fraction(cells[2]))
    if not weights or sum(weights) != 1:
        raise ValueError("the weights are decimals that sum exactly to 1")
    return weights


# --- scoring (ruling 2, 11.2; ruling 18's findings) ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Scored:
    status: Literal["pass", "revise", "fail", "unreviewed"]
    score: float | None
    findings: tuple[CriticFinding, ...]


def _text(value: str) -> str:
    """Finding text (ruling 18): `scrub_text` with the process secrets, then `strip_urls`, then cut to 500."""
    return strip_urls(scrub_text(value), figures=())[0][:500]


def _finding(fid: str, dimension: str | None, severity: str, text: str) -> CriticFinding:
    return CriticFinding(id=fid, dimension=dimension, severity=severity, text=_text(text))  # type: ignore[arg-type]


def _score(rubric: Rubric, reply: JudgeReply, threshold: Fraction, *, stage: Literal["plan", "results"]) -> Scored:
    rows = range(1, len(rubric.weights) + 1)
    scored = {_row(d.id): d for d in reply.dimensions}
    unseen = {_row(u) for u in reply.unseen}
    omitted = {r for r in rows if r not in scored and r not in unseen}
    results = stage == "results"
    held = (unseen | omitted) if results else set()             # U: rows no score stands for (results only)
    value = {r: Fraction(str(scored[r].score)) if r in scored else Fraction(0) for r in rows}
    lo = sum((rubric.weights[r - 1] * value[r] for r in rows if r not in held), Fraction(0))
    out: list[CriticFinding] = [_finding(f"blocking_{i}", None, "blocking", q) for i, q in enumerate(reply.blocking, 1)]
    zero_blocking = False
    for row in rows:
        dim, blocking_row = scored.get(row), row in rubric.blocking_dimensions
        quote = f"{dim.evidence} {dim.note}" if dim is not None else "the judge could not see this row"
        if row in omitted:                                      # plan stage: scores 0, a major finding, no d<n>_low
            out.append(_finding(f"missing_d{row}", f"d{row}", "minor" if results else "major",
                                "the judge's reply omits this row"))
            zero_blocking = zero_blocking or (not results and blocking_row)
            continue
        if row in held:
            continue
        if value[row] == 0:
            zero_blocking = zero_blocking or blocking_row
            out.append(_finding(f"d{row}_{'zero' if blocking_row else 'low'}", f"d{row}", "blocking" if blocking_row else "major",
                                quote))
        elif value[row] == Fraction(1, 2):
            out.append(_finding(f"d{row}_partial", f"d{row}", "minor", quote))
    out += [_finding(f"request_{i}", None, "info", q) for i, q in enumerate(reply.requests, 1)]
    if reply.blocking or zero_blocking:
        return Scored("fail", float(lo), tuple(out))
    if not results:
        return Scored("pass" if lo >= threshold else "revise", float(lo), tuple(out))
    if lo + sum((rubric.weights[r - 1] for r in held), Fraction(0)) < threshold:
        return Scored("revise", float(lo), tuple(out))
    if held:
        named = ", ".join(f"d{r}" for r in sorted(held))
        return Scored("unreviewed", None, (*out, _finding("unseen_evidence", None, "info", f"unseen rows: {named}")))
    return Scored("pass", float(lo), tuple(out))


def score_results(rubric: Rubric, reply: JudgeReply, *, min_score: float) -> Scored:
    """Ruling 2's results-stage verdict of a validated reply: T is the larger of the rubric's and the spec's threshold."""
    return _score(rubric, reply, max(rubric.pass_score, Fraction(str(min_score))), stage="results")


def score_plan(rubric: Rubric, reply: JudgeReply) -> Scored:
    """11.2's plan-stage verdict: an unseen or omitted row scores 0 (ruling 2); the threshold is `pass_score`."""
    return _score(rubric, reply, rubric.pass_score, stage="plan")


# --- identity and families (ruling 6) -----------------------------------------------------------------------------------------


def _family(engine: Any) -> str:
    return engine_registry.family(engine.model if engine.model else engine.provider)


def _chain(binding: Any) -> list[Any]:
    return [binding.primary, *binding.fallbacks]


def same_family(engines: EnginesSnapshot, judge_role: str) -> bool:
    """True when the family of any engine in `judge_role`'s chain (primary and fallbacks) equals that of any engine bound to a
    writer role of the pinned snapshot (D11's diversity rule; ruling 6)."""
    judges = {_family(e) for e in _chain(engines.roles[judge_role])}
    writers = {_family(e) for role, b in engines.roles.items() if role in engine_registry.WRITER_ROLES for e in _chain(b)}
    return bool(judges & writers)


def _identity(engines: EnginesSnapshot, role: str) -> JudgeIdentity:
    primary = engines.roles[role].primary
    model = primary.model or f"tier:{primary.model_from_preferences}"
    return JudgeIdentity(role=role, provider=primary.provider, model=model, family=_family(primary))


async def _snapshot(ctx: StepContext) -> EnginesSnapshot:
    ref = ctx.run.engines_snapshot or ""
    data = json.loads(await _read(ctx, ref.rsplit("/", 1)[-1]))
    return EnginesSnapshot.model_validate({**data, "resolved_at": ""})


async def _read(ctx: StepContext, sha: str) -> bytes:
    try:
        return await ctx.blobs.get_bytes(sha)
    except READ_ERRORS:
        raise StepKindUnavailable("critic_invalid") from None


# --- the reply-shape search (ruling 38) ---------------------------------------------------------------------------------------


def _strings(value: Any) -> list[str]:
    """Every string of a JSON value, keys included, iteratively."""
    out: list[str] = []
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            out.extend(str(k) for k in item)
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return out


def _no_number(text: str) -> None:
    return None


def _decoded(text: str) -> list[str]:
    """The strings of `text` read as JSON, `[]` when it is not (or nests beyond the parser)."""
    try:
        return _strings(json.loads(text, parse_int=_no_number))
    except (ValueError, RecursionError):
        return []


def _unescape(match: re.Match[str]) -> str:
    return chr(int(match.group(1), 16)) if match.group(1) is not None else _SHORT[match.group(2)]


@dataclass(frozen=True)
class _Part:
    part: DataPart
    mode: Literal["text", "json", "strings", "none"] = "none"   # text: the text; json: text, unescaped text, decoded strings
    value: Any = None                                           # strings mode: a located value, else the part text is parsed
    has_value: bool = False

    def hit(self) -> bool:
        text = self.part.text
        if self.mode == "none":
            return False
        if self.mode == "strings":
            return any(REPLY_SHAPE.search(s) for s in (_strings(self.value) if self.has_value else _decoded(text)))
        views = [text]
        if self.mode == "json":
            if "\\" in text:
                views.append(_JSON_ESCAPE.sub(_unescape, text))
            views.extend(_decoded(text))
        return any(REPLY_SHAPE.search(v) for v in views)


def _shaped(parts: Sequence[_Part]) -> bool:
    return any(p.hit() for p in parts)


# --- events ---------------------------------------------------------------------------------------------------------------------


def _degraded(calls: AttemptCalls, reason: str, detail: str | None = None) -> None:
    calls.later("service.degraded", ServiceDegraded(service="critic", reason=reason, detail=detail).model_dump(mode="json"),
                "warn", actor=ACTOR)


def _put(ctx: StepContext, model: CriticVerdict | GroundingVerdict) -> Any:
    return ctx.blobs.put_bytes(jcs(model.model_dump(mode="json")))


def _flags(findings: Sequence[CriticFinding]) -> tuple[str, ...]:
    order = {"blocking": 0, "major": 1, "minor": 2, "info": 3}
    return tuple(f.id for f in sorted(findings, key=lambda f: order[f.severity]))[:50]


def _verdict_event(ctx: StepContext, calls: AttemptCalls, *, stage: str, status: str, score: float | None, rubric: str | None,
                   flags: Sequence[str], cut: Sequence[str], sha: str) -> None:
    event = CriticVerdictEvent(revision=ctx.plan.revision, attempt=ctx.attempt, stage=stage, status=status, score=score,  # type: ignore[arg-type]
                               rubric=rubric, flags=tuple(flags), cut_numbers=tuple(c[:64] for c in cut[:50]), verdict_sha256=sha)
    calls.later("critic.verdict", event.model_dump(mode="json"), "info" if status == "pass" else "warn", actor=ACTOR)


# --- the plan summary (ruling 15) ---------------------------------------------------------------------------------------------


def _as_pairs(value: Any) -> Any:
    """A data object written as `[key, value]` pairs in code point order, at every depth, so no data name is a JSON key (C-N3)."""
    if isinstance(value, dict):
        return [[k, _as_pairs(value[k])] for k in sorted(value)]
    if isinstance(value, list | tuple):
        return [_as_pairs(v) for v in value]
    return value


def _strings_of(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    return [v for v in value if isinstance(v, str)] if isinstance(value, list | tuple) else []


def hidden_columns(plan: PlanRevision, catalogue: Catalogue) -> frozenset[str]:
    """§32.15 B.3's fail-closed set: the string values of `plan.params` that may name a column (module docstring)."""
    out: set[str] = set()
    for cookbook, values in plan.params.items():
        loaded = catalogue.cookbooks.get(cookbook)
        for name, value in values.items() if isinstance(values, Mapping) else ():
            spec = None if loaded is None else loaded.spec.params.get(name)
            if spec is None or spec.type in COLUMN_TYPES:
                out.update(_strings_of(value))
    return frozenset(out)


@functools.lru_cache(maxsize=64)
def _names(hidden: frozenset[str]) -> re.Pattern[str] | None:
    """One pattern for every non-empty name of `hidden` as a whole word, the longest first."""
    names = sorted((n for n in hidden if n), key=lambda n: (-len(n), n))
    return re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, names)) + r")(?!\w)") if names else None


def _aliased(value: Any, hidden: frozenset[str]) -> Any:
    """`value` with every whole-word name of `hidden` in its strings as its column alias, at any depth (keys unchanged)."""
    if isinstance(value, str):
        pattern = _names(hidden)
        return value if pattern is None else pattern.sub(lambda m: column_alias(m.group(0)), value)
    if isinstance(value, list):
        return [_aliased(v, hidden) for v in value]
    if isinstance(value, dict):
        return {k: _aliased(v, hidden) for k, v in value.items()}
    return value


def plan_summary(plan: PlanRevision, *, hidden: frozenset[str] = frozenset()) -> bytes:
    """The `jcs` of the plan-stage summary (ruling 15): built only from the `PlanRevision`; no artifact bytes, sha256 or row.
    Under `redacted` each value in `hidden` is its column alias (§32.15 B.3)."""
    steps = []
    for s in plan.steps:
        steps.append({
            "id": s.id, "kind": s.kind, "agent": s.agent, "desk": s.desk, "cookbook": s.origin.cookbook if s.origin else None,
            "depends_on": list(s.depends_on), "inputs": [{"name": b.name, "source": b.source} for b in s.inputs],
            "tools": [{"name": g.name, "level": g.level, "args": _as_pairs(g.args)} for g in s.tools],
            "tool": s.tool, "args": _as_pairs(s.args), "checks": [{"id": c.id, "on_fail": c.on_fail} for c in s.checks],
            "critic": None if s.critic is None else {"rubric": s.critic.rubric, "min_score": s.critic.min_score,
                                                      "critic_blocking": s.critic.blocking},
            "budget": s.budget.model_dump(mode="json"), "side_effect_max": s.side_effect_max, "confirmatory": s.confirmatory})
    p = plan.preregistration
    prereg = None if p is None else {**p.model_dump(mode="json", exclude={"locked"}), "locked": _as_pairs(p.locked)}
    choices = [{**c.model_dump(mode="json", exclude={"inputs", "digest", "choice_id"}), "choice_id": c.choice_id}
               for c in plan.choices]
    summary = {"goal": plan.goal, "success_criteria": list(plan.success_criteria), "data_policy": plan.data_policy,
               "tier": plan.tier, "params": _as_pairs(plan.params), "steps": steps, "preregistration": prereg,
               "choices": choices}
    return jcs(_aliased(summary, hidden) if plan.data_policy == "redacted" and hidden else summary)


# --- the plan pass (ruling 8) -----------------------------------------------------------------------------------------------


async def review_plan(plan: PlanRevision, *, ctx: StepContext, calls: AttemptCalls, charters_dir: Path,
                      hidden: frozenset[str] = frozenset()) -> tuple[CriticVerdict, Sha256Str]:
    """The plan pass: role `plan.review`, system `critic.plan.md`, the plan summary as one `DataPart` (`source="plan"`). Returns
    the verdict and the sha256 of its `jcs` in `ctx.blobs`; M5-6 appends the plan `critic.verdict` with it (ruling 18). A rubric
    that is absent or does not parse, a reply shape, a suspect call or a degraded judge gives `unreviewed` with `service.degraded
    {critic, unreviewed_plan, <detail>}`. `calls` is never used concurrently."""
    text = pinned_text(plan, charters_dir, "critic.plan.md", "critic:plan")
    rubric: Rubric | None = None
    if text is not None:
        try:
            rubric = parse_rubric(text)
        except ValueError:
            rubric = None
        if rubric is not None and rubric.judge_role != "plan.review":
            rubric = None

    async def unreviewed(detail: str | None, findings: Sequence[CriticFinding] = ()) -> tuple[CriticVerdict, Sha256Str]:
        verdict = CriticVerdict(stage="plan", rubric=PLAN_RUBRIC, status="unreviewed", score=None, findings=tuple(findings),
                                judge=None, same_family=False)
        _degraded(calls, "unreviewed_plan", detail)
        return verdict, await _put(ctx, verdict)

    if rubric is None:
        return await unreviewed("rubric_invalid")
    part = _Part(DataPart("plan", "llm", None, scrub_text(plan_summary(plan, hidden=hidden).decode("utf-8"))), "json")
    if _shaped([part]):
        return await unreviewed("reply_shape")
    try:
        reply = await calls.llm("plan.review", rubric.body, PLAN_INSTRUCTIONS, (part.part,),
                                validate=judge_hook(len(rubric.weights)), max_tokens=JUDGE_MAX_TOKENS)
    except llm.EngineDegraded:
        return await unreviewed(None)
    if _suspect(calls):
        return await unreviewed("injection_suspect", [_finding("injection_suspect", None, "major",
                                                              "the judge call carried text that looks like an instruction")])
    parsed = JudgeReply.model_validate(reply)
    scored = score_plan(rubric, parsed)
    engines = await _snapshot(ctx)
    verdict = CriticVerdict(stage="plan", rubric=PLAN_RUBRIC, status=scored.status, score=scored.score,
                            dimensions=parsed.dimensions, findings=scored.findings,
                            judge=_identity(engines, "plan.review"), same_family=same_family(engines, "plan.review"))
    if verdict.same_family:
        _degraded(calls, "same_family")
    return verdict, await _put(ctx, verdict)


def _suspect(calls: AttemptCalls) -> bool:
    last = calls.last
    return last is not None and last[0] in calls.suspect


# --- the results pass (rulings 2, 3, 7, 12) ---------------------------------------------------------------------------------


def _withholding(text: str) -> bool:
    """Ruling 2's policy withholdings: the blind object, `[metadata only: ...]`, and the named `[withheld: ...]` texts."""
    if text.startswith(("[metadata only:", "[withheld: egress_rule_missing:")) or text in _WITHHELD_EXACT:
        return True
    try:
        return json.loads(text) == _BLIND
    except (ValueError, RecursionError):
        return False


class ResultsCritic:
    """`runtime.CriticRunner` (the results pass; rulings 7, 8 and 12). `calls` is never used concurrently."""

    def __init__(self, catalogue: Catalogue, *, content_root: Path, charters_dir: Path) -> None:
        self.catalogue, self.content_root, self.charters_dir = catalogue, content_root, charters_dir

    async def run(self, spec: CriticSpec, *, ctx: StepContext, outputs: tuple[OutputEntry, ...], checks: tuple[Any, ...],
                  calls: AttemptCalls) -> CheckReport:
        plan = ctx.plan
        system = pinned_text(plan, self.charters_dir, "critic.results.md", "critic:results")
        if system is None:
            raise StepKindUnavailable("critic_invalid")
        event_rubric = spec.rubric if len(spec.rubric) <= 128 else None
        rubric = await self._rubric(spec, ctx) if event_rubric is not None else None
        if rubric is None:
            return await self._conclude(ctx, calls, spec, event_rubric, "rubric_invalid", Scored("unreviewed", None, ()), None)
        parts, withheld = await self._parts(ctx, calls, outputs, checks)
        if withheld:
            return await self._conclude(ctx, calls, spec, event_rubric, "unseen_evidence", self._all_unseen(rubric), None)
        if _shaped(parts):
            return await self._conclude(ctx, calls, spec, event_rubric, "reply_shape", Scored("unreviewed", None, ()), None)
        try:
            reply = await calls.llm("review.critique", f"{system}\n\n{rubric.body}", RESULTS_INSTRUCTIONS,
                                    tuple(p.part for p in parts), validate=judge_hook(len(rubric.weights)),
                                    max_tokens=JUDGE_MAX_TOKENS)
        except llm.EngineDegraded:
            return await self._conclude(ctx, calls, spec, event_rubric, None, Scored("unreviewed", None, ()), None)
        if _suspect(calls):
            found = Scored("unreviewed", None, (_finding("injection_suspect", None, "major",
                                                         "the judge call carried text that looks like an instruction"),))
            return await self._conclude(ctx, calls, spec, event_rubric, "injection_suspect", found, None)
        parsed = JudgeReply.model_validate(reply)
        scored = score_results(rubric, parsed, min_score=spec.min_score)
        detail = "unseen_evidence" if scored.status == "unreviewed" else None
        return await self._conclude(ctx, calls, spec, event_rubric, detail, scored, parsed)

    @staticmethod
    def _all_unseen(rubric: Rubric) -> Scored:
        rows = ", ".join(f"d{r}" for r in range(1, len(rubric.weights) + 1))
        return Scored("unreviewed", None, (_finding("unseen_evidence", None, "info", f"unseen rows: {rows}"),))

    async def _rubric(self, spec: CriticSpec, ctx: StepContext) -> Rubric | None:
        """Ruling 7's order, before any call: the path in the pack's list; the pack digest recomputed and equal to its pin
        (`pack_changed:<pack>` else); the bytes read once and parsed, `review.critique` required."""
        named = _RUBRIC_PATH.fullmatch(spec.rubric)
        pack = named.group(1) if named else None
        known = self.catalogue.packs.get(pack) if pack else None
        if pack is None or known is None or spec.rubric not in known.rubrics:
            return None
        try:
            now = await asyncio.to_thread(load_pack, self.content_root / "skills" / pack, root=self.content_root)
        except (ContentError, OSError):
            raise StepKindUnavailable(f"pack_changed:{pack}") from None
        if now.digest != dict(ctx.plan.pins.skills).get(pack):
            raise StepKindUnavailable(f"pack_changed:{pack}")
        try:
            rubric = parse_rubric((self.content_root / spec.rubric).read_bytes().decode("utf-8"))
        except (ValueError, OSError):
            return None
        return rubric if rubric.judge_role == "review.critique" else None

    async def _parts(self, ctx: StepContext, calls: AttemptCalls, outputs: Sequence[OutputEntry],
                     checks: Sequence[Any]) -> tuple[list[_Part], bool]:
        """Ruling 12's parts in order: outputs, checks, method choices, the pre-registration. The flag is whether every
        output part is a policy withholding (no call)."""
        plan, step, parts = ctx.plan, ctx.step, []
        local = ctx.run.data_policy == "local_only"
        written = {o.name: o for o in outputs}
        seen: list[str] = []
        for contract in step.outputs:
            entry = written.get(contract.name)
            if entry is None or contract.name in ("claims", "checks"):
                continue
            binding = InputBinding(name=contract.name, source=f"{step.id}.{contract.name}")
            text, source = await self._view(ctx, calls, entry.sha256, contract.kind, binding, step.id)
            seen.append(text)
            parts.append(_Part(DataPart(f"artifact:{contract.name}", "input", None, text), self._mode(source, local)))
        withheld = all(_withholding(t) for t in seen)
        for outcome in checks:
            text = f"{outcome.status} ({outcome.effect}): {outcome.message}"
            parts.append(_Part(DataPart(f"check:{outcome.check_id}", "check", None, text), "text"))
        resolved = resolve_inputs(ctx)
        for binding in step.inputs:
            if input_kind(plan, binding) != "method_choice.json" or binding.source not in resolved:
                continue
            head = binding.source.rpartition(".")[0]
            text, source = await self._view(ctx, calls, resolved[binding.source].sha256, "method_choice.json", binding, head)
            parts.append(_Part(DataPart(f"artifact:{binding.name}", "input", None, text), self._mode(source, local)))
        prereg = _prereg_sections(plan, step)
        if prereg is not None:
            parts.append(_Part(DataPart("prereg", "plan", None, scrub_text(prereg)), "json"))
        return parts, withheld

    @staticmethod
    def _mode(source: str, local: bool) -> Literal["text", "strings", "none"]:
        if source.startswith("input:report.model:"):
            return "text"
        if source.startswith(("input:method_choice.platform:", "input:profile.json:")) or local:
            return "strings"
        return "none"

    @staticmethod
    async def _view(ctx: StepContext, calls: AttemptCalls, sha: str, kind: str, binding: InputBinding,
                    producer_step: str) -> tuple[str, str]:
        """(the part's text, its filter source): the kind's fixed `[metadata only: <kind>]` for a kind the filter has no view of,
        else the filter's text of the blob, window-capped as `input_summaries` caps a preview."""
        source = input_source(ctx.plan, binding, kind)
        if kind not in _VIEW_KINDS:
            return f"[metadata only: {kind}]", source
        data = await _read(ctx, sha)
        if kind == "profile.json" and len(data) > PROFILE_MAX_BYTES:
            return "[withheld: profile_too_large]", source
        producer = (await producer_view(ctx, producer_step)) if _RESULT_RULE.fullmatch(source) else None
        if kind == "profile.json" or _WHOLE.fullmatch(source):
            shown = calls.filter_text(data.decode("utf-8", errors="replace"), source=source, producer=producer)
            return _fit_profile(shown), source
        text = data[:4 * FILTER_WINDOW_CHARS].decode("utf-8", errors="replace")
        return calls.filter_text(text[:FILTER_WINDOW_CHARS], source=source)[:PREVIEW_CHARS], source

    async def _conclude(self, ctx: StepContext, calls: AttemptCalls, spec: CriticSpec, event_rubric: str | None,
                        detail: str | None, scored: Scored, reply: JudgeReply | None) -> CheckReport:
        judged = scored.status != "unreviewed" and reply is not None
        engines = await _snapshot(ctx) if judged else None
        verdict = CriticVerdict(
            stage="results", rubric=spec.rubric, status=scored.status, score=scored.score,
            dimensions=reply.dimensions if reply is not None else (), findings=scored.findings,
            judge=_identity(engines, "review.critique") if engines else None,
            same_family=same_family(engines, "review.critique") if engines else False)
        if scored.status == "unreviewed":
            _degraded(calls, "not_reviewed", detail)
        if verdict.same_family:
            _degraded(calls, "same_family")
        sha = await _put(ctx, verdict)
        _verdict_event(ctx, calls, stage="results", status=verdict.status, score=verdict.score, rubric=event_rubric,
                       flags=_flags(verdict.findings), cut=(), sha=sha)
        return CheckReport("critic", verdict.status == "pass", detail or verdict.status, verdict=verdict)


# --- the grounding pass (11.3; rulings 4, 5, 13, 14, 22, 23, 24, 28, 31 to 35, 43, 44) -----------------------------------


@dataclass
class _Shown:
    """What one claim source shows a judge, and what `verify_payload` keeps of it."""
    text: str
    value: Json = None
    has_value: bool = False                   # an artifact value: `value` is the located value (or "<value>")
    quote: str | None = None
    searchable: Any = None                    # the located JSON to search for reply-shaped strings, or None
    source: str = ""


@dataclass
class _Producer:
    step: Step
    claims: StepClaims | None
    refs: tuple[DeviationRef, ...]
    sources: dict[str, SourceValues]
    reports: list[Any] = field(default_factory=list)
    shown: dict[tuple[str, int], _Shown] = field(default_factory=dict)
    judged: dict[str, str] = field(default_factory=dict)
    batched: set[str] = field(default_factory=set)


@dataclass
class _Report:
    name: str
    binding: InputBinding
    producer: _Producer
    text: str
    match: Any
    anchors: Mapping[str, tuple[str, ...]]
    source: str
    hidden: tuple[str, ...] = ()              # M6 §3.4: ids of the run's open conflicts this report does not show
    unstated: tuple[str, ...] = ()            # M6-D44: warning codes of the run's bundles whose banner it does not state


def _is_withholding(text: str) -> bool:
    return text.startswith(("[withheld:", "[metadata only:")) or text == "<value>" or _withholding(text)


def _placeholder(leaf: Any) -> bool:
    return isinstance(leaf, str) and (leaf == "<value>" or _MARKER.fullmatch(leaf) is not None)


def _has_leaf(value: Any, *, top: bool) -> bool:
    """Ruling 43 step 1: a leaf (number, boolean, null or string) other than the filter's placeholders; the filtered JSON's own
    top-level `_withheld` member is a placeholder too."""
    stack = [(value, top)]
    while stack:
        item, is_top = stack.pop()
        if isinstance(item, dict):
            stack.extend((v, False) for k, v in item.items() if not (is_top and k == "_withheld"))
        elif isinstance(item, list):
            stack.extend((v, False) for v in item)
        elif not _placeholder(item):
            return True
    return False


def _artifact_text(filtered: Json, found: bool, value: Json, locator: str) -> str:
    """Ruling 43's text of an artifact source: `<value>`, the whole filtered JSON, or `<pointer> = <JSON>`, cut to 200."""
    if not found or locator == "/_withheld":
        return "<value>"
    if not (filtered == _BLIND and not locator) and not _has_leaf(value, top=not locator):
        return "<value>"
    try:
        body = jcs(value).decode("utf-8")[:VALUE_MAX]
    except (CanonicalizationError, RecursionError):
        return "<value>"
    return body if not locator else f"{locator} = {body}"


class GroundingPass:
    """`runtime.GroundingRunner` (11.3). Reports in plan order, claims in `StepClaims` order, batches of `GROUNDING_BATCH`, one
    call at a time: `calls` is never used concurrently (ruling 10)."""

    def __init__(self, *, charters_dir: Path) -> None:
        self.charters_dir = charters_dir

    async def run(self, *, ctx: StepContext, calls: AttemptCalls) -> StepResult:
        plan, step = ctx.plan, ctx.step
        system = pinned_text(plan, self.charters_dir, "critic.grounding.md", "critic:grounding")
        if system is None:
            raise StepKindUnavailable("critic_invalid")
        try:
            resolved = resolve_inputs(ctx)
        except LookupError:
            raise StepKindUnavailable("critic_invalid") from None
        bundles, opens = await self._bundles(ctx)
        notes = await self._upstream(ctx, resolved)
        producers: dict[str, _Producer] = {}
        reports: list[_Report] = []
        for binding in step.inputs:
            head = binding.source.rpartition(".")[0]
            if input_kind(plan, binding) != "report.md" or binding.source not in resolved or head == "run":
                continue
            data = await _read(ctx, resolved[binding.source].sha256)
            if len(data) > PROFILE_MAX_BYTES:
                raise StepKindUnavailable("report_too_large")
            if head not in producers:
                producers[head] = await self._producer(ctx, head, resolved)
            reports.append(await self._analyse(ctx, binding, producers[head], data, bundles, opens))
        for producer in producers.values():
            producer.reports = [r for r in reports if r.producer is producer]
            await self._shown(ctx, calls, producer)
        flags = {"batches": 0, "judged": 0, "shaped": False}
        for producer in producers.values():
            await self._judge(ctx, calls, system, producer, flags)
        return await self._finish(ctx, calls, reports, producers, notes, flags)

    # --- reading ------------------------------------------------------------------------------------------------------------

    async def _upstream(self, ctx: StepContext, resolved: Mapping[str, Any]) -> dict[str, list[str]]:
        """Step 4 with rulings 11, 35 and 44: per plan step, `not_reviewed`, `overridden` and `warned` entries."""
        plan = ctx.plan
        by_id = {s.id: s for s in plan.steps}
        notes: dict[str, list[str]] = {"not_reviewed": [], "overridden": [], "warned": []}
        bound: set[str] = set()
        entries: dict[str, ChecksReport] = {}
        for binding in ctx.step.inputs:
            head = binding.source.rpartition(".")[0]
            if not binding.name.startswith("checks_") or binding.source not in resolved or head not in by_id:
                continue
            bound.add(head)
            data = await _read(ctx, resolved[binding.source].sha256)
            try:
                entries[head] = ChecksReport.model_validate_json(data)
            except ValueError:
                notes["not_reviewed"].append(head)
        ctx_attempts = {a.step_id for a in ctx.run.attempts if a.status in ("succeeded", "degraded")}
        for binding in ctx.step.inputs:               # ruling 44's producers, and ruling 35's unbound checks
            head = binding.source.rpartition(".")[0]
            if input_kind(plan, binding) != "report.md" or head not in by_id or head == "run":
                continue
            planned = by_id[head]
            if planned.critic is None or (
                    ctx.run.data_policy != "local_only"
                    and not input_source(plan, binding, "report.md").startswith("input:report.model:")):
                notes["not_reviewed"].append(head)
            if head not in bound and head in ctx_attempts:
                notes["not_reviewed"].append(head)
        for head, report in entries.items():
            planned = by_id[head]
            outcomes = {o.check_id for o in report.outcomes}
            if ((report.critic is None and planned.critic is not None)
                    or (report.critic is not None and report.critic.status == "unreviewed") or report.injection_suspect > 0
                    or any(c.id not in outcomes for c in planned.checks)):
                notes["not_reviewed"].append(head)
        order = {s.id: i for i, s in enumerate(plan.steps)}
        notes["not_reviewed"] = sorted(set(notes["not_reviewed"]), key=lambda s: order[s])
        for head in sorted(entries, key=lambda s: order[s]):
            report = entries[head]
            critic: CriticRef | None = report.critic
            if critic is not None and critic.status in ("revise", "fail"):
                notes["warned"].append(f"{head}:critic")
            for o in report.outcomes:
                if o.effect == "overridden":
                    notes["overridden"].append(f"{head}:{o.check_id}")
                if o.effect == "warned" and o.status in ("fail", "error"):
                    notes["warned"].append(f"{head}:{o.check_id}")
        return notes

    @staticmethod
    async def _bundles(ctx: StepContext) -> tuple[dict[str, EvidenceBundle], tuple[tuple[str, Conflict], ...]]:
        """M6 §3.4: the run's bundles by sha256 and their open conflicts less the owner-resolved pairs."""
        plan = ctx.plan
        revisions = {plan.revision, plan.parent_revision if plan.reason == LOCK_REASON else plan.revision}
        bundles: dict[str, EvidenceBundle] = {}
        for sha in run_bundles(ctx.run, revisions):
            try:
                bundles[sha] = EvidenceBundle.model_validate_json(await ctx.blobs.get_bytes(sha))
            except READ_ERRORS:
                raise StepKindUnavailable("critic_invalid") from None
        state = getattr(ctx.run, "state", None)             # a PlanSnapshot's RunState (engine/plan_program.py)
        return bundles, open_conflicts(bundles, state.owner_resolved if state is not None else ())

    async def _producer(self, ctx: StepContext, head: str, resolved: Mapping[str, Any]) -> _Producer:
        step = next(s for s in ctx.plan.steps if s.id == head)
        claims: StepClaims | None = None
        refs: tuple[DeviationRef, ...] = ()
        for binding in ctx.step.inputs:
            if binding.source.rpartition(".")[0] != head or binding.source not in resolved:
                continue
            if binding.name.startswith("claims_"):
                data = await _read(ctx, resolved[binding.source].sha256)
                try:
                    claims = StepClaims.model_validate_json(data)
                except ValueError:
                    raise StepKindUnavailable("critic_invalid") from None
            elif binding.name.startswith("checks_"):
                data = await _read(ctx, resolved[binding.source].sha256)
                try:
                    refs = tuple(d for d in ChecksReport.model_validate_json(data).deviations if d.decision == "approved")
                except ValueError:
                    refs = ()
        sources: dict[str, SourceValues] = {}
        parsed: dict[str, Any] = {}
        for claim in claims.claims if claims else ():
            for s in claim.sources:
                if s.kind != "artifact" or s.sha256 is None or s.problem is not None or s.ref in sources:
                    continue
                if s.sha256 not in parsed:
                    parsed[s.sha256] = await self._json(ctx, s.sha256)
                if parsed[s.sha256] is not _NO_JSON:
                    sources[s.ref] = source_values(parsed[s.sha256], s.locator)
        return _Producer(step, claims, refs, sources)

    @staticmethod
    async def _json(ctx: StepContext, sha: str) -> Any:
        """A source blob's strict JSON, bounded; `_NO_JSON` for anything else, never a raise (ruling 23)."""
        try:
            data = await ctx.blobs.get_bytes(sha)
            return _NO_JSON if len(data) > PROFILE_MAX_BYTES else strict_json(data)
        except READ_ERRORS:
            return _NO_JSON

    async def _analyse(self, ctx: StepContext, binding: InputBinding, producer: _Producer, data: bytes,
                       bundles: Mapping[str, EvidenceBundle], opens: Sequence[tuple[str, Conflict]]) -> _Report:
        claims = [c.claim for c in producer.claims.claims] if producer.claims else []
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise StepKindUnavailable("critic_invalid") from None

        def analyse() -> tuple[str, Any, Mapping[str, tuple[str, ...]], tuple[str, ...], tuple[str, ...]]:
            scrubbed = scrub_text(text)
            kw = match_inputs(ctx.plan, ctx.run.request, producer.step, producer.refs, ctx.run.attempts)
            return (scrubbed, match_numbers(scrubbed, claims, producer.sources, **kw),
                    anchor_sentences(scrubbed, figures=kw["figures"]), conflicts_hidden(scrubbed, claims, opens),
                    banners_unstated(scrubbed, list(bundles.values())))
        try:
            scrubbed, match, anchors, hidden, unstated = await asyncio.to_thread(analyse)
        except (DeviationError, *READ_ERRORS):
            raise StepKindUnavailable("critic_invalid") from None
        return _Report(binding.name, binding, producer, scrubbed, match, anchors, input_source(ctx.plan, binding, "report.md"),
                       hidden, unstated)

    # --- what the judge is shown --------------------------------------------------------------------------------------------

    async def _shown(self, ctx: StepContext, calls: AttemptCalls, producer: _Producer) -> None:
        for claim in producer.claims.claims if producer.claims else ():
            for j, source in enumerate(claim.sources, 1):
                producer.shown[(claim.claim.id, j)] = await self._source(ctx, calls, source)

    async def _source(self, ctx: StepContext, calls: AttemptCalls, src: ResolvedSource) -> _Shown:
        """Ruling 5's text of one source, ruling 43's for an artifact, ruling 13's kind and limits."""
        if src.sha256 is None or src.problem not in (None, "not_cell_derived"):
            return _Shown("[withheld: unresolved]")
        if src.kind == "tool_result":
            return _Shown("[withheld: tool_result]")
        if src.kind == "evidence":
            return await self._quote(ctx, src)
        if src.problem == "not_cell_derived":
            return _Shown("[withheld: not_computed]")
        found = self._identify(ctx, src)
        if found is None:
            return _Shown("[withheld: unknown_source]")
        kind, name, step_id = found
        binding = InputBinding(name=name, source=f"{step_id}.{name}" if step_id else f"run.{name}")
        source = input_source(ctx.plan, binding, kind)
        if kind not in _JSON_KINDS:
            return _Shown(f"[withheld: no_locator:{kind}]", source=source)
        try:
            data = await ctx.blobs.get_bytes(src.sha256)
            if len(data) > PROFILE_MAX_BYTES:
                return _Shown("<value>", value="<value>", has_value=True, source=source)
            strict_json(data)
            text = data.decode("utf-8")
        except READ_ERRORS:
            return _Shown("<value>", value="<value>", has_value=True, source=source)
        producer = await self._limits(ctx, step_id, src.sha256) if _RESULT_RULE.fullmatch(source) else None
        filtered = calls.filtered_json(text, source=source, producer=producer)
        if filtered is None:
            return _Shown("<value>", value="<value>", has_value=True, source=source)
        ok, value = locate(filtered, src.locator)
        return _Shown(_artifact_text(filtered, ok, value, src.locator), value if ok else "<value>", True,
                      searchable=value if ok else None, source=source)

    @staticmethod
    def _identify(ctx: StepContext, src: ResolvedSource) -> tuple[str, str, str | None] | None:
        """Ruling 13: the (kind, name, step) of a source's artifact, from its alias or from the one input or output holding its
        sha256; None when unknown, ambiguous or of another run."""
        plan = ctx.plan
        try:
            parsed = parse_ref(src.ref.partition("#")[0])
        except ValueError:
            return None
        if isinstance(parsed, AliasRef):
            if parsed.run_id != ctx.run.run_id or parsed.project != ctx.run.project_id:
                return None
            if parsed.step == "_run":
                hit = next((i for i in plan.inputs if i.name == parsed.name), None)
                return None if hit is None else (hit.kind, hit.name, None)
            owner = next((s for s in plan.steps if s.id == parsed.step), None)
            contract = next((c for c in owner.outputs if c.name == parsed.name), None) if owner else None
            return None if contract is None else (contract.kind, contract.name, parsed.step)
        assert isinstance(parsed, IdentityRef)
        hits = {(i.kind, i.name, None) for i in plan.inputs if i.sha256 == parsed.sha256}
        for a in ctx.run.attempts:
            owner = next((s for s in plan.steps if s.id == a.step_id), None)
            for o in a.outputs:
                contract = next((c for c in owner.outputs if c.name == o.name), None) if owner else None
                if o.sha256 == parsed.sha256 and contract is not None:
                    hits.add((contract.kind, o.name, a.step_id))
        return next(iter(hits)) if len(hits) == 1 else None

    @staticmethod
    async def _limits(ctx: StepContext, step_id: str | None, sha: str) -> Any:
        """Ruling 13: `producer_view` only when the attempt it reads holds the cited sha256; a run input gets None (blind)."""
        if step_id is None:
            return None
        names = {b.source.rpartition(".")[2] for b in ctx.step.inputs if b.source.rpartition(".")[0] == step_id}
        done = sorted((a for a in ctx.run.attempts if a.step_id == step_id and a.status in ("succeeded", "degraded")),
                      key=lambda a: (a.revision, a.attempt))
        picked = {id(a): a for a in ([next((x for x in reversed(done) if any(o.name == n for o in x.outputs)), None)
                                      for n in names] if names else done[-1:]) if a is not None}
        if len(picked) != 1 or not any(o.sha256 == sha for a in picked.values() for o in a.outputs):
            return None
        return await producer_view(ctx, step_id)

    @staticmethod
    async def _quote(ctx: StepContext, src: ResolvedSource) -> _Shown:
        try:
            data = await ctx.blobs.get_bytes(src.sha256 or "")
            items = json.loads(data)["items"] if len(data) <= PROFILE_MAX_BYTES else None
            hit = next((i for i in items if isinstance(i, dict) and i.get("id") == src.locator), None)
            quote = nfc(hit["quote"]) if hit is not None and isinstance(hit.get("quote"), str) else None
        except (*READ_ERRORS, KeyError, StopIteration):
            quote = None
        if quote is None:
            return _Shown("<value>")
        if len(quote) > QUOTE_MAX:
            return _Shown("[withheld: quote_too_long]")
        clean = scrub_text(quote)
        return _Shown(clean, quote=clean)

    # --- the judge ----------------------------------------------------------------------------------------------------------

    def _sent(self, producer: _Producer, claim: StepClaim, local: bool) -> str:
        """Ruling 34: the report's own sentence for the claim when a report the judge may trust holds it, else `Claim.text`."""
        sentences = [s for r in producer.reports if local or r.source.startswith("input:report.model:")
                     for s in r.anchors.get(claim.claim.id, ())]
        return "\n".join(sentences) if sentences else claim.claim.text

    async def _judge(self, ctx: StepContext, calls: AttemptCalls, system: str, producer: _Producer,
                     flags: dict[str, Any]) -> None:
        local = ctx.run.data_policy == "local_only"
        eligible: list[tuple[StepClaim, str]] = []
        for claim in producer.claims.claims if producer.claims else ():
            sent = self._sent(producer, claim, local)
            shown = [producer.shown[(claim.claim.id, j)] for j in range(1, len(claim.sources) + 1)]
            if (shown and not all(_is_withholding(s.text) for s in shown) and len(sent) <= SENT_MAX
                    and claim.claim.id not in {c.claim.id for c, _ in eligible}):
                eligible.append((claim, nfc(sent)))
        for start in range(0, len(eligible), GROUNDING_BATCH):
            batch = eligible[start:start + GROUNDING_BATCH]
            parts: list[_Part] = []
            for i, (claim, sent) in enumerate(batch, 1):
                parts.append(_Part(DataPart(f"claim:c{i}", "llm", None, scrub_text(sent)), "text"))
                for j in range(1, len(claim.sources) + 1):
                    shown = producer.shown[(claim.claim.id, j)]
                    platform = shown.source.startswith("input:method_choice.platform:")
                    mode: Literal["text", "strings", "none"] = (
                        "text" if shown.quote is not None else
                        "strings" if shown.searchable is not None and (local or platform) else "none")
                    parts.append(_Part(DataPart(f"value:c{i}:{j}", "grounding", None, shown.text), mode, shown.searchable,
                                       shown.searchable is not None))
            flags["batches"] += 1
            producer.batched.update(c.claim.id for c, _ in batch)
            if _shaped(parts):
                flags["shaped"] = True
                continue
            try:
                reply = await calls.llm("review.grounding", system, GROUNDING_INSTRUCTIONS, tuple(p.part for p in parts),
                                        validate=grounding_hook(len(batch)), max_tokens=GROUNDING_MAX_TOKENS)
            except llm.EngineSkipped:
                continue
            if _suspect(calls):
                continue
            flags["judged"] += 1
            entries = GroundingReply.model_validate(reply).claims
            for i, (claim, _) in enumerate(batch, 1):
                mine = [e for e in entries if e.id == f"c{i}"]
                if len(mine) == 1 and mine[0].verdict != "unjudged":
                    producer.judged[claim.claim.id] = mine[0].verdict

    # --- the verdict --------------------------------------------------------------------------------------------------------

    async def _finish(self, ctx: StepContext, calls: AttemptCalls, reports: list[_Report], producers: Mapping[str, _Producer],
                      notes: dict[str, list[str]], flags: dict[str, Any]) -> StepResult:
        rows: list[GroundingReport] = []
        outputs: list[tuple[str, bytes]] = []
        no_batch: list[str] = []
        unjudged_any = False
        for report in reports:
            producer = report.producer
            claims = {c.claim.id: c for c in producer.claims.claims} if producer.claims else {}
            values = {(cid, s.ref): producer.shown[(cid, j)].value for cid, c in claims.items()
                      for j, s in enumerate(c.sources, 1)
                      if s.kind == "artifact" and s.sha256 is not None and s.problem is None
                      and producer.shown[(cid, j)].has_value}
            quotes = {(cid, s.ref): producer.shown[(cid, j)].quote for cid, c in claims.items()
                      for j, s in enumerate(c.sources, 1) if producer.shown[(cid, j)].quote is not None}
            judged = {cid: producer.judged.get(cid, "unjudged") for cid in claims}
            verify = verify_payload(report.text, report.match, claims, values, report=report.name, judged=judged,  # type: ignore[arg-type]
                                    step_id=producer.step.id, quotes=quotes)
            order = [c.id for c in verify.claims]
            unresolved = {cid for cid, _ in citations_resolve(producer.claims.claims if producer.claims else ())}
            unresolved |= set(report.match.coarse) | {cid for cid, c in claims.items() if not c.sources}

            def pick(wanted: set[str], order: list[str] = order) -> tuple[str, ...]:
                return tuple(cid for cid in order if cid in wanted)
            row = GroundingReport(
                report=report.name, untraced=report.match.untraced, unknown_anchors=report.match.unknown_anchors,
                false_claims=pick(set(report.match.false_claims)), citations_unresolved=pick(unresolved),
                unsupported=pick({c for c, v in judged.items() if v == "unsupported"}),
                partial=pick({c for c, v in judged.items() if v == "partial"}),
                unjudged=pick({c for c, v in judged.items() if v == "unjudged"}),
                request_literals=report.match.request_literals, conflicts_hidden=report.hidden,
                banners_unstated=report.unstated)
            rows.append(row)
            unjudged_any = unjudged_any or bool(row.unjudged)
            if not any(a in producer.batched for a in report.anchors):
                no_batch.append(producer.step.id)
            outputs.append((f"{report.name}_grounded", report.match.cut_text.encode("utf-8")))
            outputs.append((f"{report.name}_verify", jcs(verify.model_dump(mode="json"))))
        order_of = {s.id: i for i, s in enumerate(ctx.plan.steps)}
        not_reviewed = sorted({*notes["not_reviewed"], *no_batch}, key=lambda s: order_of[s])
        findings = tuple(code for code, hit in (("conflict_hidden", any(r.hidden for r in reports)),
                                                ("banner_unstated", any(r.unstated for r in reports))) if hit)
        clean = (all(not getattr(r, n) for r in rows for n in GroundingReport.model_fields if n != "report")
                 and not not_reviewed and not notes["overridden"] and not notes["warned"] and not findings)
        batches, judged_n = flags["batches"], flags["judged"]
        status = ("unreviewed" if (batches and not judged_n) or (not batches and clean)
                  else "pass" if not no_batch and judged_n == batches and clean else "attention")
        engines = await _snapshot(ctx) if judged_n else None
        verdict = GroundingVerdict(
            status=status, reports=tuple(rows), not_reviewed=tuple(not_reviewed), overridden=tuple(notes["overridden"]),
            warned=tuple(notes["warned"]), judge=_identity(engines, "review.grounding") if engines else None,
            same_family=same_family(engines, "review.grounding") if engines else False)
        if flags["shaped"]:
            _degraded(calls, "not_reviewed", "reply_shape")
        if no_batch or not reports:
            _degraded(calls, "not_reviewed", "no_claims")
        if unjudged_any or status == "unreviewed":
            _degraded(calls, "not_reviewed", "ungrounded_claims")
        if verdict.same_family:
            _degraded(calls, "same_family")
        sha = await _put(ctx, verdict)
        cut = [] if ctx.run.data_policy == "local_only" else [
            u for r in rows for u in r.untraced if u != "<url removed>"]
        _verdict_event(ctx, calls, stage="grounding", status=status, score=None, rubric=None, flags=findings, cut=cut, sha=sha)
        entries = [OutputEntry(name="grounding", alias=_alias(ctx, "grounding"), sha256=sha)]
        for name, data in outputs:
            entries.append(OutputEntry(name=name, alias=_alias(ctx, name), sha256=await ctx.blobs.put_bytes(data)))
        return StepResult("succeeded", outputs=tuple(entries))


_NO_JSON: Any = object()


def _alias(ctx: StepContext, name: str) -> str:
    return f"art://{ctx.run.project_id}/{ctx.run.run_id}/{ctx.step.id}/{name}"
