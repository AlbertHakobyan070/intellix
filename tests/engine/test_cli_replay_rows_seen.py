"""`dsa replay --audit` replays M7 section 32.9's fact as recorded (UX-9, wave 25b, the lead's R4).

Hermetic: `_rows_seen(conn, run_id)` reads, on the audit connection, the `preregistration.rows_seen_before_lock` of the revision
the run's first `plan.revision_proposed` with `parent_revision` 1 names (as `_t2_policy` reads its policy), and its reader returns
that for every compile; `_audit` hands it to the default program of a run whose intake compiled (T1, T2)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from ds_agents import cli_replay
from ds_agents.agents.intake import STEP_ID
from tests.engine.test_cli_replay import wired  # noqa: F401

RUN = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BE"
DIGEST = "d" * 64


class Conn:
    """Answers `_PROPOSED` with `proposed` and the revision read with `revision`; records the reads."""

    def __init__(self, proposed, revision=None) -> None:
        self.answers = {"plan.revision_proposed": proposed, "rows_seen_before_lock": revision}
        self.reads: list[tuple] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, query, params):
        self.reads.append(params)
        (row,) = [row for key, row in self.answers.items() if key in query]

        async def fetchone():
            return row
        return SimpleNamespace(fetchone=fetchone)


async def fact(conn):
    read = await cli_replay._rows_seen(conn, RUN)
    return await read(RUN, ())


def test_the_reader_returns_the_recorded_revisions_fact_for_every_compile():
    conn = Conn(("2", DIGEST), (DIGEST, ["data", "extra"]))
    assert asyncio.run(fact(conn)) == ("data", "extra")
    assert conn.reads == [(RUN,), (RUN, 2)]


@pytest.mark.parametrize("conn", [Conn(None), Conn(("2", DIGEST), (DIGEST, None))], ids=["nothing_proposed", "no_fact"])
def test_no_proposed_revision_or_no_recorded_fact_is_empty(conn):
    assert asyncio.run(fact(conn)) == ()


@pytest.mark.parametrize("revision", [None, ("0" * 64, ["data"]), (DIGEST, "data"), (DIGEST, [1])],
                         ids=["no_row", "digest", "not_a_list", "not_names"])
def test_a_revision_that_disagrees_or_does_not_parse_is_a_setup_error(revision):
    with pytest.raises(cli_replay.AuditSetupError, match=f"revision 2 of {RUN}"):
        asyncio.run(fact(Conn(("2", DIGEST), revision)))


class Built(Exception):
    """Raised by the spy once the audit built its program with the fact."""


@pytest.mark.parametrize("tier", ["T1", "T2"])
def test_the_audit_gives_a_compiling_intake_the_recorded_fact(wired, monkeypatch, tier):  # noqa: F811
    conn = Conn(("2", DIGEST), (DIGEST, ["data"]))

    async def connect(_):
        return conn
    monkeypatch.setattr(cli_replay, "connect", connect)
    monkeypatch.setattr("ds_agents.engine.orchestrator.production_deps", lambda **kw: "deps")

    async def policy(conn_, run_id):
        return "recorded policy"
    monkeypatch.setattr(cli_replay, "_t2_policy", policy)
    built: list = []

    def spy(deps, gate_policy=None, rows_seen=None):
        built.append((gate_policy, rows_seen))
        if rows_seen is not None:
            raise Built
        return "program"
    monkeypatch.setattr(cli_replay, "_default_program", spy)
    wired.journal = SimpleNamespace(run=SimpleNamespace(tier=tier, attempts=(SimpleNamespace(step_id=STEP_ID, error=None),)))
    with pytest.raises(Built):
        asyncio.run(cli_replay._audit(RUN, None, str(wired.cas)))
    (_, _), (gate_policy, read) = built
    assert gate_policy == ("recorded policy" if tier == "T2" else None)
    assert asyncio.run(read(RUN, ())) == ("data",)


def attempt(error=None):
    return SimpleNamespace(step_id=STEP_ID, error=error)


@pytest.mark.parametrize("tier, attempts, compiled", [
    ("T0", (attempt(),), False), ("T1", (), False), ("T1", (attempt(),), True), ("T2", (attempt(),), True),
    ("T2", (attempt(SimpleNamespace(message="tier_unavailable:T2")),), False)])
def test_only_a_t1_or_t2_intake_that_compiled_reads_the_fact(tier, attempts, compiled):
    assert cli_replay._compiling_intake(SimpleNamespace(run=SimpleNamespace(tier=tier, attempts=attempts))) is compiled
