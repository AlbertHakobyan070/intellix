"""Trace and span ids, the exporter's stub and the orchestrator's M8 tasks (docs/contracts/M8.md sections 5.1, 5.4, 11; W0m-a).

Hermetic. `obs/ids.py` mirrors the SQL of migration 0080 (`tests/db/test_0080.py` compares the two on a database); here the
four span branches are checked against the material hashed by hand and `trace_id` against a frozen literal."""
import asyncio
import hashlib

import pytest

from ds_agents.obs import export, ids, tasks

RUN = "run_01JC000000000000000000000A"
STEP = "analyst.test"
TRACE = "0d2a74bf40e4e876dee286e04cc9035f"      # sha256("dsa:trace:" + RUN)[:32], computed once with hashlib


def h(material: str, width: int = 16) -> str:
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:width]


def span(kind="step.started", seq=5, step_id=None, attempt=None, call_seq=None) -> str:
    return ids.span_id(RUN, kind=kind, seq=seq, step_id=step_id, attempt=attempt, call_seq=call_seq)


def test_the_trace_id_is_32_hex_and_frozen():
    assert ids.trace_id(RUN) == TRACE == h(f"dsa:trace:{RUN}", 32) and len(TRACE) == 32


def test_the_four_span_branches():
    assert span("llm.call", 9) == h(f"dsa:span:llm:{RUN}:9")
    for kind in ("tool.call", "tool.result", "tool.refused"):
        assert span(kind, 9, STEP, 2, 3) == h(f"dsa:span:tool:{RUN}:{STEP}:2:3")
    assert span("step.started", 9, STEP, 2) == h(f"dsa:span:step:{RUN}:{STEP}:2")
    assert span("run.started", 1) == h(f"dsa:span:run:{RUN}")


def test_the_branches_fall_through_as_the_sql_case_does():
    assert span("tool.call", 9, STEP, 2, None) == h(f"dsa:span:step:{RUN}:{STEP}:2")      # no call_seq: the step span
    assert span("llm.call", 9, STEP, 2, 3) == h(f"dsa:span:llm:{RUN}:9")                  # an llm.call keeps its own span
    assert span("tool.call", 9, None, None, 3) == h(f"dsa:span:run:{RUN}")                # no step: the run span
    assert span("tool.call", 9, STEP, None, 3) == h(f"dsa:span:run:{RUN}")
    assert span("step.progress", 9, STEP, 0) == h(f"dsa:span:step:{RUN}:{STEP}:0")        # attempt 0 is not None


def test_an_all_zero_id_raises_value_error(monkeypatch):
    class Zeros:
        def hexdigest(self) -> str:
            return "0" * 64

    monkeypatch.setattr(ids.hashlib, "sha256", lambda _data: Zeros())
    with pytest.raises(ValueError, match="all zeros"):
        ids.trace_id(RUN)
    with pytest.raises(ValueError, match="all zeros"):
        span("run.started", 1)


# --- stubs ----------------------------------------------------------------------------------------------------------------


async def test_run_exporter_ends_only_by_cancellation(monkeypatch):
    # M8 R7-6, 9.4 and 21.8: run_exporter's body is `await serve_exporter(pool, OtlpSink(url))`, url the stripped variable
    from ds_agents.obs.sink import OtlpSink

    served = []

    async def serve(pool, sink):
        served.append((pool, sink))
        await asyncio.Event().wait()

    monkeypatch.setattr(export, "serve_exporter", serve)
    monkeypatch.setenv("DSA_OTEL_TRACES_URL", "  http://phoenix:6006/v1/traces \t")
    pool = object()
    task = asyncio.ensure_future(export.run_exporter(pool))
    await asyncio.sleep(0.05)
    assert not task.done()
    [(got, sink)] = served
    assert got is pool and isinstance(sink, OtlpSink) and sink.endpoint == "http://phoenix:6006/v1/traces"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# --- obs.tasks ------------------------------------------------------------------------------------------------------------


def names(pool=None) -> list[str]:
    coroutines = tasks.m8_tasks(pool)
    result = [c.cr_code.co_name for c in coroutines]
    for coroutine in coroutines:
        coroutine.close()
    return result


@pytest.fixture
def clean_env(monkeypatch):
    monkeypatch.delenv("DSA_OTEL_TRACES_URL", raising=False)
    monkeypatch.delenv("DSA_MLFLOW_URL", raising=False)
    return monkeypatch


def test_the_eta_service_always_runs_and_the_others_by_their_variables(clean_env):
    assert names() == ["run_service"]
    clean_env.setenv("DSA_OTEL_TRACES_URL", "http://phoenix:6006/v1/traces")
    assert names() == ["run_service", "run_exporter"]
    clean_env.setenv("DSA_MLFLOW_URL", "http://mlflow:5000")
    assert names() == ["run_service", "run_exporter", "run_mirror"]
    clean_env.delenv("DSA_OTEL_TRACES_URL")
    assert names() == ["run_service", "run_mirror"]


def test_a_blank_variable_counts_as_unset(clean_env):
    clean_env.setenv("DSA_OTEL_TRACES_URL", "  ")
    clean_env.setenv("DSA_MLFLOW_URL", " \t ")
    assert names() == ["run_service"]
