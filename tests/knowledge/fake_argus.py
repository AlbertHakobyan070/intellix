"""A scripted ARGUS console API over ``httpx.MockTransport`` for the M6-5 client tests (hermetic: no network, no ARGUS server).

Shaped on ARGUS 44f7076 ``tests/webapp_fakes.py`` (a fake driver behind the real routes) and on ARGUS pull request #33's
service-token API (webapp/api.py), read from the checkouts named in the brief; no live server has confirmed it:
- ``Authorization: Bearer <token>`` is accepted only when the fake has a token, the ``Host`` is in ``hosts`` and the route is
  one of ``_SERVICE_ROUTES``; otherwise ``401 {"error": {"code", "message"}}`` (``missing_field`` with the feature off or a
  foreign Host, ``bad_token``, ``not_allowed``).
- ``POST /api/runs`` refuses ``overrides`` and ``engines_profile`` (400). A known ``external_ref`` answers ``200 {outcome:
  "existing", message, run_id}`` before the busy check; ``busy`` answers ``409 {"error": {"code": "busy"}}``; else ``200
  {outcome: "started", ...}``. ``started`` counts the runs really started.
- ``GET /api/runs/{id}`` returns ``{run: {run_id, status, stage, awaiting, in_flight, exa_usd, ...}, snapshot: {...},
  last_seq}``; each read moves the run one state along ``states`` (the last repeats) and publishes one bus event.
- ``GET .../events?after=n`` returns ``{events: [{seq, ts, run_id, kind, node, data}], last_seq}``; ``restart_after=k``
  empties the bus after the k-th run read (an ARGUS restart: ``seq`` starts again at 1).
- ``GET .../evidence`` the evidence.json bytes; ``GET .../report?format=html`` HTML; ``POST .../cancel`` ``{outcome:
  "cancelled"}``. An unknown run is ``404 not_found``.
``fail`` maps a route key (``start``, ``run``, ``events``, ``evidence``) to a list of exceptions or ``None`` consumed per request.
``drop_start=n``: the first n starts that start (or find) a run lose their answer (``httpx.ReadTimeout`` after ARGUS acted).
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

import httpx

TOKEN = "argus-svc-token-0123456789abcdef"
HOST = "argus.test"
URL = f"http://{HOST}"
DATE = "Fri, 20 Nov 2026 10:00:00 GMT"
REPORT = b"<html><body><h1>Report</h1></body></html>"
DONE = [{"status": "running", "stage": "research"}, {"status": "done", "stage": "report_builder", "exa_usd": 0.042}]

_SERVICE_ROUTES = (("POST", r"/api/runs"), ("GET", r"/api/runs/[^/]+"), ("GET", r"/api/runs/[^/]+/events"),
                   ("GET", r"/api/runs/[^/]+/evidence"), ("GET", r"/api/runs/[^/]+/report"), ("POST", r"/api/runs/[^/]+/plan"),
                   ("POST", r"/api/runs/[^/]+/cancel"))


def _error(status: int, code: str, message: str = "") -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": message or code}}, headers={"Date": DATE})


class FakeArgus:
    def __init__(self, *, evidence: dict | bytes | None = None, token: str = TOKEN, hosts: tuple[str, ...] = (HOST,),
                 states: list[dict] | None = None, busy: int = 0, restart_after: int | None = None,
                 fail: dict[str, list] | None = None, report: bytes = REPORT, date: str | None = DATE,
                 drop_start: int = 0) -> None:
        self.evidence = evidence
        self.token, self.hosts = token, hosts
        self.states = states or DONE
        self.busy = busy                               # how many starts answer 409 busy (-1: every one)
        self.restart_after = restart_after
        self.fail = {k: list(v) for k, v in (fail or {}).items()}
        self.report, self.date = report, date
        self.drop_start = drop_start
        self.requests: list[tuple[str, str, Any, dict]] = []   # (method, path with query, json body, headers)
        self.refs: dict[str, str] = {}
        self.runs: dict[str, dict] = {}
        self.started = 0
        self.cancelled: list[str] = []

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def paths(self, method: str | None = None) -> list[str]:
        return [p for m, p, _, _ in self.requests if method in (None, m)]

    def starts(self) -> list[dict]:
        return [b for m, p, b, _ in self.requests if m == "POST" and p == "/api/runs"]

    def _run_id(self) -> str:
        if isinstance(self.evidence, dict) and not self.runs:
            return self.evidence["run"]["run_id"]
        return f"r{len(self.runs) + 1:04d}"

    def _failure(self, key: str) -> None:
        queue = self.fail.get(key)
        if queue:
            error = queue.pop(0)
            if error is not None:
                raise error

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode()
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, path, body, dict(request.headers)))
        bare = path.split("?")[0]
        scheme, _, credential = request.headers.get("authorization", "").partition(" ")
        if scheme != "Bearer" or not self.token or request.url.host not in self.hosts:
            return _error(401, "missing_field")
        if credential != self.token:
            return _error(401, "bad_token")
        if not any(m == request.method and re.fullmatch(p, bare) for m, p in _SERVICE_ROUTES):
            return _error(401, "not_allowed")
        if bare == "/api/runs":
            answer = self._start(body or {})
            if self.drop_start and answer.status_code == 200:
                self.drop_start -= 1
                raise httpx.ReadTimeout("the answer was lost", request=request)
            return answer
        run_id, _, tail = bare.removeprefix("/api/runs/").partition("/")
        run = self.runs.get(run_id)
        if run is None:
            return _error(404, "not_found", f"no run {run_id}")
        if tail == "":
            return self._get(run_id, run)
        if tail == "events":
            self._failure("events")
            after = int(request.url.params.get("after", "0"))
            return self._ok({"events": [e for e in run["events"] if e["seq"] > after], "last_seq": run["seq"]})
        if tail == "evidence":
            self._failure("evidence")
            raw = self.evidence if isinstance(self.evidence, bytes) else json.dumps(self.evidence).encode()
            return httpx.Response(200, content=raw, headers={"Content-Type": "application/json",
                                                             **({"Date": self.date} if self.date else {})})
        if tail == "report":
            return httpx.Response(200, content=self.report, headers={"Content-Type": "text/html"})
        if tail == "cancel":
            self.cancelled.append(run_id)
            return self._ok({"outcome": "cancelled", "message": "", "run_id": run_id})
        return _error(404, "not_found")

    def _ok(self, data: Any) -> httpx.Response:
        return httpx.Response(200, json=data, headers={"Date": self.date} if self.date else {})

    def _start(self, body: dict) -> httpx.Response:
        self._failure("start")
        if not isinstance(body.get("topic"), str) or not body["topic"].strip():
            return _error(400, "bad_request", "topic must be a non-empty string")
        refused = [k for k in ("overrides", "engines_profile") if k in body]
        if refused:
            return _error(400, "bad_request", f"not accepted from a service token at start: {', '.join(refused)}")
        ref = body.get("external_ref")
        if ref in self.refs:                                       # resolved before the busy check (#33)
            return self._ok({"outcome": "existing", "message": "", "run_id": self.refs[ref]})
        if self.busy:
            self.busy -= 1 if self.busy > 0 else 0
            return _error(409, "busy", "a research is running")
        run_id = self._run_id()
        self.runs[run_id] = {"i": 0, "reads": 0, "seq": 0, "events": []}
        if ref is not None:
            self.refs[ref] = run_id
        self.started += 1
        return self._ok({"outcome": "started", "message": "", "run_id": run_id})

    def _get(self, run_id: str, run: dict) -> httpx.Response:
        self._failure("run")
        state = self.states[min(run["i"], len(self.states) - 1)]
        run["i"] += 1
        run["reads"] += 1
        if self.restart_after is not None and run["reads"] == self.restart_after + 1:
            run["seq"], run["events"] = 0, []                       # ARGUS restarted: the in-memory bus starts again
        run["seq"] += 1
        run["events"].append({"seq": run["seq"], "ts": 0.0, "run_id": run_id, "kind": "stage", "node": state.get("stage") or "",
                              "data": {"status": "start", "summary": ""}})
        status = state["status"]
        row = {"run_id": run_id, "thread_id": f"research:{run_id}", "topic": "t", "length": "medium", "depth": "standard",
               "archetype": "explainer", "status": status, "origin": "api", "created_at": "", "updated_at": "",
               "report_dir": None, "exa_usd": state.get("exa_usd"), "stage": state.get("stage"),
               "awaiting": state.get("awaiting"), "in_flight": status in ("planning", "running")}
        return self._ok({"run": row, "snapshot": {"next": [], "plan": None}, "pending_sources": [], "last_seq": run["seq"]})


class FakePool:
    """``pool.connection()`` -> a connection whose ``execute(sql, params)`` answers by the table the SQL reads:
    ``core.settings`` (``knowledge.argus``), ``core.gates`` (the plan gate's ``decided_by``), ``core.journal`` (the median, or
    with ``response_sha256`` the rows ``journal()`` gives), ``core.step_attempts`` (``attempt_status(substrate_ref)``)."""

    def __init__(self, settings: dict | None, *, decided_by: str | None = "owner:42", eta_s: float | None = None,
                 journal: Callable[[], list[tuple]] | None = None,
                 attempt_status: Callable[[str], str | None] | None = None) -> None:
        self.settings, self.decided_by, self.eta_s = settings, decided_by, eta_s
        self.journal, self.attempt_status = journal, attempt_status
        self.sql: list[tuple[str, Any]] = []

    def connection(self):
        pool = self

        class Cursor:
            def __init__(self, value: Any) -> None:
                self.value = value

            async def fetchone(self):
                return None if self.value is None else (self.value,)

            async def fetchall(self):
                return list(self.value)

        class Conn:
            async def execute(self, sql, params=()):
                pool.sql.append((sql, params))
                if "core.settings" in sql:
                    return Cursor(pool.settings)
                if "core.gates" in sql:
                    return Cursor(pool.decided_by)
                if "core.step_attempts" in sql:
                    if pool.attempt_status is None:
                        raise AssertionError("no attempt_status for the step_attempts read")
                    return Cursor(pool.attempt_status(params[0]))
                if "core.journal" in sql and "response_sha256" in sql:
                    return Cursor(pool.journal() if pool.journal is not None else [])
                if "core.journal" in sql:
                    return Cursor(pool.eta_s) if pool.eta_s is not None else Cursor(None)
                raise AssertionError(f"unexpected SQL {sql!r}")

        class Ctx:
            async def __aenter__(self):
                return Conn()

            async def __aexit__(self, *exc):
                return False
        return Ctx()


SETTINGS = {"mode": "auto", "by_tier": {"T2": {"length": "medium", "depth": "standard"},
                                        "T3": {"length": "medium", "depth": "standard"}},
            "wait_busy_s": 900, "reserve_usd": 1.0}
