"""dq.pii_scan: restate the profiler's PII flags as a warning (COOKBOOKS 6.2 result dict).

Contract: `pii_scan(columns)` is pure (no I/O). `columns` is the profile's column list;
a column's `pii` is a list of entity types.
Any non-empty `pii` makes the status `warn` (never `fail`); none gives `pass`. The message lists the sorted entity types and the
counts, never a column name (the redacted data-policy filter aliases pii-flagged names); the names are in `details`. A `columns`
that is not a list of mappings each holding a list-valued `pii` is `error` (`details.error == "columns_invalid"`).
The scan itself is the profiler's (presidio, `sample_rows` rows per column); this check does not rescan.
"""

from __future__ import annotations

from typing import Any

__all__ = ["pii_scan"]

CHECK_ID = "dq.pii_scan"
CITATION = (
    "Regulation (EU) 2016/679 (GDPR) Art. 4(1); docs/contracts/M4a.md 4.3 (M4a-D10: the profiler's presidio scan)"
)
MAX_MESSAGE = 300


def _result(status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": CHECK_ID, "status": status, "message": message[:MAX_MESSAGE], "details": details, "citation": CITATION}


def pii_scan(columns: list[dict]) -> dict[str, Any]:
    if not isinstance(columns, list) or not all(
        isinstance(c, dict) and isinstance(c.get("pii"), list) and all(isinstance(t, str) for t in c["pii"]) for c in columns
    ):
        return _result("error", "columns_invalid", {"error": "columns_invalid"})
    flagged = [{"name": str(c.get("name")), "entity_types": sorted(c["pii"])} for c in columns if c["pii"]]
    details = {"n_columns": len(columns), "columns": flagged}
    if not flagged:
        return _result("pass", f"No PII entity types flagged in {len(columns)} columns", details)
    types = sorted({t for f in flagged for t in f["entity_types"]})
    return _result(
        "warn",
        f"PII entity types in {len(flagged)} of {len(columns)} columns: {', '.join(types)}; column names in details",
        details,
    )
