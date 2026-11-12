"""M4-10 (docs/contracts/M4b.md section 5.5, Revision 7): `dsa replay --audit --cells` re-executes the recorded cells on a kernel.

The kernel is `FakeSandboxd`, which follows sandboxd's execute protocol (M4a section 3.4, `sandboxd/app.py`): one session per
kernel, a different session switches the old one out and starts a fresh namespace (`started`, `kernel_seq` 0, the real
`setup_code`), a held `(session, cell_id)` key answers the stored body and runs nothing, the out_dir carries the boot id, run id
and cell id. A "live run" is the same fake driven with the recorded session and `cell_id = call_key`. Hermetic: no container.

Limit of the fake: real sandboxd's `collect` writes the collected files into the shared content-addressed store and makes
out_dirs under the project's work folder (`sandboxd/app.py`). The fake writes nothing, so the read-only tests prove the recorded
run (journal, outbox, artifact store) is untouched, not that sandboxd is. Those CAS and work-folder writes follow §5.5 (the
journaled collect items are sent) and are outside "nothing written to the recorded run".
"""
from __future__ import annotations

import hashlib
import json
from argparse import Namespace
from dataclasses import replace
from types import SimpleNamespace

import pytest

from ds_agents import cli_replay
from ds_agents.engine import replay
from ds_agents.engine.journal import CallRow, Journal
from ds_agents.engine.program import AttemptRow
from ds_agents.engine.replay import CellMeta, replay_cells
from ds_agents.kernel_agent.setup import setup_code
from ds_agents.plan.canonical import call_key, jcs, step_seed, substrate_ref
from ds_agents.policy.data_policy import show_limits
from ds_agents.sandboxd.contract import (
    CollectedItem,
    ExecuteRequest,
    ExecuteResponse,
    KernelCreate,
    KernelState,
    SandboxUnavailable,
)
from tests.engine.support import MemoryBlobs
from tests.engine.test_cli_replay import wired  # noqa: F401
from tests.engine.test_runtime import KEY, RUN, SID, make  # noqa: F401

REAL_CLIENT = getattr(cli_replay, "_sandbox_client", None)
SECRET = "SECRET-VALUE-4711"
DATA = "d" * 64
DIGEST = "sha256:" + "a" * 64
INPUTS = (("data", DATA),)
LIVE_SESSION = f"{RUN}:{SID}:1"
REDACTED_MAX_N = 37                                    # the step's unit bound a redacted recording carries (M4a Revision 17)


class FakeSandboxd:
    """sandboxd's execute protocol on one kernel (see the module docstring)."""

    def __init__(self, boot: str, *, tamper: bool = False) -> None:
        self.boot, self.tamper = boot, tamper
        self.session: str | None = None
        self.seq = 0
        self.out_dir = ""
        self.keys: dict[tuple[str, str], ExecuteResponse] = {}
        self.log: list[tuple] = []                  # ("create"|"stage"|"execute"|"delete", ...)
        self.requests: list[ExecuteRequest] = []    # every request the replay sent
        self.before_execute = None                  # called with (fake, request) before the replay's execute runs

    async def create_kernel(self, request: KernelCreate) -> KernelState:
        self.log.append(("create", request.profile, request.image_digest))
        self.profile, self.image_digest = request.profile, request.image_digest
        return KernelState(kernel_id="stack-k-demo-py-abc", state="ready", profile=request.profile,
                           image_digest=request.image_digest)

    async def get_kernel(self, kernel_id: str) -> KernelState:
        raise AssertionError("the fake kernel is always ready")

    async def delete_kernel(self, kernel_id: str) -> None:
        self.log.append(("delete", kernel_id))
        raise AssertionError("a replay never DELETEs a kernel (Revision 6): it would stop a live run's kernel")

    async def stage(self, project: str, inputs: list[str]) -> list[dict]:
        self.log.append(("stage", project, tuple(inputs)))
        return [{"sha256": sha, "size_bytes": 10} for sha in inputs]

    def crash(self) -> None:
        self.session, self.seq = None, 0

    async def execute(self, kernel_id: str, request: ExecuteRequest, *, read_timeout_s: float | None = None) -> ExecuteResponse:
        self.log.append(("execute", request.session, request.cell_id))
        self.requests.append(request)
        if self.before_execute is not None:
            self.before_execute(self, request)
        return self.run(request)

    def run(self, request: ExecuteRequest) -> ExecuteResponse:
        held = self.keys.get((request.session, request.cell_id))
        if held is not None:
            return held                                              # M4a-D19: the stored body, nothing runs
        started = self.session != request.session
        if started:
            self.session, self.seq = request.session, 0
            self.out_dir = f"/work/out/{self.boot}/{request.run_id}/{request.step_id}/{request.attempt}/{request.cell_id}"
        kernel_seq = self.seq
        self.seq = 1 if started else self.seq + 1
        text = f"{hashlib.sha256(request.code.encode()).hexdigest()[:10]} {SECRET} out={self.out_dir} cell={request.cell_id}"
        if self.tamper:
            text += " drift"
        collected = tuple(CollectedItem(path=c.path, sha256=hashlib.sha256((request.code + c.path).encode()).hexdigest(),
                                        size_bytes=len(request.code)) for c in request.collect)
        response = ExecuteResponse(
            status="ok", outputs=({"output_type": "stream", "name": "stdout", "text": text},), error=None,
            execution_count=self.seq, session=request.session, image_digest=self.image_digest,
            setup_code=(setup_code(request.seed, list(request.inputs), self.out_dir, request.show.model_dump())
                        if started else None),
            collected=collected, duration_ms=5, agent_duration_ms=None, queued_ms=0, timeout_s_used=request.timeout_s,
            mem_peak=None, mem_need_peak=None, mem_need_start=None, oom_killed=False, oom_cause=None, cpu_s=None,
            disk_write_bytes=None, cpu_contended=False, cpu_s_between=None, disk_write_bytes_between=None, prev_execute=None,
            kernel_seq=kernel_seq, profile=self.profile, invalid=())
        self.keys[(request.session, request.cell_id)] = response
        return response


class ReadOnlyBlobs(MemoryBlobs):
    """A replay reads the CAS only."""

    async def put_bytes(self, data: bytes) -> str:
        raise AssertionError("a replay never writes to the artifact store")

    async def has(self, sha256: str) -> bool:
        return sha256 in self.blobs


class Recorded(SimpleNamespace):
    """journal, blobs, meta, the live fake, and the call keys by call_seq."""


async def record(rig, cells, *, crash_before=(), no_response=(), refused=(), policy="cloud_ok", live=None) -> Recorded:
    """A live run of `cells` ((code, collect paths) in call order) on a fake kernel, journaled the way the tool journals it.
    `crash_before` indexes start a fresh namespace (kernel_seq 0 mid-attempt); `no_response` indexes ran live but were journaled
    as a `SandboxUnavailable` error with no ExecuteResponse."""
    live = live or FakeSandboxd("boot-live")
    live.profile, live.image_digest = "small", DIGEST
    blobs = MemoryBlobs()
    calls, meta, keys = {}, {}, {}
    show = show_limits(policy, max_n=REDACTED_MAX_N)
    seed = step_seed(rig.plan.pins.seed_root, SID)
    for i, (code, paths) in enumerate(cells):
        seq = i + 1
        key = keys[seq] = call_key(run_id=RUN, step_key=KEY, attempt=1, call_seq=seq)
        if i in crash_before:
            live.crash()
        request = ExecuteRequest(session=LIVE_SESSION, cell_id=key, code=code, timeout_s=60, seed=seed, inputs=INPUTS,
                                 mask_pii=policy != "local_only", show=show, run_id=RUN, step_id=SID, attempt=1,
                                 collect=tuple({"path": p, "max_bytes": 1000} for p in paths))
        response = None if i in refused else live.run(request)      # a refusal never reached the kernel
        req_body = {"tool": "sandbox.exec", "args": {"code": code, "collect": [{"path": p} for p in paths]}, "call_id": f"c{seq}"}
        req_sha = await blobs.put_bytes(jcs(req_body))
        if i in refused:
            body = {"refused": {"code": "bad_args", "message": "m"}}
            calls[(1, SID, 1, seq)] = CallRow(key, "ok", req_sha, await blobs.put_bytes(jcs(body)), None, 0.0)
        elif i in no_response:
            calls[(1, SID, 1, seq)] = CallRow(key, "error", req_sha, None, {"type": "SandboxUnavailable", "message": "x"}, 0.0)
        else:
            body = {"text": "t", "data": {"response": response.model_dump(mode="json"), "kernel_id": "k", "lineage": {}},
                    "written": [], "warnings": []}
            calls[(1, SID, 1, seq)] = CallRow(key, "ok", req_sha, await blobs.put_bytes(jcs(body)), None, 0.0)
        meta[key] = CellMeta("sandbox.exec", INPUTS)
    attempt = AttemptRow(1, SID, 1, "succeeded", KEY, "interactive", substrate_ref(RUN, 1, SID, 1), (), None, None, None)
    run = replace(rig.run, attempts=(attempt,), data_policy=policy)
    journal = Journal(run=run, plans={1: rig.plan}, calls=calls, gates={}, answers={}, outbox=(), exhausted={})
    return Recorded(journal=journal, blobs=blobs, meta=meta, live=live, keys=keys)


class Ids:
    """Fresh replay run ids: run_ + 26 Crockford characters, a new one per call."""

    def __init__(self) -> None:
        self.drawn: list[str] = []

    def __call__(self) -> str:
        self.drawn.append("run_" + f"{len(self.drawn) + 1001:026d}")
        return self.drawn[-1]


async def cells_replay(rec, fake, *, blobs=None, new_run_id=None):
    return await replay_cells(rec.journal, blobs or rec.blobs, rec.meta, fake, new_run_id=new_run_id or Ids())


CELLS = [(f"x = {i}", ["out.json"] if i == 1 else []) for i in range(4)]


def verdicts(report):
    return [v.verdict for v in report.attempts[0].calls]


# --- section 5.5 on a fake kernel ----------------------------------------------------------------------------------------------


async def test_a_clean_run_replays_to_equal_outputs_on_a_fresh_session_with_fresh_keys(make):  # noqa: F811
    rec = await record(make(), CELLS)
    fake = FakeSandboxd("boot-replay")
    ids_ = Ids()
    report = await cells_replay(rec, fake, new_run_id=ids_)
    assert report.ok and verdicts(report) == ["ok"] * 4 and not report.attempts[0].interrupted
    # the paths differ by boot id, run id and cell id, and still compare equal; the secret value is in both
    assert SECRET in rec.blobs.blobs[rec.journal.calls[(1, SID, 1, 1)].response_sha256].decode()
    recorded_keys = set(rec.keys.values())
    assert len(fake.requests) == 4
    for req in fake.requests:
        assert req.session.startswith(ids_.drawn[0] + ":") and req.session != LIVE_SESSION      # never a recorded session
        assert req.cell_id not in recorded_keys and len(req.cell_id) == 64                      # never a recorded cell_id
        assert req.run_id == ids_.drawn[0] and req.timeout_s == 60
        assert req.seed == step_seed(rec.journal.plans[1].pins.seed_root, SID)
        assert req.inputs == INPUTS and req.mask_pii is True
    assert fake.requests[0].cell_id == hashlib.sha256(("replay:" + rec.keys[1]).encode()).hexdigest()
    assert [tuple(c.path for c in r.collect) for r in fake.requests] == [(), ("out.json",), (), ()]
    assert [e[0] for e in fake.log if e[0] != "execute"].count("create") == 1
    assert ("create", "small", DIGEST) in fake.log and ("stage", "demo", (DATA,)) in fake.log
    assert len(ids_.drawn) == 1                                    # one kernel_seq 0 call: one replay run id


async def test_a_crash_reset_session_replays_to_equal_outputs_with_a_new_session_per_kernel_seq_0_call(make):  # noqa: F811
    rec = await record(make(), CELLS, crash_before={2})
    seqs = [rec.journal.calls[(1, SID, 1, s)] for s in (1, 2, 3, 4)]
    assert [json.loads(rec.blobs.blobs[r.response_sha256])["data"]["response"]["kernel_seq"] for r in seqs] == [0, 1, 0, 1]
    fake, ids_ = FakeSandboxd("boot-replay"), Ids()
    report = await cells_replay(rec, fake, new_run_id=ids_)
    assert report.ok and verdicts(report) == ["ok"] * 4
    assert len(ids_.drawn) == 2
    sessions = [r.session.split(":")[0] for r in fake.requests]
    assert sessions == [ids_.drawn[0]] * 2 + [ids_.drawn[1]] * 2        # a session switch, never a DELETE
    assert not any(e[0] == "delete" for e in fake.log)


async def test_a_changed_output_is_a_mismatch_that_prints_digests_and_never_the_value(make):  # noqa: F811
    rec = await record(make(), CELLS)
    report = await cells_replay(rec, FakeSandboxd("boot-replay", tamper=True))
    assert not report.ok and set(verdicts(report)) == {"mismatch"}
    detail = report.attempts[0].calls[0].detail
    assert "outputs" in detail and "sha256" in detail and "first difference" in detail
    assert SECRET not in detail and "x = 0" not in detail and "drift" not in detail


async def test_a_kernel_that_answers_an_old_key_never_passes_as_a_re_execution(make):  # noqa: F811
    rec = await record(make(), CELLS)

    class Dedup(FakeSandboxd):
        def run(self, request):                       # answers from the recorded run: the replay's session is not fresh
            return rec.live.keys[(LIVE_SESSION, rec.keys[1])]
    report = await cells_replay(rec, Dedup("boot-replay"))
    assert not report.ok and verdicts(report)[0] == "replay_interrupted"       # the answer is not our session's: never a pass


# --- Revision 7 -----------------------------------------------------------------------------------------------------------------


async def test_a_live_execute_between_calls_2_and_3_makes_call_3_interrupted_and_restarts_once(make):  # noqa: F811
    rec = await record(make(), CELLS)
    fake, ids_ = FakeSandboxd("boot-replay"), Ids()
    fired: list[int] = []

    def live_run_executes(fake, request):
        if len(fake.requests) == 3 and not fired:      # about to run the replay's third execute
            fired.append(1)
            # a live run's execute on the same kernel: it switches the replay's session out
            fake.run(request.model_copy(update={"session": f"{RUN}:{SID}:2", "cell_id": "f" * 64}))
    fake.before_execute = live_run_executes
    report = await cells_replay(rec, fake, new_run_id=ids_)
    attempt = report.attempts[0]
    assert attempt.interrupted == (3,) and attempt.restarted
    assert "mismatch" not in verdicts(report)                  # an interruption is never an output mismatch
    assert verdicts(report) == ["ok"] * 4 and report.ok        # the one restart re-executed from the last kernel_seq 0 call
    assert len(fake.requests) == 7                             # calls 1, 2, 3 (interrupted), then 1, 2, 3, 4
    assert len(ids_.drawn) == 2 and fake.requests[3].session != fake.requests[0].session
    assert fake.requests[3].code == "x = 0"                    # from call 1: the attempt's last journaled kernel_seq 0 call


async def test_a_second_interruption_ends_the_attempt_interrupted_and_the_restart_is_once(make):  # noqa: F811
    rec = await record(make(), CELLS)
    fake = FakeSandboxd("boot-replay")

    def live_run_always(fake, request):
        if len([r for r in fake.requests if r.session == request.session]) == 3:
            fake.run(request.model_copy(update={"session": f"{RUN}:{SID}:2",
                                                "cell_id": hashlib.sha256(request.session.encode()).hexdigest()}))
    fake.before_execute = live_run_always
    report = await cells_replay(rec, fake)
    assert not report.ok and verdicts(report) == ["ok", "ok", "replay_interrupted", "not_replayed"]
    assert report.attempts[0].interrupted == (3, 3) and len(fake.requests) == 6         # 3 + 3: no third pass


async def test_a_tampered_kernel_seq_cannot_loop_the_replay(make):  # noqa: F811
    rec = await record(make(), CELLS)
    key = rec.keys[3]
    row = rec.journal.calls[(1, SID, 1, 3)]
    body = json.loads(rec.blobs.blobs[row.response_sha256])
    body["data"]["response"]["kernel_seq"] = 9                  # the journal says 9, a kernel answers 2
    sha = await rec.blobs.put_bytes(jcs(body))
    rec.journal.calls[(1, SID, 1, 3)] = replace(row, response_sha256=sha)
    fake = FakeSandboxd("boot-replay")
    report = await cells_replay(rec, fake)
    assert verdicts(report)[2] == "replay_interrupted" and not report.ok and key
    assert len(fake.requests) == 6                              # restarted once, interrupted again, then stopped


async def test_a_journaled_error_with_no_execute_response_is_not_sent_and_the_next_call_is_unreplayable(make):  # noqa: F811
    rec = await record(make(), CELLS, no_response={1})          # call 2 ran live (so call 3 has kernel_seq 2) but has no response
    fake = FakeSandboxd("boot-replay")
    report = await cells_replay(rec, fake)
    assert verdicts(report) == ["ok", "not_sent", "unreplayable", "unreplayable"] and not report.ok
    assert [r.code for r in fake.requests] == ["x = 0"]  # call 2 was not sent; call 3 and its follower were not sent either
    assert report.attempts[0].interrupted == () and not report.attempts[0].restarted         # no restart: it meets the same gap
    named = report.attempts[0].calls[2].detail
    assert "kernel_seq 2" in named and "no ExecuteResponse" in named


async def test_a_gap_before_a_new_kernel_seq_0_call_does_not_hide_the_calls_after_it(make):  # noqa: F811
    rec = await record(make(), CELLS, no_response={1}, crash_before={2})
    report = await cells_replay(rec, FakeSandboxd("boot-replay"))
    assert verdicts(report) == ["ok", "not_sent", "ok", "ok"] and report.ok


async def test_the_started_flag_alone_makes_a_call_interrupted_where_session_and_kernel_seq_agree(make):  # noqa: F811
    rec = await record(make(), CELLS)

    class NoSetup(FakeSandboxd):                      # kernel_seq 0 answered with right session and seq, but not `started`
        def run(self, request):
            r = super().run(request)
            return r.model_copy(update={"setup_code": None}) if r.kernel_seq == 0 else r
    report = await cells_replay(rec, NoSetup("boot-replay"))
    assert verdicts(report)[0] == "replay_interrupted" and not report.ok
    assert "ok" not in verdicts(report)[:1] and "mismatch" not in verdicts(report)

    class SpuriousSetup(FakeSandboxd):                # kernel_seq 1 answered with right session and seq, but `started`
        def run(self, request):
            r = super().run(request)
            return r.model_copy(update={"setup_code": "x = 1"}) if r.kernel_seq == 1 else r
    report = await cells_replay(rec, SpuriousSetup("boot-replay"))
    assert verdicts(report)[1] == "replay_interrupted" and not report.ok and "mismatch" not in verdicts(report)


async def test_a_kernel_that_is_not_ready_is_polled_a_bounded_number_of_times_then_a_sandbox_error(make):  # noqa: F811
    rec = await record(make(), CELLS)
    polls: list[str] = []
    naps: list[float] = []

    class Queued(FakeSandboxd):
        async def create_kernel(self, request):
            return (await super().create_kernel(request)).model_copy(update={"state": "queued"})

        async def get_kernel(self, kernel_id):
            polls.append(kernel_id)
            return KernelState(kernel_id=kernel_id, state="queued", profile="small", image_digest=DIGEST)

    async def nap(s):
        naps.append(s)
    fake = Queued("boot-replay")
    report = await replay_cells(rec.journal, rec.blobs, rec.meta, fake, new_run_id=Ids(), sleep=nap, ready_wait_s=4)
    assert verdicts(report) == ["sandbox_error"] + ["not_replayed"] * 3 and not report.ok
    assert "queued" in report.attempts[0].calls[0].detail
    assert len(polls) == 2 and len(naps) == 2 and fake.requests == []                # bounded, and nothing executed


async def test_a_kernel_that_is_starting_then_ready_is_polled_once_and_used(make):  # noqa: F811
    rec = await record(make(), CELLS)
    polls: list[str] = []

    class Starting(FakeSandboxd):
        async def create_kernel(self, request):
            return (await super().create_kernel(request)).model_copy(update={"state": "starting"})

        async def get_kernel(self, kernel_id):
            polls.append(kernel_id)
            return KernelState(kernel_id=kernel_id, state="ready", profile="small", image_digest=DIGEST)

    async def nap(s):
        return None
    report = await replay_cells(rec.journal, rec.blobs, rec.meta, Starting("boot-replay"), new_run_id=Ids(), sleep=nap,
                                ready_wait_s=4)
    assert report.ok and len(polls) == 1

    class Stopped(FakeSandboxd):
        async def create_kernel(self, request):
            return (await super().create_kernel(request)).model_copy(update={"state": "stopped"})
    report = await replay_cells(rec.journal, rec.blobs, rec.meta, Stopped("boot-replay"), new_run_id=Ids(), sleep=nap)
    assert verdicts(report)[0] == "sandbox_error" and "stopped" in report.attempts[0].calls[0].detail


async def test_a_later_output_naming_an_earlier_cell_id_is_not_a_mismatch(make):  # noqa: F811
    class Ref(FakeSandboxd):                           # every later cell's output names the session's first cell id (marker file)
        def run(self, request):
            held = self.keys.get((request.session, request.cell_id))
            if held is None and self.session != request.session:
                self.first = request.cell_id
            r = super().run(request)
            if held is not None or r.kernel_seq == 0:
                return r
            text = r.outputs[0]["text"] + f" see cell_{self.first}.txt"
            r = r.model_copy(update={"outputs": ({**r.outputs[0], "text": text},)})
            self.keys[(request.session, request.cell_id)] = r
            return r
    rec = await record(make(), CELLS, live=Ref("boot-live"))
    report = await cells_replay(rec, Ref("boot-replay"))
    assert report.ok and verdicts(report) == ["ok"] * 4


# --- malformed rows: unreplayable naming step, attempt and call, never an exception ---------------------------------------------


def nested(depth: int) -> bytes:
    return b"[" * depth + b"]" * depth


@pytest.mark.parametrize("damage", ["response_deep", "request_deep", "response_not_json", "response_not_object", "no_code",
                                    "huge_code", "bad_shape", "blob_missing", "no_kernel_seq", "request_not_object",
                                    "request_str", "request_int"])
async def test_a_malformed_journal_row_is_unreplayable_naming_the_call_and_never_an_exception(make, damage):  # noqa: F811
    rec = await record(make(), CELLS[:2])
    row = rec.journal.calls[(1, SID, 1, 2)]
    body = json.loads(rec.blobs.blobs[row.response_sha256])
    request = json.loads(rec.blobs.blobs[row.request_sha256])
    response_sha, request_sha = row.response_sha256, row.request_sha256
    if damage == "response_deep":
        response_sha = await rec.blobs.put_bytes(nested(200_000))
    elif damage == "request_deep":
        request_sha = await rec.blobs.put_bytes(nested(200_000))
    elif damage == "response_not_json":
        response_sha = await rec.blobs.put_bytes(b"\xff not json")
    elif damage == "response_not_object":
        response_sha = await rec.blobs.put_bytes(b'"text"')
    elif damage == "request_not_object":
        request_sha = await rec.blobs.put_bytes(b"[]")
    elif damage == "request_str":
        request_sha = await rec.blobs.put_bytes(b'"x"')
    elif damage == "request_int":
        request_sha = await rec.blobs.put_bytes(b"7")
    elif damage == "no_code":
        request["args"] = {}
        request_sha = await rec.blobs.put_bytes(jcs(request))
    elif damage == "huge_code":
        request["args"]["code"] = "x" * 100_001
        request_sha = await rec.blobs.put_bytes(jcs(request))
    elif damage == "bad_shape":
        body["data"]["response"]["status"] = "weird"
        response_sha = await rec.blobs.put_bytes(jcs(body))
    elif damage == "blob_missing":
        response_sha = "e" * 64
    elif damage == "no_kernel_seq":
        body["data"]["response"]["kernel_seq"] = None
        response_sha = await rec.blobs.put_bytes(jcs(body))
    rec.journal.calls[(1, SID, 1, 2)] = replace(row, response_sha256=response_sha, request_sha256=request_sha)
    report = await cells_replay(rec, FakeSandboxd("boot-replay"))
    assert not report.ok and verdicts(report) == ["ok", "unreplayable"]
    detail = report.attempts[0].calls[1].detail
    assert SID in detail and "attempt 1" in detail and "call 2" in detail
    assert "x" * 50 not in detail and "[[[[" not in detail


async def test_a_runtime_refusal_row_is_not_sent_and_the_attempt_still_passes(make):  # noqa: F811
    rec = await record(make(), CELLS, refused=(1,))
    fake = FakeSandboxd("boot-replay")
    report = await cells_replay(rec, fake)
    assert verdicts(report) == ["ok", "not_sent", "ok", "ok"] and report.ok and len(fake.requests) == 3


async def test_a_session_that_never_started_in_the_journal_is_unreplayable(make):  # noqa: F811
    rec = await record(make(), CELLS)
    for seq in (1,):                                       # drop the kernel_seq 0 call: the first call is kernel_seq 1
        del rec.journal.calls[(1, SID, 1, seq)]
    fake = FakeSandboxd("boot-replay")
    report = await cells_replay(rec, fake)
    assert verdicts(report) == ["unreplayable"] * 3 and fake.requests == [] and not report.ok


async def test_a_replay_that_compared_nothing_is_not_ok(make):  # noqa: F811
    rec = await record(make(), CELLS)
    report = await cells_replay(SimpleNamespace(**{**vars(rec), "meta": {}}), FakeSandboxd("boot-replay"))
    assert not report.ok and report.attempts == ()


async def test_a_sandbox_error_is_named_and_ends_the_attempt(make):  # noqa: F811
    rec = await record(make(), CELLS)

    class Down(FakeSandboxd):
        async def execute(self, *a, **kw):
            raise SandboxUnavailable(sent=True)
    report = await cells_replay(rec, Down("boot-replay"))
    assert verdicts(report) == ["sandbox_error"] + ["not_replayed"] * 3 and not report.ok
    assert report.attempts[0].calls[0].detail.endswith("sandbox_error unavailable")


# --- guarantees -----------------------------------------------------------------------------------------------------------------


async def test_a_replay_is_read_only_on_the_run_and_issues_no_egress_call(make):  # noqa: F811
    rec = await record(make(), CELLS, policy="local_only")
    before = (dict(rec.journal.calls), dict(rec.blobs.blobs), rec.journal.outbox, rec.journal.run)
    blobs = ReadOnlyBlobs()
    blobs.blobs = rec.blobs.blobs
    fake = FakeSandboxd("boot-replay")
    report = await cells_replay(rec, fake, blobs=blobs)
    assert report.ok
    assert (dict(rec.journal.calls), dict(rec.blobs.blobs), rec.journal.outbox, rec.journal.run) == before
    assert {e[0] for e in fake.log} == {"create", "stage", "execute"}              # no egress grant, no delete, nothing else
    assert all(r.mask_pii is False and r.show.small_cell_n == 0 for r in fake.requests)    # the run's own data_policy


async def test_a_redacted_replay_sends_the_unit_bound_its_recorded_setup_cell_carries(make):  # noqa: F811
    """M4a Revision 17: the replay's limits are the attempt's own, read from its recorded setup cell; never a guessed bound."""
    rec = await record(make(), CELLS, policy="redacted")
    fake = FakeSandboxd("boot-replay")
    report = await cells_replay(rec, fake)
    assert report.ok and verdicts(report) == ["ok"] * 4
    assert {r.show.max_n for r in fake.requests} == {REDACTED_MAX_N} and all(r.show.small_cell_n == 10 for r in fake.requests)


async def test_a_redacted_attempt_recorded_before_the_unit_bound_is_unreplayable(make):  # noqa: F811
    rec = await record(make(), CELLS, policy="redacted")
    for key, row in list(rec.journal.calls.items()):                     # strip max_n from the recorded setup cell
        body = json.loads(rec.blobs.blobs[row.response_sha256]) if row.response_sha256 else None
        setup = body and body["data"]["response"]["setup_code"]
        if setup:
            body["data"]["response"]["setup_code"] = setup.replace(f", max_n={REDACTED_MAX_N})", ")")
            rec.journal.calls[key] = replace(row, response_sha256=await rec.blobs.put_bytes(jcs(body)))
    fake = FakeSandboxd("boot-replay")
    report = await cells_replay(rec, fake)
    assert not report.ok and verdicts(report) == ["unreplayable"] * 4 and fake.requests == []
    assert "max_n" in report.attempts[0].calls[0].detail


async def test_load_cell_meta_reads_only(make):  # noqa: F811
    statements: list[str] = []

    class Result:
        async def fetchall(self):
            return [("k" * 64, "sandbox.exec", [["data", DATA]]), ("j" * 64, "profiler.profile", None)]

    class Conn:
        def transaction(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, query, params=None):
            statements.append(query)
            return Result()
    meta = await replay.load_cell_meta(Conn(), RUN)
    assert meta == {"k" * 64: CellMeta("sandbox.exec", (("data", DATA),)), "j" * 64: CellMeta("profiler.profile", None)}
    assert all(s.lstrip().upper().startswith(("SELECT", "SET TRANSACTION")) for s in statements)
    assert any("READ ONLY" in s.upper() for s in statements)


@pytest.mark.parametrize("inputs", [[["data"]], [["a", "b", "c"]], {"ab": 1}, "ab", [["a", 1]], [["a", "b"], 7]])
async def test_a_malformed_inputs_column_is_unreplayable_never_an_exception_or_a_misread(make, inputs):  # noqa: F811
    class Result:
        async def fetchall(self):
            return [(rec.keys[2], "sandbox.exec", inputs)]

    class Conn:
        def transaction(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, query, params=None):
            return Result()
    rec = await record(make(), CELLS[:2])
    meta = await replay.load_cell_meta(Conn(), RUN)
    assert meta[rec.keys[2]].inputs is None
    rec.meta[rec.keys[2]] = meta[rec.keys[2]]
    report = await cells_replay(rec, FakeSandboxd("boot-replay"))
    assert verdicts(report) == ["ok", "unreplayable"]
    detail = report.attempts[0].calls[1].detail
    assert "core.sandbox_executions.inputs" in detail and SID in detail and "call 2" in detail


async def test_a_profiler_cell_comes_from_the_body_data_code(make):  # noqa: F811
    rec = await record(make(), CELLS[:1])
    row = rec.journal.calls[(1, SID, 1, 1)]
    body = json.loads(rec.blobs.blobs[row.response_sha256])
    body["data"]["code"] = "x = 0"
    request = await rec.blobs.put_bytes(jcs({"tool": "profiler.profile", "args": {"table": "data"}, "call_id": "c1"}))
    rec.journal.calls[(1, SID, 1, 1)] = replace(row, request_sha256=request, response_sha256=await rec.blobs.put_bytes(jcs(body)))
    rec.meta[rec.keys[1]] = CellMeta("profiler.profile", INPUTS)
    fake = FakeSandboxd("boot-replay")
    report = await cells_replay(rec, fake)
    assert report.ok and fake.requests[0].code == "x = 0"


# --- the CLI --------------------------------------------------------------------------------------------------------------------


@pytest.fixture
def cli(monkeypatch, wired):  # noqa: F811
    """`_replay` with the audit, the meta loader and the sandbox client replaced."""
    state = SimpleNamespace(fake=FakeSandboxd("boot-replay"), rec=None, closed=False, audit_rc_ok=True)

    async def audit(run_id, program=None, cas_dir=None):
        from ds_agents.engine.replay import AttemptReport, ReplayReport
        report = ReplayReport((AttemptReport(1, SID, 1, ok=True),))
        return cli_replay.Audit(report, state.rec.journal, "fixture", 0)

    async def load_meta(conn, run_id):
        return state.rec.meta

    class Client:
        def __getattr__(self, name):
            return getattr(state.fake, name)

        async def aclose(self):
            state.closed = True
    monkeypatch.setattr(cli_replay, "_audit", audit)
    monkeypatch.setattr(cli_replay, "load_cell_meta", load_meta)
    monkeypatch.setattr(cli_replay, "_sandbox_client", lambda: Client())
    monkeypatch.setattr(cli_replay, "_cas", lambda cas_dir: state.rec.blobs)
    return state


def run_cells(cas="x"):
    return cli_replay._replay(Namespace(run=RUN, program=None, cas=cas, cells=True))


async def test_the_cells_flag_is_on_the_replay_command():
    import argparse
    parser = argparse.ArgumentParser()
    cli_replay.register(parser.add_subparsers())
    assert parser.parse_args(["replay", "r", "--audit", "--cells"]).cells is True
    assert parser.parse_args(["replay", "r", "--audit"]).cells is False


async def test_the_command_exits_2_with_a_message_when_the_sandboxd_url_is_malformed(make, cli, monkeypatch, capsys):  # noqa: F811
    import asyncio
    cli.rec = await record(make(), CELLS)
    monkeypatch.setattr(cli_replay, "_sandbox_client", REAL_CLIENT)
    monkeypatch.setenv("DSA_SANDBOXD_URL", "::bad::")
    monkeypatch.setenv("DSA_SANDBOXD_TOKEN", "dummy-token")
    assert await asyncio.to_thread(run_cells) == 2
    err = capsys.readouterr().err
    assert err.startswith("replay:") and "DSA_SANDBOXD_URL" in err and "::bad::" not in err and "Traceback" not in err


async def test_the_command_passes_and_prints_counts_and_digests_but_no_code_and_no_output(make, cli, capsys):  # noqa: F811
    import asyncio
    cli.rec = await record(make(), CELLS)
    assert await asyncio.to_thread(run_cells) == 0
    out = capsys.readouterr()
    assert "cells ok" in out.out and "4 of 4" in out.out
    assert SECRET not in out.out + out.err and "x = 0" not in out.out + out.err and cli.closed


async def test_the_command_exits_1_on_an_interrupted_or_mismatching_cell_without_printing_values(make, cli, capsys):  # noqa: F811
    import asyncio
    cli.rec = await record(make(), CELLS)
    cli.fake.tamper = True
    assert await asyncio.to_thread(run_cells) == 1
    out = capsys.readouterr()
    assert "cells DIFF" in out.out and "mismatch" in out.out and "sha256" in out.out
    assert SECRET not in out.out + out.err and "drift" not in out.out + out.err and "Traceback" not in out.err


async def test_the_command_exits_2_with_a_message_when_sandboxd_is_not_configured(make, cli, monkeypatch, capsys):  # noqa: F811
    import asyncio
    cli.rec = await record(make(), CELLS)
    monkeypatch.setattr(cli_replay, "_sandbox_client", REAL_CLIENT)
    monkeypatch.delenv("DSA_SANDBOXD_URL", raising=False)
    monkeypatch.delenv("DSA_SANDBOXD_TOKEN", raising=False)
    assert await asyncio.to_thread(run_cells) == 2
    err = capsys.readouterr().err
    assert err.startswith("replay:") and "DSA_SANDBOXD_URL" in err and "Traceback" not in err


# --- Revision 23 (the lead's closing rulings) ----------------------------------------------------------------------------------

async def _journal_as(rec, seq, **fields):
    row = rec.journal.calls[(1, SID, 1, seq)]
    body = json.loads(rec.blobs.blobs[row.response_sha256])
    body["data"]["response"].update(fields)
    rec.journal.calls[(1, SID, 1, seq)] = replace(row, response_sha256=await rec.blobs.put_bytes(jcs(body)))


@pytest.mark.parametrize("status, kernel_seq", [("oom", 0), ("oom", None), ("lost", 0)])
async def test_a_call_journaled_oom_or_lost_is_not_re_executed_and_the_next_session_still_replays(make, status, kernel_seq):  # noqa: F811
    rec = await record(make(), CELLS, crash_before={1})         # call 2 opens a fresh session, as after a kernel that ended
    await _journal_as(rec, 1, status=status, kernel_seq=kernel_seq, outputs=[], error=None, execution_count=None,
                      setup_code=None, oom_killed=status == "oom", oom_cause="unknown" if status == "oom" else None)
    fake = FakeSandboxd("boot-replay")
    report = await cells_replay(rec, fake)
    assert verdicts(report) == ["not_sent", "ok", "ok", "ok"] and report.ok
    assert [r.code for r in fake.requests] == ["x = 1", "x = 2", "x = 3"]       # the cell that ended its kernel is never re-run
    assert status in report.attempts[0].calls[0].detail


def test_an_attempt_with_nothing_comparable_passes_but_a_report_needs_one_compared_call():
    from ds_agents.engine.replay import CallVerdict, CellsAttempt, CellsReport
    empty = CellsAttempt(1, SID, 1, (CallVerdict(1, "k1", "not_sent"),))
    good = CellsAttempt(1, SID, 2, (CallVerdict(1, "k2", "ok"),))
    bad = CellsAttempt(1, SID, 3, (CallVerdict(1, "k3", "unreplayable"),))
    assert empty.ok and CellsReport((empty, good)).ok
    assert not CellsReport((empty,)).ok and not CellsReport(()).ok and not CellsReport((good, bad)).ok


async def _damage(rec, seq):
    row = rec.journal.calls[(1, SID, 1, seq)]
    rec.journal.calls[(1, SID, 1, seq)] = replace(row, response_sha256=await rec.blobs.put_bytes(b"\xff not json"))


async def test_a_call_after_a_damaged_row_is_unreplayable_and_nothing_more_is_sent(make):  # noqa: F811
    rec = await record(make(), CELLS[:3])
    await _damage(rec, 2)
    fake = FakeSandboxd("boot-replay")
    report = await cells_replay(rec, fake)
    assert verdicts(report) == ["ok", "unreplayable", "unreplayable"] and not report.ok
    assert [r.code for r in fake.requests] == ["x = 0"]


@pytest.mark.parametrize("case", ["interrupted", "unreplayable", "damaged", "nothing_comparable"])
async def test_the_command_exits_1_and_names_the_call_for_each_verdict_that_is_not_a_pass(make, cli, capsys, case):  # noqa: F811
    import asyncio
    cli.rec = await record(make(), CELLS[:3], refused=(0, 1, 2) if case == "nothing_comparable" else ())
    want = ["unreplayable"]
    if case == "interrupted":
        def live_run_always(fake, request):                     # a live run switches every replay session out at its 2nd cell
            if len([r for r in fake.requests if r.session == request.session]) == 2:
                fake.run(request.model_copy(update={"session": f"{RUN}:{SID}:2",
                                                    "cell_id": hashlib.sha256(request.session.encode()).hexdigest()}))
        cli.fake.before_execute = live_run_always
        want = ["replay_interrupted", "not_replayed"]
    elif case == "unreplayable":
        del cli.rec.journal.calls[(1, SID, 1, 1)]               # no kernel_seq 0 call opens the session
    elif case == "damaged":
        await _damage(cli.rec, 2)
    assert await asyncio.to_thread(run_cells) == 1
    out = capsys.readouterr()
    if case == "nothing_comparable":
        assert "cells ok" in out.out and "nothing compared" in out.err and "0 of 3" in out.out
    else:
        assert "cells DIFF" in out.out and all(f"  {v}: step {SID} attempt 1 call" in out.out for v in want)
    assert "Traceback" not in out.out + out.err and SECRET not in out.out + out.err and "x = 0" not in out.out + out.err


async def test_a_skipped_oom_call_that_started_a_session_closes_the_replay_session(make):  # noqa: F811
    rec = await record(make(), CELLS, crash_before={1})         # journaled kernel_seq 0, 0, 1, 2
    await _journal_as(rec, 2, status="oom", oom_killed=True, oom_cause="unknown")   # the kernel lived on: call 3 is kernel_seq 1
    fake = FakeSandboxd("boot-replay")
    report = await cells_replay(rec, fake)
    assert verdicts(report) == ["ok", "not_sent", "unreplayable", "unreplayable"] and not report.ok
    assert [r.code for r in fake.requests] == ["x = 0"]         # calls 3 and 4 never run in call 1's namespace


async def test_the_command_exits_2_without_a_traceback_when_the_token_is_not_ascii(make, cli, monkeypatch, capsys):  # noqa: F811
    import asyncio
    cli.rec = await record(make(), CELLS)
    monkeypatch.setattr(cli_replay, "_sandbox_client", REAL_CLIENT)
    monkeypatch.setenv("DSA_SANDBOXD_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("DSA_SANDBOXD_TOKEN", "dummyézq")
    assert await asyncio.to_thread(run_cells) == 2
    err = capsys.readouterr().err
    assert err.startswith("replay:") and "Traceback" not in err and "é" not in err and "zq" not in err and "\xe9" not in err
