"""The studio's bot asset (L-144; scripts/studio/build_bot.py; studio/scene/bots.js).

- Always: exactly one committed `vendor/bot@robotexpressive-<sha8>/`, its name the first 8 hex of the sha256 of bot.json;
  README.md's sums equal the files and name the source GLB's sha256; LICENSE is CC0 1.0 with the author's attribution; bot.json
  holds exactly the seven clips the scene uses; every typed array lies inside bot.bin, bot.bin's sha256 is bot.json's, every
  skin index is under the bone count, every vertex's weights sum to 1, every triangle index is a vertex, the bones are parent
  first and uniquely named; the recipe refuses a file that is not the pinned GLB. Since 2026-12-05 (AGENT_STUDIO.md section
  17) the scene draws its own procedural bots: no studio module reads this folder; it stays committed only until
  tests/api/test_static.py stops requiring a bot.bin, then it is retired with this module.
- With `DSA_BOT_GLB` (three.js r186's RobotExpressive.glb): a rebuild by `scripts/studio/build_bot.py` is byte-identical,
  twice over; skipped with that reason otherwise.
"""
import hashlib
import importlib.util
import json
import os
import re
import struct
from pathlib import Path

import pytest

from ds_agents.api import server

ROOT = Path(__file__).resolve().parents[2]
STUDIO = server.STATIC_DIR / "studio"
(FOLDER,) = sorted((STUDIO / "vendor").glob("bot@*"))                            # exactly one committed asset
META = json.loads((FOLDER / "bot.json").read_text(encoding="utf-8"))
BIN = (FOLDER / "bot.bin").read_bytes()
CLIPS = ["Idle", "Walking", "Sitting", "Wave", "ThumbsUp", "No", "Yes"]
SIZE = {"float32": 4, "uint8": 1, "uint16": 2}
FORMAT = {"float32": "f", "uint8": "B", "uint16": "H"}
FILES = ("bot.bin", "bot.json", "LICENSE")
GLB = os.environ.get("DSA_BOT_GLB")


def _recipe():
    spec = importlib.util.spec_from_file_location("build_bot", ROOT / "scripts" / "studio" / "build_bot.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _array(name: str) -> tuple:
    a = META["arrays"][name]
    return struct.unpack_from(f"<{a['count']}{FORMAT[a['type']]}", BIN, a["offset"])


def test_the_folder_is_named_by_the_sha_of_bot_json():
    assert FOLDER.name == f"bot@robotexpressive-{_sha((FOLDER / 'bot.json').read_bytes())[:8]}"
    assert sorted(p.name for p in FOLDER.iterdir()) == sorted([*FILES, "README.md"])


def test_readme_sums_equal_the_files_and_name_the_source():
    text = (FOLDER / "README.md").read_text(encoding="utf-8")
    sums = dict((name, digest) for digest, name in re.findall(r"^([0-9a-f]{64})  (\S+)$", text, re.M))
    assert {name: _sha((FOLDER / name).read_bytes()) for name in FILES}.items() <= sums.items()
    assert sums["RobotExpressive.glb"] == META["source_sha256"] and META["source_sha256"].startswith("047f5e5f")
    assert META["bin_sha256"] == _sha(BIN)
    assert "\r" not in text and not re.search(r"[A-Za-z]:[\\/]", text)               # no CR, no local path: served unsigned


def test_the_licence_is_cc0_with_the_attribution():
    text = (FOLDER / "LICENSE").read_text(encoding="utf-8")
    assert "CC0 1.0" in text and "creativecommons.org/publicdomain/zero/1.0" in text
    assert "Laulh" in text and "Quaternius" in text and "RobotExpressive" in text


def test_it_holds_exactly_the_seven_clips_the_scene_uses():
    assert [c["name"] for c in META["clips"]] == CLIPS
    bones = len(META["bones"])
    for clip in META["clips"]:
        assert clip["tracks"] and clip["duration"] > 0
        for t in clip["tracks"]:
            assert 0 < t["bone"] < bones and t["path"] in ("translation", "rotation", "scale")
            n = t["times"]["count"]
            assert t["values"]["count"] == n * (4 if t["path"] == "rotation" else 3)


def test_every_array_lies_inside_the_bin_and_the_counts_agree():
    n = META["vertices"]
    want = {"position": 3 * n, "normal": 3 * n, "skinIndex": 4 * n, "skinWeight": 4 * n, "material": n,
            "index": 3 * META["triangles"], "rest": 10 * len(META["bones"]), "inverseBind": 16 * len(META["bones"])}
    assert {k: META["arrays"][k]["count"] for k in want} == want
    arrays = [*META["arrays"].values(), *(t[k] for c in META["clips"] for t in c["tracks"] for k in ("times", "values"))]
    for a in arrays:
        assert a["offset"] % SIZE[a["type"]] == 0 and a["offset"] + a["count"] * SIZE[a["type"]] <= len(BIN), a


def test_skin_indices_weights_materials_and_triangles_are_in_range():
    n, bones = META["vertices"], len(META["bones"])
    assert max(_array("skinIndex")) < bones
    weights = _array("skinWeight")
    assert all(abs(sum(weights[4 * i:4 * i + 4]) - 1) < 1e-3 for i in range(n))
    assert set(_array("material")) == {0, 1, 2}
    assert max(_array("index")) < n and META["triangles"] * 3 == len(_array("index"))
    assert all(abs(c) < 10 for c in _array("position"))                                # model space, about 4.4 u tall
    lo, hi = META["bounds"]["min"][1], META["bounds"]["max"][1]
    assert -0.1 < lo < 0.1 and 4 < hi < 5


def test_the_bones_are_parent_first_and_uniquely_named():
    bones = META["bones"]
    assert bones[0]["parent"] == -1 and all(0 <= b["parent"] < i for i, b in enumerate(bones) if i)
    sane = [re.sub(r"[^\w-]", "_", b["name"]) for b in bones]                        # bots.js's track node names
    assert len(set(sane)) == len(sane)


def test_no_studio_module_reads_this_folder_any_more():
    readers = [p.name for p in STUDIO.rglob("*.js") if "vendor" not in p.parts and "bot@" in p.read_text(encoding="utf-8")]
    assert readers == []


def test_the_recipe_refuses_a_file_that_is_not_the_pinned_glb(tmp_path):
    recipe = _recipe()
    bad = tmp_path / "other.glb"
    bad.write_bytes(b"glTF" + b"\x00" * 60)
    with pytest.raises(recipe.BuildError, match="sha256"):
        recipe.build(bad, tmp_path / "out")


@pytest.mark.skipif(not GLB, reason="DSA_BOT_GLB (three.js r186's RobotExpressive.glb) is not set")
def test_a_rebuild_is_byte_identical_twice_over(tmp_path):
    recipe = _recipe()
    for run in ("a", "b"):
        recipe.build(Path(GLB), tmp_path / run)
        for name in (*FILES, "README.md"):
            assert (tmp_path / run / name).read_bytes() == (FOLDER / name).read_bytes(), (run, name)
