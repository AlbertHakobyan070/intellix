"""A scripted Noetrix server over ``httpx.MockTransport`` for the M6-3 wrapper tests (hermetic: no network).

Shapes this fake ASSUMES and no live server has yet confirmed (the live row of M6-3 checks each one):
- ``GET /schema`` returns a JSON object whose top-level key ``profiles`` exists on 0.33+ servers; ``vault`` or ``collection``
  (a string) may name the served vault (M6-D39).
- ``GET /health`` returns ``{"status": "ok"}`` when healthy and says "loading" in its body or in a 503 body while the service
  loads (M6 section 5.4).
- ``GET /chunks/{id}`` returns ``{id, text, source_file, pages, heading, provenance, lookup_available}``.
- Every response carries a ``Date`` header (RFC 7231); a switch omits it.
- A bad request is HTTP 400 with ``{"detail": ...}``; a loading or failed service is 503; route mode unavailable is 409.
A script is a value or a list (consumed in order, the last one repeats) or a callable ``f(body) -> value``; a value is a
dict (200),
``(status, body)`` or an exception to raise (``httpx.ConnectError`` and ``httpx.ReadTimeout`` are what the gate classifies).
"""
from __future__ import annotations

import json
import threading
import time
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import unquote

import httpx

from ds_agents.engines.schema import ProviderSpec

DATE = "Sun, 22 Nov 2026 10:00:00 GMT"
VAULT = "DS_AUA_Toolkit"


def provider(**over: Any) -> ProviderSpec:
    return ProviderSpec(name="noetrix", kind="noetrix", base_url="http://noetrix.test", models_endpoint=False,
                        known_models=["default"], **over)


def hit(id: str = "c1", **over: Any) -> dict:
    return {"id": id, "origin_id": id, "label": f"Doc {id}", "source_file": "a.md", "pages": [1], "heading": "H",
            "provenance": "authored", "lookup_available": True, "score": 0.9, "text": f"text of {id}", "n": 1, **over}


def search_ok(*hits: dict) -> dict:
    return {"results": list(hits), "retrieval": {}}


def pack_ok(*hits: dict, **over: Any) -> dict:
    return {"evidence": list(hits), "coverage": {"q1": 1}, "gaps": [], "generated_only": [], "provenance_mix": {},
            "retrieval": None, **over}


class Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class FakePool:
    """``pool.connection()`` -> a connection whose ``execute(sql, params)`` -> a cursor with ``await fetchone()``."""

    def __init__(self, value: Any) -> None:
        self.value, self.sql = value, []

    @asynccontextmanager
    async def connection(self):
        pool = self

        class Cursor:
            async def fetchone(self):
                return None if pool.value is None else (pool.value,)

        class Conn:
            async def execute(self, sql, params=()):
                pool.sql.append((sql, params))
                return Cursor()
        yield Conn()


class FakeNoetrix:
    def __init__(self, *, search: Any = None, pack: Any = None, health: Any = None, schema: Any = None,
                 chunks: dict[str, Any] | None = None, delay_s: float = 0.0, date: str | None = DATE) -> None:
        self.scripts = {"/search": search if search is not None else search_ok(hit()),
                        "/evidence_pack": pack if pack is not None else pack_ok(hit()),
                        "/health": health if health is not None else {"status": "ok"},
                        "/schema": schema if schema is not None else {"profiles": ["fast", "balanced", "strict"]}}
        self.chunks = chunks or {}
        self.delay_s, self.date = delay_s, date
        self.requests: list[tuple[str, str, Any, dict, Any]] = []   # (method, raw_path, json body, headers, timeout extension)
        self.in_flight = self.max_in_flight = 0
        self._lock = threading.Lock()

    def set(self, **scripts: Any) -> None:       # fake.set(search=..., health=...) swaps scripts: search, pack, health, schema
        paths = {"search": "/search", "pack": "/evidence_pack", "health": "/health", "schema": "/schema"}
        for name, script in scripts.items():
            self.scripts[paths[name]] = script

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def count(self, prefix: str) -> int:
        return sum(1 for _, path, *_ in self.requests if path.startswith(prefix))

    def bodies(self, prefix: str) -> list[Any]:
        return [body for _, path, body, *_ in self.requests if path.startswith(prefix)]

    def read_timeout(self, prefix: str) -> float:
        return next(t["read"] for _, path, _, _, t in self.requests if path.startswith(prefix))

    def _next(self, key: str, body: Any) -> Any:
        script = self.scripts[key]
        if callable(script):
            return script(body)
        if isinstance(script, list):
            return script.pop(0) if len(script) > 1 else script[0]
        return script

    def handler(self, request: httpx.Request) -> httpx.Response:
        raw = request.url.raw_path.decode()
        body = json.loads(request.content) if request.content else None
        with self._lock:
            self.requests.append((request.method, raw, body, dict(request.headers), request.extensions.get("timeout")))
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.delay_s:
                time.sleep(self.delay_s)
            if raw.startswith("/chunks/"):
                value = self.chunks.get(unquote(raw.removeprefix("/chunks/")), (404, {"detail": "no such chunk"}))
            else:
                value = self._next(raw.split("?")[0], body)
            if isinstance(value, BaseException):
                raise value
            status, payload = value if isinstance(value, tuple) else (200, value)
            headers = {"Date": self.date} if self.date else {}
            return httpx.Response(status, json=payload, headers=headers)
        finally:
            with self._lock:
                self.in_flight -= 1
