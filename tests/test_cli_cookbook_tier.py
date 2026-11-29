"""Golden.tier and Golden.data_policy (COOKBOOKS 8.1 additive fields; ADR-0019 C1 B5).

A golden compiles at its own `tier` (default: the cookbook's `tier_min`) under its own `data_policy` (default `local_only`), so a
T2 or research golden is expressible and an existing golden's digest is unchanged. A tier below `tier_min` is `golden_invalid`;
the `--live` runner stays T1-only and refuses any other tier by name."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

pytest.importorskip("pandas")
pytest.importorskip("scipy")

from ds_agents import cli_cookbook  # noqa: E402
from ds_agents.cli_cookbook import CookbookTestError, Golden, run_pure  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
ROOT = REPO / "tests" / "fixtures" / "cookbooks" / "cookbook_cli"
ID = "stats.mini_test"
PATH = "cookbooks/stats/goldens/trap_long.yaml"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    target = tmp_path / "content"
    shutil.copytree(ROOT, target)
    return target


def edit(root: Path, old: str, new: str) -> None:
    path = root / PATH
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def digest(root: Path) -> str:
    return next(r.digest for r in run_pure(root, ID, checkout=REPO) if r.golden.endswith("trap_long"))


def test_defaults_are_none_so_the_request_uses_tier_min_and_local_only() -> None:
    g = Golden(golden="a/b", cookbook="a.b")
    assert g.tier is None and g.data_policy == "local_only"


def test_defaults_leave_the_digest_unchanged(tree: Path) -> None:
    base = digest(tree)
    edit(tree, "mode: hermetic", "mode: hermetic\ntier: T1\ndata_policy: local_only")
    assert digest(tree) == base


def test_a_higher_tier_reaches_the_compiler(tree: Path) -> None:
    """The fixture cookbook has no T2 budget, so the compiler's own refusal names T2: the golden compiled at T2, not tier_min."""
    edit(tree, "mode: hermetic", "mode: hermetic\ntier: T2")
    report = next(r for r in run_pure(tree, ID, checkout=REPO) if r.golden.endswith("trap_long"))
    assert report.status == "fail" and "no budgets entry for tier T2" in report.assertions[0]["detail"]


def test_data_policy_is_part_of_the_compile(tree: Path) -> None:
    base = digest(tree)
    edit(tree, "mode: hermetic", "mode: hermetic\ndata_policy: cloud_ok")
    assert digest(tree) != base


def test_a_tier_below_tier_min_is_golden_invalid(tree: Path) -> None:
    mini = tree / "cookbooks" / "stats" / "mini_test.md"
    mini.write_text(mini.read_text(encoding="utf-8").replace("tier_min: T1", "tier_min: T2", 1), encoding="utf-8")
    edit(tree, "mode: hermetic", "mode: hermetic\ntier: T1")
    with pytest.raises(CookbookTestError) as error:
        run_pure(tree, ID, checkout=REPO)
    assert error.value.code == "golden_invalid" and "tier_min" in error.value.message


def test_an_unknown_tier_or_policy_is_golden_invalid(tree: Path) -> None:
    edit(tree, "mode: hermetic", "mode: hermetic\ntier: T9")
    with pytest.raises(CookbookTestError) as error:
        run_pure(tree, ID, checkout=REPO)
    assert error.value.code == "golden_invalid"


@pytest.mark.asyncio
async def test_live_refuses_a_non_t1_golden(tree: Path) -> None:
    edit(tree, "mode: hermetic", "mode: hermetic\ntier: T2")

    class Runner:
        async def run(self, golden, inputs):  # pragma: no cover - must not be reached
            raise AssertionError("a T2 golden was run live")

    with pytest.raises(CookbookTestError) as error:
        await cli_cookbook.run_live(tree, ID, Runner(), checkout=REPO)
    assert error.value.code == "golden_invalid" and "T1" in error.value.message


@pytest.mark.asyncio
async def test_live_refuses_a_golden_that_defaults_to_a_t2_tier_min(tree: Path) -> None:
    mini = tree / "cookbooks" / "stats" / "mini_test.md"
    mini.write_text(mini.read_text(encoding="utf-8").replace("tier_min: T1", "tier_min: T2", 1), encoding="utf-8")

    class Runner:
        async def prepare(self, *a, **k):  # pragma: no cover - must not be reached
            raise AssertionError("runner prepared")

        async def run(self, golden, inputs):  # pragma: no cover - must not be reached
            raise AssertionError("a T2 golden was run live")

    with pytest.raises(CookbookTestError) as error:
        await cli_cookbook.run_live(tree, ID, Runner(), checkout=REPO)
    assert error.value.code == "golden_invalid" and "T2" in error.value.message
