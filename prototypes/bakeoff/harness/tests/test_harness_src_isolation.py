"""src/ must never import the bake-off harness, the prototypes or the SSE spike."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
FORBIDDEN = {"harness", "proto_dbos", "proto_langgraph", "proto_reconciler", "sse_tunnel", "prototypes"}


def forbidden_imports(source: str) -> list[str]:
    bad = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            bad += [a.name for a in node.names if a.name.split(".")[0] in FORBIDDEN]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module.split(".")[0] in FORBIDDEN:
            bad.append(node.module)
    return bad


def test_scanner_sees_every_import_form():
    src = "\n".join([
        "import os", "import harness.kill", "from proto_dbos import x",
        "from prototypes.sse_tunnel import app", "import sse_tunnel as s", "import proto_reconciler.kernel",
    ])
    assert forbidden_imports(src) == [
        "harness.kill", "proto_dbos", "prototypes.sse_tunnel", "sse_tunnel", "proto_reconciler.kernel"]
    assert forbidden_imports("from . import harness\nimport pydantic\n") == []


def test_no_file_under_src_imports_the_prototypes():
    files = sorted((ROOT / "src").rglob("*.py"))
    assert files, "src/ not found"
    offenders = {p.relative_to(ROOT).as_posix(): bad for p in files if (bad := forbidden_imports(p.read_text(encoding="utf-8")))}
    assert offenders == {}
