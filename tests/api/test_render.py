"""Markdown to HTML for the console (docs/contracts/M7.md sections 1.4 and 13, M7-1: `api/render.py`).

ARGUS's render tests are ported (tests/test_webapp_render.py at 44f7076): hostile Markdown is harmless, every tag and
attribute of the output is on the allow-list, `[n]` is wrapped as a cite span in text only (never in code or an attribute),
the output stays well formed, and nothing is lost silently. Since the lead's round 4 ruling 1 the renderer parses with raw
HTML off, so ARGUS's raw tags are asserted as escaped, visible text where ARGUS asserted them kept or dropped. ARGUS's two
node probes of `run.js` are not ported: that screen is M7-5a's. Its CSP tests are in tests/api/test_server.py."""
from __future__ import annotations

import html
import re

import nh3
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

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
    assert "javascript" not in out.lower() and "data:text" not in out            # a Markdown link's target: dropped
    shown = visible(out)
    assert '<script>alert("pwned")</script>' in shown and "<style>body{display:none}</style>" in shown   # shown, not run
    assert "&lt;script&gt;alert(" in out and "<script>alert(6)</script></svg>" in shown
    # no link keeps a target that is not http(s), mailto or a fragment, however its scheme is spelt
    assert re.findall(r'href="([^"]*)"', tags(out)) == ["https://example.com/a?b=1&amp;c=2"]
    # what survives: structure, safe links (with rel), escaped code, tables
    assert "<h1>" in out and "<table>" in out and "<td>" in out
    assert '<a href="https://example.com/a?b=1&amp;c=2" rel="noopener noreferrer">ok</a>' in out
    assert ">click</a>" in out and ">spaced</a>" in out and ">entity</a>" in out and ">data</a>" in out   # text stays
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
    assert 'data-n="2"' not in out and 'data-n="7"' in out
    out = render.render_markdown('[l](https://x.example/a "t [3]") tail')          # a kept attribute's value stays text
    assert out == '<p><a href="https://x.example/a" title="t [3]" rel="noopener noreferrer">l</a> tail</p>\n'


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


def test_only_markdown_it_and_nh3_are_imported_beyond_the_standard_library():
    import ast
    import sys
    from pathlib import Path

    tree = ast.parse(Path(render.__file__).read_text(encoding="utf-8"))
    roots = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    roots |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert roots - set(sys.stdlib_module_names) == {"markdown_it", "nh3"}


def test_raw_html_is_off_in_the_parser():
    """Round 4's ruling 1, pinned at its switch: no raw HTML token is ever made."""
    assert render._MD.options["html"] is False
    kinds = {t.type for top in render._MD.parse("a <b>x</b>\n\n<div>\n\n<!-- c -->") for t in [top, *(top.children or ())]}
    assert not kinds & {"html_block", "html_inline"}


def test_a_link_keeps_only_an_http_mailto_or_fragment_target():
    out = render.render_markdown("[a](/api/me) [b](page.html) [c](#/run/r1) [d](mailto:x@example.invalid) [e](HTTP://x.example) "
                                 "[f](//evil.example/x) [g](ftp://x.example/f) [h](tel:123)")
    assert re.findall(r'href="([^"]*)"', out) == ["#/run/r1", "mailto:x@example.invalid", "HTTP://x.example"]
    assert out.count('rel="noopener noreferrer"') == 8 and all(f">{c}</a>" in out for c in "abcdefgh")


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
        "<p>intro HONEST ROC curve, AUC 0.87 [3] tail</p>\n")
    assert r("![<b>x</b> & `y` *z*](art://p/a.png \"t\")") == "<p>&lt;b&gt;x&lt;/b&gt; &amp; y z</p>\n"
    assert r("[![shot](https://x.example/i.png)](https://x.example/)") == (
        '<p><a href="https://x.example/" rel="noopener noreferrer">shot</a></p>\n')
    assert r("![]()") == "<p></p>\n" and "<img" not in r("![a](javascript:x) ![b](data:image/png;base64,AA)")


def test_no_tag_keeps_a_generic_attribute():
    """markdown-it's own: a fence's language class and a table's alignment style go; ALLOWED_ATTRS stays."""
    out = render.render_markdown("```python\nx\n```\n\n| a | b |\n|:--|--:|\n| c | d |\n")
    assert "<pre><code>x\n</code></pre>" in out and "<th>a</th>" in out and "<td>d</td>" in out
    assert "class=" not in out and "style=" not in out and allowlisted(out) >= {"pre", "code", "table", "th", "td"}
    assert '<a href="https://x.example/" title="t" rel="noopener noreferrer">l</a>' in render.render_markdown(
        '[l](https://x.example/ "t")')
    assert render.render_markdown("3. three\n4. four\n") == '<ol start="3">\n<li>three</li>\n<li>four</li>\n</ol>\n'


def test_an_honest_document_gets_no_marker():
    text = ("# Head [1]\n\nA *claim* [2] with `<svg>` and a [link](https://x.example/a \"t\"), a <b>raw</b> tag, 2 < 3 > 1,\n"
            "an ![image](https://x.example/i.png) and a hard  \nbreak.\n\n3. three\n4. four\n\n"
            "- a\n\n  ```python\n  x = '<math>'\n  ```\n\n"
            "> quote [3]\n\n| a | b |\n|---|---|\n| [4] | ~~s~~ |\n\n    indented <!-- code -->\n\n"
            "<div>\n\nin a block\n\n</div>\n\n---\n")
    out = render.render_markdown(text)
    assert "content removed" not in out and not re.search(PRIVATE, out)
    assert out.count('class="cite"') == 4 and '<ol start="3">' in out and "in a block" in out
    assert "&lt;svg&gt;" in out and "&lt;math&gt;" in out and "&lt;!-- code --&gt;" in out
    assert "a &lt;b&gt;raw&lt;/b&gt; tag, 2 &lt; 3 &gt; 1,\nan image and a hard<br>\nbreak." in out
    assert "<p>&lt;div&gt;</p>" in out and "<s>s</s>" in out and "<hr>" in out
    assert allowlisted(out) >= {"h1", "em", "code", "a", "br", "ol", "ul", "li", "pre", "blockquote", "table", "s", "hr"}


# --- the property (round 4's ruling 3) --------------------------------------------------------------------------------

WORD = st.integers(0, 40).map(lambda n: f"Zq{n}w")       # an honest word: no Markdown, and no fragment below spells one
FRAGMENTS = [    # raw tags (whole, cut, with an open quote), quotes, `>`, line breaks, cites, Markdown
    "<b ", "<b>", "</b>", "<span title=\"", "<div title='", "<div>", "</div>", "<div\n", "<pre", "<script>", "</script>",
    "<style>", "<template>", "</template>", "<svg ", "<math>", "<!--", "-->", "<!DOCTYPE x", "<![CDATA[", "<?x", "<td ",
    "<a href=\"javascript:x\" onclick='", "<img src=x onerror=\"", "<ol start=\"", "<textarea", "<plaintext>", "<x-y z='",
    "<a href=\"https://x.example/\">", "</a>", "<br />", "\"", "'", ">", "<", "&", "&lt;", "&#60;", "/>", "=", "> ", " > ",
    " ", " ", "\n", "\n\n", "\r\n", "  \n", "[3]", "[12]", "[12345]", " [7] ", "*", "**", "_", "# ", "## ", "- ", "1. ",
    "---\n", "```\n", "~~~\n", "    ", "[", "](https://x.example/)", "](#/run/r1)", "](/relative)", "![", "]"]
PART = st.one_of(WORD, WORD, st.sampled_from(FRAGMENTS), WORD.map("`{}`".format), WORD.map("~~{}~~".format))


@settings(max_examples=600, deadline=None, database=None)
@given(st.lists(PART, max_size=16).map("".join))
def test_property_every_word_is_visible_and_no_markup_is_outside_the_allow_list(text):
    """Round 4's ruling 3. Kept out of the mix, as Markdown's own syntax and no sanitiser loss: a link's or an image's
    target and title, a fence's info string (a lone backtick or tilde could spell a fence with one), and table rows
    (markdown-it drops a row's cells past the header's count, as GFM says)."""
    out = render.render_markdown(text)
    assert out == render.render_markdown(text) and not re.search(PRIVATE, out)
    allowlisted(out)
    assert not out.endswith(render.REMOVED_MARKER)
    shown = visible(out)
    for word in set(re.findall(r"Zq[0-9]+w", text)):
        assert shown.count(word) >= text.count(word), word
