/**
 * Vehicles: the hero Ferrari, procedural traffic/parked cars, and the kinematic traffic brain.
 *
 * The performance layering is the whole design. Exactly one car in the city runs the full
 * `Vehicle` dynamics — whichever one the player is driving. Everything else is a *kinematic lane
 * follower*: position comes straight off the road graph, so a traffic car costs a few adds per
 * frame and can never clip a building. And every traffic/parked car in the city is drawn through
 * 16 InstancedMeshes (4 silhouettes × 4 parts), tinted per instance — 70 cars, 16 draw calls.
 */
import { THREE, BufferGeometryUtils, RoundedBoxGeometry } from '../engine/index.js';
import { ROAD_CLASS, CORNER } from './roads.js';

const _m = new THREE.Matrix4();
const _q = new THREE.Quaternion();
const _e = new THREE.Euler();
const _p = new THREE.Vector3();
const _s = new THREE.Vector3(1, 1, 1);
const _c = new THREE.Color();
const ZERO_M = new THREE.Matrix4().makeScale(0, 0, 0);

export const PAINTS = [0xb8352c, 0x2c62b8, 0xd8d3c8, 0x30343a, 0x71809a, 0x9c2f57, 0x3a6b4f,
                       0xc8952e, 0x50565e, 0x86251d, 0x274b66, 0xa8a29a];

/* ------------------------------------------------------------------------------------------------
 * Hero car: the ferrari GLB, with its paint upgraded to clearcoat physical.
 * ---------------------------------------------------------------------------------------------- */

export async function loadHeroCar(assets) {
  const gltf = await assets.gltf('/assets/gta5_city/assets/ferrari.glb');
  const car = gltf.scene;
  car.name = 'hero_car';
  const nightMats = [];
  car.traverse((o) => {
    if (!o.isMesh) return;
    o.castShadow = true;
    o.receiveShadow = true;
    const m = o.material;
    if (!m) return;
    if (m.name === 'Body_Color') {
      const paint = new THREE.MeshPhysicalMaterial({
        name: 'Body_Color', color: new THREE.Color(0xc8241c),
        metalness: 0.65, roughness: 0.32, clearcoat: 1, clearcoatRoughness: 0.06,
      });
      o.material = paint;
    } else if (m.name === 'Taillight_Glass' || m.name === 'Turn_Signal_LED') {
      m.emissive = new THREE.Color(m.name === 'Taillight_Glass' ? 0xff2418 : 0xff9a20);
      m.emissiveIntensity = 0.25;
      nightMats.push({mat: m, base: 0.25, scale: 2.2});
    }
  });
  return {object: car, nightMats};
}

/* ------------------------------------------------------------------------------------------------
 * Procedural car bodies. Four silhouettes, each split into four parts so one paint material can be
 * instance-tinted while glass/wheels, headlights and taillights keep their own materials.
 * ---------------------------------------------------------------------------------------------- */

const SILHOUETTES = ['sedan', 'hatch', 'van', 'pickup'];

function carGeometry(kind) {
  const paint = [];
  const trim = [];
  const head = [];
  const tail = [];
  const RB = (w, h, d, x, y, z) => {
    const g = new RoundedBoxGeometry(w, h, d, 2, Math.min(w, h, d) * 0.18);
    g.translate(x, y, z);
    return g;
  };
  const B = (w, h, d, x, y, z) => new THREE.BoxGeometry(w, h, d).translate(x, y, z);
  const wheel = (x, z) => {
    const g = new THREE.CylinderGeometry(0.34, 0.34, 0.26, 10);
    g.rotateZ(Math.PI / 2);
    g.translate(x, 0.34, z);
    return g;
  };

  // Forward is -Z. Dimensions per silhouette.
  if (kind === 'sedan') {
    paint.push(RB(1.82, 0.56, 4.6, 0, 0.62, 0));
    paint.push(RB(1.68, 0.52, 2.3, 0, 1.12, 0.15));
    trim.push(B(1.72, 0.34, 2.1, 0, 1.16, 0.15));            // glass band, proud of the cabin
    for (const [x, z] of [[-0.82, -1.45], [0.82, -1.45], [-0.82, 1.45], [0.82, 1.45]]) {
      trim.push(wheel(x, z));
    }
    trim.push(B(1.86, 0.24, 0.3, 0, 0.5, -2.32), B(1.86, 0.24, 0.3, 0, 0.5, 2.32));
    head.push(B(0.42, 0.14, 0.06, -0.6, 0.78, -2.31), B(0.42, 0.14, 0.06, 0.6, 0.78, -2.31));
    tail.push(B(0.46, 0.13, 0.06, -0.6, 0.8, 2.31), B(0.46, 0.13, 0.06, 0.6, 0.8, 2.31));
  } else if (kind === 'hatch') {
    paint.push(RB(1.74, 0.54, 3.9, 0, 0.6, 0));
    paint.push(RB(1.62, 0.56, 2.1, 0, 1.1, 0.35));
    trim.push(B(1.66, 0.36, 1.95, 0, 1.16, 0.35));
    for (const [x, z] of [[-0.78, -1.2], [0.78, -1.2], [-0.78, 1.25], [0.78, 1.25]]) {
      trim.push(wheel(x, z));
    }
    trim.push(B(1.78, 0.22, 0.28, 0, 0.46, -1.96), B(1.78, 0.22, 0.28, 0, 0.46, 1.96));
    head.push(B(0.4, 0.14, 0.06, -0.55, 0.74, -1.95), B(0.4, 0.14, 0.06, 0.55, 0.74, -1.95));
    tail.push(B(0.42, 0.14, 0.06, -0.55, 0.88, 1.95), B(0.42, 0.14, 0.06, 0.55, 0.88, 1.95));
  } else if (kind === 'van') {
    paint.push(RB(1.96, 1.7, 5.1, 0, 1.12, 0.15));
    paint.push(RB(1.9, 0.7, 1.1, 0, 0.72, -2.15));
    trim.push(B(1.98, 0.42, 1.2, 0, 1.5, -1.4));             // windscreen + front side glass
    for (const [x, z] of [[-0.9, -1.6], [0.9, -1.6], [-0.9, 1.7], [0.9, 1.7]]) {
      trim.push(wheel(x, z));
    }
    trim.push(B(2.0, 0.26, 0.3, 0, 0.5, -2.66), B(2.0, 0.26, 0.3, 0, 0.5, 2.62));
    head.push(B(0.44, 0.16, 0.06, -0.66, 0.86, -2.65), B(0.44, 0.16, 0.06, 0.66, 0.86, -2.65));
    tail.push(B(0.3, 0.5, 0.06, -0.86, 1.2, 2.63), B(0.3, 0.5, 0.06, 0.86, 1.2, 2.63));
  } else {                                                   // pickup
    paint.push(RB(1.88, 0.6, 4.9, 0, 0.66, 0));
    paint.push(RB(1.78, 0.62, 1.7, 0, 1.2, -0.7));
    paint.push(B(1.7, 0.42, 2.0, 0, 0.95, 1.35));            // bed walls
    trim.push(B(1.82, 0.36, 1.5, 0, 1.28, -0.7));
    trim.push(B(1.56, 0.06, 1.9, 0, 0.78, 1.35));            // bed floor
    for (const [x, z] of [[-0.86, -1.55], [0.86, -1.55], [-0.86, 1.6], [0.86, 1.6]]) {
      trim.push(wheel(x, z));
    }
    trim.push(B(1.92, 0.26, 0.3, 0, 0.52, -2.47), B(1.92, 0.26, 0.3, 0, 0.52, 2.47));
    head.push(B(0.44, 0.15, 0.06, -0.62, 0.84, -2.46), B(0.44, 0.15, 0.06, 0.62, 0.84, -2.46));
    tail.push(B(0.4, 0.16, 0.06, -0.62, 0.9, 2.46), B(0.4, 0.16, 0.06, 0.62, 0.9, 2.46));
  }

  // RoundedBoxGeometry ships non-indexed while Box/Cylinder are indexed, and mergeGeometries
  // refuses to mix the two — flatten everything to non-indexed before merging.
  const merge = (list) => {
    const flat = list.map((g) => (g.index ? g.toNonIndexed() : g));
    const g = BufferGeometryUtils.mergeGeometries(flat, false);
    for (const x of list) x.dispose();
    for (const x of flat) if (!list.includes(x)) x.dispose();
    return g;
  };
  return {paint: merge(paint), trim: merge(trim), head: merge(head), tail: merge(tail)};
}

/** Length used for follow distances and collision radius per silhouette. */
const CAR_LEN = {sedan: 4.6, hatch: 3.9, van: 5.1, pickup: 4.9};

/**
 * A drivable clone of a traffic silhouette: real meshes and *named wheel nodes* so `Vehicle` can
 * find and spin them. Built only at the moment of a carjack — one car, five draw calls.
 */
export function buildDrivable(kind, colorHex, kit) {
  const g = new THREE.Group();
  g.name = `drivable_${kind}`;
  const paintMat = new THREE.MeshPhysicalMaterial({
    color: colorHex, metalness: 0.5, roughness: 0.4, clearcoat: 0.7, clearcoatRoughness: 0.15,
  });
  const body = new THREE.Mesh(kit.geos[kind].paint, paintMat);
  const trim = new THREE.Mesh(kit.geos[kind].trim, kit.trimSolid);
  const head = new THREE.Mesh(kit.geos[kind].head, kit.headMat);
  const tail = new THREE.Mesh(kit.geos[kind].tail, kit.tailMat);
  for (const m of [body, trim, head, tail]) { m.castShadow = true; m.receiveShadow = true; }
  g.add(body, trim, head, tail);
  // The instanced geo has wheels baked into the trim; give the drivable real wheel nodes on top
  // (the baked ones are inside the visible cylinders, so nothing doubles visually).
  const wz = kind === 'sedan' ? 1.45 : kind === 'hatch' ? 1.22 : kind === 'van' ? 1.65 : 1.57;
  const wx = kind === 'van' ? 0.9 : 0.82;
  for (const [x, z, front] of [[-wx, -wz, 1], [wx, -wz, 1], [-wx, wz, 0], [wx, wz, 0]]) {
    const w = new THREE.Mesh(new THREE.CylinderGeometry(0.35, 0.35, 0.28, 12), kit.wheelMat);
    w.geometry.rotateZ(Math.PI / 2);
    w.name = front ? `wheel_f${x < 0 ? 'l' : 'r'}` : `wheel_r${x < 0 ? 'l' : 'r'}`;
    w.position.set(x, 0.35, z);
    w.castShadow = true;
    g.add(w);
  }
  return g;
}

/* ------------------------------------------------------------------------------------------------
 * Traffic: instanced rendering + lane-following brain.
 * ---------------------------------------------------------------------------------------------- */

export class Traffic {
  /**
   * @param {object} o {scene, roads, city, rng, moving=20, parked=38}
   */
  constructor({scene, roads, city, rng, moving = 20, parked = 38}) {
    this.roads = roads;
    this.city = city;
    this.rng = rng;
    this.cars = [];

    // Shared materials. Paint is white so instanceColor carries the actual colour.
    this.trimSolid = new THREE.MeshStandardMaterial({color: 0x15181d, roughness: 0.35, metalness: 0.55});
    this.wheelMat = new THREE.MeshStandardMaterial({color: 0x101114, roughness: 0.85, metalness: 0.2});
    this.headMat = new THREE.MeshStandardMaterial({
      color: 0xcfd6da, emissive: 0xfff1cc, emissiveIntensity: 0.0, roughness: 0.3});
    this.tailMat = new THREE.MeshStandardMaterial({
      color: 0x571014, emissive: 0xff2418, emissiveIntensity: 0.0, roughness: 0.3});
    city.nightMaterials.push({mat: this.headMat, base: 0, scale: 2.6});
    city.nightMaterials.push({mat: this.tailMat, base: 0, scale: 1.8});

    this.geos = {};
    this.meshes = {};
    const cap = moving + parked + 4;
    for (const kind of SILHOUETTES) {
      this.geos[kind] = carGeometry(kind);
      const paintMat = new THREE.MeshStandardMaterial({
        color: 0xffffff, roughness: 0.42, metalness: 0.5});
      const parts = {
        paint: new THREE.InstancedMesh(this.geos[kind].paint, paintMat, cap),
        trim: new THREE.InstancedMesh(this.geos[kind].trim, this.trimSolid, cap),
        head: new THREE.InstancedMesh(this.geos[kind].head, this.headMat, cap),
        tail: new THREE.InstancedMesh(this.geos[kind].tail, this.tailMat, cap),
      };
      for (const key of Object.keys(parts)) {
        const im = parts[key];
        im.count = 0;
        im.castShadow = key === 'paint';
        im.receiveShadow = true;
        im.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
        im.frustumCulled = false;
        scene.add(im);
      }
      this.meshes[kind] = parts;
    }

    // Parked cars first (static), then movers.
    const spots = city.parking.slice();
    for (let i = spots.length - 1; i > 0; i--) {
      const j = Math.floor(rng() * (i + 1));
      [spots[i], spots[j]] = [spots[j], spots[i]];
    }
    for (let i = 0; i < Math.min(parked, spots.length); i++) {
      const kind = SILHOUETTES[Math.floor(rng() * 4)];
      this.#addCar({
        kind, parked: true,
        x: spots[i].position.x, z: spots[i].position.z, yaw: spots[i].yaw, speed: 0,
      });
    }
    for (let i = 0; i < moving; i++) {
      const pose = roads.randomLanePose(rng, {minLength: 40});
      const kind = SILHOUETTES[Math.floor(rng() * 4)];
      this.#addCar({
        kind, parked: false,
        x: pose.position.x, z: pose.position.z, yaw: pose.yaw, speed: 0,
        from: pose.from, to: pose.to, d: pose.t * roads.segmentBetween(pose.from, pose.to).length,
        path: null, pathI: 0,
      });
    }
    this.#writeAll();
  }

  #addCar(car) {
    const slot = this.meshes[car.kind].paint.count;
    for (const key of ['paint', 'trim', 'head', 'tail']) this.meshes[car.kind][key].count = slot + 1;
    car.slot = slot;
    car.alive = true;
    car.color = PAINTS[Math.floor(this.rng() * PAINTS.length)];
    car.len = CAR_LEN[car.kind];
    car.stuck = 0;
    _c.setHex(car.color);
    this.meshes[car.kind].paint.setColorAt(slot, _c);
    this.meshes[car.kind].paint.instanceColor.needsUpdate = true;
    this.cars.push(car);
    return car;
  }

  #writeCar(car) {
    _e.set(0, car.yaw, 0);
    _q.setFromEuler(_e);
    _p.set(car.x, 0, car.z);
    _m.compose(_p, _q, _s);
    for (const key of ['paint', 'trim', 'head', 'tail']) {
      const im = this.meshes[car.kind][key];
      im.setMatrixAt(car.slot, car.alive ? _m : ZERO_M);
      im.instanceMatrix.needsUpdate = true;
    }
  }

  #writeAll() { for (const car of this.cars) this.#writeCar(car); }

  /** Remove a car from the instanced set (carjack takes it over as a real object). */
  hide(car) {
    car.alive = false;
    this.#writeCar(car);
  }

  /** Nearest interactable car to a point, within `r` metres. */
  carAt(pos, r = 3.2) {
    let best = null, bestD = r * r;
    for (const car of this.cars) {
      if (!car.alive) continue;
      const d = (car.x - pos.x) ** 2 + (car.z - pos.z) ** 2;
      if (d < bestD) { bestD = d; best = car; }
    }
    return best;
  }

  /**
   * @param {number} dt
   * @param {{x:number,z:number}|null} playerPos  the player's car/foot position, for yielding
   * @param {'x'|'z'} greenAxis
   */
  update(dt, playerPos, greenAxis) {
    const roads = this.roads;
    for (const car of this.cars) {
      if (!car.alive || car.parked) continue;

      const seg = roads.segmentBetween(car.from, car.to);
      if (!seg) { car.alive = false; this.#writeCar(car); continue; }
      const segLen = seg.length;
      const speedLimit = seg.speed ?? 14;

      // --- decide target speed ---
      let want = speedLimit * 0.85;
      const distToEnd = segLen - car.d;

      // Red light: stop before the intersection if this segment's axis is not green.
      const toNode = roads.node(car.to);
      const lightControlled = toNode.width >= ROAD_CLASS.avenue.width;
      const myAxis = seg.axis;
      if (lightControlled && myAxis !== greenAxis && distToEnd < toNode.width * 0.5 + 6) {
        want = 0;
      } else if (distToEnd < 14) {
        want = Math.min(want, 7);              // slow into the turn
      }

      // Car-following: brake for the car ahead on my segment/direction.
      for (const other of this.cars) {
        if (other === car || !other.alive) continue;
        const dx = other.x - car.x, dz = other.z - car.z;
        const d2 = dx * dx + dz * dz;
        if (d2 > 18 * 18) continue;
        // Ahead means along my heading.
        const fx = -Math.sin(car.yaw), fz = -Math.cos(car.yaw);
        const along = dx * fx + dz * fz;
        const lateral = Math.abs(dx * fz - dz * fx);
        if (along > 0 && along < (car.len + other.len) * 0.5 + 6 && lateral < 2.2) {
          const gap = along - (car.len + other.len) * 0.5;
          want = gap < 1.5 ? 0 : Math.min(want, (other.speed ?? 0) + gap * 0.8);
        }
      }
      // Yield to the player the same way.
      if (playerPos) {
        const dx = playerPos.x - car.x, dz = playerPos.z - car.z;
        if (dx * dx + dz * dz < 15 * 15) {
          const fx = -Math.sin(car.yaw), fz = -Math.cos(car.yaw);
          const along = dx * fx + dz * fz;
          const lateral = Math.abs(dx * fz - dz * fx);
          if (along > 0 && along < 10 && lateral < 2.4) want = Math.min(want, Math.max(0, (along - 4) * 1.5));
        }
      }

      // --- integrate ---
      car.speed += (want - car.speed) * Math.min(1, (want > car.speed ? 1.6 : 5.5) * dt);
      if (car.speed < 0.05 && want === 0) car.speed = 0;
      car.stuck = car.speed < 0.3 && want > 0 ? car.stuck + dt : 0;
      car.d += car.speed * dt;

      // --- segment end: pick the next exit, honouring the corner points ---
      if (car.d >= segLen - CORNER * 0.5 && !car.turning) {
        const exits = roads.exitsFrom(car.to, car.from);
        car.next = exits[Math.floor(this.rng() * exits.length)] ?? car.from;
        car.turning = true;
      }
      if (car.d >= segLen) {
        const over = car.d - segLen;
        car.from = car.to;
        car.to = car.next ?? roads.exitsFrom(car.to, car.from)[0];
        car.d = over;
        car.turning = false;
      }

      roads.lanePointAt(car.from, car.to, Math.max(0.1, car.d), _p);
      const targetYaw = roads.laneYaw(car.from, car.to);
      // Blend yaw through corners rather than snapping at the node.
      let dy = targetYaw - car.yaw;
      while (dy > Math.PI) dy -= Math.PI * 2;
      while (dy < -Math.PI) dy += Math.PI * 2;
      car.yaw += dy * Math.min(1, 6 * dt);
      car.x = _p.x;
      car.z = _p.z;
      this.#writeCar(car);
    }
  }

  dispose() {
    for (const kind of SILHOUETTES) {
      for (const key of Object.keys(this.meshes[kind])) {
        const im = this.meshes[kind][key];
        im.removeFromParent();
        im.dispose();
      }
      for (const g of Object.values(this.geos[kind])) g.dispose();
    }
  }
}
