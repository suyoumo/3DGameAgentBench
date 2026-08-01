/**
 * Los Santos HUD: speedometer, wanted stars, money/mission panel, clock, radar minimap, prompts.
 *
 * All DOM via the engine HUD (styles injected once), except the radar which is the engine Minimap
 * with the city painted into its backdrop once. Blip objects for cops and the mission marker are
 * owned here as {position} wrappers, because the Minimap tracks live object references.
 */
import { THREE, HUD, Minimap, fmt } from '../engine/index.js';

const STAR_ON = '★', STAR_OFF = '☆';

export class LosSantosHUD {
  constructor({city, accent = '#ffd166'}) {
    this.hud = new HUD({accent});

    // Top-left: money + mission.
    this.hud.panel('job', {anchor: 'tl', x: 16, y: 16, className: 'ls-job', html: `
      <div class="ls-money">$<b id="ls-money">0</b></div>
      <div class="ls-mission" id="ls-mission">Drive to the gold ring to pick up work.</div>
      <div class="ls-timer" id="ls-timer"></div>`});

    // Top-right: wanted stars.
    this.hud.text('wanted', {anchor: 'tr', x: 18, y: 16, className: 'ls-wanted', html: starRow(0)});

    // Top-centre: clock + district.
    this.hud.text('clock', {anchor: 'tc', x: 0, y: 14, className: 'ls-clock', html: '18:00 · LOS SANTOS'});

    // Bottom-right: speedo.
    this.hud.panel('speedo', {anchor: 'br', x: 16, y: 16, className: 'ls-speedo', html: `
      <div class="ls-speed-row"><b id="ls-kmh">0</b><span>km/h</span><em id="ls-gear">N</em></div>
      <div class="ls-rpm"><i id="ls-rpm"></i></div>
      <div class="ls-dmg"><i id="ls-dmg"></i></div>`});

    // Bottom-centre: interaction prompt.
    this.prompt = this.hud.text('prompt', {anchor: 'bc', x: 0, y: 96, className: 'ls-prompt', html: ''});

    this.minimap = new Minimap({
      size: 200, worldSize: 620, viewSize: 240, mode: 'radar', circular: true,
      accent, anchor: 'bl', x: 16, y: 16,
    });
    this.minimap.drawBackdrop((ctx, helpers) => city.drawMinimap(ctx, helpers));

    // Blip pool.
    this.copBlips = [];
    this.missionBlip = {position: new THREE.Vector3(0, 0, 1e6)};
    this.minimap.track(this.missionBlip, {color: '#ffd166', shape: 'ring', size: 7, edge: true});

    this.el = {
      money: document.getElementById('ls-money'),
      mission: document.getElementById('ls-mission'),
      timer: document.getElementById('ls-timer'),
      kmh: document.getElementById('ls-kmh'),
      gear: document.getElementById('ls-gear'),
      rpm: document.getElementById('ls-rpm'),
      dmg: document.getElementById('ls-dmg'),
    };
    this.lastStars = -1;
    this.speedoEl = this.hud.get('speedo');
  }

  setPrompt(html) {
    if (this.prompt.innerHTML !== html) this.prompt.innerHTML = html;
  }

  setWanted(stars, heat) {
    if (stars !== this.lastStars) {
      this.hud.set('wanted', starRow(stars));
      this.lastStars = stars;
    }
    const el = this.hud.get('wanted');
    el.classList.toggle('hot', stars > 0);
  }

  setMission(current, fallback) {
    const el = this.el.mission;
    if (current) {
      const o = current.objectives[current.i];
      el.innerHTML = `<b>${current.title}</b> — ${o?.label ?? ''}`;
      this.el.timer.textContent = current.timer !== null && current.timer !== undefined
        ? fmt.time(Math.max(0, current.timer)) : '';
    } else {
      el.innerHTML = fallback;
      this.el.timer.textContent = '';
    }
  }

  setMoney(n) { this.el.money.textContent = n.toLocaleString('en-US'); }

  setClock(hour) {
    const h = Math.floor(hour) % 24;
    const m = Math.floor((hour % 1) * 60);
    this.hud.set('clock',
      `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')} · LOS SANTOS`);
  }

  /** @param {object|null} v the player's Vehicle, or null on foot */
  setVehicle(v) {
    this.speedoEl.style.opacity = v ? '1' : '0.25';
    if (!v) { this.el.kmh.textContent = '0'; this.el.gear.textContent = '—'; return; }
    this.el.kmh.textContent = String(Math.round(v.speedKmh));
    this.el.gear.textContent = v.gear === -1 ? 'R' : v.gear === 0 ? 'N' : String(v.gear);
    const rpmK = (v.rpm - v.params.idle) / (v.params.redline - v.params.idle);
    this.el.rpm.style.width = `${Math.max(0, Math.min(1, rpmK)) * 100}%`;
    this.el.rpm.style.background = rpmK > 0.9 ? '#ff5b4d' : '';
    this.el.dmg.style.width = `${v.health}%`;
    this.el.dmg.style.background = v.health < 30 ? '#ff5b4d' : v.health < 60 ? '#ffc14d' : '';
  }

  /** Sync cop blips to the current cop list (pooled — cops come and go). */
  setCops(positions) {
    while (this.copBlips.length < positions.length) {
      const blip = {position: new THREE.Vector3()};
      this.copBlips.push(blip);
      this.minimap.track(blip, {color: '#5a8dff', shape: 'square', size: 5, edge: true});
    }
    for (let i = 0; i < this.copBlips.length; i++) {
      const p = positions[i];
      if (p) this.copBlips[i].position.set(p.x, 0, p.z);
      else this.copBlips[i].position.set(0, 0, 1e6);      // off-map hides the blip
    }
  }

  setMissionMarker(objective) {
    if (objective) this.missionBlip.position.set(objective.x, 0, objective.z);
    else this.missionBlip.position.set(0, 0, 1e6);
  }

  toast(html, opts) { this.hud.toast(html, opts); }
  banner(html, opts) { this.hud.banner(html, opts); }

  update(playerPos, yaw) {
    this.minimap.update(playerPos, yaw);
  }

  dispose() {
    this.hud.dispose();
    this.minimap.dispose();
  }
}

function starRow(stars) {
  let s = '';
  for (let i = 0; i < 5; i++) {
    s += `<i class="${i < stars ? 'on' : ''}">${i < stars ? STAR_ON : STAR_OFF}</i>`;
  }
  return s;
}
