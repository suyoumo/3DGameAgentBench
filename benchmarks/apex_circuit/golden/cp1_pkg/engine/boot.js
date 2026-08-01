/**
 * One import for the whole three.js surface the games use.
 *
 * Every game HTML declares this importmap before loading its module:
 *
 *   <script type="importmap">
 *   {"imports": {"three": "/assets/_shared/three/build/three.module.min.js",
 *                "three/addons/": "/assets/_shared/three/jsm/"}}
 *   </script>
 *
 * so the bare specifiers below resolve to the repo's vendored r185 build. Games then do
 *
 *   import { THREE, Engine, Input } from '../engine/index.js';
 *
 * and never touch a CDN — the whole stack is local and version-pinned.
 */
export * as THREE from 'three';

// Loaders
export { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
export { DRACOLoader, DRACO_GLTF_CONFIG } from 'three/addons/loaders/DRACOLoader.js';

// r185 renamed RGBELoader to HDRLoader; the old name is a subclass that logs a deprecation warning
// on construction. Export the real class under both names so no game prints that warning and code
// written against either spelling works.
export { HDRLoader, HDRLoader as RGBELoader } from 'three/addons/loaders/HDRLoader.js';

// Controls
export { PointerLockControls } from 'three/addons/controls/PointerLockControls.js';
export { OrbitControls } from 'three/addons/controls/OrbitControls.js';

// Math / collision
export { Octree } from 'three/addons/math/Octree.js';
export { Capsule } from 'three/addons/math/Capsule.js';
export { ImprovedNoise } from 'three/addons/math/ImprovedNoise.js';

// Geometry helpers
export { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
export * as BufferGeometryUtils from 'three/addons/utils/BufferGeometryUtils.js';
export * as SkeletonUtils from 'three/addons/utils/SkeletonUtils.js';

// Sky / water
export { Sky } from 'three/addons/objects/Sky.js';
export { Water } from 'three/addons/objects/Water.js';

// Post-processing
export { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
export { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
export { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
export { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
export { SMAAPass } from 'three/addons/postprocessing/SMAAPass.js';
export { ShaderPass } from 'three/addons/postprocessing/ShaderPass.js';
export { VignetteShader } from 'three/addons/shaders/VignetteShader.js';

/**
 * Path the Draco decoder is vendored at, for `dracoLoader.setDecoderPath(DRACO_PATH)`.
 *
 * r185's `DRACOLoader` already defaults to a decoder resolved against its own module URL, and
 * exports `DRACO_GLTF_CONFIG` (re-exported above) with explicit js/wasm URLs — either works. This
 * absolute path is kept because it is the one the repo's importmap guarantees is reachable.
 */
export const DRACO_PATH = '/assets/_shared/three/jsm/libs/draco/gltf/';

/** three.js revision this engine is written against. */
export const THREE_VERSION = 185;
