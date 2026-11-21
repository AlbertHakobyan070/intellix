// studio/scene/three.js: the only importer of three's bundle (docs/contracts/M7.md section 30.4; ADR-0017 Decision 2).
// It re-exports the bundle's whole export list, 37 names (scripts/studio/three_entry.js); the scene's modules import three
// from here, so the bundle's versioned path is written once.
export { WebGLRenderer, Scene, OrthographicCamera, Group, Mesh, InstancedMesh, InstancedBufferAttribute, BufferGeometry,
  BufferAttribute, BoxGeometry, CylinderGeometry, IcosahedronGeometry, TorusGeometry, PlaneGeometry, EdgesGeometry,
  LineSegments, LineBasicMaterial, MeshLambertMaterial, MeshBasicMaterial, HemisphereLight, DirectionalLight, Color,
  Matrix4, Plane, Vector3, Vector2, LatheGeometry, SphereGeometry, CircleGeometry,
  SkinnedMesh, Skeleton, Bone, AnimationMixer, AnimationClip, QuaternionKeyframeTrack, VectorKeyframeTrack,
  LoopOnce } from "../vendor/three@0.186.1-263ea709/three.min.js";
