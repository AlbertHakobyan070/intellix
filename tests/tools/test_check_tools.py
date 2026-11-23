"""M5-2k: pack checks in the kernel (docs/contracts/M5b.md section 3 as Revision 11 Part A amends it).

Part 1: the ``:checks`` session pattern in its three places and A2's sandboxd switch. Part 2: `SandboxChecks`, over a fake
`AttemptCalls` (mirrors tests/engine/substrate_fake.py's durable call), a fake sandbox client that runs `dsa_kernel.checks` in this
process under a minimal environment, a fake `Store` and a fake ledger. Hermetic: no Docker, no network, no model.
"""
# ruff: noqa: E501
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
from collections.abc import Callable
from fnmatch import fnmatchcase
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from dsa_kernel import checks as kernel_checks
from pydantic import ValidationError

from ds_agents.artifacts.publisher import NOTEBOOK_TOOLS
from ds_agents.checks.binds import BindError
from ds_agents.checks.models import CheckResult
from ds_agents.checks.runner import CheckRunner
from ds_agents.engine.protocol import StepKindUnavailable
from ds_agents.engine.replay import CELL_TOOLS
from ds_agents.engine.runtime import PROFILE_MAX_BYTES, RefTooLarge
from ds_agents.kernel_agent.session import BadRequest, parse_execute
from ds_agents.plan.canonical import step_seed
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.ir import Budget, CheckSpec, Hypothesis, Preregistration
from ds_agents.sandboxd import contract as c
from ds_agents.sandboxd.app import ApiError, Sandboxd
from ds_agents.sandboxd.contract import KernelState, SandboxError, SandboxRefused, SandboxUnavailable
from ds_agents.tools import check_tools as ct
from ds_agents.tools import registry as tools
from ds_agents.tools import sandbox_tools as st
from tests.checks.support import PROJECT, RUN, Blobs, Fixture, dev, make_plan, make_step, out, plain
from tests.fixtures.checks.rig import PACK, FakeKernel, content
from tests.kernel_agent.support import execute_body
from tests.sandboxd.test_app import execute_request, h, mk_session  # noqa: F401  (h is a fixture)
from tests.tools.test_sandbox_tools import IMAGE_DIGEST, FakeLedger, FakeStore, response

BASE = "run_01JG0000000000000000000001:s.a"
ACCEPTED = [f"{BASE}:1", f"{BASE}:1:checks", f"{BASE}:12:checks"]
REFUSED = [f"{BASE}:1:checks:x", f"{BASE}:1:other", f"{BASE}:1:checks2", f"{BASE}:0:checks", f"{BASE}:checks"]


def _model(session: str) -> None:
    c.ExecuteRequest.model_validate(execute_request().model_dump(mode="json") | {"session": session})


def _agent(session: str) -> None:
    parse_execute(execute_body(session=session))


async def _interrupt(session: str) -> None:
    stub = MagicMock()
    stub.interrupt = AsyncMock(return_value=True)
    request = MagicMock()
    request.json = AsyncMock(return_value={"session": session})
    request.match_info = {"kernel_id": "k"}
    await Sandboxd._h_interrupt(stub, request)


@pytest.mark.parametrize("session", ACCEPTED)
async def test_accepted_sessions_pass_all_three_validators(session):
    _model(session)
    _agent(session)
    await _interrupt(session)


@pytest.mark.parametrize("session", REFUSED)
async def test_refused_sessions_fail_all_three_validators(session):
    with pytest.raises(ValidationError):
        _model(session)
    with pytest.raises(BadRequest, match="session is malformed"):
        _agent(session)
    with pytest.raises(ApiError) as e:
        await _interrupt(session)
    assert e.value.status == 422


async def test_a_checks_session_runs_in_its_own_out_dir_never_the_analysts(h):  # noqa: F811
    state = await h.create()
    await h.execute(state.kernel_id, execute_request("c1"))
    await h.execute(state.kernel_id, execute_request("c2", session=mk_session() + ":checks"))
    assert h.agent.executes()[-1]["session"] == mk_session() + ":checks"
    assert h.sd.kernels[state.kernel_id].session_out_dir[-1] == "c2"


# --- A2: sandboxd starts a repeated ``:checks`` id again (docs/contracts/M5b.md Revision 11 A2) -------------------------------------


def _real_agent_for_checks(world) -> None:
    """The real kernel agent ends the current session when a `:checks` id repeats (kernel_agent/session.py); the fake does not."""
    answer = world.agent.answer

    def checks_always_starts(host, payload, *a, **k):
        if payload["session"].endswith(":checks"):
            world.agent.sessions.pop(host, None)
        return answer(host, payload, *a, **k)
    world.agent.answer = checks_always_starts


async def test_a_repeated_checks_id_gets_seq_0_and_a_new_out_dir_each_time(h):  # noqa: F811
    _real_agent_for_checks(h)
    state = await h.create()
    session = mk_session() + ":checks"
    first = await h.execute(state.kernel_id, execute_request("c1", session=session))
    out_first = h.sd.kernels[state.kernel_id].session_out_dir
    second = await h.execute(state.kernel_id, execute_request("c2", session=session))
    assert (first.kernel_seq, second.kernel_seq) == (0, 0)
    assert out_first[-1] == "c1" and h.sd.kernels[state.kernel_id].session_out_dir[-1] == "c2"
    assert second.setup_code is not None


async def test_a_repeated_analyst_id_keeps_its_seq(h):  # noqa: F811
    state = await h.create()
    first = await h.execute(state.kernel_id, execute_request("c1"))
    second = await h.execute(state.kernel_id, execute_request("c2"))
    assert (first.kernel_seq, second.kernel_seq) == (0, 1)


# --- part 2: SandboxChecks ----------------------------------------------------------------------------------------------------------

SENT = "ZQX-SENTINEL-41"
LEAK_PY = '''"""Fixture pack module with real check functions (M5-2k's tests run them through dsa_kernel.checks)."""
import os

from ds_agents import redact


def _r(cid, status="pass", message="ok", **details):
    return {"check_id": cid, "status": status, "message": message, "details": details}


def check_no_temporal_leakage(train_times, test_times, *, embargo):
    return _r("leak.temporal_split", n_train=len(train_times), n_test=len(test_times), embargo=embargo)


def check_split_disjoint(train_keys, test_keys, cv_choice):
    return _r("leak.split_disjoint", n_train=len(train_keys), n_test=len(test_keys))


def check_features_not_after_label(**args):
    raise NotImplementedError("fixture stub")


def check_sample_size(**args):
    raise NotImplementedError("fixture stub")


def estimate(**args):
    raise NotImplementedError("fixture stub")


def check_alpha(*, alpha):
    return _r("fx.alpha", alpha=alpha)


def check_frames(rows, other):
    return _r("fx.frames", n=len(rows), m=len(other), cols=list(rows.columns))


def check_frames2(again):
    return _r("fx.frames2", n=len(again))


def check_srm(*, alpha):
    return _r("stat.srm", alpha=alpha)


def check_overlap(rows, other):
    hit = sorted(set(map(str, rows["a"])) & set(map(str, other.iloc[:, 0])))
    return _r("fx.overlap", "fail" if hit else "pass", "holdout rows in train" if hit else "ok", hit=hit)


def check_len(keys):
    return _r("fx.len", n=len(keys))


def check_env():
    return _r("fx.env", names=sorted(k for k in os.environ if redact.SECRET_NAME.search(k)))


def check_raises():
    raise ValueError("ZQX-SENTINEL-41")


def check_leaky():
    return _r("fx.leaky", "warn", "ZQX-SENTINEL-41", x="ZQX-SENTINEL-41")


def check_str(s):
    return _r("fx.str", s=s)
'''
YAML_EXTRA = '''
fx.alpha:
  entry: leakage:check_alpha
  args: {alpha: 0.05}
  citation: "fixture"
stat.srm:
  entry: leakage:check_srm
  args: {alpha: 0.001}
  on_fail_default: gate
  blocking_default: true
  citation: "fixture"
fx.overlap:
  entry: leakage:check_overlap
  binds: {rows: "$dataset.rows", other: "$dataset.holdout_keys"}
  citation: "fixture"
fx.frames:
  entry: leakage:check_frames
  binds: {rows: "$dataset.rows", other: "$dataset.holdout_keys"}
  citation: "fixture"
fx.frames2:
  entry: leakage:check_frames2
  binds: {again: "$dataset.rows"}
  citation: "fixture"
fx.reserved:
  entry: leakage:check_frames
  binds: {rows: "$dataset.dsa_checks_payload", other: "$dataset.rows"}
  citation: "fixture"
fx.nontab:
  entry: leakage:check_frames
  binds: {rows: "$dataset.split_spec", other: "$dataset.rows"}
  citation: "fixture"
fx.len:
  entry: leakage:check_len
  binds: {keys: "$artifact.split_spec.train_keys"}
  citation: "fixture"
fx.env:
  entry: leakage:check_env
  citation: "fixture"
fx.raises:
  entry: leakage:check_raises
  citation: "fixture"
fx.leaky:
  entry: leakage:check_leaky
  citation: "fixture"
fx.str:
  entry: leakage:check_str
  binds: {s: "$args.s"}
  citation: "fixture"
'''
MIN_ENV = ("PATH", "SYSTEMROOT", "TEMP", "TMP")
CSV = b"a,b\n1,2\n3,4\n"


def spec_of(check_id: str, **args: Any) -> CheckSpec:
    return CheckSpec(id=check_id, args=args)


class FakeClient:
    """The `SandboxClient` methods a round calls. `execute` stages the inputs and runs `dsa_kernel.checks.run_payload` in this
    process under a minimal environment, then answers as sandboxd would (the line on stdout, `checks.json` collected)."""

    def __init__(self, blobs: Blobs, tmp: Path) -> None:
        self.blobs, self.tmp, self.n = blobs, tmp, 0
        self.creates: list[Any] = []
        self.staged: list[list[str]] = []
        self.requests: list[c.ExecuteRequest] = []
        self.create_error: Exception | None = None
        self.change: dict[str, Any] = {}
        self.mutate_line: Callable[[str], str | None] = lambda line: line

    async def create_kernel(self, request: c.KernelCreate) -> KernelState:
        self.creates.append(request)
        if self.create_error is not None:
            raise self.create_error
        return KernelState(kernel_id="k1", state="ready", profile=request.profile, image_digest=IMAGE_DIGEST)

    async def get_kernel(self, kernel_id: str) -> KernelState:
        return KernelState(kernel_id=kernel_id, state="ready", profile="small", image_digest=IMAGE_DIGEST)

    async def stage(self, project: str, inputs: list[str]) -> list[dict[str, Any]]:
        self.staged.append(list(inputs))
        return [{"sha256": s, "size_bytes": len(self.blobs.data[s])} for s in inputs]

    async def execute(self, kernel_id: str, request: c.ExecuteRequest, *, read_timeout_s: float | None = None) -> c.ExecuteResponse:
        self.requests.append(request)
        base = dict(session=request.session, timeout_s_used=request.timeout_s, cpu_s=1.0)
        if not request.session.endswith(":checks"):
            return c.ExecuteResponse.model_validate(response(**base, **self.change))
        self.n += 1
        into, outd = self.tmp / f"in{self.n}", self.tmp / f"out{self.n}"
        into.mkdir()
        outd.mkdir()
        paths = {}
        for name, sha in request.inputs:
            paths[name] = into / name
            paths[name].write_bytes(self.blobs.data[sha])
        env = {k: os.environ[k] for k in MIN_ENV if k in os.environ}
        with patch.dict(os.environ, env, clear=True):
            line = kernel_checks.run_payload(paths[ct.PAYLOAD_INPUT].read_bytes(), outd, inputs=paths,
                                             limit=lambda seconds: contextlib.nullcontext())
        data = (outd / "checks.json").read_bytes()
        sha = self.blobs.put(data)
        shown = self.mutate_line(line)
        text = "" if shown is None else shown + "\n"
        body = dict(base, kernel_seq=0, setup_code="DSA_SEED = 7", outputs=[{"output_type": "stream", "name": "stdout", "text": text}],
                    collected=[{"path": "checks.json", "sha256": sha, "size_bytes": len(data), "error": None}])
        return c.ExecuteResponse.model_validate(response(**{**body, **self.change}))


class Calls:
    """A fake `AttemptCalls.sandbox`, as tests/engine/substrate_fake.py's durable call: issue hook, thunk, commit hook, journal. A
    `Calls` built over an existing journal is a re-drive: a recorded call returns its body and never runs the thunk."""

    def __init__(self, ctx: Any, journal: dict[int, tuple[str, Any, Any]] | None = None) -> None:
        self.ctx, self.seq = ctx, 0
        self.journal = {} if journal is None else journal
        self.hooks: dict[int, Any] = {}

    async def sandbox(self, name: str, request: Any, thunk: Callable, hooks: Any) -> Any:
        self.seq += 1
        wire = json.loads(json.dumps(request))
        if self.seq in self.journal:
            recorded = self.journal[self.seq]
            assert recorded[:2] == (name, wire)
            return recorded[2]
        spec = SimpleNamespace(run_id=RUN, revision=1, step_id=self.ctx.step.id, attempt=self.ctx.attempt, call_seq=self.seq,
                               call_key=hashlib.sha256(f"{RUN}:{self.seq}".encode()).hexdigest(), name=name)
        await hooks.on_issue(None, spec, 1)
        try:
            body = json.loads(json.dumps(await thunk()))
        except Exception as error:
            await hooks.on_error(None, spec, 1, error)
            raise
        await hooks.on_commit(None, spec, 1, json.loads(json.dumps(body)))
        self.journal[self.seq] = (name, wire, body)
        self.hooks[self.seq] = hooks
        return body

    def named(self, name: str) -> list[tuple[str, Any, Any]]:
        return [row for _, row in sorted(self.journal.items()) if row[0] == name]


class Round:
    """The world of one step `ml.split` with the fixture pack pinned, the fake sandbox and the fake ledger."""

    def __init__(self, tmp_path: Path, monkeypatch: Any, *, run_left: int = 6000, prereg: Preregistration | None = None) -> None:
        self.root = tmp_path / "content"
        content(self.root, {'  citation: "fixture (an estimator)"': '  citation: "fixture (an estimator)"\n' + YAML_EXTRA})
        (self.root / "skills" / PACK / "checks" / "leakage.py").write_text(LEAK_PY, encoding="utf-8", newline="\n")
        self.catalogue = load_catalogue(self.root)
        assert self.catalogue.issues == (), self.catalogue.issues
        self.pack = self.catalogue.packs[PACK]
        step = make_step("ml.split", confirmatory=prereg is not None,
                         outputs=(out("split_spec", "spec.json"), out("holdout_keys", "dataset.tabular"),
                                  out("rows", "dataset.tabular"), out("result", "result.json")))
        step = step.model_copy(update={"budget": Budget(usd=0.1, tokens=1000, wall_s=600, sandbox_cpu_s=6000)})
        plan = make_plan([step], prereg=prereg, skills=((PACK, self.pack.digest),))
        plan = plan.model_copy(update={"pins": plan.pins.model_copy(update={"images": (("ds-py", IMAGE_DIGEST),)})})
        self.fx = Fixture(plan, "ml.split")
        self.ctx = self.fx.ctx
        self.ctx.run.project_id = PROJECT
        self.ctx.ledger = FakeLedger(run_left, run_left)
        self.ctx.call_seconds = self._seconds
        self.store, self.events = FakeStore(), []
        self.client = FakeClient(self.fx.blobs, tmp_path)
        self.clock = [0.0]

        async def sleep(seconds: float) -> None:
            self.clock[0] += seconds
        st.configure(client=self.client, store=self.store, clock=lambda: self.clock[0], sleep=sleep)

        async def append(conn, run, kind, *, actor, data=None, step_id=None, attempt=None, call_seq=None, level="info", **kw):
            self.events.append((kind, dict(data or {})))
            return len(self.events)
        monkeypatch.setattr(st, "append_event", append)
        self.calls = Calls(self.ctx)

    @staticmethod
    async def _seconds(before_call_seq: int) -> float:
        return 0.0

    def entries(self, *specs: CheckSpec) -> tuple:
        return tuple((s, self.catalogue.checks[s.id].entry, self.pack) for s in specs)

    @staticmethod
    def args_of(entries: tuple) -> list[dict[str, Any]]:
        return [{**e.args, **s.args} for s, e, _ in entries]

    async def run(self, *specs: CheckSpec, outputs: tuple = (), args: Any = "composed",
                  calls: Calls | None = None) -> tuple[CheckResult, ...]:
        entries = self.entries(*specs)
        given = self.args_of(entries) if args == "composed" else args
        return await ct.SandboxChecks(self.root).run(entries, ctx=self.ctx, calls=calls or self.calls, outputs=outputs, args=given)

    def written(self, **named: Any) -> tuple:
        return self.fx.written(**named)

    def checks_calls(self) -> list[tuple[str, Any, Any]]:
        return self.calls.named("checks.kernel")


@pytest.fixture
def rnd(tmp_path, monkeypatch):
    r = Round(tmp_path, monkeypatch)
    yield r
    st.reset()


SPLIT = {"train_times": [1, 2], "test_times": [3, 4], "train_keys": ["a", "b"], "test_keys": ["c"]}


def messages(results: tuple[CheckResult, ...]) -> list[tuple[str, str]]:
    return [(r.status, r.message) for r in results]


# A1: the runner hands the kernel its outputs and the composed arguments -----------------------------------------------------------


async def test_a_runner_over_a_recording_kernel_gets_its_outputs_and_the_deviated_arguments(tmp_path, monkeypatch):
    block = Preregistration(primary_metric="m", hypotheses=(Hypothesis(id="H1", claim="c", family="welch_t", alpha=0.05),))
    r = Round(tmp_path, monkeypatch, prereg=block)
    try:
        kernel = FakeKernel()
        written = r.written(split_spec=SPLIT)
        spec = spec_of("fx.alpha", alpha="$prereg.hypotheses.0.alpha")
        deviations = (dev("hypotheses.H1.alpha", 0.1),)
        report = await CheckRunner(r.catalogue, kernel=kernel).run(
            spec, ctx=r.ctx, outputs=written, claims=(), calls=r.calls, deviations=deviations)
        assert report.status == "pass" and kernel.received == [(written, ({"alpha": 0.1},))]
        real = CheckRunner(r.catalogue, kernel=ct.SandboxChecks(r.root))
        report = await real.run(spec, ctx=r.ctx, outputs=written, claims=(), calls=r.calls, deviations=deviations)
        assert report.result.details["alpha"] == 0.1                       # the deviated value reached the function
    finally:
        st.reset()


async def test_without_args_or_with_another_count_every_check_is_checks_args_missing_and_nothing_is_called(rnd):
    for args in (None, [{}]):
        results = await rnd.run(spec_of("fx.alpha"), spec_of("fx.env"), args=args)
        assert messages(results) == [("error", "checks_args_missing")] * 2
    assert rnd.calls.journal == {} and rnd.client.requests == [] and rnd.client.creates == []


# M5b-D3: the pack's pin ------------------------------------------------------------------------------------------------------------


async def test_the_pinned_module_source_travels_in_the_payload(rnd):
    assert messages(await rnd.run(spec_of("fx.alpha"))) == [("pass", "ok")]
    payload = json.loads(rnd.fx.blobs.data[rnd.client.staged[0][0]])
    only = payload["checks"][0]
    assert only["source"] == LEAK_PY and (only["module"], only["function"], only["check_id"]) == ("leakage", "check_alpha", "fx.alpha")
    assert only["kwargs"] == {"alpha": 0.05} and only["datasets"] == {}


async def test_a_pack_changed_after_pinning_raises_before_any_call(rnd):
    path = rnd.root / "skills" / PACK / "checks" / "leakage.py"
    path.write_text(LEAK_PY + "\n# edited\n", encoding="utf-8", newline="\n")
    with pytest.raises(StepKindUnavailable, match=f"^pack_changed:{PACK}$"):
        await rnd.run(spec_of("fx.alpha"))
    assert rnd.calls.journal == {} and rnd.client.requests == []


async def test_a_module_that_changes_between_the_two_reads_raises(rnd, monkeypatch):
    path = rnd.root / "skills" / PACK / "checks" / "leakage.py"
    real = ct.load_pack

    def load_then_edit(*a, **k):
        loaded = real(*a, **k)
        path.write_bytes(path.read_bytes() + b"# raced\n")
        return loaded
    monkeypatch.setattr(ct, "load_pack", load_then_edit)
    with pytest.raises(StepKindUnavailable, match=f"^pack_changed:{PACK}$"):
        await rnd.run(spec_of("fx.alpha"))
    assert rnd.calls.journal == {}


# A3: the call rule ------------------------------------------------------------------------------------------------------------------


async def test_temporal_split_is_called_with_its_binds_and_embargo_only_and_an_entry_arg_reaches_its_function(rnd):
    written = rnd.written(split_spec=SPLIT)
    results = await rnd.run(spec_of("leak.temporal_split", time_column="t", embargo=3), spec_of("fx.alpha"), outputs=written)
    assert messages(results) == [("pass", "ok")] * 2
    assert results[0].details == {"n_train": 2, "n_test": 2, "embargo": 3}          # time_column never reached the function
    assert results[1].details == {"alpha": 0.05}                                   # the entry's own default, unbound
    payload = json.loads(rnd.fx.blobs.data[rnd.client.staged[0][0]])
    assert payload["checks"][0]["kwargs"] == {"train_times": [1, 2], "test_times": [3, 4], "embargo": 3}


# Revision 8: one name once, the payload as an input --------------------------------------------------------------------------------


async def test_two_entries_naming_one_dataset_list_it_once_and_both_read_its_one_staged_file(rnd):
    written = rnd.written(rows=CSV, holdout_keys=b"k\nx\n")
    results = await rnd.run(spec_of("fx.frames"), spec_of("fx.frames2"), outputs=written)
    assert [plain(r.details) for r in results] == [{"n": 2, "m": 1, "cols": ["a", "b"]}, {"n": 2}]
    names = [n for n, _ in rnd.client.requests[0].inputs]
    assert sorted(names) == sorted(["dsa_checks_payload", "holdout_keys", "rows"]) and len(set(names)) == 3
    payload = json.loads(rnd.fx.blobs.data[rnd.client.requests[0].inputs[0][1]])
    assert payload["checks"][0]["datasets"] == {"rows": {"input": "rows", "kind": "dataset.tabular"},
                                                "other": {"input": "holdout_keys", "kind": "dataset.tabular"}}
    assert payload["checks"][1]["datasets"] == {"again": {"input": "rows", "kind": "dataset.tabular"}}
    assert dict(rnd.client.requests[0].inputs)["rows"] == rnd.fx.blobs.put(CSV)     # one staged sha256 for both readers


async def test_a_dataset_named_like_the_payload_input_or_of_a_non_tabular_kind_is_a_bind_error(rnd):
    written = rnd.written(rows=CSV, split_spec=SPLIT)
    for check_id in ("fx.reserved", "fx.nontab"):
        with pytest.raises(BindError):
            await rnd.run(spec_of(check_id), outputs=written)
    assert rnd.calls.journal == {}


async def test_a_tabular_output_named_like_the_payload_input_is_a_bind_error_before_any_call(rnd):
    rnd.ctx.step = rnd.ctx.step.model_copy(update={"outputs": (*rnd.ctx.step.outputs, out("dsa_checks_payload", "dataset.tabular"))})
    written = rnd.written(rows=CSV, dsa_checks_payload=CSV)
    with pytest.raises(BindError, match="reserved name"):
        await rnd.run(spec_of("fx.reserved"), outputs=written)
    assert rnd.calls.journal == {}


async def test_the_check_reads_the_registered_output_not_a_file_the_analyst_rewrote_under_work_after_collection(rnd, tmp_path):
    written = rnd.written(rows=CSV, holdout_keys=b"k\n3\n")                      # the collected holdout_keys: key 3 is also a train row
    work = tmp_path / "work"
    work.mkdir()
    (work / "holdout_keys").write_bytes(b"k\n99\n")                              # the analyst's rewrite: no overlap any more
    results = await rnd.run(spec_of("fx.overlap"), outputs=written)
    assert messages(results) == [("fail", "holdout rows in train")]               # the planted leak still fails
    registered = next(o.sha256 for o in written if o.name == "holdout_keys")
    assert dict(rnd.client.requests[0].inputs)["holdout_keys"] == registered
    assert hashlib.sha256((work / "holdout_keys").read_bytes()).hexdigest() != registered


async def test_stat_srm_gets_alpha_from_its_entry_in_its_functions_kwargs(rnd):
    results = await rnd.run(spec_of("stat.srm"))
    assert messages(results) == [("pass", "ok")] and results[0].details == {"alpha": 0.001}
    payload = json.loads(rnd.fx.blobs.data[rnd.client.requests[0].inputs[0][1]])
    assert payload["checks"][0]["kwargs"] == {"alpha": 0.001} and payload["checks"][0]["datasets"] == {}


async def test_the_payload_travels_as_an_input_so_5000_long_train_keys_run(rnd):
    keys = [f"customer-{i:06d}-abcdefghijklmnop" for i in range(5000)]
    written = rnd.written(split_spec={**SPLIT, "train_keys": keys})
    results = await rnd.run(spec_of("fx.len"), outputs=written)
    assert (results[0].status, results[0].details) == ("pass", {"n": 5000})
    request = rnd.client.requests[0]
    assert request.code == ct.CHECKS_BOOTSTRAP and len(rnd.fx.blobs.data[request.inputs[0][1]]) > 100_000
    assert request.inputs[0][0] == "dsa_checks_payload"


async def test_a_payload_above_the_cap_is_not_sent_and_every_check_is_checks_payload_too_large(rnd, monkeypatch):
    monkeypatch.setattr(ct, "CHECKS_PAYLOAD_MAX_BYTES", 10)
    results = await rnd.run(spec_of("fx.alpha"), spec_of("fx.env"))
    assert messages(results) == [("error", "checks_payload_too_large")] * 2
    assert rnd.calls.journal == {} and rnd.client.requests == []


async def test_a_ref_too_large_binding_propagates(rnd):
    with pytest.raises(RefTooLarge):
        await rnd.run(spec_of("fx.len"), outputs=rnd.written(split_spec=b" " * PROFILE_MAX_BYTES + b"{}"))


# A5: the kernel call, the hooks, the mapping ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("refusal", [
    SandboxRefused(SandboxError(code="not_found", message="no kernel")),
    SandboxRefused(SandboxError(code="profile_exceeds_budget", message="too big")),     # prepare_kernel's `skip` body
    SandboxUnavailable(sent=False),
], ids=["404", "skip", "unavailable"])
async def test_a_kernel_that_cannot_be_prepared_is_checks_kernel_unavailable_and_the_attempt_goes_on(rnd, refusal):
    rnd.client.create_error = refusal
    results = await rnd.run(spec_of("fx.alpha"), spec_of("fx.env"))
    assert messages(results) == [("error", "checks_kernel_unavailable")] * 2
    assert rnd.checks_calls() == [] and rnd.client.requests == []


@pytest.mark.parametrize("change", [{"status": "timeout"}, {"status": "oom", "oom_killed": True, "oom_cause": "limit"},
                                    {"status": "lost"}], ids=["timeout", "oom", "lost"])
async def test_a_timeout_oom_or_lost_execute_is_checks_kernel_unavailable_with_no_step_up(rnd, change):
    rnd.client.change = change
    results = await rnd.run(spec_of("fx.alpha"))
    assert messages(results) == [("error", "checks_kernel_unavailable")]
    assert len(rnd.client.creates) == 1 and len(rnd.client.requests) == 1                # no retry on a larger profile


@pytest.mark.parametrize("status", ["error", "interrupted"])
async def test_an_error_or_interrupted_execute_is_checks_output_invalid(rnd, status):
    rnd.client.change = {"status": status}
    assert messages(await rnd.run(spec_of("fx.alpha"))) == [("error", "checks_output_invalid")]


@pytest.mark.parametrize("code", ["disk_low", "not_found"])
async def test_a_refused_execute_body_is_checks_kernel_unavailable(rnd, monkeypatch, code):
    async def refuse(*a, **k):
        raise SandboxRefused(SandboxError(code=code, message="refused"))
    monkeypatch.setattr(rnd.client, "execute", refuse)
    assert messages(await rnd.run(spec_of("fx.alpha"))) == [("error", "checks_kernel_unavailable")]


async def test_three_entries_journal_390_s_and_the_seed_and_the_execute_sends_the_hooks_clamped_t(rnd):
    written = rnd.written(split_spec=SPLIT)
    specs = (spec_of("leak.temporal_split", time_column="t", embargo=0), spec_of("leak.split_disjoint"), spec_of("fx.alpha"))
    results = await rnd.run(*specs, outputs=written)
    assert [r.status for r in results] == ["pass"] * 3
    (name, request, _), = rnd.checks_calls()
    session = f"{RUN}:ml.split:1:checks"
    assert request["session"] == session and request["timeout_s"] == 390 and request["code"] == ct.CHECKS_BOOTSTRAP
    assert request["seed"] == step_seed(1, "ml.split") and request["mask_pii"] is True
    assert set(request) == {"session", "code", "inputs", "timeout_s", "seed", "mask_pii"}
    sent = rnd.client.requests[0]
    hooks = rnd.calls.hooks[max(rnd.calls.hooks)]
    assert sent.timeout_s == hooks.inner.t == 390 and sent.cell_id == hooks.call_key and sent.session == session
    assert (sent.run_id, sent.step_id, sent.attempt, sent.seed) == (RUN, "ml.split", 1, step_seed(1, "ml.split"))
    assert [(p.path, p.max_bytes) for p in sent.collect] == [("checks.json", st.COLLECT_ASK_BYTES)]
    assert sent.show == hooks.inner.call.show


async def test_the_execute_sends_the_hooks_clamped_t_when_the_budget_is_short(tmp_path, monkeypatch):
    r = Round(tmp_path, monkeypatch, run_left=200)                       # 2 CPUs: 100 s left
    try:
        await r.run(spec_of("fx.alpha"))
        (_, request, _), = r.checks_calls()
        assert request["timeout_s"] == 150 and r.client.requests[0].timeout_s == 100
    finally:
        st.reset()


async def test_one_journal_entry_per_round_a_re_drive_issues_none_and_the_round_settles_and_records_once(rnd):
    assert messages(await rnd.run(spec_of("fx.alpha"))) == [("pass", "ok")]
    assert len(rnd.checks_calls()) == 1 and len(rnd.calls.named("sandbox.kernel")) == 1
    key = rnd.calls.hooks[2].call_key
    assert [(k, kw["call_key"]) for k, kw in rnd.ctx.ledger.log if k in ("reserve", "commit")] == [("reserve", key), ("commit", key)]
    assert len(rnd.store.executions) == 1 and rnd.store.executions[0]["status"] == "ok"
    again = Calls(rnd.ctx, rnd.calls.journal)                            # the attempt is driven again
    assert messages(await rnd.run(spec_of("fx.alpha"), calls=again)) == [("pass", "ok")]
    assert len(rnd.client.requests) == 1 and len(rnd.client.creates) == 1 and len(rnd.store.executions) == 1


async def test_two_rounds_use_the_same_session_id_and_each_its_own_call(rnd):
    await rnd.run(spec_of("fx.alpha"))
    await rnd.run(spec_of("fx.alpha"))
    assert [q.session for q in rnd.client.requests] == [f"{RUN}:ml.split:1:checks"] * 2
    assert len(rnd.checks_calls()) == 2 and len(rnd.store.executions) == 2


def degraded(rnd: Round) -> list[dict]:
    return [d for k, d in rnd.events if k == "service.degraded"]


async def _analyst_execute(rnd: Round, change: dict[str, Any]) -> tools.ToolOutput:
    rnd.client.change = change
    call = tools.ToolCall(ctx=rnd.ctx, args=st.SandboxExecArgs(code="x = 1"), call_seq=9, show=rnd.calls.hooks[2].inner.call.show,
                          prepared={"state": "ready", "kernel": {"kernel_id": "k1", "profile": "small"}}, call_key="9" * 64)
    hooks = st.exec_hooks(call)
    call = dataclasses.replace(call, hooks=hooks)
    spec = SimpleNamespace(run_id=RUN, revision=1, step_id="ml.split", attempt=1, call_seq=9, call_key="9" * 64, name="sandbox.exec")
    await hooks.on_issue(None, spec, 1)
    output = await st.run_cell(call, code="x = 1")
    await hooks.on_commit(None, spec, 1, {"data": output.data})
    return output


async def test_a_round_appends_no_kernel_recreated_even_after_an_earlier_ok_execute(rnd):
    await rnd.run(spec_of("fx.alpha"))
    await rnd.run(spec_of("fx.alpha"))                                   # prior_ok is true now, kernel_seq is 0
    assert degraded(rnd) == []


PREV = {"run_id": RUN, "step_id": "ml.split", "attempt": 1}


async def test_the_analysts_next_execute_after_a_round_appends_none_but_its_text_has_the_fresh_note(rnd):
    await rnd.run(spec_of("fx.alpha"))
    rnd.store.last_name = "checks.kernel"
    output = await _analyst_execute(rnd, {"kernel_seq": 0, "prev_execute": PREV, "setup_code": "DSA_SEED = 7"})
    assert degraded(rnd) == [] and "fresh namespace" in output.text


async def test_the_same_execute_with_no_previous_execute_appends_kernel_recreated(rnd):
    await rnd.run(spec_of("fx.alpha"))
    rnd.store.last_name = "checks.kernel"
    output = await _analyst_execute(rnd, {"kernel_seq": 0, "prev_execute": None, "setup_code": "DSA_SEED = 7"})
    assert degraded(rnd) == [{"service": "sandbox", "reason": "kernel_recreated"}] and "fresh namespace" in output.text


async def test_another_attempts_previous_execute_still_appends_kernel_recreated(rnd):
    await rnd.run(spec_of("fx.alpha"))
    rnd.store.last_name = "checks.kernel"
    await _analyst_execute(rnd, {"kernel_seq": 0, "prev_execute": {**PREV, "attempt": 2}, "setup_code": "DSA_SEED = 7"})
    assert degraded(rnd) == [{"service": "sandbox", "reason": "kernel_recreated"}]


# section 3 step 4: the line, the file, the mapping --------------------------------------------------------------------------------------


async def test_a_message_reaches_the_cas_file_only_never_the_line_the_request_or_the_journal(rnd):
    results = await rnd.run(spec_of("fx.leaky"))
    assert (results[0].status, results[0].message, results[0].details) == ("warn", SENT, {"x": SENT})
    (_, request, body), = rnd.checks_calls()
    assert SENT not in json.dumps(request) and SENT not in json.dumps(body)
    assert any(SENT.encode() in blob for blob in rnd.fx.blobs.data.values())


def _flip_status(line: str) -> str:
    doc = json.loads(line[len(kernel_checks.LINE_PREFIX):])
    doc["results"][0]["status"] = "fail"
    return kernel_checks.LINE_PREFIX + json.dumps(doc)


def _bad_sha(line: str) -> str:
    doc = json.loads(line[len(kernel_checks.LINE_PREFIX):])
    doc["sha256"] = "0" * 64
    return kernel_checks.LINE_PREFIX + json.dumps(doc)


@pytest.mark.parametrize("mutate", [_flip_status, _bad_sha, lambda line: None, lambda line: line + "\n" + line,
                                    lambda line: "DSA_CHECKS not json", lambda line: "DSA_CHECKS []"],
                         ids=["status", "sha", "missing", "twice", "not_json", "wrong_shape"])
async def test_a_line_that_disagrees_with_the_file_or_is_missing_makes_every_check_checks_output_invalid(rnd, mutate):
    rnd.client.mutate_line = mutate
    results = await rnd.run(spec_of("fx.alpha"), spec_of("fx.str", s="x"))
    assert messages(results) == [("error", "checks_output_invalid")] * 2


async def test_a_blob_missing_from_the_cas_is_checks_output_invalid(rnd):
    run = rnd.client.execute

    async def lose(*a, **k):
        answer = await run(*a, **k)
        rnd.fx.blobs.data.pop(answer.collected[0].sha256)
        return answer
    rnd.client.execute = lose
    assert messages(await rnd.run(spec_of("fx.alpha"))) == [("error", "checks_output_invalid")]


async def test_a_raising_check_is_error_with_its_type_name_only_and_the_others_still_run(rnd):
    results = await rnd.run(spec_of("fx.raises"), spec_of("fx.alpha"))
    assert messages(results) == [("error", "ValueError"), ("pass", "ok")]
    assert not any(SENT.encode() in blob for blob in rnd.fx.blobs.data.values() if blob.startswith(b'{"results"'))


async def test_an_artifact_string_that_looks_like_code_is_checked_as_data(rnd):
    hostile = "'); import os; print('DSA_CHECKS []')#"
    results = await rnd.run(spec_of("fx.str", s=hostile))
    assert (results[0].status, results[0].details) == ("pass", {"s": hostile})
    assert rnd.client.requests[0].code == ct.CHECKS_BOOTSTRAP


async def test_a_check_sees_no_secret_named_variable_under_the_fake_clients_minimal_environment(rnd, monkeypatch):
    monkeypatch.setenv("DSA_TEST_TOKEN", "planted-value-0123")             # present in this process, absent in the round
    results = await rnd.run(spec_of("fx.env"))
    assert (results[0].status, plain(results[0].details)) == ("pass", {"names": []})
    assert os.environ["DSA_TEST_TOKEN"] == "planted-value-0123"            # the patch restored the process environment


# the selectors that pick sandbox.exec calls never pick a `checks.kernel` call ---------------------------------------------------------------


def test_the_notebook_replay_and_repro_selectors_never_pick_checks_kernel():
    assert "checks.kernel" not in NOTEBOOK_TOOLS and "checks.kernel" not in CELL_TOOLS
    assert not fnmatchcase("checks.kernel", "sandbox.exec*")


def test_the_constants_are_the_frozen_ones():
    assert (ct.CHECK_WALL_S, ct.CHECKS_PAYLOAD_MAX_BYTES, ct.PAYLOAD_INPUT) == (120, 67_108_864, "dsa_checks_payload")
    assert ct.CHECKS_BOOTSTRAP == "import dsa_kernel.checks as _c; _c.run_input('dsa_checks_payload')"


async def test_an_agent_that_reuses_a_checks_session_is_a_protocol_failure_and_stops_the_kernel(h):  # noqa: F811
    state = await h.create()
    session = mk_session() + ":checks"
    assert (await h.execute(state.kernel_id, execute_request("c1", session=session))).status == "ok"
    h.agent.overrides.update(started=False, setup_code=None)             # a stale namespace: the round would read old inputs
    second = await h.execute(state.kernel_id, execute_request("c2", session=session))
    assert second.status == "lost" and state.kernel_id not in h.sd.kernels
