"""`bench.traps.ChildKernel`: a `$dataset` bind that `resolve_binds` returned as null (an optional step input or an optional
registry bind, M5b Revision 18 F1 and F8) reaches the check as a null keyword argument and is never staged, as
`tools.check_tools` sends it, so the bench and the runtime agree."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import ds_agents.bench.traps as traps
import ds_agents.tools.check_tools as ct
from ds_agents.plan.ir import CheckSpec
from ds_agents.plan.skills import CheckEntry
from tests.fixtures.checks.rig import split

MAYBE = CheckEntry(entry="leakage:check_maybe", binds={"rows": "$dataset.rows", "scored": "$dataset.scored_keys"},
                   optional_binds=("scored",), citation="c")


class _Sent(Exception):
    pass


async def test_a_null_dataset_bind_is_a_null_keyword_argument_and_is_not_staged(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(ct, "_read_source", lambda *a: "")
    seen: dict = {}

    def run_checks(checkout, payload, files, timeout):
        seen["payload"], seen["files"] = json.loads(payload), dict(files)
        raise _Sent

    monkeypatch.setattr(traps, "_run_checks", run_checks)
    fx = split("0" * 64)
    pack = SimpleNamespace(spec=SimpleNamespace(name="p"))
    with pytest.raises(_Sent):
        await traps.ChildKernel(tmp_path).run([(CheckSpec(id="fx.maybe"), MAYBE, pack)], ctx=fx.ctx, calls=None,
                                              outputs=fx.written(rows=b"a,b\n1,2\n"), args=[{}])
    (check,) = seen["payload"]["checks"]
    assert check["kwargs"] == {"scored": None}
    assert set(check["datasets"]) == {"rows"} and set(seen["files"]) == {"rows"}
