"""M3b live check L1 (docs/contracts/M3b.md section 13): a real model drives the step runtime, for real money.

One fixture `agent_task` (artifact.write, then submit) on the shipped engines file's active profile, through the real
`PlanProgram`, `Worker`, facade, Anthropic driver and API, on a throwaway database cloned by the repo's test fixtures (the server
is refused if it has the dev database). Pass: two or more turns; Anthropic accepts the replayed blocks; byte-compare holds on the
journaled requests; the run costs what the ledger says.

Money: one invocation is one run, at most `CAP_USD`. The run's and the step's budgets hold it at each reservation; `Capped` holds
it at each request to the API, facade retries included (a truncated turn asks for twice the tokens), by refusing any request whose
worst case would pass the cap. No step retries. ponytail: a server-side fallback to a dearer model is outside the worst case.

Keys: `.env` is loaded into this process only. Every line goes through `say`, which refuses a line holding a secret's value.

Run from anywhere, with TMPDIR, TEMP and TMP set where the charter and the passfile may go:
    uv run python scripts/live_m3b_l1.py                exit 0 on pass, 1 on fail
    uv run python scripts/live_m3b_l1.py --frontier     the same on the profile's frontier engine, which always thinks: the role's
                                                        engine returned no thinking block, and this replays them for real
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import sys
import tempfile
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from psycopg.types.json import Jsonb

from ds_agents import llm
from ds_agents.engine.plan_program import PlanProgram
from ds_agents.engine.runtime import RuntimeDeps, est_tokens
from ds_agents.engines import registry
from ds_agents.engines.drivers import DriverError
from ds_agents.plan.canonical import jcs
from ds_agents.plan.catalogue import Catalogue
from ds_agents.plan.ir import ArtifactContract, Budget, GatePolicy, Pins, PlanRevision, RetryPolicy, Step, ToolGrant
from ds_agents.redact import secret_values

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))                   # the fixtures live in tests/, which the editable install does not expose
from tests.db import pg_support  # noqa: E402
from tests.engine.support import Env  # noqa: E402

CAP_USD = 0.05
TOKENS = 4000                                   # the step's tokens: with the cap, room for a third turn if the model needs one
FRONTIER_TOKENS = 2200                          # the most whose first reservation fits the cap at the frontier engine's price
ROLE = "specialist.reason"                     # what the runtime picks for a step with no sandbox grant
RUN_TIMEOUT_S = 300
GOAL = ('Compute 17 * 23. Write the JSON object {"product": <the answer>} to the output named result with artifact.write, using '
        'its json argument and the media type application/json. Then submit that output, with one claim of kind "number" that '
        "states the product and cites the artifact you wrote as its source.")
CHARTER = "You are the analyst. You do exactly what the step asks, and you reply only as the turn protocol says."
TERMINAL = ("completed", "failed", "cancelled")


def say(line: str) -> None:
    for name, value in secret_values().items():
        if value in line:
            raise RuntimeError(f"a report line holds the value of {name}; refused to print it")
    print(line, flush=True)


class Capped:
    """The real driver behind the hard stop; it keeps what really went to the API and what really came back."""

    def __init__(self, real: Any) -> None:
        self.real, self.spent = real, 0.0
        self.calls: list[dict[str, Any]] = []

    def complete(self, engine: Any, provider: Any, messages: list[dict], *, temperature: float | None, max_tokens: int | None,
                 json_mode: bool) -> Any:
        price = registry.price_for(provider.name, engine.model)
        if price is None or max_tokens is None:
            raise DriverError(f"L1: {engine.model} at max_tokens {max_tokens} has no worst case, so the cap cannot hold",
                              kind="config")
        worst = (est_tokens(json.dumps(messages)) * price.input_per_mtok + max_tokens * price.output_per_mtok) / 1_000_000
        if self.spent + worst > CAP_USD:
            raise DriverError(f"L1 cap: {self.spent:.6f} spent + {worst:.6f} worst case passes {CAP_USD}", kind="config")
        sent = copy.deepcopy(messages)
        resp = self.real.complete(engine, provider, messages, temperature=temperature, max_tokens=max_tokens, json_mode=json_mode)
        raw, u = resp.raw, resp.raw.usage
        tokens = {"prompt_tokens": u.input_tokens, "completion_tokens": u.output_tokens,
                  "cache_read_tokens": u.cache_read_input_tokens or 0, "cache_write_tokens": u.cache_creation_input_tokens or 0}
        priced = registry.price_for(provider.name, raw.model) is not None
        usd = llm.price(provider.name, raw.model if priced else engine.model, tokens)
        self.spent += usd
        self.calls.append({"messages": sent, "content": resp.content, "stop": raw.stop_reason, "model": raw.model,
                           "tokens": tokens, "usd": usd, "priced": priced, "text": resp.text, "max_tokens": max_tokens})
        return resp


def fixture_plan(run: str, snapshot_sha: str, tokens: int) -> PlanRevision:
    step = Step(id="l1.work", title="Write the result", kind="agent_task", agent="analyst",
                tools=(ToolGrant(name="artifact.write", level="L1"),), side_effect_max="L1",
                outputs=(ArtifactContract(name="result", kind="result.json"),),
                budget=Budget(usd=CAP_USD, tokens=tokens, wall_s=RUN_TIMEOUT_S, tool_calls=4),
                retry=RetryPolicy(max_attempts=1), on_exhausted="abort")
    return PlanRevision(run_id=run, project="demo", revision=1, parent_revision=None, reason="fixture", tier="T2", goal=GOAL,
                        success_criteria=(), data_policy="cloud_ok",
                        pins=Pins(engines_snapshot=snapshot_sha, cookbooks=(), skills=(), tables=(), images=(), seed_root=1),
                        params={}, inputs=(), budgets=Budget(usd=CAP_USD, tokens=tokens, wall_s=RUN_TIMEOUT_S, tool_calls=4),
                        policy=GatePolicy(auto_approve_max_usd=CAP_USD), preregistration=None, steps=(step,))


def byte_compare(turns: list[tuple[dict, dict]]) -> list[str]:
    """Section 6.6 over (journaled request, journaled reply) per turn: each turn's messages are the first messages of the next,
    byte for byte under JCS, and the message after them is the reply, verbatim."""
    problems = []
    for k, ((a, reply), (b, _)) in enumerate(zip(turns, turns[1:], strict=False), 1):
        ma, mb = a["messages"], b["messages"]
        if a["conversation"] != b["conversation"]:
            problems.append(f"turn {k + 1} opened conversation {b['conversation']}: nothing was replayed")
            continue
        if len(mb) <= len(ma):
            problems.append(f"turn {k + 1} has {len(mb)} messages, turn {k} had {len(ma)}")
            continue
        problems += [f"message {i} of turn {k} changed in turn {k + 1}" for i, m in enumerate(ma) if jcs(m) != jcs(mb[i])]
        if jcs(mb[len(ma)]) != jcs({"role": "assistant", "content": reply["content"] or reply["text"]}):
            problems.append(f"turn {k + 1} does not replay the reply of turn {k} verbatim")
    return problems


def _self_check() -> None:
    """The byte-compare can fail: a mutated earlier message and a reply not replayed verbatim are each caught."""
    first = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    block = [{"type": "thinking", "thinking": "t", "signature": "x"}, {"type": "text", "text": "{}"}]
    good = [*first, {"role": "assistant", "content": block}, {"role": "user", "content": "r"}]
    reply = {"content": block, "text": "{}"}
    turn = (dict(messages=first, conversation=1), reply)
    assert byte_compare([turn, (dict(messages=good, conversation=1), reply)]) == []
    mutated = [{"role": "system", "content": "s2"}, *good[1:]]
    assert "changed" in byte_compare([turn, (dict(messages=mutated, conversation=1), reply)])[0]
    bare = [*first, {"role": "assistant", "content": "{}"}, {"role": "user", "content": "r"}]
    assert "verbatim" in byte_compare([turn, (dict(messages=bare, conversation=1), reply)])[0]


def _describe(action: dict) -> str:
    if action["type"] == "act":
        return "act [" + ", ".join(c["tool"] for c in action["calls"]) + "]"
    return f"submit outputs={[o['name'] for o in action['outputs']]} claims={len(action['claims'])}"


async def report(env: Env, run: str, capped: Capped, frontier: bool) -> list[str]:
    """Print what happened; the pass conditions that did not hold."""
    problems: list[str] = []
    ((status,),) = await env.sql("SELECT status FROM core.runs WHERE id = %s", (run,))
    attempts = await env.sql("SELECT attempt, status, outputs, error FROM core.step_attempts WHERE run_id = %s ORDER BY attempt",
                             (run,))
    say(f"run: {status}; attempts: {[(a, s) for a, s, _, _ in attempts]}")
    for _, _, _, error in attempts:
        if error:
            say(f"attempt error: {ascii(str(error))}")
    if status != "completed":
        problems.append(f"the run is {status}")

    say(f"API calls ({len(capped.calls)}):")
    for i, c in enumerate(capped.calls, 1):
        blocks = [b["type"] for b in c["content"] or ()]
        say(f"  {i}. {c['model']} stop={c['stop']} blocks={blocks} max_tokens={c['max_tokens']} {c['tokens']} usd={c['usd']:.8f}")
        say(f"     text: {ascii(c['text'][:300])}")
        problems += [f"API call {i}: served model {c['model']} has no price"] * (not c["priced"])

    records: dict[int, list[dict]] = {}
    for seq, data in await env.sql("SELECT call_seq, data FROM core.events WHERE run_id = %s AND kind = 'llm.call' ORDER BY seq",
                                   (run,)):
        records.setdefault(seq, []).append(data)
    turns: list[tuple[dict, dict]] = []
    say("journal:")
    for seq, kind, name, row_status, issues, req_sha, resp_sha, error in await env.sql(
            "SELECT call_seq, kind, name, status, issue_count, request_sha256, response_sha256, error FROM core.journal "
            "WHERE run_id = %s ORDER BY call_seq", (run,)):
        reply = json.loads(env.blobs.blobs[resp_sha]) if resp_sha else None
        if kind != "llm":
            say(f"  seq {seq} {kind} {name}: {row_status}" + (f" error={ascii(str(error))}" if error else ""))
            continue
        request = json.loads(env.blobs.blobs[req_sha])
        action = _describe(reply["parsed"]) if reply else f"none, error={ascii(str(error))}"
        say(f"  seq {seq} turn {len(turns) + 1 if reply else '-'} conversation {request['conversation']}: {row_status}, "
            f"issues {issues}: {action}")
        for r in records.get(seq, ()):
            say(f"      attempt {r['attempt']}: ok={r['ok']} finish={r['finish_reason']!r} retry={r['retry_reason']!r} "
                f"in={r['prompt_tokens']} out={r['completion_tokens']} thinking={r['reasoning_tokens']} "
                f"cache_read={r['cache_read_tokens']} cache_write={r['cache_write_tokens']} usd={r['usd']:.8f}"
                + (f" error={ascii(r['error'])}" if r["error"] else ""))
        if reply:
            turns.append((request, reply))

    if len(turns) < 2:
        problems.append(f"{len(turns)} turn(s), the check needs two or more")
    compared = byte_compare(turns)
    problems += compared
    for k, (request, reply) in enumerate(turns, 1):
        if not any(jcs(c["messages"]) == jcs(request["messages"]) for c in capped.calls):
            problems.append(f"the journaled request of turn {k} is not what went to the API")
        if not any(jcs(c["content"]) == jcs(reply["content"]) for c in capped.calls):
            problems.append(f"the journaled reply of turn {k} is not what the API returned")
    say(f"byte-compare over {len(turns)} journaled requests: {'holds' if turns and not compared else compared or 'no turns'}")
    last = turns[-1][0]["messages"] if turns else []
    replayed = [[b["type"] for b in m["content"]] for m in last if isinstance(m["content"], list)]
    say(f"replayed assistant blocks in the last request, all accepted by the API with a reply: {replayed}")
    thinking = sum(t in ("thinking", "redacted_thinking") for blocks in replayed for t in blocks)
    say(f"thinking blocks replayed: {thinking}")
    problems += ["the frontier engine replayed no thinking block"] * (frontier and thinking == 0)

    kinds = Counter(k for k, _ in await env.events(run))
    say(f"events: {dict(sorted(kinds.items()))}")
    for kind in ("service.degraded", "step.continued"):
        problems += [f"{kinds[kind]} {kind} event(s)"] * (kinds[kind] > 0)

    ((ledger, estimated),) = await env.sql("SELECT coalesce(sum(qty), 0), coalesce(bool_or(estimated), false) FROM core.ledger "
                                           "WHERE run_id = %s AND kind = 'llm_usd' AND phase = 'commit'", (run,))
    ((still_open,),) = await env.sql("SELECT count(*) FROM core.ledger_open WHERE run_id = %s", (run,))
    usage_usd = Decimal(str(round(capped.spent, 8)))
    say(f"cost: ledger {ledger:.8f} USD (estimated={estimated}, open reservations {still_open}); "
        f"provider usage at the file's prices {usage_usd:.8f} USD; cap {CAP_USD} USD")
    if abs(ledger - usage_usd) > Decimal("0.000001"):
        problems.append(f"the ledger says {ledger}, the provider's usage comes to {usage_usd}")
    problems += ["the ledger holds an estimate"] * bool(estimated) + [f"{still_open} open reservation(s)"] * (still_open > 0)
    if ledger > Decimal(str(CAP_USD)):
        problems.append(f"the ledger passed the cap: {ledger}")

    for _, _, outputs, _ in attempts:
        for entry in outputs or ():
            say(f"output {entry['name']}: {ascii(env.blobs.blobs[entry['sha256']][:200].decode('utf-8', 'replace'))}")
    stored = [*env.blobs.blobs.values(), *[str(d).encode() for _, d in await env.events(run)]]
    leaked = [name for name, value in secret_values().items() if any(value.encode() in body for body in stored)]
    say(f"secrets in the journal bodies and events: {leaked or 'none'}")
    problems += [f"the value of {name} is in the journal or the events" for name in leaked]
    return problems


async def check(dsn: str, tmp: Path, frontier: bool) -> list[str]:
    cfg = registry.load_config_sync([ROOT / "ds_agents_engines.json"])     # the shipped file only, no local overlay
    snapshot = await registry.validate_active(cfg)
    if frontier:
        engine = cfg.profiles[cfg.active_profile].tiers["frontier"]
        snapshot.roles[ROLE] = snapshot.roles[ROLE].model_copy(update={"primary": engine})
    primary = snapshot.roles[ROLE].primary
    say(f"profile {snapshot.profile}; role {ROLE}: {primary.provider}/{primary.model} effort={primary.effort} "
        f"grounding={snapshot.roles[ROLE].grounding}")
    (tmp / "charters").mkdir()
    (tmp / "charters" / "analyst.md").write_text(CHARTER, encoding="utf-8")
    capped = Capped(llm._DRIVERS["anthropic"])
    llm._DRIVERS["anthropic"] = capped
    deps = RuntimeDeps(catalogue=Catalogue(cookbooks={}, packs={}, tables={}, checks={}, schema_ids=frozenset(), issues=()),
                       content_root=tmp, charters_dir=tmp / "charters")
    assert deps.acomplete is llm.acomplete
    data = json.dumps(snapshot.model_dump(mode="json", exclude={"resolved_at"})).encode()
    sha = hashlib.sha256(data).hexdigest()
    env = Env(dsn)
    env.blobs.blobs[sha] = data
    tokens = FRONTIER_TOKENS if frontier else TOKENS
    run, _ = await env.plan_run(1, lambda r: fixture_plan(r, sha, tokens), notify=False)
    await env.sql("UPDATE core.runs SET engines_snapshot = %s, engines_profile = %s, budget = %s WHERE id = %s",
                  (f"art://demo/sha256/{sha}", snapshot.profile, Jsonb({"llm_usd": CAP_USD}), run))
    try:
        await env.worker("w-l1", PlanProgram(deps))
        try:
            await env.until("SELECT status FROM core.runs WHERE id = %s", (run,), lambda r: r[0][0] in TERMINAL, RUN_TIMEOUT_S,
                            f"{run} to end", poll_s=0.5)
        except AssertionError as error:      # the report below shows how far it got, and fails on the status
            say(str(error))
    finally:
        await env.close()
    return await report(env, run, capped, frontier)


def main() -> int:
    _self_check()
    os.chdir(ROOT)
    load_dotenv(".env")
    for name in pg_support.live_db_env():    # .env names the owner's database: nothing below may reach it
        del os.environ[name]
    with tempfile.TemporaryDirectory(prefix="dsa-l1-") as tmp_dir:
        tmp = Path(tmp_dir)
        url = os.environ.get("DSA_TEST_PG_URL")
        server = pg_support.server_from_url(url, tmp) if url else pg_support.server_from_container(tmp, say)
        pg_support.wait_ready(server)
        pg_support.refuse_dev(server)
        template = pg_support.build_template(server)
        name = pg_support.new_name()
        try:
            dsn = pg_support.create_database(server, name, template=template)
            loop = asyncio.SelectorEventLoop if sys.platform == "win32" else None   # psycopg's async mode needs it on Windows
            problems = asyncio.run(check(dsn, tmp, "--frontier" in sys.argv), loop_factory=loop)
        finally:
            pg_support.drop_database(server, name)
            pg_support.drop_database(server, template)
    for problem in problems:
        say(f"FAIL: {ascii(problem)}")
    say("L1 PASS" if not problems else f"L1 FAIL ({len(problems)})")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
