"""The agent's sessions with a fake kernel manager (docs/contracts/M4a.md §4.1, §4.2, §4.3; ADR-0008 §1.3 b; M4-2).

No real kernel, process or ``/proc``: ``tests.kernel_agent.support`` injects the manager and the ``os`` layer, and the cgroup is
a directory of files under ``tmp_path``.
"""
from __future__ import annotations

import base64
import json
import subprocess
import threading
import time
from pathlib import Path

import pytest

from ds_agents.kernel_agent.outputs import load_dsa_kernel
from ds_agents.kernel_agent.session import AgentExecute, BadRequest, Config, SessionManager, SessionStartError, parse_execute
from ds_agents.kernel_agent.setup import setup_code
from tests.kernel_agent.support import (
    EMAIL,
    RUN,
    KernelIsolationError,
    RecordingOps,
    World,
    execute_body,
    execute_request,
    manager_factory,
    real_masking,
)


class Env:
    def __init__(self, tmp_path: Path, loader=None, **kw):
        self.world = World()
        self.clock = [0.0]
        self.cgroup = tmp_path / "cg"
        self.work = tmp_path / "work"
        self.work.mkdir()
        self.config = Config(work=str(self.work), cgroup=str(self.cgroup), default_grace_s=kw.pop("grace", 0.3))
        self.environ = {"KERNEL_TOKEN": "secret-token", "PYTHONHASHSEED": "0", "HOME": "/tmp"}
        self.mgr = SessionManager(config=self.config, ops=RecordingOps(self.world), manager_factory=manager_factory(self.world),
                                  environ=self.environ, masking_loader=loader or load_dsa_kernel,
                                  clock=lambda: self.clock[0], **kw)

    def run(self, **over) -> dict:
        req = execute_request(**over)
        if self.mgr._cur is None:                    # the real setup cell creates out_dir, exclusively (§4.2); the fake does not
            self.mgr._host(req.out_dir).mkdir(parents=True, exist_ok=True)
        return self.mgr.execute(req)


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, loader=real_masking(monkeypatch))
    yield e
    e.mgr.close()


def test_an_execute_answers_nbformat_outputs_and_the_first_one_starts_the_session(env):
    res = env.run(code="print('hi')\ndisplay({'text/plain': '3'})")
    assert res["status"] == "ok" and res["started"] is True
    assert [o["output_type"] for o in res["outputs"]] == ["stream", "display_data"]
    assert res["outputs"][0] == {"output_type": "stream", "name": "stdout", "text": "hi\n"}
    assert res["execution_count"] == 2                       # the setup cell was the first execute in the namespace
    assert res["error"] is None


def test_the_setup_cell_is_returned_exactly_when_started_and_is_the_pure_function(env):
    first = env.run()
    second = env.run(cell_id="d" * 64)
    out_dir = f"/work/out/0123456789abcdef/{RUN}/analysis.fit/1/{'c' * 64}"
    show = {"small_cell_n": 10, "cell_chars": 64, "max_rows": 50, "max_n": 1000}
    assert first["setup_code"] == setup_code(7, [("table", "d" * 64)], out_dir, show)
    assert second["started"] is False and second["setup_code"] is None
    assert env.world.events.count("setup_cell") == 1


def test_out_dir_is_per_session_from_the_first_execute_and_a_recreated_session_gets_a_new_one(env):
    first = env.run(cell_id="a" * 64)
    again = env.run(cell_id="b" * 64)                                    # same session: the first execute's out_dir stays
    assert again["setup_code"] is None
    env.run(session=f"{RUN}:analysis.other:1", cell_id="e" * 64)         # a switch ends it ...
    recreated = env.run(cell_id="f" * 64)                                # ... and the same attempt comes back, recreated
    assert f"/{'a' * 64}'" in first["setup_code"] and f"/{'f' * 64}'" in recreated["setup_code"]
    assert "a" * 64 not in recreated["setup_code"]


def test_a_failing_setup_cell_ends_the_session_and_the_callers_cell_never_runs(env):
    def hook(manager):
        raise KernelIsolationError("out_dir could not be made: File exists")

    env.world.setup_hook = hook
    res = env.run(code="print('must not run')")
    assert res["status"] == "error" and res["error"]["ename"] == "KernelIsolationError" and res["started"] is True
    assert res["outputs"] == [] and res["setup_code"]
    assert env.world.executed == [] and env.world.managers[0].alive is False
    env.world.setup_hook = None
    assert env.run()["started"] is True                                  # the next execute starts a fresh session


def test_a_session_switch_shuts_the_old_one_down_first_and_purges_before_and_after(env):
    env.run()
    env.run(session=f"{RUN}:analysis.other:1", cell_id="e" * 64)
    ev = [e for e in env.world.events if isinstance(e, str)]
    starts = [i for i, e in enumerate(ev) if e == "start_kernel"]
    assert len(starts) == 2
    shut = ev.index("shutdown")
    assert starts[0] < shut < starts[1]
    between = ev[shut:starts[1]]
    assert between.index("kill_all") < between.index("wipe_tmp")         # after the old session ends ...
    assert ev[:starts[0]].count("kill_all") == 1                         # ... and before the first
    assert ev[starts[0] - 3:starts[0]] == ["pids", "wipe_tmp", "mkdirs"]


def test_before_and_after_each_session_the_agent_kills_reaps_then_wipes(env):
    env.run()
    env.mgr.close()
    ev = [e for e in env.world.events if isinstance(e, str)]
    kills = [i for i, e in enumerate(ev) if e == "kill_all"]
    assert len(kills) == 2 and kills[0] < ev.index("start_kernel") < ev.index("shutdown") < kills[1]
    for k in kills:
        tail = ev[k:]
        assert tail.index("reap") < tail.index("pids") < tail.index("wipe_tmp") < tail.index("mkdirs")


def test_the_kernel_is_started_with_devnull_streams_cwd_root_and_no_token(env):
    env.run()
    kw = env.world.managers[0].start_kw
    assert kw["stdout"] == subprocess.DEVNULL and kw["stderr"] == subprocess.DEVNULL
    assert kw["cwd"] == "/"
    assert "KERNEL_TOKEN" not in kw["env"] and kw["env"]["PYTHONHASHSEED"] == "0" and kw["env"]["HOME"] == "/tmp"
    assert env.environ["KERNEL_TOKEN"] == "secret-token"                # the agent's own mapping is not edited by a session


def test_the_kernel_is_started_with_a_child_side_signal_reset(env):
    from ds_agents.kernel_agent.hardening import reset_signals

    env.run()
    assert env.world.managers[0].start_kw["preexec_fn"] is reset_signals


def test_a_huge_exception_message_is_masked_in_pieces_so_the_engine_limit_is_never_hit(tmp_path):
    class LimitedPii:                    # spaCy refuses more than 1,000,000 characters (E088)
        def spans(self, text):
            if len(text) > 1_000_000:
                raise ValueError("E088 text too long")
            return []

    e = Env(tmp_path, loader=lambda: (LimitedPii(), lambda payload, limits: True))
    try:
        res = e.run(code="raise ValueError('x' * 2_000_000)", mask_pii=True)
        assert res["status"] == "error" and res["error"]["ename"] == "ValueError"
        assert e.mgr.status()["session"] is not None            # the kernel kept its session
    finally:
        e.mgr.close()


def test_a_timeout_interrupts_then_shuts_the_process_down_and_the_next_execute_starts_fresh(env):
    res = env.run(code="_wait()", timeout_s=1)
    ev = [e for e in env.world.events if isinstance(e, str)]
    assert res["status"] == "timeout"
    assert ev.index("interrupt") < ev.index("shutdown")
    assert env.run()["started"] is True and len(env.world.managers) == 2


def test_a_cell_that_ignores_the_interrupt_is_shut_down_after_the_grace(tmp_path):
    e = Env(tmp_path, grace=30)                  # the config's grace is the setup cell's; the cell's comes with the request
    try:
        t0 = time.monotonic()
        res = e.run(code="_stuck()", timeout_s=1, timeout_grace_s=1)
        assert res["status"] == "timeout" and time.monotonic() - t0 < 8
        assert "interrupt" in e.world.events and e.world.managers[0].alive is False
    finally:
        e.mgr.close()


def test_the_interrupt_route_stops_a_running_cell_as_interrupted(env):
    out = {}
    t = threading.Thread(target=lambda: out.update(env.run(code="_wait()", timeout_s=30)))
    t.start()
    for _ in range(300):
        if env.mgr.status()["session"] and env.mgr.status()["session"]["busy"]:
            break
        time.sleep(0.01)
    assert env.mgr.interrupt("some:other:1") is False
    assert env.mgr.interrupt(f"{RUN}:analysis.fit:1") is True
    t.join(10)
    assert out["status"] == "interrupted" and out["error"]["ename"] == "KeyboardInterrupt"
    assert env.mgr.interrupt(f"{RUN}:analysis.fit:1") is False         # nothing is running now


def test_an_idle_session_is_closed_and_a_busy_or_young_one_is_not(env):
    env.run(session_idle_s=900)
    env.clock[0] = 899.0
    assert env.mgr.reap_idle() is False and env.mgr.status()["session"]["idle_s"] == 899.0
    env.clock[0] = 901.0
    assert env.mgr.reap_idle() is True and env.mgr.status()["session"] is None
    assert env.world.managers[0].alive is False
    assert env.run()["started"] is True


def test_a_kernel_that_dies_in_a_cell_answers_an_error_and_ends_the_session(env):
    res = env.run(code="_die()")
    assert res["status"] == "error" and res["error"]["ename"] == "KernelDied"
    assert env.mgr.status()["session"] is None


def test_a_session_that_cannot_start_raises_and_leaves_none(tmp_path):
    e = Env(tmp_path)
    e.mgr._factory = lambda: (_ for _ in ()).throw(RuntimeError("no kernel"))
    with pytest.raises(SessionStartError):
        e.run()
    assert e.mgr.status()["session"] is None


def test_mask_pii_masks_stdout_evalue_and_traceback_in_outputs_and_the_error(env):
    res = env.run(code=f"print('{EMAIL}')\nraise ValueError('{EMAIL}')", mask_pii=True)
    assert res["status"] == "error"
    assert EMAIL not in json.dumps(res)
    assert res["outputs"][0]["text"] == "<EMAIL_ADDRESS>\n"
    assert res["error"]["evalue"] == "<EMAIL_ADDRESS>" and res["error"]["ename"] == "ValueError"


FORGED = "type('secret salary 84500', (Exception,), {'__module__': 'm'})"


@pytest.mark.parametrize("mask_pii", [False, True])
def test_a_forged_ename_is_withheld_in_the_error_block_and_the_outputs(env, mask_pii):
    res = env.run(code=f"raise {FORGED}('secret salary 84500 again')", mask_pii=mask_pii)
    assert res["error"]["ename"] == "<ename withheld>"
    assert "84500" not in json.dumps(res["error"]) and "84500" not in json.dumps(res["outputs"])


@pytest.mark.parametrize("mask_pii", [False, True])
def test_a_forged_ename_from_a_failing_setup_cell_is_withheld(env, mask_pii):
    def hook(manager):
        raise type("secret salary 84500", (Exception,), {})("secret salary 84500 again")

    env.world.setup_hook = hook
    res = env.run(mask_pii=mask_pii)
    assert res["status"] == "error" and res["error"]["ename"] == "<ename withheld>"
    assert "84500" not in json.dumps(res["error"])


def test_mask_pii_replaces_an_aggregate_key_that_is_pii(env):
    agg = {"title": "by customer", "values": {EMAIL: 3, "other": 4}, "n": 120}
    res = env.run(code=f"display({{'application/vnd.dsa.aggregate+json': {agg!r}}})", mask_pii=True)
    assert EMAIL not in json.dumps(res)
    assert res["outputs"][0]["data"]["application/vnd.dsa.aggregate+json"]["values"] == {
        "<EMAIL_ADDRESS>": 3, "other": 4}


def test_an_error_carries_ename_evalue_and_a_traceback_tail(env):
    res = env.run(code="raise KeyError('k')")
    assert res["error"].keys() == {"ename", "evalue", "traceback_tail"}
    assert res["error"]["ename"] == "KeyError" and "KeyError" in res["error"]["traceback_tail"]


def test_measurements_come_from_the_cgroup_files(tmp_path):
    cg = tmp_path / "cg"
    cg.mkdir()
    (cg / "memory.current").write_text("1000000\n")
    (cg / "memory.stat").write_text("anon 1\nactive_file 100000\ninactive_file 200000\n")
    (cg / "memory.events").write_text("low 0\nhigh 0\nmax 4\noom 1\noom_kill 1\n")
    e = Env(tmp_path)
    try:
        res = e.run()
        assert res["mem_peak"] == 800_000 and res["mem_need_peak"] == 700_000 and res["mem_need_start"] == 700_000
        events = {"low": 0, "high": 0, "max": 4, "oom": 1, "oom_kill": 1}
        assert res["memory_events_before"] == res["memory_events_after"] == events
        assert isinstance(res["agent_duration_ms"], int) and e.mgr.status()["cgroup_ok"] is True
    finally:
        e.mgr.close()


def test_without_a_cgroup_the_measurements_are_null_and_status_says_so(env):
    res = env.run()
    assert res["mem_peak"] is res["mem_need_peak"] is res["mem_need_start"] is None
    assert res["memory_events_before"] is None and res["memory_events_after"] is None
    assert env.mgr.status()["cgroup_ok"] is False


def test_the_convenience_notebook_gets_the_cell_with_its_metadata(env):
    env.run(code="print('hi')")
    path = env.work / "notebooks" / RUN / "analysis.fit.ipynb"
    nb = json.loads(path.read_text(encoding="utf-8"))
    cell = nb["cells"][0]
    assert "".join(cell["source"]) == "print('hi')" and "".join(cell["outputs"][0]["text"]) == "hi\n"
    assert cell["metadata"].keys() >= {"step_id", "attempt", "cell_id", "seed", "image_digest", "agent_duration_ms"}
    env.run(code="print('two')", cell_id="d" * 64)
    assert len(json.loads(path.read_text(encoding="utf-8"))["cells"]) == 2


def test_full_text_and_pngs_go_under_the_sessions_out_dir(env):
    env.run(code="print('x' * 5000)", output_bytes=1000)
    out = env.work / "out" / "0123456789abcdef" / RUN / "analysis.fit" / "1" / ("c" * 64) / f"cell_{'c' * 64}.txt"
    assert out.read_text(encoding="utf-8").count("x") == 5000


def test_a_later_execute_spills_into_the_first_executes_out_dir_and_creates_no_other_directory(env):
    first, second = "a" * 64, "b" * 64
    env.run(cell_id=first)
    png = base64.b64encode(b"\x89PNG" * 100).decode()
    env.run(cell_id=second, code=f"print('x' * 5000)\ndisplay({{'image/png': '{png}'}})", output_bytes=1000, image_bytes=10)
    root = env.work / "out" / "0123456789abcdef" / RUN / "analysis.fit" / "1"
    assert [p.name for p in root.iterdir()] == [first]
    assert (root / first / f"cell_{second}.txt").read_text(encoding="utf-8").count("x") == 5000
    assert (root / first / f"cell_{second}_1.png").stat().st_size == 400


def test_a_missing_out_dir_is_an_error_not_something_the_agent_creates(tmp_path):
    e = Env(tmp_path)
    with pytest.raises(FileNotFoundError):
        e.mgr.execute(execute_request(code="print('x' * 5000)", output_bytes=1000))
    assert not (e.work / "out").exists()
    assert e.mgr.status()["session"] is None


def test_a_failure_while_building_the_answer_ends_the_session_and_stops_the_sampler(tmp_path, monkeypatch):
    pii, ok = real_masking(monkeypatch)()

    class Exploding:
        spans = staticmethod(lambda text: (_ for _ in ()).throw(ValueError("engine limit")) if text else [])
        scan = staticmethod(pii.scan)

    e = Env(tmp_path, loader=lambda: (Exploding, ok))
    started = []
    real_start = threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start", lambda self: (started.append(self), real_start(self))[1])
    with pytest.raises(ValueError):
        e.run(code="print('hi')", mask_pii=True)
    assert e.mgr.status()["session"] is None and not e.world.managers[0].alive
    assert not [t for t in started if t.name == "cgroup-sampler" and t.is_alive()]


def test_a_masking_failure_inside_the_run_stops_the_sampler_and_ends_the_session(tmp_path, monkeypatch):
    """``display`` is masked while the cell runs (in ``builder.add``): only the ``finally`` around the run stops the sampler."""
    pii, ok = real_masking(monkeypatch)()

    class Exploding:
        spans = staticmethod(lambda text: (_ for _ in ()).throw(ValueError("engine limit")) if text else [])
        scan = staticmethod(pii.scan)

    e = Env(tmp_path, loader=lambda: (Exploding, ok))
    started = []
    real_start = threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start", lambda self: (started.append(self), real_start(self))[1])
    with pytest.raises(ValueError):
        e.run(code="display({'text/plain': 'x'})", mask_pii=True)
    samplers = [t for t in started if t.name == "cgroup-sampler"]
    assert e.mgr.status()["session"] is None and samplers and not [t for t in samplers if t.is_alive()]


def test_a_failure_inside_an_unmasked_run_stops_the_sampler_and_ends_the_session(tmp_path, monkeypatch):
    """No masking: an over-size figure is written while the cell runs and the out_dir is missing, so ``builder.add`` raises."""
    e = Env(tmp_path)
    png = base64.b64encode(b"\x89PNG" * 100).decode()
    started = []
    real_start = threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start", lambda self: (started.append(self), real_start(self))[1])
    with pytest.raises(FileNotFoundError):
        e.mgr.execute(execute_request(code=f"display({{'image/png': '{png}'}})", image_bytes=10))
    samplers = [t for t in started if t.name == "cgroup-sampler"]
    assert e.mgr.status()["session"] is None and samplers and not [t for t in samplers if t.is_alive()]


def test_ansi_escapes_are_stripped_before_the_error_traceback_is_masked(tmp_path, monkeypatch):
    from types import SimpleNamespace

    e = Env(tmp_path, loader=real_masking(monkeypatch))
    error = e.mgr._error("ValueError", "bad", ["File x jane.roe@\x1b[0;31mexample.org"], SimpleNamespace(output_bytes=1000),
                         (*real_masking(monkeypatch)(), {}))
    assert error["traceback_tail"] == "File x <EMAIL_ADDRESS>"


def test_masking_that_cannot_run_answers_masking_unavailable_before_any_cell_runs(tmp_path, monkeypatch):
    from ds_agents.kernel_agent.session import MaskingUnavailable

    pii, ok = real_masking(monkeypatch)()

    class NoModel:                       # the engine is lazy: a missing spaCy model shows at the first mask
        spans = staticmethod(lambda text: (_ for _ in ()).throw(RuntimeError("model not installed")))
        scan = staticmethod(pii.scan)

    e = Env(tmp_path, loader=lambda: (NoModel, ok))
    with pytest.raises(MaskingUnavailable):
        e.run(code="print('must not run')", mask_pii=True)
    assert e.world.executed == [] and e.world.managers == [] and e.mgr.status()["session"] is None


def test_a_cell_written_invalid_notebook_is_skipped_and_its_text_never_reaches_the_log(env, caplog):
    path = env.work / "notebooks" / RUN / "analysis.fit.ipynb"
    env.run(code="print('one')")
    nb = json.loads(path.read_text(encoding="utf-8"))
    bad = {"output_type": "display_data", "metadata": {}, "data": {"text/plain": {"leak": "ROW-SECRET 84500"}}}
    nb["cells"][0]["outputs"] = [bad]
    path.write_text(json.dumps(nb), encoding="utf-8")
    before = path.read_text(encoding="utf-8")
    with caplog.at_level("DEBUG"):
        env.run(code="print('two')", cell_id="d" * 64)
    assert "ROW-SECRET" not in caplog.text and "notebook_invalid" in caplog.text
    assert path.read_text(encoding="utf-8") == before


def test_a_valid_minor4_notebook_never_logs_the_new_cell_text(env, caplog):
    path = env.work / "notebooks" / RUN / "analysis.fit.ipynb"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"nbformat": 4, "nbformat_minor": 4, "metadata": {}, "cells": []}), encoding="utf-8")
    with caplog.at_level("DEBUG"):
        env.run(code="print('ROW-SECRET jane 84500')")
    assert "ROW-SECRET" not in caplog.text and "notebook_invalid" in caplog.text


def test_the_kernel_argv_is_the_contracts_literal():
    from ds_agents.kernel_agent.session import KERNEL_ARGV

    assert KERNEL_ARGV == ["python", "-P", "-s", "-m", "ipykernel_launcher", "-f", "{connection_file}"]


def test_a_huge_convenience_notebook_is_skipped_with_a_warning(env, monkeypatch, caplog):
    from ds_agents.kernel_agent import session

    monkeypatch.setattr(session, "NOTEBOOK_MAX_BYTES", 100)
    path = env.work / "notebooks" / RUN / "analysis.fit.ipynb"
    env.run(code="print('one')")
    size = path.stat().st_size
    assert size > 100
    with caplog.at_level("WARNING", logger="kernel_agent"):
        env.run(code="print('two')", cell_id="d" * 64)
    assert path.stat().st_size == size and "notebook_too_large" in caplog.text


# --- the request ----------------------------------------------------------------------------------------------------------------


def test_parse_execute_refuses_a_bad_body():
    good = execute_request()
    assert isinstance(good, AgentExecute)
    for bad in (None, [], {"session": "x"}):
        with pytest.raises(BadRequest):
            parse_execute(bad)
    with pytest.raises(BadRequest):
        execute_request(out_root="/etc/passwd")
    with pytest.raises(BadRequest):
        execute_request(seed=-1)
    with pytest.raises(BadRequest):
        execute_request(unexpected=1)
    with pytest.raises(BadRequest):
        execute_request(result_bytes=10)


def test_the_grace_is_a_required_integer_from_1_to_3600():
    assert execute_request(timeout_grace_s=1).timeout_grace_s == 1
    assert execute_request(timeout_grace_s=3600).timeout_grace_s == 3600
    for bad in (0, 3601, 1.5, True, "30", None):
        with pytest.raises(BadRequest):
            execute_request(timeout_grace_s=bad)
    body = execute_body()
    del body["timeout_grace_s"]
    with pytest.raises(BadRequest):                      # absent is an error, never a default
        parse_execute(body)
