"""The data card: a table's numbers and flags from its `DataProfile`, by fixed rules (docs/contracts/M7.md section 32.8;
docs/contracts/M4b.md Revision 30 item 2; ADR-0018 2.2, 2.3; UX-5).

Contract:
- Pure: no I/O, no clock, no randomness. It imports `services.profiler`'s models, `plan.ir`'s `Frozen` base and the standard
  library only. The chat card, the api's `TablePreview.flags` and the console all read this one function, so they never
  disagree; every number is a profile field or a count over its columns.
- `data_card(profile)` validates a mapping as `DataProfile` (a `ValidationError`, a `ValueError`, otherwise) and returns a
  `DataCard`: per column its `Bucket`, `gaps_pct` and every `FlagName` as `"true"`, `"false"` or `"not_computed"` by M4b
  Revision 30's table (a flag whose source is None is `not_computed`: `n_unique` None, a `long` or `wide` profile with no
  `time_index` or `groups`); the per-bucket and per-flag counts (every key present, in `Bucket` and `FlagName` order); the worst
  gap; the flags not computed on at least one column.
- `gaps_pct` is `(200 * n_null + n_rows) // (2 * n_rows)` (half up, integers only), None when `n_rows == 0`. `mostly_missing`
  is `2 * n_null >= n_rows`, a display convention, not inference. `MANY_LEVELS` equals `dsa_kernel.profile`'s
  `HIGH_CARDINALITY_LEVELS` (a parity test).
- `chat_text(card, file_name=)` is one line of parts joined by " · ", counts only, never a value or a column name (M4b
  Revision 30 item 2). `withheld_text(file_name)` is the `local_only` line.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, get_args

from ds_agents.plan.ir import Frozen
from ds_agents.services.profiler import ColumnProfile, DataProfile

__all__ = ["MANY_LEVELS", "Bucket", "ColumnFlags", "DataCard", "FlagName", "FlagState", "chat_text", "data_card", "withheld_text"]

FlagName = Literal["personal_data", "all_missing", "mostly_missing", "gaps", "constant", "one_value_with_gaps",
                   "all_distinct", "many_levels", "time_column", "repeated_entities"]       # in this order everywhere
FlagState = Literal["true", "false", "not_computed"]
Bucket = Literal["dates", "numbers", "text", "yes_no", "other"]                            # in this order everywhere
MANY_LEVELS = 50                     # == dsa_kernel.profile.HIGH_CARDINALITY_LEVELS (profile.py:51), a parity test

_FLAGS: tuple[str, ...] = get_args(FlagName)
_BUCKETS: tuple[str, ...] = get_args(Bucket)
_BUCKET_OF = {"int": "numbers", "float": "numbers", "decimal": "numbers", "date": "dates", "time": "dates", "timestamp": "dates",
              "duration": "dates", "string": "text", "dictionary": "text", "bool": "yes_no", "binary": "other", "null": "other",
              "other": "other"}
_BUCKET_WORDS = {"dates": ("date", "dates"), "numbers": ("number", "numbers"), "text": ("text", "text"),
                 "yes_no": ("yes/no", "yes/no"), "other": ("other", "other")}
# the flags the chat line names, with (one column, k columns) words
_CHAT_FLAGS = {"personal_data": ("1 column looks like personal data (masked)", "{k} columns look like personal data (masked)"),
               "all_missing": ("1 column empty", "{k} columns empty"),
               "constant": ("1 column one value only", "{k} columns one value only"),
               "all_distinct": ("1 column every value is different (may be an ID)",
                                "{k} columns every value is different (may be an ID)"),
               "time_column": ("1 column time column", "{k} columns time column")}


class ColumnFlags(Frozen):
    name: str                        # as the profile given names it (an alias under redacted)
    bucket: Bucket
    gaps_pct: int | None             # 100 * n_null / n_rows rounded half up; None when n_rows == 0
    flags: dict[FlagName, FlagState] # every FlagName, by M4b Revision 30's table


class DataCard(Frozen):
    n_rows: int
    n_columns: int
    buckets: dict[Bucket, int]       # every Bucket
    columns: tuple[ColumnFlags, ...] # profile order
    counts: dict[FlagName, int]      # columns whose flag is "true", every FlagName
    worst_gap_pct: int | None        # max gaps_pct over columns with n_null > 0; None when none or n_rows == 0
    not_computed: tuple[FlagName, ...]   # flags "not_computed" on at least one column, FlagName order


def _state(value: bool | None) -> str:
    return "not_computed" if value is None else "true" if value else "false"


def _column(p: DataProfile, c: ColumnProfile) -> ColumnFlags:
    unique = c.n_unique
    time = None if p.time_index is None else p.time_index.column == c.name
    groups = None if p.groups is None else p.groups.column == c.name
    rules: dict[str, bool | None] = {
        "personal_data": bool(c.pii), "all_missing": c.n_non_null == 0,
        "mostly_missing": p.n_rows > 0 and 2 * c.n_null >= p.n_rows, "gaps": c.n_null > 0,
        "constant": None if unique is None else unique == 1 and c.n_null == 0,
        "one_value_with_gaps": None if unique is None else unique == 1 and c.n_null > 0,
        "all_distinct": None if unique is None else c.role == "id",
        "many_levels": None if unique is None else c.role == "categorical" and unique > MANY_LEVELS,
        "time_column": time, "repeated_entities": groups}
    pct = None if p.n_rows == 0 else (200 * c.n_null + p.n_rows) // (2 * p.n_rows)
    return ColumnFlags(name=c.name, bucket=_BUCKET_OF[c.dtype], gaps_pct=pct, flags={f: _state(rules[f]) for f in _FLAGS})


def data_card(profile: DataProfile | Mapping[str, Any]) -> DataCard:
    """The card of `profile` (module docstring); a mapping is validated as `DataProfile` first."""
    p = profile if isinstance(profile, DataProfile) else DataProfile.model_validate(profile)
    columns = tuple(_column(p, c) for c in p.columns)
    gaps = [f.gaps_pct for f, c in zip(columns, p.columns, strict=True) if c.n_null > 0 and f.gaps_pct is not None]
    return DataCard(n_rows=p.n_rows, n_columns=len(columns), buckets={b: sum(c.bucket == b for c in columns) for b in _BUCKETS},
                    columns=columns, counts={f: sum(c.flags[f] == "true" for c in columns) for f in _FLAGS},
                    worst_gap_pct=max(gaps, default=None),
                    not_computed=tuple(f for f in _FLAGS if any(c.flags[f] == "not_computed" for c in columns)))


def _pct(card: DataCard) -> str:
    worst = card.worst_gap_pct
    if worst == 0:
        return "<1"
    if worst == 100 and not any(c.gaps_pct == 100 and c.flags["all_missing"] == "true" for c in card.columns):
        return ">99"
    return str(worst)


def chat_text(card: DataCard, *, file_name: str) -> str:
    """M4b Revision 30 item 2's line: counts only, never a value or a column name."""
    parts = [file_name, f"{card.n_rows:,} rows × {card.n_columns} columns"]
    kinds = [f"{k} {_BUCKET_WORDS[b][k != 1]}" for b in _BUCKETS if (k := card.buckets[b])]
    if kinds:
        parts.append(", ".join(kinds))
    k = card.counts["gaps"]
    if card.n_rows == 0:
        parts.append("No rows")
    elif k:
        parts.append(f"{k} {'column has' if k == 1 else 'columns have'} gaps (worst {_pct(card)} %)")
    else:
        parts.append("no gaps")
    for flag, (one, many) in _CHAT_FLAGS.items():
        if k := card.counts[flag]:
            parts.append(one if k == 1 else many.format(k=k))
    if card.not_computed:
        parts.append("some checks not run for this file")
    return " · ".join(parts)


def withheld_text(file_name: str) -> str:
    """The `local_only` line: no count and no button (M4b Revision 30 item 1)."""
    return f"Saved and profiled {file_name}; details withheld under local_only: open them on the PC."
