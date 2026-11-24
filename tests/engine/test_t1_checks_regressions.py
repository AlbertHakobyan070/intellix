# ruff: noqa: E501, F401, F811
"""M5b Revision 15: the live T1 checks regressions, end to end on the shipped stats cookbooks (pg).

R1 is run 6266A3: the real `SandboxChecks` (not tests/engine/test_t1_flow.py's `PassingKernel`) against a sandboxd fake that refuses
every `:checks` execute as the deployed sandboxd m4-a997665 does (its `ExecuteRequest.session` pattern has no `:checks` suffix, and
its guard turns the `ValidationError` into `422 bad_request`). The round cannot run, so the attempt ends `error` at once (ruling 1b):
no fix round, no retry, one owner question, and the round's reservation is charged to the run and released (ruling 2).

Hermetic: no Docker, no network, no real LLM; the stack, the scripted LLM and the kernel fake are test_t1_flow's.
"""
from __future__ import annotations

from functools import partial

import httpx

from ds_agents.engine import orchestrator
from tests.engine.test_t1_flow import (
    HYP,
    REAL_PARAMS,
    Llm,
    analyst_script,
    classification,
    engines_file,
    serve_kernel,
    stack,
)

REAL_PRODUCTION_DEPS = orchestrator.production_deps          # before any test patches it
CSV = "arm,y\n" + "".join(f"{'a' if i % 2 else 'b'},{i * 1.5 + 2}\n" for i in range(14))
ANALYZE = "stats.hypothesis_test.analyze"
REFUSAL = {"code": "bad_request", "message": "the request failed validation: session"}


async def test_r1_6266a3_a_checks_round_the_old_sandboxd_refuses_ends_the_attempt_error_with_one_question(stack, monkeypatch):
    s = await stack("real", llm_=Llm([classification(HYP, params=REAL_PARAMS)], turns=analyst_script()), start=False)
    monkeypatch.setattr(orchestrator, "production_deps", partial(REAL_PRODUCTION_DEPS, acomplete=s.llm))
    scripted = s.sd._execute

    def a997665(kernel_id: str, body: dict) -> httpx.Response:
        if body.get("session", "").endswith(":checks"):                 # before a scripted execute is consumed
            return httpx.Response(422, json=REFUSAL)
        return scripted(kernel_id, body)
    s.sd._execute = a997665
    await s.start()
    await s.set_policy("cloud_ok")
    await serve_kernel(s, CSV, "  arm    y\n0   b  2.0\n")
    result = await s.ingest("data.csv", CSV, "is the difference between the arms real?")
    assert result["status"] == "done", result
    run = result["run_id"]

    asked = await s.until("SELECT question FROM core.questions WHERE run_id = %s", (run,), bool, timeout=90,
                          what="the owner's question")
    attempts = await s.sql("SELECT attempt, status, error->>'failure', error->>'message' FROM core.step_attempts "
                           "WHERE run_id = %s AND step_id = %s ORDER BY attempt", (run, ANALYZE))
    assert [a[:3] for a in attempts] == [(1, "failed", "error")], await s.diagnose(run)
    assert attempts[0][3].startswith("checks_kernel_unavailable: sandbox_error bad_request"), attempts[0][3]
    assert s.llm.roles.count("code.write") == 3                         # exec, write, submit: no fix-round turn
    assert asked == [(f"Step {ANALYZE} failed (error). Retry, skip or abort?",)]

    journal = await s.sql("SELECT call_key FROM core.journal WHERE run_id = %s AND name = 'checks.kernel'", (run,))
    assert len(journal) == 1                                            # one round, then the attempt ended
    ledger = await s.sql("SELECT step_id, phase FROM core.ledger WHERE call_key = %s ORDER BY id", (journal[0][0],))
    assert ledger and all(step is None for step, _ in ledger), ledger
    assert "commit" not in {phase for _, phase in ledger}, ledger
