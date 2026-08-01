/**
 * Bot combatants for Operation Nightfall.
 *
 * The hard part of shooter AI is not pathing, it is being *beatable in an interesting way*. Two
 * decisions carry most of that here:
 *
 * **Bots aim badly on purpose, and get better while they hold you.** A bot's aim carries an error
 * vector that starts wide when it first sees you and decays the longer it keeps line of sight. So
 * breaking contact actually helps you, peeking twice in the same spot does not, and a bot that has
 * been shooting at you for four seconds is genuinely dangerous. Flat accuracy — high or low — gives
 * you nothing to play against: high is a laser, low is a joke.
 *
 * **Bots use the same `Weapon` objects the player does.** Their fire rate, magazine, reload pause and
 * damage falloff are the real ones. That means a bot caught reloading is a free kill, exactly as it
 * would be for you, and it means a bot with a shotgun is only scary up close — the weapon table does
 * the personality work, so the AI does not have to fake it.
 *
 * Everything else is a small FSM over `hunt / engage / reposition / flee / rotate / idle` with a
 * perception step in front of it. The perception step is where the fairness lives: a vision cone, a
 * real line-of-sight raycast, and hearing that registers gunshots — so bots react to being shot at
 * from behind, but cannot see through a container.
 */
import {
  THREE, FSM, PathFollower, Steering, hasLineOfSight, pickCover,
} from '../engine/index.js';
import { Weapon, LOOT_WEAPONS } from './weapons.js';

const _v = new THREE.Vector3();
const _v2 = new THREE.Vector3();
const _aim = new THREE.Vector3();
const _wish = new THREE.Vector3();
const _sep = new THREE.Vector3();

/** Vision: 100° half-angle is generous, but bots have no peripheral vision model beyond hearing. */
const FOV_COS = Math.cos(THREE.MathUtils.degToRad(62));

export const BOT_NAMES = [
  'Vulture', 'Hollow', 'Rook', 'Ember', 'Saint', 'Crow', 'Halden', 'Mirage',
  'Cutler', 'Bishop', 'Wren', 'Fenn', 'Draper', 'Locke', 'Ash', 'Vega',
  'Quill', 'Marrow', 'Silas', 'Odell', 'Reyes', 'Nix', 'Kade',
];

/**
 * Difficulty presets. `aimError` is the radius in radians of the initial aim offset; `lockRate` is
 * how fast that offset decays while the bot holds line of sight.
 */
export const SKILLS = {
  rookie:  {aimError: 0.075, lockRate: 0.55, reaction: 0.62, burst: [0.10, 0.32], hp: 90,  courage: 0.35},
  regular: {aimError: 0.052, lockRate: 0.85, reaction: 0.42, burst: [0.14, 0.42], hp: 100, courage: 0.55},
  veteran: {aimError: 0.034, lockRate: 1.25, reaction: 0.28, burst: [0.20, 0.55], hp: 100, courage: 0.75},
  elite:   {aimError: 0.022, lockRate: 1.75, reaction: 0.18, burst: [0.28, 0.70], hp: 110, courage: 0.9},
};

export class Bot {
  /**
   * @param {object} opts
   * @param {number} opts.id
   * @param {string} opts.name
   * @param {THREE.Object3D} opts.model         a cloned soldier scene
   * @param {THREE.AnimationMixer} opts.mixer
   * @param {Record<string, THREE.AnimationClip>} opts.clips  needs Idle / Walk / Run
   * @param {THREE.Vector3} opts.position
   * @param {string} opts.weapon                key into WEAPONS
   * @param {keyof SKILLS} opts.skill
   * @param {() => number} opts.rng
   */
  constructor(opts) {
    this.id = opts.id;
    this.name = opts.name;
    this.skill = SKILLS[opts.skill] ?? SKILLS.regular;
    this.skillName = opts.skill;
    this.rng = opts.rng;

    this.position = opts.position.clone();
    this.velocity = new THREE.Vector3();
    this.yaw = opts.rng() * Math.PI * 2;
    this.radius = 0.42;
    this.height = 1.8;
    this.health = this.skill.hp;
    this.maxHealth = this.skill.hp;
    this.alive = true;
    this.kills = 0;
    this.deathTime = 0;

    this.weapon = new Weapon(opts.weapon, {reserve: WEAPONS_RESERVE});
    this.model = opts.model;
    this.mixer = opts.mixer;
    this.#actions = {
      idle: opts.clips.Idle && opts.mixer.clipAction(opts.clips.Idle),
      walk: opts.clips.Walk && opts.mixer.clipAction(opts.clips.Walk),
      run: opts.clips.Run && opts.mixer.clipAction(opts.clips.Run),
    };
    for (const a of Object.values(this.#actions)) a?.play();
    this.#setLocomotion(0);

    this.follower = new PathFollower({speed: 4.6, arriveRadius: 1.4, lookAhead: 2.5});
    this.target = null;               // the entity being fought
    this.lastSeen = new THREE.Vector3();
    this.lastSeenAge = Infinity;
    this.alert = 0;                   // 0 calm → 1 fully alerted; decays
    this.lockTime = 0;                // seconds of continuous line of sight
    this.aimOffset = new THREE.Vector2();
    this.cover = null;                // the claimed cover entry, so it can be released
    this.wanderState = {angle: opts.rng() * Math.PI * 2};

    this.fsm = new FSM(BOT_STATES, 'rotate');
  }

  #actions; #reactTimer = 0; #triggerHold = 0; #repathTimer = 0; #stepTimer = 0;
  #mixerDebt = 0;

  get eyePosition() {
    return _v2.set(this.position.x, this.position.y + 1.62, this.position.z);
  }

  /** Muzzle sits slightly right of the eye so bots shooting past a corner look like they are. */
  muzzle(out = new THREE.Vector3()) {
    const rx = Math.cos(this.yaw), rz = -Math.sin(this.yaw);
    return out.set(
      this.position.x - Math.sin(this.yaw) * 0.45 + rx * 0.22,
      this.position.y + 1.5,
      this.position.z - Math.cos(this.yaw) * 0.45 + rz * 0.22);
  }

  /**
   * One AI tick.
   * @param {number} dt
   * @param {object} ctx  shared world handles — see main.js for what is in it
   */
  update(dt, ctx) {
    if (!this.alive) return;

    this.weapon.update(dt, {aiming: this.fsm.state === 'engage', moveSpeed: this.speedXZ});
    this.alert = Math.max(0, this.alert - dt * 0.16);
    this.lastSeenAge += dt;

    this.#perceive(dt, ctx);
    this.fsm.update(dt, {bot: this, ctx, dt});
    this.#move(dt, ctx);
    this.#animate(dt, ctx);

    // Zone damage applies to bots too. Without it the last circle fills up with bots standing in the
    // wall and the game never ends.
    const zd = ctx.zone.damage(this.position, dt);
    if (zd > 0) this.damage(zd, null, 'zone', ctx);
  }

  get speedXZ() { return Math.hypot(this.velocity.x, this.velocity.z); }

  // ---- perception --------------------------------------------------------------------------------

  #perceive(dt, ctx) {
    const candidates = ctx.combatants;
    let best = null;
    let bestScore = -Infinity;

    for (const e of candidates) {
      if (e === this || !e.alive) continue;
      _v.copy(e.position).sub(this.position);
      const dist = _v.length();
      if (dist > 130) continue;

      // Facing test first: it is two multiplies, and it rejects most of the map before we spend a
      // raycast. Bots at knife range skip the cone entirely — you cannot sneak up and stand on
      // someone's toes unnoticed.
      let inCone = dist < 4;
      if (!inCone) {
        const fx = -Math.sin(this.yaw), fz = -Math.cos(this.yaw);
        inCone = (_v.x * fx + _v.z * fz) / dist > FOV_COS;
      }
      if (!inCone) continue;

      const from = this.eyePosition.clone();
      if (!hasLineOfSight(ctx.collider, from, _v.copy(e.position).setY(e.position.y + 1.4), 0.3)) continue;

      // Prefer close targets, but weight the current one so bots do not flip between two enemies at
      // similar range every frame — target thrash reads as indecision, which reads as broken.
      const score = -dist + (e === this.target ? 22 : 0) + (e.isPlayer ? 8 : 0);
      if (score > bestScore) { bestScore = score; best = e; }
    }

    if (best) {
      if (best !== this.target) {
        this.target = best;
        this.lockTime = 0;
        this.#reactTimer = this.skill.reaction * (0.7 + this.rng() * 0.6);
        // Fresh contact: full aim error, in a random direction.
        const a = this.rng() * Math.PI * 2;
        const r = this.skill.aimError * (0.6 + this.rng() * 0.8);
        this.aimOffset.set(Math.cos(a) * r, Math.sin(a) * r);
      }
      this.lastSeen.copy(best.position);
      this.lastSeenAge = 0;
      this.alert = 1;
      this.lockTime += dt;
      // Error decays toward zero while the bot holds you, and is nudged so it does not converge on
      // a straight line — a shrinking spiral looks like tracking, a shrinking radius looks like a lerp.
      const k = Math.exp(-this.skill.lockRate * dt);
      const spin = dt * 1.7;
      const cx = Math.cos(spin), sx = Math.sin(spin);
      const ox = this.aimOffset.x * cx - this.aimOffset.y * sx;
      const oy = this.aimOffset.x * sx + this.aimOffset.y * cx;
      this.aimOffset.set(ox * k, oy * k);
      this.#reactTimer = Math.max(0, this.#reactTimer - dt);
    } else {
      this.lockTime = 0;
      // Keep the target for a moment after losing sight, so a bot chases round the corner instead of
      // instantly forgetting a fight it was winning.
      if (this.lastSeenAge > 4.5) this.target = null;
    }
  }

  /** Called when something makes a noise nearby: turns the bot toward it and raises alert. */
  hear(position, loudness = 1) {
    const d = this.position.distanceTo(position);
    const range = 70 * loudness;
    if (d > range) return;
    this.alert = Math.min(1, this.alert + 0.7 * (1 - d / range));
    if (this.lastSeenAge > 1.5) {
      this.lastSeen.copy(position);
      this.lastSeenAge = Math.min(this.lastSeenAge, 2.0);
    }
  }

  // ---- combat -----------------------------------------------------------------------------------

  /**
   * @param {number} amount
   * @param {object|null} source  who dealt it
   * @param {string} cause        'bullet' | 'zone'
   * @returns {boolean} true if this killed the bot
   */
  damage(amount, source, cause, ctx) {
    if (!this.alive) return false;
    this.health -= amount;
    if (cause === 'bullet' && source) {
      // Being shot from a direction you cannot see is exactly when a real player spins round.
      this.alert = 1;
      if (!this.target) {
        this.lastSeen.copy(source.position);
        this.lastSeenAge = 0;
        this.#reactTimer = this.skill.reaction * 0.7;
      }
      if (this.fsm.state !== 'engage' && this.fsm.state !== 'flee') this.fsm.set('hunt');
    }
    if (this.health <= 0) {
      this.#die(source, ctx);
      return true;
    }
    // Low health flips the decision from "trade" to "leave", scaled by courage so brave bots push on.
    if (this.health < this.maxHealth * (0.42 - this.skill.courage * 0.22) && this.fsm.state !== 'flee') {
      this.fsm.set('flee');
    }
    return false;
  }

  #die(source, ctx) {
    this.alive = false;
    this.health = 0;
    this.velocity.set(0, 0, 0);
    this.releaseCover(ctx);
    if (source && typeof source.kills === 'number') source.kills++;
    // No death animation on `soldier.glb` — it has Idle/Walk/Run only. Rather than fake one badly,
    // the body drops and fades: `#actions` stop, the model tips over, and main.js removes it.
    for (const a of Object.values(this.#actions)) a?.stop();
    this.deathTime = 0;
  }

  releaseCover(ctx) {
    if (this.cover && ctx?.claimedCover) ctx.claimedCover.delete(this.cover);
    this.cover = null;
  }

  /**
   * Try to shoot at the current target. Returns the shot descriptor for main.js to resolve, or null.
   * Resolution lives in main.js because bullets from bots and bullets from the player must go through
   * exactly the same code — two hit-detection paths is two sets of bugs and two different feels.
   */
  tryFire(ctx) {
    const t = this.target;
    if (!t || !t.alive || this.#reactTimer > 0) return null;

    const w = this.weapon;
    if (w.empty) { w.reload(); return null; }
    if (w.busy) return null;

    // Burst discipline: hold the trigger for a spec'd slice of a second, then release. Without this
    // an auto weapon in bot hands is a continuous beam, which no human ever produces.
    this.#triggerHold -= ctx.dt;
    if (this.#triggerHold < -0.001) {
      const [lo, hi] = this.skill.burst;
      this.#triggerHold = w.spec.mode === 'auto' ? lo + this.rng() * (hi - lo) : 0.02;
      this.#burstGap = 0.18 + this.rng() * 0.42;
    }
    const firing = this.#triggerHold > 0;
    if (!firing) {
      this.#burstGap -= ctx.dt;
      if (this.#burstGap <= 0) this.#triggerHold = 0.001;   // next frame starts a new burst
      w.noteTrigger(false);
      return null;
    }

    // Aim at the chest, with the bot's current error applied as a yaw/pitch offset. Applying it in
    // angle space rather than as a world-space offset keeps the error constant in *difficulty*
    // regardless of range — a 3 cm miss at 5 m and at 90 m are not the same mistake.
    this.muzzle(_v);
    _aim.copy(t.position).setY(t.position.y + 1.28).sub(_v).normalize();
    // Lead the target: bots that shoot where you were are free kills at any range.
    if (t.velocity) {
      const dist = _v.distanceTo(t.position);
      const lead = Math.min(0.45, dist / 340);
      _aim.addScaledVector(t.velocity, lead).normalize();
    }
    applyAngularOffset(_aim, this.aimOffset.x, this.aimOffset.y);

    const can = w.canFire(true);
    w.noteTrigger(true);
    if (!can) return null;

    const shot = w.fire(_aim, this.rng);
    // Bots suffer their own recoil, as a growing aim error rather than a camera kick. Same effect on
    // the outcome, and it means a bot holding the trigger sprays high exactly like a player would.
    this.aimOffset.x += shot.recoil[1] * 0.9;
    this.aimOffset.y += shot.recoil[0] * 1.15;
    return {shooter: this, weapon: w, origin: _v.clone(), dirs: shot.dirs};
  }

  #burstGap = 0;

  // ---- movement ---------------------------------------------------------------------------------

  /** Where the bot wants to go this frame; states write this. */
  goal = null;
  goalKind = 'none';

  /** @param {THREE.Vector3|null} v @param {string} kind */
  setGoal(v, kind = 'move') {
    this.goal = v ? _copyOrNew(this.goal, v) : null;
    this.goalKind = v ? kind : 'none';
  }

  #move(dt, ctx) {
    const sprint = this.goalKind === 'rotate' || this.goalKind === 'flee';
    const maxSpeed = sprint ? 5.6 : this.fsm.state === 'engage' ? 2.4 : 4.2;

    _wish.set(0, 0, 0);
    if (this.goal) {
      // Repath periodically rather than every frame: A* over a 170 m grid for 15 bots at 60 Hz is
      // the single easiest way to make this game stutter. 0.55 s is under human reaction time.
      this.#repathTimer -= dt;
      const needPath = this.#repathTimer <= 0
        || this.follower.done
        || this.follower.stuckTime > 0.9;
      if (needPath) {
        this.#repathTimer = 0.55 + this.rng() * 0.35;
        // Straight line first: if nothing is in the way, skip A* entirely. Most of the time in an
        // open freight yard nothing is.
        const direct = hasLineOfSight(ctx.collider,
          _v.copy(this.position).setY(this.position.y + 0.9),
          _v2.copy(this.goal).setY(this.goal.y + 0.9), 0.5);
        if (direct) this.follower.setPath([this.goal.clone()]);
        else this.follower.setPath(ctx.nav.path(this.position, this.goal));
      }
      this.follower.speed = maxSpeed;
      this.follower.update(dt, this.position, _wish);
    }

    // Separation, so a squad rotating into the same circle does not become one bot-shaped column.
    Steering.separate(this.position, ctx.combatants, 2.2, _sep);
    _wish.addScaledVector(_sep, 0.55);

    // Velocity is smoothed toward the wish rather than set to it: instant direction changes are what
    // makes cheap AI look robotic, and one exponential blend removes almost all of that.
    const blend = 1 - Math.exp(-9 * dt);
    this.velocity.x += (_wish.x - this.velocity.x) * blend;
    this.velocity.z += (_wish.z - this.velocity.z) * blend;

    // Move with collision. Bots use a cheap swept-circle slide rather than the player's capsule
    // controller: they have no jump, no crouch and no stairs to climb, and 15 capsule resolutions per
    // frame is real money for a difference nobody can see.
    slideMove(this.position, this.velocity, this.radius, dt, ctx.collider);

    // Ground follow. A downward probe per bot per frame is affordable and means bots on a container
    // stand on it rather than inside it.
    const g = ctx.collider.groundHeight(this.position.x, this.position.z, this.position.y + 2.2, 6);
    this.position.y = g === null ? Math.max(0, this.position.y - 9 * dt) : g;

    // Facing: look where you shoot when fighting, look where you walk otherwise.
    let wantYaw = this.yaw;
    if ((this.fsm.state === 'engage' || this.fsm.state === 'hunt') && this.lastSeenAge < 3) {
      wantYaw = Math.atan2(-(this.lastSeen.x - this.position.x), -(this.lastSeen.z - this.position.z));
    } else if (this.speedXZ > 0.4) {
      wantYaw = Math.atan2(-this.velocity.x, -this.velocity.z);
    }
    this.yaw += wrapAngle(wantYaw - this.yaw) * (1 - Math.exp(-11 * dt));

    // Footsteps, which are also how the player hears a bot flanking them.
    this.#stepTimer -= dt * Math.max(0, this.speedXZ);
    if (this.#stepTimer <= 0) {
      this.#stepTimer = 1.55;
      ctx.onFootstep?.(this);
    }
  }

  // ---- presentation -----------------------------------------------------------------------------

  #animate(dt, ctx) {
    this.model.position.copy(this.position);
    this.model.rotation.y = this.yaw + Math.PI;   // soldier.glb faces +Z; our forward is -Z
    this.#setLocomotion(this.speedXZ);

    // Mixer LOD. A skeleton update is ~0.1 ms; fifteen of them every frame is a fifth of the budget
    // spent animating people who are 90 m away and four pixels tall. Distant bots get updated at a
    // lower rate with accumulated dt, so their animation is still correct — just chunkier.
    const dist = ctx.camera.position.distanceTo(this.position);
    const stride = dist < 35 ? 1 : dist < 80 ? 2 : 4;
    this.#mixerDebt += dt;
    if (stride === 1 || this.#mixerDebt >= dt * stride) {
      this.mixer.update(this.#mixerDebt);
      this.#mixerDebt = 0;
    }
  }

  /** Crossfade idle → walk → run by speed, with weights rather than transitions. */
  #setLocomotion(speed) {
    const a = this.#actions;
    if (!a.idle) return;
    const walk = THREE.MathUtils.clamp(speed / 2.6, 0, 1);
    const run = THREE.MathUtils.clamp((speed - 2.6) / 3.0, 0, 1);
    a.idle.weight = (1 - walk);
    if (a.walk) a.walk.weight = walk * (1 - run);
    if (a.run) {
      a.run.weight = run;
      // Match playback rate to ground speed or the feet skate; this is the difference between
      // "character running" and "character sliding while their legs move".
      a.run.timeScale = THREE.MathUtils.clamp(speed / 5.0, 0.7, 1.5);
    }
    if (a.walk) a.walk.timeScale = THREE.MathUtils.clamp(speed / 2.2, 0.6, 1.6);
  }

  /** Ragdoll-lite: tip the body over the second after death. */
  updateDead(dt) {
    this.deathTime += dt;
    const t = Math.min(1, this.deathTime / 0.55);
    this.model.rotation.x = -Math.PI * 0.48 * (t * t * (3 - 2 * t));
    this.model.position.y = this.position.y + 0.1 * Math.sin(t * Math.PI) - 0.15 * t;
  }
}

const WEAPONS_RESERVE = 90;

// ------------------------------------------------------------------------------------------------
// The state machine
// ------------------------------------------------------------------------------------------------

const BOT_STATES = {
  /**
   * Not in a fight and inside the circle: hold ground near cover and watch. Bots that patrol
   * constantly are easy to hear and never surprise anyone; bots that hold angles are the reason
   * moving through a yard feels tense.
   */
  idle: {
    enter(c) { c.bot.setGoal(null); },
    update(dt, c, fsm) {
      const {bot, ctx} = c;
      if (bot.target) return fsm.set('engage');
      if (bot.lastSeenAge < 4) return fsm.set('hunt');
      if (ctx.zone.distanceOutside(bot.position) > 0) return fsm.set('rotate');
      // Occasionally shuffle to a new nearby cover point, so a camping bot is not a statue.
      if (fsm.timeInState > 4 + bot.rng() * 6) {
        const p = ctx.nav.randomPoint(bot.position, 18);
        if (p) bot.setGoal(p, 'move');
        fsm.set('idle');
      }
      // Reload while nothing is happening — the single most human thing a bot can do.
      if (bot.weapon.ammo < bot.weapon.magSize * 0.6) bot.weapon.reload();
    },
  },

  /** Something is out there. Move to the last known position, carefully. */
  hunt: {
    update(dt, c, fsm) {
      const {bot, ctx} = c;
      if (bot.target && bot.lastSeenAge < 0.3) return fsm.set('engage');
      if (bot.lastSeenAge > 8) return fsm.set(insideZone(bot, ctx) ? 'idle' : 'rotate');
      if (ctx.zone.distanceOutside(bot.position) > 6) return fsm.set('rotate');
      bot.setGoal(bot.lastSeen, 'move');
      if (bot.weapon.ammo === 0) bot.weapon.reload();
    },
  },

  /**
   * In contact. Stand and fight from where we are if it is cover; otherwise shoot while moving to
   * some. The key detail is that the bot keeps firing during the reposition — a bot that stops
   * shooting to walk somewhere is free damage, and looks like it forgot what it was doing.
   */
  engage: {
    enter(c) { c.bot.setGoal(null); },
    update(dt, c, fsm) {
      const {bot, ctx} = c;
      if (!bot.target || !bot.target.alive) {
        bot.releaseCover(ctx);
        return fsm.set(insideZone(bot, ctx) ? 'idle' : 'rotate');
      }
      if (bot.lastSeenAge > 2.2) { bot.releaseCover(ctx); return fsm.set('hunt'); }

      const dist = bot.position.distanceTo(bot.target.position);
      const spec = bot.weapon.spec;
      // Weapon-appropriate distance: a shotgun bot closes, a DMR bot backs off. This is where the
      // weapon table stops being numbers and starts being behaviour.
      const want = spec.range * 0.55;
      if (dist > want * 1.9 && spec.pellets > 1) {
        bot.setGoal(bot.target.position, 'move');       // shotgun: get in
      } else if (dist < 12 && spec.range > 100) {
        // DMR at knife range: back away along the line away from the threat.
        _v.copy(bot.position).sub(bot.target.position).setY(0).normalize().multiplyScalar(14)
          .add(bot.position);
        bot.setGoal(walkableOr(ctx.nav, _v), 'move');
      } else if (fsm.timeInState > 2.5 + bot.rng() * 2.5) {
        return fsm.set('reposition');
      } else {
        bot.setGoal(null);
      }

      if (bot.weapon.empty) {
        bot.weapon.reload();
        // Reloading in the open is how bots die. Duck behind something first.
        return fsm.set('reposition');
      }
      const shot = bot.tryFire(ctx);
      if (shot) ctx.resolveShot(shot);
    },
  },

  /** Break the current angle: claim a cover point that is hidden from the threat and run to it. */
  reposition: {
    enter(c) {
      const {bot, ctx} = c;
      bot.releaseCover(ctx);
      const threat = bot.target ? bot.target.position : bot.lastSeen;
      const spot = pickCover(ctx.coverPoints, bot.position, threat, ctx.collider, ctx.claimedCover, {
        maxRange: 26, minRange: 3.5,
      });
      if (spot) {
        bot.cover = spot;
        ctx.claimedCover.add(spot);
        bot.setGoal(spot.position ?? spot, 'move');
      } else {
        // No cover: strafe sideways rather than standing still. Lateral movement at least makes the
        // bot a moving target, which is better than being a stationary one.
        const side = bot.rng() < 0.5 ? 1 : -1;
        _v.set(-Math.cos(bot.yaw) * side, 0, Math.sin(bot.yaw) * side).multiplyScalar(9)
          .add(bot.position);
        bot.setGoal(walkableOr(ctx.nav, _v), 'move');
      }
    },
    update(dt, c, fsm) {
      const {bot, ctx} = c;
      // Keep shooting on the way. The `engage` state does the aiming; we just call it.
      if (bot.target && bot.lastSeenAge < 0.4 && !bot.weapon.empty) {
        const shot = bot.tryFire(ctx);
        if (shot) ctx.resolveShot(shot);
      } else if (bot.weapon.ammo < bot.weapon.magSize * 0.4) {
        bot.weapon.reload();
      }
      if (bot.follower.done || fsm.timeInState > 4.5) {
        return fsm.set(bot.target && bot.lastSeenAge < 3 ? 'engage' : 'idle');
      }
    },
    exit(c) { /* cover stays claimed while the bot is using it; engage/idle release it */ },
  },

  /** Badly hurt: leave, heal, come back. */
  flee: {
    enter(c) {
      const {bot, ctx} = c;
      bot.releaseCover(ctx);
      const threat = bot.target ? bot.target.position : bot.lastSeen;
      // Run away *and* toward the safe circle, so fleeing does not walk bots into the wall.
      _v.copy(bot.position).sub(threat).setY(0);
      if (_v.lengthSq() < 1e-4) _v.set(1, 0, 0);
      _v.normalize().multiplyScalar(30).add(bot.position);
      ctx.zone.safePoint(bot.rng, _v2);
      _v.lerp(_v2, 0.45);
      bot.setGoal(walkableOr(ctx.nav, _v), 'flee');
    },
    update(dt, c, fsm) {
      const {bot, ctx} = c;
      // Heal while disengaged. Bots regenerating is a concession to pacing: without it, every bot
      // you graze early is a free kill later, and the last circle is full of 8-hp survivors.
      if (bot.lastSeenAge > 3) {
        bot.health = Math.min(bot.maxHealth, bot.health + dt * 7);
        bot.weapon.reload();
      }
      if (bot.health > bot.maxHealth * 0.75 || fsm.timeInState > 11) {
        return fsm.set(insideZone(bot, ctx) ? 'idle' : 'rotate');
      }
      // Cornered: if the threat is close and we cannot get away, turn and fight.
      if (bot.target && bot.lastSeenAge < 0.5 && bot.position.distanceTo(bot.target.position) < 9) {
        const shot = bot.tryFire(ctx);
        if (shot) ctx.resolveShot(shot);
      }
      if (bot.follower.done) fsm.set('flee');   // re-enter, pick a new spot further out
    },
  },

  /** Outside the circle, or the circle just moved: run for the safe zone. */
  rotate: {
    enter(c) {
      const {bot, ctx} = c;
      bot.releaseCover(ctx);
      ctx.zone.safePoint(bot.rng, _v);
      bot.setGoal(walkableOr(ctx.nav, _v), 'rotate');
    },
    update(dt, c, fsm) {
      const {bot, ctx} = c;
      // Fight on the move if something appears — rotating bots meeting each other is where a lot of
      // the mid-game action comes from.
      if (bot.target && bot.lastSeenAge < 0.5) {
        if (ctx.zone.distanceOutside(bot.position) <= 0) return fsm.set('engage');
        const shot = bot.tryFire(ctx);
        if (shot) ctx.resolveShot(shot);
      }
      if (bot.follower.done) {
        return fsm.set(insideZone(bot, ctx) ? 'idle' : 'rotate');
      }
      // The circle moved while we were running: re-target rather than arriving somewhere useless.
      if (fsm.timeInState > 6) fsm.set('rotate');
    },
  },
};

function insideZone(bot, ctx) {
  // A margin, not zero: bots should not stand with their heels on the wall.
  return ctx.zone.distanceOutside(bot.position) <= 0
    && Math.hypot(bot.position.x - ctx.zone.centre.x, bot.position.z - ctx.zone.centre.y)
       < ctx.zone.radius * 0.88;
}

// ------------------------------------------------------------------------------------------------
// Helpers
// ------------------------------------------------------------------------------------------------

/**
 * Rotate `dir` by small yaw and pitch angles, in place.
 *
 * Small-angle, so it builds the basis from world up rather than doing two quaternion multiplies:
 * for offsets under a few degrees the difference from a true rotation is below floating-point noise,
 * and this is called once per bot per shot.
 */
function applyAngularOffset(dir, yawErr, pitchErr) {
  const rx = -dir.z, rz = dir.x;                  // right = up × dir, for world up
  const len = Math.hypot(rx, rz) || 1;
  dir.x += (rx / len) * yawErr;
  dir.z += (rz / len) * yawErr;
  dir.y += pitchErr;
  return dir.normalize();
}

/**
 * Swept-circle move with wall sliding, for agents that do not need a full capsule.
 *
 * Two axis-separated sub-steps rather than one diagonal: sliding along a wall falls out of it for
 * free, because the blocked axis is zeroed and the free one still moves. One combined step would
 * need the contact normal, which is a raycast we do not have to pay for.
 */
function slideMove(position, velocity, radius, dt, collider) {
  const step = (dx, dz) => {
    const nx = position.x + dx, nz = position.z + dz;
    if (!circleBlocked(collider, nx, nz, position.y, radius)) { position.x = nx; position.z = nz; return true; }
    return false;
  };
  if (!step(velocity.x * dt, 0)) velocity.x *= -0.1;
  if (!step(0, velocity.z * dt)) velocity.z *= -0.1;
}

const _testBox = new THREE.Box3();
/** Cheap overlap test: does a circle at (x,z) intersect any collider box at torso height? */
function circleBlocked(collider, x, z, y, radius) {
  _testBox.min.set(x - radius, y + 0.35, z - radius);
  _testBox.max.set(x + radius, y + 1.5, z + radius);
  for (const {box} of collider.boxes) {
    if (box.intersectsBox(_testBox)) return true;
  }
  return false;
}

function wrapAngle(a) {
  while (a > Math.PI) a -= Math.PI * 2;
  while (a < -Math.PI) a += Math.PI * 2;
  return a;
}

function _copyOrNew(existing, v) {
  return existing ? existing.copy(v) : v.clone();
}

/**
 * `NavGrid.nearestWalkable` returns null when the whole grid is blocked, and a bot handed null stops
 * dead. Falling back to the unsnapped point is strictly better: the path follower will walk at it,
 * the slide-move will refuse to enter geometry, and the bot keeps looking alive.
 */
function walkableOr(nav, v) {
  return nav.nearestWalkable(v) ?? v;
}

/**
 * Spawn a bot squad. Weapons and skills are dealt out rather than randomised independently, so every
 * match has a known shape: a few elites, a lot of regulars, and at least one of each weapon.
 * @returns {Promise<Bot[]>}
 */
export async function spawnBots({assets, count, positions, rng, scene, progress}) {
  const clones = await assets.gltfClones('/assets/gta5_city/assets/soldier.glb', count);
  progress?.(0.9);

  const skills = [];
  for (let i = 0; i < count; i++) {
    const r = i / Math.max(1, count - 1);
    skills.push(r < 0.25 ? 'rookie' : r < 0.7 ? 'regular' : r < 0.92 ? 'veteran' : 'elite');
  }
  // Shuffle so difficulty is not correlated with spawn position.
  for (let i = skills.length - 1; i > 0; i--) {
    const j = Math.floor(rng() * (i + 1));
    [skills[i], skills[j]] = [skills[j], skills[i]];
  }

  const bots = [];
  for (let i = 0; i < count; i++) {
    const g = clones[i];
    const model = g.scene;
    model.position.copy(positions[i % positions.length]);
    // Tint each soldier slightly differently so a firefight is not against fifteen identical men.
    // Cloning the material per bot is the cost of that; fifteen extra MeshStandardMaterials is
    // nothing next to fifteen extra skeletons, which we are already paying for.
    model.traverse((o) => {
      if (!o.isMesh) return;
      const m = (Array.isArray(o.material) ? o.material[0] : o.material)?.clone();
      if (!m) return;
      m.color.offsetHSL((rng() - 0.5) * 0.05, (rng() - 0.5) * 0.14, (rng() - 0.5) * 0.16);
      o.material = m;
      o.castShadow = true;
      o.receiveShadow = true;
    });
    scene.add(model);

    const mixer = new THREE.AnimationMixer(model);
    bots.push(new Bot({
      id: i + 1,
      name: BOT_NAMES[i % BOT_NAMES.length],
      model, mixer, clips: g.clips,
      position: positions[i % positions.length],
      weapon: LOOT_WEAPONS[Math.floor(rng() * LOOT_WEAPONS.length)] ?? 'ak',
      skill: skills[i],
      rng,
    }));
  }
  return bots;
}
