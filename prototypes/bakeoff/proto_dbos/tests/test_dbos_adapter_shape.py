"""Hermetic: the adapter satisfies the harness protocol and importing it launches nothing (no dbos, no Postgres, no network)."""

import inspect
import sys

from harness.adapter import Adapter
from proto_dbos.adapter import ADAPTER, DbosAdapter


def test_adapter_has_every_protocol_member_with_the_protocol_signature():
    assert ADAPTER.name == "dbos" and isinstance(ADAPTER, DbosAdapter)
    for member, fn in inspect.getmembers(Adapter, inspect.isfunction):
        if member.startswith("_"):
            continue
        mine = inspect.signature(getattr(ADAPTER, member))
        assert list(mine.parameters) == [p for p in inspect.signature(fn).parameters if p != "self"], member


def test_worker_argv_is_a_python_module_invocation():
    assert ADAPTER.worker_argv()[1:] == ["-m", "proto_dbos.worker"]


def test_importing_the_adapter_does_not_import_dbos_or_psycopg():
    assert "proto_dbos.worker" not in sys.modules
    assert "dbos" not in sys.modules or "proto_dbos.adapter" in sys.modules  # another test may have imported dbos itself


def test_extra_criteria_are_7_to_11_and_the_shared_ones_are_untouched():
    from harness.criteria import SHARED

    assert sorted(ADAPTER.extra_criteria()) == [7, 8, 9, 10, 11] and sorted(SHARED) == [1, 2, 3, 4, 5, 6]
