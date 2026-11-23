"""The number matcher and claims (docs/contracts/M5a.md 6.5 and 6.6 as Revision 16 amends them: M5-2 rulings 7 to 10, S1 and S2;
the lead's ruling of 2026-11-17 on M5a Revision 17's parser form; and Revision 17's rulings 16 and 21, items 1
to 7 of its list for M5-2's follow-up commit, with the lead's M5-5 build ruling 4; and M5a Revision 18's items 9 to 11 of
that list: rulings 31, 34 and 41; and the lead's ruling A5 of 2026-11-18). Pure: no I/O, no clock, no model call.

Contract:
- `REPORT_PARSER` is data, never an instance: the preset "commonmark", the options {"html": False} and the enabled rule "table",
  the parser M5-5 renders with. `report_parser(*, html=False)` builds a new `MarkdownIt` from it on each call: markdown-it-py
  compiles its rule chains lazily, so an instance is not safe to share across threads, and no module keeps one. Importing
  this module fills mdurl's two shared caches (ruling 21, F3), so parsers in several threads never read one half filled.
- `strip_urls(markdown, *, figures)` is rule 1's URL removal as ruling 16 has it (also M5b 6.1's): the text and the count
  removed. Its unit is source lines, through the parse's line maps. Pass (1), `report_parser(html=True)`: the lines of every
  `html_block`, and of every `inline` token whose children hold an `html_inline`, become one marker line `(url removed)`
  (plain text, html on or off); each raw-HTML token counts. Pass (2), `report_parser()` over that result: a target stays only
  when it equals a `figures` alias exactly or fully matches `#claim-[a-z][a-z0-9_]*`. Each `inline` token that holds a
  refused target, a bare URL in a text child (any `scheme://`, `//`, `\\` and `www.`, case-insensitive, but a `figures`
  alias) or a title is rewritten from its children, an image's children included (K2): text without its bare URLs, code,
  link text and image alt, a break as a space, so its lines become one; a kept link or image is written back with its target
  and no title, a kept image's alt as plain text; decoded text is written escaped (a backslash, `[` and `]` after a backslash,
  `&`, `<` and `>` as entities), an anchor on that line too. Only what the token's `content` holds is rewritten: the block prefix
  and a heading's closing marks stay; a table row is rewritten from every cell, `|` escaped, its outer pipes kept. A row
  with text outside its cells and its block prefix, a list marker included (more cells than the table has columns: the
  parser makes no token for the extra ones, so no pass could see a target there), becomes the marker line and counts
  once more. A refused or titled reference definition loses its lines. Counts: one per refused link, image, autolink
  (it goes whole; an autolink to a `figures` alias stays), bare URL and definition, a refused target's title going with it
  (5R6), and one per title dropped from a target that stays. Code
  spans and code blocks keep their text (O4). The re-check: the result is parsed with html on and off; while a raw-HTML
  token, a refused target, a title, a bare URL in a text token or a refused or titled definition remains, the lines of each
  become one marker line and count once, and a result a third check still finds unclean becomes the one marker line (fail
  closed). So a result always parses clean both ways, and `strip_urls(cut, figures=f) == (cut, 0)` for each result `cut`.
  Every regex over report text is linear.
- `locate(value, pointer)` is the one pointer walker (M5a Revision 18's ruling 31): `(True, <the value there>)` when the walk
  of an RFC 6901 pointer reaches it, as M5-R's resolver walks (`~1` before `~0`; an array index `0` or up to 15 digits with
  no leading zero; no percent-decoding; "" is the whole value), else `(False, None)`.
- `source_values(value, pointer)` walks through `locate` and gives the numeric leaves there (depth
  at most 6 below it, at most 2000, in document order), the leaves under a p key (M4b's `^(?:p|p_value|pvalue)$|_p$`, the
  pointer's own keys included), `p_primary`, the artifact's top-level `ci_level`, `array_len` for a non-empty all-number
  array and `scalar` for one number. `p_primary` follows the claim's pointer (ruling 41): for the pointer "" it is the
  artifact's top-level `p` (M4b's primary test); at any other pointer it is the one numeric leaf there that lies under a key
  exactly `p` (the pointer's own last key included, within the same depth and leaf bounds) when there is exactly one, else
  None; a `p_value`, `pvalue` or `<name>_p` key never gives it. A pointer it cannot walk gives empty `SourceValues` (fail
  closed). Its caller builds them only for
  a source with `kind` "artifact", `sha256` set and `problem` None (ruling 9), from JSON decoded strictly and bounded.
- `match_numbers(...)` applies rules 1 to 7 to the text `strip_urls` leaves. `figures` is rule 1's set, a required keyword
  with no default (ruling 16, K5): the aliases of the bound `figure.png` inputs, never identity refs (5R2); the matcher
  golden carries it per case. Rule 3's sentence ends are public as `SENTENCE_BLANK`, `SENTENCE_STOP` and `SENTENCE_ITEM`
  (the lead's M5-5 build ruling 4). Anchors inside code are ignored; numbers in code are tokens
  (S2). A source counts only when it is a key of `sources` and not an evidence ref (ruling 9). A fact-like claim traces
  only against scalar or all-number-array sources (M5-1 ruling 3 (c)), an array of at most `GROUNDING_LOCATOR_MAX` numbers
  (a reading from M5-2's review, raised with the lead: a sample cited whole would trace any figure in its range); a
  `number` claim keeps its value rule, and a source of more than `GROUNDING_LOCATOR_MAX` leaves traces nothing. Either
  names the claim in `coarse`. A p token is never literal
  (ruling 8). `untraced` lists `text[start:number_end]` and `<url removed>` in text order; `cut_text`'s `## Numbers removed`
  list prints the number tokens only, and is absent when no number is untraced (ruling 16, K7). The marker ends in `]`, so
  outside code a `(` or `:` right after it is written with a backslash (else the marker would be a link or an image with
  the target that follows, or a reference definition), and a `cut_text` that holds markers goes through rule 1's removal
  once more (real text reaches it: a cut number that was a nested list marker, `- 1.`, ends its list, and code the item
  held becomes a paragraph), each removal there adding `<url removed>` at the end of `untraced`. So `strip_urls` returns
  every `cut_text` unchanged with count 0. `unknown_anchors` is in text order, once each; `false_claims` and `coarse` are sorted.
- `anchor_sentences(markdown, *, figures)` (ruling 34) gives, for each anchor id, the sentences that hold that anchor
  outside code: rule 3's sentences over the text `strip_urls` leaves, cut as `match_numbers` cuts them, in text order, each
  with every anchor removed and its leading and trailing whitespace stripped, one entry per sentence (a list item's
  sentence starts at its marker, which stays). An anchor whose own sentence is empty after that (`... 0.5 pp. [^c1]`) takes
  the previous sentence of its paragraph (no blank line between them), and gives no entry when there is none or it is empty
  too; every anchor on a footnote-definition line (up to three spaces, then `[^id]:`) gives no entry (the lead's ruling A5
  of 2026-11-18; M5-4 then sends `Claim.text`). For an anchor in a row of a GFM table the entry is the table's header row
  and the anchor's row, each written as its cells, stripped, joined by ` | `, the two joined by one line break, every
  anchor removed; never the delimiter row; an anchor in the header row gives the header row alone; one row gives one entry
  however many of its cells hold the anchor. An id with no such anchor has no key.
- `anchor_entries(markdown, *, figures)` (M6 Erratum 2 item 2) gives the same entries in document order as `AnchorEntry`s,
  each with its key: `is_row` and `index` (the table row's line, or the sentence's index, in the parsed text), so two entries
  with the same words stay apart. `anchor_sentences` is its fold by `aid`.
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
from typing import Any, Literal, NamedTuple

import mdurl
from markdown_it import MarkdownIt
from markdown_it.rules_inline import backtick, image
from markdown_it.rules_inline.state_inline import StateInline
from markdown_it.token import Token

from ds_agents.artifacts.numbers import _INEQUALITY_MAX, _P_KEY, REMOVED, NumberToken, number_tokens, traced_by
from ds_agents.checks.models import ResolvedSource, StepClaim
from ds_agents.plan.ir import Claim, Json

__all__ = ["GROUNDING_LOCATOR_MAX", "REPORT_PARSER", "SENTENCE_BLANK", "SENTENCE_ITEM", "SENTENCE_STOP", "AnchorEntry",
           "NumberBinding", "NumberMatch", "SourceValues", "anchor_entries", "anchor_sentences", "citations_resolve", "locate",
           "match_numbers", "report_parser", "source_values", "strip_urls", "strip_urls_with_lines"]

# Ruling 21 (F3): mdurl fills its two caches lazily and publishes each list before it is filled, and every parser instance
# shares them, so a parse in a second thread could read a half-filled list. Both keys markdown-it-py uses are filled here,
# under the import system's module lock, before any thread can reach `report_parser`. The warm-up, not a lock.
mdurl.encode("")
mdurl.decode("", mdurl.DECODE_DEFAULT_CHARS + "%")

GROUNDING_LOCATOR_MAX = 20
REPORT_PARSER: Mapping[str, Any] = MappingProxyType(
    {"preset": "commonmark", "options": MappingProxyType({"html": False}), "enable": ("table",)})


def report_parser(*, html: bool = False) -> MarkdownIt:
    """A new parser built from `REPORT_PARSER`; `html` changes only that option (ruling 16's pass (1) and its re-check)."""
    return MarkdownIt(REPORT_PARSER["preset"], {**REPORT_PARSER["options"], "html": html}).enable(list(REPORT_PARSER["enable"]))


@dataclass(frozen=True)
class SourceValues:
    values: tuple[float, ...]                # numeric leaves at the locator (depth <= 6, at most 2000), in document order
    p_values: tuple[float, ...]              # those under a p key (M4b 6.3), the locator's own keys included
    p_primary: float | None                  # pointer "": the artifact's top-level "p"; else the one leaf at the locator
    #                                          under a key exactly "p", its last key included (M5a Revision 18's ruling 41)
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
    #                                          listing those tokens only, never `<url removed>` (ruling 16, K7)
    coarse: tuple[str, ...] = ()             # claims with a source over GROUNDING_LOCATOR_MAX numbers (ruling 9), sorted


# --- rule 1: URLs ------------------------------------------------------------------------------------------------------------

_URL_REMOVED = "<url removed>"                         # rule 1's `untraced` entry
_MARKER = "(url removed)"                              # ruling 16's marker line: plain text, html on or off
_CHECKS = 3                                            # ruling 16's re-check: a third unclean check fails closed
_FRAGMENT = re.compile(r"#claim-[a-z][a-z0-9_]*")
_URL_CHARS = r"[^\s<>\"'`()\[\]|]"
_BARE = re.compile(rf"(?i)(?:\b[a-z][a-z0-9+.\-]{{0,31}}:)?//{_URL_CHARS}+|\\\\{_URL_CHARS}+|\bwww\.{_URL_CHARS}+")
_NEWLINE = re.compile(r"\r\n?|\n")                     # markdown-it's line endings (rules_core/normalize.py)
_BACKTICKS = re.compile(r"`+")
_PREFIX = re.compile(r"^(?:[ \t>]|[-*+](?=[ \t])|[0-9]{1,9}[.)](?=[ \t]))*")   # a row's block prefix: quote marks, list markers
_ESCAPES = str.maketrans({"\\": "\\\\", "[": "\\[", "]": "\\]", "&": "&amp;", "<": "&lt;", ">": "&gt;"})   # ruling 16's rewrite

_Edit = tuple[int, int, str, Sequence[int]]            # text[start:end] becomes a string; where its removals stand in it
_Unit = tuple[int, int, int]                           # lines first:last become one marker line; the removals it counts


@dataclass(frozen=True)
class _Found:               # a code span of one parse, in its block's content coordinates
    block: int              # the index of the block's inline token
    start: int
    end: int


def _parse(text: str) -> tuple[list[Token], dict[str, Any], list[_Found]]:
    """`report_parser()`'s parse of `text` (html off), with each code span recorded where it stands. Its rules are
    markdown-it-py's own, wrapped on this instance only, so the parse is unchanged."""
    md = report_parser()
    found: list[_Found] = []
    block = [-1]
    base = [0]              # where the current inline source starts in its block's content (an image's alt is parsed apart)

    def inline(state: Any) -> None:                              # rules_core/inline.py, keeping the block's index
        for i, token in enumerate(state.tokens):
            if token.type == "inline":
                block[0] = i
                if token.children is None:
                    token.children = []
                state.md.inline.parse(token.content, state.md, state.env, token.children)

    def image_rule(state: StateInline, silent: bool) -> bool:
        if silent:
            return image(state, True)
        base.append(base[-1] + state.pos + 2)                    # the alt is parsed as its own source
        try:
            return image(state, False)
        finally:
            base.pop()

    def code_rule(state: StateInline, silent: bool) -> bool:
        start, n = state.pos, len(state.tokens)
        if not backtick(state, silent):
            return False
        if not silent and any(t.type == "code_inline" for t in state.tokens[n:]):
            found.append(_Found(block[0], base[-1] + start, base[-1] + state.pos))
        return True

    md.core.ruler.at("inline", inline)
    md.inline.ruler.at("image", image_rule)
    md.inline.ruler.at("backticks", code_rule)
    env: dict[str, Any] = {}
    return md.parse(text, env), env, found


class _Lines:
    """The text's lines as markdown-it numbers them, NUL read as U+FFFD (its normalize step), so content can be found in them."""

    def __init__(self, text: str) -> None:
        breaks = list(_NEWLINE.finditer(text))
        self.starts = [0] + [m.end() for m in breaks]
        self.ends = [m.start() for m in breaks] + [len(text)]
        self.norm = text.replace("\0", "\ufffd")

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
    each escaped pipe of a table cell. A block that cannot be placed is missing (its lines become the marker line if it holds
    a removal)."""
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


def _code_span(content: str) -> str:
    """A code span that parses back to `content` (a longer backtick run around it; a space each side where CommonMark would
    strip one)."""
    fence = "`" * (max(map(len, _BACKTICKS.findall(content)), default=0) + 1)
    pad = " " if content[:1] == "`" or content[-1:] == "`" or (content[:1] == " " == content[-1:] and content.strip(" ")) else ""
    return f"{fence}{pad}{content}{pad}{fence}"


class _Rewrite:
    """Pass (2)'s rewrite of one inline token from its children (ruling 16): text without its bare URLs, code, link text and
    image alt, a break as a space; a target that stays is written back with no title; decoded text is written escaped. An
    image's children are targets like any other (K2), and its alt is plain text. `marks` is where each removal stands in the
    text written: a refused link, image or autolink (its title with it, 5R6), a title on a target that stays, a bare URL."""

    def __init__(self, figures: Collection[str]) -> None:
        self.figures = figures
        self.out: list[str] = []
        self.size = 0
        self.marks: list[int] = []

    def emit(self, piece: str) -> None:
        self.out.append(piece)
        self.size += len(piece)

    def text(self, content: str) -> None:
        cursor = 0
        for m in _BARE.finditer(content):
            if m.group() not in self.figures:
                self.emit(content[cursor:m.start()].translate(_ESCAPES))
                self.marks.append(self.size)
                cursor = m.end()
        self.emit(content[cursor:].translate(_ESCAPES))

    def walk(self, children: Sequence[Token], *, plain: bool) -> None:
        """`plain`: inside an image's alt, where a nested link or image leaves only its text (the HTML's `alt`)."""
        i = 0
        while i < len(children):
            token = children[i]
            i += 1
            if token.type == "text":
                self.text(token.content)
            elif token.type == "code_inline":
                self.emit(token.content.translate(_ESCAPES) if plain else _code_span(token.content))
            elif token.type in ("softbreak", "hardbreak"):
                self.emit(" ")
            elif token.type == "image":
                self.target(token, token.children or (), str(token.attrGet("src")), plain=plain, image=True)
            elif token.type == "link_open":                      # links never nest: the next close is this link's
                j = next((k for k in range(i, len(children)) if children[k].type == "link_close"), len(children))
                self.target(token, children[i:j], str(token.attrGet("href")), plain=plain, image=False)
                i = j + 1

    def target(self, token: Token, inner: Sequence[Token], target: str, *, plain: bool, image: bool) -> None:
        if not _allowed(target, self.figures):                   # a link keeps its text, an image becomes its alt text
            self.marks.append(self.size)
            if token.markup != "autolink":                       # an autolink's text is its URL: it goes whole
                self.walk(inner, plain=plain or image)
        else:
            if token.attrGet("title"):
                self.marks.append(self.size)
            if plain:
                self.walk(inner, plain=True)
            elif token.markup == "autolink":                     # a kept autolink (a figures alias) is written back whole
                self.emit(f"<{target}>")
            else:
                self.emit("![" if image else "[")
                self.walk(inner, plain=image)
                self.emit(f"]({target})")


def _cell(text: str, marks: Sequence[int]) -> tuple[str, list[int]]:
    """A table cell's rewrite with its pipes escaped, and its marks moved with them."""
    moved, shift, cursor = [], 0, 0
    for mark in marks:
        shift += text.count("|", cursor, mark)
        cursor = mark
        moved.append(mark + shift)
    return text.replace("|", "\\|"), moved


def _raw_html(text: str, lines: _Lines) -> list[_Unit]:
    """Pass (1)'s units, from an html-on parse: each `html_block`, and each `inline` token whose children hold an
    `html_inline` at any depth, with its count of raw-HTML tokens."""
    units: list[_Unit] = []
    # markdown-it-py 4.3.0 raises IndexError on an `html_block` in a list at the end of a text with no last line break
    # (`>- <!t` then `>`: getLines reads one character past the text); with the break the parse and its line maps are the same
    for token in report_parser(html=True).parse(text if text.endswith(("\n", "\r")) else text + "\n"):
        count = 0
        if token.type == "html_block":
            count = 1
        elif token.type == "inline":
            stack = list(token.children or ())
            while stack:
                child = stack.pop()
                count += child.type == "html_inline"
                stack.extend(child.children or ())
        if count:
            first, last = token.map or (0, len(lines.starts))
            units.append((first, last, count))
    return units


def _targets(text: str, lines: _Lines, figures: Collection[str], *, rewrite: bool,
             ) -> tuple[list[_Edit], list[_Unit], list[tuple[int, int]]]:
    """Pass (2) over an html-off parse of `text`: the edits for each `inline` token that holds a refused target, a bare URL
    or a title, and for each refused or titled definition; and the text's code. With `rewrite`, a token is rewritten in
    place from its children (a table row from every cell) and a definition loses its lines; a token that cannot be placed
    in the text, and without `rewrite` (the re-check) every one, is a unit for the marker line."""
    tokens, env, found = _parse(text)
    segs = _segments(tokens, lines)
    edits: list[_Edit] = []
    units: list[_Unit] = []
    rows: dict[int, list[tuple[int, _Rewrite]]] = {}             # a table row's cells, by the row's line
    for i, token in enumerate(tokens):
        if token.type != "inline" or not token.children:
            continue
        written = _Rewrite(figures)
        written.walk(token.children, plain=False)
        first, last = token.map or (0, len(lines.starts))
        if tokens[i - 1].type in ("th_open", "td_open"):
            rows.setdefault(first, []).append((i, written))
        elif not written.marks:
            continue
        elif rewrite and i in segs:                              # the block prefix and a heading's closing marks stay
            seg = segs[i]
            edits.append((_at(seg, 0), _at(seg, len(token.content)), "".join(written.out), written.marks))
        else:
            units.append((first, last, len(written.marks)))
    for first in sorted({t.map[0] for t in tokens if t.type == "tr_open" and t.map}):
        cells = rows.get(first, [])
        start, row = lines(first)
        spare = list(row)                                        # the row outside its placed cells: pipes and whitespace
        for i, _ in cells:                                       # after the block prefix (quote marks and list markers),
            if i in segs:                                        # unless the row holds more cells than the table has
                k = segs[i][0][1] - start                        # columns: no token holds those, so no pass sees a target there
                size = len(tokens[i].content.replace("|", "\\|"))
                spare[k:k + size] = " " * size
        excess = bool(_PREFIX.sub("", "".join(spare), 1).replace("|", "").strip())
        count = sum(len(written.marks) for _, written in cells) + excess
        if not count:
            continue
        if rewrite and not excess:                               # the unit is the row: every cell, its outer pipes kept
            for i, written in cells:
                start = segs[i][0][1]
                edits.append((start, start + len(tokens[i].content.replace("|", "\\|")),
                              *_cell("".join(written.out), written.marks)))
        else:
            units.append((first, first + 1, count))
    for d in (*env.get("references", {}).values(), *env.get("duplicate_refs", ())):
        if d["title"] or not _allowed(d["href"], figures):
            first, last = d["map"]
            if rewrite:
                edits.append((lines.starts[first], lines.starts[last] if last < len(lines.starts) else len(text), "", (0,)))
            else:
                units.append((first, last, 1))
    code = [(lines.starts[t.map[0]], lines.ends[t.map[1] - 1]) for t in tokens if t.type in ("fence", "code_block") and t.map]
    code += [(_at(segs[f.block], f.start), _at(segs[f.block], f.end)) for f in found if f.block in segs]
    return edits, units, sorted(code)


def _markers(units: Sequence[_Unit], lines: _Lines, *, each: bool) -> list[_Edit]:
    """One marker line for each run of lines the units cover; `each` counts every removal of a run (the passes), else a run
    counts once (the re-check)."""
    merged: list[list[int]] = []
    for first, last, count in sorted(units):
        if merged and first < merged[-1][1]:
            merged[-1][1:] = max(merged[-1][1], last), merged[-1][2] + count
        else:
            merged.append([first, last, count])
    return [(lines.starts[first], lines.ends[last - 1], _MARKER, (0,) * (count if each else 1)) for first, last, count in merged]


def _splice(text: str, edits: Sequence[_Edit], marks: Sequence[int], rows: Sequence[int]) -> tuple[str, list[int], list[int]]:
    """`text` with each edit applied; the marks in it: `marks` moved (one inside an edit goes to its start), then each
    edit's own; and `rows` moved (where each line of the first text starts: one inside an edit goes to the end of what the
    edit wrote, so the lines an edit joins count before whatever follows it)."""
    out: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    moved: list[int] = []
    sizes: list[int] = []
    after: list[int] = []
    fresh: list[int] = []
    cursor = shift = 0
    for start, end, new, own in sorted(edits, key=lambda e: e[:2]):
        if start < cursor:
            raise RuntimeError("strip_urls: two edits overlap")
        out += [text[cursor:start], new]
        starts.append(start)
        ends.append(end)
        moved.append(start + shift)
        sizes.append(len(new))
        fresh += [start + shift + m for m in own]
        shift += len(new) - (end - start)
        after.append(shift)
        cursor = end
    out.append(text[cursor:])

    def move(p: int, row: bool = False) -> int:
        i = bisect_right(starts, p) - 1
        if i < 0:
            return p
        if p >= ends[i]:
            return p + after[i]
        return moved[i] + (sizes[i] if row and p > starts[i] else 0)
    return "".join(out), [*map(move, marks), *fresh], [move(p, True) for p in rows]


def _strip(markdown: str, figures: Collection[str]) -> tuple[str, list[int], list[tuple[int, int]], list[int]]:
    """Rule 1 as M5a Revision 17's ruling 16 has it: the text without raw HTML, refused targets, titles and bare URLs, where
    each removal stands in it (sorted), its code as the last parse saw it, and where each line of `markdown` starts in it
    (sorted: `bisect_right` of an offset is its 1-based line of `markdown`; a rewritten block's text counts as the block's
    first line). The one place where URLs are removed."""
    lines = _Lines(markdown)
    html = _raw_html(markdown, lines)                            # pass (1): raw HTML goes first, by whole lines
    text, marks, rows = _splice(markdown, _markers(html, lines, each=True), [], lines.starts)
    lines = _Lines(text)
    edits, units, code = _targets(text, lines, figures, rewrite=True)   # pass (2)
    if not html and not edits and not units:
        return text, [], code, rows
    text, marks, rows = _splice(text, [*edits, *_markers(units, lines, each=True)], marks, rows)
    for check in range(_CHECKS):                                 # the re-check: the result parses clean both ways
        lines = _Lines(text)
        html = _raw_html(text, lines)
        _, units, code = _targets(text, lines, figures, rewrite=False)
        if not html and not units:
            return text, sorted(marks), code, rows
        if check < _CHECKS - 1:
            text, marks, rows = _splice(text, _markers([*html, *units], lines, each=False), marks, rows)
    return _MARKER, [0] * (len(marks) + 1), [], [0]              # fail closed: the one marker line


def strip_urls_with_lines(markdown: str, *, figures: Collection[str]) -> tuple[str, int, tuple[int, ...]]:
    """`strip_urls` with its line map: the text, the count removed and, for each line of that text (split at CRLF, CR or
    LF, the piece after a last break included), the 1-based line of `markdown` it starts at. A rewritten block and a
    marker line stand at their block's first line; a text that failed closed is line 1."""
    text, marks, _, rows = _strip(markdown, frozenset(figures))
    return text, len(marks), tuple(bisect_right(rows, start) for start in _Lines(text).starts)


def strip_urls(markdown: str, *, figures: Collection[str]) -> tuple[str, int]:
    """Rule 1's URL removal (S1; M5a Revision 17's ruling 16): the text and the count removed."""
    return strip_urls_with_lines(markdown, figures=figures)[:2]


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


def _keys(pointer: str) -> list[str]:
    """An RFC 6901 pointer's reference tokens, decoded (`~1` before `~0`); [] for ""."""
    return [t.replace("~1", "/").replace("~0", "~") for t in pointer[1:].split("/")] if pointer else []


def locate(value: Json, pointer: str) -> tuple[bool, Json]:
    """The one pointer walker (M5a Revision 18's ruling 31): `(True, <the value at pointer>)`, else `(False, None)`."""
    if pointer and not pointer.startswith("/"):
        return False, None
    node: Any = value
    for token in _keys(pointer):
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif isinstance(node, list | tuple) and _INDEX.fullmatch(token) and int(token) < len(node):
            node = node[int(token)]
        else:
            return False, None
    return True, node


def source_values(value: Json, pointer: str) -> SourceValues:
    """The numbers at `pointer` in an artifact's JSON `value` (see the module docstring)."""
    found, node = locate(value, pointer)
    if not found:
        return _EMPTY
    keys = _keys(pointer)                                        # an array index is digits only, so only an object's key
    under_p = any(_P_KEY.search(k) is not None for k in keys)    # can be a p key
    values: list[float] = []
    p_values: list[float] = []
    exact: list[float] = []                                      # ruling 41: the leaves under a key exactly `p`
    stack: list[tuple[Any, int, bool, bool]] = [(node, 0, under_p, keys[-1:] == ["p"])]
    while stack and len(values) < _LEAVES:                       # iterative: untrusted JSON nests deep
        item, depth, p, primary = stack.pop()
        if (x := _number(item)) is not None:
            values.append(x)
            if p:
                p_values.append(x)
            if primary:
                exact.append(x)
        elif depth < _DEPTH and isinstance(item, dict):
            stack.extend((v, depth + 1, p or _P_KEY.search(str(k)) is not None, primary or k == "p")
                         for k, v in reversed(item.items()))
        elif depth < _DEPTH and isinstance(item, list | tuple):
            stack.extend((v, depth + 1, p, primary) for v in reversed(item))
    top = value if isinstance(value, dict) else {}
    p_primary = _number(top.get("p")) if not pointer else exact[0] if len(exact) == 1 else None
    numbers = isinstance(node, list | tuple) and len(node) > 0 and all(_number(v) is not None for v in node)
    return SourceValues(tuple(values), tuple(p_values), p_primary, _number(top.get("ci_level")),
                        len(node) if numbers else None, _number(node) is not None)


# --- rules 2 to 7: the matcher -----------------------------------------------------------------------------------------------

_ANCHOR = re.compile(r"\[\^([a-z][a-z0-9_]*)\]")                     # rule 2
# Rule 3's sentence ends, public for M5-5's `report.render` (the lead's M5-5 build ruling 4): over the text `strip_urls`
# leaves, a sentence is cut at 0, at the text's end, at each `.end()` of the first two and at each `.start()` of the third.
SENTENCE_BLANK = re.compile(r"\r?\n[ \t]*\r?\n")
"""Rule 3: a blank line ends a sentence; the cut is the match's end (the start of the line after it)."""
SENTENCE_STOP = re.compile(r"[.!?](?=\s|$)|\|")
"""Rule 3: `.`, `!` or `?` before whitespace or the text's end, or a table cell's `|`, ends a sentence; the cut is the
match's end. A decimal point is never followed by whitespace, so `0.35` and `p < .001` end none."""
SENTENCE_ITEM = re.compile(r"(?m)^[ \t]*(?:[-*+]|[0-9]{1,9}[.)])(?=[ \t])")
"""Rule 3: a list item starts a sentence; the cut is the match's start (the item's line, its indentation included)."""
_HEAD12 = re.compile(r"(?m)^ {0,3}#{1,2}(?![^ \t\r\n])[^\r\n]*")     # a level-1 or level-2 heading line
_DEFINITION = re.compile(rf" {{0,3}}{_ANCHOR.pattern}:")              # a footnote-definition line's start (the lead's A5)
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


def _cuts(text: str) -> list[int]:
    """Rule 3's sentence cuts over the text `strip_urls` leaves, sorted: sentence `i` is `text[cuts[i]:cuts[i + 1]]`."""
    return sorted({0, len(text), *(m.end() for m in SENTENCE_BLANK.finditer(text)),
                   *(m.end() for m in SENTENCE_STOP.finditer(text)), *(m.start() for m in SENTENCE_ITEM.finditer(text))})


def _table_rows(text: str) -> dict[int, str]:
    """Ruling 34's table-row entries (R18-M3), by the row's line of `text`: the header row as its cells, stripped, joined by
    ` | `; for a body row the header row, one line break, then that row written the same way. Every anchor outside code is
    removed from a cell; the delimiter row has no token, so it is never part of an entry."""
    tokens, _, found = _parse(text)
    code: dict[int, list[tuple[int, int]]] = {}
    for f in found:
        code.setdefault(f.block, []).append((f.start, f.end))
    rows: dict[int, str] = {}
    header: str | None = None
    line: int | None = None
    cells: list[str] = []
    for i, token in enumerate(tokens):
        if token.type == "table_open":
            header = None
        elif token.type == "tr_open":
            line, cells = (token.map[0] if token.map else None), []
        elif token.type == "inline" and tokens[i - 1].type in ("th_open", "td_open"):
            spans = sorted(code.get(i, ()))
            cells.append(_ANCHOR.sub(lambda m, spans=spans: m.group() if _inside(spans, m.start()) else "",
                                     token.content).strip())
            if line is None and token.map:
                line = token.map[0]
        elif token.type == "tr_close" and line is not None:
            row = " | ".join(cells)
            rows[line] = row if header is None else f"{header}\n{row}"
            if header is None:
                header = row
    return rows


class AnchorEntry(NamedTuple):
    aid: str
    is_row: bool
    index: int          # the table row's line, or the sentence's index, in the parsed text
    sentence: str       # anchors removed, stripped (as anchor_sentences gives it)


def anchor_entries(markdown: str, *, figures: Collection[str]) -> tuple[AnchorEntry, ...]:
    """Every anchor's entry with its key, in document order (M6 Erratum 2 item 2; see the module docstring). It parses the
    report, so a caller on an event loop runs it in a thread, as `match_numbers` (M5a Revision 17's ruling 21)."""
    text, _, code, _ = _strip(markdown, frozenset(figures))
    anchors = [(m.start(), m.end(), m.group(1)) for m in _ANCHOR.finditer(text) if not _inside(code, m.start())]
    if not anchors:
        return ()
    cuts, rows, line_starts = _cuts(text), _table_rows(text), _Lines(text).starts
    starts = [a for a, _, _ in anchors]

    def entry(s: int) -> str:                                    # sentence `s`, every anchor removed, stripped
        first, last = cuts[s], cuts[s + 1]
        pieces, cursor = [], first
        for a, b, _ in anchors[bisect_left(starts, first):bisect_left(starts, last)]:
            pieces.append(text[cursor:a])
            cursor = b
        return "".join([*pieces, text[cursor:last]]).strip()

    out: list[AnchorEntry] = []
    seen: set[tuple[str, bool, int]] = set()
    for start, _, aid in anchors:
        line = bisect_right(line_starts, start) - 1
        if _DEFINITION.match(text, line_starts[line]):          # the lead's ruling A5: a footnote-definition line, no entry
            continue
        if line in rows:
            key, sentence = (aid, True, line), rows[line]
        else:
            s = bisect_right(cuts, start) - 1
            sentence = entry(s)
            if not sentence:                                     # A5: an anchor alone after the stop takes the previous
                if s == 0 or SENTENCE_BLANK.search(text, cuts[s - 1], cuts[s]):   # sentence of its paragraph, else none
                    continue
                s -= 1
                sentence = entry(s)
                if not sentence:
                    continue
            key = (aid, False, s)
        if key in seen:                                          # one entry per sentence, and per table row
            continue
        seen.add(key)
        out.append(AnchorEntry(*key, sentence))
    return tuple(out)


def anchor_sentences(markdown: str, *, figures: Collection[str]) -> Mapping[str, tuple[str, ...]]:
    """The published sentences of each anchor id (M5a Revision 18's ruling 34; see the module docstring): the fold of
    `anchor_entries` by `aid`. It parses the report, so a caller on an event loop runs it in a thread."""
    out: dict[str, list[str]] = {}
    for entry in anchor_entries(markdown, figures=figures):
        out.setdefault(entry.aid, []).append(entry.sentence)
    return {aid: tuple(entries) for aid, entries in out.items()}


def match_numbers(markdown: str, claims: Sequence[Claim], sources: Mapping[str, SourceValues], *, params: Mapping[str, Json],
                  request_numbers: Sequence[float], prereg_numbers: Sequence[float] = (),
                  figures: Collection[str]) -> NumberMatch:
    """Rules 1 to 7 of 6.5 over `markdown` (see the module docstring). `figures` is rule 1's set, required (ruling 16, K5)."""
    figures = frozenset(figures)
    text, removals, code, _ = _strip(markdown, figures)
    tokens = number_tokens(text)
    cuts = _cuts(text)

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

    # rule 7: the cut text, M4b 6.3's format after the URL removal. Its list prints number tokens only (ruling 16, K7):
    # `- <url removed>` is raw HTML of an html-on parse, so a second `strip_urls` over the cut text would remove its line
    numbers = [(t.start, 1, text[t.start:t.number_end]) for i, t in enumerate(tokens) if status[i] == "untraced"]
    untraced = tuple(e[2] for e in sorted([(p, 0, _URL_REMOVED) for p in removals] + numbers))
    # The marker ends in `]`, so outside code a `(` right after it would make it a link or an image with that target, and a
    # `:` a reference definition for every other marker: that one character is written escaped (it renders the same).
    pieces: list[str] = []
    cursor = 0
    for i, t in enumerate(tokens):
        if status[i] == "untraced":
            live = text[t.number_end:t.number_end + 1] in ("(", ":") and not _inside(code, t.number_end)
            pieces += [text[cursor:t.start], REMOVED + "\\" if live else REMOVED]
            cursor = t.number_end
    cut_text = text if not numbers else ("".join(pieces) + text[cursor:]).rstrip("\n") + "\n\n## Numbers removed\n\n" + "".join(
        f"- {n}\n" for _, _, n in numbers)
    if numbers:                                                  # K7 by construction, and reachable: a cut number that was a
        cut_text, extra, _, _ = _strip(cut_text, figures)        # nested list marker (`- 1.`, `> 1.`) ends its list, so the code
        #                                                          the item held is a paragraph with live targets; they go as
        #                                                          rule 1's removals go, and are counted
        untraced += (_URL_REMOVED,) * len(extra)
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
