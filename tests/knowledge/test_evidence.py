"""M6-2 evidence (docs/contracts/M6.md section 3.4, 3.5, 3.8, 3.9, 9.2): the quote verifier, conflict rules,
confidence, the report
checks and the evidence_index writer. Hermetic; the one pg test runs only where a throwaway server is configured."""
from __future__ import annotations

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
