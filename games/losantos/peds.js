/**
 * Pedestrians: xbot clones on sidewalk loops, tinted per instance, with a panic response.
 *
 * The clips in xbot.glb are lowercase — `idle`, `walk`, `run` — and a wrong name fails silently,
 * so the names are written once here and nowhere else. Peds walk the inset perimeter of their home
 * block; panic (gunfire-free game, so: a car too close and too fast) sends them sprinting away
 * from the threat for a few seconds. A car contact knocks them down, which is a crime.
 */
import { THREE } from '../engine/index.js';
import { CURB, SIDEWALK_W } from './city.js';

const _v = new THREE.Vector3();

const TINTS = [0xc86a4a, 0x4a7ac8, 0x67b06a, 0xc8b04a, 0x9a6ac8, 0xc84a7a, 0x5ab0b0, 0x8a8a8a];

export class Ped {
  constructor({model, mixer, clips, block, rng, index}) {
    this.model = model;
    this.mixer = mixer;
    this.rng = rng;
    this.alive = true;
    this.down = false;
    this.radius = 0.35;
    this.height = 1.7;
    this.position = model.position;
    this.state = 'walk';
    this.panicT = 0;
    this.pauseT = 0;
    this.speed = 0;

    // Path: the sidewalk band mid-line of the home block.
    const inset = SIDEWALK_W * 0.5;
    this.corners = [
      new THREE.Vector3(block.minX + inset, CURB, block.minZ + inset),
      new THREE.Vector3(block.maxX - inset, CURB, block.minZ + inset),
      new THREE.Vector3(block.maxX - inset, CURB, block.maxZ - inset),
      new THREE.Vector3(block.minX + inset, CURB, block.maxZ - inset),
    ];
    this.corner = index % 4;
    this.dir = rng() < 0.5 ? 1 : -1;
    const start = this.corners[this.corner].clone();
    start.x += (rng() - 0.5) * 2;
    start.z += (rng() - 0.5) * 2;
    model.position.copy(start);

    this.actions = {};
    for (const name of ['idle', 'walk', 'run']) {
      const clip = clips[name];
      if (clip) {
        this.actions[name] = mixer.clipAction(clip);
        this.actions[name].play();
        this.actions[name].setEffectiveWeight(name === 'walk' ? 1 : 0);
      }
    }
    this.walkSpeed = 1.25 + rng() * 0.5;
  }

  #setAnim(name, dt) {
    for (const key of Object.keys(this.actions)) {
      const a = this.actions[key];
      const target = key === name ? 1 : 0;
      a.setEffectiveWeight(a.getEffectiveWeight() + (target - a.getEffectiveWeight()) *
        Math.min(1, 9 * dt));
    }
  }

  panic(from) {
    if (!this.alive) return;
    this.state = 'panic';
    this.panicT = 3.5 + this.rng() * 2;
    _v.set(this.position.x - from.x, 0, this.position.z - from.z);
    this.fleeYaw = Math.atan2(-_v.x, -_v.z) + Math.PI + (this.rng() - 0.5) * 0.8;
  }

  /** Hit by a car. Returns true the first time, so the caller can count the crime once. */
  knockDown() {
    if (!this.alive) return false;
    this.alive = false;
    this.down = true;
    this.downT = 0;
    return true;
  }

  update(dt) {
    this.mixer.update(dt);

    if (this.down) {
      // Fall: rotate to the ground over half a second, then stop animating.
      this.downT += dt;
      const k = Math.min(1, this.downT / 0.45);
      this.model.rotation.x = -Math.PI / 2 * k;
      this.model.position.y = CURB + 0.12 * (1 - k);
      for (const key of Object.keys(this.actions)) this.actions[key].setEffectiveWeight(0);
      return;
    }

    if (this.state === 'panic') {
      this.panicT -= dt;
      if (this.panicT <= 0) { this.state = 'walk'; }
      const speed = 4.6;
      this.model.position.x += -Math.sin(this.fleeYaw) * speed * dt;
      this.model.position.z += -Math.cos(this.fleeYaw) * speed * dt;
      this.model.rotation.y = this.fleeYaw;
      this.#setAnim('run', dt);
      this.speed = speed;
      return;
    }

    if (this.pauseT > 0) {
      this.pauseT -= dt;
      this.#setAnim('idle', dt);
      this.speed = 0;
      return;
    }

    const target = this.corners[this.corner];
    _v.set(target.x - this.position.x, 0, target.z - this.position.z);
    const dist = _v.length();
    if (dist < 0.6) {
      this.corner = (this.corner + this.dir + 4) % 4;
      if (this.rng() < 0.25) this.pauseT = 1 + this.rng() * 3;
      return;
    }
    const yaw = Math.atan2(-_v.x, -_v.z);
    let dy = yaw - this.model.rotation.y;
    while (dy > Math.PI) dy -= Math.PI * 2;
    while (dy < -Math.PI) dy += Math.PI * 2;
    this.model.rotation.y += dy * Math.min(1, 8 * dt);
    this.model.position.x += -Math.sin(this.model.rotation.y) * this.walkSpeed * dt;
    this.model.position.z += -Math.cos(this.model.rotation.y) * this.walkSpeed * dt;
    this.speed = this.walkSpeed;
    this.#setAnim('walk', dt);
  }
}

/**
 * @returns {Promise<Ped[]>}
 */
export async function spawnPeds({assets, scene, city, rng, count = 12}) {
  const clones = await assets.gltfClones('/assets/gta5_city/assets/xbot.glb', count);
  const blocks = city.blocks.filter((b) => b.kind === 'build' || b.kind === 'plaza');
  const peds = [];
  for (let i = 0; i < count; i++) {
    const g = clones[i];
    const model = g.scene;
    model.scale.setScalar(0.95 + rng() * 0.12);
    // xbot ships untextured grey; tint each instance so a crowd is not eight identical mannequins.
    const tint = TINTS[i % TINTS.length];
    model.traverse((o) => {
      if (!o.isMesh) return;
      const m = (Array.isArray(o.material) ? o.material[0] : o.material)?.clone();
      if (m) {
        m.color.setHex(tint);
        m.color.offsetHSL((rng() - 0.5) * 0.06, 0, (rng() - 0.5) * 0.15);
        o.material = m;
      }
      o.castShadow = true;
    });
    scene.add(model);
    const block = blocks[Math.floor(rng() * blocks.length)];
    peds.push(new Ped({
      model, mixer: new THREE.AnimationMixer(model), clips: g.clips, block, rng, index: i,
    }));
  }
  return peds;
}
