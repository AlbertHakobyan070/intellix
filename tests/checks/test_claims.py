"""M5-2, stage 1: the number matcher and claims (docs/contracts/M5a.md 6.5 and 6.6 as amended by Revision 16's M5-2 rulings 7
to 9, S1 and S2, and the lead's ruling of 2026-11-17 on Revision 17's parser form). Pure and hermetic: no network, no model.

`contracts/golden/number_matcher.v1.json` holds the contract's listed cases (tests/checks/test_number_matcher_golden.py); this
file holds the rules one at a time."""
from __future__ import annotations

import hashlib
import inspect
import math
import re
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from markdown_it import MarkdownIt

from ds_agents.artifacts.numbers import REMOVED, number_tokens, traced_by
from ds_agents.checks import claims as claims_module
from ds_agents.checks.claims import (
    GROUNDING_LOCATOR_MAX,
    REPORT_PARSER,
    SENTENCE_BLANK,
    SENTENCE_ITEM,
    SENTENCE_STOP,
    SourceValues,
    anchor_sentences,
    citations_resolve,
    locate,
    match_numbers,
    report_parser,
    source_values,
    strip_urls,
    strip_urls_with_lines,
)
from ds_agents.checks.models import ResolvedSource, StepClaim
from ds_agents.engine.runtime import _Attempt
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import Claim

FIG = "art://demo/run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD/viz.chart.plot/figure"
EMPTY = SourceValues((), (), None)
MARK = "(url removed)"                                   # ruling 16's marker line
BARE = re.compile(r"(?i)(?:\b[a-z][a-z0-9+.\-]{0,31}:)?//[^\s<>\"'`()\[\]|]+|\\\\[^\s<>\"'`()\[\]|]+"
                  r"|\bwww\.[^\s<>\"'`()\[\]|]+")   # S1's bare forms: scheme://, //, \\ and www.
RESULT = {"p": 0.03, "g": 0.6912, "ci": [0.41, 0.97], "n": [500, 500]}


def sha(value) -> str:
    return hashlib.sha256(jcs(value)).hexdigest()


def ref(value, pointer: str = "") -> str:
    return f"art://demo/sha256/{sha(value)}" + (f"#{pointer}" if pointer else "")


def fact(cid: str, value, pointer: str) -> Claim:
    return Claim(id=cid, text=f"claim {cid}", kind="fact", sources=(ref(value, pointer),))


def number(cid: str, stated: float, value, pointer: str) -> Claim:
    return Claim(id=cid, text=f"claim {cid}", kind="number", value=stated, sources=(ref(value, pointer),))


def match(text, claims=(), *, artifacts=(), params=None, request="", prereg_numbers=(), figures=()):
    """`match_numbers` with `SourceValues` built as the contract builds them: only for computed artifact sources (here: the
    `artifacts` given), through `source_values`; the request's numbers are its tokens' values."""
    by_sha = {sha(a): a for a in artifacts}
    sources = {}
    for claim in claims:
        for s in claim.sources:
            head, _, pointer = s.partition("#")
            if s.startswith("art://") and head.rsplit("/", 1)[1] in by_sha:
                sources[s] = source_values(by_sha[head.rsplit("/", 1)[1]], pointer)
    request_numbers = [t.value for t in number_tokens(request) if math.isfinite(t.value)]
    return match_numbers(text, claims, sources, params=params or {}, request_numbers=request_numbers,
                         prereg_numbers=prereg_numbers, figures=figures)


def statuses(m) -> list[tuple[str, str | None, str]]:
    return [(b.text, b.claim_id, b.status) for b in m.bindings]


# --- ruling 7: NumberToken carries M4b's tokenizer ------------------------------------------------------------------------------


def test_a_p_match_with_a_word_operator_or_none_makes_a_p_token_with_no_p_op():
    (token,) = number_tokens("p of 0.05")
    assert (token.p, token.p_op, token.text, token.value) == (True, "", "0.05", 0.05)
    (token,) = number_tokens("(p 0.05)")
    assert (token.p, token.p_op) == (True, "")


@pytest.mark.parametrize("text, op", [("p = 0.03", "="), ("p < .001", "<"), ("p <= 0.05", "<="), ("p ≤ 0.05", "<="),
                                      ("p > 0.05", ">"), ("p ≥ 0.05", ">="), ("p-value: 0.05", ""), ("p ≈ 0.05", "")])
def test_p_op_is_one_of_five_comparators_with_the_unicode_ones_normalised(text, op):
    (token,) = number_tokens(text)
    assert token.p and token.p_op == op


def test_a_token_runs_from_its_sign_through_its_unit_and_number_end_stops_before_the_unit():
    text = "rose −0.35 percentage points; then 2.5e-3 % and 7"
    first, second, third = number_tokens(text)
    assert (first.start, first.end, first.text) == (5, 28, "−0.35 percentage points")
    assert (text[first.start:first.number_end], first.value, first.decimals, first.exponent) == ("−0.35", -0.35, 2, 0)
    assert (first.unit, first.p, first.p_op) == ("pp", False, "")
    assert (second.text, text[second.start:second.number_end], second.unit, second.exponent) == ("2.5e-3 %", "2.5e-3", "%", -3)
    assert (third.text, third.unit) == ("7", "")


def test_a_range_lower_bound_takes_its_upper_bounds_unit():
    tokens = number_tokens("95 % CI −0.07 to +0.77 pp")
    assert [(t.text, t.unit) for t in tokens] == [("95 %", "%"), ("−0.07", "pp"), ("+0.77 pp", "pp")]


def test_traced_by_is_m4bs_tolerance_and_unit_rule_for_one_value():
    (t268,) = number_tokens("2.68")
    (t269,) = number_tokens("2.69")
    (pp,) = number_tokens("0.35 pp")
    (huge,) = number_tokens("1e400")
    assert traced_by(t268, 2.675) and not traced_by(t269, 2.675)
    assert traced_by(pp, 0.0035) and traced_by(pp, 0.35) and not traced_by(pp, 0.0036)
    assert not traced_by(huge, math.inf) and not traced_by(huge, 1e300)


# --- the report parser (the lead's ruling of 2026-11-17, Revision 17 ruling 21's form) ------------------------------------------


def test_report_parser_is_data_and_builds_a_new_instance_on_each_call():
    assert dict(REPORT_PARSER) == {"preset": "commonmark", "options": {"html": False}, "enable": ("table",)}
    a, b = report_parser(), report_parser()
    assert a is not b and a.inline.ruler is not b.inline.ruler and a.core.ruler is not b.core.ruler
    assert not any(isinstance(value, MarkdownIt) for value in vars(claims_module).values())   # no shared instance


WARM = """
import sys, threading
import ds_agents.checks.claims as claims
import mdurl
from mdurl import _decode, _encode

assert {k: len(v) for k, v in _encode.encode_cache.items()} == {mdurl.ENCODE_DEFAULT_CHARS: 128}, list(_encode.encode_cache)
assert {k: len(v) for k, v in _decode.decode_cache.items()} == {mdurl.DECODE_DEFAULT_CHARS + "%": 128}, list(_decode.decode_cache)


def targets():
    out, stack = [], claims.report_parser().parse("x [a](#claim-g) ![f](art://p/r/s/fig) <https://a.invalid/x%3By>")
    while stack:
        token = stack.pop()
        out += [str(v) for k, v in (token.attrs or {}).items() if k in ("href", "src")]
        stack.extend(token.children or ())
    return sorted(out)


sys.setswitchinterval(1e-6)
gate, got = threading.Barrier(8), []
threads = [threading.Thread(target=lambda: (gate.wait(), got.append(targets()))) for _ in range(8)]
for t in threads:
    t.start()
for t in threads:
    t.join()
single = targets()
assert single == ["#claim-g", "art://p/r/s/fig", "https://a.invalid/x%3By"], single
assert got == [single] * 8, got
print("ok")
"""


def test_importing_the_module_fills_mdurls_caches_so_eight_threads_parse_as_one():
    """Ruling 21 (F3), in a fresh interpreter: both keys markdown-it-py uses hold 128 entries after the import, before any
    parse, and eight threads released together, each with its own parser, give the single-thread targets."""
    done = subprocess.run([sys.executable, "-c", WARM], capture_output=True, text=True, timeout=120)
    assert (done.returncode, done.stdout.strip()) == (0, "ok"), done.stderr


def test_match_numbers_takes_figures_as_a_required_keyword():
    """Ruling 16 (V4, K5): `figures: Collection[str]`, keyword-only, no default."""
    figures = inspect.signature(match_numbers).parameters["figures"]
    assert figures.kind is inspect.Parameter.KEYWORD_ONLY and figures.default is inspect.Parameter.empty
    with pytest.raises(TypeError, match="figures"):
        match_numbers("x", [], {}, params={}, request_numbers=[])


def test_rule_3s_sentence_ends_are_public_and_the_private_names_are_gone():
    """The lead's M5-5 build ruling 4: M5-5 imports them; no alias stays."""
    assert [m.end() for m in SENTENCE_BLANK.finditer("a\n \t\nb\r\n\r\nc")] == [5, 10]
    assert [m.group() for m in SENTENCE_STOP.finditer("0.35 is. it? a|b! p < .001 end.")] == [".", "?", "|", "!", "."]
    assert [m.start() for m in SENTENCE_ITEM.finditer("- a\n  12) b\n-c\n1.5 d\n* e")] == [0, 4, 21]
    assert all(name in claims_module.__all__ and isinstance(getattr(claims_module, name), re.Pattern)
               for name in ("SENTENCE_BLANK", "SENTENCE_STOP", "SENTENCE_ITEM"))
    assert not {"_BLANK", "_STOP", "_ITEM"} & set(vars(claims_module))


def test_report_parser_with_html_on_differs_only_in_the_html_option():
    off, on = report_parser(), report_parser(html=True)
    assert off.options["html"] is False and on.options["html"] is True
    assert {**dict(off.options), "html": None} == {**dict(on.options), "html": None}
    assert off.get_active_rules() == on.get_active_rules()


# --- S1 and M5a Revision 17's ruling 16: strip_urls -----------------------------------------------------------------------------


def walk(tokens):
    """Every token of a parse at any depth (an image's children included)."""
    stack = list(tokens)
    while stack:
        token = stack.pop()
        yield token
        stack.extend(token.children or ())


def unclean(markdown: str, figures=()) -> list[str]:
    """What ruling 16's re-check must never find in a `strip_urls` result: a raw-HTML token (html on); a refused target, a
    title or a bare URL in a text token (html off, an image's children included); a refused or titled definition."""
    bad = [t.type for t in walk(report_parser(html=True).parse(markdown)) if t.type in ("html_inline", "html_block")]
    env: dict = {}
    for token in walk(report_parser().parse(markdown, env)):
        if token.type in ("link_open", "image"):
            target = str(token.attrGet("href" if token.type == "link_open" else "src"))
            if target not in figures and not re.fullmatch(r"#claim-[a-z][a-z0-9_]*", target):
                bad.append(target)
            if token.attrGet("title"):
                bad.append("title")
        elif token.type == "text":
            bad += [m.group() for m in BARE.finditer(token.content) if m.group() not in figures]
    for d in (*env.get("references", {}).values(), *env.get("duplicate_refs", ())):
        if d["title"] or (d["href"] not in figures and not re.fullmatch(r"#claim-[a-z][a-z0-9_]*", d["href"])):
            bad.append("definition")
    return bad


def outside_code(markdown: str) -> str:
    """The text the html-off parse shows outside code spans and code blocks, with every target and title (O4)."""
    parts: list[str] = []
    for token in walk(report_parser().parse(markdown)):
        if token.type == "text":
            parts.append(token.content)
        parts += [str(v) for v in (token.attrs or {}).values()]
    return "\n".join(parts)


def holds(markdown: str, figures=()) -> bool:
    """Ruling 16's invariant for a result: it parses clean both ways and `strip_urls` returns it unchanged with count 0."""
    return unclean(markdown, figures) == [] and strip_urls(markdown, figures=figures) == (markdown, 0)


@pytest.mark.parametrize("markdown, out, count", [
    ("![x](&#47;&#47;evil.ex/p?v=0.6912)[^g]", "x\\[^g\\]", 1),
    ("![x](\\/\\/evil.ex/p?v=0.6912)[^g]", "x\\[^g\\]", 1),
    ("![x](&#x2F;&#x2F;evil.ex/p?v=0.6912)[^g]", "x\\[^g\\]", 1),
    ("![x](<//evil.ex/p?v=0.6912>)[^g]", "x\\[^g\\]", 1),
    ("![x][r][^g]\n\n[r]: //evil.ex/p?v=0.6912", "x\\[^g\\]\n\n", 2),          # the image and its definition
    ("See HTTPS://evil.ex/?v=0.6912[^g]", "See \\[^g\\]", 1),
    ("<img src='//evil.ex/?v=0.6912'>[^g]", MARK, 1),                          # raw HTML: its lines, whole
    (f"![c]({FIG}?v=1)[^g]", "c\\[^g\\]", 1),
])
def test_every_s1_form_loses_its_target(markdown, out, count):
    stripped, removed = strip_urls(markdown, figures={FIG})
    assert (stripped, removed) == (out, count)
    assert holds(stripped, {FIG}) and "0.6912" not in stripped and "evil" not in stripped


def test_a_figure_ref_and_a_claim_fragment_stay_exactly():
    text = f"![chart]({FIG}) and [g](#claim-g) and [h](#claim-h_2)"
    assert strip_urls(text, figures={FIG}) == (text, 0)
    assert strip_urls(f"![chart]({FIG})", figures=()) == ("chart", 1)          # not a figure of this step
    assert strip_urls("[x](#claim-X)", figures=()) == ("x", 1)                  # the fragment must fully match
    assert strip_urls("[x](#claim-g?v=0.6912)", figures=()) == ("x", 1)         # a name with a tail is no name


def test_a_link_keeps_its_text_an_image_its_alt_and_an_autolink_goes_whole():
    assert strip_urls("see [effect 0.77](https://example.com/a/0.77?x=3) now", figures=()) == ("see effect 0.77 now", 1)
    assert strip_urls("![a chart](//x.ex/p.png \"t\")", figures=()) == ("a chart", 1)   # a refused target's title goes with it
    assert strip_urls("go <https://e.x/?v=1> now", figures=()) == ("go  now", 1)
    # an autolink to a figures alias is a target that stays (S1), alone and on a line that is rewritten
    assert strip_urls(f"see <{FIG}> here", figures={FIG}) == (f"see <{FIG}> here", 0)
    assert strip_urls(f"<{FIG}> and [x](//e)", figures={FIG}) == (f"<{FIG}> and x", 1)
    assert strip_urls(f"![a <{FIG}> b](//e)", figures={FIG}) == (f"a {FIG} b", 1)
    assert strip_urls(f"see <{FIG}> here", figures=()) == ("see  here", 1)
    assert strip_urls("[x]()", figures=()) == ("x", 1)                          # an empty target is not a kept one


def test_a_refused_definition_loses_its_lines_and_every_link_image_and_definition_counts():
    assert strip_urls("[t][r] and [r]\n\n[r]: https://e.x/a", figures=()) == ("t and r\n\n", 3)
    assert strip_urls("[a]: //x\n[a]: //y\n\n[a]", figures=()) == ("\na", 3)     # a duplicate definition too
    assert strip_urls("> [r]:\n> //e.x\n\nok", figures=()) == ("\nok", 1)
    kept = "[x][r]\n\n[r]: #claim-g"
    assert strip_urls(kept, figures=()) == (kept, 0)


def test_bare_urls_in_text_match_case_insensitively():
    text = "a www.Evil.ex/x b //evil c \\\\\\\\host\\\\s d HTTPS://E.X e Ftp://x.y/0.5 f"   # the text shows \\host\s
    assert strip_urls(text, figures=()) == ("a  b  c  d  e  f", 5)
    assert strip_urls("see WWW.evil.invalid now", figures=()) == ("see  now", 1)
    assert strip_urls("1 // 2 and a/b", figures=()) == ("1 // 2 and a/b", 0)     # no host: not a URL
    assert strip_urls(f"see {FIG} here", figures={FIG}) == (f"see {FIG} here", 0)


def test_nested_constructs_lose_every_refused_target():
    assert strip_urls(f"[![c](//e)](#claim-g) [![d]({FIG})](//f)", figures={FIG}) == (f"[c](#claim-g) ![d]({FIG})", 2)
    assert strip_urls("![a [b](//e) c](//img)", figures=()) == ("a b c", 2)
    # the outer brackets are text, and the text after them holds a URL only once the parser has decoded it
    assert strip_urls("[[b](//e)](&#47;&#47;evil.ex/p?v=0.69)", figures=()) == ("\\[b\\]()", 2)
    deep = "[" * 6 + "b" + "".join(f"](&#47;&#47;e{i})" for i in range(6))
    stripped, removed = strip_urls(f"keep 1\n\n{deep}\n\nkeep 2", figures=())
    assert removed == 6 and holds(stripped) and "e5" not in stripped
    assert stripped.startswith("keep 1\n\n") and stripped.endswith("\n\nkeep 2")


def test_a_rewrite_keeps_each_block_prefix_and_code_and_joins_a_blocks_lines():
    text = ("- item [x](//a)\n  more [y](//b)\n\n> q [z](//c)\n> r\n\n## H [w](//d) ##\n\nsetext [s](//h)\nmore\n===\n\n"
            "| a | [v](//e) |\n|---|---|\n| c\\|d | [u](//f) |\n\n-\t[t](//i) tab\n\n`[t](//g)`\n\n    [c](//j)\n")
    stripped, removed = strip_urls(text, figures=())
    assert stripped == ("- item x more y\n\n> q z r\n\n## H w ##\n\nsetext s more\n===\n\n"
                        "| a | v |\n|---|---|\n| c\\|d | u |\n\n-\tt tab\n\n`[t](//g)`\n\n    [c](//j)\n")
    assert removed == 8 and holds(stripped)                                    # code keeps its text (O4)


def test_a_table_row_is_rewritten_from_every_cell():
    text = "| x[^a] | [v](//e) \\| `a\\|b` |\n|---|---|\n| 1 | 2 |"
    assert strip_urls(text, figures=()) == ("| x\\[^a\\] | v \\| `a\\|b` |\n|---|---|\n| 1 | 2 |", 1)


def test_a_table_row_with_more_cells_than_columns_is_the_marker_line():
    """The parser makes no token for a cell past the table's columns, so no pass sees a target written there, while a
    viewer that reads the row another way would: the row's text outside its cells makes it one marker line."""
    head = "| h |\n|---|\n"
    for row in ("| a | [l](//evil.invalid/q?v=0.6912) ![i](//evil.invalid/i) |", "| a | //evil.invalid/x |", "| a | b |",
                "| | [l](//evil.invalid/q) |", "| a | [l](//evil.invalid/q) a |", "a | x",
                "| a | - |", "| a | 1. |", "| a | > |"):
        stripped, removed = strip_urls(head + row, figures=())
        assert (stripped, removed) == (head + MARK, 1) and holds(stripped)
    assert strip_urls(head + "| [u](//f) | [z](//evil.invalid/e) |", figures=()) == (head + MARK, 2)   # the cell's, the row's
    for text in ("| a | b |\n|---|---|\n| 1 | 2 |\n| 1 |\n| | |\n|  | x |\n1 | 2\n| c\\|d | \\\\ |\n",
                 "> | a | b |\n> |---|---|\n> | 1\t|\t`2` |\n", "- x\n\n  a | b\n  --|--\n  **1** | [y](#claim-g)\n",
                 # a table on a list item's marker line: the marker is the block's prefix, not text outside the cells
                 "- | h | k |\n  |---|---|\n  | a | b |\n", "1. | h | k |\n   |---|---|\n   | a | b |\n",
                 "> - | h |\n>   |---|\n>   | a |\n", "* | h |\n  |---|\n  | a |\n", "10) | h |\n    |---|\n    | a |\n"):
        assert strip_urls(text, figures=()) == (text, 0)                           # a row within its columns stays
    assert strip_urls("- | h |\n  |---|\n  | a | [l](//evil.invalid/q) |\n", figures=()) == (f"- | h |\n  |---|\n{MARK}\n", 1)
    assert strip_urls("- | h |\n  |---|\n  | a | * |\n", figures=()) == (f"- | h |\n  |---|\n{MARK}\n", 1)


def test_a_token_pass_2_cannot_place_becomes_the_marker_line_with_its_count(monkeypatch):
    monkeypatch.setattr(claims_module, "_segments", lambda tokens, lines: {})
    assert strip_urls("keep\n\n[a](//e) [b](//f)\nmore", figures=()) == (f"keep\n\n{MARK}", 2)


def test_a_rewrite_writes_decoded_text_escaped():
    assert strip_urls("&lt;img src=x onerror=y&gt; [a](//evil.invalid/q)", figures=()) == ("&lt;img src=x onerror=y&gt; a", 1)
    assert strip_urls("a \\[b\\] \\\\ c &amp; d `` ` `` [x](//e)", figures=()) == ("a \\[b\\] \\\\ c &amp; d `` ` `` x", 1)
    assert strip_urls("a\\\nb  \nc [x](//e)", figures=()) == ("a b c x", 1)      # a break is a space


def test_crlf_and_nul_stay_outside_a_rewritten_block():
    assert strip_urls("a\r\n\r\n[x](//e)\r\n\r\nb\0", figures=()) == ("a\r\n\r\nx\r\n\r\nb\0", 1)
    assert strip_urls("a\r\n[x](//e)\r\nb", figures=()) == ("a x b", 1)


def test_raw_html_goes_first_by_whole_lines_and_counts_each_token():
    assert strip_urls("The model's R<sup>2</sup> was 0.81[^r2].", figures=()) == (MARK, 2)
    assert strip_urls("a\n\n<div>\nx\n</div>\n\nb", figures=()) == (f"a\n\n{MARK}\n\nb", 1)
    assert strip_urls("- item\n  <i>y</i>\n- two", figures=()) == (f"{MARK}\n- two", 2)
    assert strip_urls("| a | <b>x</b> |\n|---|---|\n| c | d |", figures=()) == (f"{MARK}\n|---|---|\n| c | d |", 2)
    assert strip_urls("Intro.\n\n<!-- x\nmore 0.5", figures=()) == (f"Intro.\n\n{MARK}", 1)   # unclosed: to the end
    assert strip_urls('<x y="[l](//evil.invalid/q)">[^g]', figures=()) == (MARK, 1)   # no link is read out of a tag
    quote = "> The lift was 0.69[^g] <img\n> src='&#47;&#47;evil.invalid/p?v=0.69'> here."   # R1-3
    assert strip_urls(quote, figures=()) == (MARK, 1)
    assert strip_urls(f"![a <b>x</b>]({FIG})", figures={FIG}) == (MARK, 2)       # at any depth: inside a kept image's alt


@pytest.mark.parametrize("text", [">- <!t\n>", ">- <!DOCTYPE html\n>"])
def test_a_raw_html_block_in_a_list_at_the_end_of_a_text_with_no_last_line_break_is_removed(text):
    """markdown-it-py 4.3.0's html-on parse of such a text raises IndexError; `strip_urls` still gives the marker line."""
    assert strip_urls(text, figures=()) == (MARK, 1)
    m = match_numbers(f"The mean was 0.5.\n\n{text}", [], {}, params={}, request_numbers=[], figures=())
    assert m.untraced == ("0.5", "<url removed>")


def test_the_marker_line_is_plain_text_html_on_or_off():
    for text in (MARK, f"a\n\n{MARK}\n\n- x\n- y", f"para\n{MARK}"):
        assert holds(text)


def test_a_title_goes_from_a_target_that_stays_and_counts():
    assert strip_urls('[why](#claim-g "&#97;bcdefgh12345678")', figures=()) == ("[why](#claim-g)", 1)
    assert strip_urls(f'![c]({FIG} "t")', figures={FIG}) == (f"![c]({FIG})", 1)
    assert strip_urls('[x][r]\n\n[r]: #claim-g "t"', figures=()) == ("[x](#claim-g)\n\n", 2)   # the link's and the definition's
    assert strip_urls("ok\n\n[r]: #claim-g 't'", figures=()) == ("ok\n\n", 1)    # a titled definition nothing uses
    assert strip_urls('[a](//e "t") [b](#claim-g "u")', figures=()) == ("a [b](#claim-g)", 2)


def test_a_target_nested_in_an_images_alt_is_a_target_like_any_other():
    nested = f'![a [x](//evil.invalid/q?v=0.6912 "t") b]({FIG})'               # (H): one removal, the title with its target
    assert strip_urls(nested, figures={FIG}) == (f"![a x b]({FIG})", 1)
    assert strip_urls(f'![a [x](#claim-g "t") b]({FIG})', figures={FIG}) == (f"![a x b]({FIG})", 1)
    assert strip_urls(f"![a ![b](//e) www.evil.invalid c]({FIG})", figures={FIG}) == (f"![a b  c]({FIG})", 2)
    kept = f"![a [x](#claim-g) b]({FIG})"
    assert strip_urls(kept, figures={FIG}) == (kept, 0)


@pytest.mark.parametrize("markdown, out, count", [
    ("The lift ww[](//e.invalid/x)w.evil.invalid/p?v=0.6912 here.", MARK, 2),             # (E): the rewrite joins `www.`
    ("www[.x.invalid/p?v=0.6912](//evil.invalid/q)", MARK, 2),                              # (F)
    ("![](//evil.invalid/a)- x\n\n    ![y](&#47;&#47;evil.invalid/p?v=0.6912)", f"- x\n\n{MARK}", 2),   # (C): code turns live
    ("![](//evil.invalid/a)```\n\n```\n![y](//evil.invalid/q?v=0.6912)\n```", f"```\n\n```\n{MARK}\n```", 2),   # (B)
])
def test_the_recheck_turns_what_a_rewrite_brought_to_life_into_the_marker_line(markdown, out, count):
    assert strip_urls(markdown, figures=()) == (out, count)
    assert holds(out) and "evil" not in out


def test_a_result_a_third_check_finds_unclean_is_the_one_marker_line(monkeypatch):
    monkeypatch.setattr(claims_module, "_raw_html", lambda text, lines: [(0, 1, 1)])   # a check that never comes back clean
    assert strip_urls("one\n\ntwo\n\nthree", figures=()) == (MARK, 4)           # pass (1), two repairs, then fail closed
    m = match_numbers("one 1.5\n\ntwo", [], {}, params={}, request_numbers=[], figures=())
    assert (m.bindings, m.untraced, m.cut_text) == ((), ("<url removed>",) * 4, MARK)   # K7: no number, so no list


@pytest.mark.parametrize("text, cut", [
    ("lift !0.5(https:evil.invalid/p.png) b", f"lift !{REMOVED}\\(https:evil.invalid/p.png) b"),
    ("0.5: https:evil.invalid/x\n\nThe lift was 0.7 here and !0.8 there.",
     f"{REMOVED}\\: https:evil.invalid/x\n\nThe lift was {REMOVED} here and !{REMOVED} there."),
    ("0.5: <https:evil.invalid/x y> 'ttl'", f"{REMOVED}\\: <https:evil.invalid/x y> 'ttl'"),
    ('a 0.5(#claim-g "t") b', f'a {REMOVED}\\(#claim-g "t") b'),
    ("The mean was 3.2(SD) and g = 0.69[^g].", f"The mean was {REMOVED}\\(SD) and g = {REMOVED}[^g]."),
    ("`f 0.5(x)` and\n\n    0.5: y", f"`f {REMOVED}(x)` and\n\n    {REMOVED}: y"),      # code makes no link: as written
])
def test_a_marker_never_makes_a_link_an_image_or_a_definition_of_the_text_after_it(text, cut):
    """Ruling 16's K7 for every report: the marker ends in `]`, so a `(` or `:` right after a cut number would give the
    cut text a target that the report never held. It is written escaped, and the cut text is clean."""
    assert strip_urls(text, figures={FIG}) == (text, 0)                         # the report holds no target
    m = match_numbers(text, [], {}, params={}, request_numbers=[], figures={FIG})
    body, _, listed = m.cut_text.partition("\n\n## Numbers removed\n\n")
    assert body == cut and listed and "<url removed>" not in m.untraced
    assert strip_urls(m.cut_text, figures={FIG}) == (m.cut_text, 0) and holds(m.cut_text, {FIG})
    html = report_parser().render(m.cut_text)
    assert "src=" not in html and "href=" not in html and "title=" not in html


def test_a_cut_text_goes_through_rule_1_once_more_so_it_is_clean_whatever_its_markers_make(monkeypatch):
    # the pass keeps what rule 1 keeps: a figure image and an alias autolink beside a cut number
    m = match_numbers(f"![c]({FIG}) and <{FIG}> here.\n\nThe mean was 0.5.\n", [], {}, params={}, request_numbers=[],
                      figures={FIG})
    assert f"![c]({FIG}) and <{FIG}> here." in m.cut_text and m.untraced == ("0.5",)
    # real text reaches it: a number markdown reads as a nested list marker is a number token, and cutting it ends the
    # list, so the indented code the item held (kept by O4) becomes a paragraph with a live target
    for text in ("- 1.     ![a](https:evil.invalid/x.png)\n", "> 1.     0.5(https:evil.invalid/x)\n"):
        assert strip_urls(text, figures={FIG}) == (text, 0)
        m = match_numbers(text, [], {}, params={}, request_numbers=[], figures={FIG})
        assert strip_urls(m.cut_text, figures={FIG}) == (m.cut_text, 0) and "<url removed>" in m.untraced
        html = report_parser().render(m.cut_text)
        assert "src=" not in html and "href=" not in html
    monkeypatch.setattr(claims_module, "REMOVED", "<b>cut</b>")                 # a marker that is raw HTML
    m = match_numbers("ok\n\nThe mean was 0.5 here.", [], {}, params={}, request_numbers=[], figures=())
    assert m.cut_text == f"ok\n\n{MARK}\n\n## Numbers removed\n\n- 0.5\n" and holds(m.cut_text)
    assert m.untraced == ("0.5", "<url removed>", "<url removed>")              # each removal there is counted, at the end


def test_strip_urls_with_lines_gives_each_line_of_the_stripped_text_its_line_of_the_report():
    assert "strip_urls_with_lines" in claims_module.__all__ and strip_urls_with_lines.__doc__
    for text, lines in (("a\n\nb 1.5\n", (1, 2, 3, 4)),                           # nothing removed: line for line
                        ("", (1,)),
                        ("<div>\nx\n</div>\n\nmean 0.5\n", (1, 4, 5, 6)),         # a marker line is its block's first line
                        ("A [w](//e.invalid)\nsecond\n\nthird\n", (1, 3, 4, 5)),    # a rewritten block too
                        ("a\n\n[r]: //e.invalid\n\nb\n", (1, 2, 4, 5, 6)),        # a definition's line is gone
                        ("//[a](//evil.invalid/q)\nb\n\nc\n", (1, 3, 4, 5)),       # through the re-check's marker line
                        ("A [w](//e.invalid)\rsecond\r\rThe mean was 0.5.\r", (1, 3, 4, 5))):   # CR line ends count too
        stripped, count, rows = strip_urls_with_lines(text, figures=())
        assert (stripped, count) == strip_urls(text, figures=()) and rows == lines
        assert len(rows) == len(re.split(r"\r\n?|\n", stripped))
    assert strip_urls_with_lines(f"![c]({FIG})\n![d](//e)\n", figures={FIG}) == (f"![c]({FIG}) d\n", 1, (1, 3))


def test_a_text_that_failed_closed_is_line_1_in_the_map(monkeypatch):
    monkeypatch.setattr(claims_module, "_raw_html", lambda text, lines: [(0, 1, 1)])   # a check that never comes back clean
    assert strip_urls_with_lines("one\n\ntwo", figures=()) == (MARK, 4, (1,))
    assert strip_urls_with_lines("one\n\ntwo\n\nthree", figures=()) == (MARK, 4, (1,))


def test_strip_urls_is_deterministic_and_stable_on_its_own_result():
    text = (f"# T [a](//e \"t\")\n\n<b>x</b> 1.5\n\n- ![c]({FIG} 't') www.evil.invalid\n\n[r]: //x\n\n```\n<i>\n```\n")
    first = strip_urls(text, figures={FIG})
    assert first == strip_urls(text, figures={FIG}) and first[1] == 6
    assert first[0] == f"# T a\n\n{MARK}\n\n- ![c]({FIG}) \n\n\n```\n<i>\n```\n" and holds(first[0], {FIG})


# --- ruling 9: source values, one pointer walk ----------------------------------------------------------------------------------


class _Blobs:
    def __init__(self, data: dict[str, bytes]) -> None:
        self.data = data

    async def get_bytes(self, sha256: str) -> bytes:
        return self.data[sha256]


async def test_source_values_walks_a_pointer_exactly_as_the_runtimes_resolver_does():
    fixture = {"a": 1.5, "a/b": 2.5, "~1": 3.5, "00": 4.5, "-": 5.5, "1e3": 6.5, "l": [10.5, 11.5]}
    blob = jcs(fixture)
    stub = SimpleNamespace(ctx=SimpleNamespace(blobs=_Blobs({sha(fixture): blob})))
    pointers = ["/a", "/a~1b", "/~01", "/0", "/00", "/-", "/" + "1" * 15, "/" + "1" * 16, "/1e3", "/zz", "/a/x"]
    for pointer in [*pointers, *("/l" + p for p in pointers), "/l/0", "/l/1", "/l/2"]:
        runtime_finds = await _Attempt.json_at(stub, sha(fixture), pointer) is None
        assert runtime_finds == (source_values(fixture, pointer) != EMPTY), pointer
    assert source_values(fixture, "/~01").values == (3.5,)                       # ~1 is decoded before ~0
    assert source_values(fixture, "").values == (1.5, 2.5, 3.5, 4.5, 5.5, 6.5, 10.5, 11.5)   # the whole artifact
    assert source_values(fixture, "a") == EMPTY                                  # not a pointer: fail closed


def test_locate_is_the_one_pointer_walker_and_finds_a_value_exactly_when_source_values_does():
    """M5a Revision 18's ruling 31, over M5-2 ruling 9's pointer cases."""
    fixture = {"a": 1.5, "a/b": 2.5, "~1": 3.5, "00": 4.5, "-": 5.5, "1e3": 6.5, "l": [10.5, 11.5], "o": {"k": [True, None]}}
    pointers = ["/a", "/a~1b", "/~01", "/0", "/00", "/01", "/-", "/" + "1" * 15, "/" + "1" * 16, "/1e3", "/zz", "/a/x", "/%61"]
    for pointer in ["", "a", *pointers, *("/l" + p for p in pointers), "/l/0", "/l/1", "/l/2", "/o", "/o/k/1"]:
        found, value = locate(fixture, pointer)
        assert found == (source_values(fixture, pointer) != EMPTY) or pointer in ("/o", "/o/k/1"), pointer
        assert found or value is None, pointer
    assert locate(fixture, "") == (True, fixture)                                # "" is the whole value
    assert locate(fixture, "/~01") == (True, 3.5) and locate(fixture, "/a~1b") == (True, 2.5)   # ~1 before ~0
    assert locate(fixture, "/l/1") == (True, 11.5) and locate(fixture, "/l/01") == (False, None)
    assert locate(fixture, "/01") == (False, None) and locate(fixture, "/%61") == (False, None)   # no percent-decoding
    assert locate(fixture, "/o") == (True, {"k": [True, None]})                  # found, with no number in it
    assert locate(fixture, "/o/k/1") == (True, None)                             # a JSON null that is there
    assert locate(fixture, "a") == (False, None) and locate(7, "/x") == (False, None)
    assert "locate" in claims_module.__all__


def test_source_values_walks_through_locate(monkeypatch):
    seen: list[str] = []
    real = claims_module.locate

    def spy(value, pointer):
        seen.append(pointer)
        return real(value, pointer)

    monkeypatch.setattr(claims_module, "locate", spy)
    assert source_values({"a": {"p": 0.2}}, "/a/p").p_values == (0.2,) and seen == ["/a/p"]


def test_source_values_fields():
    assert source_values(RESULT, "/g") == SourceValues((0.6912,), (), None, scalar=True)     # ruling 41: no p under /g
    assert source_values(RESULT, "/p") == SourceValues((0.03,), (0.03,), 0.03, scalar=True)   # a p anchor at /p traces
    assert source_values(RESULT, "/ci") == SourceValues((0.41, 0.97), (), None, array_len=2)
    assert source_values({"n": {"control": 500, "treatment": 520}}, "/n") == SourceValues((500.0, 520.0), (), None)
    assert source_values({"ci": [0.1, 0.2], "ci_level": 0.95, "p": True}, "") == SourceValues((0.1, 0.2, 0.95), (), None, 0.95)
    assert source_values({"tests": [{"p": 0.01, "t": 2.0}], "srm_p": 0.4}, "").p_values == (0.01, 0.4)
    assert source_values({"x": [[1, 2]], "y": [], "z": [1, "a"], "w": [True]}, "/x").array_len is None
    assert all(source_values({"y": [], "z": [1, "a"], "w": [True]}, p).array_len is None for p in ("/y", "/z", "/w"))
    assert source_values({"a": [[[[[[[1]]]]]]], "b": [[[[[2]]]]]}, "").values == (2.0,)     # depth <= 6 below the locator
    assert len(source_values({"x": list(range(2500))}, "/x").values) == 2000
    assert source_values({"n": 10 ** 400, "m": 1}, "").values == (1.0,)


# --- rules 2 to 6 ---------------------------------------------------------------------------------------------------------------


def test_an_anchor_binds_the_last_token_before_it_after_the_previous_anchor():
    m = match("p = 0.03[^p] and g = 0.6912[^g].", [fact("p", RESULT, "/p"), fact("g", RESULT, "/g")], artifacts=[RESULT])
    assert statuses(m) == [("0.03", "p", "traced"), ("0.6912", "g", "traced")]
    m = match("0.41 0.97[^ci] 0.6912[^g]", [fact("ci", RESULT, "/ci"), fact("g", RESULT, "/g")], artifacts=[RESULT])
    assert statuses(m) == [("0.41", "ci", "traced"), ("0.97", "ci", "traced"), ("0.6912", "g", "traced")]


@pytest.mark.parametrize("text", ["0.41. Then 0.97[^ci]", "| 0.41 | 0.97[^ci] |", "- 0.41\n- 0.97[^ci]", "0.41\n\n0.97[^ci]"])
def test_an_array_anchor_binds_only_within_its_sentence(text):
    m = match(text, [fact("ci", RESULT, "/ci")], artifacts=[RESULT])
    assert statuses(m) == [("0.41", None, "untraced"), ("0.97", "ci", "traced")]


def test_a_fact_claim_traces_only_a_scalar_or_an_all_numeric_array():
    m = match("g 0.6912[^g]. n 500[^n].", [fact("g", RESULT, ""), fact("n", {"n": {"a": 500}}, "/n")],
              artifacts=[RESULT, {"n": {"a": 500}}])
    assert statuses(m) == [("0.6912", "g", "untraced"), ("500", "n", "untraced")]


def test_a_number_claim_states_a_leaf_traces_its_tokens_and_a_coarse_locator_traces_nothing():
    m = match("g = 0.69[^g], h = 0.68[^h], k = 0.5[^k].",
              [number("g", 0.6912, RESULT, "/g"), number("h", 0.6912, RESULT, "/g"), number("k", 0.5, RESULT, "/g")],
              artifacts=[RESULT])
    assert statuses(m) == [("0.69", "g", "traced"), ("0.68", "h", "untraced"), ("0.5", "k", "untraced")]
    assert m.false_claims == ("k",) and m.coarse == ()
    wide = {"x": list(range(1, GROUNDING_LOCATOR_MAX + 2))}
    m = match("c 3[^c]", [number("c", 3, wide, "/x")], artifacts=[wide])
    assert statuses(m) == [("3", "c", "untraced")] and m.coarse == ("c",) and m.false_claims == ()
    m = match("0.41 to 0.99[^ci]", [number("ci", 0.41, RESULT, "/ci")], artifacts=[RESULT])
    assert statuses(m) == [("0.41", "ci", "traced"), ("0.99", "ci", "untraced")]
    m = match("0.40 to 0.97[^ci]", [number("ci", 0.5, {"ci": [0.4, 0.97, 0.5]}, "/ci")], artifacts=[{"ci": [0.4, 0.97, 0.5]}])
    assert m.untraced == ("0.40", "0.97")                    # no bound token prints the claim's value


def test_an_evidence_source_never_traces_a_number_and_neither_does_an_unbuilt_source():
    bundle_ref = f"evidence:{'a' * 64}:item_1"
    claim = Claim(id="g", text="g", kind="fact", sources=(bundle_ref,))
    m = match_numbers("Hedges g = 0.6912[^g]", [claim], {bundle_ref: SourceValues((0.6912,), (), None, scalar=True)},
                      params={}, request_numbers=[], figures=())
    assert statuses(m) == [("0.6912", "g", "untraced")] and m.untraced == ("0.6912",)
    m = match("Hedges g = 0.6912[^g]", [fact("g", RESULT, "/g")])               # an artifact.write body: no SourceValues
    assert statuses(m) == [("0.6912", "g", "untraced")]


def test_unknown_anchors_bind_and_an_anchor_inside_code_is_ignored():
    m = match("x 0.5[^zz] y 0.6[^zz] and 0.7 `[^yy]` and\n```\n[^ww]\n```\n", [])
    assert m.unknown_anchors == ("zz",)
    assert statuses(m) == [("0.5", "zz", "untraced"), ("0.6", "zz", "untraced"), ("0.7", None, "untraced")]


def test_a_number_in_code_is_traced_or_cut_as_at_t1():
    m = match("The mean was `7319.86`.", [])
    assert m.untraced == ("7319.86",)
    assert m.cut_text == f"The mean was `{REMOVED}`.\n\n## Numbers removed\n\n- 7319.86\n"


def test_a_param_literal_needs_its_key_as_a_word_in_the_sentence():
    params = {"stats.ab_test": {"n": 40, "alpha": 0.05, "planned_ratios": [0.5, 0.5]}}
    m = match("n = 40 users. And 40 more. The planned ratios were 0.5 and 0.5. α = 0.05. Alpha 0.05.", params=params)
    assert [b.status for b in m.bindings] == ["literal", "untraced", "literal", "literal", "literal", "literal"]


def test_inside_pre_registration_any_param_or_prereg_number_is_literal_and_outside_it_is_not():
    text = "## Pre-registration\n\nWe lock 0.8 and 0.05.\n\n## Result\n\nWe saw 0.8 and 0.05."
    m = match(text, params={"power": 0.8}, prereg_numbers=(0.05,))
    assert [b.status for b in m.bindings] == ["literal", "literal", "untraced", "untraced"]


def test_a_level_before_ci_is_literal_only_with_its_next_anchors_ci_level():
    md_result = {"mean_difference": 0.35, "ci": [0.11, 0.59], "ci_level": 0.95}
    claims = [fact("md", md_result, "/mean_difference"), fact("ci", md_result, "/ci")]
    m = match("Mean difference 0.35[^md] (95% CI 0.11 to 0.59)[^ci].", claims, artifacts=[md_result])
    assert [b.status for b in m.bindings] == ["traced", "literal", "traced", "traced"]
    bare = {"mean_difference": 0.35, "ci": [0.11, 0.59]}
    claims = [fact("md", bare, "/mean_difference"), fact("ci", bare, "/ci")]
    m = match("Mean difference 0.35[^md] (95% CI 0.11 to 0.59)[^ci].", claims, artifacts=[bare])
    assert [b.status for b in m.bindings] == ["traced", "untraced", "traced", "traced"]


def test_the_first_matching_case_wins_so_a_param_literal_is_no_request_literal():
    m = match("alpha was 0.05 and the lift 12%.", params={"alpha": 0.05}, request="alpha 0.05? lift 12%?")
    assert [b.status for b in m.bindings] == ["literal", "literal"] and m.request_literals == ("12%",)


def test_a_p_token_is_never_literal():
    m = match("p = 0.05 and alpha p 0.05", params={"alpha": 0.05}, request="p = 0.05")
    assert m.untraced == ("0.05", "0.05") and m.request_literals == ()


def test_untraced_entries_are_in_text_order_and_cut_text_lists_them():
    m = match("a 1.5 then ![x](//e) and 2.5 %", [])
    assert m.untraced == ("1.5", "<url removed>", "2.5")
    # K7 (M5a Revision 17's ruling 16): the list prints number tokens only; `- <url removed>` would be raw HTML
    assert m.cut_text == f"a {REMOVED} then x and {REMOVED} %\n\n## Numbers removed\n\n- 1.5\n- 2.5\n"
    assert strip_urls(m.cut_text, figures=()) == (m.cut_text, 0)
    only = match("see ![x](//e) here", [])                  # a removed URL and no untraced number: no list at all
    assert (only.untraced, only.cut_text) == (("<url removed>",), "see x here")
    assert match("a figure ![c](" + FIG + ") here", figures={FIG}).untraced == ()
    assert match("a figure ![c](" + FIG + ") here").untraced == ("<url removed>",)
    clean = match("no numbers here")
    assert (clean.cut_text, clean.untraced, clean.bindings) == ("no numbers here", (), ())


def test_bindings_offsets_are_in_the_text_after_url_removal():
    m = match("![x](//e) g 0.6912[^g]", [fact("g", RESULT, "/g")], artifacts=[RESULT])
    (b,) = m.bindings
    assert (b.start, b.end, b.text) == (4, 10, "0.6912") and "x g 0.6912[^g]"[b.start:b.end] == "0.6912"


# --- 6.6: citations_resolve -----------------------------------------------------------------------------------------------------


def test_citations_resolve_lists_each_source_that_did_not_resolve():
    good = ResolvedSource(ref=ref(RESULT, "/g"), sha256=sha(RESULT), kind="artifact", locator="/g")
    written = ResolvedSource(ref=ref({"x": 1}), sha256=sha({"x": 1}), kind="artifact", problem="not_cell_derived")
    absent = ResolvedSource(ref=ref(RESULT, "/zz"), sha256=None, kind="artifact", locator="/zz", problem="pointer_absent")
    generated = ResolvedSource(ref=f"evidence:{'b' * 64}:i1", sha256=None, kind="evidence", locator="i1",
                               problem="evidence_generated")
    other_run = ResolvedSource(ref="art://demo/run_01JCX8Z4M6Q9R2T5V7W0Y3A1BE/stats.x.y/result", sha256=None, kind="artifact",
                               problem="unknown_artifact")
    odd = ResolvedSource(ref=ref({"y": 2}), sha256=sha({"y": 2}), kind="artifact", problem="some_new_code")
    claims = (StepClaim(claim=Claim(id="a", text="a", kind="fact", sources=(good.ref, written.ref, absent.ref)),
                        sources=(good, written, absent)),
              StepClaim(claim=Claim(id="b", text="b", kind="fact", sources=(generated.ref, other_run.ref, odd.ref)),
                        sources=(generated, other_run, odd)))
    assert citations_resolve(claims) == (("a", absent), ("b", generated), ("b", other_run), ("b", odd))
    assert citations_resolve(()) == ()


# --- S1's time rule, restated by the lead (2026-11-17) -------------------------------------------------------------------------


def _run(unit: str, n: int) -> str:
    return (unit * (n // len(unit) + 1))[:n]


def _cost(text: str) -> float:
    t0 = time.perf_counter()
    strip_urls(text, figures=())
    match_numbers(text, [], {}, params={}, request_numbers=[], figures=())
    return time.perf_counter() - t0


@pytest.mark.parametrize("unit", ["[", "](", "\\", "&#", "`"])
def test_strip_urls_and_match_numbers_scale_linearly_on_adversarial_runs(unit, record_property):
    small, large = _cost(_run(unit, 20_000)), _cost(_run(unit, 200_000))
    if unit == "[":
        t0 = time.perf_counter()
        MarkdownIt("commonmark", {"html": False}).enable("table").parse(_run("[", 200_000))
        record_property("markdown_it_one_parse_200k_brackets_s", round(time.perf_counter() - t0, 3))
    record_property(f"cost_{len(unit)}_{ord(unit[0])}", (round(small, 3), round(large, 3)))
    assert large <= 20 * max(small, 0.1), (unit, small, large)


# --- M5a Revision 18's ruling 41: p_primary follows the claim's pointer ---------------------------------------------------------

R41 = {"p": 0.01, "secondary": {"conv_7d": {"lift": 0.02, "p": 0.30}}}


def test_p_primary_is_the_top_level_p_only_for_the_whole_artifact():
    assert source_values(R41, "").p_primary == 0.01
    assert source_values(R41, "/p").p_primary == 0.01                           # the pointer's own last key
    assert source_values(R41, "/secondary/conv_7d/p").p_primary == 0.30
    assert source_values(R41, "/secondary/conv_7d/lift").p_primary is None
    assert source_values(R41, "/secondary/conv_7d").p_primary == 0.30           # the one leaf under a key exactly `p`
    assert source_values(R41, "/secondary").p_primary == 0.30
    assert source_values(R41, "/nope").p_primary is None


def test_p_primary_at_a_pointer_needs_exactly_one_leaf_under_a_key_exactly_p():
    two = {"a": {"x": {"p": 0.1}, "y": {"p": 0.2}}, "p": 0.01}
    assert source_values(two, "/a").p_primary is None and source_values(two, "/a/x").p_primary == 0.1
    assert source_values({"t": {"p": [0.1, 0.2]}}, "/t").p_primary is None       # two leaves under one `p`
    assert source_values({"t": {"p": {"raw": 0.1}}}, "/t").p_primary == 0.1      # under it at any depth
    other = {"t": {"p_value": 0.1, "pvalue": 0.2, "srm_p": 0.3}, "p": 0.01}
    assert source_values(other, "/t").p_primary is None                          # M4b 6.3: only a key exactly `p`
    assert source_values(other, "/t").p_values == (0.1, 0.2, 0.3)
    assert all(source_values(other, f"/t/{k}").p_primary is None for k in other["t"])
    assert source_values({"p": True, "q": {"p": "0.1"}}, "/q").p_primary is None


def test_an_inequality_p_no_longer_traces_through_the_top_level_p_of_another_metric():
    """R3-M2's probe: `p < .05` bound to a secondary metric whose own p is 0.30, beside a primary p of 0.01."""
    for pointer, status in (("/secondary/conv_7d/p", "untraced"), ("/secondary/conv_7d/lift", "untraced"), ("/p", "traced")):
        m = match("p < .05[^c]", [fact("c", R41, pointer)], artifacts=[R41])
        assert [b.status for b in m.bindings] == [status], pointer


# --- M5a Revision 18's ruling 34: anchor_sentences ------------------------------------------------------------------------------

TABLE = "| Metric | Value |\n|---|---|\n| Relative lift | 0.5 pp[^c1] |\n"


def test_anchor_sentences_gives_the_published_sentence_without_its_anchor():
    text = "Intro.\n\nTreatment caused a 0.5 pp lift[^c1] for every user. Nothing else[^c2] moved!  Later, 0.5 again[^c1].\n"
    assert anchor_sentences(text, figures=()) == {
        "c1": ("Treatment caused a 0.5 pp lift for every user.", "Later, 0.5 again."), "c2": ("Nothing else moved!",)}
    assert anchor_sentences("No anchor at all: 0.5.\n", figures=()) == {}
    assert "anchor_sentences" in claims_module.__all__


def test_anchor_sentences_one_entry_per_sentence_and_every_anchor_removed():
    text = "The lift[^a] was 0.5[^b] twice[^a]. Then `[^a]` in code only.\n"
    assert anchor_sentences(text, figures=()) == {"a": ("The lift was 0.5 twice.",), "b": ("The lift was 0.5 twice.",)}
    assert anchor_sentences("Hedges g was 0.6912 `[^g]`.", figures=()) == {}      # an anchor in code is no anchor
    assert anchor_sentences("Kept `[^x]` code[^g].", figures=()) == {"g": ("Kept `[^x]` code.",)}
    assert anchor_sentences("```\n0.5[^g]\n```\n", figures=()) == {}


def test_anchor_sentences_cuts_as_match_numbers_cuts_a_list_item_and_a_blank_line():
    text = "- The lift was 0.5 pp[^c1]\n- The p was 0.03[^c2]\n\nA paragraph[^c3]\n\nanother one\n"
    assert anchor_sentences(text, figures=()) == {
        "c1": ("- The lift was 0.5 pp",), "c2": ("- The p was 0.03",), "c3": ("A paragraph",)}


def test_anchor_sentences_reads_the_text_strip_urls_leaves():
    text = f"See [the site](//evil.invalid/q) for 0.5[^c1].\n\n![c]({FIG}) shows it[^c2].\n"
    out = anchor_sentences(text, figures={FIG})
    assert set(out) == {"c2"} and "evil" not in repr(out)                        # the rewritten line's anchor is escaped
    assert out["c2"] == (f"![c]({FIG}) shows it.",)


def test_anchor_sentences_table_row_rule():
    """R18-M3: an anchor in a cell gives the header row and its row as cells joined by ` | `, never the delimiter row."""
    assert anchor_sentences(TABLE, figures=()) == {"c1": ("Metric | Value\nRelative lift | 0.5 pp",)}
    header = "| Metric[^h] | Value |\n|:--|--:|\n| Relative lift | 0.5 pp |\n"
    assert anchor_sentences(header, figures=()) == {"h": ("Metric | Value",)}     # the header row alone
    two = "| Metric | Value | CI |\n|---|---|---|\n| Lift[^c1] | 0.5 pp[^c1] | 0.1 to 0.9[^c2] |\n| p | 0.03[^c1] | |\n"
    assert anchor_sentences(two, figures=()) == {
        "c1": ("Metric | Value | CI\nLift | 0.5 pp | 0.1 to 0.9", "Metric | Value | CI\np | 0.03 | "),
        "c2": ("Metric | Value | CI\nLift | 0.5 pp | 0.1 to 0.9",)}               # one row, one entry per anchor id
    coded = "| Metric | Value |\n|---|---|\n| `[^x]` a\\|b | 0.5[^c1] |\n\nAfter the table[^c1].\n"
    assert anchor_sentences(coded, figures=()) == {"c1": ("Metric | Value\n`[^x]` a|b | 0.5", "After the table.")}
    assert anchor_sentences("| a | b |\n|---|---|\n| `[^g]` | 1 |\n", figures=()) == {}


# --- the review of M5-4's prerequisites (2026-11-18) ----------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["p_value", "pvalue", "srm_p"])
def test_a_p_value_pvalue_or_name_p_key_alone_never_gives_p_primary(key):
    """Ruling 41's last sentence (reviews A1 and B4): one leaf, so the exactly-one rule cannot hide the key rule."""
    for value in ({"t": {key: 0.1}}, {"t": {key: 0.1}, "p": 0.01}):
        out = source_values(value, "/t")
        assert out.p_primary is None and out.p_values == (0.1,), value
        assert source_values(value, f"/t/{key}").p_primary is None


def test_only_the_pointers_last_key_counts_as_its_own_p_key():
    """Review A2: `the pointer's own last key included` is the last reference token only (the reading that fails closed)."""
    assert source_values({"p": {"raw": 0.1}}, "/p/raw").p_primary is None
    assert source_values({"p": [0.1]}, "/p/0").p_primary is None
    assert source_values({"p": {"raw": 0.1}}, "/p").p_primary == 0.1 and source_values({"p": [0.1]}, "/p").p_primary == 0.1


def test_locate_refuses_a_pointer_with_no_leading_slash_even_when_its_tail_is_a_key():
    """Review A4: `ab` must not resolve to the value at `/b`."""
    assert locate({"b": 1}, "ab") == (False, None) and source_values({"b": 1}, "ab") == EMPTY
    assert locate({"b": 1}, "/b") == (True, 1)


def test_anchor_sentences_a_second_table_has_its_own_header_and_a_cell_is_stripped_after_its_anchor_goes():
    """Review A3 (R18-M3): a row never reaches the judge under another table's header."""
    text = "| A | B |\n|---|---|\n| a1[^y] | b1 |\n\nBetween.\n\n| C[^h] | D |\n|---|---|\n| c1 [^x] | d1 |\n"
    assert anchor_sentences(text, figures=()) == {"y": ("A | B\na1 | b1",), "h": ("C | D",), "x": ("C | D\nc1 | d1",)}


def test_anchor_sentences_an_anchor_after_the_full_stop_takes_the_previous_sentence_of_its_paragraph():
    """The lead's ruling A5 (2026-11-18, review A5): an anchor whose own sentence is empty after stripping belongs to the
    previous sentence of the same paragraph; with none the entry is dropped (M5-4 falls back to `Claim.text`). A
    footnote-definition line gives no entry."""
    assert anchor_sentences("The lift was 0.5 pp. [^c1]\n", figures=()) == {"c1": ("The lift was 0.5 pp.",)}
    assert anchor_sentences("Intro. The lift was 0.5 pp.\n[^c1] [^c2]\n", figures=()) == {
        "c1": ("The lift was 0.5 pp.",), "c2": ("The lift was 0.5 pp.",)}
    assert anchor_sentences("- The lift was 0.5 pp. [^c1]\n", figures=()) == {"c1": ("- The lift was 0.5 pp.",)}
    assert anchor_sentences("The lift was 0.5 pp[^c1]. [^c1]\n", figures=()) == {"c1": ("The lift was 0.5 pp.",)}  # one entry
    assert anchor_sentences("[^c1]\n", figures=()) == {}                                     # no previous sentence: dropped
    assert anchor_sentences("The lift was 0.5 pp.\n\n[^c1]\n\nMore[^c2].\n", figures=()) == {"c2": ("More.",)}  # its paragraph
    assert anchor_sentences("Results\n\n[^c1]\n", figures=()) == {}                       # its paragraph, not the heading's
    assert anchor_sentences("Text 0.5[^c1].\n\n[^c1]: result.json /lift\n", figures=()) == {"c1": ("Text 0.5.",)}
    assert anchor_sentences("Text.\n\n   [^c1]: see [^c2] here.\n", figures=()) == {}          # the definition line: none
    # BR1, no change: a paragraph line directly followed by a table is cut at the table's first pipe (rule 3 as written)
    assert anchor_sentences("Lead[^x]\n| A | B |\n|---|---|\n| a | b |\n", figures=()) == {"x": ("Lead\n|",)}


# --- M6 Erratum 2 item 2: anchor_entries ----------------------------------------------------------------------------------------

ANCHOR_REPORTS = (
    "Intro.\n\nTreatment caused a 0.5 pp lift[^c1] for every user. Nothing else[^c2] moved!  Later, 0.5 again[^c1].\n",
    "No anchor at all: 0.5.\n",
    "The lift[^a] was 0.5[^b] twice[^a]. Then `[^a]` in code only.\n",
    "Hedges g was 0.6912 `[^g]`.", "Kept `[^x]` code[^g].", "```\n0.5[^g]\n```\n",
    "- The lift was 0.5 pp[^c1]\n- The p was 0.03[^c2]\n\nA paragraph[^c3]\n\nanother one\n",
    f"See [the site](//evil.invalid/q) for 0.5[^c1].\n\n![c]({FIG}) shows it[^c2].\n",
    TABLE, "| Metric[^h] | Value |\n|:--|--:|\n| Relative lift | 0.5 pp |\n",
    "| Metric | Value | CI |\n|---|---|---|\n| Lift[^c1] | 0.5 pp[^c1] | 0.1 to 0.9[^c2] |\n| p | 0.03[^c1] | |\n",
    "| Metric | Value |\n|---|---|\n| `[^x]` a\\|b | 0.5[^c1] |\n\nAfter the table[^c1].\n",
    "| a | b |\n|---|---|\n| `[^g]` | 1 |\n",
    "| A | B |\n|---|---|\n| a1[^y] | b1 |\n\nBetween.\n\n| C[^h] | D |\n|---|---|\n| c1 [^x] | d1 |\n",
    "The lift was 0.5 pp. [^c1]\n", "Intro. The lift was 0.5 pp.\n[^c1] [^c2]\n", "- The lift was 0.5 pp. [^c1]\n",
    "The lift was 0.5 pp[^c1]. [^c1]\n", "[^c1]\n", "The lift was 0.5 pp.\n\n[^c1]\n\nMore[^c2].\n", "Results\n\n[^c1]\n",
    "Same words[^a]. Same words[^b].\n",
)


@pytest.mark.parametrize("text", ANCHOR_REPORTS)
def test_anchor_sentences_is_the_fold_of_anchor_entries(text):
    figures = {FIG}
    folded: dict[str, list[str]] = {}
    for e in claims_module.anchor_entries(text, figures=figures):
        folded.setdefault(e.aid, []).append(e.sentence)
    assert anchor_sentences(text, figures=figures) == {aid: tuple(v) for aid, v in folded.items()}


def test_anchor_entries_tells_two_same_word_sentences_apart():
    entries = claims_module.anchor_entries("Same words[^a]. Same words[^b].\n", figures=())
    assert [(e.aid, e.is_row, e.sentence) for e in entries] == [("a", False, "Same words."), ("b", False, "Same words.")]
    assert entries[0].index != entries[1].index
    assert {"AnchorEntry", "anchor_entries"} <= set(claims_module.__all__)
