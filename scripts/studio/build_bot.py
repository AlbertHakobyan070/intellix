"""Build the studio's bot asset from three.js r186's RobotExpressive.glb (L-144; docs/contracts/M7.md section 30.4).

Usage: python scripts/studio/build_bot.py --glb PATH [--out DIR]

Contract:
- The GLB (CC0 1.0, Tomas Laulhe / Quaternius; three.js r186 examples/models/gltf/RobotExpressive) is parsed as data: its
  JSON and BIN chunks by struct and json, nothing executed, nothing downloaded. The build refuses unless its sha256 starts
  GLB_SHA_PREFIX.
- All 14 meshes become ONE skinned geometry over ONE skeleton: every non-mesh node under the armature that is a joint or holds
  one, depth first, the armature node first. Each vertex is put in model space at the glTF's rest pose (the armature's
  rotation and scale 100 included): a skinned primitive through its skin's matrices, a rigid mesh by its node's world matrix
  and bound to its parent bone with weight 1. The skeleton's inverse bind matrices are recomputed from that rest pose.
- Writes into `static/studio/vendor/bot@robotexpressive-<the first 8 hex of the sha256 of bot.json>/` (or `--out`; the folder's
  name changes with its bytes because /static/ serves a versioned vendor file as `immutable`, server.py `_VENDOR`; bot.json
  carries bin_sha256, so the name covers bot.bin too): `bot.bin` (the magic DSAB, then little-endian typed arrays),
  `bot.json` (their offsets, lengths and types, the bones, the seven clips' tracks, the materials' base colours, the rest
  bounds), `LICENSE` and `README.md`. Any other `bot@*` folder under the vendor folder is removed.
- Only math's +, -, *, / and sqrt are used on doubles and every stored float is a float32: the same GLB gives the same bytes
  (tests/studio/test_bot_asset.py rebuilds and compares). The glTF's `weights` channels (morph targets) are not kept: the
  meshes carry no targets.
- bot.json: "scale" is not stored; the scene computes it from "bounds" (the rest pose's min and max, model space, y up, the
  figure faces +z) and the engine's figure height.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import struct
import sys
from math import sqrt
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VENDOR = Path("src/ds_agents/api/static/studio/vendor")
GLB_SHA_PREFIX = "047f5e5f"
CLIPS = ("Idle", "Walking", "Sitting", "Wave", "ThumbsUp", "No", "Yes")
MATERIALS = ("Grey", "Main", "Black")  # the material classes 0, 1, 2
FOLDER = "bot@robotexpressive-"
SOURCE = "three.js r186 examples/models/gltf/RobotExpressive/RobotExpressive.glb"
LICENSE = """\
Creative Commons Zero v1.0 Universal (CC0 1.0), public domain dedication

Source: RobotExpressive.glb, three.js r186, examples/models/gltf/RobotExpressive
Author: Tomas Laulhe (Quaternius), https://quaternius.com
Licence: https://creativecommons.org/publicdomain/zero/1.0/

To the extent possible under law, the person who associated CC0 with this work has waived all copyright and related or
neighbouring rights to it. You can copy, modify, distribute and perform the work, even for commercial purposes, all without
asking permission. The files beside this one are derived from the work (the meshes merged into one skinned geometry over one
skeleton, the clips Idle, Walking, Sitting, Wave, ThumbsUp, No and Yes kept) by scripts/studio/build_bot.py.
"""
MAGIC = b"DSAB"  # bot.bin's first four bytes: tests/api/test_static.py's binary rule reads them
COMPONENTS = {5120: ("b", 1), 5121: ("B", 1), 5122: ("h", 2), 5123: ("H", 2), 5125: ("I", 4), 5126: ("f", 4)}
WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


class BuildError(RuntimeError):
    """The GLB is not the pinned one, or is not shaped as this recipe expects."""


# --- the GLB ---------------------------------------------------------------------------------------------------------------

def read_glb(data: bytes) -> tuple[dict, bytes]:
    magic, version, length = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF" or version != 2 or length != len(data):
        raise BuildError("not a glTF 2 binary")
    chunks, at = {}, 12
    while at < length:
        size, kind = struct.unpack_from("<I4s", data, at)
        chunks[kind] = data[at + 8:at + 8 + size]
        at += 8 + size
    return json.loads(chunks[b"JSON"]), chunks[b"BIN\x00"]


class Gltf:
    def __init__(self, data: bytes):
        self.j, self.bin = read_glb(data)

    def accessor(self, i: int) -> list[tuple]:
        a = self.j["accessors"][i]
        view = self.j["bufferViews"][a["bufferView"]]
        fmt, size = COMPONENTS[a["componentType"]]
        width = WIDTH[a["type"]]
        stride = view.get("byteStride") or size * width
        base = view.get("byteOffset", 0) + a.get("byteOffset", 0)
        return [struct.unpack_from(f"<{width}{fmt}", self.bin, base + k * stride) for k in range(a["count"])]


# --- 4x4 matrices, column-major lists of 16 --------------------------------------------------------------------------------

IDENT = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]


def mul(a: list[float], b: list[float]) -> list[float]:
    return [sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4)) for c in range(4) for r in range(4)]


def trs(t, r, s) -> list[float]:
    x, y, z, w = r
    xx, yy, zz, xy, xz, yz, wx, wy, wz = x * x, y * y, z * z, x * y, x * z, y * z, w * x, w * y, w * z
    return [(1 - 2 * (yy + zz)) * s[0], 2 * (xy + wz) * s[0], 2 * (xz - wy) * s[0], 0,
            2 * (xy - wz) * s[1], (1 - 2 * (xx + zz)) * s[1], 2 * (yz + wx) * s[1], 0,
            2 * (xz + wy) * s[2], 2 * (yz - wx) * s[2], (1 - 2 * (xx + yy)) * s[2], 0, t[0], t[1], t[2], 1.0]


def inverse(m: list[float]) -> list[float]:
    """Gauss-Jordan with partial pivoting on a column-major 4x4."""
    a = [[m[c * 4 + r] for c in range(4)] + [1.0 if r == k else 0.0 for k in range(4)] for r in range(4)]
    for col in range(4):
        pivot = max(range(col, 4), key=lambda r: abs(a[r][col]))
        if a[pivot][col] == 0:
            raise BuildError("a singular matrix")
        a[col], a[pivot] = a[pivot], a[col]
        p = a[col][col]
        a[col] = [v / p for v in a[col]]
        for r in range(4):
            if r != col:
                f = a[r][col]
                a[r] = [v - f * u for v, u in zip(a[r], a[col], strict=True)]
    return [a[r][4 + c] for c in range(4) for r in range(4)]


def point(m: list[float], p) -> tuple[float, float, float]:
    return tuple(m[r] * p[0] + m[4 + r] * p[1] + m[8 + r] * p[2] + m[12 + r] for r in range(3))


def direction(m: list[float], n) -> tuple[float, float, float]:
    """A normal under the matrix's inverse transpose, normalised."""
    i = inverse(m)
    v = tuple(i[r * 4] * n[0] + i[r * 4 + 1] * n[1] + i[r * 4 + 2] * n[2] for r in range(3))  # (M^-1)^T n
    k = sqrt(sum(c * c for c in v)) or 1.0
    return v[0] / k, v[1] / k, v[2] / k


# --- the merge --------------------------------------------------------------------------------------------------------------

def local(node: dict) -> list[float]:
    return trs(node.get("translation", (0, 0, 0)), node.get("rotation", (0, 0, 0, 1)), node.get("scale", (1, 1, 1)))


def build_parts(g: Gltf) -> dict:
    """The bones, the merged vertices and the clips, as plain Python values."""
    nodes = g.j["nodes"]
    parent = {c: p for p, n in enumerate(nodes) for c in n.get("children", [])}
    world = {}

    def walk(i: int, above: list[float]) -> None:
        world[i] = mul(above, local(nodes[i]))
        for c in nodes[i].get("children", []):
            walk(c, world[i])

    for root in g.j["scenes"][g.j["scene"]]["nodes"]:
        walk(root, IDENT)
    joints = {n for s in g.j["skins"] for n in s["joints"]}

    def holds(i: int) -> bool:
        return i in joints or any(holds(c) for c in nodes[i].get("children", []) if "mesh" not in nodes[c])

    (armature,) = [i for i, n in enumerate(nodes) if n["name"] == "RobotArmature"]
    order: list[int] = []

    def collect(i: int) -> None:
        order.append(i)
        for c in nodes[i].get("children", []):
            if "mesh" not in nodes[c] and holds(c):
                collect(c)

    collect(armature)
    bone = {n: k for k, n in enumerate(order)}
    names = [nodes[n]["name"] for n in order]
    if len(set(names)) != len(names) or not joints <= set(order):
        raise BuildError("bone names are not unique, or a joint is outside the armature")
    bones = [{"name": names[k], "parent": bone[parent[n]] if k else -1} for k, n in enumerate(order)]
    rest = [(nodes[n].get("translation", (0, 0, 0)), nodes[n].get("rotation", (0, 0, 0, 1)), nodes[n].get("scale", (1, 1, 1)))
            for n in order]
    ibm = [inverse(world[n]) for n in order]
    classes = {i: MATERIALS.index(m["name"]) for i, m in enumerate(g.j["materials"])}

    pos, nor, skin_i, skin_w, cls, idx = [], [], [], [], [], []

    def emit(p, n, joint, weight, material, indices) -> None:
        base = len(pos)
        for k in range(len(p)):
            pos.append(p[k])
            nor.append(n[k])
            skin_i.append(joint[k])
            skin_w.append(weight[k])
            cls.append(material)
        idx.extend(base + i[0] for i in indices)

    for ni, node in enumerate(nodes):
        if "mesh" not in node:
            continue
        for prim in g.j["meshes"][node["mesh"]]["primitives"]:
            a = prim["attributes"]
            p, n = g.accessor(a["POSITION"]), g.accessor(a["NORMAL"])
            material, indices = classes[prim["material"]], g.accessor(prim["indices"])
            if "skin" in node:
                skin = g.j["skins"][node["skin"]]
                ibms = g.accessor(skin["inverseBindMatrices"])
                links = [bone[j] for j in skin["joints"]]
                mats = [mul(world[n], list(m)) for n, m in zip(skin["joints"], ibms, strict=True)]  # world x file inverse bind
                ji, jw = g.accessor(a["JOINTS_0"]), g.accessor(a["WEIGHTS_0"])
                pp, nn = [], []
                for k in range(len(p)):
                    m = [sum(jw[k][s] * mats[ji[k][s]][e] for s in range(4)) for e in range(16)]
                    pp.append(point(m, p[k]))  # the spec: the mesh node's own transform is ignored
                    nn.append(direction(m, n[k]))
                total = [sum(w) for w in jw]  # normalised, as three's GLTFLoader does: some of the file's rows are off by a few %
                if min(total) <= 0:
                    raise BuildError(f"mesh {node['name']} has a vertex with no skin weight")
                weights = [tuple(x / t for x in w) for w, t in zip(jw, total, strict=True)]
                emit(pp, nn, [tuple(links[s] for s in j) for j in ji], weights, material, indices)
            else:
                up = parent[ni]
                if up not in bone:
                    raise BuildError(f"rigid mesh {node['name']} hangs under a node that is not a bone")
                emit([point(world[ni], v) for v in p], [direction(world[ni], v) for v in n], [(bone[up], 0, 0, 0)] * len(p),
                     [(1.0, 0.0, 0.0, 0.0)] * len(p), material, indices)

    clips = []
    for name in CLIPS:
        (anim,) = [a for a in g.j["animations"] if a["name"] == name]
        tracks = []
        for ch in anim["channels"]:
            target, path = ch["target"]["node"], ch["target"]["path"]
            if path == "weights":
                continue
            if target not in bone:
                raise BuildError(f"clip {name} animates {nodes[target]['name']}, which is not a bone")
            s = anim["samplers"][ch["sampler"]]
            if s["interpolation"] != "LINEAR":
                raise BuildError(f"clip {name}: {s['interpolation']} is not LINEAR")
            tracks.append({"bone": bone[target], "path": path, "times": [t[0] for t in g.accessor(s["input"])],
                           "values": [c for v in g.accessor(s["output"]) for c in v]})
        clips.append({"name": name, "tracks": tracks})
    colours = [g.j["materials"][i]["pbrMetallicRoughness"]["baseColorFactor"][:3] for i in range(3)]
    return {"bones": bones, "rest": rest, "ibm": ibm, "pos": pos, "nor": nor, "skin_i": skin_i, "skin_w": skin_w, "cls": cls,
            "idx": idx, "clips": clips, "colours": colours}


# --- the files ---------------------------------------------------------------------------------------------------------------

def f32(x: float) -> float:
    return struct.unpack("<f", struct.pack("<f", x))[0]


def encode(parts: dict) -> tuple[bytes, dict]:
    """bot.bin's bytes and bot.json's body (without bin_sha256)."""
    out = bytearray(MAGIC)
    where: dict[str, dict] = {}

    def put(key: str, fmt: str, values, kind: str):
        while len(out) % 4:
            out.append(0)
        flat = [c for v in values for c in (v if isinstance(v, (tuple, list)) else (v,))]
        at = len(out)
        out.extend(struct.pack(f"<{len(flat)}{fmt}", *flat))
        entry = {"offset": at, "count": len(flat), "type": kind}
        if key:
            where[key] = entry
        return entry

    put("position", "f", parts["pos"], "float32")
    put("normal", "f", parts["nor"], "float32")
    put("skinIndex", "B", parts["skin_i"], "uint8")
    put("skinWeight", "f", parts["skin_w"], "float32")
    put("material", "B", parts["cls"], "uint8")
    put("index", "H", parts["idx"], "uint16")
    put("rest", "f", [c for t, r, s in parts["rest"] for c in (*t, *r, *s)], "float32")  # per bone: t(3) r(4) s(3)
    put("inverseBind", "f", [c for m in parts["ibm"] for c in m], "float32")  # per bone: 16, column-major
    clips = []
    for clip in parts["clips"]:
        tracks = [{"bone": t["bone"], "path": t["path"], "times": put("", "f", t["times"], "float32"),
                   "values": put("", "f", t["values"], "float32")} for t in clip["tracks"]]
        clips.append({"name": clip["name"], "duration": f32(max(t["times"][-1] for t in clip["tracks"])), "tracks": tracks})
    lo = [min(f32(p[a]) for p in parts["pos"]) for a in range(3)]
    hi = [max(f32(p[a]) for p in parts["pos"]) for a in range(3)]
    body = {"format": 1, "vertices": len(parts["pos"]), "triangles": len(parts["idx"]) // 3, "arrays": where,
            "bones": parts["bones"], "clips": clips,
            "bounds": {"min": [round(v, 6) for v in lo], "max": [round(v, 6) for v in hi]},
            "colours": {"grey": [round(c, 6) for c in parts["colours"][0]], "black": [round(c, 6) for c in parts["colours"][2]]}}
    return bytes(out), body


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def readme(glb_sha: str, sums: str, command: str, body: dict) -> str:
    return f"""\
# RobotExpressive, merged into one skinned geometry for the studio

Written by `scripts/studio/build_bot.py`; do not edit (L-144). The studio's agent figure: {SOURCE}, CC0 1.0 (`LICENSE`
beside it, attribution kept). The recipe parses the GLB as data, puts every vertex in model space at the glTF's rest pose and
merges the 14 meshes into one geometry over one skeleton of {len(body['bones'])} bones; `studio/scene/bots.js` reads the two
files by fetch and builds the SkinnedMesh and the clips from them (no GLTFLoader). The scale is not stored: bots.js divides
the procedural figure's height by `bounds` (the rest pose's y extent, model space, y up, the figure faces +z).

- {body['vertices']} vertices, {body['triangles']} triangles; material classes 0 Grey, 1 Main (the agent's colour), 2 Black
- clips: {', '.join(c['name'] for c in body['clips'])} (the glTF's `weights` channels are dropped)
- the folder name is the first 8 hex of the sha256 of `bot.json`, which carries `bin_sha256`

## Source (sha256)

```text
{glb_sha}  RobotExpressive.glb
```

## Command

Run from the repository root; `<glb>` is the downloaded RobotExpressive.glb.

```text
{command}
```

## Files (sha256)

```text
{sums}
```
"""


def build(glb: Path, out: Path) -> Path:
    """Writes bot.bin, bot.json, LICENSE and README.md into `out`; the folder."""
    data = glb.read_bytes()
    glb_sha = sha(data)
    if not glb_sha.startswith(GLB_SHA_PREFIX):
        raise BuildError(f"the GLB's sha256 starts {glb_sha[:8]}, not {GLB_SHA_PREFIX}")
    binary, body = encode(build_parts(Gltf(data)))
    body = {**body, "bin_sha256": sha(binary), "source_sha256": glb_sha}
    text = json.dumps(body, indent=1, sort_keys=True) + "\n"
    out.mkdir(parents=True, exist_ok=True)
    files = {"bot.bin": binary, "bot.json": text.encode(), "LICENSE": LICENSE.encode()}
    for name, content in files.items():
        (out / name).write_bytes(content)
    sums = "\n".join(f"{sha(c)}  {n}" for n, c in files.items())
    command = "python scripts/studio/build_bot.py --glb <glb>"
    (out / "README.md").write_text(readme(glb_sha, sums, command, body), encoding="utf-8", newline="\n")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--glb", required=True, help="RobotExpressive.glb (three.js r186)")
    parser.add_argument("--out", help=f"the output folder (default: {VENDOR.as_posix()}/{FOLDER}<sha256 of bot.json[:8]>)")
    args = parser.parse_args(argv)
    if args.out:
        final = build(Path(args.glb), Path(args.out))
    else:
        vendor = ROOT / VENDOR
        stage = build(Path(args.glb), vendor / "bot@new")
        final = vendor / f"{FOLDER}{sha((stage / 'bot.json').read_bytes())[:8]}"
        for old in vendor.glob("bot@*"):
            if old != stage:
                shutil.rmtree(old)
        stage.rename(final)
    sys.stdout.write(f"{final.name} {sum(f.stat().st_size for f in final.iterdir())} bytes\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
