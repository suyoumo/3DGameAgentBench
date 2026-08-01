/* ═══════════════════════════════════════════════════════════════════════════
   PLAYER — the warden: movement, the camera rig, two aether abilities, the
   animation state machine, and the wisp fox that trots after her.

   The engine's CameraController is a rigid offset follower with no yaw, pitch,
   occlusion or shake, so we leave its target null and drive game.camera here.
   Camera work happens at the end of update(), after the body has settled, and
   before LOOK.update() re-aims the shadow frustum at us.

   Keyboard alone is a complete control set: Q/E turn the camera, and the rig
   auto-aligns behind the direction of travel whenever the mouse is idle.
   ═══════════════════════════════════════════════════════════════════════════ */

const _pA = V3(), _pB = V3(), _pC = V3(), _pD = V3();
const MODEL_YAW = 0;          // RobotExpressive faces local +Z; flip by PI if not
const AIM_CONE = 0.30;        // rad — soft lock half-angle, generous for keyboard
const AIM_RANGE = 42;

/* Seconds an action press stays live after the button is already back up.
   A tap can begin *and end* between two frames — a scripted click does it every
   time, and a fast human one does it at 120 fps — and neither the live mouse
   flag nor the engine's isJustPressed() can see such a press: InputManager
   diffs key state inside its own per-frame update(), so a down/up pair that
   never spans a frame boundary leaves no trace in either. Latching the intent
   off the raw DOM event fixes that, and buys the standard action-game courtesy
   of honouring a press made a few frames too early — the buffered jump fires on
   landing, the buffered beam on cooldown expiry. */
const INPUT_BUFFER = 0.14;
const KEY_ACTION = {
  KeyJ: 'fire', KeyK: 'pulse', Space: 'jump', ShiftLeft: 'dash', ShiftRight: 'dash',
};

const PLAYER = {
  /* ── published state (read by main.js, hud.js, enemy.js) ───────────────── */
  pos: null,
  facing: 0,
  health: 100,
  light: 100,
  speed: 0,
  grounded: true,
  state: 'idle',
  carrying: null,
  cool: { beam: 0, pulse: 0, dash: 0, leap: 0 },
  buf: { fire: 0, pulse: 0, jump: 0, dash: 0 },

  /* ── init ──────────────────────────────────────────────────────────────── */
  init(game, assets) {
    const P = CFG.player;
    this.game = game;
    this.input = game.input;
    this.cam = game.camera;
    this.health = P.maxHealth;
    this.light = P.maxLight;

    this.pos = V3(0, 0, 16);
    this.pos.y = WORLD.groundY(this.pos.x, this.pos.z);
    this.vel = V3();
    this.moveDir = V3();
    this.rig = new THREE.Group();
    this.rig.position.copy(this.pos);
    game.scene.add(this.rig);

    /* body */
    if (assets && assets.robot) {
      const a = assets.robot;
      this.model = a.scene;
      fitHeight(this.model, P.height);
      this.model.rotation.y = MODEL_YAW;
      setShadow(this.model, true, true);
      // warm the robot's plating a touch and give the visor a live glow
      eachMaterial(this.model, (m) => {
        if (!m.color) return;
        m.envMapIntensity = 1.15;
        if (m.name && /glass|eye|visor|lens/i.test(m.name)) {
          m.emissive = new THREE.Color(PAL.aetherHot);
          m.emissiveIntensity = 2.2;
          m.toneMapped = true;
        } else {
          m.emissive = new THREE.Color(PAL.aether);
          m.emissiveIntensity = 0.06;
        }
      });
      this.rig.add(this.model);
      this.mixer = a.mixer;
      this.actions = a.actions || {};
      for (const k in this.actions) {
        this.actions[k].setEffectiveWeight(0);
        this.actions[k].enabled = true;
        this.actions[k].play();
      }
      this._cur = null;
      this._play('Idle', 0);
    } else {
      // never leave the player invisible: a stand-in that still reads as a body
      const g = new THREE.Group();
      const body = new THREE.Mesh(new THREE.CapsuleGeometry(0.34, 0.9, 6, 12),
        new THREE.MeshStandardMaterial({ color: PAL.marble, roughness: 0.5, metalness: 0.2 }));
      body.position.y = 0.94; body.castShadow = true;
      g.add(body);
      this.rig.add(g);
      this.model = g;
    }

    /* the aether core at the chest: the light meter, made diegetic */
    this.core = new THREE.Sprite(new THREE.SpriteMaterial({
      map: TEX.glow, color: PAL.aetherHot, transparent: true, opacity: 0.85,
      blending: THREE.AdditiveBlending, depthWrite: false, fog: false,
    }));
    this.core.position.set(0, P.height * 0.62, 0.19);
    this.rig.add(this.core);
    this.coreLight = new THREE.PointLight(PAL.aether, 2.2, 9, 2);
    this.coreLight.position.copy(this.core.position);
    this.rig.add(this.coreLight);

    /* where a carried relic rides */
    this.holdAnchor = new THREE.Object3D();
    this.holdAnchor.position.set(0, P.height * 1.02, 0.16);
    this.rig.add(this.holdAnchor);

    /* the fox */
    this._initFox(game, assets);

    /* input */
    this.yaw = Math.PI;               // start looking back at the obelisk
    this.pitch = 0.40;
    this.camPos = V3();
    this.camLook = V3();
    this._lookIdle = 9;
    this.mouse = { dx: 0, dy: 0, fire: false, pulse: false };
    this._bindInput(game);

    /* runtime */
    this._coyote = 0;
    this._iFrames = 0;
    this._dashT = 0;
    this._dashDir = V3(0, 0, 1);
    this._oneShot = 0;
    this._stepDist = 0;
    this._aimTarget = null;
    this._deadT = 0;

    bus.on('damage-player', (e) => this.hurt(e));

    this.facing = Math.atan2(-this.pos.x, -this.pos.z);
    this.rig.rotation.y = this.facing + MODEL_YAW;
    this._placeCamera(true);
  },

  _initFox(game, assets) {
    if (!assets || !assets.fox) return;
    const f = assets.fox;
    this.fox = { obj: f.scene, mixer: f.mixer, actions: f.actions || {}, cur: null };
    /* A wisp, not a dog.
     *
     * The first pass left the GLB's own grey albedo in place and parked a point light
     * inside the fox's head. That lit its snout to a blown-out white blob, left the
     * rest a flat grey silhouette, and had it cast a hard shadow — so the companion
     * read as roadkill with a torch, a metre from the lens, permanently. Recolour it
     * into the aether instead: cool albedo, emissive doing most of the work, a soft
     * aura sprite for the bloom to grab, and the light lifted clear of the mesh so it
     * spills onto the marble rather than the muzzle.
     *
     * The second pass probed live and found the recolour landed — and changed nothing,
     * because the GLB's diffuse atlas (orange pelt) still MULTIPLIED the cool albedo
     * into mud, and the fox heeled 1.5 m straight behind the warden: dead on the
     * camera axis, eclipsed by her body, two pixels of glow at her feet. A spirit
     * keeps no mortal pelt (map = null) and holds the flank, not the camera line. */
    fitHeight(this.fox.obj, 0.85);
    setShadow(this.fox.obj, false, false);        // spirits do not cast
    this.fox.mats = [];
    eachMaterial(this.fox.obj, (m) => {
      if (!m.color) return;
      m.map = null;                               // the pelt atlas multiplies to mud
      m.color = new THREE.Color(0x9fd4e8);
      m.emissive = new THREE.Color(PAL.aether);
      /* Emissive is a balance, found the slow way. At 1.6 it flattened the fox into
       * a paper cutout — no form shading survives a uniform glow. At 0.6 the first
       * backlit frame turned it into a black silhouette with a burning tail. At ~1
       * the sun's diffuse term (~2.0 on this albedo) still wins in daylight, so it
       * reads as an animal — and in shadow the emissive wins, so it reads as a
       * spirit. Both of those are correct. */
      m.emissiveIntensity = 1.05;
      m.roughness = 0.36;
      m.metalness = 0.0;
      m.envMapIntensity = 1.3;
      m.needsUpdate = true;
      this.fox.mats.push(m);
    });
    this.fox.pos = V3(this.pos.x - 1.6, 0, this.pos.z - 1.6);
    this.fox.obj.position.copy(this.fox.pos);
    this.fox.yaw = 0;
    this.fox.emberT = 0;
    game.scene.add(this.fox.obj);
    for (const k in this.fox.actions) {
      this.fox.actions[k].setEffectiveWeight(0);
      this.fox.actions[k].enabled = true;
      this.fox.actions[k].play();
    }
    this._foxPlay('Survey', 0);
    // a wisp needs to glow, or it is just a fox — but the halo must stay smaller
    // than the animal, or the animal becomes the halo
    this.fox.aura = new THREE.Sprite(new THREE.SpriteMaterial({
      map: TEX.glowSoft, color: hdr(PAL.aether, 1.15), transparent: true, opacity: 0.24,
      blending: THREE.AdditiveBlending, depthWrite: false, fog: false,
    }));
    this.fox.aura.scale.setScalar(0.8);
    this.fox.aura.position.set(0, 0.38, 0);
    this.fox.obj.add(this.fox.aura);
    this.fox.light = new THREE.PointLight(PAL.aether, 5, 6, 2);
    this.fox.light.position.set(0, 0.82, 0);
    this.fox.obj.add(this.fox.light);
  },

  _bindInput(game) {
    const dom = game.renderer.domElement;
    const press = (action) => { this.buf[action] = INPUT_BUFFER; };

    dom.addEventListener('mousedown', (e) => {
      if (e.button === 2) { this.mouse.pulse = true; press('pulse'); e.preventDefault(); return; }
      if (e.button === 0) {
        this.mouse.fire = true;
        press('fire');
        // one click both captures the pointer and shoots — never a wasted click
        if (document.pointerLockElement !== dom && !G.gameOver) {
          const r = dom.requestPointerLock && dom.requestPointerLock();
          if (r && r.catch) r.catch(() => {});
        }
      }
    });
    window.addEventListener('mouseup', (e) => {
      if (e.button === 0) this.mouse.fire = false;
      if (e.button === 2) this.mouse.pulse = false;
    });
    dom.addEventListener('contextmenu', (e) => e.preventDefault());

    // Actions latch here rather than being read off the engine's key state; see
    // INPUT_BUFFER. Auto-repeat is ignored so holding a key is not a machine gun.
    window.addEventListener('keydown', (e) => {
      if (e.repeat) return;
      const action = KEY_ACTION[e.code];
      if (action) press(action);
    });

    window.addEventListener('mousemove', (e) => {
      if (document.pointerLockElement !== dom) return;
      this.mouse.dx += e.movementX || 0;
      this.mouse.dy += e.movementY || 0;
    });
    document.addEventListener('pointerlockchange', () => {
      document.body.classList.toggle('pointer-locked', document.pointerLockElement === dom);
    });
    // a wheel nudge on the follow distance costs nothing and players expect it
    dom.addEventListener('wheel', (e) => {
      this._distBias = clamp((this._distBias || 0) + Math.sign(e.deltaY) * 0.6, -2.6, 5.5);
      e.preventDefault();
    }, { passive: false });
  },

  /* ── animation ─────────────────────────────────────────────────────────── */
  _play(name, fade = 0.2) {
    if (!this.actions || !this.actions[name] || this._cur === name) return;
    const next = this.actions[name];
    const prev = this._cur && this.actions[this._cur];
    next.reset().setEffectiveTimeScale(1).setEffectiveWeight(1).play();
    if (prev) prev.crossFadeTo(next, fade, false);
    else next.fadeIn(fade);
    this._cur = name;
  },

  /** play a clip once at full weight, then fall back to the locomotion state */
  _once(name, hold) {
    if (!this.actions || !this.actions[name]) return;
    const a = this.actions[name];
    a.reset();
    a.setLoop(THREE.LoopOnce, 1);
    a.clampWhenFinished = true;
    a.setEffectiveWeight(1).play();
    if (this._cur && this.actions[this._cur]) this.actions[this._cur].crossFadeTo(a, 0.08, false);
    this._cur = name;
    this._oneShot = hold;
  },

  _foxPlay(name, fade = 0.24) {
    const f = this.fox;
    if (!f || !f.actions[name] || f.cur === name) return;
    const next = f.actions[name];
    const prev = f.cur && f.actions[f.cur];
    next.reset().setEffectiveWeight(1).play();
    if (prev) prev.crossFadeTo(next, fade, false);
    else next.fadeIn(fade);
    f.cur = name;
  },

  /* ── damage ────────────────────────────────────────────────────────────── */
  hurt(e) {
    if (G.gameOver || this.health <= 0) return;
    if (this._iFrames > 0 || this._dashT > 0) return;
    const amount = (e && e.amount) || 10;
    this.health = Math.max(0, this.health - amount);
    this._iFrames = CFG.player.iFrames;
    G.hitsTaken++;
    LOOK.hurt(0.75);
    LOOK.shake(0.9 + amount * 0.02);
    LOOK.hitStop(0.05);
    bus.emit('hurt', { amount, fatal: this.health <= 0 });
    if (e && e.from) {
      _pA.copy(this.pos).sub(e.from).setY(0);
      if (_pA.lengthSq() > 1e-5) {
        _pA.normalize();
        this.vel.addScaledVector(_pA, 6.5);
        VFX.impact(_pB.copy(this.pos).setY(this.pos.y + 1.0), _pA, PAL.blight, 1.1);
      }
    }
    if (this.health <= 0) this._die();
  },

  _die() {
    this.state = 'dead';
    this._deadT = 0;
    this._play('Death', 0.12);
    if (this.actions && this.actions.Death) {
      this.actions.Death.setLoop(THREE.LoopOnce, 1);
      this.actions.Death.clampWhenFinished = true;
    }
    G.gameOver = true;
    G.gameWon = false;
    LOOK.shake(2.0);
    VFX.dissolve(this.pos, PAL.blight, 1.4);
    bus.emit('gameover', false);
  },

  /* ── frame ─────────────────────────────────────────────────────────────── */
  update(dt) {
    const P = CFG.player;
    const inp = this.input;

    // mirror health onto G before anything else: LOOK reads it later this frame to
    // drive the low-health grade, and it must be live even on the dead-state path
    G.playerHealth = this.health;

    // cooldowns always tick, even while dead, so the HUD settles cleanly
    this.cool.beam = Math.max(0, this.cool.beam - dt / CFG.beam.cooldown);
    this.cool.pulse = Math.max(0, this.cool.pulse - dt / CFG.pulse.cooldown);
    this.cool.dash = Math.max(0, this.cool.dash - dt / P.dashCooldown);
    this.cool.leap = this.grounded ? 0 : 1;
    this._iFrames = Math.max(0, this._iFrames - dt);
    if (this._oneShot > 0) {
      this._oneShot -= dt;
      if (this._oneShot <= 0 && this._cur) {
        const a = this.actions[this._cur];
        if (a) a.setLoop(THREE.LoopRepeat, Infinity);
        this._cur = null;                       // force the next _play to re-fade
      }
    }

    if (this.state === 'dead') {
      this._deadT += dt;
      if (this.mixer) this.mixer.update(dt);
      this._updateFox(dt);
      this._camera(dt, false);
      return;
    }

    /* ── look ─────────────────────────────────────────────────────────────── */
    const sens = CFG.cam.mouseSens;
    let looked = false;
    if (this.mouse.dx || this.mouse.dy) {
      this.yaw -= this.mouse.dx * sens;
      this.pitch = clamp(this.pitch + this.mouse.dy * sens, CFG.cam.pitchMin, CFG.cam.pitchMax);
      this.mouse.dx = this.mouse.dy = 0;
      looked = true;
    }
    if (inp.isDown('KeyQ')) { this.yaw += dt * 2.3; looked = true; }
    if (inp.isDown('KeyE')) { this.yaw -= dt * 2.3; looked = true; }
    if (inp.isDown('KeyR')) { this.pitch = clamp(this.pitch - dt * 1.5, CFG.cam.pitchMin, CFG.cam.pitchMax); looked = true; }
    if (inp.isDown('KeyV')) { this.pitch = clamp(this.pitch + dt * 1.5, CFG.cam.pitchMin, CFG.cam.pitchMax); looked = true; }
    this._lookIdle = looked ? 0 : this._lookIdle + dt;

    /* ── desired move direction, in camera space ──────────────────────────── */
    /* held in a member, not scratch: the ability calls below reuse _pA..._pD */
    const md = this.moveDir;
    const f = (inp.forward ? 1 : 0) - (inp.backward ? 1 : 0);
    const r = (inp.right ? 1 : 0) - (inp.left ? 1 : 0);
    const sy = Math.sin(this.yaw), cy = Math.cos(this.yaw);
    md.set(sy * f - cy * r, 0, cy * f + sy * r);
    const moving = md.lengthSq() > 1e-4;
    if (moving) md.normalize();

    /* ── abilities ────────────────────────────────────────────────────────── */
    /* Buffered intent decays here, once, before anything reads it. A held mouse
       button or KeyJ still auto-fires through the live flag; the buffer only
       covers presses too short for a frame to notice. */
    const B = this.buf;
    B.fire = Math.max(0, B.fire - dt);
    B.pulse = Math.max(0, B.pulse - dt);
    B.jump = Math.max(0, B.jump - dt);
    B.dash = Math.max(0, B.dash - dt);

    const sprint = inp.sprint;
    if (B.dash > 0) this._tryDash(md, moving);
    if (this.mouse.fire || inp.isDown('KeyJ') || B.fire > 0) this._tryBeam();
    if (this.mouse.pulse || B.pulse > 0) this._tryPulse();
    if (B.jump > 0) this._tryJump();

    /* ── horizontal motion ────────────────────────────────────────────────── */
    let top = this.carrying ? P.carrySpeed : (sprint ? P.runSpeed : P.walkSpeed);
    if (this._dashT > 0) {
      this._dashT -= dt;
      this.vel.x = this._dashDir.x * P.dashSpeed;
      this.vel.z = this._dashDir.z * P.dashSpeed;
      VFX.spark(this.pos.x, this.pos.y + 0.8, this.pos.z,
        rand(-1.2, 1.2), rand(0.4, 2.0), rand(-1.2, 1.2), PAL.aether, rand(0.16, 0.34), 0.36, -1.5, 3.2);
    } else if (moving) {
      this.vel.x = damp(this.vel.x, md.x * top, P.accel * 0.09, dt);
      this.vel.z = damp(this.vel.z, md.z * top, P.accel * 0.09, dt);
      this.facing = dampAngle(this.facing, Math.atan2(md.x, md.z), P.turnRate, dt);
    } else {
      this.vel.x = damp(this.vel.x, 0, P.decel * 0.14, dt);
      this.vel.z = damp(this.vel.z, 0, P.decel * 0.14, dt);
    }

    /* ── gravity, ground, jump window ─────────────────────────────────────── */
    this.vel.y -= P.gravity * dt;
    this.pos.x += this.vel.x * dt;
    this.pos.z += this.vel.z * dt;
    this.pos.y += this.vel.y * dt;

    WORLD.resolve(this.pos, 0.42);
    const gy = WORLD.groundY(this.pos.x, this.pos.z);
    if (this.pos.y <= gy) {
      if (!this.grounded && this.vel.y < -6) {
        VFX.footfall(this.pos, true);
        LOOK.shake(Math.min(0.7, -this.vel.y * 0.035));
      }
      this.pos.y = gy;
      this.vel.y = 0;
      this.grounded = true;
      this._coyote = P.coyoteTime;
    } else {
      this.grounded = false;
      this._coyote = Math.max(0, this._coyote - dt);
    }

    /* falling off the plaza edge is fatal, and should read as such */
    if (this.pos.y < -6) {
      this.health = 0;
      this._die();
      return;
    }

    this.speed = Math.hypot(this.vel.x, this.vel.z);

    /* footsteps, spaced by distance rather than time so they track speed */
    if (this.grounded && this.speed > 0.6) {
      this._stepDist += this.speed * dt;
      if (this._stepDist > 1.95) {
        this._stepDist = 0;
        VFX.footfall(this.pos, this.speed > P.walkSpeed * 1.1);
      }
    }

    /* ── light economy ────────────────────────────────────────────────────── */
    const lit = inLight(this.pos);
    this.light = Math.min(CFG.player.maxLight,
      this.light + (lit ? P.lightRegenLit : P.lightRegen) * dt);
    // standing in firelight also knits the warden back together, slowly
    if (lit && this.health < P.maxHealth) this.health = Math.min(P.maxHealth, this.health + 2.4 * dt);
    G.playerHealth = this.health;

    /* ── state + animation ────────────────────────────────────────────────── */
    if (this._oneShot <= 0) {
      let st;
      if (!this.grounded) st = this.vel.y > 0.5 ? 'jump' : 'fall';
      else if (this.speed > P.walkSpeed * 1.15) st = 'run';
      else if (this.speed > 0.55) st = 'walk';
      else st = 'idle';
      this.state = st;
      this._play(st === 'run' ? 'Running'
        : st === 'walk' ? 'Walking'
          : (st === 'jump' || st === 'fall') ? 'Jump' : 'Idle',
        st === 'idle' ? 0.26 : 0.16);
    }

    /* body: lean into the turn and into acceleration, it costs one euler */
    this.rig.position.copy(this.pos);
    this.rig.rotation.y = this.facing + MODEL_YAW;
    const leanTarget = clamp(this.speed / P.runSpeed, 0, 1) * 0.11;
    this._lean = damp(this._lean || 0, this.grounded ? leanTarget : 0.05, 6, dt);
    if (this.model) this.model.rotation.x = this._lean;

    /* the chest core reads the light meter at a glance */
    const lf = this.light / P.maxLight;
    const pulseK = 0.82 + Math.sin(G.time * 3.1) * 0.08;
    this.core.scale.setScalar((0.34 + lf * 0.5) * pulseK);
    this.core.material.opacity = 0.35 + lf * 0.55;
    this.coreLight.intensity = (0.6 + lf * 2.6) * (this._iFrames > 0 ? 0.4 : 1);
    this.coreLight.color.set(this._iFrames > 0 ? PAL.blight : PAL.aether);

    /* i-frame flicker: unmistakable, and free */
    if (this.model) this.model.visible = this._iFrames > 0 ? (G.frame % 6 < 3) : true;

    if (this.mixer) this.mixer.update(dt);
    this._aim();
    this._updateFox(dt);
    this._camera(dt, sprint || this._dashT > 0);
  },

  /* ── abilities ─────────────────────────────────────────────────────────── */
  _tryJump() {
    if (!(this.grounded || this._coyote > 0) || this._dashT > 0) return;
    this.buf.jump = 0;
    G.jumps++;
    this.vel.y = CFG.player.jumpVel;
    this.grounded = false;
    this._coyote = 0;
    bus.emit('jump');
    bus.emit('fired', 'leap');
    VFX.footfall(this.pos, false);
  },

  _tryDash(dir, moving) {
    if (this.cool.dash > 0.001 || this._dashT > 0) return;
    this.buf.dash = 0;
    G.dashes++;
    this._dashDir.copy(moving ? dir : _pC.set(Math.sin(this.facing), 0, Math.cos(this.facing)));
    this._dashT = CFG.player.dashTime;
    this.cool.dash = 1;
    this._iFrames = Math.max(this._iFrames, CFG.player.dashTime + 0.08);
    this.facing = Math.atan2(this._dashDir.x, this._dashDir.z);
    bus.emit('dash');
    bus.emit('fired', 'dash');
    LOOK.shake(0.35);
    VFX.shockwave(_pD.copy(this.pos).setY(this.pos.y + 0.1), 2.2, PAL.aether, 0.34, true);
  },

  _tryBeam() {
    if (this.cool.beam > 0.001 || this._dashT > 0) return;
    const B = CFG.beam;
    if (this.light < B.cost) {
      if (G.frame % 24 === 0) bus.emit('toast', { text: 'not enough aether', kind: 'warn' });
      return;
    }
    this.light -= B.cost;
    this.buf.fire = 0;
    this.cool.beam = 1;
    G.shotsFired++;
    bus.emit('spend', { gauge: 'lt' });
    bus.emit('shoot');
    bus.emit('fired', 'beam');

    // aim down the reticle, then bend onto a soft-locked target
    this._aimDir(_pA);
    const t = this._aimTarget;
    const origin = _pB.copy(this.pos)
      .setY(this.pos.y + CFG.player.height * 0.62)
      .addScaledVector(_pA, 0.55);
    if (t) {
      _pC.copy(t.pos).setY(t.pos.y + (t.aimY || 1.0)).sub(origin);
      if (_pC.lengthSq() > 1e-4) _pA.lerp(_pC.normalize(), 0.72).normalize();
    }

    const lit = inLight(this.pos);
    VFX.beam(origin, _pA, {
      color: lit ? PAL.aetherHot : PAL.aether,
      damage: B.damage * (lit ? B.litBonus : 1),
      radius: B.radius, speed: B.speed, life: B.life, owner: 'player',
    });
    // turn to face the shot: firing sideways looks broken
    this.facing = dampAngle(this.facing, Math.atan2(_pA.x, _pA.z), 26, 0.12);
    this._once('Punch', 0.30);
    LOOK.shake(0.12);
  },

  _tryPulse() {
    if (this.cool.pulse > 0.001) return;
    const U = CFG.pulse;
    if (this.light < U.cost) {
      bus.emit('toast', { text: 'the pulse needs a full breath of aether', kind: 'warn' });
      this.cool.pulse = 0.22;                     // brief lockout, no spam
      return;
    }
    this.light -= U.cost;
    this.buf.pulse = 0;
    G.pulses++;
    this.cool.pulse = 1;
    bus.emit('spend', { gauge: 'lt' });
    bus.emit('fired', 'pulse');
    bus.emit('pulse', {
      pos: _pA.copy(this.pos).setY(this.pos.y + 0.9).clone(),
      radius: U.radius, damage: U.damage,
      stagger: U.staggerTime, knockback: U.knockback,
    });
    VFX.shockwave(_pB.copy(this.pos).setY(this.pos.y + 0.12), U.radius, PAL.aetherHot, 0.55, true);
    LOOK.ripple(_pC.copy(this.pos).setY(this.pos.y + 1.0), 1.0);
    LOOK.flash(0.28);
    LOOK.shake(0.8);
    for (let i = 0; i < 34; i++) {
      const a = rand(0, TAU);
      VFX.spark(this.pos.x, this.pos.y + 0.4, this.pos.z,
        Math.cos(a) * rand(6, 15), rand(1, 5), Math.sin(a) * rand(6, 15),
        PAL.aetherHot, rand(0.2, 0.42), rand(0.4, 0.8), -7, 2.0);
    }
  },

  /* ── aiming ────────────────────────────────────────────────────────────── */
  /** horizontal camera-forward, i.e. exactly where the reticle points */
  _aimDir(out) {
    this.cam.getWorldDirection(out);
    out.y = 0;
    if (out.lengthSq() < 1e-6) out.set(Math.sin(this.facing), 0, Math.cos(this.facing));
    return out.normalize();
  },

  /** pick a soft-lock target once per frame and tell the HUD about it */
  _aim() {
    this._aimTarget = null;
    if (SYS.ENEMIES && SYS.ENEMIES.nearestInCone) {
      this._aimDir(_pA);
      _pB.copy(this.pos).setY(this.pos.y + CFG.player.height * 0.62);
      this._aimTarget = SYS.ENEMIES.nearestInCone(_pB, _pA, AIM_CONE, AIM_RANGE);
    }
    G.aimHot = !!this._aimTarget;
  },

  /* ── camera ────────────────────────────────────────────────────────────── */
  _placeCamera(snap) {
    const C = CFG.cam;
    const dist = C.distance + (this._distBias || 0);
    const sy = Math.sin(this.yaw), cy = Math.cos(this.yaw);
    const cp = Math.cos(this.pitch), sp = Math.sin(this.pitch);
    this.camLook.copy(this.pos).setY(this.pos.y + C.lookHeight);
    _pA.set(this.camLook.x - sy * dist * cp,
      this.camLook.y + dist * sp,
      this.camLook.z - cy * dist * cp);

    /* Keep the stonework out of the lens.
     *
     * The tempting loop is to walk k from 1 back to 1/6 and take the first sample
     * that is not inside a collider — which tests the one point on the ray where a
     * third-person camera is almost never blocked. In the sanctum that left the rig
     * sitting happily in the clear at full boom with a nine-metre pillar standing
     * between it and the warden, and 40% of the frame was black marble. What matters
     * is line of sight, not where the lens ends up, so march *outward* from the head
     * and stop at the last sample that can still see it. */
    const STEPS = 12, MIN = 3;      // never tighter than a quarter of the boom
    let clear = MIN / STEPS;
    for (let s = MIN; s <= STEPS; s++) {
      _pB.lerpVectors(this.camLook, _pA, s / STEPS);
      if (this._camBlocked(_pB)) break;
      clear = s / STEPS;
    }
    if (clear < 1) _pA.lerpVectors(this.camLook, _pA, clear);
    _pA.y = Math.max(_pA.y, WORLD.groundY(_pA.x, _pA.z) + 0.85);

    if (snap) this.camPos.copy(_pA);
    return _pA;
  },

  /** Is a camera sample buried in stone? Colliders carry a height because the same
   *  list guards the player, where an infinite cylinder is the right model: the
   *  braziers and pedestals are waist-high furniture you look straight over, and
   *  treating them as walls yanked the lens into the warden's back every time he
   *  walked past one. No height means full height — the pillars and the obelisk. */
  _camBlocked(p) {
    const list = WORLD.colliders;
    for (let i = 0; i < list.length; i++) {
      const c = list[i];
      if (c.h !== undefined && p.y > c.h) continue;
      const dx = p.x - c.x, dz = p.z - c.z, r = c.r + 0.5;
      if (dx * dx + dz * dz < r * r) return true;
    }
    return false;
  },

  _camera(dt, fast) {
    const C = CFG.cam;
    // auto-align: with the mouse idle the rig swings behind the run direction,
    // which is what makes the keyboard-only control set actually playable.
    //
    // Two things switch it off, or it fights the player instead of helping. A live
    // aim target: swinging the camera away from the sentinel you are shooting is
    // never what anyone wanted, and since the beam flies down the camera's forward
    // axis it means every shot goes wide. And lateral movement: strafing is how you
    // circle an enemy, and aligning behind a pure sideways step drags your aim a
    // full 90 degrees off. `fwd` is how much of the intended motion is actually
    // forward, so running and running-diagonally still align, strafing does not.
    const fwd = this.moveDir.x * Math.sin(this.yaw) + this.moveDir.z * Math.cos(this.yaw);
    if (this._lookIdle > 0.35 && this.speed > 1.4 && this._dashT <= 0
        && !this._aimTarget && fwd > 0.55) {
      this.yaw = dampAngle(this.yaw, this.facing, C.autoAlign, dt);
    }

    const want = this._placeCamera(false);
    // Duck in fast, drift back out slow. One symmetric rate has to choose which
    // artefact to keep: quick enough to not sink the lens into a pillar for a few
    // frames, and the boom snaps back the instant the pillar clears.
    const inward = want.distanceToSquared(this.camLook) < this.camPos.distanceToSquared(this.camLook);
    dampV(this.camPos, want, inward ? 22 : C.lag, dt);

    _pC.copy(this.camPos);
    const sh = G.screenShake;
    if (sh > 0.001) {
      const a = sh * 0.10;
      _pC.x += rand(-a, a); _pC.y += rand(-a, a); _pC.z += rand(-a, a);
    }
    this.cam.position.copy(_pC);
    _pD.copy(this.camLook);
    if (sh > 0.001) { _pD.x += rand(-sh, sh) * 0.05; _pD.y += rand(-sh, sh) * 0.05; }
    this.cam.lookAt(_pD);

    const wantFov = fast ? C.fovSprint : C.fov;
    if (Math.abs(this.cam.fov - wantFov) > 0.05) {
      this.cam.fov = damp(this.cam.fov, wantFov, 5, dt);
      this.cam.updateProjectionMatrix();
    }
  },

  /* ── the wisp fox ──────────────────────────────────────────────────────── */
  _updateFox(dt) {
    const fx = this.fox;
    if (!fx) return;

    // heel at the warden's FLANK, in profile — a companion parked straight behind
    // her sits dead on the camera axis and is eclipsed by her body every frame
    _pA.set(Math.sin(this.facing), 0, Math.cos(this.facing));
    _pB.copy(this.pos).addScaledVector(_pA, -0.55);
    _pB.x -= _pA.z * 1.7; _pB.z += _pA.x * 1.7;

    _pC.copy(_pB).sub(fx.pos).setY(0);
    const d = _pC.length();
    const target = d > 9 ? 11.5 : d > 2.4 ? 7.6 : d > 1.1 ? 2.6 : 0;
    if (target > 0 && d > 1e-4) {
      _pC.multiplyScalar(1 / d);
      fx.pos.addScaledVector(_pC, Math.min(target * dt, d));
      fx.yaw = dampAngle(fx.yaw, Math.atan2(_pC.x, _pC.z), 9, dt);
    }
    // if it falls badly behind (a dash, a long fall) just let it catch up
    if (d > 22) fx.pos.copy(_pB);

    WORLD.resolve(fx.pos, 0.3);
    fx.pos.y = WORLD.groundY(fx.pos.x, fx.pos.z);
    fx.obj.position.copy(fx.pos);
    fx.obj.position.y += Math.abs(Math.sin(G.time * 6.5)) * (target > 8 ? 0.11 : 0.03);
    fx.obj.rotation.y = fx.yaw;

    this._foxPlay(target > 8 ? 'Run' : target > 0 ? 'Walk' : 'Survey');
    if (fx.mixer) fx.mixer.update(dt);

    fx.light.intensity = 4.2 + Math.sin(G.time * 2.3) * 1.1 + G.braziersLit * 0.7;
    // the spirit brightens as the sun dies — daylight keeps form shading, night
    // keeps the fox from vanishing into the dark phases
    if (fx.mats) {
      const ei = 1.05 + Math.max(0, 2.4 - LOOK.sun.intensity) * 0.55;
      for (const m of fx.mats) m.emissiveIntensity = ei;
    }
    fx.aura.material.opacity = 0.22 + Math.sin(G.time * 2.3 + 1.1) * 0.05;
    fx.aura.scale.setScalar(0.8 + Math.sin(G.time * 1.7) * 0.07);
    fx.emberT -= dt;
    if (fx.emberT <= 0) {
      fx.emberT = rand(0.06, 0.2);
      VFX.spark(fx.pos.x, fx.pos.y + 0.42, fx.pos.z,
        rand(-0.3, 0.3), rand(0.3, 0.9), rand(-0.3, 0.3),
        PAL.aether, rand(0.1, 0.2), rand(0.5, 1.1), -0.6, 1.6);
    }
  },
};
