# ruff: noqa: E501
"""M4-7w: the T1 wiring (docs/contracts/M4b.md sections 3, 9, 11, 11.2, 12; Revisions 17 and 18): `orchestrator.production_deps`,
what `serve()` registers, and the T1 path end to end.

Hermetic, no Docker, no network, no real LLM. The first group needs no database. The `pg` group runs the real `serve()` over a
throwaway database: its pump, its `Worker` over `PlanProgram` over `production_deps` and `IntakeProgram`, its publisher; the owner
is the `core.commands` table (start_run, ingest, answer, gate_decision). The LLM is a scripted `acomplete` injected in place of
`llm.acomplete` (the planted-PII flow under `local_only` uses the real one over a recording driver, so the cloud driver's call
count is what is asserted). The sandbox is sandboxd's routes behind `httpx.MockTransport` (`FakeSandboxd` of the M4-5 tests);
a kernel is faked by what the fake returns: the profile the real `dsa_kernel.profile` wrote on the host and outputs masked by
`dsa_kernel.pii.mask` over `tests/policy/fake_pii.py`.

Cookbooks: the shipped T1 cookbooks are `draft` until B9's commit, so a flow that needs one builds its catalogue from a copy with
the status set (`REAL`), or from the fixture tree of `test_intake_t1` (`FIX`: a stand-in `stats.hypothesis_test` with a select step
and an analyst step, `stats.ab_test` made T1, `db.asks_first`).
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import secrets
import shutil
import signal
import time
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from psycopg.types.json import Jsonb

from ds_agents import llm
from ds_agents.artifacts.cas import LocalCas
from ds_agents.checks.models import CheckResult
from ds_agents.checks.runner import CheckRunner
from ds_agents.db.pool import connect
from ds_agents.engine import effects, gates, orchestrator
from ds_agents.engine.orchestrator import OrchestratorConfig, serve
from ds_agents.engine.runtime import WITHHELD
from ds_agents.payloads import Ingest, ProbeResult
from ds_agents.policy.data_policy import DataPolicyFilter
from ds_agents.sandboxd.client import SandboxClient
from ds_agents.sandboxd.contract import ImagePinFile
from ds_agents.services import profiler as pf
from ds_agents.tools import registry as tools
from ds_agents.tools import sandbox_tools as st
from tests.agents.test_intake_t1 import AB, ASKS, HYP, build_tree
from tests.conftest import TEST_CONFIG
from tests.events.support import record
from tests.policy import fake_pii
from tests.tools.test_sandbox_tools import IMAGE_DIGEST, FakeSandboxd

pytest.importorskip("numpy")  # dsa_kernel.profile needs the `checks` extra; CI installs only `dev`
pytest.importorskip("pandas")
pytest.importorskip("scipy")
import dsa_kernel.profile as kprofile  # noqa: E402

ROOT = Path(__file__).parents[2]
GIB = 1 << 30
SENTINEL = ("7319.8642", "ZQX-SENTINEL-41")
PLANTED = (fake_pii.PLANTED_EMAIL, fake_pii.PLANTED_PHONE, fake_pii.PLANTED_NAME)
PLANTED_CSV = ("name,email,phone,arm,y\n"
               + "".join(f"{fake_pii.PLANTED_NAME if i == 0 else 'Row ' + str(i)},{fake_pii.PLANTED_EMAIL if i == 0 else f'u{i}@x.org'},"
                         f"{fake_pii.PLANTED_PHONE if i == 0 else '+1 555 010 77' + str(10 + i)},{'a' if i % 2 else 'b'},{i * 1.5 + 2}\n"
                         for i in range(14)))
SENTINEL_CSV = (ROOT / "tests" / "policy" / "sentinel.csv").read_text(encoding="utf-8")
PROFILER_VERSION = kprofile.__version__


def quiet_probes() -> dict[str, ProbeResult]:
    return {}


# --- no database: production_deps ---------------------------------------------------------------------------------------------


@pytest.fixture
def fresh_tools(monkeypatch):
    """A tool table and a once-guard of their own, so the registrations of this test are the first of the process."""
    monkeypatch.setattr(tools, "_IMPLS", dict(tools._IMPLS))
    for name in ("sandbox.exec", "profiler.profile"):
        tools._IMPLS.pop(name, None)


def test_production_deps_injects_the_real_filter_the_timeout_and_the_acomplete(fresh_tools):
    async def mine(*a, **k):
        raise AssertionError

    catalogue = SimpleNamespace(cookbooks={})
    deps = orchestrator.production_deps(catalogue=catalogue, acomplete=mine, question_timeout_s=7200)
    assert isinstance(deps.egress_filter, DataPolicyFilter)
    assert (deps.catalogue, deps.acomplete, deps.question_timeout_s) == (catalogue, mine, 7200)
    assert orchestrator.production_deps(catalogue=catalogue).acomplete is llm.acomplete
    assert orchestrator.production_deps(catalogue=catalogue).question_timeout_s == 14400


@pytest.mark.parametrize("policy", ["cloud_ok", "redacted", "local_only"])
def test_the_injected_filter_never_withholds_for_a_missing_filter_under_any_policy(fresh_tools, policy):
    deps = orchestrator.production_deps(catalogue=SimpleNamespace(cookbooks={}))
    out = deps.egress_filter.filter_text("hello", data_policy=policy, source="tables.evaluate")
    assert WITHHELD not in out and "egress_filter_missing" not in out


def test_the_t1_policy_context_fails_closed_on_retention_so_no_retaining_model_is_ever_bound(test_config):
    """V016: a T1 compile never binds a model that retains data, until intake reads the project's own ``no_retention``."""
    assert orchestrator._policy_context().no_retention is True


def test_production_deps_registers_the_tools_once_and_a_second_call_registers_nothing_twice(fresh_tools):
    cat = SimpleNamespace(cookbooks={})
    assert tools.implementation("sandbox.exec") is None and tools.implementation("profiler.profile") is None
    orchestrator.production_deps(catalogue=cat)
    first = (tools.implementation("sandbox.exec"), tools.implementation("profiler.profile"))
    assert first[0] is st.SANDBOX_EXEC and first[1] is pf.PROFILE
    orchestrator.production_deps(catalogue=cat)                      # tools.register raises on a repeat: this must not
    assert (tools.implementation("sandbox.exec"), tools.implementation("profiler.profile")) == first


def test_a_registration_that_fails_midway_is_reported_again_not_masked_by_a_duplicate_and_the_retry_completes(fresh_tools, monkeypatch):
    cat = SimpleNamespace(cookbooks={})
    real = pf.register

    def broken():
        raise RuntimeError("profiler registration failed")

    monkeypatch.setattr(pf, "register", broken)
    for _ in range(2):                                              # the same original error each time, never "already registered"
        with pytest.raises(RuntimeError, match="profiler registration failed"):
            orchestrator.production_deps(catalogue=cat)
    monkeypatch.setattr(pf, "register", real)
    orchestrator.production_deps(catalogue=cat)
    assert tools.implementation("sandbox.exec") is st.SANDBOX_EXEC and tools.implementation("profiler.profile") is pf.PROFILE


def test_production_deps_does_no_io_and_builds_no_sandbox_client(fresh_tools, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("I/O or a client during production_deps")

    monkeypatch.setattr(SandboxClient, "__init__", boom)
    monkeypatch.setattr("builtins.open", boom)
    monkeypatch.setattr(Path, "read_text", boom)
    monkeypatch.setattr(Path, "read_bytes", boom)
    monkeypatch.setattr("socket.socket.connect", boom)
    monkeypatch.setattr(st, "_CLIENT", None, raising=False)
    orchestrator.production_deps(catalogue=SimpleNamespace(cookbooks={}))
    assert getattr(st, "_CLIENT", None) is None


def test_the_disk_floor_is_read_in_bytes_from_the_environment_default_10_gib():
    assert orchestrator._disk_floor_bytes({}) == 10 * GIB
    assert orchestrator._disk_floor_bytes({"DSA_SANDBOX_DISK_FLOOR_GIB": "2.5"}) == int(2.5 * GIB)
    assert orchestrator._disk_floor_bytes({"DSA_SANDBOX_DISK_FLOOR_GIB": "0"}) == 0
    for bad in ("x", "-1", "nan", "inf"):
        with pytest.raises(orchestrator.OrchestratorExit) as err:
            orchestrator._disk_floor_bytes({"DSA_SANDBOX_DISK_FLOOR_GIB": bad})
        assert err.value.code == 2 and "DSA_SANDBOX_DISK_FLOOR_GIB" in str(err.value)


# --- the stack: serve() over a throwaway database ----------------------------------------------------------------------------


class Llm:
    """`acomplete`: classification replies and analyst turns by role, every call recorded with its messages and policy."""

    def __init__(self, classify=(), turns=(), answer="An answer.") -> None:
        self.classify, self.turns, self.answer = list(classify), list(turns), answer
        self.calls: list[SimpleNamespace] = []

    @property
    def roles(self) -> list[str]:
        return [c.role for c in self.calls]

    def prompts(self, role: str | None = None) -> str:
        return json.dumps([c.messages for c in self.calls if role in (None, c.role)], ensure_ascii=False)

    async def __call__(self, role, messages, *, engines, data_policy, run_id=None, step_id=None, observer=None, validate=None, **kw):
        self.calls.append(SimpleNamespace(role=role, messages=copy.deepcopy(messages), data_policy=data_policy, step_id=step_id))
        if role == "intake.classify":
            body = self.classify.pop(0) if len(self.classify) > 1 else self.classify[0]
            text = json.dumps(body)
        elif role == "chat.answer":
            text = self.answer
        elif role == "util.digest_output":
            text = "digest"
        else:
            item = self.turns.pop(0) if len(self.turns) > 1 else self.turns[0]
            item = item(messages) if callable(item) else item           # a turn that reads the step's contract
            text = item if isinstance(item, str) else json.dumps(item)
        rec = record(role=role)
        if observer is not None:
            observer(rec)
        parsed = validate(text) if validate is not None else llm.NOT_VALIDATED
        return llm.LLMResult(text=text, parsed=parsed, record=rec, records=[rec])


def classification(*candidates: str, tier: str = "T1", params: dict | None = None) -> dict:
    return {"tier": tier, "confidence": 0.9, "route_hints": [], "risk_flags": [],
            "cookbook_candidates": [{"id": c, "score": round(0.9 - 0.1 * n, 1)} for n, c in enumerate(candidates)],
            "params": params or {}}


def sha_of(data: bytes | str) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def write_turn(name: str, text: str, cid: str = "w1") -> dict:
    return {"type": "act", "calls": [{"id": cid, "tool": "artifact.write",
                                      "args": {"name": name, "media_type": "text/markdown", "text": text}}]}


def submit_turn(**texts: str) -> dict:
    return {"type": "submit", "outputs": [{"name": name, "ref": f"art://chat/sha256/{sha_of(text)}"} for name, text in texts.items()]}


def exec_turn(code: str = "print(df.head())") -> dict:
    return {"type": "act", "calls": [{"id": "e1", "tool": "sandbox.exec", "args": {"code": code}}]}


class PassingKernel:
    """The check runner's `KernelChecks` for this file's stack: every pack check of a round passes. The checks run at T1 (M5b
    Revision 10 item 7: `deps.checks` is set for every run), but `FakeSandboxd` runs no check cell, so a real `SandboxChecks` round
    is `checks_output_invalid`; the round itself is tests/tools/test_check_tools.py's. The platform checks run for real."""

    async def run(self, entries, *, ctx, calls, outputs=(), args=None):
        return tuple(CheckResult(check_id=spec.id, status="pass", message="faked kernel round") for spec, _, _ in entries)


def faked_kernel(production_deps):
    """`production_deps` with its `CheckRunner` over `PassingKernel` (see there)."""
    def build(**kw):
        deps = production_deps(**kw)
        return replace(deps, checks=CheckRunner(deps.catalogue, kernel=PassingKernel()))
    return build


class Died(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(f"die({code})")


class Stack:
    """A running `serve()`: DS_AGENTS_HOME under `home` (container view), the content tree at its root, the pin file, an inbox."""

    def __init__(self, dsn: str, home: Path, llm_: Llm, sandboxd: FakeSandboxd) -> None:
        self.dsn, self.home, self.llm, self.sd = dsn, home, llm_, sandboxd
        self.cas = LocalCas(home / "cas")
        self.task: asyncio.Task | None = None
        self.died: list[int] = []
        self.seq = 0

    def die(self, code: int):
        self.died.append(code)
        raise Died(code)

    async def start(self, **kw) -> None:
        args = {"die": self.die, "pump_poll_s": 0.2, "interval_s": 0.3, "stop_grace_s": 5.0, "probes": quiet_probes, **kw}
        config = OrchestratorConfig(self.dsn, self.home / "cas", tag_key=secrets.token_bytes(32))   # M7 §16 item 31
        self.task = asyncio.create_task(serve(config, **args), name="serve")
        await self.until("SELECT 1 FROM core.heartbeats WHERE service = 'orchestrator'", (), bool, what="the first heartbeat")

    async def stop(self) -> None:
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    async def sql(self, query: str, params: tuple = ()) -> list[tuple]:
        async with await connect(self.dsn, autocommit=True) as conn:
            cur = await conn.execute(query, params)
            return await cur.fetchall() if cur.description else []

    async def until(self, query: str, params: tuple, want, timeout: float = 25, what: str = "") -> list[tuple]:
        deadline = time.monotonic() + timeout
        async with await connect(self.dsn, autocommit=True) as conn:
            while True:
                cur = await conn.execute(query, params)
                rows = await cur.fetchall() if cur.description else []
                if want(rows):
                    return rows
                if self.task is not None and self.task.done() and not self.task.cancelled() and self.task.exception() is not None:
                    raise self.task.exception()
                if time.monotonic() > deadline:
                    raise AssertionError(f"timed out after {timeout}s waiting for {what or query}; last rows {rows}")
                await asyncio.sleep(0.05)

    # the owner's side ---------------------------------------------------------------------------------------------------------

    def set_policy(self, policy: str):
        return self.sql("UPDATE core.projects SET data_policy = %s WHERE id = 'chat'", (policy,))

    async def command(self, kind: str, payload: dict, *, run: str | None = None, key: str | None = None) -> dict:
        self.seq += 1
        (cid,) = (await self.sql("INSERT INTO core.commands (kind, run_id, payload, actor, dedupe_key) VALUES (%s, %s, %s, 'telegram:42', %s) "
                                 "RETURNING id", (kind, run, Jsonb(payload), key or f"t:{kind}:{self.seq}")))[0]
        rows = await self.until("SELECT status, result FROM core.commands WHERE id = %s", (cid,),
                                lambda r: r[0][0] in ("done", "rejected"), what=f"command {cid} to settle")
        return {"id": cid, "status": rows[0][0], **rows[0][1]}

    async def start_run(self, text: str, tier: str | None = None) -> str:
        result = await self.command("start_run", {"text": text, **({"tier": tier} if tier else {})})
        assert result["status"] == "done", result
        return result["run_id"]

    async def ingest(self, name: str, body: str | bytes, caption: str, *, source: str = "telegram") -> dict:
        data = body.encode() if isinstance(body, str) else body
        inbox = self.home / "workspace" / "inbox"
        if source == "drop":
            path = inbox / "drop" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            seen = os.lstat(path)
            extra = {"inbox_path": f"drop/{name}", "source": "drop", "drop_mtime_ns": seen.st_mtime_ns}
        else:
            rel = f"2026-11-10/{self.seq + 100}_{name}"
            (inbox / "2026-11-10").mkdir(parents=True, exist_ok=True)
            (inbox / rel).write_bytes(data)
            extra = {"inbox_path": rel, "source": "telegram", "tg_file_unique_id": f"u{self.seq}"}
        payload = {"file_name": name, "size_bytes": len(data), "sha256": sha_of(data), "media_type": "text/csv", "caption": caption,
                   "reply_to": {"chat_id": 42, "message_id": 9}, **extra}
        Ingest.model_validate(payload)
        return await self.command("ingest", payload)

    async def open_batches(self, run: str, wait_for: str | None = None, timeout: float = 60) -> list[str]:
        """The run's open question batches (those whose text starts with `wait_for`, when given), waiting for at least one."""
        query = ("SELECT DISTINCT batch_id FROM core.questions WHERE run_id = %s AND status = 'open' "
                 "AND (%s::text IS NULL OR question LIKE %s) ORDER BY batch_id")
        rows = await self.until(query, (run, wait_for, f"{wait_for}%"), bool, timeout, f"an open question batch of {run}")
        return [r[0] for r in rows]

    async def answer(self, run: str, wait_for: str | None = None, **values) -> dict:
        (batch,) = await self.open_batches(run, wait_for)
        named = {f"{wait_for}.{k}" if wait_for else k: v for k, v in values.items()}       # a params item's reply name: <cookbook>.<param>
        return await self.command("answer", {"batch_id": batch, "values": named}, run=run)

    async def status(self, run: str) -> tuple:
        return (await self.sql("SELECT status, tier, current_revision FROM core.runs WHERE id = %s", (run,)))[0]

    async def until_status(self, run: str, *statuses: str, timeout: float = 60) -> tuple:
        try:
            rows = await self.until("SELECT status, tier, current_revision FROM core.runs WHERE id = %s", (run,),
                                    lambda r: r[0][0] in statuses, timeout, f"{run} to be {statuses}")
        except AssertionError as error:
            raise AssertionError(f"{error}" + chr(10) + await self.diagnose(run)) from None
        return rows[0]

    async def diagnose(self, run: str) -> str:
        attempts = await self.sql("SELECT step_id, revision, attempt, status, error FROM core.step_attempts WHERE run_id = %s ORDER BY 1, 3", (run,))
        events = await self.sql("SELECT kind, level, left(data::text, 300) FROM core.events WHERE run_id = %s AND "
                                "(level <> 'info' OR kind LIKE 'run.%%' OR kind LIKE 'step.%%' OR kind LIKE 'tool.%%') ORDER BY seq", (run,))
        asked = await self.sql("SELECT status, left(question, 70), answer FROM core.questions WHERE run_id = %s ORDER BY id", (run,))
        gates_ = await self.sql("SELECT kind, status FROM core.gates WHERE run_id = %s", (run,))
        return f"questions: {asked}" + chr(10) + f"gates: {gates_}" + chr(10) + f"attempts: {attempts}" + chr(10) + "events:" + chr(10) + chr(10).join(map(str, events))

    async def events(self, run: str, kind: str | None = None) -> list[dict]:
        rows = await self.sql("SELECT kind, data FROM core.events WHERE run_id = %s AND (%s::text IS NULL OR kind = %s) ORDER BY seq",
                              (run, kind, kind))
        return [{"kind": k, **d} for k, d in rows] if kind is None else [d for _, d in rows]

    async def open_gate(self, run: str, timeout: float = 60) -> tuple[str, str]:
        rows = await self.until("SELECT id, payload_sha256 FROM core.gates WHERE run_id = %s AND status = 'open' AND kind = 'plan' "
                                "ORDER BY created_at DESC", (run,), bool, timeout, f"an open plan gate of {run}")
        return rows[0]

    async def decide(self, run: str, action: str, **extra) -> dict:
        gate, sha = await self.open_gate(run)
        return await self.command("gate_decision", {"gate_id": gate, "action": action, "payload_sha256": sha, **extra}, run=run)

    async def artifact(self, run: str, step: str, name: str) -> bytes:
        rows = await self.until("SELECT sha256 FROM core.artifacts WHERE alias = %s", (f"art://chat/{run}/{step}/{name}",), bool,
                                what=f"artifact {step}/{name}")
        return await self.cas.get_bytes(rows[0][0])

    async def selection(self, run: str) -> dict:
        return json.loads(await self.artifact(run, "intake.t0", "selection"))

    async def revisions(self, run: str) -> list[tuple]:
        return await self.sql("SELECT revision, status, parent_revision, reason FROM core.plan_revisions WHERE run_id = %s "
                              "ORDER BY revision", (run,))

    async def everything(self, run: str) -> str:
        """Every journaled request and response body, event and outbox payload of the run, as text (for 'no planted value')."""
        parts = []
        for query in ("SELECT data::text || coalesce(summary, '') FROM core.events WHERE run_id = %s",
                      "SELECT payload::text FROM core.outbox WHERE run_id = %s",
                      "SELECT error::text FROM core.journal WHERE run_id = %s AND error IS NOT NULL"):
            parts += [r[0] for r in await self.sql(query, (run,))]
        shas = await self.sql("SELECT request_sha256, response_sha256 FROM core.journal WHERE run_id = %s", (run,))
        for sha in {x for pair in shas for x in pair if x}:
            parts.append((await self.cas.get_bytes(sha)).decode("utf-8", "replace"))
        return chr(10).join(parts)

    async def requests(self, run: str) -> str:
        """The journaled request bodies of the run (what each call sent: model messages, tool arguments), as text."""
        shas = await self.sql("SELECT DISTINCT request_sha256 FROM core.journal WHERE run_id = %s AND request_sha256 IS NOT NULL", (run,))
        return chr(10).join([(await self.cas.get_bytes(sha)).decode("utf-8", "replace") for (sha,) in shas])

    async def cards(self, run: str | None = None) -> list[dict]:
        rows = await self.sql("SELECT kind, payload FROM core.outbox WHERE kind LIKE 'tg.%%' AND (%s::text IS NULL OR run_id = %s) "
                              "ORDER BY id", (run, run))
        return [{"kind": k, **p} for k, p in rows]


def pin_file(home: Path) -> None:
    allowed = [{"id": IMAGE_DIGEST, "tag": "dsa/ds-py:aaaaaaaaaaaa", "lock_sha256": "a" * 64, "built_at": "t",
                "profiler_version": PROFILER_VERSION}]
    current = {**allowed[0], "dockerfile_sha256": "b" * 64, "build_s": 1.0}
    pins = ImagePinFile.model_validate({"schema_v": 1, "images": {"ds-py": {"current": current, "allowed": allowed}}})
    (home / "images").mkdir(parents=True, exist_ok=True)
    (home / "images" / "images.v1.json").write_text(pins.model_dump_json(), encoding="utf-8")


def real_tree(home: Path) -> None:
    """The shipped stats cookbooks, skills and contracts with every cookbook set to `stable`."""
    home.mkdir(parents=True, exist_ok=True)
    for name in ("contracts", "skills"):
        shutil.copytree(ROOT / name, home / name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "cookbooks" / "stats", home / "cookbooks" / "stats")
    for file in (home / "cookbooks" / "stats").glob("*.md"):
        file.write_text(file.read_text(encoding="utf-8").replace("status: draft", "status: stable"), encoding="utf-8")


def make_home(tmp_path: Path, tree: str, edit=None) -> Path:
    home = tmp_path / "home"
    if tree == "fix":
        build_tree(home)
    else:
        real_tree(home)
    if edit is not None:
        edit(home)
    for sub in ("workspace/inbox/drop", "cas", "runtime/host"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    pin_file(home)
    return home


@pytest.fixture
def engines_file(tmp_path, monkeypatch):
    monkeypatch.setenv("P1_KEY", "sk-test-p1-secret")
    cfg = copy.deepcopy(TEST_CONFIG)
    cfg["profiles"]["test"]["roles"]["intake.classify"] = {
        "primary": {"provider": "p1", "model": "m1"}, "fallbacks": [], "on_exhausted": "degrade"}
    cfg["pricing"] = {"models": {}}                  # unpriced: a step's estimate is 0, so the small fixture caps never refuse a turn
    path = tmp_path / "engines.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setenv("DS_AGENTS_ENGINES_FILE", str(path))
    monkeypatch.setenv("DS_AGENTS_ENGINES_LOCAL_FILE", str(tmp_path / "missing.local.json"))
    return path


@pytest.fixture
def local_engines(engines_file):
    """The engines file with a `local` provider (kind anthropic, so its driver is not the cloud one) bound to every tier and to every role
    (but the grounded one), so a `local_only` T1 plan compiles and runs."""
    cfg = json.loads(engines_file.read_text(encoding="utf-8"))
    cfg["providers"]["loc"] = {"name": "loc", "kind": "anthropic", "locality": "local", "base_url": "http://loc.invalid",
                               "api_key_optional": True, "models_endpoint": False, "known_models": ["lm"]}
    profile = cfg["profiles"]["test"]
    for tier in profile["tiers"]:
        profile["tiers"][tier] = {"provider": "loc", "model": "lm"}
    from ds_agents.engines.roles import ROLES

    for role in ROLES:
        if role != "knowledge.synthesize":                           # its grounding provider (Noetrix) is a cloud one
            profile["roles"][role] = {"primary": {"provider": "loc", "model": "lm"}, "fallbacks": [],
                                      **({"on_exhausted": "degrade"} if role == "intake.classify" else {})}
    engines_file.write_text(json.dumps(cfg), encoding="utf-8")


@pytest.fixture
async def stack(pg_dsn, tmp_path, monkeypatch, engines_file):
    """`make(tree, llm_=..., edit=...)` builds and starts a stack; everything is stopped and put back at teardown."""
    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(os, "statvfs", lambda p: SimpleNamespace(f_bavail=1000, f_frsize=GIB), raising=False)
    monkeypatch.setattr(tools, "_IMPLS", dict(tools._IMPLS))
    for name in ("sandbox.exec", "profiler.profile"):
        tools._IMPLS.pop(name, None)
    from ds_agents.engine import commands, ingest
    monkeypatch.setattr(commands, "_HANDLERS", {k: v for k, v in commands._HANDLERS.items() if k != "ingest"})   # serve() registers these
    monkeypatch.setattr(ingest, "_state", None)
    monkeypatch.setattr(gates, "_REVISER", None)
    fake_pii.install(monkeypatch)
    made: list[Stack] = []

    async def make(tree: str = "fix", *, llm_: Llm | None = None, edit=None, real_llm: bool = False, start: bool = True,
                   policy: str | None = None) -> Stack:
        home = make_home(tmp_path, tree, edit)
        sd = FakeSandboxd()
        st.configure(client=SandboxClient("http://sandboxd:8791", "tok", transport=sd.transport))
        s = Stack(pg_dsn, home, llm_ or Llm([classification(HYP)]), sd)
        real = orchestrator.production_deps
        monkeypatch.setattr(orchestrator, "production_deps", faked_kernel(real if real_llm else partial(real, acomplete=s.llm)))
        made.append(s)
        if start:
            await s.start()
            if policy:
                await s.set_policy(policy)
        return s

    try:
        yield make
    finally:
        for s in made:
            await s.stop()
        st.reset()
        pf.reset()
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


# --- T0 unchanged and a forced T0 makes no classify call -----------------------------------------------------------------------


async def test_a_t0_run_classifies_and_answers_and_a_forced_t0_makes_no_classify_call(stack):
    s = await stack("fix", llm_=Llm([classification(tier="T0")]))
    run = await s.start_run("what is a p-value")
    assert (await s.until_status(run, "completed"))[1] == "T0"
    assert s.llm.roles == ["intake.classify", "chat.answer"]
    forced = await s.start_run("what is a p-value", tier="T0")
    await s.until_status(forced, "completed")
    assert s.llm.roles == ["intake.classify", "chat.answer", "chat.answer"]


# --- the T1 path on the fixture cookbooks ---------------------------------------------------------------------------------------

HYP_PARAMS = {HYP: {"rows": 5, "paired": True}}
ADR = "# Decision\nUse the engine the table chose.\n"
ANALYST = [write_turn("adr", ADR), submit_turn(adr=ADR)]


def t1_llm(*candidates: str, params: dict | None = None, **kw) -> Llm:
    return Llm([classification(*candidates, params=params if params is not None else HYP_PARAMS)], turns=ANALYST, **kw)


async def notices(s: Stack, run: str) -> list[tuple[str, str]]:
    return [(k, p["text"]) for k, p in [(c["kind"], c) for c in await s.cards(run)] if k == "tg.send"]


async def test_a_forced_t1_is_classified_for_candidates_and_a_t1_plan_runs_to_completion(stack):
    s = await stack("fix", llm_=t1_llm(HYP))
    run = await s.start_run("compare the two groups", tier="T1")
    assert (await s.until_status(run, "completed"))[1:] == ("T1", 2)
    assert s.llm.roles[0] == "intake.classify" and "chat.answer" not in s.llm.roles       # classify still runs; no answer is bought
    assert await s.revisions(run) == [(1, "superseded", None, "intake"), (2, "approved", 1, "t1")]
    assert (await s.selection(run))["cookbooks"][0]["id"] == HYP
    assert (await s.events(run, "run.completed"))[0]["reason"] != "answered"
    assert not any("egress_filter_missing" in json.dumps(d) for d in await s.events(run, "service.degraded"))


async def test_with_stats_ab_test_listed_first_the_plan_uses_hypothesis_test_and_the_rationale_records_the_code(stack):
    ab = {"mode": "analyze", "metric": "converted", "control_arm": "control"}
    s = await stack("fix", llm_=t1_llm(AB, HYP, params={AB: ab, **HYP_PARAMS}))
    run = await s.start_run("compare the two groups", tier="T1")
    await s.until_status(run, "completed")
    selection = await s.selection(run)
    assert [c["id"] for c in selection["cookbooks"]] == [HYP]
    assert f"{AB}:C005" in selection["rationale"]
    assert await s.sql("SELECT count(*) FROM core.questions WHERE run_id = %s", (run,)) == [(0,)]


async def test_a_candidate_that_asks_then_fails_gives_way_to_the_next_after_a_second_card_with_its_own_answers(stack):
    s = await stack("fix", llm_=t1_llm(ASKS, HYP, params={}))
    run = await s.start_run("compare the two groups", tier="T1")
    first = await s.answer(run, ASKS, paired="false", rows=5)
    assert first["status"] == "done", first["message"]
    second = await s.answer(run, HYP, paired="true", rows=5)           # a second card: the HYP batch, never the fixture's answers
    assert second["status"] == "done"
    await s.until_status(run, "completed")
    selection = await s.selection(run)
    assert selection["cookbooks"][0]["id"] == HYP and selection["cookbooks"][0]["params"]["paired"] is True
    assert f"{ASKS}:C005" in selection["rationale"]
    batches = await s.sql("SELECT DISTINCT batch_id FROM core.questions WHERE run_id = %s", (run,))
    assert len(batches) == 2


async def test_the_fixture_alone_opens_the_t1_none_card_cancel_ends_it_and_ask_answers_at_t0(stack):
    s = await stack("fix", llm_=Llm([classification(ASKS, params={ASKS: {"rows": 5, "paired": True}})]))
    run = await s.start_run("compare the two groups", tier="T1")
    (batch,) = await s.open_batches(run, "I can't do this as a quick task")
    assert "db.asks_first" in (await s.sql("SELECT question FROM core.questions WHERE batch_id = %s", (batch,)))[0][0]
    assert (await s.command("answer", {"batch_id": batch, "values": {"1": "cancel"}}, run=run))["status"] == "done"
    assert (await s.until_status(run, "cancelled"))[0] == "cancelled"
    reasons = [e.get("reason") for e in await s.events(run) if e["kind"].startswith("run.")]
    assert "no_t1_cookbook" in reasons and not any(str(r).startswith(("V0", "replan_failed")) for r in reasons)    # no V-code fails the run


async def test_with_only_ab_test_listed_the_run_opens_the_none_card_and_cancel_ends_it(stack):
    ab = {"mode": "analyze", "metric": "converted", "control_arm": "control"}
    s = await stack("fix", llm_=Llm([classification(AB, params={AB: ab})]))
    run = await s.start_run("compare the two groups", tier="T1")
    (batch,) = await s.open_batches(run, "I can't do this as a quick task")
    assert "C005" not in (await s.sql("SELECT question FROM core.questions WHERE batch_id = %s", (batch,)))[0][0]    # no V-code to the owner
    assert (await s.command("answer", {"batch_id": batch, "values": {"1": "cancel"}}, run=run))["status"] == "done"
    await s.until_status(run, "cancelled")
    assert "no_t1_cookbook" in [e.get("reason") for e in await s.events(run) if e["kind"].startswith("run.")]


async def test_the_none_card_ask_answers_at_t0(stack):
    s = await stack("fix", llm_=Llm([classification(ASKS, params={ASKS: {"rows": 5, "paired": True}})], answer="It is a test."))
    run = await s.start_run("compare the two groups", tier="T1")
    (batch,) = await s.open_batches(run, "I can't do this as a quick task")
    assert (await s.command("answer", {"batch_id": batch, "values": {"1": "ask"}}, run=run))["status"] == "done"
    assert (await s.until_status(run, "completed"))[1] == "T0"
    assert "chat.answer" in s.llm.roles


async def test_params_are_asked_once_across_a_crash_and_the_answers_reach_the_plan(stack):
    s = await stack("fix", llm_=t1_llm(HYP, params={}))
    run = await s.start_run("compare the two groups", tier="T1")
    (batch,) = await s.open_batches(run, HYP)
    before = await s.sql("SELECT id FROM core.questions WHERE run_id = %s ORDER BY id", (run,))
    assert len(before) == 2                                                    # paired and rows
    await s.stop()                                                             # the process dies with the card open
    await s.start()
    await s.sql("SELECT pg_notify('run_events', %s)", (run + ":1",))
    assert await s.open_batches(run, HYP) == [batch]
    assert await s.sql("SELECT id FROM core.questions WHERE run_id = %s ORDER BY id", (run,)) == before
    assert (await s.answer(run, HYP, paired="true", rows=5))["status"] == "done"
    await s.until_status(run, "completed")
    assert (await s.selection(run))["cookbooks"][0]["params"] == {"paired": True, "rows": 5}
    assert await s.sql("SELECT count(DISTINCT batch_id) FROM core.questions WHERE run_id = %s", (run,)) == [(1,)]


async def expire(s: Stack, run: str) -> None:
    """Move the deadline of the run's open questions into the past; the driver's `questions.expire_due` does the rest."""
    await s.sql("UPDATE core.questions SET deadline_at = now() - interval '1 second' WHERE run_id = %s AND status = 'open'", (run,))
    await s.sql("SELECT pg_notify('run_events', %s)", (run + ":1",))


async def test_an_unanswered_paired_defaults_at_the_batch_timeout_and_fails_t1_params_unanswered(stack):
    s = await stack("fix", llm_=t1_llm(HYP, params={}))
    run = await s.start_run("compare the two groups", tier="T1")
    await s.open_batches(run, HYP)
    paired = (await s.sql("SELECT options, default_option FROM core.questions WHERE run_id = %s AND question LIKE '%%.paired:%%'", (run,)))[0]
    assert [o if isinstance(o, str) else o.get("id") for o in paired[0]] == ["true", "false", "not_sure"] and paired[1] == "not_sure"
    await expire(s, run)
    assert (await s.until_status(run, "failed"))[0] == "failed"
    assert {r[0] for r in await s.sql("SELECT status FROM core.questions WHERE run_id = %s", (run,))} == {"defaulted"}
    assert len(await s.events(run, "question.defaulted")) == 2
    (attempt,) = await s.sql("SELECT status, error FROM core.step_attempts WHERE run_id = %s AND step_id = 'intake.t0'", (run,))
    assert attempt[0] == "failed" and attempt[1]["message"].startswith("t1_params_unanswered")
    assert len(await s.revisions(run)) == 1                                    # no plan was proposed


async def test_an_owner_who_picks_not_sure_fails_t1_params_unanswered(stack):
    s = await stack("fix", llm_=t1_llm(HYP, params={}))
    run = await s.start_run("compare the two groups", tier="T1")
    assert (await s.answer(run, HYP, paired="not_sure", rows=5))["status"] == "done"
    await s.until_status(run, "failed")
    (attempt,) = await s.sql("SELECT error FROM core.step_attempts WHERE run_id = %s AND step_id = 'intake.t0'", (run,))
    assert attempt[0]["message"].startswith("t1_params_unanswered") and "paired" in attempt[0]["message"]


async def test_auto_approval_makes_revision_2_current_and_sends_the_accepted_notice(stack):
    s = await stack("fix", llm_=t1_llm(HYP))
    result = await s.ingest("sales.csv", "a,b\n1,2\n3,4\n", "compare the two groups")
    assert result["status"] == "done", result["message"]
    run = result["run_id"]
    assert (await s.until_status(run, "completed"))[1:] == ("T1", 2)
    assert (await s.revisions(run))[1] == (2, "approved", 1, "t1")
    keys = [r[0] for r in await s.sql("SELECT dedupe_key FROM core.outbox WHERE run_id = %s AND dedupe_key LIKE %s", (run, f"{run}:notice:%"))]
    assert len(keys) == 1                                                      # the accepted card, one per revision proposal


def gated(home: Path) -> None:
    """An L2 analyst step: the T1 plan is above L1, so `gates.auto_ok` is false and the owner decides."""
    file = home / "cookbooks" / "stats" / "hypothesis_test.md"
    file.write_text(file.read_text(encoding="utf-8").replace("side_effect_max: L1", "side_effect_max: L2"), encoding="utf-8")


async def test_a_gated_plan_waits_approve_runs_it(stack):
    s = await stack("fix", llm_=t1_llm(HYP), edit=gated)
    run = await s.start_run("compare the two groups", tier="T1")
    await s.open_gate(run)
    assert (await s.status(run))[0] == "running"                               # intake waits; the run is not parked in a status
    await asyncio.sleep(1.0)
    assert [r[1] for r in await s.revisions(run)] == ["approved", "gated"]        # the intake revision is still current
    assert (await s.decide(run, "approve"))["status"] == "done"
    assert (await s.until_status(run, "completed"))[2] == 2


async def test_a_rejected_plan_cancels_the_run_plan_rejected(stack):
    s = await stack("fix", llm_=t1_llm(HYP), edit=gated)
    run = await s.start_run("compare the two groups", tier="T1")
    assert (await s.decide(run, "reject", feedback="not now"))["status"] == "done"
    assert (await s.until_status(run, "cancelled"))[0] == "cancelled"
    reasons = [d.get("reason") for k in ("run.cancelled", "run.completed") for d in await s.events(run, k)]
    assert "plan_rejected" in reasons


async def test_an_edit_after_a_params_answer_keeps_the_answer_and_recompiles(stack):
    s = await stack("fix", llm_=t1_llm(HYP, params={}), edit=gated)
    run = await s.start_run("compare the two groups", tier="T1")
    assert (await s.answer(run, HYP, paired="true", rows=5))["status"] == "done"
    await s.open_gate(run)
    (rev2,) = await s.sql("SELECT digest, ir->'params' FROM core.plan_revisions WHERE run_id = %s AND revision = 2", (run,))
    assert (await s.decide(run, "edit", changes={"params": {HYP: {"rows": 9}}}))["status"] == "done"
    rows = await s.until("SELECT revision, digest, status, parent_revision, ir->'params' FROM core.plan_revisions WHERE run_id = %s "
                         "AND revision = 3", (run,), bool, what="revision 3")
    rev3 = rows[0]
    assert rev3[3] == 2 and rev3[1] != rev2[0]                                  # a new plan, a digest that changed
    assert rev3[4][HYP]["paired"] is True and rev3[4][HYP]["rows"] == 9         # the owner's earlier answer survives the edit
    assert (await s.decide(run, "approve"))["status"] == "done"
    assert (await s.until_status(run, "completed"))[2] == 3


async def test_an_edit_after_the_catalogue_moved_settles_invalid_state_not_internal_error(stack):
    s = await stack("fix", llm_=t1_llm(HYP), edit=gated)
    run = await s.start_run("compare the two groups", tier="T1")
    await s.open_gate(run)
    await s.stop()
    file = s.home / "cookbooks" / "stats" / "hypothesis_test.md"            # a new digest for the cookbook the plan pinned
    file.write_text(file.read_text(encoding="utf-8").replace("version: 1.0.0", "version: 1.0.1", 1), encoding="utf-8")
    await s.start()
    out = await s.decide(run, "edit", changes={"params": {HYP: {"rows": 9}}})
    assert out["status"] == "rejected" and out["code"] == "invalid_state" and out["code"] != "internal_error"
    assert HYP in out["message"] and "catalogue" in out["message"]


# --- the planted-PII flows on the shipped stats.hypothesis_test (section 12; section 11.2's last M4-7 item) ----------------------

REAL_PARAMS = {HYP: {"paired": False, "layout": "long", "outcome_type": "continuous", "arm_column": "arm", "outcome_column": "y"}}
REPORT = "# Report\nNo difference was found; the interval is wide.\n"


def h8(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def echoed(messages) -> str:
    """The analyst's `result.json` as its contract asks: `method_used` the `method` input's selected test, and the `# prereg`
    line as the `prereg` member. `stat.method_matches_choice` and the confirmatory step's gating `stat.prereg_followed` (M5a 4.2;
    the pre-registration echo of M5b §7) run at T1 now (M5b Revision 10 item 7: `deps.checks` is set for every run)."""
    contract = next(m["content"] for m in messages if m["role"] == "user")
    method = contract.split('<data source="artifact:method"', 1)[1].split(">\n", 1)[1].split("\n</data>", 1)[0]
    prereg = contract.split("# prereg\n", 1)[1].split("\n", 1)[0]
    return json.dumps({"p": 0.5, "method_used": json.loads(method)["selected"]["test"], "prereg": json.loads(prereg)})


def analyst_script(exec_code: str = "print(df.head(1).to_string())") -> list:
    def both(messages) -> dict:
        return {"type": "act", "calls": [
            {"id": "w1", "tool": "artifact.write", "args": {"name": "result", "media_type": "application/json",
                                                             "text": echoed(messages)}},
            {"id": "w2", "tool": "artifact.write", "args": {"name": "report", "media_type": "text/markdown", "text": REPORT}}]}
    return [exec_turn(exec_code), both, lambda messages: submit_turn(result=echoed(messages), report=REPORT)]


async def serve_kernel(s: Stack, csv: str, stdout: str) -> None:
    """What the kernel does for this data: the profile `dsa_kernel.profile` writes (as the tool's cell calls it, on the host) is
    what the fake sandboxd collects for the profile step, and the analyst's cell prints `stdout`."""
    src, out = s.home / "profile_in.csv", s.home / "profile_out.json"
    src.write_bytes(csv.encode())
    args = pf.ProfileArgs(dataset="data", arm_column="arm", outcome_column="y", declared_outcome_type="continuous",
                          paired=False).model_dump(mode="json")
    kprofile.profile(src, out=out, sample_rows=200, args={**args, "image_digest": IMAGE_DIGEST})
    body = out.read_bytes()
    await s.cas.put_bytes(body)
    s.sd.files["profile.json"] = body
    s.sd.executes[:] = [{}, {"outputs": [{"output_type": "stream", "name": "stdout", "text": stdout}]}]


def contract_message(s: Stack) -> str:
    """The analyst's first user message (the contract) of the first turn."""
    first = next(c for c in s.llm.calls if c.role == "code.write")
    return next(m["content"] for m in first.messages if m["role"] == "user")


async def event_seqs(s: Stack, run: str) -> tuple[int, int]:
    """(seq of the profile step's completion, seq of the first sandbox.exec call): the profile comes first."""
    done = await s.sql("SELECT min(seq) FROM core.events WHERE run_id = %s AND kind = 'step.completed' AND step_id = %s",
                       (run, "stats.hypothesis_test.profile"))
    call = await s.sql("SELECT min(seq) FROM core.events WHERE run_id = %s AND kind = 'tool.call' AND data->>'tool' = 'sandbox.exec'", (run,))
    return done[0][0], call[0][0]


async def planted_run(stack, policy: str, source: str):
    """The planted-PII CSV arrives as `source` and the shipped cookbook runs to completion on the fake kernel."""
    s = await stack("real", llm_=Llm([classification(HYP, params=REAL_PARAMS)], turns=analyst_script()), policy=policy)
    await serve_kernel(s, PLANTED_CSV, dsa_pii_mask(PLANTED_CSV.splitlines()[1]))
    result = await s.ingest("data.csv", PLANTED_CSV, "is the difference between the arms real?", source=source)
    assert result["status"] == "done", result["message"]
    run = result["run_id"]
    await s.until_status(run, "completed")
    return s, run


@pytest.mark.parametrize("source", ["telegram", "drop"])
@pytest.mark.parametrize("policy", ["cloud_ok", "redacted"])
async def test_a_planted_pii_csv_is_profiled_before_any_exec_and_no_planted_value_leaves(stack, policy, source):
    s, run = await planted_run(stack, policy, source)
    profile = json.loads(await s.artifact(run, "stats.hypothesis_test.profile", "profile"))
    columns = {c["name"]: c for c in profile["columns"]}
    assert columns["email"]["pii"] == ["EMAIL_ADDRESS"] and columns["phone"]["pii"] == ["PHONE_NUMBER"]
    done, first_exec = await event_seqs(s, run)
    assert done < first_exec                                                  # the profile, with its pii list, precedes the first cell
    for where, text in (("prompts", s.llm.prompts()), ("journal and events", await s.everything(run)),
                        ("cards", json.dumps(await s.cards(run)))):
        for value in PLANTED:
            assert value not in text, (where, value)
        assert "egress_filter_missing" not in text and WITHHELD not in text and "malformed_blocks" not in text
    degraded = await s.events(run, "service.degraded")
    assert {d["service"] for d in degraded} <= {"gateway_cards", "publisher", "step_runtime"}
    # M4a Revision 17: 7 rows per arm, so under redacted the analyze step runs blind, named once; never otherwise
    blind = [(d["reason"], d.get("detail")) for d in degraded if d["service"] == "step_runtime"]
    assert blind == ([("redacted_small_data", "small_data")] if policy == "redacted" else [])


@pytest.mark.parametrize("policy", ["cloud_ok", "redacted"])
async def test_the_analysts_contract_shows_the_profile_with_col_hash_names_under_redacted(stack, policy):
    s, run = await planted_run(stack, policy, "telegram")
    contract = contract_message(s)
    if policy == "redacted":
        assert f"col_{h8('email')}" in contract and '"name": "email"' not in contract and '"name":"email"' not in contract
    else:
        assert "EMAIL_ADDRESS" in contract and '"email"' in contract


def dsa_pii_mask(text: str) -> str:
    from dsa_kernel.pii import mask
    return mask(text)


SENTINEL_ROWS = "arm,y,tier\n" + "".join(
    f"{'a' if i % 2 else 'b'},{'7319.8642' if i == 0 else i * 1.5 + 2},{'ZQX-SENTINEL-41' if i == 0 else 'gold'}\n" for i in range(14))


@pytest.mark.parametrize("policy", ["redacted", "cloud_ok"])
async def test_the_sentinel_golden_never_reaches_the_analyst_under_redacted(stack, policy):
    """M4a M4-6's golden through the whole pipeline: the cell prints the sentinel row; under `redacted` the analyst's next turn does
    not see it, and under `cloud_ok` (the control) it does, so the assertion can fail."""
    s = await stack("real", llm_=Llm([classification(HYP, params=REAL_PARAMS)], turns=analyst_script("print(df.iloc[0])")),
                    policy=policy)
    await serve_kernel(s, SENTINEL_ROWS, "y 7319.8642\ntier ZQX-SENTINEL-41\n")
    result = await s.ingest("data.csv", SENTINEL_ROWS, "is the difference between the arms real?")
    run = result["run_id"]
    await s.until_status(run, "completed")
    seen = "".join(json.dumps(c.messages) for c in s.llm.calls if c.role == "code.write")
    if policy == "redacted":
        for token in SENTINEL:
            assert token not in seen, ("the analyst's messages", token, seen[seen.index(token) - 300: seen.index(token) + 100])
            assert token not in await s.requests(run), ("a journaled request", token)
    else:
        assert all(token in seen for token in SENTINEL)


@pytest.mark.parametrize("source", ["telegram", "drop"])
async def test_under_local_only_with_only_cloud_providers_the_run_stops_at_the_none_card_and_no_cloud_driver_is_called(stack, monkeypatch, source):
    """TRD Data policy's test: the real `llm.acomplete` over a recording driver. Every provider of the test engines is a cloud one,
    so the classifier degrades to rules, the compiler finds no local engine for the plan's roles (the owner gets the `t1_none` card
    that names the reason) and the cloud driver is never called. The file's values reach no card, event or request."""
    calls: list[str] = []

    class Recorder:
        def complete(self, engine, provider, messages, **kw):
            calls.append(provider.name)
            raise AssertionError("a cloud driver was called under local_only")

    monkeypatch.setitem(llm._DRIVERS, "openai_compatible", Recorder())
    s = await stack("real", real_llm=True, policy="local_only")
    await serve_kernel(s, PLANTED_CSV, dsa_pii_mask(PLANTED_CSV.splitlines()[1]))
    result = await s.ingest("data.csv", PLANTED_CSV, "t-test: compare groups, is the difference between groups real? two groups",
                            source=source)
    assert result["status"] == "done", result["message"]
    run = result["run_id"]
    answered = await s.answer(run, HYP, paired="false", layout="long", outcome_type="continuous")
    assert answered["status"] == "done", answered["message"]
    answered = await s.answer(run, HYP, arm_column="arm", outcome_column="y")      # round 1 (M4b Revision 29 ruling 1)
    assert answered["status"] == "done", answered["message"]
    (batch,) = await s.open_batches(run, "I can't do this as a quick task")
    assert "no local engine" in (await s.sql("SELECT question FROM core.questions WHERE batch_id = %s", (batch,)))[0][0]
    assert (await s.command("answer", {"batch_id": batch, "values": {"1": "cancel"}}, run=run))["status"] == "done"
    await s.until_status(run, "cancelled")
    assert calls == []                                                       # the cloud drivers' call count is 0
    text = await s.everything(run) + await s.requests(run) + json.dumps(await s.cards(run))
    for value in PLANTED:
        assert value not in text
    assert "egress_filter_missing" not in text


@pytest.mark.parametrize("source", ["telegram", "drop"])
async def test_a_planted_pii_t1_run_completes_under_local_only_on_a_local_engine_with_zero_cloud_calls(stack, monkeypatch, local_engines, source):
    """The whole T1 path under `local_only`: classify, params, compile, profile step, analyst steps and the publisher, every model
    call on the `local` provider's recording driver. The cloud driver's call count is 0 and nothing planted leaves."""
    cloud: list[str] = []
    local: list[str] = []
    turns = analyst_script()

    class Cloud:
        def complete(self, engine, provider, messages, **kw):
            cloud.append(provider.name)
            raise AssertionError("a cloud driver was called under local_only")

    class Local:
        def complete(self, engine, provider, messages, *, temperature, max_tokens, json_mode):
            from ds_agents.engines.drivers.base import DriverResponse, usage
            assert provider.locality == "local"
            blob = json.dumps(messages)
            local.append("classify" if "cookbook_candidates" in blob else "analyst")
            body = classification(HYP, params=REAL_PARAMS) if local[-1] == "classify" else (turns.pop(0) if len(turns) > 1 else turns[0])
            body = body(messages) if callable(body) else body
            return DriverResponse(text=body if isinstance(body, str) else json.dumps(body), served_model=engine.model, routed_via="",
                                  finish_reason="stop", usage=usage(10, 10), headers={}, raw=None)

    monkeypatch.setitem(llm._DRIVERS, "openai_compatible", Cloud())
    monkeypatch.setitem(llm._DRIVERS, "anthropic", Local())
    s = await stack("real", real_llm=True, policy="local_only")
    await serve_kernel(s, PLANTED_CSV, dsa_pii_mask(PLANTED_CSV.splitlines()[1]))
    result = await s.ingest("data.csv", PLANTED_CSV, "is the difference between the arms real?", source=source)
    assert result["status"] == "done", result["message"]
    run = result["run_id"]
    await s.until_status(run, "completed")
    assert cloud == []                                                       # the cloud drivers' call count is 0
    assert "classify" in local and "analyst" in local                        # the local engine did the work, so the run reached the analyst
    done, first_exec = await event_seqs(s, run)
    assert done < first_exec
    # local_only lets a model on this machine see the rows (they stay on the PC, journaled in the CAS): what must not carry a planted
    # value is everything that is shown or sent on: the events, the outbox rows (cards, notices) and the journaled errors
    shown = [r[0] for q in ("SELECT data::text || coalesce(summary, '') FROM core.events WHERE run_id = %s",
                            "SELECT payload::text FROM core.outbox WHERE run_id = %s",
                            "SELECT error::text FROM core.journal WHERE run_id = %s AND error IS NOT NULL")
             for r in await s.sql(q, (run,))]
    for value in PLANTED:
        assert not any(value in text for text in shown), value
    assert not any("egress_filter_missing" in text for text in shown)


# --- what serve() registers ----------------------------------------------------------------------------------------------------


async def test_the_worker_gets_effects_dispatch_and_serve_registers_ingest_and_the_reviser(stack, monkeypatch):
    seen: dict = {}
    real = orchestrator.Worker

    class Spy(real):
        def __init__(self, *a, **kw):
            seen.update(kw)
            super().__init__(*a, **kw)

    monkeypatch.setattr(orchestrator, "Worker", Spy)
    monkeypatch.setattr(gates, "_REVISER", None)
    s = await stack("fix")
    assert seen["effect"] is effects.dispatch
    assert gates._REVISER is not None                                           # section 3.5: registered with the program
    from ds_agents.engine import commands, ingest
    handler, model = commands._HANDLERS["ingest"]
    assert handler is ingest.handle_ingest and model is Ingest
    assert ingest._state[0].root == s.home / "cas" and ingest._state[1] == 10 * GIB          # DSA_SANDBOX_DISK_FLOOR_GIB: 10 by default


async def test_the_disk_floor_setting_reaches_the_ingest_handler(stack, monkeypatch):
    monkeypatch.setenv("DSA_SANDBOX_DISK_FLOOR_GIB", "2000")                    # the patched statvfs has 1000 GiB free
    s = await stack("fix")
    result = await s.ingest("sales.csv", "a,b\n1,2\n", "compare the two groups")
    assert result["status"] == "rejected" and result["code"] == "invalid_state" and "2000" in result["message"]
    assert await s.sql("SELECT count(*) FROM core.runs") == [(0,)]


async def test_an_ingest_without_a_caption_sends_one_notice_under_cmd_key_and_a_captioned_one_none(stack):
    s = await stack("fix")
    bare = await s.ingest("sales.csv", "a,b\n1,2\n", "")
    assert bare["status"] == "done" and bare.get("run_id") is None
    keys = [r[0] for r in await s.sql("SELECT dedupe_key FROM core.outbox WHERE dedupe_key LIKE 'cmd:%%' OR dedupe_key LIKE 'ingest:%%'")]
    assert keys == [f"cmd:{bare['id']}"]
    captioned = await s.ingest("other.csv", "a,b\n3,4\n", "compare the two groups")
    assert captioned["status"] == "done" and captioned["run_id"]
    keys = [r[0] for r in await s.sql("SELECT dedupe_key FROM core.outbox WHERE dedupe_key LIKE 'cmd:%%'")]
    assert keys == [f"cmd:{bare['id']}"]                                        # the progress card is the answer: no second message


async def test_the_publisher_task_runs_and_publishes_a_completed_t1_run(stack):
    s, run = await planted_run(stack, "cloud_ok", "telegram")
    rows = await s.until("SELECT status FROM core.outbox WHERE dedupe_key = %s", (f"{run}:publish",),
                         lambda r: bool(r) and r[0][0] in ("done", "failed"), what="the publisher's row")
    assert rows == [("done",)]
    published = await s.sql("SELECT count(*) FROM core.artifacts WHERE alias LIKE %s AND published_path IS NOT NULL", (f"art://chat/{run}/%",))
    assert published[0][0] >= 1


async def test_a_publisher_loop_error_is_logged_and_the_loop_restarted(stack, monkeypatch, caplog):
    from ds_agents.artifacts.publisher import Publisher

    starts: list[int] = []

    async def serve_(self, stop):
        starts.append(1)
        if len(starts) == 1:
            raise RuntimeError("publisher loop broke")
        await asyncio.Event().wait()

    monkeypatch.setattr(Publisher, "serve", serve_)
    caplog.set_level("ERROR", logger="ds_agents.engine")
    s = await stack("fix")
    for _ in range(100):
        if len(starts) >= 2:
            break
        await asyncio.sleep(0.1)
    assert len(starts) == 2                                                      # restarted once
    assert any("the publisher loop failed" in r.getMessage() and r.exc_info for r in caplog.records)
    assert s.task is not None and not s.task.done()                              # the process keeps running


async def scripted_publisher(stack, monkeypatch, script: list[str]):
    """serve() with a Publisher.serve that does what `script` says in turn: `fail` = raises at once, `ok` = one run_once pass
    succeeds twice and then the loop breaks (the real serve reads its settings after the first pass, so one pass proves nothing),
    `pass1` = one pass and then the loop breaks (the settings read failing), `hang` = waits for ever."""
    from ds_agents.artifacts.publisher import Publisher

    starts: list[int] = []

    async def serve_(self, stop):
        starts.append(1)
        step = script[min(len(starts), len(script)) - 1]
        if step == "fail":
            raise RuntimeError("publisher loop broke")
        if step == "hang":
            await asyncio.Event().wait()
        await self.run_once()
        if step == "ok":
            await self.run_once()
        raise RuntimeError("publisher loop broke after a pass")

    async def run_once_(self):
        return 0

    monkeypatch.setattr(Publisher, "serve", serve_)
    monkeypatch.setattr(Publisher, "run_once", run_once_)
    monkeypatch.setenv("DSA_TELEGRAM_ALLOWED_USER_ID", "42")
    s = await stack("fix")
    for _ in range(200):
        if len(starts) >= len(script):
            break
        await asyncio.sleep(0.1)
    assert len(starts) == len(script)
    await asyncio.sleep(0.5)                                                     # a notice would be enqueued by now
    return s


PUBLISHER_NOTICES = "SELECT dedupe_key, payload FROM core.outbox WHERE dedupe_key LIKE 'publisher_failing:%%'"


async def test_two_consecutive_publisher_failures_tell_the_owner_nothing(stack, monkeypatch):
    s = await scripted_publisher(stack, monkeypatch, ["fail", "fail", "hang"])
    assert await s.sql(PUBLISHER_NOTICES) == []


async def test_the_third_consecutive_publisher_failure_tells_the_owner_once_and_a_fourth_adds_none(stack, monkeypatch):
    s = await scripted_publisher(stack, monkeypatch, ["fail", "fail", "fail", "fail", "hang"])
    ((key, payload),) = await s.sql(PUBLISHER_NOTICES)                           # exactly one notice, to the owner, naming the publisher
    assert payload["chat_id"] == 42 and "publisher" in payload["text"].lower()


async def test_a_successful_publisher_run_resets_the_streak(stack, monkeypatch):
    s = await scripted_publisher(stack, monkeypatch, ["fail", "fail", "ok", "fail", "hang"])
    assert await s.sql(PUBLISHER_NOTICES) == []                                  # the ok run resets: 2, then 1 (ok), then 2


async def test_a_loop_that_passes_once_and_then_fails_every_time_still_tells_the_owner(stack, monkeypatch):
    s = await scripted_publisher(stack, monkeypatch, ["pass1"] * 5 + ["hang"])   # run_once ok, then the settings read raises
    ((key, payload),) = await s.sql(PUBLISHER_NOTICES)
    assert payload["chat_id"] == 42


async def test_a_new_streak_of_three_after_a_success_notifies_again(stack, monkeypatch):
    s = await scripted_publisher(stack, monkeypatch, ["fail", "fail", "fail", "ok", "fail", "fail", "hang"])
    keys = [r[0] for r in await s.sql(PUBLISHER_NOTICES)]
    assert len(keys) == 2 and len(set(keys)) == 2


async def test_a_lost_database_in_the_publisher_loop_ends_the_process_with_exit_70(stack, monkeypatch):
    import psycopg

    from ds_agents.artifacts.publisher import Publisher

    async def serve_(self, stop):
        raise psycopg.OperationalError("connection lost")

    monkeypatch.setattr(Publisher, "serve", serve_)
    s = await stack("fix", start=False)
    config = OrchestratorConfig(s.dsn, s.home / "cas", tag_key=secrets.token_bytes(32))          # M7 §16 item 31
    s.task = asyncio.create_task(serve(config, die=s.die, pump_poll_s=0.2, interval_s=0.3, stop_grace_s=5.0,
                                       probes=quiet_probes))
    with pytest.raises(orchestrator.OrchestratorExit) as err:
        await asyncio.wait_for(s.task, 30)
    assert err.value.code == orchestrator.EXIT_LEASE_LOST == 70


async def test_the_redacted_profile_the_analyst_would_read_shows_the_flagged_column_as_col_hash(stack):
    """The redacted col_<hash> check on the profile file itself (the contract-message check is above): the
    real filter, over the profile the real kernel module wrote for the planted CSV, as `production_deps` injects it."""
    s, run = await planted_run(stack, "redacted", "telegram")
    text = (await s.artifact(run, "stats.hypothesis_test.profile", "profile")).decode()
    deps = orchestrator.production_deps(catalogue=SimpleNamespace(cookbooks={}))
    shown = json.loads(deps.egress_filter.filter_text(text, data_policy="redacted", source="profiler.profile"))
    names = [c["name"] for c in shown["columns"]]
    assert f"col_{h8('email')}" in names and "email" not in names and f"col_{h8('phone')}" in names and "arm" in names
    kept = json.loads(deps.egress_filter.filter_text(text, data_policy="cloud_ok", source="profiler.profile"))
    assert "email" in [c["name"] for c in kept["columns"]]


async def test_serve_reads_the_question_timeouts_through_its_pool_into_the_params_and_none_cards(stack):
    ab = {"mode": "analyze", "metric": "converted", "control_arm": "control"}
    s = await stack("fix", llm_=Llm([classification(HYP, params={}), classification(AB, params={AB: ab})]), start=False)
    await s.sql("UPDATE core.settings SET value = '7200' WHERE key = 'questions.timeout_s'")
    await s.sql("UPDATE core.settings SET value = '1800' WHERE key = 't1.none_timeout_s'")
    await s.start()
    spans = "SELECT round(extract(epoch FROM deadline_at - created_at)) FROM core.questions WHERE run_id = %s"
    asks = await s.start_run("compare the two groups", tier="T1")
    await s.open_batches(asks, HYP)
    assert {r[0] for r in await s.sql(spans, (asks,))} == {7200}                # questions.timeout_s: the params batch
    none = await s.start_run("compare the two groups", tier="T1")
    await s.open_batches(none, "I can't do this as a quick task")
    assert {r[0] for r in await s.sql(spans, (none,))} == {1800}                # t1.none_timeout_s: the none card
