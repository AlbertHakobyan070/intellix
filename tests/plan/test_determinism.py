"""The determinism gate of the compiler (docs/contracts/M3a.md sections 4.1, 4.7, 10 and 11).

The same request, catalogue content and context give the same plan digest: across repeated compiles, across processes with
different hash seeds, across key order and YAML whitespace in the cookbooks, and across line endings of the whole content tree.
A changed table row, cookbook version, pack file, cookbook body or run-input byte changes it. Content edits are made on a copy of
tests/fixtures/cookbooks/compile in tmp_path and loaded again, so the loader's digests are part of what is tested."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from ds_agents.plan.catalogue import Catalogue, load_catalogue
from ds_agents.plan.compiler import Compiled, CompileRequest
from ds_agents.plan.content import load_yaml, normalise_text

from .golden import reverse_members
from .test_compiler import (
    FIXTURES,
    GOLDEN,
    ROOT,
    SHA,
    ab_request,
    compile_,
    compiled,
    db_request,
    run_input,
)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    target = tmp_path / "content"
    shutil.copytree(FIXTURES, target)
    return target


def load_copy(root: Path) -> Catalogue:
    catalogue = load_catalogue(root)
    assert catalogue.issues == ()
    return catalogue


def digest_of(request: CompileRequest, catalogue: Catalogue) -> str:
    result = compile_(request, catalogue)
    assert isinstance(result, Compiled), result
    return result.digest


def edit_text(path: Path, old: str, new: str) -> None:
    text = path.read_bytes().decode("utf-8")
    if "\r\n" in text:   # a CRLF checkout (core.autocrlf)
        old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
    assert old in text
    path.write_bytes(text.replace(old, new, 1).encode("utf-8"))


def golden_digest(name: str) -> str:
    cases = json.loads((GOLDEN / "compile.v1.json").read_text(encoding="utf-8"))["cases"]
    return next(c["expect"]["digest"] for c in cases if c["name"] == name)


# --- the same digest --------------------------------------------------------------------------------------------------------


def test_three_compiles_give_one_digest_and_one_plan():
    results = [compiled(ab_request()) for _ in range(3)]
    assert len({r.digest for r in results}) == 1
    assert len({r.plan.model_dump_json() for r in results}) == 1
    assert results[0].digest == golden_digest("ab_analyze_t2")


def test_a_compile_does_not_change_its_inputs():
    request = ab_request()
    before = request.model_dump_json()
    compiled(request)
    assert request.model_dump_json() == before


def test_the_same_digest_in_processes_with_different_hash_seeds():
    script = (
        "from tests.plan.test_compiler import ab_request, compiled, db_request\n"
        "print(compiled(ab_request()).digest, compiled(db_request()).digest)\n")
    outputs = set()
    for seed in ("0", "1", "4242"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=env, capture_output=True, text=True, check=False)
        assert done.returncode == 0, done.stderr
        outputs.add(done.stdout.strip())
    assert outputs == {f"{golden_digest('ab_analyze_t2')} {golden_digest('db_t1')}"}


def test_the_answers_path_gives_the_digest_of_the_supplied_path():
    assert golden_digest("ab_analyze_with_answers") == golden_digest("ab_analyze_t2")


def permute_front_matter(root: Path) -> None:
    """Every cookbook's front matter with its members reversed and re-emitted as 4-space block YAML with CRLF line ends."""
    for path in sorted((root / "cookbooks").glob("*/*.md")):
        text = normalise_text(path.read_bytes(), path=path.name, require_nfc=True)
        lines = text.split("\n")
        close = lines.index("---", 1)
        data, _ = load_yaml("\n".join(lines[1:close]), path=path.name, first_line=2)
        dumped = yaml.safe_dump(reverse_members(data), sort_keys=False, indent=4, width=200, allow_unicode=True)
        rebuilt = "\n".join(["---", dumped.rstrip("\n"), "---", *lines[close + 1:]])
        path.write_bytes(rebuilt.replace("\n", "\r\n").encode("utf-8"))


def test_permuted_front_matter_keys_and_yaml_whitespace_give_the_same_digest(tree):
    base = load_copy(tree)
    request = ab_request()
    expected = digest_of(request, base)
    permute_front_matter(tree)
    assert (tree / "cookbooks" / "stats" / "ab_test.md").read_bytes().count(b"\r\n") > 100
    permuted = load_copy(tree)
    assert {k: v.digest for k, v in permuted.cookbooks.items()} == {k: v.digest for k, v in base.cookbooks.items()}
    assert digest_of(request, permuted) == expected == golden_digest("ab_analyze_t2")
    assert digest_of(db_request(), permuted) == golden_digest("db_t1")


def test_crlf_and_lf_copies_of_the_whole_tree_give_the_same_digest(tree):
    for path in tree.rglob("*"):
        if path.is_file() and path.suffix in {".md", ".csv", ".json", ".yaml"}:
            path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert digest_of(ab_request(), load_copy(tree)) == golden_digest("ab_analyze_t2")


# --- a different digest -----------------------------------------------------------------------------------------------------


@pytest.fixture
def base_digest() -> str:
    return golden_digest("db_t1")


def test_a_changed_table_row_changes_the_digest(tree, base_digest):
    edit_text(tree / "skills" / "cmp.core" / "tables" / "engine.csv", "latency bound\",E1", "latency bound\",E9")
    assert digest_of(db_request(), load_copy(tree)) != base_digest


def test_a_changed_cookbook_version_changes_the_digest(tree, base_digest):
    edit_text(tree / "cookbooks" / "db" / "select_engine.md", "version: 1.0.0\ntitle", "version: 1.0.1\ntitle")
    assert digest_of(db_request(), load_copy(tree)) != base_digest


def test_a_changed_cookbook_body_byte_changes_the_digest(tree, base_digest):
    edit_text(tree / "cookbooks" / "db" / "select_engine.md", "Pick an engine from the table", "Pick an engine from the tables")
    assert digest_of(db_request(), load_copy(tree)) != base_digest


def test_a_changed_front_matter_value_changes_the_digest(tree, base_digest):
    edit_text(tree / "cookbooks" / "db" / "select_engine.md", "budget: {usd: 0.05,", "budget: {usd: 0.06,")
    assert digest_of(db_request(), load_copy(tree)) != base_digest


def test_a_changed_pack_file_changes_the_digest(tree, base_digest):
    (tree / "skills" / "cmp.core" / "rubrics" / "r.v1.md").write_bytes(b"# Rubric\n\nScore 0 to 5.\n")
    assert digest_of(db_request(), load_copy(tree)) != base_digest          # cmp.core is pinned by its table


def test_a_changed_input_byte_changes_the_digest():
    one = digest_of(ab_request(inputs=(run_input(sha=SHA),)), load_catalogue(FIXTURES))
    two = digest_of(ab_request(inputs=(run_input(sha=SHA[:-1] + "c"),)), load_catalogue(FIXTURES))
    assert one != two and one == golden_digest("ab_analyze_t2")


def test_a_changed_goal_changes_the_digest_through_the_seed():
    assert compiled(ab_request(goal="something else")).digest != compiled(ab_request()).digest


def test_a_changed_param_changes_the_digest():
    assert compiled(ab_request(params={"horizon": 8})).digest != compiled(ab_request()).digest


def test_the_unrelated_cookbook_in_the_tree_does_not_matter(tree, base_digest):
    edit_text(tree / "cookbooks" / "stats" / "ab_test.md", "version: 1.2.0\ntitle", "version: 1.2.1\ntitle")
    assert digest_of(db_request(), load_copy(tree)) == base_digest           # db.select_engine pins only what it uses
