/* ═══════════════════════════════════════════════════════════════════════════
   WORLD — the Aether Sanctum: a marble ritual plaza on a shard of rock that
   floats above a cloud sea. Everything is procedural and merged down to a
   handful of draw calls; the RNG is seeded, so the island is identical every
   run and screenshots can be diffed.

   Layout (radii from CFG.world):
     0        obelisk / dais with steps
     6..31    concentric gold inlay + glyph rings on polished marble
     22       four braziers on the diagonals            ← the objective
     27       twelve-pillar colonnade, half of it fallen
     41       four relic pedestals on the cardinals
     44       balustrade with three collapsed spans (hard boundary)
     44..52   broken apron, rubble, hanging spurs of rock
   ═══════════════════════════════════════════════════════════════════════════ */

const W = CFG.world;

/* ── material set ─────────────────────────────────────────────────────────── */
function cloneTex(t, repeat) {
  if (!t) return null;
  const c = t.clone();
  c.wrapS = c.wrapT = THREE.RepeatWrapping;
  c.repeat.set(repeat, repeat);
  c.needsUpdate = true;
  return c;
}

function marbleMat(repeat, opts = {}) {
  return new THREE.MeshPhysicalMaterial({
    color: 0xffffff,
    map: cloneTex(TEX.marble.map, repeat),
    roughnessMap: cloneTex(TEX.marble.roughnessMap, repeat),
    normalMap: cloneTex(TEX.marble.normalMap, repeat),
    normalScale: new THREE.Vector2(0.7, 0.7),
    roughness: 0.92, metalness: 0,
    clearcoat: 0.32, clearcoatRoughness: 0.22,
    ...opts,
  });
}

/** Weathered limestone: marble's albedo knocked back and warmed, obsidian's
 *  pitting for the surface detail. Using the obsidian albedo here read as tar. */
function stoneMat(repeat, opts = {}) {
  return new THREE.MeshStandardMaterial({
    color: 0xa9a091,
    map: cloneTex(TEX.marble.map, repeat),
    roughnessMap: cloneTex(TEX.obsidian.roughnessMap, repeat),
    normalMap: cloneTex(TEX.obsidian.normalMap, repeat),
    normalScale: new THREE.Vector2(0.65, 0.65),
    roughness: 1, metalness: 0.02,
    ...opts,
  });
}

/** Emissive that reads as light: black albedo so only the emissive term shows. */
function glowMat(hex, power = 3, opts = {}) {
  return new THREE.MeshStandardMaterial({
    color: 0x000000, emissive: hex, emissiveIntensity: power,
    roughness: 0.4, metalness: 0, toneMapped: true, ...opts,
  });
}

/** Additive decal/sprite colour that can exceed 1.0 so it survives to the bloom pass. */
function hdr(hex, mult = 1) { return new THREE.Color(hex).multiplyScalar(mult); }

/* ── geometry helpers ─────────────────────────────────────────────────────── */
const _m4 = new THREE.Matrix4();
const _q = new THREE.Quaternion();
const _e = new THREE.Euler();

/** push `geo` transformed into `bucket` (an array later fed to mergeGeometries).
 *  Everything is de-indexed first: mergeGeometries refuses to mix indexed and
 *  non-indexed inputs, and the polyhedra we use for rock are non-indexed. */
function put(bucket, geo, pos, rot, scl) {
  const g = geo.index ? geo.toNonIndexed() : geo.clone();
  _e.set(rot ? rot[0] : 0, rot ? rot[1] : 0, rot ? rot[2] : 0);
  _m4.compose(
    _tmpA.set(pos[0], pos[1], pos[2]),
    _q.setFromEuler(_e),
    _tmpB.set(scl ? scl[0] : 1, scl ? scl[1] : 1, scl ? scl[2] : 1),
  );
  g.applyMatrix4(_m4);
  bucket.push(g);
  return g;
}

function mergeInto(scene, bucket, material, name, cast = true, receive = true) {
  if (!bucket.length) return null;
  const geo = mergeGeometries(bucket, false);
  bucket.forEach((g) => g.dispose());
  if (!geo) { console.warn('[world] merge failed for', name); return null; }
  geo.computeBoundingSphere();
  const mesh = new THREE.Mesh(geo, material);
  mesh.name = name;
  mesh.castShadow = cast; mesh.receiveShadow = receive;
  scene.add(mesh);
  return mesh;
}

/** Chunky irregular rock. Deterministic for a given seed. */
function rockGeo(radius, seed, detail = 1, squash = 1) {
  const g = new THREE.IcosahedronGeometry(radius, detail);
  const p = g.attributes.position;
  const r = makeRng(seed);
  const off = r() * 100;
  for (let i = 0; i < p.count; i++) {
    const x = p.getX(i), y = p.getY(i), z = p.getZ(i);
    const n = fbm(x * 0.42 + off, y * 0.42, z * 0.42 + off, 3);
    const k = 1 + n * 0.36 + (r() - 0.5) * 0.10;
    p.setXYZ(i, x * k, y * k * squash, z * k);
  }
  g.computeVertexNormals();
  return g;
}

/** Vertical gradient strip texture — light shafts, aether streams. */
function shaftTexture() {
  const c = makeCanvas(64);
  const ctx = c.getContext('2d');
  const g = ctx.createLinearGradient(0, 0, 0, 64);
  g.addColorStop(0, 'rgba(255,255,255,0)');
  g.addColorStop(0.35, 'rgba(255,255,255,0.85)');
  g.addColorStop(0.68, 'rgba(255,255,255,0.55)');
  g.addColorStop(1, 'rgba(255,255,255,0)');
  ctx.fillStyle = g; ctx.fillRect(0, 0, 64, 64);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

/* ── cloud sea shader ─────────────────────────────────────────────────────── */
const CloudDeckShader = {
  uniforms: {
    uNoise: { value: null }, uTime: { value: 0 },
    uColor: { value: new THREE.Color(0xffffff) },
    uOpacity: { value: 0.8 }, uScale: { value: 3.0 }, uCut: { value: 0.44 },
  },
  vertexShader: /* glsl */`
    varying vec2 vUv;
    void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
  fragmentShader: /* glsl */`
    uniform sampler2D uNoise; uniform float uTime, uOpacity, uScale, uCut;
    uniform vec3 uColor;
    varying vec2 vUv;
    void main() {
      vec2 p = vUv * uScale;
      float n  = texture2D(uNoise, p + vec2(uTime * 0.0035, uTime * 0.0018)).g;
      n += texture2D(uNoise, p * 2.31 - vec2(uTime * 0.0055, 0.0)).r * 0.55;
      n += texture2D(uNoise, p * 5.7 + vec2(0.0, uTime * 0.004)).r * 0.22;
      n = smoothstep(uCut, uCut + 0.42, n / 1.77);
      float rad = length(vUv - 0.5) * 2.0;
      float fade = 1.0 - smoothstep(0.52, 1.0, rad);
      float a = n * fade * uOpacity;
      if (a < 0.004) discard;
      gl_FragColor = vec4(uColor * (0.42 + n * 0.52), a);
    }`,
};

/* ═════════════════════════════════════════════════════════════════════════ */
const WORLD = {
  colliders: [],        // {x, z, r}
  boundR: 44.0,
  decals: [],
  streams: [],
  clouds: [],
  rings: [],            // orbiting obelisk rings
  debris: null,
  anchors: {},          // named world positions filled in by build()

  build(scene) {
    this.scene = scene;
    this.group = new THREE.Group();
    this.group.name = 'sanctum';
    scene.add(this.group);

    this.mats = {
      // clearcoat kept modest: a polished floor at grazing incidence is a mirror, and
    // the third-person camera is *always* at grazing incidence to it.
    marbleFloor: marbleMat(24, { clearcoat: 0.26, clearcoatRoughness: 0.34, roughness: 0.72 }),
      marbleTrim: marbleMat(2.2),
      stone: stoneMat(2.4),
      apron: stoneMat(22, { color: 0x8e8779 }),
      stoneRock: stoneMat(1.4, { color: 0x7b7263, roughness: 1 }),
      obsidian: new THREE.MeshPhysicalMaterial({
        color: 0x1b2028,
        roughnessMap: cloneTex(TEX.metal.roughnessMap, 2),
        normalMap: cloneTex(TEX.obsidian.normalMap, 2),
        roughness: 0.36, metalness: 0.28, clearcoat: 0.7, clearcoatRoughness: 0.18,
      }),
      gold: new THREE.MeshPhysicalMaterial({
        color: 0xd8a457, metalness: 1, roughness: 0.26,
        roughnessMap: cloneTex(TEX.metal.roughnessMap, 3),
        normalMap: cloneTex(TEX.metal.normalMap, 3),
        normalScale: new THREE.Vector2(0.4, 0.4),
        clearcoat: 0.4,
      }),
      // Unlit + unfogged: at 300–1150 units exponential fog would wash these to
      // the haze colour and they'd read as white paper cutouts. Driving the flat
      // colour directly from tintToPhase gives a proper aerial-perspective
      // silhouette, and flat shading hides the icosahedron facets entirely.
      far: new THREE.MeshBasicMaterial({ color: 0x8494a4, fog: false }),
      crystal: new THREE.MeshPhysicalMaterial({
        color: 0xbfefff, transmission: 0.92, thickness: 2.2, ior: 1.62, dispersion: 3.4,
        roughness: 0.06, metalness: 0, emissive: PAL.aether, emissiveIntensity: 0.55,
        clearcoat: 1, iridescence: 0.6, iridescenceIOR: 1.5,
      }),
    };

    // the obelisk gets its own material so the rune channel can be mapped
    // per-face (repeat.x = 6 over the hexagonal shaft) and scrolled at runtime
    const skin = TEX.obelisk.clone();
    skin.wrapS = skin.wrapT = THREE.RepeatWrapping;
    skin.repeat.set(6, 1);
    skin.needsUpdate = true;
    this.obeliskSkin = skin;
    this.mats.obelisk = new THREE.MeshPhysicalMaterial({
      color: 0x14181f,
      roughnessMap: cloneTex(TEX.metal.roughnessMap, 2),
      normalMap: cloneTex(TEX.obsidian.normalMap, 2),
      roughness: 0.34, metalness: 0.3, clearcoat: 0.75, clearcoatRoughness: 0.16,
      // saturated rather than pale: at 2.2 a near-white aether clipped straight to
      // white through AgX and bloom, so the channels lost their colour exactly where
      // they were brightest. Deeper hue, lower gain, and they stay cyan when hot.
      emissive: new THREE.Color(0x4fd2ff), emissiveMap: skin, emissiveIntensity: 1.35,
    });

    this._buildIsland();
    this._buildPlaza();
    this._buildObelisk();
    this._buildColonnade();
    this._buildBalustrade();
    this._buildApron();
    this._buildSkybound();

    return this;
  },

  /* ── the rock the sanctum sits on, and what hangs beneath it ──────────── */
  _buildIsland() {
    const rock = [];
    // stacked tapering discs → a plausible cross-section of a torn-off plateau
    const tiers = [
      [W.outerRadius, -0.4, 2.2], [W.outerRadius - 5, -2.4, 3.0],
      [W.outerRadius - 13, -5.0, 4.2], [W.outerRadius - 24, -9.0, 5.4],
      [18, -14.0, 6.0], [10, -19.0, 7.0],
    ];
    tiers.forEach(([r, y, h], i) => {
      const g = new THREE.CylinderGeometry(r, r * 0.82, h, 44 - i * 4, 1, false);
      // rough the silhouette so it isn't obviously a lathe
      const p = g.attributes.position;
      for (let k = 0; k < p.count; k++) {
        const x = p.getX(k), z = p.getZ(k);
        const n = fbm(x * 0.09, p.getY(k) * 0.16, z * 0.09, 3);
        p.setXYZ(k, x * (1 + n * 0.09), p.getY(k), z * (1 + n * 0.09));
      }
      g.computeVertexNormals();
      put(rock, g, [0, y, 0]);
      g.dispose();
    });
    // hanging spurs: long shattered fingers of rock trailing into the cloud
    for (let i = 0; i < 22; i++) {
      const a = rand(0, TAU), r = rand(6, W.outerRadius - 3);
      const len = rand(9, 34), rad = rand(0.9, 3.4);
      const g = new THREE.ConeGeometry(rad, len, randInt(5, 7), 1);
      put(rock, g, [Math.cos(a) * r, -12 - len * 0.5 - rand(0, 8), Math.sin(a) * r],
          [Math.PI + rand(-0.22, 0.22), rand(0, TAU), rand(-0.22, 0.22)]);
      g.dispose();
    }
    // boulders wedged into the underside
    for (let i = 0; i < 14; i++) {
      const a = rand(0, TAU), r = rand(10, W.outerRadius);
      const g = rockGeo(rand(1.6, 4.6), 900 + i, 1);
      put(rock, g, [Math.cos(a) * r, rand(-22, -3), Math.sin(a) * r], [rand(0, 6), rand(0, 6), rand(0, 6)]);
      g.dispose();
    }
    mergeInto(this.group, rock, this.mats.stoneRock, 'island', true, true);
  },

  /* ── plaza floor, inlay, glyph rings, brazier and pedestal furniture ───── */
  _buildPlaza() {
    const marble = [], gold = [], stone = [], obs = [];

    // polished disc, very slightly domed so highlights sweep across it
    const floor = new THREE.CylinderGeometry(W.plazaRadius, W.plazaRadius - 0.35, 1.1, 96, 1, false);
    put(marble, floor, [0, -0.55, 0]);
    floor.dispose();
    // walkable apron out to the balustrade — rougher stone, its own mesh so the
    // texture can tile far tighter than it would on the small furniture
    const apron = new THREE.Mesh(new THREE.RingGeometry(W.plazaRadius - 0.05, 44.4, 96, 3),
                                 this.mats.apron);
    apron.rotation.x = -Math.PI / 2;
    apron.position.y = 0.005;
    apron.receiveShadow = true;
    this.group.add(apron);

    // ── inlay: wide flat bands read at 40 m where thin tori vanish ───────────
    [[5.6, 6.5], [10.6, 11.5], [16.3, 17.4], [23.0, 24.3], [30.2, 31.4]].forEach(([r0, r1]) => {
      const band = new THREE.RingGeometry(r0, r1, 120, 1);
      put(gold, band, [0, 0.02, 0], [-Math.PI / 2, 0, 0]);
      band.dispose();
    });
    // raised bead on the outer edge of each band, catching a specular line
    [6.5, 11.5, 17.4, 24.3, 31.4].forEach((r, i) => {
      const t = new THREE.TorusGeometry(r, 0.10 + (i % 2) * 0.05, 8, 140);
      put(gold, t, [0, 0.05, 0], [Math.PI / 2, 0, 0]);
      t.dispose();
    });
    // radial spokes between the two outer rings
    for (let i = 0; i < 24; i++) {
      const a = (i / 24) * TAU;
      const b = new THREE.BoxGeometry(6.4, 0.06, 0.34);
      put(gold, b, [Math.cos(a) * 27.7, 0.03, Math.sin(a) * 27.7], [0, -a, 0]);
      b.dispose();
    }
    // twelve inlay lozenges on the middle band
    for (let i = 0; i < 12; i++) {
      const a = (i / 12) * TAU + Math.PI / 12;
      const b = new THREE.BoxGeometry(2.4, 0.07, 0.9);
      put(gold, b, [Math.cos(a) * 14.0, 0.035, Math.sin(a) * 14.0], [0, -a + Math.PI / 2, 0]);
      b.dispose();
    }

    // ── dais + steps under the obelisk (the only height change on the floor)
    const daisR = [9.6, 8.8, 8.0];
    daisR.forEach((r, i) => {
      const g = new THREE.CylinderGeometry(r, r, 0.42, 72);
      put(marble, g, [0, 0.21 + i * 0.4, 0]);
      g.dispose();
    });
    const daisTop = new THREE.CylinderGeometry(8.0, 8.0, 0.1, 72);
    put(marble, daisTop, [0, 1.25, 0]);
    daisTop.dispose();
    const daisRim = new THREE.TorusGeometry(8.0, 0.09, 8, 96);
    put(gold, daisRim, [0, 1.3, 0], [Math.PI / 2, 0, 0]);
    daisRim.dispose();

    // ── four braziers on the diagonals ───────────────────────────────────────
    this.braziers = [];
    for (let i = 0; i < 4; i++) {
      const a = Math.PI / 4 + (i / 4) * TAU;
      const x = Math.cos(a) * W.brazierRing, z = Math.sin(a) * W.brazierRing;
      // stepped plinth
      const p0 = new THREE.CylinderGeometry(2.15, 2.4, 0.34, 24);
      put(stone, p0, [x, 0.17, z]); p0.dispose();
      const p1 = new THREE.CylinderGeometry(1.5, 1.9, 0.5, 20);
      put(stone, p1, [x, 0.58, z]); p1.dispose();
      // fluted column
      const col = new THREE.CylinderGeometry(0.62, 0.78, 1.7, 18, 1);
      put(obs, col, [x, 1.68, z]); col.dispose();
      // bowl
      const bowl = new THREE.LatheGeometry(
        [new THREE.Vector2(0.05, 0), new THREE.Vector2(0.7, 0.06), new THREE.Vector2(1.02, 0.34),
         new THREE.Vector2(1.24, 0.72), new THREE.Vector2(1.3, 0.86), new THREE.Vector2(1.16, 0.84),
         new THREE.Vector2(1.02, 0.5), new THREE.Vector2(0.62, 0.2), new THREE.Vector2(0.05, 0.14)],
        28);
      put(gold, bowl, [x, 2.5, z]); bowl.dispose();
      const band = new THREE.TorusGeometry(1.31, 0.06, 6, 40);
      put(gold, band, [x, 3.36, z], [Math.PI / 2, 0, 0]); band.dispose();
      // three legs
      for (let k = 0; k < 3; k++) {
        const la = a + (k / 3) * TAU;
        const leg = new THREE.CylinderGeometry(0.1, 0.14, 1.0, 8);
        put(gold, leg, [x + Math.cos(la) * 0.72, 2.2, z + Math.sin(la) * 0.72],
            [Math.cos(la) * 0.22, 0, -Math.sin(la) * 0.22]);
        leg.dispose();
      }
      this.braziers.push({ index: i, pos: V3(x, 0, z), bowlY: 2.95, angle: a });
      // `h` is for the camera only: the player collides against an infinite cylinder,
      // but a brazier is chest-high furniture the lens should sail straight over.
      this.colliders.push({ x, z, r: 1.85, h: 3.4 });
      this.decals.push(this._glyphDecal(x, z, 5.4, PAL.gold, 0.0));
    }

    // ── four relic pedestals on the cardinals ────────────────────────────────
    this.pedestals = [];
    for (let i = 0; i < 4; i++) {
      const a = (i / 4) * TAU;
      const x = Math.cos(a) * W.pedestalRing, z = Math.sin(a) * W.pedestalRing;
      const b0 = new THREE.CylinderGeometry(1.05, 1.2, 0.28, 6);
      put(stone, b0, [x, 0.14, z], [0, a, 0]); b0.dispose();
      const sh = new THREE.CylinderGeometry(0.62, 0.8, 1.25, 6);
      put(obs, sh, [x, 0.9, z], [0, a, 0]); sh.dispose();
      const cap = new THREE.CylinderGeometry(0.92, 0.72, 0.2, 6);
      put(obs, cap, [x, 1.62, z], [0, a, 0]); cap.dispose();
      const ring = new THREE.TorusGeometry(0.8, 0.05, 6, 24);
      put(gold, ring, [x, 1.72, z], [Math.PI / 2, 0, 0]); ring.dispose();
      this.pedestals.push({ index: i, pos: V3(x, 0, z), topY: 1.78, angle: a });
      this.colliders.push({ x, z, r: 1.05, h: 2.1 });
      this.decals.push(this._glyphDecal(x, z, 3.2, PAL.relic[i], 0.35));
    }

    mergeInto(this.group, marble, this.mats.marbleFloor, 'plaza', false, true);
    mergeInto(this.group, stone, this.mats.stone, 'plaza-stone', true, true);
    mergeInto(this.group, gold, this.mats.gold, 'plaza-gold', true, true);
    mergeInto(this.group, obs, this.mats.obsidian, 'plaza-obsidian', true, true);

    // big ceremonial glyph at the centre, on the dais
    this.centreDecal = this._glyphDecal(0, 0, 15.0, PAL.aether, 0.55, 1.36);
    this.decals.push(this.centreDecal);
  },

  /** Additive glyph ring lying flat on the ground; `heat` scales its brightness. */
  _glyphDecal(x, z, size, color, heat = 0, y = 0.035) {
    const m = new THREE.MeshBasicMaterial({
      alphaMap: TEX.glyph, transparent: true, blending: THREE.AdditiveBlending,
      depthWrite: false, side: THREE.DoubleSide, fog: true,
      color: hdr(color, 0.35 + heat * 1.6),
    });
    const mesh = new THREE.Mesh(new THREE.PlaneGeometry(size, size), m);
    mesh.rotation.x = -Math.PI / 2;
    mesh.rotation.z = rand(0, TAU);
    mesh.position.set(x, y, z);
    mesh.renderOrder = 2;
    mesh.userData = { base: color, heat, spin: rand(-0.06, 0.06) };
    this.group.add(mesh);
    return mesh;
  },

  /* ── the Aether Obelisk at the centre ─────────────────────────────────── */
  _buildObelisk() {
    const obs = [], gold = [];
    const H = W.spireHeight;
    // tapered hexagonal shaft in three stages. The rune channels come from the
    // material's emissiveMap, so they hug the taper instead of floating off it.
    const stages = [[2.6, 2.2, 0, 16], [2.2, 1.5, 16, 18], [1.5, 0.55, 34, H - 34]];
    stages.forEach(([r0, r1, y, h]) => {
      const g = new THREE.CylinderGeometry(r1, r0, h, 6, 1, false);
      put(obs, g, [0, 1.3 + y + h / 2, 0]);
      g.dispose();
    });
    // gold collars
    [4.5, 16.5, 27, 34.5, 41].forEach((y, i) => {
      const t = new THREE.CylinderGeometry(2.3 - i * 0.34, 2.45 - i * 0.34, 0.34, 6);
      put(gold, t, [0, 1.3 + y, 0]);
      t.dispose();
    });
    this.obeliskMesh = mergeInto(this.group, obs, this.mats.obelisk, 'obelisk', true, true);
    mergeInto(this.group, gold, this.mats.gold, 'obelisk-gold', true, true);

    // crystal heart at the apex
    const crystal = new THREE.Mesh(new THREE.OctahedronGeometry(1.55, 0), this.mats.crystal);
    crystal.position.set(0, 1.3 + H + 1.5, 0);
    crystal.castShadow = false;
    this.group.add(crystal);
    this.crystal = crystal;
    this.anchors.crystal = crystal.position.clone();

    const halo = new THREE.Mesh(
      new THREE.PlaneGeometry(13, 13),
      new THREE.MeshBasicMaterial({ map: TEX.glow, transparent: true, blending: THREE.AdditiveBlending,
                                    depthWrite: false, color: hdr(PAL.aether, 1.1), fog: false }));
    halo.position.copy(crystal.position);
    halo.renderOrder = 3;
    this.group.add(halo);
    this.crystalHalo = halo;

    // three rings orbiting the shaft on skewed axes
    for (let i = 0; i < 3; i++) {
      const r = 4.4 + i * 2.1;
      const ring = new THREE.Mesh(
        new THREE.TorusGeometry(r, 0.075 + i * 0.02, 8, 96),
        glowMat(i === 1 ? PAL.gold : PAL.aether, 1.8));
      ring.position.set(0, 1.3 + 14 + i * 9.5, 0);
      ring.rotation.set(Math.PI / 2 + rand(-0.4, 0.4), 0, rand(-0.4, 0.4));
      ring.userData = { spin: rand(0.12, 0.3) * (i % 2 ? -1 : 1), tilt: rand(0.05, 0.13) };
      this.group.add(ring);
      this.rings.push(ring);
    }

    // the obelisk's own light, brightening as braziers are lit
    this.crystalLight = new THREE.PointLight(PAL.aether, 40, 90, 2);
    this.crystalLight.position.copy(crystal.position);
    this.group.add(this.crystalLight);

    this.colliders.push({ x: 0, z: 0, r: 3.0 });
  },

  /* ── twelve pillars, six of them ruined ───────────────────────────────── */
  _buildColonnade() {
    const marble = [], gold = [], rubble = [];
    const intact = [];
    for (let i = 0; i < W.pillarCount; i++) {
      const a = (i / W.pillarCount) * TAU + Math.PI / W.pillarCount;
      const x = Math.cos(a) * W.pillarRing, z = Math.sin(a) * W.pillarRing;
      // deterministic ruin pattern: a broken arc on one side of the plaza
      const broken = [2, 3, 4, 8, 9].includes(i);
      const h = broken ? rand(2.6, 5.6) : W.wallHeight;
      intact.push(!broken);

      const base = new THREE.CylinderGeometry(1.02, 1.16, 0.42, 20);
      put(marble, base, [x, 0.21, z]); base.dispose();
      const plinth = new THREE.BoxGeometry(2.5, 0.3, 2.5);
      put(marble, plinth, [x, 0.15, z], [0, -a, 0]); plinth.dispose();
      const shaft = new THREE.CylinderGeometry(broken ? 0.84 : 0.78, 0.95, h, 24, 1);
      put(marble, shaft, [x, 0.42 + h / 2, z]); shaft.dispose();

      if (broken) {
        // shear the top: a cone cut leaves a jagged stump read
        const stump = new THREE.ConeGeometry(0.86, 1.1, 12, 1);
        put(marble, stump, [x + rand(-0.1, 0.1), 0.42 + h + 0.2, z + rand(-0.1, 0.1)],
            [rand(-0.3, 0.3), rand(0, 6), rand(-0.3, 0.3)]);
        stump.dispose();
        // fallen drum sections lying around the base
        for (let k = 0; k < randInt(2, 4); k++) {
          const da = a + rand(-0.5, 0.5), dr = W.pillarRing + rand(-3.4, 3.4);
          const drum = new THREE.CylinderGeometry(0.8, 0.86, rand(1.0, 2.4), 14);
          put(rubble, drum, [Math.cos(da) * dr, rand(0.42, 0.9), Math.sin(da) * dr],
              [Math.PI / 2 + rand(-0.3, 0.3), rand(0, 6), rand(-0.4, 0.4)]);
          drum.dispose();
        }
      } else {
        const neck = new THREE.TorusGeometry(0.8, 0.07, 6, 26);
        put(gold, neck, [x, 0.42 + h - 0.2, z], [Math.PI / 2, 0, 0]); neck.dispose();
        const cap = new THREE.CylinderGeometry(1.24, 0.86, 0.5, 20);
        put(marble, cap, [x, 0.42 + h + 0.25, z]); cap.dispose();
        const abacus = new THREE.BoxGeometry(2.7, 0.34, 2.7);
        put(marble, abacus, [x, 0.42 + h + 0.66, z], [0, -a, 0]); abacus.dispose();
        const fin = new THREE.CylinderGeometry(0.3, 0.42, 1.3, 12);
        put(gold, fin, [x, 0.42 + h + 1.45, z]); fin.dispose();
      }
      this.colliders.push({ x, z, r: 1.15, h: 0.42 + h + 1.4 });
    }

    // architrave spanning consecutive intact pillars
    for (let i = 0; i < W.pillarCount; i++) {
      const j = (i + 1) % W.pillarCount;
      if (!intact[i] || !intact[j]) continue;
      const a0 = (i / W.pillarCount) * TAU + Math.PI / W.pillarCount;
      const a1 = (j / W.pillarCount) * TAU + Math.PI / W.pillarCount;
      const mid = (a0 + a1) / 2;
      const chord = 2 * W.pillarRing * Math.sin((a1 - a0) / 2);
      const r = W.pillarRing * Math.cos((a1 - a0) / 2);
      // architrave (the load-bearing beam) sits directly on the abacus
      const beam = new THREE.BoxGeometry(chord + 0.6, 0.66, 1.52);
      put(marble, beam, [Math.cos(mid) * r, 0.42 + W.wallHeight + 1.06, Math.sin(mid) * r],
          [0, -mid + Math.PI / 2, 0]);
      beam.dispose();
      // dentil course above it, tucked back so the cornice overhangs the teeth
      const n = Math.max(3, Math.round(chord / 1.35));
      for (let k = 0; k < n; k++) {
        const t = (k + 0.5) / n - 0.5;
        const px = Math.cos(mid) * r - Math.sin(mid) * t * chord;
        const pz = Math.sin(mid) * r + Math.cos(mid) * t * chord;
        const d = new THREE.BoxGeometry(0.32, 0.26, 1.34);
        put(marble, d, [px, 0.42 + W.wallHeight + 1.52, pz], [0, -mid + Math.PI / 2, 0]);
        d.dispose();
      }
      // cornice crown, widest element, caps the whole order
      const cornice = new THREE.BoxGeometry(chord + 0.95, 0.24, 1.96);
      put(marble, cornice, [Math.cos(mid) * r, 0.42 + W.wallHeight + 1.77, Math.sin(mid) * r],
          [0, -mid + Math.PI / 2, 0]);
      cornice.dispose();
    }

    mergeInto(this.group, marble, this.mats.marbleTrim, 'colonnade', true, true);
    mergeInto(this.group, gold, this.mats.gold, 'colonnade-gold', true, true);
    mergeInto(this.group, rubble, this.mats.stone, 'colonnade-rubble', true, true);
  },

  /* ── balustrade ring — also the hard play boundary ─────────────────────── */
  _buildBalustrade() {
    const marble = [], gold = [];
    const R = 44.2;
    const gaps = [[0.42, 0.95], [2.55, 3.05], [4.6, 5.0]];      // radians, collapsed spans
    const inGap = (a) => gaps.some(([s, e]) => a > s && a < e);
    const N = 112;
    for (let i = 0; i < N; i++) {
      const a = (i / N) * TAU;
      if (inGap(a)) continue;
      const x = Math.cos(a) * R, z = Math.sin(a) * R;
      const bal = new THREE.CylinderGeometry(0.11, 0.15, 0.82, 8);
      put(marble, bal, [x, 0.55, z]); bal.dispose();
      if (i % 14 === 0) {
        const post = new THREE.BoxGeometry(0.62, 1.5, 0.62);
        put(marble, post, [x, 0.75, z], [0, -a, 0]); post.dispose();
        const ball = new THREE.SphereGeometry(0.26, 12, 8);
        put(gold, ball, [x, 1.62, z]); ball.dispose();
      }
    }
    // rails as arc segments so gaps read as breaks
    const segs = 128;
    for (let i = 0; i < segs; i++) {
      const a = (i / segs) * TAU, a2 = ((i + 1) / segs) * TAU;
      if (inGap(a) || inGap(a2)) continue;
      const mid = (a + a2) / 2, chord = R * (a2 - a) * 1.02;
      const top = new THREE.BoxGeometry(chord, 0.16, 0.52);
      put(marble, top, [Math.cos(mid) * R, 1.06, Math.sin(mid) * R], [0, -mid + Math.PI / 2, 0]);
      top.dispose();
      const bot = new THREE.BoxGeometry(chord, 0.2, 0.66);
      put(marble, bot, [Math.cos(mid) * R, 0.1, Math.sin(mid) * R], [0, -mid + Math.PI / 2, 0]);
      bot.dispose();
    }
    mergeInto(this.group, marble, this.mats.marbleTrim, 'balustrade', true, true);
    mergeInto(this.group, gold, this.mats.gold, 'balustrade-gold', true, true);
  },

  /* ── broken outer apron: rubble, cracks, torn edge ────────────────────── */
  _buildApron() {
    const rocks = [];
    for (let i = 0; i < 46; i++) {
      const a = rand(0, TAU), r = rand(35, W.outerRadius - 1);
      const s = rand(0.35, 1.9);
      const g = rockGeo(s, 300 + i, 0);
      put(rocks, g, [Math.cos(a) * r, s * 0.35, Math.sin(a) * r], [rand(0, 6), rand(0, 6), rand(0, 6)]);
      g.dispose();
    }
    // torn slabs tilting off the edge
    for (let i = 0; i < 16; i++) {
      const a = rand(0, TAU), r = W.outerRadius - rand(0, 5);
      const g = new THREE.BoxGeometry(rand(2.4, 6.4), rand(0.4, 0.9), rand(2.0, 5.0));
      put(rocks, g, [Math.cos(a) * r, rand(-1.6, -0.2), Math.sin(a) * r],
          [rand(-0.35, 0.35), rand(0, TAU), rand(-0.35, 0.35)]);
      g.dispose();
    }
    mergeInto(this.group, rocks, this.mats.stoneRock, 'apron-rubble', true, true);
  },

  /* ── everything beyond the island: clouds, far peaks, drifting debris ──── */
  _buildSkybound() {
    // cloud sea, three decks at different depths
    const shaftTex = shaftTexture();
    [[-38, 620, 0.62, 3.2, 0.46], [-64, 980, 0.5, 2.4, 0.5], [-104, 1500, 0.4, 1.8, 0.54]]
      .forEach(([y, size, op, scale, cut]) => {
        const mat = new THREE.ShaderMaterial({
          uniforms: THREE.UniformsUtils.clone(CloudDeckShader.uniforms),
          vertexShader: CloudDeckShader.vertexShader,
          fragmentShader: CloudDeckShader.fragmentShader,
          transparent: true, depthWrite: false, side: THREE.DoubleSide, fog: false,
        });
        mat.uniforms.uNoise.value = TEX.noise;
        mat.uniforms.uOpacity.value = op;
        mat.uniforms.uScale.value = scale;
        mat.uniforms.uCut.value = cut;
        const deck = new THREE.Mesh(new THREE.PlaneGeometry(size, size, 1, 1), mat);
        deck.rotation.x = -Math.PI / 2;
        deck.position.y = y;
        deck.renderOrder = -2;
        this.group.add(deck);
        this.clouds.push(deck);
      });

    // far peaks — silhouettes that give the horizon scale. Kept low so they read
    // as a range drowning in the cloud sea rather than paper triangles.
    const far = [];
    for (let i = 0; i < 22; i++) {
      const a = (i / 22) * TAU + rand(-0.12, 0.12);
      const d = rand(300, 1150);
      const s = d * rand(0.055, 0.105);
      const g = rockGeo(s, 5000 + i, 2, rand(1.4, 2.6));
      put(far, g, [Math.cos(a) * d, -s * rand(0.70, 0.98) - rand(6, 46), Math.sin(a) * d],
          [0, rand(0, 6), 0]);
      g.dispose();
    }
    mergeInto(this.group, far, this.mats.far, 'far-peaks', false, false);

    // slabs of the sanctum that never landed — slow orbit, catch the sun
    const N = 44;
    const geo = rockGeo(1, 77, 1);
    const inst = new THREE.InstancedMesh(geo, this.mats.stoneRock, N);
    inst.castShadow = false; inst.receiveShadow = false;
    inst.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    this.debrisData = [];
    for (let i = 0; i < N; i++) {
      this.debrisData.push({
        r: rand(56, 190), y: rand(-70, 44), a: rand(0, TAU),
        w: rand(0.008, 0.035) * (rng() > 0.5 ? 1 : -1),
        s: rand(0.7, 5.2), sp: V3(rand(-0.3, 0.3), rand(-0.3, 0.3), rand(-0.3, 0.3)),
        rot: V3(rand(0, 6), rand(0, 6), rand(0, 6)),
      });
    }
    this.group.add(inst);
    this.debris = inst;

    // aether streams: pillars of light rising out of the cloud sea. Kept below the
    // skyline — a shaft that crosses the horizon reads as a flat pale slab, since
    // additive DoubleSide walls double up and `fog:false` denies it any distance cue.
    for (let i = 0; i < 7; i++) {
      const a = rand(0, TAU), r = rand(62, 150);
      const h = rand(80, 170);
      const m = new THREE.MeshBasicMaterial({
        map: shaftTex, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false,
        color: hdr(i % 3 === 0 ? PAL.gold : PAL.aether, 0.44), side: THREE.BackSide, fog: false,
      });
      const s = new THREE.Mesh(new THREE.CylinderGeometry(rand(1.6, 4.4), rand(0.6, 2.0), h, 16, 1, true), m);
      s.position.set(Math.cos(a) * r, rand(-11, 3) - h / 2, Math.sin(a) * r);
      s.renderOrder = -1;
      s.userData = { w: rand(-0.05, 0.05), phase: rand(0, TAU) };
      this.group.add(s);
      this.streams.push(s);
    }
  },

  /* ── runtime ──────────────────────────────────────────────────────────── */
  update(dt) {
    const t = G.time;
    // obelisk furniture
    if (this.crystal) {
      this.crystal.rotation.y += dt * 0.34;
      this.crystal.rotation.x = Math.sin(t * 0.5) * 0.13;
      const pulse = 0.75 + Math.sin(t * 1.7) * 0.12 + G.braziersLit * 0.5;
      this.mats.crystal.emissiveIntensity = pulse;
      this.crystalHalo.scale.setScalar(0.85 + Math.sin(t * 1.4) * 0.06 + G.braziersLit * 0.12);
      this.crystalHalo.material.color.copy(hdr(PAL.aether, 0.5 + G.braziersLit * 0.45));
      this.crystalHalo.lookAt(LOOK.camera.position);
      this.crystalLight.intensity = 26 + G.braziersLit * 26 + Math.sin(t * 2.3) * 5;
      // Rune channels brighten with each brazier and drift slowly upward. The ramp
      // used to top out at 6.1, which clipped the channels to flat white through AgX
      // long before the fourth brazier — so the reward for finishing the rite was
      // that the obelisk stopped looking like it was made of anything. Half the gain
      // still reads as "visibly hotter" and keeps the hue all the way up.
      this.mats.obelisk.emissiveIntensity = 1.0 + G.braziersLit * 0.55 + Math.sin(t * 3.1) * 0.14;
      this.obeliskSkin.offset.y = (-t * 0.021) % 1;
    }
    for (const ring of this.rings) {
      ring.rotation.z += dt * ring.userData.spin;
      ring.rotation.x = Math.PI / 2 + Math.sin(t * ring.userData.tilt) * 0.4;
    }
    // decals breathe
    for (const d of this.decals) {
      d.rotation.z += dt * d.userData.spin;
      const heat = d.userData.heat;
      d.material.color.copy(hdr(d.userData.base, 0.22 + heat * (1.5 + Math.sin(t * 2 + d.position.x) * 0.22)));
    }
    // cloud decks
    for (const c of this.clouds) c.material.uniforms.uTime.value = t;
    // streams sway
    for (const s of this.streams) {
      s.rotation.y += dt * s.userData.w;
      s.material.opacity = 0.55 + Math.sin(t * 0.6 + s.userData.phase) * 0.28;
    }
    // orbiting debris
    if (this.debris) {
      const d = this.debrisData;
      for (let i = 0; i < d.length; i++) {
        const o = d[i];
        o.a += o.w * dt;
        _e.set(o.rot.x + t * o.sp.x, o.rot.y + t * o.sp.y, o.rot.z + t * o.sp.z);
        _m4.compose(
          _tmpA.set(Math.cos(o.a) * o.r, o.y + Math.sin(t * 0.2 + i) * 1.4, Math.sin(o.a) * o.r),
          _q.setFromEuler(_e), _tmpB.set(o.s, o.s * 0.7, o.s));
        this.debris.setMatrixAt(i, _m4);
      }
      this.debris.instanceMatrix.needsUpdate = true;
    }
  },

  /** Tint the world's atmosphere-facing extras to the current phase. */
  tintToPhase(phase) {
    const c = new THREE.Color(phase.fogColor).lerp(new THREE.Color(phase.sunColor), 0.45);
    for (const deck of this.clouds) deck.material.uniforms.uColor.value.copy(c);
    // peaks read as a silhouette a little darker and cooler than the haze they
    // hang in — the whole trick of aerial perspective in one lerp
    this.mats.far.color.copy(new THREE.Color(phase.fogColor))
      .lerp(new THREE.Color(0x2b3550), 0.66).multiplyScalar(0.7);
  },

  /* ── collision ────────────────────────────────────────────────────────── */
  /** Floor height at (x,z) — flat except the obelisk dais and its step ramp. */
  groundY(x, z) {
    const r = Math.hypot(x, z);
    if (r < 8.0) return 1.3;
    if (r < 9.7) return lerp(1.3, 0, invLerp(8.0, 9.7, r));
    return 0;
  },

  /** Push a capsule of `radius` out of the static colliders; clamp to the balustrade. */
  resolve(pos, radius) {
    for (let i = 0; i < this.colliders.length; i++) {
      const c = this.colliders[i];
      const dx = pos.x - c.x, dz = pos.z - c.z;
      const d = Math.hypot(dx, dz);
      const min = c.r + radius;
      if (d < min && d > 1e-5) {
        const k = (min - d) / d;
        pos.x += dx * k; pos.z += dz * k;
      } else if (d <= 1e-5) {
        pos.x += min;
      }
    }
    const r = Math.hypot(pos.x, pos.z);
    const max = this.boundR - radius;
    if (r > max) { const k = max / r; pos.x *= k; pos.z *= k; }
    return pos;
  },

  /** Random point on the plaza at least `minR` from the centre, avoiding colliders. */
  randomSpawn(minR = 14, maxR = 40) {
    for (let tries = 0; tries < 40; tries++) {
      const a = rand(0, TAU), r = rand(minR, maxR);
      const x = Math.cos(a) * r, z = Math.sin(a) * r;
      let ok = true;
      for (const c of this.colliders) if (Math.hypot(x - c.x, z - c.z) < c.r + 2.2) { ok = false; break; }
      if (ok) return V3(x, this.groundY(x, z), z);
    }
    return V3(0, 0, maxR * 0.8);
  },
};
