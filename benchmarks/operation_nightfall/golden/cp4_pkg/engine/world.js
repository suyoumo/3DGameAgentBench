/**
 * Sky, lighting-by-hour, and the three ways a game gets ground under the player.
 *
 * `SkySystem` is the reason all three games can share one look: it owns the Preetham sky dome *and*
 * the sun/hemisphere/fog tint, so "18:30" produces a coherent golden hour rather than a blue sky
 * with an orange light in it. `nightFactor` is the single number games read to switch on headlights,
 * street lamps and muzzle-flash brightness, so it is deliberately smooth — there is no step at
 * 18:00, because a step there is visible as a pop.
 */
import { THREE, Sky, ImprovedNoise } from './boot.js';

const _v = new THREE.Vector3();
const _origin = new THREE.Vector3();
const _q = new THREE.Quaternion();
const _up = new THREE.Vector3(0, 1, 0);
const _mat = new THREE.Matrix4();
const _scale = new THREE.Vector3();
const _color = new THREE.Color();
const _colorB = new THREE.Color();
const _rampScratch = new THREE.Color();
const _envPos = new THREE.Vector3();

/** Peak solar elevation in degrees — a mid-latitude summer, which is what games want to look like. */
const MAX_ELEVATION = 62;

/**
 * Lighting ramps keyed on `sunDirection.y` (the sine of solar elevation), high sun first. Every
 * value here was picked by looking at the frame, not by physics: the point is that the low-sun rows
 * are warm and dim and the sub-horizon rows are cool and *not black*, so a night scene still reads.
 */
const LIGHT_RAMP = [
  //  y      sun colour  sun int  hemi sky    hemi ground  hemi int  horizon/fog
  [ 0.85, 0xfff8ef, 3.30, 0x93bde6, 0x8e8271, 1.15, 0xc3d8ea ],
  [ 0.45, 0xfff2de, 3.05, 0x8fb8e4, 0x8a7d6c, 1.10, 0xbdd3e8 ],
  [ 0.22, 0xffe4bc, 2.60, 0x9dbbdd, 0x88755f, 1.00, 0xc4cddb ],
  [ 0.09, 0xffbf82, 2.05, 0xd8b48e, 0x7a6146, 0.90, 0xdcae7e ],
  [ 0.02, 0xff9354, 1.20, 0xe09a6e, 0x5f4835, 0.78, 0xd08256 ],
  [-0.04, 0xc4707e, 0.55, 0x8a6c85, 0x3a3244, 0.62, 0x7e6376 ],
  [-0.10, 0x6f7bb0, 0.32, 0x44507c, 0x1c1e2c, 0.50, 0x3d4666 ],
  [-0.22, 0x8ea4d8, 0.30, 0x2a3556, 0x111320, 0.46, 0x151a29 ],
];

export class SkySystem {
  #engine;
  #scene;
  #sky;
  #sun;
  #hemi;
  #stars = null;
  #starMat = null;
  #starTex = null;
  #hour = 12;
  #nightFactor = 0;
  #cloudTime = 0;
  #sunDistance;
  #tintFog;
  #envMap;
  #envIntensity;
  #baseTurbidity;
  #baseRayleigh;
  #follow = null;
  #hemiScale = 1;
  // Sky-derived IBL. #envY is the sun height the current bake was taken at, so `setHour` can decide
  // whether the cached probe is still close enough to reuse.
  #pmrem = null;
  #envTarget = null;
  #envScene = null;
  #envY = NaN;
  #envStepY = 0.03;

  /** THREE.Vector3, normalised, points *from* the origin *to* the sun. */
  sunDirection = new THREE.Vector3(0, 1, 0);

  /**
   * Procedural Sky shader + sun + optional HDRI environment, driven by a clock hour.
   * @param {import('./core.js').Engine} engine
   * @param {object} [opts]
   * @param {number} [opts.hour=12]           0..24
   * @param {number} [opts.turbidity=6]
   * @param {number} [opts.rayleigh=2]
   * @param {number} [opts.scale=8000]        sky dome size, must exceed camera.far
   * @param {THREE.Texture} [opts.envMap]     PMREM from AssetKit.hdri, used for reflections
   * @param {boolean} [opts.stars=true]       point stars fade in below hour 6 / above 19
   * @param {boolean} [opts.clouds=false]     scrolling billboard cloud layer
   * @param {number} [opts.starCount=1400]
   * @param {number} [opts.sunDistance=160]   how far the shadow-casting light sits from its target
   * @param {boolean} [opts.tintFog=true]     false when a game owns its own fog colour
   * @param {number} [opts.envIntensity=1]    scene.environmentIntensity at noon; scaled down at night
   * @param {boolean} [opts.envFromSky=true]  bake this sky into scene.environment for ambient + gloss
   * @param {number} [opts.envStep=0.03]      rebake once the sun's height changes by this much
   */
  constructor(engine, opts = {}) {
    this.#engine = engine;
    this.#scene = engine.scene;
    this.#sun = engine.sunLight ?? null;
    this.#hemi = engine.hemiLight ?? null;
    this.#sunDistance = opts.sunDistance ?? 160;
    this.#tintFog = opts.tintFog !== false;
    this.#envMap = opts.envMap ?? null;
    // 0.6, not 1: the sky shader's radiance and DirectionalLight.intensity are in unrelated arbitrary
    // units, so their ratio is an art decision rather than a physical one. At 1.0 the ambient buries a
    // low sun and the frame goes flat — every surface the same value, no readable shadow. 0.6 keeps
    // the sky lifting the shadows without taking the shape out of them.
    this.#envIntensity = opts.envIntensity ?? 0.6;
    this.#baseTurbidity = opts.turbidity ?? 6;
    this.#baseRayleigh = opts.rayleigh ?? 2;
    this.#envStepY = opts.envStep ?? 0.03;

    // The dome is BackSide, so the camera has to stay inside it. camera.far is the floor for the
    // size because the shader pins the sky to the far plane and a smaller box would clip the world.
    const far = engine.camera?.far ?? 2000;
    this.#sky = new Sky();
    this.#sky.scale.setScalar(Math.max(opts.scale ?? 8000, far * 2.5));
    this.#sky.name = 'sky';

    const u = this.#sky.material.uniforms;
    u.turbidity.value = this.#baseTurbidity;
    u.rayleigh.value = this.#baseRayleigh;
    u.mieCoefficient.value = opts.mieCoefficient ?? 0.005;
    u.mieDirectionalG.value = opts.mieDirectionalG ?? 0.8;
    u.up.value.copy(_up);
    // r185's Sky ships clouds on by default; a game that did not ask for them must not get them.
    u.cloudCoverage.value = opts.clouds ? (opts.cloudCoverage ?? 0.42) : 0;
    u.cloudDensity.value = opts.cloudDensity ?? 0.45;
    u.cloudSpeed.value = opts.cloudSpeed ?? 0.00012;
    this.#scene.add(this.#sky);

    if (opts.stars !== false) this.#buildStars(opts.starCount ?? 1400, far);
    if (this.#envMap) this.#scene.environment = this.#envMap;

    // Sky-derived IBL, on unless a game opts out or supplies its own HDRI. This is not a nicety: with
    // no `scene.environment`, a PBR surface in shadow receives only the hemisphere light, so shadowed
    // ground crushes to near-black and anything metal reads as flat dark plastic. Baking the dome the
    // game is already looking at costs one PMREM per meaningful sun move and fixes both.
    if (opts.envFromSky !== false && !this.#envMap && engine.renderer) {
      this.#pmrem = new THREE.PMREMGenerator(engine.renderer);
      this.#pmrem.compileEquirectangularShader();
      this.#envScene = new THREE.Scene();
      // The sky's ambient now arrives as image-based light, so the hemisphere light drops to a fill.
      // Leaving it at full strength would count the sky twice and wash the shading flat.
      this.#hemiScale = 0.45;
    }

    // Re-centre the dome on the camera every frame so an open world can drive 2 km without the
    // sky's bounding box being left behind. Cheap: two position copies, no allocation.
    if (typeof engine.onLateUpdate === 'function') {
      this.#follow = () => this.#recentre();
      engine.onLateUpdate(this.#follow);
    }

    this.setHour(opts.hour ?? 12);
  }

  /**
   * Render the current sky dome into a PMREM probe and hand it to the scene as `environment`.
   *
   * Reparenting the dome into a scratch scene for the bake is what the three.js sky example does, and
   * the reason is that `PMREMGenerator.fromScene` renders with its own cube camera at the origin — the
   * dome has to be the only thing in front of it, or the city ends up baked into the ambient light.
   */
  #bakeEnv() {
    if (!this.#pmrem) return;
    const parent = this.#sky.parent;
    // A dedicated scratch vector, not the shared `_v`: this function calls out to three.js between
    // the save and the restore, and a scratch vector borrowed across a call boundary is exactly the
    // bug class that silently moves things to the origin.
    _envPos.copy(this.#sky.position);
    this.#sky.position.set(0, 0, 0);
    this.#envScene.add(this.#sky);
    const next = this.#pmrem.fromScene(this.#envScene);
    if (parent) parent.add(this.#sky);
    this.#sky.position.copy(_envPos);

    // Swap, then dispose: the old target may still be bound for the frame in flight.
    const old = this.#envTarget;
    this.#envTarget = next;
    this.#scene.environment = next.texture;
    old?.dispose();
    this.#envY = this.sunDirection.y;
  }

  /**
   * Move the sun and retint everything that depends on it — sun colour and intensity, hemisphere
   * fill, fog, star opacity, environment intensity and the sky's own haze. One call, one coherent
   * time of day; golden hour actually looks like golden hour.
   * @param {number} hour 0..24, wrapped
   */
  setHour(hour) {
    this.#hour = ((hour % 24) + 24) % 24;

    // Sunrise at 6, zenith at 12, sunset at 18. Azimuth sweeps east (+X) → south (+Z) → west (-X)
    // and keeps going below the horizon, so the night key light comes from a plausible direction.
    const t = (this.#hour - 6) / 12;
    const elevationDeg = MAX_ELEVATION * Math.sin(Math.PI * t);
    const phi = THREE.MathUtils.degToRad(90 - elevationDeg);
    const theta = THREE.MathUtils.degToRad(90 - 180 * t);
    this.sunDirection.setFromSphericalCoords(1, phi, theta);

    const y = this.sunDirection.y;
    // Twilight, not a cutoff: full night arrives well after the disc is gone, which is why there is
    // no visible step at 18:00 for the games that gate headlights on this.
    const dayness = THREE.MathUtils.smoothstep(y, -0.12, 0.16);
    this.#nightFactor = 1 - dayness;

    const row = rampAt(y);
    const u = this.#sky.material.uniforms;
    u.sunPosition.value.copy(this.sunDirection);
    // Thicker air and more forward mie scattering near the horizon: that is the sunset glow.
    const horizonBoost = 1 - Math.min(1, Math.abs(y) / 0.35);
    u.turbidity.value = this.#baseTurbidity * (1 + 0.45 * horizonBoost);
    u.rayleigh.value = this.#baseRayleigh * (dayness < 0.2 ? 0.6 : 1 + 0.5 * horizonBoost);
    u.mieCoefficient.value = 0.005 + 0.008 * horizonBoost;

    if (this.#sun) {
      lerpRamp(row, 1, _color);
      this.#sun.color.copy(_color);
      this.#sun.intensity = lerpNumber(row, 2);
      this.#applySunPosition();
    }

    if (this.#hemi) {
      lerpRamp(row, 3, _color);
      lerpRamp(row, 4, _colorB);
      this.#hemi.color.copy(_color);
      this.#hemi.groundColor.copy(_colorB);
      this.#hemi.intensity = lerpNumber(row, 5) * this.#hemiScale;
    }

    lerpRamp(row, 6, _color);
    if (this.#tintFog) {
      if (this.#scene.fog) this.#scene.fog.color.copy(_color);
      if (this.#scene.background?.isColor) this.#scene.background.copy(_color);
    }

    if (this.#pmrem) {
      // The bake carries the time of day in its own pixels, so intensity stays flat here — scaling it
      // by dayness as well would darken dusk twice and make the ambient fall off faster than the sky.
      const stale = !Number.isFinite(this.#envY)
        || Math.abs(this.sunDirection.y - this.#envY) >= this.#envStepY;
      if (stale) this.#bakeEnv();
      this.#scene.environmentIntensity = this.#envIntensity;
    } else if (this.#envMap) {
      // A noon HDRI reflected in car paint at midnight is the tell that a day/night cycle is fake.
      this.#scene.environmentIntensity = this.#envIntensity * (0.12 + 0.88 * dayness);
    }

    if (this.#starMat) {
      this.#starMat.opacity = THREE.MathUtils.smoothstep(this.#nightFactor, 0.35, 0.92);
      this.#starMat.visible = this.#starMat.opacity > 0.01;
    }
  }

  get hour() { return this.#hour; }

  /** Advance the clock: `speed` in game-hours per real second. 0 leaves the hour alone. */
  update(dt, speed = 0) {
    if (speed) this.setHour(this.#hour + dt * speed);
    const u = this.#sky.material.uniforms;
    if (u.cloudCoverage.value > 0) {
      this.#cloudTime += dt;
      u.time.value = this.#cloudTime;
    }
    if (!this.#follow) this.#recentre();
  }

  /** 0 at solar noon → 1 at full night. Games read this to switch on headlights and streetlights. */
  get nightFactor() { return this.#nightFactor; }

  /** The sky dome, for games that need to exclude it from a raycast or an env-map bake. */
  get mesh() { return this.#sky; }

  dispose() {
    if (this.#follow) this.#engine.off?.(this.#follow);
    this.#follow = null;

    this.#scene.remove(this.#sky);
    this.#sky.geometry.dispose();
    this.#sky.material.dispose();

    if (this.#stars) {
      this.#scene.remove(this.#stars);
      this.#stars.geometry.dispose();
      this.#starMat.dispose();
      this.#starTex.dispose();
      this.#stars = this.#starMat = this.#starTex = null;
    }

    if (this.#envTarget) {
      // Only clear the scene's environment if it is still ours — a game may have swapped in an HDRI.
      if (this.#scene.environment === this.#envTarget.texture) this.#scene.environment = null;
      this.#envTarget.dispose();
      this.#envTarget = null;
    }
    this.#pmrem?.dispose();
    this.#pmrem = null;
    this.#envScene = null;
  }

  /** Keep the sun the same distance from wherever the shadow rig has parked its target. */
  #applySunPosition() {
    const target = this.#sun.target?.position ?? _origin;
    this.#sun.position.copy(target).addScaledVector(this.sunDirection, this.#sunDistance);
  }

  #recentre() {
    const cam = this.#engine.camera;
    if (!cam) return;
    this.#sky.position.copy(cam.position);
    if (this.#stars) this.#stars.position.copy(cam.position);
    if (this.#sun) this.#applySunPosition();
  }

  /**
   * Stars as one `Points` field with a soft round sprite and per-vertex colour, additive so they sit
   * on top of the near-black night sky without needing a second pass. The field follows the camera,
   * so its radius only has to clear the near plane and stay inside `camera.far` — put it past the far
   * plane and the whole sky goes starless.
   */
  #buildStars(count, cameraFar) {
    const positions = new Float32Array(count * 3);
    const colors = new Float32Array(count * 3);
    const radius = Math.min(this.#sky.scale.x * 0.42, cameraFar * 0.85);

    for (let i = 0; i < count; i++) {
      // Upper hemisphere only, biased away from the horizon where haze would swallow them anyway.
      const u = Math.random();
      const yUnit = 0.06 + 0.94 * Math.pow(u, 0.6);
      const r = Math.sqrt(Math.max(0, 1 - yUnit * yUnit));
      const a = Math.random() * Math.PI * 2;
      positions[i * 3] = Math.cos(a) * r * radius;
      positions[i * 3 + 1] = yUnit * radius;
      positions[i * 3 + 2] = Math.sin(a) * r * radius;

      // A little colour temperature spread reads as "sky" instead of "white dots".
      _color.setHSL(0.55 + Math.random() * 0.13, 0.35 * Math.random(), 0.65 + Math.random() * 0.35);
      colors[i * 3] = _color.r;
      colors[i * 3 + 1] = _color.g;
      colors[i * 3 + 2] = _color.b;
    }

    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    geometry.setAttribute('color', new THREE.BufferAttribute(colors, 3));
    geometry.boundingSphere = new THREE.Sphere(new THREE.Vector3(), radius * 1.01);

    this.#starTex = makeStarSprite();
    this.#starMat = new THREE.PointsMaterial({
      size: 2.6,
      sizeAttenuation: false,      // pixels, so a star stays a star however far the dome is
      map: this.#starTex,
      vertexColors: true,
      transparent: true,
      opacity: 0,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      fog: false,
    });

    this.#stars = new THREE.Points(geometry, this.#starMat);
    this.#stars.name = 'stars';
    this.#stars.frustumCulled = false;
    this.#stars.renderOrder = -1;
    this.#scene.add(this.#stars);
  }
}

/** Find the ramp segment containing `y` and remember where inside it we landed. */
const _seg = {a: LIGHT_RAMP[0], b: LIGHT_RAMP[0], t: 0};
function rampAt(y) {
  for (let i = 0; i < LIGHT_RAMP.length - 1; i++) {
    const hi = LIGHT_RAMP[i];
    const lo = LIGHT_RAMP[i + 1];
    if (y >= lo[0]) {
      _seg.a = lo;
      _seg.b = hi;
      _seg.t = THREE.MathUtils.clamp((y - lo[0]) / (hi[0] - lo[0]), 0, 1);
      return _seg;
    }
  }
  const last = LIGHT_RAMP[LIGHT_RAMP.length - 1];
  _seg.a = _seg.b = last;
  _seg.t = 0;
  return _seg;
}

function lerpRamp(seg, column, out) {
  out.setHex(seg.a[column]);
  _rampScratch.setHex(seg.b[column]);
  return out.lerp(_rampScratch, seg.t);
}

function lerpNumber(seg, column) {
  return THREE.MathUtils.lerp(seg.a[column], seg.b[column], seg.t);
}

/** A 32px radial falloff, drawn once — cheaper and softer than a square point. */
function makeStarSprite() {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 32;
  const ctx = canvas.getContext('2d');
  const grad = ctx.createRadialGradient(16, 16, 0, 16, 16, 16);
  grad.addColorStop(0, 'rgba(255,255,255,1)');
  grad.addColorStop(0.35, 'rgba(255,255,255,0.55)');
  grad.addColorStop(1, 'rgba(255,255,255,0)');
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, 32, 32);

  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.needsUpdate = true;
  return tex;
}

/**
 * Flat ground plane with UV scaling baked into the geometry, so one tiling material can serve a
 * 60 m arena and a 2 km city without either of them fighting over `texture.repeat`.
 * @param {THREE.Scene} scene
 * @param {object} [opts]
 * @param {number} [opts.size=500]      metres across
 * @param {THREE.Material} [opts.material]
 * @param {number} [opts.uvScale=0.05]  texture tiles per metre — 0.05 is one tile every 20 m
 * @param {number} [opts.y=0]
 * @returns {THREE.Mesh}
 */
export function createGround(scene, {size = 500, material, uvScale = 0.05, y = 0} = {}) {
  const geometry = new THREE.PlaneGeometry(size, size, 1, 1);
  geometry.rotateX(-Math.PI / 2);
  scaleUV(geometry, size * uvScale);

  const mesh = new THREE.Mesh(geometry, material ?? defaultGroundMaterial());
  mesh.position.y = y;
  mesh.receiveShadow = true;
  mesh.name = 'ground';
  scene.add(mesh);
  return mesh;
}

/**
 * Heightfield terrain plus an O(1) height sampler. The sampler is bilinear over the height array
 * that built the mesh — never a raycast, because placing 400 trees and following the ground with a
 * car at 60 Hz cannot afford one.
 * @param {THREE.Scene} scene
 * @param {object} opts
 * @param {number} [opts.size=500]
 * @param {number} [opts.segments=128]
 * @param {THREE.Material} [opts.material]
 * @param {(x:number,z:number)=>number} [opts.heightFn] world-space; defaults to gentle fBm hills
 * @param {number} [opts.y=0]            base height added to every sample
 * @param {number} [opts.uvScale=0.05]   as createGround
 * @param {boolean} [opts.castShadow=false] hills shadowing valleys looks great and costs shadow-map
 *   resolution plus self-shadowing acne, so it is opt-in
 * @returns {{mesh:THREE.Mesh, heights:Float32Array, segments:number, size:number,
 *            sampleHeight:(x:number,z:number)=>number,
 *            sampleNormal:(x:number,z:number,target?:THREE.Vector3)=>THREE.Vector3}}
 */
export function createTerrain(scene, {
  size = 500, segments = 128, material, heightFn, y = 0, uvScale = 0.05, castShadow = false,
} = {}) {
  const seg = Math.max(1, segments | 0);
  const side = seg + 1;
  const step = size / seg;
  const half = size / 2;
  const fn = heightFn ?? defaultHeightFn(size);

  // The grid is the source of truth; the mesh is built from it, so sampler and geometry cannot drift.
  const heights = new Float32Array(side * side);
  for (let iz = 0; iz < side; iz++) {
    const wz = -half + iz * step;
    for (let ix = 0; ix < side; ix++) {
      heights[iz * side + ix] = fn(-half + ix * step, wz);
    }
  }

  const geometry = new THREE.PlaneGeometry(size, size, seg, seg);
  geometry.rotateX(-Math.PI / 2);
  const pos = geometry.attributes.position;
  for (let i = 0; i < pos.count; i++) {
    // Read the rotated vertex back rather than deriving an index, so no row-order assumption exists.
    pos.setY(i, sampleGrid(heights, side, size, pos.getX(i), pos.getZ(i)));
  }
  pos.needsUpdate = true;
  geometry.computeVertexNormals();
  geometry.computeBoundingSphere();
  scaleUV(geometry, size * uvScale);

  const mesh = new THREE.Mesh(geometry, material ?? defaultGroundMaterial());
  mesh.position.y = y;
  mesh.receiveShadow = true;
  mesh.castShadow = castShadow;
  mesh.name = 'terrain';
  scene.add(mesh);

  const sampleHeight = (x, z) => y + sampleGrid(heights, side, size, x, z);

  return {
    mesh,
    heights,
    segments: seg,
    size,
    sampleHeight,
    /** Surface normal by central difference — for aligning props and reading slope steepness. */
    sampleNormal(x, z, target) {
      const out = target ?? new THREE.Vector3();
      const h = step;
      const dx = sampleHeight(x + h, z) - sampleHeight(x - h, z);
      const dz = sampleHeight(x, z + h) - sampleHeight(x, z - h);
      return out.set(-dx, 2 * h, -dz).normalize();
    },
  };
}

/**
 * One `InstancedMesh` of scattered props with per-instance yaw and scale jitter. A city of 800 trees
 * as 800 `Mesh` objects is 800 draw calls; this is one, which is the difference between 20 and 60 fps.
 * @param {object} opts
 * @param {THREE.Scene} opts.scene
 * @param {THREE.BufferGeometry} opts.geometry
 * @param {THREE.Material} opts.material
 * @param {number} opts.count                        instances *wanted*; `mesh.count` is what fit
 * @param {THREE.Box3|{min:{x,z},max:{x,z}}} opts.bounds  XZ area to fill
 * @param {(x:number,z:number)=>number} [opts.yFn]   ground height, e.g. terrain.sampleHeight
 * @param {(x:number,z:number)=>boolean} [opts.rejectFn] true to veto a candidate (roads, buildings)
 * @param {[number,number]} [opts.scaleRange=[0.8,1.2]]
 * @param {boolean} [opts.castShadow=true]
 * @param {boolean} [opts.receiveShadow=true]
 * @param {() => number} [opts.random=Math.random]   pass ai.js `makeRandom(seed)` for a repeatable map
 * @param {number} [opts.tries=12]                   rejection attempts per instance before giving up
 * @returns {THREE.InstancedMesh}
 */
export function scatter({
  scene, geometry, material, count, bounds, yFn, rejectFn, scaleRange = [0.8, 1.2], castShadow = true,
  receiveShadow = true, random = Math.random, tries = 12,
}) {
  const wanted = Math.max(0, count | 0);
  const minX = bounds?.min?.x ?? -50;
  const maxX = bounds?.max?.x ?? 50;
  const minZ = bounds?.min?.z ?? -50;
  const maxZ = bounds?.max?.z ?? 50;
  const [s0, s1] = scaleRange;

  const mesh = new THREE.InstancedMesh(geometry, material, Math.max(1, wanted));
  mesh.castShadow = castShadow;
  mesh.receiveShadow = receiveShadow;

  let placed = 0;
  for (let i = 0; i < wanted; i++) {
    let x = 0;
    let z = 0;
    let ok = false;
    for (let attempt = 0; attempt < tries; attempt++) {
      x = minX + random() * (maxX - minX);
      z = minZ + random() * (maxZ - minZ);
      if (!rejectFn || !rejectFn(x, z)) { ok = true; break; }
    }
    if (!ok) continue;

    const s = s0 + random() * (s1 - s0);
    _v.set(x, yFn ? yFn(x, z) : 0, z);
    _q.setFromAxisAngle(_up, random() * Math.PI * 2);
    _scale.set(s, s, s);
    _mat.compose(_v, _q, _scale);
    mesh.setMatrixAt(placed++, _mat);
  }

  // Anything rejected would otherwise render at the identity matrix, i.e. a prop stuck at the origin.
  mesh.count = placed;
  mesh.instanceMatrix.needsUpdate = true;
  // InstancedMesh's own bounding sphere spans the instances, so frustum culling actually works.
  mesh.computeBoundingSphere();
  scene.add(mesh);
  return mesh;
}

/**
 * Distance fog matched to a sky tint; without it a big map's horizon is a hard cut against the sky.
 * @param {THREE.Scene} scene
 * @param {object} [opts]
 * @param {THREE.ColorRepresentation} [opts.color=0xbdd3e8]
 * @param {number} [opts.near=40]
 * @param {number} [opts.far=520]
 * @param {boolean} [opts.exponential=false] FogExp2 reads better on open terrain, Fog in corridors
 * @param {number} [opts.density=0.0015]
 * @returns {THREE.Fog|THREE.FogExp2}
 */
export function setFog(scene, {color = 0xbdd3e8, near = 40, far = 520, exponential = false, density = 0.0015} = {}) {
  scene.fog = exponential ? new THREE.FogExp2(color, density) : new THREE.Fog(color, near, far);
  return scene.fog;
}

/** Bilinear lookup into the height grid, clamped at the edges. This is the O(1) in sampleHeight. */
function sampleGrid(heights, side, size, x, z) {
  const half = size / 2;
  const cells = side - 1;
  const fx = THREE.MathUtils.clamp((x + half) / size, 0, 1) * cells;
  const fz = THREE.MathUtils.clamp((z + half) / size, 0, 1) * cells;

  const ix = Math.min(cells - 1, Math.floor(fx));
  const iz = Math.min(cells - 1, Math.floor(fz));
  const tx = fx - ix;
  const tz = fz - iz;

  const row0 = iz * side + ix;
  const row1 = row0 + side;
  const h00 = heights[row0];
  const h10 = heights[row0 + 1];
  const h01 = heights[row1];
  const h11 = heights[row1 + 1];

  return (h00 * (1 - tx) + h10 * tx) * (1 - tz) + (h01 * (1 - tx) + h11 * tx) * tz;
}

/** Multiply a plane's UVs so a tiling texture repeats every few metres instead of once per map. */
function scaleUV(geometry, factor) {
  const uv = geometry.attributes.uv;
  for (let i = 0; i < uv.count; i++) uv.setXY(i, uv.getX(i) * factor, uv.getY(i) * factor);
  uv.needsUpdate = true;
}

function defaultGroundMaterial() {
  return new THREE.MeshStandardMaterial({color: 0x5b5f5c, roughness: 0.95, metalness: 0});
}

/** Three octaves of Perlin, amplitude tied to map size so 200 m and 2 km both look like terrain. */
function defaultHeightFn(size) {
  const noise = new ImprovedNoise();
  const amp = size * 0.035;
  const freq = 1.6 / size;
  return (x, z) => (
    noise.noise(x * freq, z * freq, 0.31) * amp +
    noise.noise(x * freq * 2.7, z * freq * 2.7, 4.7) * amp * 0.32 +
    noise.noise(x * freq * 6.1, z * freq * 6.1, 9.1) * amp * 0.11
  );
}
