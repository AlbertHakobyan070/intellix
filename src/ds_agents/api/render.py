"""Markdown to HTML for the console (docs/contracts/M7.md section 1.4: HTML reaches the DOM only from this module; M7-1).

Ported from ARGUS `webapp/render.py` at 44f7076, keeping its tests' intent, with `markdown-it-py` and `nh3` in place of
python-markdown and ARGUS's own sanitiser (section 13: M7-1 adds no dependency).

Contract:
- `render_markdown(text)` is pure: the same text gives the same HTML. The text is content an agent or a fetched source
  wrote, so it is parsed as Markdown with raw HTML off (the lead's round 4 ruling 1; M5-5's renderer does the same and
  M5-2 counts raw HTML in a report as not allowed): a tag, a comment, a declaration, a doctype, `<script>`, `<template>`,
  `<svg>` and the rest are text, escaped and visible, and take nothing that follows them. Markup comes from Markdown only.
- The output holds only `ALLOWED_TAGS` with `ALLOWED_ATTRS`: nh3 is the last gate over markdown-it's own output. A link
  keeps its `href` only when it starts with `http:`, `https:`, `mailto:` or `#` (a relative target loses it) and gets
  `rel="noopener noreferrer"`; all text is escaped; no tag keeps a generic attribute (a fence's language class, a table's
  alignment style) and no text reaches an attribute but `href`. The page's CSP (no inline script, `server.CSP`) is the
  backstop.
- An image is its alt text, escaped (`img` is not allowed, and its caption must not go with it), then its destination
  as text; a `[n]` in the alt stays plain text.
- Markdown's own syntax hides no word (M7-1b): a fence's info string, whole and as written, is text above its block
  (`<p><code>INFO</code></p>`); reference definitions are off, so a definition line and a reference-style link are text
  and a `[n]` beside them a cite.
- A destination never hides words (M7-1b round 2): a link is its text, then ` (DEST)` inside the anchor, unless its text
  equals DEST (`[x](x)`) or it is an autolink; an image is its alt, then ` (DEST)`; an empty destination adds nothing.
  DEST is the token's href percent-decoded by markdown-it's own `mdurl.decode` (`%` and the reserved characters
  `;/?:@&=+$,#` stay encoded), escaped, and nothing else is decoded (round 3's ruling 3): the host is shown as the href
  holds it, never recoded, so a punycode label reads as written and a host written in another script as its punycode,
  where the link goes; a bidirectional control (U+200E, U+200F, U+202A to U+202E, U+2066 to U+2069) stays
  percent-encoded. This holds whether or not the sanitiser keeps the `href`, and for a link with no text. A title follows
  as ` (TITLE)`. Neither is ever a cite, and neither brings the marker.
- A URL whose host markdown-it's URL parser (mdurl) would drop, one over 255 characters, is kept as written (round 3's
  ruling 2): its href is the URL encoded (`mdurl.encode`). Every other URL's href is markdown-it's own `normalizeLink`.
  An autolink's text is the DEST of its href (the lead's ruling after round 3), so a punycode host and a bidirectional
  control read there exactly as in a link's DEST.
- An ordered list keeps only its start number (CommonMark; round 3's ruling 4): an item's own number is markup, as a
  bullet is, and is not shown.
- Two losses are markdown-it's own and are named, not repaired: the output ends with `REMOVED_MARKER` (fail closed) when a
  table's body row has more cells than its header, counted by markdown-it's own splitter (GFM drops the cells past the
  header's count), and when block nesting reaches markdown-it's `maxNesting` with a line left in the range (the block
  parser skips the range to its end and makes no token of it; a list item's range runs to the document's end). At the
  inline nesting limit markdown-it makes no more markup and keeps every character as text: no marker.
- Every `[n]` (one to four ASCII digits) in a Markdown text node, never in code or an attribute, becomes
  `<span class="cite" data-n="n">[n]</span>`. No other span is ever made, so a cite span comes only from here.
- Nothing is lost silently. markdown-it's output holds nothing the sanitiser drops but an attribute; as the defence in
  depth an end mark is planted after every inline, info string, fence and code block and at the document's end, and
  should any of them not come back from the sanitiser the output ends with `REMOVED_MARKER` (the dropped text itself is
  never emitted).
- The marks that carry a citation and the ends through the sanitiser hold a random value made for the call, so the text
  cannot spell them: not as characters and not as a character reference (`&#xE002;`) that markdown-it decodes after the
  text was read. The output itself holds no trace of that value.
"""
from __future__ import annotations

import re
import secrets
from collections.abc import Callable

import mdurl
import nh3
from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml, mdTrim
from markdown_it.renderer import RendererHTML
from markdown_it.rules_block.state_block import StateBlock
from markdown_it.rules_block.table import escapedSplit, getLine, table
from markdown_it.token import Token

__all__ = ["ALLOWED_ATTRS", "ALLOWED_TAGS", "REMOVED_MARKER", "render_markdown"]

ALLOWED_TAGS = frozenset({
    "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "pre", "code",
    "em", "strong", "b", "i", "del", "s", "sup", "sub", "a", "table", "thead", "tbody", "tr", "th", "td", "span"})
ALLOWED_ATTRS: dict[str, frozenset[str]] = {"a": frozenset({"href"}), "ol": frozenset({"start"})}
REMOVED_MARKER = "<p>[content removed by the sanitiser]</p>"

_SAFE_HREF = re.compile(r"(?:https?:|mailto:|#)", re.IGNORECASE)
_INVISIBLE = re.compile(r"[\x00-\x20\x7f]+")      # browsers ignore these inside a URL scheme
_CITE = re.compile(r"\[([0-9]{1,4})\]")           # ASCII digits: `\d` would take another script's
# Private-use characters, removed from the text first and from the output last. A citation found in a text token is
# marked before the sanitiser and turned into its span after it; the end mark tells whether the document's end survived.
# Each mark also holds the call's random value (see the contract), since a reference can still bring these characters.
_OPEN, _CLOSE, _END = "", "", ""
_PRIVATE = re.compile(f"[{_OPEN}{_CLOSE}{_END}]")

_MD = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])   # raw HTML is text (ruling 1)
_MD.validateLink = lambda url: True               # every link is made: the sanitiser below judges its target
_MD.disable("reference")                          # a definition line is text: it hid itself and its title's lines
_MD.add_render_rule("image", lambda self, tokens, idx, options, env: escapeHtml(    # the alt text alone (ruling 2)
    self.renderInlineAsText(tokens[idx].children, options, env)))


def _as_written(normalize: Callable[[str], str], written: Callable[[str], str]) -> Callable[[str], str]:
    """markdown-it's own normalisation of a URL, unless mdurl's parser emptied its host (one over 255 characters), which
    `mdurl.format` then leaves out: that URL is kept as written."""
    def normalized(url: str) -> str:
        parsed = mdurl.parse(url, slashes_denote_host=True)
        return written(url) if parsed.hostname == "" and mdurl.format(parsed) != url.strip() else normalize(url)
    return normalized


_MD.normalizeLink = _as_written(_MD.normalizeLink, mdurl.encode)                 # an href: as written, encoded
_MD.normalizeLinkText = lambda url: _dest(_MD.normalizeLink(url))   # an autolink's text: the DEST of its href
_BIDI = re.compile("[\u200e\u200f\u202a-\u202e\u2066-\u2069]")     # bidirectional controls: they would reorder what is shown


def _dest(href: str) -> str:
    """A destination as text: the href percent-decoded as markdown-it decodes a link's text (`%` and the reserved
    characters kept), its host as the href holds it; a bidirectional control stays percent-encoded."""
    return _BIDI.sub(lambda m: mdurl.encode(m.group()), mdurl.decode(href, mdurl.DECODE_DEFAULT_CHARS + "%"))


def _fence(self: RendererHTML, tokens: list[Token], idx: int, options: object, env: dict) -> str:
    """A fence with its info string above it: markdown-it keeps of it only a class, which the sanitiser drops."""
    info = mdTrim(tokens[idx].info)
    shown = f"<p><code>{escapeHtml(info)}</code>{env['end']}</p>\n" if info else ""
    return shown + RendererHTML.fence(self, tokens, idx, options, env)


def _table(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """markdown-it's table rule, then its own split of each row made: it drops a row's cells past the header's count."""
    first = len(state.tokens)
    if not table(state, start, end, silent):
        return False
    rows = [token for token in state.tokens[first:] if token.type == "tr_open"]
    width = sum(token.type == "th_open" for token in state.tokens[first:])
    for row in rows:                                  # none when `silent`; the header's own row has `width` cells
        cells = escapedSplit(mdTrim(getLine(state, row.map[0])))
        if len(cells) - (cells[0] == "") - (len(cells) > 1 and cells[-1] == "") > width:
            state.env["overflow"] = True
    return True


_tokenize = _MD.block.tokenize


def _nested(state: StateBlock, start: int, end: int) -> None:
    """markdown-it's block pass. At `maxNesting` it skips the range to its end: a range with a line left is `overflow`."""
    line = state.skipEmptyLines(start)                # the pass's own first three tests, in its order
    if line < end and state.sCount[line] >= state.blkIndent and state.level >= state.md.options.maxNesting:
        state.env["overflow"] = True
    _tokenize(state, start, end)


_MD.block.tokenize = _nested                      # the quote and list rules, and `parse`, call it through the instance
_MD.add_render_rule("fence", _fence)
_MD.block.ruler.at("table", _table, {"alt": ["paragraph", "reference"]})     # `at` resets `alt`: markdown-it's own, again


def _aside(words: str) -> Token:
    return Token("text", "", 0, content=f" ({words})", meta={"aside": True})     # plain text: never a cite


def _asides(children: list[Token]) -> list[Token]:
    """The children with each link's and image's destination, then its title, in the text, each in parentheses."""
    out: list[Token] = []
    links: list[tuple[int, str, str]] = []            # where the link's text starts, its DEST ("": not shown), its title
    for child in children:
        if child.type == "text_special":              # an entity or an escape: markdown-it's text_join makes it text
            child.type = "text"                       # one alt deep only, and renderInlineAsText skips it
        if child.type == "link_open":
            dest = "" if child.markup == "autolink" else _dest(str(child.attrs.get("href", "")))
            links.append((len(out), dest, str(child.attrs.pop("title", ""))))
        elif child.type == "link_close":
            first, dest, title = links.pop()
            if dest and dest != _MD.renderer.renderInlineAsText(out[first:], _MD.options, {}):
                out.append(_aside(dest))
            if title:
                out.append(_aside(title))
        elif child.type == "image":
            child.children = _asides(child.children or [])        # an alt may hold a link or an image of its own
            for words in (_dest(str(child.attrs.get("src", ""))), str(child.attrs.pop("title", ""))):
                if words:
                    child.children.append(_aside(words))
        out.append(child)
    return out


def _attribute(tag: str, name: str, value: str) -> str | None:
    if name == "href" and not _SAFE_HREF.match(_INVISIBLE.sub("", value)):
        return None                               # a relative target too: the console's routes are fragments
    return value


def render_markdown(text: str) -> str:
    nonce = secrets.token_hex(8)                  # this call's marks: nothing the text holds or decodes to can spell them
    opened, end = f"{_OPEN}{nonce}{_OPEN}", f"{_END}{nonce}{_END}"
    marked = re.compile(f"{opened}([0-9]+){_CLOSE}")
    env: dict = {"end": end}                      # `_fence` reads the mark; `_table` and `_nested` write `overflow`
    tokens = _MD.parse(_PRIVATE.sub("", text), env)
    planted = 1                                   # the end marks: one after each piece of content, one at the end
    for token in tokens:
        if token.type == "inline":
            token.children = _asides(token.children)          # first: a link's text is compared as it was written
            for child in token.children:           # never `code_inline`, a fence, an image's alt, an aside or an attribute
                if child.type == "text" and not child.meta.get("aside"):
                    child.content = _CITE.sub(lambda m: f"{opened}{m.group(1)}{_CLOSE}", child.content)
            token.children.append(Token("text", "", 0, content=end))
            planted += 1
        elif token.type in ("fence", "code_block"):
            token.content += end
            planted += 1 + bool(mdTrim(token.info))  # a fence's info string has its own
    raw = _MD.renderer.render(tokens, _MD.options, env)
    # `"*": set()`: nh3 would otherwise keep its own generic attributes (`title`, `lang`) on every tag
    options = dict(tags=set(ALLOWED_TAGS), attributes={"*": set()} | {tag: set(names) for tag, names in ALLOWED_ATTRS.items()},
                   clean_content_tags={"script", "style"}, url_schemes={"http", "https", "mailto"},
                   link_rel="noopener noreferrer", attribute_filter=_attribute)
    clean = nh3.clean(raw + end, **options)
    # the defence in depth: a mark, and so text, did not come back; or markdown-it itself dropped cells or nested lines
    dropped = clean.count(end) != planted or env.get("overflow", False)
    clean = clean.replace(end, "")
    clean = _PRIVATE.sub("", marked.sub(r'<span class="cite" data-n="\1">[\1]</span>', clean))
    return clean + REMOVED_MARKER if dropped else clean
