/* ═══════════════════════════════════════════════════════════════════════════
   ENEMY — the blight, and the only thing in the sanctum that wants you gone.

   Xbot ships no attack clip (agree / headShake / idle / run / sad_pose /
   sneak_pose / walk), so the strike is animated by hand: crouch and lean back
   through the wind-up, then lunge bodily forward. That reads better than a
   canned swing would anyway — the tell is a silhouette change, and silhouette
   is the only thing still legible at the distance a third-person camera keeps.

   Rigs are pooled. One sentinel is a 49k-triangle skinned mesh and cloning one
   mid-fight is a visible hitch, so a dissolved sentinel is reset and parked
   rather than discarded; only the first few spawns ever pay for a clone.
   ═══════════════════════════════════════════════════════════════════════════ */

const _sA = V3(), _sB = V3(), _sC = V3();
const _sUp = V3(0, 1, 0);
const _sCol = new THREE.Color();
/** hdr() allocates; this is the same thing into a scratch colour. */
const tint = (hex, mult) => _sCol.setHex(hex).multiplyScalar(mult);

const SENTINEL_H = 2.05;          // a head taller than the warden, on purpose
const BLIGHT_BOLT = { speed: 26, life: 2.4, damage: 13, radius: 0.55 };

/** The wound: a core at the chest, an ember at the eyes, a ring on the ground.
 *
 *  Sized in one place because six code paths animate these numbers, and the first
 *  pass had them scattered as literals — which is how a 1.5 m additive glow ended
 *  up sitting on a 2.05 m figure. Additive at that size does not read as a wound,
 *  it repaints the whole torso, so every sentinel rendered as a flat crimson
 *  silhouette with no form and the ground ring laid a two-metre pink disc across
 *  the marble. Small and hot beats large and washed. */
const WOUND = {
  core: 0.74, coreOp: 0.74,
  eye: 0.27, eyeOp: 0.85,
  ring: 0.95, bossRing: 2.7, ringOp: 0.30,
};
const ringBase = (e) => (e.isBoss ? WOUND.bossRing : WOUND.ring);

const ENEMIES = {
  list: [],
  pool: [],
  boss: null,
  spawnedTotal: 0,

  init(game, assets) {
    this.game = game;
    this.assets = assets;
    this.scene = game.scene;
    this.hasModel = !!(assets && assets.sentinel);

    /* shared geometry — one ring, one shard, however many enemies */
    this.ringGeo = new THREE.RingGeometry(0.62, 0.92, 40, 1);
    this.ringGeo.rotateX(-Math.PI / 2);
    this.shardGeo = new THREE.OctahedronGeometry(0.34, 0);

    /* wave director state */
    this.wave = 0;
    this.remaining = 0;
    this.spawnClock = 1.2;
    this.breather = 0;
    this.bossSpawned = false;

    bus.on('beam-move', (b) => this._onBeam(b));
    bus.on('pulse', (e) => this._onPulse(e));

    /* Two sentinels are placed by hand before the director takes over: at fixed
       spots inside the player's opening view, so the very first screenshot of a
       run already shows what the game is about. Everything after is seeded RNG,
       so runs still diff cleanly against each other. */
    this._opening = [
      { at: 1.1, pos: V3(-6.5, 0, 3.0) },
      { at: 3.4, pos: V3(7.8, 0, 1.2) },
    ];
    this._openingAt = 0;
  },

  /* ── construction ─────────────────────────────────────────────────────────── */

  /** A fresh rig, from the GLB when we have it and from primitives when we don't.
   *  The fallback is not decoration: an invisible enemy is an unplayable game. */
  _build(isBoss) {
    const rig = new THREE.Group();
    const scale = isBoss ? CFG.boss.scale : 1;
    const height = SENTINEL_H * scale;
    let model = null, mixer = null, actions = null;

    const inst = this.hasModel ? instantiate('sentinel') : null;
    if (inst) {
      model = inst.scene;
      mixer = inst.mixer;
      actions = inst.actions;
      fitHeight(model, height);
      setShadow(model, true, false);          // they receive nothing; they are the dark
      rig.add(model);
    } else {
      const body = new THREE.Mesh(
        new THREE.CapsuleGeometry(0.42 * scale, height - 0.84 * scale, 8, 14),
        new THREE.MeshStandardMaterial({ color: PAL.obsidian, roughness: 0.5, metalness: 0.6 }));
      body.position.y = height * 0.5;
      body.castShadow = true;
      rig.add(body);
      model = body;
    }

    const e = {
      isBoss, rig, model, mixer, actions, cur: '',
      pos: rig.position,
      height, scale,
      radius: isBoss ? 1.55 : 0.5,
      aimY: height * 0.55,
      modelY0: model.position.y,
      health: isBoss ? CFG.boss.health : CFG.enemy.health,
      maxHealth: isBoss ? CFG.boss.health : CFG.enemy.health,
      state: 'rise', t: 0,
      facing: 0, vel: V3(),
      atkCool: isBoss ? 1.4 : rand(0.4, 1.2),
      flash: 0, dead: false,
      staggerT: 0,
      struck: false,
      lunge: V3(0, 0, 1),
      mats: [],
      shards: [],
      light: null,
      stepPhase: 0,
    };

    /* Obsidian, but not black. At the albedo this started on (0x1a1a20) the sun
       contributes about a third of what a 0.8 emissive does, so the lighting had
       nothing to shape and every sentinel drew as one uniform crimson silhouette —
       legible as a threat, useless as a sculpture. Lift the base into stone range,
       drop the emissive to a seam glow, and let the chest wound carry the blight. */
    eachMaterial(model, (m) => {
      m.color = new THREE.Color(0x2b2a33).lerp(new THREE.Color(0x494452), 0.42);
      m.roughness = 0.6;
      m.metalness = 0.34;
      if (m.emissive) {
        m.emissive = new THREE.Color(PAL.blightDim);
        m.emissiveIntensity = 0.22;
      }
      m.envMapIntensity = 0.95;
      e.mats.push({ m, ei: m.emissiveIntensity != null ? m.emissiveIntensity : 0 });
    });

    /* the wound: a core at the chest, a smaller ember where the eyes would be */
    e.core = this._sprite(PAL.blight, WOUND.core * scale, WOUND.coreOp);
    e.core.position.set(0, height * 0.56, 0.1 * scale);
    rig.add(e.core);
    e.eye = this._sprite(0xff8fa8, WOUND.eye * scale, WOUND.eyeOp);
    e.eye.position.set(0, height * 0.9, 0.14 * scale);
    rig.add(e.eye);

    /* ground ring — the cheapest possible read on "where is it, and is it winding up" */
    e.ring = new THREE.Mesh(this.ringGeo, new THREE.MeshBasicMaterial({
      color: hdr(PAL.blight, 1.1), transparent: true, opacity: WOUND.ringOp,
      blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide, fog: false,
    }));
    e.ring.position.y = 0.045;
    e.ring.scale.setScalar(ringBase(e));
    e.ring.renderOrder = 2;
    rig.add(e.ring);

    if (isBoss) {
      e.light = new THREE.PointLight(PAL.blight, 40, 40, 2);
      e.light.position.set(0, height * 0.6, 0);
      rig.add(e.light);
      for (let i = 0; i < 5; i++) {
        const s = new THREE.Mesh(this.shardGeo, new THREE.MeshStandardMaterial({
          color: PAL.blightDim, emissive: new THREE.Color(PAL.blight),
          emissiveIntensity: 2.6, roughness: 0.3, metalness: 0.5,
        }));
        s.castShadow = false;
        s.scale.setScalar(rand(0.8, 1.5) * scale * 0.5);
        rig.add(s);
        e.shards.push({ mesh: s, a: (i / 5) * TAU, r: 2.2 + rand(-0.4, 0.6), y: rand(0.4, 0.95), sp: rand(0.5, 1.1) });
      }
    }

    this.scene.add(rig);
    return e;
  },

  _sprite(color, scale, opacity) {
    const s = new THREE.Sprite(new THREE.SpriteMaterial({
      map: TEX.glow, color: hdr(color, 1.2), transparent: true, opacity,
      blending: THREE.AdditiveBlending, depthWrite: false, fog: false,
    }));
    s.scale.setScalar(scale);
    return s;
  },

  /* ── spawning ─────────────────────────────────────────────────────────────── */

  _spawnAt(pos, isBoss = false) {
    let e = null;
    if (!isBoss && this.pool.length) {
      e = this.pool.pop();
      e.health = e.maxHealth;
      e.state = 'rise'; e.t = 0;
      e.vel.set(0, 0, 0);
      e.atkCool = rand(0.4, 1.2);
      e.flash = 0; e.dead = false; e.staggerT = 0; e.struck = false;
      e.rig.visible = true;
      e.rig.scale.setScalar(1);
      e.model.rotation.set(0, 0, 0);
      e.model.position.y = e.modelY0;
      if (e.mixer) for (const k in e.actions) e.actions[k].stop();
      e.cur = '';
      this._restoreMats(e);
    } else {
      e = this._build(isBoss);
    }

    e.pos.copy(pos);
    e.pos.y = WORLD.groundY(pos.x, pos.z);
    e.facing = Math.atan2(-pos.x, -pos.z);       // born facing the obelisk
    e.rig.rotation.y = e.facing;
    this.list.push(e);
    this.spawnedTotal++;

    VFX.rift(e.pos, CFG.enemy.spawnTime * 1.15, PAL.blight, e.scale * (isBoss ? 3.4 : 1.2));
    bus.emit('spawn');
    if (isBoss) {
      this.boss = e;
      G.bossActive = true;
      G.bossHealth = e.health;
      bus.emit('boss');
      LOOK.shake(2.4);
      LOOK.flash(0.5);
    }
    return e;
  },

  /** Somewhere on the ring, but never in the player's lap. */
  _pickSpawn() {
    const p = SYS.PLAYER && SYS.PLAYER.pos;
    for (let i = 0; i < 12; i++) {
      const s = WORLD.randomSpawn(15, 39);
      if (!p || dist2D(s, p) > 15) return s;
    }
    return WORLD.randomSpawn(26, 39);
  },

  /* ── damage in ────────────────────────────────────────────────────────────── */

  /** Beam sweep. VFX owns the projectiles and asks us, every frame, per beam,
   *  whether anything it just flew through cares. Player beams look for
   *  sentinels; blight bolts look for the warden. */
  _onBeam(b) {
    if (b.owner === 'player') {
      const reach = Math.max(b.radius, CFG.beam.hitRadius);
      for (let i = 0; i < this.list.length; i++) {
        const e = this.list[i];
        if (e.state === 'rise' || e.state === 'die') continue;
        const r = reach + e.radius;
        const dx = b.pos.x - e.pos.x, dz = b.pos.z - e.pos.z;
        if (dx * dx + dz * dz > r * r) continue;
        if (b.pos.y < e.pos.y - 0.4 || b.pos.y > e.pos.y + e.height + 0.4) continue;
        b.dead = true;
        b.hitPos = b.pos.clone();
        this.hit(e, b.damage, b.pos, b.color.getHex());
        return;
      }
      return;
    }

    const P = SYS.PLAYER;
    if (!P || !P.pos || G.gameOver) return;
    const dx = b.pos.x - P.pos.x, dz = b.pos.z - P.pos.z;
    const r = 0.95;
    if (dx * dx + dz * dz > r * r) return;
    if (b.pos.y < P.pos.y - 0.3 || b.pos.y > P.pos.y + CFG.player.height + 0.3) return;
    b.dead = true;
    b.hitPos = b.pos.clone();
    bus.emit('damage-player', { amount: b.damage, from: b.pos.clone() });
  },

  /** The pulse: no damage worth the name, but it shorts every sentinel it
   *  touches for two and a half seconds, and staggered sentinels take 2.6× from
   *  the beam. The whole combat loop is that trade. */
  _onPulse(ev) {
    if (!ev || !ev.pos) return;
    let caught = 0;
    for (const e of this.list) {
      if (e.state === 'rise' || e.state === 'die') continue;
      const d = dist2D(ev.pos, e.pos);
      if (d > ev.radius + e.radius) continue;
      caught++;
      this.hit(e, ev.damage, ev.pos, PAL.aetherHot, true);
      if (e.dead) continue;
      // the boss shrugs off the stagger itself but still eats a shortened one
      const t = e.isBoss ? ev.stagger * 0.42 : ev.stagger;
      if (e.staggerT < t) {
        e.staggerT = t;
        this._enter(e, 'stagger');
        bus.emit('stagger');
      }
      _sA.copy(e.pos).sub(ev.pos).setY(0);
      if (_sA.lengthSq() > 1e-5) {
        _sA.normalize().multiplyScalar(ev.knockback / (e.isBoss ? 4.5 : 1));
        e.vel.add(_sA);
      }
    }
    if (caught >= 3) bus.emit('toast', { text: `${caught} shorted out`, kind: 'good' });
  },

  hit(e, amount, fromPos, color = PAL.aether, quiet = false) {
    if (e.state === 'rise' || e.state === 'die' || e.dead) return;
    let dmg = amount;
    if (e.state === 'stagger') dmg *= CFG.beam.staggerBonus;
    e.health -= dmg;
    e.flash = CFG.enemy.hitFlash;
    if (e.isBoss) G.bossHealth = Math.max(0, e.health);

    if (!quiet) {
      _sA.copy(e.pos).setY(e.pos.y + e.height * 0.55).sub(fromPos);
      if (_sA.lengthSq() < 1e-6) _sA.set(0, 1, 0); else _sA.normalize().negate();
      VFX.impact(_sB.copy(fromPos), _sA, color, e.state === 'stagger' ? 1.5 : 1);
      bus.emit('impact', { power: e.state === 'stagger' ? 1.5 : 1 });
    }
    // a hit that lands nudges them off their line — reads as weight, costs nothing
    if (!e.isBoss) {
      _sA.copy(e.pos).sub(fromPos).setY(0);
      if (_sA.lengthSq() > 1e-5) e.vel.addScaledVector(_sA.normalize(), 2.2);
    }
    if (e.health <= 0) this._kill(e);
  },

  _kill(e) {
    e.dead = true;
    this._enter(e, 'die');
    e.vel.set(0, 0, 0);
    G.kills++;
    VFX.dissolve(_sA.copy(e.pos).setY(e.pos.y + e.height * 0.45), PAL.blight, e.scale * 1.25);
    bus.emit('dissolve');
    LOOK.ripple(_sB.copy(e.pos).setY(e.pos.y + e.height * 0.4), e.isBoss ? 1.6 : 0.55);
    if (e.isBoss) {
      G.bossHealth = 0;
      LOOK.shake(3.2);
      LOOK.flash(0.8);
      LOOK.hitStop(0.22);
      bus.emit('boss-down');
    } else {
      LOOK.hitStop(0.05);
    }
  },

  /* ── state machine ────────────────────────────────────────────────────────── */

  _enter(e, state) {
    e.state = state;
    e.t = 0;
    e.struck = false;
    if (state === 'hunt') this._play(e, 'run', 0.2);
    else if (state === 'windup') this._play(e, 'idle', 0.12);
    else if (state === 'stagger') this._play(e, 'sad_pose', 0.16);
    else if (state === 'recover') this._play(e, 'idle', 0.18);
  },

  _play(e, name, fade = 0.2) {
    if (!e.mixer || !e.actions || e.cur === name) return;
    const next = e.actions[name];
    if (!next) return;
    const prev = e.cur && e.actions[e.cur];
    next.reset().setEffectiveWeight(1).fadeIn(fade).play();
    if (prev) prev.fadeOut(fade);
    e.cur = name;
  },

  _restoreMats(e) {
    for (const r of e.mats) {
      r.m.emissive.setHex(PAL.blightDim);
      if (r.m.emissiveIntensity != null) r.m.emissiveIntensity = r.ei;
    }
    e.core.material.color.setHex(PAL.blight);
    e.core.material.opacity = WOUND.coreOp;
    e.core.scale.setScalar(WOUND.core * e.scale);
    e.eye.material.opacity = WOUND.eyeOp;
    e.ring.material.opacity = WOUND.ringOp;
    e.ring.material.color.copy(hdr(PAL.blight, 1.1));
  },

  /* ── frame ────────────────────────────────────────────────────────────────── */

  update(dt) {
    const P = SYS.PLAYER;
    const target = P && P.pos ? P.pos : _origin;

    this._director(dt);

    for (let i = this.list.length - 1; i >= 0; i--) {
      const e = this.list[i];
      e.t += dt;
      if (e.flash > 0) e.flash -= dt;
      if (e.staggerT > 0) e.staggerT -= dt;

      switch (e.state) {
        case 'rise':    this._rise(e, dt); break;
        case 'hunt':    this._hunt(e, dt, target, P); break;
        case 'windup':  this._windup(e, dt, target); break;
        case 'strike':  this._strike(e, dt, target); break;
        case 'recover': if (e.t > (e.isBoss ? 0.85 : 0.44)) this._enter(e, 'hunt'); break;
        case 'stagger': if (e.staggerT <= 0) this._enter(e, 'hunt'); break;
        case 'die':     this._die(e, dt); break;
      }

      if (e.state !== 'die') {
        this._integrate(e, dt);
        this._separate(e, i);
      }
      this._dress(e, dt);
      if (e.mixer) e.mixer.update(dt);

      if (e.state === 'die' && e.t > CFG.enemy.dissolveTime) {
        this._retire(e, i);
      }
    }

    /* the Harbinger is tethered to the crystal it came for — visible from
       anywhere on the island, which is the point of it */
    if (this.boss && !this.boss.dead && WORLD.anchors && WORLD.anchors.crystal) {
      VFX.tether(
        _sA.copy(this.boss.pos).setY(this.boss.pos.y + this.boss.height * 0.62),
        WORLD.anchors.crystal, PAL.blight, 0.5 + Math.sin(G.time * 2.2) * 0.16);
    }
  },

  _rise(e, dt) {
    const k = clamp01(e.t / CFG.enemy.spawnTime);
    e.rig.scale.setScalar(0.18 + easeOutBack(k) * 0.82);
    e.model.position.y = e.modelY0 - (1 - k) * 0.5 * e.height;
    e.rig.rotation.y = e.facing + (1 - k) * (1 - k) * 7;
    if (e.t >= CFG.enemy.spawnTime) {
      e.rig.scale.setScalar(1);
      e.model.position.y = e.modelY0;
      this._enter(e, 'hunt');
    }
  },

  _hunt(e, dt, target, P) {
    const C = e.isBoss ? CFG.boss : CFG.enemy;
    const d = dist2D(e.pos, target);
    const dead = G.gameOver || !P || P.health <= 0;

    if (!dead && d < (C.aggroRange || 999)) {
      _sA.copy(target).sub(e.pos).setY(0);
      if (_sA.lengthSq() > 1e-6) {
        _sA.normalize();
        const speed = d < 13 ? C.chargeSpeed : C.speed;
        e.vel.x = damp(e.vel.x, _sA.x * speed, 7, dt);
        e.vel.z = damp(e.vel.z, _sA.z * speed, 7, dt);
        e.facing = dampAngle(e.facing, Math.atan2(_sA.x, _sA.z), 7, dt);
      }
      this._play(e, d < 13 ? 'run' : 'walk', 0.25);
    } else {
      // nothing to chase: drift back toward the plaza and idle
      e.vel.x = damp(e.vel.x, 0, 4, dt);
      e.vel.z = damp(e.vel.z, 0, 4, dt);
      this._play(e, 'idle', 0.3);
    }

    e.atkCool -= dt;
    if (!dead && e.atkCool <= 0 && d < C.attackRange + e.radius) {
      this._enter(e, 'windup');
    }
    // Volley range must start exactly where melee reach ends. `attackRange + 3` left
    // a dead band from 7.75m to 9.2m in which the Harbinger could neither swing nor
    // shoot — and since it moves at 3.4 (7.0 charging) against a warden who runs at
    // 10.4, a player who simply backs away lands in that band and the boss becomes
    // a target dummy. Kiting is supposed to cost you; bolts are how it costs you.
    if (e.isBoss && !dead && e.atkCool <= 0 && d >= C.attackRange + e.radius && d < 34) {
      this._volley(e, target);
      e.atkCool = CFG.boss.attackCooldown * 0.7;
    }
  },

  /** Crouch, lean back, flare the core. Everything about the pose says "now". */
  _windup(e, dt, target) {
    const w = e.isBoss ? 0.72 : CFG.enemy.windup;
    const k = clamp01(e.t / w);
    e.vel.x = damp(e.vel.x, 0, 12, dt);
    e.vel.z = damp(e.vel.z, 0, 12, dt);
    e.model.rotation.x = -0.32 * Math.sin(k * Math.PI * 0.85);
    e.rig.scale.y = 1 - 0.13 * Math.sin(k * Math.PI);
    _sA.copy(target).sub(e.pos).setY(0);
    if (_sA.lengthSq() > 1e-6) e.facing = dampAngle(e.facing, Math.atan2(_sA.x, _sA.z), 12, dt);
    if (e.t >= w) {
      e.model.rotation.x = 0;
      e.rig.scale.y = 1;
      this._enter(e, 'strike');
      _sA.copy(target).sub(e.pos).setY(0);
      if (_sA.lengthSq() < 1e-6) _sA.set(Math.sin(e.facing), 0, Math.cos(e.facing));
      e.lunge.copy(_sA.normalize());
      if (e.isBoss) {
        LOOK.shake(0.5);
      } else {
        e.vel.addScaledVector(e.lunge, 15);
      }
    }
  },

  _strike(e, dt, target) {
    const span = e.isBoss ? 0.34 : 0.22;
    e.model.rotation.x = 0.30 * (1 - clamp01(e.t / span));
    if (!e.struck && e.t > span * 0.35) {
      e.struck = true;
      const C = e.isBoss ? CFG.boss : CFG.enemy;
      const reach = e.isBoss ? CFG.boss.slamRadius : C.attackRange + 0.7;
      const d = dist2D(e.pos, target);

      if (e.isBoss) {
        VFX.shockwave(_sA.copy(e.pos).setY(e.pos.y + 0.1), reach, PAL.blight, 0.7, true);
        LOOK.shake(2.0);
        LOOK.hitStop(0.05);
        for (let i = 0; i < 46; i++) {
          const a = rand(0, TAU);
          VFX.spark(e.pos.x, e.pos.y + 0.3, e.pos.z,
            Math.cos(a) * rand(8, 20), rand(2, 8), Math.sin(a) * rand(8, 20),
            i % 3 ? PAL.blight : PAL.blightDim, rand(0.2, 0.5), rand(0.4, 0.9), -9, 2.2);
        }
        this._volley(e, target, 3, 0.55);
      } else {
        VFX.impact(_sA.copy(e.pos).setY(e.pos.y + e.height * 0.5)
          .addScaledVector(e.lunge, 0.9), e.lunge, PAL.blight, 1.2);
      }
      if (d < reach) bus.emit('damage-player', { amount: C.attackDamage, from: e.pos });
    }
    if (e.t >= span) {
      e.model.rotation.x = 0;
      e.atkCool = (e.isBoss ? CFG.boss : CFG.enemy).attackCooldown;
      this._enter(e, 'recover');
    }
  },

  /** Blight bolts. The boss cannot be kited forever, and dodging is the answer. */
  _volley(e, target, count = 3, spread = 0.34) {
    const muzzleY = e.pos.y + e.height * 0.62;
    _sA.copy(target).setY(target.y + 0.9).sub(_sB.copy(e.pos).setY(muzzleY));
    if (_sA.lengthSq() < 1e-6) return;
    _sA.normalize();
    for (let i = 0; i < count; i++) {
      const a = (i - (count - 1) / 2) * spread;
      _sC.copy(_sA).applyAxisAngle(_sUp, a);
      VFX.beam(_sB.copy(e.pos).setY(muzzleY).addScaledVector(_sC, 1.4), _sC, {
        color: PAL.blight, damage: BLIGHT_BOLT.damage, radius: BLIGHT_BOLT.radius,
        speed: BLIGHT_BOLT.speed, life: BLIGHT_BOLT.life, owner: 'blight',
      });
    }
    bus.emit('shoot');
  },

  _die(e, dt) {
    const k = clamp01(e.t / CFG.enemy.dissolveTime);
    e.rig.scale.setScalar(1.001 - easeInCubic(k));
    e.model.position.y = e.modelY0 - k * 0.7 * e.height;
    e.rig.rotation.y += dt * (2 + k * 6);
    for (const r of e.mats) {
      r.m.emissive.setHex(PAL.blight);
      if (r.m.emissiveIntensity != null) r.m.emissiveIntensity = (1 - k) * 5;
    }
    e.core.material.opacity = (1 - k) * WOUND.coreOp;
    e.core.scale.setScalar(WOUND.core * e.scale * (1 + k * 3.4));
    e.eye.material.opacity = (1 - k) * WOUND.eyeOp;
    e.ring.material.opacity = (1 - k) * WOUND.ringOp;
    if (e.light) e.light.intensity = (1 - k) * 40;
    if (G.frame % 2 === 0) {
      VFX.spark(e.pos.x + rand(-0.6, 0.6) * e.scale, e.pos.y + rand(0.2, e.height),
        e.pos.z + rand(-0.6, 0.6) * e.scale, rand(-1, 1), rand(1.5, 5), rand(-1, 1),
        PAL.blight, rand(0.12, 0.3), rand(0.4, 0.9), -1.5, 1.4);
    }
  },

  /** Velocity → position, with the world having the last word. */
  _integrate(e, dt) {
    e.vel.y = 0;
    _sA.copy(e.vel).multiplyScalar(dt);
    e.pos.add(_sA);
    e.vel.multiplyScalar(1 - Math.min(1, dt * (e.state === 'strike' ? 3.2 : 6.5)));
    WORLD.resolve(e.pos, e.radius);
    e.pos.y = WORLD.groundY(e.pos.x, e.pos.z);
    e.rig.rotation.y = e.facing;

    // footfalls, spaced by distance so they stay in step at any speed
    const sp = Math.hypot(e.vel.x, e.vel.z);
    if (sp > 1.2 && e.state !== 'die') {
      e.stepPhase += sp * dt;
      const gap = e.isBoss ? 3.2 : 1.8;
      if (e.stepPhase > gap) {
        e.stepPhase = 0;
        VFX.footfall(e.pos, e.isBoss);
        if (e.isBoss) LOOK.shake(0.22);
      }
    }
  },

  /** Keep them from occupying the same cubic metre. n ≤ 9, so brute force. */
  _separate(e, i) {
    for (let j = i - 1; j >= 0; j--) {
      const o = this.list[j];
      if (o.state === 'die' || o.state === 'rise') continue;
      const dx = e.pos.x - o.pos.x, dz = e.pos.z - o.pos.z;
      const min = e.radius + o.radius + 0.25;
      const d2 = dx * dx + dz * dz;
      if (d2 > min * min || d2 < 1e-6) continue;
      const d = Math.sqrt(d2), push = (min - d) * 0.5;
      const nx = dx / d, nz = dz / d;
      const wE = o.isBoss ? 1 : 0.5, wO = e.isBoss ? 1 : 0.5;
      e.pos.x += nx * push * wE; e.pos.z += nz * push * wE;
      o.pos.x -= nx * push * wO; o.pos.z -= nz * push * wO;
    }
  },

  /** Everything that is only there to be looked at. */
  _dress(e, dt) {
    if (e.state === 'die') return;
    const stag = e.state === 'stagger';
    const wind = e.state === 'windup';
    const k = wind ? clamp01(e.t / (e.isBoss ? 0.72 : CFG.enemy.windup)) : 0;

    // hit flash overrides everything for an eighth of a second
    if (e.flash > 0) {
      const f = e.flash / CFG.enemy.hitFlash;
      for (const r of e.mats) {
        r.m.emissive.setHex(0xffffff);
        if (r.m.emissiveIntensity != null) r.m.emissiveIntensity = r.ei + f * 4.5;
      }
    } else {
      const hex = stag ? PAL.aether : PAL.blightDim;
      const boost = wind ? k * 2.6 : 0;
      for (const r of e.mats) {
        r.m.emissive.setHex(hex);
        if (r.m.emissiveIntensity != null) r.m.emissiveIntensity = r.ei * (stag ? 1.8 : 1) + boost;
      }
    }

    const pulse = 1 + Math.sin(G.time * (stag ? 14 : 3.4) + e.height) * (stag ? 0.22 : 0.09);
    e.core.material.color.copy(tint(stag ? PAL.aether : PAL.blight, 1.2));
    e.core.scale.setScalar(WOUND.core * e.scale * pulse * (1 + k * 1.5));
    e.core.material.opacity = stag ? 0.56 : WOUND.coreOp;
    e.eye.material.color.copy(tint(stag ? PAL.aetherHot : 0xff8fa8, 1.2));
    e.eye.material.opacity = stag ? 0.45 : WOUND.eyeOp;

    // the wind-up is nearly all of the ring's job, so it gets nearly all of its
    // brightness: idle sits low enough to leave the marble alone, k drives the tell
    e.ring.material.color.copy(tint(stag ? PAL.aether : PAL.blight, 1.1 + k * 2.6));
    e.ring.material.opacity = (stag ? 0.2 : WOUND.ringOp) + k * 0.5;
    e.ring.scale.setScalar(ringBase(e) * (1 + k * 0.4));
    e.ring.rotation.y += dt * (stag ? -1.2 : 0.7);

    if (e.light) e.light.intensity = 34 + Math.sin(G.time * 5) * 6 + k * 60;

    for (const s of e.shards) {
      s.a += dt * s.sp * (stag ? 0.2 : 1);
      const r = s.r * e.scale * (1 + k * 0.25);
      s.mesh.position.set(Math.cos(s.a) * r, e.height * s.y, Math.sin(s.a) * r);
      s.mesh.rotation.y += dt * 1.7;
      s.mesh.rotation.x += dt * 1.1;
      s.mesh.material.emissiveIntensity = 2.6 + Math.sin(G.time * 4 + s.a) * 0.8 + k * 4;
    }

    // if it dies in the light, it dies faster — advertise the lit zones on the body
    if (inLight(e.pos) && G.frame % 6 === 0) {
      VFX.spark(e.pos.x + rand(-0.4, 0.4), e.pos.y + rand(0.5, e.height), e.pos.z + rand(-0.4, 0.4),
        rand(-0.4, 0.4), rand(0.8, 2.2), rand(-0.4, 0.4), PAL.gold, rand(0.07, 0.16), rand(0.3, 0.7), -1, 2);
    }
  },

  _retire(e, i) {
    this.list.splice(i, 1);
    if (e.isBoss) {
      this.scene.remove(e.rig);
      eachMaterial(e.rig, (m) => m.dispose());
      if (this.boss === e) this.boss = null;
      return;
    }
    e.rig.visible = false;
    e.rig.scale.setScalar(1);
    e.model.position.y = e.modelY0;
    if (e.light) e.light.intensity = 0;
    this.pool.push(e);
  },

  /* ── the director ─────────────────────────────────────────────────────────── */

  _director(dt) {
    if (G.gameOver) return;
    const D = CFG.director;
    const ph = clamp(G.phase, 0, D.waveSize.length - 1);

    // hand-placed opening, so the first thing you see is a sentinel
    if (this._openingAt < this._opening.length) {
      const o = this._opening[this._openingAt];
      if (G.time >= o.at) { this._openingAt++; this._spawnAt(o.pos); }
      return;
    }

    if (G.braziersLit >= 4 && !this.bossSpawned) {
      this.bossSpawned = true;
      const p = SYS.PLAYER && SYS.PLAYER.pos;
      _sA.copy(WORLD.randomSpawn(19, 26));
      if (p && dist2D(_sA, p) < 14) _sA.multiplyScalar(-1);
      this._spawnAt(_sA, true);
      return;
    }

    const alive = this.aliveCount();
    const cap = this.bossSpawned ? 2 : D.maxAlive[ph];

    if (this.breather > 0) { this.breather -= dt; return; }

    if (this.remaining <= 0) {
      if (alive > 0) return;                       // clear the field first
      this.wave++;
      this.remaining = this.bossSpawned
        ? 2
        : D.waveSize[ph] + Math.floor(this.wave / D.waveSize.length);
      this.spawnClock = 0.5;
      this.breather = this.wave > 1 ? 3.2 : 0;
      if (!this.bossSpawned) bus.emit('wave', this.wave);
      return;
    }

    this.spawnClock -= dt;
    if (this.spawnClock > 0 || alive >= cap) return;
    this.spawnClock = D.spawnInterval[ph] * (this.bossSpawned ? 2.2 : 1);
    this.remaining--;
    this._spawnAt(this._pickSpawn());
  },

  /* ── queries other systems ask ────────────────────────────────────────────── */

  aliveCount() {
    let n = 0;
    for (const e of this.list) if (e.state !== 'die') n++;
    return n;
  },

  /** Soft aim-assist. Nearest thing inside the reticle cone, angle first so a
   *  distant sentinel dead ahead beats a close one at the edge of vision. */
  nearestInCone(origin, dir, halfAngle, maxDist) {
    const minDot = Math.cos(halfAngle);
    let best = null, bestScore = Infinity;
    for (const e of this.list) {
      if (e.state === 'rise' || e.state === 'die') continue;
      _sA.copy(e.pos).setY(e.pos.y + e.aimY).sub(origin);
      const d = _sA.length();
      if (d > maxDist || d < 1e-3) continue;
      const dot = _sA.divideScalar(d).dot(dir);
      if (dot < minDot) continue;
      const score = (1 - dot) * 42 + d * 0.05;
      if (score < bestScore) { bestScore = score; best = e; }
    }
    return best;
  },

  mapBlips(out) {
    for (const e of this.list) {
      if (e.state === 'die') { continue; }
      if (e.state === 'rise') {
        out.push({ x: e.pos.x, z: e.pos.z, c: MAPC.blight, r: 5.5, ring: true, w: 1.2, a: 0.5 });
        continue;
      }
      const stag = e.state === 'stagger';
      out.push({
        x: e.pos.x, z: e.pos.z,
        c: stag ? MAPC.aether : MAPC.blight,
        r: e.isBoss ? 6.5 : 3.2,
        glow: true,
        a: stag ? 0.75 : 1,
      });
      if (e.isBoss) {
        out.push({ x: e.pos.x, z: e.pos.z, c: MAPC.blight, r: 10, ring: true, w: 1.4, a: 0.55 });
      }
    }
  },
};
