"""M6-2's grounding wiring (docs/contracts/M6.md section 3.4, M6-D44, M6-D47): the grounding pass checks every bundle of the run
(`run_bundles`) with `conflicts_hidden` and `banners_unstated`; a hidden open conflict fails it with the finding code
`conflict_hidden`, an unstated banner with `banner_unstated`, and either keeps the verdict from `pass` (the report gate never
auto-approves). The reporter charter carries the heading rule and the banner words. Hermetic: M5-4's rig
(tests/agents/test_critic.py), no network, no real model."""
from __future__ import annotations

import re
from dataclasses import fields, replace
from datetime import UTC, datetime
from typing import Any

import pytest

from ds_agents.checks.models import ResolvedSource, StepClaim
from ds_agents.engine.plan_program import PlanSnapshot
from ds_agents.engine.protocol import StepKindUnavailable
from ds_agents.engine.state import BUDGET_KINDS, RunState
from ds_agents.knowledge.evidence import BANNERS, bundle_sha256
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import Claim
from tests.agents.test_critic import (
    REAL_CHARTERS,
    Judge,
    attempt,
    claim_of,
    events_of,
    ground,
    gworld,
    supported,
    verdict_of,
)
from tests.agents.test_critic import make as make  # the rig fixture, visible to this module's tests
from tests.engine.test_runtime import RUN
from tests.knowledge.test_evidence import bundle, conflict, item

CONFLICT = conflict(("nx001", "nx002"), id_="c1")
BUNDLE = bundle([item(i, kind="noetrix_chunk", flags=("conflict",)) for i in ("nx001", "nx002")],
                [CONFLICT], warnings=["not_in_vault"], step="demo.research")
SHA = bundle_sha256(BUNDLE)
SHOWN = "One book prefers the first method[^e1] and another the second[^e2]."
STATED = BANNERS["not_in_vault"] + "."


def memo(*, disagree: str | None = SHOWN, result: str = "", limits: str = STATED) -> str:
    parts = [f"## Result\n\nThe lift was 0.05.[^c1] {result}".rstrip()]
    if disagree is not None:
        parts.append(f"## Where sources disagree\n\n{disagree}")
    parts.append(f"## Assumptions and limitations\n\n{limits}")
    return "\n\n".join(parts) + "\n"


def cites(cid: str, item_id: str, sha: str = SHA) -> StepClaim:
    ref = f"evidence:{sha}:{item_id}"
    return StepClaim(claim=Claim(id=cid, text="a source", kind="fact", value=None, sources=(ref,)),
                     sources=(ResolvedSource(ref=ref, sha256=sha, kind="evidence", locator=item_id),))


CLAIMS = (claim_of(), cites("e1", "nx001"), cites("e2", "nx002"))


def world(make, tmp_path, *, report: str, producer: str | None = "knowledge.program", data: bytes | None = None,
          revision: int = 1) -> Any:
    w = gworld(make, tmp_path, memo=report, claim_list=CLAIMS)
    entry = w.out("evidence_q", data if data is not None else jcs(BUNDLE.model_dump(mode="json")), "demo.research")
    assert data is not None or entry.sha256 == SHA                     # the canonical bytes: their sha256 is the identity
    entry = entry.model_copy(update={"producer": producer})
    w.rig.run = replace(w.rig.run, attempts=(*w.rig.run.attempts, attempt("demo.research", entry, revision=revision)))
    return w


async def judged(w: Any, **kw: Any):
    result, calls = await ground(w, Judge(review_grounding=[supported("c1", "c2", "c3")]), **kw)
    return verdict_of(w, result), events_of(calls, "critic.verdict")[0]


async def test_a_report_that_shows_the_open_conflict_and_states_the_banner_passes(make, tmp_path):
    verdict, event = await judged(world(make, tmp_path, report=memo()))
    assert (verdict.status, event["status"], event["flags"]) == ("pass", "pass", [])


@pytest.mark.parametrize("report", [
    memo(disagree=None, result=SHOWN),                                       # the sentence under another heading
    memo(disagree="The sources differ."),                                    # the heading, citing neither side
    memo(disagree="One book prefers the first[^e1]. Another prefers the second[^e2]."),   # two sentences, one side each
])
async def test_an_open_conflict_the_report_does_not_show_fails_with_conflict_hidden(make, tmp_path, report):
    verdict, event = await judged(world(make, tmp_path, report=report))
    assert (verdict.status, event["status"], event["flags"]) == ("attention", "attention", ["conflict_hidden"])
    assert all(not getattr(r, n) for r in verdict.reports for n in ("untraced", "unsupported", "unjudged", "false_claims"))


async def test_a_bundle_banner_the_report_does_not_state_fails_with_banner_unstated(make, tmp_path):
    verdict, event = await judged(world(make, tmp_path, report=memo(limits="None.")))
    assert (verdict.status, event["flags"]) == ("attention", ["banner_unstated"])
    both, event = await judged(world(make, tmp_path / "both", report=memo(disagree=None, limits="None.")))
    assert (both.status, event["flags"]) == ("attention", ["conflict_hidden", "banner_unstated"])


async def test_a_banner_stated_under_another_heading_is_unstated(make, tmp_path):
    verdict, event = await judged(world(make, tmp_path, report=memo(result=STATED, limits="None.")))
    assert event["flags"] == ["banner_unstated"]


async def test_an_owner_resolved_conflict_is_not_hidden(make, tmp_path):
    w = world(make, tmp_path, report=memo(disagree=None))
    run = w.rig.run
    state = RunState(run_id=RUN, revision=1, now=datetime.now(UTC), budget_left={k: 1.0 for k in BUDGET_KINDS},
                     owner_resolved=((SHA, "c1"),))
    w.rig.run = PlanSnapshot(**{f.name: getattr(run, f.name) for f in fields(run)}, state=state)
    verdict, event = await judged(w)
    assert (verdict.status, event["flags"]) == ("pass", [])


async def test_an_unstamped_bundle_or_one_of_another_revision_is_not_the_runs_evidence(make, tmp_path):
    report = memo(disagree=None, limits="None.")
    for n, kw in enumerate(({"producer": None}, {"revision": 2})):
        verdict, event = await judged(world(make, tmp_path / str(n), report=report, **kw))
        assert (verdict.status, event["flags"]) == ("pass", []), kw


async def test_a_stamped_output_that_is_not_a_bundle_is_critic_invalid_before_any_call(make, tmp_path):
    w = world(make, tmp_path, report=memo(), data=b'{"items": []}')
    judge = Judge(review_grounding=[supported("c1", "c2", "c3")])
    with pytest.raises(StepKindUnavailable, match="^critic_invalid$"):
        await ground(w, judge)
    assert not judge.calls


# --- the reporter charter (M6-D47's heading rule; M6-D44's banner words) ------------------------------------------------------


def test_the_reporter_charter_holds_the_heading_rule_and_every_banner_word_for_word():
    text = (REAL_CHARTERS / "reporter.md").read_text(encoding="utf-8")
    assert "## Where sources disagree" in text and "evidence:<sha256>:<item id>" in text
    rows = re.findall(r"^\| ([^|`]+?) \| ((?:`[a-z_:0-9]+`(?:, )?)+) \|$", text, re.M)
    words = {code: banner for banner, codes in rows for code in re.findall(r"`([^`]+)`", codes)}
    assert words == {code: banner for code, banner in BANNERS.items() if banner is not None}


def test_the_reporter_charter_finds_a_bundles_conflicts_and_warnings_in_its_preview():
    # Review finding 1: `artifact.read` is withheld under cloud_ok and redacted (data_policy.py), so the Evidence rules point
    # the reporter at the input's preview in `# Inputs` first; `artifact.read` is only the fallback for a preview cut short.
    text = (REAL_CHARTERS / "reporter.md").read_text(encoding="utf-8")
    evidence = text.split("## Evidence", 1)[1].split("\n- ", 1)[0]
    assert "Read each bundle whole with `artifact.read`" not in evidence
    assert "`conflicts`" in evidence and "`warnings`" in evidence and "preview in `# Inputs`" in evidence


# --- review findings outside this lane's files: strict xfail until the lead's change lands, then drop the marker ---------------


@pytest.mark.xfail(strict=True, reason="blocker: no egress view of input:evidence.json under cloud_ok/redacted (M6 section 10.4)")
@pytest.mark.parametrize("policy", ["cloud_ok", "redacted"])
def test_the_reporter_sees_a_bundles_open_conflicts_and_warning_codes_under_every_policy(policy):
    from ds_agents.policy.data_policy import DataPolicyFilter
    text = jcs(BUNDLE.model_dump(mode="json")).decode()
    shown = DataPolicyFilter().filter_text(text, data_policy=policy, source="input:evidence.json:evidence_q")
    assert '"c1"' in shown and "not_in_vault" in shown


async def test_the_report_gate_prompt_names_a_hidden_conflict_and_an_unstated_banner(make, tmp_path):
    from ds_agents.engine.state import report_prompt
    verdict, _ = await judged(world(make, tmp_path, report=memo(disagree=None, limits="None.")))
    prompt = report_prompt(verdict)
    assert "conflict" in prompt and "banner" in prompt


# --- the verdict rows carry them (review finding 2) ----------------------------------------------------------------------------


async def test_the_report_row_names_the_hidden_conflicts_and_unstated_banners_and_the_prompt_counts_them(make, tmp_path):
    from ds_agents.engine.state import report_prompt
    verdict, _ = await judged(world(make, tmp_path, report=memo(disagree=None, limits="None.")))
    (row,) = verdict.reports
    assert (row.conflicts_hidden, row.banners_unstated) == (("c1",), ("not_in_vault",))
    assert report_prompt(verdict).endswith(", 1 conflicts hidden, 1 banners unstated; status attention")
    clean, _ = await judged(world(make, tmp_path / "clean", report=memo()))
    assert (clean.reports[0].conflicts_hidden, clean.reports[0].banners_unstated) == ((), ())
    assert "hidden" not in report_prompt(clean)                    # nothing to say: the prompt is M5a 10.4's line as before


def test_a_stored_verdict_without_the_two_lists_still_validates_and_a_pass_may_not_hold_them():
    from pydantic import ValidationError

    from ds_agents.checks.models import GroundingReport, GroundingVerdict
    row = {"report": "memo", "untraced": [], "unknown_anchors": [], "false_claims": [], "citations_unresolved": [],
           "unsupported": [], "partial": [], "unjudged": []}
    old = GroundingVerdict.model_validate({"status": "pass", "reports": [row], "judge": None, "same_family": False})
    assert (old.reports[0].conflicts_hidden, old.reports[0].banners_unstated) == ((), ())
    for name in ("conflicts_hidden", "banners_unstated"):
        with pytest.raises(ValidationError):
            GroundingVerdict(status="pass", reports=(GroundingReport(**{**row, name: ("x",)}),), judge=None, same_family=False)
