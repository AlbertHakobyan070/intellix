// The three bundle's entry (docs/contracts/M7.md section 30.4's export list; ADR-0017 Decision 2). "three" is three
// 0.186.1's build/three.module.js, by scripts/studio/build_three.py's --alias. A name is added only with a new measurement
// under 160 KB gzip recorded in the bundle's README.md. L-144 added the last eight (the bots: a skinned mesh and a mixer per agent,
// no GLTFLoader).
export { WebGLRenderer, Scene, OrthographicCamera, Group, Mesh, InstancedMesh, InstancedBufferAttribute, BufferGeometry,
  BufferAttribute, BoxGeometry, CylinderGeometry, IcosahedronGeometry, TorusGeometry, PlaneGeometry, EdgesGeometry,
  LineSegments, LineBasicMaterial, MeshLambertMaterial, MeshBasicMaterial, HemisphereLight, DirectionalLight, Color,
  Matrix4, Plane, Vector3, Vector2, LatheGeometry, SphereGeometry, CircleGeometry,
  SkinnedMesh, Skeleton, Bone, AnimationMixer, AnimationClip, QuaternionKeyframeTrack, VectorKeyframeTrack,
  LoopOnce } from "three";
