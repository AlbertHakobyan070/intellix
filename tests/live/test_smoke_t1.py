"""The console's T1 smoke test against the running stack (docs/contracts/M7.md sections 2.8, 3.2, 7.1 and 7.4; M7-6; live).

Run by the lead only, after `m7/uploads` is deployed to the api and the orchestrator: `pytest -m live tests/live`. It signs in
exactly as `dsa console open` does (a `dsa_local` initData signed with k_local, posted to the api on 127.0.0.1), uploads
each of session-1123's two files through the chunked upload routes, starts a run on it as the New screen does
(`StartRunIn.uploads`), answers the plan gate and the question batches from fixed answer tables, and checks the run's
`result.json`, fetched through its signed download URL with no `Authorization`, against `truths.json`, read at run time.

Credentials: initData, the session token and every signed URL stay out of messages, logs and assertions. Each failure
names only a status, an `error.code`, a field name or a question's name; `httpx` and `httpcore` log at WARNING here, since
their INFO lines hold URLs with a signature. `DSA_SMOKE_PROJECT` picks the project, else the default one; a `local_only`
project is refused up front (section 4 withholds its downloads and its upload hashes)."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from ds_agents import cli_console, tag_key
from ds_agents.api import auth

pytestmark = pytest.mark.live

ROOT = Path(__file__).resolve().parents[2]
# chain (a)'s files and their truths; DSA_SMOKE_DIR points elsewhere (the reference PC used A:/DS_Agents/session-1123)
SESSION_DIR = Path(os.environ.get("DSA_SMOKE_DIR", ROOT / "tests" / "fixtures" / "live"))
# The live checkout's env file, read alone: the root conftest sets a random DSA_TAG_KEY for the session (M7 section 16 item 31),
# which `_settings(None)` would let win over the file.
LIVE_ENV = os.environ.get("DSA_LIVE_ENV", str(ROOT / ".env"))
POLL_S = 2.0
COMMAND_WAIT_S = 120.0
RUN_WAIT_S = 900.0
ANSWERS = {   # by the last dot-segment of QuestionView.name; 01 from OWNER-STEPS 1.3, 02 from truths.json
    "01-sales.csv": {"question_kind": "trend", "x_column": "order_date", "y_column": "amount", "agg": "sum",
                     "time_grain": "month"},
}
TEXTS = {"01-sales.csv": "plot sales by month",
         "02-a-vs-b.csv": "run a hypothesis test on the attached data: is the mean of B different from the mean of A?"}


def _code(response: httpx.Response) -> str:
    try:
        return str(response.json()["error"]["code"])
    except (ValueError, KeyError, TypeError):
        return "-"


def _expect(response: httpx.Response, status: int, what: str) -> Any:
    if response.status_code != status:
        pytest.fail(f"{what}: status {response.status_code}, error.code {_code(response)}", pytrace=False)
    return response.json() if response.content else None


def _key() -> str:
    return "smoke-" + uuid.uuid4().hex


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    loggers = [logging.getLogger(name) for name in ("httpx", "httpcore")]
    levels = [logger.level for logger in loggers]
    for logger in loggers:
        logger.setLevel(logging.WARNING)                              # their INFO lines hold signed URLs
    env = cli_console._settings(LIVE_ENV)
    port = cli_console._integer(env, "DSA_API_PORT", 1, 65535, 8794)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        for logger, level in zip(loggers, levels, strict=True):
            logger.setLevel(level)


@pytest.fixture(scope="module")
def console(base_url: str) -> Iterator[httpx.Client]:
    """A Bearer client, signed in as `dsa console open` signs in (section 2.8)."""
    env = cli_console._settings(LIVE_ENV)
    k_local = tag_key.derive(tag_key.read_tag_key(env), tag_key.LOCAL)
    owner = cli_console._integer(env, "DSA_TELEGRAM_ALLOWED_USER_ID", 1, None, None)
    init = auth.sign_init_data({"auth_date": int(time.time()), "dsa_local": 1, "user": {"id": owner}}, k_local)
    del k_local, env
    response = httpx.post(base_url + "/api/session", headers={"Authorization": "tma " + init}, timeout=30)
    del init
    token = _expect(response, 201, "sign-in")["token"]
    del response
    client = httpx.Client(base_url=base_url, headers={"Authorization": "Bearer " + token}, timeout=30)
    del token
    with client:
        yield client


@pytest.fixture(scope="module")
def anonymous(base_url: str) -> Iterator[httpx.Client]:
    """No Authorization: a signed URL alone (section 7.4)."""
    with httpx.Client(base_url=base_url, timeout=30) as client:
        yield client


@pytest.fixture(scope="module")
def truths() -> dict[str, Any]:
    return json.loads((SESSION_DIR / "truths.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def project(console: httpx.Client) -> str:
    cards = _expect(console.get("/api/projects"), 200, "GET /api/projects")["projects"]
    wanted = os.environ.get("DSA_SMOKE_PROJECT")
    card = next((c for c in cards if (c["project_id"] == wanted if wanted else c["default"])), None)
    if card is None:
        pytest.fail("no such project: set DSA_SMOKE_PROJECT to a listed project, or a default project", pytrace=False)
    if card["data_policy"] == "local_only":
        pytest.fail("the smoke project's data_policy is local_only: section 4 withholds its result.json downloads and its "
                    "uploads' file.ref; pick a cloud_ok or redacted project with DSA_SMOKE_PROJECT", pytrace=False)
    return card["project_id"]


def _command(console: httpx.Client, command_id: int, what: str) -> dict[str, Any]:
    deadline = time.monotonic() + COMMAND_WAIT_S
    while True:
        view = _expect(console.get(f"/api/commands/{command_id}"), 200, f"{what}: GET /api/commands")
        if view["status"] == "done":
            return view
        if view["status"] == "rejected":
            pytest.fail(f"{what}: the command was rejected, result.code {(view['result'] or {}).get('code')}", pytrace=False)
        if time.monotonic() > deadline:
            pytest.fail(f"{what}: the command is still {view['status']} after {COMMAND_WAIT_S:.0f} s", pytrace=False)
        time.sleep(POLL_S)


def _upload(console: httpx.Client, path: Path, project: str) -> tuple[str, dict[str, Any]]:
    data = path.read_bytes()
    body = {"file_name": path.name, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "project_id": project,
            "staged": True}                         # its start_run follows: no data card run (M7 section 32, 2026-11-26)
    out = _expect(console.post("/api/uploads", json=body, headers={"Idempotency-Key": _key()}), 201, "POST /api/uploads")
    uid, chunk = out["upload_id"], out["chunk_bytes"]
    for offset in range(out["received"], len(data), chunk):
        _expect(console.put(f"/api/uploads/{uid}/chunk", params={"offset": offset}, content=data[offset:offset + chunk],
                            headers={"Content-Type": "application/octet-stream"}), 200, "PUT chunk")
    accepted = _expect(console.post(f"/api/uploads/{uid}/finish"), 202, "POST finish")
    _command(console, accepted["command_id"], "the upload's ingest")
    return uid, _expect(console.get(f"/api/uploads/{uid}"), 200, "GET /api/uploads")


def _value(item: dict[str, Any], answer: str) -> str:
    if not item["options"]:
        return answer
    for option in item["options"]:
        if answer in (option["id"], option["label"]):
            return option["id"]
    pytest.fail(f"question {item['name']}: no option matches its answer", pytrace=False)


def _decide(console: httpx.Client, waiting: dict[str, Any], answers: dict[str, str]) -> None:
    if waiting["object"] == "gate":
        gate = _expect(console.get(f"/api/gates/{waiting['id']}"), 200, "GET a gate")
        if gate["kind"] != "plan":
            pytest.fail(f"an unexpected gate of kind {gate['kind']}", pytrace=False)
        body = {"action": "approve", "payload_sha256": gate["payload_sha256"]}
    else:
        batch = _expect(console.get(f"/api/gates/{waiting['id']}"), 200, "GET a question batch")
        values = {}
        for item in batch["items"]:
            if item["status"] != "open" or item["hidden"]:
                continue
            short = item["name"].rsplit(".", 1)[-1]
            if short not in answers:
                pytest.fail(f"an unknown question {item['name']}: not answered (never guessed)", pytrace=False)
            values[item["name"]] = _value(item, answers[short])
        if not values:
            return
        body = {"action": "answer", "values": values}
    accepted = _expect(console.post(f"/api/gates/{waiting['id']}", json=body, headers={"Idempotency-Key": _key()}), 202,
                       f"POST a {waiting['object']} decision")
    _command(console, accepted["command_id"], f"the {waiting['object']} decision")


def _run(console: httpx.Client, uid: str, project: str, text: str, answers: dict[str, str]) -> dict[str, Any]:
    body = {"text": text, "project_id": project, "uploads": [uid]}
    accepted = _expect(console.post("/api/runs", json=body, headers={"Idempotency-Key": _key()}), 202, "POST /api/runs")
    _command(console, accepted["command_id"], "start_run")
    run, decided = accepted["run_id"], set()
    deadline = time.monotonic() + RUN_WAIT_S
    while time.monotonic() < deadline:
        response = console.get(f"/api/runs/{run}")
        if response.status_code != 404:                               # 404 until the pump has applied start_run
            detail = _expect(response, 200, "GET /api/runs")
            status = detail["run"]["status"]
            if status == "completed":
                return detail
            if status in ("failed", "cancelled"):
                pytest.fail(f"the run ended {status}; banners {sorted(detail['banners'])}", pytrace=False)
            for waiting in detail["waiting"]:
                if waiting["id"] not in decided:
                    _decide(console, waiting, answers)
                    decided.add(waiting["id"])
        time.sleep(POLL_S)
    pytest.fail(f"the run did not complete within {RUN_WAIT_S:.0f} s", pytrace=False)


def _result(console: httpx.Client, anonymous: httpx.Client, detail: dict[str, Any]) -> dict[str, Any]:
    refs = [o["ref"] for step in detail["steps"] for o in step["outputs"] if o["kind"] == "result.json"]
    if not refs:
        pytest.fail("the run has no result.json output", pytrace=False)
    view = _expect(console.get(f"/api/artifacts/{refs[-1]}"), 200, "GET /api/artifacts")
    if view["download_url"] is None:
        pytest.fail(f"result.json has no download_url; withheld {view['withheld']}", pytrace=False)
    try:
        response = anonymous.get(view["download_url"])
    except httpx.HTTPError as err:
        pytest.fail(f"the signed download failed: {type(err).__name__}", pytrace=False)
    _expect(response, 200, "the signed download")
    try:
        return json.loads(response.content)
    except ValueError:
        pytest.fail("result.json is not JSON", pytrace=False)


def _keys(result: dict[str, Any], *names: str) -> None:
    missing = [n for n in names if n not in result]
    if missing:
        pytest.fail(f"result.json lacks {missing}; its keys are {sorted(result)}", pytrace=False)


def _check_upload(out: dict[str, Any], truth: dict[str, Any], name: str) -> None:
    if "file.ref" in out["withheld"]:
        return                                                        # withheld under section 4: nothing to compare
    if not (out["file"] or {}).get("ref", "").endswith(truth["sha256"]):
        pytest.fail(f"{name}: UploadOut.file.ref does not carry the file's sha256 from truths.json", pytrace=False)


def test_01_sales_plots_twelve_months_from_1100_to_2200(console, anonymous, project, truths):
    name, truth = "01-sales.csv", truths["01-sales.csv"]
    uid, out = _upload(console, SESSION_DIR / name, project)
    _check_upload(out, truth, name)
    result = _result(console, anonymous, _run(console, uid, project, TEXTS[name], ANSWERS[name]))
    _keys(result, "x_values", "values", "y_min", "y_max")
    x, y, tolerance = result["x_values"], result["values"], truth["tolerance"]
    checks = {"len(x_values)": len(x) == truth["n_points"], "x_values ascending": x == sorted(x),
              "values[0]": abs(y[0] - truth["y_first"]) <= tolerance, "values[-1]": abs(y[-1] - truth["y_last"]) <= tolerance,
              "y_min": abs(result["y_min"] - truth["y_min"]) <= tolerance,
              "y_max": abs(result["y_max"] - truth["y_max"]) <= tolerance}
    if failed := [k for k, ok in checks.items() if not ok]:
        pytest.fail(f"{name}: result.json differs from truths.json at {failed}", pytrace=False)


def test_02_a_vs_b_is_a_paired_t_test_with_the_known_mean_difference(console, anonymous, project, truths):
    name, truth = "02-a-vs-b.csv", truths["02-a-vs-b.csv"]
    uid, out = _upload(console, SESSION_DIR / name, project)
    _check_upload(out, truth, name)
    result = _result(console, anonymous, _run(console, uid, project, TEXTS[name], truth["answers"]))
    _keys(result, "method_used", "mean_difference")
    checks = {"method_used": result["method_used"] == truth["test"] and result["method_used"] != truth["must_not"],
              "mean_difference": abs(result["mean_difference"] - truth["mean_difference_B_minus_A"]) <= truth["tolerance"]}
    if failed := [k for k, ok in checks.items() if not ok]:
        pytest.fail(f"{name}: result.json differs from truths.json at {failed}", pytrace=False)
