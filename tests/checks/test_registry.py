"""M5-2: the platform checks' registry (docs/contracts/M5a.md 6.4, Revision 4; Revision 16's M5-2 rulings 5, 13 and 15 and
'What each package creates and owns')."""
from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ds_agents.checks.models import PLATFORM_CHECK_DEFAULTS, PLATFORM_CHECK_IDS, CheckResult
from ds_agents.checks.registry import PLATFORM_CHECKS, PlatformCheck, PlatformInputs, platform

ROOT = Path(__file__).resolve().parents[2]


def test_platform_inputs_is_a_frozen_dataclass_with_the_contracts_fields_in_order():
    assert dataclasses.is_dataclass(PlatformInputs) and PlatformInputs.__dataclass_params__.frozen
    assert [f.name for f in dataclasses.fields(PlatformInputs)] == [
        "spec", "ctx", "outputs", "claims", "deviations", "args", "catalogue", "tool_results"]
    assert all(f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
               for f in dataclasses.fields(PlatformInputs))                      # the runner passes every field, always
    inputs = PlatformInputs(spec=None, ctx=None, outputs=(), claims=(), deviations=(), args={}, catalogue=None,
                            tool_results=None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        inputs.args = {"x": 1}                                                    # type: ignore[misc]


def test_platform_check_is_an_async_callable_of_platform_inputs():
    assert "PlatformInputs" in str(PlatformCheck.__value__) and "CheckResult" in str(PlatformCheck.__value__)


def test_the_registry_holds_exactly_the_platform_ids_and_is_read_only():
    assert set(PLATFORM_CHECKS) == PLATFORM_CHECK_IDS == set(PLATFORM_CHECK_DEFAULTS)     # ruling 5
    with pytest.raises(TypeError):
        PLATFORM_CHECKS["demo.check"] = PLATFORM_CHECKS["repro.seeded"]                  # type: ignore[index]


def test_a_check_registers_once_and_only_under_a_platform_id():
    async def check(inputs: PlatformInputs) -> CheckResult:
        raise AssertionError("never run")

    with pytest.raises(ValueError, match="not a platform check id"):
        platform("demo.check")(check)
    with pytest.raises(ValueError, match="registered twice"):
        platform("repro.seeded")(check)


@pytest.mark.parametrize("first", ["ds_agents.plan.catalogue", "ds_agents.checks.method"])
def test_a_fresh_interpreter_imports_the_catalogue_the_runtime_and_the_checks_in_any_order(first):
    """Ruling 5: `plan.catalogue` imports no engine module, so it loads before `engine.runtime`; a check module loaded first
    (the lead's script imports `checks.method`) still registers all thirteen checks."""
    code = (f"import {first}\nimport ds_agents.engine.runtime\nfrom ds_agents.checks.registry import PLATFORM_CHECKS\n"
            "from ds_agents.checks.models import PLATFORM_CHECK_IDS\nassert set(PLATFORM_CHECKS) == PLATFORM_CHECK_IDS\n"
            "print(len(PLATFORM_CHECKS))\n")
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**os.environ}, capture_output=True, text=True, check=False)
    assert (done.returncode, done.stdout.strip()) == (0, "13"), done.stderr
