"""SSE tunnel spike: contracts/M0.md section 10, hermetic (aiohttp test client, fast ticks)."""
import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from sse_tunnel.app import create_app

AUTH = {"Authorization": "Bearer s3cret"}
REPORT = {"client": "desktop", "duration_s": 1.5, "received": 3, "gaps": 0, "max_gap_s": 1.0,
          "reconnects": 0, "visibility_changes": 1}


@pytest.fixture
async def make(tmp_path):
    clients = []

    async def _make(**kw):
        c = TestClient(TestServer(create_app("s3cret", reports=tmp_path / "r.jsonl", **kw)))
        await c.start_server()
        clients.append(c)
        return c

    yield _make
    for c in clients:
        await c.close()


async def read_events(resp, n):
    """Read n SSE blocks (comments such as ': hb' count as blocks)."""
    out, buf = [], b""
    while len(out) < n:
        buf += await asyncio.wait_for(resp.content.readany(), 5)
        while b"\n\n" in buf:
            blk, buf = buf.split(b"\n\n", 1)
            out.append(blk.decode())
    return out


def ids(blocks):
    return [int(b.split("id: ")[1].split("\n")[0]) for b in blocks if "event: tick" in b]


async def test_healthz_and_page(make):
    c = await make()
    assert await (await c.get("/healthz")).json() == {"ok": True}
    assert "stream.js" in await (await c.get("/")).text()


async def test_401_without_token(make):
    c = await make()
    assert (await c.get("/stream")).status == 401
    assert (await c.get("/stream", headers={"Authorization": "Bearer nope"})).status == 401
    assert (await c.post("/report", json=REPORT)).status == 401


async def test_gapless_ids_and_headers(make):
    c = await make(tick_s=0.02)
    r = await c.get("/stream", headers=AUTH)
    assert r.headers["Content-Type"].startswith("text/event-stream") and r.headers["Cache-Control"] == "no-cache"
    blocks = await read_events(r, 6)
    assert ids(blocks) == [1, 2, 3, 4, 5, 6]
    d = json.loads(blocks[0].split("data: ")[1])
    assert d["n"] == 1 and "server_ts" in d


async def test_heartbeat(make):
    c = await make(tick_s=10, hb_s=0.05)
    r = await c.get("/stream", headers=AUTH)
    assert (await read_events(r, 1))[0] == ": hb"


async def test_resume_inside_window(make):
    c = await make(tick_s=0.02)
    await asyncio.sleep(0.2)  # ~10 ticks exist
    r = await c.get("/stream", headers=AUTH | {"Last-Event-ID": "3"})
    assert ids(await read_events(r, 4))[:4] == [4, 5, 6, 7]


async def test_reset_outside_window(make):
    c = await make(tick_s=0.02, window=2)
    await asyncio.sleep(0.2)
    r = await c.get("/stream", headers=AUTH | {"Last-Event-ID": "1"})
    blocks = await read_events(r, 2)
    assert blocks[0].startswith("event: reset")
    assert ids(blocks)[0] > 5


async def test_report_appends_valid_line(make, tmp_path):
    c = await make()
    assert (await c.post("/report", json=REPORT, headers=AUTH)).status == 204
    assert (await c.post("/report", json=REPORT, headers=AUTH)).status == 204
    assert (await c.post("/report", json={"client": "x"}, headers=AUTH)).status == 400
    lines = (tmp_path / "r.jsonl").read_text().splitlines()
    assert len(lines) == 2
    rec = json.loads(lines[0])
    assert {k: rec[k] for k in REPORT} == REPORT and "received_at" in rec
