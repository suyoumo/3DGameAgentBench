/**
 * The arena for Operation Nightfall: a decommissioned coastal freight yard at last light.
 *
 * Three constraints shaped this layout, and they pull against each other:
 *
 * 1. **It has to be readable.** A battle-royale map you cannot navigate is a maze, and a maze is not
 *    fun when something is shooting at you. So the yard is organised around one crossroads and four
 *    quadrants with distinct silhouettes — warehouses, container stacks, fuel farm, the pier — and
 *    every quadrant has a tall landmark visible from anywhere on the map.
 *
 * 2. **It has to have cover with sightlines through it.** `pickCover` can only be as good as the
 *    points it is given, so cover is placed in clusters with gaps rather than as a uniform sprinkle:
 *    a bot flanking round a container stack is only interesting if the stack has a way round.
 *
 * 3. **It has to draw in a handful of calls.** Everything repeated — containers, crates, barrels,
 *    pallets, lamp posts — is one InstancedMesh per material with a matching set of collider boxes.
 *    That is why the whole yard renders in ~40 draw calls with 800-odd objects in it.
 *
 * The collision representation is deliberately boxes-only (no octree): every prop here *is* a box,
 * `WorldCollider.addBox` is exact for boxes, and a box list is cheap enough to raycast per bullet.
 */
import {
  THREE, BufferGeometryUtils, createGround, scatter, setFog, canvasTexture, makeRandom,
} from './engine/index.js';

/** Half-extent of the playable yard in metres. The zone never shrinks outside this. */
export const ARENA = 170;

const CONTAINER = {w: 2.44, h: 2.59, d: 6.06};   // real ISO 20-foot, because the proportions read

/**
 * @param {object} ctx
 * @param {import('../engine/index.js').Engine} ctx.engine
 * @param {import('../engine/index.js').WorldCollider} ctx.collider
 * @param {import('../engine/index.js').AssetKit} ctx.assets
 * @param {number} [ctx.seed]
 * @param {(label: string, ratio: number) => void} [ctx.progress]
 */
export async function buildArena({engine, collider, assets, seed = 20260728, progress}) {
  const rng = makeRandom(seed);
  const scene = engine.scene;
  const step = (label, r) => progress?.(label, r);

  // ---- materials -------------------------------------------------------------------------------
  step('loading ground textures', 0.05);
  const [asphalt, gravel, concreteWall, containerSkin, rust, plate] = await Promise.all([
    // repeat [1,1] because `scaleRoadUV` already tiles these UVs by world metres, and having both do
    // it is the same double-scale bug as the ground: 26 × (24 m / 8) is a tile every 31 cm.
    assets.pbr('/assets/operation_nightfall/assets/textures/aerial_asphalt_01', {repeat: [1, 1], roughness: 0.94, aniso: 16}),
    // repeat [1,1] and aniso 16, and both are deliberate — see the ground below.
    assets.pbr('/assets/operation_nightfall/assets/textures/gravel_floor', {repeat: [1, 1], roughness: 0.98, aniso: 16}),
    assets.pbr('/assets/operation_nightfall/assets/textures/concrete_wall_008', {repeat: [4, 3], roughness: 0.9}),
    assets.pbr('/assets/operation_nightfall/assets/textures/container_side', {repeat: [1, 1], roughness: 0.62, metalness: 0.35}),
    assets.pbr('/assets/operation_nightfall/assets/textures/rusty_corrugated_iron', {repeat: [3, 2], roughness: 0.72, metalness: 0.4}),
    assets.pbr('/assets/operation_nightfall/assets/textures/metal_plate', {repeat: [2, 2], roughness: 0.45, metalness: 0.8}),
  ]);
  step('building terrain', 0.25);

  // ---- ground ----------------------------------------------------------------------------------
  // Flat, and deliberately so. Rolling terrain plus a shrinking circle produces bowls you cannot
  // shoot out of and ridges that make the last fight a coin flip about who is uphill.
  //
  // Tiling is set in exactly one place, and the reason to be strict about that is that the first
  // version was not. `createGround` multiplies the geometry's UVs by `size * uvScale`, and
  // `assets.pbr({repeat})` multiplies the *texture* on top of it, so `uvScale: 0.14` with
  // `repeat: [60, 60]` came out as 442 × 0.14 × 60 = **3713 tiles across 442 m — one gravel tile every
  // twelve centimetres**. Which does not look like fine gravel, it looks like nothing: at a
  // first-person grazing angle a 12 cm tile is well under a pixel, every texel averages against its
  // neighbours, and 340 m of ground renders as one flat brown. Exactly the "why is the floor a solid
  // colour" in the screenshots.
  //
  // So the texture repeat is [1,1] and this number is the only tiling knob: 442 × 0.4 = 177 tiles,
  // about 2.5 m of ground per tile, which is roughly what the source photograph covers. The aniso 16
  // on the material is the other half of the fix — 442 m of plane seen almost edge-on is the textbook
  // case for anisotropic filtering, and the default 4 leaves the mid-distance smeared.
  createGround(scene, {size: ARENA * 2.6, material: gravel, uvScale: 0.4, y: 0});

  // `createGround` makes a mesh, not a collider — the physics side only knows about boxes and an
  // octree, so without this the ground is scenery and a CharacterController walks straight through
  // it at 55 m/s forever. One slab under the whole yard, top face exactly at y = 0.
  //
  // It is 4 m deep rather than paper-thin on purpose: `#capsuleVsBox` resolves by pushing along the
  // shallowest axis of penetration, so a thin slab pushes a fallen capsule *sideways* instead of up,
  // and a fast faller can tunnel out the bottom in a single frame. Depth costs nothing and the
  // shallowest escape from below the surface is always upward.
  collider.addBox(new THREE.Box3(
    new THREE.Vector3(-ARENA * 1.4, -4, -ARENA * 1.4),
    new THREE.Vector3(ARENA * 1.4, 0, ARENA * 1.4)), {kind: 'ground', surface: 'dirt'});

  // The road grid is separate geometry laid a centimetre above the gravel: a crossroads the whole
  // map can be described relative to ("north warehouse", "east of the crossing").
  const roads = new THREE.Group();
  roads.name = 'roads';
  const roadMat = asphalt;
  const strip = (w, d, x, z, rotY = 0) => {
    const m = new THREE.Mesh(new THREE.PlaneGeometry(w, d), roadMat);
    m.rotation.x = -Math.PI / 2;
    m.rotation.z = rotY;
    m.position.set(x, 0.012, z);
    m.receiveShadow = true;
    scaleRoadUV(m.geometry, w, d);
    roads.add(m);
  };
  strip(24, ARENA * 2, 0, 0);                 // north-south
  strip(ARENA * 2, 20, 0, 0, Math.PI / 2);    // east-west
  strip(15, 150, -95, -30);
  strip(15, 150, 95, 40);
  scene.add(roads);

  // Painted lane markings, one canvas texture on one plane per road: cheaper than geometry and it
  // gives the asphalt the scale cue it otherwise lacks.
  const laneTex = canvasTexture(64, 512, (ctx, w, h) => {
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = 'rgba(226,214,168,0.85)';
    for (let y = 0; y < h; y += 96) ctx.fillRect(w * 0.42, y, w * 0.16, 54);
  }, {repeat: [1, 14]});
  laneTex.wrapS = laneTex.wrapT = THREE.RepeatWrapping;
  const laneMat = new THREE.MeshStandardMaterial({
    map: laneTex, transparent: true, roughness: 0.85,
    polygonOffset: true, polygonOffsetFactor: -2,
  });
  for (const [w, d, x, z, rot] of [[1.2, ARENA * 2, 0, 0, 0], [ARENA * 2, 1.2, 0, 0, Math.PI / 2]]) {
    const m = new THREE.Mesh(new THREE.PlaneGeometry(w, d), laneMat);
    m.rotation.x = -Math.PI / 2; m.rotation.z = rot;
    m.position.set(x, 0.02, z);
    scene.add(m);
  }

  step('placing structures', 0.4);

  // ---- shared instanced prop batches -----------------------------------------------------------
  const props = new PropBatcher(scene, collider);
  const containerBody = new THREE.BoxGeometry(CONTAINER.w, CONTAINER.h, CONTAINER.d);
  const containers = props.batch('containers', containerBody, containerSkin, 190, {
    tintRange: [0.55, 1.25],
  });
  const crateGeo = new THREE.BoxGeometry(1.1, 1.1, 1.1);
  const crates = props.batch('crates', crateGeo, rust, 150, {tintRange: [0.7, 1.15]});
  const barrelGeo = new THREE.CylinderGeometry(0.32, 0.32, 0.92, 12);
  const barrels = props.batch('barrels', barrelGeo, plate, 130, {tintRange: [0.5, 1.2]});
  const slabGeo = new THREE.BoxGeometry(3.2, 1.35, 0.45);
  const slabs = props.batch('barriers', slabGeo, concreteWall, 120, {tintRange: [0.8, 1.1]});

  /** Every world position a bot may treat as cover. Filled as props are placed. */
  const coverPoints = [];
  const addCover = (x, z, offset = 1.5) => {
    // The cover point is the *standing spot beside* the prop, not the prop itself, and there are two
    // of them on opposite faces so a bot can choose the side away from the threat.
    coverPoints.push(new THREE.Vector3(x + offset, 0, z));
    coverPoints.push(new THREE.Vector3(x - offset, 0, z));
    coverPoints.push(new THREE.Vector3(x, 0, z + offset));
    coverPoints.push(new THREE.Vector3(x, 0, z - offset));
  };

  // ---- quadrant 1: the warehouse row (north-west) ------------------------------------------------
  const buildings = [];
  const warehouseMats = [concreteWall, rust, plate];
  const warehouse = (x, z, w, d, h, rotY, matIdx) => {
    const b = makeWarehouse({
      w, d, h, rotY, wall: warehouseMats[matIdx % warehouseMats.length], rng,
    });
    b.position.set(x, 0, z);
    scene.add(b);
    // One collider box per wall slab, from the group's own children, so doorways stay walkable.
    for (const child of b.children) {
      if (!child.userData.solid) continue;
      child.updateWorldMatrix(true, false);
      collider.addBox(new THREE.Box3().setFromObject(child));
    }
    buildings.push({x, z, w, d, h, rotY});
    return b;
  };

  warehouse(-96, -104, 34, 22, 9.5, 0, 0);
  warehouse(-58, -104, 26, 22, 8, 0, 1);
  warehouse(-108, -62, 22, 30, 7.5, Math.PI / 2, 2);
  warehouse(-52, -58, 30, 20, 11, 0, 0);
  // North-east: the big shed and its silo cluster — the tallest landmark on the map.
  warehouse(74, -96, 44, 30, 14, 0, 1);
  warehouse(120, -58, 20, 20, 8.5, 0, 2);
  // South-west: motor pool.
  warehouse(-104, 84, 30, 24, 8, 0, 2);
  warehouse(-56, 112, 26, 18, 7, 0, 0);
  // South-east: the pier head office.
  warehouse(86, 92, 22, 22, 10, 0, 0);
  warehouse(122, 118, 18, 26, 7.5, 0, 1);
  // Centre: two blocks flanking the crossroads, so the middle is contested but not a killing field.
  warehouse(-34, 22, 20, 16, 9, 0, 1);
  warehouse(38, -30, 18, 18, 9.5, 0, 2);

  for (const b of buildings) addCover(b.x, b.z + b.d * 0.5 + 2.2, b.w * 0.32);

  step('stacking containers', 0.55);

  // ---- container yards -------------------------------------------------------------------------
  // Stacks, not a field: rows of 3–5 with alleys between, which is what makes the yard fightable.
  const yardAt = (cx, cz, cols, rows, rot) => {
    for (let i = 0; i < cols; i++) {
      for (let j = 0; j < rows; j++) {
        if (rng() < 0.16) continue;                      // gaps read as "some were shipped out"
        const high = rng() < 0.42 ? 2 : 1;
        const lx = (i - (cols - 1) / 2) * (CONTAINER.w + 1.35);
        const lz = (j - (rows - 1) / 2) * (CONTAINER.d + 2.6);
        const c = Math.cos(rot), s = Math.sin(rot);
        const x = cx + lx * c - lz * s;
        const z = cz + lx * s + lz * c;
        for (let k = 0; k < high; k++) {
          containers.add(x, CONTAINER.h * (k + 0.5), z, rot + (rng() - 0.5) * 0.03, rng());
        }
        if (j === 0 || j === rows - 1 || i === 0 || i === cols - 1) addCover(x, z, 2.4);
      }
    }
  };
  yardAt(58, 34, 5, 4, 0);
  yardAt(-20, -66, 4, 3, Math.PI / 2);
  yardAt(112, -10, 3, 5, 0);
  yardAt(-84, 26, 4, 3, 0);
  yardAt(6, 112, 5, 3, Math.PI / 2);
  yardAt(-124, -18, 3, 3, 0);

  step('scattering cover', 0.68);

  // ---- loose cover -----------------------------------------------------------------------------
  // Clustered, because a uniform sprinkle of barrels looks like a screensaver. Each cluster picks a
  // centre, then drops 3–9 props around it and registers the good ones as cover.
  for (let c = 0; c < 46; c++) {
    const cx = (rng() * 2 - 1) * (ARENA - 18);
    const cz = (rng() * 2 - 1) * (ARENA - 18);
    if (insideAnyBuilding(buildings, cx, cz, 6)) continue;
    const n = 3 + Math.floor(rng() * 7);
    for (let i = 0; i < n; i++) {
      const a = rng() * Math.PI * 2, r = rng() * 5.2;
      const x = cx + Math.cos(a) * r, z = cz + Math.sin(a) * r;
      const roll = rng();
      if (roll < 0.34) {
        const stack = rng() < 0.3 ? 2 : 1;
        for (let k = 0; k < stack; k++) crates.add(x, 0.55 + k * 1.1, z, rng() * Math.PI, rng());
      } else if (roll < 0.68) {
        barrels.add(x, 0.46, z, rng() * Math.PI, rng());
      } else {
        slabs.add(x, 0.68, z, rng() * Math.PI * 2, rng());
      }
    }
    addCover(cx, cz, 2.6);
  }

  // Sandbag lines along the roads: hard cover exactly where the sightlines are longest.
  for (const [x, z, rot, len] of [
    [0, -52, 0, 7], [0, 56, 0, 6], [-48, 0, Math.PI / 2, 6], [52, 0, Math.PI / 2, 7],
    [26, 74, 0.4, 5], [-70, -34, 1.1, 5], [92, 30, 0.2, 6], [-30, -128, 0, 5],
  ]) {
    for (let i = 0; i < len; i++) {
      const off = (i - (len - 1) / 2) * 3.1;
      slabs.add(x + Math.cos(rot) * off, 0.68, z + Math.sin(rot) * off, rot, rng());
    }
    addCover(x, z, 3.4);
  }

  props.commit();

  step('lighting the yard', 0.8);

  // ---- lamp posts ------------------------------------------------------------------------------
  // The posts are instanced and always drawn; the *lights* are a small pool that follows the player,
  // because 60 shadowless point lights still costs 60 per-fragment loop iterations on every surface.
  const lampPositions = [];
  for (let i = -4; i <= 4; i++) {
    if (i === 0) continue;
    lampPositions.push(new THREE.Vector3(9, 0, i * 34), new THREE.Vector3(-9, 0, i * 34 + 17));
    lampPositions.push(new THREE.Vector3(i * 34, 0, 8), new THREE.Vector3(i * 34 + 17, 0, -8));
  }
  for (const b of buildings) lampPositions.push(new THREE.Vector3(b.x, 0, b.z + b.d * 0.5 + 3.4));
  const lamps = makeLampPosts(scene, collider, lampPositions);

  // ---- perimeter -------------------------------------------------------------------------------
  // A wall the player can see, so "out of bounds" is a place rather than an invisible rule.
  makePerimeter(scene, collider, ARENA + 6, rust);

  step('planting', 0.9);

  // Dead scrub, thin and dry — it breaks up the gravel without hiding anyone.
  //
  // Three things here are the difference between "dry grass" and the dark smudges the first version
  // drew. The canvas is 192² rather than 64², because a 64² card stretched over a 1.5 m plane seen
  // from three metres is upscaled ~4× and every blade becomes a blur. `transparent` is *false* — with
  // `alphaTest` doing the cutout, leaving transparency on buys nothing except moving 900 planes into
  // the blended pass, where they no longer write depth and sort against each other by distance. And
  // the tint is a light straw rather than a dark olive, because `color` multiplies the map: 0x7d7550
  // strokes times a 0x4a4633 tint is nearly black, which is what made them read as dirt smears.
  const scrubMat = new THREE.MeshStandardMaterial({
    color: 0x9c9368, roughness: 0.95, metalness: 0,
    side: THREE.DoubleSide, transparent: false, alphaTest: 0.42,
    map: canvasTexture(192, 192, (ctx, w, h) => {
      ctx.clearRect(0, 0, w, h);
      ctx.lineCap = 'round';
      for (let i = 0; i < 26; i++) {
        // Vary weight and value per blade. A clump of identical strokes reads as a texture swatch;
        // a few thick dark stems with thin pale ones between them reads as a plant.
        const dark = Math.random() < 0.45;
        ctx.strokeStyle = dark ? 'rgba(96,88,58,0.95)' : 'rgba(186,176,132,0.92)';
        ctx.lineWidth = 1.6 + Math.random() * 3.4;
        const x = w * 0.12 + Math.random() * w * 0.76;
        const tipY = h * (0.06 + Math.random() * 0.34);
        ctx.beginPath();
        ctx.moveTo(x, h);
        ctx.quadraticCurveTo(
          x + (Math.random() - 0.5) * w * 0.36, h * 0.5,
          x + (Math.random() - 0.5) * w * 0.5, tipY);
        ctx.stroke();
      }
    }),
  });
  scatter({
    scene, count: 900,
    // Two quads crossed at 90°, which is the standard cheap-vegetation trick and the reason to bother
    // is silhouette: a single plane with a random Y rotation vanishes to a one-pixel line whenever you
    // happen to view it edge-on, so scrub pops in and out as you walk past it. Crossed quads always
    // present something. Cost is 4 triangles instead of 2, i.e. 3.6k triangles over the whole map.
    geometry: crossedQuads(1.5, 1.1),
    material: scrubMat,
    bounds: new THREE.Box3(
      new THREE.Vector3(-ARENA, 0, -ARENA), new THREE.Vector3(ARENA, 0, ARENA)),
    // 0, not 0.52: `crossedQuads` already puts the pivot at the base of the quads.
    yFn: () => 0,
    rejectFn: (x, z) => Math.abs(x) < 13 || Math.abs(z) < 11 || insideAnyBuilding(buildings, x, z, 3),
    random: rng,
    // Caps the tallest tuft at 1.1 × 1.1 m ≈ waist height. [0.7, 1.9] let them reach 2.1 m, which is
    // taller than the player and turns "breaks up the gravel without hiding anyone" into a lie —
    // scrub you can crouch inside is cover, and cover ought to be something the level author placed.
    scaleRange: [0.45, 1.1],
  });

  // ---- atmosphere ------------------------------------------------------------------------------
  // `near` is the number that matters and 60 m was far too close. Linear fog reaches
  // `(d − near) / (far − near)`, so near 60 / far 420 put a container at 200 m under **39% haze** and
  // erased everything past ~300 m into flat white — on a map whose diagonal is 480 m and whose whole
  // premise is spotting people across a freight yard. It read as a sandstorm, not as air.
  //
  // 130 / 760 holds the same 200 m container at 12% and keeps the far perimeter visible but clearly
  // distant. `far` deliberately overshoots the camera's 900 m far plane rather than sitting just
  // inside the fence: fog that saturates before the geometry ends is what produces a visible wall of
  // haze with buildings behind it.
  //
  // The colour is a starting value only. `SkySystem` is constructed with `tintFog: true` and
  // overwrites `fog.color` from the sky every frame, which is what keeps the haze golden at 17:00 and
  // blue at 19:00 — but it never touches near/far, so those are ours.
  setFog(scene, {color: 0x2b3242, near: 130, far: 760});

  step('ready', 1);

  return {
    coverPoints, buildings, lamps, rng,
    /** True where a capsule cannot stand — used by NavGrid and by loot placement. */
    props,
    materials: {asphalt, gravel, concreteWall, containerSkin, rust, plate},
  };
}

// ------------------------------------------------------------------------------------------------
// Instanced prop batching
// ------------------------------------------------------------------------------------------------

/**
 * One InstancedMesh per (geometry, material), with a matching collider box per instance.
 *
 * The tint is the interesting part: a yard of identically-coloured containers looks like a render
 * test, but shipping five container textures is wasteful. `instanceColor` multiplies the albedo per
 * instance, so one 1k texture becomes a yard of rust-red, faded-blue and bleached-grey boxes in a
 * single draw call. The range is deliberately narrow — wide random tints read as toy blocks.
 */
class PropBatcher {
  #scene; #collider; #batches = [];

  constructor(scene, collider) { this.#scene = scene; this.#collider = collider; }

  batch(name, geometry, material, capacity, {tintRange = [0.8, 1.1]} = {}) {
    const mesh = new THREE.InstancedMesh(geometry, material, capacity);
    mesh.name = name;
    mesh.castShadow = true;
    mesh.receiveShadow = true;
    mesh.instanceMatrix.setUsage(THREE.StaticDrawUsage);
    mesh.count = 0;
    geometry.computeBoundingBox();
    const size = geometry.boundingBox.getSize(new THREE.Vector3());
    this.#batches.push({mesh});

    const _m = new THREE.Matrix4();
    const _q = new THREE.Quaternion();
    const _s = new THREE.Vector3(1, 1, 1);
    const _p = new THREE.Vector3();
    const _c = new THREE.Color();
    const collider = this.#collider;

    return {
      mesh,
      /**
       * @param {number} tint 0..1 → position within tintRange, with a slight hue drift
       * @returns {boolean} false if the batch is full, so a caller can notice it undersized a pool
       */
      add(x, y, z, rotY = 0, tint = 0.5) {
        if (mesh.count >= capacity) return false;
        const i = mesh.count++;
        _q.setFromAxisAngle(UP, rotY);
        _m.compose(_p.set(x, y, z), _q, _s);
        mesh.setMatrixAt(i, _m);
        const v = tintRange[0] + tint * (tintRange[1] - tintRange[0]);
        // Hue drift keyed off the same random number: warm at the low end, cool at the high end.
        _c.setHSL(0.06 + tint * 0.5, 0.10 + tint * 0.16, THREE.MathUtils.clamp(v * 0.5, 0.06, 0.85));
        mesh.setColorAt(i, _c);

        // Axis-aligned collider, which is exact for rotations that are multiples of 90° and a slight
        // over-estimate otherwise. Props are rotated by small amounts or by right angles, so the
        // error is centimetres and always in the safe direction — you cannot clip *into* a prop.
        const halfX = Math.abs(Math.cos(rotY)) * size.x * 0.5 + Math.abs(Math.sin(rotY)) * size.z * 0.5;
        const halfZ = Math.abs(Math.sin(rotY)) * size.x * 0.5 + Math.abs(Math.cos(rotY)) * size.z * 0.5;
        collider.addBox(new THREE.Box3(
          new THREE.Vector3(x - halfX, y - size.y * 0.5, z - halfZ),
          new THREE.Vector3(x + halfX, y + size.y * 0.5, z + halfZ)));
        return true;
      },
    };
  }

  commit() {
    for (const {mesh} of this.#batches) {
      if (mesh.count === 0) continue;
      mesh.instanceMatrix.needsUpdate = true;
      if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
      mesh.computeBoundingSphere();
      this.#scene.add(mesh);
    }
  }

  get meshes() { return this.#batches.map((b) => b.mesh); }
}

const UP = new THREE.Vector3(0, 1, 0);

// ------------------------------------------------------------------------------------------------
// Structures
// ------------------------------------------------------------------------------------------------

/**
 * A warehouse as four wall slabs, a roof and a doorway gap.
 *
 * Built from slabs rather than a hollow box because the player has to be able to walk *in*, and a
 * doorway in a box mesh means either a boolean operation or a wall split into three pieces. Three
 * pieces is the cheap answer, and it is also what makes the collider correct for free: the gap
 * between the pieces is the gap the capsule fits through.
 */
function makeWarehouse({w, d, h, rotY, wall, rng}) {
  const g = new THREE.Group();
  g.rotation.y = rotY;
  const t = 0.4;                       // wall thickness
  const doorW = Math.min(5.5, w * 0.3);

  const slab = (sx, sy, sz, x, y, z, mat = wall) => {
    const m = new THREE.Mesh(new THREE.BoxGeometry(sx, sy, sz), mat);
    m.position.set(x, y, z);
    m.castShadow = true;
    m.receiveShadow = true;
    m.userData.solid = true;
    g.add(m);
    return m;
  };

  // Long walls, whole.
  slab(t, h, d, -w / 2, h / 2, 0);
  slab(t, h, d, w / 2, h / 2, 0);
  // Back wall, whole. Front wall, split around a doorway.
  slab(w, h, t, 0, h / 2, -d / 2);
  const side = (w - doorW) / 2;
  slab(side, h, t, -(doorW + side) / 2, h / 2, d / 2);
  slab(side, h, t, (doorW + side) / 2, h / 2, d / 2);
  slab(doorW, h - 2.6, t, 0, h - (h - 2.6) / 2, d / 2);   // lintel over the door

  // Roof: a shallow gable, because a flat roof on a big shed reads as a shipping crate.
  const roofMat = new THREE.MeshStandardMaterial({color: 0x2a2f36, roughness: 0.8, metalness: 0.3});
  const rise = Math.min(2.2, w * 0.09);
  for (const s of [-1, 1]) {
    const panel = new THREE.Mesh(new THREE.BoxGeometry(w / 2 + 0.6, 0.22, d + 0.8), roofMat);
    panel.position.set((s * w) / 4, h + rise / 2, 0);
    panel.rotation.z = s * -Math.atan2(rise, w / 2);
    panel.castShadow = true;
    panel.receiveShadow = true;
    panel.userData.solid = true;
    g.add(panel);
  }

  // Windows: emissive quads, lit from inside. Nothing sells "occupied industrial building at dusk"
  // like a few sodium-yellow panes, and at this distance an emissive plane is indistinguishable from
  // a lit interior — for a fraction of the cost of actually lighting one.
  const litMat = new THREE.MeshStandardMaterial({
    color: 0x1a1408, emissive: 0xffb457, emissiveIntensity: 1.5, roughness: 0.5,
  });
  const darkMat = new THREE.MeshStandardMaterial({color: 0x0d1014, roughness: 0.35, metalness: 0.4});
  const rows = h > 10 ? 2 : 1;
  const cols = Math.max(2, Math.floor(w / 5));
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const lit = rng() < 0.45;
      const pane = new THREE.Mesh(new THREE.PlaneGeometry(2.2, 1.5), lit ? litMat : darkMat);
      const x = (c - (cols - 1) / 2) * (w / cols);
      const y = 3.2 + r * 3.6;
      pane.position.set(x, y, d / 2 + t * 0.52);
      g.add(pane);
      const back = pane.clone();
      back.position.z = -(d / 2 + t * 0.52);
      back.rotation.y = Math.PI;
      g.add(back);
    }
  }
  return g;
}

/**
 * Instanced lamp posts plus a pool of point lights that follows the camera.
 *
 * Returns `{update(cameraPos, nightFactor)}`. The pool is the whole point: the yard wants sixty lamps
 * for the look and can afford six lights for the shading, so each frame the six nearest posts get the
 * lights and the rest keep their emissive lamp head. The swap is invisible because the head glows
 * either way — what changes is whether it also spills onto the ground, which you only notice within
 * about twenty metres anyway.
 */
function makeLampPosts(scene, collider, positions) {
  const postGeo = new THREE.CylinderGeometry(0.11, 0.15, 7.2, 8);
  const postMat = new THREE.MeshStandardMaterial({color: 0x2b3038, roughness: 0.62, metalness: 0.6});
  const posts = new THREE.InstancedMesh(postGeo, postMat, positions.length);
  posts.name = 'lamp_posts';
  posts.castShadow = true;
  const armGeo = new THREE.BoxGeometry(1.5, 0.14, 0.16);
  const arms = new THREE.InstancedMesh(armGeo, postMat, positions.length);
  arms.castShadow = true;
  const headGeo = new THREE.BoxGeometry(0.86, 0.2, 0.44);
  const headMat = new THREE.MeshStandardMaterial({
    color: 0x21160a, emissive: 0xffbe63, emissiveIntensity: 2.6, roughness: 0.4,
  });
  const heads = new THREE.InstancedMesh(headGeo, headMat, positions.length);

  const _m = new THREE.Matrix4();
  const _q = new THREE.Quaternion();
  const _one = new THREE.Vector3(1, 1, 1);
  const _p = new THREE.Vector3();
  positions.forEach((p, i) => {
    // Arms point toward the nearest road centreline, so lamps light the road and not the fence.
    const yaw = Math.abs(p.x) < Math.abs(p.z) ? (p.x > 0 ? Math.PI : 0) : (p.z > 0 ? -Math.PI / 2 : Math.PI / 2);
    _q.setFromAxisAngle(UP, yaw);
    _m.compose(_p.set(p.x, 3.6, p.z), _q, _one);
    posts.setMatrixAt(i, _m);
    const ax = p.x + Math.sin(yaw) * 0.75, az = p.z + Math.cos(yaw) * 0.75;
    _m.compose(_p.set(ax, 7.1, az), _q, _one);
    arms.setMatrixAt(i, _m);
    _m.compose(_p.set(p.x + Math.sin(yaw) * 1.45, 6.98, p.z + Math.cos(yaw) * 1.45), _q, _one);
    heads.setMatrixAt(i, _m);
    collider.addBox(new THREE.Box3(
      new THREE.Vector3(p.x - 0.18, 0, p.z - 0.18),
      new THREE.Vector3(p.x + 0.18, 7.2, p.z + 0.18)));
  });
  for (const m of [posts, arms, heads]) { m.instanceMatrix.needsUpdate = true; scene.add(m); }

  const POOL = 6;
  const lights = [];
  for (let i = 0; i < POOL; i++) {
    const l = new THREE.PointLight(0xffb45c, 0, 26, 2);
    l.castShadow = false;   // six shadow-casting point lights is six extra cube renders per frame
    scene.add(l);
    lights.push(l);
  }
  const headWorld = positions.map((p) => new THREE.Vector3(
    p.x + (Math.abs(p.x) < Math.abs(p.z) ? 0 : Math.sign(-p.x) * 1.45),
    6.9,
    p.z + (Math.abs(p.x) < Math.abs(p.z) ? Math.sign(-p.z) * 1.45 : 0)));

  const order = new Array(positions.length).fill(0).map((_, i) => i);
  return {
    count: positions.length,
    headMaterial: headMat,
    /** @param {THREE.Vector3} camera @param {number} nightFactor 0 day → 1 night */
    update(camera, nightFactor) {
      const on = THREE.MathUtils.smoothstep(nightFactor, 0.12, 0.5);
      headMat.emissiveIntensity = 0.25 + on * 3.4;
      if (on <= 0.01) {
        for (const l of lights) l.intensity = 0;
        return;
      }
      // Partial selection: we only need the nearest POOL, so sort the index list by distance and
      // stop caring after that. 60 entries is small enough that a full sort is not worth avoiding.
      order.sort((a, b) => headWorld[a].distanceToSquared(camera) - headWorld[b].distanceToSquared(camera));
      for (let i = 0; i < POOL; i++) {
        const src = headWorld[order[i]];
        const l = lights[i];
        l.position.copy(src);
        // Fade with distance so a lamp entering the pool does not pop on.
        const d = Math.sqrt(src.distanceToSquared(camera));
        l.intensity = on * 26 * THREE.MathUtils.clamp(1 - (d - 34) / 14, 0, 1);
      }
    },
  };
}

/** Chain-link fence and gantry around the yard: a visible edge of the world. */
function makePerimeter(scene, collider, half, mat) {
  const meshMat = new THREE.MeshStandardMaterial({
    color: 0x6b7280, roughness: 0.7, metalness: 0.5,
    transparent: true, alphaTest: 0.4, side: THREE.DoubleSide,
    map: canvasTexture(64, 64, (ctx, w, h) => {
      ctx.clearRect(0, 0, w, h);
      ctx.strokeStyle = '#c9ced6';
      ctx.lineWidth = 3;
      for (let i = -h; i < w + h; i += 11) {
        ctx.beginPath(); ctx.moveTo(i, 0); ctx.lineTo(i + h, h); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(i + h, 0); ctx.lineTo(i, h); ctx.stroke();
      }
    }, {repeat: [40, 1]}),
  });
  const postMat = new THREE.MeshStandardMaterial({color: 0x3a3f47, roughness: 0.7, metalness: 0.6});

  for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
    const len = half * 2;
    const panel = new THREE.Mesh(new THREE.PlaneGeometry(len, 3.6), meshMat);
    panel.position.set(dz ? 0 : dx * half, 1.8, dx ? 0 : dz * half);
    panel.rotation.y = dx ? Math.PI / 2 : 0;
    scene.add(panel);

    // A solid wall behind the fence: the fence is see-through, so the collider has to be its own
    // thing rather than the panel's bounding box, and it goes up high enough that no one gets out.
    const thick = 1.0;
    const box = dz
      ? new THREE.Box3(new THREE.Vector3(-half - thick, 0, dz * half - thick / 2),
                       new THREE.Vector3(half + thick, 16, dz * half + thick / 2))
      : new THREE.Box3(new THREE.Vector3(dx * half - thick / 2, 0, -half - thick),
                       new THREE.Vector3(dx * half + thick / 2, 16, half + thick));
    collider.addBox(box);

    const n = Math.floor(len / 8);
    for (let i = 0; i <= n; i++) {
      const t = (i / n - 0.5) * len;
      const p = new THREE.Mesh(new THREE.CylinderGeometry(0.09, 0.09, 4, 6), postMat);
      p.position.set(dz ? t : dx * half, 2, dx ? t : dz * half);
      p.castShadow = true;
      scene.add(p);
    }
  }

  // Corner gantries: the four things you can always see, which is how you know which way you face.
  for (const [sx, sz] of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) {
    const g = new THREE.Group();
    const legMat = new THREE.MeshStandardMaterial({color: 0x4a4038, roughness: 0.72, metalness: 0.55});
    for (const [lx, lz] of [[-2, -2], [2, -2], [-2, 2], [2, 2]]) {
      const leg = new THREE.Mesh(new THREE.BoxGeometry(0.4, 22, 0.4), legMat);
      leg.position.set(lx, 11, lz);
      leg.castShadow = true;
      g.add(leg);
    }
    const cab = new THREE.Mesh(new THREE.BoxGeometry(6.5, 3, 6.5), mat);
    cab.position.y = 23.5;
    cab.castShadow = true;
    g.add(cab);
    const beacon = new THREE.Mesh(
      new THREE.SphereGeometry(0.45, 10, 8),
      new THREE.MeshStandardMaterial({color: 0x330000, emissive: 0xff3a2a, emissiveIntensity: 4}));
    beacon.position.y = 25.6;
    beacon.name = 'beacon';
    g.add(beacon);
    g.position.set(sx * (half - 6), 0, sz * (half - 6));
    scene.add(g);
    collider.addBox(new THREE.Box3(
      new THREE.Vector3(g.position.x - 2.4, 0, g.position.z - 2.4),
      new THREE.Vector3(g.position.x + 2.4, 22, g.position.z + 2.4)));
  }
}

// ------------------------------------------------------------------------------------------------
// Helpers
// ------------------------------------------------------------------------------------------------

function insideAnyBuilding(buildings, x, z, pad = 0) {
  for (const b of buildings) {
    const c = Math.cos(-b.rotY), s = Math.sin(-b.rotY);
    const dx = x - b.x, dz = z - b.z;
    const lx = dx * c - dz * s, lz = dx * s + dz * c;
    if (Math.abs(lx) < b.w / 2 + pad && Math.abs(lz) < b.d / 2 + pad) return true;
  }
  return false;
}

/**
 * Two quads crossed at right angles, merged into one geometry so `scatter` can still instance it.
 *
 * The pivot is at the *bottom* of the quads, not the centre, so a caller can place scrub by ground
 * height and have it sit on the ground rather than half-buried — which is also why the y offset here
 * is `+h/2` rather than a magic number in the caller.
 */
function crossedQuads(w, h) {
  const a = new THREE.PlaneGeometry(w, h).translate(0, h / 2, 0);
  const b = a.clone().rotateY(Math.PI / 2);
  const merged = BufferGeometryUtils.mergeGeometries([a, b]);
  a.dispose();
  b.dispose();
  return merged;
}

/** Tile a road plane's UVs by world metres so the asphalt is the same scale on every strip. */
function scaleRoadUV(geometry, w, d, metresPerTile = 8) {
  const uv = geometry.attributes.uv;
  for (let i = 0; i < uv.count; i++) {
    uv.setXY(i, uv.getX(i) * (w / metresPerTile), uv.getY(i) * (d / metresPerTile));
  }
  uv.needsUpdate = true;
}

/**
 * Spawn ring: `count` points on a circle of radius `r`, nudged off any prop.
 * Used for the drop, so no two players start inside each other.
 */
export function spawnRing(count, r, collider, rng = Math.random) {
  const out = [];
  const phase = rng() * Math.PI * 2;
  for (let i = 0; i < count; i++) {
    const a = phase + (i / count) * Math.PI * 2;
    let x = Math.cos(a) * r, z = Math.sin(a) * r;
    // Walk inward until the spot is clear; the yard is open enough that this converges immediately.
    for (let attempt = 0; attempt < 12; attempt++) {
      const hit = collider.groundHeight(x, z, 40, 60);
      if (hit === null || hit < 1.2) break;
      x *= 0.94; z *= 0.94;
    }
    out.push(new THREE.Vector3(x, 1.2, z));
  }
  return out;
}
