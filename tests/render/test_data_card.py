"""The data card (docs/contracts/M7.md section 32.8; docs/contracts/M4b.md Revision 30 item 2; ADR-0018 2.2, 2.3; UX-5).

Hermetic and pure: hand-built `DataProfile` documents. The goldens of M4b Revision 30 item 2 (ADR :207-209): a free-text column
and an all-distinct amount column are both `all_distinct`; `['Y', None, None, 'Y', None]` is `one_value_with_gaps`, not
`constant`; a `long` profile's `time_column` is `not_computed`, not `false`; a profile of sentinel column names gives a chat
text that holds none of them and no numeric summary value. `MANY_LEVELS` equals the kernel's `HIGH_CARDINALITY_LEVELS`."""
from __future__ import annotations

from typing import Any, get_args

import pytest

from ds_agents.render import data_card as dc
from ds_agents.services.profiler import DataProfile, DtypeFamily

FLAGS = ("personal_data", "all_missing", "mostly_missing", "gaps", "constant", "one_value_with_gaps", "all_distinct",
         "many_levels", "time_column", "repeated_entities")


def col(name: str, dtype: str = "string", role: str = "categorical", *, n_non_null: int = 5, n_null: int = 0,
        n_unique: int | None = 3, numeric: dict[str, Any] | None = None, pii: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"name": name, "dtype": dtype, "role": role, "n_non_null": n_non_null, "n_null": n_null, "n_unique": n_unique,
            "numeric": numeric, "pii": list(pii)}


def prof(columns: list[dict[str, Any]], n_rows: int = 5, *, none_layout: bool = True, **extra: Any) -> dict[str, Any]:
    """A profile; `none_layout` adds the ML keys with no time column and no groups (so those two flags are computed)."""
    ml = {"n_features": len(columns), "target": None, "time_index": {"present": False, "column": None},
          "groups": {"present": False, "column": None}, "categoricals": {"high_cardinality": False}, "text": {"count": 0}}
    return {"schema_v": 1, "input": "data", "sha256": "a" * 64, "media_type": "text/csv", "n_rows": n_rows, "columns": columns,
            "outcome_blind": True, "outcome": None, "arms": None, "profiler": "dsa_kernel.profile 1.1.0",
            "image_digest": "sha256:" + "c" * 64, **(ml if none_layout else {}), **extra}


def flags_of(card: dc.DataCard, name: str) -> dict[str, str]:
    return dict(next(c for c in card.columns if c.name == name).flags)


# --- the rule table's goldens ---------------------------------------------------------------------------------------------------


def test_a_free_text_column_and_an_all_distinct_amount_column_are_both_all_distinct():
    card = dc.data_card(prof([col("notes", role="id", n_unique=5), col("amount", "int", "id", n_unique=5,
                                                                         numeric={"q25": 2.0, "q50": 3.0, "q75": 4.0, "mean": 3.0,
                                                                                  "std": 1.5, "min": 1.0, "max": 5.0})]))
    for name in ("notes", "amount"):
        assert flags_of(card, name) == {"personal_data": "false", "all_missing": "false", "mostly_missing": "false",
                                        "gaps": "false", "constant": "false", "one_value_with_gaps": "false",
                                        "all_distinct": "true", "many_levels": "false", "time_column": "false",
                                        "repeated_entities": "false"}
    assert card.counts["all_distinct"] == 2 and card.not_computed == ()
    assert [c.bucket for c in card.columns] == ["text", "numbers"]


def test_one_value_with_gaps_is_not_constant():
    # ['Y', None, None, 'Y', None]: two values, one distinct, three missing
    card = dc.data_card(prof([col("flag", n_non_null=2, n_null=3, n_unique=1)]))
    flags = flags_of(card, "flag")
    assert flags["one_value_with_gaps"] == "true" and flags["constant"] == "false"
    assert flags["gaps"] == "true" and flags["mostly_missing"] == "true" and flags["all_missing"] == "false"
    assert card.columns[0].gaps_pct == 60 and card.worst_gap_pct == 60
    full = dc.data_card(prof([col("one", n_non_null=5, n_unique=1)]))
    assert flags_of(full, "one")["constant"] == "true" and flags_of(full, "one")["one_value_with_gaps"] == "false"


def test_a_long_profile_does_not_compute_time_column_or_repeated_entities():
    long = prof([col("arm"), col("y", "float", "numeric", n_unique=5)], none_layout=False,
                outcome={"column": "y", "type": "continuous", "skew_severe": False, "min_expected_count": None},
                arms={"column": "arm", "k": 2, "counts": {"a": 3, "b": 2}, "n_min": 2})
    card = dc.data_card(long)
    assert flags_of(card, "arm")["time_column"] == "not_computed" and flags_of(card, "arm")["repeated_entities"] == "not_computed"
    assert card.not_computed == ("time_column", "repeated_entities")
    assert dc.chat_text(card, file_name="ab.csv").endswith(" · some checks not run for this file")


def test_a_wide_value_column_has_its_four_n_unique_flags_not_computed():
    card = dc.data_card(prof([col("A", "float", "numeric", n_unique=None)]))
    flags = flags_of(card, "A")
    assert [f for f in FLAGS if flags[f] == "not_computed"] == ["constant", "one_value_with_gaps", "all_distinct", "many_levels"]


def test_time_column_repeated_entities_personal_data_and_many_levels():
    card = dc.data_card(prof([col("day", "date", "time", n_unique=5), col("store_id", n_unique=2),
                              col("email", pii=("EMAIL_ADDRESS",)), col("city", n_unique=51), col("town", n_unique=50)],
                             time_index={"present": True, "column": "day"}, groups={"present": True, "column": "store_id"}))
    assert flags_of(card, "day")["time_column"] == "true" and flags_of(card, "store_id")["time_column"] == "false"
    assert flags_of(card, "store_id")["repeated_entities"] == "true"
    assert flags_of(card, "email")["personal_data"] == "true"
    assert flags_of(card, "city")["many_levels"] == "true" and flags_of(card, "town")["many_levels"] == "false"
    assert card.counts == {f: {"time_column": 1, "repeated_entities": 1, "personal_data": 1, "many_levels": 1}.get(f, 0)
                           for f in FLAGS}


def test_an_all_missing_column_and_the_half_up_percent():
    card = dc.data_card(prof([col("empty", "null", "other", n_non_null=0, n_null=7, n_unique=0),
                              col("half", n_non_null=4, n_null=3, n_unique=2), col("few", n_non_null=6, n_null=1)], n_rows=7))
    assert flags_of(card, "empty")["all_missing"] == "true" and flags_of(card, "empty")["mostly_missing"] == "true"
    assert flags_of(card, "half")["mostly_missing"] == "false"                       # 2 * 3 < 7
    assert [c.gaps_pct for c in card.columns] == [100, 43, 14]                         # 42.86 -> 43, 14.29 -> 14
    assert card.worst_gap_pct == 100 and card.counts["gaps"] == 3


def test_the_model_shape_lists_every_flag_and_bucket_in_order():
    assert get_args(dc.FlagName) == FLAGS
    assert get_args(dc.FlagState) == ("true", "false", "not_computed")
    assert get_args(dc.Bucket) == ("dates", "numbers", "text", "yes_no", "other")
    card = dc.data_card(prof([col("a")]))
    assert tuple(card.columns[0].flags) == FLAGS and tuple(card.counts) == FLAGS
    assert tuple(card.buckets) == get_args(dc.Bucket)


def test_every_dtype_family_has_its_bucket():
    want = {"int": "numbers", "float": "numbers", "decimal": "numbers", "date": "dates", "time": "dates", "timestamp": "dates",
            "duration": "dates", "string": "text", "dictionary": "text", "bool": "yes_no", "binary": "other", "null": "other",
            "other": "other"}
    assert set(want) == set(get_args(DtypeFamily))
    card = dc.data_card(prof([col(f"c{i}", dtype, "other") for i, dtype in enumerate(want)]))
    assert [c.bucket for c in card.columns] == list(want.values())
    assert card.buckets == {"dates": 4, "numbers": 3, "text": 2, "yes_no": 1, "other": 3} and card.n_columns == 13


def test_a_mapping_and_a_data_profile_give_the_same_card_and_a_bad_mapping_is_refused():
    raw = prof([col("a")])
    assert dc.data_card(raw) == dc.data_card(DataProfile.model_validate(raw))
    with pytest.raises(ValueError):
        dc.data_card({**raw, "n_rows": -1})


# --- the chat text --------------------------------------------------------------------------------------------------------------


def test_the_adrs_example_card():
    gap = {"n_non_null": 12340 - 1480, "n_null": 1480}
    columns = [col("d1", "timestamp", "time", n_non_null=12340, n_unique=300), col("d2", "date", "time", **gap, n_unique=300),
               *[col(f"n{i}", "float", "numeric", n_non_null=12340, n_unique=900) for i in range(3)],
               col("n3", "int", "numeric", n_non_null=12340 - 40, n_null=40, n_unique=900),
               col("t1", n_non_null=12340), col("t2", n_non_null=12340 - 2, n_null=2),
               col("t3", n_non_null=12340, pii=("EMAIL_ADDRESS",))]
    card = dc.data_card(prof(columns, n_rows=12340))
    assert dc.chat_text(card, file_name="sales.csv") == (
        "sales.csv · 12,340 rows × 9 columns · 2 dates, 4 numbers, 3 text · 3 columns have gaps (worst 12 %) · "
        "1 column looks like personal data (masked)")


def test_singular_words_the_flag_parts_and_no_gaps():
    card = dc.data_card(prof([col("d", "date", "time", n_unique=5), col("x", "int", "id", n_unique=5), col("b", "bool", "bool"),
                              col("e1", "null", "other", n_non_null=0, n_null=5, n_unique=0),
                              col("e2", "null", "other", n_non_null=0, n_null=5, n_unique=0),
                              col("p1", pii=("PERSON",)), col("p2", pii=("PERSON",)), col("k", n_unique=1)],
                             time_index={"present": True, "column": "d"}))
    assert dc.chat_text(card, file_name="f.csv") == (
        "f.csv · 5 rows × 8 columns · 1 date, 1 number, 3 text, 1 yes/no, 2 other · 2 columns have gaps (worst 100 %) · "
        "2 columns look like personal data (masked) · 2 columns empty · 1 column one value only · "
        "1 column every value is different (may be an ID) · 1 column time column")
    clean = dc.data_card(prof([col("x", "int", "numeric")]))
    assert dc.chat_text(clean, file_name="g.csv") == "g.csv · 5 rows × 1 columns · 1 number · no gaps"


def test_below_one_and_above_99_percent():
    tiny = dc.data_card(prof([col("a", n_non_null=1999, n_null=1)], n_rows=2000))
    assert tiny.worst_gap_pct == 0 and "1 column has gaps (worst <1 %)" in dc.chat_text(tiny, file_name="f")
    most = dc.data_card(prof([col("a", n_non_null=1, n_null=1999)], n_rows=2000))
    assert most.worst_gap_pct == 100 and "1 column has gaps (worst >99 %)" in dc.chat_text(most, file_name="f")


def test_no_rows_has_no_percentages():
    card = dc.data_card(prof([col("a", n_non_null=0, n_null=0, n_unique=0)], n_rows=0))
    assert card.columns[0].gaps_pct is None and card.worst_gap_pct is None
    assert dc.chat_text(card, file_name="empty.csv") == "empty.csv · 0 rows × 1 columns · 1 text · No rows · 1 column empty"


def test_the_chat_text_holds_no_column_name_and_no_numeric_value():
    names = [f"SENTINEL_{i}_COLUMN" for i in range(4)]
    numeric = {"q25": 731.125, "q50": 842.375, "q75": 953.625, "mean": 864.0625, "std": 97.3125, "min": 611.5, "max": 1077.75}
    card = dc.data_card(prof([col(names[0], "float", "numeric", numeric=numeric), col(names[1], pii=("EMAIL_ADDRESS",)),
                              col(names[2], "int", "id", n_unique=5, numeric=numeric), col(names[3], n_non_null=3, n_null=2)],
                             time_index={"present": True, "column": names[3]}, groups={"present": True, "column": names[1]}))
    text = dc.chat_text(card, file_name="data.csv")
    assert not [n for n in names if n in text] and "SENTINEL" not in text
    assert not [v for v in numeric.values() if str(v) in text or str(int(v)) in text]


def test_withheld_text():
    assert dc.withheld_text("sales.csv") == (
        "Saved and profiled sales.csv; details withheld under local_only: open them on the PC.")


def test_many_levels_is_the_kernels_high_cardinality_levels():
    pytest.importorskip("numpy")
    pytest.importorskip("pandas")
    pytest.importorskip("scipy")
    import dsa_kernel.profile as kprofile

    assert dc.MANY_LEVELS == kprofile.HIGH_CARDINALITY_LEVELS == 50


def test_the_module_imports_only_the_profilers_models_the_ir_base_and_the_standard_library():
    import ast
    import sys
    from pathlib import Path

    tree = ast.parse(Path(dc.__file__).read_text(encoding="utf-8"))
    modules = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {
        a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    outside = {m for m in modules if m.split(".")[0] not in sys.stdlib_module_names}
    assert outside == {"ds_agents.services.profiler", "ds_agents.plan.ir"}
