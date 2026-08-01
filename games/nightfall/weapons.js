/**
 * Weapons for Operation Nightfall.
 *
 * The design goal is that five guns feel like five *decisions*, not five damage numbers. Each one is
 * built from the same eight-ish knobs, but the knobs are set so that the answer to "which do I pick
 * up?" depends on the fight you expect: the SMG wins a doorway, the DMR wins a rooftop, and the
 * shotgun ends an argument at four metres and loses at fifteen.
 *
 * Two pieces of feel are worth naming because they are what separate a shooter from a click-counter:
 *
 * **Recoil is a camera path, not a random number.** Each shot pushes a target pitch/yaw offset along
 * a per-weapon pattern that is mostly vertical with a signed horizontal wander, and the camera
 * springs toward it and then recovers. That makes a burst walk up the screen in a way you can learn
 * and pull down against — random-per-shot kick is unlearnable and just feels bad.
 *
 * **Spread is state, not a constant.** It grows per shot, grows while you move, shrinks while you
 * stand still, and collapses when you aim down sights. The crosshair is driven from the same number,
 * so what you see is what the bullets do.
 */
import { THREE } from '../engine/index.js';

const _v = new THREE.Vector3();

/**
 * @typedef {object} WeaponSpec
 * @property {string} name
 * @property {'pistol'|'smg'|'rifle'|'sniper'|'shotgun'} sound  which AudioKit gunshot to use
 * @property {number} damage        per bullet, body shot, at point blank
 * @property {number} rpm           rounds per minute
 * @property {'auto'|'burst'|'single'} mode
 * @property {number} mag           magazine capacity
 * @property {number} reload        seconds
 * @property {number} pellets       >1 makes it a shotgun
 * @property {number} spreadBase    radians of cone at rest, hip-fired
 * @property {number} spreadPerShot radians added per shot
 * @property {number} spreadMax     radians the cone saturates at
 * @property {number} spreadMove    radians added at full sprint
 * @property {number} recover       radians per second the cone shrinks
 * @property {number} adsSpread     multiplier on the whole cone while aiming
 * @property {number} adsFov        camera fov while aiming
 * @property {number} adsTime       seconds to raise the sights
 * @property {[number,number]} kick vertical, horizontal recoil in radians per shot
 * @property {number} kickRecover   fraction of accumulated recoil shed per second
 * @property {number} range         metres before damage falls off
 * @property {number} falloff       damage multiplier at 3x range
 * @property {number} headMult
 * @property {number} legMult
 * @property {number} tracerEvery   1 = every shot, 3 = every third
 * @property {number} shake         camera trauma per shot
 */

/** @type {Record<string, WeaponSpec>} */
export const WEAPONS = {
  m9: {
    name: 'M9 Sidearm', sound: 'pistol', damage: 24, rpm: 420, mode: 'single',
    mag: 15, reload: 1.5, pellets: 1,
    spreadBase: 0.012, spreadPerShot: 0.008, spreadMax: 0.075, spreadMove: 0.03, recover: 0.09,
    adsSpread: 0.35, adsFov: 48, adsTime: 0.16, kick: [0.014, 0.006], kickRecover: 7,
    range: 40, falloff: 0.7, headMult: 2.1, legMult: 0.8, tracerEvery: 2, shake: 0.09,
    pickupWeight: 0,   // always owned; never spawns as loot
  },
  vector: {
    name: 'Vector SMG', sound: 'smg', damage: 17, rpm: 900, mode: 'auto',
    mag: 33, reload: 1.9, pellets: 1,
    spreadBase: 0.018, spreadPerShot: 0.0075, spreadMax: 0.10, spreadMove: 0.022, recover: 0.16,
    adsSpread: 0.45, adsFov: 46, adsTime: 0.14, kick: [0.010, 0.0075], kickRecover: 9,
    range: 32, falloff: 0.55, headMult: 1.8, legMult: 0.85, tracerEvery: 2, shake: 0.07,
    pickupWeight: 3,
  },
  ak: {
    name: 'AK-74 Rifle', sound: 'rifle', damage: 29, rpm: 620, mode: 'auto',
    mag: 30, reload: 2.4, pellets: 1,
    spreadBase: 0.010, spreadPerShot: 0.0095, spreadMax: 0.095, spreadMove: 0.028, recover: 0.13,
    adsSpread: 0.30, adsFov: 41, adsTime: 0.20, kick: [0.019, 0.008], kickRecover: 6.5,
    range: 70, falloff: 0.75, headMult: 2.0, legMult: 0.85, tracerEvery: 2, shake: 0.13,
    pickupWeight: 3,
  },
  dmr: {
    name: 'SR-25 DMR', sound: 'sniper', damage: 62, rpm: 200, mode: 'single',
    mag: 10, reload: 2.8, pellets: 1,
    spreadBase: 0.006, spreadPerShot: 0.016, spreadMax: 0.08, spreadMove: 0.045, recover: 0.11,
    adsSpread: 0.10, adsFov: 21, adsTime: 0.30, kick: [0.038, 0.006], kickRecover: 5,
    range: 140, falloff: 0.9, headMult: 2.4, legMult: 0.8, tracerEvery: 1, shake: 0.24,
    pickupWeight: 2,
  },
  s12: {
    name: 'S12 Shotgun', sound: 'shotgun', damage: 13, rpm: 145, mode: 'single',
    mag: 7, reload: 3.0, pellets: 9,
    spreadBase: 0.055, spreadPerShot: 0.010, spreadMax: 0.12, spreadMove: 0.02, recover: 0.20,
    adsSpread: 0.62, adsFov: 51, adsTime: 0.18, kick: [0.05, 0.014], kickRecover: 5.5,
    range: 14, falloff: 0.18, headMult: 1.4, legMult: 0.9, tracerEvery: 0, shake: 0.28,
    pickupWeight: 2,
  },
};

export const WEAPON_IDS = Object.keys(WEAPONS);
/** Ids that can appear in loot, weighted by how common they should be. */
export const LOOT_WEAPONS = WEAPON_IDS.flatMap(
  (id) => Array(WEAPONS[id].pickupWeight ?? 0).fill(id));

/**
 * One live gun: ammo, timers, spread state and recoil state. The player has one of these per slot;
 * every bot has exactly one. Bots use the same object as the player so their fire rate, reload
 * pauses and damage falloff are the real ones rather than a second approximate copy — when the AI
 * has to reload, it actually has to reload.
 */
export class Weapon {
  /**
   * @param {string} id key into WEAPONS
   * @param {object} [opts]
   * @param {number} [opts.reserve] spare rounds outside the magazine
   */
  constructor(id, opts = {}) {
    this.id = id;
    this.spec = WEAPONS[id];
    if (!this.spec) throw new Error(`unknown weapon '${id}'`);
    this.ammo = this.spec.mag;
    this.reserve = opts.reserve ?? this.spec.mag * 3;
    this.spread = this.spec.spreadBase;
    this.reloading = 0;
    this.ads = 0;              // 0 hip → 1 fully aimed
    // Shots fired ever, by this weapon. It is the tracer cadence's counter: `tracerEvery: 2` means
    // every second *shot* draws one, which has to be counted per trigger pull rather than per pellet
    // or a shotgun would draw nine tracers for one shell.
    this.shotCount = 0;
    this.#interval = 60 / this.spec.rpm;
  }

  #interval; #cooldown = 0; #burst = 0; #lastTriggerDown = false;

  get name() { return this.spec.name; }
  get magSize() { return this.spec.mag; }
  get empty() { return this.ammo <= 0; }
  get busy() { return this.reloading > 0; }
  /** Fraction of the reload still to run, for a HUD ring. */
  get reloadProgress() {
    return this.reloading > 0 ? 1 - this.reloading / this.spec.reload : 1;
  }

  /**
   * @param {number} dt
   * @param {object} state
   * @param {boolean} [state.aiming]
   * @param {number} [state.moveSpeed]  m/s, for the movement spread penalty
   * @param {number} [state.maxSpeed=7.5]
   * @returns {'reloaded'|null} so the caller can play the sound at the right instant
   */
  update(dt, state = {}) {
    const s = this.spec;
    this.#cooldown = Math.max(0, this.#cooldown - dt);

    let event = null;
    if (this.reloading > 0) {
      this.reloading -= dt;
      if (this.reloading <= 0) {
        this.reloading = 0;
        const want = s.mag - this.ammo;
        const take = Math.min(want, this.reserve);
        this.ammo += take;
        this.reserve -= take;
        event = 'reloaded';
      }
    }

    // ADS is a rate, not a flag, because the fov lerp and the spread collapse have to agree.
    const target = state.aiming && !this.busy ? 1 : 0;
    const rate = dt / Math.max(0.01, s.adsTime);
    this.ads += THREE.MathUtils.clamp(target - this.ads, -rate, rate);
    this.ads = THREE.MathUtils.clamp(this.ads, 0, 1);

    const moveFrac = Math.min(1, (state.moveSpeed ?? 0) / (state.maxSpeed ?? 7.5));
    const floor = (s.spreadBase + s.spreadMove * moveFrac) * this.#adsScale();
    this.spread = Math.max(floor, this.spread - s.recover * dt);
    return event;
  }

  #adsScale() {
    return 1 + (this.spec.adsSpread - 1) * this.ads;
  }

  /** Current cone half-angle in radians, which is also what the crosshair should show. */
  get cone() { return Math.min(this.spec.spreadMax, this.spread); }

  /** Camera fov for the current ADS blend. */
  fovFrom(baseFov) {
    return baseFov + (this.spec.adsFov - baseFov) * this.ads;
  }

  /**
   * Can this weapon fire *right now*? `triggerDown` distinguishes held from tapped so semi-auto
   * actually requires a new pull — otherwise 'single' is just 'auto' with a slow rpm.
   */
  canFire(triggerDown) {
    if (this.busy || this.#cooldown > 0 || this.ammo <= 0) return false;
    if (this.spec.mode !== 'auto' && this.#lastTriggerDown && triggerDown) return false;
    return triggerDown;
  }

  /** Called every frame with the trigger state, whether or not it fired. */
  noteTrigger(down) { this.#lastTriggerDown = down; }

  /**
   * Consume one round and return the per-pellet direction spray plus the recoil impulse.
   * @param {THREE.Vector3} direction  normalised aim direction
   * @param {() => number} rng
   * @returns {{dirs: THREE.Vector3[], recoil: [number, number], cone: number}}
   */
  fire(direction, rng = Math.random) {
    const s = this.spec;
    this.ammo--;
    this.shotCount++;
    this.#cooldown = this.#interval;
    this.spread = Math.min(s.spreadMax, this.spread + s.spreadPerShot);

    const cone = this.cone;
    const dirs = [];
    for (let i = 0; i < s.pellets; i++) {
      dirs.push(coneSample(direction, cone, rng, new THREE.Vector3()));
    }

    // Vertical kick is always up; horizontal alternates sign with a bias, so the muzzle traces a
    // repeatable zig rather than jittering. `0.35 + rng` keeps it from being perfectly predictable.
    const sign = rng() < 0.5 ? -1 : 1;
    const recoil = [
      s.kick[0] * (0.8 + rng() * 0.4) * (1 - 0.35 * this.ads),
      s.kick[1] * sign * (0.35 + rng() * 0.9) * (1 - 0.35 * this.ads),
    ];
    return {dirs, recoil, cone};
  }

  /** @returns {boolean} true if a reload actually started. */
  reload() {
    if (this.busy || this.reserve <= 0 || this.ammo >= this.spec.mag) return false;
    this.reloading = this.spec.reload;
    return true;
  }

  /** Damage at a distance, for a given hit part. */
  damageAt(distance, part = 'body') {
    const s = this.spec;
    const mult = part === 'head' ? s.headMult : part === 'leg' ? s.legMult : 1;
    // Linear from full damage at `range` down to `falloff` at 3x range, then flat.
    const t = THREE.MathUtils.clamp((distance - s.range) / (s.range * 2), 0, 1);
    return s.damage * mult * (1 - t * (1 - s.falloff));
  }

  /** Top up the reserve; returns how many rounds were actually taken. */
  addAmmo(n) {
    const cap = this.spec.mag * 6;
    const take = Math.max(0, Math.min(n, cap - this.reserve));
    this.reserve += take;
    return take;
  }
}

/**
 * Uniform direction inside a cone of half-angle `spread` around `dir`.
 *
 * Sampling the disc with `sqrt(rng)` rather than `rng` matters: without the square root, points
 * bunch toward the centre and a shotgun's pattern looks like a tight core with stragglers instead of
 * an even pattern.
 */
export function coneSample(dir, spread, rng, out) {
  out.copy(dir).normalize();
  if (spread <= 0) return out;
  // Any vector not parallel to dir gives us a basis; world up fails only when shooting straight up.
  const up = Math.abs(out.y) > 0.95 ? _AXIS_X : _AXIS_Y;
  _t1.crossVectors(out, up).normalize();
  _t2.crossVectors(out, _t1).normalize();
  const a = rng() * Math.PI * 2;
  const r = Math.tan(spread) * Math.sqrt(rng());
  return out.addScaledVector(_t1, Math.cos(a) * r).addScaledVector(_t2, Math.sin(a) * r).normalize();
}

const _AXIS_X = new THREE.Vector3(1, 0, 0);
const _AXIS_Y = new THREE.Vector3(0, 1, 0);
const _t1 = new THREE.Vector3();
const _t2 = new THREE.Vector3();

/**
 * The recoil spring the camera reads. Kept separate from Weapon because the player has one camera
 * and may swap weapons mid-burst; the accumulated kick belongs to the shooter, not the gun.
 */
export class RecoilSpring {
  pitch = 0; yaw = 0;
  #vp = 0; #vy = 0;

  add(pitchRad, yawRad) { this.#vp += pitchRad; this.#vy += yawRad; }

  /**
   * Critically-damped-ish: the velocity term snaps the muzzle up fast, the recover term walks the
   * offset back toward zero slowly enough that the player has to help.
   */
  update(dt, recoverRate = 6) {
    this.pitch += this.#vp;
    this.yaw += this.#vy;
    this.#vp = 0; this.#vy = 0;
    const k = Math.exp(-recoverRate * dt);
    this.pitch *= k;
    this.yaw *= k;
    if (Math.abs(this.pitch) < 1e-5) this.pitch = 0;
    if (Math.abs(this.yaw) < 1e-5) this.yaw = 0;
  }

  reset() { this.pitch = this.yaw = 0; this.#vp = this.#vy = 0; }
}

/**
 * A first-person weapon model, built from boxes and cylinders rather than loaded.
 *
 * The asset pool has no gun models, and a viewmodel is one of the few things where procedural
 * geometry is genuinely fine: at the framing a viewmodel sits in, silhouette and material read are
 * everything and topology is invisible. Each gun gets a distinct silhouette — the DMR is long with a
 * scope, the shotgun has a tube magazine, the SMG is stubby — so the player can tell what they are
 * holding without reading the HUD.
 */
export function buildViewModel(id) {
  const g = new THREE.Group();
  g.name = `viewmodel_${id}`;

  // Lighter and less mirror-like than real gunmetal, on purpose. At metalness 0.85 a material is
  // almost entirely a reflection of the environment probe, and a probe baked at dusk has nothing
  // bright in it — so the "accurate" 0x22262c/0.85 combination rendered the gun as a black cut-out
  // with one specular edge. Pulling the albedo up and the metalness down gives the viewmodel light a
  // diffuse term to work with, which is what makes the slide, grip and magazine read as three parts.
  const gunmetal = new THREE.MeshStandardMaterial({color: 0x3d434b, roughness: 0.44, metalness: 0.7});
  const polymer = new THREE.MeshStandardMaterial({color: 0x23272d, roughness: 0.8, metalness: 0.05});
  const wood = new THREE.MeshStandardMaterial({color: 0x6b4a2c, roughness: 0.66, metalness: 0});
  const glass = new THREE.MeshStandardMaterial({
    color: 0x0a1a24, roughness: 0.08, metalness: 0.2,
    emissive: 0x1b3a4a, emissiveIntensity: 0.7,
  });

  const box = (w, h, d, mat, x, y, z) => {
    const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), mat);
    m.position.set(x, y, z);
    g.add(m);
    return m;
  };
  const tube = (r, len, mat, x, y, z, rotX = Math.PI / 2) => {
    const m = new THREE.Mesh(new THREE.CylinderGeometry(r, r, len, 12), mat);
    m.rotation.x = rotX;
    m.position.set(x, y, z);
    g.add(m);
    return m;
  };

  switch (id) {
    case 'm9':
      box(0.055, 0.10, 0.19, gunmetal, 0, 0, -0.05);
      box(0.05, 0.13, 0.055, polymer, 0, -0.09, 0.03);
      tube(0.014, 0.10, gunmetal, 0, 0.005, -0.19);
      break;
    case 'vector':
      box(0.06, 0.105, 0.30, polymer, 0, 0, -0.09);
      box(0.05, 0.145, 0.06, polymer, 0, -0.10, 0.02);
      box(0.045, 0.17, 0.055, gunmetal, 0, -0.11, -0.10);   // magazine
      tube(0.016, 0.13, gunmetal, 0, 0.01, -0.28);
      box(0.03, 0.045, 0.10, gunmetal, 0, 0.075, -0.06);    // top rail
      break;
    case 'ak':
      box(0.055, 0.10, 0.40, gunmetal, 0, 0, -0.14);
      box(0.062, 0.075, 0.15, wood, 0, -0.005, 0.10);       // stock
      box(0.05, 0.135, 0.06, polymer, 0, -0.095, -0.03);
      box(0.05, 0.19, 0.07, gunmetal, 0, -0.115, -0.13).rotation.x = -0.22;
      tube(0.015, 0.22, gunmetal, 0, 0.012, -0.44);
      box(0.028, 0.05, 0.05, gunmetal, 0, 0.075, -0.30);    // front sight
      break;
    case 'dmr':
      box(0.055, 0.10, 0.52, gunmetal, 0, 0, -0.18);
      box(0.06, 0.08, 0.20, polymer, 0, -0.01, 0.14);
      box(0.05, 0.13, 0.06, polymer, 0, -0.09, -0.02);
      box(0.048, 0.15, 0.06, gunmetal, 0, -0.105, -0.12);
      tube(0.014, 0.30, gunmetal, 0, 0.012, -0.60);
      tube(0.032, 0.24, polymer, 0, 0.10, -0.16);           // scope body
      tube(0.030, 0.012, glass, 0, 0.10, -0.285);           // objective lens
      box(0.02, 0.035, 0.05, gunmetal, 0, 0.055, -0.10);    // scope mount
      break;
    case 's12':
      box(0.065, 0.11, 0.36, polymer, 0, 0, -0.12);
      box(0.065, 0.08, 0.17, polymer, 0, -0.01, 0.12);
      box(0.052, 0.135, 0.06, polymer, 0, -0.095, -0.01);
      tube(0.020, 0.34, gunmetal, 0, 0.018, -0.44);         // barrel
      tube(0.017, 0.30, gunmetal, 0, -0.022, -0.42);        // tube magazine
      box(0.05, 0.05, 0.11, wood, 0, -0.05, -0.30);         // pump
      break;
    default:
      box(0.06, 0.10, 0.3, gunmetal, 0, 0, -0.1);
  }

  for (const m of g.children) {
    m.castShadow = false;   // a viewmodel casting into the world reads as a floating gun
    m.receiveShadow = false;
    // The viewmodel is drawn by the main camera at 0.2–0.6 m. Without its own render order it
    // z-fights with nothing, but it *does* get clipped by a near plane raised for depth precision,
    // so keep it comfortably inside the default 0.1.
    m.renderOrder = 2;
  }
  return g;
}

/** Muzzle position in viewmodel-local space, so the flash comes out of the barrel and not the wrist. */
export const MUZZLE_LOCAL = {
  m9: new THREE.Vector3(0, 0.005, -0.25),
  vector: new THREE.Vector3(0, 0.01, -0.35),
  ak: new THREE.Vector3(0, 0.012, -0.56),
  dmr: new THREE.Vector3(0, 0.012, -0.76),
  s12: new THREE.Vector3(0, 0.018, -0.62),
};

/**
 * Where the gun sits relative to the camera, hip-fired and aimed. Aimed puts it on the axis.
 *
 * `hip` is further out than it looks like it should be, and the reason is that narrowing the camera's
 * fov *magnifies the viewmodel too*. Dropping the base from 74° to 62° multiplies everything on screen
 * by `tan(37°)/tan(31°)` = 1.25, so holding the gun at the same 0.34 m would have made the sidearm
 * 25% **larger** than the fish-eye version it was supposed to fix. 0.55 m pays back that 1.25 and then
 * shrinks it another 30% on top, which is where a sidearm should sit: bottom-right, present, not a
 * quarter of the frame.
 *
 * `ads` is not scaled with it. Its y is not a framing choice — it is solved so that
 * `ads.y + ADS_LIFT[id] + (that gun's sight height)` lands on zero, i.e. on the crosshair. Move it for
 * aesthetics and the sights no longer point where the bullets go.
 */
export const HOLD = {
  hip: new THREE.Vector3(0.30, -0.22, -0.55),
  ads: new THREE.Vector3(0.0, -0.075, -0.26),
};

/** Sights-up offset per weapon: a scope has to sit higher than an iron sight to line up. */
export const ADS_LIFT = {m9: 0, vector: 0.008, ak: 0.004, dmr: -0.028, s12: 0.006};

export { _v as _weaponScratch };
