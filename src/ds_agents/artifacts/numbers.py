"""The T1 number floor (docs/contracts/M4b.md section 6.3; M4b-D25; M4-5p). Pure: no I/O, no clock, no database.

Contract:
- `trace_numbers(text, sources)` returns `(text', untraced)`: every number token of `text` that no source gives, at the precision
  it is printed with, is replaced by `REMOVED` and listed (in order, duplicates kept) under a final `## Numbers removed` heading.
  A text with no untraced number comes back unchanged.
- `number_sources(...)` builds `NumberSources` from what the publisher reads: the journaled cells' nbformat outputs, the
  collected JSON artifacts whose lineage has `cells` (as `(kind, value)`), the plan's params and the request text. Never a
  number in model-written text. `p_values` are the numbers under a key `p`, `p_value`, `pvalue` or ending `_p`, at any depth, in
  those JSON values; `p_primary` is the top-level `p` of each `result.json` among them.
- Tokens: `\\d{1,3}(,\\d{3})+` or `\\d+` with an optional fraction, or a leading-dot decimal,
  then an optional exponent of any length (leading zeros are dropped; more than 4 significant digits make the value infinite:
  such a token never traces, so it is removed and listed). Not
  preceded by a word character or `.`, not followed by a word character (a unit may follow after at most one space: `%`, `pp`,
  `percentage point(s)`). A sign belongs to the number only at the start of the text or after whitespace or one of `( [ = < > <=
  >= , ;`, so a hyphen between two digits is a range separator. The lower bound of a range takes the unit of its upper bound.
  Not tokens: ISO dates and times, list markers at a line start, step ids, `art://` and `http(s)://` URIs, sha256 hex, and
  digits inside identifiers.
- Traced: a number `v` printed with `d` decimals and exponent `e` is traced when some source `x` has `|x - v| <= 0.5 * 10**(e -
  d) * (1 + 1e-9)` (a tolerance, not `round`); for a percentage or percentage points also `x * 100`.
- p tokens (the number that ends a match of `P`) trace only against `p_values`. After `<` or `<=` with a bound `0 < b <= 0.05`
  they trace by inequality, and only by a `p_primary` value `x` with `0 <= x < b` (`<=` for `<=`); every other bound, and any
  number after `>`, `under`, `below` and the rest, must trace as a plain p number.
- The floor checks values, not labels, outside p tokens (M4b section 13.11): `Hedges g = 0.03` is traced by any 0.0268.
"""
from __future__ import annotations

import json
import math
import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from ds_agents.policy.data_policy import AGG_MIME

__all__ = ["NumberSources", "REMOVED", "number_sources", "trace_numbers"]

REMOVED = "[untraced number removed]"
_HEADING = "## Numbers removed"
_INEQUALITY_MAX = 0.05
_P_KEY = re.compile(r"^(?:p|p_value|pvalue)$|_p$")
_SIGN_OK = frozenset("([=<>≤≥,;")
_SIGNS = "+-−"                                                     # U+2212 is the third

_NUM = r"(?>(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?|\.\d+)"   # atomic: a token is never cut inside its mantissa
_UNIT = r"(?: ?(?:%|pp\b|percentage[ -]points?\b))"
_TOKEN = re.compile(rf"(?<![\w.])(?<!\d[eE][+\-−])"
                    rf"(?P<mant>{_NUM})(?P<exp>(?>(?:[eE][+\-−]?\d+)?))(?:(?P<unit>{_UNIT})|(?!\w|\.\d))")
_RANGE_GAP = re.compile(r"\s*(?:to|[-–−])\s*")
_OPS = r"<=|>=|=|<|≤|>|≥|:|≈|~|,|\bof\b|\bis\b|\bwas\b|\bat\b|\bunder\b|\bbelow\b|\babove\b|\bequal(?:s|\s+to)?\b"
# the contract's P, with the operator in a named group (the group changes nothing else)
# Blocker for the lead (M4b section 6.3 grammar gaps), read conservatively here: a verb may precede a comparator (`p was < 0.05`),
# `<=`/`>=` are the ASCII `≤`/`≥`, and the separator inside `p-value` may be a Unicode hyphen or up to three of `-_ ` (Markdown
# emphasis is blanked to spaces by `_plain` first, so `*p*-value` reads ` p -value`).
_P = re.compile(r"(?i)\bp(?:[-_‐‑ ]{0,3}(?:values?|adj(?:usted)?))?\b"
                r"(?:\s*(?:(?:\bis\b|\bwas\b|\bof\b)\s*)?(?P<op>" + _OPS + r"))?\s*(?=[+\-−]?(?:\d|\.\d))")
_EMPHASIS = re.compile(r"[*`]|(?<![^\W_])_|_(?![^\W_])|\.{2,}")
_MASKS = tuple(re.compile(pattern) for pattern in (
    r"(?<!\d)(?<!\d\.)\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])(?!\d)"               # a valid ISO date, with a time
    r"(?:[T ](?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?",
    r"(?<!\d)(?<!\d\.)(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?(?![^\W_]|:\d)",  # ISO time
    r"(?:art|https?)://[^\s<>()\[\]|`\"',;*]+(?<![.:!?])",  # a URI ends at Markdown or a separator
    r"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])",                                      # sha256 hex
    r"(?<![\w.])[a-z][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)+(?!\w)",                              # a step id or a dotted name
))
_LIST_MARKER = re.compile(r"(?m)^[ \t]*\d+[.)](?=\s)")                                         # raw text only


@dataclass(frozen=True)
class NumberSources:
    values: tuple[float, ...]           # finite numbers from the sources, deduplicated and sorted
    p_values: tuple[float, ...] = ()    # the p sources, deduplicated and sorted
    p_primary: tuple[float, ...] = ()   # the top-level "p" of each collected result.json: the primary test's p (M4-7c)


@dataclass(frozen=True)
class _Token:
    lead: int            # where the sign (when it belongs to the number) or the digits start
    start: int           # first digit
    end: int             # end of the exponent: the number as printed ends here
    stop: int            # end of the unit
    value: float         # signed, as printed
    decimals: int        # digits after the point in the mantissa
    exponent: int
    unit: bool           # a % or pp unit follows (or the upper bound of its range has one)


def _is_number(value: Any) -> bool:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:                                          # an int beyond float range is no usable source
        return False


def _plain(text: str) -> str:
    """`text` with Markdown emphasis markers and ellipses blanked to spaces (same length, so offsets hold): `_0.99_`, `*p*` and
    `...0.99` tokenise as `0.99` and `p`. An underscore between two alphanumerics (`p_adj`, `step_3`) stays."""
    return _EMPHASIS.sub(lambda m: " " * len(m.group()), text)


def _spans(text: str) -> tuple[list[int], list[int]]:
    """Mask spans over the raw text and over `_plain(text)` (same offsets), merged: sorted disjoint (starts, ends)."""
    merged: list[list[int]] = []
    spans = [m.span() for t in (text, _plain(text)) for pattern in _MASKS for m in pattern.finditer(t)]
    spans += [m.span() for m in _LIST_MARKER.finditer(text)]
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [a for a, _ in merged], [b for _, b in merged]


def _tokens(text: str) -> list[_Token]:
    starts, ends = _spans(text)
    found: list[_Token] = []
    text = _plain(text)
    for m in _TOKEN.finditer(text):
        i = bisect_right(ends, m.start())                              # the first merged span ending after the token starts
        if i < len(starts) and starts[i] < m.end():
            continue
        start = m.start()
        before = text[start - 2] if start > 1 else " "                  # the start of the text counts as a separator
        signed = start > 0 and text[start - 1] in _SIGNS and (before.isspace() or before in _SIGN_OK)
        mant = m.group("mant").replace(",", "")
        exp = m.group("exp").replace("−", "-")
        digits = exp.lstrip("eE+-").lstrip("0")                         # never int() an untrusted long run
        if len(digits) > 4:                                            # beyond any traceable number: untraced, removed
            exponent, value = 0, math.inf
        else:
            exponent = int(digits or 0) * (-1 if exp[1:2] == "-" else 1)
            value = float(f"{mant}e{exponent}")
            if value == 0.0 and mant.strip("0.") != "":                # underflow: out of range, so untraced
                value = math.inf
        if signed and text[start - 1] != "+":
            value = -value
        found.append(_Token(lead=start - 1 if signed else start, start=start, end=m.end("exp"), stop=m.end(), value=value,
                            decimals=len(mant.partition(".")[2]), exponent=exponent, unit=m.group("unit") is not None))
    out: list[_Token] = []
    for i, token in enumerate(found):          # a range's lower bound takes the unit of its upper bound
        nxt = found[i + 1] if i + 1 < len(found) else None
        if not token.unit and nxt is not None and nxt.unit and _RANGE_GAP.fullmatch(text[token.stop:nxt.lead]):
            token = replace(token, unit=True)
        out.append(token)
    return out


def _near(values: tuple[float, ...], target: float, tol: float, scale: float) -> bool:
    """Some `x` of the sorted `values` has `|x * scale - target| <= tol`."""
    lo, hi = (target - tol) / scale, (target + tol) / scale
    slack = abs(hi - lo) * 1e-6 + 1e-300
    for x in values[bisect_left(values, lo - slack):bisect_right(values, hi + slack)]:
        if abs(x * scale - target) <= tol:
            return True
    return False


def _traced(token: _Token, values: tuple[float, ...]) -> bool:
    if not math.isfinite(token.value):                      # untrusted text: `1e400` is untraced, never an error
        return False
    try:
        tol = 0.5 * 10.0 ** (token.exponent - token.decimals) * (1 + 1e-9)
    except OverflowError:
        return False
    return _near(values, token.value, tol, 1.0) or (token.unit and _near(values, token.value, tol, 100.0))


def trace_numbers(text: str, sources: NumberSources) -> tuple[str, tuple[str, ...]]:
    """`text` with every untraced number replaced by `REMOVED` and a final `## Numbers removed` list; and those numbers."""
    p_ends: dict[int, str] = {}
    for m in _P.finditer(_plain(text)):
        op = (m.group("op") or "").strip().lower()
        p_ends[m.end()] = {"<=": "≤", ">=": "≥"}.get(op, op)
    pieces: list[str] = []
    removed: list[str] = []
    cursor = 0
    for token in _tokens(text):
        if token.lead in p_ends:
            op = p_ends[token.lead]
        elif token.lead != token.start and token.start in p_ends:
            op = p_ends[token.start]
        else:
            op = None
        if op is None:
            ok = _traced(token, sources.values)
        else:
            bound = token.value
            if op in ("<", "≤") and 0 < bound <= _INEQUALITY_MAX:       # an APA "p < .001": only the primary test's p supports it
                ok = any(0 <= x < bound or (op == "≤" and x == bound) for x in sources.p_primary)
            else:
                ok = _traced(token, sources.p_values)
        if not ok:
            # the marker's brackets must not open a link or a definition with what follows: `0.5(url)`, `0.5[ref]`, `0.5: url`
            pieces += [text[cursor:token.lead], REMOVED, "\\" if text[token.end:token.end + 1] in ("(", "[", ":") else ""]
            cursor = token.end
            removed.append(text[token.lead:token.end])
    if not removed:
        return text, ()
    pieces.append(text[cursor:])
    body = "".join(pieces).rstrip("\n")
    return f"{body}\n\n{_HEADING}\n\n" + "\n".join(f"- {number}" for number in removed) + "\n", tuple(removed)


# --- sources ------------------------------------------------------------------------------------------------------


def _walk(value: Any, into: list[float], p_into: list[float], *, under_p: bool = False) -> None:
    stack = [(value, under_p)]                  # iterative: untrusted JSON nests deeper than the recursion limit
    while stack:
        value, under_p = stack.pop()
        if _is_number(value):
            into.append(float(value))
            if under_p:
                p_into.append(float(value))
        elif isinstance(value, Mapping):
            stack.extend((item, under_p or (isinstance(key, str) and _P_KEY.search(key) is not None))
                         for key, item in value.items())
        elif isinstance(value, list | tuple):
            stack.extend((item, under_p) for item in value)


def _text_numbers(text: str, into: list[float]) -> None:
    into.extend(t.value for t in _tokens(text) if math.isfinite(t.value))


def _joined(value: Any) -> str:
    return "".join(str(v) for v in value) if isinstance(value, list | tuple) else str(value)


def _output_numbers(output: Mapping[str, Any], into: list[float], p_into: list[float]) -> None:
    kind = output.get("output_type")
    if kind == "stream":
        _text_numbers(_joined(output.get("text", "")), into)
    elif kind in ("display_data", "execute_result"):
        bundle = output.get("data")
        if not isinstance(bundle, Mapping):
            return
        if "text/plain" in bundle:
            _text_numbers(_joined(bundle["text/plain"]), into)
        if AGG_MIME in bundle:
            aggregate = bundle[AGG_MIME]
            if isinstance(aggregate, str):          # sandboxd swaps an aggregate that fails jcs for the bundle's text/plain
                try:
                    aggregate = json.loads(aggregate)
                except (ValueError, RecursionError):
                    _text_numbers(aggregate, into)
                    return
            _walk(aggregate, into, [])


def number_sources(*, outputs: Iterable[Mapping[str, Any]] = (), collected: Iterable[tuple[str, Any]] = (),
                   params: Any = None, request_text: str = "") -> NumberSources:
    """The sources of section 6.3. `outputs` are the journaled cells' nbformat outputs; `collected` is `(kind, value)` for each
    collected JSON artifact whose lineage has `cells` (`value` the parsed JSON); `params` the compiled plan's params."""
    values: list[float] = []
    p_values: list[float] = []
    primary: list[float] = []
    for output in outputs:
        _output_numbers(output, values, p_values)
    for kind, value in collected:
        _walk(value, values, p_values)
        if kind == "result.json" and isinstance(value, Mapping) and _is_number(value.get("p")):
            primary.append(float(value["p"]))
    _walk(params, values, [])
    _text_numbers(request_text, values)
    return NumberSources(values=tuple(sorted({v for v in values if math.isfinite(v)})),
                         p_values=tuple(sorted(set(p_values))), p_primary=tuple(sorted(set(primary))))
