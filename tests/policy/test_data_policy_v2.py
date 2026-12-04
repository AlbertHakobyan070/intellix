"""M5-F: FILTER_V2 (M5a §7.7 as amended by Revision 12's M5-F rulings 1 to 14 and 23): the result, platform, checks.run and
report.model rules, the version gate, and the extended sentinel golden."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import time

import pytest

from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import MethodChoice
from ds_agents.policy.data_policy import (
    FILTER_V1,
    FILTER_V2,
    DataPolicyFilter,
    flagged_columns,
    flagged_labels,
    scrub_values,
    show_limits,
)
from ds_agents.redact import scrub_text
from tests.policy.test_data_policy import _profile

F = DataPolicyFilter(FILTER_V2)                 # FILTER_V3 is the default from M6 (A2); these cases pin V2
RES = "input:result.json:r"
SPEC = "input:spec.json:s"
MCJ = "input:method_choice.json:m"
MCP = "input:method_choice.platform:m"
WH = {"_withheld": "data_policy redacted"}
SENT = "ZQX-SENTINEL-41"
EMAIL = "alice@example.com"
NUM = "7319.8642"
P0, P5, P24, P50, P10K = (show_limits("redacted", max_n=n) for n in (0, 5, 24, 50, 10000))


def h8(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:8]


def ft(text, policy, source=RES, **kw) -> str:
    return F.filter_text(text if isinstance(text, str) else json.dumps(text), data_policy=policy, source=source, **kw)


def fj(text, policy, source=RES, **kw):
    return F.filtered_json(text if isinstance(text, str) else json.dumps(text), data_policy=policy, source=source, **kw)


def agg(values, n=12, title="t"):
    return {"title": title, "values": values, "n": n}


def red(obj, producer=P50, **kw):
    return json.loads(ft(obj, "redacted", producer=producer, **kw))


def mc(**over) -> dict:
    d = {"table": "t", "digest": "a" * 64, "rule_id": "r1", "selected": {"test": "welch"}, "alternatives": [{"test": "mw"}],
         "rule_or_rationale": "rule r1", "why_not": "none", "source": "table", "tie": False, "options": ["welch", "mw"],
         "missing_inputs": [], "choice_id": "step.a:t", "inputs": {"workload": "oltp", "n": 3}, "decided_by": "table"}
    d.update(over)
    return MethodChoice.model_validate(d).model_dump(mode="json")


def alias_name(prefix: str) -> str:
    """A name whose 8-hex hash is all letters a-f, so that `col_<hash>` fits the key pattern."""
    return next(n for n in (f"{prefix}{i}" for i in range(500_000)) if re.fullmatch("[a-f]{8}", h8(n)))


# --- ruling 14: the version gate -----------------------------------------------------------------------------------------

def test_r14_default_is_v2_and_v1_is_unchanged():
    assert FILTER_V1.version == 1 and FILTER_V2.version == 2 and F.rules is FILTER_V2
    assert FILTER_V2 == dataclasses.replace(FILTER_V1, version=2)
    v1 = DataPolicyFilter(FILTER_V1)
    for kind in ("result.json", "spec.json", "method_choice.json", "report.model"):
        for pol in ("cloud_ok", "redacted"):
            assert v1.filter_text("{}", data_policy=pol, source=f"input:{kind}:r") == f"[metadata only: {kind}]"
    assert v1.filter_text("{}", data_policy="cloud_ok", source=MCP) == "[metadata only: method_choice.platform]"
    for pol in ("cloud_ok", "redacted", "local_only"):
        assert v1.filter_text("{}", data_policy=pol, source="checks.run") == "[withheld: egress_rule_missing:checks.run]"
    assert v1.filtered_json("{}", data_policy="cloud_ok", source=RES) is None
    assert v1.filtered_json("{}", data_policy="local_only", source=RES) is None


# --- ruling 1: the producer's limits --------------------------------------------------------------------------------------

def test_r1_producer_max_n_gates_aggregates():
    body = {"m": agg({"mean_x": 7319.8642}, n=10)}
    for kw in ({"producer": P0}, {"producer": None, "show": show_limits("redacted", max_n=10000)}, {"producer": P5}):
        out = ft(body, "redacted", **kw)
        assert out == json.dumps(WH, separators=(",", ":")) and NUM not in out
    assert "7319.8642" in ft(body, "redacted", producer=P50)
    big = {"m": agg({"mean_x": 7319.8642}, n=5000)}
    assert NUM not in ft(big, "redacted", producer=P24) and "7319.8642" in ft(big, "redacted", producer=P10K)


def test_r1_cloud_ok_ignores_producer():
    body = {"m": agg({"v": 1})}
    assert ft(body, "cloud_ok") == ft(body, "cloud_ok", producer=P0) == ft(body, "cloud_ok", producer=P50)


# --- ruling 2: flagged and flagged_labels ---------------------------------------------------------------------------------

def test_r2_flagged_label_value_and_alias():
    out = red({"m": agg({"city": 3, "other": 4})}, flagged=frozenset({"city"}))
    assert out["m"]["values"] == {f"col_{h8('city')}": "<value>", "other": 4}
    out = red({"m": agg({"salary_2": 3})}, flagged=frozenset({"salary_2"}))          # a digit: its alias, never k<i>
    assert list(out["m"]["values"]) == [f"col_{h8('salary_2')}"]


def test_r2_flagged_value_masked_under_cloud_ok_and_key_kept():
    out = json.loads(ft({"salary": 7319, "other": 5}, "cloud_ok", flagged=frozenset({"salary"})))
    assert out == {"salary": "<value>", "other": 5}


def test_r2_flagged_labels_hash_under_both_policies():
    labels = frozenset({"springfield"})
    assert json.loads(ft({"springfield": 1}, "cloud_ok", flagged_labels=labels)) == {f"lab_{h8('springfield')}": 1}
    out = red({"m": agg({"springfield": 25})}, flagged_labels=labels)
    assert list(out["m"]["values"]) == [f"lab_{h8('springfield')}"]


def test_r2_flagged_columns_and_labels_from_profiles_and_invalid_flags_nothing():
    p = _profile()
    assert flagged_columns([p]) == frozenset({"city"}) and flagged_labels([p]) == frozenset({"Springfield", "Yerevan"})
    assert flagged_columns([json.dumps(p)]) == frozenset({"city"})                       # JSON text, as unit_bound takes
    bad = {**p, "n_rows": -1}
    assert flagged_columns([bad, {"x": 1}, "not json", None]) == frozenset() and flagged_labels([bad, {"x": 1}]) == frozenset()
    unflagged_arm = _profile(arms={"column": "salary", "k": 2, "counts": {"a": 25, "b": 25}, "n_min": 25})
    assert flagged_labels([unflagged_arm]) == frozenset() and flagged_columns([unflagged_arm]) == frozenset({"city"})


# --- ruling 3: no string passes -------------------------------------------------------------------------------------------

def test_r3_redacted_kept_aggregate_has_no_string():
    a = {"title": EMAIL, "values": {EMAIL: EMAIL, "ok": 4}, "n": 12}
    out = ft({"m": a}, "redacted", producer=P50)
    assert "@" not in out
    got = json.loads(out)["m"]
    assert got["title"] == "<value>" and got["values"] == {"k1": "<value>", "ok": 4} and got["n"] == 12


def test_r3_marker_rows_and_table_strings():
    a = {"title": "t", "values": [{"g": "a", "n": 12}, "<10"], "n": 12}
    assert red({"m": a})["m"]["values"] == [{"g": "<value>", "n": 12}, "<value>"]


def test_r3_cloud_ok_strings_and_keys():
    out = ft({EMAIL: 1}, "cloud_ok")
    assert "@" not in out and json.loads(out) == {"k1": 1}
    got = json.loads(ft({"a": "x", "b": [1, True, None, 2.5, "y"], "c": {"d": SENT}}, "cloud_ok"))
    assert got == {"a": "<value>", "b": [1, True, None, 2.5, "<value>"], "c": {"d": "<value>"}}


# --- ruling 5: redacted holds aggregates only -----------------------------------------------------------------------------

def test_r5_scalar_members_give_only_withheld():
    out = ft({str(i): i for i in range(7320)}, "redacted", producer=P50)
    assert json.loads(out) == WH and "7319" not in out


def test_r5_digit_keyed_aggregates_keep_at_most_show_max_rows():
    out = ft({str(i): agg({"v": i}, n=10) for i in range(7320)}, "redacted", producer=P50)
    got = json.loads(out)
    keys = [k for k in got if k != "_withheld"]
    assert len(keys) == 50 and got["_withheld"] == "data_policy redacted" and "7319" not in out
    assert all(re.fullmatch(r"k(\d+)", k) and int(k[1:]) <= 50 for k in keys)


def test_r5_other_members_dropped_not_shown():
    out = ft({"premium_tier_x": 3}, "redacted", producer=P50)
    assert "premium_tier_x" not in out and json.loads(out) == WH
    only_withheld = '{"_withheld":"data_policy redacted"}'
    assert ft({"n": 9}, "redacted", producer=P50) == ft({"a": agg(1, n=9)}, "redacted", producer=P50) == only_withheld
    assert json.loads(ft({}, "redacted", producer=P50)) == {}                            # nothing dropped: no marker
    kept = red({"ok": agg(1), "bad": agg(1, n=5), "after": agg(2)})
    assert set(kept) == {"ok", "after", "_withheld"}


def test_r5_flagged_member_dropped():
    out = red({"city": agg(1), "ok": agg(2)}, flagged=frozenset({"city"}))
    assert set(out) == {"ok", "_withheld"}


def test_r5_sixty_one_row_aggregates_give_fifty_plus_withheld():
    keys = [chr(97 + i // 26) + chr(97 + i % 26) for i in range(60)]
    out = red({k: agg({"v": 1}) for k in keys})
    assert len(out) == 51 and out["_withheld"] == "data_policy redacted" and set(out) - {"_withheld"} == set(keys[:50])


def test_r5_char_bound_drops_first_overflow_and_every_later_member():
    f = DataPolicyFilter(dataclasses.replace(FILTER_V2, cloud_ok_chars=150))
    body = json.dumps({k: agg({"v": 1}) for k in ("aa", "bb", "cc", "dd", "ee")})
    out = json.loads(f.filter_text(body, data_policy="redacted", source=RES, producer=P50))
    assert 0 < len(out) - 1 < 5 and out["_withheld"] == "data_policy redacted"
    assert all(k in "aabbccddee" for k in out if k != "_withheld")
    labels = {f"label_{c}": 1 for c in "abcdefgh"}                                      # the first overflow drops every later one
    got = json.loads(f.filter_text(json.dumps({"aa": agg({"v": 1}), "bb": agg(labels), "cc": agg({"v": 1})}),
                                   data_policy="redacted", source=RES, producer=P50))
    assert set(got) == {"aa", "_withheld"}
    f = DataPolicyFilter(dataclasses.replace(FILTER_V2, cloud_ok_chars=60))
    got = json.loads(f.filter_text(json.dumps({"aa": agg({"v": 1}, title="t" * 64)}), data_policy="redacted", source=RES,
                                   producer=P50))
    assert "aa" in got


@pytest.mark.parametrize("producer", [None, P0, P5])
def test_r5_blind_producer_gives_exactly_one_member(producer):
    body = {"p_value": 0.03, "label": SENT, "x": 7319.8642, "premium_tier_x": 1, "m": agg(1)}
    assert ft(body, "redacted", producer=producer) == '{"_withheld":"data_policy redacted"}'
    assert fj(body, "redacted", producer=producer) == WH


def test_r5_key_cust_00123_on_an_aggregate_becomes_position():
    out = red({"m": agg({"cust_00123": 3})})
    assert list(out["m"]["values"]) == ["k1"] and "cust_00123" not in json.dumps(out)


def test_r5_non_object_under_redacted_is_not_json():
    for t in ("[1,2]", "7", '"s"', "null"):
        assert ft(t, "redacted", producer=P50) == "[withheld: not_json]" and fj(t, "redacted", producer=P50) is None


# --- ruling 6: key precedence and collisions ------------------------------------------------------------------------------

def test_r6_key_order_of_precedence_under_cloud_ok():
    out = json.loads(ft({"salary": 1, "springfield": 2, "plain_key": 3, "Bad Key": 4, "has9": 5}, "cloud_ok",
                        flagged=frozenset({"salary"}), flagged_labels=frozenset({"springfield", "salary"})))
    assert out == {"salary": "<value>", f"lab_{h8('springfield')}": 2, "plain_key": 3, "k4": 4, "k5": 5}


def test_r6_cloud_ok_position_counts_all_members_redacted_counts_kept():
    assert json.loads(ft({"A": 1, "B": 2}, "cloud_ok")) == {"k1": 1, "k2": 2}
    out = red({"x1": agg(1, n=5), "x2": agg(1)})                                          # the first is dropped
    assert set(out) == {"k1", "_withheld"}


def test_r6_cell_key_equal_to_a_letter_alias_drops_the_later_member():
    name = alias_name("lbl")
    alias = f"lab_{h8(name)}"
    assert re.fullmatch(r"^[a-z][a-z_]{0,63}$", alias)
    out = json.loads(ft({name: 1, alias: 2, "other": 3}, "cloud_ok", flagged_labels=frozenset({name})))
    assert out == {alias: 1, "other": 3, "_withheld": "[… 1 withheld]"}
    cname = alias_name("col")
    nested = red({"m": agg({cname: 1, f"col_{h8(cname)}": 2}), "ok": agg(1)}, flagged=frozenset({cname}))
    assert set(nested) == {"ok", "_withheld"}                                           # a nested collision drops the member
    top = red({name: agg(1), alias: agg(2)}, flagged_labels=frozenset({name}))          # a top-level one drops the later member
    assert set(top) == {alias, "_withheld"} and top[alias]["values"] == 1


def test_r6_withheld_key_cannot_be_forged():
    assert json.loads(ft({"_withheld": 1, "a": 2}, "cloud_ok")) == {"k1": 1, "a": 2}
    out = json.loads(ft({"_withheld": 1, "a": 2}, "cloud_ok", flagged=frozenset({"_withheld"})))
    assert out == {"a": 2, "_withheld": "[… 1 withheld]"}


# --- ruling 7: bounded structure under cloud_ok ----------------------------------------------------------------------------

def test_r7_arrays_keep_first_twenty_with_marker():
    got = json.loads(ft({"a": list(range(50)), "b": [1, 2]}, "cloud_ok"))
    assert got["a"] == [*range(20), "[… 30 withheld]"] and got["b"] == [1, 2]
    assert json.loads(ft(list(range(25)), "cloud_ok")) == [*range(20), "[… 5 withheld]"]
    assert json.loads(ft(list(range(20)), "cloud_ok")) == list(range(20))


def test_r7_big_artifact_parses_within_bound_and_later_members_are_withheld():
    body = {f"m_{chr(97 + i // 676)}{chr(97 + i // 26 % 26)}{chr(97 + i % 26)}": "x" * 30 for i in range(400)}
    assert len(json.dumps(body)) > 6000
    out = ft(body, "cloud_ok")
    got = json.loads(out)
    assert len(out) <= FILTER_V2.cloud_ok_chars and re.fullmatch(r"\[… \d+ withheld\]", got["_withheld"])
    kept = [k for k in got if k != "_withheld"]
    assert kept == sorted(kept) and kept[0] == "m_aaa"
    assert int(re.search(r"\d+", got["_withheld"]).group()) == 400 - len(kept)
    last = sorted(body)[-1]
    assert last not in got and last not in fj(body, "cloud_ok")                         # a pointer to it gives "<value>"


def test_r7_small_object_has_no_marker_and_scalars_pass():
    assert ft({"b": 1, "a": 2}, "cloud_ok") == '{"a":2,"b":1}'
    assert ft("7", "cloud_ok") == "7" and ft("null", "cloud_ok") == "null" and ft('"s"', "cloud_ok") == '"<value>"'


def test_r7_top_level_array_char_bound():
    out = ft(["x" * 30] * 20, "cloud_ok")
    assert json.loads(out) == ["<value>"] * 20
    f = DataPolicyFilter(dataclasses.replace(FILTER_V2, cloud_ok_chars=60))
    got = json.loads(f.filter_text(json.dumps([1.5] * 20), data_policy="cloud_ok", source=RES))
    assert got[-1] == f"[… {20 - (len(got) - 1)} withheld]" and len(got) < 21


# --- ruling 8: filtered_json ---------------------------------------------------------------------------------------------

CASES = [
    {"x": 7319.8642, "label": SENT},
    {"n": 1000, "train_keys": ["cust_00123", "u_123"]},
    {"m": agg({"mean": 1.5, "city": 3}), "other": agg([{"g": "a", "n": 12}, "<10"])},
    {"a": list(range(50)), EMAIL: [{"b": None}]},
    [1, "x", {"y": 2}],
]


@pytest.mark.parametrize("body", CASES)
@pytest.mark.parametrize("policy", ["cloud_ok", "redacted"])
def test_r8_filter_text_is_jcs_of_filtered_json(body, policy):
    kw = {"producer": P50, "flagged": frozenset({"city"})}
    text, view = ft(body, policy, **kw), fj(body, policy, **kw)
    if view is None:
        assert text == "[withheld: not_json]"
    else:
        assert text == jcs(view).decode()


def test_r8_platform_and_checks_views_match_too():
    for pol in ("cloud_ok", "redacted"):
        assert ft(mc(), pol, MCP) == jcs(fj(mc(), pol, MCP)).decode()
        chk = {"check_id": "report.numbers_traced", "status": "fail", "message": "m", "details": {"a": 1}}
        assert fj(chk, pol, "checks.run") is None                         # ruling 8: no structure for checks.run
    assert fj({"x": 1}, "cloud_ok", "profiler.profile") is None and fj("{}", "cloud_ok", "input:data.csv:d") is None
    assert fj("{}", "cloud_ok", "nonsense") is None and fj("{", "cloud_ok") is None
    assert fj(mc(), "cloud_ok", MCP) == mc() and fj({"bad": 1}, "cloud_ok", MCP) is None


def test_r8_pointer_to_a_dropped_redacted_member_is_absent():
    got = fj({"a": agg(1), "b": agg(1, n=5)}, "redacted", producer=P50)
    assert set(got) == {"a", "_withheld"}


def test_r8_local_only_gives_scrubbed_parsed_value():
    secret = "sk-" + "a" * 40
    got = fj('{"k": "\\u0073k-' + "a" * 40 + '", "' + secret + '": [1, "' + secret + '"]}', "local_only")
    assert got == {"k": "[redacted:sk]", "[redacted:sk]": [1, "[redacted:sk]"]}
    assert fj('"\\u0073k-' + "a" * 40 + '"', "local_only") == "[redacted:sk]"
    assert fj({"x": 7319.8642}, "local_only") == {"x": 7319.8642}
    assert ft('{"k":  "v"}', "local_only") == '{"k":  "v"}' and fj("{", "local_only") is None


# --- ruling 9: secrets scrubbed before any test or cut ---------------------------------------------------------------------

def test_r9_escaped_secret_in_cloud_ok_and_checks_cut():
    out = ft('{"a": "\\u0073k-' + "a" * 40 + '"}', "cloud_ok")
    assert "sk-" not in out and "redacted" not in out                                    # a string becomes <value> whole
    msg = "1234 " * 50 + "sk-" + "a" * 40                     # scrub_values lengthens the numbers: the key would straddle 300
    assert len(msg) <= 300
    r = ft({"check_id": "report.numbers_traced", "status": "fail", "message": msg}, "cloud_ok", "checks.run")
    assert "sk-" not in r and "sk-" not in ft({"check_id": "a.b", "status": "fail", "message": msg}, "cloud_ok", "checks.run")
    key = ft({"m": agg({"sk-" + "a" * 40: 1})}, "redacted", producer=P50)
    assert "sk-" not in key


# --- ruling 10: parse and canonical form -----------------------------------------------------------------------------------

BAD_JSON = ['{"a": 1, "a": 2}', '{"a": NaN}', f'{{"a": {2**60}}}', '{"a": 1e999}', '{"a": "\\ud800"}', "[" * 10000 + "]" * 10000,
            '{"a": Infinity}', '{"\\u00e9": 1, "e\\u0301": 2}', "not json", ""]


@pytest.mark.parametrize("text", BAD_JSON)
def test_r10_unparseable_or_uncanonical_is_not_json(text):
    for pol in ("cloud_ok", "redacted"):
        for src in (RES, SPEC, MCJ):
            assert ft(text, pol, src, producer=P50) == "[withheld: not_json]"
    for pol in ("cloud_ok", "redacted", "local_only"):
        assert fj(text, pol, producer=P50) is None


def test_r10_spec_kind_uses_the_result_rule():
    assert ft({"a": "x"}, "cloud_ok", SPEC) == '{"a":"<value>"}'


# --- ruling 11: platform record and agent method_choice.json ------------------------------------------------------------

def test_r11_agent_method_choice_shows_neither_value():
    rec = mc(why_not=f"{SENT} {EMAIL}", inputs={"rows": [f"{SENT} {EMAIL}" for _ in range(50)]},
             alternatives=[{"test": f"{SENT} {EMAIL}"}] * 50)
    for pol in ("cloud_ok", "redacted"):
        out = ft(rec, pol, MCJ, producer=P50)
        assert SENT not in out and EMAIL not in out and "@" not in out
    cloud = json.loads(ft(rec, "cloud_ok", MCJ))
    assert len(cloud["inputs"]["rows"]) == 21 and len(cloud["alternatives"]) == 21
    assert ft(rec, "redacted", MCJ, producer=P50) == '{"_withheld":"data_policy redacted"}'


def test_r11_platform_source_by_its_row():
    rec = mc(inputs={"workload": "oltp", "n": 3, "nested": {"a": [1, 2]}})
    assert json.loads(ft(rec, "cloud_ok", MCP)) == rec
    red_ = json.loads(ft(rec, "redacted", MCP))
    assert red_["inputs"] == {"workload": "<value>", "n": "<value>", "nested": "<value>"}
    assert {k: v for k, v in red_.items() if k != "inputs"} == {k: v for k, v in rec.items() if k != "inputs"}
    MethodChoice.model_validate(red_)                                                   # still a MethodChoice
    assert ft(rec, "redacted", MCP, producer=P0) == ft(rec, "redacted", MCP, producer=P50)       # it reads no limits
    for pol in ("cloud_ok", "redacted"):
        assert ft({"table": "t"}, pol, MCP) == "[withheld: not_a_method_choice]"
        assert ft({**rec, "extra": 1}, pol, MCP) == "[withheld: not_a_method_choice]"
        assert ft("{", pol, MCP) == "[withheld: not_json]"
    secret = "sk-" + "a" * 40
    assert "sk-" not in ft(mc(why_not=secret), "cloud_ok", MCP)
    assert ft(f'{{"a": "{secret}"}}', "local_only", MCP) == '{"a": "[redacted:sk]"}'


# --- ruling 13: checks.run -----------------------------------------------------------------------------------------------

def chk(cid="a.b", status="fail", message="m", **extra):
    return {"check_id": cid, "status": status, "message": message, **extra}


def test_r13_pack_check_message_is_fixed_and_details_dropped():
    c = chk(message=f"{SENT} {EMAIL} count 7 {NUM}", details={"v": NUM, "s": SENT}, citation="doi:x")
    out = ft(c, "cloud_ok", "checks.run")
    assert json.loads(out) == {"check_id": "a.b", "status": "fail", "message": "message withheld: data_policy cloud_ok"}
    for bad in (SENT, EMAIL, NUM, "@"):
        assert bad not in out
    r = ft(c, "redacted", "checks.run")
    assert json.loads(r) == {"check_id": "a.b", "status": "fail", "message": "message withheld: data_policy redacted"}


def test_r13_platform_message_through_scrub_values_and_cut_to_300():
    c = chk("report.numbers_traced", message=f"untraced: 1234, 5678, 12.3, 7, 0.05, 41.7% and {json.dumps(EMAIL)}")
    got = json.loads(ft(c, "cloud_ok", "checks.run"))
    assert EMAIL not in got["message"] and "7" in got["message"] and "1234" not in got["message"]
    assert got["message"].startswith("untraced: <value>, <value>, <value>, 7, <value>, <value>%")
    long = chk("report.numbers_traced", message="1234, " * 50)
    assert len(json.loads(ft(long, "cloud_ok", "checks.run"))["message"]) == 300
    assert json.loads(ft(long, "cloud_ok", "checks.run"))["message"] == scrub_values("1234, " * 50)[:300]
    assert json.loads(ft(c, "redacted", "checks.run"))["message"] == "message withheld: data_policy redacted"


def test_r13_error_codes_pass_only_as_status_error_with_exact_message():
    for pol in ("cloud_ok", "redacted"):
        kept = json.loads(ft(chk(status="error", message="no_time_column"), pol, "checks.run"))
        assert kept["message"] == "no_time_column" and kept["status"] == "error"
        for c in (chk(status="fail", message="no_time_column"), chk(status="error", message="unhashable_cell:email"),
                  chk(status="error", message="no_time_column "), chk(status="error", message="KeyError")):
            assert json.loads(ft(c, pol, "checks.run"))["message"] == f"message withheld: data_policy {pol}"
        assert json.loads(ft(chk("report.numbers_traced", "error", "checks_output_invalid"), pol, "checks.run"))["message"] == \
            "checks_output_invalid"


def test_r13_not_a_check_result():
    for t in ("{", "[]", '{"check_id": "x"}', json.dumps(chk(status="bogus")), json.dumps(chk(cid="NOPE")),
              json.dumps(chk(message="x" * 301)), '{"check_id":"a.b","status":"fail","message":"\\ud800"}',
              "[" * 10000):
        for pol in ("cloud_ok", "redacted"):
            assert ft(t, pol, "checks.run") == "[withheld: not_a_check_result]", t[:30]
    assert ft("{", "local_only", "checks.run") == "{"
    assert ft(chk(message=f"{EMAIL}"), "local_only", "checks.run") == scrub_text(json.dumps(chk(message=EMAIL)))


def test_r13_output_parses_under_both_policies():
    for pol in ("cloud_ok", "redacted"):
        assert set(json.loads(ft(chk(details={"a": 2.5}), pol, "checks.run"))) == {"check_id", "status", "message"}


# --- ruling 23: report.model ---------------------------------------------------------------------------------------------

def test_r23_report_model_passes_scrubbed_under_every_policy():
    text = f"# Report\nsee {NUM} and {EMAIL} sk-{'a' * 40}"
    for pol in ("cloud_ok", "redacted", "local_only"):
        out = F.filter_text(text, data_policy=pol, source="input:report.model:rep", producer=P0)
        assert out == scrub_text(text) and "sk-" not in out and NUM in out
    assert F.filter_text("x", data_policy="cloud_ok", source="input:report.md:rep") == "[metadata only: report.md]"
    assert F.filtered_json(text, data_policy="cloud_ok", source="input:report.model:rep") is None


# --- local_only and other sources ---------------------------------------------------------------------------------------

def test_local_only_returns_scrubbed_text_for_the_new_sources():
    for src in (RES, SPEC, MCJ, MCP, "checks.run"):
        assert F.filter_text(f"v {EMAIL} sk-{'a' * 40}", data_policy="local_only", source=src) == f"v {EMAIL} [redacted:sk]"


def test_v1_sources_unchanged_under_v2():
    assert F.filter_text("x", data_policy="cloud_ok", source="input:data.csv:d") == "[metadata only: data.csv]"
    assert F.filter_text("x", data_policy="cloud_ok", source="request") == "[withheld: egress_rule_missing:request]"
    assert F.filter_text("x", data_policy="local_only", source="input:") == "[withheld: egress_rule_missing:input:]"


# --- the extended sentinel golden (§7.7, as amended by ruling 3) ---------------------------------------------------------------

def _clean(out: str) -> None:
    for bad in ("7319", "ZQX", "SENTINEL", "@", "cust_00123", "u_123"):
        assert bad not in out, (bad, out)


@pytest.mark.parametrize("producer", [None, P0, P50, P10K])
def test_sentinel_golden_redacted(producer):
    cases = [
        {"x": 7319.8642, "label": SENT},
        {"n": 1000, "train_keys": ["cust_00123", "u_123", "u_124"]},
        {"n": 1000, "y": [7319.8642, 7319.8643]},
    ]
    for body in cases:
        for src in (RES, SPEC, MCJ):
            _clean(ft(body, "redacted", src, producer=producer))
    c = chk(message=f"{SENT} {NUM} {EMAIL} 7", details={"a": SENT, "b": NUM})
    _clean(ft(c, "redacted", "checks.run"))
    _clean(ft(c, "cloud_ok", "checks.run"))
    rec = mc(why_not=f"{SENT} {EMAIL}", inputs={"rows": [f"{SENT} {EMAIL}" for _ in range(50)]})
    _clean(ft(rec, "redacted", MCJ, producer=producer))
    _clean(ft(rec, "cloud_ok", MCJ))
    _clean(ft({**rec, "why_not": "ok"}, "redacted", MCP))                                # the platform record: inputs masked


def test_sentinel_golden_cloud_ok_strings_and_items():
    out = ft({"n": 1000, "train_keys": [f"cust_{i:05d}" for i in range(100)], "label": SENT, "m": EMAIL}, "cloud_ok")
    assert SENT not in out and "@" not in out and "cust_" not in out
    assert len(json.loads(out)["train_keys"]) == 21


# --- review fixes ----------------------------------------------------------------------------------------------------------

def test_redteam_secret_values_read_once_per_call(monkeypatch):
    import ds_agents.policy.data_policy as dp
    import ds_agents.redact as redact
    calls, real = [], redact.secret_values

    def counting(env=None):
        calls.append(1)
        return real(env)
    monkeypatch.setattr(redact, "secret_values", counting)            # the default read inside scrub_text
    monkeypatch.setattr(dp, "secret_values", counting)                # the filter's own read
    ft({f"k{i}": "v" for i in range(1000)}, "cloud_ok")
    assert len(calls) <= 2


def test_redteam_cloud_ok_bound_is_not_quadratic():
    from ds_agents.policy.data_policy import _cloud_ok_view

    def run(n):
        body = {f"k{i}": 1 for i in range(n)}
        t = time.perf_counter()
        _cloud_ok_view(body, F.rules, frozenset(), frozenset(), {})
        return time.perf_counter() - t
    small, big = run(20_000), run(80_000)
    assert big < 8 * small


def test_redteam_glued_sk_run_scrubbed_after_scrub_values_and_cut():
    c = chk("report.numbers_traced", message="x" * 260 + "1234sk-" + "A" * 33)
    out = ft(c, "cloud_ok", "checks.run")
    assert re.search(r"sk-[A-Za-z0-9_-]{8,}", out) is None


def test_redteam_empty_table_aggregates_count_against_show_max_rows():
    got = red({str(i): agg([], n=10 + i) for i in range(7320)}, producer=P10K)
    keys = [k for k in got if k != "_withheld"]
    assert len(keys) <= 50 and all(int(k[1:]) <= 50 for k in keys)


def test_redteam_secret_shaped_keys_are_not_merged():
    a, b = "sk-" + "a" * 40, "sk-" + "b" * 40
    got = red({a: agg({"v": 1}), b: agg({"v": 2})})
    assert set(got) == {"k1", "k2"}
    assert set(json.loads(ft({a: 1, b: 2, "x": 3}, "cloud_ok"))) == {"k1", "k2", "x"}


def test_redteam_straddling_sk_cut_and_ordering_mutants():
    msg = "1234 " * 10 + "x" * 200 + " sk-" + "a" * 40
    out = ft(chk("report.numbers_traced", message=msg), "cloud_ok", "checks.run")
    assert "sk-" not in out
    assert "k2" in json.loads(ft({"_withheld": 1, "B": 2}, "cloud_ok", flagged=frozenset({"_withheld"})))
    assert F.rules.cloud_ok_chars >= 100
    small = dataclasses.replace(F.rules, cloud_ok_chars=100)
    f2 = DataPolicyFilter(small)
    body = json.dumps({"zz": list(range(20)), "aa": list(range(20))})
    got = json.loads(f2.filter_text(body, data_policy="cloud_ok", source=RES))
    assert "aa" in got and "zz" not in got


def test_redteam_env_secret_in_a_pattern_shaped_key(monkeypatch):
    s = "zqxprobesecretvalue"                            # fits ^[a-z][a-z_]{0,63}$; scrub_text matches it only by value
    monkeypatch.setenv("DSA_PROBE_TOKEN", s)
    for body, pol, kw in (({s: 1, "other": 2}, "cloud_ok", {}), ({"mean_" + s: 1}, "cloud_ok", {}),
                          ({s: agg({"v": 1})}, "redacted", {"producer": P50}),
                          ({"m": agg({s: 1})}, "redacted", {"producer": P50})):
        text, view = ft(body, pol, **kw), fj(body, pol, **kw)
        assert s not in text and s not in json.dumps(view) and text == jcs(view).decode()


def test_redteam_env_secret_in_a_flagged_key_under_cloud_ok(monkeypatch):
    monkeypatch.setenv("DSA_PROBE_TOKEN", "zqxprobesecretvalue")
    body = {"zqxprobesecretvalue": 1, "other": 2}
    out = ft(body, "cloud_ok", flagged=frozenset({"zqxprobesecretvalue"}))
    assert "zqxprobesecretvalue" not in out and json.loads(out) == {"k1": "<value>", "other": 2}


def test_redteam_checks_message_secret_after_scrub_values_is_scrubbed(monkeypatch):
    monkeypatch.setenv("DSA_PROBE_TOKEN", "abq12345xyzq")
    out = ft(chk("report.numbers_traced", message="see abq12345xyzq now"), "cloud_ok", "checks.run")
    assert "abq" not in out and "xyzq" not in out


def test_redteam_quote_after_a_query_parameter_keeps_the_json_parseable():
    rec = mc(why_not='see ?token="abc"')
    out = ft(rec, "cloud_ok", MCP)
    assert json.loads(out)["why_not"].startswith("see ?token=") and out == jcs(fj(rec, "cloud_ok", MCP)).decode()
    out = ft(chk("report.citations_resolve", message='unresolved ?sig="x"'), "cloud_ok", "checks.run")
    assert json.loads(out)["check_id"] == "report.citations_resolve"


def test_redteam_trailing_backslash_after_a_query_parameter_keeps_the_json_parseable():
    bs, tab, lf = chr(92), chr(9), chr(10)
    rec = mc(why_not="see ?token=" + tab + "X" + bs, inputs={"workload": "?key=" + lf + "C:" + bs + "logs" + bs})
    for pol in ("cloud_ok", "redacted"):
        json.loads(ft(rec, pol, MCP))
    json.loads(ft(chk("report.citations_resolve", message="unresolved ?sig=" + tab + "X" + bs), "cloud_ok", "checks.run"))


def test_redteam_env_secret_reaches_no_filtered_json_path(monkeypatch):
    s = "zqxprobesecretvalue"
    monkeypatch.setenv("DSA_PROBE_TOKEN", s)
    rec = mc(why_not="see " + s, inputs={s: "v " + s})
    for body, pol, src in (({"m": {s: 1}}, "cloud_ok", RES), ([{s: 1}], "cloud_ok", RES), ({"a": [{s: 1}]}, "cloud_ok", RES),
                           (rec, "cloud_ok", MCP), (rec, "redacted", MCP), ({s: "x " + s}, "local_only", RES)):
        text, view = ft(body, pol, src), fj(body, pol, src)
        assert s not in text and s not in json.dumps(view)
        if pol != "local_only":
            assert text == jcs(view).decode()


def test_rekey_tests_cleanliness_first_so_no_hash_of_an_unscrubbed_key_is_shown(monkeypatch):
    s = "zqxprobesecretvalue"
    monkeypatch.setenv("DSA_PROBE_TOKEN", s)
    fl = frozenset({s})
    for body, pol, kw in (({s: 1, "other": 2}, "cloud_ok", {"flagged_labels": fl}),
                          ({"m": agg({s: 1})}, "redacted", {"producer": P50, "flagged_labels": fl}),
                          ({"m": agg({s: 1})}, "redacted", {"producer": P50, "flagged": fl})):
        text = ft(body, pol, **kw)
        assert '"k1"' in text and s not in text and "col_" + h8(s) not in text and "lab_" + h8(s) not in text


def test_filter_text_is_the_text_scrub_of_jcs_of_filtered_json_for_the_result_and_platform_rules():
    rec = mc(why_not="see ?token=" + chr(9) + "next_step")
    for pol in ("cloud_ok", "redacted"):
        text, view = ft(rec, pol, MCP), fj(rec, pol, MCP)
        assert json.loads(text) and text == scrub_text(jcs(view).decode())
        for body, src in (({"a": 1, "b": [1, 2]}, RES), (mc(), MCP), (agg({"v": 1}), RES)):
            text, view = ft(body if src == MCP else {"m": body}, pol, src, producer=P50), fj(
                body if src == MCP else {"m": body}, pol, src, producer=P50)
            assert text == jcs(view).decode()


def test_redteam_env_secret_in_a_list_reaches_no_filtered_json_path(monkeypatch):
    s = "zqxprobesecretvalue"
    monkeypatch.setenv("DSA_PROBE_TOKEN", s)
    rec = mc(options=["welch", "see " + s])
    for body, pol, src in ((rec, "cloud_ok", MCP), (rec, "redacted", MCP), ({"a": ["x " + s]}, "local_only", RES)):
        text, view = ft(body, pol, src), fj(body, pol, src)
        assert s not in text and s not in json.dumps(view)
        if pol != "local_only":
            assert text == jcs(view).decode()


def test_filter_text_masks_more_only_where_json_escapes_end_the_raw_value():
    bs, q = chr(92), chr(34)
    for why in ("see ?key=" + bs, "see ?token={a" + q + "b}", "see ?token=" + chr(9) + "next_step"):
        rec = mc(why_not=why)
        for pol in ("cloud_ok", "redacted"):
            text, view = ft(rec, pol, MCP), fj(rec, pol, MCP)
            assert json.loads(text) and text == scrub_text(jcs(view).decode()) and view["why_not"] == why
            assert text != jcs(view).decode()
