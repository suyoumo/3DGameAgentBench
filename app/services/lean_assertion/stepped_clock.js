// Deterministic stepped clock: the page only advances when the host calls window.__step(n).
// Installed with add_init_script BEFORE any page script runs.
(() => {
(() => {
  const STEP = 1000 / 60;
  const LIB = new Set([]);
  const _lockProp = (name, val) => {
    try {
      Object.defineProperty(window, name, {value: val, writable: false, configurable: false, enumerable: true});
    } catch (_) {
      window[name] = val;
    }
  };
  const P = {virt: 0, rnd_lib: 0, rnd_game: 0, rnd_other: 0, rnd_crypto: 0, rnd_callers: [], steps: 0,
             perf_now_calls: 0, date_now_calls: 0, timers: 0, event_timestamp_reads: 0, errors: []};
  _lockProp('__det', P);
  let seed = 0x2F6E2B1;
  const rnd = () => { seed = (seed + 0x6D2B79F5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  Math.random = function () {
    let line = '', next = '';
    try { const st = (new Error().stack || '').split('\n'); line = (st[2] || '').trim(); next = (st[3] || '').trim(); } catch (e) {}
    let cat = 'other';                                   // caller attribution: library vs game code
    const m = /index\.html:(\d+):/.exec(line);
    if (m) cat = LIB.has(+m[1]) ? 'lib' : 'game';        // inlined minified library sits on very long lines
    else if (/three/.test(line)) cat = 'lib';
    P['rnd_' + cat]++;
    if (P.rnd_callers.length < 12 && !P.rnd_callers.some(c => c[0] === line)) P.rnd_callers.push([line.slice(0, 170), next.slice(0, 120)]);
    return rnd();
  };
  if (window.crypto && crypto.getRandomValues) {
    const gr = crypto.getRandomValues.bind(crypto);
    crypto.getRandomValues = function (a) { P.rnd_crypto++; a.forEach((_, i) => a[i] = Math.floor(rnd() * 4294967296)); return a; };
  }
  const _realPerfNow = performance.now.bind(performance);
  // Lock window.__arena_real_now as non-writable/non-configurable so page code cannot forge wall-clock time.
  _lockProp('__arena_real_now', Object.freeze(() => _realPerfNow()));
  performance.now = function () { P.perf_now_calls++; return P.virt; };
  Date.now = function () { P.date_now_calls++; return 1700000000000 + P.virt; };
  let rafQueue = new Map(), rafId = 0, timers = [], timerId = 0;
  window.requestAnimationFrame = cb => { rafQueue.set(++rafId, cb); return rafId; };
  window.cancelAnimationFrame = id => { rafQueue.delete(id); };
  window.setTimeout = (fn, ms = 0, ...args) => { const id = ++timerId; timers.push({id, at: P.virt + Math.max(0, +ms || 0), fn, args, every: null}); P.timers++; return id; };
  window.setInterval = (fn, ms = 0, ...args) => { const id = ++timerId; timers.push({id, at: P.virt + Math.max(0, +ms || 0), fn, args, every: Math.max(1, +ms || 1)}); P.timers++; return id; };
  window.clearTimeout = window.clearInterval = id => { timers = timers.filter(t => t.id !== id); };
  const _stepFn = Object.freeze((frames = 1) => {
    const out = [];
    for (let f = 0; f < frames; f++) {
      P.virt += STEP;
      const due = timers.filter(t => t.at <= P.virt).sort((a, b) => a.at - b.at || a.id - b.id);
      for (const t of due) {
        if (t.every) t.at += t.every; else timers = timers.filter(x => x.id !== t.id);
        try { t.fn(...t.args); } catch (e) { out.push('timer-error: ' + e); }
      }
      const cbs = [...rafQueue.values()]; rafQueue.clear();
      for (const cb of cbs) { try { cb(P.virt); } catch (e) { out.push('raf-error: ' + e); } }
      P.steps++;
    }
    return out;
  });
  _lockProp('__step', _stepFn);
  // Lightweight read-only WebAudio observer (never alters sound playback) so headless
  // audio checks can verify oscillators/buffer sources, gain/volume ramps, and mute/suspend state.
  try {
    const aLog = [];
    _lockProp('__arena_audio_log', aLog);
    const pushAudio = (ev) => {
      if (aLog.length >= 120) aLog.shift();
      aLog.push({frame: P.steps, virt_ms: Math.round(P.virt), ...ev});
    };
    if (window.AudioScheduledSourceNode && AudioScheduledSourceNode.prototype && AudioScheduledSourceNode.prototype.start) {
      const _origStart = AudioScheduledSourceNode.prototype.start;
      AudioScheduledSourceNode.prototype.start = function (...args) {
        try {
          pushAudio({
            ev: 'start',
            node: this.constructor ? this.constructor.name : 'AudioSource',
            type: typeof this.type === 'string' ? this.type : undefined,
            freq: (this.frequency && typeof this.frequency.value === 'number') ? Math.round(this.frequency.value * 10) / 10 : undefined,
          });
        } catch (_) {}
        return _origStart.apply(this, args);
      };
    }
    const BaseCtx = window.AudioContext || window.webkitAudioContext;
    if (BaseCtx && BaseCtx.prototype) {
      if (BaseCtx.prototype.suspend) {
        const _origSusp = BaseCtx.prototype.suspend;
        BaseCtx.prototype.suspend = function (...args) {
          try { pushAudio({ev: 'ctx_suspend'}); } catch (_) {}
          return _origSusp.apply(this, args);
        };
      }
      if (BaseCtx.prototype.resume) {
        const _origRes = BaseCtx.prototype.resume;
        BaseCtx.prototype.resume = function (...args) {
          try { pushAudio({ev: 'ctx_resume'}); } catch (_) {}
          return _origRes.apply(this, args);
        };
      }
      if (BaseCtx.prototype.createGain) {
        const _origGain = BaseCtx.prototype.createGain;
        BaseCtx.prototype.createGain = function (...args) {
          const gn = _origGain.apply(this, args);
          try {
            if (gn && gn.gain) {
              for (const mName of ['setValueAtTime', 'linearRampToValueAtTime', 'exponentialRampToValueAtTime', 'setTargetAtTime']) {
                if (typeof gn.gain[mName] === 'function') {
                  const _origM = gn.gain[mName].bind(gn.gain);
                  gn.gain[mName] = function (val, ...rest) {
                    try { pushAudio({ev: 'gain_' + mName, gain: Math.round((+val || 0) * 10000) / 10000}); } catch (_) {}
                    return _origM(val, ...rest);
                  };
                }
              }
              const valDesc = window.AudioParam && AudioParam.prototype
                ? Object.getOwnPropertyDescriptor(AudioParam.prototype, 'value')
                : null;
              if (valDesc && valDesc.get && valDesc.set) {
                try {
                  Object.defineProperty(gn.gain, 'value', {
                    configurable: true,
                    enumerable: true,
                    get() { return valDesc.get.call(this); },
                    set(v) {
                      try { pushAudio({ev: 'gain_value', gain: Math.round((+v || 0) * 10000) / 10000}); } catch (_) {}
                      return valDesc.set.call(this, v);
                    }
                  });
                } catch (_) {}
              }
            }
          } catch (_) {}
          return gn;
        };
      }
    }
  } catch (_) {}
})();
})();
