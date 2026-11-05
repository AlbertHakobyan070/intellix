"""Reading health and the `/status` text (docs/contracts/M2a.md §10.2, §10.3): hermetic, over a fake connection."""
from datetime import timedelta, timezone

import pytest

from ds_agents.health.status import EXPECTED, ComponentHealth, read_health, render_status
from ds_agents.payloads import STALE_AFTER_S, HeartbeatDetail, ProbeResult
from tests.health.fakes import NOW, FakeConn

AT = "2026-11-05T09:08:00+00:00"
DETAIL = {"version": "0.1.0", "pid": 7, "started_at": AT}


def _probes(**probes: ProbeResult) -> HeartbeatDetail:
    return HeartbeatDetail(version="0.1.0", pid=7, started_at=AT, probes=probes)


async def test_expected_services_come_first_absent_when_they_have_no_row():
    health, db_now = await read_health(FakeConn([("sandboxd", "s:1", 5.0, DETAIL), ("api", "a:1", 1.0, DETAIL)]))
    assert db_now == NOW
    assert [(c.service, c.state) for c in health] == [
        ("gateway", "absent"), ("orchestrator", "absent"), ("api", "up"), ("sandboxd", "up")]
    assert health[0] == ComponentHealth("gateway", "absent", None, None, None)
    assert tuple(c.service for c in health[: len(EXPECTED)]) == EXPECTED


async def test_up_until_stale_after_then_down():
    health, _ = await read_health(FakeConn([("gateway", "g:1", float(STALE_AFTER_S), DETAIL),
                                            ("orchestrator", "o:1", STALE_AFTER_S + 0.01, DETAIL)]))
    assert [(c.state, c.age_s, c.instance) for c in health] == [("up", 45.0, "g:1"), ("down", 45.01, "o:1")]
    assert health[0].detail == HeartbeatDetail.model_validate(DETAIL)


async def test_the_freshest_instance_is_chosen_in_sql_with_one_now():
    conn = FakeConn([])
    await read_health(conn)
    sql = conn.calls[1][0]
    assert conn.calls[0][0] == "SELECT now()"
    assert "DISTINCT ON (service)" in sql and "ORDER BY service, beat_at DESC" in sql


async def test_a_detail_that_does_not_validate_is_logged_and_read_as_none(caplog):
    health, _ = await read_health(FakeConn([("orchestrator", "o:1", 2.0, {"pid": "not a number"})]))
    assert health[1].state == "up" and health[1].detail is None
    assert "orchestrator" in caplog.text and "does not validate" in caplog.text


def test_render_status_every_part():
    health = [
        ComponentHealth("gateway", "up", 3.2, "g:1", None),
        ComponentHealth("orchestrator", "down", 600.0, "o:1", _probes(
            noetrix=ProbeResult(ok=True, ms=120, at=AT),
            **{"provider:groq": ProbeResult(ok=False, ms=40, detail="key rejected (HTTP 401)", at=AT)})),
        ComponentHealth("api", "absent", None, None, None),
    ]
    assert render_status(health, NOW, outbox_dead=2) == "\n".join([
        "DS Agents status (database clock 09:08:07Z)",
        "🟢 gateway — up, beat 3 s ago",
        "🔴 orchestrator — down, last beat 10 min ago",
        "⚪ api — no heartbeat yet",
        "🟢 postgres — reachable",
        "Probes (from the orchestrator, 10 min ago):",
        "🟢 noetrix — 120 ms",
        "🔴 provider:groq — key rejected (HTTP 401)",
        "Outbox: 2 messages could not be delivered in the last 24 h (see the gateway log).",
    ])


def test_render_status_without_probes_or_dead_rows_and_with_a_non_utc_clock():
    health = [ComponentHealth("gateway", "up", 1.0, "g:1", None), ComponentHealth("orchestrator", "absent", None, None, None)]
    plus4 = NOW.astimezone(timezone(timedelta(hours=4)))
    text = render_status(health, plus4)
    assert text.splitlines()[0] == "DS Agents status (database clock 09:08:07Z)"
    assert text.splitlines()[-1] == "Probes: none reported (the orchestrator reports them)."
    assert "Outbox" not in text
    up_without_probes = [ComponentHealth("orchestrator", "up", 1.0, "o:1", _probes())]
    assert render_status(up_without_probes, NOW).endswith("Probes: none reported (the orchestrator reports them).")


def test_a_negative_age_after_a_clock_jump_shows_as_zero_seconds():
    assert "up, beat 0 s ago" in render_status([ComponentHealth("gateway", "up", -12.0, "g:1", None)], NOW)


def test_a_probe_without_ms_or_detail():
    detail = _probes(argus=ProbeResult(ok=True, at=AT), noetrix=ProbeResult(ok=False, at=AT))
    text = render_status([ComponentHealth("orchestrator", "up", 1.0, "o:1", detail)], NOW)
    assert "🟢 argus — ok" in text and "🔴 noetrix — failed" in text


def test_db_error_is_the_only_line():
    assert render_status([], None, db_error="dsa_gateway@pg:5432/dsa (OperationalError)") == \
        "🔴 postgres — unreachable (dsa_gateway@pg:5432/dsa (OperationalError))"
    with pytest.raises(ValueError, match="database clock"):
        render_status([], None)
