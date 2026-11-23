"""M6-2 evidence (docs/contracts/M6.md section 3.4, 3.5, 3.8, 3.9, 9.2): the quote verifier, conflict rules,
confidence, the report
checks and the evidence_index writer. Hermetic; the one pg test runs only where a throwaway server is configured."""
from __future__ import annotations

import random
import time
from datetime import UTC, datetime

import pytest
from psycopg.types.json import Jsonb

from ds_agents.knowledge import evidence as ev
from ds_agents.knowledge.evidence import (
    BANNERS,
    EvidenceBundle,
    EvidenceItem,
    QuoteIndex,
    banners_unstated,
    bundle_sha256,
    confidence,
    conflict_between,
    conflicts_hidden,
    flag_conflicts,
    index_rows,
    open_conflicts,
    published_date,
    quote_verified,
    resolve,
)
from ds_agents.plan.ir import Claim, Conflict, Credibility

NOW = datetime(2026, 11, 1, tzinfo=UTC)
RUN = "run_01JC000000000000000000000A"
SHA = "d" * 64


# --- quote verification (section 3.9) -----------------------------------------------------------------------------------------


def verified(page, quote):
    return quote_verified(quote, QuoteIndex(page))


def test_the_three_section_3_9_goldens_are_false():
    assert verified("In this release the scheduler does not retry failed jobs after a timeout.",
                    "retry failed jobs after a timeout.") is False
    assert verified("0.5% of users came from referrals", "5% of users came from referrals") is False
    assert verified("The company raised $50M", "raised $50") is False


def test_an_exact_quote_is_true():
    assert verified("The model converged after 12 epochs.", "converged after 12 epochs.") is True


def test_a_number_matches_whole_and_a_final_period_is_not_part_of_it():
    assert verified("The company raised $50M in 2020.", "raised $50M") is True
    assert verified("It grew 0.5% in 2020.", "0.5%") is True
    assert verified("It grew by 12.", "by 12") is True


def test_case_curly_quote_and_dash_variants_are_true():
    assert verified("It isn't  FAST – but it works", "ISN’T fast - but IT works") is True
    assert verified('He said “hello world”', 'said "hello world"') is True


def test_an_ellipsis_quote_in_order_is_true_and_swapped_is_false():
    page = "The estimator is unbiased under mild conditions and its variance shrinks as the sample grows."
    assert verified(page, "estimator is unbiased ... variance shrinks") is True
    assert verified(page, "variance shrinks … estimator is unbiased") is False
    assert verified(page, "estimator is unbiased ... estimator is unbiased") is False        # no overlap, no reuse


def test_a_non_contiguous_quote_is_false():
    assert verified("the quick brown fox jumps", "quick fox") is False


def test_a_negated_occurrence_is_skipped_but_a_later_unnegated_one_is_true():
    page = "It does not retry failed jobs. Later, it will retry failed jobs."
    assert verified(page, "retry failed jobs") is True
    assert verified("It does not retry failed jobs.", "retry failed jobs") is False


def test_a_contracted_negator_negates():
    assert verified("The scheduler doesn't retry jobs", "retry jobs") is False
    assert verified("It never retries", "retries") is False


def test_none_is_none_and_a_quote_without_tokens_is_false():
    assert quote_verified(None, QuoteIndex("text")) is None
    assert verified("text", "...") is False
    assert verified("text", "") is False


# --- published_date -----------------------------------------------------------------------------------------------------------


def test_published_date():
    assert published_date("2024-05-01").isoformat() == "2024-05-01"
    assert published_date("2024-05-01T10:00:00Z").isoformat() == "2024-05-01"
    for bad in (None, "2024", "garbage-in-here", 20240501, "2024-13-45"):
        assert published_date(bad) is None


# --- item and bundle builders -------------------------------------------------------------------------------------------------


def web_locator(published=None):
    return {"url": "https://a.test/x", "final_url": None, "canonical_url": None, "title": "t", "published": published}


def item(id_="wb001", *, kind="web_page", score=0.85, authority="official", published=None, flags=(), verified=True,
         provenance=None):
    if kind == "web_page":
        loc, prov, quote = web_locator(published), "web", "q"
    elif kind == "argus_finding":
        loc = {"argus_run_id": "r", "finding_ids": [], "source_id": "s", "url": None, "canonical_url": None, "title": None,
               "published": published}
        prov, quote = "web", "q"
    elif kind == "noetrix_chunk":
        loc = {"id": "c", "origin_id": None, "source_file": "f", "pages": None, "heading": None, "vault": "v"}
        prov, quote = provenance or "source", "q"
    else:    # artifact
        loc = {"alias": "a", "sha256": SHA, "pointer": "", "cell_id": None}
        prov, quote, authority, verified = "computed", None, None, False
    return EvidenceItem(id=id_, source_kind=kind, locator=loc, provenance=prov, quote=quote, quote_verified=verified,
                        authority=authority, credibility=Credibility(base=score, score=score),
                        retrieved_at=None if kind == "artifact" else NOW, content_sha256=SHA, flags=flags)


def conflict(items, *, rule="method", status="open", id_="c1"):
    return Conflict(id=id_, items=tuple(items), rule=rule, status=status)


# --- conflict_between, resolve, flag_conflicts --------------------------------------------------------------------------------


def test_conflict_between_picks_the_rule_from_the_items_and_the_kind():
    a, b, art = item("wb001"), item("wb002"), item("af001", kind="artifact")
    assert conflict_between("c1", a, b, "current_fact").rule == "time_sensitive"
    assert conflict_between("c1", a, b, "tooling").rule == "time_sensitive"
    assert conflict_between("c1", a, b, "definition").rule == "notation"
    assert conflict_between("c1", a, b, "literature").rule == "method"
    assert conflict_between("c1", a, art, "current_fact").rule == "data"
    c = conflict_between("c1", a, b, "method", note="x" * 300)
    assert (c.items, c.status, len(c.note)) == (("wb001", "wb002"), "open", 200)


def test_resolve_time_sensitive_newest_official_wins():
    web = item("wb001", published="2024-03-01")
    ar = item("ar001", kind="argus_finding", published="2026-01-10")
    out = resolve(conflict(("wb001", "ar001"), rule="time_sensitive"), [web, ar])
    assert (out.status, out.winner, out.resolution) == ("resolved", "ar001", "rule:time_sensitive")


def test_resolve_time_sensitive_same_latest_date_stays_open_and_a_blog_is_ignored():
    a, b = item("wb001", published="2026-01-10"), item("wb002", published="2026-01-10")
    assert resolve(conflict(("wb001", "wb002"), rule="time_sensitive"), [a, b]).status == "open"
    blog = item("wb003", authority="blog", published="2026-09-01")
    out = resolve(conflict(("wb001", "wb003"), rule="time_sensitive"), [item("wb001", published="2024-01-01"), blog])
    assert (out.status, out.winner) == ("resolved", "wb001")
    undated = item("wb004", published=None)
    assert resolve(conflict(("wb004", "wb003"), rule="time_sensitive"), [undated, blog]).status == "open"


def test_resolve_data_is_always_open():
    a, b = item("wb001", published="2024-01-01"), item("nx001", kind="noetrix_chunk", provenance="authored", authority="owner")
    assert resolve(conflict(("wb001", "nx001"), rule="data"), [a, b]).status == "open"


def test_resolve_notation_needs_exactly_one_authored():
    auth = item("nx001", kind="noetrix_chunk", provenance="authored", authority="owner")
    src = item("nx002", kind="noetrix_chunk", provenance="source", authority="book_paper")
    out = resolve(conflict(("nx001", "nx002"), rule="notation"), [auth, src])
    assert (out.status, out.winner, out.resolution) == ("resolved", "nx001", "rule:notation")
    assert resolve(conflict(("nx002", "wb001"), rule="notation"), [src, item("wb001")]).status == "open"
    auth2 = item("nx003", kind="noetrix_chunk", provenance="authored", authority="owner")
    assert resolve(conflict(("nx001", "nx003"), rule="notation"), [auth, auth2]).status == "open"


def test_resolve_method_stays_open_with_the_best_score_as_default_lowest_id_on_a_tie():
    a, b = item("wb001", score=0.5), item("wb002", score=0.85)
    out = resolve(conflict(("wb001", "wb002")), [a, b])
    assert (out.status, out.default, out.winner) == ("open", "wb002", None)
    c, d = item("wb003", score=0.5), item("wb002", score=0.5)
    assert resolve(conflict(("wb003", "wb002")), [c, d]).default == "wb002"


def test_resolve_leaves_a_resolved_conflict_alone():
    done = Conflict(id="c1", items=("wb001", "wb002"), rule="method", status="resolved", winner="wb001", resolution="owner")
    assert resolve(done, []) is done


def test_flag_conflicts_adds_the_flag_sorted_and_unique():
    a, b, c = item("wb001", flags=("stale",)), item("wb002"), item("wb003")
    out = flag_conflicts([a, b, c], [conflict(("wb001", "wb002"))])
    assert [i.flags for i in out] == [("conflict", "stale"), ("conflict",), ()]
    assert flag_conflicts(out, [conflict(("wb001", "wb002"))])[0].flags == ("conflict", "stale")


# --- confidence ---------------------------------------------------------------------------------------------------------------


def test_confidence_low_cases():
    capped = [item(f"ar00{i}", kind="argus_finding", score=0.5, flags=("unjudged",)) for i in range(5)]
    assert confidence("covered", capped, []) == "low"
    assert confidence("covered", [item(verified=False)], []) == "low"
    assert confidence("covered", [], []) == "low"
    assert confidence("covered", [item(), item("wb002")], [conflict(("wb001", "wb002"))]) == "low"
    assert confidence("gap", [item()], []) == "low"


def test_confidence_high_and_medium():
    assert confidence("covered", [item(score=0.85)], []) == "high"
    assert confidence("covered", [item(score=0.85, flags=("stale",))], []) == "medium"
    assert confidence("partial", [item(score=0.85)], []) == "medium"
    assert confidence("covered", [item(score=0.7)], []) == "medium"


# --- bundles ------------------------------------------------------------------------------------------------------------------


def bundle(items=(), conflicts=(), warnings=(), step="k.one"):
    from ds_agents.knowledge.router import RouteDecision
    dec = RouteDecision(sub_question="q1", kind="method", route="noetrix", reason="r", classified_by="declared", attempt_index=0)
    return EvidenceBundle(id="eb_" + "0" * 26, run_id=RUN, step_id=step, sub_question="q", kind="method", route="noetrix",
                          route_reason="r", routes_tried=(dec,), coverage="covered", confidence="medium", items=tuple(items),
                          conflicts=tuple(conflicts), warnings=tuple(sorted(warnings)), cost={})


def test_open_conflicts_skips_resolved_and_owner_resolved_and_sorts():
    c1, c2 = conflict(("wb001", "wb002"), id_="c1"), conflict(("wb001", "wb002"), id_="c2")
    done = Conflict(id="c3", items=("wb001", "wb002"), rule="method", status="resolved", winner="wb001", resolution="owner")
    b1 = bundle([item(), item("wb002")], [c2, c1, done])
    b2 = bundle([item(), item("wb002")], [c1], step="k.two")
    s1, s2 = bundle_sha256(b1), bundle_sha256(b2)
    out = open_conflicts({s1: b1, s2: b2}, {(s1, "c1")})
    assert [(s, c.id) for s, c in out] == sorted([(s1, "c2"), (s2, "c1")])
    assert open_conflicts({s1: b1}, set()) == ((s1, c1), (s1, c2))


# --- conflicts_hidden ---------------------------------------------------------------------------------------------------------


def claim(id_, *items, sha=SHA):
    return Claim(id=id_, text="t", kind="fact", sources=tuple(f"evidence:{sha}:{i}" for i in items))


OPEN = ((SHA, conflict(("wb001", "wb002"), id_="c1")),)
CLAIMS = [claim("a", "wb001"), claim("b", "wb002")]


def test_a_conflict_nobody_cites_is_hidden():
    report = "## Where sources disagree\n\nThe sources differ.\n\n## Result\n\nAll good.[^a]\n"
    assert conflicts_hidden(report, CLAIMS, OPEN) == ("c1",)


def test_one_sentence_under_the_heading_citing_both_items_clears_it():
    report = "# R\n\n## Where sources disagree\n\nThe docs say yes[^a] and the blog says no[^b].\n\n## Result\n\nx\n"
    assert conflicts_hidden(report, CLAIMS, OPEN) == ()


def test_the_same_sentence_under_result_does_not_clear_it():
    report = "## Result\n\nThe docs say yes[^a] and the blog says no[^b].\n"
    assert conflicts_hidden(report, CLAIMS, OPEN) == ("c1",)


def test_two_sentences_each_citing_one_side_do_not_clear_it():
    report = "## Where sources disagree\n\nThe docs say yes[^a]. The blog says no[^b].\n"
    assert conflicts_hidden(report, CLAIMS, OPEN) == ("c1",)


def test_no_heading_returns_every_conflict_id_in_input_order():
    other = (SHA, conflict(("wb001", "wb002"), id_="c0"))
    assert conflicts_hidden("Nothing here.", CLAIMS, (*OPEN, other)) == ("c1", "c0")


def test_a_claim_citing_another_bundles_item_does_not_clear_it():
    claims = [claim("a", "wb001", sha="e" * 64), claim("b", "wb002")]
    report = "## Where sources disagree\n\nYes[^a] and no[^b].\n"
    assert conflicts_hidden(report, claims, OPEN) == ("c1",)


def test_two_sentences_with_the_same_words_each_citing_one_side_do_not_clear_it():
    report = "## Where sources disagree\n\nThe sources differ[^a]. The sources differ[^b].\n"
    assert conflicts_hidden(report, CLAIMS, OPEN) == ("c1",)


def test_a_banner_written_with_a_typographic_apostrophe_is_stated():
    text = BANNERS["argus_unjudged"].replace("'", "\u2019")
    report = f"## Assumptions and limitations\n\n{text}\n"
    assert banners_unstated(report, [bundle(warnings=["argus_unjudged"])]) == ()


def test_a_modifier_letter_apostrophe_still_negates():
    assert verified("The scheduler doesn\u02bct retry failed jobs", "retry failed jobs") is False


# --- banners_unstated ---------------------------------------------------------------------------------------------------------


def test_banners_unstated_returns_every_unstated_code_but_never_the_silent_one():
    b = bundle(warnings=["memory_structured_only", "noetrix_pre_033", "owner_defaulted"])
    assert banners_unstated("nothing", [b]) == ("noetrix_pre_033", "owner_defaulted")
    assert BANNERS["memory_structured_only"] is None


def test_a_banner_under_another_heading_counts_as_unstated():
    report = f"## Result\n\n{BANNERS['owner_defaulted']}.\n\n## Assumptions and limitations\n\nNone.\n"
    assert banners_unstated(report, [bundle(warnings=["owner_defaulted"])]) == ("owner_defaulted",)


def test_a_stated_banner_is_covered_ignoring_case_and_whitespace_and_one_sentence_covers_all_vault_codes():
    codes = ["noetrix_host_refused", "noetrix_loading", "noetrix_timeout", "noetrix_unavailable"]
    text = BANNERS["noetrix_loading"].upper().replace(" ", "  ")
    report = f"## Assumptions and limitations\n\n- {text}.\n\n## Pre-registration\n\nx\n"
    assert banners_unstated(report, [bundle(warnings=codes)]) == ()


def test_every_banner_code_is_unstated_in_an_empty_report():
    b = bundle(warnings=sorted(c for c, t in BANNERS.items() if t is not None))
    assert set(banners_unstated("", [b])) == {c for c, t in BANNERS.items() if t is not None}


# --- the evidence_index writer ------------------------------------------------------------------------------------------------


def test_index_rows_equal_the_items_and_pair_the_conflict_columns():
    a, b, c = item("wb001", score=0.7), item("wb002", published="2025-01-01"), item("af001", kind="artifact")
    cs = [Conflict(id="c1", items=("wb001", "wb002"), rule="method", status="resolved", winner="wb001", resolution="owner"),
          conflict(("wb001", "wb002"), id_="c2")]
    bun = bundle([a, b, c], cs)
    rows = index_rows(bun, SHA, project_id="demo")
    assert len(rows) == 3
    assert rows[0][:11] == (SHA, "wb001", "demo", RUN, "k.one", "web_page", "web", 0.7, True, "c2", "open")
    assert rows[1][9:11] == ("c2", "open")
    assert rows[2][:11] == (SHA, "af001", "demo", RUN, "k.one", "artifact", "computed", 0.85, False, None, None)
    assert isinstance(rows[0][11], Jsonb) and rows[0][11].obj == a.locator


def test_a_conflict_that_is_only_resolved_gives_its_group_and_status():
    cs = [Conflict(id="c1", items=("wb001", "wb002"), rule="method", status="resolved", winner="wb001", resolution="owner")]
    rows = index_rows(bundle([item(), item("wb002")], cs), SHA, project_id="demo")
    assert [r[9:11] for r in rows] == [("c1", "resolved")] * 2


def test_the_insert_names_the_columns_of_0060_and_does_nothing_on_conflict():
    assert "ON CONFLICT (bundle_sha256, item_id) DO NOTHING" in ev.INDEX_INSERT
    assert "(bundle_sha256, item_id, project_id, run_id, step_id, source_kind, provenance, credibility, quote_verified, " \
           "conflict_group, conflict_status, locator)" in ev.INDEX_INSERT


@pytest.mark.pg
async def test_write_index_round_trips_and_a_second_write_changes_nothing(pg_conn):
    await pg_conn.execute("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo')")
    await pg_conn.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
                          "VALUES (%s, 'demo', 'T2', 'running', '{}', 'cli', 'cloud_ok', 'free-proxy')", (RUN,))
    bun = bundle([item(), item("wb002")], [conflict(("wb001", "wb002"))])
    await ev.write_index(pg_conn, bun, SHA, project_id="demo")
    await ev.write_index(pg_conn, bun, SHA, project_id="demo")
    cur = await pg_conn.execute("SELECT bundle_sha256, item_id, project_id, run_id, step_id, source_kind, provenance, "
                                "credibility, quote_verified, conflict_group, conflict_status, locator "
                                "FROM core.evidence_index ORDER BY item_id")
    got = [tuple(r) for r in await cur.fetchall()]
    want = index_rows(bun, SHA, project_id="demo")
    assert len(got) == len(want) == 2
    for g, w in zip(got, want, strict=True):
        assert g[:7] == w[:7] and g[8:11] == w[8:11] and g[7] == pytest.approx(w[7]) and g[11] == w[11].obj


# --- review round 2: a negation, a sign, a comparator or a magnitude never drops out of a verified quote -----------------------


def test_a_dropped_non_prefix_is_false():
    assert verified("It was non-significant (p = 0.31).", "significant (p = 0.31)") is False


def test_a_dropped_minus_sign_is_false_and_a_kept_one_is_true():
    assert verified("The effect was -0.3 (CI -0.5 to -0.1).", "effect was 0.3") is False
    assert verified("The effect was \u22120.3.", "effect was 0.3") is False
    assert verified("The effect was -0.3 (CI -0.5 to -0.1).", "effect was -0.3") is True
    assert verified("The effect was \u22120.3.", "effect was -0.3") is True


def test_a_hyphen_between_numbers_is_not_a_sign():
    assert verified("From 2020-2021 it held.", "2020-2021 it held") is True


def test_a_digit_after_letters_stays_a_token():
    assert verified("Trained on GPT4 outputs", "trained on GPT5 outputs") is False


def test_a_flipped_comparator_is_false():
    assert verified("significant (p < 0.05)", "significant (p > 0.05)") is False
    assert verified("significant (p < 0.05)", "significant (p < 0.05)") is True


def test_a_number_cut_before_its_spelled_magnitude_is_false():
    assert verified("The company raised $50 million", "raised $50") is False
    assert verified("The company raised $50 million", "raised $50 million") is True


def test_an_acute_accent_or_prime_apostrophe_still_negates():
    assert verified("The scheduler doesn\u00b4t retry failed jobs", "retry failed jobs") is False
    assert verified("The scheduler doesn\u2032t retry failed jobs", "retry failed jobs") is False


def test_a_banner_written_with_an_acute_accent_apostrophe_is_stated():
    text = BANNERS["argus_unjudged"].replace("'", "\u00b4")
    report = f"## Assumptions and limitations\n\n{text}\n"
    assert banners_unstated(report, [bundle(warnings=["argus_unjudged"])]) == ()


def test_two_identical_table_rows_each_citing_one_side_do_not_clear_it():
    report = "## Where sources disagree\n\n| Source | Says |\n|---|---|\n| one | it differs[^a] |\n| one | it differs[^b] |\n"
    assert conflicts_hidden(report, CLAIMS, OPEN) == ("c1",)


def test_one_table_row_citing_both_sides_clears_it():
    report = "## Where sources disagree\n\n| Source | Says |\n|---|---|\n| one | it differs[^a][^b] |\n"
    assert conflicts_hidden(report, CLAIMS, OPEN) == ()


# --- review round 3 (wave 12) and M6 Erratum 2 ---------------------------------------------------------------------------------


def test_a_number_without_a_leading_zero_keeps_its_sign_and_its_point():
    """APA drops the leading zero (r = .30): the point and the sign stay part of the number."""
    assert verified("The correlation was r = -.30 in the sample.", "correlation was r = .30") is False
    assert verified("The correlation was r = \u2212.30.", "correlation was r = .30") is False
    assert verified("r = .30", "r = 30") is False
    assert verified("The correlation was r = -.30 in the sample.", "r = -.30") is True
    assert verified("-.30", "-.30") is True


def test_an_exponent_keeps_its_sign_and_a_plus_is_not_a_different_number():
    assert verified("p = 2.3e-5", "p = 2.3e+5") is False
    assert verified("p = 2.3e-5", "p = 2.3e-5") is True
    assert verified("p = 2.3e+5", "p = 2.3e5") is True


def test_the_controls_of_round_3_stay_true():
    assert verified("From 2020-2021 it held.", "2020-2021 it held") is True
    assert verified("GPT4", "GPT4") is True and verified("Trained on GPT4 outputs", "GPT4") is True
    assert verified("See Fig.3 for the curve.", "Fig. 3") is True        # a point after a letter is no decimal point


def test_neither_negates():
    assert verified("The effect was neither significant nor large.", "significant") is False


def test_a_plus_sign_is_not_a_different_number_and_a_minus_is():
    """The owner's ruling 4 of 2026-11-23: this loosening against ARGUS (which keeps "+3%" whole) is acknowledged and kept."""
    assert verified("The lift was +3% overall", "The lift was 3%") is True
    assert verified("The lift was -3% overall", "The lift was 3%") is False


def test_resolve_method_default_is_the_best_citable_item():
    """Erratum 2 item 1: an unverified item never becomes the default; with no citable member the default is null."""
    a = item("wb001", score=0.85, verified=False)
    b = item("wb002", score=0.5, authority="blog")
    out = resolve(conflict(("wb001", "wb002")), [a, b])
    assert (out.status, out.default) == ("open", "wb002")
    c = item("wb003", score=0.5, verified=False)
    assert resolve(conflict(("wb001", "wb003")), [a, c]).default is None


def test_one_sentence_citing_both_sides_repeated_verbatim_clears_it():
    """Erratum 2 item 2: grouped on the sentence's index, so a repeated sentence that cites both sides is shown."""
    line = "The docs say yes[^a] and the blog says no[^b]."
    report = f"## Where sources disagree\n\n{line} {line}\n"
    assert conflicts_hidden(report, CLAIMS, OPEN) == ()


# --- review round 13 ------------------------------------------------------------------------------------------------------------


def test_a_quote_does_not_stop_before_the_times_ten_of_scientific_notation():
    assert verified("p = 2.3 \u00d7 10^-5 overall", "p = 2.3") is False
    assert verified("The rate was 4.1 \u00d7 10^6 per year", "The rate was 4.1") is False
    assert verified("p = 2.3 x 10-5 overall", "p = 2.3") is False
    assert verified("p = 2.3 \u00d7 10^-5 overall", "p = 2.3 \u00d7 10^-5") is True


def test_a_negator_two_tokens_back_and_the_verb_negators_refuse_the_quote():
    assert verified("The effect was not statistically significant (p = 0.31).", "significant (p = 0.31)") is False
    assert verified("There was no statistically significant difference.", "significant difference") is False
    assert verified("The drug failed to reduce mortality.", "reduce mortality") is False
    assert verified("There is little evidence that it helps.", "little evidence that it helps") is True


def test_comparator_digraphs_are_their_symbols():
    assert verified("x != 0 holds", "x = 0 holds") is False
    assert verified("p<=0.05 was reached", "p \u2264 0.05 was reached") is True
    assert verified("p \u2a7d 0.05", "p \u2264 0.05") is True
    assert verified("p >= 0.05", "p <= 0.05") is False


def test_a_spaced_percent_or_per_cent_is_part_of_the_number():
    assert verified("The share grew 50 % last year", "The share grew 50") is False
    assert verified("rate was 5\u200a% higher", "rate was 5") is False
    assert verified("Growth of 50 per cent in a year", "Growth of 50") is False
    assert verified("Growth of 50 per cent in a year", "Growth of 50 percent") is True
    assert verified("The share grew 50 % last year", "The share grew 50%") is True
    assert verified("raised $5 hundred", "raised $5") is False


def test_a_bare_leading_point_is_the_same_number_as_its_leading_zero():
    assert verified("r = 0.30 in the sample", "r = .30") is True
    assert verified("p < .001", "p < 0.001") is True
    assert verified("r = -0.30 in the sample", "r = -.30") is True
    assert verified("r = .05", "r = .5") is False
    assert verified("r = -.30", "r = .30") is False
    assert verified("r = .30", "r = 30") is False


# --- ARGUS 44f7076 tests/test_quote_verify.py, ported (M6 Erratum 2 items 4 and 8) ---------------------------------------------
# Each case names its ARGUS test. Where ARGUS is stricter, its rule is adopted (QuoteIndex docstring); where this verifier is
# stricter, the case asserts our verdict with a comment naming the deviation. Not ported: ARGUS's
# test_the_digest_cuts_a_long_quote_at_a_word_boundary (it tests _digest_reply, not the verifier).


def _doc(n: int = 60_000, seed: int = 7) -> str:
    rnd = random.Random(seed)
    words = ["".join(rnd.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(rnd.randint(2, 9))) for _ in range(4000)]
    text, sentence = [], []
    while sum(len(w) + 1 for w in text) < n:
        sentence.append(rnd.choice(words))
        if len(sentence) >= rnd.randint(8, 20):
            text.append(" ".join(sentence).capitalize() + ".")
            sentence = []
    return " ".join(text)[:n]


DOC = _doc()


def _quote_at(start: int, length: int = 250) -> str:
    """About ``length`` chars of whole words from ``DOC``."""
    s = DOC.index(" ", start) + 1
    return DOC[s:s + length + 12].rsplit(" ", 1)[0]


def _miss() -> str:
    return _doc(400, seed=99)[:250]


def test_argus_exact_miss_and_no_quote():
    """ARGUS test_exact_miss_and_no_quote."""
    idx = QuoteIndex(DOC)
    exact = _quote_at(31_000)
    assert quote_verified(exact, idx) is True
    assert quote_verified(exact.upper(), idx) is True, "case is normalised"
    words = exact.split()
    assert quote_verified(" ".join(words[:5] + ["zzz"] + words[5:]), idx) is False, "an added word"
    assert quote_verified(" ".join(words[:5] + words[6:]), idx) is False, "a dropped word"
    assert quote_verified(_miss(), idx) is False
    for none in ("", "   ", "…", "— ..."):
        # ARGUS returns None ("not checked"); here a quote with no tokens is False (None is kept for no quote at all). Both
        # are "not verified" to every caller (``is True``): no verdict differs. Deviation (g) of the QuoteIndex docstring.
        assert quote_verified(none, idx) is False, (none, "no words → not verified")


PROSE = (
    "Performance bound (test): ≤ 50 ms per 250-char quote on a 60 000-char document. "
    "Engines retry: a timeout is retried **at most `timeout_retry_max`** times before the attempt fails. "
    "In the baseline the v3 medium research node ran 82 s, deeper presets fetch 1.5–2.4× more sources. "
    "**Drives are plain `asyncio.create_task`** tracked by `runs.py` (never `application.create_task`, "
    "whose tasks PTB awaits in `stop()` before `post_stop`). "
    "ExaConfig(BaseModel): max_searches: int (≤ 60); max_contents_pages: int (≤ 200). "
    "The [interrupt function](https://langchain-ai.github.io/langgraph/concepts/human_in_the_loop/) pauses "
    "**the graph** at a node and surfaces a value to the caller, and the run is checkpointed. "
    "It’s checkpointed — nothing is lost while the graph waits for a human to answer the question. "
    "Presets are the shipped defaults; the bench tunes them, and every knob outside a preset keeps "
    "the value the model declares, so an override is recorded in overrides_applied and survives a rebuild. "
    "State is _plain_ data: the checkpointer stores every superstep[12] so a crash loses nothing.\n"
    "To deploy:\n"
    "1. Install the package.\n"
    "2) Start the server with the token.\n"
    "In this release the scheduler does not retry failed jobs automatically after a timeout. "
    "The model does support streaming responses for every request, but it does not support batching. "
    "Revenue rose from 5% of sales in 2023 to 12% of sales in 2024 across the whole group. "
    "In the benchmark the OpenAI model outperformed the Google model on every reasoning task we ran. "
    "A request is retried at most three times, and at least one attempt is always logged for audit. "
    "The latency bound is <= 20 ms on every route, and p < 0.05 for every arm of the trial. "
    "Profit fell to -5% in 2024, while growth of 0.5% of users came from referrals. "
    "We served 1,000 users and 1,000 requests per second in 2024. "
    "COVID-19 cases rose between 2019–2020 in the region; the ratio was 3.14 at its peak. "
    "The drug is not effective in children. The update ships without breaking changes. "
    "Users don't need an account to read the docs. "
    "Version 2 does not support webhooks; version 3 does support webhooks. "
    "Throughput must stay >= 300 requests per second at peak. The first arm passes when x > 5 holds for every sample.\n"
    "> **Note**: Python 3.11 or newer is required for the Functional API, for interrupt(), and for streaming\n"
    "> from a node running in the Workflow. On older versions the plugin loads but emits a warning,\n"
    "> and those features will not work.\n"
    ">> A nested reply: the checkpointer stores every superstep\n"
    "> > so that a restart loses nothing at all.\n"
    "> 1. Clone the repository.\n"
    "> 2. Run the installer.\n"
    "The startup raised $50M in 2024. The model has 70B parameters and is 10x faster on a CPU at 2.5GHz; its "
    "latency is 100ms, training used 8k GPUs, and it was the 2nd place finisher in the benchmark. "
)
PROSE_IDX = QuoteIndex(_doc(30_000, seed=3) + " " + PROSE + _doc(30_000, seed=5))
PRESETS = ("Presets are the shipped defaults; the bench tunes them, and every knob outside a preset keeps "
           "the value the model declares, so an override is recorded in overrides_applied and survives a rebuild.")


@pytest.mark.parametrize("label,quote", [
    ("one number changed", "Performance bound (test): ≤ 90 ms per 250-char quote on a 60 000-char document."),
    ("two numbers changed", "Performance bound (test): ≤ 90 ms per 250-char quote on a 80 000-char document."),
    ("at most → at least", "a timeout is retried at least timeout_retry_max times before the attempt fails"),
    ("short, numbers changed", "the v3 medium research node ran 28 s, deeper presets fetch 3.5–4.4× more sources"),
    ("entities swapped", "Drives are plain trio.create_task tracked by jobs.py (never application.create_task, "
                         "whose tasks PTB awaits in stop() before post_stop)"),
    ("one entity swapped", "Drives are plain asyncio.create_task tracked by runs.py (never "
                           "application.create_task, whose tasks aiogram awaits in stop() before post_stop)"),
    ("config numbers changed", "ExaConfig(BaseModel): max_searches: int (≤ 90); max_contents_pages: int (≤ 500)."),
    ("verbatim head + fabricated tail", PRESETS[:150] + " which cut costs by 40% in 2025"),
    ("several 'the' → 'Google'", PRESETS.replace(" the ", " Google ")),
    ("one word swapped in a long quote", PRESETS.replace("recorded", "ignored")),
    ("a reordered paraphrase", "an override survives a rebuild and is recorded in overrides_applied"),
    ("a fabricated claim sharing four words", "the run is checkpointed so the vendor guarantees zero data loss"),
    ("a dropped 'not'", "In this release the scheduler does retry failed jobs automatically after a timeout."),
    ("an inserted 'not' that occurs nearby", "The model does not support streaming responses for every request"),
    ("numbers swapped within the sentence",
     "Revenue rose from 12% of sales in 2023 to 5% of sales in 2024 across the whole group."),
    ("entities swapped within the sentence",
     "In the benchmark the Google model outperformed the OpenAI model on every reasoning task we ran."),
    ("'at most' → 'at least', 'least' nearby",
     "A request is retried at least three times, and at least one attempt is always logged for audit."),
    ("a new number", "Revenue rose from 7% of sales in 2023 to 12% of sales in 2024 across the whole group."),
    ("a dropped word", "nothing is lost while the graph waits for a human to answer question"),
    ("an added word", "nothing is ever lost while the graph waits for a human to answer the question"),
    ("≤ → ≥", "Performance bound (test): ≥ 50 ms per 250-char quote on a 60 000-char document."),
    ("<= in the source, >= in the quote", "The latency bound is >= 20 ms on every route"),
    ("< → >", "p > 0.05 for every arm of the trial"),
    ("-5% → 5%", "Profit fell to 5% in 2024"),
    ("0.5% quoted as 5%", "5% of users came from referrals"),
    ("1,000 → 1.000", "1.000 requests per second in 2024"),
    ("starts right after 'not'", "effective in children"),
    ("starts right after 'without'", "breaking changes"),
    ("starts right after 'don't'", "need an account to read the docs"),
    ("an ellipsis first, then right after 'not'", "… effective in children"),
    ("a mid-line > → <", "passes when x < 5 holds for every sample"),
    (">= → <= at the start of a quote", "<= 300 requests per second at peak"),
    ("a blockquoted figure changed", "Python 3.12 or newer is required for the Functional API"),
    ("$50M quoted as $50", "raised $50"),
    ("70B quoted as 70", "has 70"),
    ("10x quoted as 10", "is 10"),
    ("2.5GHz quoted as 2.5", "at 2.5"),
    ("100ms quoted as 100", "is 100"),
    ("8k quoted as 8", "used 8"),
    ("2nd quoted as nd", "nd place finisher"),
    ("2.5GHz quoted as 2", "faster on a CPU at 2"),
    ("2.5GHz quoted from its fraction", "5GHz; its latency is 100ms"),
])
def test_argus_an_altered_quote_never_verifies(label, quote):
    """ARGUS test_an_altered_quote_never_verifies."""
    assert quote_verified(quote, PROSE_IDX) is False, label


@pytest.mark.parametrize("label,quote", [
    ("exact", PRESETS),
    ("markup in the source: bold and code",
     "a timeout is retried at most timeout_retry_max times before the attempt fails"),
    ("markup in the source: italics", "State is plain data"),
    ("quote marks, dashes, punctuation and whitespace",
     "“It's checkpointed - nothing is lost,  while the graph waits for a human to answer the question”"),
    ("ellipsis segments in order", "Presets are the shipped defaults … an override is recorded in overrides_applied"),
    ("a word elided with an ellipsis", "nothing is lost while the graph ... for a human to answer the question"),
    ("a year before a full stop", "1,000 requests per second in 2024"),
    ("decimals", "p < 0.05 for every arm of the trial"),
    ("a decimal and a percentage", "growth of 0.5% of users came from referrals"),
    ("a signed percentage", "Profit fell to -5% in 2024"),
    ("a thousands separator", "We served 1,000 users"),
    ("COVID-19", "COVID-19 cases rose"),
    ("a year range, en dash in the source", "between 2019-2020 in the region; the ratio was 3.14 at its peak"),
    ("<= in the source, ≤ in the quote", "The latency bound is ≤ 20 ms on every route"),
    ("a quote that starts with the negator", "not effective in children"),
    ("another occurrence not after a negator", "support webhooks"),
    ("a quote that keeps the blockquote marker", "> **Note**: Python 3.11 or newer is required for the Functional API"),
    ("a mid-line > in the source", "passes when x > 5 holds for every sample"),
    (">= at the start of a quote", ">= 300 requests per second at peak"),
    ("an amount with its magnitude suffix", "raised $50M"),
    ("an ordinal", "2nd place finisher"),
    ("a count with its unit", "70B parameters"),
    ("a decimal glued to its unit", "10x faster on a CPU at 2.5GHz; its latency is 100ms"),
    ("a footnote marker in the source", "the checkpointer stores every superstep so a crash loses nothing"),
])
def test_argus_a_legitimate_quote_verifies(label, quote):
    """ARGUS test_a_legitimate_quote_verifies."""
    assert quote_verified(quote, PROSE_IDX) is True, label



# ARGUS test_a_legitimate_quote_verifies, its markdown cases: ARGUS verifies them, this verifier refuses them (fail
# closed). Deviation (h) of the QuoteIndex docstring: ARGUS reads a link as its text and drops line-start list and
# blockquote markers; here the URL, the list marker's number and a line-start ">" stay tokens. (Footnote markers are dropped
# here too, so that case is in the legitimate list above.)
@pytest.mark.parametrize("label,quote", [
    ("markup in the source: a link and bold",
     "The interrupt function pauses the graph at a node and surfaces a value to the caller"),
    ("ordered-list markers in the source", "Install the package. Start the server with the token."),
    ("a sentence the source wraps across two blockquoted lines",
     "Python 3.11 or newer is required for the Functional API, for interrupt(), and for streaming from a node "
     "running in the Workflow."),
    ("... across three blockquoted lines", "streaming from a node running in the Workflow. On older versions the "
                                           "plugin loads but emits a warning, and those features will not work."),
    ("nested blockquote markers (>> and > >)",
     "A nested reply: the checkpointer stores every superstep so that a restart loses nothing at all."),
    ("a blockquoted ordered list", "Clone the repository. Run the installer."),
])
def test_argus_a_markdown_quote_argus_verifies_is_refused_here(label, quote):
    """ARGUS test_a_legitimate_quote_verifies (its markdown cases); stricter here, see the comment above."""
    assert quote_verified(quote, PROSE_IDX) is False, label

NEGATORS = ["not", "never", "cannot", "can't", "don't", "doesn't", "isn't", "aren't", "wasn't", "weren't", "won't",
            "wouldn't", "shouldn't", "couldn't", "without",
            "didn't", "hasn't", "haven't", "hadn't", "ain't", "mustn't", "needn't", "mightn't", "shan't", "oughtn't"]


@pytest.mark.parametrize("negator", NEGATORS)
def test_argus_an_excerpt_never_cuts_a_negation_off(negator):
    """ARGUS test_an_excerpt_never_cuts_a_negation_off."""
    quote = "retry failed jobs after a timeout."
    negated = f"In this release the scheduler {negator} retry failed jobs after a timeout."
    assert quote_verified(quote, QuoteIndex(negated)) is False
    later = f"{negated} The next release will retry failed jobs after a timeout."
    assert quote_verified(quote, QuoteIndex(later)) is True, "a later occurrence no negator precedes still matches"


def test_argus_ellipsis_segments_must_be_in_order_and_near():
    """ARGUS test_ellipsis_segments_must_be_in_order_and_near."""
    assert quote_verified("an override is recorded in overrides_applied … Presets are the shipped defaults",
                          PROSE_IDX) is False, "segments out of order"
    head, tail = "the dispatcher accepts a job", "and the worker acknowledges it"
    near = QuoteIndex(f"{head} {_doc(2_000, seed=21)} {tail}")
    far = QuoteIndex(f"{head} {_doc(4_000, seed=21)} {tail}")
    assert quote_verified(f"{head} … {tail}", near) is True, "the next segment starts within 3 000 chars"
    assert quote_verified(f"{head} … {tail}", far) is False, "more than 3 000 chars apart"


def test_argus_the_ellipsis_gap_boundary_is_exactly_3000_chars():
    """ARGUS test_the_ellipsis_gap_boundary_is_exactly_3000_chars. The gap is counted on the token text, one space before each
    token and after the last: ARGUS's ``idx.words``, rebuilt here from ``idx.tokens``."""
    head, tail = "alpha beta gamma", "omega sigma tau"
    for last, gap, want in (("abc", 3000, True), ("abcd", 3001, False)):
        idx = QuoteIndex(f"{head} {' '.join(['wxyz'] * 599)} {last} {tail}")
        words = " " + "".join(t + " " for t in idx.tokens)
        end, start = words.index(" gamma ") + len(" gamma"), words.index(" omega ") + 1
        assert start - end == gap
        assert quote_verified(f"{head} … {tail}", idx) is want, gap


def test_argus_a_quote_of_more_than_8_segments_never_verifies():
    """ARGUS test_a_quote_of_more_than_8_segments_never_verifies."""
    idx = QuoteIndex(" ".join(f"w{i}" for i in range(20)))
    assert quote_verified(" … ".join(f"w{i}" for i in range(8)), idx) is True
    assert quote_verified(" … ".join(f"w{i}" for i in range(9)), idx) is False
    rep = QuoteIndex("a " * 30_000)
    t0 = time.perf_counter()
    assert quote_verified("…".join(["a"] * 125), rep) is False
    assert time.perf_counter() - t0 <= 0.050


ADVERSARIAL = {
    "20 000 unclosed [": ("[" * 20_000 + " word" * 8_000)[:60_000],
    "30 000 unclosed ![": "![" * 30_000,
    "15 000 links without a closing paren": "[a](" * 15_000,
    "15 000 footnotes without a closing paren": "[1](" * 15_000,
}


@pytest.mark.parametrize("label", list(ADVERSARIAL))
def test_argus_indexing_stays_linear(label):
    """ARGUS test_indexing_stays_linear."""
    doc = ADVERSARIAL[label]
    assert len(doc) == 60_000
    best = float("inf")
    for _ in range(3):                       # best of three, as for the verification bound
        t0 = time.perf_counter()
        QuoteIndex(doc)
        best = min(best, time.perf_counter() - t0)
    assert best <= 0.050, f"{label}: {best * 1000:.1f} ms to index"


@pytest.mark.parametrize("case", ["exact", "altered", "miss"])
def test_argus_verification_bound(case):
    """ARGUS test_verification_bound."""
    exact = _quote_at(31_000)
    quote = {"exact": exact, "altered": exact.replace(" ", " zzz ", 1), "miss": _miss()}[case]
    assert len(DOC) == 60_000 and len(quote) >= 240
    best = float("inf")
    for _ in range(3):                       # best of three: the bound is on the work, not on a noisy timer
        t0 = time.perf_counter()
        result = quote_verified(quote, QuoteIndex(DOC))
        best = min(best, time.perf_counter() - t0)
    assert result is (case == "exact")
    assert best <= 0.050, f"{case}: {best * 1000:.1f} ms for one 250-char quote incl. indexing the document"


def test_a_later_occurrence_of_a_segment_may_be_the_near_one():
    """The gap rule keeps every occurrence of a segment, as ARGUS does: the first "alpha beta" is too far, a later one is not."""
    idx = QuoteIndex(f"alpha beta {_doc(4_000, seed=21)} alpha beta gamma omega")
    assert quote_verified("alpha beta … omega", idx) is True
    assert quote_verified("alpha beta … omega", QuoteIndex(f"alpha beta {_doc(4_000, seed=21)} omega")) is False


# --- M6 Erratum 2 change 8: the constant-by-constant ARGUS diff and the owner's rulings of 2026-11-23 -----------------------


@pytest.mark.parametrize("page,quote", [
    ("The best model was GPT4.", "The best model was GPT"),
    ("The model was trained on A100 GPUs for a week.", "100 GPUs for a week"),
    ("The digest is SHA256 of the bytes.", "is SHA of the bytes"),
    ("Emissions of CO2 rose.", "Emissions of CO rose"),
])
def test_argus_letters_then_digits_are_one_token(page, quote):
    """ARGUS's \\w+ keeps "gpt4", "a100", "sha256", "co2" whole (adopted: ARGUS is stricter)."""
    assert verified(page, quote) is False


def test_a_word_with_digits_still_verifies_whole():
    assert verified("The best model was GPT4.", "The best model was GPT4.") is True
    assert verified("The model was trained on A100 GPUs for a week.", "A100 GPUs for a week") is True


@pytest.mark.parametrize("page,quote", [
    ("The meeting started at 10:30 sharp.", "started at 10"),
    ("The antibody was diluted 1:1000 in buffer.", "diluted 1"),
    ("Odds of 3:1 against.", "Odds of 3"),
])
def test_argus_a_colon_between_digits_keeps_one_number(page, quote):
    assert verified(page, quote) is False


def test_a_time_or_a_ratio_verifies_whole():
    assert verified("The meeting started at 10:30 sharp.", "started at 10:30 sharp") is True
    assert verified("Table 1: Results", "Table 1: Results") is True


def test_argus_plus_minus_is_a_token():
    assert verified("The CI was 0.2 – 0.5 overall.", "The CI was 0.2 ± 0.5 overall.") is False
    assert verified("mean 4.1 ± 0.3 days", "mean 4.1 ± 0.3 days") is True


@pytest.mark.parametrize("page,quote", [
    ("The error was ±3% overall.", "The error was 3% overall."),
    ("The error was ± 3% overall.", "3% overall"),
    ("The error was +/-3% overall.", "-3% overall"),
    ("The error was +/- 3% overall.", "3% overall"),
])
def test_a_segment_never_starts_right_after_plus_minus(page, quote):
    """Stricter than ARGUS (Erratum 2 item 4's addendum: making "±" bind its number is the strict direction)."""
    assert verified(page, quote) is False


def test_plus_slash_minus_is_plus_minus():
    assert verified("The error was +/- 3% overall.", "The error was ± 3% overall.") is True
    assert verified("The error was ±3% overall.", "The error was ±3% overall.") is True


def test_ruling_4_a_plus_sign_stays_dropped():
    """The owner's ruling 4: '+3%' reads as '3%' (ARGUS's stricter '+' is not adopted)."""
    assert verified("Growth was +3% this year.", "Growth was 3% this year.") is True
    assert verified("Growth was +3% this year.", "Growth was +3% this year.") is True


def test_deviation_f_a_currency_sign_is_part_of_its_number():
    """Deviation (f): ARGUS drops "$", here it is part of the number (ruling 3 needs it): stricter, fail closed."""
    assert verified("The startup raised $50M in 2024.", "raised 50M") is False
    assert verified("The startup raised $50M in 2024.", "raised $50M") is True


@pytest.mark.parametrize("page,quote", [
    ("It costs $50 M a year.", "It costs $50"),
    ("It costs €3 k a year.", "It costs €3"),
    ("It costs £2 m a year.", "It costs £2"),
    ("It cost -$5 K overall.", "It cost -$5"),
])
def test_ruling_3_m_and_k_after_a_currency_led_number_are_magnitudes(page, quote):
    assert verified(page, quote) is False


def test_ruling_3_leaves_metres_and_whole_amounts_alone():
    assert verified("It costs $50 M a year.", "It costs $50 M a year.") is True
    assert verified("The pipe ran 50 m underground.", "The pipe ran 50") is True       # no currency: a metre reading


@pytest.mark.parametrize("page,quote", [
    ("The effect on mortality[12] was large in adults.", "The effect on mortality was large in adults."),
    ("It rose sharply.[3][4] Later studies disagreed.", "It rose sharply. Later studies disagreed."),
    ("cited by Smith[12].", "cited by Smith."),
    ("The trial found a large effect on mortality[12] (n = 300) in adults.", "a large effect on mortality (n = 300) in adults"),
    ("as the notes say[3](#fn3) it held", "as the notes say it held"),
    ("The effect on mortality[12] was large in adults.", "The effect on mortality[12] was large in adults."),
])
def test_argus_a_footnote_marker_is_dropped(page, quote):
    """ARGUS's _FOOTNOTE, adopted on the lead's instruction (a refused quote across a citation marker is a false fail)."""
    assert verified(page, quote) is True


@pytest.mark.parametrize("page,quote", [
    ("Set x[3] = 5 before the loop.", "Set x = 5 before the loop."),
    ("Set x[3] == 5 before the loop.", "Set x == 5 before the loop."),
    ("Set x[3] <= 5 before the loop.", "Set x <= 5 before the loop."),
    ("Then a[1][2] = 7 holds.", "Then a = 7 holds."),
    ("Then a[1][i] holds.", "Then a[i] holds."),
])
def test_a_code_subscript_is_not_a_footnote(page, quote):
    """Stricter than ARGUS, which drops every "[n]": a marker followed by "=" (or a comparator) or "[" is kept."""
    assert verified(page, quote) is False


@pytest.mark.parametrize("negator", ["dont", "doesnt", "cant", "isnt", "wont", "didnt", "aint", "shouldnt"])
def test_argus_a_contraction_without_its_apostrophe_negates(negator):
    """ARGUS's fold deletes the apostrophe, so its negators list "dont"; informal pages write them so (adopted)."""
    assert verified(f"The scheduler {negator} retry failed jobs.", "retry failed jobs") is False


def test_a_superscript_is_never_read_as_glued_digits():
    """NFKC reads "10²" as "102" (ARGUS keeps "10²" whole): a superscript reads as "^" and its digits."""
    assert verified("The area is 10² square metres.", "The area is 102 square metres.") is False
    assert verified("The area is 10² square metres.", "The area is 10^2 square metres.") is True
    assert verified("p = 2.3 × 10⁻⁵ overall", "p = 2.3 × 10^-5 overall") is True
    assert verified("p = 2.3 × 10⁻⁵ overall", "p = 2.3 × 10^5 overall") is False


@pytest.mark.parametrize("page,quote", [
    ("The area is 102 square metres.", "The area is 10² square metres."),
    ("The area grew to 10² km.", "The area grew to 10"),
    ("p was 2.3 × 10⁻⁵ in the trial", "p was 2.3 × 10"),
    ("R² of the models", "2 of the models"),
    ("grew 10² times", "2 times"),
])
def test_a_superscript_in_the_quote_folds_as_on_the_page_and_a_power_is_never_cut(page, quote):
    """The quote is folded like the page (no NFKC first: "10²" in a quote is not "102"); "^" is a token and a magnitude, so a
    segment neither ends at the base of a power nor starts at its exponent (rules (d) and (k))."""
    assert verified(page, quote) is False


@pytest.mark.parametrize("text", ["R² = 0.82 on the test set", "χ² = 3.84", "p < 10⁻⁵ overall", "σ² = 4"])
def test_a_verbatim_quote_with_a_superscript_verifies(text):
    assert verified(text + " with 1 df", text) is True


@pytest.mark.parametrize("page,quote", [
    ("They raised € 50 m in the round.", "They raised € 50"),
    ("They raised $ 50 M in the round.", "They raised $ 50"),
])
def test_ruling_3_a_currency_sign_set_off_by_a_space_still_leads_its_number(page, quote):
    assert verified(page, quote) is False


def test_a_spaced_currency_sign_is_its_number():
    assert verified("They raised € 50 m in the round.", "They raised €50 m") is True


def test_deviation_h_a_markdown_link_keeps_its_url():
    """Deviation (h): ARGUS reads "[text](url)" as its text; here the URL stays tokens (fail closed; not adopted, since it
    loosens the verifier and was not ruled)."""
    assert verified("See [the docs](https://a.b/c) for details.", "See the docs for details.") is False


def test_deviation_i_an_apostrophe_stays_inside_its_word():
    """Deviation (i): ARGUS deletes apostrophes ("don't" is "dont"); here the apostrophe stays, so "n't" marks a negator."""
    assert verified("Users don't need an account.", "Users dont need an account.") is False
    assert verified("Users don't need an account.", "Users don’t need an account.") is True


@pytest.mark.parametrize("page,quote", [
    ("They raised $50 B in the round.", "They raised $50"),
    ("They raised $50 b in the round.", "They raised $50"),
    ("They raised $50bn in the round.", "They raised $50"),
    ("They raised $50 bn in the round.", "They raised $50"),
])
def test_lead_l2_b_and_bn_after_a_currency_led_number_are_magnitudes(page, quote):
    """The lead's ruling L2 (2026-11-23, stricter): "$50" is refused on "$50 B" and "$50bn"."""
    assert verified(page, quote) is False


def test_lead_l2_b_without_a_currency_sign_is_a_word():
    assert verified("Plan 50 b was chosen.", "Plan 50") is True


def test_known_cost_a_trailing_sign_leads_the_next_number():
    # pinned: a sign written after its number glues onto the next number (fail-closed, documented in QuoteIndex)
    assert verified("Price 500 ₽ 3 items left", "3 items left") is False
    assert verified("Price 50 €\n3 items left", "3 items left") is False


def test_known_limit_a_trailing_sign_is_dropped():
    # pinned: a sign after its number is dropped, as in ARGUS (fail-open, documented in QuoteIndex)
    assert verified("They paid 50 € for it.", "They paid 50 $ for it") is True


def test_lead_l3_plain_plus_minus_is_plus_minus():
    """The lead's ruling L3: "+-" reads as "±" like "+/-", so rule (k) holds ("0.3" never starts right after it)."""
    assert verified("mean 4.1 +- 0.3 days", "0.3 days") is False
    assert verified("mean 4.1 +- 0.3 days", "mean 4.1 ± 0.3 days") is True


def test_lead_l4_a_footnote_link_target_has_no_whitespace():
    """The lead's ruling L4: "[2](any words)" is not a footnote, so its words (a negator too) stay tokens."""
    assert verified("Group[2](not significant) improved", "Group improved") is False
    assert verified("It rose sharply.[3](#fn3) Later studies disagreed.", "It rose sharply. Later studies disagreed.") is True


@pytest.mark.parametrize("page,quote", [
    ("They raised $1.2 tn in the round.", "They raised $1.2"),
    ("They raised $1.2 T in the round.", "They raised $1.2"),
    ("They raised $50 MM in the round.", "They raised $50"),
    ("They raised $50 bln in the round.", "They raised $50"),
    ("They raised ¥50 b in the round.", "They raised ¥50"),
    ("They paid ₹50 for it.", "They paid ¥50"),
    ("They paid ₽50 for it.", "They paid ₺50"), ("They raised ₽50 m in all.", "They raised ₽50"),
    ("They raised ₽50 m in all.", "They raised 50"), ("They paid ₪50 for it.", "They paid ₫50"),
])
def test_l2_trillion_mm_bln_and_every_currency_sign_lead_their_number(page, quote):
    """L2 widened (stricter): "tn", "trn", "T", "MM" and "bln" are magnitudes after a currency-led number, and "¥", "₹" and
    "₩" lead their number like "$", "€" and "£" (deviation (f)), so a currency swap is refused."""
    assert verified(page, quote) is False


@pytest.mark.parametrize("page,quote", [
    ("The run was 50 m long.", "The run was 50"), ("Plan 50 b was chosen.", "Plan 50"), ("$1.2 tn", "$1.2 tn"),
    ("costs ¥ 50 each", "costs ¥50 each"), ("cost ¥.5 each", "cost ¥0.5 each"),
    ("They paid ₽ 50 for it.", "They paid ₽50"), ("They paid ¥ 50 for it.", "They paid ¥50"),
])
def test_l2_widened_controls_stay_true(page, quote):
    assert verified(page, quote) is True


def test_l3_an_ascii_grid_border_is_a_known_fail_closed_cost():
    """L3's cost: each "+----+" border of a psql or tabulate grid reads as "±", so the first cell after one never starts a
    quote."""
    grid = "+----+-------+\n| id | value |\n+----+-------+\n|  1 |  0.5  |\n|  2 |  0.7  |\n+----+-------+"
    assert verified(grid, "1 | 0.5") is False
    assert verified(grid, "2 | 0.7") is True
