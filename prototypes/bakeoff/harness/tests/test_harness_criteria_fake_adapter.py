"""Criteria 1-6 against an in-process fake adapter: a correct one passes, each seeded flaw fails exactly its criterion.

The fake keeps its durable state in plain dicts (what a real prototype keeps in Postgres) and "kills" a worker by
raising inside its threads at the requested call.committed count; no real signals, no Postgres, no network.
"""
import threading
import time
from decimal import Decimal

import pytest
from harness.adapter import Ctx
from harness.criteria import SHARED
from harness.digest import sha256_hex
from harness.fakes import FakeDriver, artifact_bytes, call_key
from harness.plan import Plan, load_plan
from harness.recorder import MemoryRecorder

SCALE = 0.001


class Killed(Exception):
    pass


class FakeWorker:
    def __init__(self, ad, worker_id, kill_at):
        self.ad, self.worker_id = ad, worker_id
        self.kill_n = int(kill_at.split(":")[1]) if kill_at.startswith("call.committed:") else None
        self.committed = 0
        self.stop = threading.Event()
        self.rc = None
        self.driver = FakeDriver(ad.plan, ad.rec, worker_id=worker_id, time_scale=SCALE)
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    # ---- Worker protocol
    def poll(self):
        return self.rc

    def wait(self, timeout_s):
        self.thread.join(timeout_s)
        return self.rc

    def terminate(self):
        self.stop.set()
        self.thread.join(5)
        self.rc = -15 if self.rc is None else self.rc

    # ---- the "prototype"
    def _loop(self):
        ad = self.ad
        try:
            while not self.stop.is_set():
                for run_id in list(ad.plans):
                    if run_id not in ad.finished and ad.take_lease(run_id, self):
                        self._drive(run_id)
                time.sleep(0.002)
        except Killed:
            self.rc = -9
            self.stop.set()

    def _drive(self, run_id):
        ad, running = self.ad, set()
        with ad.rec.drive(run_id, self.worker_id):
            while not self.stop.is_set():
                done = {s.id for s in ad.plans[run_id].steps if ad.is_done(run_id, s.id)}
                if len(done) == len(ad.plans[run_id].steps):
                    ad.finished.add(run_id)
                    return
                ready = [s for s in ad.plans[run_id].steps
                         if s.id not in done | running and all(n in done for n in s.needs)]
                if "serial" in ad.flaws and running:
                    ready = []
                if "gate_blocks_all" in ad.flaws and (run_id, "s4") not in ad.decisions:
                    ready = [s for s in ready if s.id in ("s2", "s4")]     # nothing else moves until the gate is decided
                for s in ready:
                    running.add(s.id)
                    threading.Thread(target=self._step_guard, args=(run_id, s, running), daemon=True).start()
                time.sleep(0.002)

    def _step_guard(self, run_id, step, running):
        try:
            self._step(run_id, step)
        except Killed:
            self.rc = -9
            self.stop.set()
        finally:
            running.discard(step.id)

    def _step(self, run_id, s):
        ad = self.ad
        rev = ad.revs[run_id]
        attempt = ad.attempts[(run_id, s.id)] = ad.attempts.get((run_id, s.id), 0) + 1
        ad.rec.step_event(run_id, s.id, attempt, "started", self.worker_id)
        if s.gate:
            ad.waiting[run_id] = True
            ad.rec.step_event(run_id, s.id, attempt, "gate_waiting", self.worker_id)
            while (run_id, s.id) not in ad.decisions:
                if self.stop.is_set():
                    return
                time.sleep(0.002)
            ad.waiting[run_id] = False
            ad.rec.step_event(run_id, s.id, attempt, "gate_resolved", self.worker_id)
        elif s.effect:
            key = s.effect.effect_key.format(run_id=run_id)
            if key not in ad.effects or "no_lease" in ad.flaws:
                ad.rec.effect(run_id, key, self.worker_id)
                ad.effects.add(key)
        else:
            inputs = {n: ad.shas[(run_id, n)] for n in s.needs if (run_id, n) in ad.shas}
            responses = []
            for seq, c in enumerate(s.calls, 1):
                key = call_key(run_id, s.id, seq)
                if key in ad.results and "redo" not in ad.flaws:
                    responses.append(ad.results[key])
                    continue
                resp = self.driver.call(run_id, s.id, seq, input_digests=inputs)
                if self.stop.is_set():
                    return
                if c.kind == "llm":
                    ad.rec.charge(run_id, key, Decimal("0.01"), self.worker_id)
                if ad.revs[run_id] == rev:
                    ad.results[key] = resp
                responses.append(resp)
                self.committed += 1
                if self.committed == self.kill_n:
                    raise Killed
            if ad.revs[run_id] != rev and "stale_write" not in ad.flaws:
                return                                           # superseded attempt: drop silently
            data = artifact_bytes(s.id, inputs, responses)
            ad.shas[(run_id, s.id)] = ad.rec.write_artifact(run_id, rev, s.id, attempt, f"{s.id}.json", data, self.worker_id)
            ad.blobs[(run_id, f"{s.id}.json")] = data
        ad.rec.step_event(run_id, s.id, attempt, "finished", self.worker_id)
        ad.done[(run_id, s.id)] = rev


class FakeAdapter:
    name = "dbos"

    def __init__(self, tmp_path, flaws=()):
        self.flaws = set(flaws)
        self.rec = MemoryRecorder(art_dir=tmp_path / "art")
        self.plan = load_plan()
        self.plans, self.revs, self.step_rev = {}, {}, {}
        self.results, self.done, self.decisions, self.shas, self.blobs = {}, {}, {}, {}, {}
        self.attempts, self.waiting, self.finished, self.effects, self.owner = {}, {}, set(), set(), {}
        self.lock = threading.Lock()

    def take_lease(self, run_id, worker):
        if "no_lease" in self.flaws:
            return True
        with self.lock:
            cur = self.owner.get(run_id)
            if cur is None or cur.rc is not None:
                self.owner[run_id] = worker
            return self.owner[run_id] is worker

    def is_done(self, run_id, step_id):
        return self.done.get((run_id, step_id), 0) >= self.step_rev.get((run_id, step_id), 1)

    # ---- Adapter protocol
    def setup(self, env): ...

    def worker_argv(self):
        return []

    def submit(self, run_id, plan):
        self.plans[run_id], self.revs[run_id] = plan, 1
        self.rec.commit_revision(run_id, 1, [s.id for s in plan.steps])

    def decide_gate(self, run_id, step_id, decision):
        self.decisions[(run_id, step_id)] = decision

    def replan(self, run_id, plan):
        old = self.plans[run_id]
        with self.lock:
            self.revs[run_id] += 1
            self.plans[run_id] = plan
            changed = [s.id for s, o in zip(plan.steps, old.steps, strict=True) if s != o]
            for sid in changed:
                self.step_rev[(run_id, sid)] = self.revs[run_id]
                for k in [k for k in self.results if k.startswith(f"{run_id}:{sid}:")]:
                    del self.results[k]
        self.rec.commit_revision(run_id, self.revs[run_id], [] if "small_steps" in self.flaws else changed)
        return self.revs[run_id]

    def status(self, run_id):
        if run_id in self.finished:
            return "succeeded"
        return "waiting" if self.waiting.get(run_id) else "running"

    def replay_offline(self, run_id, art_dir):
        for (rid, name), data in self.blobs.items():
            if rid == run_id:
                out = art_dir / run_id / name
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(data + b" " if "bad_replay" in self.flaws else data)

    def extra_criteria(self):
        return {}

    # ---- harness plumbing
    def ctx(self, run_id):
        n = iter(range(1, 10))
        return Ctx(self, self.plan, run_id, self.rec.art_dir, SCALE, self.rec,
                   lambda kill_at: FakeWorker(self, f"w{next(n)}", kill_at), slack_s=10, poll_s=0.002)


def run(tmp_path, cid, flaws=()):
    ad = FakeAdapter(tmp_path, flaws)
    return SHARED[cid](ad.ctx(f"run{cid}"))


@pytest.mark.parametrize("cid", range(1, 7))
def test_a_correct_adapter_passes_every_shared_criterion(tmp_path, cid):
    r = run(tmp_path, cid)
    assert (r.id, r.status) == (cid, "pass"), r.evidence


# each flaw must fail its criterion for its own reason, never by a timeout caused by a crashed fake
CAUSES = [
    (1, {"serial"}, "s2 was already finished"),                 # s3 waits for s2
    (2, {"gate_blocks_all"}, "s5 finished=False"),              # the other branch only moves once the gate is decided
    (3, {"redo"}, "double charges ['run3:s5:1'"),               # restart re-issues and re-charges committed calls
    (4, {"stale_write"}, "stale writes [('s5', 1)]"),           # the superseded s5 attempt still writes revision 1
    (4, {"small_steps"}, "missing from revision 2 ['s5', 's6']"),  # revision 2 under-reports its changed steps
    (5, {"bad_replay"}, "differing ['s1.json'"),                # replay differs by a byte
    # two workers drive the same run; two threads replace the same artifact file at once, which Windows refuses in one
    # of them, so the thread warning is filtered here (a marker applied inside the test body comes too late)
    pytest.param(6, {"no_lease"}, "overlapping driver pairs 1",
                 marks=pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")),
]


@pytest.mark.parametrize("cid, flaws, cause", CAUSES)
def test_each_seeded_flaw_fails_its_criterion_for_its_cause(tmp_path, cid, flaws, cause):
    r = run(tmp_path, cid, flaws)
    assert (r.id, r.status) == (cid, "fail"), r.evidence
    assert cause in r.evidence and "timed out" not in r.evidence, r.evidence


def test_specific_evidence_for_the_double_charge_flaw(tmp_path):
    r = run(tmp_path, 3, {"redo"})
    assert "run3:s5:1" in r.evidence and r.measurements["double_charges"] >= 1


def test_c3_fails_when_the_worker_is_not_killed(tmp_path):
    ad = FakeAdapter(tmp_path)
    ctx = ad.ctx("run3")
    ctx.slack_s = 0.5
    spawn = ctx.spawn
    ctx.spawn = lambda kill_at: spawn("")          # the injector never fires
    r = SHARED[3](ctx)
    assert r.status == "fail" and "expected SIGKILL" in r.evidence


def test_every_criterion_leaves_no_pending_work_so_all_pass_in_sequence_on_one_store(tmp_path):
    ad = FakeAdapter(tmp_path)
    results = [SHARED[cid](ad.ctx(f"run{cid}")) for cid in range(1, 7)]
    assert [(r.id, r.status) for r in results] == [(c, "pass") for c in range(1, 7)], [r.evidence for r in results]
    assert set(ad.plans) == ad.finished or all(r in ad.finished for r in ad.plans)


def test_a_hung_scenario_is_a_failed_criterion_not_an_exception(tmp_path):
    ad = FakeAdapter(tmp_path)
    ctx = ad.ctx("run1")
    ctx.slack_s = 0.3
    ctx.spawn = lambda kill_at: type("Idle", (), {"worker_id": "w1", "poll": lambda s: None, "wait": lambda s, t: None,
                                                 "terminate": lambda s: None})()
    r = SHARED[1](ctx)
    assert r.status == "fail" and "timed out" in r.evidence


def test_the_criteria_never_branch_on_the_adapter_name():
    import inspect

    from harness import criteria
    src = inspect.getsource(criteria)
    assert ".name" not in src.replace("fn.__name__", "") and "adapter.name" not in src
    assert sorted(SHARED) == [1, 2, 3, 4, 5, 6]


def test_fake_adapter_sanity_artifacts_are_hashes_of_their_bytes(tmp_path):
    ad = FakeAdapter(tmp_path)
    ctx = ad.ctx("runX")
    ad.submit("runX", ad.plan)
    ctx.start_worker()
    ctx.wait_until(lambda: ad.waiting.get("runX"), 1000, "gate")
    ad.decide_gate("runX", "s4", "approve")
    ctx.wait_until(lambda: ad.status("runX") == "succeeded", 1000, "done")
    ctx.close()
    files = sorted(p.name for p in (tmp_path / "art" / "runX").iterdir())
    assert files == ["s1.json", "s2.json", "s3.json", "s5.json", "s6.json"]
    w = {x.name: x.sha256 for x in ad.rec.snapshot("runX").writes}
    assert w["s1.json"] == sha256_hex((tmp_path / "art/runX/s1.json").read_bytes())
    assert isinstance(ad.plan, Plan)
