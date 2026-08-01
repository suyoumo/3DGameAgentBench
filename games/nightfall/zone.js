/**
 * The shrinking play zone.
 *
 * Mechanically this is four numbers (centre, radius, timer, phase) and one damage tick, but the
 * *presentation* is what makes it a threat rather than a rule, so most of this file is the wall.
 *
 * The wall is a single cylinder with a custom shader rather than a texture-scrolled mesh, for one
 * reason worth naming: the player is usually *inside* it, so it has to be visible from within, not
 * fog it up, and fade out near the ground so it does not hide the fight at your feet. That is three
 * conditions a stock material cannot express at once, and about fifteen lines of GLSL that can.
 *
 * The phase schedule is the one real design decision. PUBG's pacing works because each phase has a
 * *warning* period (you can see where you must go, and you have time) followed by a *closing* period
 * (the wall is moving and you are running). Copying that shape matters far more than copying the
 * exact durations, so: eight phases, warning shrinks from 40 s to 12 s, closing stays around 25 s,
 * damage per second climbs from 0.6 to 12 — early zone is a nuisance, late zone is a death sentence.
 */
import { THREE } from '../engine/index.js';

/**
 * @typedef {object} ZonePhase
 * @property {number} warn    seconds the next circle is visible before it starts closing
 * @property {number} close   seconds the wall takes to travel
 * @property {number} shrink  next radius as a fraction of the current one
 * @property {number} dps     damage per second outside
 */

/** @type {ZonePhase[]} */
export const PHASES = [
  {warn: 40, close: 32, shrink: 0.62, dps: 0.6},
  {warn: 34, close: 30, shrink: 0.60, dps: 1.1},
  {warn: 28, close: 28, shrink: 0.60, dps: 2.0},
  {warn: 24, close: 26, shrink: 0.58, dps: 3.5},
  {warn: 20, close: 24, shrink: 0.58, dps: 5.5},
  {warn: 16, close: 22, shrink: 0.55, dps: 8.0},
  {warn: 14, close: 20, shrink: 0.55, dps: 10.0},
  {warn: 12, close: 18, shrink: 0.40, dps: 12.0},
];

export class Zone {
  /**
   * @param {object} opts
   * @param {THREE.Scene} opts.scene
   * @param {number} opts.radius        starting radius
   * @param {number} [opts.arena]       half-extent of the map; the next centre stays inside it
   * @param {() => number} [opts.rng]
   * @param {number} [opts.firstWarn=25] seconds before the first circle appears
   */
  constructor({scene, radius, arena = 170, rng = Math.random, firstWarn = 25}) {
    this.scene = scene;
    this.rng = rng;
    this.arena = arena;

    this.centre = new THREE.Vector2(0, 0);
    this.radius = radius;
    this.nextCentre = new THREE.Vector2(0, 0);
    this.nextRadius = radius;

    this.phase = 0;
    this.state = 'warn';         // 'warn' | 'closing' | 'final'
    this.timer = firstWarn;
    this.dps = 0.6;

    this.#from = {c: this.centre.clone(), r: radius};
    this.#pickNext();

    this.mesh = makeWall(radius);
    scene.add(this.mesh);
    this.#syncMesh();
  }

  #from;

  /**
   * @param {number} dt
   * @returns {'closing'|'warn'|'done'|null} phase transition this frame, for the announcer
   */
  update(dt, elapsed = 0) {
    let event = null;
    this.timer -= dt;

    if (this.state === 'warn') {
      if (this.timer <= 0) {
        this.state = 'closing';
        this.#from.c.copy(this.centre);
        this.#from.r = this.radius;
        this.timer = PHASES[this.phase].close;
        this.#closeFor = this.timer;
        event = 'closing';
      }
    } else if (this.state === 'closing') {
      const p = PHASES[this.phase];
      // Smoothstep rather than linear: the wall easing in and out reads as a physical thing being
      // dragged, and linear motion at this scale looks like a UI animation.
      const t = 1 - THREE.MathUtils.clamp(this.timer / this.#closeFor, 0, 1);
      const k = t * t * (3 - 2 * t);
      this.radius = THREE.MathUtils.lerp(this.#from.r, this.nextRadius, k);
      this.centre.lerpVectors(this.#from.c, this.nextCentre, k);
      this.dps = p.dps;
      if (this.timer <= 0) {
        this.radius = this.nextRadius;
        this.centre.copy(this.nextCentre);
        this.phase++;
        if (this.phase >= PHASES.length || this.radius < 6) {
          this.state = 'final';
          this.timer = Infinity;
          event = 'done';
        } else {
          this.state = 'warn';
          this.timer = PHASES[this.phase].warn;
          this.#pickNext();
          event = 'warn';
        }
      }
    }

    this.#syncMesh(elapsed);
    return event;
  }

  #closeFor = 1;

  /**
   * Choose the next circle.
   *
   * The offset is deliberately *not* uniform in the annulus: `pow(rng, 0.7)` biases it outward, so
   * circles usually move rather than nesting concentrically. A zone that keeps re-centring on itself
   * produces a game where nobody has to move, which is the failure mode this line exists to avoid.
   */
  #pickNext() {
    const p = PHASES[this.phase];
    this.nextRadius = Math.max(5, this.radius * p.shrink);
    const slack = this.radius - this.nextRadius;
    for (let attempt = 0; attempt < 24; attempt++) {
      const a = this.rng() * Math.PI * 2;
      const d = Math.pow(this.rng(), 0.7) * slack * 0.92;
      const x = this.centre.x + Math.cos(a) * d;
      const z = this.centre.y + Math.sin(a) * d;
      // Keep the circle inside the fence, or the last fight happens against a wall you cannot pass.
      if (Math.hypot(x, z) + this.nextRadius <= this.arena - 4) {
        this.nextCentre.set(x, z);
        return;
      }
    }
    this.nextCentre.copy(this.centre);   // give up and nest; better than a circle out of bounds
  }

  #syncMesh(elapsed = 0) {
    this.mesh.position.set(this.centre.x, 0, this.centre.y);
    this.mesh.scale.set(this.radius, 1, this.radius);
    const u = this.mesh.material.uniforms;
    u.uTime.value = elapsed;
    u.uRadius.value = this.radius;
    // The wall glows harder while it is actually moving: the visual difference between "you have
    // time" and "run" should not require reading the HUD.
    u.uHeat.value = this.state === 'closing' ? 1 : 0.45;
  }

  /** @param {THREE.Vector3|{x:number,z:number}} p @returns {number} metres outside, 0 if inside */
  distanceOutside(p) {
    const d = Math.hypot(p.x - this.centre.x, p.z - this.centre.y);
    return Math.max(0, d - this.radius);
  }

  /** @returns {number} damage to apply this frame to something at `p`. */
  damage(p, dt) {
    return this.distanceOutside(p) > 0 ? this.dps * dt : 0;
  }

  /**
   * A point inside the *upcoming* circle for a bot to run to. Bots aim for a ring at 70% of the
   * radius rather than the centre, because eight bots converging on one point is a pile-up.
   * @param {() => number} [rng]
   */
  safePoint(rng = this.rng, out = new THREE.Vector3()) {
    const c = this.state === 'warn' ? this.nextCentre : this.centre;
    const r = this.state === 'warn' ? this.nextRadius : this.radius;
    const a = rng() * Math.PI * 2;
    const d = Math.sqrt(rng()) * r * 0.7;
    return out.set(c.x + Math.cos(a) * d, 0, c.y + Math.sin(a) * d);
  }

  /** Seconds until the wall next starts moving, or 0 while it already is. */
  get warnRemaining() { return this.state === 'warn' ? Math.max(0, this.timer) : 0; }
  get closing() { return this.state === 'closing'; }

  dispose() {
    this.mesh.geometry.dispose();
    this.mesh.material.dispose();
    this.mesh.removeFromParent();
  }
}

/**
 * The wall: an open-ended cylinder of unit radius, scaled per frame.
 *
 * `side: DoubleSide` and no depth write are both load-bearing. The player is inside the cylinder
 * looking at its far side, which is a back face; and a translucent 60 m wall that writes depth
 * z-fights with every particle and tracer behind it.
 */
function makeWall(radius) {
  const geo = new THREE.CylinderGeometry(1, 1, 1, 96, 1, true);
  // Unit radius and unit height, positioned so the base sits on the ground; scale.y stays 1 and the
  // height is baked in, because scaling y would stretch the noise along with the mesh.
  geo.scale(1, 44, 1);
  geo.translate(0, 22, 0);

  const mat = new THREE.ShaderMaterial({
    uniforms: {
      uTime: {value: 0},
      uRadius: {value: radius},
      uHeat: {value: 0.5},
      uColor: {value: new THREE.Color(0x2f7fff)},
      uHot: {value: new THREE.Color(0x9fd8ff)},
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.AdditiveBlending,
    vertexShader: /* glsl */`
      varying vec2 vUv;
      varying float vHeight;
      void main() {
        vUv = uv;
        vHeight = position.y;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }`,
    fragmentShader: /* glsl */`
      uniform float uTime, uRadius, uHeat;
      uniform vec3 uColor, uHot;
      varying vec2 vUv;
      varying float vHeight;

      // Two-octave value noise — this is what *builds* the streaks, so it is load-bearing rather
      // than a dither on top. Two octaves is enough for a broad column with detail inside it; a full
      // fBm on a surface this transparent is spending fragments on something nobody can see.
      float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
      float noise(vec2 p) {
        vec2 i = floor(p), f = fract(p);
        f = f * f * (3.0 - 2.0 * f);
        return mix(mix(hash(i), hash(i + vec2(1,0)), f.x),
                   mix(hash(i + vec2(0,1)), hash(i + vec2(1,1)), f.x), f.y);
      }

      void main() {
        // UV.x wraps the circumference, so scaling it by the radius keeps the cell size constant in
        // metres — otherwise the pattern stretches as the circle shrinks and the wall visibly changes
        // material on the last phase.
        float around = vUv.x * uRadius;

        // Vertical streaks, and they are deliberately the *dominant* structure. A column of light
        // running the wall's full height reads as an energy curtain, and it is the shape that tells
        // you where the boundary is: you locate a wall by its verticals.
        //
        // The first version made the height term dominant instead -- 0.55 + 0.45*sin(vHeight * 1.9),
        // which over a 44 m wall is thirteen horizontal rings -- and it rendered as a sheet of
        // corrugated metal hanging in the sky. Same noise, same falloff, wrong axis.
        float col = noise(vec2(around * 1.6, uTime * 0.09));
        float fine = noise(vec2(around * 5.5, uTime * 0.16 + 11.0));
        float n = col * 0.72 + fine * 0.28;
        float streak = pow(n, 2.2);   // sparse bright columns rather than an even wash

        // Vertical falloff: bright at the base where it matters for judging the boundary, gone by
        // the top so the wall does not become a ceiling.
        float fade = exp(-vHeight * 0.075);
        // ...but pulled *down* in the lowest metre, so a player standing at the edge can still see
        // their own feet and the ground they are about to be shot on.
        fade *= smoothstep(0.0, 1.6, vHeight);

        // Upward drift, held at roughly a tenth of the streaks' contrast. Enough that the wall is
        // alive and you can see which way it is flowing; not enough to bring the corrugation back.
        float drift = 0.93 + 0.07 * sin(vHeight * 0.5 - uTime * 2.4 + col * 6.2);

        float a = fade * drift * (0.25 + 1.15 * streak) * (0.16 + 0.30 * uHeat);

        // The hot core belongs to the bright columns, so the streaks read as hotter gas and not just
        // as a brightness ramp over one flat colour.
        vec3 c = mix(uColor, uHot, streak * (0.4 + 0.6 * uHeat));
        gl_FragColor = vec4(c * (0.7 + 1.5 * uHeat), a);
      }`,
  });

  const m = new THREE.Mesh(geo, mat);
  m.name = 'zone_wall';
  m.frustumCulled = false;   // the player is inside it; its bounding sphere is a lie worth ignoring
  m.renderOrder = 8;
  return m;
}
