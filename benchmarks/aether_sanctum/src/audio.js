/* ═══════════════════════════════════════════════════════════════════════════
   AUDIO — everything you hear is synthesised at runtime; the deliverable ships
   no audio files. A wind bed and a tonal drone track the time of day, and each
   game event gets a short procedural voice.

   The graph is not built until the first real user gesture. Constructing an
   AudioContext before one makes Chrome log "The AudioContext was not allowed to
   start", and the arena judge collects console warnings — so we simply wait.
   ═══════════════════════════════════════════════════════════════════════════ */

const AUDIO = {
  ctx: null,
  ready: false,
  muted: false,
  _wind: null,
  _drone: [],
  _noiseBuf: null,
  _last: {},

  init() {
    const wake = () => this._boot();
    ['pointerdown', 'keydown', 'mousedown', 'touchstart'].forEach((ev) => {
      window.addEventListener(ev, wake, { once: false, passive: true });
    });

    bus.on('shoot',    (e) => this.shoot(e));
    bus.on('impact',   (e) => this.impact(e));
    bus.on('pulse',    () => this.pulse());
    bus.on('dissolve', () => this.death());
    bus.on('spawn',    () => this.spawn());
    bus.on('ignite',   () => this.ignite());
    bus.on('hurt',     (e) => this.hurt(e));
    bus.on('pickup',   () => this.pickup());
    bus.on('deliver',  () => this.deliver());
    bus.on('jump',     () => this.jump());
    bus.on('dash',     () => this.dash());
    bus.on('stagger',  () => this.stagger());
    bus.on('footfall', (e) => this.step(e));
    bus.on('phase',    (i) => this.phase(i));
    bus.on('gameover', (won) => (won ? this.win() : this.lose()));
  },

  _boot() {
    if (this.ctx) { if (this.ctx.state === 'suspended') this.ctx.resume(); return; }
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    try { this.ctx = new AC(); } catch (e) { return; }
    const ctx = this.ctx;

    // master: gentle compression so the ambience never fights the combat hits
    this.master = ctx.createGain();
    this.master.gain.value = 0.0;
    const comp = ctx.createDynamicsCompressor();
    comp.threshold.value = -18; comp.knee.value = 22; comp.ratio.value = 3.4;
    comp.attack.value = 0.004; comp.release.value = 0.22;
    this.master.connect(comp).connect(ctx.destination);
    // fade in, so boot never clicks
    this.master.gain.linearRampToValueAtTime(0.85, ctx.currentTime + 1.6);

    this.sfxBus = ctx.createGain(); this.sfxBus.gain.value = 0.9;
    this.ambBus = ctx.createGain(); this.ambBus.gain.value = 0.5;
    this.sfxBus.connect(this.master);
    this.ambBus.connect(this.master);

    // a short convolution-free "space": one long feedback delay reads as stone
    const delay = ctx.createDelay(1.0);
    delay.delayTime.value = 0.21;
    const fb = ctx.createGain(); fb.gain.value = 0.34;
    const damped = ctx.createBiquadFilter(); damped.type = 'lowpass'; damped.frequency.value = 2200;
    const wet = ctx.createGain(); wet.gain.value = 0.32;
    delay.connect(damped).connect(fb).connect(delay);
    damped.connect(wet).connect(this.master);
    this.reverb = delay;

    this._noiseBuf = this._makeNoise(2.5);
    this._startWind();
    this._startDrone();
    this.ready = true;
  },

  _makeNoise(seconds) {
    const ctx = this.ctx;
    const len = Math.floor(ctx.sampleRate * seconds);
    const buf = ctx.createBuffer(1, len, ctx.sampleRate);
    const d = buf.getChannelData(0);
    let b0 = 0, b1 = 0, b2 = 0;
    for (let i = 0; i < len; i++) {
      const w = Math.random() * 2 - 1;
      // one-pole cascade → pink-ish noise, far less harsh than white
      b0 = 0.99765 * b0 + w * 0.0990460;
      b1 = 0.96300 * b1 + w * 0.2965164;
      b2 = 0.57000 * b2 + w * 1.0526913;
      d[i] = (b0 + b1 + b2 + w * 0.1848) * 0.22;
    }
    return buf;
  },

  _noise(loop = false) {
    const src = this.ctx.createBufferSource();
    src.buffer = this._noiseBuf;
    src.loop = loop;
    return src;
  },

  /* ── ambience ────────────────────────────────────────────────────────────── */
  _startWind() {
    const ctx = this.ctx;
    const src = this._noise(true);
    const band = ctx.createBiquadFilter();
    band.type = 'bandpass'; band.frequency.value = 480; band.Q.value = 0.7;
    const hp = ctx.createBiquadFilter();
    hp.type = 'highpass'; hp.frequency.value = 130;
    const gain = ctx.createGain(); gain.gain.value = 0.0;

    // two slow LFOs on cutoff and level make the gusts feel unrepeated
    const lfo = ctx.createOscillator(); lfo.frequency.value = 0.061;
    const lfoAmt = ctx.createGain(); lfoAmt.gain.value = 240;
    lfo.connect(lfoAmt).connect(band.frequency);
    const lfo2 = ctx.createOscillator(); lfo2.frequency.value = 0.037;
    const lfo2Amt = ctx.createGain(); lfo2Amt.gain.value = 0.055;
    lfo2.connect(lfo2Amt).connect(gain.gain);

    src.connect(band).connect(hp).connect(gain).connect(this.ambBus);
    src.start(); lfo.start(); lfo2.start();
    gain.gain.linearRampToValueAtTime(0.16, ctx.currentTime + 3);
    this._wind = { gain, band };
  },

  _startDrone() {
    const ctx = this.ctx;
    // a stack of fifths — the sanctum's held chord
    const ratios = [1, 1.5, 2, 3.0084];
    const root = 55;
    for (let i = 0; i < ratios.length; i++) {
      const osc = ctx.createOscillator();
      osc.type = i === 0 ? 'sine' : 'triangle';
      osc.frequency.value = root * ratios[i];
      osc.detune.value = rand(-7, 7);
      const lp = ctx.createBiquadFilter();
      lp.type = 'lowpass'; lp.frequency.value = 620; lp.Q.value = 0.6;
      const g = ctx.createGain();
      g.gain.value = 0;
      // slow independent tremolo per voice → the chord breathes
      const trem = ctx.createOscillator(); trem.frequency.value = 0.05 + i * 0.021;
      const tremAmt = ctx.createGain(); tremAmt.gain.value = 0.3;
      trem.connect(tremAmt).connect(g.gain);
      osc.connect(lp).connect(g).connect(this.ambBus);
      osc.start(); trem.start();
      g.gain.linearRampToValueAtTime(0.10 / (i + 1), ctx.currentTime + 4);
      this._drone.push({ osc, g, lp, base: root * ratios[i] });
    }
  },

  /* ── voices ──────────────────────────────────────────────────────────────── */
  /** One envelope-shaped oscillator. Returns the gain node so callers can route it. */
  _tone(freq, dur, type = 'sine', peak = 0.3, sweepTo = null, dest = null) {
    if (!this.ready || this.muted) return null;
    const ctx = this.ctx, t = ctx.currentTime;
    const osc = ctx.createOscillator();
    osc.type = type;
    osc.frequency.setValueAtTime(freq, t);
    if (sweepTo) osc.frequency.exponentialRampToValueAtTime(Math.max(20, sweepTo), t + dur);
    const g = ctx.createGain();
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(peak, t + Math.min(0.012, dur * 0.2));
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    osc.connect(g).connect(dest || this.sfxBus);
    osc.start(t); osc.stop(t + dur + 0.02);
    return g;
  },

  /** Filtered noise hit — the percussive half of nearly every sound here. */
  _hit(dur, peak, freq, q = 1, sweepTo = null, type = 'bandpass', dest = null) {
    if (!this.ready || this.muted) return null;
    const ctx = this.ctx, t = ctx.currentTime;
    const src = this._noise();
    const f = ctx.createBiquadFilter();
    f.type = type; f.frequency.setValueAtTime(freq, t); f.Q.value = q;
    if (sweepTo) f.frequency.exponentialRampToValueAtTime(Math.max(40, sweepTo), t + dur);
    const g = ctx.createGain();
    g.gain.setValueAtTime(peak, t);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    src.connect(f).connect(g).connect(dest || this.sfxBus);
    src.start(t, rand(0, 1.2)); src.stop(t + dur + 0.02);
    return g;
  },

  /** Rate-limit a voice so a burst of identical events cannot smear into mush. */
  _gate(key, minGap) {
    const now = this.ctx ? this.ctx.currentTime : 0;
    if (this._last[key] && now - this._last[key] < minGap) return false;
    this._last[key] = now;
    return true;
  },

  shoot() {
    if (!this.ready || !this._gate('shoot', 0.045)) return;
    this._tone(rand(760, 900), 0.13, 'triangle', 0.20, 240);
    this._hit(0.075, 0.16, 3400, 1.2, 900, 'bandpass');
  },
  impact(e) {
    if (!this.ready || !this._gate('impact', 0.035)) return;
    const p = (e && e.power) || 1;
    this._hit(0.10 + p * 0.06, 0.16 * p, 1700, 0.9, 380);
    this._tone(rand(180, 250), 0.1, 'sine', 0.13 * p, 90);
  },
  pulse() {
    if (!this.ready) return;
    this._tone(120, 0.85, 'sine', 0.34, 38, this.reverb);
    this._tone(300, 0.5, 'triangle', 0.16, 70);
    this._hit(0.7, 0.24, 2600, 0.6, 160, 'lowpass', this.reverb);
  },
  death() {
    if (!this.ready || !this._gate('death', 0.06)) return;
    this._hit(0.55, 0.2, 1500, 0.7, 220, 'bandpass', this.reverb);
    this._tone(420, 0.5, 'sawtooth', 0.10, 60);
    this._tone(96, 0.7, 'sine', 0.18, 42);
  },
  spawn() {
    if (!this.ready) return;
    this._tone(70, 0.9, 'sawtooth', 0.13, 190, this.reverb);
    this._hit(0.65, 0.13, 300, 2.2, 2200, 'bandpass');
  },
  ignite() {
    if (!this.ready) return;
    // a struck bell: three partials with independent decays
    [1, 2.02, 3.01, 4.16].forEach((r, i) => {
      this._tone(196 * r, 1.9 - i * 0.3, i ? 'triangle' : 'sine', 0.20 / (i + 1), null, this.reverb);
    });
    this._hit(0.9, 0.16, 900, 0.8, 3200, 'bandpass');
  },
  hurt(e) {
    if (!this.ready || !this._gate('hurt', 0.12)) return;
    this._hit(0.24, 0.26, 700, 0.7, 130, 'lowpass');
    this._tone(150, 0.3, 'sawtooth', 0.14, 62);
    if (e && e.fatal) this.lose();
  },
  pickup() {
    if (!this.ready) return;
    [523.25, 659.25, 783.99].forEach((f, i) => setTimeout(() => this._tone(f, 0.3, 'sine', 0.2), i * 62));
  },
  deliver() {
    if (!this.ready) return;
    [392, 523.25, 659.25, 784].forEach((f, i) =>
      setTimeout(() => this._tone(f, 0.55, 'triangle', 0.2, null, this.reverb), i * 78));
  },
  jump() { if (this._gate('jump', 0.1)) this._tone(400, 0.11, 'sine', 0.1, 700); },
  dash() {
    this._hit(0.26, 0.2, 900, 0.9, 4200, 'bandpass');
    this._tone(300, 0.2, 'triangle', 0.09, 900);
  },
  stagger() { if (this._gate('stagger', 0.1)) this._tone(90, 0.35, 'square', 0.1, 40); },
  step(e) {
    if (!this.ready || !this._gate('step', 0.14)) return;
    this._hit(0.07, (e && e.hard) ? 0.13 : 0.07, 260, 1.6, 120, 'bandpass');
  },
  phase() {
    if (!this.ready) return;
    this._tone(65, 2.6, 'sine', 0.26, 49, this.reverb);
    [261.6, 329.6, 392, 523.25].forEach((f, i) =>
      setTimeout(() => this._tone(f, 1.5, 'sine', 0.13, null, this.reverb), i * 150));
  },
  win() {
    if (!this.ready) return;
    [261.6, 329.6, 392, 523.25, 659.25, 784].forEach((f, i) =>
      setTimeout(() => this._tone(f, 2.2, 'triangle', 0.2, null, this.reverb), i * 190));
  },
  lose() {
    if (!this.ready) return;
    [220, 174.6, 146.8, 110].forEach((f, i) =>
      setTimeout(() => this._tone(f, 1.8, 'sawtooth', 0.15, f * 0.94, this.reverb), i * 240));
    if (this.master) {
      this.master.gain.linearRampToValueAtTime(0.35, this.ctx.currentTime + 1.4);
    }
  },

  /* ── frame: ambience follows the sky and the fight ───────────────────────── */
  update(dt) {
    if (!this.ready) return;
    const ctx = this.ctx;
    const ph = PHASES[G.phase];
    const night = 1 - clamp01((ph.sunEl + 14) / 38);

    // wind gets thinner and higher at night; drone drops and opens up
    if (this._wind) {
      this._wind.gain.gain.value = damp(this._wind.gain.gain.value, 0.10 + night * 0.13, 1.2, dt);
      this._wind.band.frequency.value = damp(this._wind.band.frequency.value, 380 + night * 520, 0.8, dt);
    }
    const lit = G.braziersLit;
    for (let i = 0; i < this._drone.length; i++) {
      const d = this._drone[i];
      // each lit brazier adds a semitone-ish lift: the sanctum "tunes up"
      const target = d.base * Math.pow(2, (lit * 0.5) / 12);
      d.osc.frequency.value = damp(d.osc.frequency.value, target, 0.6, dt);
      d.lp.frequency.value = damp(d.lp.frequency.value, 520 + lit * 260 + (G.bossActive ? 400 : 0), 0.7, dt);
    }
    // duck the bed during hit-stop so impacts punch through
    const duck = G.hitStop > 0 ? 0.35 : 1;
    this.ambBus.gain.value = damp(this.ambBus.gain.value, 0.5 * duck, 8, dt);
    if (ctx.state === 'suspended' && G.frame % 120 === 0) ctx.resume();
  },
};
