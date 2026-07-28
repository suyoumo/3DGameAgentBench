/**
 * Arena boot shim — the one line an app needs to get Three.js + the Arena engine ready.
 *
 *   <script type="importmap">
 *   {"imports": {"three": "/assets/_shared/three/build/three.module.min.js",
 *                "three/addons/": "/assets/_shared/three/jsm/"}}
 *   </script>
 *   <script type="module">
 *     import { THREE, Arena } from '/assets/_shared/arena-boot.js';
 *     // THREE, Arena, window.THREE and window.Arena are all ready here.
 *   </script>
 *
 * Why this file exists: three.js dropped the UMD `three.min.js` build at r161 and moved all
 * addons to ES modules that import the bare specifier 'three'. So a modern version cannot be
 * loaded with plain <script src> tags the way r128 was. This module does the ESM imports,
 * republishes everything on the global `THREE` (which arena-engine.js and most model-written
 * code expect), and only then loads the engine — so by the time the importing module's next
 * line runs, both globals exist and nothing has to be wrapped in a load listener.
 *
 * The engine is injected as a classic <script>, not import()ed, so it keeps classic-script
 * semantics exactly as it had when it was a <script src> tag.
 */

import * as THREE_NS from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { DRACOLoader } from 'three/addons/loaders/DRACOLoader.js';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

export const THREE_VERSION = '185';

// ES module namespace objects are non-extensible by spec, so the loaders cannot be attached to
// the imported namespace directly; attach them to a writable copy instead. The copy is what gets
// exported AND what goes on window.THREE — if they were different objects, `THREE.GLTFLoader`
// would be undefined for module code while working for the classic-script engine.
const G = Object.isFrozen(THREE_NS) || !Object.isExtensible(THREE_NS)
    ? Object.assign(Object.create(null), THREE_NS)
    : THREE_NS;

G.GLTFLoader = G.GLTFLoader || GLTFLoader;
G.DRACOLoader = G.DRACOLoader || DRACOLoader;
G.OrbitControls = G.OrbitControls || OrbitControls;

export const THREE = G;

window.THREE = G;
window.GLTFLoader = GLTFLoader;
window.DRACOLoader = DRACOLoader;
window.OrbitControls = OrbitControls;

// Where the engine should read Draco decoders from. Vendored alongside three itself, so the
// decoder version always matches the GLTFLoader that consumes it.
window.__arena_draco_path = '/assets/_shared/three/jsm/libs/draco/gltf/';
window.__arena_three_version = THREE_VERSION;

/** Load a classic script and resolve when it has executed. */
function loadClassicScript(src) {
    return new Promise((resolve, reject) => {
        const existing = document.querySelector(`script[data-arena-src="${src}"]`);
        if (existing) { resolve(); return; }
        const s = document.createElement('script');
        s.src = src;
        s.async = false;
        s.dataset.arenaSrc = src;
        s.onload = () => resolve();
        s.onerror = () => reject(new Error(`arena-boot: failed to load ${src}`));
        document.head.appendChild(s);
    });
}

if (!window.Arena) {
    await loadClassicScript('/assets/_shared/arena-engine.js');
}
if (!window.Arena) {
    throw new Error('arena-boot: /assets/_shared/arena-engine.js loaded but did not define window.Arena');
}

export const Arena = window.Arena;
export { GLTFLoader, DRACOLoader, OrbitControls };
export default { THREE: G, Arena, THREE_VERSION };
