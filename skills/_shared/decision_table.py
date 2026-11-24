"""Reference evaluator for CSV decision tables (``docs/COOKBOOKS.md`` §4).

Pure Python, no third-party dependency. This module is the executable
specification: every skill pack's ``checks/test_*_tables.py`` runs its goldens
through it, and the compiler in ``ds_agents`` must produce identical
``MethodChoice`` records.

Table layout
------------
* ``rule_id``: the first column; unique, ``[a-z][a-z0-9_]*``; the last row is ``default``.
* condition columns: every other column that is not ``why_not``, ``source`` or
  ``notes`` and does not start with ``out.``. The column name is the input path
  (``profile.outcome.type``), looked up in a nested dict of inputs.
* output columns: ``out.<name>``. ``out.tie`` = ``true`` with ``out.options`` =
  ``{a,b,...}`` marks a tie row (the planner asks ``method.select`` or the owner).
* ``why_not`` and ``source``: required on every row (``-`` allowed on ``default``).

Cell grammar (condition cells), implemented by :func:`parse_cell`::

    *                     wildcard; the only cell that matches a MISSING input
    null | true | false   literals
    12 | -3.5 | inf       numbers (equality within 1e-9)
    ident                 string equality, case-sensitive ([A-Za-z_][A-Za-z0-9_./+-]*)
    {a,b,c} | !{a,b}      membership / non-membership
    [lo,hi] [lo,hi) (lo,hi] (lo,hi)   numeric ranges; inf and -inf allowed
    <x <=x >x >=x         numeric comparisons
    !=x                   not equal (number or identifier)

Matching: a row matches when every condition cell matches. The first matching
row wins; every later matching row is an alternative; the ``default`` row
(all wildcards, last) always matches, so a choice always exists. Cells are
never evaluated as code.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

WILDCARD = "*"
RESERVED = ("rule_id", "why_not", "source", "notes")
OUT_PREFIX = "out."
DEFAULT_RULE_ID = "default"

_NUM = r"-?(?:\d+\.\d*|\.\d+|\d+|inf)"
_IDENT = r"[A-Za-z_][A-Za-z0-9_./+\-]*"
RE_NUMBER = re.compile(rf"^{_NUM}$")
RE_IDENT = re.compile(rf"^{_IDENT}$")
RE_RULE_ID = re.compile(r"^[a-z][a-z0-9_]*$")
RE_SET = re.compile(r"^(!?)\{(.*)\}$", re.DOTALL)
RE_RANGE = re.compile(rf"^([\[(])\s*({_NUM})\s*,\s*({_NUM})\s*([\])])$")
RE_CMP = re.compile(rf"^(<=|>=|!=|<|>)\s*({_NUM}|{_IDENT})$")


class TableError(ValueError):
    """A table, a row or a cell that violates the specification."""


# --- literals and comparison ------------------------------------------------------------------

def literal(text: str) -> Any:
    """``null`` → None, ``true``/``false`` → bool, a number → float, an identifier → str."""
    s = text.strip()
    if s == "null":
        return None
    if s == "true":
        return True
    if s == "false":
        return False
    if RE_NUMBER.match(s):
        return float(s)
    if RE_IDENT.match(s):
        return s
    raise TableError(f"not a literal: {text!r}")


def is_number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and not (isinstance(x, float) and math.isnan(x))


def equal(a: Any, b: Any) -> bool:
    """Numbers compare within 1e-9; bools only with bools; everything else by ``==``."""
    if is_number(a) and is_number(b):
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


# --- cells ------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Cond:
    kind: str                       # any | eq | in | notin | range | cmp
    text: str
    value: Any = None               # eq: literal; in/notin: tuple of literals; cmp: literal
    op: str = ""                    # cmp: < <= > >= !=
    lo: float = 0.0
    hi: float = 0.0
    lo_inc: bool = True
    hi_inc: bool = True

    def matches(self, present: bool, x: Any) -> bool:
        if self.kind == "any":
            return True
        if not present:
            return False
        if self.kind == "eq":
            return equal(x, self.value)
        if self.kind == "in":
            return any(equal(x, v) for v in self.value)
        if self.kind == "notin":
            return not any(equal(x, v) for v in self.value)
        if self.kind == "range":
            if not is_number(x):
                return False
            xf = float(x)
            lo_ok = xf >= self.lo if self.lo_inc else xf > self.lo
            hi_ok = xf <= self.hi if self.hi_inc else xf < self.hi
            return lo_ok and hi_ok
        if self.kind == "cmp":
            if self.op == "!=":
                return not equal(x, self.value)
            if not is_number(x) or not is_number(self.value):
                return False
            xf, v = float(x), float(self.value)
            return {"<": xf < v, "<=": xf <= v, ">": xf > v, ">=": xf >= v}[self.op]
        raise TableError(f"unknown condition kind {self.kind!r}")


def parse_cell(text: str) -> Cond:
    """Parse one condition cell. An empty cell is an error: write ``*`` to mean any."""
    s = (text or "").strip()
    if s == "":
        raise TableError("empty condition cell (write * for a wildcard)")
    if s == WILDCARD:
        return Cond("any", WILDCARD)
    m = RE_SET.match(s)
    if m:
        items = tuple(literal(t) for t in m.group(2).split(",") if t.strip())
        if not items:
            raise TableError(f"empty set: {text!r}")
        return Cond("notin" if m.group(1) else "in", s, value=items)
    m = RE_RANGE.match(s)
    if m:
        lo, hi = float(m.group(2)), float(m.group(3))
        if lo > hi:
            raise TableError(f"range lower bound above upper bound: {text!r}")
        return Cond("range", s, lo=lo, hi=hi, lo_inc=m.group(1) == "[", hi_inc=m.group(4) == "]")
    m = RE_CMP.match(s)
    if m:
        return Cond("cmp", s, value=literal(m.group(2)), op=m.group(1))
    return Cond("eq", s, value=literal(s))


def get_path(inputs: Any, path: str) -> tuple[bool, Any]:
    """Walk ``a.b.c`` through nested dicts: ``(present, value)``."""
    node = inputs
    for part in path.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return False, None
    return True, node


# --- tables -----------------------------------------------------------------------------------

@dataclass
class Row:
    index: int                      # 1-based data row number (header is row 0)
    rule_id: str
    conds: dict[str, Cond]
    outs: dict[str, str]            # keys without the ``out.`` prefix, raw cell text
    why_not: str
    source: str
    notes: str = ""

    @property
    def is_wildcard(self) -> bool:
        return all(c.kind == "any" for c in self.conds.values())


@dataclass
class DecisionTable:
    name: str
    digest: str
    header: list[str]
    cond_columns: list[str]
    out_columns: list[str]
    rows: list[Row] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    # -- loading ---------------------------------------------------------------------------
    @classmethod
    def load(cls, path: str | Path) -> DecisionTable:
        p = Path(path)
        raw = p.read_bytes()
        return cls.from_text(raw.decode("utf-8-sig"), name=p.name, digest=hashlib.sha256(raw).hexdigest())

    @classmethod
    def from_text(cls, text: str, *, name: str = "table.csv", digest: str | None = None) -> DecisionTable:
        digest = digest or hashlib.sha256(text.encode("utf-8")).hexdigest()
        records = list(csv.reader(io.StringIO(text)))
        records = [r for r in records if any(cell.strip() for cell in r)]       # drop blank lines
        if not records:
            raise TableError(f"{name}: empty table")
        header = [h.strip() for h in records[0]]
        cond_columns = [h for h in header if h not in RESERVED and not h.startswith(OUT_PREFIX)]
        out_columns = [h for h in header if h.startswith(OUT_PREFIX)]
        table = cls(name=name, digest=digest, header=header, cond_columns=cond_columns, out_columns=out_columns)
        errors: list[str] = []
        if not header or header[0] != "rule_id":
            errors.append("the first column must be rule_id")
        for required in ("why_not", "source"):
            if required not in header:
                errors.append(f"missing required column {required}")
        if not cond_columns:
            errors.append("no condition column (a column named by an input path)")
        if not out_columns:
            errors.append("no output column (out.<name>)")
        for col in cond_columns:
            if "." not in col or not all(RE_IDENT.match(part) for part in col.split(".")):
                errors.append(f"condition column {col!r} is not a dotted input path")
        for i, rec in enumerate(records[1:], start=1):
            if len(rec) != len(header):
                errors.append(f"row {i}: {len(rec)} cells, header has {len(header)}")
                continue
            cells = dict(zip(header, (c.strip() for c in rec), strict=True))
            conds: dict[str, Cond] = {}
            for col in cond_columns:
                try:
                    conds[col] = parse_cell(cells[col])
                except TableError as e:
                    errors.append(f"row {i} ({cells.get('rule_id', '?')}), column {col}: {e}")
            outs = {col[len(OUT_PREFIX):]: cells[col] for col in out_columns}
            table.rows.append(Row(index=i, rule_id=cells.get("rule_id", ""), conds=conds, outs=outs,
                                  why_not=cells.get("why_not", ""), source=cells.get("source", ""),
                                  notes=cells.get("notes", "")))
        table.errors = errors + table._row_errors()
        return table

    def _row_errors(self) -> list[str]:
        errors: list[str] = []
        seen: set[str] = set()
        for row in self.rows:
            if not RE_RULE_ID.match(row.rule_id):
                errors.append(f"row {row.index}: invalid rule_id {row.rule_id!r}")
            if row.rule_id in seen:
                errors.append(f"row {row.index}: duplicate rule_id {row.rule_id!r}")
            seen.add(row.rule_id)
            if not row.why_not.strip():
                errors.append(f"row {row.index} ({row.rule_id}): why_not is empty")
            if not row.source.strip():
                errors.append(f"row {row.index} ({row.rule_id}): source is empty")
            tie = row.outs.get("tie", "false").strip().lower() == "true"
            if tie:
                try:
                    opts = parse_cell(row.outs.get("options", "*"))
                except TableError as e:
                    opts = None
                    errors.append(f"row {row.index} ({row.rule_id}): out.options: {e}")
                if opts is not None and (opts.kind != "in" or len(opts.value) < 2):
                    errors.append(f"row {row.index} ({row.rule_id}): a tie row needs out.options = {{a,b,...}}")
            if row.is_wildcard and row.rule_id != DEFAULT_RULE_ID:
                errors.append(f"row {row.index} ({row.rule_id}): all wildcards but not the default row "
                              f"(every later row is unreachable)")
        if not self.rows:
            errors.append("no data rows")
        else:
            last = self.rows[-1]
            if last.rule_id != DEFAULT_RULE_ID:
                errors.append(f"the last row must be rule_id=default (got {last.rule_id!r})")
            elif not last.is_wildcard:
                errors.append("the default row must be all wildcards")
        return errors

    def validate(self) -> list[str]:
        """The specification violations of this table (an empty list = valid)."""
        return list(self.errors)

    # -- evaluation ------------------------------------------------------------------------
    def matching_rows(self, inputs: dict) -> list[Row]:
        return [row for row in self.rows
                if all(cond.matches(*get_path(inputs, col)) for col, cond in row.conds.items())]

    def evaluate(self, inputs: dict) -> dict:
        """The ``MethodChoice`` record for ``inputs`` (a nested dict)."""
        if self.errors:
            raise TableError(f"{self.name}: invalid table: " + "; ".join(self.errors))
        matches = self.matching_rows(inputs)
        if not matches:                                       # cannot happen with a valid default row
            raise TableError(f"{self.name}: no row matched, default row missing")
        winner = matches[0]
        selected = dict(winner.outs)
        tie = selected.get("tie", "false").strip().lower() == "true"
        options: list[str] = []
        if tie:
            opts = parse_cell(selected.get("options", "*"))
            options = [str(v) for v in (opts.value or ())]
        missing = [col for col in self.cond_columns if not get_path(inputs, col)[0]]
        return {
            "table": self.name,
            "digest": self.digest,
            "rule_id": winner.rule_id,
            "selected": selected,
            "alternatives": [{"rule_id": r.rule_id, **r.outs} for r in matches[1:]],
            "rule_or_rationale": f"table:{self.name}@{self.digest[:12]}#{winner.rule_id}",
            "why_not": winner.why_not,
            "source": winner.source,
            "tie": tie,
            "options": options,
            "missing_inputs": missing,
        }


# --- goldens ----------------------------------------------------------------------------------

def run_goldens(table_path: str | Path, golden_path: str | Path) -> list[str]:
    """Run a ``<table>.golden.json`` file: ``{"table": "<file>", "cases": [{"name", "given",
    "expect": {"rule_id": ..., "out.<name>": ..., "tie": ..., "options": [...]}}]}``.
    Returns the failures (an empty list = all cases pass)."""
    table = DecisionTable.load(table_path)
    failures = [f"table invalid: {e}" for e in table.validate()]
    if failures:
        return failures
    spec = json.loads(Path(golden_path).read_text(encoding="utf-8"))
    if spec.get("table") != Path(table_path).name:
        failures.append(f"golden file names table {spec.get('table')!r}, not {Path(table_path).name!r}")
    for case in spec.get("cases", []):
        name = case.get("name", "?")
        result = table.evaluate(case["given"])
        for key, expected in case.get("expect", {}).items():
            if key == "rule_id":
                actual: Any = result["rule_id"]
            elif key == "tie":
                actual = result["tie"]
            elif key == "options":
                actual = sorted(result["options"])
                expected = sorted(expected)
            elif key == "missing_inputs":
                actual = sorted(result["missing_inputs"])
                expected = sorted(expected)
            elif key == "default_option":    # the first of out.options on a tie, else null (mirrors plan/tables.py; M5a 9.3)
                actual = next(iter(result["options"]), None) if result["tie"] else None
            elif key.startswith(OUT_PREFIX):
                actual = result["selected"].get(key[len(OUT_PREFIX):])
            else:
                failures.append(f"{name}: unknown expectation key {key!r}")
                continue
            if actual != expected:
                failures.append(f"{name}: {key} = {actual!r}, expected {expected!r} (rule {result['rule_id']})")
    return failures
