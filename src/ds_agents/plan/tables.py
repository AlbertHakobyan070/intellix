"""Decision tables (docs/contracts/M3a.md section 2.7; M3a-D3): a port of skills/_shared/decision_table.py, the executable
specification of COOKBOOKS section 4.

Contract:
- The layout rules, the cell grammar, first-match semantics, alternatives, tie and options handling, the record fields and the
  golden runner are the reference's, wording of the messages included. Three things differ: the digest is the sha256 of the
  normalised bytes (content.normalise_text), not of the raw bytes, so on a CRLF checkout `digest` and `rule_or_rationale` differ
  from the reference's; a byte order mark is L001; and an error is a `ContentIssue` (L010 layout, L011 cell syntax) at the file
  line where the CSV record starts, the header being line 1. A table issue has a line and no column.
- `parse_table` collects every issue before it raises `ContentError`. A CSV text that cannot be split into records at all is one
  L010 at the record that failed. Blank lines are skipped and still counted, and a quoted cell may span lines.
- `DecisionTable` holds the raw (stripped) cells by column name and the condition and output columns; cells are parsed again at
  every `evaluate_table`, which is cheap for tables of this size. Cells are never evaluated as code.
- `evaluate_table` returns the reference's record: `{table, digest, rule_id, selected, alternatives, rule_or_rationale, why_not,
  source, tie, options, missing_inputs}` with `rule_or_rationale = table:<key>@<digest[:12]>#<rule_id>`.
- `run_goldens` returns the failure messages of a `<table>.golden.json` as the reference words them; `()` means all pass. M5-3
  adds the key `expect.default_option`: `options[0]` on a tie, else None, compared as it is (M5a Revision 16, M5-3 ruling 18).
- M5a 9.1 (M5-3; Revision 16 rulings 4 and 18): `resolved` builds every resolved `MethodChoice` (a tie record, an option and
  a rationale of its `decided_by`'s form; only the one `selected` key valued `tie` moves, to the option), and
  `next_alternative` gives the replanner the selected row's own `out.fallback`, never a more general row.

`load_table` reads one file; everything else is pure."""
from __future__ import annotations

import csv
import io
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .content import ContentError, ContentIssue, new_issue, normalise_text, sha256_hex
from .cookbooks import TABLE_PATH, refuse_links, relative_path
from .ir import GATE_ID, Frozen, Json, MethodChoice

__all__ = ["Cell", "DecisionTable", "TableError", "evaluate_table", "load_table", "next_alternative", "parse_cell", "parse_table",
           "resolved", "run_goldens"]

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
_RATIONALE = {                          # M5a 9.3's own forms (Revision 16, M5-3 ruling 4): a call_key, or a gate id
    "llm": re.compile(r"llm:method\.select@[0-9a-f]{64}"),
    "owner": re.compile(f"owner:{GATE_ID[1:-1]}"),
    "timeout_default": re.compile(f"timeout_default:{GATE_ID[1:-1]}"),
}


class TableError(ValueError):
    """A cell, a row or a table that violates the specification (the reference's exception, with its messages)."""


# --- literals and comparison ----------------------------------------------------------------------------------------------------


def _literal(text: str) -> Any:
    """`null` is None, `true` and `false` are bools, a number is a float, an identifier is a str."""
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


def _is_number(x: Any) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool) and not (isinstance(x, float) and math.isnan(x))


def _equal(a: Any, b: Any) -> bool:
    """Numbers compare within 1e-9; bools only with bools; everything else by `==`."""
    if _is_number(a) and _is_number(b):
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


# --- cells ----------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Cell:
    """One parsed condition cell. `kind` is any, eq, in, notin, range or cmp."""

    kind: str
    text: str
    value: Any = None               # eq: a literal; in and notin: a tuple of literals; cmp: a literal
    op: str = ""                    # cmp: < <= > >= !=
    lo: float = 0.0
    hi: float = 0.0
    lo_inc: bool = True
    hi_inc: bool = True

    def matches(self, present: bool, x: Any) -> bool:
        """Only a wildcard matches an input that is missing; a null input is present."""
        if self.kind == "any":
            return True
        if not present:
            return False
        if self.kind == "eq":
            return _equal(x, self.value)
        if self.kind == "in":
            return any(_equal(x, v) for v in self.value)
        if self.kind == "notin":
            return not any(_equal(x, v) for v in self.value)
        if self.kind == "range":
            if not _is_number(x):
                return False
            xf = float(x)
            lo_ok = xf >= self.lo if self.lo_inc else xf > self.lo
            hi_ok = xf <= self.hi if self.hi_inc else xf < self.hi
            return lo_ok and hi_ok
        if self.kind == "cmp":
            if self.op == "!=":
                return not _equal(x, self.value)
            if not _is_number(x) or not _is_number(self.value):
                return False
            xf, v = float(x), float(self.value)
            return {"<": xf < v, "<=": xf <= v, ">": xf > v, ">=": xf >= v}[self.op]
        raise TableError(f"unknown condition kind {self.kind!r}")


def parse_cell(text: str) -> Cell:
    """Parse one condition cell. An empty cell is an error: write `*` to mean any."""
    s = (text or "").strip()
    if s == "":
        raise TableError("empty condition cell (write * for a wildcard)")
    if s == WILDCARD:
        return Cell("any", WILDCARD)
    m = RE_SET.match(s)
    if m:
        items = tuple(_literal(t) for t in m.group(2).split(",") if t.strip())
        if not items:
            raise TableError(f"empty set: {text!r}")
        return Cell("notin" if m.group(1) else "in", s, value=items)
    m = RE_RANGE.match(s)
    if m:
        lo, hi = float(m.group(2)), float(m.group(3))
        if lo > hi:
            raise TableError(f"range lower bound above upper bound: {text!r}")
        return Cell("range", s, lo=lo, hi=hi, lo_inc=m.group(1) == "[", hi_inc=m.group(4) == "]")
    m = RE_CMP.match(s)
    if m:
        return Cell("cmp", s, value=_literal(m.group(2)), op=m.group(1))
    return Cell("eq", s, value=_literal(s))


def _get_path(inputs: Any, path: str) -> tuple[bool, Any]:
    """Walk `a.b.c` through nested mappings: `(present, value)`."""
    node = inputs
    for part in path.split("."):
        if isinstance(node, Mapping) and part in node:
            node = node[part]
        else:
            return False, None
    return True, node


def _tie(outs: Mapping[str, str]) -> bool:
    return outs.get("tie", "false").strip().lower() == "true"


# --- the table ------------------------------------------------------------------------------------------------------------------


class DecisionTable(Frozen):
    key: str                           # the file basename, "test_selector.csv"
    pack: str
    path: str                          # "skills/<pack>/tables/<file>.csv"
    digest: str                        # sha256 of the normalised bytes
    conditions: tuple[str, ...]        # condition columns (input paths), header order
    outputs: tuple[str, ...]           # output names without "out.", header order
    rows: tuple[dict[str, str], ...]   # raw cells by column name, file order


@dataclass
class _Row:
    number: int                        # 1-based data row number among the records (the header is row 0)
    line: int                          # the file line where the record starts
    cells: dict[str, str]
    conds: dict[str, Cell]             # the condition cells that parsed

    @property
    def rule_id(self) -> str:
        return self.cells.get("rule_id", "")

    @property
    def is_wildcard(self) -> bool:
        return all(c.kind == "any" for c in self.conds.values())


def _records(text: str, path: str) -> list[tuple[int, list[str]]]:
    """The non-blank CSV records with the file line where each starts. A CSV error is one L010 at the record that failed."""
    reader = csv.reader(io.StringIO(text))
    records: list[tuple[int, list[str]]] = []
    end = 0
    while True:
        try:
            record = next(reader)
        except StopIteration:
            return records
        except csv.Error as error:
            raise ContentError([new_issue("L010", path, f"not valid CSV: {error}", end + 1)]) from None
        start, end = end + 1, reader.line_num
        if any(cell.strip() for cell in record):
            records.append((start, record))


def parse_table(text: str, *, pack: str, path: str, digest: str) -> DecisionTable:
    """Raises `ContentError` with every L010 and L011 issue found. `path` is `skills/<pack>/tables/<file>.csv`."""
    key = path.rsplit("/", 1)[-1]
    records = _records(text, path)
    if not records:
        raise ContentError([new_issue("L010", path, f"{key}: empty table", 1)])
    header_line, raw_header = records[0]
    header = [h.strip() for h in raw_header]
    conditions = [h for h in header if h not in RESERVED and not h.startswith(OUT_PREFIX)]
    outputs = [h for h in header if h.startswith(OUT_PREFIX)]
    found: list[ContentIssue] = []

    def add(code: str, line: int, message: str) -> None:
        found.append(new_issue(code, path, message, line))

    if header[0] != "rule_id":
        add("L010", header_line, "the first column must be rule_id")
    for required in ("why_not", "source"):
        if required not in header:
            add("L010", header_line, f"missing required column {required}")
    if not conditions:
        add("L010", header_line, "no condition column (a column named by an input path)")
    if not outputs:
        add("L010", header_line, "no output column (out.<name>)")
    for column in conditions:
        if "." not in column or not all(RE_IDENT.match(part) for part in column.split(".")):
            add("L010", header_line, f"condition column {column!r} is not a dotted input path")

    rows: list[_Row] = []
    for number, (line, record) in enumerate(records[1:], start=1):
        if len(record) != len(header):
            add("L010", line, f"row {number}: {len(record)} cells, header has {len(header)}")
            continue
        cells = dict(zip(header, (c.strip() for c in record), strict=True))
        conds: dict[str, Cell] = {}
        for column in conditions:
            try:
                conds[column] = parse_cell(cells[column])
            except TableError as error:
                add("L011", line, f"row {number} ({cells.get('rule_id', '?')}), column {column}: {error}")
        rows.append(_Row(number, line, cells, conds))

    seen: set[str] = set()
    for row in rows:
        label = f"row {row.number} ({row.rule_id})"
        if not RE_RULE_ID.match(row.rule_id):
            add("L010", row.line, f"row {row.number}: invalid rule_id {row.rule_id!r}")
        if row.rule_id in seen:
            add("L010", row.line, f"row {row.number}: duplicate rule_id {row.rule_id!r}")
        seen.add(row.rule_id)
        if not row.cells.get("why_not", "").strip():
            add("L010", row.line, f"{label}: why_not is empty")
        if not row.cells.get("source", "").strip():
            add("L010", row.line, f"{label}: source is empty")
        outs = {column[len(OUT_PREFIX):]: row.cells[column] for column in outputs}
        if _tie(outs):
            try:
                options = parse_cell(outs.get("options", "*"))
            except TableError as error:
                options = None
                add("L011", row.line, f"{label}: out.options: {error}")
            if options is not None and (options.kind != "in" or len(options.value) < 2):
                add("L010", row.line, f"{label}: a tie row needs out.options = {{a,b,...}}")
        if row.is_wildcard and row.rule_id != DEFAULT_RULE_ID:
            add("L010", row.line, f"{label}: all wildcards but not the default row (every later row is unreachable)")
    if not rows:
        add("L010", header_line, "no data rows")
    else:
        last = rows[-1]
        if last.rule_id != DEFAULT_RULE_ID:
            add("L010", last.line, f"the last row must be rule_id=default (got {last.rule_id!r})")
        elif not last.is_wildcard:
            add("L010", last.line, "the default row must be all wildcards")
    if found:
        raise ContentError(found)
    return DecisionTable(
        key=key, pack=pack, path=path, digest=digest, conditions=tuple(conditions),
        outputs=tuple(column[len(OUT_PREFIX):] for column in outputs), rows=tuple(row.cells for row in rows),
    )


def load_table(path: Path, *, root: Path, pack: str) -> DecisionTable:
    """Read `root/skills/<pack>/tables/<file>.csv`: L005 for any other path or a symbolic link, L001 for a BOM, a lone CR,
    invalid UTF-8 or text that is not NFC. A missing file is an `OSError`."""
    rel = relative_path(path, root)
    shape = re.fullmatch(TABLE_PATH, rel)
    if shape is None or shape.group(1) != pack:
        raise ContentError([new_issue("L005", rel, f"a decision table of pack {pack} lives at skills/{pack}/tables/<file>.csv")])
    refuse_links(root, rel)
    text = normalise_text(path.read_bytes(), path=rel, require_nfc=True)
    return parse_table(text, pack=pack, path=rel, digest=sha256_hex(text.encode("utf-8")))


# --- evaluation -----------------------------------------------------------------------------------------------------------------


def evaluate_table(table: DecisionTable, inputs: Mapping[str, Json]) -> dict[str, Json]:
    """The MethodChoice record for `inputs` (nested mappings). Every cell is parsed first, so a bad cell of a hand-built table
    raises `TableError` whatever the inputs; no matching row raises it too (a parsed table always has its default row)."""
    parsed = [({column: parse_cell(row[column]) for column in table.conditions}, row) for row in table.rows]
    matched = [row for cells, row in parsed if all(cell.matches(*_get_path(inputs, column)) for column, cell in cells.items())]
    if not matched:
        raise TableError(f"{table.key}: no row matched, default row missing")

    def outs(row: Mapping[str, str]) -> dict[str, str]:
        return {name: row[f"{OUT_PREFIX}{name}"] for name in table.outputs}

    winner = matched[0]
    selected = outs(winner)
    tie = _tie(selected)
    options: list[str] = []
    if tie:
        options = [str(v) for v in (parse_cell(selected.get("options", "*")).value or ())]
    rule_id = winner.get("rule_id", "")
    return {
        "table": table.key,
        "digest": table.digest,
        "rule_id": rule_id,
        "selected": selected,
        "alternatives": [{"rule_id": row.get("rule_id", ""), **outs(row)} for row in matched[1:]],
        "rule_or_rationale": f"table:{table.key}@{table.digest[:12]}#{rule_id}",
        "why_not": winner.get("why_not", ""),
        "source": winner.get("source", ""),
        "tie": tie,
        "options": options,
        "missing_inputs": [column for column in table.conditions if not _get_path(inputs, column)[0]],
    }


# --- method choices (M5a 9.1, M5-3) ---------------------------------------------------------------------------------------------


def resolved(record: MethodChoice, *, chosen: str, decided_by: Literal["llm", "owner", "timeout_default"],
             rationale: str) -> MethodChoice:
    """`record`, a tie, resolved to `chosen` (M5a 9.1; Revision 16, M5-3 ruling 4). `ValueError`, whose message holds no value,
    unless `rationale` fullmatches the form of `decided_by` (`llm:method.select@<call_key>`, `owner:<gate id>` or
    `timeout_default:<gate id>`), `record.tie` holds, `chosen` is one of `record.options` and exactly one key of
    `record.selected` holds `tie`. The result, validated, differs from `record` only in `chosen`, `decided_by`,
    `rule_or_rationale` and that key, which holds `chosen`: every `$steps.<s>.<output>.selected.<k>` reference then reads the
    chosen method. It never takes `selected` from the chosen option's row, which this data did not match."""
    form = _RATIONALE.get(decided_by)
    if form is None or not isinstance(rationale, str) or form.fullmatch(rationale) is None:
        raise ValueError("resolved: the rationale does not have the form of its decided_by")
    if not record.tie or chosen not in record.options:
        raise ValueError("resolved: the record is no tie, or the choice is not one of its options")
    keys = [key for key, value in record.selected.items() if value == "tie"]
    if len(keys) != 1:
        raise ValueError(f"resolved: {len(keys)} keys of selected hold tie, not one")
    return MethodChoice.model_validate({**record.model_dump(mode="json"), "selected": {**record.selected, keys[0]: chosen},
                                        "chosen": chosen, "decided_by": decided_by, "rule_or_rationale": rationale})


def next_alternative(record: MethodChoice) -> dict[str, str] | None:
    """For the replanner (M5a 9.1, Revision 3; Revision 16, M5-3 ruling 18): the selected row's own `out.fallback` as `test`,
    with `rule_id` kept so `schema.method_choice_within_options` still finds the row; None when the row has no fallback, or
    `*` or `none` (`replan_failed`). Never a more general row, whose test the selected row's own `why_not` may reject."""
    fallback = record.selected.get("fallback")
    if fallback is None or fallback in (WILDCARD, "none"):
        return None
    return {**record.selected, "rule_id": record.rule_id, "test": fallback}


def run_goldens(table: DecisionTable, golden: Json) -> tuple[str, ...]:
    """Run a parsed `<table>.golden.json`: `{"table": "<file>", "cases": [{"name", "given", "expect": {"rule_id": ...,
    "out.<name>": ..., "tie": ..., "options": [...], "missing_inputs": [...], "default_option": ...}}]}`. Returns the failures;
    `()` means all pass. `default_option` is `options[0]` on a tie, else None, compared unsorted (M5-3 ruling 18)."""
    failures: list[str] = []
    if golden.get("table") != table.key:
        failures.append(f"golden file names table {golden.get('table')!r}, not {table.key!r}")
    for case in golden.get("cases", []):
        name = case.get("name", "?")
        if "given" not in case:
            failures.append(f"{name}: the case has no `given`")
            continue
        result = evaluate_table(table, case["given"])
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
            elif key == "default_option":   # the table's documented default, first in out.options (M5a 9.3)
                actual = next(iter(result["options"]), None) if result["tie"] else None
            elif key.startswith(OUT_PREFIX):
                actual = result["selected"].get(key[len(OUT_PREFIX):])
            else:
                failures.append(f"{name}: unknown expectation key {key!r}")
                continue
            if actual != expected:
                failures.append(f"{name}: {key} = {actual!r}, expected {expected!r} (rule {result['rule_id']})")
    return tuple(failures)
