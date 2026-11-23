"""Tests for eda.profiling: dq.pii_scan restates the profiler's pii flags as a warn, never naming a column in the message."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from profiling_checks import pii_scan  # noqa: E402


def _col(name: str, pii: list[str]) -> dict:
    return {"name": name, "dtype": "string", "pii": pii}


def test_flags_warn_with_sorted_types_and_no_column_name() -> None:
    res = pii_scan([_col("secret_email_col", ["EMAIL_ADDRESS"]), _col("age", []), _col("phone_x", ["PHONE_NUMBER"])])
    assert res["status"] == "warn"
    assert res["message"] == "PII entity types in 2 of 3 columns: EMAIL_ADDRESS, PHONE_NUMBER; column names in details"
    assert "secret_email_col" not in res["message"] and "phone_x" not in res["message"]
    assert res["details"] == {
        "n_columns": 3,
        "columns": [
            {"name": "secret_email_col", "entity_types": ["EMAIL_ADDRESS"]},
            {"name": "phone_x", "entity_types": ["PHONE_NUMBER"]},
        ],
    }


def test_no_flags_pass() -> None:
    res = pii_scan([_col("a", []), _col("b", [])])
    assert res["status"] == "pass" and res["details"] == {"n_columns": 2, "columns": []}


def test_empty_list_passes() -> None:
    res = pii_scan([])
    assert res["status"] == "pass" and res["details"]["n_columns"] == 0


@pytest.mark.parametrize("bad", ["x", None, {"a": 1}, [{"name": "a"}], [{"name": "a", "pii": "EMAIL"}], ["a"]])
def test_invalid_input_is_an_error(bad: object) -> None:
    res = pii_scan(bad)  # type: ignore[arg-type]
    assert res["status"] == "error" and res["details"] == {"error": "columns_invalid"}


def test_result_keys_and_message_length() -> None:
    cols = [_col(f"c{i}", [f"TYPE_{i:03d}_" + "X" * 40]) for i in range(30)]
    res = pii_scan(cols)
    assert set(res) == {"check_id", "status", "message", "details", "citation"} and res["check_id"] == "dq.pii_scan"
    assert len(res["message"]) <= 300
    json.dumps(res, allow_nan=False)
