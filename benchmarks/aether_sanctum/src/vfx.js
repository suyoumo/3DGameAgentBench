/* ═══════════════════════════════════════════════════════════════════════════
   VFX — every transient thing on screen: sparks, beams, shockwaves, rifts,
   tethers, ambient motes. Pooled and batched; the whole layer costs 7 draw
   calls no matter how busy the fight gets.

   Nothing here knows what an enemy is. Beams broadcast themselves on the bus
   each frame and let the combat layer decide whether they hit something.
   ═══════════════════════════════════════════════════════════════════════════ */

/* scratch vectors: one module scope is shared by every chunk, hence the prefix */
const _fxC = new THREE.Color();
const _fxA = V3(), _fxB = V3(), _fxD = V3();
const _fxUp = V3(0, 1, 0);

const SPARK_MAX = 1100;
const BEAM_MAX = 40;
const WAVE_MAX = 10;
const RIFT_MAX = 9;

/* ── point-sprite shader: per-particle size, colour and fade in one draw ────── */
const SparkShader = {
  uniforms: { uTex: { value: null }, uScale: { value: 340 } },
  vertexShader: /* glsl */`
    attribute float aSize;
    attribute float aFade;
    attribute vec3 aTint;
    varying vec3 vTint;
    varying float vFade;
    uniform float uScale;
    void main() {
      vTint = aTint; vFade = aFade;
      vec4 mv = modelViewMatrix * vec4(position, 1.0);
      gl_PointSize = aSize * uScale / max(-mv.z, 0.001);
      gl_Position = projectionMatrix * mv;
    }`,
  fragmentShader: /* glsl */`
    uniform sampler2D uTex;
    varying vec3 vTint;
    varying float vFade;
    void main() {
      float a = texture2D(uTex, gl_PointCoord).a * vFade;
      if (a < 0.004) discard;
      gl_FragColor = vec4(vTint * a, a);
    }`,
};

/* Tether between a carried relic and the brazier it is charging. A scrolling
   gradient along a stretched cylinder reads as flowing energy for almost free. */
const TetherShader = {
  uniforms: {
    uColor: { value: new THREE.Color(1, 1, 1) },
    uTime: { value: 0 },
    uAlpha: { value: 1 },
  },
  vertexShader: /* glsl */`
    varying vec2 vUv;
    void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
  fragmentShader: /* glsl */`
    uniform vec3 uColor; uniform float uTime; uniform float uAlpha;
    varying vec2 vUv;
    void main() {
      float flow = fract(vUv.y * 3.0 - uTime * 1.6);
      float pulse = smoothstep(0.0, 0.45, flow) * smoothstep(1.0, 0.55, flow);
      float core = smoothstep(0.5, 0.0, abs(vUv.x - 0.5) * 2.0);
      float a = (0.28 + pulse * 0.95) * core * uAlpha;
      // taper both ends so the cylinder never shows a hard cut
      a *= smoothstep(0.0, 0.10, vUv.y) * smoothstep(1.0, 0.86, vUv.y);
      gl_FragColor = vec4(uColor * a, a);
    }`,
};

const VFX = {
  sparks: null,
  beams: [],
  waves: [],
  rifts: [],
  tethers: [],
  _sparkCursor: 0,
  _live: 0,
  _tmp: null,

  init(game, assets) {
    this.game = game;
    this.scene = game.scene;
    this.group = new THREE.Group();
    this.group.name = 'vfx';
    this.scene.add(this.group);
    this._tmp = { a: V3(), b: V3(), c: V3(), q: new THREE.Quaternion(), m: new THREE.Matrix4() };

    this._buildSparks();
    this._buildBeams();
    this._buildWaves();
    this._buildRifts();
    this._buildTethers();
    this._buildMotes();

    // No VFX subscriptions here on purpose. 'impact' / 'dissolve' / 'ignite' /
    // 'footfall' / 'pulse' are notifications for audio, the HUD and enemy logic; every
    // site that emits one already calls the matching VFX method directly, with the
    // world position it owns. Subscribing would draw each effect twice — and since
    // those payloads carry only {power} / {index} / nothing at all, the duplicate
    // would throw on pos.x, which aborts the rest of that frame's entity updates.
  },

  /* ── spark field ─────────────────────────────────────────────────────────── */
  _buildSparks() {
    const g = new THREE.BufferGeometry();
    const pos = new Float32Array(SPARK_MAX * 3);
    const tint = new Float32Array(SPARK_MAX * 3);
    const size = new Float32Array(SPARK_MAX);
    const fade = new Float32Array(SPARK_MAX);
    g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    g.setAttribute('aTint', new THREE.BufferAttribute(tint, 3));
    g.setAttribute('aSize', new THREE.BufferAttribute(size, 1));
    g.setAttribute('aFade', new THREE.BufferAttribute(fade, 1));
    g.boundingSphere = new THREE.Sphere(V3(0, 0, 0), 400);   // never frustum-cull the field

    const mat = new THREE.ShaderMaterial({
      uniforms: THREE.UniformsUtils.clone(SparkShader.uniforms),
      vertexShader: SparkShader.vertexShader,
      fragmentShader: SparkShader.fragmentShader,
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    });
    mat.uniforms.uTex.value = TEX.spark;

    const points = new THREE.Points(g, mat);
    points.frustumCulled = false;
    points.renderOrder = 6;
    this.group.add(points);

    this.sparks = {
      points, geo: g, pos, tint, size, fade,
      vel: new Float32Array(SPARK_MAX * 3),
      life: new Float32Array(SPARK_MAX),
      max: new Float32Array(SPARK_MAX),
      base: new Float32Array(SPARK_MAX),
      drag: new Float32Array(SPARK_MAX),
      grav: new Float32Array(SPARK_MAX),
    };
  },

  /** Emit one spark. All the burst helpers below are thin wrappers over this. */
  spark(x, y, z, vx, vy, vz, color, size, life, gravity = -9, drag = 2.4) {
    const s = this.sparks;
    const i = this._sparkCursor = (this._sparkCursor + 1) % SPARK_MAX;
    const i3 = i * 3;
    s.pos[i3] = x; s.pos[i3 + 1] = y; s.pos[i3 + 2] = z;
    s.vel[i3] = vx; s.vel[i3 + 1] = vy; s.vel[i3 + 2] = vz;
    _fxC.set(color);
    s.tint[i3] = _fxC.r; s.tint[i3 + 1] = _fxC.g; s.tint[i3 + 2] = _fxC.b;
    s.size[i] = size; s.base[i] = size;
    s.life[i] = life; s.max[i] = life; s.fade[i] = 1;
    s.grav[i] = gravity; s.drag[i] = drag;
  },

  _updateSparks(dt) {
    const s = this.sparks;
    let live = 0;
    for (let i = 0; i < SPARK_MAX; i++) {
      if (s.life[i] <= 0) { if (s.fade[i] !== 0) { s.fade[i] = 0; s.size[i] = 0; } continue; }
      s.life[i] -= dt;
      const i3 = i * 3;
      if (s.life[i] <= 0) { s.fade[i] = 0; s.size[i] = 0; continue; }
      const k = 1 - Math.exp(-s.drag[i] * dt);
      s.vel[i3] -= s.vel[i3] * k;
      s.vel[i3 + 1] += s.grav[i] * dt - s.vel[i3 + 1] * k;
      s.vel[i3 + 2] -= s.vel[i3 + 2] * k;
      s.pos[i3] += s.vel[i3] * dt;
      s.pos[i3 + 1] += s.vel[i3 + 1] * dt;
      s.pos[i3 + 2] += s.vel[i3 + 2] * dt;
      const t = s.life[i] / s.max[i];
      s.fade[i] = t * t;                       // quadratic falloff reads hotter
      s.size[i] = s.base[i] * (0.35 + t * 0.65);
      live++;
    }
    this._live = live;
    s.geo.attributes.position.needsUpdate = true;
    s.geo.attributes.aTint.needsUpdate = true;
    s.geo.attributes.aSize.needsUpdate = true;
    s.geo.attributes.aFade.needsUpdate = true;
  },

  /* ── burst vocabulary ────────────────────────────────────────────────────── */
  impact(pos, normal, color = PAL.aether, power = 1) {
    const n = Math.round(10 + power * 14);
    for (let i = 0; i < n; i++) {
      const sp = rand(3, 13) * power;
      // hemisphere biased along the surface normal
      const dir = _fxA.set(rand(-1, 1), rand(-1, 1), rand(-1, 1)).normalize();
      if (normal) dir.addScaledVector(normal, 1.1).normalize();
      this.spark(pos.x, pos.y, pos.z, dir.x * sp, dir.y * sp + 2, dir.z * sp,
                 i % 5 === 0 ? PAL.aetherHot : color,
                 rand(0.07, 0.2) * power, rand(0.2, 0.55), -13, 4.2);
    }
    // one bright flash core
    this.spark(pos.x, pos.y, pos.z, 0, 0.6, 0, PAL.aetherHot, 0.95 * power, 0.11, 0, 8);
  },

  dissolve(pos, color = PAL.blight, scale = 1) {
    for (let i = 0; i < 64; i++) {
      const a = rand(0, TAU), r = rand(0, 0.65) * scale;
      const up = rand(0.1, 2.4) * scale;
      this.spark(pos.x + Math.cos(a) * r, pos.y + up, pos.z + Math.sin(a) * r,
                 Math.cos(a) * rand(0.4, 2.4), rand(2.6, 8.5) * scale, Math.sin(a) * rand(0.4, 2.4),
                 i % 4 === 0 ? PAL.aether : color,
                 rand(0.09, 0.26) * scale, rand(0.7, 1.7), 1.2, 0.8);
    }
    this.shockwave(pos, 4.4 * scale, color, 0.5);
  },

  ignite(pos, color = PAL.gold) {
    for (let i = 0; i < 130; i++) {
      const a = rand(0, TAU), r = rand(0, 1.3);
      this.spark(pos.x + Math.cos(a) * r, pos.y + rand(0, 0.5), pos.z + Math.sin(a) * r,
                 Math.cos(a) * rand(1, 5), rand(4, 15), Math.sin(a) * rand(1, 5),
                 i % 3 === 0 ? PAL.aetherHot : color, rand(0.1, 0.3), rand(0.9, 2.2), 0.6, 0.7);
    }
    this.shockwave(pos, 13, color, 1.15);
  },

  footfall(pos, hard = false) {
    // Every step in the game — player walk, jump, dash, enemy stride — funnels
    // through here, so this is the one place the audio layer can be told about one.
    bus.emit('footfall', { pos, hard });
    const n = hard ? 9 : 3;
    for (let i = 0; i < n; i++) {
      const a = rand(0, TAU);
      this.spark(pos.x + Math.cos(a) * 0.3, pos.y + 0.05, pos.z + Math.sin(a) * 0.3,
                 Math.cos(a) * rand(0.6, 2.4), rand(0.4, 2.2), Math.sin(a) * rand(0.6, 2.4),
                 PAL.marble, rand(0.05, 0.13), rand(0.2, 0.5), -7, 5);
    }
  },

  /** Continuous ember stream from a lit brazier bowl. Called every frame. */
  ember(pos, rate, color = PAL.gold) {
    this._emberAcc = (this._emberAcc || 0) + rate * G.dt;
    while (this._emberAcc >= 1) {
      this._emberAcc -= 1;
      const a = rand(0, TAU), r = rand(0, 0.95);
      this.spark(pos.x + Math.cos(a) * r, pos.y + rand(-0.1, 0.3), pos.z + Math.sin(a) * r,
                 Math.cos(a) * rand(0.1, 0.9), rand(1.6, 4.4), Math.sin(a) * rand(0.1, 0.9),
                 rng() > 0.75 ? PAL.aetherHot : color, rand(0.06, 0.16), rand(1.1, 2.4), 0.9, 0.5);
    }
  },

  /* ── beams ───────────────────────────────────────────────────────────────── */
  _buildBeams() {
    const geo = new THREE.CapsuleGeometry(CFG.beam.radius, 2.1, 4, 10);
    geo.rotateX(Math.PI / 2);                 // lie along -Z so lookAt() aims it
    const mat = new THREE.MeshBasicMaterial({
      color: 0xffffff, transparent: true, opacity: 0.95,
      blending: THREE.AdditiveBlending, depthWrite: false, fog: false,
    });
    const inst = new THREE.InstancedMesh(geo, mat, BEAM_MAX);
    inst.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    inst.instanceColor = new THREE.InstancedBufferAttribute(new Float32Array(BEAM_MAX * 3), 3);
    inst.instanceColor.setUsage(THREE.DynamicDrawUsage);
    inst.count = 0;
    inst.frustumCulled = false;
    inst.renderOrder = 5;
    this.group.add(inst);
    this.beamMesh = inst;

    // soft halo billboards riding the same positions
    const hmat = new THREE.SpriteMaterial({
      map: TEX.glow, blending: THREE.AdditiveBlending, depthWrite: false,
      transparent: true, fog: false,
    });
    this.beamHalos = [];
    for (let i = 0; i < BEAM_MAX; i++) {
      const s = new THREE.Sprite(hmat.clone());
      s.visible = false; s.renderOrder = 5;
      this.group.add(s);
      this.beamHalos.push(s);
    }
  },

  /** Fire a projectile. `owner` is 'player' or 'enemy'; combat listens on the bus. */
  beam(origin, dir, opts = {}) {
    if (this.beams.length >= BEAM_MAX) this.beams.shift();
    const b = {
      pos: origin.clone(),
      vel: dir.clone().normalize().multiplyScalar(opts.speed || CFG.beam.speed),
      life: opts.life || CFG.beam.life,
      color: new THREE.Color(opts.color || PAL.aether),
      damage: opts.damage != null ? opts.damage : CFG.beam.damage,
      radius: opts.radius || CFG.beam.hitRadius,
      owner: opts.owner || 'player',
      dead: false,
      hitPos: null,
    };
    this.beams.push(b);
    // muzzle flash
    for (let i = 0; i < 7; i++) {
      const j = _fxA.copy(b.vel).multiplyScalar(0.06).add(
        _fxB.set(rand(-1, 1), rand(-1, 1), rand(-1, 1)).multiplyScalar(2.2));
      this.spark(origin.x, origin.y, origin.z, j.x, j.y, j.z, PAL.aetherHot,
                 rand(0.1, 0.24), rand(0.06, 0.16), 0, 9);
    }
    return b;
  },

  _updateBeams(dt) {
    const inst = this.beamMesh;
    const m = this._tmp.m;
    let n = 0;

    for (let i = this.beams.length - 1; i >= 0; i--) {
      const b = this.beams[i];
      b.life -= dt;
      _fxA.copy(b.vel).multiplyScalar(dt);
      b.pos.add(_fxA);

      // world bounds and floor
      const gy = WORLD.groundY(b.pos.x, b.pos.z);
      if (b.pos.y < gy + 0.05) {
        b.dead = true;
        b.hitPos = b.pos.clone();
        b.hitPos.y = gy;
        _fxB.set(0, 1, 0);
        this.impact(b.hitPos, _fxB, b.color.getHex(), 0.7);
        LOOK.ripple(b.hitPos, 0.5);
      }
      if (Math.hypot(b.pos.x, b.pos.z) > 78 || b.pos.y > 70) b.dead = true;

      // let the combat layer resolve hits against whatever it owns
      if (!b.dead) bus.emit('beam-move', b);

      if (b.dead || b.life <= 0) {
        if (b.dead && !b.hitPos) this.impact(b.pos, null, b.color.getHex(), 0.8);
        this.beams.splice(i, 1);
        continue;
      }

      // trail
      if (G.frame % 2 === 0) {
        this.spark(b.pos.x, b.pos.y, b.pos.z, rand(-0.7, 0.7), rand(-0.4, 0.9), rand(-0.7, 0.7),
                   b.color.getHex(), rand(0.09, 0.19), rand(0.12, 0.3), -1, 4);
      }

      // instance transform: stretch along travel direction
      _fxA.copy(b.pos).add(_fxB.copy(b.vel).multiplyScalar(dt * 0.5));
      _fxB.copy(b.pos).add(b.vel);
      m.lookAt(_fxA, _fxB, _fxUp);
      m.setPosition(_fxA);
      const stretch = clamp(b.vel.length() / CFG.beam.speed, 0.6, 1.6);
      m.scale(_fxD.set(1, 1, stretch));
      inst.setMatrixAt(n, m);
      inst.setColorAt(n, _fxC.copy(b.color).multiplyScalar(2.4));

      const halo = this.beamHalos[n];
      halo.visible = true;
      halo.position.copy(b.pos);
      halo.scale.setScalar(2.1 + Math.sin(G.time * 30 + n) * 0.12);
      halo.material.color.copy(b.color).multiplyScalar(1.5);
      n++;
    }

    inst.count = n;
    inst.instanceMatrix.needsUpdate = true;
    if (inst.instanceColor) inst.instanceColor.needsUpdate = true;
    for (let i = n; i < BEAM_MAX; i++) this.beamHalos[i].visible = false;
  },

  beamCount() { return this.beams.length; },

  /* ── shockwaves ──────────────────────────────────────────────────────────── */
  _buildWaves() {
    const geo = new THREE.RingGeometry(0.82, 1, 72, 1);
    geo.rotateX(-Math.PI / 2);
    for (let i = 0; i < WAVE_MAX; i++) {
      const mesh = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
        color: 0xffffff, transparent: true, opacity: 0, side: THREE.DoubleSide,
        blending: THREE.AdditiveBlending, depthWrite: false, fog: false,
      }));
      mesh.visible = false;
      mesh.renderOrder = 4;
      this.group.add(mesh);
      this.waves.push({ mesh, t: 1, dur: 1, radius: 1, tilt: false });
    }
  },

  shockwave(pos, radius, color = PAL.aether, dur = 0.62, tilt = false) {
    let slot = this.waves.find((w) => w.t >= 1);
    if (!slot) slot = this.waves[0];
    slot.t = 0; slot.dur = dur; slot.radius = radius; slot.tilt = tilt;
    slot.mesh.visible = true;
    slot.mesh.position.copy(pos);
    slot.mesh.position.y += tilt ? 0 : 0.08;
    slot.mesh.rotation.set(tilt ? Math.PI / 2 : 0, tilt ? rand(0, TAU) : 0, 0);
    slot.mesh.material.color.copy(_fxC.set(color)).multiplyScalar(2.2);
    return slot;
  },

  _updateWaves(dt) {
    for (const w of this.waves) {
      if (w.t >= 1) { if (w.mesh.visible) w.mesh.visible = false; continue; }
      w.t = Math.min(1, w.t + dt / w.dur);
      const e = easeOutCubic(w.t);
      w.mesh.scale.setScalar(0.4 + e * w.radius);
      w.mesh.material.opacity = (1 - w.t) * (1 - w.t) * 0.95;
      if (w.t >= 1) w.mesh.visible = false;
    }
  },

  /* ── rifts: where sentinels come from ────────────────────────────────────── */
  _buildRifts() {
    const geo = new THREE.PlaneGeometry(1, 1);
    for (let i = 0; i < RIFT_MAX; i++) {
      const core = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
        map: TEX.glow, color: 0xffffff, transparent: true, opacity: 0,
        blending: THREE.AdditiveBlending, depthWrite: false, fog: false, side: THREE.DoubleSide,
      }));
      const ring = new THREE.Mesh(new THREE.TorusGeometry(1, 0.045, 6, 48),
        new THREE.MeshBasicMaterial({
          color: 0xffffff, transparent: true, opacity: 0,
          blending: THREE.AdditiveBlending, depthWrite: false, fog: false,
        }));
      const light = new THREE.PointLight(PAL.blight, 0, 14, 2);
      const g = new THREE.Group();
      g.add(core); g.add(ring); g.add(light);
      g.visible = false;
      g.renderOrder = 4;
      this.group.add(g);
      this.rifts.push({ group: g, core, ring, light, t: 1, dur: 1, scale: 1, active: false });
    }
  },

  /** Open a rift at `pos` for `dur` seconds. Returns a handle so the spawner can
   *  ask how far along the tear is and pop the sentinel out at the right moment. */
  rift(pos, dur = CFG.enemy.spawnTime, color = PAL.blight, scale = 1) {
    let slot = this.rifts.find((r) => !r.active);
    if (!slot) slot = this.rifts[0];
    slot.active = true; slot.t = 0; slot.dur = dur; slot.scale = scale;
    slot.group.visible = true;
    slot.group.position.copy(pos);
    slot.group.position.y += 1.5 * scale;
    _fxC.set(color);
    slot.core.material.color.copy(_fxC).multiplyScalar(2.6);
    slot.ring.material.color.copy(_fxC).multiplyScalar(3.4);
    slot.light.color.copy(_fxC);
    return slot;
  },

  _updateRifts(dt) {
    const cam = LOOK.camera;
    for (const r of this.rifts) {
      if (!r.active) continue;
      r.t = Math.min(1, r.t + dt / r.dur);
      // open fast, hold, snap shut
      const open = r.t < 0.35 ? easeOutBack(r.t / 0.35) : 1 - easeInCubic(invLerp(0.7, 1, r.t));
      const s = open * r.scale;
      r.core.scale.set(s * 3.1, s * 4.6, 1);
      r.ring.scale.setScalar(s * 2.0);
      r.ring.rotation.z += dt * 1.9;
      r.core.material.opacity = open * 0.85;
      r.ring.material.opacity = open;
      r.light.intensity = open * 26 * r.scale;
      if (cam) r.core.lookAt(cam.position);

      if (rng() > 0.55) {
        const a = rand(0, TAU), rr = rand(0.6, 2.1) * s;
        this.spark(r.group.position.x + Math.cos(a) * rr, r.group.position.y + rand(-1.6, 1.6) * s,
                   r.group.position.z + Math.sin(a) * rr,
                   -Math.cos(a) * 2, rand(-1, 1), -Math.sin(a) * 2,
                   PAL.blight, rand(0.08, 0.2), rand(0.3, 0.8), 0, 1.4);
      }
      if (r.t >= 1) { r.active = false; r.group.visible = false; r.light.intensity = 0; }
    }
  },

  /* ── tethers ─────────────────────────────────────────────────────────────── */
  _buildTethers() {
    const geo = new THREE.CylinderGeometry(0.16, 0.16, 1, 10, 1, true);
    geo.translate(0, 0.5, 0);        // pivot at the base so scale.y is length
    for (let i = 0; i < 5; i++) {
      const mat = new THREE.ShaderMaterial({
        uniforms: THREE.UniformsUtils.clone(TetherShader.uniforms),
        vertexShader: TetherShader.vertexShader,
        fragmentShader: TetherShader.fragmentShader,
        transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
        side: THREE.DoubleSide,
      });
      const mesh = new THREE.Mesh(geo, mat);
      mesh.visible = false;
      mesh.renderOrder = 5;
      mesh.frustumCulled = false;
      this.group.add(mesh);
      this.tethers.push({ mesh, used: false });
    }
  },

  /** Draw a tether this frame. Call every frame while it should be visible. */
  tether(from, to, color = PAL.aether, alpha = 1) {
    const slot = this.tethers.find((t) => !t.used);
    if (!slot) return;
    slot.used = true;
    const mesh = slot.mesh;
    mesh.visible = true;
    mesh.position.copy(from);
    _fxA.copy(to).sub(from);
    const len = _fxA.length();
    if (len < 1e-4) { mesh.visible = false; slot.used = false; return; }
    mesh.quaternion.setFromUnitVectors(_fxUp, _fxB.copy(_fxA).divideScalar(len));
    mesh.scale.set(1, len, 1);
    mesh.material.uniforms.uColor.value.set(color);
    mesh.material.uniforms.uAlpha.value = alpha;
    mesh.material.uniforms.uTime.value = G.time;
  },

  /* ── ambient motes ───────────────────────────────────────────────────────── */
  _buildMotes() {
    const n = CFG.quality[G.quality].motes;
    const geo = new THREE.BufferGeometry();
    const pos = new Float32Array(n * 3);
    const tint = new Float32Array(n * 3);
    const size = new Float32Array(n);
    const fade = new Float32Array(n);
    const phase = new Float32Array(n);
    for (let i = 0; i < n; i++) {
      const a = rand(0, TAU), r = Math.sqrt(rng()) * 58;
      pos[i * 3] = Math.cos(a) * r;
      pos[i * 3 + 1] = rand(-3, 26);
      pos[i * 3 + 2] = Math.sin(a) * r;
      _fxC.set(rng() > 0.78 ? PAL.gold : PAL.aether).multiplyScalar(rand(0.5, 1.1));
      tint[i * 3] = _fxC.r; tint[i * 3 + 1] = _fxC.g; tint[i * 3 + 2] = _fxC.b;
      size[i] = rand(0.035, 0.11);
      fade[i] = rand(0.25, 0.8);
      phase[i] = rand(0, TAU);
    }
    geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    geo.setAttribute('aTint', new THREE.BufferAttribute(tint, 3));
    geo.setAttribute('aSize', new THREE.BufferAttribute(size, 1));
    geo.setAttribute('aFade', new THREE.BufferAttribute(fade, 1));
    geo.boundingSphere = new THREE.Sphere(V3(0, 8, 0), 90);

    const mat = new THREE.ShaderMaterial({
      uniforms: THREE.UniformsUtils.clone(SparkShader.uniforms),
      vertexShader: SparkShader.vertexShader,
      fragmentShader: SparkShader.fragmentShader,
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    });
    mat.uniforms.uTex.value = TEX.glowSoft;
    mat.uniforms.uScale.value = 260;

    const points = new THREE.Points(geo, mat);
    points.frustumCulled = false;
    points.renderOrder = 3;
    this.group.add(points);
    this.motes = { points, geo, pos, fade, phase, base: fade.slice(), n };
  },

  _updateMotes(dt) {
    const m = this.motes;
    const t = G.time;
    for (let i = 0; i < m.n; i++) {
      const i3 = i * 3;
      m.pos[i3 + 1] += (0.16 + (i % 7) * 0.02) * dt;
      m.pos[i3] += Math.sin(t * 0.21 + m.phase[i]) * dt * 0.22;
      m.pos[i3 + 2] += Math.cos(t * 0.17 + m.phase[i] * 1.7) * dt * 0.22;
      if (m.pos[i3 + 1] > 28) m.pos[i3 + 1] = -3;
      // twinkle, brighter at night
      m.fade[i] = m.base[i] * (0.55 + 0.45 * Math.sin(t * 1.6 + m.phase[i])) * this._moteGain;
    }
    m.geo.attributes.position.needsUpdate = true;
    m.geo.attributes.aFade.needsUpdate = true;
  },

  _moteGain: 1,

  /* ── frame ───────────────────────────────────────────────────────────────── */
  update(dt) {
    // motes glow harder as the sky darkens
    const ph = PHASES[G.phase];
    this._moteGain = damp(this._moteGain, lerp(0.6, 1.9, 1 - clamp01((ph.sunEl + 14) / 38)), 2, dt);

    for (const t of this.tethers) {
      if (!t.used && t.mesh.visible) t.mesh.visible = false;
      t.used = false;                       // callers must re-request each frame
    }
    this._updateBeams(dt);
    this._updateSparks(dt);
    this._updateWaves(dt);
    this._updateRifts(dt);
    this._updateMotes(dt);
  },

  liveSparks() { return this._live; },
};
