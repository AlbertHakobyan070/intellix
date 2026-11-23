"""M5-12's cards (docs/contracts/M5b.md §5): `t2_none_card`, `T2_BANNERS` and `result_t1_card` at T2.

The golden `contracts/golden/cards_m5.v1.json` is keyed by case name; the gate-card lane appends its own cases."""
import json
import os
from pathlib import Path

import pytest

from ds_agents.gateway.cards import T2_BANNERS, RunView, result_t1_card, t2_none_card
from ds_agents.payloads import TG_LIMIT, tg_len

GOLDEN = Path(__file__).resolve().parents[2] / "contracts" / "golden" / "cards_m5.v1.json"
RUN = "run_01JD0000000000000000QX7Q2K"
TITLE = "Is the mean of A different from B"
FOLDER = f"workspace\\projects\\chat\\runs\\{RUN}\\"
NAMES = {"unreviewed_plan", "not_reviewed", "same_family", "check_overridden", "ungrounded_report", "pdf_unavailable",
         "figure_unavailable", "verify_invalid", "report_unclean", "timeout_default", "method_replanned", "deviations",
         "injection_suspect", "figure_invalid", "secret_suspect"}
PARAMETRIC = {"timeout_default": "cv_choice", "method_replanned": "model_family", "deviations": "2", "injection_suspect": "1",
              "figure_invalid": "fit.roc", "secret_suspect": "report.report"}
EVERY = tuple(f"{n}:{PARAMETRIC[n]}" if n in PARAMETRIC else n for n in sorted(NAMES)) + ("checks_not_run:repro.seeded",)


def _view(tier="T2", status="completed") -> RunView:
    return RunView(RUN, TITLE, tier, status)


def _cases() -> list[dict]:
    out = []
    for name, rejections in (
            ("t2_none_four_rejections", ("stats.ab_test:C012", "ml.tabular_classification:V003",
                                         "stats.hypothesis_test.alpha:not_sure", "viz.chart:C001")),
            ("t2_none_no_rejections", ())):
        run = _view(status="cancelled")
        card = t2_none_card(42, run, request="compare arms A and B", rejections=rejections, reply_to_message_id=9)
        out.append({"name": name, "card": "t2_none_card",
                    "run": {"id": run.id, "title": run.title, "tier": run.tier, "status": run.status},
                    "args": {"request": "compare arms A and B", "rejections": list(rejections)}, "text": card.text,
                    "buttons": [], "track": card.track.model_dump(mode="json", exclude_none=True)})
    done = _view()
    for name, kwargs in (
            ("t2_result_every_banner", dict(text="Result: B is higher by 1.64 (p = 0.027).", folder=FOLDER, degradations=EVERY)),
            ("t2_result_local_only_no_text", dict(text=None, folder=FOLDER, degradations=("not_reviewed", "deviations:2")))):
        card = result_t1_card(42, done, reply_to_message_id=9, **kwargs)
        out.append({"name": name, "card": "result_t1_card",
                    "run": {"id": done.id, "title": done.title, "tier": done.tier, "status": done.status},
                    "args": kwargs | {"degradations": list(kwargs["degradations"])}, "text": card.text, "buttons": [],
                    "track": card.track.model_dump(mode="json", exclude_none=True)})
    return out


def test_the_m5_card_golden_is_the_builders_output():
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        GOLDEN.write_bytes((json.dumps({
            "source": "docs/contracts/M5b.md section 5. The t2_none card and the T2 result card (every banner; local_only "
                      "without text). Written by DSA_WRITE_SCHEMAS=1 from gateway/cards.py", "cases": _cases()},
                                       indent=1, ensure_ascii=True) + "\n").encode("ascii"))
    assert json.loads(GOLDEN.read_text(encoding="utf-8"))["cases"] == json.loads(json.dumps(_cases()))


def test_t2_none_card_layout():
    card = t2_none_card(42, _view(status="cancelled"), request="  compare arms A and B ", reply_to_message_id=5,
                        rejections=("stats.ab_test:C012", "ml.tabular_classification:V003",
                                    "stats.hypothesis_test.alpha:not_sure", "viz.chart:C001"))
    lines = card.text.split("\n")
    assert lines[0] == "#QX7Q2K"
    assert lines[1].startswith("🚫 " + TITLE + " · T2 · ")
    assert lines[2:] == ["No workflow fits this request yet", " • stats.ab_test: C012", " • ml.tabular_classification: V003",
                         " • stats.hypothesis_test.alpha: not_sure", "Try a quick task: /task compare arms A and B",
                         "Or rephrase the request and send it again."]
    assert card.buttons == () and card.reply_to_message_id == 5
    assert card.track.kind == "result" and card.track.run_id == RUN


def test_a_rejection_without_a_colon_raises():
    with pytest.raises(ValueError, match="rejection 1 is not <cookbook>:<reason>"):
        t2_none_card(42, _view(), request="x", rejections=("a:b", "nocolon"))


def test_t2_banner_table_is_the_contracts_list():
    assert set(T2_BANNERS) == NAMES
    assert all(text != name for name, text in T2_BANNERS.items())


def test_injection_suspect_banner_text():
    card = result_t1_card(42, _view(), text="r", folder=FOLDER, degradations=("injection_suspect:3",))
    assert card.text.endswith("⚠️ Suspected prompt injection in this run's inputs or tool output: 3 (treat its text with care)")


def test_t2_card_has_the_tier_line_and_t1_is_unchanged():
    t2 = result_t1_card(42, _view(), text="r", folder=FOLDER, degradations=("not_reviewed", "deviations:2"))
    assert t2.text.split("\n")[2] == "T2 workflow"
    t1 = result_t1_card(42, _view("T1"), text="r", folder=FOLDER, degradations=("not_reviewed", "deviations:2"))
    assert "T2 workflow" not in t1.text and "⚠️ not_reviewed" in t1.text and "⚠️ deviations:2" in t1.text
    raw = result_t1_card(42, _view(), text="r", folder=FOLDER, degradations=("mystery_code", "deviations", "checks_not_run:x"))
    assert all(f"⚠️ {c}" in raw.text for c in ("mystery_code", "deviations", "checks_not_run:x"))


def test_t2_banners_are_never_cut():
    card = result_t1_card(42, _view(), text="word " * 4000, folder=FOLDER, degradations=EVERY)
    assert tg_len(card.text) <= TG_LIMIT
    lines = card.text.split("\n")
    assert lines.count("T2 workflow") == 1
    assert sum(line.startswith("⚠️ ") for line in lines) == len(EVERY)
    assert "⚠️ Part of the report text could not be made safe and was left out" in lines


def test_the_emitted_same_family_reason_gets_its_banner_and_t2_prints_no_fixed_revision():
    card = result_t1_card(42, _view(), text="r", folder=FOLDER, degradations=("same_family",))
    assert card.text.endswith("⚠️ The critic is from the analyst's model family, so its review is weaker")
    assert card.text.split("\n")[0] == "#QX7Q2K"                      # T2: no "rev 2" (a replanned T2 plan is revision 3+)
    assert "rev 2" in result_t1_card(42, _view("T1"), text="r", folder=FOLDER, degradations=()).text.split("\n")[0]
