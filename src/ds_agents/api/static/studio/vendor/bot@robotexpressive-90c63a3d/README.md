# RobotExpressive, merged into one skinned geometry for the studio

Written by `scripts/studio/build_bot.py`; do not edit (L-144). The studio's agent figure: three.js r186 examples/models/gltf/RobotExpressive/RobotExpressive.glb, CC0 1.0 (`LICENSE`
beside it, attribution kept). The recipe parses the GLB as data, puts every vertex in model space at the glTF's rest pose and
merges the 14 meshes into one geometry over one skeleton of 44 bones; `studio/scene/bots.js` reads the two
files by fetch and builds the SkinnedMesh and the clips from them (no GLTFLoader). The scale is not stored: bots.js divides
the procedural figure's height by `bounds` (the rest pose's y extent, model space, y up, the figure faces +z).

- 7214 vertices, 3237 triangles; material classes 0 Grey, 1 Main (the agent's colour), 2 Black
- clips: Idle, Walking, Sitting, Wave, ThumbsUp, No, Yes (the glTF's `weights` channels are dropped)
- the folder name is the first 8 hex of the sha256 of `bot.json`, which carries `bin_sha256`

## Source (sha256)

```text
047f5e5fb3bb6d378bd1df16ca6137f2a596c99b3a1b5690b4020c05aaf6f319  RobotExpressive.glb
```

## Command

Run from the repository root; `<glb>` is the downloaded RobotExpressive.glb.

```text
python scripts/studio/build_bot.py --glb <glb>
```

## Files (sha256)

```text
1b27ce05ec56f53c7c898328d137eed3b251d566aa2b828fa333cf5c43bd1f0a  bot.bin
90c63a3d42b99b749cb20c6af15b80eeada50474e11cdcb29fd3287f87db27b3  bot.json
3c7076bea59bd47deae863274dd806e465e3b8064c42c825f301d34f0b3d8695  LICENSE
```
