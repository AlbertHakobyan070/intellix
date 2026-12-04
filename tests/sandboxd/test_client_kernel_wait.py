"""C1-G4: ``SandboxClient`` waits, bounded, on ``kernel_not_ready`` (nothing ran) and retries the same request."""
from __future__ import annotations

import httpx
import pytest

from ds_agents.sandboxd import client as client_mod
from ds_agents.sandboxd import contract as c
from tests.sandboxd.test_client import client_for, request
from tests.sandboxd.test_contract import golden_response


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)

    monkeypatch.setattr(client_mod.asyncio, "sleep", fake_sleep)
    return slept


def refusal(code: str, message: str = "the Engine did not answer") -> httpx.Response:
    return httpx.Response(409, json={"code": code, "message": message})


async def test_kernel_not_ready_twice_then_success_resends_the_same_request(sleeps):
    bodies: list[bytes] = []

    def handler(r: httpx.Request) -> httpx.Response:
        bodies.append(r.content)
        return refusal("kernel_not_ready") if len(bodies) < 3 else httpx.Response(200, json=golden_response())

    response = await client_for(handler).execute("k1", request())
    assert isinstance(response, c.ExecuteResponse)
    assert len(bodies) == 3 and len(set(bodies)) == 1          # same body, so the same cell_id
    assert sleeps == [1.0, 2.0]


async def test_kernel_not_ready_past_the_bound_raises_the_same_refusal(sleeps):
    calls = 0

    def handler(r: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return refusal("kernel_not_ready")

    with pytest.raises(c.SandboxRefused) as caught:
        await client_for(handler).execute("k1", request())
    assert str(caught.value) == "sandbox_error kernel_not_ready"
    assert caught.value.body.message == "the Engine did not answer"
    assert sum(sleeps) <= client_mod._NOT_READY_WAIT_S and calls == len(sleeps) + 1 and len(sleeps) > 3


async def test_another_409_code_is_not_retried(sleeps):
    calls = 0

    def handler(r: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return refusal("disk_low", "disk low")

    with pytest.raises(c.SandboxRefused) as caught:
        await client_for(handler).execute("k1", request())
    assert caught.value.body.code == "disk_low" and calls == 1 and sleeps == []
