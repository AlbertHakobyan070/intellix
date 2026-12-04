"""W0k-b2c: FILTER_V3 (M6 section 10.4 and Erratum 3, 19.6; M5a Revision 22): the `evidence.lookup` rule and the redacted-feedback
rule for `checks.run` (R22.1-R22.6), the version gate, and V1/V2 outputs unchanged. Hermetic: the filter is pure."""
from __future__ import annotations

import dataclasses
import json

import pytest

from ds_agents.checks import models as cm
from ds_agents.policy import data_policy as dp
from ds_agents.policy.data_policy import FILTER_V1, FILTER_V2, FILTER_V3, DataPolicyFilter, show_limits
from ds_agents.redact import scrub_text

V3 = DataPolicyFilter(FILTER_V3)                 # FILTER_V4 is the default from checkpoint C1; these cases pin V3
V2 = DataPolicyFilter(FILTER_V2)
V1 = DataPolicyFilter(FILTER_V1)
PACK, PLAT = "viz.limitations_present", "report.limitations_present"
SENT, NUM, EMAIL = "ZQX-SENTINEL-41", "7319.8642", "alice@example.com"
FIXED = {"redacted": "message withheld: data_policy redacted", "cloud_ok": "message withheld: data_policy cloud_ok"}
S500, S100 = (show_limits("redacted", FILTER_V3, max_n=n) for n in (500, 100))
BLIND = show_limits("redacted", FILTER_V3, max_n=0)     # ShowLimits refuses max_n None under redacted: blind is 0 (or show None)
FEW = show_limits("redacted", FILTER_V3, max_n=5)       # fewer units than small_cell_n: blind too
WITHHELD = " (counts withheld)"


def chk(message, cid=PACK, status="fail", **extra) -> str:
    return json.dumps({"check_id": cid, "status": status, "message": message, **extra})


def shown(f, text, policy, show=None) -> str:
    return f.filter_text(text, data_policy=policy, source="checks.run", show=show)


def msg(text, policy, show=None, f=V3) -> str:
    return json.loads(shown(f, text, policy, show))["message"]


@pytest.fixture
def rows_negative(monkeypatch):
    monkeypatch.setattr(dp, "CHECK_FINDING_CODES", cm.CHECK_FINDING_CODES | {"rows_negative"})


# --- R22.5 and 19.6: one version, the default ------------------------------------------------------------------------------

def test_v3_is_v2_with_a_new_version():
    assert V3.rules is FILTER_V3 and FILTER_V3 == dataclasses.replace(FILTER_V2, version=3)
    assert V2.rules is FILTER_V2 and V1.rules is FILTER_V1


def test_r22_1_constants():
    assert cm.CHECK_FINDING_CODES == {
        "limitations_missing", "limitations_empty", "unit_of_analysis_missing", "limitations_bullets_few",
        "limitations_bullet_empty", "descriptive_only_missing", "deviation_unnamed", "smallest_group_unstated",
        "hexbin_counts_unstated"}
    assert cm.AGGREGATE_KEYS == {"n", "failed", "missing", "expected", "found"}
    assert cm.FINDING.flags & cm.re.ASCII and cm.FINDING.flags & cm.re.DOTALL
    m = cm.FINDING.fullmatch("limitations_missing (n=3, found=2): tail\nmore")
    assert m is not None and m["code"] == "limitations_missing" and m["aggs"] == "n=3, found=2" and m["tail"] == ": tail\nmore"
    assert {"CHECK_FINDING_CODES", "AGGREGATE_KEYS", "FINDING"} <= set(cm.__all__)


# --- R22.6: planted values never pass ---------------------------------------------------------------------------------------

def test_a_prose_pack_message_with_planted_values_is_fixed_text():
    t = chk("customer alice@example.com has 3 negative amounts")
    for pol in ("redacted", "cloud_ok"):
        out = shown(V3, t, pol, S500)
        assert json.loads(out)["message"] == FIXED[pol] and EMAIL not in out and out == shown(V2, t, pol, S500)


def test_sentinels_in_details_citation_and_tail_never_pass():
    t = chk(f"limitations_missing (n=120): {SENT} {NUM} {EMAIL}", details={"v": NUM, "s": SENT}, citation=f"{SENT} {NUM}")
    for pol in ("redacted", "cloud_ok"):
        for show in (S500, None):
            out = shown(V3, t, pol, show)
            assert SENT not in out and NUM not in out and EMAIL not in out and "details" not in out and "citation" not in out
            assert json.loads(out)["message"].startswith("limitations_missing")


# --- R22.6: codes and counts ------------------------------------------------------------------------------------------------

def test_a_bare_code_passes_under_every_show():
    for pol in ("redacted", "cloud_ok"):
        for show in (S500, BLIND, None):
            assert msg(chk("unit_of_analysis_missing"), pol, show) == "unit_of_analysis_missing"


def test_counts_below_the_small_cell_bound_are_withheld_under_redacted():
    got = msg(chk("limitations_bullets_few (found=3, expected=4)"), "redacted", S500)
    assert S500.small_cell_n == 10 and S500.max_n == 500 and got == "limitations_bullets_few" + WITHHELD


def test_counts_against_the_steps_bound(rows_negative):
    t = chk("rows_negative (failed=12, n=120)")
    assert msg(t, "redacted", S500) == "rows_negative (failed=12, n=120)"
    assert msg(t, "redacted", S100) == "rows_negative" + WITHHELD
    for blind in (BLIND, FEW, None):
        assert msg(t, "redacted", blind) == "rows_negative" + WITHHELD
        assert msg(chk("rows_negative (failed=0)"), "redacted", blind) == "rows_negative" + WITHHELD
    assert msg(chk("rows_negative (failed=0, n=120)"), "redacted", S500) == "rows_negative (failed=0, n=120)"
    assert msg(chk("rows_negative (failed=0)"), "redacted", S100) == "rows_negative (failed=0)"


def test_redacted_shows_the_parsed_counts_never_the_written_digits():
    # Review A2-2: zero padding is no channel under redacted (a count below the bound never passes as "000"); cloud_ok as written.
    assert msg(chk("limitations_missing (failed=000)"), "redacted", S500) == "limitations_missing (failed=0)"
    assert msg(chk("limitations_missing (n=00000012)"), "redacted", S500) == "limitations_missing (n=12)"
    assert msg(chk("limitations_missing (failed=000)"), "cloud_ok", S500) == "limitations_missing (failed=000)"


def test_a_show_with_no_small_cell_bound_is_blind_under_redacted(rows_negative):
    zero = S500.model_copy(update={"small_cell_n": 0})
    assert msg(chk("rows_negative (failed=12)"), "redacted", zero) == "rows_negative" + WITHHELD


def test_cloud_ok_counts_pass_as_written_for_platform_and_pack_ids(rows_negative):
    for cid in (PACK, PLAT):
        for show in (None, S500):
            assert msg(chk("rows_negative (failed=3)", cid), "cloud_ok", show) == "rows_negative (failed=3)"


def test_every_status_with_a_finding_code_follows_the_rule():
    for status in ("pass", "warn", "fail", "error"):
        for pol in ("redacted", "cloud_ok"):
            out = json.loads(shown(V3, chk("deviation_unnamed: x", status=status), pol, S500))
            assert out == {"check_id": PACK, "status": status, "message": "deviation_unnamed"}


# --- R22.6: fails closed to V2's fixed text ---------------------------------------------------------------------------------

FAIL_CLOSED = (
    "rows_unknown_code",                                                  # a code not in the set
    "limitations_missing (rows=12)",                                      # a key not in AGGREGATE_KEYS
    "limitations_missing (n=12, n=12)",                                   # a repeated key
    "limitations_missing (n=12, failed=12, missing=12, expected=12, found=12, n=13)",   # six aggregates
    "limitations_missing (n=1234567890)",                                 # ten digits
    "limitations_missing (failed=３)",                                # a Unicode digit
    " limitations_missing",
    "limitations_missing ",
    "LIMITATIONS_MISSING",
    "limitations_missing:no space",
)


@pytest.mark.parametrize("message", FAIL_CLOSED)
def test_a_message_outside_the_grammar_keeps_v2s_rule(message):
    for pol in ("redacted", "cloud_ok"):
        for show in (S500, None):
            t = chk(message)
            assert msg(t, pol, show) == FIXED[pol] and shown(V3, t, pol, show) == shown(V2, t, pol, show)
    plat = chk(message, PLAT)
    assert shown(V3, plat, "cloud_ok") == shown(V2, plat, "cloud_ok")           # a platform id: V2's scrubbed prose


# --- R22.6: the tail ---------------------------------------------------------------------------------------------------------

def test_the_tail_is_dropped_except_under_local_only():
    for cid in (PACK, PLAT):
        t = chk("limitations_missing: the section heading reads '## Limitations'", cid)
        assert msg(t, "redacted", S500) == "limitations_missing" and msg(t, "cloud_ok") == "limitations_missing"
        assert shown(V3, t, "local_only") == scrub_text(t)
        assert msg(t, "local_only") == "limitations_missing: the section heading reads '## Limitations'"


# --- R22.6: unchanged --------------------------------------------------------------------------------------------------------

def test_named_error_codes_are_unchanged_under_every_policy():
    for code in ("no_time_column", "checks_output_invalid"):
        t = chk(code, status="error")
        for pol in ("redacted", "cloud_ok", "local_only"):
            assert msg(t, pol, S500) == code and shown(V3, t, pol, S500) == shown(V2, t, pol, S500)


ALL_FINDINGS = ("unit_of_analysis_missing", "limitations_bullets_few (found=3, expected=4)",
                "limitations_missing: the section heading reads '## Limitations'", "deviation_unnamed (n=120)")


def test_v2_gives_its_old_output_for_every_finding():
    for m in ALL_FINDINGS:
        for pol in ("redacted", "cloud_ok"):
            assert msg(chk(m), pol, S500, f=V2) == FIXED[pol]
        assert msg(chk(m, PLAT), "redacted", S500, f=V2) == FIXED["redacted"]
        assert msg(chk(m, PLAT), "cloud_ok", f=V2) == scrub_text(dp.scrub_values(m))[:300]
        assert V1.filter_text(chk(m), data_policy="redacted", source="checks.run") == \
            "[withheld: egress_rule_missing:checks.run]"


def test_filtered_json_stays_none_for_checks_run():
    assert V3.filtered_json(chk("unit_of_analysis_missing"), data_policy="redacted", source="checks.run") is None


# --- M6 section 10.4: evidence.lookup ----------------------------------------------------------------------------------------

def test_evidence_lookup_is_scrub_text_under_every_policy_from_v3_only():
    secret = "sk-" + "a" * 40
    text = json.dumps({"items": [{"id": "e1", "kind": "web", "quote": f"a quoted line and {secret}"}]})
    assert scrub_text(text) != text and secret not in scrub_text(text)
    for pol in ("cloud_ok", "redacted", "local_only"):
        for show in (None, S500):
            out = V3.filter_text(text, data_policy=pol, source="evidence.lookup", show=show)
            assert out == scrub_text(text) and secret not in out
        assert V3.filtered_json(text, data_policy=pol, source="evidence.lookup") is None
        for old in (V1, V2):
            assert old.filter_text(text, data_policy=pol, source="evidence.lookup") == \
                "[withheld: egress_rule_missing:evidence.lookup]"


def test_other_knowledge_tools_get_no_v3_rule():
    for src in ("evidence.write", "knowledge.ask", "evidence.lookup:x"):
        assert V3.filter_text("{}", data_policy="redacted", source=src) == f"[withheld: egress_rule_missing:{src}]"
