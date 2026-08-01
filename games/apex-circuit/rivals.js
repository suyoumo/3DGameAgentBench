/**
 * Rivals: seven kinematic racers on precomputed speed profiles.
 *
 * Same layering rule as the city: the full vehicle sim runs only under the player. A rival is an
 * arc-length position, a speed, and a lateral offset — its speed chases a per-sample profile
 * computed the way a real racing brain works: corner speed from lateral grip, then a backward
 * pass so braking starts early enough. Personalities differ by top speed, grip, braking, and the
 * lateral line they prefer, so the field spreads naturally without scripting.
 */
import { THREE } from '../engine/index.js';
import { SAMPLES } from './track.js';

const _v = new THREE.Vector3();
const _t = new THREE.Vector3();

export const RIVAL_SPECS = [
  {name: 'VETTORI',  color: 0xc8241c, top: 61, grip: 23.5, brake: 15, line: -1.4},
  {name: 'OKONKWO',  color: 0x2c62b8, top: 60, grip: 23.0, brake: 14, line: 1.2},
  {name: 'SAWYER',   color: 0xd8b02a, top: 59, grip: 22.5, brake: 14, line: -0.6},
  {name: 'ITO',      color: 0x3a9a58, top: 58.5, grip: 22.8, brake: 13, line: 1.8},
  {name: 'MARQUEZ',  color: 0xd05a94, top: 58, grip: 22.0, brake: 13, line: 0.2},
  {name: 'KOWALSKI', color: 0x8a58c8, top: 57, grip: 21.5, brake: 12, line: -2.0},
  {name: 'DUBOIS',   color: 0xd87830, top: 56, grip: 21.0, brake: 12, line: 0.8},
];

function racerModel(colorHex) {
  const g = new THREE.Group();
  // Standard material, darkened: physical clearcoat on a flat-topped box under a high sun reads
  // as washed-out pastel. Duller paint + lower metalness keeps the liveries saturated.
  const c = new THREE.Color(colorHex).multiplyScalar(0.8);
  const paint = new THREE.MeshStandardMaterial({color: c, metalness: 0.35, roughness: 0.48});
  const dark = new THREE.MeshStandardMaterial({color: 0x15181d, roughness: 0.4, metalness: 0.5});

  const body = new THREE.Mesh(new THREE.BoxGeometry(1.9, 0.5, 4.4), paint);
  body.position.y = 0.5;
  const nose = new THREE.Mesh(new THREE.BoxGeometry(1.5, 0.34, 1.2), paint);
  nose.position.set(0, 0.42, -2.6);
  const cabin = new THREE.Mesh(new THREE.BoxGeometry(1.4, 0.44, 1.7), dark);
  cabin.position.set(0, 0.95, 0.2);
  const wing = new THREE.Mesh(new THREE.BoxGeometry(1.9, 0.08, 0.5), dark);
  wing.position.set(0, 1.06, 2.1);
  for (const [sx] of [[-0.9], [0.9]]) {
    const strut = new THREE.Mesh(new THREE.BoxGeometry(0.08, 0.32, 0.3), dark);
    strut.position.set(sx, 0.88, 2.1);
    g.add(strut);
  }
  g.add(body, nose, cabin, wing);
  for (const [x, z] of [[-0.88, -1.4], [0.88, -1.4], [-0.88, 1.42], [0.88, 1.42]]) {
    const w = new THREE.Mesh(new THREE.CylinderGeometry(0.36, 0.36, 0.3, 10), dark);
    w.geometry.rotateZ(Math.PI / 2);
    w.position.set(x, 0.36, z);
    g.add(w);
  }
  g.traverse((o) => { o.castShadow = true; o.receiveShadow = true; });
  return g;
}

export class RivalField {
  constructor({scene, track, laps}) {
    this.track = track;
    this.laps = laps;
    this.rivals = [];

    for (let i = 0; i < RIVAL_SPECS.length; i++) {
      const spec = RIVAL_SPECS[i];
      // Speed profile: corner ceiling from grip, then a backward pass so braking starts in time.
      const vMax = new Float32Array(SAMPLES);
      for (let k = 0; k < SAMPLES; k++) {
        const c = Math.max(0.0018, track.curvature[k]);
        vMax[k] = Math.min(spec.top, Math.sqrt(spec.grip / c) * 0.92);
      }
      const profile = Float32Array.from(vMax);
      // Two backward sweeps over the ring so the wrap point converges.
      for (let sweep = 0; sweep < 2; sweep++) {
        for (let k = SAMPLES * 2 - 1; k >= 0; k--) {
          const idx = k % SAMPLES;
          const next = (k + 1) % SAMPLES;
          const ds = Math.max(0.5,
            (track.arc[idx + 1] ?? track.length) - track.arc[idx]);
          const allowed = Math.sqrt(profile[next] ** 2 + 2 * spec.brake * ds);
          if (allowed < profile[idx]) profile[idx] = allowed;
        }
      }
      this.rivals.push({
        spec, profile,
        model: racerModel(spec.color),
        s: 0, v: 0, lateral: spec.line, lap: 1,
        totalArc: 0, finished: false, finishTime: null,
        wobbleT: i * 1.7,
      });
      scene.add(this.rivals[i].model);
    }
  }

  /** Park everyone on the grid. Slot 0 is pole; the player takes the last slot. */
  gridPose(slot) {
    const {track} = this;
    const s = track.startArc - 8 - slot * 7;
    track.pointAtArc(s, _v);
    track.tangentAtArc(s, _t);
    const side = (slot % 2 ? 1 : -1) * 2.4;
    return {
      x: _v.x + _t.z * side, z: _v.z - _t.x * side,
      yaw: Math.atan2(-_t.x, -_t.z), s,
    };
  }

  placeOnGrid() {
    for (let i = 0; i < this.rivals.length; i++) {
      const r = this.rivals[i];
      const pose = this.gridPose(i);
      r.s = pose.s;
      r.v = 0;
      r.model.position.set(pose.x, 0, pose.z);
      r.model.rotation.y = pose.yaw;
    }
  }

  /**
   * @param {number} dt
   * @param {boolean} racing   false during the countdown
   * @param {{s:number, lap:number}} player  for gentle rubber-banding
   * @param {number} raceTime
   */
  update(dt, racing, player, raceTime) {
    const {track} = this;
    const L = track.length;

    for (let i = 0; i < this.rivals.length; i++) {
      const r = this.rivals[i];
      if (!racing) continue;

      const idx = Math.floor(((r.s % L) + L) % L / L * SAMPLES) % SAMPLES;
      let target = r.profile[idx];

      // Rubber band, gently: the pack stays a race rather than a procession.
      if (!r.finished && player) {
        const gap = (r.lap * L + ((r.s % L) + L) % L) - (player.lap * L + player.s);
        if (gap > 90) target *= 0.955;
        else if (gap < -120) target *= 1.05;
      }

      // Traffic: slow for a rival just ahead on a similar line.
      for (const o of this.rivals) {
        if (o === r) continue;
        let gap = ((o.s - r.s) % L + L) % L;
        if (gap > 0.5 && gap < 7 && Math.abs(o.lateral - r.lateral) < 1.6) {
          target = Math.min(target, o.v * 0.94);
          r.lateral += (r.lateral < o.lateral ? -1 : 1) * dt * 2.2;
        }
      }

      const accel = target > r.v ? 9.5 : 18;
      r.v += THREE.MathUtils.clamp(target - r.v, -accel * dt, accel * dt);
      const prevS = r.s;
      r.s += r.v * dt;

      // Lap the start line.
      if (((prevS % L) + L) % L > L - 30 && ((r.s % L) + L) % L < 30) {
        r.lap++;
        if (r.lap > this.laps && !r.finished) {
          r.finished = true;
          r.finishTime = raceTime;
        }
      }

      // Line: personality offset plus a slow weave, clamped to the asphalt.
      r.wobbleT += dt;
      const want = THREE.MathUtils.clamp(
        r.spec.line + Math.sin(r.wobbleT * 0.5) * 0.7, -4.2, 4.2);
      r.lateral += (want - r.lateral) * Math.min(1, 1.6 * dt);

      track.pointAtArc(r.s, _v);
      track.tangentAtArc(r.s, _t);
      const yaw = Math.atan2(-_t.x, -_t.z);
      r.model.position.set(_v.x + _t.z * r.lateral, 0, _v.z - _t.x * r.lateral);
      // A touch of drift angle in corners sells the motion.
      const c = track.curvature[idx];
      const turn = Math.sign(crossSign(track, idx)) * Math.min(0.2, c * r.v * 0.9);
      r.model.rotation.y = yaw + turn;
      r.totalArc = r.lap * L + ((r.s % L) + L) % L;
    }
  }

  dispose() {
    for (const r of this.rivals) r.model.removeFromParent();
  }
}

/** Which way sample i turns: sign of the 2D cross of successive tangents. */
function crossSign(track, i) {
  const a = track.tangents[i];
  const b = track.tangents[(i + 2) % SAMPLES];
  return a.x * b.z - a.z * b.x;
}
