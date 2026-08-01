/**
 * Apex Circuit HUD: position, lap, times, drift score, speedo, and a track-map.
 *
 * The lap-time block only redraws when a value changes — timing text that re-renders at 120 Hz is
 * the classic way to burn a millisecond a frame on layout.
 */
import { THREE, HUD, Minimap, fmt } from '../engine/index.js';

export class ApexHUD {
  constructor({track, accent = '#7fd0ff'}) {
    this.hud = new HUD({accent});

    this.hud.panel('race', {anchor: 'tl', x: 16, y: 16, className: 'ax-race', html: `
      <div class="ax-pos"><b id="ax-pos">8</b><span id="ax-pos-suffix">th</span><em>/ 8</em></div>
      <div class="ax-lap">LAP <b id="ax-lap">1</b> / <span id="ax-laps">3</span></div>`});

    this.hud.panel('times', {anchor: 'tr', x: 16, y: 16, className: 'ax-times', html: `
      <div class="ax-time-row"><span>TIME</span><b id="ax-time">0:00.0</b></div>
      <div class="ax-time-row"><span>LAP</span><b id="ax-laptime">0:00.0</b></div>
      <div class="ax-time-row best"><span>BEST</span><b id="ax-best">—</b></div>`});

    this.hud.panel('speedo', {anchor: 'br', x: 16, y: 16, className: 'ax-speedo', html: `
      <div class="ax-speed-row"><b id="ax-kmh">0</b><span>km/h</span><em id="ax-gear">1</em></div>
      <div class="ax-rpm"><i id="ax-rpm"></i></div>`});

    this.hud.panel('drift', {anchor: 'bc', x: 0, y: 130, className: 'ax-drift', html: `
      <div class="ax-drift-score" id="ax-drift-score">0</div>
      <div class="ax-drift-label">DRIFT <span id="ax-drift-combo"></span></div>`});
    this.driftEl = this.hud.get('drift');
    this.driftEl.style.opacity = '0';

    this.countdown = this.hud.text('count', {anchor: 'cc', x: 0, y: -60, className: 'ax-count', html: ''});

    this.minimap = new Minimap({
      size: 176, worldSize: 430, mode: 'map', circular: false,
      accent, anchor: 'bl', x: 16, y: 16,
    });
    this.minimap.drawBackdrop((ctx, {size, toPx}) => {
      ctx.fillStyle = 'rgba(10,14,18,0.85)';
      ctx.fillRect(0, 0, size, size);
      ctx.strokeStyle = 'rgba(190,200,210,0.9)';
      ctx.lineWidth = Math.max(3, size * 0.011);
      ctx.lineCap = ctx.lineJoin = 'round';
      ctx.beginPath();
      for (let i = 0; i <= track.pts.length; i++) {
        const p = track.pts[i % track.pts.length];
        const [x, y] = toPx(p.x, p.z);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
      const [sx, sy] = toPx(track.startPoint.x, track.startPoint.z);
      ctx.fillStyle = '#eee';
      ctx.fillRect(sx - 4, sy - 4, 8, 8);
    });

    this.el = {
      pos: document.getElementById('ax-pos'),
      posSuffix: document.getElementById('ax-pos-suffix'),
      lap: document.getElementById('ax-lap'),
      laps: document.getElementById('ax-laps'),
      time: document.getElementById('ax-time'),
      laptime: document.getElementById('ax-laptime'),
      best: document.getElementById('ax-best'),
      kmh: document.getElementById('ax-kmh'),
      gear: document.getElementById('ax-gear'),
      rpm: document.getElementById('ax-rpm'),
      driftScore: document.getElementById('ax-drift-score'),
      driftCombo: document.getElementById('ax-drift-combo'),
    };
    this.#last = {};
  }

  #last;

  #set(key, value) {
    if (this.#last[key] === value) return;
    this.#last[key] = value;
    this.el[key].textContent = value;
  }

  setRace({position, total, lap, laps}) {
    const suffix = position === 1 ? 'st' : position === 2 ? 'nd' : position === 3 ? 'rd' : 'th';
    this.#set('pos', String(position));
    this.#set('posSuffix', suffix);
    this.#set('lap', String(Math.min(lap, laps)));
    this.#set('laps', String(laps));
  }

  setTimes({race, lap, best}) {
    this.#set('time', fmt.lap ? fmt.lap(race) : fmtTime(race));
    this.#set('laptime', fmtTime(lap));
    this.#set('best', best ? fmtTime(best) : '—');
  }

  setVehicle(v) {
    this.#set('kmh', String(Math.round(v.speedKmh)));
    this.#set('gear', v.gear === -1 ? 'R' : String(Math.max(1, v.gear)));
    const k = (v.rpm - v.params.idle) / (v.params.redline - v.params.idle);
    this.el.rpm.style.width = `${Math.max(0, Math.min(1, k)) * 100}%`;
    this.el.rpm.style.background = k > 0.9 ? '#ff5b4d' : '';
  }

  setDrift(score, combo, active) {
    this.driftEl.style.opacity = active || score > 0 ? '1' : '0';
    this.#set('driftScore', String(Math.round(score)));
    this.#set('driftCombo', combo > 1 ? `×${combo.toFixed(1)}` : '');
    this.driftEl.classList.toggle('hot', active);
  }

  setCountdown(html) {
    if (this.countdown.innerHTML !== html) this.countdown.innerHTML = html;
  }

  track(obj, opts) { return this.minimap.track(obj, opts); }
  update(center) { this.minimap.update(center, 0); }
  toast(html, opts) { this.hud.toast(html, opts); }
  banner(html, opts) { this.hud.banner(html, opts); }

  dispose() {
    this.hud.dispose();
    this.minimap.dispose();
  }
}

function fmtTime(t) {
  if (!t || t < 0) t = 0;
  const m = Math.floor(t / 60);
  const s = t - m * 60;
  return `${m}:${s < 10 ? '0' : ''}${s.toFixed(2)}`;
}
