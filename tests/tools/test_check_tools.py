"""M5-2k part 1: the ``:checks`` session pattern in its three places (docs/contracts/M5b.md §13.1, Revision 6)."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from ds_agents.kernel_agent.session import BadRequest, parse_execute
from ds_agents.sandboxd import contract as c
from ds_agents.sandboxd.app import ApiError, Sandboxd
from tests.kernel_agent.support import execute_body
from tests.sandboxd.test_app import execute_request, h, mk_session  # noqa: F401  (h is a fixture)

BASE = "run_01JG0000000000000000000001:s.a"
ACCEPTED = [f"{BASE}:1", f"{BASE}:1:checks", f"{BASE}:12:checks"]
REFUSED = [f"{BASE}:1:checks:x", f"{BASE}:1:other", f"{BASE}:1:checks2", f"{BASE}:0:checks", f"{BASE}:checks"]


def _model(session: str) -> None:
    c.ExecuteRequest.model_validate(execute_request().model_dump(mode="json") | {"session": session})


def _agent(session: str) -> None:
    parse_execute(execute_body(session=session))


async def _interrupt(session: str) -> None:
    stub = MagicMock()
    stub.interrupt = AsyncMock(return_value=True)
    request = MagicMock()
    request.json = AsyncMock(return_value={"session": session})
    request.match_info = {"kernel_id": "k"}
    await Sandboxd._h_interrupt(stub, request)


@pytest.mark.parametrize("session", ACCEPTED)
async def test_accepted_sessions_pass_all_three_validators(session):
    _model(session)
    _agent(session)
    await _interrupt(session)


@pytest.mark.parametrize("session", REFUSED)
async def test_refused_sessions_fail_all_three_validators(session):
    with pytest.raises(ValidationError):
        _model(session)
    with pytest.raises(BadRequest, match="session is malformed"):
        _agent(session)
    with pytest.raises(ApiError) as e:
        await _interrupt(session)
    assert e.value.status == 422


async def test_a_checks_session_runs_in_its_own_out_dir_never_the_analysts(h):  # noqa: F811
    state = await h.create()
    await h.execute(state.kernel_id, execute_request("c1"))
    await h.execute(state.kernel_id, execute_request("c2", session=mk_session() + ":checks"))
    assert h.agent.executes()[-1]["session"] == mk_session() + ":checks"
    assert h.sd.kernels[state.kernel_id].session_out_dir[-1] == "c2"
