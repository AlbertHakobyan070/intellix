"""Text extraction from fetched bytes, in a child process (docs/contracts/M6.md §6.3; M6-D30).

``extract_text(body, kind)`` starts this very file as a script (``python -I _extract.py <kind> <max_chars>``: contract note 1, a
script and not ``-m``, so the child imports nothing of ``ds_agents``; this departs from §6.3's ``-m`` and
``create_subprocess_exec`` form, and the run goes through ``subprocess.run`` in a thread so it works on a Windows selector
loop; the contract revision note for it is the lead's to add) with the bytes on stdin and one JSON object
``{text, title, published}`` on stdout. The child's environment is ``extract_env()``: ``PATH`` and ``SYSTEMROOT`` only, so it
holds no secret. Nothing of an untrusted page is parsed in the orchestrator.

Bounds: ``EXTRACT_WALL_S`` wall seconds (the child is killed, then ``ParseLimit``); where the ``resource`` module exists
(POSIX) the child also sets ``RLIMIT_AS`` to ``EXTRACT_MEM_BYTES`` and ``RLIMIT_CPU`` to ``EXTRACT_CPU_S`` before it imports a
parser. On Windows only the wall bound applies
(ponytail: a Job Object limit would add the memory bound there; the live stack is Linux).
A missing parser package exits 3 with ``missing:<pkg>`` on stderr, which is ``ExtractUnavailable``.

This module is stdlib-only at import time: it runs as its own script.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Literal

EXTRACT_WALL_S = 20
EXTRACT_MEM_BYTES = 536_870_912
EXTRACT_CPU_S = 15
WEB_MAX_CHARS = 60_000


@dataclass(frozen=True)
class Extracted:
    text: str
    title: str | None
    published: str | None


class ParseLimit(ValueError):
    """The child broke a bound or returned nothing usable: ``web_parse_limit: <why>``."""

    def __init__(self, why: str) -> None:
        super().__init__(f"web_parse_limit: {why}")


class ExtractUnavailable(ValueError):
    """A parser package is not installed: ``web_extract_unavailable: <pkg> is not installed``."""

    def __init__(self, package: str) -> None:
        super().__init__(f"web_extract_unavailable: {package} is not installed")


def extract_env() -> dict[str, str]:
    return {k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ}


def _argv(kind: str) -> list[str]:
    return [sys.executable, "-I", __file__, kind, str(WEB_MAX_CHARS)]


def _run(body: bytes, kind: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(_argv(kind), input=body, env=extract_env(), capture_output=True, timeout=EXTRACT_WALL_S, check=False)


async def extract_text(body: bytes, kind: Literal["html", "pdf", "text"]) -> Extracted:
    # A thread around subprocess.run, not asyncio.create_subprocess_exec: the latter raises NotImplementedError on the Windows
    # selector loop that psycopg's async pool needs. subprocess.run kills the child at the wall bound.
    try:
        done = await asyncio.to_thread(_run, body, kind)
    except subprocess.TimeoutExpired:
        raise ParseLimit("killed at the wall bound") from None
    out, err = done.stdout, done.stderr
    if done.returncode == 3 and err.startswith(b"missing:"):
        raise ExtractUnavailable(err[len(b"missing:"):].decode("ascii", "replace").strip())
    if done.returncode != 0:
        raise ParseLimit(f"exit {done.returncode}")
    if len(out) > 6 * WEB_MAX_CHARS + 4096:
        raise ParseLimit("the output is over the size bound")
    try:
        data = json.loads(out)
        extracted = Extracted(text=data["text"], title=data.get("title"), published=data.get("published"))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ParseLimit("the output is not the expected JSON") from None
    if not isinstance(extracted.text, str) or len(extracted.text) > WEB_MAX_CHARS:
        raise ParseLimit("the text is over the character bound")
    return extracted


def _limit() -> None:
    try:
        import resource
    except ImportError:
        return
    resource.setrlimit(resource.RLIMIT_AS, (EXTRACT_MEM_BYTES, EXTRACT_MEM_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (EXTRACT_CPU_S, EXTRACT_CPU_S))


def _parse(body: bytes, kind: str, max_chars: int) -> dict:
    title = published = None
    if kind == "pdf":
        import pypdf
        reader = pypdf.PdfReader(io.BytesIO(body))
        parts: list[str] = []
        size = 0
        for page in reader.pages:
            parts.append(page.extract_text() or "")
            size += len(parts[-1])
            if size > max_chars:
                break
        text = "\n".join(parts)
        title = reader.metadata.title if reader.metadata else None
    elif kind == "html":
        import trafilatura
        out = trafilatura.extract(body, output_format="json", with_metadata=True, include_comments=False)
        data = json.loads(out) if out else {}
        text, title, published = data.get("text") or "", data.get("title"), data.get("date")
    else:
        text = body.decode("utf-8", "replace")
    return {"text": text[:max_chars], "title": title, "published": published}


def main() -> None:
    kind, max_chars = sys.argv[1], int(sys.argv[2])
    _limit()
    body = sys.stdin.buffer.read()
    try:
        out = _parse(body, kind, max_chars)
    except ImportError as error:
        sys.stderr.write(f"missing:{error.name}")
        sys.exit(3)
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    main()
