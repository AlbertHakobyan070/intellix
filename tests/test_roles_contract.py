"""M1-6 acceptance for docs/contracts/M1.md §1: ``contracts/golden/roles.v1.json`` equals what
``ds_agents.engines.roles`` exports, so neither can change alone (an ADR is needed to change either)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ds_agents.engines import roles

GOLDEN = Path(__file__).resolve().parents[1] / "contracts" / "golden" / "roles.v1.json"
FIELDS = {"tier", "json", "policy", "degradation", "all_skipped_raises"}


def _policy(role: str) -> str:
    classes = [name for name, members in (("raise", roles.MUST_RAISE_ROLES), ("skip_item", roles.SKIPPABLE_ROLES),
                                          ("degrade", roles.DEGRADABLE_ROLES)) if role in members]
    assert len(classes) == 1, f"{role} must be in exactly one failure-policy class, got {classes}"
    return classes[0]


def _exported() -> dict[str, dict]:
    """The golden's shape, computed from the live module (read at call time, so a patched table shows)."""
    return {
        role: {
            "tier": roles.ROLE_TIERS[role],
            "json": role in roles.JSON_ROLES,
            "policy": _policy(role),
            "degradation": roles.DEGRADABLE_ROLES.get(role),
            "all_skipped_raises": role in roles.ALL_SKIPPED_RAISES,
        }
        for role in roles.ROLES
    }


def _golden() -> dict:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def _drift() -> list[str]:
    golden, exported = _golden()["roles"], _exported()
    return sorted(r for r in golden.keys() | exported.keys() if golden.get(r) != exported.get(r))


def test_golden_equals_roles_py():
    assert _drift() == [], "roles.v1.json and roles.py differ for these roles (neither may change without an ADR)"


def test_golden_has_the_documented_shape():
    golden = _golden()
    assert set(golden) == {"source", "roles"}
    for role, entry in golden["roles"].items():
        assert set(entry) == FIELDS, role
        assert type(entry["json"]) is bool and type(entry["all_skipped_raises"]) is bool, role
        assert (entry["policy"] == "degrade") == (entry["degradation"] is not None), role


def test_drift_is_detected(monkeypatch):
    """The comparison reads both sides live: patching any one table makes the role show up."""
    monkeypatch.setitem(roles.ROLE_TIERS, "chat.answer", "cheap")
    monkeypatch.setattr(roles, "JSON_ROLES", roles.JSON_ROLES | {"code.write"})
    monkeypatch.setitem(roles.DEGRADABLE_ROLES, "util.title", "another_name")
    assert _drift() == ["chat.answer", "code.write", "util.title"]


def test_a_role_in_two_policy_classes_is_refused(monkeypatch):
    monkeypatch.setattr(roles, "MUST_RAISE_ROLES", roles.MUST_RAISE_ROLES | {"util.title"})
    with pytest.raises(AssertionError, match="util.title"):
        _exported()
