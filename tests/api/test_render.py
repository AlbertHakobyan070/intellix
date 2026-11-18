"""Markdown to HTML for the console (docs/contracts/M7.md sections 1.4 and 13, M7-1: `api/render.py`).

ARGUS's render tests are ported (tests/test_webapp_render.py at 44f7076): hostile Markdown is harmless, every tag and
attribute of the output is on the allow-list, `[n]` is wrapped as a cite span in text only (never in code or an attribute),
the output stays well formed, and nothing is lost silently. Since the lead's round 4 ruling 1 the renderer parses with raw
HTML off, so ARGUS's raw tags are asserted as escaped, visible text where ARGUS asserted them kept or dropped. ARGUS's two
node probes of `run.js` are not ported: that screen is M7-5a's. Its CSP tests are in tests/api/test_server.py."""
from __future__ import annotations

import html
import itertools
import re

import nh3
import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st
from markdown_it import MarkdownIt

from ds_agents.api import render

HOSTILE = """\
# Title <img src=x onerror="alert(1)">

Plain claim [1] and another [12].

<script>alert("pwned")</script>

<div onclick="steal()">raw <b onmouseover="x()">html</b> block</div>

[click](javascript:alert(1)) · [spaced](  JaVaScRiPt:alert(2)) · [entity](&#106;avascript:alert(3))
[tab](java\tscript:alert(4)) · [data](data:text/html;base64,PHNjcmlwdD4=) · [ok](https://example.com/a?b=1&c=2)

<a href="vbscript:msgbox(1)">vb</a> <a href="https://good.example" onclick="bad()" target="_top">good</a>

<iframe src="https://evil.example"></iframe><svg onload="alert(5)"><script>alert(6)</script></svg>

<style>body{display:none}</style><form action="https://evil.example"><input name=x></form>

`inline [3] code` and

```python
x = "[4]"  # <script>alert(7)</script>
```

| a | b |
|---|---|
| [5] | <span style="color:red" onclick="z()">cell</span> |
"""
PRIVATE = "[-]|[0-9a-f]{16}"               # the renderer's marks and a call's random value: never in an output


def tags(out: str) -> str:
    """The output's markup alone: the sanitiser escapes `<` and `>` everywhere else, in text and in a value."""
    return " ".join(re.findall(r"<[^>]*>", out))


def visible(out: str) -> str:
    """The text a reader sees: the output without its tags, unescaped."""
    return html.unescape(nh3.clean(out, tags=set()))


def allowlisted(out: str) -> set[str]:
    """The tags of the output, each on the allow-list with only its allowed attributes (and the renderer's own two)."""
    seen = set()
    for tag, attrs in re.findall(r"<([^\s/>]*)([^>]*)>", out.replace("</", "<")):
        assert tag in render.ALLOWED_TAGS, tag
        seen.add(tag)
        names = set(re.findall(r'\s([a-z-]+)="[^"]*"', attrs))
        assert re.sub(r'\s[a-z-]+="[^"]*"', "", attrs) == "", (tag, attrs)
        own = {"a": {"rel"}, "span": {"class", "data-n"}}.get(tag, set())
        assert names <= render.ALLOWED_ATTRS.get(tag, frozenset()) | own, (tag, attrs)
        assert tag != "span" or not attrs or re.fullmatch(r' class="cite" data-n="[0-9]{1,4}"', attrs), attrs
    return seen


def test_hostile_markdown_is_sanitised():
    out = render.render_markdown(HOSTILE)
    for bad in ("<script", "<iframe", "<svg", "<style", "<form", "<input", "<img", "<div"):
        assert bad not in out.lower(), bad
    # Round 4's ruling 1 (raw HTML is off): a handler or a hostile target is escaped text, never part of a tag. ARGUS
    # asserted these words absent from the whole output, when a raw tag was parsed and its handler dropped.
    for bad in ("onerror", "onclick", "onmouseover", "onload", "vbscript:", "style=", "target="):
        assert bad not in tags(out).lower() and bad in visible(out).lower(), bad
    # a Markdown link's unsafe target: no `href`, and (round 2's ruling 2) its words are text after the link's text
    assert "javascript" not in tags(out).lower() and "data:text" not in tags(out)
    assert "click (javascript:alert(1))" in visible(out) and "data (data:text/html;base64,PHNjcmlwdD4=)" in visible(out)
    shown = visible(out)
    assert '<script>alert("pwned")</script>' in shown and "<style>body{display:none}</style>" in shown   # shown, not run
    assert "&lt;script&gt;alert(" in out and "<script>alert(6)</script></svg>" in shown
    # no link keeps a target that is not http(s), mailto or a fragment, however its scheme is spelt
    assert re.findall(r'href="([^"]*)"', tags(out)) == ["https://example.com/a?b=1&amp;c=2"]
    # what survives: structure, safe links (with rel), escaped code, tables
    assert "<h1>" in out and "<table>" in out and "<td>" in out
    assert ' rel="noopener noreferrer">ok (https://example.com/a?b=1&amp;c=2)</a>' in out
    assert ">click (" in out and ">spaced (" in out and ">entity (" in out and ">data (" in out           # text stays
    # Round 4's ruling 1: ARGUS expected the raw `<b>` kept here (`"raw <b>html</b> block" in out`) and the two raw
    # anchors made links (`>vb</a>`, good.example with rel). Raw HTML is now escaped text: all its words are visible.
    assert 'raw <b onmouseover="x()">html</b> block' in shown and "raw &lt;b onmouseover=" in out
    assert '<a href="vbscript:msgbox(1)">vb</a> <a href="https://good.example" onclick="bad()" target="_top">good</a>' in shown
    assert "&lt;script&gt;alert(7)&lt;/script&gt;" in out                # code shows the text, escaped
    assert not out.endswith(render.REMOVED_MARKER)


def test_every_tag_and_attribute_in_the_output_is_allowlisted():
    seen = allowlisted(render.render_markdown(HOSTILE))
    assert {"h1", "p", "a", "code", "pre", "table", "span"} <= seen      # ARGUS's raw `b` is text now (round 4's ruling 1)


def test_citations_are_wrapped_in_text_nodes_only():
    out = render.render_markdown(HOSTILE)
    assert '<span class="cite" data-n="1">[1]</span>' in out
    assert '<span class="cite" data-n="12">[12]</span>' in out
    assert '<td><span class="cite" data-n="5">[5]</span></td>' in out    # a table cell is text
    assert "<code>inline [3] code</code>" in out                         # never inside code
    assert 'x = "[4]"' in out and 'data-n="4"' not in out                # nor in a fenced block


def test_cite_wrapping_never_reaches_into_attributes():
    out = render.render_markdown("See [the doc](https://x.example/[2]) and [7].")
    assert 'href="https://x.example/%5B2%5D"' in out or 'href="https://x.example/[2]"' in out
    assert 'data-n="2"' not in out and 'data-n="7"' in out and "the doc (https://x.example/[2])</a>" in out
    out = render.render_markdown('[l](https://x.example/a "t [3]") tail')          # a title is text, and no Markdown node
    assert out == '<p><a href="https://x.example/a" rel="noopener noreferrer">l (https://x.example/a) (t [3])</a> tail</p>\n'


def test_a_cite_span_comes_only_from_the_renderer():
    """A span the text brings is text, and the private marks the renderer uses cannot be forged from the text."""
    out = render.render_markdown('<span class="cite" data-n="9">x</span> 8 [3] **[4]**')
    assert 'data-n="9"' not in tags(out) and 'data-n="8"' not in out and not re.search(PRIVATE, out)
    assert '<span class="cite" data-n="9">x</span> 8 ' in visible(out)
    assert out.count("<span") == 2 and 'data-n="3"' in out and '<strong><span class="cite" data-n="4">[4]</span></strong>' in out


LOSSY = {        # what a sanitiser that loses text would do to markdown-it's output
    "a text node": lambda raw: re.sub(r"the caveat[^<]*", "", raw),
    "the rest": lambda raw: raw[:raw.index("the caveat")],
    "the end": lambda raw: raw[:raw.rindex("\n") + 1],
    "a fence": lambda raw: re.sub(r"<pre><code>fenced[^<]*</code></pre>", "", raw),
    "a code block": lambda raw: re.sub(r"<pre><code>indented[^<]*</code></pre>", "", raw),
}


@pytest.mark.parametrize("mark", ["&#xE002;", "&#57346;", "&#XE002;", "&#x0e002;", "&#xE002", "&#xE002;&#xE002;",
                                  "<i>&#xE002;&#xE002;&#xE002;</i>", "", "&#xE002;",
                                  "<div>a &#57346; b</div>", "<b title='&#xE002;'>x</b>", "[t](https://x.example/&#xE002;)"])
@pytest.mark.parametrize("loss", LOSSY)
def test_text_a_sanitiser_drops_ends_with_the_marker_and_the_text_cannot_hide_it(mark, loss, monkeypatch):
    """The defence in depth (round 4's ruling 1): markdown-it's own output holds nothing nh3 drops, so the loss is a
    monkeypatched nh3's. The end mark is not one the text can spell, as a character or as a reference markdown-it
    decodes; one is planted after every piece of content and one at the document's end."""
    text = f"intro {mark} text\n\n```\nfenced\n```\n\n    indented\n\nthe caveat [3]"
    honest = render.render_markdown(text)
    assert "the caveat" in honest and "fenced" in honest and "indented" in honest
    assert not honest.endswith(render.REMOVED_MARKER) and not re.search(PRIVATE, honest)
    clean = nh3.clean
    monkeypatch.setattr(render.nh3, "clean", lambda raw, **options: clean(LOSSY[loss](raw), **options))
    out = render.render_markdown(text)
    assert "intro" in out and out.endswith(render.REMOVED_MARKER)
    assert render.REMOVED_MARKER == "<p>[content removed by the sanitiser]</p>"
    assert ("caveat" in out) == (loss in ("the end", "a fence", "a code block")) and not re.search(PRIVATE, out)


@pytest.mark.parametrize("text", ["see &#xE000;99999999&#xE001; here", "see &#xE000;&#xE000;7&#xE001; here",
                                  "<div>&#xE000;&#xE000;7&#xE001;</div>", "<div>&#xE000;7&#xE001;</div>", "x &#57344;7&#57345; y",
                                  "7", "[t](https://x.example/ '&#xE000;7&#xE001;')", "y [١] z [７]"])
def test_a_character_reference_or_another_scripts_digit_cannot_forge_a_cite_span(text):
    out = render.render_markdown(text)
    assert out == render.render_markdown(text) and not re.search(PRIVATE, out)   # pure: no trace of the call's value
    assert 'class="cite"' not in out and "data-n" not in out


def test_entities_and_unclosed_tags_stay_well_formed():
    out = render.render_markdown("a < b & c > d <b>bold <i>both **strong *em")
    assert out == "<p>a &lt; b &amp; c &gt; d &lt;b&gt;bold &lt;i&gt;both **strong *em</p>\n"   # ARGUS: balanced; here, text
    out = render.render_markdown("**bold *both* and\n\n- item <b>x")
    assert out == "<p>**bold <em>both</em> and</p>\n<ul>\n<li>item &lt;b&gt;x</li>\n</ul>\n"


@pytest.mark.parametrize("hostile", ["Intro text.\n\n<style>unclosed <p>all gone?\n\nMore [1].",
                                     "Intro text.\n\n<script>alert(1)\n\n## Later\n\nMore [1].",
                                     "Intro text.\n\nan inline <SCRIPT >alert(1)\n\nMore [1]."])
def test_an_unclosed_script_or_style_cannot_blank_the_report(hostile):
    """ARGUS dropped what follows the tag and said so; with raw HTML off (round 4's ruling 1) the tag is text and
    nothing follows it into the sanitiser, so the report is whole and there is no marker."""
    out = render.render_markdown(hostile)
    assert "Intro text." in out and not out.endswith(render.REMOVED_MARKER) and allowlisted(out) <= {"p", "h2", "span"}
    assert 'More <span class="cite" data-n="1">[1]</span>.' in out
    assert re.search(r"<style>unclosed <p>all gone\?|<script>alert\(1\)|<SCRIPT >alert\(1\)", visible(out))


def test_no_marker_when_nothing_is_left_open():
    assert "content removed" not in render.render_markdown("<script>x</script>ok")
    assert "content removed" not in render.render_markdown("`<script>` in code and\n\n```\n<style>\n```\n\nafter")
    assert "after" in render.render_markdown("`<script>` in code and\n\n```\n<style>\n```\n\nafter")


def test_the_same_text_gives_the_same_html_and_plain_text_is_a_paragraph():
    assert render.render_markdown("plain *text*") == render.render_markdown("plain *text*") == "<p>plain <em>text</em></p>\n"
    assert render.render_markdown("") == ""


def test_only_markdown_it_with_its_mdurl_and_nh3_are_imported_beyond_the_standard_library():
    """Section 13: M7-1 adds no dependency. mdurl is markdown-it-py's own URL parser, its one runtime requirement (round 3's
    rulings 2 and 3 read a destination with it)."""
    import ast
    import importlib.metadata
    import sys
    from pathlib import Path

    tree = ast.parse(Path(render.__file__).read_text(encoding="utf-8"))
    roots = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    roots |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert roots - set(sys.stdlib_module_names) == {"markdown_it", "mdurl", "nh3"}
    assert [r for r in importlib.metadata.requires("markdown-it-py") or [] if ";" not in r] == ["mdurl~=0.1"]


def test_raw_html_is_off_in_the_parser():
    """Round 4's ruling 1, pinned at its switch: no raw HTML token is ever made."""
    assert render._MD.options["html"] is False
    kinds = {t.type for top in render._MD.parse("a <b>x</b>\n\n<div>\n\n<!-- c -->") for t in [top, *(top.children or ())]}
    assert not kinds & {"html_block", "html_inline"}


def test_a_link_keeps_only_an_http_mailto_or_fragment_target():
    out = render.render_markdown("[a](/api/me) [b](page.html) [c](#/run/r1) [d](mailto:x@example.invalid) [e](HTTP://x.example) "
                                 "[f](//evil.example/x) [g](ftp://x.example/f) [h](tel:123)")
    assert re.findall(r'href="([^"]*)"', out) == ["#/run/r1", "mailto:x@example.invalid", "HTTP://x.example"]
    assert out.count('rel="noopener noreferrer"') == 8 and all(f">{c} (" in out for c in "abcdefgh")
    for dest in ("/api/me", "page.html", "#/run/r1", "mailto:x@example.invalid", "HTTP://x.example", "//evil.example/x",
                 "ftp://x.example/f", "tel:123"):
        assert f" ({dest})</a>" in out, dest                                      # kept or not, the destination is text


def test_a_cite_is_one_to_four_ascii_digits_exactly():
    assert render.render_markdown("y [١] z [７]") == "<p>y [١] z [７]</p>\n"
    assert "data-n" not in render.render_markdown("x [12345]")
    assert render.render_markdown("x [1234]") == '<p>x <span class="cite" data-n="1234">[1234]</span></p>\n'


_SPAN = "\n\nCAVEAT one [3]\n\nHONEST-TWO text\n\n"
SWALLOW = {      # rounds 1 to 3: each made the sanitiser take honest text, when raw HTML was parsed. Now each is whole.
    "link": 'intro\n\n<div title="\n\nIMPORTANT CAVEAT: not significant [3]\n\nsee [the doc](https://x.example/a) tail text',
    "fence": 'intro\n\n<div title="\n\nIMPORTANT CAVEAT [3]\n\n```python\nx = 1\n```\n\ntail text',
    "ol": 'intro\n\n<div title="\n\nIMPORTANT CAVEAT [3]\n\n2. two\n3. three\n\ntail text',
    "apostrophe": "intro\n\n<div title='\n\nIMPORTANT CAVEAT it's [3]\n\ntail text",
    "eof": 'intro\n\n<div title="\n\nIMPORTANT CAVEAT [3]\n\ntail text',
    "ol-start": 'intro\n\n<ol start="\n\na > b CAVEAT [3] c\n\nsee [d](https://x.example/a) tail',
    "ol-start-cite": '<ol start="\n\nx [3] y\n\n[l](https://x.example/a) tail',
    "p-title": 'intro\n\n<p title="\n\nCAVEAT [3]\n\n[d](https://x.example/a) tail',
    "comment": "intro\n\n<!--\n\nCAVEAT [3]\n\na --> b tail",
    "comment-inline": "intro <!-- CAVEAT [3] --> tail",
    "bogus-comment": "intro\n\n<!CAVEAT [3]>\n\ntail",
    "svg": "intro <svg> y [CAVEAT](https://x.example/) z",
    "math": "intro <math> y [CAVEAT](https://x.example/) z",
    "svg-block": "intro\n\n<SVG\nwidth=1><title>\n\nCAVEAT [3]\n\ntail",
    "pre-bare": "intro\n\n<pre" + _SPAN + "> a quote",
    "pre-dq": 'intro\n\n<pre title="' + _SPAN + 'he said "x" > y',
    "pre-sq": "intro\n\n<pre title='" + _SPAN + "it's > y",
    "textarea-bare": "intro\n\n<textarea" + _SPAN + "> a quote",
    "doctype-bare": "intro\n\n<!DOCTYPE" + _SPAN + "> a quote",
    "doctype-inline": "intro <!DOCTYPE x\nCAVEAT [3] > tail",
    "div-same-block": "intro\n\n<div\nCAVEAT when x > 3 holds",
    "inline-tag-softbreak": "intro <div\nCAVEAT result holds when x > 3",
    "inline-sq-softbreak": "intro <span title='\nCAVEAT it'> tail",
    "doctype-gt": "intro\n\n<!DOCTYPE\n\nCAVEAT [3]\n\na > b tail",
    "doctype-quote": "intro\n\n<!doctype x\n\nCAVEAT [3]\n\n> quote\n\ntail",
    "doctype-one-line": "intro <!DOCTYPE x CAVEAT [3] > tail",
    "doctype-link": "intro\n\n<!DOCTYPE x\n\nCAVEAT [3]\n\nsee [d](https://x.example/a) tail",
    "doctype-arrow": "intro\n\n<!DOCTYPE x\n\n1. CAVEAT [3]\n2. b\n\nx -> y tail",
    "code-only": 'intro\n\n<div title="\n\n    CAVEAT code\n\n[d](https://x.example/) tail',
    "rawhtml-only": 'intro\n\n<div title="\n\n<p>CAVEAT</p>\n\n[d](https://x.example/) tail',
    "svg-upper": "intro <SVG> y [CAVEAT](https://x.example/) z",
    "svg-attr": "intro <svg width=1> y [CAVEAT](https://x.example/) z",
    "svg-newline": "intro <svg\nx=1> y [CAVEAT](https://x.example/) z",
    # round 3's rechecks: a raw tag on one line (R3A-NF-1, r3A/test_redteam_r3A.py), a closed template (R3B-NF-1, r3B/p2.py)
    "inline-bare": "The page title is <b and the effect holds only when n > 30 [3].",
    "inline-span": "Source quote: <span HONEST the effect holds only when n > 30 [3], see below.",
    "inline-sq": "intro <b title='HONEST we used the users' data with n = 30 and p > 0.05",
    "inline-dq": 'intro <span title="HONEST the 5" screen and n > 3',
    "block-div": "<div HONEST, the effect is not significant (p = 0.4) when n > 30 [3]",
    "block-pre": "<pre HONEST the model overfits; AUC drops to 0.61 on holdout > see table",
    "block-td": "<td HONEST caveat: leakage found, x -> y",
    "item": "- intro <b and the effect holds only when n > 30\n- next",
    "quote": "> intro <b and the effect holds only when n > 30",
    "heading": "# Result <b and the effect holds only when n > 30",
    "honest-br": "a<br />b",
    "honest-anchor": 'see <a href="https://x.example/">the source</a> here',
    "template": "intro <template>CAVEAT [3]</template> tail",
    "template-block": "intro\n\n<div><template>CAVEAT not significant [3]</template></div>\n\ntail",
    "template-cite": "Result holds [1]. <template>Caveat: not significant.</template> See [d](https://x.example/).",
    "template-upper": "intro <TEMPLATE>CAVEAT</TEMPLATE> tail",
    "template-attr": "intro <template shadowrootmode=open>CAVEAT</template> tail",
}


@pytest.mark.parametrize("name", SWALLOW)
def test_raw_html_is_shown_as_text_and_takes_nothing_with_it(name):
    """Section 1.4 and the guarantee that nothing degrades silently (round 4's rulings 1 and 3): every word of the text
    is visible, the raw tag included (escaped), every `[n]` outside code is a cite, there is no markup outside the
    allow-list and no marker."""
    text = SWALLOW[name]
    out = render.render_markdown(text)
    shown = visible(out)
    said = re.sub(r"\]\(https://[^)]*\)|```python|^[0-9]\. ", " ", text, flags=re.M)   # a target, a language, an item's number
    for word in re.findall(r"[^\s<>\[\]*#`|-]+", said):
        assert word in shown, word
    assert out.count("&lt;") == text.count("<") > 0                             # each raw `<` is text, escaped
    allowlisted(out)
    assert not out.endswith(render.REMOVED_MARKER) and "content removed" not in out and "title=" not in tags(out)
    assert out.count('class="cite"') == len(re.findall(r"\[[0-9]+\]", text))
    assert out == render.render_markdown(text) and not re.search(PRIVATE, out)


def test_an_image_is_its_alt_text():
    """Round 4's ruling 2 (R3A-NF-2): `img` is not allowed, so an image is its caption, escaped, with no marker."""
    r = render.render_markdown
    assert r("intro ![HONEST ROC curve, AUC 0.87 [3]](https://x.example/roc.png) tail") == (
        "<p>intro HONEST ROC curve, AUC 0.87 [3] (https://x.example/roc.png) tail</p>\n")
    assert r("![<b>x</b> & `y` *z*](art://p/a.png \"t\")") == "<p>&lt;b&gt;x&lt;/b&gt; &amp; y z (art://p/a.png) (t)</p>\n"
    assert r("[![shot](https://x.example/i.png)](https://x.example/)") == (
        '<p><a href="https://x.example/" rel="noopener noreferrer">shot (https://x.example/i.png) (https://x.example/)</a></p>\n')
    assert r("![]()") == "<p></p>\n" and "<img" not in r("![a](javascript:x) ![b](data:image/png;base64,AA)")


def test_no_tag_keeps_a_generic_attribute():
    """markdown-it's own: a fence's language class, a table's alignment style and a title go; ALLOWED_ATTRS stays."""
    out = render.render_markdown("```python\nx\n```\n\n| a | b |\n|:--|--:|\n| c | d |\n")
    assert "<pre><code>x\n</code></pre>" in out and "<th>a</th>" in out and "<td>d</td>" in out
    assert "class=" not in out and "style=" not in out and allowlisted(out) >= {"pre", "code", "table", "th", "td"}
    assert render.ALLOWED_ATTRS == {"a": frozenset({"href"}), "ol": frozenset({"start"})}
    assert "title" not in render.render_markdown('[l](https://x.example/ "t") ![i](https://x.example/i.png "t")')
    assert render.render_markdown("3. three\n4. four\n") == '<ol start="3">\n<li>three</li>\n<li>four</li>\n</ol>\n'


def test_an_honest_document_gets_no_marker():
    text = ("# Head [1]\n\nA *claim* [2] with `<svg>` and a [link](https://x.example/a \"t\"), a <b>raw</b> tag, 2 < 3 > 1,\n"
            "an ![image](https://x.example/i.png) and a hard  \nbreak.\n\n3. three\n4. four\n\n"
            "- a\n\n  ```python\n  x = '<math>'\n  ```\n\n"
            "> quote [3]\n\n| a | b |\n|---|---|\n| [4] | ~~s~~ |\n\n    indented <!-- code -->\n\n"
            "<div>\n\nin a block\n\n</div>\n\n---\n\n"
            "Sources: P(A | B) holds [5].\n\n[5]: https://doi.org/10.1000/xyz \"Smith 2020\"\n")
    out = render.render_markdown(text)
    assert "content removed" not in out and not re.search(PRIVATE, out)
    assert out.count('class="cite"') == 6 and '<ol start="3">' in out and "in a block" in out
    assert '<p><span class="cite" data-n="5">[5]</span>: https://doi.org/10.1000/xyz "Smith 2020"</p>' in html.unescape(out)
    assert ">link (https://x.example/a) (t)</a>" in out and "<p><code>python</code></p>\n<pre><code>x = " in out
    assert "&lt;svg&gt;" in out and "&lt;math&gt;" in out and "&lt;!-- code --&gt;" in out
    assert "a &lt;b&gt;raw&lt;/b&gt; tag, 2 &lt; 3 &gt; 1,\nan image (https://x.example/i.png) and a hard<br>\nbreak." in out
    assert "<p>&lt;div&gt;</p>" in out and "<s>s</s>" in out and "<hr>" in out
    assert allowlisted(out) >= {"h1", "em", "code", "a", "br", "ol", "ul", "li", "pre", "blockquote", "table", "s", "hr"}


# --- M7-1b: Markdown's own syntax hides no honest word without the marker (the lead's rulings 1 to 5) -----------------

def test_a_fences_info_string_is_shown_above_its_block():
    """M7-1b ruling 1 (R4A-NF-1): markdown-it keeps a fence's info string only as a class nh3 drops, so every word after
    an opener was lost. The whole info string is text above the block, escaped, and there is no marker."""
    r = render.render_markdown
    assert r("```python\nx = 1\n```\n") == "<p><code>python</code></p>\n<pre><code>x = 1\n</code></pre>\n"
    out = r("Quoted source:\n``` HONEST the effect is <b>not</b> significant [3] \nx = 1\n```")
    assert out == ("<p>Quoted source:</p>\n<p><code>HONEST the effect is &lt;b&gt;not&lt;/b&gt; significant [3]</code></p>\n"
                   "<pre><code>x = 1\n</code></pre>\n")
    assert r("~~~ HONEST `caveat` & leakage found\n~~~") == (
        "<p><code>HONEST `caveat` &amp; leakage found</code></p>\n<pre><code></code></pre>\n")
    assert r("```\nx\n```") == r("```   \nx\n```") == "<pre><code>x\n</code></pre>\n"          # no info: nothing above
    out = r("- a\n\n  ```r two words\n  y\n  ```\n\n> ~~~sql &#xE002; \\* x\n> z\n> ~~~\n")
    assert "<p><code>r two words</code></p>\n<pre><code>y\n" in out
    assert "<p><code>sql &amp;#xE002; \\* x</code></p>\n<pre><code>z\n" in out             # as written: nothing is decoded
    assert "class=" not in out and "content removed" not in out and not re.search(PRIVATE, out)
    assert allowlisted(out) == {"ul", "li", "p", "code", "pre", "blockquote"}


def test_an_info_string_a_sanitiser_drops_ends_with_the_marker(monkeypatch):
    """The defence in depth covers the info string too: it has its own end mark."""
    clean = nh3.clean
    monkeypatch.setattr(render.nh3, "clean", lambda raw, **options: clean(
        re.sub(r"<p><code>python</code>[^<]*</p>", "", raw), **options))
    out = render.render_markdown("intro\n\n```python\nx\n```")
    assert out == "<p>intro</p>\n\n<pre><code>x\n</code></pre>\n" + render.REMOVED_MARKER


OVERFLOW = [     # a body row with more cells than its header: markdown-it drops the cells past the header's count (GFM)
    "|a|\n|-|\n|b|HONEST lost|",
    "|Source quote|\n|---|\nHONEST the effect holds: P(win | treated) = 0.12, not significant\nn = 30 | p = 0.4",
    "|a|b|\n|-|-|\n|1|2|\n|1|2|HONEST|\n|1|2|",
    "a|b\n-|-\n1|2|HONEST",
    "> |a|\n> |-|\n> |b|HONEST|",
    "- |a|\n  |-|\n  |b|HONEST|",
    "|a|\n|-|\n|`b|HONEST`|",                                   # a code span does not hold a pipe (markdown-it's splitting)
    "ok\n\n|a|b|\n|-|-|\n|1|2|\n\n|c|\n|-|\n|d|HONEST|\n",       # the second table of two
]
HONEST_TABLES = [
    "|a|b|\n|-|-|\n|w1|w2|",
    "| a | b |\n|---|---|\n| w1 |\n| w2 | w3 |\n",              # fewer cells: markdown-it fills them in
    "> |a|b|\n> |-|-|\n> |w1|w2|",                              # the quote's own `>` is no cell
    "> > |a|b|\n> > |-|-|\n> > |w1|w2|",
    "- |a|b|\n  |-|-|\n  |w1|w2|",
    "1. x\n\n   > |a|b|\n   > |-|-|\n   > |`w1`|w2|",
    "|a|\n|-|\n|P(w1 \\| w2)|",                                  # an escaped pipe is no cell
    "a|b\n-|-\nw1|w2",
    "a|\n-|\nw1|",                                             # one column, one trailing pipe: no cell
    "|a|\n|-|\n|w1\\\\|w2|",                                    # markdown-it: still an escaped pipe
    " |a|b| \n |-|-| \n |w1|w2| ",
    "|a|b|\n|-|-|\n|w1|w2|\n\nP(w3 | w4) after the table, w5 | w6",
    "P(w1 | w2) with no table, a | b\n-- | --",
]


@pytest.mark.parametrize("text", OVERFLOW)
def test_a_table_row_with_more_cells_than_its_header_ends_with_the_marker(text):
    """M7-1b ruling 2 (R4A-NF-2): fail closed. The cells markdown-it kept are shown; the dropped ones are named lost."""
    out = render.render_markdown(text)
    assert "</table>" in out and out.endswith(render.REMOVED_MARKER) and out.count("content removed") == 1
    assert "HONEST lost" not in out and out == render.render_markdown(text) and not re.search(PRIVATE, out)
    allowlisted(out)


@pytest.mark.parametrize("text", HONEST_TABLES)
def test_a_table_with_the_right_cell_count_gets_no_marker(text):
    out = render.render_markdown(text)
    assert "content removed" not in out and ("<table>" in out) == ("no table" not in text)
    for word in re.findall(r"w[0-9]", text):
        assert word in visible(out), word


def test_the_cells_are_counted_by_markdown_its_own_splitter():
    """Ruling 2: no second splitter. The table rule is markdown-it's, still ending a paragraph, with the count after it."""
    import importlib
    import inspect

    table = importlib.import_module("markdown_it.rules_block.table")

    assert render.escapedSplit is table.escapedSplit and render.getLine is table.getLine
    assert "split(" not in inspect.getsource(render).replace("escapedSplit(", "")
    assert render.render_markdown("para\n|a|\n|-|\n|w1|").startswith("<p>para</p>\n<table>")


def test_reference_definitions_are_off_and_show_as_text():
    """M7-1b ruling 3 (R4A-NF-3, R4B-NF-3): a definition line rendered nothing and took the lines of its title; a `[n]`
    next to one became a plain link. With the rule off the line is text, and `[n]` a cite."""
    r = render.render_markdown
    assert "reference" not in render._MD.get_active_rules()["block"]
    out = r('Result holds [1].\n\n[1]: https://doi.org/10.1000/xyz "Smith 2020"\n')
    assert html.unescape(out) == ('<p>Result holds <span class="cite" data-n="1">[1]</span>.</p>\n'
                                  '<p><span class="cite" data-n="1">[1]</span>: https://doi.org/10.1000/xyz "Smith 2020"</p>\n')
    assert r("Sources:\n\n[2]: https://example.org/survey-2024\n\nend") == (
        '<p>Sources:</p>\n<p><span class="cite" data-n="2">[2]</span>: https://example.org/survey-2024</p>\n<p>end</p>\n')
    out = r("see [the doc][x], [x] and [y][]\n\n[x]: https://a.example\n[y]: <https://b.example> 'T'")
    assert "<a" not in out.replace('<a href="https://b.example" rel="noopener noreferrer">', "")   # only the autolink
    for word in ("[the doc][x]", "[y][]", "[x]: https://a.example", "[y]: ", "'T'"):
        assert word in visible(out), word
    for text in ('intro\n\n[x]: https://a.example "\nHONEST the effect is not significant\nHONEST2 holds\nend of quote"\n\nnext',
                 "intro\n\n[x]: https://a.example '\nHONEST caveat: leakage found\nper the participants'",
                 "intro\n\n[x]: https://a.example (\nHONEST caveat\n)\n\n[l][x]", "[y]: HONEST (see Table 2)\n\nnext"):
        out = r(text)
        assert "content removed" not in out and "title" not in out
        for word in re.findall(r"HONEST2?|significant|leakage|participants|Table|next|quote", text):
            assert word in visible(out), word


def test_a_link_or_image_title_is_text_after_its_text():
    """M7-1b ruling 3: a title was a hover text (a link) or gone (an image). It is text in parentheses, escaped, after
    the link's text or the alt and (round 2's ruling 2) the destination; no text reaches an attribute but `href`."""
    r = render.render_markdown
    assert r('[l](https://x.example/ "t <b> & [3] *e*") tail') == (
        '<p><a href="https://x.example/" rel="noopener noreferrer">l (https://x.example/) (t &lt;b&gt; &amp; [3] *e*)</a>'
        ' tail</p>\n')
    assert r("see ![alt](https://x.example/i.png 'it') tail") == "<p>see alt (https://x.example/i.png) (it) tail</p>\n"
    assert r('[![alt](https://x.example/i.png (it))](https://x.example/ "lt")') == (
        '<p><a href="https://x.example/" rel="noopener noreferrer">alt (https://x.example/i.png) (it) (https://x.example/) (lt)'
        '</a></p>\n')
    assert r('![a ![b](k "t2") [m](n "t3") z](v "t1") [o](/rel "t4")') == (            # a title inside an alt too
        '<p>a b (k) (t2) m (n) (t3) z (v) (t1) <a rel="noopener noreferrer">o (/rel) (t4)</a></p>\n')
    assert r('[l](https://x.example/ "") ![i](https://x.example/i.png "")') == (
        '<p><a href="https://x.example/" rel="noopener noreferrer">l (https://x.example/)</a> i (https://x.example/i.png)</p>\n')
    out = r('see ![fig](https://x.example/i.png "\nHONEST the effect is not significant\n") and '
            "[l](https://x.example/ 'HONEST2 first\nsecond line') tail")
    assert "fig (https://x.example/i.png) (\nHONEST the effect is not significant\n) and " in out
    assert ">l (https://x.example/) (HONEST2 first\nsecond line)</a> tail" in out
    out = r('[l](https://x.example/ "&#xE000;7&#xE001; &#xE002; x\\" onmouseover=\\"y") ![i](u "<img src=x onerror=y>")')
    assert "title" not in out and 'class="cite"' not in out and not re.search(PRIVATE, out)
    assert allowlisted(out) == {"p", "a"} and tags(out).count("=") == 2                 # the one link's href and rel
    assert 'x" onmouseover="y)' in visible(out) and "i (u) (<img src=x onerror=y>)" in visible(out)


def test_the_marks_hold_a_value_made_for_each_call(monkeypatch):
    """M7-1b ruling 4 (R4A-NF-4, R4B-NF-2): the contract's "a random value made for the call" pinned. With a constant
    the text can spell an end mark by a character reference and so make up for a lost one (r4B/nonce.py)."""
    made: list[str] = []
    raws: list[str] = []
    real, clean = render.secrets.token_hex, nh3.clean
    monkeypatch.setattr(render.secrets, "token_hex", lambda n: made.append(real(n)) or made[-1])
    monkeypatch.setattr(render.nh3, "clean", lambda raw, **options: raws.append(raw) or clean(raw, **options))
    text = "a [1] b\n\n```\nfenced\n```"
    first, second = render.render_markdown(text), render.render_markdown(text)
    assert first == second and not re.search(PRIVATE, first)                           # pure, whatever the value
    assert len(made) == 2 and made[0] != made[1]                                       # made on every call
    ends = [re.findall("([^]*)", raw) for raw in raws]               # the end marks nh3 was given
    cites = [re.findall("([^]*)1", raw) for raw in raws]
    assert ends == [[made[0]] * 3, [made[1]] * 3] and cites == [[made[0]], [made[1]]]
    assert all(re.fullmatch("[0-9a-f]{16}", value) for value in made)
    # the loss a known value would hide: the text spells the mark by reference, a sanitiser loses the document's end
    guess = "0" * 16
    monkeypatch.setattr(render.nh3, "clean", lambda raw, **options: clean(raw[:raw.rindex("\n") + 1], **options))
    assert render.render_markdown(f"intro &#xE002;{guess}&#xE002; text\n\nthe caveat [3]").endswith(render.REMOVED_MARKER)


# r4A/test_redteam_r4A.py's four tests that failed on M7-1, adapted to the rulings (the table case asserts the marker)

def shows(text: str, *words: str) -> str:
    out = render.render_markdown(text)
    assert not [word for word in words if word not in visible(out)] and "content removed" not in out, out
    return out


def test_redteam_a_fence_opener_does_not_silently_take_the_rest_of_its_line():
    shows("Quoted source:\n``` HONEST the effect is not significant [3]\nx = 1\n```", "HONEST", "significant", "[3]")
    shows("~~~ HONEST caveat: leakage found\n~~~", "HONEST", "leakage")


def test_redteam_a_table_row_does_not_silently_lose_the_cells_past_the_header():
    for text in ("|Source quote|\n|---|\nHONEST the effect holds: P(win | treated) = 0.12, not significant",
                 "|a|\n|-|\n|b|HONEST lost|"):
        out = render.render_markdown(text)
        assert out.endswith(render.REMOVED_MARKER) and "treated" not in out and "lost" not in out


def test_redteam_a_reference_definition_does_not_silently_swallow_the_lines_after_it():
    shows('intro\n\n[x]: https://a.example "\nHONEST the effect is not significant\nend of quote"\n\nnext', "HONEST", "quote")
    shows("intro\n\n[x]: https://a.example '\nHONEST caveat: leakage found\nper the participants'", "HONEST", "participants")
    shows("[y]: HONEST (see Table 2)\n\nnext", "HONEST", "Table")


def test_redteam_an_image_title_does_not_silently_swallow_the_text():
    shows('see ![fig](https://x.example/i.png "\nHONEST the effect is not significant\n") tail', "HONEST", "significant")


# --- M7-1b round 2: the nesting limit (ruling 1) and destinations (ruling 2) -------------------------------------------

REST = "\n\n# Conclusion\n\nHONEST the effect is not significant (p = 0.41) [3].\n\nFINAL caveat: leakage found.\n"
PAST_THE_LIMIT = [   # markdown-it skips a block range at `maxNesting` (20) to its end; a list item's runs to the document's
    "- " * 10 + "x" + REST,                                     # one line of a quoted source: ten nested bullets
    "1. " * 10 + "x" + REST,
    "".join("  " * i + "- a\n" for i in range(10)) + "  " * 10 + "- x" + REST,
    "> " * 10 + "- " * 5 + "x\nHONEST lazy line",
    ">" * 21 + " HONEST caveat",
    ">" * 20 + " x\nHONEST lazy line of the quote",
]
UNDER_THE_LIMIT = ["- " * 9 + "HONEST" + REST, ">" * 19 + " HONEST", ">" * 20 + "\n\nHONEST", "- " * 12 + REST,
                   "1. " * 9 + "HONEST" + REST, "> " * 9 + "- " * 5 + "HONEST\nlazy FINAL",
                   "1. " * 9 + "1.\nHONEST"]              # an empty item at the limit: the next line is not in its range


@pytest.mark.parametrize("text", PAST_THE_LIMIT)
def test_nesting_past_markdown_its_limit_ends_with_the_marker(text):
    """Round 2's ruling 1 (R1bA-NF-1): fail closed, as a table's overflow does. The skipped lines made no token at all."""
    out = render.render_markdown("Intro.\n\n" + text)
    assert out.endswith(render.REMOVED_MARKER) and out.count("content removed") == 1 and "Intro." in visible(out)
    assert out == render.render_markdown("Intro.\n\n" + text) and not re.search(PRIVATE, out)
    allowlisted(out)


@pytest.mark.parametrize("text", UNDER_THE_LIMIT)
def test_nesting_under_the_limit_is_shown_with_no_marker(text):
    out = render.render_markdown(text)
    assert "content removed" not in out
    for word in re.findall(r"HONEST|FINAL|significant|leakage", text):
        assert word in visible(out), word


_N = 30              # past `maxNesting`, which the inline parser reads too
INLINE_NESTING = [   # at the limit the inline parser makes no more markup and keeps every character as text
    "".join(f"*W{i} " for i in range(_N)) + "HONEST" + "*" * _N + " FINAL",
    "".join(("*" if i % 2 else "**") + f"W{i} " for i in range(_N)) + "HONEST" + "***" * (_N // 2) + " FINAL",
    "".join(f"~~W{i} " for i in range(_N)) + "HONEST" + "~~" * _N + " FINAL",
    "[" * _N + "HONEST" + "]" * _N + "(https://x.example/) FINAL",
    "[" * 21 + "HONEST](https://x.example/) FINAL [l](https://y.example/)",          # markdown-it's own noted case
    "".join(f"[W{i} " for i in range(_N)) + "HONEST" + "](https://x.example/)" * _N + " FINAL",
    "".join(f"![W{i} " for i in range(_N)) + "HONEST" + "](https://x.example/)" * _N + " FINAL",
    "".join(f"*[~~W{i} " for i in range(_N)) + "HONEST" + "~~](#a)*" * _N + " FINAL",
    "[" * 25 + "`HONEST`" + "](u)" * 25 + " FINAL",
]


@pytest.mark.parametrize("text", INLINE_NESTING)
def test_inline_nesting_past_the_limit_keeps_its_text_visible(text):
    """Ruling 1's second half, pinned: deep emphasis, strikethrough, brackets, links and images lose no word."""
    shows(text, "HONEST", "FINAL", *re.findall(r"W[0-9]+", text))


def test_a_destination_is_text_after_the_links_text_or_the_alt():
    """Round 2's ruling 2 (R1bA-NF-2): a destination never hides words, whether or not the link keeps its `href`."""
    r = render.render_markdown
    rel = 'rel="noopener noreferrer"'
    assert r("[l](<HONEST the effect is not significant>)") == f"<p><a {rel}>l (HONEST the effect is not significant)</a></p>\n"
    assert r("![i](<HONEST caveat>) tail") == "<p>i (HONEST caveat) tail</p>\n"
    assert r("![](HONEST)") == "<p> (HONEST)</p>\n"
    assert r("[l](<https://x.example/ HONEST the effect>)") == (       # a kept target: its words were only in `href`
        f'<p><a href="https://x.example/%20HONEST%20the%20effect" {rel}>l (https://x.example/ HONEST the effect)</a></p>\n')
    assert r("[](https://x.example/HONEST)") == (                      # empty text: it was an invisible anchor
        f'<p><a href="https://x.example/HONEST" {rel}> (https://x.example/HONEST)</a></p>\n')
    assert r("[click](javascript:alert(1)) [r](/runs/r1)") == (
        f"<p><a {rel}>click (javascript:alert(1))</a> <a {rel}>r (/runs/r1)</a></p>\n")
    # the destination, then the title; for a link inside the anchor, and inside an alt too
    assert r('[l](#/run/r1 "t") ![i](art://p/a.png (it))') == (
        f'<p><a href="#/run/r1" {rel}>l (#/run/r1) (t)</a> i (art://p/a.png) (it)</p>\n')
    assert r("![a [m](n) ![b](k) z](v)") == "<p>a m (n) b (k) z (v)</p>\n"
    # a link whose text is its destination says it once: an autolink, `[x](x)`, the same words as written
    assert r("<https://x.example/a> <who@x.example>") == (
        f'<p><a href="https://x.example/a" {rel}>https://x.example/a</a> '
        f'<a href="mailto:who@x.example" {rel}>who@x.example</a></p>\n')
    assert r("[x](x) [*x* y](<x y>) [https://x.example/a b](<https://x.example/a b>)") == (
        f'<p><a {rel}>x</a> <a {rel}><em>x</em> y</a> <a href="https://x.example/a%20b" {rel}>https://x.example/a b</a></p>\n')
    assert r("[see [3]](<see [3]>)") == f'<p><a {rel}>see <span class="cite" data-n="3">[3]</span></a></p>\n'   # as written
    assert r("[x](X) [x](x/)") == f"<p><a {rel}>x (X)</a> <a {rel}>x (x/)</a></p>\n"
    assert r("![x](x)") == "<p>x (x)</p>\n"                           # an image always shows its destination (R2B-NF-3)
    assert r("[l]() ![i]() ![]()") == f"<p><a {rel}>l</a> i </p>\n"       # an empty destination holds no word


def test_a_destination_is_made_readable_by_markdown_it_and_is_plain_escaped_text():
    """Ruling 2, as round 3's ruling 3 has it: DEST is the token's href percent-decoded by markdown-it's own mdurl (`%` and
    the reserved characters kept), escaped; nothing else is decoded, and it is no cite."""
    r = render.render_markdown
    assert "l (a b%3F%2520 é)" in visible(r("[l](<a b%3F%2520 é>)"))        # the percent signs the href holds stay as they are
    assert visible(r("[l](https://x.example/%41%2F%25%C3%A9%23)")) == "l (https://x.example/A%2F%25é%23)\n"
    out = r("see [text [3]](#[4]) ![alt [5]](</x [6]>) and [7]")
    assert re.findall(r'data-n="([0-9])"', out) == ["3", "7"]
    assert "text [3] (#[4])" in visible(out) and "alt [5] (/x [6])" in visible(out)
    out = r('[l](<x" onmouseover="y&z>) ![i](x<script>alert(1)</script>) [m](&#xE000;7&#xE001;&#xE002;)')
    assert tags(out) == '<p> <a rel="noopener noreferrer"> </a> <a rel="noopener noreferrer"> </a> </p>'
    assert not re.search(PRIVATE, out) and 'class="cite"' not in out
    assert 'l (x" onmouseover="y&z)' in visible(out) and "i (x<script>alert(1)</script>)" in visible(out)


def test_redteam_a_link_or_image_target_does_not_silently_hide_words():
    for text in ("[l](<HONEST the effect is not significant>)", "![i](<HONEST caveat>)", "![](HONEST)",
                 "[l](<https://x.example/ HONEST the effect is not significant>)", "[](https://x.example/HONEST)"):
        shows(text, "HONEST")


# --- M7-1b round 3: nested alts (ruling 1), dropped hosts (2), DEST as the href holds it (3), item numbers (4) ---------

@pytest.mark.parametrize("text", ["![![caf&eacute; &#83;&#69;&#67;&#82;&#69;&#84; AT&amp;T](y)](x)",       # r2A's three
                                  "![[![&#83;&#69;&#67;&#82;&#69;&#84; AT&amp;T caf&eacute;](z)](y)](x)",
                                  "![a ![&#83;&#69;&#67;&#82;&#69;&#84; AT&amp;T caf&eacute;](y) b](x)"])
def test_an_entity_or_an_escape_in_a_nested_alt_is_text(text):
    """Round 3's ruling 1 (R2A-NF-1 = R2B-NF-1): markdown-it's text_join makes an entity or an escape (`text_special`) text
    only one alt deep, and renderInlineAsText skips it; `_asides` makes it text at every depth."""
    shows(text, "SECRET", "AT&T", "café")


def test_a_nested_alt_shows_its_escapes_and_references_as_written_text():
    r = render.render_markdown
    assert r("![![caf&eacute; &#83;&#69;&#67;&#82;&#69;&#84; AT&amp;T](y)](x)") == "<p>café SECRET AT&amp;T (y) (x)</p>\n"
    assert r("![fig ![\\H\\I &#108;eakage 0\\.87](i.png)](f.png)") == (           # r2B's: `\H` is no escape, so it stays
        "<p>fig \\H\\I leakage 0.87 (i.png) (f.png)</p>\n")
    assert r("![o ![p\\_value = 0\\.87, &Delta;AUC](i.png)](f.png)") == "<p>o p_value = 0.87, ΔAUC (i.png) (f.png)</p>\n"
    assert r("![fig ![\\H\\I\\D\\D\\E\\N caveat](i.png)](f.png)") == "<p>fig \\H\\I\\D\\D\\E\\N caveat (i.png) (f.png)</p>\n"


LONG_HOST = ".".join(f"HONEST{i:02d}word" for i in range(20)) + ".example"     # 267 characters: mdurl empties one past 255


def test_a_host_markdown_it_would_drop_keeps_the_url_as_written():
    """Round 3's ruling 2 (R2A-NF-2): mdurl's parser empties a hostname over 255 characters, so markdown-it's normalizeLink
    (the href) and normalizeLinkText (an autolink's text) lost it. Such a URL is kept as written: encoded in the href, and
    the text as written. No marker: nothing is lost."""
    r = render.render_markdown
    rel = 'rel="noopener noreferrer"'
    url = f"https://{LONG_HOST}/p"
    assert r(f"[l]({url})") == r(f"[l](<{url}>)") == f'<p><a href="{url}" {rel}>l ({url})</a></p>\n'
    assert r(f"<{url}>") == f'<p><a href="{url}" {rel}>{url}</a></p>\n'
    assert r(f"![i](//{LONG_HOST}/p)") == f"<p>i (//{LONG_HOST}/p)</p>\n"
    assert r(f"[x](mailto:who@{LONG_HOST})") == f'<p><a href="mailto:who@{LONG_HOST}" {rel}>x (mailto:who@{LONG_HOST})</a></p>\n'
    assert r(f"[l](<https://{LONG_HOST}/a b%41 é>)") == (                          # the href encoded, DEST decoded from it
        f'<p><a href="https://{LONG_HOST}/a%20b%41%20%C3%A9" {rel}>l (https://{LONG_HOST}/a bA é)</a></p>\n')
    for text in (f"[l]({url})", f"<{url}>", f"![i](//{LONG_HOST}/p)", f"[l](<{url}>)", f"[x](mailto:who@{LONG_HOST})"):
        shows(text, *(f"HONEST{i:02d}word" for i in range(20)))
    # any other URL's href is markdown-it's own
    for url in ("https://x.example/a b", "https://bücher.example/ä", "mailto:who@x.example", "/relative", "https:///p", "x"):
        assert render._MD.normalizeLink(url) == MarkdownIt().normalizeLink(url), url


def test_a_destination_shows_the_host_as_the_href_holds_it_and_keeps_bidirectional_controls_encoded():
    """Round 3's ruling 3 (R2A-NF-4): DEST no longer recodes the host. A punycode label is shown as written, so its
    words stay and a lookalike domain reads as where the link goes; a bidirectional control stays percent-encoded."""
    r = render.render_markdown
    rel = 'rel="noopener noreferrer"'
    assert r("[l](https://xn--HONESTcaveat.example/)") == (
        f'<p><a href="https://xn--HONESTcaveat.example/" {rel}>l (https://xn--HONESTcaveat.example/)</a></p>\n')
    assert r("[Apple sign-in](https://xn--pple-43d.com/login)") == (
        f'<p><a href="https://xn--pple-43d.com/login" {rel}>Apple sign-in (https://xn--pple-43d.com/login)</a></p>\n')
    assert r("[Invoice](https://x.example/%E2%80%AEfdp.exe)") == (
        f'<p><a href="https://x.example/%E2%80%AEfdp.exe" {rel}>Invoice (https://x.example/%E2%80%AEfdp.exe)</a></p>\n')
    for control in "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069":
        encoded = "".join(f"%{byte:02X}" for byte in control.encode())
        for written in (encoded, control):
            out = r(f"[l](https://x.example/a{written}b) ![i](a{written}b \"t\")")
            assert control not in out and out.count(f"a{encoded}b)") == 2, control
    # the host the href holds: a host written in another script is its punycode, which is where the link goes
    assert visible(r("[l](https://bücher.example/ä)")) == "l (https://xn--bcher-kva.example/ä)\n"
    # an autolink's text is the DEST of its href (the lead's ruling after round 3): the same reading, no aside
    assert r("<https://xn--HONESTcaveat.example/>") == (
        f'<p><a href="https://xn--HONESTcaveat.example/" {rel}>https://xn--HONESTcaveat.example/</a></p>\n')
    assert r("<https://x.example/%E2%80%AEfdp.exe>") == (
        f'<p><a href="https://x.example/%E2%80%AEfdp.exe" {rel}>https://x.example/%E2%80%AEfdp.exe</a></p>\n')
    assert visible(r("<https://bücher.example/ä>")) == "https://xn--bcher-kva.example/ä\n"
    for control in "‎‏‪‫‬‭‮⁦⁧⁨⁩":
        encoded = "".join(f"%{byte:02X}" for byte in control.encode())
        for written in (encoded, control):
            out = r(f"<https://x.example/a{written}b>")
            assert control not in out and out.count(f"a{encoded}b") == 2, control       # the href and the text


def test_an_ordered_list_keeps_only_its_start_number():
    """Round 3's ruling 4 (R2A-NF-3): no code change. CommonMark gives an ordered list only its start number; an item's
    own number is markup, as a bullet is, and the output carries no `value` attribute."""
    assert render.render_markdown("1. a\n5. b") == "<ol>\n<li>a</li>\n<li>b</li>\n</ol>\n"


# --- the property (round 4's ruling 3, in full by M7-1b's ruling 5) ---------------------------------------------------

WORD = st.integers(0, 40).map(lambda n: f"Zq{n}w")       # an honest word: no Markdown, and no fragment below spells one
FRAGMENTS = [    # raw tags (whole, cut, with an open quote), quotes, `>`, line breaks, cites, Markdown
    "<b ", "<b>", "</b>", "<span title=\"", "<div title='", "<div>", "</div>", "<div\n", "<pre", "<script>", "</script>",
    "<style>", "<template>", "</template>", "<svg ", "<math>", "<!--", "-->", "<!DOCTYPE x", "<![CDATA[", "<?x", "<td ",
    "<a href=\"javascript:x\" onclick='", "<img src=x onerror=\"", "<ol start=\"", "<textarea", "<plaintext>", "<x-y z='",
    "<a href=\"https://x.example/\">", "</a>", "<br />", "\"", "'", ">", "<", "&", "&lt;", "&#60;", "/>", "=", "> ", " > ",
    " ", " ", "\n", "\n\n", "\r\n", "  \n", "[3]", "[12]", "[12345]", " [7] ", "*", "**", "_", "# ", "## ", "- ", "1. ",
    "---\n", "```\n", "~~~\n", "    ", "[", "](https://x.example/)", "](#/run/r1)", "](/relative)", "![", "]",
    # M7-1b's ruling 5: a fence opener with its line to fill, `|` lines, `]:` definition lines, titles
    "```", "``` ", "\n``` ", "~~~", "\n~~~ x ", "|", " | ", "\n|", "|\n", "\n|-|\n", "\n|-|-|\n", "\n|x|\n|-|\n",
    "\n|x|y|\n|-|-|\n", "P(A | B)","\\|", "]: ", "\n[r]: ", "\n[3]: https://x.example/ ", "[r]", "][r]", "][]",
    "](https://x.example/ \"", "](/relative '", "](https://x.example/ (", "\")", "')", "))",
    # round 2's ruling 4: a destination to fill
    "](", ")", "](<", ">)", "[](", "![](", "](https://x.example/", "](/relative/", "](#/run/", "](mailto:"]
LINES = [        # each with a word where Markdown's own syntax hid it on M7-1
    "\n``` {} tail\n", "\n~~~ py {}\n", "\n|x|\n|-|\nP(A | {})\n", "\n[r]: https://x.example/ \"{}\"\n", "\n[r]: {} (x)\n",
    "[l](https://x.example/ \"{}\")", "![i](/relative '{}')", "[l](#/run/r1 ({}))", "[l](https://x.example/ \"x\n{}\ny\")",
    # round 2's ruling 4: a word in a destination (angle brackets, plain, empty text, relative, a safe scheme), deep nesting
    "[l](<{} x>)", "[l]({})", "[](https://x.example/{})", "![]({})", "![i](<x {}>)", "[l](/relative/{})", "[l](#/run/{})",
    "[l](mailto:{}@x.example \"t\")", "\n" + "- " * 10 + "{}\n", "\n" + ">" * 21 + " {}\n", "\n" + "- " * 9 + "{}\n",
    # round 3's ruling 1: references and escapes in a nested alt; `\Z` is a `text_special` as an entity is, so the word
    # after it is lost with it
    "![a ![AT&amp;T caf&eacute; &#83; \\{}](y) b](x)"]
UNLIMITED = MarkdownIt("commonmark", {"html": False, "maxNesting": 10 ** 6}).enable(["table", "strikethrough"])
UNLIMITED.disable("reference")                       # the renderer's parser, with no nesting limit
BLOCKS = {"paragraph_open", "heading_open", "bullet_list_open", "ordered_list_open", "blockquote_open", "table_open", "hr",
          "fence", "code_block"}                     # block starts: an inline token sits a level above its block (R2B-NF-2)
PART = st.one_of(WORD, WORD, WORD, st.sampled_from(FRAGMENTS), st.sampled_from(FRAGMENTS), WORD.map("`{}`".format),
                 WORD.map("~~{}~~".format), st.builds(str.format, st.sampled_from(LINES), WORD))


@settings(max_examples=900, deadline=None, database=None)
@given(st.lists(PART, max_size=16).map("".join))
@example("![Zq1w](https://x.example/)")                                          # an image's alt (R4B-NF-1)
@example("Zq1w <b title='Zq2w > Zq3w")                                           # a cut raw tag with an open quote
@example("Zq1w <div\nZq2w \"Zq3w")
@example("Zq0w\n``` Zq1w Zq2w [3]\nZq3w\n```")                                   # a fence opener with words on its line
@example("~~~Zq1w\n")
@example("|Zq1w|\n|-|\nP(Zq2w | Zq3w) Zq4w\nZq5w|Zq6w")                          # a one-column table, then prose with pipes
@example("Zq1w\n\n[r]: https://x.example/ \"\nZq2w\nZq3w\"\n\n[Zq4w][r]")        # a definition with a multi-line title
@example("[Zq1w](https://x.example/ \"Zq2w\") ![Zq3w](/relative (Zq4w)) [Zq5w](#/run/r1 'Zq6w\nZq7w')")
@example("![Zq1w ![Zq2w](/relative \"Zq3w\") [Zq4w](/relative 'Zq5w')](/relative (Zq6w))")
@example("[Zq1w](<Zq2w Zq3w>) ![](Zq4w) [](https://x.example/Zq5w) [Zq6w](<https://x.example/ Zq7w> 'Zq8w')")   # destinations
@example("Zq1w\n\n" + "- " * 10 + "Zq2w\n\nZq3w")                               # past the nesting limit: the marker
@example("> " * 10 + "- " * 5 + "Zq1w\nZq2w")
@example("- " * 9 + "Zq1w\n\n" + ">" * 19 + " Zq2w")                             # under it: every word
def test_property_every_word_is_visible_or_the_output_ends_with_the_marker(text):
    """Round 4's ruling 3 in full (M7-1b's ruling 5, round 2's ruling 4): whatever raw tags, quotes, fences, table lines,
    definition lines, titles, destinations and nesting surround it, every word of the text is visible, or the output ends
    with the marker; only a table row past its header's count and nesting past markdown-it's limit take the marker."""
    count = itertools.count()
    text = re.sub(r"Zq[0-9]+w", lambda m: f"Zq{next(count)}w", text)             # each word once: `[x](x)` says its `x` once
    out = render.render_markdown(text)
    assert out == render.render_markdown(text) and not re.search(PRIVATE, out)
    allowlisted(out)
    assert "title=" not in tags(out) and out.count("content removed") <= 1
    if out.endswith(render.REMOVED_MARKER):
        overflow = "</table>" in out and re.search(r"\|.*\n.*-.*\n[\s\S]*\|", text)   # a table, a pipe below its delimiter row
        nested = any(token.level >= render._MD.options.maxNesting for token in UNLIMITED.parse(text) if token.type in BLOCKS)
        assert overflow or nested                                                # nothing else
        return
    shown = visible(out)
    for word in set(re.findall(r"Zq[0-9]+w", text)):
        assert word in shown, word
