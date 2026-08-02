globalThis.__nightfallCheckpoint = 4;
/**
 * Operation Nightfall — orchestration.
 *
 * A 16-player battle royale in a coastal freight yard at last light. This file owns the match: it
 * boots the engine, builds the world, spawns the player and fifteen bots, runs the zone, resolves
 * every bullet fired by anyone, and decides when the match is over.
 *
 * Three things here are worth knowing before reading it:
 *
 * **All bullets go through `resolveShot`.** Player and bot fire share one code path, one raycast
 * order, one damage-falloff call and one set of effects. Two hit-detection paths would be two sets of
 * bugs and — worse — two different *feels*, where the bots' bullets behave subtly unlike yours.
 *
 * **Deaths are detected by transition, not announced by the killer.** `reapDeaths` watches for
 * alive→dead each frame and routes every death through one place; `applyHit` records who did it on
 * the victim beforehand. The alternative — each damage source reporting its own kills — silently
 * loses the ones nobody thought to wire up, which is exactly what happens with zone damage: bots
 * apply it to themselves inside their own update, so a zone death reported that way is a death the
 * match never hears about.
 *
 * **The clock is the mood.** The match starts at 16:54 with the sun 18° up and advances the sky at
 * 0.00226 hours per real second, so a full ~416-second match ends around 17:50 with the sun a degree
 * off the horizon. That band is chosen by measurement, not taste — see `CLOCK_RATE` — and it is why
 * the zone's last ring closes exactly as the light goes. The zone closing and the light failing are
 * the same escalation, which is what the title refers to.
 *
 * The game is also playable without pointer lock: keyboard movement, firing and slot switching all
 * work unlocked, and mouse-look falls back to raw `clientX/Y` deltas. That is partly courtesy, and
 * partly because the automated check drives synthetic key events at an unlocked page, so anything
 * gated behind a click would be untestable.
 */
import {
  THREE, Engine, Input, attachInput, AssetKit, AudioKit, FXKit, SkySystem, NavGrid,
  CharacterController, WorldCollider, raycastEntities, hasLineOfSight, makeRandom,
  LoadingScreen, Screen, fmt,
} from './engine/index.js';
import { buildArena, spawnRing, ARENA } from './world.js';
import { Zone } from './zone.js';
import { spawnBots } from './bots.js';
import { NightfallHUD } from './hud.js';
import {
  WEAPONS, LOOT_WEAPONS, Weapon, RecoilSpring, buildViewModel, MUZZLE_LOCAL, HOLD, ADS_LIFT,
} from './weapons.js';

const BOT_COUNT = 15;
const SEED = 20260729;
// Benchmark checkpoint gate: which change turn this build represents (1..4, default = final).
// c1 = core combat, c2 = +loot/heal economy, c3 = +shrinking zone, c4 = zone lethality modified
// + endgame placement. build.py injects globalThis.__nightfallCheckpoint per golden package.
const CHECKPOINT = Number(globalThis.__nightfallCheckpoint ?? 4);
const HAS_LOOT = CHECKPOINT >= 2;
const HAS_ZONE = CHECKPOINT >= 3;
const ZONE_LETHAL = CHECKPOINT >= 4;   // c4 modify: zone damage doubled, no healing inside the wall
/**
 * The clock, in hours and in hours-per-real-second (`SkySystem.update`'s unit).
 *
 * Both numbers come off `tools/probe_hours.py` rather than out of my head, and the first draft of
 * them was wrong in an instructive way: I picked 18.05 as "golden hour" by reading the lighting ramp,
 * but the sun's elevation is `62° × sin(π·(hour−6)/12)`, which is *exactly zero at 18:00*. 18.05 is
 * already night. The measured playfield luma is the whole story:
 *
 *     16.90  luma 0.60      17.40  luma 0.44      17.70  luma 0.22
 *     18.00  luma 0.028     18.30  luma 0.012 and a *median* of 0.000
 *
 * An 8× fall in the eighteen game-minutes before 18:00, then a floor. So the match runs 16.9 → ~17.85
 * and stops short of the cliff: golden hour into deep dusk, dimming the whole way, still readable at
 * the end. The zone schedule sums to 388 s plus a 28 s first warning, so a full match is ~416 s and
 * 0.00226 h/s covers 0.94 hours of that band — the last ring closes right as the light gives out,
 * which is the fight the level is named for.
 */
const CLOCK_RATE = 0.00226;
const START_HOUR = 16.9;
/**
 * Vertical field of view — and it has to be read as *vertical*, which is the trap. `PerspectiveCamera.fov`
 * is the vertical angle, while every shooter that has ever exposed an FOV slider quotes the horizontal
 * one, so 74 sounds conservative next to PUBG's 80–103 and is in fact wider than any of them: at 16:9,
 * 74 vertical is `2·atan(tan(37°)·16/9)` = **106.5° horizontal**. The first screenshots show what that
 * costs — scrub at the frame edge sheared into diagonal streaks and a sidearm the size of a fire
 * extinguisher, both of them just the corner of a fish-eye doing what fish-eyes do.
 *
 * 62 vertical is 95° horizontal: still wide enough to see someone flanking you, no longer a lens.
 */
const BASE_FOV = 62;

/**
 * Tone-mapping exposure and the sky's environment intensity, at their daytime values.
 *
 * They live up here rather than inline because `NightLighting` lifts both at night and has to lift
 * them *from* these numbers. Written twice — once in the `Engine` options, once in the lift — they
 * would be a silent trap: change the Engine's and the night ramp keeps scaling the old value, so
 * daylight moves and dusk does not.
 *
 * 0.94 rather than the 1.02 the first pass used, because at 1.02 a golden-hour p95 measured 0.943 with
 * bloom thresholded at 0.80 — the white warehouse walls clipped and took their window frames with
 * them. Losing detail in the brightest 5% of the frame is a bad trade for a scene that is already
 * bright.
 */
const BASE_EXPOSURE = 0.94;
const BASE_ENV = 0.62;

const _v = new THREE.Vector3();
const _v2 = new THREE.Vector3();
const _dir = new THREE.Vector3();
const _muzzle = new THREE.Vector3();

/* ------------------------------------------------------------------------------------------------
 * Player
 * ---------------------------------------------------------------------------------------------- */

/**
 * The player as a combatant the bots can perceive and shoot.
 *
 * It deliberately exposes the same shape as `Bot` — `position` (at the feet), `velocity`, `alive`,
 * `radius`, `height`, `kills` — because `raycastEntities` and the bots' perception loop should not
 * have to know which kind of thing they are looking at.
 */
class Player {
  isPlayer = true;
  name = 'YOU';
  alive = true;
  kills = 0;
  radius = 0.38;
  height = 1.8;
  health = 100;
  maxHealth = 100;
  armour = 0;
  maxArmour = 100;
  meds = 2;

  // Per-frame state other code reads. Declared rather than lazily assigned: `eyeHeight - landDip`
  // runs on the first frame, and `undefined` there poisons the camera position with NaN for the rest
  // of the match — a bug that presents as a black screen with no error in the console.
  landDip = 0;
  stepDist = 0;
  wasGrounded = true;
  fallSpeed = 0;
  healing = 0;
  deathT = 0;
  dryFired = false;
  reported = false;
  shotsFired = 0;
  shotsHit = 0;
  lastAttacker = null;
  lastWeapon = null;
  lastHeadshot = false;

  constructor({collider, position, camera}) {
    this.controller = new CharacterController({
      collider, position, radius: this.radius, height: this.height,
      walkSpeed: 4.4, runSpeed: 7.2, crouchSpeed: 2.1, jumpSpeed: 6.2,
    });
    this.camera = camera;
    this.yaw = 0;
    this.pitch = 0;
    this.recoil = new RecoilSpring();

    // Slot 2 is the sidearm and is never empty: running out of options entirely is not interesting,
    // it is just a walk to a crate. Slots 0 and 1 are the loot ones.
    this.slots = [null, null, new Weapon('m9', {reserve: 60})];
    this.slot = 2;

    this.viewRoot = new THREE.Group();
    this.viewRoot.name = 'viewmodel_root';
    camera.add(this.viewRoot);

    // A light that exists only to make the gun readable, parented to the camera so it travels with it.
    //
    // Without it the viewmodel is a black slab in the corner of the screen for most of the match, and
    // for a legitimate reason: gunmetal at metalness 0.85 is almost entirely a mirror of the
    // environment probe, and a probe baked at dusk has nothing bright in it to mirror. Real shooters
    // all solve this, usually by rendering the viewmodel through a second camera with its own rig.
    //
    // The cheap version of that is a point light with a hard cutoff: `distance: 1.5` means the falloff
    // reaches exactly zero at 1.5 m, so it lights a gun held at 0.5 m and contributes literally
    // nothing to a world whose nearest surface — the ground, 1.7 m below the eye — is outside the
    // radius. One light, no second render pass, no layer bookkeeping.
    this.viewLight = new THREE.PointLight(0xfff0dc, 1.5, 1.5, 2);
    // Inboard, above, and roughly over the *middle* of the gun rather than behind it. Out at the gun's
    // own x it rakes the top and leaves the inward-facing flank — the side actually pointed at the
    // player — in shadow, which is the black-slab-with-a-bright-edge look. Sitting behind the breech
    // instead of over the length makes inverse-square do something silly: with the grip at 0.8 m and
    // the muzzle at 0.93 m the back of the gun renders 1.5× hotter than the front, so a dark polymer
    // grip reads as light grey while the barrel stays dim.
    this.viewLight.position.set(-0.02, 0.20, -0.30);
    this.viewLight.name = 'viewmodel_light';
    camera.add(this.viewLight);

    this.#viewModels = new Map();
    this.#equipView('m9');
  }

  #viewModels; #view = null; #viewId = null;
  #bobT = 0; #sway = new THREE.Vector2(); #lower = 0; #turnRate = new THREE.Vector2();

  get position() { return this.controller.position; }
  get velocity() { return this.controller.velocity; }
  get weapon() { return this.slots[this.slot] ?? this.slots[2]; }
  get speedXZ() { return this.controller.speed; }

  /** Where a bullet leaves from. Eye height, not the viewmodel's barrel: the viewmodel is cosmetic
   *  and sits 20 cm right of the camera, so firing from it makes shots miss what the crosshair is on. */
  eye(out = new THREE.Vector3()) {
    return out.set(this.position.x, this.position.y + this.controller.eyeHeight, this.position.z);
  }

  /** Forward from yaw/pitch including the current recoil offset — the true bullet direction. */
  aimDirection(out = new THREE.Vector3()) {
    const yaw = this.yaw + this.recoil.yaw;
    const pitch = this.pitch + this.recoil.pitch;
    const cp = Math.cos(pitch);
    return out.set(-Math.sin(yaw) * cp, Math.sin(pitch), -Math.cos(yaw) * cp).normalize();
  }

  selectSlot(i) {
    if (i === this.slot || !this.slots[i]) return false;
    this.slot = i;
    this.#equipView(this.slots[i].id);
    return true;
  }

  /**
   * Put a weapon in the first free loot slot, or replace the held one.
   * @returns {string|null} the id of the weapon this displaced, so the caller can drop it
   */
  pickUp(id, reserve = 60) {
    const existing = this.slots.findIndex((s) => s && s.id === id);
    if (existing >= 0) {
      this.slots[existing].addAmmo(reserve);
      return null;
    }
    let target = this.slots[0] ? (this.slots[1] ? null : 1) : 0;
    let dropped = null;
    if (target === null) {
      target = this.slot === 2 ? 0 : this.slot;    // never replace the sidearm
      dropped = this.slots[target].id;
    }
    this.slots[target] = new Weapon(id, {reserve});
    this.slot = target;
    this.#equipView(id);
    return dropped;
  }

  /**
   * Viewmodels are built lazily and cached, then shown/hidden. Rebuilding on every switch would
   * allocate geometry mid-fight, which is exactly when a GC pause is least welcome.
   */
  #equipView(id) {
    if (this.#viewId === id) return;
    if (this.#view) this.#view.visible = false;
    let vm = this.#viewModels.get(id);
    if (!vm) {
      vm = buildViewModel(id);
      this.#viewModels.set(id, vm);
      this.viewRoot.add(vm);
    }
    vm.visible = true;
    this.#view = vm;
    this.#viewId = id;
  }

  noteTurn(dx, dy) { this.#turnRate.set(dx, dy); }

  /**
   * Place the viewmodel: hip or sights, plus bob, sway and a lower-near-wall nudge.
   *
   * Sway is the detail that matters most. The gun lagging behind the camera by a few degrees is what
   * makes a first-person weapon feel like an object being carried rather than a decal on the screen,
   * and it costs one exponential blend per frame.
   */
  updateViewModel(dt, collider) {
    if (!this.#view) return;
    const w = this.weapon;
    const ads = w.ads;

    this.#bobT += dt * this.speedXZ * 1.9;
    const bobAmp = (1 - ads * 0.85) * Math.min(1, this.speedXZ / 6) * 0.016;
    const bobX = Math.cos(this.#bobT) * bobAmp;
    const bobY = Math.abs(Math.sin(this.#bobT)) * -bobAmp * 1.4;

    // Sway follows the *rate* of turn, not the absolute angle, so it settles when you stop moving
    // the mouse instead of permanently offsetting the gun.
    const swayX = THREE.MathUtils.clamp(-this.#turnRate.x * 0.024, -0.05, 0.05) * (1 - ads * 0.7);
    const swayY = THREE.MathUtils.clamp(-this.#turnRate.y * 0.020, -0.04, 0.04) * (1 - ads * 0.7);
    const k = 1 - Math.exp(-11 * dt);
    this.#sway.x += (swayX - this.#sway.x) * k;
    this.#sway.y += (swayY - this.#sway.y) * k;

    // Lower the gun when a wall is close, so the barrel does not poke through it.
    this.eye(_v);
    this.aimDirection(_dir);
    const wall = collider.raycast(_v, _dir, 1.1);
    const wantLower = wall ? THREE.MathUtils.clamp(1 - (wall.distance - 0.45) / 0.55, 0, 1) : 0;
    this.#lower += (wantLower * (1 - ads) - this.#lower) * (1 - Math.exp(-14 * dt));

    const hip = HOLD.hip, aim = HOLD.ads;
    const lift = ADS_LIFT[w.id] ?? 0;
    this.#view.position.set(
      THREE.MathUtils.lerp(hip.x, aim.x, ads) + bobX + this.#sway.x,
      THREE.MathUtils.lerp(hip.y, aim.y + lift, ads) + bobY + this.#sway.y - this.#lower * 0.22,
      THREE.MathUtils.lerp(hip.z, aim.z, ads));
    // The hip-fire cant, and it is the difference between "a gun" and "a box". A viewmodel held
    // square to the camera shows the player the *back* of the slide — one rectangle, no profile —
    // which is exactly how the M9 read on screen before this: a grey slab with a tube stuck on it.
    // 0.17 rad of yaw (~10°) swings the muzzle inboard so the right flank comes into view, and 0.07
    // of roll drops the muzzle a touch; between them the slide, grip and magazine separate into three
    // planes at three brightnesses. Both fall to zero as `ads` rises, because aiming has to put the
    // sights back on the camera axis.
    this.#view.rotation.set(
      this.#sway.y * 1.6 - this.#lower * 0.95,
      -this.#sway.x * 2.2 + (1 - ads) * 0.17,
      this.#sway.x * 1.1 + (1 - ads) * 0.07);
    // Recoil pushes the model back and up as well as kicking the camera; without it the gun looks
    // welded to the view while the world jumps around behind it.
    this.#view.position.z += this.recoil.pitch * 1.7;
    this.#view.rotation.x -= this.recoil.pitch * 2.4;
  }

  /** Muzzle in world space, for the flash. */
  muzzleWorld(out = new THREE.Vector3()) {
    const local = MUZZLE_LOCAL[this.weapon.id] ?? MUZZLE_LOCAL.ak;
    return this.#view
      ? out.copy(local).applyMatrix4(this.#view.matrixWorld)
      : this.eye(out);
  }

  /**
   * @returns {number} damage actually taken, after armour
   */
  applyDamage(amount) {
    if (!this.alive) return 0;
    // Armour eats 55% and wears down at half rate: a plate is a meaningful pickup without making an
    // armoured player twice as hard to kill.
    if (this.armour > 0) {
      const absorbed = Math.min(this.armour, amount * 0.55);
      this.armour -= absorbed * 0.5;
      amount -= absorbed;
    }
    this.health -= amount;
    if (this.health <= 0) { this.health = 0; this.alive = false; }
    return amount;
  }

  dispose() {
    for (const vm of this.#viewModels.values()) {
      vm.traverse((o) => { o.geometry?.dispose(); });
      vm.removeFromParent();
    }
    this.viewRoot.removeFromParent();
    this.viewLight.removeFromParent();
    this.viewLight.dispose();
  }
}

/* ------------------------------------------------------------------------------------------------
 * Loot
 * ---------------------------------------------------------------------------------------------- */

/**
 * Loot crates: one instanced box per kind, plus a floating glyph so they read from distance.
 *
 * Crates are *not* random per pickup — each one's contents are decided at spawn from the seeded rng,
 * so a given seed lays out the same match every time. That makes the game debuggable, which matters
 * more here than the illusion of freshness.
 */
class LootSystem {
  constructor({scene, rng, collider, nav, count = 58}) {
    this.items = [];
    this.scene = scene;

    const crateGeo = new THREE.BoxGeometry(0.72, 0.5, 0.52);
    const mats = {
      weapon: new THREE.MeshStandardMaterial({
        color: 0x2c3542, roughness: 0.55, metalness: 0.45,
        emissive: 0x1d3a52, emissiveIntensity: 0.7}),
      ammo: new THREE.MeshStandardMaterial({
        color: 0x3a3324, roughness: 0.72, metalness: 0.2,
        emissive: 0x4a3a10, emissiveIntensity: 0.5}),
      armour: new THREE.MeshStandardMaterial({
        color: 0x24382c, roughness: 0.5, metalness: 0.3,
        emissive: 0x115a2c, emissiveIntensity: 0.8}),
      med: new THREE.MeshStandardMaterial({
        color: 0x3d2228, roughness: 0.5, metalness: 0.2,
        emissive: 0x8a1220, emissiveIntensity: 0.9}),
    };
    // Sized with headroom for drops from deaths, then never resized: an InstancedMesh cannot grow,
    // and every combatant drops at least one crate.
    const cap = count + BOT_COUNT * 2 + 8;
    this.#meshes = {};
    for (const kind of Object.keys(mats)) {
      const m = new THREE.InstancedMesh(crateGeo, mats[kind], cap);
      m.name = `loot_${kind}`;
      m.castShadow = true;
      m.count = 0;
      m.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
      m.frustumCulled = false;   // the set changes on every drop; a stale bounding sphere culls survivors
      scene.add(m);
      this.#meshes[kind] = m;
    }

    // A crate you cannot see is a crate you never pick up, so each gets a small always-visible
    // billboard. They share one material per kind, so this is four extra draw calls, not sixty.
    this.#glyphGeo = new THREE.PlaneGeometry(0.42, 0.42);
    this.#glyphs = new THREE.Group();
    this.#glyphs.name = 'loot_glyphs';
    scene.add(this.#glyphs);

    const kinds = ['weapon', 'weapon', 'weapon', 'ammo', 'ammo', 'armour', 'med', 'med'];
    for (let i = 0; i < count; i++) {
      const p = nav.randomPoint(null, Infinity, new THREE.Vector3());
      if (!p) continue;
      // Nudge off the exact cell centre so crates do not sit in a visible grid.
      p.x += (rng() - 0.5) * 1.4;
      p.z += (rng() - 0.5) * 1.4;
      p.y = (collider.groundHeight(p.x, p.z, 30, 60) ?? 0) + 0.26;

      const kind = kinds[Math.floor(rng() * kinds.length)];
      this.#add({
        kind,
        position: p,
        yaw: rng() * Math.PI * 2,
        weapon: kind === 'weapon' ? LOOT_WEAPONS[Math.floor(rng() * LOOT_WEAPONS.length)] : null,
        amount: kind === 'ammo' ? 30 + Math.floor(rng() * 60) : kind === 'armour' ? 50 : 1,
      });
    }
    this.#rebuild();
  }

  #meshes; #glyphs; #glyphGeo; #t = 0;

  #add({kind, position, yaw = 0, weapon = null, amount = 1}) {
    const item = {kind, position, yaw, weapon, amount, taken: false, glyph: null};
    const glyph = new THREE.Mesh(this.#glyphGeo, glyphMaterial(kind));
    glyph.position.copy(position).setY(position.y + 0.78);
    glyph.userData.item = item;
    item.glyph = glyph;
    this.#glyphs.add(glyph);
    this.items.push(item);
    return item;
  }

  /** Rewrite every instance matrix. Called on spawn and whenever an item is taken or dropped. */
  #rebuild() {
    const m4 = new THREE.Matrix4();
    const q = new THREE.Quaternion();
    const s = new THREE.Vector3(1, 1, 1);
    const up = new THREE.Vector3(0, 1, 0);
    for (const mesh of Object.values(this.#meshes)) mesh.count = 0;
    for (const item of this.items) {
      if (item.taken) continue;
      const mesh = this.#meshes[item.kind];
      if (mesh.count >= mesh.instanceMatrix.count) continue;
      q.setFromAxisAngle(up, item.yaw);
      m4.compose(item.position, q, s);
      mesh.setMatrixAt(mesh.count++, m4);
    }
    for (const mesh of Object.values(this.#meshes)) mesh.instanceMatrix.needsUpdate = true;
  }

  /** Billboard and bob the glyphs. @param {THREE.Camera} camera */
  update(dt, camera) {
    this.#t += dt;
    for (const child of this.#glyphs.children) {
      if (!child.visible) continue;
      child.quaternion.copy(camera.quaternion);
      child.position.y = child.userData.item.position.y + 0.78 + Math.sin(this.#t * 2 + child.id) * 0.05;
    }
  }

  /** Nearest untaken item within `range`, or null. */
  nearest(position, range = 2.3) {
    let best = null, bestD = range * range;
    for (const item of this.items) {
      if (item.taken) continue;
      const dx = item.position.x - position.x;
      const dy = item.position.y - position.y;
      const dz = item.position.z - position.z;
      // Vertical distance is discounted: a crate on the ground should be reachable from a stance
      // that puts your eyes 1.6 m above it.
      const d = dx * dx + dy * dy * 0.4 + dz * dz;
      if (d < bestD) { bestD = d; best = item; }
    }
    return best;
  }

  take(item) {
    if (item.taken) return false;
    item.taken = true;
    item.glyph.visible = false;
    this.#rebuild();
    return true;
  }

  /** Drop loot back into the world where someone died. */
  drop(kind, position, weaponId = null, amount = 1) {
    const p = position.clone();
    p.y += 0.26;
    const item = this.#add({kind, position: p, weapon: weaponId, amount});
    this.#rebuild();
    return item;
  }
}

const _glyphCache = new Map();
/** Canvas glyph per loot kind, cached: every crate of a kind shares one material. */
function glyphMaterial(kind) {
  if (_glyphCache.has(kind)) return _glyphCache.get(kind);
  const cv = document.createElement('canvas');
  cv.width = cv.height = 64;
  const ctx = cv.getContext('2d');
  const {glyph, color} = {
    weapon: {glyph: '▓', color: '#7fc8ff'},
    ammo: {glyph: '●●', color: '#ffc75a'},
    armour: {glyph: '⬢', color: '#5fe08a'},
    med: {glyph: '✚', color: '#ff6b7a'},
  }[kind];
  ctx.fillStyle = color;
  ctx.font = 'bold 40px system-ui, sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.shadowColor = color;
  ctx.shadowBlur = 14;
  ctx.fillText(glyph, 32, 34);
  const tex = new THREE.CanvasTexture(cv);
  tex.colorSpace = THREE.SRGBColorSpace;
  const mat = new THREE.MeshBasicMaterial({
    map: tex, transparent: true, depthWrite: false,
    blending: THREE.AdditiveBlending, opacity: 0.95,
  });
  _glyphCache.set(kind, mat);
  return mat;
}

/* ------------------------------------------------------------------------------------------------
 * Night lighting
 * ---------------------------------------------------------------------------------------------- */

/**
 * A moon, and the night ambient floor. This is the fix for a measured problem, not a mood tweak.
 *
 * `probe_hours.py` over 16:30 → 21:00 shows mean playfield luma falling 0.69 → 0.011 and, from 18:30
 * on, a *median* of exactly 0.000 — more than half the playfield rendering pure black. The cause is
 * structural rather than a matter of intensities: `SkySystem` positions its key light at
 * `sunDirection × distance`, so once the sun sets the scene's only directional light is **underground**.
 * Every up-facing surface gets N·L < 0 and receives nothing at all, which is why the ramp's
 * deliberately-cool 0.30 sub-horizon intensity buys nothing — it is spent lighting the undersides of
 * containers from below.
 *
 * So: a second directional light that lives above the horizon and fades in as the sun leaves, plus a
 * lift on the environment probe for ambient fill. The moon does not cast shadows. A second 2048²
 * shadow pass over fifteen skinned soldiers is a real cost, and moonlight shadows are so soft that
 * the honest way to render them is not to.
 *
 * Which lever does what, since all three are doing different work:
 *   moon      shape. Without a key light above the horizon, containers are silhouettes with no faces
 *             and you cannot tell a wall from a gap.
 *   env       fill. Lifts the shadow side off the floor so the ground reads as a surface.
 *   exposure  the last stop, kept small. It lifts the black point too, so leaning on it greys the
 *             image and undoes the reason for having a night at all.
 */
class NightLighting {
  constructor(engine, {baseEnv, baseExposure}) {
    this.engine = engine;
    this.baseEnv = baseEnv;
    this.baseExposure = baseExposure;
    this.moon = new THREE.DirectionalLight(0x9fb8ea, 0);
    this.moon.name = 'moonlight';
    engine.scene.add(this.moon);
  }

  update(sky) {
    const n = sky.nightFactor;
    // Opposite the sun in azimuth so it is not a second sun, and always *above* the horizon — the
    // whole point of the light. `abs(sunY)` means it climbs as the sun sinks.
    this.moon.position.set(
      -sky.sunDirection.x * 210,
      Math.abs(sky.sunDirection.y) * 150 + 95,
      -sky.sunDirection.z * 210);
    this.moon.intensity = 0.85 * n;
    this.engine.scene.environmentIntensity = this.baseEnv * (1 + 3.2 * n);
    this.engine.renderer.toneMappingExposure = this.baseExposure * (1 + 0.3 * n);
  }
}

/* ------------------------------------------------------------------------------------------------
 * Boot
 * ---------------------------------------------------------------------------------------------- */

async function boot() {
  const loading = new LoadingScreen({
    title: 'OPERATION NIGHTFALL',
    subtitle: 'Coastal freight yard · 16 operators · last one standing',
    accent: '#ffb347',
    tips: [
      '<b>Right mouse</b> to aim down sights — the cone collapses and the crosshair tells you so.',
      'Recoil is a <b>pattern</b>, not noise. Pull down against it and a burst stays on target.',
      'The <b>dashed circle</b> on the map is the next safe zone. Go there before the wall moves.',
      'A bot caught reloading is a free kill — they use the same magazines you do.',
      '<b>F</b> uses a medkit. It takes two seconds, so pick your moment.',
      'The shotgun ends an argument at four metres and loses at fifteen.',
    ],
  });

  const engine = new Engine({
    fov: BASE_FOV, near: 0.06, far: 900, shadows: 'high',
    bloom: true, bloomStrength: 0.30, bloomThreshold: 0.80,
    vignette: true, exposure: BASE_EXPOSURE,
  });
  // The camera must be in the scene graph or the viewmodel parented to it is never rendered.
  engine.scene.add(engine.camera);

  const assets = new AssetKit();
  assets.onProgress((done, total, label) => {
    loading.setProgress(0.05 + 0.5 * (total ? done / total : 0), label ? shortLabel(label) : 'loading');
  });

  const audio = new AudioKit({volume: 0.75});
  const input = new Input({canvas: engine.renderer.domElement});
  attachInput(engine, input);
  input.bindAll({
    fire: ['Mouse0', 'KeyJ'], aim: ['Mouse1'], reload: ['KeyR'], sprint: ['ShiftLeft', 'ShiftRight'],
    jump: ['Space'], crouch: ['ControlLeft', 'KeyC'], interact: ['KeyE'], heal: ['KeyF'],
    slot1: ['Digit1'], slot2: ['Digit2'], slot3: ['Digit3'], swap: ['KeyQ'],
  });

  const rng = makeRandom(SEED);

  // ---- world ----
  const collider = new WorldCollider();
  const world = await buildArena({
    engine, collider, assets, seed: SEED,
    progress: (label, r) => loading.setProgress(0.55 + 0.22 * r, label),
  });

  const sky = new SkySystem(engine, {
    hour: START_HOUR, turbidity: 7.5, rayleigh: 2.4, clouds: true, cloudCoverage: 0.34,
    stars: true, starCount: 2200, tintFog: true, envIntensity: BASE_ENV, sunDistance: 190,
  });
  const night = new NightLighting(engine, {baseEnv: BASE_ENV, baseExposure: BASE_EXPOSURE});

  const fx = new FXKit(engine, {maxParticles: 2600, decals: 220, lights: 6});

  loading.setProgress(0.80, 'building navigation');
  // 2.2 m cells over a 340 m yard is 155² ≈ 24k cells: fine enough that a bot can path down a 1.4 m
  // gap between two containers, coarse enough to A* across in well under a millisecond.
  const navBounds = new THREE.Box3(
    new THREE.Vector3(-ARENA + 2, 0, -ARENA + 2),
    new THREE.Vector3(ARENA - 2, 0, ARENA - 2));
  const nav = new NavGrid({
    bounds: navBounds, cell: 2.2, rng,
    blockedFn: rasteriseObstacles(collider, navBounds, 2.2),
  });

  loading.setProgress(0.86, 'inserting operators');
  const spawns = spawnRing(BOT_COUNT + 1, ARENA * 0.72, collider, rng);
  const player = new Player({collider, position: spawns[0], camera: engine.camera});
  // Face the middle of the yard, so the first thing on screen is the map rather than the fence.
  // Our forward is (-sin yaw, -cos yaw), so looking at the origin from p means yaw = atan2(p.x, p.z).
  player.yaw = Math.atan2(spawns[0].x, spawns[0].z);

  const bots = await spawnBots({
    assets, count: BOT_COUNT, positions: spawns.slice(1), rng, scene: engine.scene,
    progress: (r) => loading.setProgress(0.86 + 0.1 * r, 'inserting operators'),
  });

  const zone = new Zone({scene: engine.scene, radius: ARENA * 0.95, arena: ARENA, rng, firstWarn: 28});
  if (!HAS_ZONE) {
    // Pre-c3 checkpoints: no wall, no zone pressure. Freeze the object in place rather than
    // branching every consumer — bots read zone.distanceOutside/damage and must see "always safe".
    zone.mesh.visible = false;
    zone.update = () => null;
    zone.damage = () => 0;
    zone.distanceOutside = () => 0;
  }
  const loot = new LootSystem({scene: engine.scene, rng, collider, nav, count: HAS_LOOT ? 62 : 0});

  loading.setProgress(0.97, 'calibrating optics');
  const hud = new NightfallHUD({arena: ARENA, world});

  /* ---- the game object: the ctx bots read, and the state the HUD renders ---- */
  const game = {
    engine, input, audio, fx, sky, zone, nav, collider, loot, hud, world,
    player, bots, rng,
    combatants: [player, ...bots],
    claimedCover: new Set(),
    coverPoints: world.coverPoints,
    camera: engine.camera,
    elapsed: 0,
    dt: 1 / 60,
    aliveCount: BOT_COUNT + 1,
    prompt: null,
    over: false,
    placement: 0,
    resolveShot: (shot) => resolveShot(game, shot),
    onFootstep: (bot) => {
      // Spatial, so a bot flanking you is audible before it is visible. 'concrete' vs 'dirt' are
      // real `STEPS` keys — the yard is gravel over hardstanding, and a run lands hard enough to
      // ring it while a walk just scuffs the loose top layer. An invented key like 'gravel' would
      // fall back to concrete silently and make both sound identical.
      audio.footstep(bot.speedXZ > 4 ? 'concrete' : 'dirt', {position: bot.position, gain: 0.5});
    },
  };

  hud.track(player, {color: '#ffb347', shape: 'arrow', size: 6});
  // Bots appear on the map only as contacts the player has actually seen — a full radar would remove
  // the whole point of a battle royale. `updateContacts` decides visibility each frame.
  for (const bot of bots) {
    bot.blip = {position: bot.position.clone(), visible: false};
    bot.contactAge = 99;
    bot.reported = false;
    hud.track(bot.blip, {color: '#ff5b4d', shape: 'triangle', size: 4});
  }

  window.__game = game;
  publishState(game);

  await loading.done();

  engine.renderer.domElement.addEventListener('mousedown', () => {
    if (!input.locked && !game.over) input.requestLock();
  });
  input.on('unlock', () => {
    if (!game.over) hud.toast('mouse released — <b>click</b> to re-capture');
  });

  engine.onUpdate((dt) => {
    game.dt = dt;
    if (!game.over) game.elapsed += dt;

    updateLook(game, dt);
    updatePlayer(game, dt);
    updateBots(game, dt);
    reapDeaths(game);
    updateZone(game, dt);
    updateContacts(game);

    // `frozen` is set by tools/probe_hours.py, which steps the sky by hand to measure how playable
    // each time of day is. Advancing the clock underneath it would move the sky between the setHour
    // call and the screenshot, and every measurement would be of a slightly different sky.
    sky.update(dt, game.over || game.frozen ? 0 : CLOCK_RATE);
    // After `sky.update`, never before. `setHour` rewrites `scene.environmentIntensity` on every call
    // — the PMREM path bakes time of day into the probe's pixels and keeps the multiplier flat — so a
    // night lift applied ahead of it is overwritten in the same frame it is set.
    night.update(sky);
    world.lamps.update(engine.camera.position, sky.nightFactor);
    loot.update(dt, engine.camera);
    fx.update(dt);
    hud.update(game);

    audio.setListener(engine.camera.position, engine.camera.getWorldDirection(_v2));
    publishState(game);
  });

  engine.start();
  hud.banner('OPERATION NIGHTFALL', {ttl: 2600, color: '#ffb347'});
  hud.toast('<b>WASD</b> move · <b>Shift</b> sprint · <b>Mouse</b> fire/aim · <b>E</b> loot · <b>R</b> reload · <b>F</b> heal',
            {ttl: 6000});
  audio.musicBed('tension');
  return game;
}

/* ------------------------------------------------------------------------------------------------
 * Per-frame systems
 * ---------------------------------------------------------------------------------------------- */

/** Mouse look, the recoil spring, camera shake and the ADS fov blend. */
function updateLook(game, dt) {
  const {player, input, engine} = game;
  if (player.alive && !game.over) {
    // Sensitivity scales with fov, so aiming down a 26° scope is not three times as fast as hip-firing.
    const sens = 0.0022 * (engine.camera.fov / BASE_FOV);
    const dx = input.mouse.dx, dy = input.mouse.dy;
    player.yaw -= dx * sens;
    player.pitch = THREE.MathUtils.clamp(player.pitch - dy * sens, -1.45, 1.45);
    player.noteTurn(dx, dy);
  }

  player.recoil.update(dt, player.weapon.spec.kickRecover);

  if (!player.alive) return;   // the death cam owns the camera from here

  // Shake is applied as a rotation, not a translation: translating the camera is how you end up
  // inside a container looking out through its wall.
  const shake = engine.shake;
  const sx = shake * 0.035 * (Math.random() - 0.5);
  const sy = shake * 0.035 * (Math.random() - 0.5);
  const cam = engine.camera;
  cam.rotation.order = 'YXZ';
  cam.rotation.y = player.yaw + player.recoil.yaw + sx;
  cam.rotation.x = player.pitch + player.recoil.pitch + sy;
  // A touch of roll while strafing: barely perceptible, and a lot of what makes movement feel
  // physical rather than like a camera on rails.
  const strafe = player.velocity.x * -Math.cos(player.yaw) + player.velocity.z * Math.sin(player.yaw);
  cam.rotation.z = THREE.MathUtils.clamp(strafe * 0.0055, -0.035, 0.035) + shake * 0.02 * sx;

  const wantFov = player.weapon.fovFrom(BASE_FOV);
  if (Math.abs(cam.fov - wantFov) > 0.01) {
    cam.fov = wantFov;
    cam.updateProjectionMatrix();
  }
}

function updatePlayer(game, dt) {
  const {player, input, collider, zone, audio, hud, engine} = game;
  const w = player.weapon;

  if (!player.alive) { updateDeathCam(game, dt); return; }

  // ---- movement ----
  const mv = input.moveVector();
  _v.set(0, 0, 0);
  if (mv.x || mv.y) {
    // forward = (-sin yaw, -cos yaw), right = (cos yaw, -sin yaw)
    const cos = Math.cos(player.yaw), sin = Math.sin(player.yaw);
    _v.x = -sin * mv.y + cos * mv.x;
    _v.z = -cos * mv.y - sin * mv.x;
  }
  const aiming = input.action('aim') && !w.busy;
  const sprint = input.action('sprint') && !aiming && mv.y > 0.1;
  player.controller.update(dt, _v, {
    sprint, crouch: input.action('crouch'), jump: input.action('jump'),
  });

  // Landing dip is set from the fall speed captured *last* frame, because the controller has already
  // zeroed velocity.y by the time `grounded` flips true.
  if (player.controller.grounded && !player.wasGrounded && player.fallSpeed < -5.5) {
    player.landDip = Math.min(0.22, -player.fallSpeed * 0.018);
    audio.footstep('concrete', {gain: 0.9});
    engine.addShake(Math.min(0.2, -player.fallSpeed * 0.012), 0.25);
  }
  engine.camera.position.set(
    player.position.x,
    player.position.y + player.controller.eyeHeight - player.landDip,
    player.position.z);
  player.landDip = Math.max(0, player.landDip - dt * 1.4);
  player.wasGrounded = player.controller.grounded;
  player.fallSpeed = player.velocity.y;

  // Footsteps on a distance-travelled timer rather than a clock, so sprinting steps faster for free.
  player.stepDist += player.speedXZ * dt;
  const stride = sprint ? 2.05 : player.controller.crouching ? 3.2 : 1.6;
  if (player.controller.grounded && player.stepDist > stride) {
    player.stepDist = 0;
    audio.footstep(sprint ? 'concrete' : 'dirt',
                   {gain: player.controller.crouching ? 0.18 : sprint ? 0.5 : 0.34});
  }

  // ---- weapon ----
  if (w.update(dt, {aiming, moveSpeed: player.speedXZ, maxSpeed: 7.2})) audio.boltCycle({gain: 0.5});
  if (input.actionPressed('reload') && w.reload()) audio.magClick({gain: 0.4});
  for (let i = 0; i < 3; i++) {
    if (input.actionPressed(`slot${i + 1}`) && player.selectSlot(i)) audio.boltCycle({gain: 0.35});
  }
  if (input.actionPressed('swap')) {
    // Q cycles the two loot slots, which is the switch you actually make mid-fight.
    const next = player.slot === 0 && player.slots[1] ? 1 : 0;
    if (player.selectSlot(next)) audio.boltCycle({gain: 0.35});
  }

  // Edge-latch the trigger as well as the held state: a synthetic click can begin and end
  // between two frames, and the arena input contract says a discrete click must still fire.
  const triggerDown = (input.action('fire') || input.actionPressed('fire')) && !game.over;
  if (w.canFire(triggerDown)) {
    firePlayer(game);
  } else if (triggerDown && w.empty && !w.busy && !player.dryFired) {
    // Dry fire once per trigger pull rather than at the fire rate, then start the reload for them.
    player.dryFired = true;
    audio.dryFire({gain: 0.5});
    w.reload();
  }
  if (!triggerDown) player.dryFired = false;
  w.noteTrigger(triggerDown);

  player.updateViewModel(dt, collider);

  // ---- healing ----
  if (HAS_LOOT) {
    const healBlocked = ZONE_LETHAL && zone.distanceOutside(player.position) > 0;
    // The channel starts whenever F is held with a medkit in reserve — even at full health —
    // so the bar is always demonstrable; the kit is only consumed (and health restored) when
    // the channel completes while actually hurt. Outside the hardened zone, channeling is blocked.
    if (input.action('heal') && player.meds > 0 && !healBlocked) {
      player.healing += dt;
      if (player.healing >= 2) {
        player.healing = 0;
        if (player.health < player.maxHealth) {
          player.meds--;
          player.health = Math.min(player.maxHealth, player.health + 32);
          audio.pickup({gain: 0.5});
          hud.toast('medkit used');
        }
      }
    } else {
      player.healing = 0;
      if (healBlocked && input.action('heal')) hud.toast('cannot heal outside the zone');
    }
  }

  // ---- looting ----
  if (HAS_LOOT) {
    const item = game.loot.nearest(player.position, 2.4);
    game.prompt = item ? lootPrompt(item)
      : player.healing > 0 ? `healing… ${Math.round((player.healing / 2) * 100)}%`
      : null;
    if (item && input.actionPressed('interact')) takeLoot(game, item);
  } else {
    game.prompt = null;
  }

  // ---- zone ----
  if (HAS_ZONE) {
    const zd = zone.damage(player.position, dt) * (ZONE_LETHAL ? 2 : 1);
    if (zd > 0) {
      player.applyDamage(zd);
      // The zone has no direction, so it gets an occasional random-bearing pulse rather than an arc
      // that would falsely point somewhere.
      if (Math.random() < dt * 3) hud.tookDamage(Math.random() * Math.PI * 2, 0.3);
    }
  }
}

/** Third-person orbit after death: the last thing a player sees should tell them what happened. */
function updateDeathCam(game, dt) {
  const {player, engine} = game;
  player.deathT += dt;
  const t = Math.min(1, player.deathT / 2.2);
  const ease = t * t * (3 - 2 * t);
  const angle = player.yaw + ease * 0.7;
  const dist = 1.2 + ease * 5.5;
  engine.camera.position.set(
    player.position.x + Math.sin(angle) * dist,
    player.position.y + 1.5 + ease * 3.4,
    player.position.z + Math.cos(angle) * dist);
  engine.camera.rotation.order = 'YXZ';
  engine.camera.rotation.set(-0.35 * ease, angle + Math.PI, 0);
}

function updateBots(game, dt) {
  for (const bot of game.bots) {
    if (bot.alive) bot.update(dt, game);
    else if (bot.deathTime < 1) bot.updateDead(dt);
  }
}

/**
 * Route every death through one place, by watching for the alive→dead transition.
 *
 * This is deliberately not "each damage source announces its kill". Bots apply zone damage to
 * themselves inside their own update and discard the result, so a zone death reported that way is a
 * death the match never hears about: no killfeed line, no alive count change, no body cleanup, and a
 * final circle that fills up with corpses nobody counted. Polling sixteen booleans a frame is free,
 * and it cannot be forgotten by whatever damage source gets added next.
 */
function reapDeaths(game) {
  for (const bot of game.bots) {
    if (bot.alive || bot.reported) continue;
    bot.reported = true;
    onDeath(game, bot);
  }
  if (!game.player.alive && !game.player.reported) {
    game.player.reported = true;
    onPlayerDeath(game);
  }
}

function updateZone(game, dt) {
  if (!HAS_ZONE) return;
  const {zone, hud, audio} = game;
  const event = zone.update(dt, game.elapsed);
  if (event === 'closing') {
    hud.banner('THE ZONE IS CLOSING', {ttl: 2200, color: '#7fb8ff'});
    audio.alarm({gain: 0.28});
  } else if (event === 'warn') {
    hud.toast(`zone <b>${zone.phase + 1}</b> marked — <b>${fmt.time(zone.timer)}</b> to move`);
    audio.ui('countdown', {gain: 0.22});
  } else if (event === 'done') {
    hud.banner('FINAL CIRCLE', {ttl: 2600, color: '#ff8a4d'});
  }
}

/**
 * Decide which bots are on the minimap.
 *
 * A contact appears when the player has line of sight to it and lingers for three seconds after
 * losing it. That lag is the whole feature: a blip that vanishes the instant someone steps behind a
 * container tells you nothing, and a blip that never vanishes tells you everything.
 */
function updateContacts(game) {
  const {player, bots, collider} = game;
  player.eye(_v);
  for (const bot of bots) {
    if (!bot.alive) {
      if (bot.blip.visible) { bot.blip.visible = false; bot.blip.position.set(1e6, 0, 1e6); }
      continue;
    }
    let seen = false;
    if (bot.position.distanceToSquared(player.position) < 170 * 170) {
      _v2.set(bot.position.x, bot.position.y + 1.4, bot.position.z);
      seen = hasLineOfSight(collider, _v, _v2, 0.3);
    }
    if (seen) {
      bot.contactAge = 0;
      bot.blip.position.copy(bot.position);
      bot.blip.visible = true;
    } else {
      bot.contactAge += game.dt;
      if (bot.contactAge > 3 && bot.blip.visible) {
        bot.blip.visible = false;
        bot.blip.position.set(1e6, 0, 1e6);   // off-map, so the Minimap culls it too
      }
    }
  }
}

/* ------------------------------------------------------------------------------------------------
 * Shooting
 * ---------------------------------------------------------------------------------------------- */

function firePlayer(game) {
  const {player, audio, fx, engine, bots} = game;
  const w = player.weapon;
  player.aimDirection(_dir);
  player.eye(_v);

  const shot = w.fire(_dir, Math.random);
  player.shotsFired++;
  player.recoil.add(shot.recoil[0], shot.recoil[1]);
  engine.addShake(w.spec.shake, 0.22);

  // Flash from the viewmodel's barrel (cosmetic); bullets from the eye (correct).
  player.muzzleWorld(_muzzle);
  fx.muzzleFlash(_muzzle, _dir, {scale: 0.7 + w.spec.shake * 1.6});
  fx.flashLight(_muzzle, {intensity: 2.6 + w.spec.shake * 6, ttl: 0.055});
  audio.gunshot(w.spec.sound, {gain: 0.85});

  resolveShot(game, {shooter: player, weapon: w, origin: _v.clone(), dirs: shot.dirs, fromPlayer: true});

  // Every bot within earshot now knows roughly where you are. This is the counterweight to the
  // shotgun and the DMR both being strong: firing is loud.
  for (const bot of bots) if (bot.alive) bot.hear(player.position, 1);
}

/**
 * Trace every pellet of one shot and apply its consequences.
 *
 * Order matters: the world raycast runs first to get a wall distance, then entities are traced only
 * as far as that wall, so anything behind cover is already excluded. Doing it the other way round
 * lets you shoot through a container at someone standing behind it, which is the single most
 * infuriating bug a shooter can have.
 */
function resolveShot(game, {shooter, weapon, origin, dirs, fromPlayer = false}) {
  const {collider, fx, audio, combatants} = game;
  const maxRange = weapon.spec.range * 3;
  const every = weapon.spec.tracerEvery;
  // Cadence is per shot, not per pellet: `tracerEvery: 2` means every second shot draws one, and a
  // shotgun's nine pellets should not each get a vote.
  const tracer = every > 0 && weapon.shotCount % every === 0;

  for (const dir of dirs) {
    const wall = collider.raycast(origin, dir, maxRange);
    const ent = raycastEntities(origin, dir, combatants, wall ? wall.distance : maxRange,
                                (e) => e !== shooter && e.alive);

    if (ent) {
      const dmg = weapon.damageAt(ent.distance, ent.hitPart);
      applyHit(game, {
        shooter, victim: ent.entity, weapon, dmg, part: ent.hitPart, point: ent.point, fromPlayer,
      });
      if (tracer) fx.tracer(origin, ent.point, {speed: 320, width: 0.028});
      continue;
    }

    if (wall) {
      // Guessing the surface from the hit is crude but right often enough to be worth it: a
      // horizontal face at ground level is dirt, a vertical face up in the air is steel in this yard.
      const mat = wall.normal.y > 0.7 && wall.point.y < 0.35 ? 'dirt'
                : wall.point.y > 0.4 && Math.abs(wall.normal.y) < 0.4 ? 'metal' : 'concrete';
      fx.impact(wall.point, wall.normal, {material: mat, scale: 0.8 + weapon.spec.damage / 90});
      fx.decal(wall.point, wall.normal, {size: 0.14 + weapon.spec.damage / 500, kind: 'bullet'});
      audio.impact(mat, {position: wall.point, gain: 0.5});
      if (tracer) fx.tracer(origin, wall.point, {speed: 320, width: 0.028});
    } else if (tracer) {
      // Nothing hit: draw to the end of the tracer's useful range so a miss is still legible.
      _v2.copy(origin).addScaledVector(dir, Math.min(maxRange, 180));
      fx.tracer(origin, _v2, {speed: 320, width: 0.028});
    }
  }
}

/**
 * Apply one pellet's damage, and record the attribution.
 *
 * The `last*` fields are written *before* the damage lands, so whatever kills the victim — this hit
 * or the zone two seconds later — `reapDeaths` can name the most recent attacker. That is also why
 * they live on the victim rather than being passed to a kill callback: there is no callback, because
 * there is no single place that knows a death happened.
 */
function applyHit(game, {shooter, victim, weapon, dmg, part, point, fromPlayer}) {
  const {fx, audio, hud, engine} = game;
  fx.blood(point, _v2.copy(point).sub(shooter.position).normalize());

  victim.lastAttacker = shooter;
  victim.lastWeapon = weapon.id;
  victim.lastHeadshot = part === 'head';

  if (victim.isPlayer) {
    const taken = victim.applyDamage(dmg);
    hud.tookDamage(screenBearing(victim, shooter.position), Math.min(1, taken / 40));
    engine.addShake(0.12 + taken / 220, 0.3);
    audio.impact('dirt', {gain: 0.4});
    return;
  }

  victim.damage(dmg, shooter, 'bullet', game);
  if (fromPlayer) {
    shooter.shotsHit++;
    hud.hit(part === 'head');
    fx.damageNumber(point, Math.round(dmg), {crit: part === 'head'});
    if (part === 'head') audio.headshot({gain: 0.45});
  }
}

/**
 * Bearing of `worldPos` in the player's screen space: 0 straight ahead, positive clockwise, which is
 * what `HUD.damageFrom` wants.
 *
 * Two dot products rather than a difference of `atan2`s, because the difference form needs a wrap fix
 * and a sign-convention argument every time you read it, and this form needs neither.
 */
function screenBearing(player, worldPos) {
  const dx = worldPos.x - player.position.x;
  const dz = worldPos.z - player.position.z;
  const sin = Math.sin(player.yaw), cos = Math.cos(player.yaw);
  const forward = -dx * sin - dz * cos;   // d · (-sin, -cos)
  const right = dx * cos - dz * sin;      // d · ( cos, -sin)
  return Math.atan2(right, forward);
}

/** Recount the living. One source of truth, so the HUD and the placement can never disagree. */
function recountAlive(game) {
  let n = game.player.alive ? 1 : 0;
  for (const b of game.bots) if (b.alive) n++;
  game.aliveCount = n;
  return n;
}

/** A bot died, from any cause. */
function onDeath(game, victim) {
  const {hud, loot, audio, rng, player} = game;
  const killer = victim.lastAttacker ?? null;
  recountAlive(game);

  hud.kill(killer ? killer.name : 'THE ZONE', victim.name, killer ? victim.lastWeapon : null, {
    byPlayer: killer === player, headshot: victim.lastHeadshot === true,
  });
  if (killer === player) {
    audio.ui('confirm', {gain: 0.3});
    hud.toast(`<b>${victim.name}</b> eliminated &nbsp;·&nbsp; ${game.aliveCount} left`);
  }

  // Drop the victim's gun and sometimes ammo, so a fight you win rearms you. This is what makes
  // pushing a firefight worthwhile rather than always the wrong move.
  loot.drop('weapon', victim.position, victim.weapon.id, victim.weapon.reserve);
  if (rng() < 0.5) loot.drop('ammo', victim.position, null, 45);

  // Remove the body after a while: fifteen skinned meshes lying around is fifteen skeletons the
  // renderer still has to walk every frame.
  setTimeout(() => {
    victim.model?.removeFromParent();
    const i = game.combatants.indexOf(victim);
    if (i >= 0) game.combatants.splice(i, 1);
    if (victim.blip) hud.untrack(victim.blip);
  }, 9000);

  if (player.alive && game.aliveCount === 1) {
    game.placement = 1;
    endMatch(game, true);
  }
}

function onPlayerDeath(game) {
  const {hud, audio, loot, player, engine} = game;
  const killer = player.lastAttacker ?? null;
  game.placement = recountAlive(game) + 1;   // everyone still standing finished above you

  hud.kill(killer ? killer.name : 'THE ZONE', 'YOU', killer ? player.lastWeapon : null, {byPlayer: false});
  audio.explosion({gain: 0.18});
  engine.addShake(0.5, 0.9);
  loot.drop('weapon', player.position, player.weapon.id, player.weapon.reserve);

  hud.banner(killer ? `ELIMINATED BY ${killer.name}` : 'THE ZONE TOOK YOU',
             {ttl: 3200, color: killer ? '#ff5b4d' : '#7fb8ff'});
  endMatch(game, false);
}

function endMatch(game, won) {
  if (game.over) return;
  game.over = true;
  const {player} = game;
  document.exitPointerLock?.();

  // A short delay before the screen: the player needs a second to see what killed them, and a modal
  // on the same frame as the killing shot reads as a disconnection.
  setTimeout(() => {
    const acc = player.shotsFired > 0 ? (player.shotsHit / player.shotsFired) * 100 : 0;
    new Screen({
      title: won ? 'LAST ONE STANDING' : `#${game.placement} OF ${BOT_COUNT + 1}`,
      accent: won ? '#5fd38a' : '#ff8a4d',
      html: `
        <p class="nf-verdict">${won
          ? 'The yard is yours. Sixteen operators inserted; one walked out.'
          : `Eliminated with <b>${game.aliveCount}</b> still standing.`}</p>
        <div class="nf-stats">
          <div><b>${player.kills}</b><span>kills</span></div>
          <div><b>${fmt.time(game.elapsed)}</b><span>survived</span></div>
          <div><b>${acc.toFixed(0)}%</b><span>accuracy</span></div>
          <div><b>${game.sky.hour.toFixed(1)}h</b><span>final light</span></div>
        </div>`,
      buttons: [
        {label: 'REDEPLOY', primary: true, onClick: () => location.reload()},
      ],
    }).open();
  }, won ? 1400 : 2600);
}

function takeLoot(game, item) {
  const {player, hud, audio, loot} = game;
  if (item.kind === 'weapon') {
    const dropped = player.pickUp(item.weapon, Math.max(30, item.amount));
    hud.toast(`picked up <b>${WEAPONS[item.weapon].name}</b>`);
    if (dropped) loot.drop('weapon', player.position, dropped, 40);
  } else if (item.kind === 'ammo') {
    let total = 0;
    for (const s of player.slots) if (s) total += s.addAmmo(Math.round(item.amount / 2));
    if (total === 0) { hud.toast('ammo full'); return; }   // do not consume a crate that did nothing
    hud.toast(`+${total} rounds`);
  } else if (item.kind === 'armour') {
    if (player.armour >= player.maxArmour) { hud.toast('armour full'); return; }
    player.armour = Math.min(player.maxArmour, player.armour + item.amount);
    hud.toast(`armour <b>${Math.round(player.armour)}</b>`);
  } else {
    if (player.meds >= 5) { hud.toast('no room for another medkit'); return; }
    player.meds++;
    hud.toast(`medkit <b>×${player.meds}</b>`);
  }
  loot.take(item);
  audio.pickup({gain: 0.45});
}

function lootPrompt(item) {
  const what = item.kind === 'weapon' ? WEAPONS[item.weapon].name
    : item.kind === 'ammo' ? `${item.amount} rounds`
    : item.kind === 'armour' ? 'body armour'
    : 'medkit';
  return `<em>E</em> &nbsp;${what}`;
}

/* ------------------------------------------------------------------------------------------------
 * Verification surface
 * ---------------------------------------------------------------------------------------------- */

/**
 * Publish live state for the automated check — a FRESH plain object every frame, with the field
 * set gated per checkpoint (change-protocol contract: fields from later turns must not exist in
 * earlier golden checkpoints, so the cross-discrimination probe can see them go missing).
 */
function publishState(game) {
  const p = game.player;
  const state = {
    game: 'operation_nightfall',
    time: +game.elapsed.toFixed(2),
    hour: +game.sky.hour.toFixed(3),
    player_x: +p.position.x.toFixed(2),
    player_z: +p.position.z.toFixed(2),
    yaw: +p.yaw.toFixed(3),
    health: Math.round(p.health),
    weapon: p.weapon.id,
    ammo: p.weapon.ammo,
    reserve: p.weapon.reserve,
    reloading: p.weapon.reloading > 0,
    kills: p.kills,
    shots: p.shotsFired,
    alive_count: game.aliveCount,
    operators_total: BOT_COUNT + 1,
    game_over: game.over,
  };
  if (HAS_LOOT) {
    state.armour = Math.round(p.armour);
    state.meds = p.meds;
    state.healing = p.healing > 0;
  }
  if (HAS_ZONE) {
    state.zone_radius = +game.zone.radius.toFixed(1);
    state.zone_phase = game.zone.phase;
    state.zone_state = game.zone.state;
    state.outside_zone = game.zone.distanceOutside(p.position) > 0;
  }
  if (ZONE_LETHAL) {
    state.zone_dps_multiplier = 2;
    state.placement = game.placement;
  }
  window.__arena_state = state;
}

/**
 * Rasterise the collider into a coarse occupancy grid, and return an O(1) `blockedFn` over it.
 *
 * The obvious implementation — for each grid cell, test every collider box — is 24,000 cells times
 * roughly 800 boxes: twenty million intersection tests, and about a second of frozen loading bar,
 * because `NavGrid.build()` runs synchronously in its constructor. Inverting the loops buys the same
 * information for 800 boxes times a handful of cells each. The trick that makes the two equivalent is
 * dilating every box by the body radius before rasterising it — a Minkowski sum — which is what turns
 * a point test into a body test, exactly as the per-cell version did by inflating the probe instead.
 *
 * The vertical window matters as much as the horizontal one. Only geometry that spans a walker's
 * chest counts as an obstacle: the ground slab and the road strips sit below it, gantry beams and
 * warehouse roofs above it. Skip that filter and the ground slab alone blocks every cell in the yard,
 * `NavGrid` reports zero walkable cells, `randomPoint` returns null forever, and fifteen bots stand
 * still — which looks like broken AI rather than a broken grid.
 *
 * @param {WorldCollider} collider
 * @param {THREE.Box3} bounds  must be the same bounds handed to NavGrid
 * @param {number} cell        must be the same cell size handed to NavGrid
 * @returns {(x: number, z: number) => boolean}
 */
function rasteriseObstacles(collider, bounds, cell, {body = 0.45, lo = 0.45, hi = 1.5} = {}) {
  const minX = bounds.min.x, minZ = bounds.min.z;
  const cols = Math.max(1, Math.ceil((bounds.max.x - minX) / cell));
  const rows = Math.max(1, Math.ceil((bounds.max.z - minZ) / cell));
  const occ = new Uint8Array(cols * rows);

  let obstacles = 0;
  for (const {box} of collider.boxes) {
    if (box.max.y <= lo || box.min.y >= hi) continue;
    obstacles++;
    const x0 = Math.max(0, Math.floor((box.min.x - body - minX) / cell));
    const x1 = Math.min(cols - 1, Math.floor((box.max.x + body - minX) / cell));
    const z0 = Math.max(0, Math.floor((box.min.z - body - minZ) / cell));
    const z1 = Math.min(rows - 1, Math.floor((box.max.z + body - minZ) / cell));
    for (let cz = z0; cz <= z1; cz++) {
      const row = cz * cols;
      for (let cx = x0; cx <= x1; cx++) occ[row + cx] = 1;
    }
  }

  let blocked = 0;
  for (let i = 0; i < occ.length; i++) if (occ[i]) blocked++;
  console.info(`[nightfall] nav ${cols}×${rows} cells · ${obstacles} obstacles · ` +
               `${((1 - blocked / occ.length) * 100).toFixed(1)}% walkable`);

  return (x, z) => {
    const cx = Math.floor((x - minX) / cell);
    const cz = Math.floor((z - minZ) / cell);
    // Out of bounds counts as blocked, so a bot never paths off the edge of the grid.
    if (cx < 0 || cz < 0 || cx >= cols || cz >= rows) return true;
    return occ[cz * cols + cx] === 1;
  };
}

/** `/games/assets/textures/gravel_floor/diff.jpg` → `gravel floor` — a label a human can read. */
function shortLabel(url) {
  const m = /([^/]+)\/[^/]+$/.exec(String(url));
  return (m ? m[1] : String(url)).replace(/[_-]/g, ' ').slice(0, 34);
}

boot().catch((err) => {
  console.error('[nightfall] boot failed', err);
  document.body.insertAdjacentHTML('beforeend',
    `<pre style="position:fixed;inset:24px;z-index:99;background:#12060a;color:#ff9a9a;
     padding:20px;font:12px/1.5 ui-monospace,monospace;overflow:auto;border:1px solid #4a1c22">
${String((err && err.stack) || err)}</pre>`);
});
