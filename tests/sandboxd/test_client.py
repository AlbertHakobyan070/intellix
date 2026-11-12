# ruff: noqa: E501
"""M4-1 acceptance: ``SandboxClient`` (docs/contracts/M4a.md §7, client errors; Revisions 6 and 7).

Every ``httpx.HTTPError`` becomes one of three ``OSError`` s, and each one's ``str()`` is exactly ``sandbox_error <code>`` with no
server text, URL or body in it, so a refusal is the same repairable tool error live, on a re-drive and in replay.
"""
from __future__ import annotations

import httpx
import pytest

from ds_agents.sandboxd import contract as c
from ds_agents.sandboxd.client import SandboxClient
from tests.sandboxd.test_contract import golden_response

SENTINEL = "ZQX-SENTINEL-41 http://sandboxd:8791/secret-path"
RUN = "run_01JG0000000000000000000001"
SESSION = f"{RUN}:s.a:1"


def client_for(handler) -> SandboxClient:
    return SandboxClient("http://sandboxd:8791", "tok", transport=httpx.MockTransport(handler))


def request() -> c.ExecuteRequest:
    return c.ExecuteRequest(session=SESSION, cell_id="a" * 64, code="1", timeout_s=5, seed=1, mask_pii=False,
                            show=c.ShowLimits(small_cell_n=10, cell_chars=100, max_rows=5, max_n=100), run_id=RUN, step_id="s.a", attempt=1)


async def test_it_sends_the_bearer_token_and_returns_a_checked_execute_response():
    seen = {}

    def handler(r: httpx.Request) -> httpx.Response:
        seen["auth"], seen["path"] = r.headers["authorization"], r.url.path
        return httpx.Response(200, json=golden_response())

    response = await client_for(handler).execute("k1", request())
    assert seen == {"auth": "Bearer tok", "path": "/v1/kernels/k1/execute"}
    assert isinstance(response, c.ExecuteResponse)


@pytest.mark.parametrize("error, sent", [
    (httpx.ConnectError("boom " + SENTINEL), False),
    (httpx.ConnectTimeout("boom"), False),               # a TimeoutException, not a ConnectError (Revision 7)
    (httpx.PoolTimeout("boom"), False),
    (httpx.WriteError("boom"), True),
    (httpx.ReadError("boom"), True),
    (httpx.ReadTimeout("boom"), True),
    (httpx.RemoteProtocolError("boom"), True),
])
async def test_a_transport_failure_is_sandbox_unavailable_with_sent_set_by_what_could_have_reached_sandboxd(error, sent):
    def handler(r: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(c.SandboxUnavailable) as caught:
        await client_for(handler).execute("k1", request())
    assert caught.value.sent is sent and str(caught.value) == "sandbox_error unavailable"
    assert isinstance(caught.value, OSError) and SENTINEL not in repr(caught.value.args)


async def test_a_refusal_keeps_its_body_on_the_exception_and_its_text_out_of_str():
    body = {"code": "disk_low", "message": SENTINEL}

    def handler(r: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json=body)

    with pytest.raises(c.SandboxRefused) as caught:
        await client_for(handler).create_kernel(c.KernelCreate(project="p1", language="py", image="ds-py", image_digest="sha256:" + "a" * 64))
    assert str(caught.value) == "sandbox_error disk_low" and SENTINEL not in str(caught.value)
    assert caught.value.body.message == SENTINEL


@pytest.mark.parametrize("response", [
    httpx.Response(200, content=b"not json"),
    httpx.Response(200, json={"status": "ok"}),                         # fails ExecuteResponse
    httpx.Response(500, json={"nonsense": SENTINEL}),                   # non-2xx without a SandboxError body
    httpx.Response(401),
])
async def test_a_bad_body_or_an_unreadable_refusal_is_a_protocol_error_with_no_server_text(response):
    with pytest.raises(c.SandboxProtocolError) as caught:
        await client_for(lambda r: response).execute("k1", request())
    assert str(caught.value) == "sandbox_error protocol" and SENTINEL not in str(caught.value)


@pytest.mark.parametrize("response, status", [
    (httpx.Response(200, content=b"not json"), 200),
    (httpx.Response(200, json={"status": "ok"}), 200),                  # a 200 that fails check_execute_response
    (httpx.Response(502, content=b"<html>bad gateway</html>"), 502),   # a non-2xx without a SandboxError body
    (httpx.Response(401), 401),
])
async def test_a_protocol_error_carries_the_http_status_of_the_answer_that_failed(response, status):
    with pytest.raises(c.SandboxProtocolError) as caught:
        await client_for(lambda r: response).execute("k1", request())
    assert caught.value.status == status


async def test_a_protocol_error_from_the_other_calls_carries_its_status_and_a_bare_one_has_none():
    cl = client_for(lambda r: httpx.Response(200, json={"staged": "x", "interrupted": 3}))
    for call in (cl.stage("p1", []), cl.interrupt("k1", SESSION)):
        with pytest.raises(c.SandboxProtocolError) as caught:
            await call
        assert caught.value.status == 200
    assert c.SandboxProtocolError().status is None


async def test_the_other_calls_parse_their_models_and_a_202_is_a_queued_state():
    state = {"kernel_id": "k1", "state": "queued", "queue_reason": "sandbox_budget", "profile": "small", "image_digest": "sha256:" + "a" * 64}

    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/v1/kernels" and r.method == "POST":
            return httpx.Response(202, json=state)
        if r.url.path.endswith("/interrupt"):
            return httpx.Response(200, json={"interrupted": True})
        if r.url.path.endswith("/stage"):
            return httpx.Response(200, json={"staged": [{"sha256": "b" * 64, "path": "/data/in/" + "b" * 64, "size_bytes": 3}]})
        if r.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json=state)

    cl = client_for(handler)
    created = await cl.create_kernel(c.KernelCreate(project="p1", language="py", image="ds-py", image_digest="sha256:" + "a" * 64))
    assert created.state == "queued" and created.queue_reason == "sandbox_budget"
    assert (await cl.get_kernel("k1")).kernel_id == "k1"
    assert await cl.interrupt("k1", SESSION) is True
    assert (await cl.stage("p1", ["b" * 64]))[0]["size_bytes"] == 3
    assert await cl.delete_kernel("k1") is None


@pytest.mark.parametrize("kw, read", [({}, 305.0), ({"read_timeout_s": 42.5}, 42.5)])
async def test_the_execute_read_timeout_is_timeout_plus_300_unless_the_caller_gives_one(kw, read):
    seen = {}

    def handler(r: httpx.Request) -> httpx.Response:
        seen["read"] = r.extensions["timeout"]["read"]
        return httpx.Response(200, json=golden_response())

    await client_for(handler).execute("k1", request(), **kw)
    assert seen["read"] == read
