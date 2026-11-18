"""The number matcher and claims (docs/contracts/M5a.md 6.5 and 6.6 as Revision 16 amends them: M5-2 rulings 7 to 10, S1 and S2;
and the lead's ruling of 2026-11-17 on M5a Revision 17's parser form). Pure: no I/O, no clock, no model call.

Contract:
- `REPORT_PARSER` is data, never an instance: the preset "commonmark", the options {"html": False} and the enabled rule "table",
  the parser M5-5 renders with. `report_parser(*, html=False)` builds a new `MarkdownIt` from it on each call: markdown-it-py
  compiles its rule chains lazily, so an instance is not safe to share across threads, and no module keeps one.
- `strip_urls(markdown, *, figures)` is rule 1's URL removal (as S1 amends it; also M5b 6.1's fallback): the text and the count
  removed. Targets come from `report_parser()`'s parse (html off), after entity and backslash decoding, reference definitions
  included; a target stays only when it equals a `figures` ref exactly or fully matches `#claim-[a-z][a-z0-9_]*`. A link keeps
  its text, an image becomes its alt text, an autolink goes whole, a definition goes with its line breaks kept; each removed
  inline destination, autolink and definition counts once (a reference link is unwrapped and its definition counts). Then
  every bare URL (any `scheme://`, `//`, `\\` and `www.`, case-insensitive) that is not a `figures` ref goes and counts. The
  text is parsed again until no target is left, since a removal can complete another construct (`[[b](//e)](&#47;&#47;x)`);
  after four precise passes a block that still holds a target is emptied, line breaks kept, and counts once. Pending (M5a
  Revision 17, not in this build): an html-on pass removing every raw HTML token; it joins the removals in `_strip`'s one loop.
  Every regex over report text is linear.
- `source_values(value, pointer)` walks an RFC 6901 pointer as M5-R's resolver does (`~1` before `~0`; an array index `0` or up
  to 15 digits with no leading zero; no percent-decoding; "" is the whole artifact) and gives the numeric leaves there (depth
  at most 6 below it, at most 2000, in document order), the leaves under a p key (M4b's `^(?:p|p_value|pvalue)$|_p$`, the
  pointer's own keys included), the artifact's top-level `p` and `ci_level`, `array_len` for a non-empty all-number array and
  `scalar` for one number. A pointer it cannot walk gives empty `SourceValues` (fail closed). Its caller builds them only for
  a source with `kind` "artifact", `sha256` set and `problem` None (ruling 9), from JSON decoded strictly and bounded.
- `match_numbers(...)` applies rules 1 to 7 to the text `strip_urls` leaves. `figures` (the step's `figure.png` refs) is a
  keyword 6.5's frozen signature lacks: rule 1 cannot keep a figure ref without it (raised with the lead, 2026-11-17; the
  matcher golden carries it per case). Anchors inside code are ignored; numbers in code are tokens
  (S2). A source counts only when it is a key of `sources` and not an evidence ref (ruling 9). A fact-like claim traces
  only against scalar or all-number-array sources (M5-1 ruling 3 (c)), an array of at most `GROUNDING_LOCATOR_MAX` numbers
  (a reading from M5-2's review, raised with the lead: a sample cited whole would trace any figure in its range); a
  `number` claim keeps its value rule, and a source of more than `GROUNDING_LOCATOR_MAX` leaves traces nothing. Either
  names the claim in `coarse`. A p token is never literal
  (ruling 8). `untraced` and `cut_text` list `text[start:number_end]` and `<url removed>` in text order; `unknown_anchors`
  is in text order, once each; `false_claims` and `coarse` are sorted.
- `citations_resolve(claims)` lists every (claim id, source) that M5-R did not resolve (6.6; Revision 13 ruling 17): it
  resolves nothing itself. A source resolves when it has a sha256 and no problem or `not_cell_derived` (a body the model
  wrote resolves for citation); any other problem code fails closed.
"""
from __future__ import annotations

import math
import re
from bisect import bisect_left, bisect_right
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from markdown_it import MarkdownIt
from markdown_it.rules_inline import autolink, backtick, image, link
from markdown_it.rules_inline.state_inline import StateInline
from markdown_it.token import Token

from ds_agents.artifacts.numbers import _INEQUALITY_MAX, _P_KEY, REMOVED, NumberToken, number_tokens, traced_by
from ds_agents.checks.models import ResolvedSource, StepClaim
from ds_agents.plan.ir import Claim, Json

__all__ = ["GROUNDING_LOCATOR_MAX", "REPORT_PARSER", "NumberBinding", "NumberMatch", "SourceValues", "citations_resolve",
           "match_numbers", "report_parser", "source_values", "strip_urls"]

GROUNDING_LOCATOR_MAX = 20
REPORT_PARSER: Mapping[str, Any] = MappingProxyType(
    {"preset": "commonmark", "options": MappingProxyType({"html": False}), "enable": ("table",)})


def report_parser(*, html: bool = False) -> MarkdownIt:
    """A new parser built from `REPORT_PARSER`; `html` changes only that option (the pending raw-HTML pass's)."""
    return MarkdownIt(REPORT_PARSER["preset"], {**REPORT_PARSER["options"], "html": html}).enable(list(REPORT_PARSER["enable"]))


@dataclass(frozen=True)
class SourceValues:
    values: tuple[float, ...]                # numeric leaves at the locator (depth <= 6, at most 2000), in document order
    p_values: tuple[float, ...]              # those under a p key (M4b 6.3), the locator's own keys included
    p_primary: float | None                  # the source artifact's top-level "p"
    ci_level: float | None = None            # the source artifact's top-level "ci_level"
    array_len: int | None = None             # m when the locator holds a non-empty array of numbers only
    scalar: bool = False                     # the locator holds one number (ruling 9)


@dataclass(frozen=True)
class NumberBinding:
    start: int                               # the token's span in the text after URL removal, its unit included
    end: int
    text: str
    claim_id: str | None                     # the anchor that binds it (an unknown anchor's id too); None when unbound
    status: Literal["traced", "literal", "untraced"]


@dataclass(frozen=True)
class NumberMatch:
    bindings: tuple[NumberBinding, ...]      # every token, in text order
    untraced: tuple[str, ...]                # in text order, `<url removed>` included
    unknown_anchors: tuple[str, ...]
    false_claims: tuple[str, ...]            # number claims whose value equals no leaf at their locator (rule 5)
    request_literals: tuple[str, ...]        # unbound tokens kept only because they equal a request-text number (rule 6)
    cut_text: str                            # each untraced token -> "[untraced number removed]", then "## Numbers removed"
    coarse: tuple[str, ...] = ()             # claims with a source over GROUNDING_LOCATOR_MAX numbers (ruling 9), sorted


# --- rule 1: URLs ------------------------------------------------------------------------------------------------------------

_URL_REMOVED = "<url removed>"
_FRAGMENT = re.compile(r"#claim-[a-z][a-z0-9_]*")
_URL_CHARS = r"[^\s<>\"'`()\[\]|]"
_BARE = re.compile(rf"(?i)(?:\b[a-z][a-z0-9+.\-]{{0,31}}:)?//{_URL_CHARS}+|\\\\{_URL_CHARS}+|\bwww\.{_URL_CHARS}+")
_NEWLINE = re.compile(r"\r\n?|\n")                     # markdown-it's line endings (rules_core/normalize.py)
_PRECISE_PASSES = 4


@dataclass(frozen=True)
class _Found:               # an inline construct of one parse, in its block's content coordinates
    kind: Literal["link", "image", "autolink", "code"]
    block: int              # the index of the block's inline token
    start: int
    label_start: int        # a link's or image's label (its text, its alt); for an autolink or a code span, start and end
    label_end: int
    end: int
    target: str


def _parse(text: str) -> tuple[list[Token], dict[str, Any], list[_Found]]:
    """`report_parser()`'s parse of `text`, with each link, image, autolink and code span recorded where it stands. Its rules
    are markdown-it-py's own, wrapped on this instance only, so the parse is unchanged."""
    md = report_parser()
    found: list[_Found] = []
    block = [-1]
    base = [0]              # where the current inline source starts in its block's content (an image's alt is parsed apart)

    def note(kind: Any, state: StateInline, start: int, label_start: int, label_end: int, target: Any) -> None:
        b = base[-1]
        found.append(_Found(kind, block[0], b + start, b + label_start, b + label_end, b + state.pos, str(target)))

    def inline(state: Any) -> None:                              # rules_core/inline.py, keeping the block's index
        for i, token in enumerate(state.tokens):
            if token.type == "inline":
                block[0] = i
                if token.children is None:
                    token.children = []
                state.md.inline.parse(token.content, state.md, state.env, token.children)

    def link_rule(state: StateInline, silent: bool) -> bool:
        start, n = state.pos, len(state.tokens)
        if not link(state, silent):
            return False
        if not silent:                                           # the rule's own label end: its lookahead cache answers
            label_end = state.md.helpers.parseLinkLabel(state, start, True)
            opened = next(t for t in state.tokens[n:] if t.type == "link_open")
            note("link", state, start, start + 1, label_end, opened.attrGet("href"))
        return True

    def image_rule(state: StateInline, silent: bool) -> bool:
        if silent:
            return image(state, True)
        start, n = state.pos, len(state.tokens)
        base.append(base[-1] + start + 2)                        # the alt is parsed as its own source
        try:
            ok = image(state, False)
        finally:
            base.pop()
        if ok:
            token = next(t for t in reversed(state.tokens[n:]) if t.type == "image")
            note("image", state, start, start + 2, start + 2 + len(token.content), token.attrGet("src"))
        return ok

    def autolink_rule(state: StateInline, silent: bool) -> bool:
        start, n = state.pos, len(state.tokens)
        if not autolink(state, silent):
            return False
        if not silent:
            opened = next(t for t in state.tokens[n:] if t.type == "link_open")
            note("autolink", state, start, start, start, opened.attrGet("href"))
        return True

    def code_rule(state: StateInline, silent: bool) -> bool:
        start, n = state.pos, len(state.tokens)
        if not backtick(state, silent):
            return False
        if not silent and any(t.type == "code_inline" for t in state.tokens[n:]):
            note("code", state, start, start, start, "")
        return True

    md.core.ruler.at("inline", inline)
    for name, rule in (("link", link_rule), ("image", image_rule), ("autolink", autolink_rule), ("backticks", code_rule)):
        md.inline.ruler.at(name, rule)
    env: dict[str, Any] = {}
    return md.parse(text, env), env, found


class _Lines:
    """The text's lines as markdown-it numbers them, NUL read as U+FFFD (its normalize step), so content can be found in them."""

    def __init__(self, text: str) -> None:
        breaks = list(_NEWLINE.finditer(text))
        self.starts = [0] + [m.end() for m in breaks]
        self.ends = [m.start() for m in breaks] + [len(text)]
        self.norm = text.replace("\0", "�")

    def __call__(self, line: int) -> tuple[int, str]:
        return self.starts[line], self.norm[self.starts[line]:self.ends[line]]


def _place(row: str, part: str) -> int | None:
    """Where a paragraph's content line stands in its text line: its rightmost occurrence with only whitespace after it
    (getLines keeps a line's tail; mdTrim cuts the last line's whitespace). Spaces a partly expanded tab put in front are not
    in the text."""
    for lead in sorted({0, len(part) - len(part.lstrip(" "))}):
        tail = part[lead:]
        k = row.rfind(tail)
        if tail and k >= 0 and not row[k + len(tail):].strip():
            return k - lead
    return None


def _segments(tokens: list[Token], lines: _Lines) -> dict[int, list[tuple[int, int]]]:
    """For each inline block placed in the text: (content offset, text offset) at the start of each content line, and after
    each escaped pipe of a table cell. A block that cannot be placed is missing (it is emptied if it holds a target)."""
    out: dict[int, list[tuple[int, int]]] = {}
    limits: dict[int, int] = {}                                  # a table row's cells are placed right to left
    for i in range(len(tokens) - 1, 0, -1):
        token, opener = tokens[i], tokens[i - 1]
        if token.type != "inline" or not token.map or not token.content:
            continue
        first, last = token.map
        start, row = lines(first)
        if opener.type in ("th_open", "td_open"):                # a cell is mdTrim'd and its escaped pipes unescaped
            k = row.rfind(token.content.replace("|", "\\|"), 0, limits.get(first, len(row)))
            if k >= 0:
                limits[first] = k
                segs, shift = [(0, start + k)], 0
                for j, ch in enumerate(token.content):
                    if ch == "|":
                        shift += 1
                        segs.append((j, start + k + j + shift))
                out[i] = segs
        elif opener.type == "heading_open" and opener.markup.startswith("#"):   # ATX: after the opening hashes
            j = row.find("#")
            while 0 <= j < len(row) and row[j] == "#":
                j += 1
            k = row.find(token.content, j) if j >= 0 else -1
            if k >= 0:
                out[i] = [(0, start + k)]
        elif opener.type in ("paragraph_open", "heading_open"):  # a paragraph or a setext heading: line by line
            segs, offset, line = [], 0, first
            for part in token.content.split("\n"):
                while line < last:
                    start, row = lines(line)
                    line += 1
                    k = _place(row, part)
                    if k is not None:
                        segs.append((offset, start + k))
                        break
                else:
                    break
                offset += len(part) + 1
            else:
                out[i] = segs
    return out


def _at(segs: list[tuple[int, int]], offset: int) -> int:
    content, text = segs[max(bisect_right(segs, (offset, math.inf)) - 1, 0)]
    return text + offset - content


def _allowed(target: str, figures: Collection[str]) -> bool:
    return target in figures or _FRAGMENT.fullmatch(target) is not None


def _targets(tokens: list[Token], env: Mapping[str, Any], found: list[_Found], segs: Mapping[int, list[tuple[int, int]]],
             lines: _Lines, figures: Collection[str], *, precise: bool) -> tuple[list[tuple[int, int]], list[int]]:
    """One pass's removals: spans of the text, and where each counted one starts."""
    spans: list[tuple[int, int]] = []
    marks: list[int] = []
    emptied: set[int] = set()
    for f in found:
        if f.kind == "code" or _allowed(f.target, figures):
            continue
        seg = segs.get(f.block)
        if seg is None or not precise:
            emptied.add(f.block)
        elif f.kind == "autolink":
            spans.append((_at(seg, f.start), _at(seg, f.end)))
            marks.append(spans[-1][0])
        else:                                                    # keep the label: drop "[" or "![", and "](...)" or "][..]"
            spans += [(_at(seg, f.start), _at(seg, f.label_start)), (_at(seg, f.label_end), _at(seg, f.end))]
            if f.end > f.label_end + 1 and tokens[f.block].content[f.label_end + 1] == "(":   # an inline destination
                marks.append(spans[-1][0])
    for i in sorted(emptied):
        first, last = tokens[i].map                             # type: ignore[misc]   # every inline block has its lines
        spans.append((lines.starts[first], lines.ends[last - 1]))
        marks.append(lines.starts[first])
    for d in (*env.get("references", {}).values(), *env.get("duplicate_refs", ())):
        if not _allowed(d["href"], figures):
            first, last = d["map"]
            start, row = lines(first)
            spans.append((start + max(row.find("["), 0), lines.ends[last - 1]))
            marks.append(spans[-1][0])
    return spans, marks


def _delete(text: str, spans: Sequence[tuple[int, int]], marks: Sequence[int]) -> tuple[str, list[int]]:
    """`text` without `spans` (merged; each keeps its line breaks, so line numbers hold), and `marks` moved into it."""
    merged: list[list[int]] = []
    for a, b in sorted(s for s in spans if s[1] > s[0]):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    out: list[str] = []
    cursor = gone = 0
    starts: list[int] = []
    before: list[int] = []
    after: list[int] = []
    for a, b in merged:
        kept = "".join(ch for ch in text[a:b] if ch in "\r\n")
        out += [text[cursor:a], kept]
        starts.append(a)
        before.append(gone)
        gone += b - a - len(kept)
        after.append(gone)
        cursor = b
    out.append(text[cursor:])

    def move(p: int) -> int:
        i = bisect_right(starts, p) - 1
        if i < 0:
            return p
        return merged[i][0] - before[i] if p < merged[i][1] else p - after[i]
    return "".join(out), [move(p) for p in marks]


def _code(tokens: list[Token], found: list[_Found], segs: Mapping[int, list[tuple[int, int]]],
          lines: _Lines) -> list[tuple[int, int]]:
    """The text's code: fenced and indented blocks, whole lines, and code spans, sorted."""
    spans = [(lines.starts[t.map[0]], lines.ends[t.map[1] - 1]) for t in tokens if t.type in ("fence", "code_block") and t.map]
    spans += [(_at(segs[f.block], f.start), _at(segs[f.block], f.end)) for f in found if f.kind == "code" and f.block in segs]
    return sorted(spans)


def _strip(markdown: str, figures: Collection[str]) -> tuple[str, list[int], list[tuple[int, int]]]:
    """Rule 1's one loop: the text without URLs, where each removal stands in it (sorted), and its code as the last parse saw
    it. The one place where URLs are removed; M5a Revision 17's html-on pass is to join it here."""
    text, marks, passes = markdown, [], 0
    while True:
        tokens, env, found = _parse(text)
        lines = _Lines(text)
        segs = _segments(tokens, lines)
        spans, new = _targets(tokens, env, found, segs, lines, figures, precise=passes < _PRECISE_PASSES)
        cut, marks = _delete(text, spans, [*marks, *new])
        bare = [m.span() for m in _BARE.finditer(cut) if m.group() not in figures]
        if not spans and not bare:
            return text, sorted(marks), _code(tokens, found, segs, lines)
        cut, marks = _delete(cut, bare, [*marks, *(a for a, _ in bare)])
        if cut == text:                                          # every span holds a character that is not a line break
            raise RuntimeError("strip_urls: a removal removed nothing")
        text, passes = cut, passes + 1


def strip_urls(markdown: str, *, figures: Collection[str]) -> tuple[str, int]:
    """Rule 1's URL removal (S1): the text and the count removed."""
    text, marks, _ = _strip(markdown, frozenset(figures))
    return text, len(marks)


# --- ruling 9: source values ------------------------------------------------------------------------------------------------

_EMPTY = SourceValues((), (), None)
_INDEX = re.compile(r"0|[1-9][0-9]{0,14}")             # a copy of engine/runtime.py's _INDEX (an index int() can take);
_DEPTH, _LEAVES = 6, 2000                              # tests/checks/test_claims.py walks both on one fixture


def _number(value: Any) -> float | None:
    """A JSON number as a finite float; None for anything else (a boolean, an int beyond float range)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        x = float(value)
    except OverflowError:
        return None
    return x if math.isfinite(x) else None


def source_values(value: Json, pointer: str) -> SourceValues:
    """The numbers at `pointer` in an artifact's JSON `value` (see the module docstring)."""
    if pointer and not pointer.startswith("/"):
        return _EMPTY
    node, under_p = value, False
    for token in (t.replace("~1", "/").replace("~0", "~") for t in pointer[1:].split("/")) if pointer else ():
        if isinstance(node, dict) and token in node:
            node, under_p = node[token], under_p or _P_KEY.search(token) is not None
        elif isinstance(node, list | tuple) and _INDEX.fullmatch(token) and int(token) < len(node):
            node = node[int(token)]
        else:
            return _EMPTY
    values: list[float] = []
    p_values: list[float] = []
    stack: list[tuple[Any, int, bool]] = [(node, 0, under_p)]
    while stack and len(values) < _LEAVES:                       # iterative: untrusted JSON nests deep
        item, depth, p = stack.pop()
        if (x := _number(item)) is not None:
            values.append(x)
            if p:
                p_values.append(x)
        elif depth < _DEPTH and isinstance(item, dict):
            stack.extend((v, depth + 1, p or _P_KEY.search(str(k)) is not None) for k, v in reversed(item.items()))
        elif depth < _DEPTH and isinstance(item, list | tuple):
            stack.extend((v, depth + 1, p) for v in reversed(item))
    top = value if isinstance(value, dict) else {}
    numbers = isinstance(node, list | tuple) and len(node) > 0 and all(_number(v) is not None for v in node)
    return SourceValues(tuple(values), tuple(p_values), _number(top.get("p")), _number(top.get("ci_level")),
                        len(node) if numbers else None, _number(node) is not None)


# --- rules 2 to 7: the matcher -----------------------------------------------------------------------------------------------

_ANCHOR = re.compile(r"\[\^([a-z][a-z0-9_]*)\]")                     # rule 2
_BLANK = re.compile(r"\r?\n[ \t]*\r?\n")                             # rule 3's ends: a blank line,
_STOP = re.compile(r"[.!?](?=\s|$)|\|")                              # . ! ? before whitespace or the end, a table cell,
_ITEM = re.compile(r"(?m)^[ \t]*(?:[-*+]|[0-9]{1,9}[.)])(?=[ \t])")  # and a list item
_HEAD12 = re.compile(r"(?m)^ {0,3}#{1,2}(?![^ \t\r\n])[^\r\n]*")     # a level-1 or level-2 heading line
_CI_AFTER = re.compile(r"\s*(?:CI|confidence)\b", re.IGNORECASE)     # rule 6 (b)


@dataclass(frozen=True)
class _Trace:              # one claim's tracing set (rule 5)
    values: tuple[float, ...]
    p_values: tuple[float, ...]
    p_primary: tuple[float, ...]
    false: bool
    coarse: bool


def _hit(token: NumberToken, xs: tuple[float, ...]) -> bool:
    """`traced_by(token, x)` for some `x` of the sorted `xs`: only the nearest neighbours of the token's value (and of value / 100
    for a % or pp token) can trace it."""
    for target in (token.value, token.value / 100) if token.unit else (token.value,):
        i = bisect_left(xs, target)
        if any(traced_by(token, x) for x in xs[max(i - 2, 0):i + 2]):
            return True
    return False


def _inside(spans: Sequence[tuple[int, int]], pos: int) -> bool:
    i = bisect_right(spans, (pos, math.inf)) - 1
    return i >= 0 and pos < spans[i][1]


def _key_pattern(key: str) -> re.Pattern[str]:
    """Rule 6 (a): the key as a word, `_` equal to a space, `alpha` also as `α`, in any case."""
    body = "(?:alpha|α)" if key == "alpha" else "[_ ]".join(re.escape(part) for part in key.split("_"))
    return re.compile(rf"(?<!\w){body}(?!\w)", re.IGNORECASE)


def _param_leaves(params: Mapping[str, Json]) -> list[tuple[str, float]]:
    """Each numeric leaf of `params` with its nearest key (`plan.params` is keyed by cookbook id, then by param)."""
    out: list[tuple[str, float]] = []
    stack: list[tuple[Any, str]] = [(params, "")]
    while stack:
        value, key = stack.pop()
        if isinstance(value, Mapping):
            stack.extend((v, str(k)) for k, v in value.items())
        elif isinstance(value, list | tuple):
            stack.extend((v, key) for v in value)
        elif key and (x := _number(value)) is not None:
            out.append((key, x))
    return out


def _sorted_numbers(xs: Sequence[float]) -> tuple[float, ...]:
    return tuple(sorted({x for x in map(_number, xs) if x is not None}))


def match_numbers(markdown: str, claims: Sequence[Claim], sources: Mapping[str, SourceValues], *, params: Mapping[str, Json],
                  request_numbers: Sequence[float], prereg_numbers: Sequence[float] = (),
                  figures: Collection[str] = ()) -> NumberMatch:
    """Rules 1 to 7 of 6.5 over `markdown` (see the module docstring)."""
    text, removals, code = _strip(markdown, frozenset(figures))
    tokens = number_tokens(text)
    cuts = sorted({0, len(text), *(m.end() for m in _BLANK.finditer(text)), *(m.end() for m in _STOP.finditer(text)),
                   *(m.start() for m in _ITEM.finditer(text))})

    def sentence(pos: int) -> int:
        return bisect_right(cuts, pos) - 1

    by_id: dict[str, Claim] = {}
    for claim in claims:
        by_id.setdefault(claim.id, claim)

    def present(claim: Claim | None) -> list[SourceValues]:      # ruling 9: an evidence source never traces a number
        return [] if claim is None else [sources[s] for s in claim.sources if s in sources and not s.startswith("evidence:")]

    traces: dict[str, _Trace] = {}

    def trace(claim: Claim) -> _Trace:                           # rule 5's S, once per claim
        if claim.id not in traces:
            svs = present(claim)
            if claim.kind == "number":
                usable = [sv for sv in svs if len(sv.values) <= GROUNDING_LOCATOR_MAX]
                coarse = len(usable) < len(svs)
                false = bool(usable) and not any(math.isclose(claim.value or 0.0, x, rel_tol=1e-9, abs_tol=0)
                                                 for sv in usable for x in sv.values)
            else:                                                # M5-1 ruling 3 (c): a scalar or an all-number array, the
                usable = [sv for sv in svs                       # array bounded as a number claim's locator (M5-2's review)
                          if sv.scalar or (sv.array_len is not None and sv.array_len <= GROUNDING_LOCATOR_MAX)]
                coarse = any(sv.array_len is not None and sv.array_len > GROUNDING_LOCATOR_MAX for sv in svs)
                false = False
            traces[claim.id] = _Trace(_sorted_numbers([x for sv in usable for x in sv.values]),
                                      _sorted_numbers([x for sv in usable for x in sv.p_values]),
                                      tuple(sv.p_primary for sv in usable if sv.p_primary is not None), false, coarse)
        return traces[claim.id]

    def traced(token: NumberToken, t: _Trace) -> bool:
        if not token.p:
            return _hit(token, t.values)
        if token.p_op in ("<", "<=") and 0 < token.value <= _INEQUALITY_MAX:
            return any(0 <= x < token.value or (token.p_op == "<=" and x == token.value) for x in t.p_primary)
        return _hit(token, t.p_values)

    # rules 2 and 4: anchors outside code bind, by position, the last token(s) before them in their sentence
    anchors = [(m.start(), m.end(), m.group(1)) for m in _ANCHOR.finditer(text) if not _inside(code, m.start())]
    starts = [t.start for t in tokens]
    bound: dict[int, str] = {}
    status: dict[int, str] = {}
    previous: dict[int, int] = {}
    for a_start, a_end, aid in anchors:
        s = sentence(a_start)
        window = range(bisect_left(starts, max(cuts[s], previous.get(s, 0))), bisect_left(starts, a_start))
        previous[s] = a_end
        claim = by_id.get(aid)
        widths = {sv.array_len for sv in present(claim)}
        group = list(window[-(next(iter(widths)) if len(widths) == 1 and None not in widths else 1):])
        for i in group:
            bound[i] = aid
        if claim is None or trace(claim).false:                  # rule 5: a false claim traces nothing
            ok = dict.fromkeys(group, False)
        else:
            ok = {i: traced(tokens[i], trace(claim)) for i in group}
            if claim.kind == "number" and not any(traced_by(tokens[i], claim.value or 0.0) for i in group):
                ok = dict.fromkeys(group, False)
        status.update({i: "traced" if ok[i] else "untraced" for i in group})

    # rule 6: an unbound token
    leaves = _param_leaves(params)
    named = {k: {sentence(m.start()) for m in _key_pattern(k).finditer(text)} for k in {k for k, _ in leaves}}
    param_values, prereg = _sorted_numbers([x for _, x in leaves]), _sorted_numbers(prereg_numbers)
    request = _sorted_numbers(request_numbers)
    heads = list(_HEAD12.finditer(text))
    sections = [(m.end(), heads[i + 1].start() if i + 1 < len(heads) else len(text))
                for i, m in enumerate(heads) if m.group().strip() == "## Pre-registration"]
    anchor_starts = [a for a, _, _ in anchors]
    request_literals: list[str] = []

    def level_literal(token: NumberToken) -> bool:               # rule 6 (b)
        if not _CI_AFTER.match(text, token.end):
            return False
        k = bisect_left(anchor_starts, token.end)
        if k == len(anchors) or sentence(anchors[k][0]) != sentence(token.start):
            return False
        return any(sv.ci_level is not None and traced_by(token, 100 * sv.ci_level) for sv in present(by_id.get(anchors[k][2])))

    for i, token in enumerate(tokens):
        if i in status:
            continue
        s = sentence(token.start)
        if token.p:                                              # ruling 8: never literal
            status[i] = "untraced"
        elif any(s in named[k] and traced_by(token, x) for k, x in leaves) or (
                _inside(sections, token.start) and (_hit(token, param_values) or _hit(token, prereg))):
            status[i] = "literal"
        elif level_literal(token):
            status[i] = "literal"
        elif _hit(token, request):
            status[i] = "literal"
            request_literals.append(token.text)
        else:
            status[i] = "untraced"

    # rule 7: the cut text, M4b 6.3's format after the URL removal
    entries = sorted([(p, 0, _URL_REMOVED) for p in removals] +
                     [(t.start, 1, text[t.start:t.number_end]) for i, t in enumerate(tokens) if status[i] == "untraced"])
    untraced = tuple(e[2] for e in entries)
    pieces: list[str] = []
    cursor = 0
    for i, t in enumerate(tokens):
        if status[i] == "untraced":
            pieces += [text[cursor:t.start], REMOVED]
            cursor = t.number_end
    cut_text = text if not untraced else ("".join(pieces) + text[cursor:]).rstrip("\n") + "\n\n## Numbers removed\n\n" + "".join(
        f"- {u}\n" for u in untraced)
    return NumberMatch(
        bindings=tuple(NumberBinding(t.start, t.end, t.text, bound.get(i), status[i]) for i, t in enumerate(tokens)),  # type: ignore[arg-type]
        untraced=untraced,
        unknown_anchors=tuple(dict.fromkeys(aid for _, _, aid in anchors if aid not in by_id)),
        false_claims=tuple(sorted(c.id for c in by_id.values() if c.kind == "number" and trace(c).false)),
        request_literals=tuple(request_literals),
        cut_text=cut_text,
        coarse=tuple(sorted(c.id for c in by_id.values() if trace(c).coarse)))


# --- 6.6: citations ---------------------------------------------------------------------------------------------------------


def citations_resolve(claims: Sequence[StepClaim]) -> tuple[tuple[str, ResolvedSource], ...]:
    """Every (claim id, source) whose source did not resolve, in claim and source order (see the module docstring)."""
    return tuple((c.claim.id, s) for c in claims for s in c.sources
                 if s.sha256 is None or s.problem not in (None, "not_cell_derived"))
