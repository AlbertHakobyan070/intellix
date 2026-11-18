"""The grounding payload: `ReportVerify`, the `<name>_verify` output M7-5b renders tap-to-verify from (docs/contracts/M5a.md 8.3
as Revision 17 amends it: M5-5 rulings 3, 8, 11 and 12). Pure: no I/O, no clock, no model call, no CAS byte read.

Contract:
- `TapSource`, `TapClaim` and `ReportVerify` are 8.3's models (`contracts/schemas/report_verify.v1.json`). `TapClaim.status`
  holds `"partial"`; `"traced"` stays in the Literal and M5 never produces it. `ReportVerify.banners` defaults to `()`: the
  publisher's banners go to `to_html`, not into this payload.
- `ANCHOR` is the anchor pattern `[^<claim id>]`, built from `plan.ir.NAME` (the grammar of claim ids, ruling 8). It is defined
  here because `verify_payload` orders by it; `render/markup.py` imports it from here (ruling 11).
- `verify_payload(markdown, match, claims, values, *, report, judged, step_id=None, quotes=<empty>)` builds the payload from
  what M5-4's grounding pass already holds; it locates nothing (M5-F ruling 8) and fails closed:
  - `judged` has no default, and a claim missing from it is `"unjudged"`: an omitted argument cannot mark a claim verified.
    A `judged` value outside the judge's four outcomes is a `ValueError` (its message holds no value), so `"traced"` cannot
    come in through it either.
  - Status per claim, the first that holds: `"unresolved"` when no source has a sha256; `"untraced"` when its id is in
    `match.false_claims` or `match.coarse`, or a binding of `match` with that `claim_id` is untraced; else
    `judged.get(id, "unjudged")`.
  - Each source keeps the `ResolvedSource`'s `ref`, `sha256`, `kind`, `locator` and `call_seq`. `step_id` is the `step_id`
    argument for a `tool_result` source only (its `call_seq` is that step's). `value` is `values.get((id, ref))` only for a
    source of kind `artifact` with a sha256 and no problem (a tool result and an `artifact.write` body resolve with
    `not_cell_derived`: a value located there is a number the model wrote). `quote` is `nfc(quotes[(id, ref)])[:1000]` only
    for a source of kind `evidence` with a sha256 and no problem: normalised first, then cut (F5: NFC can lengthen text, and
    `Frozen` normalises before it checks the bound), and None when the key is absent or the text does not survive NFC (C7: a
    lone surrogate). Every other source keeps both None, whatever the mappings hold.
  - Order: the claims in order of the first match of `ANCHOR` in `markdown` (a regex over the raw text), then the rest in the
    mapping's (`StepClaims`) order. A claim's id is its key in `claims`. `untraced` is `match.untraced`; `banners` is `()`.
  Same inputs, same payload.
- Ruling 11: this module imports only pydantic, `plan.ir`, `plan.canonical`, `checks.models` and `checks.claims`, so a critic
  import never loads xhtml2pdf, reportlab or Pillow."""
from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import Field

from ds_agents.checks.claims import NumberMatch
from ds_agents.checks.models import ResolvedSource, StepClaim
from ds_agents.plan.canonical import CanonicalizationError, nfc
from ds_agents.plan.ir import NAME, FiniteFloat, Frozen, Json, NameStr, PosInt, Sha256Str, StepIdStr

__all__ = ["ANCHOR", "ReportVerify", "TapClaim", "TapSource", "verify_payload"]

ANCHOR = re.compile(rf"\[\^({NAME[1:-1]})\]")            # ruling 8: `[^<claim id>]`, the id in group 1
QUOTE_MAX = 1000                                         # TapSource.quote's bound (8.3)

Judged = Literal["supported", "partial", "unsupported", "unjudged"]
_JUDGED: tuple[str, ...] = Judged.__args__
_NO_QUOTES: Mapping[tuple[str, str], str] = MappingProxyType({})


class TapSource(Frozen):
    ref: str
    sha256: Sha256Str | None
    kind: Literal["artifact", "tool_result", "evidence"]
    locator: str
    value: Json                              # 7.7's located value under the run's data_policy; None unless computed (ruling 3)
    step_id: StepIdStr | None                # a tool result's step
    call_seq: PosInt | None
    quote: Annotated[str, Field(max_length=QUOTE_MAX)] | None   # evidence only


class TapClaim(Frozen):
    id: NameStr
    text: str
    kind: Literal["number", "fact", "method", "interpretation"]
    value: FiniteFloat | None
    status: Literal["traced", "untraced", "unsupported", "unjudged", "supported", "unresolved", "partial"]
    sources: tuple[TapSource, ...]


class ReportVerify(Frozen):                  # report_verify.v1.json; the <name>_verify output
    schema_v: Literal[1] = 1
    report: NameStr
    claims: tuple[TapClaim, ...]
    untraced: tuple[str, ...]
    banners: tuple[str, ...] = ()


def _quote(text: str | None) -> str | None:
    """Ruling 3's quote: NFC, then the cut; None when there is none or it does not survive NFC (C7)."""
    if text is None:
        return None
    try:
        return nfc(text)[:QUOTE_MAX]
    except CanonicalizationError:
        return None


def _source(cid: str, s: ResolvedSource, values: Mapping[tuple[str, str], Json], step_id: str | None,
            quotes: Mapping[tuple[str, str], str]) -> TapSource:
    clean = s.sha256 is not None and s.problem is None
    return TapSource(ref=s.ref, sha256=s.sha256, kind=s.kind, locator=s.locator, call_seq=s.call_seq,
                     step_id=step_id if s.kind == "tool_result" else None,
                     value=values.get((cid, s.ref)) if clean and s.kind == "artifact" else None,
                     quote=_quote(quotes.get((cid, s.ref))) if clean and s.kind == "evidence" else None)


def verify_payload(markdown: str, match: NumberMatch, claims: Mapping[str, StepClaim], values: Mapping[tuple[str, str], Json],
                   *, report: NameStr, judged: Mapping[str, Judged], step_id: StepIdStr | None = None,
                   quotes: Mapping[tuple[str, str], str] = _NO_QUOTES) -> ReportVerify:
    """The `ReportVerify` of one report (the module docstring states the rules)."""
    if any(outcome not in _JUDGED for outcome in judged.values()):
        raise ValueError("judged holds a value that is not one of the judge's four outcomes")
    untraced = {*match.false_claims, *match.coarse, *(b.claim_id for b in match.bindings if b.status == "untraced")}
    anchored = dict.fromkeys(m.group(1) for m in ANCHOR.finditer(markdown))
    order = [cid for cid in anchored if cid in claims] + [cid for cid in claims if cid not in anchored]
    out = []
    for cid in order:
        claim, sources = claims[cid].claim, claims[cid].sources
        if not any(s.sha256 is not None for s in sources):
            status = "unresolved"
        elif cid in untraced:
            status = "untraced"
        else:
            status = judged.get(cid, "unjudged")
        out.append(TapClaim(id=cid, text=claim.text, kind=claim.kind, value=claim.value, status=status,
                            sources=tuple(_source(cid, s, values, step_id, quotes) for s in sources)))
    return ReportVerify(report=report, claims=tuple(out), untraced=tuple(match.untraced))
