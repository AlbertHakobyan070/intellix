"""The MLflow mirror (docs/contracts/M8.md sections 6.2, 9.6, 11 M8-4, 21.7 and 21.10 item 5; M8-D29, M8-D30).

Contract:
- `enqueue_new(conn)` queues one `core.outbox` row per `experiment_record.v1` artifact sha not yet queued (dedupe
  `mlflow:<sha>`, kind `mlflow.mirror`, L1, consumer `orchestrator`, `run_id` NULL, payload `{sha256, alias}` with the sha's
  first-bound alias), only while `DSA_MLFLOW_URL` is non-blank; it returns how many it queued. Two aliases of one sha give one
  row; setting the URL later queues the whole history.
- `mirror_one(conn, client)` takes one due row `FOR UPDATE SKIP LOCKED` in a transaction, mirrors it and sets it `done`, or
  `failed` with the backoff `backoff_s` (5 s doubling to 1 h), in that transaction. **The row is never `in_flight`**, so the
  reconciler's overdue scan and the replay's outbox read never see it. A process that dies mid-call leaves the row as it was.
  It returns False when no row is due.
- Policy: when the effective policy (`api.policy.effective_policy` over the project, the run and every binder of the sha) is
  not `cloud_ok`, a row is mirrored only when `is_local_url(client.base_url)` (host `mlflow`, `localhost`, `127.0.0.1` or
  `::1`, read identically by `urllib` and `httpx`, no userinfo); otherwise it is `done` with `{"skipped":
  "mlflow_refused_policy"}` and `COUNTERS["mlflow_skipped_policy"]` grows. Checked before the record is read or any call made.
- Mapping (6.2): experiment `dsa/<project>/<cookbook or adhoc>`; run name `<run_id>/<step_id>#<attempt>`; run, revision,
  step, attempt, image and cookbook from `core.artifacts`, `core.step_attempts` and the plan revision, never the record
  (M8-D30); params are `params` as canonical text (`param_text`) plus `seed`; metrics are `metrics` at step 0 and `fold.<key>`
  at step i, timestamped at the artifact's `created_at` (a `metrics` key `fold.<k>` beside a `fold_metrics` key `<k>` fails the
  row `record_metric_conflict` before any call); start and end are the attempt's; status `FINISHED`. Every value is a
  function of the database and the record bytes, so a replay after a crash re-logs identical values (a no-op in MLflow).
- REST (21.10 item 5, MLflow 3.18.0): get-by-name; create only on 404 `RESOURCE_DOES_NOT_EXIST` (any other 404, such as a
  wrong base URL's `ENDPOINT_NOT_FOUND`, is an error); a create answering 400 `RESOURCE_ALREADY_EXISTS` is followed by one
  more get-by-name; an experiment that is not `active` fails the row with the named degradation `mlflow_experiment_deleted`
  (its counter grows) and nothing is created or logged; search `tags."dsa.record_sha256" = '<sha>'`; a found `FINISHED` run
  settles `done` with no write; else the found run, or a new one created with every tag, gets every log-batch and then
  update `FINISHED`.
- Batches: `batches` splits by `MAX_METRICS_PER_BATCH` 1000, `MAX_PARAMS_TAGS_PER_BATCH` 100 (params and tags apart) and
  `MAX_ENTITIES_PER_BATCH` 1000, MLflow 3.18.0's mlflow/utils/validation.py:67-71; a param value over
  `MAX_PARAM_VAL_LENGTH` 6000 or a tag value over `MAX_TAG_VAL_LENGTH` 8000 characters (validation.py:72-73) is refused
  before anything is sent, because the server would cut it silently.
- `MlflowRest` is `httpx` with `trust_env=False`, `follow_redirects=False` and a 10 s timeout per request; it refuses a URL
  that is not plain `http(s)://host[:port][/path]`. A non-2xx answer is `MlflowError`, whose code holds the status and the
  server's `error_code` only, never its message.
- `run_mirror(pool)` runs a pass (queue, then mirror every due row) every `POLL_S` s until cancelled; it never returns by
  itself (section 2.8): with a blank URL it waits forever, and so with a URL `MlflowRest` refuses (counter
  `mlflow_url_invalid` set to 1, one error log naming no URL). Failures are counted in `COUNTERS` (the orchestrator's heartbeat,
  obs/tasks.py) and logged by code; no URL, value or message is logged.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from ds_agents.api.policy import effective_policy
from ds_agents.artifacts.cas import LocalCas
from ds_agents.config import paths
from ds_agents.plan.canonical import jcs
from ds_agents.services.experiment_record import ExperimentRecord, ParamValue

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

__all__ = ["COUNTERS", "MirrorError", "MlflowError", "MlflowRest", "backoff_s", "batches", "enqueue_new", "is_local_url",
           "mirror_one", "param_text", "run_mirror"]

log = logging.getLogger(__name__)

MAX_PARAMS_TAGS_PER_BATCH = 100       # mlflow/utils/validation.py:67 (3.18.0); params and tags each
MAX_METRICS_PER_BATCH = 1000          # :68
MAX_ENTITIES_PER_BATCH = 1000         # :70; metrics + params + tags
MAX_PARAM_VAL_LENGTH = 6000           # :72; longer is truncated silently by default
MAX_TAG_VAL_LENGTH = 8000             # :73
BACKOFF_S, BACKOFF_MAX_S = 5, 3600    # section 9.6
POLL_S: float = 5
TIMEOUT_S = 10.0
LOCAL_HOSTS = frozenset({"mlflow", "localhost", "127.0.0.1", "::1"})
API = "/api/2.0/mlflow/"
COUNTERS: dict[str, int] = {"mlflow_mirrored": 0, "mlflow_skipped_policy": 0, "mlflow_failures": 0,
                            "mlflow_experiment_deleted": 0, "mlflow_pass_failures": 0, "mlflow_url_invalid": 0}

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_ERROR_CODE = re.compile(r"[A-Z][A-Z_]{0,63}")
_ENQUEUE = ("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, run_id, payload) "
            "SELECT DISTINCT ON (a.sha256) 'mlflow:' || a.sha256, 'mlflow.mirror', 'L1', 'orchestrator', NULL, "
            "jsonb_build_object('sha256', a.sha256, 'alias', a.alias) FROM core.artifacts a "
            "WHERE a.contract = 'experiment_record.v1' "
            "AND NOT EXISTS (SELECT 1 FROM core.outbox o WHERE o.dedupe_key = 'mlflow:' || a.sha256) "
            "ORDER BY a.sha256, a.created_at, a.alias ON CONFLICT (dedupe_key) DO NOTHING")
_DUE = ("SELECT id, payload, attempts FROM core.outbox WHERE consumer = 'orchestrator' AND kind = 'mlflow.mirror' "
        "AND status IN ('pending', 'failed') AND next_attempt_at <= now() ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED")
_DONE = "UPDATE core.outbox SET status = 'done', result = %s, done_at = now(), lease_until = NULL WHERE id = %s"
_FAILED = ("UPDATE core.outbox SET status = 'failed', attempts = %s, result = %s, lease_until = NULL, "
           "next_attempt_at = now() + make_interval(secs => %s::float8) WHERE id = %s")
_FACTS = ("SELECT a.project_id, a.run_id, a.revision, a.attempt, split_part(a.alias, '/', 5), a.lineage, a.created_at, "
          "s.started_at, s.finished_at, p.ir FROM core.artifacts a "
          "LEFT JOIN core.step_attempts s ON s.run_id = a.run_id AND s.revision = a.revision "
          "AND s.step_id = split_part(a.alias, '/', 5) AND s.attempt = a.attempt "
          "LEFT JOIN core.plan_revisions p ON p.run_id = a.run_id AND p.revision = a.revision "
          "WHERE a.sha256 = %s AND a.contract = 'experiment_record.v1' ORDER BY a.alias = %s DESC, a.created_at, a.alias "
          "LIMIT 1")


class MirrorError(RuntimeError):
    """A row that cannot be mirrored now; `code` is what the row's `result` records (never a value or a message)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class MlflowError(RuntimeError):
    """A non-2xx answer: `code` is `mlflow_http_<status>[:<error_code>]`; the server's message is never kept."""

    def __init__(self, status: int, error_code: str = ""):
        self.status = status
        self.error_code = error_code if _ERROR_CODE.fullmatch(error_code) else ""
        self.code = f"mlflow_http_{status}" + (f":{self.error_code}" if self.error_code else "")
        super().__init__(self.code)


# --- pure ---------------------------------------------------------------------------------------------------------------------


def _check_url(url: str) -> str:
    """The URL when it is plain `http(s)://host[:port][/path]` and `urllib` and `httpx` read the same host; else ValueError."""
    if not isinstance(url, str) or any(c <= " " or c in "\\\x7f?#" for c in url):
        raise ValueError("the MLflow URL holds a space, a control character, a backslash, a query or a fragment")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        raise ValueError("the MLflow URL is not http(s)://host[:port][/path]")
    parts.port                                                   # noqa: B018 - raises ValueError for a bad port
    try:
        host = httpx.URL(url).host
    except httpx.InvalidURL:                                     # an Exception, not a ValueError (fullwidth, zero-width)
        raise ValueError("the MLflow URL's host is not a valid hostname") from None
    if host != parts.hostname:
        raise ValueError("the MLflow URL's host reads differently to urllib and httpx")
    return url


def is_local_url(url: str) -> bool:
    """True when the URL is valid for `MlflowRest` and its host is `mlflow`, `localhost`, `127.0.0.1` or `::1`."""
    try:
        _check_url(url)
    except ValueError:
        return False
    return urlsplit(url).hostname in LOCAL_HOSTS


def backoff_s(attempts: int) -> float:
    return min(BACKOFF_S * 2 ** (attempts - 1), BACKOFF_MAX_S)


def param_text(value: ParamValue) -> str:
    """A param as MLflow stores it: a string as it is, anything else as its RFC 8785 text (`true`, `6`, `0.1`)."""
    return value if isinstance(value, str) else jcs(value).decode("ascii")


def batches(metrics: Sequence[dict[str, Any]], params: Sequence[dict[str, str]],
            tags: Sequence[dict[str, str]]) -> list[dict[str, list[Any]]]:
    """log-batch bodies (less `run_id`) within MLflow's limits, every entity once and in order; MirrorError
    `mlflow_value_too_long` for a value the server would truncate."""
    if any(len(p["value"]) > MAX_PARAM_VAL_LENGTH for p in params) or any(len(t["value"]) > MAX_TAG_VAL_LENGTH for t in tags):
        raise MirrorError("mlflow_value_too_long")
    out: list[dict[str, list[Any]]] = []
    m = p = t = 0
    while m < len(metrics) or p < len(params) or t < len(tags):
        bp, bt = list(params[p:p + MAX_PARAMS_TAGS_PER_BATCH]), list(tags[t:t + MAX_PARAMS_TAGS_PER_BATCH])
        bm = list(metrics[m:m + min(MAX_METRICS_PER_BATCH, MAX_ENTITIES_PER_BATCH - len(bp) - len(bt))])
        out.append({"metrics": bm, "params": bp, "tags": bt})
        m, p, t = m + len(bm), p + len(bp), t + len(bt)
    return out


def _ms(t: datetime | None) -> int | None:
    return None if t is None else (t - _EPOCH) // timedelta(milliseconds=1)


def _cookbook(ir: Any, step_id: str) -> str:
    for step in (ir.get("steps") if isinstance(ir, dict) else None) or ():
        if isinstance(step, dict) and step.get("id") == step_id:
            origin = step.get("origin")
            if isinstance(origin, dict) and isinstance(origin.get("cookbook"), str):
                return origin["cookbook"]
    return "adhoc"


# --- the client ---------------------------------------------------------------------------------------------------------------


def _field(data: Any, key: str, kind: type) -> Any:
    value = data.get(key) if isinstance(data, dict) else None
    if not isinstance(value, kind) or (kind is str and not value):
        raise MirrorError("mlflow_bad_response")
    return value


class MlflowRest:
    """The six REST calls of M8 21.7 on one `httpx.AsyncClient`; `aclose()` releases it."""

    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = _check_url(base_url)
        self._http = httpx.AsyncClient(base_url=base_url, transport=transport, trust_env=False, follow_redirects=False,
                                       timeout=TIMEOUT_S)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _call(self, method: str, path: str, *, query: dict[str, str] | None = None,
                    body: dict[str, Any] | None = None) -> dict[str, Any]:
        response = await self._http.request(method, API + path, params=query, json=body)
        try:
            data = response.json()
        except ValueError:
            data = None
        if not response.is_success:
            code = data.get("error_code") if isinstance(data, dict) else None
            raise MlflowError(response.status_code, code if isinstance(code, str) else "")
        if not isinstance(data, dict):
            raise MirrorError("mlflow_bad_response")
        return data

    async def get_experiment_by_name(self, name: str) -> dict[str, Any] | None:
        """The experiment, deleted ones included; None only on 404 `RESOURCE_DOES_NOT_EXIST`."""
        try:
            data = await self._call("GET", "experiments/get-by-name", query={"experiment_name": name})
        except MlflowError as error:
            if error.status == 404 and error.error_code == "RESOURCE_DOES_NOT_EXIST":
                return None
            raise
        return _field(data, "experiment", dict)

    async def create_experiment(self, name: str) -> str | None:
        """The new experiment's id; None on 400 `RESOURCE_ALREADY_EXISTS` (another writer was first)."""
        try:
            data = await self._call("POST", "experiments/create", body={"name": name})
        except MlflowError as error:
            if error.status == 400 and error.error_code == "RESOURCE_ALREADY_EXISTS":
                return None
            raise
        return _field(data, "experiment_id", str)

    async def search_runs(self, experiment_id: str, record_sha256: str) -> list[dict[str, Any]]:
        data = await self._call("POST", "runs/search", body={
            "experiment_ids": [experiment_id], "filter": f"tags.\"dsa.record_sha256\" = '{record_sha256}'",
            "run_view_type": "ACTIVE_ONLY", "max_results": 1000})
        runs = data.get("runs", [])
        if not isinstance(runs, list):
            raise MirrorError("mlflow_bad_response")
        return [_field(r, "info", dict) for r in runs]

    async def create_run(self, experiment_id: str, run_name: str, start_time: int | None, tags: list[dict[str, str]]) -> str:
        body: dict[str, Any] = {"experiment_id": experiment_id, "run_name": run_name, "tags": tags}
        if start_time is not None:
            body["start_time"] = start_time
        data = await self._call("POST", "runs/create", body=body)
        return _field(_field(_field(data, "run", dict), "info", dict), "run_id", str)

    async def log_batch(self, run_id: str, *, metrics: list[Any], params: list[Any], tags: list[Any]) -> None:
        await self._call("POST", "runs/log-batch", body={"run_id": run_id, "metrics": metrics, "params": params, "tags": tags})

    async def update_run(self, run_id: str, end_time: int | None) -> None:
        body: dict[str, Any] = {"run_id": run_id, "status": "FINISHED"}
        if end_time is not None:
            body["end_time"] = end_time
        await self._call("POST", "runs/update", body=body)


# --- the mirror ---------------------------------------------------------------------------------------------------------------


async def enqueue_new(conn: AsyncConnection) -> int:
    """Outbox rows for records not yet queued; returns how many (0, writing nothing, while `DSA_MLFLOW_URL` is blank)."""
    if not os.environ.get("DSA_MLFLOW_URL", "").strip():
        return 0
    async with conn.transaction():
        cur = await conn.execute(_ENQUEUE)
    return cur.rowcount


async def _experiment(client: MlflowRest, name: str) -> str:
    found = await client.get_experiment_by_name(name)
    if found is None:
        created = await client.create_experiment(name)
        if created is not None:
            return created
        found = await client.get_experiment_by_name(name)
        if found is None:
            raise MirrorError("mlflow_experiment_missing")
    if found.get("lifecycle_stage") != "active":
        COUNTERS["mlflow_experiment_deleted"] += 1
        raise MirrorError("mlflow_experiment_deleted")
    return _field(found, "experiment_id", str)


async def _mirror(conn: AsyncConnection, client: MlflowRest, payload: dict[str, Any]) -> dict[str, Any]:
    sha = payload["sha256"]
    row = await (await conn.execute(_FACTS, (sha, payload["alias"]))).fetchone()
    if row is None:
        raise MirrorError("artifact_not_bound")
    project, run_id, revision, attempt, step_id, lineage, created_at, started_at, finished_at, ir = row
    if await effective_policy(conn, project_id=project, run_id=run_id, sha256=sha) != "cloud_ok" \
            and not is_local_url(client.base_url):
        COUNTERS["mlflow_skipped_policy"] += 1
        return {"skipped": "mlflow_refused_policy"}
    try:
        record = ExperimentRecord.model_validate_json(await LocalCas(paths().cas).get_bytes(sha))
    except ValidationError:
        raise MirrorError("record_invalid") from None            # the error would quote the record
    cookbook = _cookbook(ir, step_id)
    image = lineage.get("image") if isinstance(lineage, dict) and isinstance(lineage.get("image"), str) else None
    tag_map: dict[str, str | None] = {
        "dsa.record_sha256": sha, "dsa.run_id": run_id, "dsa.revision": str(revision), "dsa.step_id": step_id,
        "dsa.attempt": str(attempt), "dsa.cookbook": cookbook, "dsa.task": record.task, "dsa.image": image,
        "dsa.model_alias": record.model, "dsa.split_spec_alias": record.split_spec}
    data_tags = {f"dsa.data.{d.name}.{d.role}": d.sha256 for d in record.data}
    if len(data_tags) != len(record.data):
        raise MirrorError("record_duplicate_data")               # two digests of one (name, role) would overwrite a tag
    tags = [{"key": k, "value": v} for k, v in (tag_map | data_tags).items() if v is not None]
    params = {k: param_text(v) for k, v in record.params.items()}
    if record.seed is not None and params.setdefault("seed", str(record.seed)) != str(record.seed):
        raise MirrorError("record_seed_conflict")
    ts = _ms(created_at)
    if any(f"fold.{k}" in record.metrics for k in record.fold_metrics):
        raise MirrorError("record_metric_conflict")              # MLflow would keep both and show the larger as the summary
    metrics = [{"key": k, "value": v, "timestamp": ts, "step": 0} for k, v in record.metrics.items()]
    metrics += [{"key": f"fold.{k}", "value": v, "timestamp": ts, "step": i}
                for k, values in record.fold_metrics.items() for i, v in enumerate(values)]
    plan = batches(metrics, [{"key": k, "value": v} for k, v in params.items()], tags)    # refuses before any call

    experiment_id = await _experiment(client, f"dsa/{project}/{cookbook}")
    runs = await client.search_runs(experiment_id, sha)
    for info in runs:
        if info.get("status") == "FINISHED":
            return {"mlflow_run_id": _field(info, "run_id", str), "found_finished": True}
    if runs:
        mlflow_run = _field(runs[0], "run_id", str)
    else:
        mlflow_run = await client.create_run(experiment_id, f"{run_id}/{step_id}#{attempt}", _ms(started_at), tags)
    for body in plan:
        await client.log_batch(mlflow_run, **body)
    await client.update_run(mlflow_run, _ms(finished_at))
    COUNTERS["mlflow_mirrored"] += 1
    return {"mlflow_run_id": mlflow_run}


async def mirror_one(conn: AsyncConnection, client: MlflowRest) -> bool:
    """Takes one due row, mirrors it, settles it (`done`, or `failed` with backoff) in one transaction; False if none is due."""
    async with conn.transaction():
        row = await (await conn.execute(_DUE)).fetchone()
        if row is None:
            return False
        row_id, payload, attempts = row
        try:
            async with conn.transaction():                       # a database error is undone to here, so the row settles
                result = await _mirror(conn, client, payload)
        except Exception as error:
            code = error.code if isinstance(error, MirrorError | MlflowError) else type(error).__name__
            COUNTERS["mlflow_failures"] += 1
            log.warning("mlflow: outbox row %d failed (attempt %d): %s", row_id, attempts + 1, code)
            await conn.execute(_FAILED, (attempts + 1, Jsonb({"error": code}), backoff_s(attempts + 1), row_id))
            return True
        await conn.execute(_DONE, (Jsonb(result), row_id))
    return True


async def run_mirror(pool: AsyncConnectionPool) -> None:
    """Queue and mirror every `POLL_S` s until cancelled; with a blank `DSA_MLFLOW_URL`, wait forever."""
    url = os.environ.get("DSA_MLFLOW_URL", "").strip()
    if not url:
        await asyncio.Event().wait()
    try:
        client = MlflowRest(url)
    except ValueError:
        COUNTERS["mlflow_url_invalid"] = 1
        log.error("mlflow: DSA_MLFLOW_URL is not a plain http(s) URL; the mirror is off")
        await asyncio.Event().wait()
    try:
        while True:
            try:
                async with pool.connection() as conn:
                    await enqueue_new(conn)
                    while await mirror_one(conn, client):
                        pass
            except Exception as error:
                COUNTERS["mlflow_pass_failures"] += 1
                log.error("mlflow: the mirror pass failed: %s", type(error).__name__)
            await asyncio.sleep(POLL_S)
    finally:
        await client.aclose()
