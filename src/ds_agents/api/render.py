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
  alignment style). The page's CSP (no inline script, `server.CSP`) is the backstop.
- An image is its alt text, escaped (`img` is not allowed, and its caption must not go with it); its target and title go,
  and a `[n]` in the alt stays plain text.
- Every `[n]` (one to four ASCII digits) in a Markdown text node, never in code or an attribute, becomes
  `<span class="cite" data-n="n">[n]</span>`. No other span is ever made, so a cite span comes only from here.
- Nothing is lost silently. markdown-it's output holds nothing the sanitiser drops but an attribute; as the defence in
  depth an end mark is planted after every inline, fence and code block and at the document's end, and should any of them
  not come back from the sanitiser the output ends with `REMOVED_MARKER` (the dropped text itself is never emitted).
- The marks that carry a citation and the ends through the sanitiser hold a random value made for the call, so the text
  cannot spell them: not as characters and not as a character reference (`&#xE002;`) that markdown-it decodes after the
  text was read. The output itself holds no trace of that value.
"""
from __future__ import annotations

import re
import secrets

import nh3
from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml
from markdown_it.token import Token

__all__ = ["ALLOWED_ATTRS", "ALLOWED_TAGS", "REMOVED_MARKER", "render_markdown"]

ALLOWED_TAGS = frozenset({
    "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "pre", "code",
    "em", "strong", "b", "i", "del", "s", "sup", "sub", "a", "table", "thead", "tbody", "tr", "th", "td", "span"})
ALLOWED_ATTRS: dict[str, frozenset[str]] = {"a": frozenset({"href", "title"}), "ol": frozenset({"start"})}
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
_MD.add_render_rule("image", lambda self, tokens, idx, options, env: escapeHtml(    # the alt text alone (ruling 2)
    self.renderInlineAsText(tokens[idx].children, options, env)))


def _attribute(tag: str, name: str, value: str) -> str | None:
    if name == "href" and not _SAFE_HREF.match(_INVISIBLE.sub("", value)):
        return None                               # a relative target too: the console's routes are fragments
    return value


def render_markdown(text: str) -> str:
    nonce = secrets.token_hex(8)                  # this call's marks: nothing the text holds or decodes to can spell them
    opened, end = f"{_OPEN}{nonce}{_OPEN}", f"{_END}{nonce}{_END}"
    marked = re.compile(f"{opened}([0-9]+){_CLOSE}")
    tokens = _MD.parse(_PRIVATE.sub("", text))
    planted = 1                                   # the end marks: one after each piece of content, one at the end
    for token in tokens:
        if token.type == "inline":
            token.children.append(Token("text", "", 0, content=end))
            planted += 1
        elif token.type in ("fence", "code_block"):
            token.content += end
            planted += 1
        for child in token.children or ():
            if child.type == "text":               # never `code_inline`, a fence, an image's alt or an attribute
                child.content = _CITE.sub(lambda m: f"{opened}{m.group(1)}{_CLOSE}", child.content)
    raw = _MD.renderer.render(tokens, _MD.options, {})
    # `"*": set()`: nh3 would otherwise keep its own generic attributes (`title`, `lang`) on every tag
    options = dict(tags=set(ALLOWED_TAGS), attributes={"*": set()} | {tag: set(names) for tag, names in ALLOWED_ATTRS.items()},
                   clean_content_tags={"script", "style"}, url_schemes={"http", "https", "mailto"},
                   link_rel="noopener noreferrer", attribute_filter=_attribute)
    clean = nh3.clean(raw + end, **options)
    dropped = clean.count(end) != planted         # the defence in depth: a mark, and so text, did not come back
    clean = clean.replace(end, "")
    clean = _PRIVATE.sub("", marked.sub(r'<span class="cite" data-n="\1">[\1]</span>', clean))
    return clean + REMOVED_MARKER if dropped else clean
