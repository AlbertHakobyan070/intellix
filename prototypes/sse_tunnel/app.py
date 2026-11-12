"""SSE tunnel spike server (contracts/M0.md section 10): /healthz, /, /stream, /report on 127.0.0.1:8795.

The token (DSA_SSE_SPIKE_TOKEN) is only ever compared, never logged or echoed.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

from aiohttp import web

HERE = Path(__file__).parent
PORT = 8795
MAX_BODY = 2048  # bytes per /report; the real payload is ~200
REPORT_FIELDS = {"client": str, "duration_s": (int, float), "received": int, "gaps": int,
                 "max_gap_s": (int, float), "reconnects": int, "visibility_changes": int}


def _authorized(request: web.Request) -> bool:
    token = request.app["token"]
    got = request.headers.get("Authorization", "")
    return hmac.compare_digest(got.encode(), f"Bearer {token}".encode())


def _ts(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).isoformat()


async def healthz(request: web.Request) -> web.Response:
    return web.json_response({"ok": True})


async def index(request: web.Request) -> web.FileResponse:
    return web.FileResponse(HERE / "static" / "index.html")


async def stream(request: web.Request) -> web.StreamResponse:
    if not _authorized(request):
        return web.Response(status=401, text="unauthorized")
    app = request.app
    counters = app["counters"]
    if counters["streams"] >= app["max_streams"]:
        return web.Response(status=429, text="too many open streams")
    tick, hb, window, start = app["tick_s"], app["hb_s"], app["window"], app["start"]

    counters["streams"] += 1
    try:
        return await _serve(request, tick, hb, window, start)
    finally:
        counters["streams"] -= 1


async def _serve(request: web.Request, tick: float, hb: float, window: int, start: float) -> web.StreamResponse:
    app = request.app

    def latest() -> int:  # highest tick n produced so far; ticks are a function of the clock, so replay is free
        return int((time.monotonic() - start) / tick)

    resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache",
                                       "X-Accel-Buffering": "no"})
    await resp.prepare(request)
    nxt = latest() + 1
    last_id = request.headers.get("Last-Event-ID", "")
    try:
        try:
            k = int(last_id) if last_id else 0  # no Last-Event-ID: n is gapless from 1, so replay from the start
        except ValueError:
            k = -1
        if 0 <= k <= latest() and latest() - k <= window:
            nxt = k + 1
        else:
            await resp.write(b"event: reset\ndata: {}\n\n")
        last_write = time.monotonic()
        while True:
            while nxt <= latest():
                data = json.dumps({"n": nxt, "server_ts": _ts(app["wall0"] + nxt * tick)})
                await resp.write(f"id: {nxt}\nevent: tick\ndata: {data}\n\n".encode())
                last_write = time.monotonic()
                nxt += 1
            now = time.monotonic()
            if now - last_write >= hb:
                await resp.write(b": hb\n\n")
                last_write = now
            await asyncio.sleep(max(0.0, min(start + nxt * tick - now, last_write + hb - now)))
    except (ConnectionResetError, asyncio.CancelledError):
        pass  # client went away; reconnect is the client's job
    return resp


async def report(request: web.Request) -> web.Response:
    if not _authorized(request):
        return web.Response(status=401, text="unauthorized")
    try:
        body = await request.json()
    except ValueError:
        return web.Response(status=400, text="body is not JSON")
    if not isinstance(body, dict) or any(
        not isinstance(body.get(k), t) or isinstance(body.get(k), bool) for k, t in REPORT_FIELDS.items()
    ):
        return web.Response(status=400, text=f"body needs fields {sorted(REPORT_FIELDS)}")
    line = json.dumps({k: body[k] for k in REPORT_FIELDS} | {"received_at": _ts(time.time())})
    if request.app["counters"]["reports"] >= request.app["max_reports"]:
        return web.Response(status=429, text="report cap reached")
    request.app["counters"]["reports"] += 1
    path: Path = request.app["reports"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    return web.Response(status=204)


def create_app(token: str, *, tick_s: float = 1.0, hb_s: float = 15.0, window: int = 3600,
               reports: Path | None = None, max_reports: int = 2000, max_streams: int = 8) -> web.Application:
    if not token:
        raise ValueError("DSA_SSE_SPIKE_TOKEN is required")
    app = web.Application(client_max_size=MAX_BODY)
    path = reports or HERE / "results" / "reports.jsonl"
    app.update(token=token, tick_s=tick_s, hb_s=hb_s, window=window, start=time.monotonic(), wall0=time.time(),
               reports=path, max_reports=max_reports, max_streams=max_streams,
               # one mutable dict, set before startup: aiohttp deprecates reassigning keys on a started app
               counters={"streams": 0,
                         "reports": len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0})
    app.add_routes([web.get("/healthz", healthz), web.get("/", index), web.get("/stream", stream),
                    web.post("/report", report), web.static("/static", HERE / "static")])
    return app


def main() -> None:
    token = os.environ.get("DSA_SSE_SPIKE_TOKEN", "")
    web.run_app(create_app(token), host="127.0.0.1", port=PORT, print=None)


if __name__ == "__main__":
    main()
