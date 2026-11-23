"""The ETA's models and stubs (docs/contracts/M8.md sections 2.1-2.10, 2.6, 2.8, 2.9; W0m-a).

Hermetic. Part 1: the nine JSON Schemas and goldens (`contracts/schemas/eta_<name>.v1.json`, `contracts/golden/...`, serialised
as M1.md section 2.7 has it; `DSA_WRITE_SCHEMAS=1` rewrites them). Part 2: every validator has a refusing case. Part 3: the
stubs of `eta.model`, `tdist`, `montecarlo`, `calibration` and `service` keep section 2's signatures and raise
`NotImplementedError`; `run_service` ends only by cancellation."""
import asyncio
import inspect
import json
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents.eta import calibration, model, montecarlo, service, tdist
from ds_agents.eta.models import (
    EtaUpdated,
    HeldSlot,
    Nig,
    Prediction,
    RunEta,
    SimInput,
    SimStep,
    StepEta,
    WorkTime,
)

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS, GOLDEN = ROOT / "contracts" / "schemas", ROOT / "contracts" / "golden"
RUN = "run_01JC000000000000000000000A"


def pred(**over) -> dict:
    return {"key": "stats.hypothesis_test.test|analyst|free-proxy/T2|?", "family": "stats.hypothesis_test", "basis": "prior",
            "n": 0, "mu": 4.787, "scale": 0.55, "df": 4.0, "c": 1.0, "p50_s": 120.0, "p80_s": 291.4, "prior_source": "cookbook",
            "llm_floor_s": None} | over


def sim_step(**over) -> dict:
    return {"step_id": "analyst.test", "depends_on": ["data_engineer.load"], "resource": "batch", "gate": False,
            "state": "pending", "elapsed_s": 0.0, "pred": pred(), "kernel": "k1", "kernel_share": 0.5,
            "priority_ms": 120000} | over


def run_eta(**over) -> dict:
    return {"method": "monte_carlo", "p50_s": 200.0, "p80_s": 420.0, "mc_p50_s": 200.0, "mc_p80_s": 420.0, "cp_p50_s": 190.0,
            "cp_p80_s": 400.0, "step": {"step_id": "analyst.test", "p50_s": 120.0, "p80_s": 290.0}, "queue_s": 0.0,
            "basis": "prior", "n": 0, "owner_wait": False, "seed": 123456789, "draws": 1000} | over


GOLDEN_INSTANCES = {
    "nig": (Nig, {"n": 3, "mu": 4.8, "kappa": 5.0, "alpha": 3.5, "beta": 0.4}),
    "prediction": (Prediction, pred(basis="history", n=5, llm_floor_s=95.0)),
    "work_time": (WorkTime, {"span_s": 130.0, "waits_s": 10.0, "kernel_queue_s": 0.0, "work_s": 120.0, "excluded": None}),
    "sim_step": (SimStep, sim_step()),
    "held_slot": (HeldSlot, {"resource": "gpu", "pred": pred(), "elapsed_s": 30.0}),
    "sim_input": (SimInput, {"run_id": RUN, "revision": 1,
                             "steps": [sim_step(),
                                       sim_step(step_id="gate.plan", gate=True, pred=None, state="done", depends_on=[])],
                             "capacity": {"per_class": {"interactive": 3, "batch": 2, "gpu": 1, "argus": 1},
                                          "max_parallel_steps": 3},
                             "global_slots": {"interactive": 4, "batch": 2, "gpu": 1, "argus": 1},
                             "held": [{"resource": "gpu", "pred": pred(), "elapsed_s": 30.0}], "draws": 1000}),
    "step_eta": (StepEta, {"step_id": "analyst.test", "p50_s": 120.0, "p80_s": 290.0}),
    "run_eta": (RunEta, run_eta()),
    "eta_updated": (EtaUpdated, {"revision": 1, "p50_s": 200.0, "p80_s": 420.0, "basis": "prior", "n": 0, "owner_wait": False,
                                 "method": "monte_carlo", "step": {"step_id": "analyst.test", "p50_s": 120.0, "p80_s": 290.0},
                                 "queue_s": 0.0, "seed": 123456789, "draws": 1000}),
}


def serialise(value) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def check_file(path: Path, expected: bytes) -> None:
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected          # git on Windows may check out CRLF


# --- 1. schemas and goldens -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", GOLDEN_INSTANCES)
def test_the_schema_file_is_the_generated_one(name):
    check_file(SCHEMAS / f"eta_{name}.v1.json", serialise(GOLDEN_INSTANCES[name][0].model_json_schema()))


@pytest.mark.parametrize("name", GOLDEN_INSTANCES)
def test_the_golden_instance_validates_and_regenerates_byte_equal(name):
    model_class, instance = GOLDEN_INSTANCES[name]
    built = model_class.model_validate(instance)
    check_file(GOLDEN / f"eta_{name}.v1.json", serialise(built.model_dump(mode="json")))
    again = model_class.model_validate_json((GOLDEN / f"eta_{name}.v1.json").read_bytes())
    assert again == built and serialise(again.model_dump(mode="json")) == serialise(built.model_dump(mode="json"))


@pytest.mark.parametrize("name", GOLDEN_INSTANCES)
def test_a_schema_holds_no_non_ascii_text_and_every_model_is_closed(name):
    text = (SCHEMAS / f"eta_{name}.v1.json").read_bytes()
    assert text.isascii() and text.endswith(b"\n") and not text.endswith(b"\n\n")
    assert json.loads(text)["additionalProperties"] is False


# --- 2. the validators ----------------------------------------------------------------------------------------------------


def refused(model_class, document, fragment: str) -> None:
    with pytest.raises(ValidationError, match=fragment):
        model_class.model_validate(document)


def test_a_prediction_refuses_p80_below_p50_and_a_key_of_301_characters():
    refused(Prediction, pred(p50_s=100.0, p80_s=99.0), "p80_s must be at least p50_s")
    Prediction.model_validate(pred(p50_s=100.0, p80_s=100.0))
    Prediction.model_validate(pred(key="k" * 300))
    refused(Prediction, pred(key="k" * 301), "key")


def test_a_gate_step_or_a_done_step_holds_no_prediction_and_any_other_step_holds_one():
    refused(SimStep, sim_step(gate=True), "pred is None exactly")
    refused(SimStep, sim_step(state="done"), "pred is None exactly")
    refused(SimStep, sim_step(pred=None), "pred is None exactly")
    refused(SimStep, sim_step(state="running", pred=None), "pred is None exactly")
    SimStep.model_validate(sim_step(gate=True, pred=None))
    SimStep.model_validate(sim_step(state="done", pred=None))
    SimStep.model_validate(sim_step(state="running", elapsed_s=12.0))


def test_the_seed_of_a_run_estimate_is_53_bits_at_most():
    refused(RunEta, run_eta(seed=2**53), "seed")
    assert RunEta.model_validate(run_eta(seed=2**53 - 1)).seed == 2**53 - 1
    refused(RunEta, run_eta(seed=-1), "seed")


@pytest.mark.parametrize("bucket", ["0", "9", "12", "?"])
def test_a_bucket_of_0_to_12_or_a_question_mark_is_accepted(bucket):
    Prediction.model_validate(pred(key=f"x|-|p/T1|{bucket}"))     # the key is free text; the bucket is the alias's own pattern
    from pydantic import TypeAdapter

    from ds_agents.eta.models import Bucket
    assert TypeAdapter(Bucket).validate_python(bucket) == bucket


@pytest.mark.parametrize("bucket", ["13", "-1", "", "01", "a"])
def test_a_bucket_outside_the_range_is_refused(bucket):
    from pydantic import TypeAdapter

    from ds_agents.eta.models import Bucket
    with pytest.raises(ValidationError):
        TypeAdapter(Bucket).validate_python(bucket)


def test_the_posterior_refuses_a_zero_kappa_and_an_infinite_mean():
    base = {"n": 0, "mu": 1.0, "kappa": 2.0, "alpha": 2.0, "beta": 0.1}
    Nig.model_validate(base)
    refused(Nig, base | {"kappa": 0}, "kappa")
    refused(Nig, base | {"mu": float("inf")}, "mu")


def test_a_work_time_refuses_an_exclusion_that_is_not_listed_and_every_model_refuses_an_unknown_field():
    base = {"span_s": 1.0, "waits_s": 0.0, "kernel_queue_s": 0.0, "work_s": 1.0, "excluded": None}
    refused(WorkTime, base | {"excluded": "other"}, "excluded")
    WorkTime.model_validate(base | {"excluded": "quota_wait"})
    refused(WorkTime, base | {"surprise": 1}, "surprise")
    for model_class, instance in GOLDEN_INSTANCES.values():
        refused(model_class, instance | {"surprise": 1}, "surprise")


# --- 3. the stubs ---------------------------------------------------------------------------------------------------------


SIGNATURES = {
    (model, "size_bucket"): ["run_input_bytes", "acquisition"], (model, "acquisition"): ["plan", "step_id"],
    (model, "eta_key"): ["step", "profile", "tier", "bucket"], (model, "key_family"): ["key"],
    (model, "prior_for"): ["step", "adapter"], (model, "nig_prior"): ["prior"], (model, "nig_update"): ["post", "x"],
    (model, "nig_batch"): ["prior", "xs"], (model, "predictive"): ["post", "key", "c", "prior_source", "llm_floor_s"],
    (tdist, "t_cdf"): ["x", "df"], (tdist, "t_ppf"): ["p", "df"],
    (montecarlo, "seed_for"): ["run_id", "revision"], (montecarlo, "simulate"): ["sim", "method"],
    (montecarlo, "critical_path"): ["sim"], (montecarlo, "typical"): ["plan", "stats", "profile", "tier", "bucket"],
    (calibration, "pit"): ["actual_s", "pred"], (calibration, "coverage"): ["rows"], (calibration, "next_c"): ["c", "hits", "n"],
    (calibration, "adr_evidence"): ["runs"],
    (service, "tick"): ["conn", "now_limit"], (service, "work_time"): ["conn", "run_id", "revision", "step_id", "attempt"],
    (service, "run_service"): ["pool"]}
KEYWORD_ONLY = {(model, "size_bucket"): {"acquisition"}, (model, "eta_key"): {"profile", "tier", "bucket"},
                (model, "prior_for"): {"adapter"}, (model, "predictive"): {"key", "c", "prior_source", "llm_floor_s"},
                (montecarlo, "simulate"): {"method"}, (montecarlo, "typical"): {"profile", "tier", "bucket"},
                (service, "tick"): {"now_limit"}}


@pytest.mark.parametrize("key", SIGNATURES, ids=lambda k: f"{k[0].__name__.split('.')[-1]}.{k[1]}")
def test_each_stub_has_the_frozen_parameters_and_raises_not_implemented(key):
    module, name = key
    function = getattr(module, name)
    parameters = inspect.signature(function).parameters
    assert list(parameters) == SIGNATURES[key]
    keyword_only = {p for p, v in parameters.items() if v.kind is inspect.Parameter.KEYWORD_ONLY}
    assert keyword_only == KEYWORD_ONLY.get(key, set())
    if name == "run_service":
        return
    args = [None] * sum(1 for p, v in parameters.items() if v.kind is not inspect.Parameter.KEYWORD_ONLY)
    kwargs = {p: None for p in keyword_only}
    with pytest.raises(NotImplementedError, match="M8-1"):
        result = function(*args, **kwargs)
        if inspect.iscoroutine(result):
            asyncio.run(result)


def test_the_constants_of_sections_2_1_and_2_2_and_the_counters():
    assert model.ACQUISITION_TOOLS == {"data.fetch_url", "data.api_pull", "data.sql_read"}
    assert (model.P50_MIN_S, model.SIGMA0_MIN, model.Z80, model.KAPPA0, model.ALPHA0) == (1.0, 0.25, 0.8416212335729143, 2.0, 2.0)
    assert {k: (v.p50_s, v.p80_s) for k, v in model.DEFAULT_PRIORS.items()} == {
        "agent_task": (120, 300), "tool": (10, 30), "knowledge": (60, 180), "map": (300, 900), "reduce": (60, 180),
        "free": (120, 300)}
    assert issubclass(model.EtaKeyError, ValueError) and service.COUNTERS == {}
    assert (service.TickReport(1, 2, 3, 4).predicted, service.TickReport(1, 2, 3, 4).emitted) == (1, 4)


async def test_run_service_never_returns_by_itself_and_ends_cancelled():
    task = asyncio.ensure_future(service.run_service(None))
    await asyncio.sleep(0.05)
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()


def test_eta_updated_refuses_an_unsafe_seed_and_p80_below_p50():
    good = GOLDEN_INSTANCES["eta_updated"][1]
    EtaUpdated.model_validate(good)
    with pytest.raises(ValidationError):
        EtaUpdated.model_validate(good | {"seed": 2**53})
    with pytest.raises(ValidationError, match="p80_s must be at least p50_s"):
        EtaUpdated.model_validate(good | {"p50_s": 5.0, "p80_s": 1.0})
