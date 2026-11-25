"""The report checks of docs/contracts/M5a.md 6.4 as Revision 16 amends it (M5-2 rulings 9, 16 and 22, S3 and S4; M5-F rulings
18 and 20), and `match_inputs` (M5a Revision 18's ruling 14).

Contract (each a `PlatformCheck` registered in `PLATFORM_CHECKS`). A check over reports reads the step's written `report.md`
outputs in declared order, each at most `PROFILE_MAX_BYTES` as UTF-8, is `error` when none is written, and its rule holds for
each report; with two or more reports a message names the output beside each item.
- `match_inputs(plan, request, step, deviations, attempts)` is pure and gives the keyword arguments of `match_numbers`, one
  set shared by `report.numbers_traced` and M5-4's grounding pass (M5a Revision 18's ruling 14): `params`, `plan.params`;
  `request_numbers`, the finite values of `number_tokens` over `request["text"]` ("" when absent); `prereg_numbers`, the
  numeric leaves of `prereg_projection(overlay(plan.preregistration, deviations))`, [] with no pre-registration; and
  `figures`, the aliases of `step`'s `figure.png` input bindings that the runtime's `_resolve` binds over `attempts` (a run
  input's alias, else the alias of the latest succeeded or degraded attempt's output of that name; 8.1; M5a Revision 17's
  ruling 16, K5). A binding that cannot be bound adds nothing: it never raises `MissingRef`. A deviation `overlay` refuses
  raises `DeviationError`; the caller names it. It tokenises the request, so a caller on an event loop runs it in a thread.
- `report.numbers_traced`: 6.5's `match_numbers` over each report, with the step's claims; `SourceValues` only for a source of
  kind `artifact` with a sha256 and no problem, from its JSON read bounded and strict (ruling 9); and `match_inputs` of the
  attempt's plan, the run's request, the step, this attempt's approved deviations and the run's attempts (a
  `DeviationError` is `error`, `deviation_error`). The inputs are built, and each report is parsed and
  matched, through `asyncio.to_thread`, one at a time (ruling 21, F4), so a large report never holds the event loop.
  A source above `PROFILE_MAX_BYTES` (never decoded) or not strict JSON (a
  figure, a CSV) has no JSON value: it gives no `SourceValues`, so a number bound to it is untraced (ruling 9's fail closed),
  and it is never `error`, whether or not a number is bound to it. It fails on any untraced number, removed URL or unknown
  anchor. The message names each untraced number by its line of the report (`line 12`, `<output> line 12` with two reports;
  a number in a block that rule 1 rewrote into one line is named by the block's first line) and its anchor
  id as `json.dumps`, never by its value, and counts removed URLs; `details.untraced` holds each entry with its text.
- `report.citations_resolve`: fails on each (claim, source) `citations_resolve` lists (6.6), named by claim id and problem code.
- `report.claims_cited`: fails on each claim of kind `number`, `fact` or `method` with no source.
- `report.sections_present`: fails on each `args.required` heading with no `## <heading>` line; `args.required` must be a list of
  strings (else `error`).
- `report.limitations_present`: fails when `## Assumptions and limitations` is absent or its section has no non-blank line, and
  (M4b Revision 30 item 4, UX-9) when the plan's pre-registration names inputs in `rows_seen_before_lock` and the section lacks,
  for each, a line holding `rows of <input> were viewed before pre-registration` (case-insensitive); the message names the
  missing line, so the writer's retry can add it.
- `report.prereg_adherence`: with no pre-registration, `pass`. For a confirmatory plan (a pre-registration and a confirmatory
  step, 10.2) the `## Pre-registration` section must exist and name `primary_metric`, and, when the block has hypotheses,
  each one's effective alpha and the block's `multiplicity`. Each value may be the registered block's (the attempt's
  revision's) or the overlaid block's (6.4's last paragraph: a step allowed to deviate does not fail; the published report
  lists the deviation beside the registered plan, M5-D22). An alpha is stated by a number token of the section whose value
  is alpha, or rounds to it with a last printed digit worth at most a tenth of it (two significant digits: '0.0167' and
  '0.017' state 1/60; '0.02' and '0.03' do not state 0.025, nor '0.1' 0.05, nor '0', '0.0' and '0%' any alpha). A token with
  a unit (% or pp) is read only as 100 alpha: '2.5%' states 0.025, '0.05%' does not state 0.05. Limit: a number equal in
  value to alpha (an MDE of 5% against alpha 0.05) still states it (see `_states`). With `exploratory_allowed` false, any
  heading containing "exploratory" fails, in any plan. A failing item holds the overlaid value as `expected`, the
  registered one as `registered` when they differ, and for an alpha the section's number tokens as `found`;
  each failing section's sha256 is in `details.sections`, and each Exploratory item holds its line and its stripped
  heading's sha256, so two different failures never give equal bytes (S3).
- `report.why_not_present` (ruling 16): `args.alternatives` comes only from a `tables.evaluate` record (ruling 11). A bare
  reference gives 6.4's literal set (each alternative's `test` but a `default` or tie row's, and the leading `name:` of each
  `;` clause of `why_not`) plus the members of `selected.alternatives` when it is a set cell; a path must hold a set cell or a
  list of names, its members. `*` is never a literal. Each report must name every literal.
Readings where 6.4 is silent (ruling 22; stated in M5-2's commit for its review):
- A `## <heading>` line is a line that, stripped of surrounding whitespace, is exactly `## ` and the heading, case included. A
  section runs from its heading line to the next line that, stripped, starts a level-1 or level-2 heading.
- A literal, a `primary_metric` and a `multiplicity` are named when the text holds them case-insensitively as whole words (no
  letter or digit right before or after; a plural `s` or `es` allowed), `_` equal to itself, a space, a hyphen, U+2011, U+2013 or
  `'s ` (6.4's normalisation): `postgresql_recursive_cte` is named by "PostgreSQL recursive CTEs", `mse` not by "RMSE". A match
  inside a longer, different name of `_LONGER` does not count: `hochberg` is not named by "Benjamini-Hochberg" or "Benjamini and
  Hochberg", `bonferroni` not by "Holm-Bonferroni" or "Bonferroni-Holm", `brier` not by "Brier skill score", `accuracy` not by
  "balanced accuracy". The rest of the list is the shipped decision tables' own names: `brunner_munzel` not by "Brunner-Munzel
  studentized permutation" or "Brunner-Munzel CI for delta"; `welch_t` not by "Welch t interval"; `paired_t` not by "paired t
  Holm" (which does name `holm`, Holm's correction); `sign_test`, `two_proportion_z`, `mcnemar_mid_p` and
  `difference_of_correlated_proportions` not by the same name after "pairwise"; `mean_difference` not by "t interval on mean
  difference"; `rate_ratio` not by "MDE rate ratio"; `sd_units` not by "SD units of differences"; `bar` not by "stacked bar";
  `postgresql` not by "PostgreSQL Citus", "PostgreSQL JSONB", "PostgreSQL recursive CTE", "PostgreSQL unlogged table" or
  "PostgreSQL plus DuckDB replica", which does not name `duckdb` either; `star_schema` not by "wide denormalized or star schema";
  `group_kfold` not by "stratified group kfold"; `stratified_kfold` not by "stratified kfold if classification else kfold";
  `last_time_block` not by "last time block per entity"; `nested` not by "nested forward chaining" or "nested outer folds only".
  The list holds every such pair between a name the check can take as a literal from a decision table (a why_not clause's name, a
  member of an options or alternatives set cell, an `out.*` cell that is one identifier) and an identifier of that table's `out.*`
  cells (a test scans them; chart_choice's free-text `out.override_reason` is left out). Limits: a metric is free-form, so another
  compound name still names its shorter part, and the word `none` names `none` anywhere in the section ("Deviations: none"
  included).
- An Exploratory heading is a line that, stripped, starts with one to six `#` and contains "exploratory" in any case.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
from bisect import bisect_right
from collections.abc import Collection, Mapping, Sequence
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from ds_agents.artifacts.numbers import NumberToken, number_tokens
from ds_agents.checks.claims import (
    NumberMatch,
    SourceValues,
    citations_resolve,
    match_numbers,
    source_values,
    strip_urls_with_lines,
)
from ds_agents.checks.models import DeviationError, overlay, prereg_projection
from ds_agents.checks.registry import (
    CheckError,
    declared,
    output_text,
    overlaid,
    platform,
    platform_record,
    result,
    shown,
    strict_json,
)
from ds_agents.engine.runtime import PROFILE_MAX_BYTES, _resolve  # ruling 14: `_resolve`'s rule, imported, never copied
from ds_agents.plan.tables import TableError, parse_cell

if TYPE_CHECKING:
    from ds_agents.checks.models import CheckResult, DeviationRef
    from ds_agents.checks.registry import PlatformInputs
    from ds_agents.engine.program import AttemptRow
    from ds_agents.plan.ir import Claim, InputBinding, Json, MethodChoice, PlanRevision, Preregistration, Step

__all__ = ["input_kind", "match_inputs", "names", "numeric_leaves"]

_SEP = r"(?:[ _\-‑–]|'s )"                     # 6.4: `_` equal to a space, a hyphen, U+2011, U+2013 or `'s `
_LONGER: Mapping[str, tuple[str, ...]] = MappingProxyType({   # a name that a longer, different name holds (ruling 22's reading)
    "hochberg": ("benjamini_hochberg", "benjamini_and_hochberg"),  # Hochberg's FWER step-up is not Benjamini-Hochberg's FDR
    "bonferroni": ("holm_bonferroni", "bonferroni_holm"),        # Holm's step-down is not single-step Bonferroni
    "brier": ("brier_skill_score",),                             # shipped metric names (ml.tabular_classification)
    "accuracy": ("balanced_accuracy",),
    # the shipped decision tables' own names (the scan test of tests/checks/test_platform_report.py finds every pair)
    "brunner_munzel": ("brunner_munzel_studentized_permutation", "brunner_munzel_ci_for_delta"),
    "welch_t": ("welch_t_interval",),
    "paired_t": ("paired_t_holm",),
    "sign_test": ("pairwise_sign_test",),
    "two_proportion_z": ("pairwise_two_proportion_z",),
    "mcnemar_mid_p": ("pairwise_mcnemar_mid_p",),
    "difference_of_correlated_proportions": ("pairwise_difference_of_correlated_proportions",),
    "mean_difference": ("t_interval_on_mean_difference",),
    "rate_ratio": ("mde_rate_ratio",),
    "sd_units": ("sd_units_of_differences",),
    "bar": ("stacked_bar",),
    "postgresql": ("postgresql_citus", "postgresql_jsonb", "postgresql_recursive_cte", "postgresql_unlogged_table",
                   "postgresql_plus_duckdb_replica"),
    "duckdb": ("postgresql_plus_duckdb_replica",),
    "star_schema": ("wide_denormalized_or_star_schema",),
    "onehot": ("native_categorical_hgb_onehot_linear", "tfidf_onehot"),        # ml.model_family's out.encoding names
    "group_kfold": ("stratified_group_kfold",),
    "stratified_kfold": ("stratified_kfold_if_classification_else_kfold",),
    "last_time_block": ("last_time_block_per_entity",),
    "nested": ("nested_forward_chaining", "nested_outer_folds_only"),
})
_CLAUSE = re.compile(r"^\s*([a-z][a-z0-9_]*)\s*:")      # a why_not clause's leading name (6.4)
_NEWLINE = re.compile(r"\r\n?|\n")                       # the line breaks strip_urls keeps (claims.py)
_SECTION_END = re.compile(r"#{1,2}(?:\s|$)")
_HEADING = re.compile(r"#{1,6}(?:\s|$)")
_URL = "<url removed>"
_LIMITATIONS = "## Assumptions and limitations"
_VIEWED = "rows of {} were viewed before pre-registration"          # M4b Revision 30 item 4
_PREREG = "## Pre-registration"
_NO_JSON: Any = object()                                 # a claim source with no JSON value (see `_sources`)


def _words(literal: str) -> str:
    return _SEP.join(map(re.escape, literal.split("_")))


def names(text: str, literal: str) -> bool:
    """`text` names `literal` (see the module docstring). Each match is looked up among the longer names' spans by bisection,
    so a text full of matches costs n log n, never n squared."""
    found = re.finditer(rf"(?<![^\W_]){_words(literal)}(?:e?s)?(?![^\W_])", text, re.IGNORECASE)
    longer = sorted(m.span() for other in _LONGER.get(literal.lower(), ()) for m in re.finditer(_words(other), text,
                                                                                                re.IGNORECASE))
    starts, reach, end = [a for a, _ in longer], [], 0
    for _, b in longer:                                  # reach[i]: the furthest end of the longer spans starting at or before
        end = max(end, b)                                # starts[i]
        reach.append(end)
    for m in found:
        i = bisect_right(starts, m.start()) - 1
        if i < 0 or reach[i] < m.end():                  # not inside a longer name
            return True
    return False


async def _reports(inputs: PlatformInputs) -> list[tuple[str, str]]:
    written = [(name, entry) for name, entry in declared(inputs, "report.md") if entry is not None]
    if not written:
        raise CheckError("the step wrote no report.md output", "no_report")
    return [(name, await output_text(inputs, entry)) for name, entry in written]


def _section(text: str, heading: str) -> list[str] | None:
    lines = _NEWLINE.split(text)
    start = next((i for i, ln in enumerate(lines) if ln.strip() == heading), None)
    if start is None:
        return None
    body: list[str] = []
    for ln in lines[start + 1:]:
        if _SECTION_END.match(ln.strip()):
            break
        body.append(ln)
    return body


# --- report.numbers_traced (6.5) ------------------------------------------------------------------------------------------------


def input_kind(plan: PlanRevision, binding: InputBinding) -> str | None:
    """The artifact kind a step input is bound to: a run input's kind for `run.<name>`, else the producer step's output
    contract's; None when the plan holds neither. Public for M5-5's `report.render` (the lead's M5-5 build ruling 4)."""
    head, _, name = binding.source.rpartition(".")
    if head == "run":
        return next((i.kind for i in plan.inputs if i.name == name), None)
    step = next((s for s in plan.steps if s.id == head), None)
    return None if step is None else next((c.kind for c in step.outputs if c.name == name), None)


def numeric_leaves(value: Any) -> list[float]:
    """Every number at any depth of a JSON value, as floats, in document order; a boolean is no number. The check gives it
    `prereg_projection`'s value for rule 6 (a)'s `prereg_numbers`. Public for M5-5's `report.render` (as `input_kind`)."""
    if isinstance(value, bool):
        return []
    if isinstance(value, int | float):
        return [float(value)]
    if isinstance(value, Mapping):
        return [x for v in value.values() for x in numeric_leaves(v)]
    if isinstance(value, list | tuple):
        return [x for v in value for x in numeric_leaves(v)]
    return []


def match_inputs(plan: PlanRevision, request: Mapping[str, Json], step: Step, deviations: Sequence[DeviationRef],
                 attempts: Sequence[AttemptRow]) -> dict[str, Any]:
    """The keyword arguments of `match_numbers` for `step`'s reports (M5a Revision 18's ruling 14; see the module docstring).
    Pure. Raises `DeviationError` when `overlay` refuses a ref."""
    p = plan.preregistration
    # `_resolve` raises `MissingRef` only for a binding that is not optional, so the figure bindings are asked as optional
    # ones: the set is the bound one, and a binding that cannot be bound adds nothing
    asked = step.model_copy(update={"inputs": tuple(b.model_copy(update={"optional": True}) for b in step.inputs
                                                    if input_kind(plan, b) == "figure.png")})
    return {"params": plan.params,
            "request_numbers": [t.value for t in number_tokens(str(request.get("text", ""))) if math.isfinite(t.value)],
            "prereg_numbers": [] if p is None else numeric_leaves(prereg_projection(overlay(p, deviations))),
            "figures": frozenset(bound.alias for bound in _resolve(asked, plan, attempts).values())}


def _source_json(data: bytes) -> Any:
    """A claim source's JSON, read bounded and strict (ruling 9's caller); `_NO_JSON` when it has none, never an error."""
    if len(data) > PROFILE_MAX_BYTES:                            # never decoded (ruling 14's bound)
        return _NO_JSON
    try:
        return strict_json(data)
    except (ValueError, RecursionError):
        return _NO_JSON


async def _sources(inputs: PlatformInputs) -> dict[str, SourceValues]:
    parsed: dict[str, Any] = {}
    out: dict[str, SourceValues] = {}
    for step_claim in inputs.claims:
        for s in step_claim.sources:
            if s.kind != "artifact" or s.sha256 is None or s.problem is not None or s.ref in out:
                continue                                         # ruling 9: only a computed artifact source traces
            if s.sha256 not in parsed:
                parsed[s.sha256] = _source_json(await inputs.ctx.blobs.get_bytes(s.sha256))
            if parsed[s.sha256] is not _NO_JSON:                 # else no SourceValues: a number bound to it is untraced
                out[s.ref] = source_values(parsed[s.sha256], s.locator)
    return out


def _matched(text: str, claims: Sequence[Claim], sources: Mapping[str, SourceValues], kw: Mapping[str, Any],
             ) -> tuple[NumberMatch, list[int]]:
    """One report's `NumberMatch` and the report's line of each of its untraced tokens, in text order. The match's
    offsets are in the text rule 1 leaves, so `strip_urls_with_lines` gives that text once more with its line map (one
    strip for the map). It parses the whole report, so its caller runs it in a thread (M5a Revision 17's ruling 21, F4);
    each call builds its own parsers."""
    match = match_numbers(text, claims, sources, **kw)
    stripped, _, rows = strip_urls_with_lines(text, figures=kw["figures"])
    starts = [0, *(m.end() for m in _NEWLINE.finditer(stripped))]
    return match, [rows[bisect_right(starts, b.start) - 1] for b in match.bindings if b.status == "untraced"]


@platform("report.numbers_traced")
async def numbers_traced(inputs: PlatformInputs) -> CheckResult:
    reports = await _reports(inputs)
    ctx, claims = inputs.ctx, [c.claim for c in inputs.claims]
    sources = await _sources(inputs)
    try:                                                         # ruling 14's one set of inputs; ruling 21: off the event loop
        kw = await asyncio.to_thread(match_inputs, ctx.plan, ctx.run.request, ctx.step, inputs.deviations, ctx.run.attempts)
    except DeviationError as error:                              # as `overlaid` names it: its message holds no proposed value
        raise CheckError("an approved deviation cannot be applied", "deviation_error", error=str(error)) from None
    many = len(reports) > 1
    untraced: list[Json] = []
    unknown: list[Json] = []
    items: list[str] = []
    urls, false_claims, coarse, literals = 0, set(), set(), []
    for name, text in reports:
        # ruling 21 (F4): a report has no size cap, so each is parsed and matched in a thread, one at a time. match_numbers'
        # offsets are in the text rule 1 leaves, where a rewritten block or a marker line joins lines (M5a Revision 17's
        # ruling 16); `numbers` holds each untraced token's line of the report (M5-F ruling 20: the report's line number)
        match, numbers = await asyncio.to_thread(_matched, text, claims, sources, kw)
        tokens = iter(zip((b for b in match.bindings if b.status == "untraced"), numbers, strict=True))
        for entry in match.untraced:
            if entry == _URL:
                urls += 1
                untraced.append({"output": name, "text": entry})
                continue
            token, number = next(tokens)
            untraced.append({"output": name, "line": number, "text": entry, "anchor": token.claim_id})
            items.append(f"{name} line {number}" if many else f"line {number}")
            if token.claim_id is not None:
                items[-1] += f" anchor {json.dumps(token.claim_id)}"
        unknown += [{"output": name, "anchor": a} for a in match.unknown_anchors]
        false_claims |= set(match.false_claims)
        coarse |= set(match.coarse)
        literals += match.request_literals
    if not untraced and not unknown:
        return result("report.numbers_traced", "pass", "every number traces",
                      **({"request_literals": literals} if literals else {}))
    parts = ([f"untraced numbers at {', '.join(items)}"] if items else []) + ([f"urls removed: {urls}"] if urls else [])
    if unknown:
        parts.append("unknown anchors: " + ", ".join(json.dumps(u["anchor"]) for u in unknown))
    details: dict[str, Json] = {"untraced": untraced, "unknown_anchors": unknown}
    if false_claims:
        details["false_claims"] = sorted(false_claims)
    if coarse:
        details["coarse"] = sorted(coarse)
    return result("report.numbers_traced", "fail", "; ".join(parts), **details)


# --- report.citations_resolve and report.claims_cited (6.6) ---------------------------------------------------------------------


@platform("report.citations_resolve")
async def citations(inputs: PlatformInputs) -> CheckResult:
    bad = citations_resolve(inputs.claims)
    if not bad:
        return result("report.citations_resolve", "pass", "every claim source resolves")
    named = ", ".join(f"{json.dumps(cid)} ({s.problem or 'unresolved'})" for cid, s in bad)
    return result("report.citations_resolve", "fail", f"{len(bad)} claim sources do not resolve: {named}",
                  unresolved=[{"claim": cid, "ref": s.ref, "kind": s.kind, "problem": s.problem} for cid, s in bad])


@platform("report.claims_cited")
async def claims_cited(inputs: PlatformInputs) -> CheckResult:
    uncited = [c.claim.id for c in inputs.claims if c.claim.kind in ("number", "fact", "method") and not c.claim.sources]
    if not uncited:
        return result("report.claims_cited", "pass", "every number, fact and method claim cites a source")
    return result("report.claims_cited", "fail", f"{len(uncited)} claims have no source: " + ", ".join(map(json.dumps, uncited)),
                  uncited=uncited)


# --- report.sections_present and report.limitations_present ---------------------------------------------------------------------


@platform("report.sections_present")
async def sections_present(inputs: PlatformInputs) -> CheckResult:
    required = inputs.args.get("required")
    if not isinstance(required, list | tuple) or not all(isinstance(h, str) for h in required):
        raise CheckError("args.required is not a list of headings", "bad_args", argument="required")
    reports = await _reports(inputs)
    missing: list[Json] = []
    items: list[str] = []
    for name, text in reports:
        lines = {ln.strip() for ln in _NEWLINE.split(text)}
        for heading in required:
            if f"## {heading}" not in lines:
                missing.append({"output": name, "heading": heading})
                items.append((f"{name}: " if len(reports) > 1 else "") + shown(inputs, "required", f"## {heading}"))
    if not missing:
        return result("report.sections_present", "pass", "every required heading is present")
    return result("report.sections_present", "fail", "missing " + ", ".join(items), missing=missing)


@platform("report.limitations_present")
async def limitations_present(inputs: PlatformInputs) -> CheckResult:
    reports = await _reports(inputs)
    prereg = inputs.ctx.plan.preregistration
    viewed = prereg.rows_seen_before_lock if prereg is not None else ()
    missing: list[Json] = []
    items: list[str] = []
    for name, text in reports:
        where = f"{name}: " if len(reports) > 1 else ""
        body = _section(text, _LIMITATIONS)
        state = "absent" if body is None else None if any(ln.strip() for ln in body) else "empty"
        if state is not None:
            missing.append({"output": name, "section": state})
            items.append(where + (f"no {_LIMITATIONS} section" if state == "absent" else f"{_LIMITATIONS} has no non-blank line"))
        lines = [ln.casefold() for ln in body or ()]
        for input_name in viewed:
            line = _VIEWED.format(input_name)
            if not any(line.casefold() in ln for ln in lines):
                missing.append({"output": name, "viewed": input_name})
                items.append(f'{where}{_LIMITATIONS} lacks the line "{line}"')
    if not missing:
        return result("report.limitations_present", "pass", f"{_LIMITATIONS} states the limitations")
    return result("report.limitations_present", "fail", "; ".join(items), missing=missing)


# --- report.prereg_adherence ----------------------------------------------------------------------------------------------------


def _alphas(p: Preregistration) -> dict[str, float]:
    """Each hypothesis's effective alpha, by id, in the block's order."""
    return {h.id: h.alpha if h.alpha is not None else p.alpha for h in p.hypotheses}


def _states(tokens: Sequence[NumberToken], alphas: Collection[float]) -> bool:
    """Some token states one of `alphas`: its value is the target (rel_tol 1e-9), or it is within half its printed unit of the
    target and that unit is at most a tenth of the target (two significant digits). The target is 100 alpha for a token with
    a unit (% or pp) and alpha otherwise, so '0.05%' never states 0.05. M4b's bare half-unit trace would let '0', '0.0' and
    '0%' state every small alpha, '0.1' 0.05 and '0.02' or '0.03' 0.025; an alpha authored with more digits than the section
    prints still counts (1/60 printed 0.0167 or 0.017). A non-finite value or an exponent span over 300 never states one.
    A range's lower bound that only inherited its unit from the upper bound ('alpha 0.05 - 80% power') is read both ways,
    as alpha and as 100 alpha, since its author printed no unit; the cost: 'alpha 0.05-0.1%' states 0.05 (recheck R2-B1).
    Limit: a number equal in value to alpha (an MDE of 5% against alpha 0.05) still states it; only word context could tell."""
    def states(t: NumberToken, a: float) -> bool:
        if not math.isfinite(t.value) or abs(t.exponent - t.decimals) > 300:
            return False
        unit = 10.0 ** (t.exponent - t.decimals)
        targets = (a,) if not t.unit else (a * 100,) if t.end > t.number_end else (a * 100, a)     # an inherited unit: both
        return any(math.isclose(t.value, target, rel_tol=1e-9) or (
            abs(t.value - target) <= unit / 2 * (1 + 1e-9) and unit <= target / 10) for target in targets)
    return any(states(t, a) for t in tokens for a in alphas)


def _compared(expected: Json, registered: Json) -> dict[str, Json]:
    """S3's compared values: the overlaid block's, and the registered block's when an approved deviation changed it."""
    return {"expected": expected} if registered == expected else {"expected": expected, "registered": registered}


@platform("report.prereg_adherence")
async def prereg_adherence(inputs: PlatformInputs) -> CheckResult:
    registered, p = inputs.ctx.plan.preregistration, overlaid(inputs)
    if registered is None or p is None:
        return result("report.prereg_adherence", "pass", "the plan has no pre-registration")
    confirmatory = any(s.confirmatory for s in inputs.ctx.plan.steps)        # 10.2's confirmatory plan
    reports = await _reports(inputs)
    missing: list[Json] = []
    sections: list[Json] = []
    exploratory: list[Json] = []
    items: list[str] = []
    for name, text in reports:
        where = f"{name}: " if len(reports) > 1 else ""
        body = _section(text, _PREREG) if confirmatory else []
        if body is None:
            missing.append({"output": name, "item": "section"})
            items.append(f"{where}no {_PREREG} section")
        elif confirmatory:
            section, lacks = "\n".join(body), []
            metric, multiplicity = (p.primary_metric, registered.primary_metric), (p.multiplicity, registered.multiplicity)
            if not any(names(section, m) for m in metric):
                lacks.append(({"output": name, "item": "primary_metric", **_compared(*metric)}, "the primary metric"))
            if p.hypotheses:
                tokens = number_tokens(section)
                was = _alphas(registered)
                for h_id, alpha in _alphas(p).items():
                    pair = (alpha, was.get(h_id, alpha))
                    if not _states(tokens, pair):
                        lacks.append(({"output": name, "item": "alpha", "hypothesis": h_id, **_compared(*pair),
                                       "found": [t.text for t in tokens]}, f"the alpha of {h_id}"))
                if not any(names(section, m) for m in multiplicity):
                    lacks.append(({"output": name, "item": "multiplicity", **_compared(*multiplicity)}, "the multiplicity"))
            if lacks:
                missing += [m for m, _ in lacks]
                sections.append({"output": name, "sha256": hashlib.sha256(section.encode("utf-8")).hexdigest()})
                items.append(f"{where}{_PREREG} does not name: " + ", ".join(t for _, t in lacks))
        if not p.exploratory_allowed:
            lines = [(i, ln.strip()) for i, ln in enumerate(_NEWLINE.split(text), 1)
                     if _HEADING.match(ln.strip()) and "exploratory" in ln.lower()]
            exploratory += [{"output": name, "line": i, "sha256": hashlib.sha256(ln.encode("utf-8")).hexdigest()}
                            for i, ln in lines]
            if lines:
                items.append(f"{where}an Exploratory heading at line {', '.join(str(i) for i, _ in lines)} while exploratory "
                             "results are not allowed")
    if not items:
        return result("report.prereg_adherence", "pass", f"{_PREREG} states what the plan locked")
    details: dict[str, Json] = {}
    if missing:
        details["missing"] = missing
    if sections:
        details["sections"] = sections
    if exploratory:
        details["exploratory"] = exploratory
    return result("report.prereg_adherence", "fail", "; ".join(items), **details)


# --- report.why_not_present (ruling 16) -----------------------------------------------------------------------------------------


def _set_cell(cell: str) -> list[str] | None:
    """The string members of a set cell (`parse_cell`'s syntax), [] for `*`, None for any other cell."""
    try:
        parsed = parse_cell(cell)
    except TableError:
        return None
    if parsed.kind == "any":
        return []
    return [v for v in parsed.value if isinstance(v, str)] if parsed.kind == "in" else None


def _literals(record: MethodChoice, path: list[str], value: Json) -> set[str]:
    if path:                                                     # (b): a set cell or a list of names
        members = _set_cell(value) if isinstance(value, str) else (
            list(value) if isinstance(value, list | tuple) and all(isinstance(v, str) for v in value) else None)
        if members is None:
            raise CheckError("args.alternatives is neither a method record, a set cell nor a list of names", "bad_alternatives")
        return {m for m in members if m != "*"}
    out = {alt["test"] for alt in record.alternatives               # (a): 6.4's set, from the pinned table's cells
           if alt.get("rule_id") != "default" and alt.get("tie", "").strip().lower() != "true"
           and alt.get("test") not in (None, "", "*", "tie")}
    out |= {m.group(1) for m in map(_CLAUSE.match, record.why_not.split(";")) if m is not None}
    out |= set(_set_cell(record.selected.get("alternatives", "")) or ())
    return out - {"*"}


@platform("report.why_not_present")
async def why_not_present(inputs: PlatformInputs) -> CheckResult:
    record, path, value = await platform_record(inputs, "alternatives")
    literals = sorted(_literals(record, path, value))
    reports = await _reports(inputs)
    missing = [{"output": name, "literal": lit} for name, text in reports for lit in literals if not names(text, lit)]
    if not missing:
        return result("report.why_not_present", "pass", "every alternative is named", literals=literals)
    many = len(reports) > 1
    named = ", ".join(f"{m['output']}: {m['literal']}" if many else m["literal"] for m in missing)
    return result("report.why_not_present", "fail", f"does not name: {named}", literals=literals, missing=missing)
