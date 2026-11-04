"""References (docs/contracts/M1.md §6.1): `parse_ref` and `identity`. Pure: no database."""
from __future__ import annotations

import dataclasses

import pytest

from ds_agents.artifacts.registry import AliasRef, IdentityRef, identity, parse_ref

RUN = "run_01ARZ3NDEKTSV4RRFFQ69G5FAV"
HEX = "ab" * 32


def test_an_alias_parses_into_its_segments():
    ref = parse_ref(f"art://demo/{RUN}/stats.ab_test.profile/profile")
    assert ref == AliasRef(project="demo", run_id=RUN, step="stats.ab_test.profile", name="profile")


def test_a_run_input_alias_has_the_step_segment_run():
    assert parse_ref(f"art://demo/{RUN}/_run/dataset") == AliasRef("demo", RUN, "_run", "dataset")


def test_an_identity_parses_into_project_and_hash():
    assert parse_ref(f"art://demo/sha256/{HEX}") == IdentityRef(project="demo", sha256=HEX)


def test_a_step_id_may_be_128_characters_and_not_129():
    step = "a." + "b" * 126
    assert len(step) == 128
    assert parse_ref(f"art://demo/{RUN}/{step}/out").step == step
    with pytest.raises(ValueError):
        parse_ref(f"art://demo/{RUN}/{step}b/out")


@pytest.mark.parametrize("bad", [
    "", "art://", "demo", f"http://demo/sha256/{HEX}", f"ART://demo/sha256/{HEX}", f" art://demo/sha256/{HEX}",
    f"art://demo/{RUN}/stats.ab_test.profile",                      # no name
    f"art://demo/{RUN}/stats.ab_test.profile/profile/extra",
    f"art://demo/{RUN}/stats.ab_test.profile/profile/",
    f"art://demo/{RUN}/stats.ab_test.profile/profile\n",           # `$` would let a trailing newline through
    f"art://Demo/{RUN}/stats.ab_test.profile/profile",             # project: lower case only
    f"art://d/{RUN}/stats.ab_test.profile/profile",                # project: at least 2 characters
    f"art://{'p' * 41}/{RUN}/stats.ab_test.profile/profile",       # project: at most 40
    "art://démo/" + RUN + "/stats.ab_test.profile/profile",
    "art://demo/run_01arz3ndektsv4rrffq69g5fav/stats.ab_test.profile/profile",   # run id: upper case
    "art://demo/run_01ARZ3NDEKTSV4RRFFQ69G5FAI/stats.ab_test.profile/profile",   # run id: no I, L, O or U
    "art://demo/run_01ARZ3NDEKTSV4RRFFQ69G5FA/stats.ab_test.profile/profile",    # run id: 25 characters
    f"art://demo/{RUN}/profile/profile",                           # step: needs a dot
    f"art://demo/{RUN}/Stats.ab/profile",                          # step: lower case only
    f"art://demo/{RUN}/stats.ab/Profile",                          # name: lower case only
    f"art://demo/{RUN}/stats.ab/1profile",                         # name: starts with a letter
    f"art://demo/{RUN}/stats.ab/pro.file",                         # name: no dot
    "art://demo/sha256", f"art://demo/sha256/{HEX[:-1]}", f"art://demo/sha256/{HEX.upper()}", f"art://demo/sha256/{HEX}/extra",
    f"art://demo/sha256/{HEX}\n", f"art://demo/sha257/{HEX}",
])
def test_anything_else_is_a_value_error(bad):
    with pytest.raises(ValueError):
        parse_ref(bad)


def test_references_are_frozen():
    ref = parse_ref(f"art://demo/sha256/{HEX}")
    with pytest.raises(dataclasses.FrozenInstanceError):
        ref.project = "other"                                       # type: ignore[misc]


def test_identity_builds_the_reference_parse_ref_reads_back():
    ref = identity("demo", HEX)
    assert ref == f"art://demo/sha256/{HEX}"
    assert parse_ref(ref) == IdentityRef("demo", HEX)


@pytest.mark.parametrize(("project", "digest"), [
    ("Demo", HEX), ("d", HEX), ("demo", HEX[:-1]), ("demo", HEX.upper()), ("demo/other", HEX), ("demo", f"{HEX}/x"), ("", HEX)])
def test_identity_refuses_what_it_could_not_read_back(project, digest):
    with pytest.raises(ValueError):
        identity(project, digest)
