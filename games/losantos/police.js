/**
 * Police: the wanted system and the pursuit cars.
 *
 * Cops are kinematic like traffic — the full vehicle sim runs only under the player — but they
 * route with Dijkstra over the road graph and re-plan every couple of seconds, so they arrive by
 * road like something hunting you rather than beelining through buildings. Inside 45 m they drop
 * the graph and steer straight at the player (jumping the kerb is extremely in-genre), and a
 * contact rams the player's car. Heat decays only while no cop can see you, which is what makes
 * "lose the cops" a game verb instead of a timer.
 */
import { THREE } from '../engine/index.js';

const _v = new THREE.Vector3();

const CRIME_HEAT = {ped: 1.2, car: 0.28, cop: 0.9, copcar: 0.6};
const MAX_STARS = 5;

export class PoliceSystem {
  constructor({scene, roads, city, kit, rng}) {
    this.scene = scene;
    this.roads = roads;
    this.city = city;
    this.kit = kit;              // the Traffic instance: shares car geometries + trim materials
    this.rng = rng;
    this.heat = 0;
    this.cops = [];
    this.escapeT = 0;
    this.flashT = 0;
    this.lastCrimeT = 0;
    this.t = 0;
    this.nearestDist = Infinity;

    this.lightRed = new THREE.MeshStandardMaterial({
      color: 0x30060a, emissive: 0xff2030, emissiveIntensity: 0});
    this.lightBlue = new THREE.MeshStandardMaterial({
      color: 0x060a30, emissive: 0x2040ff, emissiveIntensity: 0});
    this.paint = new THREE.MeshStandardMaterial({color: 0xeceff1, roughness: 0.35, metalness: 0.5});
    this.black = new THREE.MeshStandardMaterial({color: 0x14161a, roughness: 0.4, metalness: 0.5});
  }

  get stars() { return Math.min(MAX_STARS, Math.floor(this.heat)); }

  /** @param {'ped'|'car'|'cop'|'copcar'} kind */
  reportCrime(kind) {
    this.heat = Math.min(MAX_STARS + 0.9, this.heat + (CRIME_HEAT[kind] ?? 0.3));
    this.lastCrimeT = this.t;
    this.escapeT = 0;
  }

  #buildCopCar() {
    const g = new THREE.Group();
    g.name = 'police_car';
    const geos = this.kit.geos.sedan;
    const body = new THREE.Mesh(geos.paint, this.paint);
    const trim = new THREE.Mesh(geos.trim, this.kit.trimSolid);
    const head = new THREE.Mesh(geos.head, this.kit.headMat);
    const tail = new THREE.Mesh(geos.tail, this.kit.tailMat);
    // Black hood + doors band, and the lightbar.
    const hood = new THREE.Mesh(new THREE.BoxGeometry(1.7, 0.1, 1.3), this.black);
    hood.position.set(0, 0.94, -1.55);
    const doors = new THREE.Mesh(new THREE.BoxGeometry(1.86, 0.34, 1.4), this.black);
    doors.position.set(0, 0.62, 0.1);
    const barL = new THREE.Mesh(new THREE.BoxGeometry(0.42, 0.13, 0.3), this.lightRed);
    barL.position.set(-0.28, 1.46, 0.1);
    const barR = new THREE.Mesh(new THREE.BoxGeometry(0.42, 0.13, 0.3), this.lightBlue);
    barR.position.set(0.28, 1.46, 0.1);
    g.add(body, trim, head, tail, hood, doors, barL, barR);
    g.traverse((o) => { o.castShadow = true; o.receiveShadow = true; });
    return g;
  }

  #spawnCop(playerPos) {
    // Spawn on a road node 140–260 m out, then route in.
    const candidates = this.roads.nodes.filter((n) => {
      const d = Math.hypot(n.x - playerPos.x, n.z - playerPos.z);
      return d > 140 && d < 280;
    });
    if (!candidates.length) return;
    const node = candidates[Math.floor(this.rng() * candidates.length)];
    const group = this.#buildCopCar();
    group.position.set(node.x, 0, node.z);
    this.scene.add(group);
    const cop = {
      group, x: node.x, z: node.z, yaw: 0, speed: 0,
      at: node.id, path: null, pathI: 0, replanT: 0, ramT: 0, mode: 'route',
    };
    this.cops.push(cop);
    this.#plan(cop, playerPos);
  }

  #plan(cop, playerPos) {
    const goal = this.roads.nearestNode(playerPos.x, playerPos.z);
    const from = this.roads.nearestNode(cop.x, cop.z);
    const route = this.roads.route(from.id, goal.id);
    cop.path = route && route.length > 1 ? this.roads.pathPoints(route) : null;
    cop.pathI = 0;
    cop.replanT = 2.2 + this.rng() * 0.8;
  }

  /**
   * @param {number} dt
   * @param {{position:THREE.Vector3, speedKmh:number, vehicle:object|null}} player
   * @param {(impact:number)=>void} onRam  called when a cop rams the player's car
   */
  update(dt, player, onRam) {
    this.t += dt;
    const playerPos = player.position;

    // --- population control ---
    const wantCops = this.stars === 0 ? 0 : Math.min(6, this.stars + 1);
    if (this.cops.length < wantCops && this.t % 1 < dt * 2) this.#spawnCop(playerPos);
    while (this.cops.length > wantCops) {
      const cop = this.cops.pop();
      cop.group.removeFromParent();
    }

    // --- heat decay: only while unobserved ---
    this.nearestDist = Infinity;
    for (const cop of this.cops) {
      const d = Math.hypot(cop.x - playerPos.x, cop.z - playerPos.z);
      if (d < this.nearestDist) this.nearestDist = d;
    }
    if (this.heat > 0) {
      const unobserved = this.nearestDist > 170 && this.t - this.lastCrimeT > 6;
      if (unobserved || this.cops.length === 0) {
        this.escapeT += dt;
        if (this.escapeT > 4) this.heat = Math.max(0, this.heat - dt * 0.22);
      } else {
        this.escapeT = 0;
      }
      if (this.heat === 0) this.escapeT = 0;
    }

    // --- lightbar flash ---
    this.flashT += dt;
    const phase = (this.flashT * 3.4) % 1 < 0.5;
    this.lightRed.emissiveIntensity = phase ? 3.2 : 0.1;
    this.lightBlue.emissiveIntensity = phase ? 0.1 : 3.2;

    // --- drive each cop ---
    for (const cop of this.cops) {
      const dx = playerPos.x - cop.x, dz = playerPos.z - cop.z;
      const dist = Math.hypot(dx, dz);
      cop.replanT -= dt;
      cop.ramT -= dt;

      let targetX, targetZ, want;
      if (dist < 45) {
        cop.mode = 'direct';
        targetX = playerPos.x;
        targetZ = playerPos.z;
        // Match speed near the target so contact is a ram, not an orbit.
        want = dist < 6 ? Math.max(9, player.speedKmh / 3.6 + 2) : 26;
      } else {
        cop.mode = 'route';
        if (!cop.path || cop.pathI >= cop.path.length || cop.replanT <= 0) this.#plan(cop, playerPos);
        const pt = cop.path?.[cop.pathI];
        if (!pt) { targetX = playerPos.x; targetZ = playerPos.z; want = 22; }
        else {
          targetX = pt.x; targetZ = pt.z;
          const dNode = Math.hypot(pt.x - cop.x, pt.z - cop.z);
          if (dNode < 5) cop.pathI++;
          want = 23;
        }
      }

      const targetYaw = Math.atan2(-(targetX - cop.x), -(targetZ - cop.z));
      let dy = targetYaw - cop.yaw;
      while (dy > Math.PI) dy -= Math.PI * 2;
      while (dy < -Math.PI) dy += Math.PI * 2;
      // Slow for sharp turns so the pursuit reads as driving, not gliding.
      if (Math.abs(dy) > 0.9) want = Math.min(want, 8);
      cop.yaw += THREE.MathUtils.clamp(dy, -2.6 * dt, 2.6 * dt);
      cop.speed += (want - cop.speed) * Math.min(1, 2.2 * dt);
      cop.x += -Math.sin(cop.yaw) * cop.speed * dt;
      cop.z += -Math.cos(cop.yaw) * cop.speed * dt;

      // Push out of buildings (cheap circle-vs-box against the nearby set).
      const near = this.city.boxesNear(cop.x, cop.z, 6, this.#nearScratch);
      for (const b of near) {
        const cx = THREE.MathUtils.clamp(cop.x, b.min.x, b.max.x);
        const cz = THREE.MathUtils.clamp(cop.z, b.min.z, b.max.z);
        const ddx = cop.x - cx, ddz = cop.z - cz;
        const d2 = ddx * ddx + ddz * ddz;
        if (d2 < 1.9 * 1.9) {
          const d = Math.sqrt(d2) || 0.001;
          cop.x = cx + (ddx / d) * 1.9;
          cop.z = cz + (ddz / d) * 1.9;
          cop.speed *= 0.6;
        }
      }

      cop.group.position.set(cop.x, 0, cop.z);
      cop.group.rotation.y = cop.yaw;

      // Ram.
      if (dist < 3.4 && cop.ramT <= 0) {
        cop.ramT = 1.4;
        const impact = Math.max(4, cop.speed * 0.6);
        onRam?.(impact, cop);
        cop.speed *= 0.3;
      }
    }
  }

  #nearScratch = [];

  /** Blips for the minimap. */
  copPositions() { return this.cops.map((c) => ({x: c.x, z: c.z})); }

  clearWanted() {
    this.heat = 0;
    for (const cop of this.cops) cop.group.removeFromParent();
    this.cops.length = 0;
  }

  dispose() { this.clearWanted(); }
}
