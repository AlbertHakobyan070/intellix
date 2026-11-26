"""The MLflow mirror (docs/contracts/M8.md sections 6.2, 11 M8-4, 21.7 and 21.10 item 5; M8-D29, M8-D30).

Hermetic: the fake MLflow is `httpx.MockTransport` (tests/services/fake_mlflow.py), SQL runs on the `pg` fixture (a throwaway
PostgreSQL cloned from the migrated template), the CAS is a temporary directory. No network, no MLflow server.
Part 1 is pure (the URL rule, the batching, the backoff, the client); part 2 drives `enqueue_new` and `mirror_one` on pg;
part 3 checks that no kernel can call MLflow."""
import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from ds_agents.artifacts.cas import LocalCas
from ds_agents.db.pool import connect
from ds_agents.engine import journal, substrate_reconciler
from ds_agents.services import mlflow_mirror as mm
from tests.services.fake_mlflow import Crash, FakeMlflow

ROOT = Path(__file__).resolve().parents[2]
LOCAL = "http://mlflow:5000"
REMOTE = "https://mlflow.example.com"
STEP = "ml.train"
COOKBOOK = "ml.tabular_classification"
IMAGE = "sha256:" + "c" * 64
STARTED, FINISHED = datetime(2026, 11, 20, 10, 0, tzinfo=UTC), datetime(2026, 11, 20, 10, 5, tzinfo=UTC)
CREATED = datetime(2026, 11, 20, 10, 4, 30, 250000, tzinfo=UTC)
ODD_HOSTS = ["http://\uff4c\uff4f\uff43\uff41\uff4c\uff48\uff4f\uff53\uff54:5000",  # fullwidth: httpx.InvalidURL
             "http://loca\u200blhost:5000"]                                         # zero-width space: the same


def ms(t: datetime) -> int:
    return (t - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)


def rid(n: int) -> str:
    return f"run_{n:026d}"


def record(**over) -> dict:
    return {"schema_v": 1, "task": "classification", "params": {"max_depth": 6, "lr": 0.1, "objective": "binary", "bag": True},
            "metrics": {"auc": 0.91, "logloss": 0.31}, "fold_metrics": {"auc": [0.9, 0.92, 0.91]},
            "data": [{"name": "train_table", "role": "train", "sha256": "d" * 64},
                     {"name": "test_table", "role": "test", "sha256": "e" * 64}],
            "model": f"art://demo/{rid(1)}/{STEP}/model", "split_spec": None, "seed": 7} | over


# --- 1. pure ------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("url", ["http://mlflow:5000", "http://localhost:5000", "http://127.0.0.1:5000", "http://[::1]:5000",
                                 "http://MLFLOW:5000/", "https://localhost"])
def test_a_local_url(url):
    assert mm.is_local_url(url)


@pytest.mark.parametrize("url", [REMOTE, "http://mlflow.example.com:5000", "http://mlflow:5000@evil.example",
                                 "http://evil.example\\@mlflow:5000", "http://evil.example#@mlflow", "http://user@mlflow:5000",
                                 "http://127.0.0.1.nip.io:5000", "http://2130706433:5000", "http://[::ffff:127.0.0.1]:5000",
                                 "http://mlflow:5000\\", "http://local host:5000", "file:///srv/mlflow", "mlflow:5000",
                                 ""] + ODD_HOSTS)
def test_a_non_local_or_tricky_url_is_never_local(url):
    assert not mm.is_local_url(url)


@pytest.mark.parametrize("url", ["ftp://mlflow:21", "http://", "http://mlflow:5000?x=1", "http://mlflow:5000#f",
                                 "http://u:p@mlflow:5000", "http://mlflow:5000\\x", "http://ml flow:5000",
                                 "mlflow:5000"] + ODD_HOSTS)
def test_the_client_refuses_a_url_it_could_read_differently(url):
    with pytest.raises(ValueError):
        mm.MlflowRest(url)


def test_the_limits_are_mlflow_3_18s_and_cited():
    assert (mm.MAX_METRICS_PER_BATCH, mm.MAX_PARAMS_TAGS_PER_BATCH, mm.MAX_ENTITIES_PER_BATCH) == (1000, 100, 1000)
    assert (mm.MAX_PARAM_VAL_LENGTH, mm.MAX_TAG_VAL_LENGTH) == (6000, 8000)
    assert "mlflow/utils/validation.py:67-71" in mm.__doc__


def test_the_backoff_doubles_from_5_s_to_1_h():
    assert [mm.backoff_s(n) for n in range(1, 13)] == [5, 10, 20, 40, 80, 160, 320, 640, 1280, 2560, 3600, 3600]


def entities(n: int, prefix: str, value: str = "v") -> list[dict]:
    return [{"key": f"{prefix}{i}", "value": value} for i in range(n)]


def metrics(n: int) -> list[dict]:
    return [{"key": f"m{i}", "value": 0.5, "timestamp": 1, "step": 0} for i in range(n)]


@pytest.mark.parametrize(("n_metrics", "n_params", "n_tags"), [(0, 0, 0), (1, 0, 0), (1100, 101, 150), (1000, 100, 100),
                                                               (999, 1, 0), (0, 250, 0), (5, 0, 301)])
def test_batches_respect_every_limit_and_keep_every_entity_once(n_metrics, n_params, n_tags):
    m, p, t = metrics(n_metrics), entities(n_params, "p"), entities(n_tags, "t")
    out = mm.batches(m, p, t)
    for b in out:
        assert len(b["metrics"]) <= 1000 and len(b["params"]) <= 100 and len(b["tags"]) <= 100
        assert len(b["metrics"]) + len(b["params"]) + len(b["tags"]) <= 1000
        assert b["metrics"] or b["params"] or b["tags"]
    assert [x for b in out for x in b["metrics"]] == m
    assert [x for b in out for x in b["params"]] == p
    assert [x for b in out for x in b["tags"]] == t


def test_a_value_the_server_would_truncate_is_refused_before_sending():
    mm.batches([], entities(1, "p", "x" * 6000), entities(1, "t", "x" * 8000))
    with pytest.raises(mm.MirrorError, match="mlflow_value_too_long"):
        mm.batches([], entities(1, "p", "x" * 6001), [])
    with pytest.raises(mm.MirrorError, match="mlflow_value_too_long"):
        mm.batches([], [], entities(1, "t", "x" * 8001))


def test_param_text_is_canonical():
    assert [mm.param_text(v) for v in ("binary", 6, 0.1, True, False, 1e21, 2.0)] == \
        ["binary", "6", "0.1", "true", "false", "1e+21", "2"]


async def test_the_client_never_trusts_the_environment_and_follows_no_redirect(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:1")
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://elsewhere.example/api/2.0/mlflow/experiments/get-by-name"})

    client = mm.MlflowRest(LOCAL, transport=httpx.MockTransport(handler))
    try:
        assert client.base_url == LOCAL
        assert client._http.trust_env is False and client._http.follow_redirects is False
        assert client._http.timeout == httpx.Timeout(10.0)
        with pytest.raises(mm.MlflowError) as caught:
            await client.get_experiment_by_name("dsa/demo/adhoc")
        assert caught.value.code == "mlflow_http_302"
        assert seen == ["http://mlflow:5000/api/2.0/mlflow/experiments/get-by-name?experiment_name=dsa%2Fdemo%2Fadhoc"]
    finally:
        await client.aclose()


async def test_only_a_404_resource_does_not_exist_is_not_found():
    fake = FakeMlflow()
    client = mm.MlflowRest(LOCAL, transport=fake.transport)
    try:
        assert await client.get_experiment_by_name("dsa/demo/adhoc") is None
        fake.fail["experiments/get-by-name"] = [httpx.Response(404, json={"error_code": "ENDPOINT_NOT_FOUND", "message": "m"}),
                                                httpx.Response(404, text="<html>Not Found</html>")]
        for code in ("mlflow_http_404:ENDPOINT_NOT_FOUND", "mlflow_http_404"):
            with pytest.raises(mm.MlflowError) as caught:
                await client.get_experiment_by_name("dsa/demo/adhoc")
            assert caught.value.code == code
    finally:
        await client.aclose()


async def test_a_wrong_base_url_answers_endpoint_not_found_and_is_an_error():
    fake = FakeMlflow()
    client = mm.MlflowRest("http://mlflow:5000/wrong", transport=fake.transport)
    try:
        with pytest.raises(mm.MlflowError, match="ENDPOINT_NOT_FOUND"):
            await client.get_experiment_by_name("dsa/demo/adhoc")
    finally:
        await client.aclose()


def test_an_error_message_never_reaches_the_code():
    error = mm.MlflowError(400, "secret row value; DROP TABLE")
    assert error.code == "mlflow_http_400" and "secret" not in str(error)


# --- 2. on pg -----------------------------------------------------------------------------------------------------------------


class Db:
    def __init__(self, admin, conn, cas):
        self.admin, self.conn, self.cas = admin, conn, cas

    async def x(self, query, params=()):
        cur = await self.admin.execute(query, params)
        return await cur.fetchall() if cur.description else None

    async def project(self, project="demo", policy="cloud_ok"):
        await self.x("INSERT INTO core.projects (id, title, data_policy) VALUES (%s, 'Demo', %s)", (project, policy))

    async def run(self, n, project="demo", policy="cloud_ok", cookbook: str | None = COOKBOOK):
        run = rid(n)
        await self.x("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
                     "VALUES (%s, %s, 'T2', 'completed', '{}', 'cli', %s, 'free-proxy')", (run, project, policy))
        step = {"id": STEP, "title": "train", "kind": "analysis"}
        if cookbook is not None:
            step["origin"] = {"cookbook": cookbook, "version": "1.0.0", "step": "train"}
        await self.x("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                     "VALUES (%s, 1, %s, %s, 'initial', 'approved')", (run, "a" * 64, json.dumps({"steps": [step]})))
        await self.x("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, "
                     "resource, started_at, finished_at) VALUES (%s, 1, %s, 2, %s, 'succeeded', %s, 'batch', %s, %s)",
                     (run, STEP, "b" * 64, f"{run}:1:{STEP}:2", STARTED, FINISHED))
        return run

    async def artifact(self, run, doc=None, *, name="experiment", project="demo", raw: bytes | None = None,
                       created=CREATED, lineage=None) -> str:
        data = raw if raw is not None else json.dumps(doc or record(), sort_keys=True).encode()
        sha = await self.cas.put_bytes(data)
        alias = f"art://{project}/{run}/{STEP}/{name}"
        await self.x("INSERT INTO core.artifacts (alias, sha256, project_id, run_id, revision, attempt, kind, media_type, "
                     "size_bytes, storage, location, contract, lineage, created_at) VALUES (%s, %s, %s, %s, 1, 2, "
                     "'result.json', 'application/json', %s, 'cas', %s, 'experiment_record.v1', %s, %s)",
                     (alias, sha, project, run, len(data), f"sha256/{sha[:2]}/{sha[2:4]}/{sha}",
                      json.dumps(lineage if lineage is not None else {"image": IMAGE, "seed": 7, "cells": ["k"]}), created))
        return sha

    async def rows(self):
        return await self.x("SELECT dedupe_key, kind, side_effect, consumer, run_id, payload, status, attempts, result "
                            "FROM core.outbox WHERE kind = 'mlflow.mirror' ORDER BY id")

    async def due_now(self):
        await self.x("UPDATE core.outbox SET next_attempt_at = now() WHERE kind = 'mlflow.mirror'")


@pytest.fixture(autouse=True)
def counters():
    saved = dict(mm.COUNTERS)
    mm.COUNTERS.update(dict.fromkeys(mm.COUNTERS, 0))
    yield mm.COUNTERS
    mm.COUNTERS.clear()
    mm.COUNTERS.update(saved)


@pytest.fixture
async def db(pg_dsn, tmp_path, monkeypatch):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    monkeypatch.setenv("DSA_MLFLOW_URL", LOCAL)
    admin = await connect(pg_dsn, autocommit=True)
    conn = await connect(pg_dsn)
    d = Db(admin, conn, LocalCas(tmp_path / "home" / "cas"))
    await d.project()
    yield d
    await conn.close()
    await admin.close()


@pytest.fixture
def fake():
    return FakeMlflow()


async def drain(db, fake, url=LOCAL):
    client = mm.MlflowRest(url, transport=fake.transport)
    try:
        await mm.enqueue_new(db.conn)
        n = 0
        while await mm.mirror_one(db.conn, client):
            n += 1
        return n
    finally:
        await client.aclose()


def expected_tags(run, sha, *, cookbook=COOKBOOK, model=None) -> dict:
    return {"dsa.record_sha256": sha, "dsa.run_id": run, "dsa.revision": "1", "dsa.step_id": STEP, "dsa.attempt": "2",
            "dsa.cookbook": cookbook, "dsa.task": "classification", "dsa.image": IMAGE,
            "dsa.model_alias": model or f"art://demo/{rid(1)}/{STEP}/model",
            "dsa.data.train_table.train": "d" * 64, "dsa.data.test_table.test": "e" * 64}


async def test_the_mapping_field_for_field(db, fake):
    run = await db.run(1)
    sha = await db.artifact(run)
    assert await drain(db, fake) == 1
    assert fake.paths() == ["experiments/get-by-name", "experiments/create", "runs/search", "runs/create", "runs/log-batch",
                            "runs/update"]
    assert fake.requests[0][2] == {"experiment_name": f"dsa/demo/{COOKBOOK}"}
    (eid, exp), = fake.experiments.items()
    assert exp == {"name": f"dsa/demo/{COOKBOOK}", "lifecycle_stage": "active"}
    (mlrun,) = fake.runs.values()
    assert mlrun.experiment_id == eid and mlrun.run_name == f"{run}/{STEP}#2"
    assert (mlrun.start_time, mlrun.end_time, mlrun.status) == (ms(STARTED), ms(FINISHED), "FINISHED")
    assert mlrun.tags == expected_tags(run, sha) | {"mlflow.runName": f"{run}/{STEP}#2"}
    assert mlrun.params == {"max_depth": "6", "lr": "0.1", "objective": "binary", "bag": "true", "seed": "7"}
    ts = ms(CREATED)
    assert mlrun.metrics == {("auc", 0.91, ts, 0), ("logloss", 0.31, ts, 0),
                             ("fold.auc", 0.9, ts, 0), ("fold.auc", 0.92, ts, 1), ("fold.auc", 0.91, ts, 2)}
    search = next(body for _, path, body in fake.requests if path == "runs/search")
    assert search == {"experiment_ids": [eid], "filter": f"tags.\"dsa.record_sha256\" = '{sha}'",
                      "run_view_type": "ACTIVE_ONLY", "max_results": 1000}
    create = next(body for _, path, body in fake.requests if path == "runs/create")
    assert {t["key"]: t["value"] for t in create["tags"]} == expected_tags(run, sha)      # every tag at the create
    update = next(body for _, path, body in fake.requests if path == "runs/update")
    assert update == {"run_id": mlrun.run_id, "status": "FINISHED", "end_time": ms(FINISHED)}
    ((key, kind, effect, consumer, run_id, payload, status, attempts, result),) = await db.rows()
    assert (key, kind, effect, consumer, run_id, status) == (f"mlflow:{sha}", "mlflow.mirror", "L1", "orchestrator", None, "done")
    assert payload == {"sha256": sha, "alias": f"art://demo/{run}/{STEP}/experiment"}
    assert result == {"mlflow_run_id": mlrun.run_id}


async def test_an_adhoc_step_and_absent_optional_fields(db, fake):
    run = await db.run(1, cookbook=None)
    sha = await db.artifact(run, record(model=None, seed=None, fold_metrics={}), lineage={"cells": ["k"]})
    await drain(db, fake)
    (exp,) = fake.experiments.values()
    assert exp["name"] == "dsa/demo/adhoc"
    (mlrun,) = fake.runs.values()
    tags = expected_tags(run, sha, cookbook="adhoc")
    del tags["dsa.model_alias"], tags["dsa.image"]
    assert mlrun.tags == tags | {"mlflow.runName": f"{run}/{STEP}#2"}
    assert "seed" not in mlrun.params and {m[0] for m in mlrun.metrics} == {"auc", "logloss"}


async def test_lineage_comes_from_core_artifacts_never_the_record(db, fake):
    run = await db.run(1)
    other = f"art://demo/{rid(9)}/ml.other/model"
    sha = await db.artifact(run, record(model=other))
    await db.artifact(run, name="forged", raw=json.dumps(record() | {"run_id": rid(9), "step_id": "x.y"}).encode())
    await drain(db, fake)
    (mlrun,) = fake.runs.values()
    assert mlrun.tags == expected_tags(run, sha, model=other) | {"mlflow.runName": f"{run}/{STEP}#2"}
    forged = [r for r in await db.rows() if r[8] != {"mlflow_run_id": mlrun.run_id}]
    assert [(r[6], r[8]) for r in forged] == [("failed", {"error": "record_invalid"})]


async def test_two_aliases_of_one_sha_and_two_enqueues_give_one_row_and_one_run(db, fake):
    run = await db.run(1)
    sha = await db.artifact(run)
    await db.artifact(run, name="experiment_memo", created=CREATED + timedelta(minutes=5))
    assert await mm.enqueue_new(db.conn) == 1
    assert await mm.enqueue_new(db.conn) == 0
    await db.conn.commit()
    assert await drain(db, fake) == 1
    assert await drain(db, fake) == 0
    assert len(await db.rows()) == 1 and len(fake.runs) == 1
    (mlrun,) = fake.runs.values()
    assert mlrun.status == "FINISHED" and mlrun.tags["dsa.record_sha256"] == sha


async def test_a_crash_between_create_and_update_gives_one_finished_run_with_every_tag(db, fake):
    run = await db.run(1)
    sha = await db.artifact(run)
    fake.fail["runs/update"] = [Crash()]
    with pytest.raises(Crash):
        await drain(db, fake)
    await db.conn.rollback()
    assert [r[6] for r in await db.rows()] == ["pending"]          # the transaction died with the process
    (mlrun,) = fake.runs.values()
    assert mlrun.status == "RUNNING"
    fake.requests.clear()
    assert await drain(db, fake) == 1
    assert len(fake.runs) == 1 and mlrun.status == "FINISHED"
    assert "runs/create" not in fake.paths() and "runs/log-batch" in fake.paths()    # found by the search, re-logged as a no-op
    assert mlrun.tags == expected_tags(run, sha) | {"mlflow.runName": f"{run}/{STEP}#2"}
    assert [r[6] for r in await db.rows()] == ["done"]


async def test_a_found_finished_run_writes_nothing(db, fake):
    run = await db.run(1)
    await db.artifact(run)
    await drain(db, fake)
    await db.x("UPDATE core.outbox SET status = 'pending' WHERE kind = 'mlflow.mirror'")
    fake.requests.clear()
    assert await drain(db, fake) == 1
    assert fake.paths() == ["experiments/get-by-name", "runs/search"]
    (mlrun,) = fake.runs.values()
    assert [r[8] for r in await db.rows()] == [{"mlflow_run_id": mlrun.run_id, "found_finished": True}]


async def test_a_metric_named_like_a_fold_metric_is_refused_before_sending(db, fake):
    run = await db.run(1)
    await db.artifact(run, record(metrics={"fold.auc": 0.5, "auc": 0.9}, fold_metrics={"auc": [0.9, 0.92]}))
    await drain(db, fake)
    assert [(r[6], r[8]) for r in await db.rows()] == [("failed", {"error": "record_metric_conflict"})] and not fake.requests


async def test_a_record_at_every_cap_never_exceeds_a_limit(db, fake):
    run = await db.run(1)
    doc = record(params={f"p{i}": i for i in range(100)}, metrics={f"m{i}": i / 100 for i in range(100)},
                 fold_metrics={f"f{k}": [j / 50 for j in range(50)] for k in range(20)},
                 data=[{"name": f"t{i}", "role": "input", "sha256": f"{i:064x}"} for i in range(150)])
    await db.artifact(run, doc)
    await drain(db, fake)
    for _, path, body in fake.requests:
        if path == "runs/log-batch":
            m, p, t = len(body["metrics"]), len(body["params"]), len(body["tags"])
            assert m <= 1000 and p <= 100 and t <= 100 and m + p + t <= 1000
    (mlrun,) = fake.runs.values()
    assert mlrun.status == "FINISHED" and len(mlrun.params) == 101 and len(mlrun.metrics) == 1100
    assert sum(k.startswith("dsa.data.") for k in mlrun.tags) == 150


async def test_policy_local_only_and_redacted_to_a_non_local_url_are_refused(db, fake, counters):
    for n, policy in ((1, "local_only"), (2, "redacted"), (3, "cloud_ok")):
        await db.artifact(await db.run(n, policy=policy), record(seed=n))
    await drain(db, fake, url=REMOTE)
    results = [r[8] for r in await db.rows()]
    assert results[:2] == [{"skipped": "mlflow_refused_policy"}] * 2 and "mlflow_run_id" in results[2]
    assert [r[6] for r in await db.rows()] == ["done"] * 3
    assert counters["mlflow_skipped_policy"] == 2
    (mlrun,) = fake.runs.values()
    assert mlrun.tags["dsa.run_id"] == rid(3)


async def test_policy_is_the_strictest_of_project_run_and_every_binder(db, fake, counters):
    await db.project("strict", policy="local_only")
    run = await db.run(1, project="strict", policy="cloud_ok")
    await db.artifact(run, project="strict")
    await drain(db, fake, url=REMOTE)
    assert [r[8] for r in await db.rows()] == [{"skipped": "mlflow_refused_policy"}] and not fake.requests


async def test_with_the_local_url_local_only_and_redacted_are_mirrored(db, fake, counters):
    for n, policy in ((1, "local_only"), (2, "redacted")):
        await db.artifact(await db.run(n, policy=policy), record(seed=n))
    await drain(db, fake, url=LOCAL)
    assert len(fake.runs) == 2 and counters["mlflow_skipped_policy"] == 0


async def test_a_5xx_backs_off_and_retries(db, fake, counters):
    run = await db.run(1)
    await db.artifact(run)
    fake.fail["runs/search"] = [503, 503]
    await drain(db, fake)
    (row,) = await db.rows()
    assert (row[6], row[7], row[8]) == ("failed", 1, {"error": "mlflow_http_503:INTERNAL_ERROR"})
    delay = (await db.x("SELECT extract(epoch FROM next_attempt_at - now()) FROM core.outbox"))[0][0]
    assert 3 < delay <= 5
    assert await drain(db, fake) == 0                               # not due yet
    await db.due_now()
    await drain(db, fake)
    delay = (await db.x("SELECT extract(epoch FROM next_attempt_at - now()) FROM core.outbox"))[0][0]
    assert (await db.rows())[0][7] == 2 and 8 < delay <= 10
    await db.due_now()
    await drain(db, fake)
    (row,) = await db.rows()
    assert row[6] == "done" and len(fake.runs) == 1 and counters["mlflow_failures"] == 2


async def test_a_transport_error_backs_off(db, fake):
    run = await db.run(1)
    await db.artifact(run)
    fake.fail["experiments/get-by-name"] = [httpx.ConnectError("refused")]
    await drain(db, fake)
    assert [(r[6], r[8]) for r in await db.rows()] == [("failed", {"error": "ConnectError"})]


async def test_endpoint_not_found_is_an_error_and_creates_nothing(db, fake):
    run = await db.run(1)
    await db.artifact(run)
    fake.fail["experiments/get-by-name"] = [httpx.Response(404, json={"error_code": "ENDPOINT_NOT_FOUND", "message": "x"})]
    await drain(db, fake)
    assert [(r[6], r[8]) for r in await db.rows()] == [("failed", {"error": "mlflow_http_404:ENDPOINT_NOT_FOUND"})]
    assert fake.paths() == ["experiments/get-by-name"] and not fake.experiments


async def test_a_deleted_experiment_fails_named_and_writes_nothing(db, fake, counters):
    run = await db.run(1)
    await db.artifact(run)
    fake.add_experiment(f"dsa/demo/{COOKBOOK}", lifecycle_stage="deleted")
    await drain(db, fake)
    assert [(r[6], r[8]) for r in await db.rows()] == [("failed", {"error": "mlflow_experiment_deleted"})]
    assert fake.paths() == ["experiments/get-by-name"] and not fake.runs
    assert counters["mlflow_experiment_deleted"] == 1


async def test_a_create_race_reads_the_experiment_once_more(db, fake):
    run = await db.run(1)
    await db.artifact(run)
    fake.on_create_experiment = lambda name: fake.experiment_id(name) or fake.add_experiment(name)
    await drain(db, fake)
    assert fake.paths()[:4] == ["experiments/get-by-name", "experiments/create", "experiments/get-by-name", "runs/search"]
    assert len(fake.experiments) == 1 and [r[6] for r in await db.rows()] == ["done"]


async def test_a_create_race_whose_second_read_finds_nothing_fails(db, fake):
    run = await db.run(1)
    await db.artifact(run)
    fake.fail["experiments/create"] = [httpx.Response(400, json={"error_code": "RESOURCE_ALREADY_EXISTS", "message": "x"})]
    await drain(db, fake)
    assert fake.paths() == ["experiments/get-by-name", "experiments/create", "experiments/get-by-name"]
    assert [(r[6], r[8]) for r in await db.rows()] == [("failed", {"error": "mlflow_experiment_missing"})]


async def test_a_param_that_changed_between_attempts_is_a_400_not_an_overwrite(db, fake):
    run = await db.run(1)
    sha = await db.artifact(run)
    fake.fail["runs/update"] = [Crash()]
    with pytest.raises(Crash):
        await drain(db, fake)
    await db.conn.rollback()
    (mlrun,) = fake.runs.values()
    mlrun.params["lr"] = "0.2"                                     # as if an earlier attempt had logged another text
    await drain(db, fake)
    assert [(r[6], r[8]) for r in await db.rows()] == [("failed", {"error": "mlflow_http_400:INVALID_PARAMETER_VALUE"})]
    assert mlrun.params["lr"] == "0.2" and mlrun.tags["dsa.record_sha256"] == sha


async def test_nothing_is_queued_while_the_url_is_empty_then_the_whole_history(db, fake, monkeypatch):
    for n in (1, 2):
        await db.artifact(await db.run(n), record(seed=n))
    for blank in ("", "  "):
        monkeypatch.setenv("DSA_MLFLOW_URL", blank)
        assert await mm.enqueue_new(db.conn) == 0
    monkeypatch.delenv("DSA_MLFLOW_URL")
    assert await mm.enqueue_new(db.conn) == 0
    await db.conn.commit()
    assert await db.rows() == []
    monkeypatch.setenv("DSA_MLFLOW_URL", LOCAL)
    assert await mm.enqueue_new(db.conn) == 2
    await db.conn.commit()
    assert len(await db.rows()) == 2


async def test_only_experiment_records_are_queued(db):
    run = await db.run(1)
    await db.artifact(run)
    await db.x("UPDATE core.artifacts SET contract = 'split_spec.v1'")
    assert await mm.enqueue_new(db.conn) == 0


async def test_rows_are_never_in_flight_and_the_reconciler_and_the_replay_never_see_them(db, fake, pg_dsn):
    run = await db.run(1)
    await db.artifact(run)
    seen = []
    watcher = await connect(pg_dsn, autocommit=True)
    overdue = f"SELECT r.id FROM core.runs r WHERE {substrate_reconciler._OVERDUE}"

    async def hook(path):
        statuses = [r[0] for r in await (await watcher.execute(
            "SELECT status FROM core.outbox WHERE kind = 'mlflow.mirror'")).fetchall()]
        seen.append((path, statuses, await (await watcher.execute(overdue)).fetchall(),
                     await (await watcher.execute(journal._OUTBOX, (run,))).fetchall()))

    fake.hook = hook
    fake.fail["runs/update"] = [503]
    try:
        await drain(db, fake)
        await db.due_now()
        await drain(db, fake)
        await db.x("UPDATE core.outbox SET lease_until = now() - interval '1 hour'")      # even a stale lease is not overdue
        assert await (await watcher.execute(overdue)).fetchall() == []
    finally:
        await watcher.close()
    assert seen and all(s[1] in (["pending"], ["failed"]) and s[2] == [] and s[3] == [] for s in seen)
    assert (await db.x("SELECT run_id, status FROM core.outbox"))[0] == (None, "done")


async def test_a_missing_or_corrupt_blob_fails_and_names_no_content(db, fake):
    run = await db.run(1)
    sha = await db.artifact(run)
    db.cas.path(sha).chmod(0o644)
    db.cas.path(sha).unlink()
    await drain(db, fake)
    assert [(r[6], r[8]) for r in await db.rows()] == [("failed", {"error": "BlobNotFound"})] and not fake.requests


async def test_the_row_is_held_while_it_is_mirrored(db, fake, pg_dsn):
    run = await db.run(1)
    await db.artifact(run)
    other = await connect(pg_dsn)
    second = []

    client = mm.MlflowRest(LOCAL, transport=fake.transport)

    async def hook(path):
        if path == "runs/create":
            second.append(await mm.mirror_one(other, client))

    fake.hook = hook
    try:
        await drain(db, fake)
    finally:
        await client.aclose()
        await other.close()
    assert second == [False] and len(fake.runs) == 1                 # SKIP LOCKED: the second worker finds nothing due


async def test_run_mirror_queues_and_mirrors_until_cancelled(db, fake, pg_dsn, monkeypatch):
    from ds_agents.db.pool import make_pool

    run = await db.run(1)
    await db.artifact(run)
    real = mm.MlflowRest
    monkeypatch.setattr(mm, "MlflowRest", lambda url: real(url, transport=fake.transport))
    monkeypatch.setattr(mm, "POLL_S", 0.01)
    pool = make_pool(pg_dsn, name="mlflow-test", min_size=1, max_size=2)
    await pool.open()
    task = asyncio.ensure_future(mm.run_mirror(pool))
    try:
        for _ in range(500):
            if [r[6] for r in await db.rows()] == ["done"]:
                break
            await asyncio.sleep(0.01)
        assert [r[6] for r in await db.rows()] == ["done"] and not task.done()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await pool.close()
    assert len(fake.runs) == 1


async def test_a_bad_url_is_counted_and_logged_and_run_mirror_still_never_ends(monkeypatch, counters, caplog):
    monkeypatch.setenv("DSA_MLFLOW_URL", "http://mlflow:5000/?x=1")
    task = asyncio.ensure_future(mm.run_mirror(None))
    await asyncio.sleep(0.05)
    try:
        assert not task.done() and counters["mlflow_url_invalid"] == 1
        assert "mlflow:5000" not in caplog.text and "DSA_MLFLOW_URL" in caplog.text
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


# --- 3. kernels never call MLflow ---------------------------------------------------------------------------------------------


def test_no_kernel_image_or_kernel_agent_file_names_mlflow():
    named = [p for base in (ROOT / "images", ROOT / "src" / "ds_agents" / "kernel_agent") for p in base.rglob("*")
             if p.is_file() and ("mlflow" in p.name.lower() or "mlflow" in p.read_bytes().decode("utf-8", "replace").lower())]
    assert named == []


def test_no_agent_profile_or_cookbook_grants_an_mlflow_tool():
    policy = json.loads((ROOT / "src" / "ds_agents" / "plan" / "policy.v1.json").read_text(encoding="utf-8"))
    assert not [t for tools in policy["agent_tools"].values() for t in tools if t.startswith("mlflow.")]
    grant = re.compile(r"\bmlflow\.[a-z]")
    files = list((ROOT / "config" / "agents").glob("*.yaml")) + list((ROOT / "cookbooks").rglob("*.md"))
    assert files and [p for p in files if grant.search(p.read_text(encoding="utf-8"))] == []
