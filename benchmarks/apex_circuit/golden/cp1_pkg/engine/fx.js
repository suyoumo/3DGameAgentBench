/**
 * Pooled visual effects: particles, tracers, decals, damage numbers, weather, muzzle lights.
 *
 * The entire module is a fixed-size allocation made once. Thirty bots firing at 20 Hz is 600
 * impacts a second, and a `new Mesh` per impact means the garbage collector runs during a firefight
 * — which reads to the player as the game stuttering whenever it gets exciting. So: two `Points`
 * systems, one `InstancedMesh` per decal kind, and small rings of sprites and lights. Nothing here
 * allocates after construction except canvas textures for damage numbers, which are cached.
 */
import { THREE } from './boot.js';

const _v = new THREE.Vector3();
const _v2 = new THREE.Vector3();
const _q = new THREE.Quaternion();
const _m = new THREE.Matrix4();
const _scale = new THREE.Vector3();
const _zAxis = new THREE.Vector3(0, 0, 1);
const _yAxis = new THREE.Vector3(0, 1, 0);
const _col = new THREE.Color();
const _roll = new THREE.Quaternion();

/**
 * Per-particle size and alpha need a custom shader; `PointsMaterial` has one size for the system.
 *
 * `uScale` converts a world-space radius into a pixel radius — it is `viewportHeight /
 * (2·tan(fov/2))`, recomputed each frame, so a 0.2 m spark is 0.2 m at any resolution or fov.
 */
const PARTICLE_VERT = /* glsl */`
attribute float aSize;
attribute float aAlpha;
attribute vec3 aColor;
uniform float uScale;
varying vec3 vColor;
varying float vAlpha;
void main() {
  vColor = aColor;
  vAlpha = aAlpha;
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  gl_PointSize = max(1.0, aSize * uScale / max(0.1, -mv.z));
  gl_Position = projectionMatrix * mv;
}`;

/**
 * `colorspace_fragment` is what keeps these particles the right brightness in both render paths: it
 * expands to the conversion for whatever target is currently bound, which is sRGB for the canvas
 * and linear for the composer's render target. A hand-rolled pow(1/2.2) would be right in one mode
 * and washed out in the other.
 */
const PARTICLE_FRAG = /* glsl */`
varying vec3 vColor;
varying float vAlpha;
void main() {
  vec2 c = gl_PointCoord - 0.5;
  float d2 = dot(c, c);
  if (d2 > 0.25) discard;
  float a = vAlpha * smoothstep(0.25, 0.015, d2);
  if (a <= 0.002) discard;
  gl_FragColor = vec4(vColor, a);
  #include <colorspace_fragment>
}`;

/** Fixed-capacity particle system. Death swaps with the last live slot, so the live set is a prefix. */
class ParticlePool {
  constructor(capacity, {blending, additive}) {
    this.capacity = capacity;
    this.count = 0;
    this.pos = new Float32Array(capacity * 3);
    this.col = new Float32Array(capacity * 3);
    this.size = new Float32Array(capacity);
    this.alpha = new Float32Array(capacity);
    this.vel = new Float32Array(capacity * 3);
    this.life = new Float32Array(capacity);
    this.ttl = new Float32Array(capacity);
    this.s0 = new Float32Array(capacity);
    this.s1 = new Float32Array(capacity);
    this.a0 = new Float32Array(capacity);
    this.a1 = new Float32Array(capacity);
    this.grav = new Float32Array(capacity);
    this.drag = new Float32Array(capacity);
    this.turb = new Float32Array(capacity);

    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(this.pos, 3));
    g.setAttribute('aColor', new THREE.BufferAttribute(this.col, 3));
    g.setAttribute('aSize', new THREE.BufferAttribute(this.size, 1));
    g.setAttribute('aAlpha', new THREE.BufferAttribute(this.alpha, 1));
    g.setDrawRange(0, 0);
    this.geometry = g;

    this.material = new THREE.ShaderMaterial({
      uniforms: {uScale: {value: 600}},
      vertexShader: PARTICLE_VERT,
      fragmentShader: PARTICLE_FRAG,
      transparent: true,
      depthWrite: false,
      blending: blending ?? (additive ? THREE.AdditiveBlending : THREE.NormalBlending),
    });
    this.points = new THREE.Points(g, this.material);
    this.points.frustumCulled = false;   // the bounding sphere would need rebuilding every frame
    this.points.renderOrder = additive ? 12 : 10;
    this.#cursor = 0;
  }

  #cursor;

  /**
   * @param {object} p
   * @param {THREE.Vector3|{x,y,z}} p.position
   * @param {THREE.Vector3|{x,y,z}} [p.velocity]
   * @param {number|THREE.Color} [p.color=0xffffff]
   * @param {number} [p.size=0.1] start radius in metres  @param {number} [p.endSize]
   * @param {number} [p.alpha=1]  @param {number} [p.endAlpha=0]
   * @param {number} [p.ttl=0.6] @param {number} [p.gravity=0] @param {number} [p.drag=0]
   * @param {number} [p.turbulence=0]
   */
  spawn(p) {
    let i;
    if (this.count < this.capacity) {
      i = this.count++;
    } else {
      // Saturated: recycle round-robin. One popped particle under extreme load beats a stall.
      i = this.#cursor;
      this.#cursor = (this.#cursor + 1) % this.capacity;
    }
    const i3 = i * 3;
    this.pos[i3] = p.position.x; this.pos[i3 + 1] = p.position.y; this.pos[i3 + 2] = p.position.z;
    const v = p.velocity;
    this.vel[i3] = v ? v.x : 0; this.vel[i3 + 1] = v ? v.y : 0; this.vel[i3 + 2] = v ? v.z : 0;
    if (p.color instanceof THREE.Color) _col.copy(p.color);
    else _col.set(p.color ?? 0xffffff);
    this.col[i3] = _col.r; this.col[i3 + 1] = _col.g; this.col[i3 + 2] = _col.b;
    const s0 = p.size ?? 0.1;
    this.s0[i] = s0; this.s1[i] = p.endSize ?? s0;
    this.a0[i] = p.alpha ?? 1; this.a1[i] = p.endAlpha ?? 0;
    this.size[i] = s0; this.alpha[i] = this.a0[i];
    const ttl = Math.max(0.02, p.ttl ?? 0.6);
    this.ttl[i] = ttl; this.life[i] = ttl;
    this.grav[i] = p.gravity ?? 0;
    this.drag[i] = p.drag ?? 0;
    this.turb[i] = p.turbulence ?? 0;
    return i;
  }

  update(dt, time) {
    let n = this.count;
    for (let i = 0; i < n;) {
      const life = this.life[i] - dt;
      if (life <= 0) { this.#swap(i, --n); continue; }
      this.life[i] = life;
      const t = 1 - life / this.ttl[i];
      const i3 = i * 3;

      const damp = this.drag[i] > 0 ? Math.exp(-this.drag[i] * dt) : 1;
      let vx = this.vel[i3] * damp;
      let vy = this.vel[i3 + 1] * damp - this.grav[i] * dt;
      let vz = this.vel[i3 + 2] * damp;
      const turb = this.turb[i];
      if (turb > 0) {
        // Cheap curl: two out-of-phase sines per axis keyed on the slot index, so no two particles
        // of a puff drift the same way and smoke stops looking like a rigid cone.
        const ph = i * 0.7;
        vx += Math.sin(time * 1.7 + ph) * turb * dt;
        vy += Math.sin(time * 1.1 + ph * 1.7) * turb * 0.4 * dt;
        vz += Math.cos(time * 1.4 + ph * 0.6) * turb * dt;
      }
      this.vel[i3] = vx; this.vel[i3 + 1] = vy; this.vel[i3 + 2] = vz;
      this.pos[i3] += vx * dt; this.pos[i3 + 1] += vy * dt; this.pos[i3 + 2] += vz * dt;

      this.size[i] = this.s0[i] + (this.s1[i] - this.s0[i]) * t;
      this.alpha[i] = this.a0[i] + (this.a1[i] - this.a0[i]) * t;
      i++;
    }
    this.count = n;
    this.geometry.setDrawRange(0, n);
    if (n > 0 || this.#dirty) {
      const a = this.geometry.attributes;
      a.position.needsUpdate = true; a.aColor.needsUpdate = true;
      a.aSize.needsUpdate = true; a.aAlpha.needsUpdate = true;
    }
    this.#dirty = n > 0;
  }

  #dirty = false;

  #swap(i, j) {
    if (i === j) return;
    const i3 = i * 3, j3 = j * 3;
    for (let k = 0; k < 3; k++) {
      this.pos[i3 + k] = this.pos[j3 + k];
      this.col[i3 + k] = this.col[j3 + k];
      this.vel[i3 + k] = this.vel[j3 + k];
    }
    for (const arr of [this.size, this.alpha, this.life, this.ttl, this.s0, this.s1,
                       this.a0, this.a1, this.grav, this.drag, this.turb]) {
      arr[i] = arr[j];
    }
  }

  clear() { this.count = 0; this.geometry.setDrawRange(0, 0); }
  dispose() { this.geometry.dispose(); this.material.dispose(); }
}

/** Ring of instanced decals of one kind, oldest recycled first. */
class DecalRing {
  constructor(texture, capacity, {fadeAt = 0.75, ttl = 20} = {}) {
    this.capacity = capacity;
    this.ttl = ttl;
    this.fadeAt = fadeAt;
    this.alive = new Float32Array(capacity);   // remaining seconds; 0 = free
    this.base = new Float32Array(capacity);    // per-decal peak opacity
    this.cursor = 0;

    const geo = new THREE.PlaneGeometry(1, 1);
    const alphaAttr = new THREE.InstancedBufferAttribute(new Float32Array(capacity), 1);
    geo.setAttribute('aAlpha', alphaAttr);
    this.alphaAttr = alphaAttr;

    const mat = new THREE.MeshBasicMaterial({
      map: texture, transparent: true, depthWrite: false,
      polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -4,
    });
    // Per-instance opacity: `instanceColor` only reaches the diffuse term, so patch alpha in.
    mat.onBeforeCompile = (shader) => {
      shader.vertexShader = 'attribute float aAlpha;\nvarying float vAlpha;\n' +
        shader.vertexShader.replace('#include <begin_vertex>',
                                    '#include <begin_vertex>\n  vAlpha = aAlpha;');
      shader.fragmentShader = 'varying float vAlpha;\n' +
        shader.fragmentShader.replace('#include <map_fragment>',
                                      '#include <map_fragment>\n  diffuseColor.a *= vAlpha;');
    };
    this.material = mat;

    this.mesh = new THREE.InstancedMesh(geo, mat, capacity);
    this.mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    this.mesh.frustumCulled = false;
    this.mesh.renderOrder = 2;
    // Park every instance at zero scale; only placed decals get a real matrix.
    _m.makeScale(0, 0, 0);
    for (let i = 0; i < capacity; i++) this.mesh.setMatrixAt(i, _m);
    this.mesh.instanceMatrix.needsUpdate = true;
  }

  /** @returns {number} instance index, so callers can override the matrix or opacity. */
  place(position, normal, size, roll, opacity = 1) {
    const i = this.cursor;
    this.cursor = (this.cursor + 1) % this.capacity;
    _v.copy(normal).normalize();
    _q.setFromUnitVectors(_zAxis, _v);
    // Random roll around the surface normal, or every bullet hole is stamped at the same angle.
    _q.multiply(_roll.setFromAxisAngle(_zAxis, roll));
    _v2.copy(position).addScaledVector(_v, 0.012);
    _scale.set(size, size, 1);
    _m.compose(_v2, _q, _scale);
    this.claim(i, opacity);
    return i;
  }

  /** Mark an instance live at `opacity`; the caller has already written its matrix. */
  claim(i, opacity) {
    this.mesh.setMatrixAt(i, _m);
    this.mesh.instanceMatrix.needsUpdate = true;
    this.alive[i] = this.ttl;
    this.base[i] = opacity;
    this.alphaAttr.array[i] = opacity;
    this.alphaAttr.needsUpdate = true;
  }

  update(dt) {
    let dirty = false;
    for (let i = 0; i < this.capacity; i++) {
      const a = this.alive[i];
      if (a <= 0) continue;
      const left = a - dt;
      this.alive[i] = left > 0 ? left : 0;
      const frac = left / this.ttl;
      // Hold at full opacity, then ramp down over the last (1 - fadeAt) of the lifetime.
      const k = frac >= 1 - this.fadeAt ? 1 : Math.max(0, frac / (1 - this.fadeAt));
      const target = k * this.base[i];
      if (this.alphaAttr.array[i] !== target) { this.alphaAttr.array[i] = target; dirty = true; }
      if (left <= 0) {
        _m.makeScale(0, 0, 0);
        this.mesh.setMatrixAt(i, _m);
        this.mesh.instanceMatrix.needsUpdate = true;
      }
    }
    if (dirty) this.alphaAttr.needsUpdate = true;
  }

  clear() {
    _m.makeScale(0, 0, 0);
    for (let i = 0; i < this.capacity; i++) {
      this.alive[i] = 0;
      this.alphaAttr.array[i] = 0;
      this.mesh.setMatrixAt(i, _m);
    }
    this.mesh.instanceMatrix.needsUpdate = true;
    this.alphaAttr.needsUpdate = true;
  }

  dispose() {
    this.mesh.geometry.dispose();
    this.material.map?.dispose();
    this.material.dispose();
    this.mesh.dispose();
  }
}

export class FXKit {
  /**
   * @param {import('./core.js').Engine} engine
   * @param {object} [opts]
   * @param {number} [opts.maxParticles=2000]
   * @param {number} [opts.decals=200]
   * @param {number} [opts.lights=6]  concurrent muzzle/explosion lights
   */
  constructor(engine, {maxParticles = 2000, decals = 200, lights = 6} = {}) {
    this.engine = engine;
    this.scene = engine.scene;
    this.enabled = true;

    // Additive for anything hot (sparks, flash, tracer glow), alpha for anything that occludes
    // (smoke, dust, blood mist). Two systems because the blend mode is per-material.
    this.hot = new ParticlePool(Math.round(maxParticles * 0.6), {additive: true});
    this.soft = new ParticlePool(Math.round(maxParticles * 0.4), {additive: false});
    this.scene.add(this.hot.points, this.soft.points);

    this.#decals = new Map();
    this.#decalBudget = decals;

    // ---- tracers: one instanced cylinder, oriented per shot ----
    const tracerGeo = new THREE.CylinderGeometry(0.5, 0.5, 1, 5, 1, true);
    this.#tracerMesh = new THREE.InstancedMesh(
      tracerGeo,
      new THREE.MeshBasicMaterial({
        transparent: true, opacity: 0.85, blending: THREE.AdditiveBlending, depthWrite: false,
      }),
      TRACER_CAP);
    this.#tracerMesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    this.#tracerMesh.frustumCulled = false;
    this.#tracerMesh.renderOrder = 11;
    _m.makeScale(0, 0, 0);
    for (let i = 0; i < TRACER_CAP; i++) {
      this.#tracerMesh.setMatrixAt(i, _m);
      // setColorAt allocates `instanceColor` on first use; do it here so the shader is compiled
      // with USE_INSTANCING_COLOR from the start rather than relinked on the first shot.
      this.#tracerMesh.setColorAt(i, _col.setRGB(1, 1, 1));
      this.#tracers.push({active: false, from: new THREE.Vector3(), dir: new THREE.Vector3(),
                          dist: 0, travelled: 0, speed: 260, width: 0.03, streak: 6});
    }
    this.#tracerMesh.instanceMatrix.needsUpdate = true;
    this.scene.add(this.#tracerMesh);

    // ---- lights: a small ring, reused ----
    for (let i = 0; i < lights; i++) {
      const l = new THREE.PointLight(0xffd08a, 0, 18, 2);
      l.visible = false;
      this.scene.add(l);
      this.#lights.push({light: l, life: 0, ttl: 0, peak: 0});
    }

    // ---- sprite rings: muzzle flares, explosion shells, damage numbers ----
    this.#flareTex = makeFlareTexture();
    for (let i = 0; i < FLARE_CAP; i++) {
      const s = new THREE.Sprite(new THREE.SpriteMaterial({
        map: this.#flareTex, blending: THREE.AdditiveBlending, transparent: true,
        depthWrite: false, depthTest: false,
      }));
      s.visible = false;
      s.renderOrder = 14;
      this.scene.add(s);
      this.#flares.push({sprite: s, life: 0, ttl: 0, scale: 1});
    }

    const shellGeo = new THREE.SphereGeometry(1, 16, 10);
    for (let i = 0; i < SHELL_CAP; i++) {
      const m = new THREE.Mesh(shellGeo, new THREE.MeshBasicMaterial({
        color: 0xffb347, transparent: true, opacity: 1,
        blending: THREE.AdditiveBlending, depthWrite: false,
      }));
      m.visible = false;
      m.renderOrder = 13;
      this.scene.add(m);
      this.#shells.push({mesh: m, life: 0, ttl: 0, radius: 4});
    }
    this.#shellGeo = shellGeo;

    for (let i = 0; i < NUMBER_CAP; i++) {
      const s = new THREE.Sprite(new THREE.SpriteMaterial({
        transparent: true, depthWrite: false, depthTest: false,
      }));
      s.visible = false;
      s.renderOrder = 20;
      this.scene.add(s);
      this.#numbers.push({sprite: s, life: 0, ttl: 0, rise: 1.1});
    }

    this.#update = engine.onUpdate((dt) => { if (this.enabled) this.update(dt); });
  }

  #decals; #decalBudget;
  #tracerMesh; #tracers = [];
  #lights = []; #flares = []; #shells = []; #numbers = [];
  #flareTex; #shellGeo; #update;
  #weather = null; #weatherKind = 'none';
  #numberCache = new Map();
  #time = 0;

  // ---- weapons ---------------------------------------------------------------------------------

  /** Flash, sparks along the barrel line, and a one-frame light. Call at the muzzle, not the eye. */
  muzzleFlash(position, direction, {scale = 1, color = 0xffd08a} = {}) {
    _v.copy(direction).normalize();
    const flare = this.#takeFlare();
    if (flare) {
      flare.sprite.position.copy(position).addScaledVector(_v, 0.08);
      flare.sprite.material.color.set(color);
      flare.sprite.material.rotation = Math.random() * Math.PI * 2;
      flare.ttl = flare.life = 0.05;
      flare.scale = (0.34 + Math.random() * 0.1) * scale;
      flare.sprite.scale.setScalar(flare.scale);
      flare.sprite.visible = true;
    }
    for (let i = 0; i < 5; i++) {
      _v2.copy(_v).multiplyScalar(7 + Math.random() * 9);
      _v2.x += (Math.random() - 0.5) * 4;
      _v2.y += (Math.random() - 0.5) * 4;
      _v2.z += (Math.random() - 0.5) * 4;
      this.hot.spawn({
        position, velocity: _v2, color: i & 1 ? 0xffdda0 : color,
        size: 0.03 * scale, endSize: 0.005, ttl: 0.05 + Math.random() * 0.06,
        gravity: 4, drag: 6, alpha: 1,
      });
    }
    this.flashLight(position, {intensity: 4 * scale, ttl: 0.05, color});
    // A wisp of smoke, so sustained fire visibly fouls the air in front of the player.
    this.soft.spawn({
      position: _v2.copy(position).addScaledVector(_v, 0.2),
      velocity: {x: _v.x * 1.2, y: 0.5, z: _v.z * 1.2},
      color: 0x9a9a9a, size: 0.06 * scale, endSize: 0.4 * scale,
      alpha: 0.22, endAlpha: 0, ttl: 0.5, drag: 1.6, turbulence: 0.6,
    });
  }

  /**
   * A tracer that travels rather than a line drawn instantly: at 260 m/s the streak is visibly in
   * flight across a 100 m shot, which is the cue that tells a player where their shots went.
   */
  tracer(from, to, {speed = 260, color = 0xffe9a8, width = 0.03} = {}) {
    let slot = -1;
    for (let i = 0; i < this.#tracers.length; i++) if (!this.#tracers[i].active) { slot = i; break; }
    if (slot < 0) slot = 0;                                  // saturated: steal the oldest
    const t = this.#tracers[slot];
    t.active = true;
    t.from.copy(from);
    t.dir.copy(to).sub(from);
    t.dist = t.dir.length();
    if (t.dist < 1e-4) { t.active = false; return; }
    t.dir.divideScalar(t.dist);
    t.travelled = 0;
    t.speed = speed;
    t.width = width;
    t.streak = Math.min(t.dist, 7);
    this.#tracerMesh.setColorAt(slot, _col.set(color));
    this.#tracerMesh.instanceColor.needsUpdate = true;
  }

  // ---- surfaces --------------------------------------------------------------------------------

  /**
   * Per-material impact. The differences are deliberately exaggerated: a player should be able to
   * tell from a distance whether they hit the wall, the car, or the person behind them.
   */
  impact(position, normal, {material = 'concrete', scale = 1} = {}) {
    const m = IMPACT[material] ?? IMPACT.concrete;
    _v.copy(normal).normalize();
    if (m.blood) { this.blood(position, _v); return; }

    for (let i = 0; i < m.puff; i++) {
      _v2.copy(_v).multiplyScalar(1.2 + Math.random() * 2.2);
      _v2.x += (Math.random() - 0.5) * 1.8;
      _v2.y += Math.random() * 1.2;
      _v2.z += (Math.random() - 0.5) * 1.8;
      this.soft.spawn({
        position, velocity: _v2, color: m.dust,
        size: 0.05 * scale, endSize: (0.28 + Math.random() * 0.2) * scale,
        alpha: m.dustAlpha, endAlpha: 0, ttl: 0.35 + Math.random() * 0.4,
        gravity: -0.4, drag: 2.4, turbulence: 0.5,
      });
    }
    if (m.sparks) this.sparks(position, {count: m.sparks, speed: m.sparkSpeed, color: m.sparkColor});
    if (m.decal) this.decal(position, _v, {size: m.decalSize * scale, kind: m.decal});
    if (m.flash) this.flashLight(position, {intensity: m.flash, ttl: 0.05, color: m.sparkColor});
  }

  /** @param {'bullet'|'scorch'|'blood'|'streak'} kind */
  decal(position, normal, {size = 0.18, kind = 'bullet'} = {}) {
    const ring = this.#decalRing(kind);
    if (ring) ring.place(position, normal, size, Math.random() * Math.PI * 2);
  }

  #decalRing(kind) {
    let ring = this.#decals.get(kind);
    if (ring) return ring;
    const spec = DECAL_KINDS[kind];
    if (!spec) return null;
    ring = new DecalRing(spec.make(), Math.max(24, Math.round(this.#decalBudget * spec.share)),
                         {ttl: spec.ttl, fadeAt: spec.fadeAt});
    ring.material.color.set(spec.tint ?? 0xffffff);
    this.#decals.set(kind, ring);
    this.scene.add(ring.mesh);
    return ring;
  }

  blood(position, direction) {
    _v.copy(direction).normalize();
    for (let i = 0; i < 14; i++) {
      _v2.copy(_v).multiplyScalar(1.5 + Math.random() * 4);
      _v2.x += (Math.random() - 0.5) * 2.5;
      _v2.y += Math.random() * 1.5;
      _v2.z += (Math.random() - 0.5) * 2.5;
      this.soft.spawn({
        position, velocity: _v2, color: i < 4 ? 0x9c1414 : 0x6b0f0f,
        size: 0.035 + Math.random() * 0.03, endSize: 0.02,
        alpha: 0.95, endAlpha: 0.2, ttl: 0.35 + Math.random() * 0.3,
        gravity: 9, drag: 1.2,
      });
    }
    this.soft.spawn({
      position, color: 0x7d1010, size: 0.12, endSize: 0.34,
      alpha: 0.4, endAlpha: 0, ttl: 0.3, drag: 3,
    });
  }

  sparks(position, {count = 12, speed = 6, color = 0xffcc66} = {}) {
    for (let i = 0; i < count; i++) {
      const a = Math.random() * Math.PI * 2;
      const b = Math.random() * Math.PI;
      const s = speed * (0.4 + Math.random() * 0.9);
      _v2.set(Math.cos(a) * Math.sin(b) * s, Math.abs(Math.cos(b)) * s * 0.9,
              Math.sin(a) * Math.sin(b) * s);
      this.hot.spawn({
        position, velocity: _v2, color,
        size: 0.022, endSize: 0.004, alpha: 1, endAlpha: 0.1,
        ttl: 0.18 + Math.random() * 0.35, gravity: 14, drag: 1.1,
      });
    }
  }

  smoke(position, {scale = 1, ttl = 2.5, color = 0x999999, count = 4, rise = 1.1} = {}) {
    for (let i = 0; i < count; i++) {
      _v2.set((Math.random() - 0.5) * 0.7, rise * (0.6 + Math.random() * 0.8),
              (Math.random() - 0.5) * 0.7);
      this.soft.spawn({
        position, velocity: _v2, color,
        size: 0.3 * scale, endSize: (1.6 + Math.random()) * scale,
        alpha: 0.3, endAlpha: 0, ttl: ttl * (0.7 + Math.random() * 0.6),
        gravity: -0.25, drag: 0.7, turbulence: 0.7,
      });
    }
  }

  explosion(position, {radius = 4, shake = 0.6, color = 0xffb347} = {}) {
    const shell = this.#shells.find((s) => s.life <= 0) ?? this.#shells[0];
    shell.ttl = shell.life = 0.34;
    shell.radius = radius;
    shell.mesh.position.copy(position);
    shell.mesh.material.color.set(color);
    shell.mesh.scale.setScalar(radius * 0.22);
    shell.mesh.visible = true;

    this.sparks(position, {count: 34, speed: radius * 3.4, color: 0xffd27a});
    this.smoke(position, {scale: radius * 0.34, ttl: 2.6, color: 0x4a4a4a, count: 9, rise: 2.2});
    for (let i = 0; i < 10; i++) {
      const a = (i / 10) * Math.PI * 2;
      _v2.set(Math.cos(a) * radius * 1.6, 0.4 + Math.random(), Math.sin(a) * radius * 1.6);
      this.soft.spawn({
        position, velocity: _v2, color: 0x6b6257,
        size: 0.3, endSize: radius * 0.5, alpha: 0.4, endAlpha: 0,
        ttl: 0.7 + Math.random() * 0.4, drag: 2.6, turbulence: 1,
      });
    }
    this.flashLight(position, {intensity: radius * 9, ttl: 0.24, color: 0xffa64d});
    this.dust(position, {count: 12, scale: radius * 0.3});
    if (shake > 0) this.engine.addShake?.(shake, 0.55);
  }

  /** Tyre marks and footprints in dust are the same effect at different sizes. */
  groundStreak(position, yaw, {width = 0.22, length = 0.6, opacity = 0.5} = {}) {
    const ring = this.#decalRing('streak');
    if (!ring) return;
    // Flat on the ground (+Z of the plane onto +Y), then yawed so the length runs along travel.
    _q.setFromUnitVectors(_zAxis, _yAxis);
    _q.multiply(_roll.setFromAxisAngle(_zAxis, -yaw));
    _v2.copy(position);
    _v2.y += 0.014;
    _scale.set(width, length, 1);
    _m.compose(_v2, _q, _scale);
    const i = ring.cursor;
    ring.cursor = (ring.cursor + 1) % ring.capacity;
    ring.claim(i, opacity);
  }

  dust(position, {count = 8, scale = 1, color = 0xb9a888} = {}) {
    for (let i = 0; i < count; i++) {
      const a = Math.random() * Math.PI * 2;
      _v2.set(Math.cos(a) * (1 + Math.random() * 2) * scale, 0.3 + Math.random() * 0.8,
              Math.sin(a) * (1 + Math.random() * 2) * scale);
      this.soft.spawn({
        position, velocity: _v2, color,
        size: 0.12 * scale, endSize: (0.7 + Math.random() * 0.6) * scale,
        alpha: 0.26, endAlpha: 0, ttl: 0.7 + Math.random() * 0.6,
        gravity: -0.3, drag: 1.9, turbulence: 0.5,
      });
    }
  }

  /** Rising number sprite. Cached per (value, crit) so repeat damage costs no canvas work. */
  damageNumber(position, amount, {crit = false} = {}) {
    const slot = this.#numbers.find((n) => n.life <= 0);
    if (!slot) return;
    const text = String(Math.max(1, Math.round(amount)));
    const key = crit ? `!${text}` : text;
    let tex = this.#numberCache.get(key);
    if (!tex) {
      tex = makeNumberTexture(text, crit);
      // Bounded cache: damage values repeat heavily, but a stray float would otherwise grow this
      // without limit over a long match.
      if (this.#numberCache.size >= 96) {
        const oldest = this.#numberCache.keys().next().value;
        this.#numberCache.get(oldest)?.dispose();
        this.#numberCache.delete(oldest);
      }
      this.#numberCache.set(key, tex);
    }
    slot.sprite.material.map = tex;
    slot.sprite.material.needsUpdate = true;
    slot.sprite.position.copy(position);
    slot.sprite.position.x += (Math.random() - 0.5) * 0.3;
    slot.sprite.position.z += (Math.random() - 0.5) * 0.3;
    const s = crit ? 0.62 : 0.44;
    slot.sprite.scale.set(s * 1.6, s, 1);
    slot.sprite.material.opacity = 1;
    slot.sprite.visible = true;
    slot.ttl = slot.life = crit ? 1.1 : 0.85;
    slot.rise = crit ? 1.5 : 1.1;
  }

  // ---- lights ----------------------------------------------------------------------------------

  flashLight(position, {intensity = 3, ttl = 0.06, color = 0xffd08a} = {}) {
    // Prefer a free light; otherwise steal the dimmest, which is the least missed.
    let slot = this.#lights.find((l) => l.life <= 0);
    if (!slot) {
      slot = this.#lights.reduce((a, b) => (a.light.intensity <= b.light.intensity ? a : b));
      if (slot.peak > intensity * 1.5) return;
    }
    slot.light.position.copy(position);
    slot.light.color.set(color);
    slot.light.intensity = intensity;
    slot.light.distance = Math.max(8, intensity * 3);
    slot.light.visible = true;
    slot.ttl = slot.life = ttl;
    slot.peak = intensity;
  }

  // ---- weather ---------------------------------------------------------------------------------

  /**
   * A box of particles that follows the camera and wraps, so 1400 points look like weather across
   * the whole map. Anything that actually filled a city with rain would cost more than the game.
   * @param {'rain'|'snow'|'none'} kind
   * @param {number} intensity 0..1
   */
  weather(kind, intensity = 1) {
    if (kind === 'none' || intensity <= 0) {
      if (this.#weather) this.#weather.points.visible = false;
      this.#weatherKind = 'none';
      return;
    }
    if (!this.#weather) {
      this.#weather = new ParticlePool(1400, {additive: false});
      this.#weather.points.renderOrder = 9;
      this.scene.add(this.#weather.points);
    }
    const w = this.#weather;
    w.points.visible = true;
    w.material.blending = kind === 'rain' ? THREE.AdditiveBlending : THREE.NormalBlending;
    this.#weatherKind = kind;
    this.#weatherIntensity = Math.min(1, intensity);

    const n = Math.round(w.capacity * this.#weatherIntensity);
    const cam = this.engine.camera.position;
    w.clear();
    for (let i = 0; i < n; i++) {
      const isRain = kind === 'rain';
      w.spawn({
        position: {
          x: cam.x + (Math.random() - 0.5) * WEATHER_BOX,
          y: cam.y + Math.random() * WEATHER_H,
          z: cam.z + (Math.random() - 0.5) * WEATHER_BOX,
        },
        velocity: isRain ? {x: 1.5, y: -22, z: 0.8} : {x: 0.7, y: -1.6, z: 0.4},
        color: isRain ? 0x9fc7e8 : 0xffffff,
        size: isRain ? 0.05 : 0.07,
        alpha: isRain ? 0.5 : 0.75,
        endAlpha: isRain ? 0.5 : 0.75,
        ttl: 999, turbulence: isRain ? 0 : 0.5,
      });
    }
  }
  #weatherIntensity = 1;

  // ---- loop ------------------------------------------------------------------------------------

  update(dt) {
    this.#time += dt;
    // Particle pixel size depends on the vertical fov and the drawing buffer height; both can
    // change (quality steps, window resize, ADS zoom), so recompute rather than cache.
    const cam = this.engine.camera;
    const h = this.engine.renderer.domElement.height || 900;
    const scale = cam.isPerspectiveCamera
      ? h / (2 * Math.tan(THREE.MathUtils.degToRad(cam.fov) * 0.5))
      : 600;
    this.hot.material.uniforms.uScale.value = scale;
    this.soft.material.uniforms.uScale.value = scale;

    this.hot.update(dt, this.#time);
    this.soft.update(dt, this.#time);
    for (const ring of this.#decals.values()) ring.update(dt);
    this.#updateTracers(dt);
    this.#updateLights(dt);
    this.#updateFlares(dt);
    this.#updateShells(dt);
    this.#updateNumbers(dt, cam);
    this.#updateWeather(dt, scale);
  }

  #updateTracers(dt) {
    let dirty = false;
    for (let i = 0; i < this.#tracers.length; i++) {
      const t = this.#tracers[i];
      if (!t.active) continue;
      t.travelled += t.speed * dt;
      const head = Math.min(t.travelled, t.dist);
      const tail = Math.max(0, head - t.streak);
      if (tail >= t.dist) {
        t.active = false;
        _m.makeScale(0, 0, 0);
        this.#tracerMesh.setMatrixAt(i, _m);
        dirty = true;
        continue;
      }
      const len = head - tail;
      _v.copy(t.from).addScaledVector(t.dir, (head + tail) * 0.5);
      _q.setFromUnitVectors(_yAxis, t.dir);           // cylinder is built along +Y
      _scale.set(t.width, len, t.width);
      _m.compose(_v, _q, _scale);
      this.#tracerMesh.setMatrixAt(i, _m);
      dirty = true;
    }
    if (dirty) this.#tracerMesh.instanceMatrix.needsUpdate = true;
  }

  #updateLights(dt) {
    for (const l of this.#lights) {
      if (l.life <= 0) continue;
      l.life -= dt;
      if (l.life <= 0) {
        l.light.intensity = 0;
        l.light.visible = false;
        l.peak = 0;
      } else {
        // Square falloff: a muzzle flash is gone before the eye tracks it, an explosion lingers.
        const k = l.life / l.ttl;
        l.light.intensity = l.peak * k * k;
      }
    }
  }

  #takeFlare() { return this.#flares.find((f) => f.life <= 0) ?? null; }

  #updateFlares(dt) {
    for (const f of this.#flares) {
      if (f.life <= 0) continue;
      f.life -= dt;
      if (f.life <= 0) { f.sprite.visible = false; continue; }
      const k = f.life / f.ttl;
      f.sprite.material.opacity = k;
      f.sprite.scale.setScalar(f.scale * (1.35 - 0.35 * k));
    }
  }

  #updateShells(dt) {
    for (const s of this.#shells) {
      if (s.life <= 0) continue;
      s.life -= dt;
      if (s.life <= 0) { s.mesh.visible = false; continue; }
      const t = 1 - s.life / s.ttl;
      s.mesh.scale.setScalar(s.radius * (0.22 + t * 0.95));
      s.mesh.material.opacity = (1 - t) * (1 - t) * 0.9;
    }
  }

  #updateNumbers(dt, camera) {
    for (const n of this.#numbers) {
      if (n.life <= 0) continue;
      n.life -= dt;
      if (n.life <= 0) { n.sprite.visible = false; continue; }
      const t = 1 - n.life / n.ttl;
      n.sprite.position.y += n.rise * dt * (1 - t * 0.6);
      n.sprite.material.opacity = t < 0.65 ? 1 : 1 - (t - 0.65) / 0.35;
      // Shrink slightly with distance so a number 60 m away does not shout as loudly as one at 5 m.
      const d = camera.position.distanceTo(n.sprite.position);
      const k = THREE.MathUtils.clamp(1 + d * 0.02, 1, 2.2);
      const base = n.rise > 1.3 ? 0.62 : 0.44;
      n.sprite.scale.set(base * 1.6 * k, base * k, 1);
    }
  }

  #updateWeather(dt, scale) {
    const w = this.#weather;
    if (!w || !w.points.visible) return;
    w.material.uniforms.uScale.value = scale;
    const cam = this.engine.camera.position;
    const half = WEATHER_BOX * 0.5;
    // Hand-rolled instead of ParticlePool.update: these never die, they wrap around the camera.
    for (let i = 0; i < w.count; i++) {
      const i3 = i * 3;
      w.pos[i3] += w.vel[i3] * dt;
      w.pos[i3 + 1] += w.vel[i3 + 1] * dt;
      w.pos[i3 + 2] += w.vel[i3 + 2] * dt;
      if (this.#weatherKind === 'snow') {
        w.pos[i3] += Math.sin(this.#time * 1.3 + i) * 0.4 * dt;
        w.pos[i3 + 2] += Math.cos(this.#time * 1.1 + i * 0.7) * 0.4 * dt;
      }
      if (w.pos[i3 + 1] < cam.y - 3) w.pos[i3 + 1] += WEATHER_H;
      else if (w.pos[i3 + 1] > cam.y + WEATHER_H - 3) w.pos[i3 + 1] -= WEATHER_H;
      if (w.pos[i3] < cam.x - half) w.pos[i3] += WEATHER_BOX;
      else if (w.pos[i3] > cam.x + half) w.pos[i3] -= WEATHER_BOX;
      if (w.pos[i3 + 2] < cam.z - half) w.pos[i3 + 2] += WEATHER_BOX;
      else if (w.pos[i3 + 2] > cam.z + half) w.pos[i3 + 2] -= WEATHER_BOX;
    }
    w.geometry.setDrawRange(0, w.count);
    w.geometry.attributes.position.needsUpdate = true;
  }

  clear() {
    this.hot.clear();
    this.soft.clear();
    for (const ring of this.#decals.values()) ring.clear();
    for (let i = 0; i < this.#tracers.length; i++) {
      this.#tracers[i].active = false;
      _m.makeScale(0, 0, 0);
      this.#tracerMesh.setMatrixAt(i, _m);
    }
    this.#tracerMesh.instanceMatrix.needsUpdate = true;
    for (const l of this.#lights) { l.life = 0; l.light.intensity = 0; l.light.visible = false; }
    for (const f of this.#flares) { f.life = 0; f.sprite.visible = false; }
    for (const s of this.#shells) { s.life = 0; s.mesh.visible = false; }
    for (const n of this.#numbers) { n.life = 0; n.sprite.visible = false; }
  }

  dispose() {
    this.engine.off?.(this.#update);
    this.clear();
    this.scene.remove(this.hot.points, this.soft.points, this.#tracerMesh);
    this.hot.dispose();
    this.soft.dispose();
    for (const ring of this.#decals.values()) { this.scene.remove(ring.mesh); ring.dispose(); }
    this.#decals.clear();
    this.#tracerMesh.geometry.dispose();
    this.#tracerMesh.material.dispose();
    this.#tracerMesh.dispose();
    for (const l of this.#lights) this.scene.remove(l.light);
    for (const f of this.#flares) { this.scene.remove(f.sprite); f.sprite.material.dispose(); }
    for (const s of this.#shells) { this.scene.remove(s.mesh); s.mesh.material.dispose(); }
    this.#shellGeo.dispose();
    for (const n of this.#numbers) { this.scene.remove(n.sprite); n.sprite.material.dispose(); }
    for (const tex of this.#numberCache.values()) tex.dispose();
    this.#numberCache.clear();
    this.#flareTex.dispose();
    if (this.#weather) { this.scene.remove(this.#weather.points); this.#weather.dispose(); }
  }
}

const TRACER_CAP = 64;
const FLARE_CAP = 12;
const SHELL_CAP = 6;
const NUMBER_CAP = 24;
const WEATHER_BOX = 70;
const WEATHER_H = 34;

/** Per-material impact recipes. Tuned to be told apart at 40 m, not to be physically accurate. */
const IMPACT = {
  concrete: {puff: 5, dust: 0xbdb7ad, dustAlpha: 0.4, sparks: 3, sparkSpeed: 4,
             sparkColor: 0xffd9a0, decal: 'bullet', decalSize: 0.16, flash: 0},
  metal:    {puff: 2, dust: 0xc9c9c9, dustAlpha: 0.2, sparks: 16, sparkSpeed: 9,
             sparkColor: 0xfff0c0, decal: 'scorch', decalSize: 0.13, flash: 1.6},
  dirt:     {puff: 7, dust: 0x8f7a5c, dustAlpha: 0.5, sparks: 0, sparkSpeed: 0,
             sparkColor: 0, decal: 'scorch', decalSize: 0.22, flash: 0},
  grass:    {puff: 6, dust: 0x6f7f4a, dustAlpha: 0.42, sparks: 0, sparkSpeed: 0,
             sparkColor: 0, decal: null, decalSize: 0, flash: 0},
  sand:     {puff: 8, dust: 0xd8c295, dustAlpha: 0.5, sparks: 0, sparkSpeed: 0,
             sparkColor: 0, decal: 'scorch', decalSize: 0.24, flash: 0},
  wood:     {puff: 4, dust: 0xa8794a, dustAlpha: 0.4, sparks: 5, sparkSpeed: 4,
             sparkColor: 0xd8a464, decal: 'bullet', decalSize: 0.17, flash: 0},
  glass:    {puff: 2, dust: 0xdfefff, dustAlpha: 0.3, sparks: 20, sparkSpeed: 6,
             sparkColor: 0xdff2ff, decal: null, decalSize: 0, flash: 0.8},
  water:    {puff: 8, dust: 0xa9cfe0, dustAlpha: 0.45, sparks: 6, sparkSpeed: 5,
             sparkColor: 0xd6f0ff, decal: null, decalSize: 0, flash: 0},
  flesh:    {blood: true},
};

const DECAL_KINDS = {
  bullet: {share: 0.5, ttl: 26, fadeAt: 0.85, make: () => makeHoleTexture()},
  scorch: {share: 0.25, ttl: 22, fadeAt: 0.7, make: () => makeSmudgeTexture(0x2a2622)},
  blood:  {share: 0.15, ttl: 30, fadeAt: 0.8, make: () => makeSmudgeTexture(0x6d0f0f)},
  streak: {share: 0.6, ttl: 9, fadeAt: 0.6, make: () => makeStreakTexture()},
};

// ------------------------------------------------------------------------------------------------
// Generated textures — no files to download, and they scale with the display.
// ------------------------------------------------------------------------------------------------

function canvas2d(size) {
  const c = document.createElement('canvas');
  c.width = c.height = size;
  return [c, c.getContext('2d')];
}

function finish(c, {srgb = true} = {}) {
  const t = new THREE.CanvasTexture(c);
  if (srgb) t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = 4;
  t.needsUpdate = true;
  return t;
}

/** Four-point star with a hot core: reads as a muzzle flash at any size. */
function makeFlareTexture() {
  const [c, x] = canvas2d(128);
  const g = x.createRadialGradient(64, 64, 0, 64, 64, 64);
  g.addColorStop(0, 'rgba(255,255,255,1)');
  g.addColorStop(0.18, 'rgba(255,228,170,0.95)');
  g.addColorStop(0.45, 'rgba(255,170,70,0.35)');
  g.addColorStop(1, 'rgba(255,140,40,0)');
  x.fillStyle = g;
  x.fillRect(0, 0, 128, 128);
  x.globalCompositeOperation = 'lighter';
  x.strokeStyle = 'rgba(255,240,200,0.75)';
  x.lineCap = 'round';
  for (let i = 0; i < 4; i++) {
    const a = (i / 4) * Math.PI * 2 + Math.PI / 8;
    x.lineWidth = i % 2 ? 3 : 6;
    x.beginPath();
    x.moveTo(64 - Math.cos(a) * 58, 64 - Math.sin(a) * 58);
    x.lineTo(64 + Math.cos(a) * 58, 64 + Math.sin(a) * 58);
    x.stroke();
  }
  return finish(c);
}

/** Bullet hole: dark centre, bright chipped rim, radial cracks. */
function makeHoleTexture() {
  const [c, x] = canvas2d(64);
  x.clearRect(0, 0, 64, 64);
  const g = x.createRadialGradient(32, 32, 2, 32, 32, 30);
  g.addColorStop(0, 'rgba(10,9,8,0.95)');
  g.addColorStop(0.35, 'rgba(30,27,24,0.8)');
  g.addColorStop(0.6, 'rgba(120,112,102,0.42)');
  g.addColorStop(1, 'rgba(140,132,120,0)');
  x.fillStyle = g;
  x.beginPath();
  x.arc(32, 32, 30, 0, Math.PI * 2);
  x.fill();
  x.strokeStyle = 'rgba(200,192,178,0.35)';
  x.lineWidth = 1;
  for (let i = 0; i < 9; i++) {
    const a = (i / 9) * Math.PI * 2 + i * 0.31;
    const r0 = 7 + (i % 3) * 2;
    const r1 = r0 + 8 + (i % 4) * 4;
    x.beginPath();
    x.moveTo(32 + Math.cos(a) * r0, 32 + Math.sin(a) * r0);
    x.lineTo(32 + Math.cos(a) * r1, 32 + Math.sin(a) * r1);
    x.stroke();
  }
  return finish(c);
}

/** Irregular soft blob for scorch and blood pools. */
function makeSmudgeTexture(hex) {
  const [c, x] = canvas2d(64);
  const col = new THREE.Color(hex);
  const rgb = `${Math.round(col.r * 255)},${Math.round(col.g * 255)},${Math.round(col.b * 255)}`;
  for (let i = 0; i < 7; i++) {
    const a = (i / 7) * Math.PI * 2;
    const cx = 32 + Math.cos(a) * (4 + i * 1.5);
    const cy = 32 + Math.sin(a) * (4 + i * 1.5);
    const r = 12 + (i % 3) * 6;
    const g = x.createRadialGradient(cx, cy, 0, cx, cy, r);
    g.addColorStop(0, `rgba(${rgb},0.55)`);
    g.addColorStop(1, `rgba(${rgb},0)`);
    x.fillStyle = g;
    x.beginPath();
    x.arc(cx, cy, r, 0, Math.PI * 2);
    x.fill();
  }
  return finish(c);
}

/** Tyre mark: dark along the length, feathered at the edges. */
function makeStreakTexture() {
  const [c, x] = canvas2d(64);
  const g = x.createLinearGradient(0, 0, 64, 0);
  g.addColorStop(0, 'rgba(20,18,17,0)');
  g.addColorStop(0.3, 'rgba(20,18,17,0.85)');
  g.addColorStop(0.7, 'rgba(20,18,17,0.85)');
  g.addColorStop(1, 'rgba(20,18,17,0)');
  x.fillStyle = g;
  x.fillRect(0, 0, 64, 64);
  const fade = x.createLinearGradient(0, 0, 0, 64);
  fade.addColorStop(0, 'rgba(0,0,0,0.25)');
  fade.addColorStop(0.5, 'rgba(0,0,0,0)');
  fade.addColorStop(1, 'rgba(0,0,0,0.25)');
  x.globalCompositeOperation = 'destination-out';
  x.fillStyle = fade;
  x.fillRect(0, 0, 64, 64);
  return finish(c);
}

/** Damage number: heavy mono digits with a dark outline so they read over any background. */
function makeNumberTexture(text, crit) {
  const w = 128, h = 80;
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  const x = c.getContext('2d');
  x.font = `700 ${crit ? 54 : 44}px ui-monospace, SFMono-Regular, Menlo, monospace`;
  x.textAlign = 'center';
  x.textBaseline = 'middle';
  x.lineJoin = 'round';
  x.lineWidth = 7;
  x.strokeStyle = 'rgba(0,0,0,0.85)';
  x.strokeText(text, w / 2, h / 2);
  x.fillStyle = crit ? '#ffd166' : '#ffffff';
  x.fillText(text, w / 2, h / 2);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  t.needsUpdate = true;
  return t;
}
