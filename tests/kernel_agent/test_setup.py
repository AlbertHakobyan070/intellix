"""W0a acceptance for ``ds_agents.kernel_agent.setup.setup_code`` (docs/contracts/M4a.md §4.2, M4a-D9, D10, D15).

The cell is POSIX code (``O_NOFOLLOW``, ``O_DIRECTORY``, ``dir_fd`` do not exist on this Windows host), so the behaviour tests run
its text with the ``os`` calls it makes replaced by a recording fake, and a fake ``dsa_kernel`` package; the real-syscall forms run
in A8 and under ``-m kernel`` (M4-2). Everything else about the text is checked on its AST.
"""
# ruff: noqa: E501  (column-aligned comments and long literals, as in the other contract tests)
from __future__ import annotations

import ast
import errno
import os
import random
import sys
import types
from pathlib import Path

import pytest

from ds_agents.kernel_agent import setup as cell_source
from ds_agents.kernel_agent.setup import setup_code

numpy = pytest.importorskip("numpy")  # the `checks` extra; CI installs only `dev`

RUN = "run_01JC000000000000000000000G"
OUT_ROOT = f"/work/out/0123456789abcdef/{RUN}/analysis.fit/1"
CELL = "c" * 64
OUT_DIR = f"{OUT_ROOT}/{CELL}"
PARTS = ("out", "0123456789abcdef", RUN, "analysis.fit", "1")
SHOW = {"small_cell_n": 10, "cell_chars": 64, "max_rows": 50, "max_n": 1000}
SHA = "d" * 64
INPUTS = [("table", SHA), ("other", "e" * 64)]


def code(seed=7, inputs=INPUTS, out_dir=OUT_DIR, show=SHOW) -> str:
    return setup_code(seed, inputs, out_dir, show)


# --- purity and the standard library --------------------------------------------------------------------------------------------


def imported_roots(tree: ast.AST) -> set[str]:
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".")[0])
    return roots


def test_the_module_and_its_package_import_only_the_standard_library():
    package = Path(cell_source.__file__).parent
    for name in ("__init__.py", "setup.py"):
        roots = imported_roots(ast.parse((package / name).read_text(encoding="utf-8")))
        assert roots <= set(sys.stdlib_module_names) | {"__future__"}, (name, roots)


def test_the_text_imports_the_standard_library_dsa_kernel_and_numpy_only():
    roots = imported_roots(ast.parse(code()))
    assert roots == {"os", "posixpath", "sys", "dsa_kernel", "random", "numpy", "pathlib"}
    assert roots - {"dsa_kernel", "numpy"} <= set(sys.stdlib_module_names)


def test_it_is_pure_and_deterministic():
    assert code() == code() and isinstance(code(), str)
    assert code(seed=8) != code() and code(inputs=[]) != code() and code(show={**SHOW, "max_rows": 7}) != code()
    assert code(show={**SHOW, "max_n": 0}) != code()                                   # the unit bound is in the text (Revision 17)
    assert "set_limits(small_cell_n=10, cell_chars=64, max_rows=50, max_n=1000)" in code()
    cloud = code(show={**SHOW, "small_cell_n": 0, "max_n": None})
    assert "set_limits(small_cell_n=0, cell_chars=64, max_rows=50, max_n=None)" in cloud
    compile(cloud, "<setup>", "exec")
    assert code(out_dir=OUT_ROOT + "/" + "f" * 64) != code()
    assert code(inputs=tuple(tuple(i) for i in INPUTS)) == code()                      # a list or a tuple of pairs: the same text
    compile(code(), "<setup>", "exec")
    compile(code(inputs=[]), "<setup>", "exec")


@pytest.mark.parametrize("change", [
    {"seed": -1}, {"seed": 2**32}, {"seed": True}, {"seed": 1.5},
    {"out_dir": "work/out/x"}, {"out_dir": "/work/cell"}, {"out_dir": "/tmp/a/b"}, {"out_dir": "/work/out/../../etc/x"},
    {"out_dir": "/work/out/./x/y"}, {"out_dir": f"/work/out/{RUN}/"}, {"out_dir": "/work/out/a b/c"}, {"out_dir": "/work/out/a/C!"},
    {"show": {"small_cell_n": 1, "cell_chars": 2}}, {"show": {**SHOW, "extra": 1}}, {"show": {**SHOW, "max_rows": -1}},
    {"show": {**SHOW, "max_rows": "50"}},
    {"show": {k: v for k, v in SHOW.items() if k != "max_n"}}, {"show": {**SHOW, "max_n": None}}, {"show": {**SHOW, "max_n": -1}},
    {"show": {**SHOW, "max_n": "50"}}, {"show": {**SHOW, "max_n": True}},
    {"inputs": [("Table", SHA)]}, {"inputs": [("t", "ABC")]}, {"inputs": [("t", SHA), ("t", SHA)]},
])
def test_it_refuses_what_it_could_not_embed_safely(change):
    with pytest.raises(ValueError):
        code(**change)


# --- the text runs §4.2's steps in order -------------------------------------------------------------------------------------------


def statement_index(tree: ast.Module, needle: str) -> int:
    """The index of the first top-level statement whose source contains ``needle``."""
    for i, node in enumerate(tree.body):
        if needle in ast.unparse(node):
            return i
    raise AssertionError(f"no top-level statement contains {needle!r}")


def test_the_steps_come_in_the_contracts_order():
    tree = ast.parse(code())
    order = [
        statement_index(tree, "sys.modules"),                       # 1. the sys.modules check
        statement_index(tree, "_dsa_sys.path[:]"),                  # 2. the sys.path strip
        statement_index(tree, "import dsa_kernel"),                 # 3. the imports
        statement_index(tree, "import dsa_kernel.pii"),
        statement_index(tree, "import dsa_kernel.show"),
        statement_index(tree, "chdir('/work')"),                    # 4. only now the working directory moves
        statement_index(tree, "DSA_SEED = 7"),                      # 5. the seed
        statement_index(tree, "random.seed(DSA_SEED)"),
        statement_index(tree, "default_rng(DSA_SEED)"),
        statement_index(tree, "dsa_kernel.show.set_limits"),        # 6. the limits
        statement_index(tree, "DSA_INPUTS"),                        # 7. the inputs
        statement_index(tree, "DSA_OUT"),
        statement_index(tree, "def _dsa_make_out_dir"),             # 8. out_root and out_dir, made last
        statement_index(tree, "_dsa_make_out_dir(("),
    ]
    assert order == sorted(order) and len(set(order)) == len(order)


def test_out_dir_is_made_with_dir_fd_and_o_nofollow_and_never_with_makedirs():
    text = code()
    assert "makedirs" not in text and "exist_ok" not in text
    tree = ast.parse(text)
    (make,) = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_dsa_make_out_dir"]
    source = ast.unparse(make)
    assert source.count("O_NOFOLLOW") == 2 and source.count("O_DIRECTORY") == 2          # /work and each component
    assert "_dsa_os.mkdir(part, dir_fd=parent)" in source and "_dsa_os.mkdir(leaf, dir_fd=parent)" in source
    assert "_dsa_os.open('/work'" in source and "dir_fd=parent)" in source
    # the leaf is made by a bare mkdir after the loop, which is the only place that does not catch FileExistsError
    loop = next(n for n in ast.walk(make) if isinstance(n, ast.For))
    leaf_call = ast.unparse(loop.body[0]) + ast.unparse(loop.body[1])
    assert "FileExistsError" in leaf_call and "leaf" not in leaf_call
    assert source.index("mkdir(leaf") > source.index("for part in parts")


def test_a_kernel_isolation_error_is_defined_by_the_cell_itself():
    tree = ast.parse(code())
    assert any(isinstance(n, ast.ClassDef) and n.name == "KernelIsolationError" for n in tree.body)


# --- running the text against a fake os and a fake dsa_kernel ----------------------------------------------------------------------


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.open_fds: set[int] = set()
        self.closed: list[int] = []
        self.next_fd = 10
        self.fail: dict[tuple, OSError] = {}                        # ("mkdir", name) / ("open", name) -> the error to raise

    def chdir(self, path):
        self.calls.append(("chdir", path))

    def open(self, path, flags, mode=0o777, *, dir_fd=None):
        self.calls.append(("open", path, flags, dir_fd))
        if ("open", path) in self.fail:
            raise self.fail[("open", path)]
        fd, self.next_fd = self.next_fd, self.next_fd + 1
        self.open_fds.add(fd)
        return fd

    def mkdir(self, path, mode=0o777, *, dir_fd=None):
        self.calls.append(("mkdir", path, dir_fd))
        if ("mkdir", path) in self.fail:
            raise self.fail[("mkdir", path)]

    def close(self, fd):
        self.calls.append(("close", fd))
        self.open_fds.discard(fd)
        self.closed.append(fd)


FLAGS = {"O_DIRECTORY": 0x10000, "O_NOFOLLOW": 0x20000}


def run_cell(monkeypatch, text: str, *, rec: Recorder | None = None, modules: dict | None = None, path=None):
    """Run ``text`` once; returns (namespace, recorder, limits). ``modules`` are extra ``sys.modules`` entries."""
    rec = rec or Recorder()
    limits: list[dict] = []
    package = types.ModuleType("dsa_kernel")
    package.__path__ = []                                           # a package, so that ``import dsa_kernel.show`` resolves
    show = types.ModuleType("dsa_kernel.show")
    show.set_limits = lambda **kwargs: (rec.calls.append(("set_limits", kwargs)), limits.append(kwargs))
    pii = types.ModuleType("dsa_kernel.pii")
    package.show, package.pii = show, pii
    namespace: dict = {}
    with monkeypatch.context() as mp:
        for name, module in {"dsa_kernel": package, "dsa_kernel.show": show, "dsa_kernel.pii": pii, **(modules or {})}.items():
            mp.setitem(sys.modules, name, module)
        mp.setattr(sys, "path", list(path if path is not None else ["", "/work", "/work/lib", "/tmp", "/tmp/site", "/usr/lib/py", "/opt/venv"]))
        mp.setattr(os, "chdir", rec.chdir)
        mp.setattr(os, "open", rec.open)
        mp.setattr(os, "mkdir", rec.mkdir)
        mp.setattr(os, "close", rec.close)
        for flag, value in FLAGS.items():
            mp.setattr(os, flag, value, raising=False)
        try:
            exec(compile(text, "<setup>", "exec"), namespace)      # noqa: S102 - the cell under test
        finally:
            namespace["__path_after__"] = list(sys.path)
    return namespace, rec, limits


def test_the_cell_does_its_steps_and_leaves_its_results(monkeypatch):
    ns, rec, limits = run_cell(monkeypatch, code())
    assert ns["__path_after__"] == ["/usr/lib/py", "/opt/venv"]                         # '', /work, /work/*, /tmp, /tmp/* are gone
    assert ns["DSA_SEED"] == 7
    assert ns["DSA_RNG"].random() == numpy.random.default_rng(7).random()               # DSA_RNG = default_rng(DSA_SEED)
    assert random.random() == random.Random(7).random()                                 # random was seeded
    assert numpy.random.random() == numpy.random.RandomState(7).random_sample()         # and NumPy's global generator
    assert limits == [{"small_cell_n": 10, "cell_chars": 64, "max_rows": 50, "max_n": 1000}]
    assert ns["DSA_INPUTS"] == {"table": Path(f"/data/in/{SHA}"), "other": Path("/data/in/" + "e" * 64)}
    assert list(ns["DSA_INPUTS"]) == ["table", "other"] and ns["DSA_OUT"] == Path(OUT_DIR)
    assert not [name for name in ns if name.startswith("_dsa") or name.startswith("_Dsa")]    # no scaffolding is left behind
    assert issubclass(ns["KernelIsolationError"], Exception)


def test_chdir_comes_after_the_imports_and_before_the_seed_and_the_directories(monkeypatch):
    _, rec, _ = run_cell(monkeypatch, code())
    kinds = [call[0] for call in rec.calls]
    assert kinds[0] == "chdir" and rec.calls[0] == ("chdir", "/work")
    assert kinds[1] == "set_limits" and kinds[2] == "open"                              # limits, then the descriptor of /work


def test_out_root_is_made_component_by_component_from_a_descriptor_of_work(monkeypatch):
    _, rec, _ = run_cell(monkeypatch, code())
    flags = FLAGS["O_DIRECTORY"] | FLAGS["O_NOFOLLOW"] | os.O_RDONLY
    steps = rec.calls[2:]
    expected: list[tuple] = [("open", "/work", flags, None)]
    parent = 10
    for index, part in enumerate(PARTS):
        expected += [("mkdir", part, parent), ("open", part, flags, parent), ("close", parent)]
        parent = 11 + index
    expected += [("mkdir", CELL, parent), ("close", parent)]                            # the leaf: a bare mkdir in the last descriptor
    assert steps == expected
    assert rec.open_fds == set()                                                        # every descriptor was closed


def test_an_existing_component_is_kept_and_opened(monkeypatch):
    rec = Recorder()
    rec.fail[("mkdir", "out")] = FileExistsError(errno.EEXIST, "exists")
    _, rec, _ = run_cell(monkeypatch, code(), rec=rec)
    assert ("open", "out", FLAGS["O_DIRECTORY"] | FLAGS["O_NOFOLLOW"] | os.O_RDONLY, 10) in rec.calls
    assert rec.open_fds == set()


@pytest.mark.parametrize("fail", [
    ("mkdir", CELL, FileExistsError(errno.EEXIST, "exists")),                           # an out_dir that already exists
    ("open", "analysis.fit", OSError(errno.ELOOP, "loop")),                             # a symlinked component
    ("open", RUN, OSError(errno.ENOTDIR, "not a dir")),
    ("mkdir", "1", PermissionError(errno.EACCES, "denied")),                            # a 0500 component
    ("open", "/work", OSError(errno.EMFILE, "too many")),
    ("mkdir", "out", OSError(errno.ENOSPC, "full")),
    ("open", "out", OSError(0, "no errno")),
])
def test_any_oserror_while_making_out_dir_is_a_kernel_isolation_error_and_leaks_no_descriptor(monkeypatch, fail):
    kind, name, error = fail
    rec = Recorder()
    rec.fail[(kind, name)] = error
    with pytest.raises(Exception) as err:
        run_cell(monkeypatch, code(), rec=rec)
    assert type(err.value).__name__ == "KernelIsolationError" and err.value.__cause__ is None and not isinstance(err.value, OSError)
    assert rec.open_fds == set()


@pytest.mark.parametrize("file", ["/work/evil.py", "/work/dsa_kernel/profile.py", "/tmp/usercustomize.py", "/tmp/x/y.py", "/work", "/tmp"])
def test_a_module_loaded_from_a_writable_path_ends_the_session_before_any_caller_code(monkeypatch, file):
    evil = types.ModuleType("planted")
    evil.__file__ = file
    rec = Recorder()
    with pytest.raises(Exception) as err:
        run_cell(monkeypatch, code(), rec=rec, modules={"planted": evil})
    assert type(err.value).__name__ == "KernelIsolationError"
    assert rec.calls == []                                                              # no chdir, no limits, no directory was made


@pytest.mark.parametrize("file", ["/workshop/a.py", "/tmpfs/a.py", "/usr/lib/python3.12/os.py", "/opt/dsa/venv/x.py", None, 5])
def test_a_module_elsewhere_or_without_a_file_is_fine(monkeypatch, file):
    module = types.ModuleType("fine")
    module.__file__ = file
    run_cell(monkeypatch, code(), modules={"fine": module, "builtin_like": None})        # None in sys.modules is legal too


def test_the_path_strip_removes_exactly_the_writable_entries(monkeypatch):
    path = ["", "/work", "/work/", "/work/a/b", "/tmp", "/tmp/x", "/workbench", "/tmpdir", "/usr/lib", "/srv/work"]
    ns, _, _ = run_cell(monkeypatch, code(), path=path)
    assert ns["__path_after__"] == ["/workbench", "/tmpdir", "/usr/lib", "/srv/work"]


def test_no_inputs_gives_an_empty_mapping(monkeypatch):
    ns, _, _ = run_cell(monkeypatch, code(inputs=[]))
    assert ns["DSA_INPUTS"] == {}


# --- the real-syscall forms (M4a §10(2)): opt-in `posix` marker, run in the S2 image; they fail, never skip, off Linux -----------


def real_make_out_dir(root: Path):
    """The generated cell's ``_dsa_make_out_dir`` with ``/work`` pointed at ``root`` and the real ``os`` underneath."""
    assert sys.platform == "linux", "the posix tests need Linux (run them in the S2 test image)"
    tree = ast.parse(code())

    class Retarget(ast.NodeTransformer):
        def visit_Constant(self, node):
            return ast.copy_location(ast.Constant(str(root)), node) if node.value == "/work" else node

    wanted = [n for n in tree.body if isinstance(n, ast.ClassDef | ast.FunctionDef) and n.name in ("KernelIsolationError", "_dsa_make_out_dir")]
    module = ast.Module(body=[ast.Import(names=[ast.alias("os", "_dsa_os")]), *wanted], type_ignores=[])
    module = ast.fix_missing_locations(Retarget().visit(module))
    ns: dict = {}
    exec(compile(module, "<setup>", "exec"), ns)
    return ns["_dsa_make_out_dir"], ns["KernelIsolationError"]


def open_fds() -> int:
    return len(os.listdir("/proc/self/fd"))


@pytest.mark.posix
def test_posix_the_happy_path_makes_the_tree_and_a_pre_existing_leaf_is_refused(tmp_path):
    make, error = real_make_out_dir(tmp_path)
    before = open_fds()
    make(("out", "boot"), "cell1")
    assert (tmp_path / "out" / "boot" / "cell1").is_dir()
    make(("out", "boot"), "cell2")                                     # existing components are kept
    with pytest.raises(error, match="exist"):
        make(("out", "boot"), "cell1")                                 # EEXIST on the leaf
    assert open_fds() == before


@pytest.mark.posix
def test_posix_a_symlinked_component_is_eloop_and_a_0500_component_is_eacces(tmp_path):
    make, error = real_make_out_dir(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "out").symlink_to(tmp_path / "elsewhere")
    before = open_fds()
    with pytest.raises(error):
        make(("out", "boot"), "c")
    assert not (tmp_path / "elsewhere" / "boot").exists() and open_fds() == before
    (tmp_path / "ro").mkdir(mode=0o500)
    if os.geteuid() != 0:                                              # root ignores the mode bits
        with pytest.raises(error, match="ermission"):
            make(("ro",), "c")
        assert open_fds() == before
