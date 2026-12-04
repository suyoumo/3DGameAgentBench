// Deterministic stepped clock: the page only advances when the host calls window.__step(n).
// Installed with add_init_script BEFORE any page script runs.
(() => {
(() => {
  const STEP = 1000 / 60;
  const LIB = new Set([]);
  const P = window.__det = {virt: 0, rnd_lib: 0, rnd_game: 0, rnd_other: 0, rnd_crypto: 0, rnd_callers: [], steps: 0,
                            perf_now_calls: 0, date_now_calls: 0, timers: 0, event_timestamp_reads: 0, errors: []};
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
  window.__arena_real_now = () => _realPerfNow();
  performance.now = function () { P.perf_now_calls++; return P.virt; };
  Date.now = function () { P.date_now_calls++; return 1700000000000 + P.virt; };
  let rafQueue = new Map(), rafId = 0, timers = [], timerId = 0;
  window.requestAnimationFrame = cb => { rafQueue.set(++rafId, cb); return rafId; };
  window.cancelAnimationFrame = id => { rafQueue.delete(id); };
  window.setTimeout = (fn, ms = 0, ...args) => { const id = ++timerId; timers.push({id, at: P.virt + Math.max(0, +ms || 0), fn, args, every: null}); P.timers++; return id; };
  window.setInterval = (fn, ms = 0, ...args) => { const id = ++timerId; timers.push({id, at: P.virt + Math.max(0, +ms || 0), fn, args, every: Math.max(1, +ms || 1)}); P.timers++; return id; };
  window.clearTimeout = window.clearInterval = id => { timers = timers.filter(t => t.id !== id); };
  window.__step = (frames = 1) => {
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
  };
  // Lightweight read-only WebAudio observer (never alters sound playback) so headless
  // audio checks can verify whether oscillators/buffer sources actually started.
  try {
    const aLog = window.__arena_audio_log = [];
    const pushAudio = (ev) => {
      if (aLog.length >= 40) aLog.shift();
      aLog.push({frame: P.steps, virt_ms: Math.round(P.virt), ...ev});
    };
    if (window.AudioScheduledSourceNode && AudioScheduledSourceNode.prototype && AudioScheduledSourceNode.prototype.start) {
      const _origStart = AudioScheduledSourceNode.prototype.start;
      AudioScheduledSourceNode.prototype.start = function (...args) {
        try {
          pushAudio({
            node: this.constructor ? this.constructor.name : 'AudioSource',
            type: typeof this.type === 'string' ? this.type : undefined,
            freq: (this.frequency && typeof this.frequency.value === 'number') ? Math.round(this.frequency.value * 10) / 10 : undefined,
          });
        } catch (_) {}
        return _origStart.apply(this, args);
      };
    }
  } catch (_) {}
})();
})();
