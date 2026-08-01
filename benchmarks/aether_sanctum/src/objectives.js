/* ═══════════════════════════════════════════════════════════════════════════
   OBJECTIVES — the actual game. Four helms sit on four pedestals at the rim;
   four braziers stand cold on the diagonals. Carry a helm to a brazier, hold F,
   and the sanctum takes one more step toward dawn.

   The loop is a trade, not a fetch quest. A helm still on its pedestal casts a
   small lit zone out at the rim, and light is what makes your beam bite (2.15×
   inside it). So every delivery strips a safe island from the edge of the island
   to build a much brighter one in the middle — and you spend the walk between
   them slowed to 4.6 m/s with both hands full.

   Phases run golden → ember → blue → night as braziers light, so the sanctum
   gets *darker* as you win. First Light is not a stage you reach by lighting
   braziers; it is what breaks when the Harbinger finally goes down.
   ═══════════════════════════════════════════════════════════════════════════ */

const _oA = V3(), _oB = V3();
const _oCol = new THREE.Color();
const otint = (hex, mult) => _oCol.setHex(hex).multiplyScalar(mult);
const cssHex = (hex) => '#' + (hex & 0xffffff).toString(16).padStart(6, '0');

const RELIC_NAMES = ['aether helm', 'ember helm', 'vesper helm', 'verdant helm'];
const PICKUP_HOLD = 0.42;        // seconds of held F to lift a helm
const PICKUP_RANGE = 3.4;
const HOME_LIGHT_R = 5.6;        // lit zone a helm casts while it is still home
const BRAZIER_LIGHT_R = 13.0;    // lit zone a burning brazier casts
const CHARGE_DECAY = 12;         // %/s a part-charged brazier bleeds back

const OBJ = {
  relics: [],
  braziers: [],

  init(game, assets) {
    this.game = game;
    this.input = game.input;
    this.scene = game.scene;
    this.hasRelic = !!(assets && assets.relic);
    this.hasLantern = !!(assets && assets.lantern);
    this._opened = false;
    this._won = false;

    this._buildBraziers(assets);
    this._buildRelics(assets);

    bus.on('boss-down', () => this._win());
  },

  /* ── the four braziers ────────────────────────────────────────────────────── */

  _buildBraziers(assets) {
    for (const src of WORLD.braziers) {
      const b = {
        index: src.index,
        pos: src.pos.clone(),
        bowl: V3(src.pos.x, src.bowlY, src.pos.z),
        charge: 0,
        lit: false,
        color: PAL.gold,
        flames: [],
        flicker: rand(0, TAU),
        decal: this._decalAt(src.pos),
      };

      /* The lantern GLB stands in the bowl — cold and dark until it is fed.
         It is 25 units tall in its own file, so it only works through fitHeight. */
      if (this.hasLantern) {
        const inst = instantiate('lantern');
        if (inst) {
          const holder = new THREE.Group();
          holder.position.copy(b.bowl);
          holder.rotation.y = src.angle + Math.PI * 0.25;
          fitHeight(inst.scene, 1.3);
          holder.add(inst.scene);
          this.scene.add(holder);
          b.lantern = inst.scene;
          b.lanternMats = [];
          eachMaterial(inst.scene, (m) => {
            m.roughness = Math.min(0.75, (m.roughness != null ? m.roughness : 0.6) + 0.1);
            m.metalness = Math.max(0.55, m.metalness != null ? m.metalness : 0.6);
            if (m.emissive) { m.emissive = new THREE.Color(PAL.goldDeep); m.emissiveIntensity = 0; }
            m.envMapIntensity = 1.05;
            b.lanternMats.push(m);
          });
        }
      }

      /* flame: four billboards, two soft and wide, two small and white-hot.
         Sprites billboard on both axes, so a tall one always reads as a column
         of fire no matter where the camera has wandered to. */
      const spec = [
        { c: PAL.goldDeep, w: 2.5, h: 3.4, o: 0.42, s: 1.7 },
        { c: PAL.gold,     w: 1.7, h: 2.6, o: 0.62, s: 2.3 },
        { c: 0xffe6bd,     w: 1.0, h: 1.7, o: 0.78, s: 3.1 },
        { c: 0xfffaf0,     w: 0.5, h: 0.9, o: 0.9,  s: 4.3 },
      ];
      for (let i = 0; i < spec.length; i++) {
        const s = spec[i];
        const sp = new THREE.Sprite(new THREE.SpriteMaterial({
          map: i === 0 ? TEX.glowSoft : TEX.glow,
          color: otint(s.c, 1.35).clone(),
          transparent: true, opacity: 0, blending: THREE.AdditiveBlending,
          depthWrite: false, fog: false,
        }));
        sp.position.set(b.bowl.x, b.bowl.y + s.h * 0.34, b.bowl.z);
        sp.scale.set(s.w, s.h, 1);
        sp.renderOrder = 6;
        this.scene.add(sp);
        b.flames.push({ sp, base: s, phase: rand(0, TAU) });
      }

      /* the shaft: how you find an unlit brazier from across the plaza at night */
      b.shaft = this._shaft(b.bowl.x, b.bowl.y + 9, b.bowl.z, PAL.gold, 5.2, 19);
      b.shaft.material.opacity = 0;

      /* Added dark, never later: three.js recompiles every material when the
         light count changes, and a 4-brazier chain of recompiles right at the
         moment each fire catches would be four visible hitches. */
      b.light = new THREE.PointLight(PAL.gold, 0, 30, 2);
      b.light.position.copy(b.bowl).setY(b.bowl.y + 0.9);
      this.scene.add(b.light);

      this.braziers.push(b);
    }
  },

  /** The glyph ring world.js already laid under this spot, found by position so
   *  it does not matter what order the decals were pushed in. */
  _decalAt(pos) {
    if (!WORLD.decals) return null;
    for (const d of WORLD.decals) {
      if (Math.abs(d.position.x - pos.x) < 0.4 && Math.abs(d.position.z - pos.z) < 0.4) return d;
    }
    return null;
  },

  /** A vertical light column, as one billboard. TEX.glow falls off in every
   *  direction, so stretching it tall gives soft ends for free. */
  _shaft(x, y, z, color, w, h) {
    const sp = new THREE.Sprite(new THREE.SpriteMaterial({
      map: TEX.glow, color: otint(color, 1.15).clone(), transparent: true, opacity: 0.5,
      blending: THREE.AdditiveBlending, depthWrite: false, fog: false,
    }));
    sp.position.set(x, y, z);
    sp.scale.set(w, h, 1);
    sp.renderOrder = 5;
    this.scene.add(sp);
    return sp;
  },

  /* ── the four helms ───────────────────────────────────────────────────────── */

  _buildRelics(assets) {
    for (const ped of WORLD.pedestals) {
      const i = ped.index;
      const color = PAL.relic[i % PAL.relic.length];
      const holder = new THREE.Group();
      holder.position.set(ped.pos.x, ped.topY, ped.pos.z);
      this.scene.add(holder);

      let model = null;
      const inst = this.hasRelic ? instantiate('relic') : null;
      if (inst) {
        model = inst.scene;
        /* DamagedHelmet's origin sits 0.9 below its lowest triangle. fitHeight
           corrects that into the holder, which is why the model gets its own
           group instead of being positioned directly. */
        fitHeight(model, 0.92);
        setShadow(model, true, false);
        eachMaterial(model, (m) => {
          m.envMapIntensity = 1.5;
          if (m.emissive) {
            m.emissive = new THREE.Color(color);
            m.emissiveIntensity = 0.55;
          }
        });
        holder.add(model);
      } else {
        model = new THREE.Mesh(
          new THREE.IcosahedronGeometry(0.46, 1),
          new THREE.MeshStandardMaterial({
            color: PAL.marble, roughness: 0.25, metalness: 0.6,
            emissive: new THREE.Color(color), emissiveIntensity: 0.7,
          }));
        model.position.y = 0.46;
        model.castShadow = true;
        holder.add(model);
      }

      const halo = new THREE.Sprite(new THREE.SpriteMaterial({
        map: TEX.glow, color: otint(color, 1.4).clone(), transparent: true, opacity: 0.75,
        blending: THREE.AdditiveBlending, depthWrite: false, fog: false,
      }));
      halo.scale.setScalar(2.4);
      halo.position.y = 0.5;
      holder.add(halo);

      const ring = new THREE.Mesh(
        new THREE.TorusGeometry(0.72, 0.022, 4, 40),
        new THREE.MeshBasicMaterial({
          color: otint(color, 1.6).clone(), transparent: true, opacity: 0.9,
          blending: THREE.AdditiveBlending, depthWrite: false, fog: false,
        }));
      ring.rotation.x = Math.PI / 2;
      ring.position.y = 0.5;
      holder.add(ring);

      this.relics.push({
        index: i, color, mapColor: cssHex(color),
        name: RELIC_NAMES[i % RELIC_NAMES.length],
        home: V3(ped.pos.x, ped.topY, ped.pos.z),
        pos: holder.position,
        holder, model, halo, ring,
        state: 'home',           // home | carried | fading | spent
        hold: 0, fade: 0,
        shaft: this._shaft(ped.pos.x, ped.topY + 7.5, ped.pos.z, color, 3.4, 16),
        bob: rand(0, TAU),
      });
    }

    /* One light, moved to whichever helm is in hand. Four would have cost four
       times as much for three helms nobody is standing next to. */
    this.carryLight = new THREE.PointLight(PAL.aether, 0, 16, 2);
    this.scene.add(this.carryLight);
  },

  /* ── frame ────────────────────────────────────────────────────────────────── */

  update(dt) {
    const P = SYS.PLAYER;

    if (!this._opened && G.time > 0.4) {
      this._opened = true;
      // phase 0 is already applied; re-announcing it is what puts the opening
      // banner and the sky's name on screen at the same moment
      bus.emit('phase', 0);
      bus.emit('toast', { text: 'four helms at the rim · four braziers to feed', kind: 'good' });
    }

    G.prompt = null;
    this._lit(dt);
    this._helms(dt, P);
    if (P && !G.gameOver) this._interact(dt, P);
    this._checkWin();
  },

  /** Burning braziers: light, flame, embers, and the zones the beam cares about. */
  _lit(dt) {
    for (const b of this.braziers) {
      const heat = b.lit ? 1 : clamp01(b.charge / 100) * 0.55;

      if (b.lit || b.charge > 0) {
        G.litZones.push({
          pos: b.pos,
          radius: (b.lit ? BRAZIER_LIGHT_R : 0) + clamp01(b.charge / 100) * 2.5,
        });
      }

      const flick = 0.86 + Math.sin(G.time * 9.3 + b.flicker) * 0.09
                         + Math.sin(G.time * 21.7 + b.flicker * 2.1) * 0.05;
      for (const f of b.flames) {
        const s = f.base;
        const k = heat * flick;
        f.sp.material.opacity = s.o * heat;
        f.sp.scale.set(s.w * k * (1 + Math.sin(G.time * s.s + f.phase) * 0.09),
                       s.h * k * (1 + Math.sin(G.time * s.s * 1.3 + f.phase) * 0.14), 1);
        f.sp.position.y = b.bowl.y + s.h * 0.34 * k + Math.sin(G.time * s.s * 0.7 + f.phase) * 0.05;
      }

      b.light.intensity = heat * (78 + Math.sin(G.time * 11 + b.flicker) * 11);
      b.light.color.copy(otint(b.color, 1));
      b.shaft.material.opacity = heat * 0.30 * (0.9 + Math.sin(G.time * 1.7 + b.flicker) * 0.1);
      b.shaft.material.color.copy(otint(b.color, 1.15));
      if (b.decal) b.decal.userData.heat = heat;

      if (b.lantern && b.lanternMats) {
        for (const m of b.lanternMats) if (m.emissiveIntensity != null) m.emissiveIntensity = heat * 3.4;
      }

      if (b.lit && G.frame % 3 === 0) VFX.ember(b.bowl, 1, b.color);
    }
  },

  /** Helms: idle spin on the pedestal, overhead bob in the hand, dissolve in the fire. */
  _helms(dt, P) {
    for (const r of this.relics) {
      if (r.state === 'spent') continue;
      r.bob += dt;

      if (r.state === 'home') {
        G.litZones.push({ pos: r.home, radius: HOME_LIGHT_R });
        r.holder.position.y = r.home.y + Math.sin(r.bob * 1.1) * 0.07;
        r.holder.rotation.y += dt * 0.55;
        const g = 0.62 + Math.sin(r.bob * 2.2) * 0.14;
        r.halo.material.opacity = g;
        r.halo.scale.setScalar(2.4 + Math.sin(r.bob * 1.7) * 0.22);
        r.shaft.material.opacity = 0.26 + Math.sin(r.bob * 0.9) * 0.05;
        r.ring.rotation.z += dt * 0.9;
        if (G.frame % 10 === 0) {
          VFX.spark(r.home.x + rand(-0.5, 0.5), r.home.y + rand(0, 0.7), r.home.z + rand(-0.5, 0.5),
            rand(-0.2, 0.2), rand(0.5, 1.4), rand(-0.2, 0.2), r.color, rand(0.06, 0.14), rand(0.5, 1.1), -0.6, 1.6);
        }
      } else if (r.state === 'carried') {
        r.holder.position.set(0, Math.sin(r.bob * 2.6) * 0.06, 0);
        r.holder.rotation.y += dt * 1.5;
        r.halo.material.opacity = 0.85 + Math.sin(r.bob * 5) * 0.1;
        r.halo.scale.setScalar(2.7);
        r.shaft.material.opacity = 0;
        r.ring.rotation.z += dt * 2.2;
        if (P && P.pos) {
          this.carryLight.position.set(P.pos.x, P.pos.y + CFG.player.height * 1.15, P.pos.z);
          this.carryLight.color.copy(otint(r.color, 1));
          this.carryLight.intensity = 34 + Math.sin(G.time * 6) * 5;
        }
        if (G.frame % 4 === 0 && P && P.pos) {
          VFX.spark(P.pos.x + rand(-0.3, 0.3), P.pos.y + CFG.player.height * 1.1, P.pos.z + rand(-0.3, 0.3),
            rand(-0.5, 0.5), rand(-1.4, -0.4), rand(-0.5, 0.5), r.color, rand(0.06, 0.15), rand(0.4, 0.9), -1.2, 2.4);
        }
      } else if (r.state === 'fading') {
        r.fade += dt / 0.55;
        const k = clamp01(r.fade);
        r.holder.scale.setScalar(Math.max(0.001, 1 - easeInCubic(k)));
        r.holder.rotation.y += dt * (5 + k * 16);
        r.halo.material.opacity = (1 - k) * 1.2;
        r.halo.scale.setScalar(2.7 + k * 5);
        if (k >= 1) {
          r.state = 'spent';
          r.holder.visible = false;
          r.shaft.visible = false;
        }
      }
    }

    if (!(P && P.carrying)) this.carryLight.intensity = 0;
  },

  /* ── the one verb ─────────────────────────────────────────────────────────── */

  /** Hold F. What that means depends entirely on where you are standing, and
   *  the prompt is rewritten from scratch every frame so it can never go stale. */
  _interact(dt, P) {
    const held = this.input && this.input.isDown ? this.input.isDown('KeyF') : false;
    const carried = P.carrying;

    if (carried) {
      const b = this._nearestBrazier(P.pos, CFG.brazier.igniteRadius + 1.2);
      if (b && !b.lit) {
        if (held) {
          b.charge = Math.min(100, b.charge + CFG.brazier.chargeRate * dt);
          // the helm pours into the bowl while you hold — visible from anywhere
          VFX.tether(
            _oA.set(P.pos.x, P.pos.y + CFG.player.height * 1.05, P.pos.z),
            _oB.copy(b.bowl), carried.color, 0.55 + Math.sin(G.time * 14) * 0.2);
          if (G.frame % 2 === 0) {
            VFX.spark(b.bowl.x + rand(-0.7, 0.7), b.bowl.y + rand(0, 0.5), b.bowl.z + rand(-0.7, 0.7),
              rand(-0.6, 0.6), rand(1.4, 3.4), rand(-0.6, 0.6), carried.color,
              rand(0.08, 0.2), rand(0.3, 0.8), -1.4, 2);
          }
          if (b.charge >= 100) this._ignite(b, carried);
        }
        G.prompt = {
          key: 'F',
          text: b.charge > 0.5 ? `feeding the brazier · ${b.charge.toFixed(0)}%` : 'hold to kindle the brazier',
          frac: b.charge / 100,
        };
      } else if (b && b.lit) {
        G.prompt = { key: '·', text: 'this one already burns', frac: 0 };
      } else {
        const next = this._nearestUnlit(P.pos);
        if (next) G.prompt = { key: '·', text: `carry it to the dark brazier · ${dist2D(P.pos, next.pos).toFixed(0)}m`, frac: 0 };
      }
      if (!held) this._bleed(dt);
      return;
    }

    this._bleed(dt);

    const r = this._nearestHome(P.pos, PICKUP_RANGE);
    if (r) {
      if (held) {
        r.hold += dt;
        if (r.hold >= PICKUP_HOLD) this._take(r, P);
      } else {
        r.hold = Math.max(0, r.hold - dt * 2.4);
      }
      G.prompt = { key: 'F', text: `lift the ${r.name}`, frac: clamp01(r.hold / PICKUP_HOLD) };
      return;
    }

    const lit = this._nearestBrazier(P.pos, BRAZIER_LIGHT_R * 0.45);
    if (lit && lit.lit) {
      G.prompt = { key: '·', text: 'the fire mends you, and sharpens the beam', frac: 0 };
    }
  },

  /** Part-charged braziers bleed back, so a brazier is a commitment, not a tap. */
  _bleed(dt) {
    for (const b of this.braziers) {
      if (!b.lit && b.charge > 0) b.charge = Math.max(0, b.charge - CHARGE_DECAY * dt);
    }
  },

  _take(r, P) {
    r.state = 'carried';
    r.hold = 0;
    P.carrying = r;
    P.holdAnchor.add(r.holder);
    r.holder.position.set(0, 0, 0);
    r.holder.rotation.set(0, 0, 0);
    r.shaft.material.opacity = 0;
    bus.emit('pickup', { index: r.index, name: r.name });
    LOOK.flash(0.2);
    VFX.shockwave(_oA.copy(r.home).setY(r.home.y - 0.1), 3.4, r.color, 0.5);
    for (let i = 0; i < 26; i++) {
      const a = rand(0, TAU);
      VFX.spark(r.home.x, r.home.y + 0.4, r.home.z,
        Math.cos(a) * rand(2, 6), rand(2, 6), Math.sin(a) * rand(2, 6),
        r.color, rand(0.1, 0.26), rand(0.4, 0.9), -6, 2.2);
    }
  },

  _ignite(b, r) {
    b.lit = true;
    b.charge = 100;
    b.color = r.color;

    const P = SYS.PLAYER;
    if (P) P.carrying = null;
    // hand the helm back to the world so it can dissolve in place, in the bowl
    this.scene.add(r.holder);
    r.holder.position.copy(b.bowl).setY(b.bowl.y + 0.55);
    r.state = 'fading';
    r.fade = 0;

    G.relicsDelivered++;
    G.braziersLit++;
    const next = Math.min(G.braziersLit, PHASES.length - 2);   // dawn is earned, not lit
    G.phase = next;

    bus.emit('deliver', { index: b.index });
    bus.emit('ignite', { index: b.index });
    bus.emit('phase', next);

    VFX.ignite(b.bowl, b.color);
    VFX.shockwave(_oA.copy(b.pos).setY(0.12), 16, b.color, 0.9);
    VFX.shockwave(_oB.copy(b.bowl), 9, PAL.gold, 0.7, true);
    LOOK.flash(0.6);
    LOOK.shake(1.1);
    LOOK.ripple(b.bowl, 1.4);
    for (let i = 0; i < 70; i++) {
      const a = rand(0, TAU), up = rand(4, 15);
      VFX.spark(b.bowl.x, b.bowl.y, b.bowl.z,
        Math.cos(a) * rand(1, 8), up, Math.sin(a) * rand(1, 8),
        i % 4 ? PAL.gold : b.color, rand(0.12, 0.34), rand(0.7, 1.6), -6, 1.4);
    }

    if (G.braziersLit >= 4) {
      bus.emit('toast', { text: 'all four burn — something answers', kind: 'warn' });
    } else {
      bus.emit('toast', { text: `${4 - G.braziersLit} braziers still cold`, kind: null });
    }
  },

  _win() {
    if (this._won) return;
    this._won = true;
    G.gameWon = true;
    G.gameOver = true;
    G.phase = PHASES.length - 1;
    bus.emit('phase', G.phase);
    bus.emit('gameover', true);
    LOOK.flash(1.0);
    for (const b of this.braziers) { b.lit = true; b.charge = 100; }
  },

  _checkWin() {
    // a mercy: if the boss never came but everything else is done, still finish
    if (this._won || G.gameOver) return;
    if (G.braziersLit >= 4 && SYS.ENEMIES && SYS.ENEMIES.bossSpawned
        && !SYS.ENEMIES.boss && G.bossActive) this._win();
  },

  /* ── lookups ──────────────────────────────────────────────────────────────── */

  _nearestHome(pos, range) {
    let best = null, bd = range;
    for (const r of this.relics) {
      if (r.state !== 'home') continue;
      const d = dist2D(pos, r.home);
      if (d < bd) { bd = d; best = r; }
    }
    return best;
  },

  _nearestBrazier(pos, range) {
    let best = null, bd = range;
    for (const b of this.braziers) {
      const d = dist2D(pos, b.pos);
      if (d < bd) { bd = d; best = b; }
    }
    return best;
  },

  _nearestUnlit(pos) {
    let best = null, bd = Infinity;
    for (const b of this.braziers) {
      if (b.lit) continue;
      const d = dist2D(pos, b.pos);
      if (d < bd) { bd = d; best = b; }
    }
    return best;
  },

  /* ── what other systems ask ───────────────────────────────────────────────── */

  availableCount() {
    let n = 0;
    for (const r of this.relics) if (r.state === 'home') n++;
    return n;
  },

  /** Flat 0..1 per brazier. Goes straight into __arena_state.brazier_charge, and
   *  both the pips and the minimap read >= 0.999 as burning. */
  chargeSnapshot() {
    const out = [];
    for (const b of this.braziers) out.push(b.lit ? 1 : +(b.charge / 100).toFixed(3));
    return out;
  },

  mapBlips(out) {
    for (const r of this.relics) {
      if (r.state !== 'home') continue;
      out.push({ x: r.home.x, z: r.home.z, c: r.mapColor, r: 4.2, glow: true });
      out.push({ x: r.home.x, z: r.home.z, c: r.mapColor, r: 8.5, ring: true, w: 1.1, a: 0.45 });
    }
  },
};
