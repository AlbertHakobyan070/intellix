"""k_chat through the production wiring (docs/contracts/M7.md §16 item 31; C10-1, C10-4, C11-3, C11-4; the lead's ruling 5).

A real `Worker` (`env.worker`, as tests/engine/test_substrate_dag.py builds one) drives a run with a `reply_to` chat to an
in-step gate, and the card's buttons must carry `chat_tag(derive(key, CHAT), sha)` for the `DSA_TAG_KEY` of the process
environment: a raw, constant or wrong-label key on the orchestrator's side fails here, not first in the live chat. Without the
name, `gates.chat_key()` and `gates.open_gate` for a run with a chat raise `TagKeyError`, and the drive's transaction rolls the
gate row back; a run with no chat never reads the key; a successful read is kept for the process life, and a malformed value
is never echoed. A card that `hide_underived` restores carries the same k_chat tag as the card (on test_gates.py's harness).
Hermetic: the `pg` throwaway database and the `env` harness of tests/engine/conftest.py; the reconciler's test helpers are
imported, none is edited. Each test sets or removes the name with `monkeypatch` and resets the cached key before and after (the
`fresh` fixture, requested before `env`, so the workers stop before the cache is reset and the session's key comes back)."""
from __future__ import annotations

import re
import secrets
from pathlib import Path

import pytest

from ds_agents.db.pool import connect
from ds_agents.engine import gates
from ds_agents.engine.actions import OpenGate
from ds_agents.engine.gates import GatePayload, L2Body
from ds_agents.engine.schedule import schedule
from ds_agents.engine.state import gate_id
from ds_agents.gateway.gate_cards import chat_tag
from ds_agents.plan.ir import GateState
from ds_agents.tag_key import CHAT, NAME, TagKeyError, derive
from tests.engine.substrate_child import FixtureProgram, fixture_plan, task
from tests.engine.test_gates import Env as GatesEnv
from tests.engine.test_gates import a_gated_branch
from tests.engine.test_schedule import RUN, before, mk_plan, mk_state, mk_step
from tests.engine.test_substrate_dag import in_step_gate, until_gate

ROOT = Path(__file__).resolve().parents[2]
CHAT_REF = {"reply_to": {"chat_id": 7, "message_id": 8}}
GATE_DATA = re.compile(r"gate:(?:approve|reject):[0-9A-HJKMNP-TV-Z]{26}-([0-9a-f]{8})")


@pytest.fixture
def fresh(monkeypatch):
    """The test's own DSA_TAG_KEY state: the cached k_chat forgotten before and after (§16.31); yields `monkeypatch`."""
    gates.reset_chat_key()
    yield monkeypatch
    gates.reset_chat_key()


def tags_of(card: dict) -> set[str]:
    data = [b["callback_data"] for row in card["buttons"] for b in row]
    assert data and all(GATE_DATA.fullmatch(d) for d in data), data
    return {GATE_DATA.fullmatch(d).group(1) for d in data}


def open_args(run: str) -> dict:
    payload = GatePayload(kind="approve_l2", title="Wiring", prompt="Go?", run_id=run, revision=1, step_id="a.gated",
                          body=L2Body(target="a.gated", purpose="test", usd=0.0))
    return {"run_id": run, "gate_id": gate_id(run, "wiring:approve_l2"), "gate_kind": "approve_l2", "step_id": "a.gated",
            "revision": 1, "owner_attempt": None, "payload": payload, "default_action": "reject", "timeout_s": None}


async def test_a_worker_keys_the_gate_buttons_with_k_chat_from_the_process_environment(fresh, env):
    key, other = secrets.token_bytes(32), secrets.token_bytes(32)
    fresh.setenv(NAME, key.hex())

    def one(run):
        return fixture_plan(run, (task("a.gated", gate_in=True, calls=(("tool", 0.0),)),))

    run, _ = await env.plan_run(1, one, request=CHAT_REF)
    await env.worker("w-a", FixtureProgram(one))
    gid = in_step_gate(run)
    await until_gate(env, gid)
    ((sha,),) = await env.sql("SELECT payload_sha256 FROM core.gates WHERE id = %s", (gid,))
    ((card,),) = await env.sql("SELECT payload FROM core.outbox WHERE gate_id = %s AND kind = 'tg.send'", (gid,))
    (tag,) = tags_of(card)
    assert tag == chat_tag(derive(key, CHAT), sha)
    assert tag != chat_tag(derive(other, CHAT), sha)                       # another key
    assert tag != chat_tag(key, sha)                                       # the raw key, not k_chat
    assert tag != sha[:8]                                                  # never the plain digest's prefix


async def test_without_the_key_a_card_raises_and_the_rollback_leaves_no_row_and_a_failure_is_not_cached(fresh, env):
    fresh.delenv(NAME, raising=False)
    for _ in range(2):                                                     # on every call: no default, nothing cached
        with pytest.raises(TagKeyError, match=NAME):
            gates.chat_key()
    quiet = await env.run(1, notify=False)                                 # no chat: no card, so the key is never read
    async with await connect(env.dsn) as conn, conn.transaction():
        assert (await gates.open_gate(conn, **open_args(quiet))).inserted
    run = await env.run(2, request=CHAT_REF, notify=False)
    async with await connect(env.dsn) as conn:
        with pytest.raises(TagKeyError, match=NAME) as err:
            async with conn.transaction():                                 # as the drive's fenced transaction
                await gates.open_gate(conn, **open_args(run))
    for query in ("SELECT count(*) FROM core.gates WHERE run_id = %s",     # the row and gate.opened went with the rollback
                  "SELECT count(*) FROM core.outbox WHERE run_id = %s AND kind = 'tg.send'",
                  "SELECT count(*) FROM core.events WHERE run_id = %s AND kind = 'gate.opened'"):
        assert await env.sql(query, (run,)) == [(0,)], query
    bad = secrets.token_hex(32).upper()                                    # malformed: §8.4 is lowercase only
    fresh.setenv(NAME, bad)
    with pytest.raises(TagKeyError, match=NAME) as err:
        gates.chat_key()
    assert not any(bad[i:i + 8].lower() in str(err.value).lower() for i in range(len(bad) - 7))   # no part of the value
    key = secrets.token_bytes(32)
    fresh.setenv(NAME, key.hex())
    async with await connect(env.dsn) as conn, conn.transaction():
        row = await gates.open_gate(conn, **open_args(run))
    assert row.inserted
    ((card,),) = await env.sql("SELECT payload FROM core.outbox WHERE run_id = %s AND kind = 'tg.send'", (run,))
    assert tags_of(card) == {chat_tag(derive(key, CHAT), row.payload_sha256)}
    assert gates.chat_key() == derive(key, CHAT)
    fresh.setenv(NAME, secrets.token_hex(32))                              # a successful read is kept for the process life:
    assert gates.chat_key() == derive(key, CHAT)                           # a new key reaches it only in a new process (§8.4)


async def test_a_restored_card_carries_the_k_chat_tag_of_the_card(fresh, pg_dsn):
    """hide_underived's unhide edit (§16.31: `gate_restored_edit(..., chat_key=chat_key())`), on test_gates.py's harness."""
    key = secrets.token_bytes(32)
    fresh.setenv(NAME, key.hex())
    genv = GatesEnv(pg_dsn)
    genv.add_run()                                                         # RUN, with a chat
    plan, state = a_gated_branch()
    (action,) = [x for x in schedule(plan, state) if isinstance(x, OpenGate)]
    async with genv.tx() as conn:
        row = await gates.open_gate(conn, run_id=RUN, gate_id=action.gate_id, gate_kind="approve_l3", step_id="t.a", revision=1,
                                    owner_attempt=None, payload=gates.scheduler_payload(action, plan), default_action="reject",
                                    timeout_s=60)
    held = mk_state(gates=[GateState(gate_id=row.gate_id, kind="approve_l3", step_id="t.a", status="open", deadline_at=None)])
    changed = mk_plan(mk_step("t.a", gate=before("approve_l3"), tool="svc.other"), mk_step("t.b"))
    async with genv.tx() as conn:
        await gates.hide_underived(conn, changed, held)                    # hidden: its key is no longer derived
    back = plan.model_copy(update={"revision": 2, "parent_revision": 1})
    async with genv.tx() as conn:
        await gates.hide_underived(conn, back, mk_state(revision=2, gates=held.gates))   # restored
    ((_, _, card),) = genv.outbox("tg.send")
    (_, _, hidden), (_, _, restored) = genv.outbox("tg.edit")
    assert not hidden.get("buttons")
    assert tags_of(restored) == tags_of(card) == {chat_tag(derive(key, CHAT), row.payload_sha256)}


def test_reset_chat_key_is_called_nowhere_under_src():
    found = [(path.relative_to(ROOT).as_posix(), line.strip()) for path in sorted((ROOT / "src").rglob("*.py"))
             for line in path.read_text(encoding="utf-8").splitlines() if re.search(r"\breset_chat_key\b", line)]
    assert found == [("src/ds_agents/engine/gates.py", "def reset_chat_key() -> None:")]
