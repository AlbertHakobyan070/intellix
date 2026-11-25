"""The pre-registration fact in the checks (M4b Revision 30 item 4; docs/contracts/M7.md section 32.9; UX-9).

- `report.limitations_present` also fails when the plan's pre-registration names inputs in `rows_seen_before_lock` and the
  `## Assumptions and limitations` section lacks, for each, a line holding `rows of <input> were viewed before
  pre-registration` (case-insensitive); its message names the missing line, so the writer's retry can add it. With no fact
  (or no pre-registration) the check is as before.
- `stat.prereg_followed` ignores the fact: a result that does not echo it passes, and one that does is not an extra path.
- It is in `checks.models.PREREG_PLAN_ONLY` (wave 25b, R6): not in a projection, not a deviable path, so a deviation cannot
  overlay it."""
from __future__ import annotations

import pytest

from ds_agents.checks.method import prereg_followed
from ds_agents.checks.models import PREREG_PLAN_ONLY, DeviationError, DeviationRef, deviation_paths, overlay, prereg_projection
from ds_agents.plan.canonical import jcs
from tests.checks.support import plain
from tests.checks.test_platform_prereg import AB_MEMBER
from tests.checks.test_platform_prereg import ab_block as prereg_ab_block
from tests.checks.test_platform_report import ab_block, reporter

LINE = "rows of {} were viewed before pre-registration"


async def limitations(text: str, *names: str, reports: tuple[str, ...] = ("report",)):
    fx = reporter(prereg=ab_block(rows_seen_before_lock=tuple(sorted(names))), reports=reports)
    return await fx.run("report.limitations_present", outputs=fx.written(**{r: text for r in reports}))


async def test_a_viewed_input_needs_its_line_in_the_limitations_section():
    text = "## Results\nrows of sales were viewed before pre-registration\n\n## Assumptions and limitations\n- small sample\n"
    result = await limitations(text, "sales")                            # the line outside the section does not count
    assert result.status == "fail"
    assert result.message == f'## Assumptions and limitations lacks the line "{LINE.format("sales")}"'
    assert plain(result.details) == {"missing": [{"output": "report", "viewed": "sales"}]}


async def test_each_viewed_input_is_named_and_the_lines_pass_in_any_case():
    text = "## Assumptions and limitations\n- small sample\n- Rows of COSTS were viewed before pre-registration.\n"
    result = await limitations(text, "sales", "costs")
    assert (result.status, plain(result.details)) == ("fail", {"missing": [{"output": "report", "viewed": "sales"}]})
    both = text + f"- {LINE.format('sales')}\n"
    assert (await limitations(both, "sales", "costs")).status == "pass"


async def test_an_absent_section_names_both_the_section_and_the_line():
    result = await limitations("## Results\nok\n", "sales")
    assert result.status == "fail"
    assert plain(result.details) == {"missing": [{"output": "report", "section": "absent"},
                                                 {"output": "report", "viewed": "sales"}]}
    assert LINE.format("sales") in result.message


async def test_two_reports_are_each_checked():
    good = f"## Assumptions and limitations\n{LINE.format('sales')}\n"
    fx = reporter(prereg=ab_block(rows_seen_before_lock=("sales",)), reports=("report", "brief"))
    outputs = fx.written(report=good, brief="## Assumptions and limitations\nx\n")
    result = await fx.run("report.limitations_present", outputs=outputs)
    assert (result.status, plain(result.details)) == ("fail", {"missing": [{"output": "brief", "viewed": "sales"}]})
    assert result.message.startswith("brief: ")


async def test_without_the_fact_the_check_is_as_before():
    fx = reporter(prereg=ab_block())
    result = await fx.run("report.limitations_present", outputs=fx.written(report="## Assumptions and limitations\n- x\n"))
    assert result.status == "pass"


def test_prereg_followed_passes_a_result_that_does_not_echo_the_fact_and_ignores_one_that_does():
    block = prereg_ab_block(rows_seen_before_lock=("sales",))
    assert "rows_seen_before_lock" not in prereg_projection(block)      # a plan-only fact (R6); the check drops it too
    plain_member = jcs({"prereg": AB_MEMBER})
    assert prereg_followed(block, (), [plain_member]).status == "pass"
    echoed = jcs({"prereg": {**AB_MEMBER, "rows_seen_before_lock": ["sales"]}})
    assert prereg_followed(block, (), [echoed]).status == "pass"
    other = jcs({"prereg": {**AB_MEMBER, "rows_seen_before_lock": ["costs"]}})
    assert prereg_followed(block, (), [other]).status == "pass"         # a fact about the owner, never compared


def test_the_fact_is_plan_only_and_no_deviation_can_overlay_it():
    block = prereg_ab_block(rows_seen_before_lock=("sales",))
    assert "rows_seen_before_lock" in PREREG_PLAN_ONLY and "rows_seen_before_lock" not in deviation_paths(block)
    ref = DeviationRef(gate_id="gate_01JCX8Z4M6Q9R2T5V7W0Y3A1BD", field="rows_seen_before_lock", decision="approved",
                       proposed=[])
    with pytest.raises(DeviationError, match=r"^not a deviable path$"):
        overlay(block, (ref,))
    assert overlay(block, ()).rows_seen_before_lock == ("sales",)
