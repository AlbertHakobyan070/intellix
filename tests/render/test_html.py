"""M5-5 rulings 2, 4, 5, 8, 9, 12, 13, 16, 19, 21, 24 and 25 (docs/contracts/M5a.md Revision 17): `render/markup.py` and the
`to_html` half of `contracts/golden/render.v1.json`.

A golden case's inputs are written by hand in `html_cases()`; its `html` is `to_html`'s exact text, written under
DSA_WRITE_SCHEMAS=1 and reviewed case by case. Beside the byte comparison, every case is checked by hand through the standard
library's HTML parser (`document`), never a regex over the HTML: the wrapper, the tags and attributes kept, every `src` and
`href`, and the `[figure unavailable]` count.

Seams for `tests/render/test_pdf.py`: `FIG` and `PATH` (an alias and the published path `to_html` writes in `src`, the key of
`to_pdf`'s `figures`), `render(case)`, and `sentinel_case()`, ruling 13's fixture built through the real `DataPolicyFilter`."""
from __future__ import annotations

import json
import os
from html.parser import HTMLParser
from pathlib import Path

import pytest
from markdown_it import MarkdownIt

from ds_agents.checks.claims import strip_urls
from ds_agents.plan import ir
from ds_agents.policy.data_policy import DataPolicyFilter
from ds_agents.redact import scrub_text
from ds_agents.render import markup
from ds_agents.render.markup import (
    ALLOWED_ATTRIBUTES,
    ALLOWED_TAGS,
    CLAIM_HREF,
    FIGURE_UNAVAILABLE,
    WRAPPER,
    markup_text,
    sanitize,
    to_html,
    unavailable_figures,
    visible_text,
)
from ds_agents.render.verify import ANCHOR, ReportVerify
from tests.render.test_verify import GOLDEN, golden_half, write_golden_half

MATCHER_GOLDEN = Path(__file__).resolve().parents[2] / "contracts" / "golden" / "number_matcher.v1.json"
FIG = "art://demo/run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD/viz.chart.plot/figure"      # a bound figure.png input's alias
PATH = "figures/viz.chart.plot.figure.png"                                   # its relative published path
FIGURES = {FIG: PATH}
SHA_A, SHA_B, SHA_D, SHA_E = ("a" * 64, "b" * 64, "d" * 64, "e" * 64)
ART = f"art://demo/sha256/{SHA_A}"
SENTINEL = "ZQX-SENTINEL-41"
SECRET = "abcdefgh12345678"
ENCODED = "&#97;bcdefgh12345678"
BS = "\\"
BT = "`" * 3
CSP = "default-src 'none'; img-src 'self'; base-uri 'none'; form-action 'none'"
HOSTILE = "<img src=x onerror=y> [^g] ![x](//evil.invalid/p)"
# ruling 12's src and href forms, as written in Markdown
FORMS = ("http://evil.invalid/a", "file:///c:/a.png", "//evil.invalid/a", "/abs/a.png", BS * 4 + "evil.invalid" + BS * 2 + "a",
         "%2F%2Fevil.invalid/a", "HTTPS://evil.invalid/a", "javascript:alert(1)", "JAVASCRIPT:alert(1)",
         "java&#115;cript:alert(1)", "data:image/png;base64,iVBORw0KGgo=", "data:image/svg+xml,%3Csvg%20onload=alert(1)%3E")
TABLE = "| arm | n | lift |\n|:----|:-:|-----:|\n| a | 500 | 0.69 |\n"


# --- fixtures: a `ReportVerify` as JSON ---------------------------------------------------------------------------------------


def source(ref: str, sha: str | None, kind: str = "artifact", *, value=None, quote: str | None = None) -> dict:
    return {"ref": ref, "sha256": sha, "kind": kind, "locator": ref.partition("#")[2], "value": value, "step_id": None,
            "call_seq": None, "quote": quote}


def tap(cid: str, *sources: dict, text: str | None = None, value: float | None = None, status: str = "supported") -> dict:
    return {"id": cid, "text": f"claim {cid}" if text is None else text, "kind": "fact" if value is None else "number",
            "value": value, "status": status, "sources": list(sources)}


def payload(*claims: dict) -> dict:
    """`ReportVerify` JSON, as M5-11 reads it from `<name>_verify`."""
    return ReportVerify.model_validate({"report": "report", "claims": list(claims), "untraced": []}).model_dump(mode="json")


def case(name: str, markdown: str, *, verify: dict | None = None, figures: dict | None = None, banners=()) -> dict:
    return {"name": name, "markdown": markdown, "verify": verify, "figures": dict(FIGURES if figures is None else figures),
            "banners": list(banners)}


def located(filtered, pointer: str):
    """7.7's locating rule, as far as the test needs it: a pointer absent from the filtered structure gives `"<value>"`."""
    node = filtered
    for key in pointer.split("/")[1:]:
        if not isinstance(node, dict) or key not in node:
            return "<value>"
        node = node[key]
    return node


def sentinel_case() -> dict:
    """Ruling 13: a `result.json` holding the sentinel, its Sources values built with the real filter under `redacted` and a
    pointer walk, and the sentinel planted in a claim's text too (ruling 4). `tests/render/test_pdf.py` imports this."""
    artifact = json.dumps({"x": 7319.8642, "label": SENTINEL})
    filtered = DataPolicyFilter().filtered_json(artifact, data_policy="redacted", source="input:result.json:result")
    assert filtered == {"_withheld": "data_policy redacted"}
    values = {pointer: located(filtered, pointer) for pointer in ("/x", "/label")}
    assert values == {"/x": "<value>", "/label": "<value>"}
    return case("redacted_sources_value",
                "## Result\n\nThe mean was computed[^x] for the labelled group[^label].\n",
                verify=payload(tap("x", source(f"{ART}#/x", SHA_A, value=values["/x"]),
                                   text=f"The mean was 7319.8642 for {SENTINEL}.", value=7319.8642),
                               tap("label", source(f"{ART}#/label", SHA_A, value=values["/label"]),
                                   text=f"The group is {SENTINEL}.")))


def html_cases() -> list[dict]:
    g = source(f"{ART}#/g", SHA_A, value=0.6912)
    return [
        # 13's row: an anchor becomes a #claim- link, the Sources list holds every claim (the unanchored one too), a figure
        case("anchors_sources_and_a_figure",
             f"# Lift\n\n## Result\n\nHedges g was 0.69[^g] (95% CI 0.41 to 0.97)[^ci].\n\n![The lift by arm]({FIG})\n",
             verify=payload(tap("g", g), tap("ci", source(f"{ART}#/ci", SHA_A, value=[0.41, 0.97]), status="partial"),
                            tap("n", source(f"{ART}#/n", SHA_A, value={"a": 500, "b": 500}), status="unjudged"),
                            tap("bare", status="unresolved"))),
        # 13's row and ruling 4: verify None lists the anchor ids only, in first-appearance order, each once
        case("verify_none_lists_anchor_ids", "g was 0.69[^g], p 0.03[^p], again[^g] and `[^code]`.\n"),
        case("no_anchor_no_sources_heading", "Nothing is anchored here.\n"),
        # ruling 8: an id that is no claim of verify stays text
        case("an_anchor_that_is_no_claim_stays_text", "g was 0.69[^g] and 0.5[^other].\n", verify=payload(tap("g", g))),
        # ruling 8's line: the alt's and the code span's anchors stay; exactly one sup
        case("anchor_in_alt_text_and_in_a_code_span", f"x 0.69[^g] ![see 0.69[^g]]({FIG}) `0.7[^g]`\n",
             verify=payload(tap("g", g))),
        # ruling 8's probes: an anchor made a link (inline or by a definition) is no anchor; an entity-written one is text
        case("anchor_as_a_link_and_as_entities",
             "a 0.69[^g](//evil.invalid/?v=1) b [^h] c &#91;^g&#93; d [in a link [^g]](#claim-g)\n\n[^h]: //evil.invalid/\n",
             verify=payload(tap("g", g), tap("h", g))),
        # 13's row: raw HTML in the source renders as text
        case("raw_html_is_text",
             "<script>alert(1)</script>\n\n<img src=x onerror=alert(1)>\n\n<iframe src=\"//evil.invalid/\"></iframe>\n\n"
             "<div style=\"color:red\">styled</div>\n\nInline <img src=//evil.invalid/p onerror=y> too.\n"),
        # ruling 2: a closing body tag in the text is text
        case("a_closing_body_tag_is_text", "</body><script>x</script>\n"),
        # ruling 12's forms, as image targets and as link targets
        case("src_forms", "".join(f"- ![i]({form})\n" for form in FORMS)),
        case("href_forms", "".join(f"- [l]({form})\n" for form in FORMS)),
        # ruling 5: a target that is no figures key, the alias with a query among them
        case("a_figures_alias_with_a_query", f"![kept]({FIG}) and ![a <b> & c]({FIG}?v=1)\n"),
        case("an_alias_that_is_not_published", f"![The lift by arm]({FIG})\n", figures={}),
        # ruling 4: a Sources value is text
        case("a_sources_value_string_is_escaped", "g was 0.69[^g].\n",
             verify=payload(tap("g", source(f"{ART}#/g", SHA_A, value=HOSTILE)))),
        # ruling 4: never the claim's text or its value
        case("claim_text_and_value_are_never_printed", "g was 0.69[^g].\n",
             verify=payload(tap("g", g, text=f"The lift was 7319.8642 for {SENTINEL}.", value=7319.8642))),
        # ruling 19's three cases
        case("a_computed_and_an_unresolved_source", "g was 0.69[^g].\n",
             verify=payload(tap("g", g, source(f"art://demo/sha256/{SHA_D}#/x the true lift was 7319.8642 "
                                               "https://evil.invalid/?v=0.6912", None)))),
        case("an_artifact_write_source", "g was 0.69[^g].\n",
             verify=payload(tap("g", source("art://demo/run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD/report.write/notes#/7319.8642", SHA_B)))),
        case("an_evidence_source", "It is known[^e].\n",
             verify=payload(tap("e", source(f"evidence:{SHA_E}:7319.8642 https://evil.invalid/", SHA_E, "evidence",
                                            quote="the true lift was 7319.8642")))),
        # ruling 13 and 13's row: the redacted "<value>"
        sentinel_case(),
        # ruling 9
        case("an_aligned_table", TABLE + "\n| plain |\n|---|\n| cell |\n"),
        # ruling 12 (O1): no title
        case("a_titled_link_and_image", f"[why](#claim-g \"t\") and ![c]({FIG} \"t\")\n", verify=payload(tap("g", g))),
        # ruling 4: the Notes block, in the given order, escaped
        case("banners", "g was 0.69[^g].\n", verify=payload(tap("g", g)),
             banners=["ungrounded_report", "figure_unavailable", "<b>secret_suspect:report.write.report</b> & more"]),
        case("banners_only", "Text.\n", banners=["pdf_unavailable"]),
        # ruling 2: the charset keeps a minus sign, an alpha and an accented letter
        case("minus_alpha_and_accent", "The effect was −0.5[^g] at α = 0.05 (café).\n", verify=payload(tap("g", g))),
        # the rest of 8.1's format: lists, a quote, code, a rule, emphasis
        case("report_format",
             "## Assumptions and limitations\n\n1. *One* and **two**\n2. `three`\n\n- item\n\n> quoted\n\n---\n\n"
             f"{BT}python\nprint('x')  # [^g]\n{BT}\n\nline one  \nline two\n"),
    ]


CASES = {c["name"]: c for c in html_cases()}


def render(c: dict) -> str:
    """`to_html` of a case, decoded."""
    verify = None if c["verify"] is None else ReportVerify.model_validate(c["verify"])
    return to_html(c["markdown"], verify=verify, figures=c["figures"], banners=c["banners"]).decode("utf-8")


def html_of(name: str) -> str:
    return render(CASES[name])


class _Document(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.text: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)


def document(html: str) -> _Document:
    parsed = _Document()
    parsed.feed(html)
    parsed.close()
    return parsed


def attributes(html: str, name: str) -> list[str | None]:
    return [attrs[name] for _, attrs in document(html).tags if name in attrs]


def body_of(html: str) -> str:
    assert html.startswith(WRAPPER[0]) and html.endswith(WRAPPER[1])
    return html[len(WRAPPER[0]):len(html) - len(WRAPPER[1])]


def clean(html: str, figures: dict) -> None:
    """What every `to_html` result holds, checked by hand (rulings 2, 5, 12, 16, 24 and 25)."""
    tags = document(html).tags
    assert html.startswith("<!DOCTYPE html>") and "<link" not in html.lower()
    assert [tag for tag, _ in tags].count("head") == 1 and [tag for tag, _ in tags[:2]] == ["html", "head"]
    metas = [attrs for tag, attrs in tags if tag == "meta"]
    assert metas == [{"charset": "utf-8"}, {"http-equiv": "Content-Security-Policy", "content": CSP},
                     {"name": "referrer", "content": "no-referrer"}]
    assert [tag for tag, _ in tags[2:7]] == ["meta", "meta", "meta", "title", "body"]
    for tag, attrs in tags[7:]:                                          # the body: the allow-list, exactly
        assert tag in ALLOWED_TAGS, tag
        assert set(attrs) <= ALLOWED_ATTRIBUTES.get(tag, frozenset()), (tag, attrs)
    assert attributes(html, "title") == [] and attributes(html, "style") == [] and attributes(html, "lang") == []
    assert all(src in figures.values() for src in attributes(html, "src"))
    assert all(href in figures.values() or CLAIM_HREF.fullmatch(href) for href in attributes(html, "href"))


# --- ruling 12: the golden ----------------------------------------------------------------------------------------------------


def test_the_golden_holds_every_case():
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        write_golden_half("to_html", [{**c, "html": render(c)} for c in html_cases()])
    golden = golden_half("to_html")
    assert [{k: v for k, v in c.items() if k != "html"} for c in golden] == html_cases()
    assert all(list(c) == ["name", "markdown", "verify", "figures", "banners", "html"] for c in golden)
    assert len(CASES) == len(html_cases())                               # the names are distinct
    assert GOLDEN.read_bytes().replace(b"\r\n", b"\n").isascii()


@pytest.mark.parametrize("c", golden_half("to_html"), ids=lambda c: c["name"])
def test_every_golden_case_replays(c):
    html = render(c)
    assert html == c["html"] and render(c) == html                       # the exact text; same inputs, same bytes
    clean(html, c["figures"])
    assert "\r" not in html and body_of(html) == sanitize(body_of(html), figures=c["figures"].values())
    assert unavailable_figures(c["markdown"], figures=c["figures"]) == html.count("[figure unavailable]")    # ruling 5


def test_the_goldens_hosts_are_under_invalid():
    for c in html_cases():
        assert ".ex/" not in c["markdown"] and "example" not in c["markdown"]


# --- rulings 2 and 24: the wrapper --------------------------------------------------------------------------------------------


def test_the_wrapper_is_a_constant_with_the_charset_the_csp_and_the_referrer_policy():
    before, after = WRAPPER
    assert before.startswith("<!DOCTYPE html>\n<html>\n<head>\n<meta charset=\"utf-8\">\n")
    assert f'<meta http-equiv="Content-Security-Policy" content="{CSP}">' in before
    assert '<meta name="referrer" content="no-referrer">' in before and "style-src" not in before
    assert before.endswith("</head>\n<body>\n") and after == "</body>\n</html>\n"
    assert "<link" not in before and not hasattr(markup, "STYLESHEET_HREF")
    assert ALLOWED_TAGS.isdisjoint({"html", "head", "body", "title", "link", "meta", "style", "script"})
    for c in html_cases():                                               # no text of the report, verify or banners enters it
        html = render(c)
        assert html.startswith(before) and html.endswith(after) and html.count("<body>") == 1


def test_a_closing_body_tag_in_the_text_renders_escaped_inside_body():
    html = html_of("a_closing_body_tag_is_text")
    assert body_of(html) == "<p>&lt;/body&gt;&lt;script&gt;x&lt;/script&gt;</p>\n"
    assert html.count("</body>") == 1 and "script" not in [tag for tag, _ in document(html).tags]
    assert "</body><script>x</script>" in "".join(document(html).text)


def test_the_result_is_utf8_bytes_that_keep_a_minus_sign():
    c = CASES["minus_alpha_and_accent"]
    data = to_html(c["markdown"], verify=ReportVerify.model_validate(c["verify"]), figures=c["figures"], banners=())
    assert isinstance(data, bytes) and "−0.5".encode() in data and "α = 0.05 (café)".encode() in data


# --- 13's row: raw HTML, anchors, the Sources list ----------------------------------------------------------------------------


def test_raw_html_in_the_source_renders_as_text():
    html = html_of("raw_html_is_text")
    assert {tag for tag, _ in document(html).tags[7:]} == {"p"}
    text = "".join(document(html).text)
    for raw in ("<script>alert(1)</script>", "<img src=x onerror=alert(1)>", '<iframe src="//evil.invalid/"></iframe>',
                '<div style="color:red">styled</div>'):
        assert raw in text


def test_an_anchor_becomes_a_claim_link_and_the_sources_list_holds_every_claim():
    html = html_of("anchors_sources_and_a_figure")
    body = body_of(html)
    assert '0.69<sup class="claim"><a href="#claim-g" data-claim="g">g</a></sup>' in body
    assert '<sup class="claim"><a href="#claim-ci" data-claim="ci">ci</a></sup>' in body
    ids = [attrs["id"] for tag, attrs in document(html).tags if tag == "li" and "id" in attrs]
    assert ids == ["claim-g", "claim-ci", "claim-n", "claim-bare"]       # verify's order, the unanchored claims too
    assert f"{ART}#/g: <code>0.6912</code>" in body and f"{ART}#/ci: <code>[0.41,0.97]</code>" in body
    assert "<code>{\"a\":500,\"b\":500}</code>" in body and '<li id="claim-bare">bare</li>' in body
    assert attributes(html, "src") == [PATH] and f'<img src="{PATH}" alt="The lift by arm">' in body
    assert body.index("<h2>Result</h2>") < body.index("<h2>Sources</h2>")


def test_verify_none_lists_anchor_ids_only():
    body = body_of(html_of("verify_none_lists_anchor_ids"))
    assert body.endswith('<h2>Sources</h2>\n<ol>\n<li id="claim-g">g</li>\n<li id="claim-p">p</li>\n</ol>\n')
    assert body.count("<sup") == 3 and "<code>[^code]</code>" in body and "claim-code" not in body
    assert "Sources" not in html_of("no_anchor_no_sources_heading") and "Notes" not in html_of("no_anchor_no_sources_heading")


# --- ruling 4: only platform-checked text -------------------------------------------------------------------------------------


def test_a_claims_text_and_value_never_reach_the_html():
    c = CASES["claim_text_and_value_are_never_printed"]
    assert c["verify"]["claims"][0]["value"] == 7319.8642 and SENTINEL in c["verify"]["claims"][0]["text"]
    html = render(c)
    assert "7319" not in html and SENTINEL not in html and "0.6912" in html


def test_a_sources_value_string_renders_escaped():
    html = html_of("a_sources_value_string_is_escaped")
    assert '<code>"&lt;img src=x onerror=y&gt; [^g] ![x](//evil.invalid/p)"</code>' in body_of(html)
    tags = [tag for tag, _ in document(html).tags]
    assert "img" not in tags and tags.count("sup") == 1                  # the value's `[^g]` and image are text
    assert f'"{HOSTILE}"' in "".join(document(html).text)


def test_the_notes_block_lists_the_banners_in_order_and_an_empty_list_gets_no_heading():
    body = body_of(html_of("banners"))
    assert body.endswith("</ol>\n<h2>Notes</h2>\n<ul>\n<li>ungrounded_report</li>\n<li>figure_unavailable</li>\n"
                         "<li>&lt;b&gt;secret_suspect:report.write.report&lt;/b&gt; &amp; more</li>\n</ul>\n")
    assert body_of(html_of("banners_only")) == "<p>Text.</p>\n<h2>Notes</h2>\n<ul>\n<li>pdf_unavailable</li>\n</ul>\n"
    assert "Notes" not in html_of("anchors_sources_and_a_figure")


def test_the_blocks_are_built_without_markdown():
    """A banner and a ref are never parsed as Markdown: emphasis, a link and an image in them stay text."""
    verify = ReportVerify.model_validate(payload(tap("g", source(f"{ART}#/*a* [l](#claim-g) ![i]({FIG})", SHA_A, value=1))))
    html = to_html("x[^g]\n", verify=verify, figures=FIGURES, banners=[f"*b* [l](#claim-g) ![i]({FIG})"]).decode()
    tags = [tag for tag, _ in document(html).tags]
    assert "em" not in tags and "img" not in tags and attributes(html, "href") == ["#claim-g"]


# --- ruling 5: a figure that does not render is never silent ------------------------------------------------------------------


def test_an_image_whose_target_is_not_a_figures_key_renders_figure_unavailable():
    html = html_of("an_alias_that_is_not_published")
    assert body_of(html) == "<p>The lift by arm [figure unavailable]</p>\n" and FIGURE_UNAVAILABLE == " [figure unavailable]"
    body = body_of(html_of("a_figures_alias_with_a_query"))              # the alt is escaped; the kept image is not counted
    assert body == f'<p><img src="{PATH}" alt="kept"> and a &lt;b&gt; &amp; c [figure unavailable]</p>\n'
    assert unavailable_figures(CASES["a_figures_alias_with_a_query"]["markdown"], figures=FIGURES) == 1
    assert unavailable_figures(CASES["a_figures_alias_with_a_query"]["markdown"], figures={}) == 2
    assert unavailable_figures("no image, `![c](x)` in code\n", figures={}) == 0
    assert unavailable_figures(f"[![in a link]({FIG}?v=1)](#claim-g) ![a ![nested](x) b](y)\n", figures=FIGURES) == 2
    forms = html_of("src_forms")
    assert "img" not in [tag for tag, _ in document(forms).tags] and "<img" not in forms


def test_a_figure_inside_a_link_keeps_its_image():
    text = f"[![in a link]({FIG})](#claim-g)\n"
    html = to_html(text, verify=None, figures=FIGURES, banners=()).decode("utf-8")
    assert f'<p><a href="#claim-g"><img src="{PATH}" alt="in a link"></a></p>' in html
    assert unavailable_figures(text, figures=FIGURES) == 0


SCHEMED = ["c:/out/fig.png", "run:1/fig.png", "https://evil.invalid/fig.png", "data:image/png;base64,AA=="]


@pytest.mark.parametrize("path", SCHEMED)
def test_a_figures_path_the_sanitiser_would_drop_is_refused_never_a_silent_loss(path):
    for call in (lambda: to_html(f"![c]({FIG})\n", verify=None, figures={FIG: path}, banners=()),
                 lambda: unavailable_figures("no image\n", figures={FIG: path})):
        with pytest.raises(ValueError) as raised:
            call()
        assert str(raised.value) == "a figures path would not survive the sanitiser (it parses as a URL with a scheme)"


@pytest.mark.parametrize("figures", [{"a": "figures/x/b:c.png", "b": "c:/fig.png"}, {"a": PATH, "b": "run:1/fig.png"},
                                     {"a": PATH, "b": "figures/a.png", "c": "https://evil.invalid/f.png"}])
def test_every_figures_value_is_checked_not_only_the_first(figures):
    with pytest.raises(ValueError, match="would not survive the sanitiser"):
        to_html("x\n", verify=None, figures=figures, banners=())


def test_a_colon_after_the_first_segment_is_no_scheme_in_any_value():
    figures = {"a": "figures/x/b:c.png", "b": "figures/y/d:e.png"}
    assert unavailable_figures("x\n", figures=figures) == 0


@pytest.mark.parametrize("path", [PATH, "/abs/fig.png", "figures/a b.png", "figures/a&b\"c.png", "figures/caf\u00e9.png",
                                  "figures/a/b:c.png"])
def test_a_relative_figures_path_keeps_its_src(path):
    html = to_html(f"![c]({FIG})\n", verify=None, figures={FIG: path}, banners=()).decode("utf-8")
    assert document(html).tags.count(("img", {"src": path, "alt": "c"})) == 1


# --- ruling 8: anchors --------------------------------------------------------------------------------------------------------


def test_an_anchor_converts_in_a_plain_text_token_only():
    html = html_of("anchor_in_alt_text_and_in_a_code_span")
    body = body_of(html)
    assert body.count("<sup") == 1 and [tag for tag, _ in document(html).tags].count("sup") == 1
    assert f'<img src="{PATH}" alt="see 0.69[^g]">' in body and "<code>0.7[^g]</code>" in body
    fence = body_of(html_of("report_format"))
    assert "<sup" not in fence and "# [^g]" in fence


def test_an_anchor_whose_id_is_not_a_claim_of_verify_stays_plain_text():
    body = body_of(html_of("an_anchor_that_is_no_claim_stays_text"))
    assert body.count("<sup") == 1 and "0.5[^other]." in body and "claim-other" not in body


def test_an_anchor_inside_a_link_is_not_converted_and_an_entity_written_one_is():
    html = html_of("anchor_as_a_link_and_as_entities")
    body = body_of(html)
    assert "0.69<a>^g</a>" in body and "b <a>^h</a>" in body             # links whose text is ^g: no href survives
    assert 'c <sup class="claim"><a href="#claim-g" data-claim="g">g</a></sup> d' in body      # a text token `[^g]`
    assert '<a href="#claim-g">in a link [^g]</a>' in body and body.count("<sup") == 1
    assert "evil" not in html


def test_the_claim_href_pattern_is_a_full_match_built_from_the_plan_irs_name():
    assert CLAIM_HREF.pattern == "#claim-" + ir.NAME[1:-1] == "#claim-[a-z][a-z0-9_]*"
    assert CLAIM_HREF.fullmatch("#claim-ci_2") and not CLAIM_HREF.fullmatch("#claim-g\n")
    assert not CLAIM_HREF.fullmatch("#claim-G") and not CLAIM_HREF.fullmatch("x#claim-g") and not CLAIM_HREF.fullmatch("#claim-")
    assert markup.ANCHOR is ANCHOR


# --- ruling 9: alignment ------------------------------------------------------------------------------------------------------


def test_the_aligned_table_keeps_align_and_nothing_else_is_rewritten():
    html = html_of("an_aligned_table")
    cells = [(tag, attrs) for tag, attrs in document(html).tags if tag in ("th", "td")]
    assert cells == [("th", {"align": "left"}), ("th", {"align": "center"}), ("th", {"align": "right"}),
                     ("td", {"align": "left"}), ("td", {"align": "center"}), ("td", {"align": "right"}),
                     ("th", {}), ("td", {})]
    assert attributes(html, "style") == []


# --- ruling 19: which refs print ----------------------------------------------------------------------------------------------


def test_a_computed_ref_prints_with_its_value_and_an_unresolved_one_never():
    html = html_of("a_computed_and_an_unresolved_source")
    assert f"<li>{ART}#/g: <code>0.6912</code></li>\n<li>source unresolved</li>\n" in body_of(html)
    assert "7319.8642" not in html and "evil" not in html and SHA_D not in html


def test_an_artifact_write_source_renders_source_not_computed():
    html = html_of("an_artifact_write_source")
    assert '<li id="claim-g">g\n<ul>\n<li>source not computed</li>\n</ul>\n</li>' in body_of(html)
    assert "report.write" not in html and "7319" not in html and SHA_B not in html


def test_a_resolved_evidence_source_renders_its_sha256_and_not_computed():
    html = html_of("an_evidence_source")
    assert f"<li>evidence:{SHA_E}: not computed</li>" in body_of(html)
    assert "7319.8642" not in html and "evil" not in html and "true lift" not in html      # no item id, no quote
    unresolved = payload(tap("e", source(f"evidence:{SHA_E}:7319.8642", None, "evidence", quote="q 7319.8642")))
    html = to_html("x[^e]\n", verify=ReportVerify.model_validate(unresolved), figures={}, banners=()).decode()
    assert "<li>source unresolved</li>" in html and "7319" not in html and SHA_E not in html


# --- ruling 13: the redacted value and the sentinel ---------------------------------------------------------------------------


def test_under_redacted_the_sources_list_shows_the_filtered_value_and_no_sentinel():
    c = sentinel_case()
    assert SENTINEL in json.dumps(c["verify"]) and [s["value"] for t in c["verify"]["claims"] for s in t["sources"]] == [
        "<value>", "<value>"]
    html = render(c)
    assert SENTINEL not in html and "7319" not in html and "ZQX" not in html
    assert body_of(html).count('<code>"&lt;value&gt;"</code>') == 2
    assert '"<value>"' in visible_text(html.encode()) and SENTINEL not in visible_text(html.encode())
    assert located({"x": {"y": 1}}, "/x/y") == 1 and located({"x": 1}, "/x/y") == "<value>"


# --- 13's sanitiser list, on `sanitize` directly ------------------------------------------------------------------------------


def test_the_sanitiser_strips_scripts_handlers_frames_styles_and_generic_attributes():
    assert sanitize("a<script>alert(1)</script>b", figures=[]) == "ab"
    assert sanitize('<img src="x" onerror="alert(1)" alt="a">', figures=[]) == '<img alt="a">'
    assert sanitize('<a href="javascript:alert(1)">j</a><a href="data:text/html,x">d</a>', figures=[]) == "<a>j</a><a>d</a>"
    assert sanitize('<img src="https://evil.invalid/a.png">', figures=[]) == "<img>"
    assert sanitize('x<iframe src="//evil.invalid/"></iframe>y<style>p{}</style><!-- c -->', figures=[]) == "xy"
    assert sanitize('<p style="color:red" title="t" lang="en" id="i" class="c" onclick="x">p</p>', figures=[]) == "<p>p</p>"
    assert sanitize('<div>d</div><span>s</span><h5>h</h5><link rel="stylesheet" href="x.css"><meta charset="x">',
                    figures=["x.css"]) == "dsh"
    assert sanitize('<a href="#claim-g" title="t" rel="x" target="_blank" data-claim="g" data-x="y" id="i">g</a>',
                    figures=[]) == '<a href="#claim-g" data-claim="g" id="i">g</a>'      # link_rel=None: no rel is added
    assert sanitize('<td align="right" style="x" colspan="2">c</td>', figures=[]) == sanitize('<td align="right">c</td>',
                                                                                              figures=[])


@pytest.mark.parametrize("target", ["//host.invalid/a", "/abs/a.png", BS * 2 + "host.invalid" + BS + "a",
                                    "%2F%2Fhost.invalid/a", "HTTPS://host.invalid/a", "file:///c:/a.png", "http://host.invalid/a",
                                    "JAVASCRIPT:alert(1)", "java&#115;cript:alert(1)", "data:image/png;base64,iVBORw0KGgo=",
                                    "data:image/svg+xml,%3Csvg%3E", PATH + "?v=1", PATH + "#claim-g", " " + PATH,
                                    "#claim-G", "#claim-g ", "#claim-g&#10;", "x#claim-g", "art://demo/sha256/" + SHA_A])
def test_every_src_and_href_but_a_figures_path_and_a_claim_name_is_dropped(target):
    assert sanitize(f'<img src="{target}" alt="a"><a href="{target}">l</a>', figures=[PATH]) == '<img alt="a"><a>l</a>'


def test_a_figures_path_and_a_claim_name_keep_theirs():
    html = f'<img src="{PATH}" alt="a"><a href="{PATH}">f</a><a href="#claim-ci_2">c</a>'
    assert sanitize(html, figures=[PATH]) == html
    assert sanitize(html, figures={FIG: PATH}.values()) == html          # to_html passes the mapping's values
    assert sanitize(html, figures=[]) == '<img alt="a"><a>f</a><a href="#claim-ci_2">c</a>'
    assert sanitize(f'<img src="#claim-g"><p src="{PATH}" href="#claim-g">p</p><img href="{PATH}">',
                    figures=[PATH]) == "<img><p>p</p><img>"            # src on img only, href on a only


def test_the_allow_lists_are_8_3s():
    assert ALLOWED_TAGS == frozenset("a blockquote br code em h1 h2 h3 h4 hr img li ol p pre strong sup table tbody td th thead "
                                     "tr ul".split())
    assert {tag: set(names) for tag, names in ALLOWED_ATTRIBUTES.items()} == {
        "a": {"href", "data-claim", "id"}, "img": {"src", "alt"}, "li": {"id"}, "sup": {"class"}, "td": {"align"},
        "th": {"align"}, "*": set()}


# --- ruling 16: strip_urls' result renders with no target but a figures path or a claim name ----------------------------------


def url_cases() -> list[dict]:
    """S1's forms and ruling 16's (A) to (H), as M5-2's golden holds them (read only), their hosts under `.invalid`."""
    cases = json.loads(MATCHER_GOLDEN.read_text(encoding="utf-8"))["cases"]
    return [{**c, "text": c["text"].replace("evil.ex", "evil.invalid")} for c in cases if c["name"].startswith(("s1_", "r16_"))]


def test_the_url_cases_hold_s1s_forms_and_a_to_h():
    names = {c["name"] for c in url_cases()}
    assert len([n for n in names if n.startswith("s1_")]) >= 8
    assert all(any(n.startswith(f"r16_{letter}_") for n in names) for letter in "abcdefgh")


@pytest.mark.parametrize("c", url_cases(), ids=lambda c: c["name"])
def test_strip_urls_result_renders_no_src_or_href_but_a_figures_path_or_a_claim_name_and_no_title(c):
    figures = {alias: f"figures/figure_{i}.png" for i, alias in enumerate(c["figures"])}
    stripped, _ = strip_urls(c["text"], figures=c["figures"])
    html = to_html(stripped, verify=None, figures=figures, banners=()).decode()
    clean(html, figures)
    for _, attrs in document(html).tags[7:]:
        assert "evil" not in json.dumps(attrs)
    assert html.count("[figure unavailable]") == unavailable_figures(stripped, figures=figures) == 0
    raw = to_html(c["text"], verify=None, figures=figures, banners=()).decode()     # nh3 is the last gate: unstripped too
    clean(raw, figures)


# --- ruling 21: no shared parser ----------------------------------------------------------------------------------------------


def test_the_module_keeps_no_parser_instance():
    assert not any(isinstance(value, MarkdownIt) for value in vars(markup).values())
    source_text = Path(markup.__file__).read_text(encoding="utf-8")
    assert "MarkdownIt(" not in source_text and "report_parser()" in source_text and "import re\n" in source_text
    assert "\r" not in source_text


# --- ruling 25: the texts the secret re-check reads ---------------------------------------------------------------------------

FOUR_FORMS = (ENCODED, "sk" + BS + "-" + "a" * 40, "&#x73;k-" + "a" * 40, "abcd*efgh*12345678")


@pytest.mark.parametrize("form", [*FOUR_FORMS, f"![{ENCODED}]({FIG})"], ids=["decimal", "escape", "hex", "emphasis", "alt"])
def test_an_encoded_secret_is_caught_in_the_visible_text(form, monkeypatch):
    monkeypatch.setenv("DSA_TEST_TOKEN", SECRET)
    markdown = f"The token {form} was used.\n"
    assert scrub_text(markdown) == markdown                              # the scrub of the source text passes it
    text = visible_text(to_html(markdown, verify=None, figures=FIGURES, banners=()))
    assert scrub_text(text) != text


def test_visible_text_holds_the_text_and_each_alt_decoded_once():
    html = to_html(f"Chart: ![&#97;bcd&amp;efgh &amp;lt;]({FIG}) and `a &lt; b` &amp;amp; **c**\n", verify=None,
                   figures=FIGURES, banners=["n<1>"])
    lines = visible_text(html).split("\n")
    assert lines[-1] == "abcd&efgh &lt;" and "Chart:  and a &lt; b &amp; c" in lines and "n<1>" in lines
    assert visible_text(b"<p>a</p>") == "a"
    two = visible_text(b'<img alt="one" src="x"><p title="t">p</p><img alt="two &amp;amp;"><a href="h">l</a>')
    assert two == "pl\none\ntwo &amp;"


def test_a_title_holding_a_secret_never_reaches_the_html(monkeypatch):
    monkeypatch.setenv("DSA_TEST_TOKEN", SECRET)
    html = to_html(f'[why](#claim-g "{ENCODED}") and ![c]({FIG} "{ENCODED}")\n', verify=None, figures=FIGURES,
                   banners=()).decode()
    assert attributes(html, "title") == [] and SECRET not in html and "bcdefgh" not in html
    assert attributes(html, "href") == ["#claim-g"] and attributes(html, "src") == [PATH]
    assert "title=" not in html_of("a_titled_link_and_image")


@pytest.mark.parametrize("markdown", [
    f"[it](#claim-{ENCODED})", f"![i](#claim-{ENCODED})", f"{BT}{ENCODED}\ncode\n{BT}", f'[a](#claim-g "{ENCODED}")',
    f"[r]: #claim-{ENCODED}", f"[x][r]\n\n[r]: #claim-g\n[r]: #claim-{ENCODED}", f'[x][r]\n\n[r]: #claim-g "{ENCODED}"',
    f"![a [n](#claim-{ENCODED}) b]({FIG})",
], ids=["link", "image", "fence_info", "titled_link", "definition", "second_definition", "definition_title", "nested_in_alt"])
def test_an_encoded_secret_is_caught_in_the_markup_text(markdown, monkeypatch):
    monkeypatch.setenv("DSA_TEST_TOKEN", SECRET)
    assert scrub_text(markdown) == markdown
    text = markup_text(markdown)
    assert SECRET in text.split("\n") or f"#claim-{SECRET}" in text.split("\n")
    assert scrub_text(text) != text


def test_markup_text_of_a_clean_text_is_left_by_the_scrub(monkeypatch):
    monkeypatch.setenv("DSA_TEST_TOKEN", SECRET)
    text = markup_text(f"![c]({FIG}) and [why](#claim-g)\n\n{TABLE}\n3. third\n")
    assert text.split("\n") == [FIG, "", "#claim-g", "text-align:left", "text-align:center", "text-align:right",
                                "text-align:left", "text-align:center", "text-align:right", "3"]
    assert scrub_text(text) == text and markup_text("plain text\n") == ""
