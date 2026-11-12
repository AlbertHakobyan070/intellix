"""SSE tunnel spike: contracts/M0.md section 10, hermetic (aiohttp test client, fast ticks)."""
import asyncio
import json
import shutil
import subprocess
import time
from pathlib import Path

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
    c = await make(tick_s=100)  # clock frozen by a huge tick; latest() == 10 so the stream must replay from 1
    c.server.app["start"] = time.monotonic() - 1000.5
    r = await c.get("/stream", headers=AUTH)
    assert r.headers["Content-Type"].startswith("text/event-stream") and r.headers["Cache-Control"] == "no-cache"
    blocks = await read_events(r, 6)
    assert ids(blocks)[:6] == [1, 2, 3, 4, 5, 6]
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


# --- review findings 21, 36, 37, 38, 40, 23 ---------------------------------------------------------------------------
STATIC = Path(__file__).parent.parent / "static"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


@pytest.mark.parametrize("body", [b"not json", b"\xff\xfe", b"[]", b"3", b"null"])
async def test_report_rejects_non_object_bodies(make, tmp_path, body):
    c = await make()
    r = await c.post("/report", data=body, headers=AUTH | {"Content-Type": "application/json"})
    assert r.status == 400
    assert not (tmp_path / "r.jsonl").exists()


@pytest.mark.parametrize("field,val", [("received", True), ("gaps", [1]), ("reconnects", "3"), ("client", 5),
                                       ("duration_s", None), ("max_gap_s", [1.0]), ("visibility_changes", 1.5)])
async def test_report_rejects_bad_field_types(make, tmp_path, field, val):
    c = await make()
    assert (await c.post("/report", json=REPORT | {field: val}, headers=AUTH)).status == 400
    assert not (tmp_path / "r.jsonl").exists()


async def test_report_size_and_count_caps(make, tmp_path):
    c = await make(max_reports=2)
    assert (await c.post("/report", json=REPORT | {"client": "x" * 5000}, headers=AUTH)).status == 413
    assert [(await c.post("/report", json=REPORT, headers=AUTH)).status for _ in range(3)] == [204, 204, 429]
    assert len((tmp_path / "r.jsonl").read_text().splitlines()) == 2


async def test_report_cap_counts_existing_lines(tmp_path):
    (tmp_path / "r.jsonl").write_text("{}\n{}\n")
    c = TestClient(TestServer(create_app("s3cret", reports=tmp_path / "r.jsonl", max_reports=2)))
    await c.start_server()
    try:
        assert (await c.post("/report", json=REPORT, headers=AUTH)).status == 429
    finally:
        await c.close()


async def test_stream_cap(make):
    c = await make(tick_s=10, max_streams=1)
    r1 = await c.get("/stream", headers=AUTH)
    assert r1.status == 200
    assert (await c.get("/stream", headers=AUTH)).status == 429
    r1.close()
    await asyncio.sleep(0.2)
    assert (await c.get("/stream", headers=AUTH)).status == 200


@pytest.mark.parametrize("last_id", ["abc", "-1", "999999", "1.5"])
async def test_bad_last_event_id_resets(make, last_id):
    c = await make(tick_s=0.02)
    await asyncio.sleep(0.1)
    r = await c.get("/stream", headers=AUTH | {"Last-Event-ID": last_id})
    assert r.status == 200
    assert (await read_events(r, 1))[0].startswith("event: reset")


@pytest.mark.parametrize("last_id,expect_reset", [("8", False), ("7", True)])
async def test_window_boundary(make, last_id, expect_reset):
    c = await make(tick_s=100, window=2)
    c.server.app["start"] = time.monotonic() - 1000.5  # latest() == 10
    r = await c.get("/stream", headers=AUTH | {"Last-Event-ID": last_id})
    blocks = await read_events(r, 2 if not expect_reset else 1)
    assert blocks[0].startswith("event: reset") is expect_reset
    if not expect_reset:
        assert ids(blocks)[0] == 9


def test_create_app_requires_token():
    with pytest.raises(ValueError):
        create_app("")


def node(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["node", "-e", f"const S=require({json.dumps(str(STATIC / 'state.js'))});{script}"],
                          capture_output=True, text=True, timeout=20)


@needs_node
def test_js_syntax():
    for f in ("state.js", "stream.js"):
        assert subprocess.run(["node", "--check", str(STATIC / f)], capture_output=True).returncode == 0


@needs_node
def test_js_reset_counts_as_gap_and_clears_tracking():
    r = node('const st=S.newState();'
             'S.applyEvent(st,{event:"tick",data:\'{"n":5}\'},1000);'
             'S.applyEvent(st,{event:"reset",data:"{}"},2000);'
             'S.applyEvent(st,{event:"tick",data:\'{"n":9000}\'},3000);'
             'if(st.gaps!==1||st.resets!==1||st.received!==2) throw new Error(JSON.stringify(st));')
    assert r.returncode == 0, r.stderr


@needs_node
def test_js_stall_watchdog_aborts_and_throws():
    r = node('const st=S.newState(); let aborted=false;'
             'const rd={read:()=>new Promise(()=>{})};'  # dead connection: never settles
             'S.readStream(rd,st,()=>{},50,()=>{aborted=true}).then(()=>{throw new Error("no stall")},'
             'e=>{if(e.message!=="stalled"||!aborted) throw new Error("bad "+e.message)});')
    assert r.returncode == 0, r.stderr


@needs_node
def test_js_heartbeats_keep_the_stream_alive_then_clean_end():
    r = node('const st=S.newState(); const seen=[]; let i=0;'
             'const rd={read:()=>new Promise(res=>setTimeout(()=>res(i++<4?{value:": hb\\n\\n",done:false}:{done:true}),30))};'
             'S.readStream(rd,st,e=>seen.push(e.event),80,()=>{throw new Error("aborted")}).then(()=>{'
             'if(seen.join()!=="comment,comment,comment,comment") throw new Error(seen.join())});')
    assert r.returncode == 0, r.stderr


@needs_node
def test_js_parse_blocks_handles_split_chunks():
    r = node('let [a,rest]=S.parseBlocks("event: tick\\ndata: {\\"n\\":1}\\n\\nevent: ti");'
             'if(a.length!==1||a[0].event!=="tick"||rest!=="event: ti") throw new Error("x");')
    assert r.returncode == 0, r.stderr


def test_readme_tunnel_token_never_in_argv():
    text = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf8")
    cmd = next(line for line in text.splitlines() if "docker run" in line)
    assert '-e TUNNEL_TOKEN ' in cmd and "-e TUNNEL_TOKEN=" not in cmd and '"$DSA_CF_TUNNEL_TOKEN" docker' in cmd
