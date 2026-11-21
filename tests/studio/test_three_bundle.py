"""The vendored three.js bundle (docs/contracts/M7.md sections 30.3's 6.6, 30.4 and 30.6; ADR-0017 Decision 2 and its
supply-chain note; S3).

- Always: README.md's sums equal the files (the bundle, three's LICENSE, the entry); neither README.md nor the bundle matches
  `SECRETS` (no local path: /static/ is served without sign-in); the bundle is at most 160 KB gzip; section 30.4's 37 names
  (the 23 of S3, the art brief's six of 2026-11-19, section 6.3, and L-144's eight, the bots) are the entry's, README's,
  the bundle's and
  `studio/scene/three.js`'s exports; no `eval(` and no `new Function`; three's MIT
  notice is kept; the bundle names exactly two other origins (`http://www.w3.org`, the XHTML namespace, and
  `https://jcgt.org`, a citation); no CR byte; only `studio/scene/three.js` imports the bundle; the recipe refuses an esbuild
  that is not 0.28.2 and a three that is not 0.186.1.
- With `DSA_ESBUILD` (esbuild 0.28.2's executable) and `DSA_THREE_BUILD` (three 0.186.1's `build` folder): a rebuild by
  `scripts/studio/build_three.py` is byte-identical; skipped with that reason otherwise.
"""
import gzip
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path

import pytest

from ds_agents.api import server
from tests.api.test_static import REMOTE, SECRETS

ROOT = Path(__file__).resolve().parents[2]
STUDIO = server.STATIC_DIR / "studio"
(FOLDER,) = sorted((STUDIO / "vendor").glob("three@*"))                          # exactly one committed bundle
BUNDLE = FOLDER / "three.min.js"
README = FOLDER / "README.md"
ENTRY = ROOT / "scripts" / "studio" / "three_entry.js"
SCENE_THREE = STUDIO / "scene" / "three.js"
# section 30.4's export list, in its order; the last six are the art brief's (the clip plane, the coat, head and pools)
NAMES = ["WebGLRenderer", "Scene", "OrthographicCamera", "Group", "Mesh", "InstancedMesh", "InstancedBufferAttribute",
         "BufferGeometry", "BufferAttribute", "BoxGeometry", "CylinderGeometry", "IcosahedronGeometry", "TorusGeometry",
         "PlaneGeometry", "EdgesGeometry", "LineSegments", "LineBasicMaterial", "MeshLambertMaterial", "MeshBasicMaterial",
         "HemisphereLight", "DirectionalLight", "Color", "Matrix4", "Plane", "Vector3", "Vector2", "LatheGeometry",
         "SphereGeometry", "CircleGeometry",
         # L-144: the bots (a SkinnedMesh and an AnimationMixer per agent, no GLTFLoader)
         "SkinnedMesh", "Skeleton", "Bone", "AnimationMixer", "AnimationClip", "QuaternionKeyframeTrack",
         "VectorKeyframeTrack", "LoopOnce"]
BUDGET = 160_000                                                                # section 30.3's 6.6: three's bundle, gzip
ORIGINS = ["http://www.w3.org", "https://jcgt.org"]
COMMAND = ("<esbuild> scripts/studio/three_entry.js --bundle --format=esm --minify --legal-comments=eof --log-level=warning "
           "--alias:three=<three>/build/three.module.js "
           "--outfile=<out>/three.min.js")


def _recipe():
    spec = importlib.util.spec_from_file_location("build_three", ROOT / "scripts" / "studio" / "build_three.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sums() -> dict[str, str]:
    """README's `<sha256>  <name>` lines (sha256sum's form), by name."""
    found = re.findall(r"^([0-9a-f]{64})  (\S+)$", README.read_text(encoding="utf-8"), re.M)
    return {name: sha for sha, name in found}


def _exports(js: str) -> list[str]:
    """The names of a module's `export { a, b as c } from` (or the bundle's `export{x as A,...}`), as exported."""
    (body,) = re.findall(r"export\s*\{([^}]*)\}", js)
    return [part.split(" as ")[-1].strip() for part in body.split(",") if part.strip()]


def test_the_readmes_sums_equal_the_files_and_it_lists_every_file_of_the_folder():
    sums = _sums()
    assert {name: sums.get(name) for name in ("three.min.js", "LICENSE")} == {"three.min.js": _sha(BUNDLE),
                                                                                "LICENSE": _sha(FOLDER / "LICENSE")}
    assert sums["scripts/studio/three_entry.js"] == _sha(ENTRY)
    assert sorted(p.name for p in FOLDER.iterdir()) == ["LICENSE", "README.md", "three.min.js"]
    inputs = {name for name in sums if name.startswith("<three>/")}             # checked against the files by the rebuild
    assert inputs == {"<three>/build/three.module.js", "<three>/build/three.core.js", "<three>/package.json", "<three>/LICENSE"}
    assert sums["<three>/LICENSE"] == sums["LICENSE"]                            # copied as it is


def test_the_folder_is_named_by_the_bundles_sha256():
    """/static/ serves a versioned vendor file as immutable (server.py `_VENDOR`): new bytes must get a new URL, or a browser
    that cached the old bundle keeps it (the owner's phone, 2026-11-20: "does not provide an export named 'Plane'")."""
    assert FOLDER.name == f"three@0.186.1-{_sha(BUNDLE)[:8]}"


def test_the_readme_records_the_versions_the_command_and_no_local_path():
    text = README.read_text(encoding="utf-8")
    assert "three 0.186.1" in text and "esbuild 0.28.2" in text
    assert COMMAND in text.splitlines()
    for path in (README, BUNDLE):
        found = SECRETS.search(path.read_bytes())
        assert found is None, (path.name, found.group(0)[:12])


def test_the_bundle_fits_its_budget_and_readme_records_the_measurement():
    data = BUNDLE.read_bytes()
    size = len(gzip.compress(data, 9, mtime=0))
    assert size <= BUDGET, size
    assert f"{size:,} bytes gzip -9 (budget {BUDGET:,})" in README.read_text(encoding="utf-8")
    assert f"{len(data):,} bytes minified" in README.read_text(encoding="utf-8")


def test_section_30_4s_names_are_the_entrys_the_readmes_the_bundles_and_the_scenes():
    entry = ENTRY.read_text(encoding="utf-8")
    assert _exports(entry) == NAMES and re.search(r'\}\s*from\s*"three";', entry)
    listed = re.search(r"## Exports\n\n```text\n(.*?)\n```", README.read_text(encoding="utf-8"), re.S).group(1)
    assert listed.splitlines() == NAMES
    assert sorted(_exports(BUNDLE.read_text(encoding="utf-8"))) == sorted(NAMES)
    scene = SCENE_THREE.read_text(encoding="utf-8")
    imported = r'\}\s*from\s*"\.\./vendor/' + re.escape(FOLDER.name) + r'/three\.min\.js";'
    assert _exports(scene) == NAMES and re.search(imported, scene)


def test_the_bundle_evaluates_no_text_and_keeps_threes_mit_notice():
    data = BUNDLE.read_bytes()
    assert not re.search(rb"\beval\s*\(|\bnew\s+Function\b", data)
    assert b"SPDX-License-Identifier: MIT" in data and b"Three.js Authors" in data[-2000:]     # the legal comment, at the end
    notice = (FOLDER / "LICENSE").read_text(encoding="utf-8")
    assert notice.startswith("The MIT License") and "three.js authors" in notice


def test_the_bundle_names_exactly_two_other_origins():
    """Section 30.6: the XHTML namespace and a citation, both strings that are never fetched."""
    assert sorted(set(REMOTE.findall(BUNDLE.read_text(encoding="utf-8")))) == ORIGINS


def test_no_file_of_the_bundle_holds_a_cr_byte():
    for path in (BUNDLE, README, FOLDER / "LICENSE", ENTRY, SCENE_THREE):
        assert b"\r" not in path.read_bytes(), path


def test_only_scene_three_js_imports_the_bundle():
    importers = [p.relative_to(server.STATIC_DIR).as_posix() for p in server.STATIC_DIR.rglob("*.js")
                 if b"three.min.js" in p.read_bytes() or b"three@" in p.read_bytes()]
    assert importers == ["studio/scene/three.js"]


def test_the_recipe_refuses_another_esbuild_or_three(tmp_path):
    recipe = _recipe()
    with pytest.raises(recipe.BuildError, match="0.28.2"):
        recipe.check_esbuild("Python 3.12.0")                                   # what another executable answers
    with pytest.raises(recipe.BuildError, match="0.28.2"):
        recipe.check_esbuild("0.28.20")
    recipe.check_esbuild("0.28.2")
    (tmp_path / "build").mkdir()
    for version in ("0.186.0", "0.186.1-dev"):
        (tmp_path / "package.json").write_text(json.dumps({"name": "three", "version": version}), encoding="utf-8")
        with pytest.raises(recipe.BuildError, match="0.186.1"):
            recipe.check_three(tmp_path / "build")
    (tmp_path / "package.json").write_text(json.dumps({"name": "three", "version": "0.186.1"}), encoding="utf-8")
    recipe.check_three(tmp_path / "build")


def test_a_rebuild_is_byte_identical(tmp_path):
    esbuild, three = os.environ.get("DSA_ESBUILD"), os.environ.get("DSA_THREE_BUILD")
    if not esbuild or not three:
        pytest.skip("DSA_ESBUILD (esbuild 0.28.2) and DSA_THREE_BUILD (three 0.186.1's build folder) are not both set")
    recipe = _recipe()
    recipe.build(Path(esbuild), Path(three), tmp_path)
    for name in ("three.min.js", "LICENSE", "README.md"):
        assert (tmp_path / name).read_bytes() == (FOLDER / name).read_bytes(), name
    sums = _sums()
    for name in ("build/three.module.js", "build/three.core.js", "package.json", "LICENSE"):
        assert sums[f"<three>/{name}"] == _sha(Path(three).parent / name), name
