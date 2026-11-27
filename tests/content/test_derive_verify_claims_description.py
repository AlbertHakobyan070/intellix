"""The planner reads param descriptions, not SKILL.md: the claims description must state the engine's claim shape."""
from pathlib import Path

import yaml

_MD = Path(__file__).resolve().parents[2] / "cookbooks" / "math" / "derive_verify.md"


def _desc() -> str:
    front = _MD.read_text(encoding="utf-8").split("---")[1]
    return yaml.safe_load(front)["params"]["claims"]["description"]


def test_claims_description_states_the_engine_types():
    d = _desc()
    for needle in (
        "1 to 40 characters",
        "JSON string",
        "never the JSON number 0",
        "order is a JSON integer",
        "a number or oo, as text",
        "oo is not supported",
        "only with a particular solution",
    ):
        assert needle in d, needle
