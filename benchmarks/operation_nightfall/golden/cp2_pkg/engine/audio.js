/**
 * Procedural audio. No files, no downloads, no licensing — every sound is synthesised on demand.
 *
 * The bar this has to clear is that a rifle must be tellable from a pistol by ear alone. A single
 * noise burst can't do that, so each weapon is three layers with their own filters and envelopes:
 * a transient crack (what direction and how close), a body (what calibre), and a tail fed to a
 * generated reverb (what kind of space). Change the layer balance and the same code makes a snappy
 * 9 mm or a sniper rifle that rolls off the buildings.
 *
 * Everything is built from two primitives — a shared noise buffer and short-lived oscillators —
 * with a voice budget on top, because thirty bots in a firefight will otherwise ask for 300
 * simultaneous nodes and drop the frame rate doing it.
 */

const NOISE_SECONDS = 2.2;
const MAX_VOICES = 26;

export class AudioKit {
  /** @param {object} [opts] @param {number} [opts.volume=0.7] @param {boolean} [opts.autoUnlock=true] */
  constructor({volume = 0.7, autoUnlock = true} = {}) {
    this.volume = volume;
    this.muted = false;
    this.ctx = null;
    this.#listener = {x: 0, y: 0, z: 0, yaw: 0};

    if (autoUnlock) {
      // The context can only start from a gesture in a normal browser. Rather than make every game
      // remember that, listen once for the first interaction of any kind.
      this.#onGesture = () => { this.unlock(); };
      for (const ev of ['pointerdown', 'keydown', 'touchstart']) {
        window.addEventListener(ev, this.#onGesture, {once: false, passive: true});
      }
    }
  }

  #listener; #onGesture = null;
  #master = null; #comp = null; #reverb = null; #wet = null; #dry = null;
  #noise = null; #voices = 0; #lastAt = new Map();

  // ---- lifecycle -------------------------------------------------------------------------------

  /** Safe to call on every keypress; only the first call builds anything. */
  async unlock() {
    if (!this.ctx) {
      const AC = window.AudioContext ?? window.webkitAudioContext;
      if (!AC) return false;
      try { this.ctx = new AC({latencyHint: 'interactive'}); } catch { return false; }
      this.#build();
    }
    if (this.ctx.state === 'suspended') {
      try { await this.ctx.resume(); } catch { /* still waiting for a real gesture */ }
    }
    if (this.ctx.state === 'running' && this.#onGesture) {
      for (const ev of ['pointerdown', 'keydown', 'touchstart']) {
        window.removeEventListener(ev, this.#onGesture);
      }
      this.#onGesture = null;
    }
    return this.ready;
  }

  get ready() { return !!this.ctx && this.ctx.state === 'running'; }
  get time() { return this.ctx ? this.ctx.currentTime : 0; }

  #build() {
    const ctx = this.ctx;

    // A limiter, not a mixing choice: gunfire plus an engine plus a siren will sum past 0 dBFS and
    // clip into a buzz. This holds the peaks and leaves everything else alone.
    this.#comp = ctx.createDynamicsCompressor();
    this.#comp.threshold.value = -8;
    this.#comp.knee.value = 6;
    this.#comp.ratio.value = 9;
    this.#comp.attack.value = 0.003;
    this.#comp.release.value = 0.22;

    this.#master = ctx.createGain();
    this.#master.gain.value = this.muted ? 0 : this.volume;
    this.#comp.connect(this.#master);
    this.#master.connect(ctx.destination);

    // Reverb from a synthesised impulse: exponentially-decaying stereo noise with an early cluster.
    // A real IR file would sound better and cost a download; this is the 95% version for free.
    this.#reverb = ctx.createConvolver();
    this.#reverb.buffer = makeImpulse(ctx, 1.35, 2.6);
    this.#wet = ctx.createGain();
    this.#wet.gain.value = 0.34;
    this.#dry = ctx.createGain();
    this.#dry.gain.value = 1;
    this.#dry.connect(this.#comp);
    this.#reverb.connect(this.#wet);
    this.#wet.connect(this.#comp);

    // One noise buffer for the whole game; every burst is a window into it at a random offset.
    const len = Math.floor(ctx.sampleRate * NOISE_SECONDS);
    const buf = ctx.createBuffer(1, len, ctx.sampleRate);
    const d = buf.getChannelData(0);
    for (let i = 0; i < len; i++) d[i] = Math.random() * 2 - 1;
    this.#noise = buf;
  }

  setVolume(v) {
    this.volume = Math.max(0, Math.min(1, v));
    if (this.#master && !this.muted) {
      this.#master.gain.setTargetAtTime(this.volume, this.time, 0.02);
    }
  }
  setMuted(m) {
    this.muted = !!m;
    if (this.#master) {
      this.#master.gain.setTargetAtTime(this.muted ? 0 : this.volume, this.time, 0.02);
    }
  }

  // ---- positioning -----------------------------------------------------------------------------

  /** @param {{x,y,z}} position @param {{x,y,z}} forward */
  setListener(position, forward) {
    this.#listener.x = position.x;
    this.#listener.y = position.y;
    this.#listener.z = position.z;
    // Our forward convention is (-sin yaw, *, -cos yaw), so this inverts it.
    this.#listener.yaw = Math.atan2(-forward.x, -forward.z);
  }

  /**
   * @returns {{gain:number, pan:number, dist:number}} gain 0..1, pan -1..1
   */
  spatial(position, listenerPos = null, listenerYaw = null, {maxDistance = 120} = {}) {
    const L = listenerPos ?? this.#listener;
    const yaw = listenerYaw ?? this.#listener.yaw;
    const dx = position.x - L.x, dy = (position.y ?? 0) - (L.y ?? 0), dz = position.z - L.z;
    const dist = Math.hypot(dx, dy, dz);
    // Right vector for our yaw convention; dot with it gives left/right placement directly.
    const rx = Math.cos(yaw), rz = -Math.sin(yaw);
    const pan = dist > 0.001 ? clamp((dx * rx + dz * rz) / dist, -1, 1) : 0;
    const k = clamp(1 - dist / maxDistance, 0, 1);
    return {gain: k * k * (0.35 + 0.65 * k), pan: pan * 0.85, dist};
  }

  /** Resolve {position} into {gain, pan, dist}, or pass explicit values straight through. */
  #place(opts = {}, maxDistance = 120) {
    if (opts.position) {
      const s = this.spatial(opts.position, null, null, {maxDistance: opts.maxDistance ?? maxDistance});
      return {gain: (opts.gain ?? 1) * s.gain, pan: opts.pan ?? s.pan, dist: opts.dist ?? s.dist};
    }
    return {gain: opts.gain ?? 1, pan: opts.pan ?? 0, dist: opts.dist ?? 0};
  }

  // ---- node helpers ----------------------------------------------------------------------------

  /**
   * Output chain for one voice: gain → pan → (dry + reverb send).
   * `air` lowpasses distant sounds, which is most of what makes distance audible.
   */
  #out(gain, pan, {reverb = 0.25, air = 0} = {}) {
    const ctx = this.ctx;
    const g = ctx.createGain();
    g.gain.value = 1;
    const p = ctx.createStereoPanner();
    p.pan.value = clamp(pan, -1, 1);
    let head = g;
    if (air > 0) {
      const lp = ctx.createBiquadFilter();
      lp.type = 'lowpass';
      // 20 kHz at the listener down to ~1.2 kHz far away: high frequencies lose to the air first.
      lp.frequency.value = Math.max(900, 19000 * Math.pow(1 - clamp(air, 0, 0.98), 2.4));
      g.connect(lp);
      head = lp;
    }
    head.connect(p);
    const vol = ctx.createGain();
    vol.gain.value = clamp(gain, 0, 4);
    p.connect(vol);
    vol.connect(this.#dry);
    if (reverb > 0) {
      const send = ctx.createGain();
      send.gain.value = reverb;
      vol.connect(send);
      send.connect(this.#reverb);
    }
    return g;
  }

  /** Windowed slice of the shared noise buffer. */
  #noiseSource(duration, rate = 1) {
    const src = this.ctx.createBufferSource();
    src.buffer = this.#noise;
    src.playbackRate.value = rate;
    src.loop = true;
    src.loopStart = 0;
    src.loopEnd = NOISE_SECONDS;
    return src;
  }

  /** ADSR-less envelope: attack to peak, exponential fall. The shape of nearly every game sound. */
  #env(node, t0, peak, attack, decay, hold = 0) {
    const g = node.gain;
    g.cancelScheduledValues(t0);
    g.setValueAtTime(0.0001, t0);
    g.exponentialRampToValueAtTime(Math.max(0.0002, peak), t0 + Math.max(0.0006, attack));
    if (hold > 0) g.setValueAtTime(Math.max(0.0002, peak), t0 + attack + hold);
    g.exponentialRampToValueAtTime(0.0001, t0 + attack + hold + Math.max(0.01, decay));
    return t0 + attack + hold + decay;
  }

  /**
   * Voice budget. Returns null when the sound should be dropped: too many voices already, or the
   * same sound fired a moment ago (thirty rifles on the same frame add nothing but CPU load).
   */
  #take(key, minGap = 0.012, cost = 1) {
    if (!this.ready) return null;
    const now = this.ctx.currentTime;
    if (this.#voices + cost > MAX_VOICES) return null;
    const last = this.#lastAt.get(key);
    if (last !== undefined && now - last < minGap) return null;
    this.#lastAt.set(key, now);
    this.#voices += cost;
    return now;
  }

  /** Stop and release a set of sources, freeing their share of the budget. */
  #release(sources, at, cost = 1) {
    for (const s of sources) {
      try { s.stop(at + 0.02); } catch { /* already stopped */ }
    }
    const ms = Math.max(0, (at - this.ctx.currentTime) * 1000) + 60;
    setTimeout(() => { this.#voices = Math.max(0, this.#voices - cost); }, ms);
  }

  // ---- weapons ---------------------------------------------------------------------------------

  /**
   * @param {'pistol'|'smg'|'rifle'|'sniper'|'shotgun'} kind
   * @param {object} [opts] {gain, pan, dist} or {position, maxDistance}
   */
  gunshot(kind, opts = {}) {
    const t0 = this.#take(`gun:${kind}`, 0.01, 3);
    if (t0 === null) return;
    const g = GUNS[kind] ?? GUNS.rifle;
    const {gain, pan, dist} = this.#place(opts, 220);
    if (gain <= 0.002) { this.#voices = Math.max(0, this.#voices - 3); return; }

    const ctx = this.ctx;
    const far = clamp(dist / 220, 0, 0.95);
    // Distant shots lose their crack and gain tail: that difference is how a player tells "someone
    // is shooting at me" from "someone is shooting, over there".
    const crackAmt = g.crack * (1 - far * 0.85);
    const tailAmt = g.tail * (0.6 + far * 1.9);
    const out = this.#out(gain * g.level, pan, {reverb: 0.2 + far * 0.55, air: far * 0.9});
    // Sound takes time to arrive; 100 m is a third of a second and audibly late.
    const t = t0 + dist / 343;
    const sources = [];

    // 1. Crack — the initial supersonic snap.
    if (crackAmt > 0.01) {
      const n = this.#noiseSource();
      const hp = ctx.createBiquadFilter();
      hp.type = 'highpass';
      hp.frequency.value = g.crackHz;
      hp.Q.value = 0.7;
      const env = ctx.createGain();
      n.connect(hp); hp.connect(env); env.connect(out);
      this.#env(env, t, crackAmt, 0.0008, g.crackDecay);
      n.start(t, Math.random() * 1.8);
      sources.push(n);
    }

    // 2. Body — the calibre. Filtered noise plus a pitch-swept thump.
    const n2 = this.#noiseSource();
    const bp = ctx.createBiquadFilter();
    bp.type = 'bandpass';
    bp.frequency.value = g.bodyHz;
    bp.Q.value = 0.9;
    const benv = ctx.createGain();
    n2.connect(bp); bp.connect(benv); benv.connect(out);
    this.#env(benv, t, g.body, 0.002, g.bodyDecay);
    n2.start(t, Math.random() * 1.8);
    sources.push(n2);

    const thump = ctx.createOscillator();
    thump.type = 'sine';
    thump.frequency.setValueAtTime(g.thumpHz, t);
    thump.frequency.exponentialRampToValueAtTime(g.thumpHz * 0.34, t + g.bodyDecay * 1.4);
    const tenv = ctx.createGain();
    thump.connect(tenv); tenv.connect(out);
    this.#env(tenv, t, g.thump * (1 - far * 0.3), 0.003, g.bodyDecay * 1.5);
    thump.start(t);
    sources.push(thump);

    // 3. Tail — the room. Lowpassed noise, long, mostly reverb.
    const n3 = this.#noiseSource(0, 0.72);
    const lp = ctx.createBiquadFilter();
    lp.type = 'lowpass';
    lp.frequency.setValueAtTime(g.tailHz, t);
    lp.frequency.exponentialRampToValueAtTime(Math.max(200, g.tailHz * 0.3), t + g.tailDecay);
    const senv = ctx.createGain();
    n3.connect(lp); lp.connect(senv); senv.connect(out);
    this.#env(senv, t, tailAmt, 0.012, g.tailDecay);
    n3.start(t, Math.random() * 1.8);
    sources.push(n3);

    // Mechanical action, close range only — it should never be audible across the map.
    if (far < 0.12 && g.action > 0) {
      const clk = this.#noiseSource();
      const cf = ctx.createBiquadFilter();
      cf.type = 'bandpass';
      cf.frequency.value = 2600;
      cf.Q.value = 3;
      const cenv = ctx.createGain();
      clk.connect(cf); cf.connect(cenv); cenv.connect(out);
      this.#env(cenv, t + 0.045, g.action, 0.001, 0.05);
      clk.start(t + 0.045, Math.random() * 1.8);
      sources.push(clk);
    }

    this.#release(sources, t + Math.max(g.tailDecay, g.bodyDecay) + 0.1, 3);
  }

  dryFire(opts = {}) {
    const t0 = this.#take('dry', 0.04);
    if (t0 === null) return;
    const {gain, pan} = this.#place(opts, 30);
    const out = this.#out(gain * 0.5, pan, {reverb: 0.1});
    const n = this.#noiseSource();
    const bp = this.ctx.createBiquadFilter();
    bp.type = 'bandpass';
    bp.frequency.value = 1800;
    bp.Q.value = 5;
    const env = this.ctx.createGain();
    n.connect(bp); bp.connect(env); env.connect(out);
    this.#env(env, t0, 0.5, 0.0008, 0.035);
    n.start(t0, Math.random() * 1.8);
    this.#release([n], t0 + 0.08);
  }

  magClick(opts = {}) { this.#mech(opts, 900, 4, 0.06, 0.55); }
  boltCycle(opts = {}) {
    this.#mech(opts, 1500, 3, 0.05, 0.5);
    const t = this.time + 0.09;
    this.#mech({...opts, at: t}, 2400, 5, 0.07, 0.42);
  }

  /** Shared metallic-click generator behind mag/bolt/pickup sounds. */
  #mech(opts, hz, q, decay, level) {
    const t0 = opts.at ?? this.#take(`mech:${hz}`, 0.02);
    if (t0 === null || t0 === undefined) return;
    const {gain, pan} = this.#place(opts, 30);
    const out = this.#out(gain * level, pan, {reverb: 0.12});
    const n = this.#noiseSource();
    const bp = this.ctx.createBiquadFilter();
    bp.type = 'bandpass';
    bp.frequency.value = hz;
    bp.Q.value = q;
    const env = this.ctx.createGain();
    n.connect(bp); bp.connect(env); env.connect(out);
    this.#env(env, t0, 0.6, 0.001, decay);
    n.start(t0, Math.random() * 1.8);
    this.#release([n], t0 + decay + 0.05);
  }

  // ---- world -----------------------------------------------------------------------------------

  /** @param {'concrete'|'metal'|'dirt'|'glass'|'flesh'|'wood'|'water'} material */
  impact(material, opts = {}) {
    const m = IMPACTS[material] ?? IMPACTS.concrete;
    const t0 = this.#take(`imp:${material}`, 0.014, 2);
    if (t0 === null) return;
    const {gain, pan, dist} = this.#place(opts, 90);
    if (gain <= 0.003) { this.#voices = Math.max(0, this.#voices - 2); return; }
    const ctx = this.ctx;
    const far = clamp(dist / 90, 0, 0.9);
    const out = this.#out(gain * m.level, pan, {reverb: 0.22 + far * 0.3, air: far * 0.7});
    const t = t0 + dist / 343;
    const sources = [];

    const n = this.#noiseSource(0, m.rate);
    const f = ctx.createBiquadFilter();
    f.type = m.filter;
    f.frequency.value = m.hz;
    f.Q.value = m.q;
    const env = ctx.createGain();
    n.connect(f); f.connect(env); env.connect(out);
    this.#env(env, t, 0.9, 0.0009, m.decay);
    n.start(t, Math.random() * 1.8);
    sources.push(n);

    // Ringing bodies (metal, glass) get pitched partials; soft ones (dirt, flesh) get a thud.
    if (m.ring) {
      for (let i = 0; i < m.ring; i++) {
        const o = ctx.createOscillator();
        o.type = i ? 'triangle' : 'sine';
        o.frequency.value = m.ringHz * (1 + i * 0.61 + Math.random() * 0.22);
        const g = ctx.createGain();
        o.connect(g); g.connect(out);
        this.#env(g, t, 0.24 / (i + 1), 0.001, m.ringDecay * (1 - i * 0.2));
        o.start(t);
        sources.push(o);
      }
    }
    if (m.thumpHz) {
      const o = ctx.createOscillator();
      o.type = 'sine';
      o.frequency.setValueAtTime(m.thumpHz, t);
      o.frequency.exponentialRampToValueAtTime(m.thumpHz * 0.45, t + m.decay * 2);
      const g = ctx.createGain();
      o.connect(g); g.connect(out);
      this.#env(g, t, 0.5, 0.002, m.decay * 2);
      o.start(t);
      sources.push(o);
    }
    this.#release(sources, t + Math.max(m.decay * 2, m.ringDecay ?? 0) + 0.08, 2);
  }

  /** @param {'concrete'|'dirt'|'grass'|'metal'|'water'|'wood'} surface */
  footstep(surface, opts = {}) {
    const s = STEPS[surface] ?? STEPS.concrete;
    const t0 = this.#take(`step:${surface}`, 0.05);
    if (t0 === null) return;
    const {gain, pan} = this.#place(opts, 26);
    if (gain <= 0.004) { this.#voices = Math.max(0, this.#voices - 1); return; }
    const out = this.#out(gain * s.level * (0.8 + Math.random() * 0.4), pan, {reverb: 0.16});
    const n = this.#noiseSource(0, 0.85 + Math.random() * 0.3);
    const f = this.ctx.createBiquadFilter();
    f.type = s.filter;
    f.frequency.value = s.hz * (0.9 + Math.random() * 0.2);
    f.Q.value = s.q;
    const env = this.ctx.createGain();
    n.connect(f); f.connect(env); env.connect(out);
    this.#env(env, t0, 0.8, 0.002, s.decay);
    n.start(t0, Math.random() * 1.8);
    this.#release([n], t0 + s.decay + 0.06);
  }

  explosion(opts = {}) {
    const t0 = this.#take('boom', 0.06, 3);
    if (t0 === null) return;
    const {gain, pan, dist} = this.#place(opts, 300);
    const ctx = this.ctx;
    const far = clamp(dist / 300, 0, 0.95);
    const out = this.#out(gain * 1.5, pan, {reverb: 0.45 + far * 0.4, air: far * 0.85});
    const t = t0 + dist / 343;
    const sources = [];

    // Sub sweep: the part felt rather than heard.
    const sub = ctx.createOscillator();
    sub.type = 'sine';
    sub.frequency.setValueAtTime(120, t);
    sub.frequency.exponentialRampToValueAtTime(24, t + 1.1);
    const senv = ctx.createGain();
    sub.connect(senv); senv.connect(out);
    this.#env(senv, t, 1.1, 0.004, 1.2);
    sub.start(t);
    sources.push(sub);

    // Blast: wideband noise with a collapsing lowpass.
    const n = this.#noiseSource(0, 0.6);
    const lp = ctx.createBiquadFilter();
    lp.type = 'lowpass';
    lp.frequency.setValueAtTime(7000, t);
    lp.frequency.exponentialRampToValueAtTime(240, t + 1.3);
    const nenv = ctx.createGain();
    n.connect(lp); lp.connect(nenv); nenv.connect(out);
    this.#env(nenv, t, 0.95, 0.003, 1.4);
    n.start(t, Math.random() * 1.5);
    sources.push(n);

    // Debris: a scatter of short bandpassed ticks after the blast.
    const deb = this.#noiseSource(0, 1.4);
    const bp = ctx.createBiquadFilter();
    bp.type = 'bandpass';
    bp.frequency.value = 2400;
    bp.Q.value = 0.8;
    const denv = ctx.createGain();
    deb.connect(bp); bp.connect(denv); denv.connect(out);
    denv.gain.setValueAtTime(0.0001, t);
    for (let i = 0; i < 7; i++) {
      const tt = t + 0.12 + i * 0.07 + Math.random() * 0.05;
      denv.gain.exponentialRampToValueAtTime(0.16 * (1 - i / 8), tt);
      denv.gain.exponentialRampToValueAtTime(0.0001, tt + 0.05);
    }
    deb.start(t, Math.random() * 1.5);
    sources.push(deb);

    this.#release(sources, t + 1.7, 3);
  }

  // ---- feedback --------------------------------------------------------------------------------

  hitmarker(opts = {}) { this.#blip(1150, 0.05, 0.34, opts, 'sine'); }
  headshot(opts = {}) {
    this.#blip(1500, 0.045, 0.38, opts, 'sine');
    this.#blip(2250, 0.07, 0.3, {...opts, at: this.time + 0.045}, 'triangle');
  }
  pickup(opts = {}) {
    this.#blip(680, 0.07, 0.3, opts, 'triangle');
    this.#blip(1020, 0.1, 0.26, {...opts, at: this.time + 0.06}, 'triangle');
  }

  /** @param {'click'|'hover'|'confirm'|'deny'|'countdown'|'start'} kind */
  ui(kind, opts = {}) {
    switch (kind) {
      case 'hover': this.#blip(880, 0.03, 0.1, opts, 'sine'); break;
      case 'confirm':
        this.#blip(600, 0.06, 0.22, opts, 'triangle');
        this.#blip(900, 0.06, 0.2, {...opts, at: this.time + 0.055}, 'triangle');
        this.#blip(1200, 0.12, 0.18, {...opts, at: this.time + 0.11}, 'triangle');
        break;
      case 'deny':
        this.#blip(240, 0.1, 0.3, opts, 'square');
        this.#blip(170, 0.16, 0.26, {...opts, at: this.time + 0.09}, 'square');
        break;
      case 'countdown': this.#blip(760, 0.16, 0.32, opts, 'sine'); break;
      case 'start': this.#blip(1140, 0.4, 0.36, opts, 'sine'); break;
      default: this.#blip(520, 0.035, 0.18, opts, 'square');
    }
  }

  #blip(hz, decay, level, opts = {}, type = 'sine') {
    // The `opts.at` path (later notes of a chord) skips #take and with it the readiness check —
    // and a game that plays UI sounds before the first user gesture then dereferences a null ctx.
    if (!this.ready) return;
    const t0 = opts.at ?? this.#take(`blip:${hz}`, 0.01);
    if (t0 === null || t0 === undefined) return;
    const {gain, pan} = this.#place(opts, 40);
    const out = this.#out(gain * level, pan, {reverb: 0.1});
    const o = this.ctx.createOscillator();
    o.type = type;
    o.frequency.value = hz;
    const env = this.ctx.createGain();
    // A touch of lowpass takes the digital edge off square waves without dulling the transient.
    const lp = this.ctx.createBiquadFilter();
    lp.type = 'lowpass';
    lp.frequency.value = hz * 4;
    o.connect(lp); lp.connect(env); env.connect(out);
    this.#env(env, t0, 0.9, 0.002, decay);
    o.start(t0);
    this.#release([o], t0 + decay + 0.05);
  }

  /** Two-tone warble: zone closing, wanted level, mission timer. */
  alarm(opts = {}) {
    const t0 = this.#take('alarm', 0.3, 2);
    if (t0 === null) return;
    const {gain, pan} = this.#place(opts, 60);
    const out = this.#out(gain * 0.3, pan, {reverb: 0.3});
    const o = this.ctx.createOscillator();
    o.type = 'triangle';
    const hi = opts.hz ?? 780;
    o.frequency.setValueAtTime(hi, t0);
    o.frequency.setValueAtTime(hi * 0.72, t0 + 0.24);
    o.frequency.setValueAtTime(hi, t0 + 0.48);
    o.frequency.setValueAtTime(hi * 0.72, t0 + 0.72);
    const env = this.ctx.createGain();
    o.connect(env); env.connect(out);
    env.gain.setValueAtTime(0.0001, t0);
    env.gain.exponentialRampToValueAtTime(0.8, t0 + 0.02);
    env.gain.setValueAtTime(0.8, t0 + 0.86);
    env.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.96);
    o.start(t0);
    this.#release([o], t0 + 1, 2);
  }

  // ---- loops -----------------------------------------------------------------------------------

  /**
   * Engine. Firing frequency is `rpm/60 × cylinders/2`, so the harmonic series is right for the
   * engine you asked for: a V8 lopes, an inline-4 buzzes. Every parameter moves with
   * `setTargetAtTime` — stepping a frequency mid-cycle is an audible click, and the ear is
   * unforgivable about it in a sound that never stops.
   */
  engine({cylinders = 8, gain = 0.22} = {}) {
    if (!this.ready) return NULL_LOOP;
    const ctx = this.ctx;
    const out = this.#out(gain, 0, {reverb: 0.16});
    const shaper = ctx.createWaveShaper();
    shaper.curve = makeSaturation(2.2);
    const tone = ctx.createBiquadFilter();
    tone.type = 'lowpass';
    tone.frequency.value = 700;
    tone.Q.value = 1.1;
    const body = ctx.createGain();
    body.gain.value = 0.7;
    body.connect(shaper);
    shaper.connect(tone);
    tone.connect(out);

    // Half-order (the lope), firing order, and a bright partial for the top end.
    const oscs = [];
    const mix = [0.55, 1.0, 0.34, 0.16];
    const mult = [0.5, 1, 2, 3];
    const types = ['triangle', 'sawtooth', 'sawtooth', 'square'];
    for (let i = 0; i < 4; i++) {
      const o = ctx.createOscillator();
      o.type = types[i];
      o.frequency.value = 40 * mult[i];
      const g = ctx.createGain();
      g.gain.value = mix[i];
      o.connect(g); g.connect(body);
      o.start();
      oscs.push({osc: o, mult: mult[i], gain: g});
    }

    // Induction roar: broadband, and the layer that actually sells "under load".
    const air = this.#noiseSource(0, 1);
    const airBp = ctx.createBiquadFilter();
    airBp.type = 'bandpass';
    airBp.frequency.value = 380;
    airBp.Q.value = 0.6;
    const airGain = ctx.createGain();
    airGain.gain.value = 0.05;
    air.connect(airBp); airBp.connect(airGain); airGain.connect(out);
    air.start(0, Math.random());

    const state = {rpm: 800, load: 0};
    const apply = () => {
      const t = ctx.currentTime;
      const fire = (state.rpm / 60) * (cylinders / 2);
      const f = clamp(fire, 8, 420);
      for (const o of oscs) o.osc.frequency.setTargetAtTime(f * o.mult, t, 0.035);
      // Cutoff opens with revs and with throttle: closed throttle at high rpm is a different,
      // duller sound than full throttle at the same rpm.
      const rev = clamp((state.rpm - 700) / 6500, 0, 1);
      tone.frequency.setTargetAtTime(320 + rev * 2600 + state.load * 1500, t, 0.06);
      body.gain.setTargetAtTime(0.42 + state.load * 0.5, t, 0.08);
      airGain.gain.setTargetAtTime(0.02 + state.load * 0.14 + rev * 0.05, t, 0.08);
      airBp.frequency.setTargetAtTime(280 + rev * 900, t, 0.1);
    };
    apply();

    let stopped = false;
    return {
      setRPM(rpm) { state.rpm = rpm; apply(); },
      setLoad(load) { state.load = clamp(load, 0, 1); apply(); },
      setGain: (g) => out.gain.setTargetAtTime(clamp(g, 0, 2), ctx.currentTime, 0.05),
      stop: () => {
        if (stopped) return;
        stopped = true;
        const t = ctx.currentTime;
        out.gain.setTargetAtTime(0.0001, t, 0.08);
        setTimeout(() => {
          for (const o of oscs) { try { o.osc.stop(); } catch { /* already gone */ } }
          try { air.stop(); } catch { /* already gone */ }
        }, 320);
      },
    };
  }

  /** Tyre scrub: resonant noise whose brightness rises with slip. */
  tyreSkid() {
    if (!this.ready) return NULL_LOOP;
    const ctx = this.ctx;
    const out = this.#out(0.0001, 0, {reverb: 0.18});
    const n = this.#noiseSource(0, 1);
    const bp = ctx.createBiquadFilter();
    bp.type = 'bandpass';
    bp.frequency.value = 1250;
    bp.Q.value = 2.6;
    const peak = ctx.createBiquadFilter();
    peak.type = 'peaking';
    peak.frequency.value = 620;
    peak.Q.value = 1.4;
    peak.gain.value = 7;
    n.connect(bp); bp.connect(peak); peak.connect(out);
    n.start(0, Math.random());

    let stopped = false;
    return {
      setIntensity(v) {
        const k = clamp(v, 0, 1);
        const t = ctx.currentTime;
        out.gain.setTargetAtTime(Math.max(0.0001, k * 0.5), t, 0.045);
        bp.frequency.setTargetAtTime(900 + k * 1400, t, 0.06);
        bp.Q.setTargetAtTime(1.8 + k * 2.4, t, 0.08);
      },
      setGain: (g) => out.gain.setTargetAtTime(clamp(g, 0, 2), ctx.currentTime, 0.05),
      stop: () => {
        if (stopped) return;
        stopped = true;
        out.gain.setTargetAtTime(0.0001, ctx.currentTime, 0.06);
        setTimeout(() => { try { n.stop(); } catch { /* already gone */ } }, 280);
      },
    };
  }

  /** Wind: lowpassed noise with a slow gust LFO. Speed and altitude both feed it. */
  wind() {
    if (!this.ready) return NULL_LOOP;
    const ctx = this.ctx;
    const out = this.#out(0.0001, 0, {reverb: 0.1});
    const n = this.#noiseSource(0, 0.55);
    const lp = ctx.createBiquadFilter();
    lp.type = 'lowpass';
    lp.frequency.value = 520;
    lp.Q.value = 0.9;
    const gust = ctx.createOscillator();
    gust.type = 'sine';
    gust.frequency.value = 0.13;
    const gustDepth = ctx.createGain();
    gustDepth.gain.value = 180;
    gust.connect(gustDepth);
    gustDepth.connect(lp.frequency);      // audio-rate modulation, no JS timer involved
    gust.start();
    n.connect(lp); lp.connect(out);
    n.start(0, Math.random());

    let stopped = false;
    return {
      setIntensity(v) {
        const k = clamp(v, 0, 1);
        const t = ctx.currentTime;
        out.gain.setTargetAtTime(Math.max(0.0001, k * 0.38), t, 0.12);
        lp.frequency.setTargetAtTime(320 + k * 1500, t, 0.15);
      },
      setGain: (g) => out.gain.setTargetAtTime(clamp(g, 0, 2), ctx.currentTime, 0.1),
      stop: () => {
        if (stopped) return;
        stopped = true;
        out.gain.setTargetAtTime(0.0001, ctx.currentTime, 0.1);
        setTimeout(() => {
          try { n.stop(); } catch { /* already gone */ }
          try { gust.stop(); } catch { /* already gone */ }
        }, 400);
      },
    };
  }

  /** @param {{kind?:'wail'|'yelp'|'phaser'}} [opts] */
  siren({kind = 'wail', gain = 0.16} = {}) {
    if (!this.ready) return NULL_LOOP;
    const ctx = this.ctx;
    const out = this.#out(gain, 0, {reverb: 0.4});
    const rates = {wail: 0.42, yelp: 4.2, phaser: 9};
    const o = ctx.createOscillator();
    o.type = 'sawtooth';
    o.frequency.value = 720;
    const shape = ctx.createBiquadFilter();
    shape.type = 'bandpass';
    shape.frequency.value = 1400;
    shape.Q.value = 1.6;
    const lfo = ctx.createOscillator();
    lfo.type = kind === 'wail' ? 'sine' : 'triangle';
    lfo.frequency.value = rates[kind] ?? 0.42;
    const depth = ctx.createGain();
    depth.gain.value = kind === 'phaser' ? 180 : 340;
    lfo.connect(depth);
    depth.connect(o.frequency);
    o.connect(shape); shape.connect(out);
    o.start(); lfo.start();

    let stopped = false;
    return {
      setKind(k) { lfo.frequency.setTargetAtTime(rates[k] ?? 0.42, ctx.currentTime, 0.1); },
      setGain: (g) => out.gain.setTargetAtTime(clamp(g, 0, 2), ctx.currentTime, 0.08),
      setPan: (p) => { /* sirens are placed by the caller's own gain automation */ },
      stop: () => {
        if (stopped) return;
        stopped = true;
        out.gain.setTargetAtTime(0.0001, ctx.currentTime, 0.1);
        setTimeout(() => {
          try { o.stop(); } catch { /* already gone */ }
          try { lfo.stop(); } catch { /* already gone */ }
        }, 400);
      },
    };
  }

  /**
   * Ambient bed of four layers that cross-fade.
   *
   * Layers rather than tracks because tension needs to rise *during* play: swapping a loop is a
   * seam the player hears, whereas fading a tritone and a pulse in over two seconds just feels like
   * the situation getting worse.
   * @param {'menu'|'calm'|'tension'|'chase'|'victory'|'silent'} mood
   */
  musicBed(mood = 'calm') {
    if (!this.ready) return {setMood() {}, setGain() {}, stop() {}};
    const ctx = this.ctx;
    const out = this.#out(0.55, 0, {reverb: 0.5});

    const layers = {};
    const mk = (type, hz, level, lp) => {
      const o = ctx.createOscillator();
      o.type = type;
      o.frequency.value = hz;
      const f = ctx.createBiquadFilter();
      f.type = 'lowpass';
      f.frequency.value = lp;
      f.Q.value = 0.8;
      const g = ctx.createGain();
      g.gain.value = 0.0001;
      o.connect(f); f.connect(g); g.connect(out);
      o.start();
      return {osc: o, gain: g, filter: f, level};
    };
    layers.sub = mk('sine', 55, 0.5, 200);
    layers.root = mk('triangle', 110, 0.3, 900);
    layers.colour = mk('triangle', 164.81, 0.22, 1200);   // the interval that sets the mood
    layers.high = mk('sine', 440, 0.1, 3000);

    // Pulse layer: a gated square, rate rising with the stakes.
    const pulse = ctx.createOscillator();
    pulse.type = 'square';
    pulse.frequency.value = 82.41;
    const pulseFilter = ctx.createBiquadFilter();
    pulseFilter.type = 'lowpass';
    pulseFilter.frequency.value = 420;
    const pulseGate = ctx.createGain();
    pulseGate.gain.value = 0.0001;
    const pulseOut = ctx.createGain();
    pulseOut.gain.value = 0.0001;
    const lfo = ctx.createOscillator();
    lfo.type = 'square';
    lfo.frequency.value = 2;
    const lfoDepth = ctx.createGain();
    lfoDepth.gain.value = 0.5;
    lfo.connect(lfoDepth);
    lfoDepth.connect(pulseGate.gain);
    pulse.connect(pulseFilter); pulseFilter.connect(pulseGate);
    pulseGate.connect(pulseOut); pulseOut.connect(out);
    pulse.start(); lfo.start();

    // Slow filter drift so a two-minute stretch of the same mood never sits perfectly still.
    const drift = ctx.createOscillator();
    drift.type = 'sine';
    drift.frequency.value = 0.055;
    const driftDepth = ctx.createGain();
    driftDepth.gain.value = 260;
    drift.connect(driftDepth);
    driftDepth.connect(layers.root.filter.frequency);
    driftDepth.connect(layers.colour.filter.frequency);
    drift.start();

    let current = null;
    const setMood = (m) => {
      const spec = MOODS[m] ?? MOODS.calm;
      current = m;
      const t = ctx.currentTime;
      const ramp = spec.ramp ?? 1.6;
      layers.sub.gain.gain.setTargetAtTime(Math.max(0.0001, spec.sub), t, ramp);
      layers.root.gain.gain.setTargetAtTime(Math.max(0.0001, spec.root), t, ramp);
      layers.colour.gain.gain.setTargetAtTime(Math.max(0.0001, spec.colour), t, ramp);
      layers.high.gain.gain.setTargetAtTime(Math.max(0.0001, spec.high), t, ramp);
      layers.colour.osc.frequency.setTargetAtTime(spec.colourHz, t, ramp * 0.5);
      layers.high.osc.frequency.setTargetAtTime(spec.highHz, t, ramp * 0.5);
      layers.root.filter.frequency.setTargetAtTime(spec.bright, t, ramp);
      pulseOut.gain.setTargetAtTime(Math.max(0.0001, spec.pulse), t, ramp * 0.6);
      lfo.frequency.setTargetAtTime(spec.pulseRate, t, 0.4);
    };
    setMood(mood);

    let stopped = false;
    return {
      setMood,
      get mood() { return current; },
      setGain: (g) => out.gain.setTargetAtTime(clamp(g, 0, 2), ctx.currentTime, 0.4),
      stop: () => {
        if (stopped) return;
        stopped = true;
        out.gain.setTargetAtTime(0.0001, ctx.currentTime, 0.35);
        setTimeout(() => {
          for (const k in layers) { try { layers[k].osc.stop(); } catch { /* gone */ } }
          for (const o of [pulse, lfo, drift]) { try { o.stop(); } catch { /* gone */ } }
        }, 1400);
      },
    };
  }

  dispose() {
    if (this.#onGesture) {
      for (const ev of ['pointerdown', 'keydown', 'touchstart']) {
        window.removeEventListener(ev, this.#onGesture);
      }
      this.#onGesture = null;
    }
    if (this.ctx) {
      try { this.ctx.close(); } catch { /* already closed */ }
      this.ctx = null;
    }
    this.#lastAt.clear();
    this.#voices = 0;
  }
}

/** Returned when audio is not running, so `audio.engine().setRPM(x)` is always safe to call. */
const NULL_LOOP = {
  setRPM() {}, setLoad() {}, setIntensity() {}, setGain() {}, setKind() {}, setPan() {}, stop() {},
};

/**
 * Weapon voices. `crack`/`body`/`tail` are the three-layer balance; changing only these is enough
 * to make a new weapon that sits believably between two existing ones.
 */
const GUNS = {
  pistol:  {level: 0.85, crack: 0.62, crackHz: 2400, crackDecay: 0.045,
            body: 0.55, bodyHz: 700, bodyDecay: 0.09, thump: 0.4, thumpHz: 170,
            tail: 0.2, tailHz: 2600, tailDecay: 0.28, action: 0.18},
  smg:     {level: 0.8, crack: 0.6, crackHz: 2900, crackDecay: 0.032,
            body: 0.45, bodyHz: 820, bodyDecay: 0.06, thump: 0.3, thumpHz: 190,
            tail: 0.16, tailHz: 2400, tailDecay: 0.22, action: 0.22},
  rifle:   {level: 1.0, crack: 0.85, crackHz: 2100, crackDecay: 0.05,
            body: 0.7, bodyHz: 560, bodyDecay: 0.12, thump: 0.6, thumpHz: 140,
            tail: 0.3, tailHz: 3000, tailDecay: 0.5, action: 0.2},
  sniper:  {level: 1.15, crack: 1.0, crackHz: 1700, crackDecay: 0.07,
            body: 0.8, bodyHz: 420, bodyDecay: 0.18, thump: 0.85, thumpHz: 105,
            tail: 0.42, tailHz: 3400, tailDecay: 0.9, action: 0.16},
  shotgun: {level: 1.05, crack: 0.55, crackHz: 1500, crackDecay: 0.06,
            body: 0.95, bodyHz: 340, bodyDecay: 0.2, thump: 0.9, thumpHz: 95,
            tail: 0.34, tailHz: 2200, tailDecay: 0.6, action: 0.3},
};

const IMPACTS = {
  concrete: {level: 0.55, filter: 'bandpass', hz: 900, q: 1.1, decay: 0.07, rate: 1,
             thumpHz: 130},
  metal:    {level: 0.6, filter: 'highpass', hz: 1800, q: 0.8, decay: 0.05, rate: 1.2,
             ring: 3, ringHz: 1750, ringDecay: 0.32},
  dirt:     {level: 0.45, filter: 'lowpass', hz: 700, q: 0.9, decay: 0.1, rate: 0.8,
             thumpHz: 95},
  sand:     {level: 0.4, filter: 'lowpass', hz: 900, q: 0.7, decay: 0.09, rate: 0.9},
  grass:    {level: 0.38, filter: 'bandpass', hz: 1500, q: 0.7, decay: 0.08, rate: 1},
  glass:    {level: 0.6, filter: 'highpass', hz: 2600, q: 0.7, decay: 0.09, rate: 1.4,
             ring: 4, ringHz: 3200, ringDecay: 0.22},
  flesh:    {level: 0.6, filter: 'lowpass', hz: 500, q: 1.4, decay: 0.08, rate: 0.7,
             thumpHz: 110},
  wood:     {level: 0.5, filter: 'bandpass', hz: 1100, q: 1.6, decay: 0.08, rate: 1,
             ring: 1, ringHz: 420, ringDecay: 0.14},
  water:    {level: 0.45, filter: 'bandpass', hz: 1900, q: 0.5, decay: 0.16, rate: 1.5},
};

const STEPS = {
  concrete: {level: 0.34, filter: 'bandpass', hz: 1500, q: 1.4, decay: 0.055},
  dirt:     {level: 0.3, filter: 'lowpass', hz: 900, q: 0.9, decay: 0.07},
  grass:    {level: 0.26, filter: 'bandpass', hz: 2300, q: 0.6, decay: 0.075},
  sand:     {level: 0.26, filter: 'lowpass', hz: 1200, q: 0.6, decay: 0.09},
  metal:    {level: 0.4, filter: 'bandpass', hz: 2600, q: 3.5, decay: 0.11},
  wood:     {level: 0.34, filter: 'bandpass', hz: 1200, q: 2.2, decay: 0.07},
  water:    {level: 0.34, filter: 'bandpass', hz: 2000, q: 0.5, decay: 0.16},
};

/**
 * Mood layers. The `colourHz` interval against a 110 Hz root does most of the emotional work:
 * a fifth is open and safe, a semitone is anxious, a tritone is wrong.
 */
const MOODS = {
  silent:  {sub: 0, root: 0, colour: 0, high: 0, colourHz: 164.81, highHz: 440,
            bright: 600, pulse: 0, pulseRate: 1, ramp: 0.8},
  menu:    {sub: 0.34, root: 0.24, colour: 0.18, high: 0.09, colourHz: 164.81, highHz: 659.25,
            bright: 780, pulse: 0, pulseRate: 1.2, ramp: 2},
  calm:    {sub: 0.3, root: 0.18, colour: 0.12, high: 0.05, colourHz: 164.81, highHz: 440,
            bright: 520, pulse: 0, pulseRate: 1, ramp: 2.4},
  tension: {sub: 0.4, root: 0.2, colour: 0.16, high: 0.06, colourHz: 116.54, highHz: 466.16,
            bright: 700, pulse: 0.1, pulseRate: 2.2, ramp: 1.6},
  chase:   {sub: 0.5, root: 0.24, colour: 0.2, high: 0.1, colourHz: 155.56, highHz: 622.25,
            bright: 1250, pulse: 0.24, pulseRate: 4.6, ramp: 0.9},
  victory: {sub: 0.34, root: 0.26, colour: 0.24, high: 0.16, colourHz: 174.61, highHz: 659.25,
            bright: 1600, pulse: 0, pulseRate: 1, ramp: 1.1},
};

/** Stereo impulse response: an early-reflection cluster over an exponentially-decaying noise tail. */
function makeImpulse(ctx, seconds, decay) {
  const rate = ctx.sampleRate;
  const len = Math.max(1, Math.floor(rate * seconds));
  const buf = ctx.createBuffer(2, len, rate);
  for (let ch = 0; ch < 2; ch++) {
    const d = buf.getChannelData(ch);
    for (let i = 0; i < len; i++) {
      const t = i / len;
      d[i] = (Math.random() * 2 - 1) * Math.pow(1 - t, decay);
    }
    // Discrete early reflections give the tail a sense of surfaces at a distance; noise alone just
    // sounds like a wash.
    for (const [at, amp] of [[0.011, 0.5], [0.019, 0.38], [0.031, 0.3], [0.047, 0.22]]) {
      const i = Math.floor(at * rate * (ch ? 1.09 : 1));
      if (i < len) d[i] += amp * (ch ? -1 : 1);
    }
  }
  return buf;
}

/** tanh-ish saturation curve: adds the harmonic grit that makes an engine sound mechanical. */
function makeSaturation(amount) {
  const n = 1024;
  const curve = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    const x = (i / (n - 1)) * 2 - 1;
    curve[i] = Math.tanh(x * amount) / Math.tanh(amount);
  }
  return curve;
}

const clamp = (v, lo, hi) => (v < lo ? lo : v > hi ? hi : v);
