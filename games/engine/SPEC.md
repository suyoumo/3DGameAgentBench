# Arcade Engine — API contract

Shared foundation for the games in `games/`. Written against **three.js r185**, vendored at
`/assets/_shared/three/`. Plain ES modules, no build step, no CDN, no globals.

Every module here is authored against this document. **Signatures are binding** — the games are
written against them in parallel, so a rename or an extra required argument breaks another file
you cannot see. Add optional options-bag keys freely; never change what already exists.

## Ground rules

- ES modules only. `import { THREE } from './boot.js'` — never `import * as THREE from 'three'`
  directly in a module other than `boot.js`, so the three.js surface stays in one place.
- No top-level side effects except `class`/`const` declarations. Constructors may touch the DOM;
  module bodies may not.
- Everything that allocates per frame (vectors, quaternions, raycasters) uses module-level scratch
  objects. A game runs at 60 Hz with hundreds of entities — per-frame `new THREE.Vector3()` in a
  hot path is a defect, not a style preference.
- Every class that creates GPU resources or DOM nodes exposes `dispose()`.
- `console.error`/`console.warn` are reserved for genuine faults. The games are screenshot-verified
  with a "zero console errors" gate, so a missing optional texture must degrade silently.
- Units: metres, seconds, radians. +Y is up. Vehicles and characters face **-Z** at yaw 0 (three.js
  convention, matches the repo's GLB assets).
- JSDoc every public method with one line on *why* it exists, not just what it takes.

## Files

| file | owns |
|---|---|
| `boot.js` | three.js + addon re-exports (**already written — do not modify**) |
| `core.js` | `Engine` — renderer, scene, camera, post chain, loop, adaptive quality |
| `input.js` | `Input` — keyboard/mouse/pointer-lock/gamepad, action bindings |
| `assets.js` | `AssetKit` — GLB/texture/HDRI loading, PBR material assembly, caching |
| `world.js` | `SkySystem`, ground/terrain/scatter builders |
| `physics.js` | `WorldCollider`, `CharacterController`, `Vehicle` |
| `ai.js` | `NavGrid`, `FSM`, steering + line-of-sight + cover helpers |
| `ui.js` | `HUD`, `Minimap`, `LoadingScreen`, `Screen` |
| `fx.js` | `FXKit` — pooled particles, tracers, decals, explosions |
| `audio.js` | `AudioKit` — fully procedural WebAudio SFX and music |
| `index.js` | barrel re-export of all of the above (**written last, by the seam pass**) |

---

## core.js

```js
export const FIXED_DT = 1 / 60;

export class Engine {
  /**
   * @param {object} [opts]
   * @param {HTMLElement} [opts.container=document.body]
   * @param {number} [opts.fov=70]
   * @param {number} [opts.near=0.1]
   * @param {number} [opts.far=2000]
   * @param {'high'|'medium'|'low'|'off'} [opts.shadows='high']
   * @param {boolean} [opts.bloom=true]
   * @param {number} [opts.bloomStrength=0.35]
   * @param {number} [opts.bloomThreshold=0.85]
   * @param {boolean} [opts.vignette=true]
   * @param {number} [opts.exposure=1.0]
   * @param {number} [opts.pixelRatioCap=2]
   * @param {boolean} [opts.adaptiveQuality=true]
   */
  constructor(opts = {}) {}

  // Live objects — read freely, replace never.
  scene;              // THREE.Scene
  camera;             // THREE.PerspectiveCamera
  renderer;           // THREE.WebGLRenderer  (ACESFilmic, SRGBColorSpace out, PCFSoft shadows)
  composer;           // THREE.EffectComposer | null when post is off
  sunLight;           // THREE.DirectionalLight — the one shadow caster; SkySystem drives it
  hemiLight;          // THREE.HemisphereLight — cheap ambient fill
  clock;              // THREE.Clock
  stats;              // {fps, ms, frame, drawCalls, triangles} — refreshed every frame
  elapsed;            // seconds since start(), excludes paused time
  quality;            // {level:'ultra'|'high'|'medium'|'low', pixelRatio, shadowMapSize, bloom}

  /** Variable-step callback: everything that reads input or drives visuals. */
  onUpdate(fn) {}     // fn(dt, elapsed) — dt already clamped to <= 0.1 s
  /** Fixed-step callback at exactly FIXED_DT, accumulator-driven, max 5 catch-up steps. */
  onFixed(fn) {}      // fn(FIXED_DT, elapsed)
  /** After all updates, before render — camera work belongs here. */
  onLateUpdate(fn) {}
  onResize(fn) {}     // fn(width, height)
  off(fn) {}          // remove from any list

  start() {}
  stop() {}
  /** Pause the loop but keep rendering one frame so the canvas is not blank. */
  setPaused(paused) {}
  get paused() {}

  /** Swap the render camera (first-person <-> chase cam live in different objects). */
  setCamera(camera) {}
  /** Rebuild the post chain — used by adaptive quality and settings toggles. */
  setQuality(level) {}   // 'ultra'|'high'|'medium'|'low'
  /** Screen shake: additive trauma, decays over `decay` seconds. Camera rigs read `engine.shake`. */
  addShake(amount, decay = 0.5) {}
  get shake() {}         // current 0..1 trauma, already decayed this frame
  dispose() {}
}

/** requestAnimationFrame-driven fps meter usable without an Engine (launcher page uses it). */
export class FpsMeter { tick(now) {} get fps() {} }
```

Implementation requirements:

- `renderer`: `antialias:true`, `powerPreference:'high-performance'`, `toneMapping =
  ACESFilmicToneMapping`, `outputColorSpace = SRGBColorSpace`, `shadowMap.type = PCFSoftShadowMap`.
  Canvas is `position:fixed; inset:0; display:block` and sized to the container.
- Post chain when enabled: `RenderPass → UnrealBloomPass → (ShaderPass VignetteShader) →
  OutputPass`. **`renderer.toneMapping` stays `ACESFilmicToneMapping` in both modes — do not change
  it when the composer is active.** `OutputPass` *copies* `renderer.toneMapping` into its own shader
  defines, so setting `NoToneMapping` for post does not "let OutputPass do it", it turns tone mapping
  off entirely and blows out every highlight. There is no double-application to avoid either: three.js
  omits the tone-mapping shader chunk when rendering into a render target, which is all `RenderPass`
  ever does. Verified empirically in r185 — a 0.5 linear grey reads 197 with ACES both with and
  without the composer, and 188 when the renderer is set to `NoToneMapping`
  (`games/artifacts/scratch/tonemap_probe.html`).
- Fixed step: accumulate `dt`, run at most 5 `FIXED_DT` steps per frame, drop the remainder (no
  death spiral).
- Adaptive quality: keep a 30-frame rolling mean. Below 45 fps for 90 consecutive frames, step
  quality down; above 58 fps for 300 frames, step back up (at most one level up per session step,
  and never above the level the game asked for). Levels: `ultra` pixelRatio cap 2 / shadow 2048 /
  bloom on; `high` 1.5 / 2048 / on; `medium` 1.25 / 1024 / on; `low` 1 / 512 / off.
- Shadow camera for `sunLight` must be reconfigurable: expose `engine.setShadowExtent(radius)` so a
  city game can cover 300 m and a corridor shooter 60 m.
- Write `window.__arena_state ??= {}` and keep `{fps, quality}` fresh in it every frame — the repo's
  harness reads that key, and it makes the games self-describing under automation.

## input.js

```js
export class Input {
  /**
   * @param {object} [opts]
   * @param {HTMLElement} [opts.target=window]   keyboard listener target
   * @param {HTMLElement} [opts.canvas]          pointer-lock + mouse target
   * @param {boolean} [opts.preventDefault=true] swallow browser scroll/space defaults
   */
  constructor(opts = {}) {}

  down(code) {}          // 'KeyW', 'Space', 'ShiftLeft', 'Mouse0', 'Mouse2', ...
  pressed(code) {}       // true on the frame it went down
  released(code) {}
  /** WASD/arrows as a normalised vector: x = strafe (+right), y = forward (+forward). */
  moveVector(target) {}  // → THREE.Vector2-like {x,y}; writes into `target` if given

  bind(action, codes) {}       // bind('fire', ['Mouse0','Space'])
  bindAll(map) {}              // bindAll({fire:['Mouse0'], reload:['KeyR']})
  action(name) {}              // held
  actionPressed(name) {}       // edge
  actionReleased(name) {}

  mouse;                 // {x, y, dx, dy, wheel, buttons:Set}  dx/dy reset each frame
  get locked() {}
  requestLock() {}       // must be called from a user gesture
  exitLock() {}
  /** Pointer-lock sensitivity multiplier applied to dx/dy. */
  sensitivity = 1.0;

  gamepad;               // {connected, axes[], buttons[]} polled in beginFrame(), or null

  on(event, fn) {}       // 'lock' | 'unlock' | 'keydown' | 'keyup' | 'wheel' | 'click'
  off(event, fn) {}

  beginFrame() {}        // Engine calls this before onUpdate: refresh edges, poll gamepad
  endFrame() {}          // Engine calls this after onLateUpdate: clear dx/dy/wheel + edges
  dispose() {}
}
```

- Never `preventDefault()` on `F5`/`F12`/`Ctrl+*`/`Cmd+*` — that makes a page undebuggable and
  untestable. Swallow only the game keys (WASD, arrows, Space, Tab, digits, R/E/F/Q/C/Shift).
- Key state must survive `blur`: on `window.blur`, clear all held keys (otherwise the player keeps
  running after alt-tab).
- Automation matters here: Playwright dispatches real `keydown`/`keyup` on `window`, and mouse
  movement **without pointer lock**. So `mouse.dx/dy` must also accumulate from plain `mousemove`
  when unlocked, and no gameplay may be gated behind `locked === true`.

## assets.js

```js
export class AssetKit {
  /** @param {object} [opts] @param {THREE.WebGLRenderer} [opts.renderer] needed for HDRI PMREM. */
  constructor(opts = {}) {}

  onProgress(fn) {}   // fn({loaded, total, label, ratio})

  /** GLB → {scene, animations, clips} where clips is {name: AnimationClip}. Cached; every call
   *  returns an independent SkeletonUtils.clone so animated NPCs never share a skeleton. */
  async gltf(url) {}
  /** Load n independent clones in one call (spawning 40 bots off one file). */
  async gltfClones(url, count) {}

  /** @returns {Promise<THREE.Texture>} colour textures get SRGBColorSpace, data maps stay linear. */
  async texture(url, {repeat = [1, 1], srgb = true, aniso = 4, wrap = 'repeat'} = {}) {}

  /**
   * Assemble a Poly Haven texture set into one material.
   * Directory layout: <dir>/diff.jpg, <dir>/nor_gl.jpg, <dir>/arm.jpg
   * `arm` is AO(R) / Roughness(G) / Metalness(B) — three.js reads exactly those channels, so the
   * one image drives aoMap + roughnessMap + metalnessMap. Missing files degrade silently.
   * @returns {Promise<THREE.MeshStandardMaterial>}
   */
  async pbr(dir, {repeat = [1, 1], aniso = 4, ...materialOpts} = {}) {}

  /** Equirect .hdr → PMREM env map. `background:true` also sets scene.background. */
  async hdri(url, {scene = null, background = false, backgroundBlur = 0, intensity = 1} = {}) {}

  /** Fire-and-forget parallel load; rejects only if a *required* entry fails.
   *  @param {Record<string,{url:string, kind:'gltf'|'texture'|'pbr'|'hdri', opts?:object,
   *                          optional?:boolean}>} spec */
  async loadAll(spec) {}   // → Record<string, any>, missing optional entries are null

  get stats() {}      // {files, bytes, cacheHits}
  dispose() {}
}

/** Canvas-drawn textures, so the games get signage/lane paint/decals with zero downloads. */
export function canvasTexture(width, height, draw, {srgb = true, repeat = [1, 1]} = {}) {}
/** Vertical gradient sky fallback when no HDRI is present. */
export function gradientTexture(stops, size = 256) {}
```

- `GLTFLoader` must have `DRACOLoader` wired to `DRACO_PATH` from `boot.js` — repo GLBs include
  Draco-compressed ones.
- Every loaded mesh: `castShadow = true`, `receiveShadow = true`, and `material.side` left alone.
- Textures are cached by URL *including* the repeat, since `repeat` mutates a shared texture.
  Clone the texture per distinct repeat rather than handing out an aliased one — a shared texture
  whose `repeat` changes under another user is the classic three.js asset bug.

## world.js

```js
export class SkySystem {
  /**
   * Procedural Sky shader + sun + optional HDRI environment, driven by a clock hour.
   * @param {Engine} engine
   * @param {object} [opts]
   * @param {number} [opts.hour=12]           0..24
   * @param {number} [opts.turbidity=6]
   * @param {number} [opts.rayleigh=2]
   * @param {number} [opts.scale=8000]        sky dome size, must exceed camera.far
   * @param {THREE.Texture} [opts.envMap]     PMREM from AssetKit.hdri, used for reflections
   * @param {boolean} [opts.stars=true]       point stars fade in below hour 6 / above 19
   * @param {boolean} [opts.clouds=false]     scrolling billboard cloud layer
   */
  constructor(engine, opts = {}) {}
  /** Move the sun; also retints sunLight/hemiLight/fog for that hour. Golden hour must look it. */
  setHour(hour) {}
  get hour() {}
  /** Advance the clock: `speed` in game-hours per real second. */
  update(dt, speed = 0) {}
  sunDirection;      // THREE.Vector3, normalised, points *from* origin *to* the sun
  /** 0 at solar noon → 1 at full night. Games use it to switch on headlights/streetlights. */
  get nightFactor() {}
  dispose() {}
}

/** Flat ground plane with correct UV scaling for a tiling PBR material. */
export function createGround(scene, {size = 500, material, uvScale = 0.05, y = 0} = {}) {}

/** Heightfield terrain + an O(1) height sampler for placing things on it. */
export function createTerrain(scene, {
  size = 500, segments = 128, material, heightFn, y = 0,
}) {}    // → {mesh, sampleHeight(x, z), sampleNormal(x, z, target)}

/** InstancedMesh scatter with per-instance yaw + scale jitter and an optional reject test. */
export function scatter({
  scene, geometry, material, count, bounds, yFn, rejectFn, scaleRange = [0.8, 1.2], castShadow = true,
}) {}    // → THREE.InstancedMesh

/** Distance fog matched to a sky tint; keeps the horizon from looking cut off. */
export function setFog(scene, {color, near, far, exponential = false, density = 0.0015} = {}) {}
```

## physics.js

```js
/** Static world collision: an Octree over level geometry plus an AABB list for boxy props. */
export class WorldCollider {
  constructor() {}
  /** Bake a whole subtree of triangles. Call once after the level is built — it is not cheap. */
  addScene(root) {}
  /** Cheap collider for a box-shaped prop; movable via `updateBox(handle, box3)`. */
  addBox(box3, userData = null) {}   // → handle
  removeBox(handle) {}
  /** @returns {{normal:THREE.Vector3, depth:number}|null} */
  capsuleIntersect(capsule) {}
  /** @returns {{point:THREE.Vector3, normal:THREE.Vector3, distance:number, object:any}|null} */
  raycast(origin, direction, maxDistance = 1000) {}
  /** Ground probe used by both the character controller and vehicle wheels. */
  groundHeight(x, z, fromY = 100, maxDrop = 200) {}   // → number|null
  dispose() {}
}

/** Capsule character with gravity, step-up, slope limit and air control. */
export class CharacterController {
  /**
   * @param {object} opts
   * @param {WorldCollider} opts.collider
   * @param {THREE.Vector3} [opts.position]
   * @param {number} [opts.radius=0.35]
   * @param {number} [opts.height=1.8]   total, eye height is height - 0.15
   * @param {number} [opts.walkSpeed=4.2]
   * @param {number} [opts.runSpeed=7.5]
   * @param {number} [opts.crouchSpeed=2.0]
   * @param {number} [opts.jumpSpeed=6.5]
   * @param {number} [opts.gravity=22]
   * @param {number} [opts.slopeLimit=0.7]   cos of max walkable angle
   */
  constructor(opts) {}
  /**
   * @param {number} dt
   * @param {THREE.Vector3} wishDir  world-space, y ignored, need not be normalised
   * @param {{sprint?:boolean, crouch?:boolean, jump?:boolean}} [flags]
   */
  update(dt, wishDir, flags = {}) {}
  position;          // THREE.Vector3 — read every frame to drive the mesh
  velocity;          // THREE.Vector3
  get grounded() {}
  get eyeHeight() {}
  get speed() {}     // horizontal magnitude, for footstep cadence and camera bob
  crouching;
  teleport(v) {}
  /** Knockback / explosion push. */
  addImpulse(v) {}
}

/**
 * Arcade-sim car: longitudinal force model, per-axle slip, weight transfer, drift.
 * Deliberately not a rigid-body sim — it must be *fun* with a keyboard on the first try, and it
 * must break traction predictably so handbrake turns work.
 */
export class Vehicle {
  /**
   * @param {object} opts
   * @param {THREE.Object3D} opts.object       chassis root; +X right, -Z forward
   * @param {WorldCollider} [opts.collider]    for ground following + wall response
   * @param {object} [opts.params]             see VEHICLE_PRESETS
   */
  constructor(opts) {}
  /** @param {{throttle:number, brake:number, steer:number, handbrake:boolean}} controls
   *  throttle/brake 0..1, steer -1..1 (+ = right). */
  update(dt, controls) {}
  position; rotationY;
  velocity;               // world-space THREE.Vector3
  get speed() {}          // m/s along heading, signed
  get speedKmh() {}
  get rpm() {}            // 800..7500, for the audio engine + tacho
  get gear() {}           // 1..6, -1 reverse
  get slip() {}           // 0..1 rear-axle slip — drives tyre smoke and skid audio
  get airborne() {}
  /** Wheel transforms for visual spin/steer; [] when the GLB exposes no wheel nodes. */
  wheels;
  /** Collision response against a static AABB; returns impact speed for damage + audio. */
  collideWith(box3) {}    // → number
  resetTo(position, yaw = 0) {}
  applyDamage(amount) {}
  get health() {}
}

/** Tuning sets, so three games share one feel vocabulary. */
export const VEHICLE_PRESETS = {
  sports:  {mass: 1200, power: 3.4e4, brake: 2.6e4, drag: 0.38, grip: 12.5, maxSteer: 0.55, ...},
  muscle:  {...}, truck: {...}, police: {...}, kart: {...},
};

/** Ray-vs-entity sweep used by every hitscan weapon. Entities need {position, radius, alive}. */
export function raycastEntities(origin, direction, entities, maxDistance, filter = null) {}
// → {entity, point, distance, hitPart:'head'|'body'|'leg'} | null
```

## ai.js

```js
/** Uniform grid + A* over walkable cells. Cheap enough to rebuild when a level changes. */
export class NavGrid {
  /** @param {object} opts @param {THREE.Box3} opts.bounds @param {number} [opts.cell=2]
   *  @param {(x:number,z:number)=>boolean} opts.blockedFn */
  constructor(opts) {}
  build() {}
  /** @returns {THREE.Vector3[]} waypoints, already string-pulled; [] when unreachable. */
  path(from, to) {}
  walkable(x, z) {}
  /** Random walkable point, optionally within `radius` of `near`. */
  randomPoint(near = null, radius = Infinity) {}
}

/** Follow a path with arrival + look-ahead. The one steering helper every NPC needs. */
export class PathFollower {
  constructor({speed = 3, arriveRadius = 1.2, lookAhead = 2} = {}) {}
  setPath(points) {}
  /** @returns {THREE.Vector3} desired velocity; zero when the path is finished. */
  update(dt, position, target) {}
  get done() {}
  get progress() {}
}

export const Steering = {
  seek(position, target, maxSpeed, out) {},
  flee(position, threat, maxSpeed, out) {},
  arrive(position, target, maxSpeed, slowRadius, out) {},
  wander(state, dt, maxSpeed, out) {},          // state = {angle:0}
  separate(position, neighbours, radius, out) {},
  avoidObstacles(position, forward, obstacles, lookAhead, out) {},
};

/** Named-state machine with enter/update/exit and a timer, so AI reads as behaviour not spaghetti. */
export class FSM {
  /** @param {Record<string,{enter?:Function, update?:Function, exit?:Function}>} states */
  constructor(states, initial) {}
  set(name, payload = null) {}
  update(dt, ctx) {}
  get state() {}
  get timeInState() {}
}

/** True when nothing static blocks the segment. The gate for every "can the bot see me" check. */
export function hasLineOfSight(collider, from, to, ignoreRadius = 0.2) {}
/** Best cover point: hidden from `threat`, close to `from`, not already claimed. */
export function pickCover(coverPoints, from, threat, collider, claimed = null) {}
/** Deterministic PRNG — the games seed it so a "random" city looks the same every load. */
export function makeRandom(seed) {}   // → () => number in [0,1)
```

## ui.js

Visual direction: dark translucent panels (`backdrop-filter: blur(12px)`), one accent colour per
game passed in as a CSS custom property, `-apple-system/Inter/system-ui` for text and a tabular
mono for numbers. No emoji in HUD chrome. Everything is DOM + CSS — no canvas text, so it stays
crisp at any DPI.

```js
export class HUD {
  /** @param {object} [opts] @param {string} [opts.accent='#7dd3fc'] @param {HTMLElement} [opts.container] */
  constructor(opts = {}) {}
  root;                              // pointer-events:none full-screen layer
  /** Positioned panel. `anchor` is 'tl'|'tr'|'bl'|'br'|'tc'|'bc'|'cc'. */
  panel(id, {anchor = 'tl', x = 16, y = 16, className = '', html = ''} = {}) {}
  text(id, {anchor, x, y, size = 14, weight = 500, color, mono = false} = {}) {}
  set(id, textOrHtml) {}
  /** Segmented or smooth bar. `value` 0..1. Colour may be a function of value. */
  bar(id, {anchor, x, y, width = 180, height = 8, color, label = '', segments = 0} = {}) {}
  setBar(id, value) {}
  /** Dynamic 4-line crosshair. `spread` in px, `hit` briefly tints it. */
  crosshair({color, thickness = 2, length = 8, gap = 4, dot = true} = {}) {}
  setSpread(px) {}
  hitmarker({headshot = false} = {}) {}
  /** Directional damage arc — the single most legible "where did that come from" cue. */
  damageFrom(angleRad, amount = 1) {}
  vignette(intensity) {}             // 0..1 red edge, for low HP
  killfeed(html, {ttl = 5000} = {}) {}
  toast(html, {ttl = 2200, big = false} = {}) {}
  /** Big centred banner: 'VICTORY', 'WASTED', 'ROUND 3'. */
  banner(html, {ttl = 2600, color} = {}) {}
  /** World-space label projected to screen (objective markers, enemy names). */
  marker(id, {html, color, maxDistance = 400} = {}) {}
  updateMarker(id, worldPos, camera) {}
  removeMarker(id) {}
  show(id, visible) {}
  remove(id) {}
  dispose() {}
}

export class Minimap {
  /**
   * @param {object} opts
   * @param {number} [opts.size=190]        px
   * @param {number} [opts.worldSize=400]   world metres across the full map
   * @param {'radar'|'map'} [opts.mode='radar']  radar = rotates with the player
   * @param {boolean} [opts.circular=true]
   * @param {string} [opts.accent]
   */
  constructor(opts = {}) {}
  /** Static backdrop drawn once into an offscreen canvas: roads, buildings, zone rings. */
  drawBackdrop(fn) {}      // fn(ctx, {size, worldSize, toPx(x,z)})
  /** Per-frame overlay, drawn after tracked blips (safe-zone circle, objective ring). */
  drawOverlay(fn) {}
  track(obj, {color, shape = 'dot', size = 4, label = ''} = {}) {}   // obj:{position}
  untrack(obj) {}
  update(centerPos, yaw = 0) {}
  setZoom(worldSize) {}
  dispose() {}
}

export class LoadingScreen {
  /** @param {object} [opts] @param {string} [opts.title] @param {string} [opts.subtitle]
   *  @param {string[]} [opts.tips] rotating hints @param {string} [opts.accent] */
  constructor(opts = {}) {}
  setProgress(ratio, label = '') {}
  /** Resolves after the fade-out finishes, so the game can start on a clean frame. */
  async done() {}
  fail(message) {}
}

/** Full-screen modal: menus, pause, results, controls help. Buttons are real focusable <button>s. */
export class Screen {
  constructor({title, html = '', accent, buttons = [], dismissible = false} = {}) {}
  // buttons: [{label, onClick, primary?:boolean, key?:string}]
  open() {}
  close() {}
  get isOpen() {}
  setHtml(html) {}
}

/** Shared stylesheet injected once. Call before creating HUD/Screen. Idempotent. */
export function injectStyles(accent = '#7dd3fc') {}
/** 3-digit-safe number formatting used by every HUD ('1.2k', '07:31', '128'). */
export const fmt = {int(n) {}, kmh(n) {}, time(sec) {}, compact(n) {}};
```

## fx.js

```js
export class FXKit {
  /** @param {Engine} engine — uses engine.scene and adds itself to engine.onUpdate. */
  constructor(engine, {maxParticles = 2000, decals = 200} = {}) {}

  muzzleFlash(position, direction, {scale = 1, color = 0xffd08a} = {}) {}
  /** Travelling tracer; `speed` in m/s, auto-despawns on arrival. */
  tracer(from, to, {speed = 260, color = 0xffe9a8, width = 0.03} = {}) {}
  /** Surface hit: puff + sparks + decal, tuned per material. */
  impact(position, normal, {material = 'concrete', scale = 1} = {}) {}
  decal(position, normal, {size = 0.18, kind = 'bullet'} = {}) {}
  blood(position, direction) {}
  sparks(position, {count = 12, speed = 6, color = 0xffcc66} = {}) {}
  smoke(position, {scale = 1, ttl = 2.5, color = 0x999999} = {}) {}
  explosion(position, {radius = 4, shake = 0.6} = {}) {}
  /** Ground streak for tyres, reused for footprints in dust. */
  groundStreak(position, yaw, {width = 0.22, length = 0.6, opacity = 0.5} = {}) {}
  dust(position, {count = 8, scale = 1} = {}) {}
  /** Rising damage number as a sprite; the cheapest big win in game feel. */
  damageNumber(position, amount, {crit = false} = {}) {}
  /** Rain/snow volume that follows the camera. `intensity` 0 disables it. */
  weather(kind, intensity) {}    // 'rain'|'snow'|'none'
  /** Persistent muzzle-light pool — a point light per shot, reused. */
  flashLight(position, {intensity = 3, ttl = 0.06, color = 0xffd08a} = {}) {}

  update(dt) {}     // called by Engine automatically
  clear() {}
  dispose() {}
}
```

- Everything pooled. One `Points` system for particles, one `InstancedMesh` for decals, one small
  ring of `PointLight`s. Allocating a mesh per bullet impact is the defect this module exists to
  prevent.
- All FX must be safe to call at 20 Hz from 30 AI bots at once.

## audio.js

Fully procedural — no audio files, so it works offline and adds nothing to the download. Quality
bar: a rifle shot must have a transient crack, a body, and a tail that a player can tell apart from
a pistol; the car engine must track RPM continuously without clicks.

```js
export class AudioKit {
  constructor({volume = 0.7} = {}) {}
  /** WebAudio needs a gesture. Safe to call repeatedly; resolves once running. */
  async unlock() {}
  get ready() {}
  setVolume(v) {}          // master 0..1
  setMuted(m) {}
  /** Positional falloff helper: pass a world position + listener to get {gain, pan}. */
  spatial(position, listenerPos, listenerYaw, {maxDistance = 120} = {}) {}
  /** Keep the WebAudio listener on the camera so spatial sounds are correct. */
  setListener(position, forward) {}

  gunshot(kind, opts = {}) {}     // 'pistol'|'smg'|'rifle'|'sniper'|'shotgun', {gain, pan, dist}
  dryFire(opts) {} magClick(opts) {} boltCycle(opts) {}
  impact(material, opts = {}) {}  // 'concrete'|'metal'|'dirt'|'glass'|'flesh'|'wood'
  footstep(surface, opts = {}) {} // 'concrete'|'dirt'|'grass'|'metal'|'water'
  explosion(opts = {}) {}
  hitmarker(opts = {}) {} headshot(opts = {}) {} pickup(opts = {}) {}
  ui(kind, opts = {}) {}          // 'click'|'hover'|'confirm'|'deny'|'countdown'
  alarm(opts = {}) {}             // zone / wanted-level warble
  /** Looping handles — call stop() to release. */
  engine({cylinders = 8} = {}) {}  // → {setRPM(rpm), setLoad(0..1), setGain(g), stop()}
  tyreSkid() {}                    // → {setIntensity(0..1), stop()}
  wind() {}                        // → {setIntensity(0..1), stop()}
  siren({kind = 'wail'} = {}) {}   // → {stop()}
  /** Layered ambient bed; layers fade in/out so tension can rise without a track change. */
  musicBed(mood) {}                // 'menu'|'calm'|'tension'|'chase'|'victory' → {setMood(m), stop()}
  dispose() {}
}
```

---

## Verification bar (all modules)

A game built on this engine must pass, in a headless Chromium at 1600×900:

1. No console errors, no failed network requests.
2. A visible, non-uniform frame within 6 s of load (the screenshot must not be one flat colour).
3. `window.__arena_state` present and mutating across frames.
4. Keyboard-only play works: every core loop is reachable without a mouse, because the automated
   check drives keys. Mouse look is an enhancement, never a gate.
5. ≥ 45 fps at 1600×900 on integrated graphics after adaptive quality settles.
