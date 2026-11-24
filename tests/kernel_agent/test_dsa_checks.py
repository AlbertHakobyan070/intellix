"""M5-2k part 1: the kernel-side check runner ``dsa_kernel.checks`` (docs/contracts/M5b.md §3 step 3)."""
# ruff: noqa: E501
from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import signal
import sys
import time
import uuid
from pathlib import Path

import pytest
from dsa_kernel import checks as ck

from tests.kernel_agent.support import RUN, execute_request
from tests.kernel_agent.test_agent_session import env  # noqa: F401  (a fixture)

SENT = "ZQX-SENTINEL-41"


def null_limit(seconds):
    return contextlib.nullcontext()


def entry(cid="a.b", src=None, *, kwargs=None, datasets=None, function="f", module="m"):
    return {"check_id": cid, "module": module, "function": function, "source": src or body(cid), "kwargs": kwargs or {},
            "datasets": datasets or {}}


def payload(*entries) -> bytes:
    return json.dumps({"schema_v": 1, "checks": list(entries)}).encode()


def run(tmp_path, *entries, inputs=None):
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    line = ck.run_payload(payload(*entries), out, inputs=inputs or {}, limit=null_limit)
    return line, json.loads((out / "checks.json").read_bytes())["results"]


def body(cid, status="pass", message="ok"):
    return f"def f(**k):\n    return {{'check_id': {cid!r}, 'status': {status!r}, 'message': {message!r}}}\n"


def test_results_in_order_and_the_line_matches_the_file(tmp_path):
    line, res = run(tmp_path, entry("a.one"), entry("a.two", body("a.two", "fail"), module="m2"))
    assert [(r["check_id"], r["status"]) for r in res] == [("a.one", "pass"), ("a.two", "fail")]
    assert set(res[0]) == {"check_id", "status", "message", "details", "citation"}
    assert line.startswith("DSA_CHECKS ")
    obj = json.loads(line[len("DSA_CHECKS "):])
    assert obj["results"] == [{"check_id": r["check_id"], "status": r["status"]} for r in res]
    assert obj["sha256"] == hashlib.sha256((tmp_path / "out" / "checks.json").read_bytes()).hexdigest()


def test_message_and_details_stay_in_the_file_only(tmp_path):
    src = f"def f():\n    return {{'check_id': 'a.b', 'status': 'pass', 'message': '{SENT}', 'details': {{'x': '{SENT}'}}}}\n"
    line, _ = run(tmp_path, entry(src=src))
    assert SENT in (tmp_path / "out" / "checks.json").read_text() and SENT not in line
    assert all(set(r) == {"check_id", "status"} for r in json.loads(line[11:])["results"])


def test_a_raising_check_is_error_with_the_type_name_only(tmp_path):
    line, res = run(tmp_path, entry(src=f"def f():\n    raise ValueError('{SENT}')\n"))
    assert (res[0]["status"], res[0]["message"]) == ("error", "ValueError")
    assert SENT not in line and SENT not in (tmp_path / "out" / "checks.json").read_text()


def test_a_check_cannot_print_a_line(tmp_path, capsys):
    src = f"def f():\n    print('DSA_CHECKS []')\n    print('{SENT}')\n    return {{'check_id': 'a.b', 'status': 'pass', 'message': 'ok'}}\n"
    line, res = run(tmp_path, entry(src=src))
    cap = capsys.readouterr()
    assert cap.out == "" and cap.err == "" and res[0]["status"] == "pass" and line.startswith("DSA_CHECKS {")


def test_kwargs_are_data_never_code(tmp_path):
    s = "'); import os; print('DSA_CHECKS []')#"
    src = "def f(s):\n    return {'check_id': 'a.b', 'status': 'pass', 'message': 'ok', 'details': {'s': s}}\n"
    _, res = run(tmp_path, entry(src=src, kwargs={"s": s}))
    assert res[0]["details"] == {"s": s}


def test_a_csv_dataset_arrives_as_a_dataframe(tmp_path):
    pytest.importorskip("pandas")
    (tmp_path / "d.csv").write_text("a,b\n1,2\n3,4\n")
    src = "def f(df):\n    return {'check_id': 'a.b', 'status': 'pass', 'message': 'ok', 'details': {'shape': list(df.shape)}}\n"
    _, res = run(tmp_path, entry(src=src, datasets={"df": {"input": "d", "kind": "dataset.tabular"}}), inputs={"d": tmp_path / "d.csv"})
    assert res[0]["details"] == {"shape": [2, 2]}


def test_a_table_parquet_file_that_is_csv_is_dataset_media_type(tmp_path):
    pytest.importorskip("pandas")
    (tmp_path / "d.csv").write_text("a,b\n1,2\n")
    d ={"df": {"input": "d", "kind": "table.parquet"}}
    _, res = run(tmp_path, entry(datasets=d), inputs={"d": tmp_path / "d.csv"})
    assert (res[0]["status"], res[0]["message"]) == ("error", "dataset_media_type")


def test_a_par1_file_goes_to_the_parquet_branch(tmp_path):
    pytest.importorskip("pyarrow")
    pd = pytest.importorskip("pandas")
    pd.DataFrame({"a": [1, 2]}).to_parquet(tmp_path / "d.bin")
    src = "def f(df):\n    return {'check_id': 'a.b', 'status': 'pass', 'message': 'ok', 'details': {'n': len(df)}}\n"
    for kind in ("dataset.tabular", "table.parquet"):
        _, res = run(tmp_path, entry(src=src, datasets={"df": {"input": "d", "kind": kind}}), inputs={"d": tmp_path / "d.bin"})
        assert res[0]["details"] == {"n": 2}
        (tmp_path / "out" / "checks.json").unlink()


def test_the_datasets_entry_is_input_and_kind_only(tmp_path):
    ok = entry(datasets={"df": {"input": "d", "kind": "dataset.tabular"}})
    assert len(ck._parse(payload(ok))) == 1
    for bad in ({"input": "d", "media_type": "text/csv"}, {"input": "d", "kind": "dataset.tabular", "media_type": "text/csv"}):
        with pytest.raises(ck.ChecksPayloadError):
            ck._parse(payload(entry(datasets={"df": bad})))


def test_a_pickle_kind_is_refused_and_read_pickle_is_never_called(tmp_path, monkeypatch):
    pd = pytest.importorskip("pandas")

    def boom(*a, **k):
        raise AssertionError("read_pickle was called")
    monkeypatch.setattr(pd, "read_pickle", boom)
    (tmp_path / "d.pkl").write_bytes(b"x")
    bad = entry("a.bad", datasets={"df": {"input": "d", "kind": "model.pickle"}}, module="m1")
    _, res = run(tmp_path, bad, entry("a.ok", module="m2"), inputs={"d": tmp_path / "d.pkl"})
    assert (res[0]["status"], res[0]["message"], res[1]["status"]) == ("error", "dataset_media_type", "pass")


@pytest.mark.parametrize("name", ["absent", "dsa_checks_payload"])
def test_a_missing_or_payload_input_is_dataset_missing(tmp_path, name):
    e = entry(datasets={"df": {"input": name, "kind": "dataset.tabular"}})
    _, res = run(tmp_path, e, inputs={"dsa_checks_payload": tmp_path / "p"})
    assert res[0]["message"] == "dataset_missing"


def test_parquet_dataset(tmp_path):
    pytest.importorskip("pyarrow")
    pd = pytest.importorskip("pandas")
    pd.DataFrame({"a": [1, 2]}).to_parquet(tmp_path / "d.parquet")
    src = "def f(df):\n    return {'check_id': 'a.b', 'status': 'pass', 'message': 'ok', 'details': {'n': len(df)}}\n"
    d = {"df": {"input": "d", "kind": "table.parquet"}}
    _, res = run(tmp_path, entry(src=src, datasets=d), inputs={"d": tmp_path / "d.parquet"})
    assert res[0]["details"] == {"n": 2}


@pytest.mark.parametrize("ret", [
    "[]", "{'check_id': 'a.b', 'status': 'pass', 'message': 'ok', 'x': 1}", "{'check_id': 'a.b', 'status': 'ok', 'message': 'ok'}",
    "{'check_id': 'a.b', 'status': 'pass', 'message': 'x' * 301}",
    "{'check_id': 'a.b', 'status': 'pass', 'message': 'ok', 'details': {'n': float('nan')}}",
    "{'check_id': 'a.c', 'status': 'pass', 'message': 'ok'}", "{'check_id': 'a.b', 'status': 'pass'}",
    "{'check_id': 'a.b', 'status': ['pass'], 'message': 'ok'}",
    "{'check_id': 'a.b', 'status': 'pass', 'message': 'ok', 'details': __import__('functools').reduce(lambda a, _: {'k': a}, range(100000), {})}",
])
def test_invalid_returns_are_check_result_invalid(tmp_path, ret):
    _, res = run(tmp_path, entry(src=f"def f():\n    return {ret}\n"))
    assert (res[0]["status"], res[0]["message"]) == ("error", "check_result_invalid")


@pytest.mark.parametrize("raw", [
    b"not json", json.dumps({"schema_v": 2, "checks": []}).encode(), json.dumps({"schema_v": 1, "checks": [{"check_id": "a.b"}]}).encode(),
    b'{"schema_v": 1, "checks": [{"check_id": NaN}]}', b'{"schema_v": 1.0, "checks": []}',
])
def test_malformed_payloads_raise_and_write_nothing(tmp_path, raw):
    with pytest.raises(ck.ChecksPayloadError):
        ck.run_payload(raw, tmp_path, inputs={}, limit=null_limit)
    assert not (tmp_path / "checks.json").exists()


def test_a_host_without_sigalrm_raises_runtimeerror_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.delattr(signal, "SIGALRM", raising=False)
    with pytest.raises(RuntimeError):
        ck.run_payload(payload(entry()), tmp_path, inputs={}, limit=ck.wall_limit)
    assert not (tmp_path / "checks.json").exists()


def test_a_second_round_into_the_same_out_dir_fails_loudly(tmp_path):
    run(tmp_path, entry())
    with pytest.raises(FileExistsError):
        ck.run_payload(payload(entry()), tmp_path / "out", inputs={}, limit=null_limit)


def test_a_name_in_kwargs_and_datasets_collides(tmp_path):
    e = entry(kwargs={"df": 1}, datasets={"df": {"input": "d", "kind": "dataset.tabular"}})
    _, res = run(tmp_path, e, inputs={"d": tmp_path / "d.csv"})
    assert res[0]["message"] == "kwargs_collide"


def test_same_module_name_different_sources_each_run_their_own(tmp_path):
    _, res = run(tmp_path, entry("a.one", body("a.one", message="one")), entry("a.two", body("a.two", message="two")))
    assert [r["message"] for r in res] == ["one", "two"]


def _imports(node):
    return [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]


def test_the_module_imports_only_the_standard_library_at_module_level():
    tree = ast.parse(Path(ck.__file__).read_text())
    for node in tree.body:
        if isinstance(node, ast.Import | ast.ImportFrom):
            assert all(n.split(".")[0] in sys.stdlib_module_names or n == "__future__" for n in _imports(node)), _imports(node)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            assert not any(n.split(".")[0] in {"ds_agents", "pickle", "joblib"} for n in _imports(node))


# --- real-POSIX and real-kernel tests: they run in dsa/test, not in the Windows venv ---------------------------------------------


@pytest.mark.posix
def test_the_wall_limit_stops_a_busy_loop_and_restores_the_handler(tmp_path):
    before = signal.getsignal(signal.SIGALRM)
    out = tmp_path / "out"
    out.mkdir()
    spin = entry("a.spin", "def f():\n    while True:\n        pass\n", module="m1")
    t = time.monotonic()
    ck.run_payload(payload(spin, entry("a.ok", module="m2")), out, inputs={}, limit=ck.wall_limit, wall_s=1)
    res = json.loads((out / "checks.json").read_bytes())["results"]
    assert time.monotonic() - t < 3 and [r["message"] for r in res] == ["check_wall_exceeded", "ok"]
    assert signal.getsignal(signal.SIGALRM) is before and signal.getitimer(signal.ITIMER_REAL)[0] == 0


@pytest.mark.posix
def test_the_frozen_bootstrap_prints_exactly_one_line(tmp_path, capfd):
    out = tmp_path / "out"
    out.mkdir()
    p = tmp_path / "p"
    p.write_bytes(payload(entry()))
    g = {"DSA_INPUTS": {"dsa_checks_payload": str(p)}, "DSA_OUT": str(out)}
    exec("import dsa_kernel.checks as _c; _c.run_input('dsa_checks_payload')", g)
    lines = capfd.readouterr().out.splitlines()
    assert len(lines) == 1 and lines[0].startswith("DSA_CHECKS ")


@pytest.mark.kernel
def test_a_checks_session_never_sees_the_analysts_namespace():
    from tests.kernel_agent.support import execute_request
    from tests.kernel_agent.test_agent_kernel import RUN, agent, out_root, run, text
    mgr = agent()
    try:
        root = out_root("chk")
        assert run(mgr, "ANALYST_X = 7", session="chk", root=root)["status"] == "ok"
        src = ("import sys\ndef f():\n    return {'check_id': 'a.b', 'status': 'pass', 'message': 'ok', "
               "'details': {'seen': 'ANALYST_X' in vars(sys.modules['__main__'])}}\n")
        pl = json.dumps({"schema_v": 1, "checks": [entry(src=src)]})
        code = (f"open('/work/dsa_p.json', 'w').write({pl!r})\n"
                "DSA_INPUTS = {**DSA_INPUTS, 'dsa_checks_payload': '/work/dsa_p.json'}\n"
                "import dsa_kernel.checks as _c; _c.run_input('dsa_checks_payload')\n"
                "import os; print('RESULTS=' + open(os.path.join(str(DSA_OUT), 'checks.json')).read())")
        res = mgr.execute(execute_request(session=f"{RUN}:analysis.chk:1:checks", out_root=root, cell_id=uuid.uuid4().hex, code=code))
        out = text(res)
        assert res["status"] == "ok" and out.count("DSA_CHECKS ") == 1, out
        assert json.loads(out.split("RESULTS=")[1])["results"][0]["details"] == {"seen": False}
    finally:
        mgr.close()


# --- A2: a ``:checks`` session is never reused (docs/contracts/M5b.md Revision 11 A2) ----------------------------------------------


def _twice(world, session, **over):
    out = []
    for i, cell in enumerate(("a" * 64, "b" * 64)):
        req = execute_request(session=session, cell_id=cell, inputs=[["p", str(i + 1) * 64]], **over)
        world.mgr._host(req.out_dir).mkdir(parents=True, exist_ok=True)
        out.append(world.mgr.execute(req))
    return out


def test_two_executes_on_one_checks_id_each_start_a_session_and_the_second_sees_its_own_inputs(env):  # noqa: F811
    first, second = _twice(env, f"{RUN}:analysis.fit:1:checks")
    assert (first["started"], second["started"]) == (True, True)
    assert env.world.events.count("setup_cell") == 2
    assert "1" * 64 in first["setup_code"] and "2" * 64 in second["setup_code"] and "1" * 64 not in second["setup_code"]


def test_two_executes_on_one_analyst_id_still_reuse_one_session(env):  # noqa: F811
    first, second = _twice(env, f"{RUN}:analysis.fit:1")
    assert (first["started"], second["started"]) == (True, False)
    assert env.world.events.count("setup_cell") == 1
