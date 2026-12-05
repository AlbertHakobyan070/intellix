"""Static checks of .github/workflows/ci.yml (docs/contracts/M1.md §3.3, "CI"): the job-local PostgreSQL the ``pg`` tests use (the
manual ``linux-pg`` job) and the self-hosted Mac job that runs on every push, with no PostgreSQL and no ``pg`` tests (L-155)."""
import shlex
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CI = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
JOB = CI["jobs"]["linux-pg"]
MAC = CI["jobs"]["mac"]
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
        # the studio engine's pinned toolchain, as the default: build_engine strips RUSTUP_TOOLCHAIN from cargo's environment
        "rustup toolchain install 1.100.0 --profile minimal --target wasm32-unknown-unknown\nrustup default 1.100.0\n",
        "uv run pytest -q",
    ]


def test_the_mac_job_runs_self_hosted_without_pg_tests_or_a_server_url():
    assert MAC["runs-on"] == ["self-hosted", "dsa-mac"] and "services" not in MAC
    (test,) = [s["run"] for s in MAC["steps"] if "pytest" in s.get("run", "")]
    assert "and not pg" in test and "not live" in test
    assert not any("env" in s for s in MAC["steps"]) and "env" not in MAC
    assert JOB["if"] == "github.event_name == 'workflow_dispatch' || !github.event.repository.private"
    assert MAC["if"] == "github.event.repository.private"     # never a self-hosted runner in the public copy


def test_the_mac_jobs_long_steps_hold_off_sleep():  # three runs lost the runner when the Mac slept mid-step (L-169)
    long = [s["run"] for s in MAC["steps"] if "pytest" in s.get("run", "") or "bench" in s.get("run", "")]
    assert len(long) == 2 and all(run.startswith("caffeinate -is ") for run in long)
