"""M4-5p: `trace_numbers` and `number_sources` (docs/contracts/M4b.md section 6.3), the T1 number floor. Pure, hermetic.

Every case of the M4-5p row's `trace_numbers` list is here, plus the token grammar's own corners (ranges, units, signs, dates,
list markers, identifiers) and the p-token phrasings of the round-3 review."""
from __future__ import annotations

import math

import pytest

from ds_agents.artifacts.numbers import REMOVED, NumberSources, number_sources, number_tokens, trace_numbers, traced_by


def src(*, collected=(), outputs=(), params=None, request_text=""):
    return number_sources(outputs=outputs, collected=collected, params=params, request_text=request_text)


def result(**fields):
    return ("result.json", fields)


def cell(text: str):
    return {"output_type": "stream", "name": "stdout", "text": text}


def untraced_of(text: str, sources: NumberSources) -> tuple[str, ...]:
    return trace_numbers(text, sources)[1]


# --- sources -------------------------------------------------------------------------------------------------------------------


def test_sources_collect_values_p_values_and_the_primary_p_from_collected_json_only():
    s = src(collected=[result(p=0.0268, g=0.6912, srm_p=0.4, nested={"x_p": 0.2, "n": 40})])
    assert set(s.values) == {0.0268, 0.6912, 0.4, 0.2, 40.0}
    assert list(s.values) == sorted(s.values)
    assert set(s.p_values) == {0.0268, 0.4, 0.2}
    assert s.p_primary == (0.0268,)


def test_p_keys_are_p_p_value_pvalue_or_end_in_underscore_p_at_any_depth_and_only_result_json_has_a_primary_p():
    nested = {"p_value": 0.8, "pvalue": 0.7, "dispersion_p": 0.6, "rate": 0.5, "pp": 0.4}
    s = src(collected=[("profile.json", {"p": 0.9, "a": nested})])
    assert set(s.p_values) == {0.9, 0.8, 0.7, 0.6}
    assert s.p_primary == ()                                     # only a collected result.json has a primary p
    assert 0.4 in s.values and 0.5 in s.values


def test_sources_read_cell_outputs_params_and_the_request_but_never_booleans_or_non_finite_numbers():
    outputs = [cell("n = 40, mean 12.5\n"),
               {"output_type": "display_data", "data": {"text/plain": "mean 3.25", "image/png": "iVBORw0KGgo"}},
               {"output_type": "execute_result", "data": {"application/vnd.dsa.aggregate+json": '{"rows": 7, "ok": true}'}},
               {"output_type": "execute_result", "data": {"application/vnd.dsa.aggregate+json": {"cols": [1, 2]}}}]
    s = src(outputs=outputs, params={"alpha": 0.05, "flag": True, "bad": float("nan")}, request_text="compare 3 arms")
    assert set(s.values) == {40.0, 12.5, 3.25, 7.0, 1.0, 2.0, 0.05, 3.0}      # True and NaN are not numbers; sorted, deduplicated
    assert s.p_values == () and s.p_primary == ()


def test_booleans_are_not_numbers():
    s = src(collected=[result(flag=True, off=False)])
    assert s.values == ()


# --- the README cases of the row ----------------------------------------------------------------------------------------------


def test_a_label_free_number_that_no_source_gives_is_removed_and_listed_and_the_p_is_kept():
    s = src(collected=[result(p=0.0268, g=0.6912)])
    text, untraced = trace_numbers("p = 0.027, Hedges g = 0.71", s)
    assert untraced == ("0.71",)
    assert text.startswith(f"p = 0.027, Hedges g = {REMOVED}")
    assert "## Numbers removed" in text and text.rstrip().endswith("- 0.71")


def test_a_clean_text_comes_back_unchanged_with_no_numbers_removed_section():
    s = src(collected=[result(p=0.0268)])
    assert trace_numbers("p = .027", s) == ("p = .027", ())


def test_p_below_a_bound_needs_the_primary_p_below_it():
    assert untraced_of("p = .027", src(collected=[result(p=0.0268)])) == ()
    assert untraced_of("p < .001", src(collected=[result(p=0.27)])) == (".001",)
    assert untraced_of("p < 0.001", src(collected=[result(p=3e-9)])) == ()
    assert untraced_of("p < 0.001", src(collected=[result(p=0.0)])) == ()         # an analytic underflow supports p < .001
    assert untraced_of("p ≤ 0.05", src(collected=[result(p=0.05)])) == ()
    assert untraced_of("p < 0.05", src(collected=[result(p=0.05)])) == ("0.05",)       # strictly below the bound


def test_a_diagnostics_p_never_supports_an_inequality():
    s = src(collected=[result(p=0.31, srm_p=0.0004)])
    assert untraced_of("the difference is significant (p < 0.001)", s) == ("0.001",)
    s = src(collected=[result(p=0.27, t=-1.1)])
    assert untraced_of("p < 0.001", s) == ("0.001",)


def test_an_inequality_bound_is_traced_by_inequality_only_even_when_a_p_value_equals_the_bound():
    assert untraced_of("p < 0.001", src(collected=[result(p=0.27, srm_p=0.001)])) == ("0.001",)


def test_exponents_use_the_printed_exponent_as_their_tolerance():
    assert untraced_of("p = 2.1e-8", src(collected=[result(p=0.03)])) == ("2.1e-8",)
    assert untraced_of("p = 2.1e-8", src(collected=[result(p=2.06e-8)])) == ()
    assert untraced_of("p = 3e-9", src(collected=[result(p=0.27)])) == ("3e-9",)
    assert untraced_of("p = 3e-9", src(collected=[result(p=3.4e-9)])) == ()


@pytest.mark.parametrize("claim", ["p-value: 0.05", "p of 0.05", "p ≈ 0.05", "p-value 0.05", "(p 0.05)", "two-sided p 0.05",
                                    "p-value under 0.05", "p value equal to 0.05", "p = 0.05", "p, 0.05", "P was 0.05",
                                    "adjusted p-value at 0.05", "p_adj: 0.05", "p-value below 0.05", "p equals 0.05"])
def test_a_param_never_traces_a_p_claim_however_it_is_phrased(claim):
    s = src(collected=[result(p=0.0012)], params={"alpha": 0.05})
    assert untraced_of(claim, s) == ("0.05",)


@pytest.mark.parametrize("claim", ["*p* = 0.05", "**p** = 0.05", "_p_ = 0.05", "*p*-value = 0.05", "p‑value = 0.05",
                                    "p was < 0.05", "p is < 0.05", "p-value of < 0.05", "p <= 0.05", "**p** < 0.05"])
def test_markdown_emphasis_non_breaking_hyphens_and_verb_plus_comparator_do_not_hide_a_p_claim(claim):
    s = src(collected=[result(p=0.27)], params={"alpha": 0.05})
    assert untraced_of(claim, s) == ("0.05",)


def test_a_p_less_or_equal_claim_is_an_inequality_in_ascii_too():
    assert untraced_of("p <= 0.04", src(collected=[result(p=0.27, rate=0.04)])) == ("0.04",)
    assert untraced_of("p <= 0.05", src(collected=[result(p=0.05)])) == ()


@pytest.mark.parametrize("text", ["Hedges g = _0.99_", "effect ...0.99", "effect **0.99**"])
def test_a_number_in_italics_or_after_an_ellipsis_is_still_a_token(text):
    assert untraced_of(text, NumberSources(values=())) == ("0.99",)


def test_a_ratio_with_a_one_digit_hour_is_not_an_iso_time():
    assert untraced_of("1:20 is removed", NumberSources(values=())) == ("1", "20")
    assert untraced_of("at 12:30", NumberSources(values=())) == ()


@pytest.mark.parametrize("claim", ["p-value: 0.0012", "p of 0.0012", "p ≈ 0.0012", "(p 0.0012)", "p-value under 0.0012"])
def test_the_same_phrasings_trace_against_the_p_value_itself(claim):
    s = src(collected=[result(p=0.0012)], params={"alpha": 0.05})
    assert untraced_of(claim, s) == ()


def test_p_greater_than_a_param_is_not_an_inequality_and_traces_as_a_plain_p_number():
    s = src(collected=[result(p=0.0012)], params={"alpha": 0.05})
    assert untraced_of("p > 0.05", s) == ("0.05",)


def test_a_cell_value_with_a_p_like_label_does_not_trace_p_less_than():
    s = src(outputs=[cell("{'p': 0.27, 'rate_b': 0.0004}\n")], collected=[result(p=0.27)])
    assert untraced_of("p < 0.001", s) == ("0.001",)


@pytest.mark.parametrize("text", ["P(X<Y) = 0.71", "Hedges g = 0.71", "step 2", "the top 5 %", "n = 40 and r = 0.71"])
def test_text_without_a_p_claim_traces_against_all_values(text):
    s = src(collected=[result(g=0.71, n=40, k=2, share=0.05, r=0.71)])
    assert untraced_of(text, s) == ()
    # and the p tokens are only those of a p claim: with no p-value among the sources they would all be removed
    assert untraced_of(text, NumberSources(values=s.values)) == ()


def test_rounding_is_a_tolerance_not_python_round():
    assert untraced_of("2.68", NumberSources(values=(2.675,))) == ()
    assert untraced_of("2.67", NumberSources(values=(2.675,))) == ()          # |2.675 - 2.67| = 0.005 is within one half unit
    assert untraced_of("2.69", NumberSources(values=(2.675,))) == ("2.69",)


def test_a_confidence_level_printed_as_a_percentage_traces_against_the_fraction():
    s = src(outputs=[cell("ci_level 0.95 [-0.0007, 0.0077]\n")])
    assert untraced_of("95 % CI −0.0007 to +0.0077", s) == ()


def test_percentage_points_trace_against_x_times_100_and_a_range_lower_bound_takes_its_upper_bounds_unit():
    s = src(collected=[result(rd=0.0035)], outputs=[cell("ci_level 0.95 [-0.0007, 0.0077]\n")])
    assert untraced_of("B converted 0.35 pp more than A (95 % CI −0.07 to +0.77 pp)", s) == ()
    assert untraced_of("B converted 0.35 percentage points more than A", s) == ()
    assert untraced_of("0.35 percentage-point gain", s) == ()
    assert untraced_of("0.36 pp", s) == ("0.36",)


def test_a_hyphen_between_digits_is_a_range_separator_not_a_sign():
    s = NumberSources(values=(0.12, 0.45))
    assert untraced_of("CI 0.12-0.45", s) == ()
    assert untraced_of("CI 0.12–0.45", s) == ()
    assert untraced_of("CI 0.12 to 0.45", s) == ()
    assert untraced_of("CI 0.12-0.50", s) == ("0.50",)


def test_signs_belong_to_a_number_only_after_whitespace_or_an_opening_character():
    s = NumberSources(values=(-1.1, 2.0))
    assert untraced_of("t = -1.1", s) == ()
    assert untraced_of("(−1.1)", s) == ()
    assert untraced_of("[-1.1, 2.0]", s) == ()
    assert untraced_of("t = 1.1", s) == ("1.1",)                               # signed as printed
    assert untraced_of("a-2.0", s) == ()                                        # a range-style hyphen: 2.0, no sign


def test_thousands_separators_and_a_mean_quoted_from_describe_are_traced():
    s = src(outputs=[{"output_type": "display_data", "data": {"text/plain": "        y\nmean  12.375\nstd    3.2\n"}}],
            collected=[result(n=12345)])
    assert untraced_of("mean 12.38, n = 12,345", s) == ()
    assert untraced_of("mean 12.99", s) == ("12.99",)


def test_the_documented_limit_a_label_is_not_checked_outside_a_p_claim():
    s = src(collected=[result(p=0.0268, g=0.6912)])
    text, untraced = trace_numbers("Hedges g = 0.03, p = 0.7", s)
    assert untraced == ("0.7",)                                                 # g = 0.03 is traced by the value 0.0268
    assert "Hedges g = 0.03" in text


def test_dates_times_list_markers_uris_hashes_step_ids_and_identifiers_are_not_numbers():
    s = NumberSources(values=())
    text = ("Run on 2026-11-10 at 12:30:05 or 2026-11-10T08:15:00Z.\n"
            "1. first point\n2) second point\n"
            "See art://demo/run_00000000000000000000000001/viz.chart.plot/report and stats.hypothesis_test.\n"
            f"sha {'0123456789abcdef' * 4}\n"
            "Columns x2, H0, step_3 and fig2.png.")
    assert trace_numbers(text, s) == (text, ())


def test_a_number_followed_by_a_word_character_is_one_token_to_the_end_of_its_word_and_an_ordinal_is_none():
    """M5a Revision 18's ruling 42 (the amended M4b 6.3 Tokens bullet): a suffixed token never traces."""
    assert untraced_of("5x faster, 10th, 3abc", NumberSources(values=())) == ("5x", "3abc")
    assert untraced_of("5x faster, 10th, 3abc", NumberSources(values=(3.0, 5.0, 10.0))) == ("5x", "3abc")


def test_the_power_of_ten_notation_tokenises_as_three_numbers():
    s = NumberSources(values=())
    assert untraced_of("p = 1.2 × 10^-5", s) == ("1.2", "10", "5")


def test_untraced_numbers_are_listed_in_order_with_duplicates_and_leave_their_unit_in_place():
    s = NumberSources(values=(1.0,))
    text, untraced = trace_numbers("rose 7 % then 7 % and 2", s)
    assert untraced == ("7", "7", "2")
    assert text.count(REMOVED) == 3 and "7" not in text.split("## Numbers removed")[0]
    assert f"{REMOVED} %" in text


def test_leading_dot_decimals_count_their_digits():
    s = NumberSources(values=(0.0268,), p_values=(0.0268,), p_primary=(0.0268,))
    assert untraced_of("p = .027", s) == ()
    assert untraced_of("p = .028", s) == (".028",)                              # three digits: the tolerance is 0.0005


def test_two_digit_p_is_within_half_a_unit_of_the_last_printed_digit():
    s = NumberSources(values=(0.0268,), p_values=(0.0268,), p_primary=(0.0268,))
    assert untraced_of("p = .03", s) == ()
    assert untraced_of("p = .04", s) == (".04",)


@pytest.mark.parametrize("text", ["value 1e400", "p = 1e309", "p < 2e999", "x 9.9E+400", "z 0e400"])
def test_a_number_beyond_float_range_is_removed_not_an_error(text):
    out, removed = trace_numbers(text, NumberSources(values=(1.0,), p_values=(0.5,), p_primary=(0.5,)))
    assert len(removed) == 1 and REMOVED in out


@pytest.mark.parametrize(("text", "token"), [("2.5x", "2.5x"), ("1.5M", "1.5M"), ("12,345k", "12,345k"), ("1.96σ", "1.96σ"),
                                             ("p = 0.04x", "0.04x"), ("5x", "5x"), ("about 1.5M users", "1.5M")])
def test_a_number_followed_by_a_word_character_is_replaced_whole_and_never_cut_inside_its_mantissa(text, token):
    """Ruling 42: the suffixed token is replaced whole and listed, whatever the sources hold."""
    sources = NumberSources(values=(0.04, 1.5, 1.96, 2.5, 5.0, 12345.0), p_values=(0.04,), p_primary=(0.04,))
    out, untraced = trace_numbers(text, sources)
    assert untraced == (token,)
    assert out == f"{text.replace(token, REMOVED)}\n\n## Numbers removed\n\n- {token}\n"


def test_only_iso_times_are_masked():
    s = NumberSources(values=())
    assert untraced_of("at 23:59 and 00:00:59", s) == ()
    assert untraced_of("40:15", s) == ("40", "15")
    assert untraced_of("99:99", s) == ("99", "99")
    assert untraced_of("24:00", s) == ("24", "00")


def test_numbers_in_an_https_url_are_masked_but_the_same_number_in_the_link_text_is_checked():
    text, untraced = trace_numbers("see [effect 0.77](https://example.com/a/0.77?x=3)", NumberSources(values=()))
    assert untraced == ("0.77",)
    assert text.splitlines()[0] == f"see [effect {REMOVED}](https://example.com/a/0.77?x=3)"


@pytest.mark.parametrize("text", ["analysed with scipy 1.14.1 and pandas 2.2.3", "server 10.0.0.1", "x=0.71.5"])
def test_a_dotted_or_comma_run_of_digits_is_not_cut_into_a_token(text):
    out, untraced = trace_numbers(text, NumberSources(values=()))
    assert (out, untraced) == (text, ())


def test_a_sentence_final_period_still_ends_a_token():
    assert untraced_of("p = 0.027.", NumberSources(values=())) == ("0.027",)


def test_a_comma_run_too_long_for_thousands_keeps_its_integer_part_as_a_token():
    assert untraced_of("1,2345", NumberSources(values=())) == ("1", "2345")


def test_a_time_with_seconds_above_59_and_an_impossible_date_are_not_masked():
    s = NumberSources(values=())
    assert untraced_of("at 23:59:61", s) == ("23", "59", "61")
    assert untraced_of("date 2024-13-45", s) == ("2024", "13", "45")
    assert untraced_of("2026-11-10 and 2026-11-10T08:30:00Z", s) == ()


@pytest.mark.parametrize("text", ["|[ref](https://x.org)|0.42|", "[a](https://x.org)0.42", "(https://x.org/a),0.42",
                                  "https://x.org/a;p=0.42", "art://p/r/s/report,0.42",
                                  "**https://x.org/a**0.42", "see https://x.org/a**0.42**"])
def test_text_stuck_to_the_end_of_a_url_is_still_checked(text):
    assert untraced_of(text, NumberSources(values=())) == ("0.42",)


@pytest.mark.parametrize("text", ["β_1 = 0.42", "σ_2 = 0.42"])
def test_underscore_between_unicode_alphanumerics_is_an_identifier(text):
    assert trace_numbers(text, NumberSources(values=(0.42,)))[0] == text


def test_a_number_joined_to_a_unicode_word_by_an_underscore_is_a_suffixed_token_replaced_whole():
    """Ruling 42 (C-F1): `_` is a word character and survives `_plain` between two alphanumerics."""
    assert untraced_of("2.5_σ", NumberSources(values=(0.42, 2.5))) == ("2.5_σ",)


# --- M5a Revision 18's ruling 42: suffixed and scaled numbers (the amended M4b 6.3 Tokens bullet) ---------------------------


def test_a_suffixed_number_never_traces_even_when_a_source_holds_its_mantissa():
    assert untraced_of("Revenue rose by $1.2M.", NumberSources(values=(1.2,))) == ("1.2M",)
    for text, token in (("About 24k users.", "24k"), ("3.5x faster", "3.5x"), ("in 100ms", "100ms"), ("2.5bn", "2.5bn"),
                        ("a 3D plot", "3D"), ("1e3x", "1e3x")):
        assert untraced_of(text, NumberSources(values=(2.5, 3.0, 3.5, 24.0, 100.0, 1000.0))) == (token,), text


def test_a_suffixed_token_runs_to_the_end_of_its_word_with_no_unit_and_an_infinite_value():
    (token,) = number_tokens("$1.2M.")
    assert (token.start, token.end, token.number_end, token.text, token.unit) == (1, 5, 5, "1.2M", "")
    assert token.value == math.inf and not traced_by(token, 1.2)


def test_a_scaled_number_never_traces_and_its_scale_word_stays():
    s = NumberSources(values=(1.2,))
    text, untraced = trace_numbers("Revenue was 1.2 million.", s)
    assert untraced == ("1.2",)
    assert text == f"Revenue was {REMOVED} million.\n\n## Numbers removed\n\n- 1.2\n"
    for word in ("thousand", "Million", "BILLION", "trillion", "mn", "bn"):
        assert untraced_of(f"about 1.2 {word} users", s) == ("1.2",), word
    (token,) = number_tokens("1.2 million")
    assert (token.end, token.number_end, token.text, token.value) == (3, 3, "1.2", math.inf)


def test_the_lower_bound_of_a_range_takes_the_scale_of_its_upper_bound():
    text, untraced = trace_numbers("Revenue was 1.2 to 1.5 million.", NumberSources(values=(1.2, 1.5)))
    assert untraced == ("1.2", "1.5")                                           # C-N4
    assert text.startswith(f"Revenue was {REMOVED} to {REMOVED} million.\n")
    assert untraced_of("1.2–1.5 bn", NumberSources(values=(1.2, 1.5))) == ("1.2", "1.5")


def test_the_named_residual_a_scale_word_after_any_other_separator_or_outside_the_list_still_traces():
    """Revision 18's named residual `Scaled numbers the rule misses`: pinned so a change to it is seen. Its suffixed upper
    bound (`1.2 to 1.5M`) is the lead's ruling B2's now, in the test below."""
    s = NumberSources(values=(1.2, 1.5))
    for text in ("1.2-million", "1.2  million", "1.2\u00a0million", "1.2\nmillion", "1.2 millions", "1.2 k", "1.2 M"):
        assert untraced_of(text, s) == (), text


@pytest.mark.parametrize("text", ["the 95th percentile", "the 21st day", "the 2.5th and 97.5th percentiles", "2nd and 3rd"])
def test_an_ordinal_is_not_a_token(text):
    assert trace_numbers(text, NumberSources(values=())) == (text, ())          # R18-M5: decimal ordinals too


def test_an_ordinal_is_lower_case_and_ends_its_word():
    s = NumberSources(values=())
    assert untraced_of("10TH", s) == ("10TH",) and untraced_of("10ths", s) == ("10ths",)
    assert untraced_of("1,000th", s) == ("1,000th",) and untraced_of(".5th", s) == (".5th",)


def test_a_unit_wins_over_a_suffix():
    assert untraced_of("0.35pp", NumberSources(values=(0.0035,))) == ()
    assert untraced_of("5ppm", NumberSources(values=(5.0,))) == ("5ppm",)


def test_a_suffixed_or_scaled_number_is_no_source():
    """`request_numbers` and the cell outputs hold finite values only (the amended text)."""
    s = src(outputs=[cell("took 5x longer; 1.2 million rows; 7 files\n")], request_text="is $1.2M right for 3 arms?")
    assert s.values == (3.0, 7.0)


_NONE = NumberSources(values=())


@pytest.mark.parametrize("text", ["_2026-11-10_ done", "at _14:05_ sharp", "see results_2026-11-10.csv", "x_14:05_y",
                                  "until ...2026-11-10", "until ...14:05", "see ...2026-11-10 done", "at ..14:05 done",
                                  "a_14:05 done", "see results2026-11-10.csv", "build x14:05", "at T14:05"])
def test_dates_and_times_in_emphasis_or_joined_by_underscore_are_untouched(text):
    assert trace_numbers(text, _NONE) == (text, ())


def test_plain_dates_and_times_stay_masked_and_a_ratio_is_still_checked():
    assert trace_numbers("on 2026-11-10 at 14:05", _NONE) == ("on 2026-11-10 at 14:05", ())
    out, removed = trace_numbers("ratio 40:15", _NONE)
    assert removed == ("40", "15") and out.count(REMOVED) == 2


@pytest.mark.parametrize("text", ["see sales.2026-11-10.csv", "in report.2026-11-10.md now", "at 14:05Z sharp",
                                  "at 14:05+04:00 sharp", "at 14:05: then", "on 2026-11-10T14:05Z done"])
def test_dates_and_times_joined_by_a_dot_or_with_a_zone_or_before_a_colon_are_untouched(text):
    # lead, M4b Revision 14: the masks' boundaries match the identifier rule; a zone designator and sentence colon are ISO
    assert trace_numbers(text, _NONE) == (text, ())


def test_a_number_that_underflows_is_untraced_even_against_a_zero_source():
    zero = NumberSources(values=(0.0,))
    for printed in ("1e-400", "3e-9999", "0." + "0" * 400 + "1"):
        out, removed = trace_numbers(f"the value is {printed} here", zero)
        assert removed == (printed,), printed


def test_a_list_marker_is_read_on_the_raw_text_only_so_bold_leading_numbers_are_checked():
    out, removed = trace_numbers("**42.** of users churned", _NONE)
    assert removed == ("42",)
    assert trace_numbers("42. first item", _NONE) == ("42. first item", ())


def test_no_string_can_crash_the_floor():
    import random
    rnd = random.Random(7)
    alphabet = "0123456789eE+-−.,_:%*pP<= \n٣٤²x"
    cases = ["1e" + "9" * 4301, "9" * 5000, "1e-" + "9" * 4301 + "%", "." + "9" * 5000 + "e9999", "1e9999", "0.0e-9999",
             "p = 1e99999", "١٢٣e٤", "_" + "1" * 5000 + "_"]
    cases += ["".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 60))) for _ in range(400)]
    for text in cases:
        out, _ = trace_numbers(text, NumberSources(values=(1.0, 1e300), p_values=(0.01,), p_primary=(0.01,)))
        assert isinstance(out, str)
        assert isinstance(number_sources(request_text=text, outputs=[{"output_type": "stream", "text": text}]), NumberSources)


@pytest.mark.parametrize("text", ["https://x.org/__init__/0.5 here", "https://x.org/a..b/0.5 here"])
def test_urls_with_double_underscore_or_dots_are_masked_whole(text):
    assert trace_numbers(text, _NONE) == (text, ())


def test_an_over_long_exponent_stays_a_token_and_is_removed_unless_it_traces():
    for text in ["p = 1e-12345", "p = 1e-00001", "p < 1e-00009", "growth 2.5E+00010 pp", "x = 1e+" + "9" * 5000]:
        out, removed = trace_numbers(text, NumberSources(values=(1.0,), p_values=(0.5,), p_primary=(0.5,)))
        assert removed and REMOVED in out, text
    assert trace_numbers("x = 2.5e00003", NumberSources(values=(2500.0,))) == ("x = 2.5e00003", ())
    assert trace_numbers("x = 2.5e00003", _NONE)[1] == ("2.5e00003",)


def test_deeply_nested_json_never_crashes_number_sources():
    import json

    from ds_agents.policy.data_policy import AGG_MIME
    for depth in (1500, 2000):
        raw = "[" * depth + "7.25" + "]" * depth
        value = json.loads(raw)
        for s in (number_sources(collected=[("x.json", value)]), number_sources(params=value),
                  number_sources(outputs=[{"output_type": "display_data", "data": {AGG_MIME: value}}]),
                  number_sources(outputs=[{"output_type": "display_data", "data": {AGG_MIME: raw}}])):
            assert 7.25 in s.values


def test_unreadable_aggregates_and_huge_ints_never_crash_number_sources():
    from ds_agents.policy.data_policy import AGG_MIME
    big = 10 ** 400
    for agg in ["{", '{"n": ' + "9" * 5000 + "}", "[" * 100000 + "]" * 100000, "rows 1152921504606846976", {"n": big}]:
        out = {"output_type": "display_data", "data": {AGG_MIME: agg}}
        assert isinstance(number_sources(outputs=[out]), NumberSources)
    assert 1152921504606846976.0 in number_sources(outputs=[{"output_type": "display_data",
                                                             "data": {AGG_MIME: "rows 1152921504606846976"}}]).values
    s = number_sources(collected=[("result.json", {"p": big, "n": big})], params={"k": big})
    assert s.values == () and s.p_primary == ()


def test_many_dated_lines_are_traced_in_linear_time():
    import time
    text = "".join(f"{i} 2026-11-10 {i}.5\n" for i in range(30000))
    t0 = time.monotonic()
    trace_numbers(text, _NONE)
    number_sources(outputs=[cell(text)])
    assert time.monotonic() - t0 < 10


@pytest.mark.parametrize(("text", "expected"), [
    ("lift 0.5(evil.invalid/p) b", rf"lift {REMOVED}\(evil.invalid/p) b"),          # no inline link
    ("!0.5(//evil.invalid/i.png)", rf"!{REMOVED}\(//evil.invalid/i.png)"),          # no inline image
    ("0.5: //evil.invalid/d", rf"{REMOVED}\: //evil.invalid/d"),                    # no reference definition
    ("x 0.5[r] y", rf"x {REMOVED}\[r] y"),                                          # no reference link
    ("about 0.5 (n = 1)", f"about {REMOVED} (n = 1)"),                              # a space already separates: unchanged
])
def test_marker_never_opens_a_link_or_a_definition(text: str, expected: str) -> None:
    out, removed = trace_numbers(text, NumberSources(values=(1.0,)))
    assert out.partition("\n\n## Numbers removed")[0] == expected and removed == ("0.5",)


# --- the review of M5-4's prerequisites (2026-11-18) ----------------------------------------------------------------------------


def test_a_suffixed_lower_bound_of_a_range_keeps_no_unit():
    """Review A6: the amended text gives a suffixed token `unit` ""; only another lower bound takes its upper bound's unit."""
    assert [(t.text, t.unit) for t in number_tokens("5x to 10%")] == [("5x", ""), ("10%", "%")]
    assert [(t.text, t.unit) for t in number_tokens("from 2x-10 pp")] == [("2x", ""), ("10 pp", "pp")]
    assert [(t.text, t.unit) for t in number_tokens("5 to 10%")] == [("5", "%"), ("10%", "%")]
    low, high = number_tokens("5x to 10 million")
    assert (low.unit, low.value, high.value) == ("", math.inf, math.inf)


def test_a_number_with_an_exponent_before_an_ordinal_ending_is_a_suffixed_token_not_an_ordinal():
    assert untraced_of("the 1e5th item", NumberSources(values=(1.0, 5.0, 1e5))) == ("1e5th",)


def test_an_anchor_or_an_emphasis_marker_before_a_scale_word_or_a_suffix_never_hides_it():
    """The lead's ruling B1 (2026-11-18, review B1): number_tokens looks past footnote anchors and the blanked emphasis markers
    between a number and the next word before testing for a scale word or a suffix. The anchor and the word stay."""
    s = NumberSources(values=(1.2, 1.5, 12.0))
    for text in ("1.2[^c] million", "$1.2[^c]M", "**1.2** million", "**1.2** million[^c]", "**1.2**M", "1.2 million[^c]",
                 "*1.2* million", "__1.2__ bn", "**1.2**[^c] million", "1.2 **million**", "1.2[^c][^d]k"):
        assert untraced_of(text, s) == ("1.2",), text
    assert untraced_of("1.2[^c] to 1.5 million", s) == ("1.2", "1.5")
    assert trace_numbers("$1.2[^c]M", s)[0].startswith(f"${REMOVED}\\[^c]M\n")
    (token,) = number_tokens("1.2[^c] million")
    assert (token.end, token.number_end, token.text, token.value) == (3, 3, "1.2", math.inf)
    assert untraced_of("1.2[^c] users, 12*12 and **12**, 1.5[^c].", s) == ()   # no scale word, no letter (a digit): traced


def test_every_number_of_a_joined_run_that_ends_in_a_scale_word_or_a_suffix_never_traces():
    """The lead's ruling B2 (2026-11-18, review B2), as the lead narrowed it: a range (`a to b`, `a-b`, `a`U+2013`b`,
    `between a and b`) or a list whose last member follows `and` or `or` that ends in a scale word or a suffix is cut whole;
    a comma joins only inside such a list, whitespace alone never joins, and any other word ends the run there."""
    s = NumberSources(values=(1.2, 1.5, 12.0))
    assert untraced_of("In 2023, 1.2 million users", NumberSources(values=(1.2, 2023.0))) == ("1.2",)   # no run
    assert untraced_of("3 5 million", NumberSources(values=(3.0, 5.0))) == ("5",)                       # whitespace alone
    assert untraced_of("1.2[^c] 1.5 million", s) == ("1.5",) and untraced_of("1.2, 1.5 million", s) == ("1.5",)
    assert untraced_of("1.2 and 1.5, 12 million", s) == ("12",)                 # its last member follows a comma: no list
    assert untraced_of("12, 1.2 million then 1.5 AND 1.5 bn", s) == ("1.2", "1.5", "1.5")   # a list ends at its break
    assert untraced_of("between 1.2 and 1.5 million", s) == ("1.2", "1.5")
    assert untraced_of("1.2, 1.5 and 12 million", s) == ("1.2", "1.5", "12")
    assert untraced_of("1.2, 1.5, or 12bn", s) == ("1.2", "1.5", "12bn")
    assert untraced_of("1.2 - 1.5 – 12 thousand", s) == ("1.2", "1.5", "12")
    assert untraced_of("1.2 to 1.5M", s) == ("1.2", "1.5M")                    # a suffix ends a run as a scale word does
    assert untraced_of("1.2 users and 1.5 million", s) == ("1.5",)
    assert untraced_of("1.2, 12 users, 1.5 million", s) == ("1.5",)
    assert untraced_of("1.2 and 1.5 million users, 12", s) == ("1.2", "1.5")
