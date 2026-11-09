"""Building the answer's ``outputs`` (docs/contracts/M4a.md §4.2 Outputs, §4.3; M4a-D10; M4-2).

Contract:
- ``OutputBuilder`` takes the kernel's outputs as nbformat v4 dicts (``stream``, ``display_data``, ``execute_result``,
  ``error``) in order and returns the list the agent answers with. Adjacent streams of one name are joined first.
- With ``masking`` (``mask_pii``): every ``stream`` text, every ``text/*`` payload of a bundle, and an ``error``'s ``ename``,
  ``evalue`` and traceback go through ``dsa_kernel.pii.mask`` *before* anything is cut or written; every other MIME key
  except a genuine ``image/png`` (base64 that decodes to bytes with the PNG signature; any other value under that key is
  dropped, M4a-D10) and ``application/vnd.dsa.aggregate+json`` is removed, and so is a bundle's ``metadata``. An aggregate
  bundle that ``aggregate_ok`` refuses becomes ``{"withheld": "aggregate_shape"}``; in one that passes, a string value that
  ``pii.scan`` flags becomes ``<ENTITY_TYPE>``, and so does a flagged string *key* (Revision 9); the aggregate is
  withheld only when two keys collapse into one. A text is masked from ``dsa_kernel.pii.spans``: one call when it is at most
  ``MASK_CHUNK_CHARS`` long (spaCy refuses 1,000,000 characters), else one call per window of the ORIGINAL text, windows
  overlapping by ``MASK_OVERLAP_CHARS``; the spans are mapped to global offsets, merged (overlapping spans become one, the first
  one's type) and replaced once (Revision 10). Under masking (Revision 11) a display / execute_result /
  error is masked WHOLE and shaped when it arrives (an error's ANSI escapes are stripped first); every text over
  ``output_bytes`` is spilled to ``cell_<id>.txt`` at once and only the cut text is held, and once the held outputs fill
  ``result_bytes`` a later one is spilled and not held at all. Stream chunks are held until ``finish()``, at most
  ``MASK_HOLD_BYTES`` per stream name (each run item costs ``MASK_ITEM_BYTES`` more); past it the rest is dropped, the last
  ``MASK_OVERLAP_CHARS`` of what was held (across its runs) are not shown, and the last run always ends with the truncation
  marker. Each stream name's chunks (all its runs) are joined and masked once, and a value split around another output is
  masked whole (``Masking.runs``).
- An error whose ``ename`` does not match ``ENAME`` has every occurrence of that string in ``ename``, ``evalue`` and traceback
  replaced by ``<ename withheld>``, at every policy (``withhold_ename``).
- Each text payload is cut to ``output_bytes`` (UTF-8) with a marker, and the full (masked) text is appended to
  ``<out_dir>/cell_<cell_id>.txt`` (``out_dir`` is created by the setup cell only; a missing one is an error). An
  ``image/png`` of at most ``image_bytes`` decoded bytes stays data; a larger one becomes
  the text ``[figure over image_bytes: written to cell_<cell_id>_<n>.png]`` and its bytes go to ``out_dir``.
- The whole list stays within ``result_bytes`` of JSON: outputs are added while they fit (room for one marker kept back); past
  it, one ``stream`` marker is added and the text of the rest is appended to ``cell_<cell_id>.txt``.
- ``load_dsa_kernel`` imports ``dsa_kernel.pii`` and ``dsa_kernel.show`` lazily, through the interpreter's normal path: the agent
  runs with ``-I`` and working directory ``/``, so nothing under ``/work`` can shadow them (M4a-D9).
"""
from __future__ import annotations

import base64
import binascii
import importlib
import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

AGGREGATE_MIME = "application/vnd.dsa.aggregate+json"
STREAM_FLUSH_BYTES = 4 * 1024 * 1024    # without masking a stream run is flushed whole once it passes this
MASK_HOLD_BYTES = 64 * 1024 * 1024      # with masking: at most this much text per stream name is held until the cell ends
MASK_CHUNK_BYTES = 64                   # charged for every chunk held besides its text (a str object and a list slot)
MASK_ITEM_BYTES = 256                   # charged to that hold for every run item (a dict and a list) held besides its text
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
MIN_RESULT_BYTES = 1024
MASK_CHUNK_CHARS = 500_000          # spaCy's default Language.max_length is 1,000,000 characters
MASK_OVERLAP_CHARS = 4096           # windows overlap by this much: an entity longer than it is not guaranteed (Revision 10)
ENAME = r"^[A-Za-z_][A-Za-z0-9_.]{0,63}$"           # the same string as ds_agents.policy.data_policy.ENAME (a test compares)
ENAME_WITHHELD = "<ename withheld>"


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def is_png(value: Any) -> bool:
    """A base64 ``str`` that decodes to bytes starting with the PNG signature (all ``image/png`` may hold when masking)."""
    if not isinstance(value, str):
        return False
    try:
        return base64.b64decode(value, validate=True).startswith(PNG_SIGNATURE)
    except (binascii.Error, ValueError):
        return False


def load_dsa_kernel() -> tuple[Any, Any]:
    """``(dsa_kernel.pii, dsa_kernel.show.aggregate_ok)``; raises ``ImportError`` when the image has no ``dsa_kernel``."""
    pii = importlib.import_module("dsa_kernel.pii")
    show = importlib.import_module("dsa_kernel.show")
    return pii, show.aggregate_ok


class _KeyCollision(Exception):
    """Two keys of one mapping became the same key once flagged keys were replaced."""


def withhold_ename(ename: Any, evalue: str, traceback: list[str]) -> tuple[str, str, list[str]]:
    """``(ename, evalue, traceback)`` with a forged ename (not ``ENAME``) replaced by ``<ename withheld>`` everywhere."""
    ename = str(ename)
    if re.fullmatch(ENAME, ename):
        return ename, evalue, traceback
    if not ename:                               # an empty string cannot be replaced inside a text
        return ENAME_WITHHELD, evalue, traceback
    return ENAME_WITHHELD, evalue.replace(ename, ENAME_WITHHELD), [line.replace(ename, ENAME_WITHHELD) for line in traceback]


class Masking:
    def __init__(self, pii: Any, aggregate_ok: Any, limits: Mapping[str, int]) -> None:
        self.pii, self.aggregate_ok, self.limits = pii, aggregate_ok, dict(limits)

    def text(self, value: str) -> str:
        return self.runs([value])[0]

    def runs(self, parts: list[str]) -> list[str]:
        """Each part masked, from the spans of the parts joined: a value split between two parts is masked whole.

        A merged span becomes ``<TYPE>`` in the part it starts in; the part of it inside a later part is dropped.
        """
        value = "".join(parts)
        merged = self._merged(value)
        out, a = [], 0
        for part in parts:
            b, pos, pieces = a + len(part), a, []
            for start, end, kind in merged:
                if end <= a or start >= b:
                    continue
                if start >= a:
                    pieces += [value[pos:start], f"<{kind}>"]
                pos = min(end, b)
            out.append("".join([*pieces, value[pos:b]]))
            a = b
        return out

    def _merged(self, value: str) -> list[tuple[int, int, str]]:
        size, window = len(value), MASK_CHUNK_CHARS
        if size <= window:
            found = list(self.pii.spans(value))
        else:
            step = window - min(MASK_OVERLAP_CHARS, window // 2)
            found = []
            for lo in range(0, size, step):
                found += [(lo + s, lo + e, t) for s, e, t in self.pii.spans(value[lo:lo + window])]
                if lo + window >= size:
                    break
        merged: list[list] = []                 # overlapping spans become one, the first one's type
        for start, end, kind in sorted(found, key=lambda s: (s[0], -s[1])):
            if merged and start < merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end, kind])
        return [(s, e, k) for s, e, k in merged]

    def _scrub(self, value: Any) -> Any:
        if isinstance(value, str):
            found = self.pii.scan(value, sample_rows=1)
            return f"<{found[0]['entity_type']}>" if found else value
        if isinstance(value, dict):
            out = {self._scrub(key) if isinstance(key, str) else key: self._scrub(item) for key, item in value.items()}
            if len(out) != len(value):
                raise _KeyCollision
            return out
        if isinstance(value, list):
            return [self._scrub(item) for item in value]
        return value

    def aggregate(self, payload: Any) -> Any:
        if not isinstance(payload, dict) or not self.aggregate_ok(payload, self.limits):
            return {"withheld": "aggregate_shape"}
        try:
            return self._scrub(payload)
        except _KeyCollision:
            return {"withheld": "aggregate_shape"}

    def output(self, out: dict) -> dict:
        kind = out["output_type"]
        if kind == "stream":
            return {**out, "text": self.text(out["text"])}
        if kind == "error":
            return {**out, "ename": self.text(out["ename"]), "evalue": self.text(out["evalue"]),
                    "traceback": [self.text(line) for line in out["traceback"]]}
        data: dict[str, Any] = {}
        for key, value in out["data"].items():
            if key == "image/png":
                if is_png(value):
                    data[key] = value
            elif key == AGGREGATE_MIME:
                data[key] = self.aggregate(value)
            elif key.startswith("text/") and isinstance(value, str):
                data[key] = self.text(value)
        return {**out, "data": data, "metadata": {}}


def _bytes(text: str) -> bytes:
    return text.encode("utf-8", "surrogatepass")


def _cut(text: str, limit: int) -> str:
    raw = _bytes(text)
    return text if len(raw) <= limit else raw[:limit].decode("utf-8", "ignore")


def _size(out: dict) -> int:
    return len(json.dumps(out)) + 2             # ", " between items; ensure_ascii text is an upper bound of its UTF-8 size


def _open_append(path: Path) -> int:
    # never follow a link a cell planted, and never block on a FIFO it made
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    return os.open(path, flags, 0o644)


def _text_of(out: dict) -> str:
    kind = out["output_type"]
    if kind == "stream":
        return out["text"]
    if kind == "error":
        return "\n".join([f"{out['ename']}: {out['evalue']}", *out["traceback"]])
    lines = [v for k, v in out["data"].items() if k.startswith("text/") and isinstance(v, str)]
    if "image/png" in out["data"]:
        lines.append("[figure not kept: outputs over result_bytes]")
    return "\n".join(lines)


class OutputBuilder:
    def __init__(self, *, cell_id: str, out_dir: Path, output_bytes: int, image_bytes: int, result_bytes: int,
                 masking: tuple[Any, Any, Mapping[str, int]] | None = None) -> None:
        if result_bytes < MIN_RESULT_BYTES:
            raise ValueError(f"result_bytes must be at least {MIN_RESULT_BYTES}")
        self.cell_id, self.out_dir = cell_id, Path(out_dir)
        self.output_bytes, self.image_bytes, self.result_bytes = output_bytes, image_bytes, result_bytes
        self.masking = Masking(*masking) if masking else None
        self.txt_name = f"cell_{cell_id}.txt"
        self.outputs: list[dict] = []
        self._total = 2
        self._overflow = False
        self._pending: dict | None = None       # without masking: the stream run being collected (name, chunks, their length)
        self._queue: list[dict] = []            # with masking, in order: a stream run {name, chunks}, or a shaped output
        self._held: dict[str, int] = {}         # with masking: bytes held per stream name (at most MASK_HOLD_BYTES)
        self._dropped: set[str] = set()         # stream names whose text passed MASK_HOLD_BYTES
        self._queued = 0                        # JSON size of the shaped outputs held
        self._pngs = 0
        self._spills: list[str] = []
        self._marker = {"output_type": "stream", "name": "stdout",
                        "text": f"[outputs over result_bytes: the rest is in {self.txt_name}]"}
        self._reserve = _size(self._marker)

    # -- feeding ----------------------------------------------------------------------------------------------------------------

    def add(self, out: dict) -> None:
        if self.masking is not None:            # a stream is held until the cell ends: a value may be split around another output
            if out["output_type"] != "stream":
                self._arrive(out)
                return
            name, text = out["name"], out["text"]
            if name in self._dropped or not text:
                return
            new = not (self._queue and self._queue[-1].get("name") == name)
            cost = MASK_ITEM_BYTES + MASK_CHUNK_BYTES if new else MASK_CHUNK_BYTES
            room = MASK_HOLD_BYTES - self._held.get(name, 0) - cost
            if room <= 0 or len(_bytes(text)) > room:       # past the hold the rest is dropped (Revision 11)
                text = _cut(text, max(room, 0))
                self._dropped.add(name)
                if not text:
                    return
            self._held[name] = self._held.get(name, 0) + len(_bytes(text)) + cost
            if new:
                self._queue.append({"name": name, "chunks": [text]})
            else:
                self._queue[-1]["chunks"].append(text)
            return
        if out["output_type"] != "stream":
            self._flush()
            self._take(out)
            return
        if not out["text"]:
            return
        pending = self._pending
        if pending is None or pending["name"] != out["name"]:
            self._flush()
            pending = self._pending = {"name": out["name"], "chunks": [], "size": 0}
        pending["chunks"].append(out["text"])
        pending["size"] += len(out["text"]) + MASK_CHUNK_BYTES
        if pending["size"] >= STREAM_FLUSH_BYTES:
            self._flush()                       # bounded memory; a split value does not matter when nothing is masked

    def finish(self) -> list[dict]:
        self._flush()
        if self.masking is not None:
            runs = [item for item in self._queue if "chunks" in item]
            for name in {item["name"] for item in runs}:        # each stream name masked once, over all its runs (Revision 10)
                same = [item for item in runs if item["name"] == name]
                for item, text in zip(same, self.masking.runs(["".join(item["chunks"]) for item in same]), strict=True):
                    item["masked"] = text
                if name in self._dropped:       # the held text ended mid-stream: its last MASK_OVERLAP_CHARS are not trusted
                    left = MASK_OVERLAP_CHARS
                    for item in reversed(same):
                        keep = len(item["masked"]) - min(left, len(item["masked"]))
                        left -= len(item["masked"]) - keep
                        item["masked"] = item["masked"][:keep]
                    same[-1]["masked"] += self._note()
                    same[-1]["force"] = True    # the kept text is spilled even when it fits output_bytes
            queue, self._queue = self._queue, []
            for item in queue:
                if "chunks" in item:
                    self._take({"output_type": "stream", "name": item["name"], "text": item["masked"]}, masked=True,
                               force=item.get("force", False))
                else:
                    self._admit(item["shaped"], item["text"], item["spills"])
        if self._overflow:
            self.outputs.append(self._marker)
        return self.outputs

    def _flush(self) -> None:
        pending, self._pending = self._pending, None
        if pending is not None:
            self._take({"output_type": "stream", "name": pending["name"], "text": "".join(pending["chunks"])})

    # -- one output -------------------------------------------------------------------------------------------------------------

    def _spill(self, text: str) -> None:
        if not text:
            return
        fd = _open_append(self.out_dir / self.txt_name)
        with os.fdopen(fd, "ab") as handle:
            handle.write(text.encode("utf-8", "replace") + b"\n")

    def _take(self, out: dict, masked: bool = False, force: bool = False) -> None:
        if out["output_type"] == "error":
            ename, evalue, traceback = withhold_ename(out["ename"], str(out["evalue"]), [str(t) for t in out["traceback"]])
            out = {**out, "ename": ename, "evalue": evalue, "traceback": traceback}
        if self.masking is not None and not masked:
            out = self.masking.output(out)
        if self._overflow:
            self._spill(_text_of(out))
            return
        shaped = self._shape(out)
        if force and not self._spills:
            self._spills.append(out["text"])
        self._admit(shaped, _text_of(out), self._spills)

    def _admit(self, shaped: dict | None, text: str, spills: list[str]) -> None:
        """Append a shaped output while it fits (``None``: it cannot fit); else the rest goes to ``cell_<id>.txt``."""
        if not self._overflow:
            size = _size(shaped) if shaped is not None else 0
            if shaped is not None and self._total + size + self._reserve <= self.result_bytes:
                for part in spills:
                    self._spill(part)
                self.outputs.append(shaped)
                self._total += size
                return
            self._overflow = True
        self._spill(text)

    def _arrive(self, out: dict) -> None:
        """Masking: a display / execute_result / error is masked and shaped now; only its cut text parts are held."""
        if out["output_type"] == "error":
            ename, evalue, traceback = withhold_ename(out["ename"], str(out["evalue"]), [str(t) for t in out["traceback"]])
            lines = [_ANSI.sub("", line) for line in traceback]          # before masking: an escape cannot split a value
            out = {**out, "ename": ename, "evalue": evalue, "traceback": lines}
        out = self.masking.output(out)
        if self._queued > self.result_bytes:        # what is held already fills the result: this one cannot fit, spill it now
            self._spill(_text_of(out))
            return
        shaped = self._shape(out)
        for part in self._spills:                   # the full masked text of every cut part, written now and not held
            self._spill(part)
        self._queued += _size(shaped)
        self._queue.append({"shaped": shaped, "text": _text_of(self._uncut(out)), "spills": []})

    def _uncut(self, out: dict) -> dict:
        """``out`` without the text parts over ``output_bytes`` (already spilled whole by ``_arrive``)."""
        def fits(value: Any) -> bool:
            return len(_bytes(str(value))) <= self.output_bytes

        if out["output_type"] == "error":
            return {**out, "evalue": out["evalue"] if fits(out["evalue"]) else "",
                    "traceback": [t for t in out["traceback"] if fits(t)]}
        return {**out, "data": {k: v for k, v in out["data"].items()
                                if not (k.startswith("text/") and isinstance(v, str) and not fits(v))}}

    def _note(self) -> str:
        return f"\n[output cut to output_bytes: the full text is in {self.txt_name}]"

    def _cut_text(self, text: str) -> str:
        if len(_bytes(text)) <= self.output_bytes:
            return text
        self._spills.append(text)
        return _cut(text, self.output_bytes) + self._note()

    def _shape(self, out: dict) -> dict:
        self._spills = []                       # full texts to write if this output is accepted
        kind = out["output_type"]
        if kind == "stream":
            return {**out, "text": self._cut_text(out["text"])}
        if kind == "error":
            return {**out, "ename": _cut(out["ename"], self.output_bytes), "evalue": self._cut_text(out["evalue"]),
                    "traceback": [self._cut_text(line) for line in out["traceback"]]}
        data = dict(out["data"])
        for key, value in data.items():
            if key.startswith("text/") and isinstance(value, str):
                data[key] = self._cut_text(value)
        png = data.get("image/png")
        if isinstance(png, str) and len(png) * 3 // 4 > self.image_bytes:
            del data["image/png"]
            data["text/plain"] = self._write_png(png)
        return {**out, "data": data}

    def _write_png(self, encoded: str) -> str:
        self._pngs += 1
        name = f"cell_{self.cell_id}_{self._pngs}.png"
        try:
            raw = base64.b64decode(encoded, validate=False)
        except (binascii.Error, ValueError):
            return "[figure over image_bytes: not valid base64]"
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(self.out_dir / name, flags, 0o644), "wb") as handle:
            handle.write(raw)
        return f"[figure over image_bytes: written to {name}]"
