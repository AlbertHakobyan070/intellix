"""M4b Revision 31 F1 (the lead's rulings R1 and R2, 2026-11-26, L-164): the plan gate's `notes` and `manual`.

Pure: `PlanBody.notes` is left out of the payload when empty (every existing payload and its sha byte-equal) and kept when
given. `pg` (M1's throwaway databases): `open_plan_gate(..., manual=True)` opens the gate for the owner where the same plan and
review would auto-approve, and the stored payload carries the notes."""
from __future__ import annotations

import pytest

from ds_agents.engine import gates
from ds_agents.engine.gates import GatePayload
from tests.engine.test_gates import RUN, Env, free, gated_plan, plan_gate_of
from tests.engine.test_gates_m5 import verdict

NOTE = "Planned (T2): this request needs claims written by the planner"


def test_an_empty_notes_is_left_out_of_the_payload_so_its_sha_is_unchanged():
    payload = gates.plan_gate_payload(gated_plan(), None)
    dumped = payload.model_dump(mode="json")
    assert payload.body.notes == () and "notes" not in dumped["body"]
    assert gates.payload_sha256(gates.plan_gate_payload(gated_plan(), None, notes=())) == gates.payload_sha256(payload)


def test_notes_are_in_the_payload_and_round_trip():
    payload = gates.plan_gate_payload(gated_plan(), None, notes=(NOTE,))
    dumped = payload.model_dump(mode="json")
    assert dumped["body"]["notes"] == [NOTE]
    assert GatePayload.model_validate(dumped) == payload
    assert gates.payload_sha256(payload) != gates.payload_sha256(gates.plan_gate_payload(gated_plan(), None))


@pytest.fixture
async def env(pg_dsn):
    e = Env(pg_dsn)
    e.add_run()
    try:
        yield e
    finally:
        for pump in e.pumps:
            await pump.close()


@pytest.fixture(autouse=True)
def _no_reviser():
    gates.register_plan_reviser(None)
    yield
    gates.register_plan_reviser(None)


async def open_with(env, plan, **kw):
    async with env.tx() as conn:
        return await gates.open_plan_gate(conn, RUN, plan, tier="T2", parent=None, review=verdict("pass"), **kw)


async def test_a_plan_that_would_auto_approve_is_opened_for_the_owner_when_manual(env):
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_with(env, free(gated_plan()), manual=True, notes=(NOTE,)) == "opened"
    gid, _ = plan_gate_of(env, 1)
    assert env.gate(gid)[0] == "open"
    body = GatePayload.model_validate(env.one("SELECT payload FROM core.gates WHERE id = %s", (gid,))).body
    assert body.notes == (NOTE,) and body.critic_status == "pass"           # the review stays on the card
    ((_, kind, payload),) = env.outbox()
    assert kind == "tg.send" and NOTE in payload["text"]


async def test_the_same_plan_without_manual_still_auto_approves(env):
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_with(env, free(gated_plan())) == "auto"
