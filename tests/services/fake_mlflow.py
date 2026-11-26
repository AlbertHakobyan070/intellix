"""A fake MLflow tracking server: an `httpx.MockTransport` of the six REST calls of docs/contracts/M8.md 21.7.

Shapes and codes are MLflow 3.18.0's, as read in docs/notes/M8-evidence/r7_9_2_and_21_7_answers_2026-11-26.md section E:
- get-by-name: 200 `{"experiment": {...}}` (a deleted experiment too, `lifecycle_stage: "deleted"`), else 404
  `RESOURCE_DOES_NOT_EXIST`; create on an existing name: 400 `RESOURCE_ALREADY_EXISTS`; an unknown route: 404
  `ENDPOINT_NOT_FOUND`; a known route with another method: 405.
- search: only the filter `tags."<key>" = '<value>'`; `ACTIVE_ONLY`; `{}` when nothing matches (protobuf drops empty fields).
- log-batch: the limits of mlflow/utils/validation.py:67-70 (400 `INVALID_PARAMETER_VALUE` above them, as the store does);
  a duplicate param key in one request, or a param re-logged with another value, is 400; an identical re-log is a no-op; an
  identical metric is de-duplicated; a long param or tag value is truncated silently (the server's default).
- times are int64 milliseconds; statuses are the `RunStatus` enum names.

`requests` records every call; `fail` maps a path to a queue of statuses (or exceptions) served before the real answer;
`hook` (async, given the path) runs before each answer, so a test can look at the database while a call is in flight.
"""
from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

API = "/api/2.0/mlflow/"
ROUTES = {"experiments/get-by-name": "GET", "experiments/create": "POST", "runs/search": "POST", "runs/create": "POST",
          "runs/log-batch": "POST", "runs/update": "POST"}
MAX_PARAMS_TAGS_PER_BATCH, MAX_METRICS_PER_BATCH, MAX_ENTITIES_PER_BATCH = 100, 1000, 1000
MAX_PARAM_VAL_LENGTH, MAX_TAG_VAL_LENGTH = 6000, 8000
_FILTER = re.compile(r"""tags\."([^"]+)" = '([^']*)'""")


class Crash(BaseException):
    """Raised from the transport: the process dies mid-call (not an `Exception`, so nothing in the mirror catches it)."""


@dataclass
class Run:
    run_id: str
    experiment_id: str
    run_name: str
    start_time: int | None
    status: str = "RUNNING"
    end_time: int | None = None
    lifecycle_stage: str = "active"
    tags: dict[str, str] = field(default_factory=dict)
    params: dict[str, str] = field(default_factory=dict)
    metrics: set[tuple[str, float, int, int]] = field(default_factory=set)

    def info(self) -> dict[str, Any]:
        info = {"run_id": self.run_id, "run_uuid": self.run_id, "run_name": self.run_name,
                "experiment_id": self.experiment_id, "status": self.status, "lifecycle_stage": self.lifecycle_stage,
                "artifact_uri": f"mlflow-artifacts:/{self.experiment_id}/{self.run_id}/artifacts"}
        if self.start_time is not None:
            info["start_time"] = self.start_time
        if self.end_time is not None:
            info["end_time"] = self.end_time
        return info

    def proto(self) -> dict[str, Any]:
        return {"info": self.info(), "data": {"tags": [{"key": k, "value": v} for k, v in self.tags.items()],
                                              "params": [{"key": k, "value": v} for k, v in self.params.items()]}}


def _error(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(status, json={"error_code": code, "message": message})


class FakeMlflow:
    def __init__(self) -> None:
        self.experiments: dict[str, dict[str, Any]] = {}       # id -> {name, lifecycle_stage}
        self.runs: dict[str, Run] = {}
        self.requests: list[tuple[str, str, Any]] = []          # (method, path after /api/2.0/mlflow/, query or body)
        self.fail: dict[str, list[int | BaseException | httpx.Response]] = {}
        self.hook: Callable[[str], Awaitable[None]] | None = None
        self.on_create_experiment: Callable[[str], None] | None = None   # runs before a create is answered (a race)
        self.transport = httpx.MockTransport(self.handle)

    # --- what tests read ---------------------------------------------------------------------------------------------------

    def paths(self) -> list[str]:
        return [path for _, path, _ in self.requests]

    def add_experiment(self, name: str, lifecycle_stage: str = "active") -> str:
        eid = str(len(self.experiments) + 1)
        self.experiments[eid] = {"name": name, "lifecycle_stage": lifecycle_stage}
        return eid

    def experiment_id(self, name: str) -> str | None:
        return next((eid for eid, e in self.experiments.items() if e["name"] == name), None)

    # --- the server --------------------------------------------------------------------------------------------------------

    async def handle(self, request: httpx.Request) -> httpx.Response:
        raw = request.url.path
        path = raw[len(API):] if raw.startswith(API) else raw
        body: Any = dict(request.url.params) if request.method == "GET" else (json.loads(request.content) if request.content
                                                                               else None)
        self.requests.append((request.method, path, body))
        if self.hook is not None:
            await self.hook(path)
        queue = self.fail.get(path)
        if queue:
            step = queue.pop(0)
            if isinstance(step, BaseException):
                raise step
            if isinstance(step, httpx.Response):
                return step
            return _error(step, "INTERNAL_ERROR" if step >= 500 else "BAD_REQUEST", "injected")
        if not raw.startswith(API) or path not in ROUTES:
            return _error(404, "ENDPOINT_NOT_FOUND", "No API endpoint found")
        if request.method != ROUTES[path]:
            return httpx.Response(405, text="Method Not Allowed")
        if request.method == "POST" and request.headers.get("content-type") != "application/json":
            return _error(400, "INVALID_PARAMETER_VALUE", "Content-Type must be application/json")
        return getattr(self, "_" + path.replace("/", "_").replace("-", "_"))(body)

    def _experiments_get_by_name(self, body: dict[str, str]) -> httpx.Response:
        name = body.get("experiment_name")
        if not name:
            return _error(400, "INVALID_PARAMETER_VALUE", "Missing value for required parameter 'experiment_name'")
        eid = self.experiment_id(name)
        if eid is None:
            return _error(404, "RESOURCE_DOES_NOT_EXIST", f"Could not find experiment with name '{name}'")
        e = self.experiments[eid]
        return httpx.Response(200, json={"experiment": {"experiment_id": eid, "name": name,
                                                        "lifecycle_stage": e["lifecycle_stage"],
                                                        "artifact_location": f"mlflow-artifacts:/{eid}"}})

    def _experiments_create(self, body: dict[str, Any]) -> httpx.Response:
        name = body["name"]
        if self.on_create_experiment is not None:
            self.on_create_experiment(name)
        if self.experiment_id(name) is not None:
            return _error(400, "RESOURCE_ALREADY_EXISTS", f"Experiment '{name}' already exists.")
        return httpx.Response(200, json={"experiment_id": self.add_experiment(name)})

    def _runs_search(self, body: dict[str, Any]) -> httpx.Response:
        match = _FILTER.fullmatch(body.get("filter", ""))
        if match is None or body.get("run_view_type", "ACTIVE_ONLY") != "ACTIVE_ONLY":
            return _error(400, "INVALID_PARAMETER_VALUE", "this fake serves one filter form only")
        key, value = match.groups()
        found = [r.proto() for r in self.runs.values() if r.experiment_id in body["experiment_ids"]
                 and r.lifecycle_stage == "active" and r.tags.get(key) == value][: int(body.get("max_results", 1000))]
        return httpx.Response(200, json={"runs": found} if found else {})

    def _runs_create(self, body: dict[str, Any]) -> httpx.Response:
        run_id = f"{len(self.runs) + 1:032x}"
        run = Run(run_id, body["experiment_id"], body["run_name"], body.get("start_time"))
        run.tags = {t["key"]: t["value"][:MAX_TAG_VAL_LENGTH] for t in body.get("tags", [])}
        run.tags.setdefault("mlflow.runName", body["run_name"])
        self.runs[run_id] = run
        return httpx.Response(200, json={"run": run.proto()})

    def _runs_log_batch(self, body: dict[str, Any]) -> httpx.Response:
        run = self.runs.get(body.get("run_id", ""))
        if run is None:
            return _error(404, "RESOURCE_DOES_NOT_EXIST", "Run not found")
        metrics, params, tags = body.get("metrics", []), body.get("params", []), body.get("tags", [])
        for name, items, limit in (("metrics", metrics, MAX_METRICS_PER_BATCH), ("params", params, MAX_PARAMS_TAGS_PER_BATCH),
                                   ("tags", tags, MAX_PARAMS_TAGS_PER_BATCH),
                                   ("metrics, params, and tags", metrics + params + tags, MAX_ENTITIES_PER_BATCH)):
            if len(items) > limit:
                return _error(400, "INVALID_PARAMETER_VALUE", f"A batch logging request can contain at most {limit} {name}")
        keys = [p["key"] for p in params]
        if len(keys) != len(set(keys)):
            return _error(400, "INVALID_PARAMETER_VALUE", "Duplicate parameter keys have been submitted")
        for p in params:
            value = p["value"][:MAX_PARAM_VAL_LENGTH]
            if p["key"] in run.params and run.params[p["key"]] != value:
                return _error(400, "INVALID_PARAMETER_VALUE", "Changing param values is not allowed")
        for m in metrics:
            if m.get("timestamp") is None or m.get("value") is None:
                return _error(400, "INVALID_PARAMETER_VALUE", "Missing value for required parameter")
        for p in params:
            run.params[p["key"]] = p["value"][:MAX_PARAM_VAL_LENGTH]
        for t in tags:
            run.tags[t["key"]] = t["value"][:MAX_TAG_VAL_LENGTH]
        for m in metrics:
            run.metrics.add((m["key"], float(m["value"]), int(m["timestamp"]), int(m.get("step", 0))))
        return httpx.Response(200, json={})

    def _runs_update(self, body: dict[str, Any]) -> httpx.Response:
        run = self.runs.get(body.get("run_id", ""))
        if run is None:
            return _error(404, "RESOURCE_DOES_NOT_EXIST", "Run not found")
        if "status" in body:
            run.status = body["status"]
        if "end_time" in body:
            run.end_time = body["end_time"]
        return httpx.Response(200, json={"run_info": run.info()})
