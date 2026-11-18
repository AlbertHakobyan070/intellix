"""The studio's models, schemas and goldens (docs/contracts/M7.md §9.1; AGENT_STUDIO.md §6; M7-8).

- `studio/models.py` declares AGENT_STUDIO.md:198-279's block with §9.1's amendments: the same aliases and classes with the
  same fields, annotations and defaults, `StudioSnapshot.cursor: str = ""` in place of `cursor: int` (M7-D21), then §9.1's
  new models. Both blocks are cut from the documents and compared as ASTs, so an edit of either side fails here. `StudioScope`
  is the one class neither block spells out (AGENT_STUDIO.md:273 gives its two fields in a comment).
- Each model has `contracts/schemas/studio_<snake name>.v1.json`, its own schema serialised as in M1 §2.7, and a golden
  `contracts/golden/studio_<snake name>.v1.json`: one example, written by hand below, serialised the same way. Both are
  regenerated and compared as bytes; `DSA_WRITE_SCHEMAS=1` rewrites the files instead (ADR-0007). Each golden reads back to
  its example and validates against its schema file.
- `StudioDelta`'s validator: exactly the field of its kind is set."""
import ast
import json
import os
import re
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from ds_agents.plan.ir import Frozen
from ds_agents.studio import models as m

ROOT = Path(__file__).resolve().parent.parent.parent
SCHEMAS = ROOT / "contracts" / "schemas"
GOLDEN = ROOT / "contracts" / "golden"

RUN = "run_01JAAAAAAAAAAAAAAAAAAAAAAA"
T0 = "2026-11-18T09:00:00Z"
T1 = "2026-11-18T09:05:00Z"


def snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def serialise(document: dict) -> bytes:
    return (json.dumps(document, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def models() -> dict[str, type[Frozen]]:
    return {name: value for name, value in vars(m).items()
            if isinstance(value, type) and issubclass(value, Frozen) and value.__module__ == m.__name__}


# --- the module is the two documents' blocks ---------------------------------------------------------------------------------


def declarations(source: str) -> tuple[dict[str, str], dict[str, list]]:
    """The aliases (name -> expression) and classes (name -> fields with annotation and default) of a module's text."""
    tree = ast.parse(source)
    aliases = {t.id: ast.unparse(n.value) for n in tree.body if isinstance(n, ast.Assign) for t in n.targets}
    classes = {n.name: [(s.target.id, ast.unparse(s.annotation), s.value and ast.unparse(s.value))
                        for s in n.body if isinstance(s, ast.AnnAssign)]
               for n in tree.body if isinstance(n, ast.ClassDef)}
    aliases.pop("__all__", None)
    return aliases, classes


def block(document: str, start: str, end: str) -> str:
    text = (ROOT / "docs" / document).read_text(encoding="utf-8")
    section = text[text.index(start):text.index(end)]
    return re.findall(r"```python\n(.*?)```", section, flags=re.DOTALL)[0]


def contract() -> tuple[dict[str, str], dict[str, list]]:
    aliases, classes = declarations(block("AGENT_STUDIO.md", "## 6. Presence projector", "**Pure core.**"))
    new = block("contracts/M7.md", "### 9.1 Models", "### 9.2 ")
    _, added = declarations(new[:new.index("def apply_delta")])
    assert ("cursor", "int", None) in classes["StudioSnapshot"]
    classes["StudioSnapshot"] = [("cursor", "str", "''") if field[0] == "cursor" else field              # M7-D21
                                 for field in classes["StudioSnapshot"]]
    return aliases, classes | added | {"StudioScope": [("run_id", "str | None", "None"), ("project", "str | None", "None")]}


def test_the_module_declares_exactly_the_documents_blocks_with_the_amendments():
    want_aliases, want_classes = contract()
    aliases, classes = declarations(Path(m.__file__).read_text(encoding="utf-8"))
    assert aliases == want_aliases
    assert set(classes) == set(want_classes) == set(models())
    for name, want in want_classes.items():
        assert classes[name] == want, name
    assert set(m.__all__) == set(want_aliases) | set(want_classes)


def test_every_model_is_frozen_and_refuses_an_unknown_field():
    for name, model in models().items():
        assert model.model_config["frozen"] is True and model.model_config["extra"] == "forbid", name
    with pytest.raises(ValidationError, match="surprise"):
        m.StudioScope(surprise=1)
    with pytest.raises(ValidationError):
        m.StudioScope().run_id = RUN


# --- examples ----------------------------------------------------------------------------------------------------------------

ACTIVITY = {"run_id": RUN, "run_tag": "A", "step_id": "analyst.test", "title": "Welch's t-test", "state": "working",
            "since": T0, "desk": "analyst.stats", "tool": "sandbox.exec.python", "model": "claude-sonnet",
            "note": "fitting the model", "attempt": 2, "reason": None, "gate_id": None, "targets": [],
            "eta_p50_s": 120.0, "eta_p80_s": 300.0}
# the same activity in a local_only run: the note is withheld (§4's "studio activity notes" row; M7-D21)
LOCAL_ACTIVITY = ACTIVITY | {"note": None}
FLAG = {"kind": "retrying", "label": "retry 2/3", "run_id": RUN, "step_id": "analyst.test", "since": T0}
CHIP = {"alias": f"sales-2026/{RUN}/data_engineer.load/table", "kind": "table.parquet", "run_tag": "A"}
PRESENCE = {"agent": "analyst", "state": "working", "since": T0, "activities": [ACTIVITY], "flags": [FLAG], "desk": [CHIP]}
IDLE = {"state": "idle", "since": T0, "activities": [], "flags": [], "desk": []}
TRANSIENT = {"id": "41:0", "kind": "handoff", "run_id": RUN, "source": "data_engineer", "target": "analyst",
             "artifact_kinds": ["table.parquet"], "label": "Table", "at": T1, "duration_ms": 1600}
STATION = {"station": "kernels", "state": "busy", "label": "Kernels 1/4",
           "detail": {"kernels": [{"id": "k1", "state": "executing"}]}}
RUN_CHIP = {"run_id": RUN, "tag": "A", "title": "Is the mean of A different from B", "status": "running", "tier": "T1",
            "eta_p50_s": 120.0, "eta_p80_s": 300.0, "usd": 0.12, "cap_usd": 0.5}
SCOPE = {"run_id": None, "project": "sales-2026"}
AGENTS = ("intake", "planner", "researcher", "data_engineer", "analyst", "reporter", "critic")
SNAPSHOT = {"v": 1, "at": T1, "cursor": "", "scope": SCOPE,                                 # project() leaves the cursor ""
            "agents": [PRESENCE if agent == "analyst" else IDLE | {"agent": agent} for agent in AGENTS],
            "stations": [STATION], "transients": [TRANSIENT], "runs": [RUN_CHIP], "banners": ["noetrix_unavailable"]}
DELTA = {"cursor": "9f3a1c0e.2", "at": T1, "kind": "presence", "presence": PRESENCE | {"activities": [LOCAL_ACTIVITY]},
         "station": None, "transient": None, "run": None, "run_id": None, "banners": None}
REMOVED = DELTA | {"cursor": "9f3a1c0e.3", "kind": "run_removed", "presence": None, "run_id": RUN}
KEYFRAME = {"at": T1, "seq": 7, "agents": [PRESENCE], "stations": [STATION], "transients": [TRANSIENT]}

EXAMPLES: dict[str, dict] = {
    "Activity": ACTIVITY,
    "Flag": FLAG,
    "ArtifactChip": CHIP,
    "AgentPresence": PRESENCE,
    "Transient": TRANSIENT,
    "StationState": STATION,
    "RunChip": RUN_CHIP,
    "StudioScope": SCOPE,
    "StudioSnapshot": SNAPSHOT,
    "StudioDelta": DELTA,
    "StudioPoll": {"cursor": "9f3a1c0e.3", "snapshot": None, "deltas": [DELTA, REMOVED]},
    "Keyframe": KEYFRAME,
    "StudioTimeline": {"run_id": RUN, "start": T0, "end": T1, "keyframes": [KEYFRAME]},
}


# --- schemas and goldens (ADR-0007) ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(models()))
def test_schema_file_is_the_generated_one(name):
    path = SCHEMAS / f"studio_{snake(name)}.v1.json"
    expected = serialise(models()[name].model_json_schema())
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    # git on Windows may check text files out with CRLF (core.autocrlf); the committed file has LF line ends
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


def test_every_model_has_an_example_and_no_other_schema_file_is_there():
    files = {f"studio_{snake(name)}.v1.json" for name in models()}
    assert set(EXAMPLES) == set(models())
    assert {p.name for p in SCHEMAS.glob("studio_*.v1.json")} == files
    assert files <= {p.name for p in GOLDEN.glob("studio_*.v1.json")}    # the projector's golden snapshots may sit beside them


@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_golden_file_is_the_generated_one_reads_back_and_fits_its_schema(name):
    model = models()[name]
    example = model.model_validate(EXAMPLES[name])
    path = GOLDEN / f"studio_{snake(name)}.v1.json"
    expected = serialise(example.model_dump(mode="json"))
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected
    document = json.loads(path.read_text(encoding="ascii"))
    assert document == EXAMPLES[name]                           # the example spells every field: nothing is defaulted in
    assert model.model_validate(document) == example
    schema = json.loads((SCHEMAS / f"studio_{snake(name)}.v1.json").read_text(encoding="ascii"))
    Draft202012Validator(schema).validate(document)


# --- defaults and refusals ---------------------------------------------------------------------------------------------------


def refused(model, /, **fields):
    with pytest.raises(ValidationError):
        model(**fields)


def test_the_snapshot_cursor_is_a_string_that_defaults_to_empty():
    """M7-D21: an opaque `<epoch>.<n>` the service sets; the pure `project()` leaves it ""."""
    snapshot = m.StudioSnapshot(**{k: v for k, v in SNAPSHOT.items() if k not in ("cursor", "v")})
    assert snapshot.cursor == "" and snapshot.v == 1
    assert m.StudioSnapshot(**SNAPSHOT | {"cursor": "9f3a1c0e.2"}).cursor == "9f3a1c0e.2"
    refused(m.StudioSnapshot, **SNAPSHOT | {"cursor": 41})                       # never core.events.id
    refused(m.StudioSnapshot, **SNAPSHOT | {"v": 2})


def test_defaults_are_the_blocks():
    activity = m.Activity(run_id=RUN, run_tag="A", step_id=None, title="Reading the request", state="thinking", since=T0)
    assert (activity.attempt, activity.targets, activity.note, activity.tool) == (1, (), None, None)
    assert m.StationState(station="door", state="idle", label="").detail == {}
    assert m.Transient(**{k: v for k, v in TRANSIENT.items() if k != "artifact_kinds"}).artifact_kinds == ()
    assert m.StudioScope() == m.StudioScope(run_id=None, project=None)


def test_closed_literals_refuse_an_unknown_member():
    refused(m.Activity, **ACTIVITY | {"state": "sleeping"})
    refused(m.AgentPresence, **PRESENCE | {"agent": "janitor"})
    refused(m.Flag, **FLAG | {"kind": "tired"})
    refused(m.ArtifactChip, **CHIP | {"kind": "table.csv"})
    refused(m.Transient, **TRANSIENT | {"kind": "explosion"})
    refused(m.StationState, **STATION | {"station": "roof"})
    refused(m.StationState, **STATION | {"state": "on_fire"})
    refused(m.StationState, **STATION | {"detail": {"used": float("nan")}})      # Json: finite numbers only
    refused(m.RunChip, **RUN_CHIP | {"tier": "T9"})


OF_KIND = {"presence": ("presence", PRESENCE), "station": ("station", STATION), "transient": ("transient", TRANSIENT),
           "run": ("run", RUN_CHIP), "run_removed": ("run_id", RUN), "banner": ("banners", ["noetrix_unavailable"])}
BARE = {"cursor": "9f3a1c0e.2", "at": T1}


@pytest.mark.parametrize("kind", sorted(OF_KIND))
def test_a_delta_holds_exactly_the_field_of_its_kind(kind):
    field, value = OF_KIND[kind]
    delta = m.StudioDelta(**BARE, kind=kind, **{field: value})
    assert delta.kind == kind and getattr(delta, field) is not None
    refused(m.StudioDelta, **BARE, kind=kind)                                    # its own field is missing
    for other, (other_field, other_value) in OF_KIND.items():
        if other != kind:
            refused(m.StudioDelta, **BARE, kind=kind, **{field: value, other_field: other_value})   # one too many
            refused(m.StudioDelta, **BARE, kind=kind, **{other_field: other_value})                 # another kind's


def test_a_banner_delta_may_hold_the_empty_list_and_new_models_refuse_bad_ids_and_naive_times():
    assert m.StudioDelta(**BARE, kind="banner", banners=()).banners == ()        # the whole list, now empty
    refused(m.StudioDelta, **BARE, kind="run_removed", run_id="run_1")
    refused(m.StudioDelta, cursor="9f3a1c0e.2", at="2026-11-18T09:05:00", kind="banner", banners=())   # a time carries its zone
    refused(m.StudioTimeline, run_id="run_1", start=T0, end=T1, keyframes=())
    refused(m.Keyframe, **KEYFRAME | {"at": "2026-11-18T09:05:00"})
    refused(m.StudioPoll, cursor="9f3a1c0e.3", deltas=())                        # snapshot is spelled, null or not
