/**
 * Collision and movement: static world, capsule characters, and an arcade car.
 *
 * The car is the reason this file exists in this shape. A rigid-body solver would be more correct
 * and much less fun: what a keyboard player wants is a tyre model that saturates, so the back steps
 * out under power and comes back when they lift. So forces are integrated per axle against a
 * peak-then-fall slip curve, with weight transfer moving grip fore and aft. Everything is tuned in
 * metres, seconds and radians, with -Z as forward.
 */
import { THREE, Octree, Capsule } from './boot.js';

const _v1 = new THREE.Vector3(); const _v2 = new THREE.Vector3(); const _v3 = new THREE.Vector3();
// raycast() owns these two. Sharing _v1 with it was a real bug: groundHeight passes _v1 as the
// origin, and raycast normalising the direction into _v1 silently replaced the origin with (0,-1,0).
const _rayDir = new THREE.Vector3(); const _rayOrigin = new THREE.Vector3();
const _ray = new THREE.Ray();
const _box = new THREE.Box3();
const _mat = new THREE.Matrix4();
const _q = new THREE.Quaternion();
const _down = new THREE.Vector3(0, -1, 0);
const _up = new THREE.Vector3(0, 1, 0);

// ------------------------------------------------------------------------------------------------
// World
// ------------------------------------------------------------------------------------------------

/**
 * Static world collision: an Octree over real geometry, plus a flat AABB list for boxy props.
 *
 * The split is a performance decision. A procedural city is 400 buildings that are exactly boxes;
 * baking a million triangles into an octree to collide with them costs seconds of load time and
 * megabytes, when four plane tests each would do. Detailed geometry (a ramp, a staircase, a
 * sculpted level) still goes through the octree.
 */
export class WorldCollider {
  constructor() {
    this.octree = new Octree();
    this.boxes = [];
    this.#hasOctree = false;
  }
  #hasOctree;
  #nextHandle = 1;

  /** Bake a subtree of triangles. Not cheap — call once, after the level is built. */
  addScene(root) {
    this.octree.fromGraphNode(root);
    this.#hasOctree = true;
    return this;
  }

  /** @returns {number} handle for `updateBox`/`removeBox`. */
  addBox(box3, userData = null) {
    const handle = this.#nextHandle++;
    this.boxes.push({handle, box: box3.clone(), userData});
    return handle;
  }
  updateBox(handle, box3) {
    const e = this.boxes.find((b) => b.handle === handle);
    if (e) e.box.copy(box3);
  }
  removeBox(handle) {
    const i = this.boxes.findIndex((b) => b.handle === handle);
    if (i >= 0) this.boxes.splice(i, 1);
  }

  /**
   * Deepest penetration of a capsule against the world.
   * @param {Capsule} capsule
   * @returns {{normal:THREE.Vector3, depth:number}|null}
   */
  capsuleIntersect(capsule) {
    let best = null;
    if (this.#hasOctree) {
      const hit = this.octree.capsuleIntersect(capsule);
      if (hit) best = {normal: hit.normal.clone(), depth: hit.depth};
    }
    for (const {box} of this.boxes) {
      const hit = this.#capsuleVsBox(capsule, box);
      if (hit && (!best || hit.depth > best.depth)) best = hit;
    }
    return best;
  }

  /**
   * Capsule-vs-AABB via the closest point on the capsule segment to the box. Resolving along the
   * axis of least penetration is what makes a character slide along a wall instead of stopping
   * dead or popping onto the roof.
   */
  #capsuleVsBox(capsule, box) {
    const r = capsule.radius;
    _box.copy(box).expandByScalar(r);
    // Closest point on the capsule segment to the box centre, in the segment's parameter space.
    box.getCenter(_v3);
    const seg = _v2.copy(capsule.end).sub(capsule.start);
    const len2 = seg.lengthSq();
    const t = len2 > 1e-8
      ? Math.max(0, Math.min(1, _v1.copy(_v3).sub(capsule.start).dot(seg) / len2))
      : 0;
    const p = _v1.copy(capsule.start).addScaledVector(seg, t);
    if (!_box.containsPoint(p)) return null;

    // Least-penetration axis out of the inflated box.
    const dxMin = p.x - _box.min.x, dxMax = _box.max.x - p.x;
    const dyMin = p.y - _box.min.y, dyMax = _box.max.y - p.y;
    const dzMin = p.z - _box.min.z, dzMax = _box.max.z - p.z;
    let depth = dxMin, nx = -1, ny = 0, nz = 0;
    if (dxMax < depth) { depth = dxMax; nx = 1; ny = 0; nz = 0; }
    if (dyMin < depth) { depth = dyMin; nx = 0; ny = -1; nz = 0; }
    if (dyMax < depth) { depth = dyMax; nx = 0; ny = 1; nz = 0; }
    if (dzMin < depth) { depth = dzMin; nx = 0; ny = 0; nz = -1; }
    if (dzMax < depth) { depth = dzMax; nx = 0; ny = 0; nz = 1; }
    if (depth <= 0) return null;
    return {normal: new THREE.Vector3(nx, ny, nz), depth};
  }

  /**
   * Nearest hit against octree and boxes.
   * @returns {{point:THREE.Vector3, normal:THREE.Vector3, distance:number, object:any}|null}
   */
  raycast(origin, direction, maxDistance = 1000) {
    let best = null;
    // Copied before the ray is built, because callers legitimately pass module scratch vectors in.
    _rayOrigin.copy(origin);
    _rayDir.copy(direction).normalize();
    _ray.set(_rayOrigin, _rayDir);
    if (this.#hasOctree) {
      const hit = this.octree.rayIntersect(_ray);
      if (hit && hit.distance <= maxDistance) {
        best = {
          // Octree.rayIntersect reports {distance, triangle, position} — the normal is ours to
          // derive. Backface culling is on inside it, so the face already points at the ray.
          point: hit.position.clone(),
          normal: hit.triangle.getNormal(new THREE.Vector3()),
          distance: hit.distance, object: null,
        };
      }
    }
    for (const {box, userData} of this.boxes) {
      const p = _ray.intersectBox(box, _v2);
      if (!p) continue;
      const d = _rayOrigin.distanceTo(p);
      if (d > maxDistance || (best && d >= best.distance)) continue;
      best = {point: p.clone(), normal: boxNormalAt(box, p), distance: d, object: userData};
    }
    return best;
  }

  /** Downward probe. Used by foot placement and all four car wheels. @returns {number|null} */
  groundHeight(x, z, fromY = 100, maxDrop = 200) {
    _v1.set(x, fromY, z);
    const hit = this.raycast(_v1, _down, maxDrop);
    return hit ? hit.point.y : null;
  }

  dispose() {
    this.boxes.length = 0;
    this.octree = new Octree();
    this.#hasOctree = false;
  }
}

/** Which face of the box a point sits on — whichever it is closest to. */
function boxNormalAt(box, p) {
  const d = [
    [Math.abs(p.x - box.min.x), -1, 0, 0], [Math.abs(p.x - box.max.x), 1, 0, 0],
    [Math.abs(p.y - box.min.y), 0, -1, 0], [Math.abs(p.y - box.max.y), 0, 1, 0],
    [Math.abs(p.z - box.min.z), 0, 0, -1], [Math.abs(p.z - box.max.z), 0, 0, 1],
  ].sort((a, b) => a[0] - b[0])[0];
  return new THREE.Vector3(d[1], d[2], d[3]);
}

// ------------------------------------------------------------------------------------------------
// Character
// ------------------------------------------------------------------------------------------------

/** Capsule character with gravity, step-up, slope limit, crouch and reduced air control. */
export class CharacterController {
  /**
   * @param {object} opts
   * @param {WorldCollider} opts.collider
   * @param {THREE.Vector3} [opts.position]
   * @param {number} [opts.radius=0.35]
   * @param {number} [opts.height=1.8]     total; eye height is height - 0.15
   * @param {number} [opts.walkSpeed=4.2]
   * @param {number} [opts.runSpeed=7.5]
   * @param {number} [opts.crouchSpeed=2.0]
   * @param {number} [opts.jumpSpeed=6.5]
   * @param {number} [opts.gravity=22]
   * @param {number} [opts.slopeLimit=0.7]  cos of the steepest walkable angle
   */
  constructor(opts) {
    this.collider = opts.collider;
    this.radius = opts.radius ?? 0.35;
    this.height = opts.height ?? 1.8;
    this.walkSpeed = opts.walkSpeed ?? 4.2;
    this.runSpeed = opts.runSpeed ?? 7.5;
    this.crouchSpeed = opts.crouchSpeed ?? 2.0;
    this.jumpSpeed = opts.jumpSpeed ?? 6.5;
    this.gravity = opts.gravity ?? 22;
    this.slopeLimit = opts.slopeLimit ?? 0.7;
    this.stepHeight = 0.4;

    this.position = (opts.position ?? new THREE.Vector3(0, 2, 0)).clone();
    this.velocity = new THREE.Vector3();
    this.crouching = false;
    this.#capsule = new Capsule(new THREE.Vector3(), new THREE.Vector3(), this.radius);
    this.#syncCapsule();
  }

  #capsule; #grounded = false; #coyote = 0; #jumpHeld = false;

  get grounded() { return this.#grounded; }
  get eyeHeight() { return this.#standHeight() - 0.15; }
  get speed() { return Math.hypot(this.velocity.x, this.velocity.z); }
  get capsule() { return this.#capsule; }

  #standHeight() { return this.crouching ? this.height * 0.6 : this.height; }

  #syncCapsule() {
    // start = feet + radius, end = head - radius: the segment of a capsule standing on the ground.
    this.#capsule.start.set(this.position.x, this.position.y + this.radius, this.position.z);
    this.#capsule.end.set(this.position.x, this.position.y + this.#standHeight() - this.radius,
                          this.position.z);
    this.#capsule.radius = this.radius;
  }

  /**
   * @param {number} dt
   * @param {THREE.Vector3} wishDir  world-space; y ignored, need not be normalised
   * @param {{sprint?:boolean, crouch?:boolean, jump?:boolean}} [flags]
   */
  update(dt, wishDir, flags = {}) {
    // Crouch is refused while something is directly overhead, or the player pops through a ceiling.
    if (flags.crouch) this.crouching = true;
    else if (this.crouching && this.#canStand()) this.crouching = false;

    const target = flags.crouch ? this.crouchSpeed : flags.sprint ? this.runSpeed : this.walkSpeed;
    _v1.set(wishDir.x, 0, wishDir.z);
    if (_v1.lengthSq() > 1e-6) _v1.normalize().multiplyScalar(target);

    // Ground: snap to the wish velocity so movement is crisp. Air: blend slowly, so a jump commits
    // to its arc but can still be nudged.
    const authority = this.#grounded ? 1 - Math.exp(-18 * dt) : 1 - Math.exp(-2.2 * dt);
    this.velocity.x += (_v1.x - this.velocity.x) * authority;
    this.velocity.z += (_v1.z - this.velocity.z) * authority;

    if (this.#grounded) this.#coyote = 0.12; else this.#coyote = Math.max(0, this.#coyote - dt);
    if (flags.jump && !this.#jumpHeld && this.#coyote > 0) {
      this.velocity.y = this.jumpSpeed;
      this.#grounded = false;
      this.#coyote = 0;
    }
    this.#jumpHeld = !!flags.jump;

    this.velocity.y -= this.gravity * dt;
    if (this.velocity.y < -55) this.velocity.y = -55;

    this.position.addScaledVector(this.velocity, dt);
    this.#resolve(dt);
    this.#syncCapsule();
  }

  #canStand() {
    const saved = this.crouching;
    this.crouching = false;
    this.#syncCapsule();
    const blocked = !!this.collider.capsuleIntersect(this.#capsule);
    this.crouching = saved;
    this.#syncCapsule();
    return !blocked;
  }

  /**
   * Push out of geometry, up to four times. Iterating matters in a corner: one pass resolves the
   * first wall and shoves the capsule into the second.
   */
  #resolve(dt) {
    this.#grounded = false;
    for (let i = 0; i < 4; i++) {
      this.#syncCapsule();
      const hit = this.collider.capsuleIntersect(this.#capsule);
      if (!hit) break;

      const n = hit.normal;
      if (n.y > this.slopeLimit) {
        // Walkable floor: stand on it and stop falling.
        this.#grounded = true;
        if (this.velocity.y < 0) this.velocity.y = 0;
      } else if (n.y > 0.05 && n.y <= this.slopeLimit) {
        // Too steep to stand on — slide, don't stick.
        const along = _v2.copy(this.velocity).projectOnPlane(n);
        this.velocity.copy(along);
      } else {
        // Wall. Remove only the into-wall component so movement continues along it.
        const into = this.velocity.dot(n);
        if (into < 0) this.velocity.addScaledVector(n, -into);

        // Step-up: a kerb or stair should be walked over, not bumped into. Try lifting the capsule
        // by the step height and see if that clears; if it does, keep the lift.
        if (this.#grounded || this.#coyote > 0) {
          const y0 = this.position.y;
          this.position.y += this.stepHeight;
          this.#syncCapsule();
          if (!this.collider.capsuleIntersect(this.#capsule)) {
            this.#grounded = true;
            continue;
          }
          this.position.y = y0;
        }
      }
      this.position.addScaledVector(n, hit.depth);
    }

    // Ground snap: without this, walking down a gentle ramp becomes a series of tiny falls, and
    // `grounded` flickers so footsteps and jumps misfire.
    if (!this.#grounded && this.velocity.y <= 0.01) {
      const g = this.collider.groundHeight(this.position.x, this.position.z,
                                           this.position.y + this.radius + 0.05, 0.6);
      if (g !== null && this.position.y - g < 0.35 && this.position.y - g > -0.05) {
        this.position.y = g;
        this.velocity.y = 0;
        this.#grounded = true;
      }
    }
  }

  teleport(v) {
    this.position.copy(v);
    this.velocity.set(0, 0, 0);
    this.#syncCapsule();
  }
  /** Knockback, explosion push, vehicle ejection. */
  addImpulse(v) { this.velocity.add(v); }
}

// ------------------------------------------------------------------------------------------------
// Vehicle
// ------------------------------------------------------------------------------------------------

/**
 * Tuning sets. `power` is a force in newtons at the wheels, `grip` a lateral stiffness in
 * newtons per unit of slip per tonne, so the numbers are comparable across presets.
 */
export const VEHICLE_PRESETS = {
  // ~300 km/h, eager rotation, recoverable oversteer. The player car everywhere.
  sports: {
    mass: 1200, power: 3.4e4, brake: 2.6e4, drag: 0.38, rollResist: 8, grip: 12.5,
    maxSteer: 0.55, steerSpeed: 4.5, gears: 6, redline: 7600, idle: 850, wheelbase: 2.6,
    track: 1.6, cgHeight: 0.42, rearBias: 0.54, downforce: 0.55, ride: 0.33,
  },
  // ~250 km/h, heavy nose, breaks traction early and stays sideways longer.
  muscle: {
    mass: 1650, power: 3.6e4, brake: 2.2e4, drag: 0.46, rollResist: 11, grip: 9.5,
    maxSteer: 0.5, steerSpeed: 3.2, gears: 4, redline: 6200, idle: 700, wheelbase: 2.9,
    track: 1.7, cgHeight: 0.5, rearBias: 0.48, downforce: 0.2, ride: 0.36,
  },
  // ~135 km/h, leans, understeers, and shrugs off collisions.
  truck: {
    mass: 3400, power: 4.2e4, brake: 2.8e4, drag: 0.85, rollResist: 22, grip: 8.0,
    maxSteer: 0.42, steerSpeed: 2.2, gears: 5, redline: 4200, idle: 600, wheelbase: 3.6,
    track: 1.95, cgHeight: 0.78, rearBias: 0.42, downforce: 0, ride: 0.5,
  },
  // ~280 km/h and glued down: it has to be able to catch the player.
  police: {
    mass: 1750, power: 3.5e4, brake: 3.0e4, drag: 0.42, rollResist: 10, grip: 13.5,
    maxSteer: 0.52, steerSpeed: 4.0, gears: 5, redline: 6800, idle: 780, wheelbase: 2.9,
    track: 1.7, cgHeight: 0.45, rearBias: 0.5, downforce: 0.4, ride: 0.35,
  },
  // ~110 km/h but instant response — everything happens in the first metre.
  kart: {
    mass: 180, power: 4.2e3, brake: 5.0e3, drag: 0.5, rollResist: 6, grip: 16,
    maxSteer: 0.7, steerSpeed: 8, gears: 1, redline: 9000, idle: 1200, wheelbase: 1.05,
    track: 1.0, cgHeight: 0.22, rearBias: 0.56, downforce: 0.1, ride: 0.16,
  },
};

const WHEEL_RE = /wheel|tyre|tire|rim/i;

export class Vehicle {
  /**
   * @param {object} opts
   * @param {THREE.Object3D} opts.object      chassis root; +X right, -Z forward
   * @param {WorldCollider} [opts.collider]   ground following + wall response
   * @param {object} [opts.params]            merged over VEHICLE_PRESETS.sports
   */
  constructor(opts) {
    this.object = opts.object;
    this.collider = opts.collider ?? null;
    this.params = {...VEHICLE_PRESETS.sports, ...(opts.params ?? {})};

    this.position = this.object.position;
    this.rotationY = this.object.rotation.y;
    this.velocity = new THREE.Vector3();
    this.wheels = this.#findWheels();
    this.#health = 100;
    this.#gear = 1;
    this.#rpm = this.params.idle;
  }

  #vLong = 0; #vLat = 0; #yawRate = 0; #steer = 0;
  #rpm = 800; #gear = 1; #slip = 0; #airborne = false; #health = 100;
  #pitch = 0; #roll = 0; #wheelSpin = 0;

  get speed() { return this.#vLong; }
  get speedKmh() { return Math.abs(this.#vLong) * 3.6; }
  get rpm() { return this.#rpm; }
  get gear() { return this.#gear; }
  get slip() { return this.#slip; }
  get airborne() { return this.#airborne; }
  get health() { return this.#health; }
  get steerAngle() { return this.#steer; }

  #findWheels() {
    const out = [];
    this.object.traverse((n) => {
      if (!WHEEL_RE.test(n.name)) return;
      // Only take top-level wheel groups: a ferrari wheel contains rim/tire/brake children that
      // would otherwise be spun twice.
      if (out.some((w) => isAncestor(w.node, n))) return;
      out.push({
        node: n, name: n.name, radius: 0.34,
        front: /_f|front/i.test(n.name),
        baseQuat: n.quaternion.clone(),
      });
    });
    for (const w of out) {
      _box.setFromObject(w.node);
      const h = (_box.max.y - _box.min.y) * 0.5;
      if (h > 0.05 && h < 1.2) w.radius = h;
    }
    return out;
  }

  /**
   * @param {number} dt
   * @param {{throttle:number, brake:number, steer:number, handbrake:boolean}} controls
   */
  update(dt, controls) {
    const p = this.params;
    const throttle = clamp(controls.throttle ?? 0, 0, 1);
    const brake = clamp(controls.brake ?? 0, 0, 1);
    const steerIn = clamp(controls.steer ?? 0, -1, 1);
    const handbrake = !!controls.handbrake;

    // Speed-sensitive steering, plus self-aligning torque back to centre. Without the first, the
    // car is undriveable at 200 km/h; without the second it never settles after a corner.
    const speedFactor = 1 / (1 + this.speedKmh / 130);
    const target = steerIn * p.maxSteer * (0.35 + 0.65 * speedFactor);
    const rate = steerIn === 0 ? p.steerSpeed * 2.2 : p.steerSpeed;
    this.#steer += (target - this.#steer) * Math.min(1, rate * dt);

    // --- longitudinal ---
    const engineForce = throttle * p.power * this.#torqueCurve() * (this.#health > 25 ? 1 : 0.6);
    const brakeForce = brake * p.brake * Math.sign(this.#vLong || 1);
    const dragForce = p.drag * this.#vLong * Math.abs(this.#vLong) * 0.5;
    const rollForce = p.rollResist * this.#vLong;
    let fLong = engineForce * (this.#airborne ? 0 : 1) - brakeForce - dragForce - rollForce;
    // Reverse: holding brake at a standstill backs up rather than doing nothing.
    if (brake > 0.2 && Math.abs(this.#vLong) < 0.5) fLong = -brake * p.power * 0.35;

    this.#vLong += (fLong / p.mass) * dt;
    if (brake > 0.2 && Math.abs(this.#vLong) < 0.25 && fLong * this.#vLong < 0) this.#vLong = 0;

    // --- lateral: slip angles per axle ---
    const wb = p.wheelbase;
    const vFront = this.#vLat + this.#yawRate * wb * 0.5;
    const vRear = this.#vLat - this.#yawRate * wb * 0.5;
    const denom = Math.max(2.5, Math.abs(this.#vLong));
    const slipFront = Math.atan2(vFront, denom) - this.#steer * Math.sign(this.#vLong || 1);
    const slipRear = Math.atan2(vRear, denom);

    // Weight transfer: accelerating loads the rear, braking loads the front. This is what makes
    // trail-braking rotate the car and power-on push the nose wide.
    const accel = fLong / p.mass;
    const transfer = clamp((accel * p.cgHeight) / (wb * 9.81), -0.35, 0.35);
    const loadFront = clamp((1 - p.rearBias) - transfer, 0.12, 0.88);
    const loadRear = clamp(p.rearBias + transfer, 0.12, 0.88);

    // Downforce adds grip with speed; handbrake and wheelspin take it away from the rear.
    const aero = 1 + p.downforce * (this.speedKmh / 180) ** 2;
    const rearScale = handbrake ? 0.28 : 1 - 0.35 * throttle * (this.speedKmh < 60 ? 1 : 0.3);
    const gripUnit = p.grip * p.mass * 0.001 * aero * (this.#airborne ? 0.05 : 1);

    const fFront = -tyreForce(slipFront) * gripUnit * loadFront * 2;
    const fRear = -tyreForce(slipRear) * gripUnit * loadRear * 2 * rearScale;

    this.#vLat += ((fFront + fRear) / p.mass) * dt;
    // Yaw from the moment the two axles apply about the centre of mass.
    const inertia = p.mass * (wb * wb + p.track * p.track) / 12;
    this.#yawRate += ((fFront * wb * 0.5 - fRear * wb * 0.5) / inertia) * dt * p.mass * 0.06;
    // Yaw and side-slip damping, or it oscillates forever. The handbrake relaxes both — measured
    // at 214 km/h with full lock + handbrake, the stock damping held rear slip at 0.01 and the car
    // simply arced wide: no game built on this could drift. Looser damping while the lever is on
    // lets the rear step out and stay out until the driver straightens up.
    this.#yawRate *= Math.exp(-(handbrake ? 1.1 : 2.4) * dt);
    this.#vLat *= Math.exp(-(handbrake ? 1.5 : 3.2) * dt);
    // Arcade handbrake rotation: this model reconstructs velocity along the heading every frame,
    // so it cannot develop a true slip angle at speed — the tail must be *thrown* instead. A direct
    // yaw kick proportional to lock, fading in with speed, is what makes Space-in-a-corner rotate
    // the car the way every arcade racer since Ridge Racer has promised.
    if (handbrake && Math.abs(this.#vLong) > 6) {
      this.#yawRate += this.#steer * dt * 2.4 * Math.min(1, this.speedKmh / 70);
    }

    this.#slip = clamp(Math.abs(slipRear) / 0.5, 0, 1) * (handbrake ? 1 : 1) *
                 (this.#airborne ? 0 : 1);

    // --- integrate in world space ---
    this.rotationY += this.#yawRate * dt;
    const sin = Math.sin(this.rotationY), cos = Math.cos(this.rotationY);
    // -Z forward: forward = (-sin, 0, -cos), right = (cos, 0, -sin).
    this.velocity.set(
      -sin * this.#vLong + cos * this.#vLat, this.velocity.y, -cos * this.#vLong - sin * this.#vLat);
    this.position.x += this.velocity.x * dt;
    this.position.z += this.velocity.z * dt;

    this.#groundFollow(dt);
    this.#applyTransform(dt);
    this.#updateDrivetrain(dt);
  }

  /** Peak torque in the mid range, falling off past the redline so upshifts are worth it. */
  #torqueCurve() {
    const p = this.params;
    const x = clamp((this.#rpm - p.idle) / (p.redline - p.idle), 0, 1.15);
    return clamp(0.55 + 1.05 * x - 0.75 * x * x, 0.2, 1);
  }

  #updateDrivetrain() {
    const p = this.params;
    const top = 0.9 * Math.sqrt(p.power / Math.max(0.05, p.drag)) ;
    const frac = clamp(Math.abs(this.#vLong) / Math.max(1, top), 0, 1);
    // Evenly spaced ratios: gear is a presentation detail, the force model is continuous.
    this.#gear = this.#vLong < -0.5 ? -1 : Math.min(p.gears, 1 + Math.floor(frac * p.gears));
    const within = p.gears > 1
      ? (frac * p.gears) % 1
      : frac;
    const targetRpm = p.idle + (p.redline - p.idle) * clamp(within * 0.85 + frac * 0.15, 0, 1);
    // Ramp rather than jump: the audio engine tracks this value and a step would click.
    this.#rpm += (targetRpm - this.#rpm) * 0.16;
  }

  /** Four ground probes: the car pitches over crests and sits flat on a slope. */
  #groundFollow(dt) {
    const p = this.params;
    if (!this.collider) {
      this.position.y += this.velocity.y * dt;
      this.velocity.y -= 22 * dt;
      if (this.position.y < p.ride) { this.position.y = p.ride; this.velocity.y = 0; }
      this.#airborne = false;
      return;
    }
    const sin = Math.sin(this.rotationY), cos = Math.cos(this.rotationY);
    const hw = p.track * 0.5, hl = p.wheelbase * 0.5;
    let sum = 0, found = 0, front = 0, rear = 0, left = 0, right = 0;
    for (let i = 0; i < 4; i++) {
      const lx = i & 1 ? hw : -hw;
      const lz = i < 2 ? -hl : hl;
      const wx = this.position.x + cos * lx - sin * lz;
      const wz = this.position.z - sin * lx - cos * lz;
      const g = this.collider.groundHeight(wx, wz, this.position.y + 3, 12);
      if (g === null) continue;
      found++; sum += g;
      if (i < 2) front += g; else rear += g;
      if (i & 1) right += g; else left += g;
    }
    if (found === 0) {
      this.velocity.y -= 22 * dt;
      this.position.y += this.velocity.y * dt;
      this.#airborne = true;
      return;
    }
    const ground = sum / found + p.ride;
    if (this.position.y > ground + 0.12) {
      this.velocity.y -= 22 * dt;
      this.position.y += this.velocity.y * dt;
      this.#airborne = this.position.y > ground + 0.3;
      if (this.position.y < ground) { this.position.y = ground; this.velocity.y *= -0.15; }
    } else {
      // Suspension: approach the surface instead of teleporting to it.
      this.position.y += (ground - this.position.y) * Math.min(1, 12 * dt);
      this.velocity.y = 0;
      this.#airborne = false;
    }
    if (found === 4) {
      this.#pitch = Math.atan2((rear - front) * 0.5, p.wheelbase);
      this.#roll = Math.atan2((left - right) * 0.5, p.track);
    }
  }

  #applyTransform(dt) {
    const bodyRoll = -this.#yawRate * Math.min(1, this.speedKmh / 90) * 0.08;
    const bodyPitch = clamp(-this.velocity.y * 0.01, -0.05, 0.05);
    this.object.rotation.set(0, 0, 0);
    this.object.rotateY(this.rotationY);
    this.object.rotateX(this.#pitch + bodyPitch);
    this.object.rotateZ(this.#roll + bodyRoll);

    this.#wheelSpin += (this.#vLong * dt);
    for (const w of this.wheels) {
      w.node.quaternion.copy(w.baseQuat);
      if (w.front) w.node.rotateY(this.#steer);
      w.node.rotateX(this.#wheelSpin / Math.max(0.05, w.radius));
    }
  }

  /**
   * Push out of a static box and reflect the velocity.
   * @returns {number} impact speed, for damage and audio
   */
  collideWith(box3) {
    const p = this.params;
    _box.copy(box3).expandByScalar(0.9);
    _v1.set(this.position.x, clamp(this.position.y, _box.min.y, _box.max.y), this.position.z);
    if (!_box.containsPoint(_v1)) return 0;

    const n = boxNormalAt(_box, _v1);
    const dxMin = _v1.x - _box.min.x, dxMax = _box.max.x - _v1.x;
    const dzMin = _v1.z - _box.min.z, dzMax = _box.max.z - _v1.z;
    const depth = Math.min(dxMin, dxMax, dzMin, dzMax);
    this.position.addScaledVector(n, depth + 0.02);

    const into = this.velocity.dot(n);
    if (into >= 0) return 0;
    const impact = Math.abs(into);
    // Kill most of the into-wall speed, keep the sideways component so you scrape along walls.
    this.velocity.addScaledVector(n, -into * 1.35);
    const sin = Math.sin(this.rotationY), cos = Math.cos(this.rotationY);
    this.#vLong = -(this.velocity.x * sin) - this.velocity.z * cos;
    this.#vLat = this.velocity.x * cos - this.velocity.z * sin;
    this.#yawRate += (n.x * cos - n.z * sin) * impact * 0.03;
    this.applyDamage(impact * 1.4);
    return impact;
  }

  resetTo(position, yaw = 0) {
    this.position.copy(position);
    this.rotationY = yaw;
    this.velocity.set(0, 0, 0);
    this.#vLong = this.#vLat = this.#yawRate = this.#steer = 0;
    this.#rpm = this.params.idle;
    this.#pitch = this.#roll = 0;
    this.#applyTransform(0);
  }

  /**
   * Wall response for worlds without collision boxes (a racing circuit's curved barriers): reflect
   * the velocity off an outward normal the caller computed, and keep the internal body-frame
   * velocities in sync — mutating `velocity` alone is overwritten by the next update.
   * @param {number} nx @param {number} nz  outward unit normal in the xz plane
   * @returns {number} impact speed along the normal
   */
  deflect(nx, nz, restitution = 1.35) {
    const into = this.velocity.x * nx + this.velocity.z * nz;
    if (into >= 0) return 0;
    const impact = Math.abs(into);
    this.velocity.x -= nx * into * restitution;
    this.velocity.z -= nz * into * restitution;
    const sin = Math.sin(this.rotationY), cos = Math.cos(this.rotationY);
    this.#vLong = -(this.velocity.x * sin) - this.velocity.z * cos;
    this.#vLat = this.velocity.x * cos - this.velocity.z * sin;
    this.#yawRate += (nx * cos - nz * sin) * impact * 0.02;
    this.applyDamage(impact * 1.1);
    return impact;
  }

  applyDamage(amount) { this.#health = clamp(this.#health - amount, 0, 100); }
  repair() { this.#health = 100; }
}

function isAncestor(maybeAncestor, node) {
  for (let p = node.parent; p; p = p.parent) if (p === maybeAncestor) return true;
  return false;
}

/**
 * Tyre curve: force rises linearly with slip to a peak, then falls away.
 *
 * The falling side is the whole point — it is what lets the rear break loose and stay loose until
 * the driver reduces slip. A monotonic curve gives a car that grips forever and cannot drift.
 */
function tyreForce(slipAngle) {
  const s = clamp(slipAngle, -1.2, 1.2);
  const peak = 0.16;
  const a = Math.abs(s);
  const f = a < peak ? a / peak : 1 - 0.42 * Math.min(1, (a - peak) / 0.55);
  return Math.sign(s) * f;
}

const clamp = (v, lo, hi) => v < lo ? lo : v > hi ? hi : v;

// ------------------------------------------------------------------------------------------------
// Hitscan
// ------------------------------------------------------------------------------------------------

/**
 * Ray-vs-entity sweep for hitscan weapons. Entities need `{position, radius, alive}`; an optional
 * `height` (default 1.8) sets where the head/body/leg bands fall.
 * @returns {{entity:any, point:THREE.Vector3, distance:number, hitPart:'head'|'body'|'leg'}|null}
 */
export function raycastEntities(origin, direction, entities, maxDistance = 1000, filter = null) {
  _v1.copy(direction).normalize();
  let best = null;
  for (const e of entities) {
    if (!e || e.alive === false) continue;
    if (filter && !filter(e)) continue;
    const r = e.radius ?? 0.4;
    const h = e.height ?? 1.8;
    // Treat the body as a vertical capsule: closest approach of the ray to its centre line.
    _v2.set(e.position.x, clamp(origin.y + _v1.y * 0.0, e.position.y, e.position.y + h),
            e.position.z);
    _v3.copy(e.position).sub(origin);
    _v3.y += h * 0.5;
    const along = _v3.dot(_v1);
    if (along < 0 || along > maxDistance) continue;
    _v2.copy(origin).addScaledVector(_v1, along);
    const dx = _v2.x - e.position.x, dz = _v2.z - e.position.z;
    const lateral = Math.hypot(dx, dz);
    if (lateral > r) continue;
    const localY = _v2.y - e.position.y;
    if (localY < 0 || localY > h) continue;
    if (best && along >= best.distance) continue;
    best = {
      entity: e, point: _v2.clone(), distance: along,
      hitPart: localY > h * 0.82 ? 'head' : localY < h * 0.42 ? 'leg' : 'body',
    };
  }
  return best;
}
