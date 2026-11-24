"""The span projection of obs/export.py (docs/contracts/M8.md sections 5.2, 5.3; M8-3): the tree, the ids, the times, the
refusal and unfinished-call rules, the allow-list and the sentinel. Hermetic: `build_spans` is pure."""
from datetime import UTC, datetime, timedelta

from ds_agents.obs import export, ids
from ds_agents.obs.export import EventRow, RunRow, StepFacts, build_spans

RUN = "run_01JC000000000000000000000A"
STEP = "analyst.test"
SENTINEL = "SENTINEL leak 7F3A"
T0 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)


def at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def ns(s: float) -> int:
    return int((at(s) - datetime(1970, 1, 1, tzinfo=UTC)).total_seconds() * 1000) * 1_000_000


RUNROW = RunRow(RUN, "T2", "cli", "free-proxy", "cloud_ok", 1, at(0))


def ev(seq, kind, t, step=STEP, attempt=1, call_seq=None, **data):
    if kind.startswith("run.") or kind == "llm.call" and step is None:
        step, attempt = None, None
    return EventRow(seq, at(t), kind, step, attempt, call_seq, data)


def sid(e: EventRow) -> str:
    return ids.span_id(RUN, kind=e.kind, seq=e.seq, step_id=e.step_id, attempt=e.attempt, call_seq=e.call_seq)


def by_name(spans, name):
    return [s for s in spans if s.name == name]


def log():
    return [
        ev(1, "step.started", 1),
        ev(2, "llm.call", 4, latency_ms=1500, ok=True, role="analyst", tier="T2", profile="free-proxy", call_key="a" * 64,
           issue=1, usd=0.5, retry_reason="rate_limit"),
        ev(3, "tool.call", 5, call_seq=1, tool="python.run", level="L1"),
        ev(4, "tool.result", 7, call_seq=1, tool="python.run", status="ok", digested=True),
        ev(5, "step.completed", 8, revision=1, attempt=1, resource="batch"),
        ev(6, "run.completed", 9),
    ]


def test_the_span_tree_run_step_llm_tool():
    events = log()
    spans = build_spans(RUNROW, events, events, {(STEP, 1): StepFacts("agent_task", "analyst", 3.0, 5.0, "prior", 2.5)})
    assert [s.name for s in spans] == ["llm.call", "tool.call", "step", "run"]
    run, step, llm, tool = (by_name(spans, n)[0] for n in ("run", "step", "llm.call", "tool.call"))
    assert {s.trace_id for s in spans} == {ids.trace_id(RUN)}
    assert llm.span_id == sid(events[1]) and tool.span_id == sid(events[2]) == sid(events[3])
    assert step.span_id == sid(events[0]) == sid(events[4]) and run.span_id == sid(events[5])
    assert (run.parent_id, step.parent_id, llm.parent_id, tool.parent_id) == (None, run.span_id, step.span_id, step.span_id)
    assert (run.start_ns, run.end_ns) == (ns(0), ns(9))
    assert (step.start_ns, step.end_ns) == (ns(1), ns(8))
    assert (llm.start_ns, llm.end_ns) == (ns(2.5), ns(4))
    assert (tool.start_ns, tool.end_ns) == (ns(5), ns(7))
    assert step.attributes["dsa.agent"] == "analyst" and step.attributes["dsa.work_s"] == 2.5
    assert llm.attributes["dsa.tier"] == "T2"
    assert llm.attributes["dsa.retry_reason"] == "rate_limit" and tool.attributes["dsa.digested"] is True
    assert run.attributes["dsa.data_policy"] == "cloud_ok" and all(s.status == "unset" for s in spans)


def test_every_events_ids_name_an_exported_span():
    events = log()
    spans = build_spans(RUNROW, events, events, {})
    exported = {s.span_id for s in spans}
    for e in events:
        assert ids.span_id(RUN, kind=e.kind, seq=e.seq, step_id=e.step_id, attempt=e.attempt, call_seq=e.call_seq) in exported
    assert {s.trace_id for s in spans} == {ids.trace_id(RUN)}


def test_a_closing_event_without_its_opening_exports_nothing():
    assert build_spans(RUNROW, [ev(1, "step.degraded", 2, degradation="skipped")], [], {}) == []
    assert build_spans(RUNROW, [ev(2, "tool.result", 3, call_seq=1, status="ok")], [], {}) == []


def test_a_refusal_is_one_zero_length_error_span():
    events = [ev(1, "step.started", 1), ev(2, "tool.refused", 3, call_seq=1, tool="rm_rf", code="not_granted", message="x"),
              ev(3, "step.completed", 4, revision=1)]
    spans = build_spans(RUNROW, events, events, {})
    refused = by_name(spans, "tool.call")
    assert len(refused) == 1
    r, step = refused[0], by_name(spans, "step")[0]
    assert r.start_ns == r.end_ns == ns(3) and r.status == "error" and r.parent_id == step.span_id
    assert r.attributes["error.type"] == "not_granted" and r.attributes["dsa.status"] == "refused"


def test_failures_are_errors():
    events = [ev(1, "step.started", 1), ev(2, "llm.call", 3, ok=False), ev(3, "tool.call", 4, call_seq=1, tool="t"),
              ev(4, "tool.result", 5, call_seq=1, status="error"),
              ev(5, "step.failed", 6, revision=1, error={"failure": "timeout", "message": "m"}), ev(6, "run.failed", 7)]
    spans = build_spans(RUNROW, events, events, {})
    assert [s.status for s in spans] == ["error"] * 4
    llm, tool, step, run = spans
    assert llm.attributes["error.type"] == "llm_error" and tool.attributes["error.type"] == "tool_error"
    assert step.attributes["dsa.failure"] == "timeout" and run.attributes["dsa.status"] == "failed"


def test_an_unfinished_tool_call_ends_with_its_step():
    events = [ev(1, "step.started", 1), ev(2, "tool.call", 2, call_seq=1, tool="python.run", level="L1"),
              ev(3, "tool.call", 3, call_seq=2, tool="python.run", level="L1"), ev(4, "tool.result", 4, call_seq=1, status="ok"),
              ev(5, "step.failed", 9, revision=1)]
    spans = build_spans(RUNROW, events, events, {})
    assert [s.name for s in spans] == ["tool.call", "tool.call", "step"]
    unfinished = [s for s in spans if s.attributes.get("dsa.tool.unfinished")]
    assert len(unfinished) == 1 and unfinished[0].end_ns == ns(9) and unfinished[0].start_ns == ns(3)
    assert "dsa.status" not in unfinished[0].attributes and unfinished[0].attributes["dsa.call_seq"] == 2


def test_the_sentinel_reaches_no_attribute():
    run = RunRow(RUN, "T2", "cli", SENTINEL, SENTINEL, 1, at(0))
    events = [
        ev(1, "step.started", 1, summary=SENTINEL),
        ev(2, "llm.call", 3, latency_ms=10, ok=False, role=SENTINEL, tier=SENTINEL, profile=SENTINEL, error=SENTINEL,
           item=SENTINEL, finish_reason=SENTINEL, retry_reason=SENTINEL, started_at=SENTINEL, extra={"k": SENTINEL},
           call_key=SENTINEL),
        ev(3, "tool.refused", 4, call_seq=1, tool=SENTINEL, code="bad_args", message=SENTINEL),
        ev(4, "tool.call", 5, call_seq=2, tool=SENTINEL, level=SENTINEL),
        ev(5, "step.failed", 6, revision=1, resource=SENTINEL, error={"failure": SENTINEL, "message": SENTINEL}),
        ev(6, "step.started", 7, attempt=2), ev(7, "step.degraded", 8, attempt=2, revision=1, degradation=SENTINEL),
        ev(8, "run.failed", 9),
    ]
    facts = {(STEP, 1): StepFacts(SENTINEL, SENTINEL, 1.0, 2.0, SENTINEL, 1.0), (STEP, 2): StepFacts(SENTINEL, SENTINEL)}
    spans = build_spans(run, events, events, facts)
    assert len(spans) == 6
    for s in spans:
        for name, value in s.attributes.items():
            assert SENTINEL not in name and SENTINEL not in str(value)
            assert name in export.ATTRIBUTES and isinstance(value, str | int | float | bool)
    refused = next(s for s in spans if s.attributes.get("dsa.status") == "refused")
    assert refused.attributes["dsa.tool"] == "other"


def test_a_guard_passing_sentinel_reaches_no_attribute():
    leak = "sentinel_leak_7f3a"
    events = [
        ev(1, "step.started", 1, summary=leak, args=leak, item=leak),
        ev(2, "llm.call", 3, latency_ms=10, ok=False, error=leak, message=leak, item=leak, finish_reason=leak, started_at=leak,
           extra={"k": leak}, model=leak, models=[leak], output_sha256=leak),
        ev(3, "tool.refused", 4, call_seq=1, code="bad_args", message=leak, args=leak),
        ev(4, "tool.call", 5, call_seq=2, args=leak, summary=leak),
        ev(5, "step.failed", 6, revision=1, error={"message": leak}, message=leak),
        ev(6, "run.failed", 9, reason=leak, message=leak),
    ]
    spans = build_spans(RUNROW, events, events, {})
    assert spans
    for s in spans:
        assert all(leak not in name and leak not in str(v) for name, v in s.attributes.items()), s.name


def test_the_allow_list_is_section_5_3s():
    assert export.ATTRIBUTES == {
        "dsa.run_id", "dsa.tier", "dsa.status", "dsa.origin", "dsa.engines_profile", "dsa.data_policy", "dsa.revision",
        "dsa.step_id", "dsa.attempt", "dsa.step_kind", "dsa.agent", "dsa.resource", "dsa.failure", "dsa.degradation",
        "dsa.eta.p50_s", "dsa.eta.p80_s", "dsa.eta.basis", "dsa.work_s",
        "dsa.role", "dsa.profile", "dsa.call_key", "dsa.issue", "dsa.fallback_rank", "dsa.usd", "dsa.cache_read_tokens",
        "dsa.cache_write_tokens", "dsa.reasoning_tokens", "dsa.retry_reason",
        "dsa.tool", "dsa.level", "dsa.call_seq", "dsa.digested", "dsa.tool.unfinished", "dsa.data_offloaded",
        "error.type"}


STUB = {"$blob": "sha256:" + "a" * 64, "bytes": 9000, "keys": ["error"]}      # events/append.py:102's shape


def test_offloaded_data_gives_a_span_from_columns_only():
    stub = EventRow(2, at(3), "llm.call", STEP, 1, None, STUB)
    [span] = build_spans(RUNROW, [stub], [], {})
    assert span.start_ns == span.end_ns == ns(3) and span.attributes == {"dsa.data_offloaded": True} and span.status == "unset"


def test_the_offloaded_flag_is_set_from_any_row_a_span_reads_and_never_otherwise():
    plain = log()
    assert all("dsa.data_offloaded" not in s.attributes for s in build_spans(RUNROW, plain, plain, {}))
    for i, kind in ((2, "llm.call"), (3, "tool.call"), (4, "tool.result"), (5, "step.completed")):
        events = log()
        o = events[i - 1]
        events[i - 1] = EventRow(i, o.ts, kind, o.step_id, o.attempt, o.call_seq, STUB)
        flagged = {s.name for s in build_spans(RUNROW, events, events, {}) if s.attributes.get("dsa.data_offloaded") is True}
        assert flagged == {"llm.call": {"llm.call"}, "tool.call": {"tool.call"}, "tool.result": {"tool.call"},
                           "step.completed": {"step"}}[kind], kind
    refused = EventRow(3, at(3), "tool.refused", STEP, 1, 1, STUB)
    [span] = build_spans(RUNROW, [refused], [], {})
    assert span.attributes["dsa.data_offloaded"] is True


def test_a_resumed_runs_second_closer_exports_no_second_run_span():
    cancelled, completed = ev(1, "run.cancelled", 2, resumable=True), ev(2, "run.completed", 5)
    [first] = build_spans(RUNROW, [cancelled, completed], [], {})
    assert first.end_ns == ns(2) and first.attributes["dsa.status"] == "cancelled"
    assert build_spans(RUNROW, [completed], [cancelled], {}) == []
    assert [s.end_ns for s in build_spans(RUNROW, [cancelled], [], {})] == [ns(2)]


def test_a_tool_result_after_its_steps_closer_exports_no_second_tool_span():
    events = [ev(1, "step.started", 1), ev(2, "tool.call", 2, call_seq=1, tool="python.run"),
              ev(3, "step.completed", 3, revision=1), ev(4, "tool.result", 4, call_seq=1, tool="python.run", status="ok")]
    whole = build_spans(RUNROW, events, events, {})
    tools = by_name(whole, "tool.call")
    assert len(tools) == 1 and tools[0].attributes["dsa.tool.unfinished"] is True
    assert build_spans(RUNROW, events[3:], events, {}) == []
    early = [events[0], events[1], ev(3, "tool.result", 3, call_seq=1, tool="python.run", status="ok"),
             ev(4, "step.completed", 4, revision=1)]
    [tool] = by_name(build_spans(RUNROW, early, early, {}), "tool.call")
    assert "dsa.tool.unfinished" not in tool.attributes and tool.end_ns == ns(3)


def test_is_local_endpoint():
    for url in ("http://phoenix:6006/v1/traces", "http://localhost:6006", "http://LOCALHOST:1", "http://127.0.0.1:4318/x",
                "http://[::1]:6006/v1/traces"):
        assert export.is_local_endpoint(url), url
    for url in ("https://collector.example.invalid/v1/traces", "http://10.0.0.5:4318",
                r"http://evil.example\@phoenix:6006/v1/traces", "http://u@phoenix:6006/"):
        assert not export.is_local_endpoint(url), url
