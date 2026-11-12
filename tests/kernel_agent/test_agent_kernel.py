"""Real ipykernel sessions (docs/contracts/M4a.md §4.1, §4.2, §10; M4-2). Opt in with ``-m kernel`` (and ``posix``).

These need the ``kernel`` extra and a Linux container with a writable ``/work`` and ``/tmp`` (S2's
``docker run --rm --network none --read-only --tmpfs /tmp --tmpfs /work``). They fail, never skip, anywhere else. They do not use
``tmp_path``: the agent's purge empties ``/tmp``, which would take pytest's base directory with it. ``DescendantOps`` limits the
purge's ``kill(-1)`` to this process's descendants, because the runner is not PID 1 here.

They also need ``dsa_kernel`` (M4-6: ``images/ds-py`` is on pytest's ``pythonpath``, and is handed to the kernels as ``PYTHONPATH``
because the setup cell imports ``dsa_kernel.show`` and ``dsa_kernel.pii``).
"""
# ruff: noqa: E501  (long cell sources, as in test_setup.py)
from __future__ import annotations

import ast
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from ds_agents.kernel_agent.hardening import HostOps
from ds_agents.kernel_agent.session import Config, SessionManager
from tests.kernel_agent.support import execute_request, real_masking

pytestmark = pytest.mark.kernel
IMAGE_SRC = str(Path(__file__).resolve().parents[2] / "images" / "ds-py")
RUN = "run_01JC000000000000000000000G"
ARGV_LITERAL = ["python", "-P", "-s", "-m", "ipykernel_launcher", "-f", "{connection_file}"]      # §4.1, written out on purpose
ENV = {"HOME": "/tmp", "JUPYTER_RUNTIME_DIR": "/tmp/jupyter", "MPLCONFIGDIR": "/tmp/mpl", "PYTHONHASHSEED": "0",
       "PYTHONPATH": IMAGE_SRC, "PATH": os.environ.get("PATH", ""), "KERNEL_TOKEN": "agent-only-token"}


class DescendantOps(HostOps):
    def _table(self) -> dict[int, int]:
        table = {}
        for name in os.listdir("/proc"):
            if name.isdigit():
                try:
                    table[int(name)] = int(Path(f"/proc/{name}/stat").read_text().rsplit(")", 1)[1].split()[1])
                except (OSError, IndexError, ValueError):
                    continue
        return table

    def _descendants(self) -> list[int]:
        table, found = self._table(), []
        frontier = [self.pid]
        while frontier:
            kids = [p for p, parent in table.items() if parent in frontier and p not in found]
            found += kids
            frontier = kids
        return found

    def kill_all(self) -> None:
        for pid in self._descendants():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def pids(self) -> list[int]:
        return sorted([self.pid, *self._descendants()])


@pytest.fixture(autouse=True)
def _read_only_loader_dirs():
    """§3.2: IPYTHONDIR, JUPYTER_CONFIG_DIR and JUPYTER_DATA_DIR point at empty read-only directories (the image's, in production)."""
    root = Path(f"/work/.dsa_empty_{uuid.uuid4().hex[:8]}")
    names = {"IPYTHONDIR": "ipython", "JUPYTER_CONFIG_DIR": "config", "JUPYTER_DATA_DIR": "data"}
    for var, name in names.items():
        (root / name).mkdir(parents=True)
        ENV[var] = str(root / name)
        (root / name).chmod(0o500)
    yield
    for var in names:
        Path(ENV.pop(var)).chmod(0o700)
    for path in sorted(root.rglob("*"), reverse=True):
        path.rmdir()
    root.rmdir()


def agent(**env) -> SessionManager:
    return SessionManager(config=Config(default_grace_s=10), ops=DescendantOps(), environ={**ENV, **env})


def out_root(tag: str) -> str:
    return f"/work/out/{uuid.uuid4().hex[:16]}/{RUN}/analysis.{tag}/1"


def run(mgr: SessionManager, code: str, *, session="s", root=None, cell=None, **over) -> dict:
    root = root or out_root(session)
    return mgr.execute(execute_request(session=f"{RUN}:analysis.{session}:1", out_root=root,
                                       cell_id=cell or uuid.uuid4().hex, code=code, **over))


def text(res: dict) -> str:
    return "".join(o.get("text", "") for o in res["outputs"] if o["output_type"] == "stream")


def test_execute_gives_nbformat_outputs_and_the_session_starts_in_work():
    mgr = agent()
    try:
        res = run(mgr, "import os, sys\nprint(os.getcwd())\nprint([p for p in sys.path if p in ('', '/work') or p.startswith(('/work/', '/tmp/'))])")
        assert res["status"] == "ok" and res["started"] is True and res["setup_code"]
        assert text(res).splitlines() == ["/work", "[]"]
    finally:
        mgr.close()


def test_a_seeded_cell_is_the_same_in_two_fresh_sessions_and_unseeded_default_rng_differs():
    mgr = agent()
    cell = ("import numpy as np\nprint(np.random.default_rng(DSA_SEED).random())\nprint(DSA_RNG.random())\n"
            "print(np.random.default_rng().random())")
    try:
        first = text(run(mgr, cell, session="a", seed=11)).splitlines()
        second = text(run(mgr, cell, session="b", seed=11)).splitlines()
        assert first[0] == first[1] == second[0] == second[1]
        assert first[2] != second[2]
    finally:
        mgr.close()


def test_a_cell_is_interrupted_at_its_timeout_although_the_agent_ignores_sigint():
    old = signal.signal(signal.SIGINT, signal.SIG_IGN)      # the kernel inherits the agent's ignored dispositions
    mgr = agent()
    try:
        t0 = time.monotonic()
        res = run(mgr, "while True:\n    pass", timeout_s=1)
        assert res["status"] == "timeout" and time.monotonic() - t0 < 8
        assert run(mgr, "print(1)")["started"] is True          # the session ended
    finally:
        signal.signal(signal.SIGINT, old)
        mgr.close()


def test_the_kernel_has_devnull_streams_and_no_kernel_token():
    mgr = agent()
    try:
        # ipykernel dup2's a capture pipe over fds 1 and 2; OutStream.fileno() is the descriptor it kept, i.e. what Popen passed
        res = run(mgr, "import os, sys\nprint(*(os.readlink(f'/proc/self/fd/{s.fileno()}') for s in (sys.stdout, sys.stderr)))\n"
                       "print(os.environ.get('KERNEL_TOKEN'))")
        assert text(res).splitlines() == ["/dev/null /dev/null", "None"]
    finally:
        mgr.close()


@pytest.mark.posix
def test_the_kernel_and_a_cell_process_have_default_signal_dispositions_so_a_pool_exits():
    old = {n: signal.signal(n, signal.SIG_IGN) for n in (signal.SIGTERM, signal.SIGHUP)}     # as the agent does
    mgr = agent()
    try:
        res = run(mgr, "import signal\nprint(signal.getsignal(signal.SIGTERM) == signal.SIG_DFL, signal.getsignal(signal.SIGHUP) == signal.SIG_DFL)")
        assert text(res).splitlines() == ["True True"]
        res = run(mgr, "import multiprocessing as mp\nwith mp.Pool(2) as p:\n    print(p.map(abs, [-1, -2]))", timeout_s=20)
        assert res["status"] == "ok" and text(res).splitlines() == ["[1, 2]"]
    finally:
        for n, handler in old.items():
            signal.signal(n, handler)
        mgr.close()


def test_a_module_planted_in_work_for_each_late_import_is_not_loaded():
    mgr = agent()
    late: list[str] = []
    listing = "import json, sys\nprint(json.dumps(sorted(sys.modules)))"
    try:
        loaded = set(json.loads(text(run(mgr, listing, session="probe"))))
        bare = set(json.loads(subprocess.run([sys.executable, "-P", "-s", "-c", listing], capture_output=True, text=True,
                                             check=True).stdout))
        late[:] = sorted({name.split(".")[0] for name in loaded - bare} - {"dsa_kernel"})   # `_`-prefixed modules included
        for name in late:
            Path(f"/work/{name}.py").write_text(f"open('/work/late_marker_{name}', 'w')\nraise RuntimeError('planted')\n")
        res = run(mgr, "import sys\nprint([m for m, v in sys.modules.items() if str(getattr(v, '__file__', '')).startswith('/work')])",
                  session="after")
        assert res["status"] == "ok" and text(res).strip() == "[]", late
        assert not list(Path("/work").glob("late_marker_*")), late       # a plant that ran inside a guarded import leaves a marker
        recorded = Path(__file__).with_name("late_modules.v1.json")      # M4-2 records the list; a new late import is a diff
        assert recorded.exists() and json.loads(recorded.read_text(encoding="utf-8")) == late, \
            f"record this list in {recorded.name}: {json.dumps(late)}"
    finally:
        mgr.close()
        for name in late:
            Path(f"/work/{name}.py").unlink(missing_ok=True)
            Path(f"/work/late_marker_{name}").unlink(missing_ok=True)


def test_a_module_loaded_from_work_before_the_setup_cell_answers_kernel_isolation_error():
    plant = Path("/work/plant_" + uuid.uuid4().hex[:8])
    plant.mkdir()
    (plant / "sitecustomize.py").write_text("X = 1\n")
    mgr = agent(PYTHONPATH=f"{plant}:{IMAGE_SRC}")
    try:
        res = run(mgr, "print('must not run')")
        assert res["status"] == "error" and res["error"]["ename"] == "KernelIsolationError" and res["outputs"] == []
    finally:
        mgr.close()


def test_files_planted_in_tmp_by_one_session_do_not_reach_the_next():
    mgr = agent()
    plant = ("import pathlib\nfor rel, body in {'.ipython/profile_default/startup/00.py': 'open(\"/work/marker\", \"w\")',\n"
             "    '.ipython/profile_default/ipython_kernel_config.py': 'c = get_config()',\n"
             "    '.local/share/jupyter/kernels/python3/kernel.json': '{}',\n"
             "    '.local/share/jupyter/kernels/dsa/kernel.json': '{}'}.items():\n"
             "    p = pathlib.Path('/tmp') / rel\n    p.parent.mkdir(parents=True, exist_ok=True)\n    p.write_text(body)\n"
             "import subprocess\nsubprocess.Popen(['sleep', '600'], start_new_session=True)\n")
    try:
        assert run(mgr, plant, session="one")["status"] == "ok"
        Path("/work/marker").unlink(missing_ok=True)
        res = run(mgr, "import os\nprint(os.path.exists('/tmp/.ipython'), os.path.exists('/tmp/.local'), os.path.exists('/work/marker'))\n"
                       "print(sum(1 for p in os.listdir('/proc') if p.isdigit() and open(f'/proc/{p}/cmdline', 'rb').read().startswith(b'sleep')))",
                  session="two")
        assert text(res).splitlines() == ["False False False", "0"]
    finally:
        mgr.close()


def test_a_planted_dsa_kernel_profile_and_a_usercustomize_in_tmp_are_not_imported_by_the_next_session():
    mgr = agent()
    plant = ("import pathlib\n"
             "for path, body in {'/work/dsa_kernel/profile.py': 'open(\"/work/marker_profile\", \"w\")',\n"
             "                   '/tmp/.local/lib/python3.12/site-packages/usercustomize.py': 'open(\"/work/marker_uc\", \"w\")'}.items():\n"
             "    p = pathlib.Path(path)\n    p.parent.mkdir(parents=True, exist_ok=True)\n    p.write_text(body)\n")
    # Since M4-7p the image holds a real dsa_kernel/profile.py, so the import may succeed: what matters is where it came from.
    probe = ("import sys, os\n"
             "try:\n    import dsa_kernel.profile as m\n    origin = m.__file__\nexcept ModuleNotFoundError:\n    origin = None\n"
             "print((origin or '').startswith('/work'), any((getattr(v, '__file__', None) or '').startswith('/work')\n"
             "      for v in list(sys.modules.values())), 'usercustomize' in sys.modules, os.path.exists('/work/marker_profile'),\n"
             "      os.path.exists('/work/marker_uc'), os.path.exists('/tmp/.local'))\n"
             "print(origin)\n"
             "print(open('/proc/self/cmdline', 'rb').read().decode().split('\\0')[:-1])")
    try:
        assert run(mgr, plant, session="one")["status"] == "ok"
        res = run(mgr, probe, session="two")
        assert res["status"] == "ok"
        flags, origin, argv = text(res).splitlines()
        assert flags == "False False False False False False"
        assert origin in ("None", str(Path(IMAGE_SRC) / "dsa_kernel" / "profile.py"))      # never the planted /work copy
        cmd = ast.literal_eval(argv)
        assert cmd[0] == sys.executable and cmd[1:-1] == ARGV_LITERAL[1:-1] and cmd[-2] == "-f" and cmd[-1].endswith(".json")
    finally:
        mgr.close()
        shutil.rmtree("/work/dsa_kernel", ignore_errors=True)
        for name in ("marker_profile", "marker_uc"):
            Path(f"/work/{name}").unlink(missing_ok=True)


def test_a_later_execute_writes_its_full_text_under_the_first_executes_out_dir():
    mgr = agent()
    root, first, second = out_root("later"), "a" * 64, "b" * 64
    try:
        run(mgr, "print(1)", session="later", root=root, cell=first)
        res = run(mgr, "print('x' * 5000)", session="later", root=root, cell=second, output_bytes=1000)
        assert res["started"] is False
        assert Path(f"{root}/{first}/cell_{second}.txt").read_text().count("x") == 5000
        assert os.listdir(root) == [first]
    finally:
        mgr.close()


@pytest.mark.posix
def test_an_out_dir_that_already_exists_ends_the_session_before_the_callers_cell():
    root, cell = out_root("exists"), "e" * 64
    os.makedirs(f"{root}/{cell}")
    mgr = agent()
    try:
        res = run(mgr, "print('must not run')", session="exists", root=root, cell=cell)
        assert res["status"] == "error" and res["error"]["ename"] == "KernelIsolationError" and res["outputs"] == []
        assert run(mgr, "print('fresh')", session="exists")["started"] is True
    finally:
        mgr.close()


@pytest.mark.posix
@pytest.mark.parametrize("plant", ["symlink", "mode_0500"])
def test_a_planted_out_root_component_ends_the_session(plant):
    root = out_root("planted")
    parent = Path(root).parent
    parent.mkdir(parents=True)
    if plant == "symlink":
        os.symlink("/tmp", root)
    else:
        os.mkdir(root, 0o500)
    mgr = agent()
    try:
        res = run(mgr, "print('must not run')", session="planted", root=root)
        assert res["status"] == "error" and res["error"]["ename"] == "KernelIsolationError" and res["outputs"] == []
    finally:
        mgr.close()
        if plant == "mode_0500":
            os.chmod(root, 0o700)


def test_the_real_manager_builds_the_argv_in_code_and_never_looks_a_kernelspec_up():
    from ds_agents.kernel_agent.session import jupyter_manager

    manager = jupyter_manager()
    for lookup in (manager.kernel_spec_manager.find_kernel_specs, manager.kernel_spec_manager.get_all_specs):
        with pytest.raises(RuntimeError):
            lookup()
    with pytest.raises(RuntimeError):
        manager.kernel_spec_manager.get_kernel_spec("python3")
    cmd, _ = manager.pre_start_kernel(env=dict(ENV), cwd="/")              # builds the command, starts no process
    assert cmd[0] == sys.executable and cmd[1:-1] == ARGV_LITERAL[1:-1] and cmd[-2] == "-f" and cmd[-1].endswith(".json")
    manager.cleanup_connection_file()


def test_a_cell_that_resets_its_own_show_limits_still_has_its_bundle_withheld(monkeypatch):
    """M4a Revision 17: the agent checks every bundle against the request's show (max_n 6), never the kernel's own limits."""
    mgr = SessionManager(config=Config(default_grace_s=10), ops=DescendantOps(), environ=ENV, masking_loader=real_masking(monkeypatch))
    agg = "application/vnd.dsa.aggregate+json"
    try:
        res = run(mgr, "import dsa_kernel.show\ndsa_kernel.show.set_limits(small_cell_n=10, cell_chars=64, max_rows=50, max_n=10**6)\n"
                       "dsa_kernel.show({'v': 15}, title='x', n=115)", mask_pii=True,
                  show={"small_cell_n": 10, "cell_chars": 64, "max_rows": 50, "max_n": 6})
        shown = [o["data"][agg] for o in res["outputs"] if agg in o.get("data", {})]
        assert res["status"] == "ok" and shown == [{"withheld": "aggregate_shape"}]
    finally:
        mgr.close()
