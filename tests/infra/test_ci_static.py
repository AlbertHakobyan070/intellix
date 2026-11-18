"""Static checks of .github/workflows/ci.yml (docs/contracts/M1.md §3.3, "CI"): the job-local PostgreSQL the ``pg`` tests use."""
import shlex
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CI = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
JOB = CI["jobs"]["test"]
SERVICE = JOB["services"]["postgres"]
COMPOSE_PG_IMAGE = yaml.safe_load((ROOT / "compose.yaml").read_text("utf-8"))["services"]["postgres"]["image"]


def test_service_is_the_dev_stacks_pinned_image_with_no_password():
    assert SERVICE["image"] == COMPOSE_PG_IMAGE and "@sha256:" in SERVICE["image"]
    # a job-local throwaway server: trust, so no password exists to leak
    assert SERVICE["env"] == {"POSTGRES_HOST_AUTH_METHOD": "trust"}
    assert SERVICE["ports"] == ["5432:5432"]


def test_service_has_a_pg_isready_health_check():
    options = shlex.split(SERVICE["options"])
    assert options[options.index("--health-cmd") + 1].startswith("pg_isready")
    assert {"--health-interval", "--health-timeout", "--health-retries"} <= set(options)


def test_only_the_test_step_gets_the_server_url():
    tests = [s for s in JOB["steps"] if s.get("run") == "uv run pytest -q"]
    assert len(tests) == 1
    assert tests[0]["env"] == {"DSA_TEST_PG_URL": "postgresql://postgres@localhost:5432/postgres"}
    assert "env" not in CI and "env" not in JOB
    assert [s for s in JOB["steps"] if "env" in s] == tests


def test_existing_steps_are_kept_in_order():
    assert [s["run"] for s in JOB["steps"] if "run" in s] == [
        "uv sync --extra dev --extra checks",      # checks: the stats pack's tests import scipy (L-130)
        "uv run ruff check src tests prototypes scripts",
        "uv run pytest -q",
    ]
