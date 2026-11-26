"""The experiment record and the MLflow mirror's stub (docs/contracts/M8.md sections 6.1 and 6.2; W0m-a).

Hermetic. Part 1: the JSON Schemas and goldens of `experiment_record` and `experiment_data_digest`
(`DSA_WRITE_SCHEMAS=1` rewrites them, as M1.md section 2.7 serialises). Part 2: every bound of section 6.1 has a refusing case.
Part 3: the mirror's stub keeps its signatures; `run_mirror` ends only by cancellation."""
import asyncio
import inspect
import json
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents.services import mlflow_mirror
from ds_agents.services.experiment_record import DataDigest, ExperimentRecord

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS, GOLDEN = ROOT / "contracts" / "schemas", ROOT / "contracts" / "golden"
SHA = "a" * 64
MODEL_ALIAS = "art://demo/run_01JC000000000000000000000A/ml.train/model"


def digest(**over) -> dict:
    return {"name": "train_table", "role": "train", "sha256": SHA, "rows": 800, "cols": 12} | over


def record(**over) -> dict:
    return {"schema_v": 1, "task": "classification", "params": {"max_depth": 6, "lr": 0.1, "objective": "binary", "bag": True},
            "metrics": {"auc": 0.91, "logloss": 0.31}, "fold_metrics": {"auc": [0.9, 0.92, 0.91]}, "data": [digest()],
            "model": MODEL_ALIAS, "split_spec": None, "seed": 7} | over


GOLDEN_INSTANCES = {
    "experiment_record": (ExperimentRecord, record()),
    "experiment_data_digest": (DataDigest, digest()),
}


def serialise(value) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def check_file(path: Path, expected: bytes) -> None:
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


@pytest.mark.parametrize("name", GOLDEN_INSTANCES)
def test_the_schema_file_is_the_generated_one(name):
    check_file(SCHEMAS / f"{name}.v1.json", serialise(GOLDEN_INSTANCES[name][0].model_json_schema()))


@pytest.mark.parametrize("name", GOLDEN_INSTANCES)
def test_the_golden_instance_validates_and_regenerates_byte_equal(name):
    model, instance = GOLDEN_INSTANCES[name]
    built = model.model_validate(instance)
    check_file(GOLDEN / f"{name}.v1.json", serialise(built.model_dump(mode="json")))
    again = model.model_validate_json((GOLDEN / f"{name}.v1.json").read_bytes())
    assert again == built and serialise(again.model_dump(mode="json")) == serialise(built.model_dump(mode="json"))


@pytest.mark.parametrize("name", GOLDEN_INSTANCES)
def test_a_schema_holds_no_non_ascii_text_and_every_model_is_closed(name):
    text = (SCHEMAS / f"{name}.v1.json").read_bytes()
    assert text.isascii() and text.endswith(b"\n") and not text.endswith(b"\n\n")
    assert json.loads(text)["additionalProperties"] is False


# --- 2. the bounds --------------------------------------------------------------------------------------------------------


def refused(model, document, fragment: str = "") -> None:
    with pytest.raises(ValidationError, match=fragment):
        model.model_validate(document)


def test_a_param_string_of_250_characters_is_accepted_and_251_refused():
    ExperimentRecord.model_validate(record(params={"note": "x" * 250}))
    refused(ExperimentRecord, record(params={"note": "x" * 251}), "params")


@pytest.mark.parametrize("value", ["1" * 251, float("nan"), float("inf")])
def test_a_param_that_would_not_round_trip_is_refused(value):
    refused(ExperimentRecord, record(params={"p": value}), "params")


def test_a_huge_int_param_is_never_kept_as_an_int():
    assert type(ExperimentRecord.model_validate(record(params={"p": 10**300})).params["p"]) is float


def test_a_bool_param_stays_a_bool_and_an_int_param_stays_an_int():
    params = ExperimentRecord.model_validate(record(params={"flag": True, "depth": 3, "rate": 0.5})).params
    assert params["flag"] is True and type(params["depth"]) is int and type(params["rate"]) is float


def test_the_counts_are_bounded():
    ExperimentRecord.model_validate(record(params={f"p{i}": i for i in range(100)}))
    refused(ExperimentRecord, record(params={f"p{i}": i for i in range(101)}), "params")
    ExperimentRecord.model_validate(record(metrics={f"m{i}": 0.5 for i in range(100)}))
    refused(ExperimentRecord, record(metrics={f"m{i}": 0.5 for i in range(101)}), "metrics")
    ExperimentRecord.model_validate(record(fold_metrics={f"m{i}": [0.5] for i in range(20)}))
    refused(ExperimentRecord, record(fold_metrics={f"m{i}": [0.5] for i in range(21)}), "fold_metrics")
    ExperimentRecord.model_validate(record(fold_metrics={"auc": [0.5] * 50}))
    refused(ExperimentRecord, record(fold_metrics={"auc": [0.5] * 51}), "fold_metrics")


def test_a_non_finite_metric_is_refused_and_data_may_not_be_empty():
    refused(ExperimentRecord, record(metrics={"auc": float("inf")}), "metrics")
    refused(ExperimentRecord, record(metrics={"auc": float("nan")}), "metrics")
    refused(ExperimentRecord, record(fold_metrics={"auc": [float("inf")]}), "fold_metrics")
    refused(ExperimentRecord, record(data=[]), "data")


@pytest.mark.parametrize("key", ["A1", "1x", "a" * 65, "", "a b"])
def test_a_metric_key_outside_the_pattern_is_refused(key):
    refused(ExperimentRecord, record(metrics={key: 0.5}), "metrics")
    refused(ExperimentRecord, record(params={key: 1}), "params")


def test_a_metric_key_of_64_characters_is_accepted():
    ExperimentRecord.model_validate(record(metrics={"a" * 64: 0.5, "auc.val_1": 0.4}))


def test_model_and_split_spec_are_artifact_aliases_and_the_schema_version_is_1():
    refused(ExperimentRecord, record(model="models/m.pkl"), "model")
    refused(ExperimentRecord, record(split_spec="s3://bucket/split"), "split_spec")
    refused(ExperimentRecord, record(schema_v=2), "schema_v")
    refused(ExperimentRecord, record(task="clustering"), "task")
    refused(ExperimentRecord, record(surprise=1), "surprise")


def test_a_data_digest_refuses_a_bad_hash_a_role_outside_the_list_and_a_bad_name():
    refused(DataDigest, digest(sha256="A" * 64), "sha256")
    refused(DataDigest, digest(sha256="a" * 63), "sha256")
    refused(DataDigest, digest(role="other"), "role")
    refused(DataDigest, digest(name="Train"), "name")
    refused(DataDigest, digest(rows=-1), "rows")
    DataDigest.model_validate({"name": "t", "role": "input", "sha256": SHA})


# --- 3. the mirror's stub -------------------------------------------------------------------------------------------------


def test_the_mirror_stub_has_the_frozen_signatures_and_raises_not_implemented():
    assert mlflow_mirror.COUNTERS == {}
    assert list(inspect.signature(mlflow_mirror.enqueue_new).parameters) == ["conn"]
    assert list(inspect.signature(mlflow_mirror.mirror_one).parameters) == ["conn", "client"]
    init = inspect.signature(mlflow_mirror.MlflowRest.__init__).parameters
    assert list(init) == ["self", "base_url", "transport"] and init["transport"].kind is inspect.Parameter.KEYWORD_ONLY
    with pytest.raises(NotImplementedError):
        asyncio.run(mlflow_mirror.enqueue_new(None))
    with pytest.raises(NotImplementedError):
        asyncio.run(mlflow_mirror.mirror_one(None, None))
    with pytest.raises(NotImplementedError):
        mlflow_mirror.MlflowRest("http://mlflow:5000")


class _EmptyQueue:
    """A fake connection (and its pool): every statement finds nothing, so a pass queues and mirrors nothing."""

    rowcount, passes = 0, 0

    async def execute(self, query, params=None):
        return self

    async def fetchone(self):
        return None

    def transaction(self):
        return self

    def connection(self):
        _EmptyQueue.passes += 1
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


async def test_run_mirror_ends_only_by_cancellation(monkeypatch):     # M8 21.8: a fake pool and an empty queue
    monkeypatch.setenv("DSA_MLFLOW_URL", "http://mlflow:5000")
    monkeypatch.setattr(mlflow_mirror, "POLL_S", 0.01)
    _EmptyQueue.passes = 0
    task = asyncio.ensure_future(mlflow_mirror.run_mirror(_EmptyQueue()))
    for _ in range(200):                                                  # two empty passes, then still running
        if _EmptyQueue.passes >= 2:
            break
        await asyncio.sleep(0.01)
    assert not task.done() and _EmptyQueue.passes >= 2
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
