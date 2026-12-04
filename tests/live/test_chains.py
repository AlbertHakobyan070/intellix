"""The demo chains: Noetrix + ARGUS + DS Agents end to end on the running stack (ADR-0019 item 2; docs/guides/demo-chains.md).

Live only (`pytest -m live tests/live/test_chains.py`, or `python scripts/demo_chains.py`, which also runs `dsa doctor` first
and `dsa replay --audit` after). Each chain starts a run through the console API exactly as the Mini App's New screen does,
on seeded synthetic data (`chain_data.py`) in the project `DSA_CHAINS_PROJECT` (default `demos`, created `cloud_ok` if
missing), and checks what a reader of its deliverable would check:

- (b) `ab_readout`: a pre-registered A/B readout (T2): `two_proportion_z`, the estimate equal to the oracle.
- (c) `churn_classifier`: a classifier scored once on held-out data: one scoring, ROC AUC above chance and not above the
  data's oracle ceiling.
- (d) `vault_grounded_test`: a method choice grounded in the Noetrix vault, then run in a kernel (T2): Welch's t, the known
  mean difference, and a claim citing a vault item (`nx…`) that resolved through Noetrix's `/chunks/{id}`.
- (e) `argus_literature`: an ARGUS research run imported as evidence and cited in a brief (T2): a claim citing an ARGUS
  finding (`ar…`).

The plan gate is approved, each question is answered from the chain's fixed table, and an evidence-conflict question takes
its documented default (recorded in the chain's record); any other question fails the chain (never guessed). A report gate
must read 0 numbers cut, 0 claims unsupported, 0 unjudged and 0 citations unresolved before it is approved, and every claim
the grounding critic judged must be `supported`. Each chain writes `<DSA_CHAINS_OUT>/<chain>.json` (run id, status, banners,
decisions; never a URL or a quote) for the script's replay audit. Chain (a), the T1 profile, chart and test flow, is
`tests/live/test_smoke_t1.py`.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.live import chain_data
from tests.live.test_smoke_t1 import (  # noqa: F401  (fixtures)
    POLL_S,
    _command,
    _expect,
    _key,
    _upload,
    _value,
    anonymous,
    base_url,
    console,
)

pytestmark = pytest.mark.live
RUN_WAIT_S = 3600.0                                  # an ARGUS research run takes minutes, not seconds
OUT = Path(os.environ.get("DSA_CHAINS_OUT", "var/chains"))
CLEAN = re.compile(r"0 numbers cut, 0 claims unsupported, 0 unjudged, 0 citations unresolved")
CONFLICT = "The sources disagree on:"


@pytest.fixture(scope="module")
def demo_project(console: httpx.Client) -> str:  # noqa: F811
    pid = os.environ.get("DSA_CHAINS_PROJECT", "demos")
    if console.get(f"/api/projects/{pid}").status_code == 404:
        body = {"title": "Demo chains", "goal": "The demo chains on seeded synthetic data", "data_policy": "cloud_ok"}
        accepted = _expect(console.put(f"/api/projects/{pid}", json=body, headers={"Idempotency-Key": uuid.uuid4().hex}),
                           202, "PUT /api/projects")
        _command(console, accepted["command_id"], "set_project")
    card = _expect(console.get(f"/api/projects/{pid}"), 200, "GET /api/projects")["project"]   # a ProjectDetail
    if card["data_policy"] == "local_only":
        pytest.fail(f"project {pid} is local_only: its downloads are withheld; use a cloud_ok project", pytrace=False)
    return pid


def _answer_batch(console: httpx.Client, waiting: dict, answers: dict[str, str], record: list[str]) -> None:  # noqa: F811
    batch = _expect(console.get(f"/api/gates/{waiting['id']}"), 200, "GET a question batch")
    values = {}
    for item in batch["items"]:
        if item["status"] != "open" or item["hidden"]:
            continue
        short = item["name"].rsplit(".", 1)[-1]
        if short in answers:
            values[item["name"]] = _value(item, answers[short])
        elif item["options"] and item["default_option"] and item["text"].startswith(CONFLICT):
            values[item["name"]] = item["default_option"]                 # a conflict takes its documented default
            record.append(f"conflict {item['name']}: default {item['default_option']}")
        else:
            pytest.fail(f"an unknown question {item['name']}: not answered (never guessed)", pytrace=False)
    if values:
        accepted = _expect(console.post(f"/api/gates/{waiting['id']}", json={"action": "answer", "values": values},
                                        headers={"Idempotency-Key": _key()}), 202, "POST answers")
        _command(console, accepted["command_id"], "the answers")


def _approve(console: httpx.Client, gate: dict) -> None:  # noqa: F811
    accepted = _expect(console.post(f"/api/gates/{gate['gate_id']}", json={"action": "approve",
                                                                           "payload_sha256": gate["payload_sha256"]},
                                    headers={"Idempotency-Key": _key()}), 202, "POST approve")
    _command(console, accepted["command_id"], f"the {gate['kind']} gate")


def _chain(console: httpx.Client, name: str, project: str, text: str, tier: str | None,  # noqa: F811
           uploads: list[str], answers: dict[str, str]) -> dict[str, Any]:
    body = {"text": text, "project_id": project, "uploads": uploads, **({"tier": tier} if tier else {})}
    accepted = _expect(console.post("/api/runs", json=body, headers={"Idempotency-Key": _key()}), 202, "POST /api/runs")
    _command(console, accepted["command_id"], "start_run")
    run, done, record = accepted["run_id"], set(), []
    deadline = time.monotonic() + RUN_WAIT_S
    detail: dict[str, Any] = {"run": {"status": "not_started"}, "banners": []}
    failure: str | None = None
    try:
        _drive(console, name, run, deadline, answers, done, record, detail)
    except BaseException as stop:                   # pytest.fail included: the record names it and the run is not left waiting
        failure = str(stop) or type(stop).__name__
        raise
    finally:
        status = detail["run"]["status"]
        if status not in ("completed", "failed", "cancelled", "not_started"):
            console.post(f"/api/runs/{run}/cancel", json={"mode": "now"}, headers={"Idempotency-Key": _key()})
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / f"{name}.json").write_text(json.dumps({"chain": name, "run_id": run, "status": status,
                                                      "banners": sorted(detail["banners"]), "decisions": record,
                                                      "report_gate": any(r.startswith("report gate") for r in record),
                                                      "failure": failure}, indent=1),
                                          encoding="utf-8")
    if detail["run"]["status"] != "completed":
        pytest.fail(f"{name}: run {run} ended {detail['run']['status']}; banners {sorted(detail['banners'])}", pytrace=False)
    return detail


def _drive(console: httpx.Client, name: str, run: str, deadline: float, answers: dict[str, str],  # noqa: F811
           done: set[str], record: list[str], detail: dict[str, Any]) -> None:
    """Poll the run to an end, answering its questions and approving its plan and clean report gates; `detail` is updated in
    place so the caller's record sees the last state even when this stops early."""
    while time.monotonic() < deadline:
        response = console.get(f"/api/runs/{run}")
        if response.status_code != 404:                                 # 404 until the pump has applied start_run
            detail.clear()
            detail.update(_expect(response, 200, "GET /api/runs"))
            if detail["run"]["status"] in ("completed", "failed", "cancelled"):
                break
            for waiting in detail["waiting"]:
                if waiting["id"] in done:
                    continue
                done.add(waiting["id"])
                if waiting["object"] != "gate":
                    _answer_batch(console, waiting, answers, record)
                    continue
                gate = _expect(console.get(f"/api/gates/{waiting['id']}"), 200, "GET a gate")
                if gate["kind"] == "report":
                    if not CLEAN.search(str(gate["payload"].get("prompt", ""))):
                        record.append("report gate: not clean, left open")
                        pytest.fail(f"{name}: the report gate is not clean: {gate['payload'].get('prompt')}", pytrace=False)
                elif gate["kind"] != "plan":
                    pytest.fail(f"{name}: an unexpected gate of kind {gate['kind']}", pytrace=False)
                _approve(console, gate)
                record.append(f"{gate['kind']} gate: approve")
        time.sleep(POLL_S)


def _json_outputs(console: httpx.Client, anonymous: httpx.Client, detail: dict) -> dict[str, Any]:  # noqa: F811
    """Each result.json output by its alias's last two segments (step/name)."""
    found = {}
    for step in detail["steps"]:
        for o in step["outputs"]:
            if o["kind"] != "result.json":
                continue
            view = _expect(console.get(f"/api/artifacts/{o['ref']}"), 200, "GET /api/artifacts")
            if view["download_url"] is None:
                pytest.fail(f"{o['ref']} has no download_url; withheld {view['withheld']}", pytrace=False)
            data = _expect(anonymous.get(view["download_url"]), 200, "the signed download")
            found["/".join(o["ref"].split("/")[-2:])] = data
    return found


def _verified_claims(outputs: dict[str, Any]) -> list[dict]:
    claims = [c for key, out in outputs.items() if key.startswith("critic.grounding/") for c in out.get("claims", [])]
    if not claims:
        pytest.fail("the grounding critic judged no claim", pytrace=False)
    if bad := [c["id"] for c in claims if c["status"] != "supported"]:
        pytest.fail(f"claims not supported: {bad}", pytrace=False)
    return claims


def _cites(claims: list[dict], prefix: str) -> bool:
    return any(s["ref"].rsplit(":", 1)[-1].startswith(prefix) for c in claims for s in c.get("sources", []))


def test_b_ab_readout(console, anonymous, demo_project, tmp_path):  # noqa: F811
    uid, _ = _upload(console, chain_data.ab_events(tmp_path), demo_project)
    detail = _chain(console, "ab_readout", demo_project,
                    "We ran a two-week A/B test of the new checkout, 4,000 users per arm. Did B lift conversion over A? "
                    "The data is attached.", "T2", [uid],
                    {"unit_column": "user_id", "arm_column": "arm", "metric": "converted", "control_arm": "A",
                     "time_column": "day", "planned_days": "14"})
    result = next(o for o in _json_outputs(console, anonymous, detail).values() if "method_used" in o)
    assert result["method_used"] == "two_proportion_z"
    assert abs(result["estimate"] - chain_data.AB_ORACLE) <= 1e-9


def test_c_churn_classifier(console, anonymous, demo_project, tmp_path):  # noqa: F811
    path, truth = chain_data.churn(tmp_path)
    uid, _ = _upload(console, path, demo_project)
    detail = _chain(console, "churn_classifier", demo_project,
                    "Predict whether a customer churns (the yes/no column `churned`) from the other columns, and evaluate "
                    "the classifier on held-out data. `customer_id` is a row key, not a feature.", None, [uid],
                    {"target": "churned"})
    (holdout,) = [o["holdout"] for o in _json_outputs(console, anonymous, detail).values() if "holdout" in o]
    auc = holdout["secondary"]["roc_auc"]
    assert holdout["n_scorings"] == 1 and 0.5 < auc <= truth["oracle_roc_auc"] + 0.05, (holdout["n_scorings"], auc)


def test_d_vault_grounded_test(console, anonymous, demo_project):  # noqa: F811
    uid, _ = _upload(console, chain_data.TRAP15, demo_project)
    detail = _chain(console, "vault_grounded_test", demo_project,
                    "Do arms a and b differ in the mean of y? Test it, and ground the choice of test in my vault's notes on "
                    "comparing two means when the groups have unequal sizes and spreads.", "T2", [uid],
                    {"paired": "false", "layout": "long", "outcome_type": "continuous", "arm_column": "arm",
                     "outcome_column": "y", "outcome_name": "y"})
    outputs = _json_outputs(console, anonymous, detail)
    result = next(o for o in outputs.values() if "method_used" in o)
    truth = chain_data.TRAP15_TRUTH
    assert result["method_used"] == truth["test"] != truth["must_not"]
    md = result.get("mean_difference", result.get("estimate"))
    assert abs(abs(md) - truth["mean_difference_b_minus_a"]) <= truth["tolerance"], md
    assert _cites(_verified_claims(outputs), "nx"), "no claim cites a vault item"


def test_e_argus_literature(console, anonymous, demo_project):  # noqa: F811
    detail = _chain(console, "argus_literature", demo_project,
                    "Review the literature on double (debiased) machine learning for estimating an average treatment effect: "
                    "what does it assume, when does it fail, and how do cross-fitting and the choice of nuisance learners "
                    "affect the estimate? Cite your sources.", "T2", [],
                    {"concept_question": "What is k-fold cross-validation, and why does evaluating on held-out folds guard "
                                         "against overfitting?"})
    assert _cites(_verified_claims(_json_outputs(console, anonymous, detail)), "ar"), "no claim cites an ARGUS finding"
