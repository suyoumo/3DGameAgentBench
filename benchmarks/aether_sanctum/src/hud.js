/* ═══════════════════════════════════════════════════════════════════════════
   HUD — the DOM layer, the minimap, and every full-screen overlay.

   style.css is the contract; this file builds exactly the tree it styles and
   nothing else. Two things it reads that no other chunk owns:

     G.prompt   {key, text, frac} | null   — set every frame by whoever is
                                             offering an interaction
     G.aimHot   boolean                    — set by the player when the reticle
                                             is over something killable

   Both are written fresh each frame by their owner and simply read here, which
   keeps the HUD out of the update-order argument entirely.
   ═══════════════════════════════════════════════════════════════════════════ */

/* canvas can't read CSS custom properties, so the minimap keeps its own copy */
const MAPC = {
  bg: '#0b1622', grid: 'rgba(143,233,255,0.16)', ring: 'rgba(143,233,255,0.42)',
  stone: 'rgba(232,238,242,0.42)', gold: '#ffc879', goldDim: 'rgba(255,200,121,0.52)',
  aether: '#8fe9ff', blight: '#ff2f5f', paper: '#e8eef2',
};

const ABILITIES = [
  { id: 'beam',  key: 'LMB / J', glyph: '◆', nm: 'beam',  cost: 'beam'  },
  { id: 'pulse', key: 'RMB / K', glyph: '◎', nm: 'pulse', cost: 'pulse' },
  { id: 'dash',  key: 'SHIFT',   glyph: '»', nm: 'dash',  cost: null    },
  { id: 'leap',  key: 'SPACE',   glyph: '▲', nm: 'leap',  cost: null    },
];

const KEYCARD = [
  ['W A S D', 'move'],
  ['MOUSE / Q E', 'look'],
  ['LMB / J', 'aether beam'],
  ['RMB / K', 'light pulse'],
  ['SHIFT', 'dash · hold to run'],
  ['SPACE', 'leap'],
  ['F', 'hold — take / offer relic'],
  ['P', 'pause'],
];

/** tiny builder: tag('div', {id, className, html}, ...children) */
function tag(name, attrs, ...kids) {
  const el = document.createElement(name);
  if (attrs) {
    for (const k in attrs) {
      if (k === 'html') el.innerHTML = attrs[k];
      else if (k === 'text') el.textContent = attrs[k];
      else if (k === 'className') el.className = attrs[k];
      else el.setAttribute(k, attrs[k]);
    }
  }
  for (const kid of kids) if (kid) el.appendChild(kid);
  return el;
}

const UI = {
  el: {},
  _toasts: [],
  _lastToast: { text: '', t: -9 },
  _flash: 0,
  _dmg: 0,
  _hot: { relics: -9, braziers: -9, kills: -9, score: -9 },
  _shown: { relics: -1, braziers: -1, kills: -1, score: -1 },
  _mapEvery: 0,
  _controlsHidden: false,
  _ended: false,
  _pauseHeld: false,

  /* ── construction ──────────────────────────────────────────────────────── */
  build(game) {
    this.game = game;
    const E = this.el;

    document.body.appendChild(tag('div', { id: 'veil' }));

    /* vitals ─ top left */
    const gauge = (id, label) => tag('div', { id, className: 'gauge' },
      tag('div', { className: 'lbl', html: `<span>${label}</span><em>100</em>` }),
      tag('div', { className: 'track' },
        tag('div', { className: 'ghost' }),
        tag('div', { className: 'fill' })));

    const vitals = tag('div', { id: 'vitals', className: 'plate' },
      tag('div', { className: 'who', html: 'warden <b>VII</b> · aether sanctum' }),
      gauge('hp', 'vitality'),
      gauge('lt', 'aether'));

    /* objective ─ top centre */
    const pips = tag('div', { id: 'pips' });
    for (let i = 0; i < 4; i++) pips.appendChild(tag('i'));
    const objective = tag('div', { id: 'objective', className: 'plate' },
      tag('div', { id: 'phase-name', text: PHASES[0].name }),
      tag('div', { id: 'objective-text', text: 'recover a relic from the outer pedestals' }),
      tag('div', { id: 'objective-sub', text: 'four braziers · four relics · one dawn' }),
      pips);

    /* boss bar */
    const boss = tag('div', { id: 'boss', className: 'plate' },
      tag('div', { className: 'name', html: '<span>harbinger of the long dark</span><span>100%</span>' }),
      tag('div', { className: 'track' }, tag('div', { className: 'fill' })));

    /* tally ─ top right */
    const row = (id, label) => tag('div', { className: 'row', id },
      tag('span', { text: label }), tag('b', { text: '0' }));
    const tally = tag('div', { id: 'tally', className: 'plate' },
      row('t-relics', 'relics'), row('t-braziers', 'braziers'),
      row('t-kills', 'felled'), row('t-score', 'score'));

    /* abilities ─ bottom centre */
    const abilities = tag('div', { id: 'abilities' });
    for (const a of ABILITIES) {
      abilities.appendChild(tag('div', { className: 'ability plate ready', id: 'ab-' + a.id },
        tag('span', { className: 'key', text: a.key }),
        tag('span', { className: 'glyph', text: a.glyph }),
        tag('span', { className: 'nm', text: a.nm }),
        tag('span', { className: 'cd' })));
    }

    /* minimap frame — the engine's canvas gets adopted into it below */
    const mapFrame = tag('div', { id: 'map-frame', className: 'plate' },
      tag('div', { className: 'cap', text: 'sanctum' }));

    /* reticle */
    const reticle = tag('div', { id: 'reticle' });
    for (let i = 0; i < 4; i++) reticle.appendChild(tag('i'));
    reticle.appendChild(tag('i', { className: 'dot' }));

    /* interaction prompt */
    const prompt = tag('div', { id: 'prompt', className: 'plate' },
      tag('kbd', { text: 'F' }), tag('span', { text: 'take relic' }),
      tag('span', { className: 'bar' }));

    const banner = tag('div', { id: 'banner' },
      tag('div', { className: 't' }), tag('div', { className: 's' }));

    const toasts = tag('div', { id: 'toasts' });

    const hud = tag('div', { id: 'hud' },
      vitals, objective, boss, tally, abilities, mapFrame, reticle, prompt, banner, toasts);
    document.body.appendChild(hud);

    /* full-screen overlays live outside #hud so its fade-in can't dim them */
    document.body.appendChild(tag('div', { id: 'dmg' }));
    document.body.appendChild(tag('div', { id: 'lowhp' }));
    document.body.appendChild(tag('div', { id: 'flash' }));

    /* controls card */
    const dl = tag('dl');
    for (const [k, v] of KEYCARD) { dl.appendChild(tag('dt', { text: k })); dl.appendChild(tag('dd', { text: v })); }
    const controls = tag('div', { id: 'controls', className: 'plate' },
      tag('h4', { text: 'the rite' }), dl,
      tag('div', { className: 'hint', text: 'Light every brazier to turn the night. Stand in firelight — the aether cuts deeper there.' }));
    document.body.appendChild(controls);

    /* end card */
    const stat = (id, label) => tag('div', { className: 'stat', id },
      tag('b', { text: '0' }), tag('span', { text: label }));
    const again = tag('div', { className: 'again', text: 'begin again' });
    again.addEventListener('click', () => location.reload());
    const end = tag('div', { id: 'end' },
      tag('div', { className: 'verdict', text: 'dawn' }),
      tag('div', { className: 'line', text: '' }),
      tag('div', { className: 'stats' },
        stat('s-relics', 'relics'), stat('s-kills', 'felled'),
        stat('s-time', 'endured'), stat('s-score', 'score')),
      again);
    document.body.appendChild(end);

    /* cache */
    E.hud = hud;
    E.hp = { root: document.getElementById('hp') };
    E.lt = { root: document.getElementById('lt') };
    for (const g of ['hp', 'lt']) {
      const r = E[g].root;
      E[g].num = r.querySelector('em');
      E[g].track = r.querySelector('.track');
      E[g].fill = r.querySelector('.fill');
      E[g].ghost = r.querySelector('.ghost');
      E[g].ghostV = 1;
      E[g].hold = 0;
      E[g].prev = 1;
      // The stylesheet gives the ghost a delayed transition, which only works if
      // the value is written on discrete events. We write it every frame, and a
      // transition re-started every frame never escapes its own delay — so the
      // trailing drain is driven here instead.
      E[g].ghost.style.transition = 'none';
    }
    E.phaseName = document.getElementById('phase-name');
    E.objText = document.getElementById('objective-text');
    E.objSub = document.getElementById('objective-sub');
    E.pips = Array.from(pips.children);
    E.boss = boss;
    E.bossPct = boss.querySelectorAll('.name span')[1];
    E.bossFill = boss.querySelector('.fill');
    E.tally = {};
    for (const k of ['relics', 'braziers', 'kills', 'score']) {
      const r = document.getElementById('t-' + k);
      E.tally[k] = { row: r, b: r.querySelector('b') };
    }
    E.ab = {};
    for (const a of ABILITIES) {
      const r = document.getElementById('ab-' + a.id);
      E.ab[a.id] = { root: r, cd: r.querySelector('.cd') };
    }
    E.mapFrame = mapFrame;
    E.reticle = reticle;
    E.prompt = prompt;
    E.promptKey = prompt.querySelector('kbd');
    E.promptText = prompt.querySelector('span');
    E.promptBar = prompt.querySelector('.bar');
    E.banner = banner;
    E.bannerT = banner.querySelector('.t');
    E.bannerS = banner.querySelector('.s');
    E.toasts = toasts;
    E.dmg = document.getElementById('dmg');
    E.lowhp = document.getElementById('lowhp');
    E.flashEl = document.getElementById('flash');
    E.controls = controls;
    E.end = end;
    E.endVerdict = end.querySelector('.verdict');
    E.endLine = end.querySelector('.line');
    E.endStat = {};
    for (const k of ['relics', 'kills', 'time', 'score']) {
      E.endStat[k] = document.getElementById('s-' + k).querySelector('b');
    }

    MAP.adopt(game, mapFrame);
    this._wire();
    setTimeout(() => hud.classList.add('live'), 60);
    return this;
  },

  /* ── bus wiring: any chunk can talk to the HUD without importing it ─────── */
  _wire() {
    bus.on('toast',  (e) => this.toast(e && e.text, e && e.kind));
    bus.on('banner', (e) => this.banner(e && e.t, e && e.s));
    bus.on('hurt',   (e) => {
      const a = (e && e.amount) || 8;
      this._dmg = Math.max(this._dmg, clamp01(0.28 + a / 40));
      G.screenShake = Math.max(G.screenShake, 0.5 + a * 0.02);
    });
    bus.on('spend',  (e) => this._nudge((e && e.gauge) || 'lt'));
    bus.on('fired',  (id) => {
      const a = this.el.ab[id];
      if (!a) return;
      a.root.classList.remove('fired');
      void a.root.offsetWidth;         // restart the pop animation
      a.root.classList.add('fired');
    });
    bus.on('pickup',  () => this.toast('relic in hand — find a dark brazier', 'good'));
    bus.on('deliver', () => this.toast('relic offered', 'good'));
    bus.on('ignite',  (e) => {
      this._flash = 0.55;
      this.toast('a brazier takes the light', 'good');
      if (e && typeof e.index === 'number') { /* pip state is polled, nothing to do */ }
    });
    bus.on('phase',  (i) => {
      const p = PHASES[clamp(i, 0, PHASES.length - 1)];
      this.banner(p.name, p.cn);
      this._flash = 0.35;
    });
    bus.on('wave',   (n) => this.toast(`sentinels rising · wave ${n}`, 'warn'));
    bus.on('boss',   () => this.banner('the long dark', 'harbinger'));
    bus.on('gameover', (won) => this.end(won));
  },

  /* ── public verbs ──────────────────────────────────────────────────────── */
  toast(text, kind) {
    if (!text) return;
    if (text === this._lastToast.text && G.time - this._lastToast.t < 0.6) return;
    this._lastToast = { text, t: G.time };
    const el = tag('div', { className: 'toast' + (kind ? ' ' + kind : ''), text });
    this.el.toasts.appendChild(el);
    this._toasts.push({ el, born: G.time });
    while (this._toasts.length > 4) this._retire(this._toasts[0]);
  },

  _retire(entry) {
    const i = this._toasts.indexOf(entry);
    if (i >= 0) this._toasts.splice(i, 1);
    entry.el.classList.add('out');
    setTimeout(() => { if (entry.el.parentNode) entry.el.remove(); }, 520);
  },

  banner(t, s) {
    const E = this.el;
    E.bannerT.textContent = t || '';
    E.bannerS.textContent = s || '';
    E.banner.classList.remove('show');
    void E.banner.offsetWidth;
    E.banner.classList.add('show');
  },

  _nudge(which) {
    const g = this.el[which];
    if (!g) return;
    g.track.classList.remove('spent');
    void g.track.offsetWidth;
    g.track.classList.add('spent');
  },

  end(won) {
    if (this._ended) return;
    this._ended = true;
    const E = this.el;
    E.endVerdict.textContent = won ? 'first light' : 'the dark keeps it';
    E.endLine.textContent = won
      ? 'Four relics, four flames. The sun clears the cloud sea and the sanctum is quiet again.'
      : 'The warden falls. The braziers gutter, and the long dark closes over the plaza.';
    E.endStat.relics.textContent = String(G.relicsDelivered);
    E.endStat.kills.textContent = String(G.kills);
    E.endStat.time.textContent = fmtClock(G.time);
    E.endStat.score.textContent = String(
      G.kills * 100 + G.relicsDelivered * 750 + G.braziersLit * 1200 + (won ? 5000 : 0));
    E.end.classList.add(won ? 'win' : 'lose');
    E.end.classList.add('live');
    E.controls.classList.add('gone');
    this._flash = won ? 0.8 : 0.4;
  },

  /* ── frame ─────────────────────────────────────────────────────────────── */
  update(dt) {
    const E = this.el;
    if (!E.hud) return;
    const p = SYS.PLAYER;

    /* pause is handled here because the HUD is the only system that still runs
       with dt == 0 — anywhere else the toggle could never be undone. */
    const input = this.game && this.game.input;
    if (input && input.isJustPressed('KeyP') && !G.gameOver) {
      G.paused = !G.paused;
      this.toast(G.paused ? 'paused' : 'resumed', G.paused ? 'warn' : null);
      if (G.paused) this.banner('paused', 'press P');
    }

    /* gauges */
    const hpF = p ? clamp01(p.health / CFG.player.maxHealth) : 1;
    const ltF = p ? clamp01(p.light / CFG.player.maxLight) : 1;
    this._gauge(E.hp, hpF, Math.round(hpF * CFG.player.maxHealth), dt);
    this._gauge(E.lt, ltF, Math.round(ltF * CFG.player.maxLight), dt);
    E.hp.root.classList.toggle('low', hpF < 0.3);

    /* objective + pips */
    const ph = PHASES[G.phase];
    if (E.phaseName.textContent !== ph.name) E.phaseName.textContent = ph.name;
    const obj = this._objective(p);
    if (E.objText.textContent !== obj[0]) E.objText.textContent = obj[0];
    if (E.objSub.textContent !== obj[1]) E.objSub.textContent = obj[1];
    G.objectiveText = obj[0];   // published as hud_objective — the banner names the goal
    const charge = (SYS.OBJ && SYS.OBJ.chargeSnapshot) ? SYS.OBJ.chargeSnapshot() : [];
    for (let i = 0; i < E.pips.length; i++) {
      const c = charge[i] || 0;
      E.pips[i].classList.toggle('lit', c >= 0.999);
      E.pips[i].classList.toggle('active', c > 0.02 && c < 0.999);
    }

    /* boss */
    E.boss.classList.toggle('live', !!G.bossActive);
    if (G.bossActive) {
      const f = clamp01(G.bossHealth / CFG.boss.health);
      E.bossFill.style.transform = `scaleX(${f.toFixed(3)})`;
      const pct = Math.ceil(f * 100) + '%';
      if (E.bossPct.textContent !== pct) E.bossPct.textContent = pct;
    }

    /* tally */
    const score = G.kills * 100 + G.relicsDelivered * 750 + G.braziersLit * 1200 + (G.gameWon ? 5000 : 0);
    this._row('relics', `${G.relicsDelivered}/${G.relicsTotal}`);
    this._row('braziers', `${G.braziersLit}/4`);
    this._row('kills', String(G.kills));
    this._row('score', String(score));

    /* abilities */
    for (const a of ABILITIES) {
      const slot = E.ab[a.id];
      const cool = (p && p.cool && typeof p.cool[a.id] === 'number') ? clamp01(p.cool[a.id]) : 0;
      slot.cd.style.clipPath = `inset(${((1 - cool) * 100).toFixed(1)}% 0 0 0)`;
      const cost = a.cost ? (CFG[a.cost] ? CFG[a.cost].cost : 0) : 0;
      const starved = !!(p && cost && p.light < cost);
      slot.root.classList.toggle('starved', starved);
      slot.root.classList.toggle('ready', !starved && cool <= 0.02);
    }

    /* prompt */
    const pr = G.prompt;
    E.prompt.classList.toggle('live', !!pr);
    if (pr) {
      if (E.promptKey.textContent !== (pr.key || 'F')) E.promptKey.textContent = pr.key || 'F';
      if (E.promptText.textContent !== pr.text) E.promptText.textContent = pr.text;
      E.promptBar.style.width = (clamp01(pr.frac || 0) * 100).toFixed(1) + '%';
    }

    /* reticle */
    E.reticle.classList.toggle('hot', !!G.aimHot);

    /* screen overlays */
    if (this._dmg > 0) {
      E.dmg.style.opacity = this._dmg.toFixed(2);
      this._dmg = 0;
      clearTimeout(this._dmgT);
      this._dmgT = setTimeout(() => { E.dmg.style.opacity = '0'; }, 70);
    }
    E.lowhp.style.opacity = hpF < 0.3 ? ((1 - hpF / 0.3) * 0.5).toFixed(2) : '0';
    if (this._flash > 0.001) {
      this._flash = Math.max(0, this._flash - dt * 3.4);
      E.flashEl.style.opacity = (this._flash * 0.75).toFixed(3);
    } else if (E.flashEl.style.opacity !== '0') {
      E.flashEl.style.opacity = '0';
    }

    /* the controls card earns its keep for a while, then gets out of the way */
    if (!this._controlsHidden && (G.time > 17 || G.kills > 0 || G.relicsDelivered > 0)) {
      this._controlsHidden = true;
      E.controls.classList.add('gone');
    }

    /* toasts age out */
    for (let i = this._toasts.length - 1; i >= 0; i--) {
      if (G.time - this._toasts[i].born > 3.6) this._retire(this._toasts[i]);
    }

    /* minimap: every other frame is plenty and halves its 2D cost */
    if ((this._mapEvery++ & 1) === 0) MAP.draw(p);
  },

  _gauge(g, frac, num, dt) {
    g.fill.style.transform = `scaleX(${frac.toFixed(4)})`;
    // ghost: rides up with the fill, but dwells a beat then drains after a loss.
    // The 0.004/frame threshold is what separates "took a hit" from "slow drain" —
    // regeneration never trips it, a beam's light cost always does.
    if (frac >= g.ghostV) {
      g.ghostV = frac;
      g.hold = 0;
    } else {
      if (g.prev - frac > 0.004) g.hold = 0.26;
      if (g.hold > 0) g.hold -= dt;
      else g.ghostV = Math.max(frac, g.ghostV - dt * 0.85);
    }
    g.prev = frac;
    g.ghost.style.transform = `scaleX(${g.ghostV.toFixed(4)})`;
    const s = String(num);
    if (g.num.textContent !== s) g.num.textContent = s;
  },

  _row(key, text) {
    const r = this.el.tally[key];
    if (r.b.textContent === text) {
      if (G.time - this._hot[key] > 1.4) r.row.classList.remove('hot');
      return;
    }
    r.b.textContent = text;
    if (this._shown[key] !== -1) { this._hot[key] = G.time; r.row.classList.add('hot'); }
    this._shown[key] = 0;
  },

  _objective(p) {
    if (G.gameOver) {
      return G.gameWon
        ? ['the sanctum holds the light', 'first light · the rite is complete']
        : ['the warden has fallen', 'press begin again'];
    }
    if (G.bossActive) {
      return ['break the harbinger of the long dark',
        'the last brazier will not take light while it stands'];
    }
    if (p && p.carrying) {
      return ['carry the relic to a dark brazier',
        'hold F at the bowl · the inner ring of four'];
    }
    const avail = (SYS.OBJ && SYS.OBJ.availableCount) ? SYS.OBJ.availableCount() : 0;
    if (avail > 0) {
      return ['recover a relic from the outer pedestals',
        `${avail} relic${avail > 1 ? 's' : ''} still on the rim · hold F to draw`];
    }
    return ['hold the plaza', 'the sanctum is gathering its next relic'];
  },
};

/** mm:ss for the end card */
function fmtClock(t) {
  const s = Math.max(0, Math.floor(t));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

/* ═══════════════════════════════════════════════════════════════════════════
   MINIMAP — the engine ships a Minimap that appends a bare canvas to <body>
   and is never ticked by its own loop, so out of the box it is a black square
   in the corner. We keep the object (anything reaching for game.minimap still
   finds it), adopt its canvas into #map-frame, and draw the sanctum ourselves.

   North-up and centred on the obelisk rather than the player: the whole arena
   is only ~52 units across, so a fixed plan view keeps all four braziers and
   all four pedestals legible at once — which is exactly what the objective
   loop asks the player to reason about.
   ═══════════════════════════════════════════════════════════════════════════ */
const MAP = {
  S: 300,
  pad: 9,
  adopt(game, frame) {
    const mm = game.minimap;
    if (!mm || !mm.canvas) return;
    const c = mm.canvas;
    c.style.cssText = '';                 // the stylesheet owns it from here
    c.width = c.height = this.S;
    frame.appendChild(c);
    this.ctx = c.getContext('2d');
    // fit the playable disc plus the pedestal rim, with a little air
    this.mapR = Math.max(
      (typeof WORLD !== 'undefined' && WORLD.boundR) ? WORLD.boundR : 44,
      (typeof W !== 'undefined' ? W.pedestalRing : 41)) + 6;
    this.k = (this.S / 2 - this.pad) / this.mapR;
    mm.update = (center) => this.draw(center);
    this._blips = [];
  },

  _x(v) { return this.S / 2 + v * this.k; },

  ring(r, style, width, dash) {
    const ctx = this.ctx;
    ctx.beginPath();
    ctx.setLineDash(dash || []);
    ctx.strokeStyle = style; ctx.lineWidth = width || 1;
    ctx.arc(this.S / 2, this.S / 2, r * this.k, 0, TAU);
    ctx.stroke();
    ctx.setLineDash([]);
  },

  draw(p) {
    const ctx = this.ctx;
    if (!ctx) return;
    const S = this.S, half = S / 2;

    ctx.clearRect(0, 0, S, S);
    ctx.fillStyle = MAPC.bg;
    ctx.fillRect(0, 0, S, S);

    // plaza disc, faintly warmed by however much of the night has been pushed back
    const warm = G.braziersLit / 4;
    const grad = ctx.createRadialGradient(half, half, 4, half, half, W.plazaRadius * this.k);
    grad.addColorStop(0, `rgba(${Math.round(44 + warm * 88)},${Math.round(66 + warm * 54)},${Math.round(88 + warm * 6)},0.98)`);
    grad.addColorStop(1, 'rgba(20,34,48,0.72)');
    ctx.fillStyle = grad;
    ctx.beginPath(); ctx.arc(half, half, W.plazaRadius * this.k, 0, TAU); ctx.fill();

    // cardinal hairlines + the two rings that actually bound play
    ctx.strokeStyle = MAPC.grid; ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(half, this.pad); ctx.lineTo(half, S - this.pad);
    ctx.moveTo(this.pad, half); ctx.lineTo(S - this.pad, half);
    ctx.stroke();
    this.ring(W.plazaRadius, MAPC.ring, 1.6);
    this.ring((typeof WORLD !== 'undefined' && WORLD.boundR) ? WORLD.boundR : W.outerRadius,
      'rgba(143,233,255,0.30)', 1.2, [3, 6]);

    // pillars: 12 dots, the only cover on the plaza
    ctx.fillStyle = MAPC.stone;
    for (let i = 0; i < W.pillarCount; i++) {
      const a = (i / W.pillarCount) * TAU;
      ctx.beginPath();
      ctx.arc(this._x(Math.cos(a) * W.pillarRing), this._x(Math.sin(a) * W.pillarRing), 2.4, 0, TAU);
      ctx.fill();
    }

    // pedestals on the rim: hollow squares. Whether a relic is still on one is
    // the objective layer's business and arrives as a blip below.
    const peds = (typeof WORLD !== 'undefined' && WORLD.pedestals) ? WORLD.pedestals : [];
    ctx.strokeStyle = 'rgba(143,233,255,0.5)'; ctx.lineWidth = 1.3;
    for (const pd of peds) {
      const x = this._x(pd.pos.x), y = this._x(pd.pos.z);
      ctx.strokeRect(x - 3.2, y - 3.2, 6.4, 6.4);
    }

    // the obelisk at the heart
    ctx.fillStyle = warm > 0 ? MAPC.gold : MAPC.aether;
    ctx.globalAlpha = 0.55 + warm * 0.45;
    ctx.beginPath();
    ctx.moveTo(half, half - 6); ctx.lineTo(half + 5, half); ctx.lineTo(half, half + 6); ctx.lineTo(half - 5, half);
    ctx.closePath(); ctx.fill();
    ctx.globalAlpha = 1;

    // braziers: filled + haloed when lit, otherwise an arc of their charge
    const charge = (SYS.OBJ && SYS.OBJ.chargeSnapshot) ? SYS.OBJ.chargeSnapshot() : [];
    const brs = (typeof WORLD !== 'undefined' && WORLD.braziers) ? WORLD.braziers : [];
    for (let i = 0; i < brs.length; i++) {
      const b = brs[i], c = clamp01(charge[i] || 0);
      const x = this._x(b.pos.x), y = this._x(b.pos.z);
      if (c >= 0.999) {
        ctx.shadowColor = MAPC.gold; ctx.shadowBlur = 13;
        ctx.fillStyle = MAPC.gold;
        ctx.beginPath(); ctx.arc(x, y, 5.2, 0, TAU); ctx.fill();
        ctx.shadowBlur = 0;
      } else {
        ctx.strokeStyle = MAPC.goldDim; ctx.lineWidth = 1.6;
        ctx.beginPath(); ctx.arc(x, y, 5.2, 0, TAU); ctx.stroke();
        if (c > 0.01) {
          ctx.strokeStyle = MAPC.gold; ctx.lineWidth = 2.6;
          ctx.beginPath(); ctx.arc(x, y, 5.2, -Math.PI / 2, -Math.PI / 2 + c * TAU); ctx.stroke();
        }
      }
    }

    // everything transient is contributed by whoever owns it
    const blips = this._blips;
    blips.length = 0;
    if (SYS.OBJ && SYS.OBJ.mapBlips) SYS.OBJ.mapBlips(blips);
    if (SYS.ENEMIES && SYS.ENEMIES.mapBlips) SYS.ENEMIES.mapBlips(blips);
    for (const b of blips) {
      const x = this._x(b.x), y = this._x(b.z), r = b.r || 3;
      ctx.globalAlpha = b.a == null ? 1 : b.a;
      if (b.ring) {
        ctx.strokeStyle = b.c; ctx.lineWidth = b.w || 1.6;
        ctx.beginPath(); ctx.arc(x, y, r, 0, TAU); ctx.stroke();
      } else {
        ctx.fillStyle = b.c;
        if (b.glow) { ctx.shadowColor = b.c; ctx.shadowBlur = 8; }
        ctx.beginPath(); ctx.arc(x, y, r, 0, TAU); ctx.fill();
        ctx.shadowBlur = 0;
      }
      ctx.globalAlpha = 1;
    }

    // the warden: a facing arrow, so the map answers "which way am I pointing"
    if (p && p.pos) {
      const x = this._x(p.pos.x), y = this._x(p.pos.z);
      const f = (p.facing != null ? p.facing : 0);
      ctx.save();
      ctx.translate(x, y);
      ctx.rotate(-f + Math.PI);   // world +z is screen +y, so mirror the yaw
      ctx.shadowColor = MAPC.paper; ctx.shadowBlur = 9;
      ctx.fillStyle = MAPC.paper;
      ctx.beginPath();
      ctx.moveTo(0, -6.6); ctx.lineTo(4.6, 5.2); ctx.lineTo(0, 2.6); ctx.lineTo(-4.6, 5.2);
      ctx.closePath(); ctx.fill();
      ctx.restore();
      ctx.shadowBlur = 0;
      if (p.carrying) {
        ctx.strokeStyle = MAPC.aether; ctx.lineWidth = 1.3;
        ctx.beginPath(); ctx.arc(x, y, 9.5, 0, TAU); ctx.stroke();
      }
    }

    // frame the disc so the plate never looks unfinished at the corners
    ctx.strokeStyle = 'rgba(143,233,255,0.10)';
    ctx.lineWidth = 1;
    ctx.strokeRect(0.5, 0.5, S - 1, S - 1);
  },
};
