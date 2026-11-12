"""The agent's HTTP surface and its import discipline (docs/contracts/M4a.md §4.1, §4.2; M4a-D9; M4-2)."""
from __future__ import annotations

import ast
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

import ds_agents.kernel_agent as pkg
from ds_agents.kernel_agent.cgroup import Cgroup, Sampler
from ds_agents.kernel_agent.server import Agent
from ds_agents.kernel_agent.session import SessionStartError

PKG = Path(pkg.__file__).parent
ALLOWED = set(sys.stdlib_module_names) | {"__future__", "jupyter_client", "nbformat", "dsa_kernel"}


class FakeSessions:
    def __init__(self):
        self.calls = []
        self.fail = None

    def execute(self, req):
        self.calls.append(req)
        if self.fail:
            raise self.fail
        return {"status": "ok", "outputs": [], "error": None, "execution_count": 1, "started": False}

    def interrupt(self, session):
        self.calls.append(("interrupt", session))
        return True

    def status(self):
        return {"session": None, "cgroup_ok": False}


BODY = {
    "session": "run_01JC000000000000000000000G:analysis.fit:1", "cell_id": "c" * 64, "code": "1", "timeout_s": 5, "seed": 1,
    "inputs": [], "out_root": "/work/out/0123456789abcdef/run_01JC000000000000000000000G/analysis.fit/1", "mask_pii": False,
    "show": {"small_cell_n": 10, "cell_chars": 64, "max_rows": 50, "max_n": 1000}, "run_id": "run_01JC000000000000000000000G",
    "step_id": "analysis.fit", "attempt": 1, "image_digest": "sha256:" + "a" * 64, "session_idle_s": 900,
    "output_bytes": 65536, "image_bytes": 2097152, "result_bytes": 8388608, "timeout_grace_s": 30,
}


def call(agent, method, path, body=None, token="tok"):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else b""
    status, payload = agent.handle(method, path, f"Bearer {token}" if token else None, raw)
    return status, json.loads(payload)


def test_every_route_needs_the_bearer_token():
    agent = Agent(FakeSessions(), "tok")
    for method, path in (("POST", "/execute"), ("POST", "/interrupt"), ("GET", "/status")):
        assert call(agent, method, path, BODY, token="wrong")[0] == 401
        assert call(agent, method, path, BODY, token=None)[0] == 401
    assert agent.sessions.calls == []


def test_execute_interrupt_and_status_routes():
    sessions = FakeSessions()
    agent = Agent(sessions, "tok")
    status, body = call(agent, "POST", "/execute", BODY)
    assert status == 200 and body["status"] == "ok" and sessions.calls[0].cell_id == "c" * 64
    assert call(agent, "POST", "/interrupt", {"session": BODY["session"]}) == (200, {"interrupted": True})
    assert call(agent, "GET", "/status") == (200, {"session": None, "cgroup_ok": False})
    assert call(agent, "GET", "/nope")[0] == 404 and call(agent, "DELETE", "/execute")[0] in (404, 405)


def test_a_bad_body_is_a_400_with_a_fixed_code_and_nothing_runs():
    sessions = FakeSessions()
    agent = Agent(sessions, "tok")
    assert call(agent, "POST", "/execute", b"{not json")[0] == 400
    status, body = call(agent, "POST", "/execute", {**BODY, "seed": -1})
    assert status == 400 and body == {"error": {"code": "bad_request"}}
    assert call(agent, "POST", "/interrupt", {"nope": 1})[0] == 400
    assert sessions.calls == []


def test_a_session_that_cannot_start_is_a_500_that_carries_no_server_text():
    sessions = FakeSessions()
    sessions.fail = SessionStartError("secret detail /work/x")
    status, body = call(Agent(sessions, "tok"), "POST", "/execute", BODY)
    assert status == 500 and body == {"error": {"code": "session_start_failed"}}


def test_an_unexpected_failure_is_a_500_with_a_fixed_code():
    sessions = FakeSessions()
    sessions.fail = ZeroDivisionError("cell text 1/0")
    status, body = call(Agent(sessions, "tok"), "POST", "/execute", BODY)
    assert status == 500 and body == {"error": {"code": "agent_error"}}


def test_the_answer_is_ascii_json_even_with_a_lone_surrogate():
    sessions = FakeSessions()
    sessions.execute = lambda req: {"status": "ok", "outputs": [{"output_type": "stream", "name": "stdout", "text": "\ud800é"}]}
    status, payload = Agent(sessions, "tok").handle("POST", "/execute", "Bearer tok", json.dumps(BODY).encode())
    assert status == 200 and payload.isascii()


# --- imports ------


def imported(tree: ast.AST) -> set[str]:
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_the_agent_imports_nothing_outside_its_allow_list():
    seen = {}
    for path in PKG.glob("*.py"):
        seen[path.name] = imported(ast.parse(path.read_text(encoding="utf-8")))
        assert seen[path.name] <= ALLOWED, (path.name, seen[path.name] - ALLOWED)
    assert not any("ds_agents" in roots for roots in seen.values())


def test_the_agent_uses_relative_imports_only_so_it_runs_as_the_top_level_package_kernel_agent():
    for path in PKG.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.level:
                assert node.level == 1, path.name


def _load_with_a_planted_package(tmp_path, *flags):
    """Run ``load_dsa_kernel`` with the real package last on ``sys.path`` (as site-packages is) and a full planted one in cwd."""
    real = tmp_path / "site" / "dsa_kernel"
    real.mkdir(parents=True)
    (real / "__init__.py").write_text("")
    (real / "pii.py").write_text("WHICH = 'real'\n")
    (real / "show.py").write_text("WHICH = 'real'\ndef aggregate_ok(p, l):\n    return True\n")
    work = tmp_path / "work"
    (work / "dsa_kernel").mkdir(parents=True)
    (work / "dsa_kernel" / "__init__.py").write_text("")
    (work / "dsa_kernel" / "pii.py").write_text("WHICH = 'planted'\n")
    (work / "dsa_kernel" / "show.py").write_text("WHICH = 'planted'\ndef aggregate_ok(p, l):\n    return True\n")
    code = ("import sys; sys.path.append(sys.argv[1]); sys.path.append(sys.argv[2]); "
            "import kernel_agent.outputs as o; pii, ok = o.load_dsa_kernel(); print(pii.WHICH)")
    return subprocess.run([sys.executable, *flags, "-c", code, str(tmp_path / "site"), str(PKG.parent)], cwd=work,
                          capture_output=True, text=True, check=True).stdout.strip()


def test_a_planted_dsa_kernel_package_in_the_working_directory_is_not_imported(tmp_path):
    assert _load_with_a_planted_package(tmp_path, "-I") == "real"


def test_the_planted_package_is_live_without_the_isolated_flag(tmp_path):      # the control: the test above can fail
    assert _load_with_a_planted_package(tmp_path) == "planted"


# --- cgroup -------


def test_the_sampler_keeps_the_peak_and_the_start_value(tmp_path):
    cg = tmp_path
    (cg / "memory.stat").write_text("active_file 10\ninactive_file 20\n")
    values = iter([100, 500, 300])
    cgroup = Cgroup(str(cg))
    sampler = Sampler(cgroup, period_s=0.01)
    sampler._read_current = lambda: next(values)
    sampler.sample()
    sampler.sample()
    sampler.sample()
    assert sampler.result() == (500 - 20, 500 - 30, 100 - 30)       # (mem_peak, mem_need_peak, mem_need_start)


def test_an_unreadable_cgroup_gives_none_not_zero(tmp_path):
    cgroup = Cgroup(str(tmp_path / "missing"))
    sampler = Sampler(cgroup)
    sampler.sample()
    assert sampler.result() == (None, None, None) and cgroup.events() is None and cgroup.ok() is False


@pytest.mark.parametrize("period", [0.1])
def test_the_sampling_period_is_the_fixed_100_ms(period):
    from ds_agents.kernel_agent import cgroup
    assert cgroup.PERIOD_S == period


# --- the socket handler: Content-Length is checked after the token and before any read ------------------------------------------


class _Rfile(io.BytesIO):
    def read(self, size=-1):
        assert size is not None and size >= 0, "an unbounded read"
        return super().read(size)


def _drive(headers: dict, body: bytes = b"") -> tuple[int, dict, _Rfile]:
    from ds_agents.kernel_agent.server import make_handler

    handler = object.__new__(make_handler(Agent(FakeSessions(), "tok")))
    handler.headers, handler.rfile, handler.wfile = headers, _Rfile(body), io.BytesIO()
    handler.command, handler.path, handler.request_version, handler.requestline = "POST", "/execute", "HTTP/1.1", ""
    handler.client_address = ("127.0.0.1", 0)
    handler._serve()
    head, _, payload = handler.wfile.getvalue().partition(b"\r\n\r\n")
    return int(head.split()[1]), json.loads(payload), handler.rfile


@pytest.mark.parametrize("length", ["-1", "abc", "1.5"])
def test_a_bad_content_length_is_a_400_and_nothing_is_read(length):
    status, body, rfile = _drive({"Authorization": "Bearer tok", "Content-Length": length}, b"{}")
    assert status == 400 and body == {"error": {"code": "bad_request"}} and rfile.tell() == 0


def test_a_too_long_content_length_is_a_413():
    assert _drive({"Authorization": "Bearer tok", "Content-Length": str(4 * 1024 * 1024 + 1)})[0] == 413


def test_the_token_is_checked_before_the_body_is_read():
    status, _, rfile = _drive({"Authorization": "Bearer wrong", "Content-Length": "2"}, b"{}")
    assert status == 401 and rfile.tell() == 0
