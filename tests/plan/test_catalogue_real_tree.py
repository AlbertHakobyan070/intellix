"""The real content tree (not a fixture) resolves every contract and schema id that any cookbook names."""

from __future__ import annotations

import json
from pathlib import Path

from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.ir import MethodChoice

# schemas named by cookbooks whose packs another work package has not landed yet; the test fails when one lands, to drop its entry
KNOWN_GAPS = {
    "ml.tabular_classification": {"classification_metrics.v1", "cv_metrics.v1"},
    "stats.ab_test": {"ab_design.v1", "ab_result.v1", "srm.v1"},
}
ROOT = Path(__file__).resolve().parents[2]


def _ids(node, out: set[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("contract", "schema") and isinstance(value, str):
                out.add(value)
            _ids(value, out)
    elif isinstance(node, (list, tuple)):
        for value in node:
            _ids(value, out)


def test_every_cookbook_loads_and_every_named_schema_resolves():
    cat = load_catalogue(ROOT)
    # a cookbook that does not load (another owner's defect) is reported by `dsa cookbook test`, not here
    assert "stats.hypothesis_test" in cat.cookbooks
    for cookbook_id, loaded in cat.cookbooks.items():
        named: set[str] = set()
        _ids(loaded.spec.model_dump(by_alias=True), named)
        assert named, cookbook_id
        assert named - cat.schema_ids == KNOWN_GAPS.get(cookbook_id, set()), cookbook_id


def test_method_choice_schema_is_the_models_own():
    expected = (json.dumps(MethodChoice.model_json_schema(), indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
    # a Windows checkout writes CRLF (core.autocrlf); the sibling schema tests compare the same way
    assert (ROOT / "contracts" / "schemas" / "method_choice.v1.json").read_bytes().replace(b"\r\n", b"\n") == expected
