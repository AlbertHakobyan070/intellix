"""M7 section 32.14.3 ruling 5.3: a free step's output of a `PROFILER_ONLY_KINDS` kind is C011.

Only profiler.profile's fixed cell writes `profile.json` and `table_preview.json`, and a free step has no `tool`, so such an
output could only be bound by the model: the compiler refuses it before the run (the runtime's submit refuses it as well).
"""
from __future__ import annotations

import pytest

from ds_agents.plan.ir import PROFILER_ONLY_KINDS
from tests.plan.test_compiler import DB, compile_, free_step, make_request, select

from .test_compiler_m5 import triples


def test_the_reserved_kinds_are_the_profilers_two():
    assert frozenset({"profile.json", "table_preview.json"}) == PROFILER_ONLY_KINDS


@pytest.mark.parametrize("tier", ["T1", "T2"])
@pytest.mark.parametrize("kind", sorted(PROFILER_ONLY_KINDS))
def test_a_free_step_output_of_a_profiler_only_kind_is_c011(kind, tier):
    step = free_step(outputs=[{"name": "pv", "kind": kind}])
    found = triples(compile_(make_request(select((DB, {"rows": 10}), tier=tier, free=(step,)))))
    assert found == [("C011", "free.extra", f"free step extra: output pv: a {kind} output is written only by profiler.profile")]
