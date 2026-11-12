"""Canonical JSON, sha256 helpers and artifact-tree comparison (contract §4, §5.5)."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def canonical(obj: Any) -> str:
    """Sorted keys, no spaces, ASCII only (RFC 8785 for the payloads used here)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_hex(data: str | bytes) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


@dataclass(frozen=True)
class DigestDiff:
    equal: bool
    only_a: list[str] = field(default_factory=list)
    only_b: list[str] = field(default_factory=list)
    differ: list[str] = field(default_factory=list)


def digest_tree(root: Path) -> dict[str, str]:
    """Relative posix path -> sha256 of every file under root, sorted. A missing root is an empty tree."""
    root = Path(root)
    files = sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []
    return {p.relative_to(root).as_posix(): sha256_hex(p.read_bytes()) for p in files}


def compare(a: dict[str, str], b: dict[str, str]) -> DigestDiff:
    only_a = sorted(set(a) - set(b))
    only_b = sorted(set(b) - set(a))
    differ = sorted(k for k in set(a) & set(b) if a[k] != b[k])
    return DigestDiff(not (only_a or only_b or differ), only_a, only_b, differ)
