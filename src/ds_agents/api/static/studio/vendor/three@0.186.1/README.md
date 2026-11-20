# three 0.186.1, tree-shaken for the studio

Written by `scripts/studio/build_three.py`; do not edit (docs/contracts/M7.md section 30.4; ADR-0017 Decision 2). The
studio's renderer: one ES module of the names below, bundled offline by esbuild 0.28.2 from three 0.186.1's npm build
(MIT: `LICENSE` beside it, the notice kept at the end of the bundle). `studio/scene/three.js` is its only importer. A name
is added only with a new measurement under 160 KB gzip recorded here.

- three 0.186.1
- esbuild 0.28.2
- 550,765 bytes minified
- 137,568 bytes gzip -9 (budget 160,000)

## Command

Run from the repository root; `<esbuild>` is esbuild's executable and `<three>` three's npm package folder.

```text
<esbuild> scripts/studio/three_entry.js --bundle --format=esm --minify --legal-comments=eof --log-level=warning --alias:three=<three>/build/three.module.js --outfile=src/ds_agents/api/static/studio/vendor/three@0.186.1/three.min.js
```

## Inputs (sha256)

```text
9052042d676cb0fdc1ddfefe193053f34b7ac0513a616fdac4535d49987812ea  <three>/build/three.module.js
9edde002b066a9a05676a6127f67735b62baf399bdea529f2f7e31657da769e6  <three>/build/three.core.js
f9c474a27c920b9435353a6235968f4453436bee0444fac7e5fd289c8fa463de  <three>/package.json
8b378ebe60e2fe500158cb0ac71cb5e8b7d92953c2abcc63a0eb90499653b5bc  <three>/LICENSE
21775dc345e2199121adbe2ca7f9c193dbe25a0be87e66b3a75fa507a57b2dd5  scripts/studio/three_entry.js
```

## Files (sha256)

```text
971c20cfabc2ad168d04f8db021f14b37e97c6cf1224e1e4c5dc4b79e3513445  three.min.js
8b378ebe60e2fe500158cb0ac71cb5e8b7d92953c2abcc63a0eb90499653b5bc  LICENSE
```

## Exports

```text
WebGLRenderer
Scene
OrthographicCamera
Group
Mesh
InstancedMesh
InstancedBufferAttribute
BufferGeometry
BufferAttribute
BoxGeometry
CylinderGeometry
IcosahedronGeometry
TorusGeometry
PlaneGeometry
EdgesGeometry
LineSegments
LineBasicMaterial
MeshLambertMaterial
MeshBasicMaterial
HemisphereLight
DirectionalLight
Color
Matrix4
Plane
Vector3
Vector2
LatheGeometry
SphereGeometry
CircleGeometry
```
