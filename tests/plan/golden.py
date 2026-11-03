"""Helpers shared by the plan tests (docs/contracts/M1.md section 2): where the fixtures live, RFC 6902 patches
for the plan fixture's variants, and the text transforms that fixture names."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "contracts" / "golden"
SCHEMAS = ROOT / "contracts" / "schemas"


def load(name: str) -> Any:
    return json.loads((GOLDEN / name).read_text(encoding="utf-8"))


def apply_patch(doc: Any, patch: list[dict[str, Any]]) -> Any:
    """RFC 6902 `replace`, `remove` and `add` (an object member only) on a deep copy of `doc`."""
    doc = copy.deepcopy(doc)
    for op in patch:
        parts = [p.replace("~1", "/").replace("~0", "~") for p in op["path"].lstrip("/").split("/")]
        node = doc
        for part in parts[:-1]:
            node = node[int(part)] if isinstance(node, list) else node[part]
        last = parts[-1]
        if op["op"] == "replace":
            if isinstance(node, list):
                node[int(last)] = op["value"]
            else:
                assert last in node, op
                node[last] = op["value"]
        elif op["op"] == "remove":
            if isinstance(node, list):
                del node[int(last)]
            else:
                del node[last]
        elif op["op"] == "add":
            assert isinstance(node, dict) and last not in node, op
            node[last] = op["value"]
        else:
            raise ValueError(op)
    return doc


def reverse_members(x: Any) -> Any:
    """The `reverse_members` transform of digests.v1.json: every object's members in reverse order."""
    if isinstance(x, dict):
        return {k: reverse_members(v) for k, v in reversed(list(x.items()))}
    if isinstance(x, list):
        return [reverse_members(i) for i in x]
    return x


def yaml_like(x: Any) -> str:
    """The `yaml_like_whitespace` transform of digests.v1.json: JSON text with aligned, indented, CRLF whitespace."""
    return json.dumps(x, indent=4, ensure_ascii=False, separators=(",", ":   ")).replace("\n", "\r\n")
