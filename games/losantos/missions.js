/**
 * Missions: a rotating job board — deliveries, checkpoint sprints, and repo jobs.
 *
 * One structure serves all three: a mission is a list of world-space objectives consumed in order
 * with an optional timer. The mission system owns nothing visual beyond a marker ring mesh; the
 * HUD reads `mission.current` to draw text, and main.js feeds `update()` the player position.
 * Every objective placement comes off the road graph, so a target is always reachable by car.
 */
import { THREE } from '../engine/index.js';

const _v = new THREE.Vector3();

const DELIVERY_LINES = [
  'Package for the docks crew. No questions.',
  'Meridian Trust wants this envelope across town. Yesterday.',
  'A very heavy briefcase. Do not brake hard.',
];
const SPRINT_LINES = [
  'Street race — hit every checkpoint before the clock dies.',
  'Prove the Ferrari is not just parked outside for show.',
];
const REPO_LINES = [
  'A customer stopped paying. Repossess the car and bring it home.',
  'That parked car? Legally it belongs to us now. Go get it.',
];

export class MissionSystem {
  constructor({scene, roads, city, rng}) {
    this.roads = roads;
    this.city = city;
    this.rng = rng;
    this.scene = scene;
    this.current = null;
    this.completed = 0;
    this.money = 0;
    this.nextKind = 0;
    this.listeners = [];

    // One reusable marker: a glowing ring + a tall light pillar, moved between objectives.
    const ring = new THREE.Mesh(
      new THREE.TorusGeometry(3.4, 0.22, 10, 40),
      new THREE.MeshStandardMaterial({
        color: 0x111111, emissive: 0xffd166, emissiveIntensity: 2.2, transparent: true, opacity: 0.95,
      }));
    ring.rotation.x = Math.PI / 2;
    const pillar = new THREE.Mesh(
      new THREE.CylinderGeometry(0.5, 1.6, 46, 12, 1, true),
      new THREE.MeshBasicMaterial({
        color: 0xffd166, transparent: true, opacity: 0.16, side: THREE.DoubleSide,
        depthWrite: false,
      }));
    pillar.position.y = 23;
    this.marker = new THREE.Group();
    this.marker.add(ring, pillar);
    this.marker.visible = false;
    scene.add(this.marker);
    this.ring = ring;
  }

  onEvent(fn) { this.listeners.push(fn); }
  #emit(type, data) { for (const fn of this.listeners) fn(type, data); }

  /** A road point far enough from `from` to be worth driving to. */
  #farLanePoint(from, min = 150, max = 420) {
    for (let i = 0; i < 30; i++) {
      const pose = this.roads.randomLanePose(this.rng, {minLength: 40});
      const d = Math.hypot(pose.position.x - from.x, pose.position.z - from.z);
      if (d > min && d < max) return pose;
    }
    return this.roads.randomLanePose(this.rng, {minLength: 40});
  }

  /** Start the next job in the rotation. */
  start(playerPos) {
    if (this.current) return null;
    const kind = ['delivery', 'sprint', 'repo'][this.nextKind % 3];
    this.nextKind++;

    if (kind === 'delivery') {
      const target = this.#farLanePoint(playerPos, 180, 460);
      this.current = {
        kind, title: 'DELIVERY',
        line: DELIVERY_LINES[Math.floor(this.rng() * DELIVERY_LINES.length)],
        objectives: [{x: target.position.x, z: target.position.z, r: 6, label: 'Drop-off'}],
        i: 0, timer: null, reward: 350,
      };
    } else if (kind === 'sprint') {
      const objectives = [];
      let at = playerPos;
      for (let i = 0; i < 4; i++) {
        const p = this.#farLanePoint(at, 110, 240);
        objectives.push({x: p.position.x, z: p.position.z, r: 7, label: `Checkpoint ${i + 1}/4`});
        at = p.position;
      }
      this.current = {
        kind, title: 'STREET SPRINT',
        line: SPRINT_LINES[Math.floor(this.rng() * SPRINT_LINES.length)],
        objectives, i: 0, timer: 95, reward: 600,
      };
    } else {
      // Repo: a specific parked car, then a drop-off.
      const spot = this.city.parking[Math.floor(this.rng() * this.city.parking.length)];
      const home = this.#farLanePoint(spot.position, 150, 380);
      this.current = {
        kind, title: 'REPO JOB',
        line: REPO_LINES[Math.floor(this.rng() * REPO_LINES.length)],
        objectives: [
          {x: spot.position.x, z: spot.position.z, r: 5, label: 'The car', needCar: true},
          {x: home.position.x, z: home.position.z, r: 6, label: 'Return it', inCar: true},
        ],
        i: 0, timer: null, reward: 500,
      };
    }
    this.#placeMarker();
    this.#emit('start', this.current);
    return this.current;
  }

  #placeMarker() {
    const o = this.current?.objectives[this.current.i];
    if (!o) { this.marker.visible = false; return; }
    this.marker.position.set(o.x, 0.3, o.z);
    this.marker.visible = true;
  }

  get objective() { return this.current?.objectives[this.current.i] ?? null; }

  fail(reason) {
    if (!this.current) return;
    const m = this.current;
    this.current = null;
    this.marker.visible = false;
    this.#emit('fail', {mission: m, reason});
  }

  /**
   * @param {number} dt
   * @param {THREE.Vector3} playerPos
   * @param {boolean} driving  whether the player is currently in a car
   */
  update(dt, playerPos, driving) {
    // Idle marker pulse even without a mission? No — the ring only exists during one.
    if (!this.current) return;
    const m = this.current;

    this.ring.rotation.z += dt * 0.8;
    const pulse = 1 + Math.sin(performance.now() * 0.004) * 0.08;
    this.ring.scale.setScalar(pulse);

    if (m.timer !== null) {
      m.timer -= dt;
      if (m.timer <= 0) { this.fail('OUT OF TIME'); return; }
    }

    const o = m.objectives[m.i];
    const d = Math.hypot(playerPos.x - o.x, playerPos.z - o.z);
    if (d > o.r) return;
    if (o.inCar && !driving) return;          // must arrive *in* the repo car
    if (o.needCar && driving) return;         // must step out to take the repo car

    m.i++;
    if (m.i >= m.objectives.length) {
      this.money += m.reward;
      this.completed++;
      const done = m;
      this.current = null;
      this.marker.visible = false;
      this.#emit('complete', done);
    } else {
      this.#placeMarker();
      this.#emit('objective', m);
    }
  }

  dispose() {
    this.marker.removeFromParent();
  }
}
