"""The report's HTML and the two texts the publisher's secret re-check reads (docs/contracts/M5a.md 8.3 as Revision 17 amends
it: M5-5 rulings 2, 4, 5, 8, 9, 11, 16, 19, 21, 24 and 25). Pure: no I/O, no clock, no model call, no CAS byte read; safe in a
worker thread (ruling 21: every call builds its own parser through `checks.claims.report_parser`, and no module keeps one).

Contract:
- `to_html(markdown, *, verify, figures, banners) -> bytes`, in order:
  1. parse with `report_parser()` (raw HTML off, so it is text);
  2. a `th` or `td` whose `style` is exactly `text-align:left`, `text-align:center` or `text-align:right` gets that value as
     `align` and loses `style`; nothing else is rewritten (ruling 9);
  3. an anchor `[^id]` becomes `<sup class="claim"><a href="#claim-<id>" data-claim="<id>"><id></a></sup>` only inside a `text`
     token that is a direct child of an `inline` token and lies outside `link_open`..`link_close` (never in an image's alt, a
     code span or a fence, never by a regex over rendered HTML), and only when `verify` is None or `id` is a claim of
     `verify`; any other stays text (ruling 8);
  4. an image whose `src` is a key of `figures` gets `figures[src]`; any other image renders as its escaped alt text followed
     by ` [figure unavailable]` (ruling 5; the caller names the degradation `figure_unavailable`, see `unavailable_figures`).
     Links are not rewritten: `sanitize` drops every `href` but a `#claim-` name or a `figures` value;
  5. render, then append the Sources block and the Notes block. Both are built here as HTML with `html.escape(s, quote=True)`
     on every string, never through markdown-it (ruling 4). Sources: an `h2` and an `ol` with one `<li id="claim-<id>">` per
     claim of `verify`, holding the id and one nested `li` per source (ruling 19): `value` set, its `ref` and `jcs(value)`;
     `value` None with a `quote` and a `sha256` (a resolved evidence source), `evidence:<sha256>` and `not computed`, never
     the item id or the quote; any other source `source unresolved` (no `sha256`) or `source not computed`, never its `ref`.
     It never prints `TapClaim.text` or `TapClaim.value` (model-written, never matched). With `verify` None: one `li` per
     anchor id converted in step 3, in first-appearance order, each once, no value. Notes: an `h2` and a `ul` with one `li`
     per banner, in the given order. An empty list gets no heading;
  6. `sanitize` the fragment with `figures.values()`;
  7. wrap it in the constant `WRAPPER` (rulings 2 and 24): a doctype, a `head` with the charset, a CSP and a referrer policy
     and a fixed title, then `body`. No text of the report, `verify` or the banners enters the constant; no stylesheet link.
  The result is UTF-8 bytes; same inputs, same bytes.
- `sanitize(html, *, figures) -> str`: 8.3's `nh3.clean` call on a body fragment. `ALLOWED_ATTRIBUTES` holds `"*"` with an
  empty set, so nh3 keeps exactly the listed attributes (no generic `title` or `lang`, ruling 25). The filter keeps an `img`
  `src` only when it equals a member of `figures`, an `a` `href` only when it fully matches `CLAIM_HREF` or equals a member
  of `figures`, and drops every other `src` and `href`. Scheme filtering alone is not relied on.
- `unavailable_figures(markdown, *, figures) -> int`: the number of images `to_html` renders `[figure unavailable]` for that
  text and mapping, from the same parse and the same token walk (ruling 5).
- Both raise `ValueError` (its text holds no path) for a `figures` value the sanitiser would drop, one that parses as a URL
  with a scheme such as `c:/fig.png`: the figure would otherwise leave the HTML and the PDF with no count (ruling 5). The
  test is `sanitize` itself on an `img` holding that value, never a second URL rule.
- `visible_text(html) -> str`: what a reader of the HTML sees, decoded once: the text with every tag stripped, then the `alt`
  of every `img`, each on its own line (ruling 25, F2).
- `markup_text(markdown) -> str`: what a Markdown viewer gets beyond the visible text, each on its own line: every attribute
  value of every token of `report_parser()`'s parse (children and an image's children included: `href`, `src`, `title`,
  `start`, a cell's `style`), each fence's info string decoded as markdown-it's renderer decodes it, and the `href` and
  `title` of each entry of `env["references"]` and `env["duplicate_refs"]` (ruling 25, K6).

Seam for `render/pdf.py`: the `src` values `to_html` writes are `figures`' values, the keys of `to_pdf`'s `figures`."""
from __future__ import annotations

import html as html_lib
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from typing import Any

import nh3
from markdown_it.common.utils import unescapeAll
from markdown_it.token import Token

from ds_agents.checks.claims import report_parser
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import NAME
from ds_agents.render.verify import ANCHOR, ReportVerify, TapSource

__all__ = ["ALLOWED_ATTRIBUTES", "ALLOWED_TAGS", "CLAIM_HREF", "FIGURE_UNAVAILABLE", "WRAPPER", "markup_text", "sanitize",
           "to_html", "unavailable_figures", "visible_text"]

ALLOWED_TAGS = frozenset({"a", "blockquote", "br", "code", "em", "h1", "h2", "h3", "h4", "hr", "img", "li", "ol", "p", "pre",
                          "strong", "sup", "table", "tbody", "td", "th", "thead", "tr", "ul"})       # 8.3, ruling 2
ALLOWED_ATTRIBUTES: Mapping[str, frozenset[str]] = {                     # 8.3; "*" empty: exactly these (ruling 25, O1)
    "a": frozenset({"href", "data-claim", "id"}), "img": frozenset({"src", "alt"}), "li": frozenset({"id"}),
    "sup": frozenset({"class"}), "td": frozenset({"align"}), "th": frozenset({"align"}), "*": frozenset()}
CLAIM_HREF = re.compile("#claim-" + NAME[1:-1])                          # ruling 8: a full match only (`sanitize`)
FIGURE_UNAVAILABLE = " [figure unavailable]"                             # ruling 5
# Rulings 2 and 24: the constant document around the sanitised fragment, (before, after). Nothing of the report enters it.
WRAPPER = ('<!DOCTYPE html>\n<html>\n<head>\n<meta charset="utf-8">\n'
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src \'self\'; base-uri \'none\'; '
           'form-action \'none\'">\n'
           '<meta name="referrer" content="no-referrer">\n<title>Report</title>\n</head>\n<body>\n',
           '</body>\n</html>\n')
_ALIGN = {f"text-align:{side}": side for side in ("left", "center", "right")}                      # ruling 9


def _token(kind: str, tag: str, nesting: int, *, content: str = "", attrs: dict[str, str] | None = None) -> Token:
    token = Token(kind, tag, nesting)
    token.content = content
    token.attrs = dict(attrs or {})
    return token


def _anchors(text: Token, claims: Collection[str] | None, found: dict[str, None]) -> list[Token]:
    """Ruling 8: the `text` token split at each anchor it converts (`claims` None: every id); the ids go into `found`."""
    out, last = [], 0
    for m in ANCHOR.finditer(text.content):
        cid = m.group(1)
        if claims is not None and cid not in claims:
            continue
        found.setdefault(cid)
        out += [_token("text", "", 0, content=text.content[last:m.start()]),
                _token("sup_open", "sup", 1, attrs={"class": "claim"}),
                _token("link_open", "a", 1, attrs={"href": f"#claim-{cid}", "data-claim": cid}),
                _token("text", "", 0, content=cid), _token("link_close", "a", -1), _token("sup_close", "sup", -1)]
        last = m.end()
    if not out:
        return [text]
    return [*out, _token("text", "", 0, content=text.content[last:])]


def _prepare(markdown: str, claims: Collection[str] | None, figures: Mapping[str, str]) -> tuple[str, list[str], int]:
    """The one parse and token walk of `to_html` and `unavailable_figures` (steps 1 to 4, then the render): the rendered
    fragment, the anchor ids converted in first-appearance order, and the number of images rendered unavailable."""
    for path in figures.values():                    # nh3's scheme check runs after the filter kept the value (ruling 5)
        if "src=" not in sanitize(f'<img src="{_esc(path)}">', figures=(path,)):
            raise ValueError("a figures path would not survive the sanitiser (it parses as a URL with a scheme)")
    parser = report_parser()
    env: dict[str, Any] = {}
    tokens = parser.parse(markdown, env)
    found: dict[str, None] = {}
    unavailable = 0
    for token in tokens:
        if token.type in ("th_open", "td_open") and token.attrGet("style") in _ALIGN:
            token.attrSet("align", _ALIGN[str(token.attrs.pop("style"))])
        if token.type != "inline":
            continue
        children: list[Token] = []
        links = 0                                    # the depth inside link_open..link_close
        for child in token.children or []:
            if child.type in ("link_open", "link_close"):
                links += child.nesting
            if child.type == "text" and links == 0:
                children += _anchors(child, claims, found)
            elif child.type == "image" and child.attrGet("src") in figures:
                child.attrSet("src", figures[str(child.attrGet("src"))])
                children.append(child)
            elif child.type == "image":              # ruling 5: its alt (the text the renderer would give `alt`), escaped
                alt = parser.renderer.renderInlineAsText(child.children or [], parser.options, env)
                children.append(_token("text", "", 0, content=alt + FIGURE_UNAVAILABLE))
                unavailable += 1
            else:
                children.append(child)
        token.children = children
    return parser.renderer.render(tokens, parser.options, env), list(found), unavailable


def _esc(text: str) -> str:
    return html_lib.escape(text, quote=True)


def _source(source: TapSource) -> str:
    """Ruling 19: one source's line; a ref prints only when the platform checked what it points at."""
    if source.value is not None:
        return f"{_esc(source.ref)}: <code>{_esc(jcs(source.value).decode('utf-8'))}</code>"
    if source.quote is not None and source.sha256 is not None:
        return f"{_esc('evidence:' + source.sha256)}: not computed"
    return "source unresolved" if source.sha256 is None else "source not computed"


def _sources(verify: ReportVerify | None, anchors: Sequence[str]) -> str:
    """Rulings 4 and 19: the Sources block; never `TapClaim.text` or `TapClaim.value`."""
    if verify is None:
        items = [f'<li id="claim-{_esc(cid)}">{_esc(cid)}</li>\n' for cid in anchors]
    else:
        items = []
        for claim in verify.claims:
            lines = "".join(f"<li>{_source(s)}</li>\n" for s in claim.sources)
            nested = f"\n<ul>\n{lines}</ul>\n" if lines else ""
            items.append(f'<li id="claim-{_esc(claim.id)}">{_esc(claim.id)}{nested}</li>\n')
    return f"<h2>Sources</h2>\n<ol>\n{''.join(items)}</ol>\n" if items else ""


def _notes(banners: Sequence[str]) -> str:
    """Ruling 4: the banner block, one `li` per code in the given order."""
    items = "".join(f"<li>{_esc(banner)}</li>\n" for banner in banners)
    return f"<h2>Notes</h2>\n<ul>\n{items}</ul>\n" if items else ""


def sanitize(html: str, *, figures: Collection[str]) -> str:
    """8.3's sanitiser for a body fragment (the module docstring states the filter)."""
    paths = frozenset(figures)

    def keep(tag: str, attribute: str, value: str) -> str | None:
        if attribute == "src":
            return value if tag == "img" and value in paths else None
        if attribute == "href":
            return value if tag == "a" and (CLAIM_HREF.fullmatch(value) is not None or value in paths) else None
        return value

    return nh3.clean(html, tags=set(ALLOWED_TAGS), attributes={tag: set(names) for tag, names in ALLOWED_ATTRIBUTES.items()},
                     url_schemes=set(), strip_comments=True, link_rel=None, attribute_filter=keep)


def to_html(markdown: str, *, verify: ReportVerify | None, figures: Mapping[str, str], banners: Sequence[str]) -> bytes:
    """The report as a full HTML document, UTF-8 (the module docstring states the steps)."""
    claims = None if verify is None else frozenset(claim.id for claim in verify.claims)
    body, anchors, _ = _prepare(markdown, claims, figures)
    fragment = sanitize(body + _sources(verify, anchors) + _notes(banners), figures=figures.values())
    return (WRAPPER[0] + fragment + WRAPPER[1]).encode("utf-8")


def unavailable_figures(markdown: str, *, figures: Mapping[str, str]) -> int:
    """Ruling 5: how many images `to_html` renders `[figure unavailable]` for this text and mapping."""
    return _prepare(markdown, None, figures)[2]


def visible_text(html: bytes) -> str:
    """Ruling 25: the HTML's text with every tag stripped, then each `img`'s `alt` on its own line, each decoded once."""
    text = html.decode("utf-8")
    alts: list[str] = []

    def collect(tag: str, attribute: str, value: str) -> str | None:     # nh3 hands the filter every attribute of every
        if tag == "img" and attribute == "alt":                          # element, its value decoded: no second unescape
            alts.append(value)
        return None

    nh3.clean(text, tags={"img"}, attributes={"img": {"alt"}, "*": set()}, link_rel=None, attribute_filter=collect)
    return "\n".join([html_lib.unescape(nh3.clean(text, tags=set())), *alts])


def _walk(tokens: Sequence[Token]) -> Iterator[Token]:
    for token in tokens:
        yield token
        yield from _walk(token.children or [])


def markup_text(markdown: str) -> str:
    """Ruling 25: the attribute values, fence info strings and definition targets and titles of the text's parse."""
    env: dict[str, Any] = {}
    lines: list[str] = []
    for token in _walk(report_parser().parse(markdown, env)):
        lines += [str(value) for value in token.attrs.values()]
        if token.type == "fence" and token.info:
            lines.append(unescapeAll(token.info).strip())                # as markdown_it/renderer.py's fence rule decodes it
    for entry in [*env.get("references", {}).values(), *env.get("duplicate_refs", [])]:
        lines += [str(entry[key]) for key in ("href", "title") if entry.get(key)]
    return "\n".join(lines)
