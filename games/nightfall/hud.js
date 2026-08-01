/**
 * HUD wiring for Operation Nightfall.
 *
 * This file exists so `main.js` never touches the DOM. The rule it follows: the HUD is a *pure
 * function of game state*, refreshed once per frame, with no state of its own except the few things
 * that are genuinely presentational (which panels are expanded, when a flash started). Anything the
 * HUD reads must live on the game, or the two drift and you get a health bar that disagrees with
 * whether you are dead.
 *
 * Layout follows the shooter convention because the convention is good: vitals bottom-left, ammo
 * bottom-right, alive-count top-centre, zone timer under it, minimap top-right, feed top-right under
 * the map. A player who has played anything in this genre knows where to look without being told.
 */
import { THREE, HUD, Minimap, fmt } from '../engine/index.js';
import { WEAPONS } from './weapons.js';

/** Weapon slot glyphs, so the loadout strip reads at a glance rather than needing names. */
const SLOT_KEYS = ['1', '2', '3'];

export class NightfallHUD {
  /**
   * @param {object} opts
   * @param {number} opts.arena   half-extent, for the minimap's world size
   * @param {object} opts.world   the buildArena result, for the minimap backdrop
   */
  constructor({arena, world}) {
    this.hud = new HUD({accent: '#ffb347'});
    this.arena = arena;

    // ---- reticle ----
    // Thin, long arms and a dot: the dot is what you actually aim with at range, the arms are what
    // show you the spread. Orange rather than white because the map is grey and blue.
    // `crosshair()` returns the element and does not register it under an id, so the handle is kept
    // here — hiding it behind a scope needs a direct style write.
    this.crossEl = this.hud.crosshair({color: '#ffcf8a', thickness: 2, length: 7, gap: 5, dot: true});

    // ---- vitals, bottom-left ----
    this.hud.panel('vitals', {anchor: 'bl', x: 22, y: 22, className: 'nf-vitals', html: `
      <div class="nf-hp-row">
        <span class="nf-hp-num" id="nf-hp">100</span>
        <span class="nf-hp-unit">HP</span>
        <span class="nf-armour" id="nf-armour"></span>
      </div>`});
    this.hud.bar('hpbar', {
      anchor: 'bl', x: 22, y: 12, width: 230, height: 7,
      // Colour by value, not by threshold text: the bar going amber then red is the warning.
      color: (v) => (v > 0.6 ? '#5fd38a' : v > 0.28 ? '#ffc14d' : '#ff5b4d'),
    });

    // ---- ammo, bottom-right ----
    this.hud.panel('ammo', {anchor: 'br', x: 22, y: 20, className: 'nf-ammo', html: `
      <div class="nf-gun" id="nf-gun">M9 SIDEARM</div>
      <div class="nf-rounds"><b id="nf-mag">15</b><span id="nf-res">/ 45</span></div>
      <div class="nf-reload" id="nf-reload"><i></i></div>`});

    // ---- loadout strip, above the ammo block ----
    this.hud.panel('slots', {anchor: 'br', x: 22, y: 112, className: 'nf-slots', html: ''});

    // ---- alive count + zone, top-centre ----
    this.hud.panel('status', {anchor: 'tc', x: 0, y: 14, className: 'nf-status', html: `
      <div class="nf-alive"><b id="nf-alive">16</b><span>ALIVE</span></div>
      <div class="nf-zone" id="nf-zone">ZONE HOLDING</div>`});

    // ---- kill counter, top-left ----
    this.hud.panel('score', {anchor: 'tl', x: 22, y: 22, className: 'nf-score', html: `
      <div class="nf-kills"><b id="nf-kills">0</b><span>KILLS</span></div>
      <div class="nf-clock" id="nf-clock">00:00</div>`});

    // ---- prompt line, just under the crosshair ----
    this.hud.text('prompt', {anchor: 'cc', x: 0, y: 74, size: 15, weight: 600,
                             className: 'nf-prompt', html: ''});
    this.hud.show('prompt', false);

    // ---- compass strip, top of screen ----
    this.hud.panel('compass', {anchor: 'tc', x: 0, y: 92, className: 'nf-compass', html: `
      <canvas id="nf-compass-cv" width="1120" height="34"></canvas>`});
    this.#compass = document.getElementById('nf-compass-cv').getContext('2d');

    // ---- minimap ----
    // 'map' mode, not radar: a battle royale needs a *fixed north* so the shrinking circle has a
    // stable position you can remember. A rotating radar makes the zone feel like it is orbiting you.
    this.map = new Minimap({
      size: 208, worldSize: arena * 2 + 24, viewSize: 190, mode: 'map',
      circular: false, accent: '#ffb347', anchor: 'tr', x: 20, y: 20,
    });
    this.#drawMapBackdrop(world);

    this.#els = {
      hp: document.getElementById('nf-hp'),
      armour: document.getElementById('nf-armour'),
      gun: document.getElementById('nf-gun'),
      mag: document.getElementById('nf-mag'),
      res: document.getElementById('nf-res'),
      reload: document.getElementById('nf-reload'),
      alive: document.getElementById('nf-alive'),
      zone: document.getElementById('nf-zone'),
      kills: document.getElementById('nf-kills'),
      clock: document.getElementById('nf-clock'),
      slots: document.querySelector('.nf-slots'),
    };
    this.#cache = {};
  }

  #els; #cache; #compass; #zoneRing = 0;

  /** The minimap's static layer: roads, buildings, the fence. Drawn once. */
  #drawMapBackdrop(world) {
    this.map.drawBackdrop((ctx, {size, toPx, scale}) => {
      ctx.fillStyle = '#12161d';
      ctx.fillRect(0, 0, size, size);

      // The yard footprint, so the playable area is distinguishable from the void outside it.
      const [ax, az] = toPx(-this.arena, -this.arena);
      const [bx, bz] = toPx(this.arena, this.arena);
      ctx.fillStyle = '#1b212b';
      ctx.fillRect(ax, az, bx - ax, bz - az);

      // Roads.
      ctx.strokeStyle = '#333c49';
      ctx.lineCap = 'butt';
      const road = (x1, z1, x2, z2, w) => {
        ctx.lineWidth = w * scale;
        ctx.beginPath();
        const [px, pz] = toPx(x1, z1);
        const [qx, qz] = toPx(x2, z2);
        ctx.moveTo(px, pz); ctx.lineTo(qx, qz);
        ctx.stroke();
      };
      road(0, -this.arena, 0, this.arena, 24);
      road(-this.arena, 0, this.arena, 0, 20);
      road(-95, -105, -95, 45, 15);
      road(95, -35, 95, 115, 15);

      // Buildings, as filled rectangles with a lighter edge.
      for (const b of world.buildings) {
        ctx.save();
        const [cx, cz] = toPx(b.x, b.z);
        ctx.translate(cx, cz);
        ctx.rotate(b.rotY);
        ctx.fillStyle = '#3c4657';
        ctx.strokeStyle = '#59667c';
        ctx.lineWidth = 1.5;
        const w = b.w * scale, d = b.d * scale;
        ctx.fillRect(-w / 2, -d / 2, w, d);
        ctx.strokeRect(-w / 2, -d / 2, w, d);
        ctx.restore();
      }

      // The fence.
      ctx.strokeStyle = '#4b5566';
      ctx.setLineDash([6, 5]);
      ctx.lineWidth = 2;
      ctx.strokeRect(ax, az, bx - ax, bz - az);
      ctx.setLineDash([]);
    });
  }

  /** Track a live object on the minimap. */
  track(obj, opts) { return this.map.track(obj, opts); }
  untrack(obj) { this.map.untrack(obj); }

  /**
   * The whole per-frame refresh.
   * @param {object} g the game — see main.js. Read-only from here.
   */
  update(g) {
    const p = g.player;
    const w = p.weapon;

    // Setting textContent unconditionally every frame is 40-odd DOM writes per second per element,
    // and the browser will happily do the layout work for a string that did not change. Diffing
    // against a cache is four lines and removes all of it.
    this.#txt('hp', Math.max(0, Math.ceil(p.health)));
    this.hud.setBar('hpbar', p.health / p.maxHealth);
    this.#txt('armour', p.armour > 0 ? `+${Math.ceil(p.armour)}` : '');
    this.#txt('gun', w.name.toUpperCase());
    this.#txt('mag', w.ammo);
    this.#txt('res', `/ ${w.reserve}`);
    this.#txt('alive', g.aliveCount);
    this.#txt('kills', p.kills);
    this.#txt('clock', fmt.time(g.elapsed));

    // Reload ring: visible only while reloading, which is when it is the only thing you care about.
    const reloading = w.busy;
    if (reloading !== this.#cache.reloading) {
      this.#els.reload.classList.toggle('on', reloading);
      this.#cache.reloading = reloading;
    }
    if (reloading) {
      this.#els.reload.firstElementChild.style.width = `${w.reloadProgress * 100}%`;
    }

    // Empty-magazine warning on the ammo block, so you know before you pull the trigger.
    const low = w.ammo === 0 ? 'empty' : w.ammo <= w.magSize * 0.25 ? 'low' : '';
    if (low !== this.#cache.low) {
      this.#els.gun.parentElement.dataset.state = low;
      this.#cache.low = low;
    }

    // Crosshair spread, from the weapon's own cone. Converting through the projection means the
    // crosshair is *literally* the bullet cone at 25 m rather than an artistic impression of it.
    const px = coneToPixels(w.cone, g.engine.camera, g.engine.renderer.domElement.clientHeight);
    this.hud.setSpread(THREE.MathUtils.clamp(px, 3, 90));

    // ADS hides the crosshair for scoped weapons: a reticle behind a scope overlay is noise.
    const showCross = !(w.ads > 0.6 && w.spec.adsFov < 40);
    if (showCross !== this.#cache.cross) {
      this.#cache.cross = showCross;
      this.crossEl.style.display = showCross ? '' : 'none';
    }

    this.#updateSlots(g);
    this.#updateZone(g);
    this.#updateCompass(g);

    // Health vignette. Squared so it stays out of the way until you are actually in trouble.
    const miss = 1 - p.health / p.maxHealth;
    this.hud.vignette(miss * miss * 0.9);

    // Minimap: recentre on the player and redraw. Zoom out while the zone is closing so you can see
    // where you are going, in without asking the player to press a key at the worst moment.
    this.map.setZoom(g.zone.closing ? 260 : 190);
    this.map.update(p.position, p.yaw);
    this.#drawZoneOnMap(g);

    // Interaction prompt.
    if (g.prompt !== this.#cache.prompt) {
      this.#cache.prompt = g.prompt;
      this.hud.set('prompt', g.prompt ?? '');
      this.hud.show('prompt', !!g.prompt);
    }
  }

  #txt(key, value) {
    const s = String(value);
    if (this.#cache[key] === s) return;
    this.#cache[key] = s;
    const el = this.#els[key];
    if (el) el.textContent = s;
  }

  /** The three-slot loadout strip. Rebuilt only when the loadout actually changes. */
  #updateSlots(g) {
    const key = g.player.slots.map((s, i) => `${s ? s.id : '-'}${i === g.player.slot ? '*' : ''}`).join('|');
    if (key === this.#cache.slots) return;
    this.#cache.slots = key;
    this.#els.slots.innerHTML = g.player.slots.map((s, i) => `
      <div class="nf-slot ${i === g.player.slot ? 'on' : ''} ${s ? '' : 'empty'}">
        <em>${SLOT_KEYS[i]}</em>
        <span>${s ? WEAPONS[s.id].name.split(' ')[0].toUpperCase() : '—'}</span>
      </div>`).join('');
  }

  #updateZone(g) {
    const z = g.zone;
    let text, cls;
    if (z.state === 'final') { text = 'FINAL CIRCLE'; cls = 'crit'; }
    else if (z.closing) { text = `ZONE CLOSING &nbsp;<b>${fmt.time(Math.max(0, z.timer))}</b>`; cls = 'crit'; }
    else { text = `NEXT ZONE &nbsp;<b>${fmt.time(Math.max(0, z.timer))}</b>`; cls = 'warn'; }
    const out = z.distanceOutside(g.player.position);
    if (out > 0) { text = `OUTSIDE THE ZONE &nbsp;<b>-${z.dps.toFixed(1)}/s</b>`; cls = 'danger'; }
    if (text !== this.#cache.zoneText) {
      this.#cache.zoneText = text;
      this.#els.zone.innerHTML = text;
    }
    if (cls !== this.#cache.zoneCls) {
      this.#cache.zoneCls = cls;
      this.#els.zone.className = `nf-zone ${cls}`;
    }
  }

  /**
   * The zone circles, drawn over the minimap each frame.
   *
   * Two circles, not one: the current boundary as a solid ring, the *next* one as a dashed ring. That
   * dashed circle is the single most useful piece of information in a battle royale HUD — it is the
   * answer to "where do I go", and without it the zone is something that happens to you.
   */
  #drawZoneOnMap(g) {
    const z = g.zone;
    // `toPx` and `scale` come from the minimap: toPx maps world → widget pixels relative to the
    // centre the map was last updated with, and scale is widget px per world metre. Recomputing
    // either here would silently disagree with the backdrop the moment the zoom changes.
    this.map.drawOverlay((ctx, {size, toPx, scale}) => {
      const [cx, cy] = toPx(z.centre.x, z.centre.y);
      ctx.save();
      ctx.lineWidth = 2;
      ctx.strokeStyle = 'rgba(120,190,255,0.95)';
      ctx.beginPath();
      ctx.arc(cx, cy, z.radius * scale, 0, Math.PI * 2);
      ctx.stroke();

      // Shade the doomed ground. Even-odd fill between a screen-sized rect and the circle, so it is
      // one path rather than a clipping dance.
      ctx.fillStyle = 'rgba(50,110,220,0.13)';
      ctx.beginPath();
      ctx.rect(0, 0, size, size);
      ctx.arc(cx, cy, z.radius * scale, 0, Math.PI * 2);
      ctx.fill('evenodd');

      if (z.state === 'warn') {
        const [nx, ny] = toPx(z.nextCentre.x, z.nextCentre.y);
        ctx.setLineDash([5, 4]);
        ctx.strokeStyle = 'rgba(255,255,255,0.9)';
        ctx.beginPath();
        ctx.arc(nx, ny, z.nextRadius * scale, 0, Math.PI * 2);
        ctx.stroke();
        ctx.setLineDash([]);
      }
      ctx.restore();
    });
  }

  /**
   * A compass strip. Cheap, and it fixes the one thing a fixed-north minimap costs you: knowing which
   * way you are facing without looking away from the fight.
   */
  #updateCompass(g) {
    const ctx = this.#compass;
    const w = ctx.canvas.width, h = ctx.canvas.height;
    ctx.clearRect(0, 0, w, h);

    // Our forward is (-sin yaw, -cos yaw), so heading 0 = -Z = north.
    const heading = ((-g.player.yaw * 180) / Math.PI + 360) % 360;
    const span = 120;                    // degrees visible across the strip
    const pxPerDeg = w / span;

    ctx.font = '600 19px ui-monospace, monospace';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    // Walk world bearings on a fixed 15° grid and project each one, rather than walking offsets from
    // the current heading. The other way round — `for (d = -span; d <= span; d += 15)` with
    // `abs = heading + d` — pins the tick grid to the *player* instead of the world, so `abs % 45`
    // is only ever 0 when the heading happens to be an exact multiple of 15° and the strip renders
    // as bare ticks with no N/E/S/W at all. Which is what it did.
    const first = Math.ceil((heading - span) / 15) * 15;
    for (let mark = first; mark <= heading + span; mark += 15) {
      const abs = ((mark % 360) + 360) % 360;
      const delta = mark - heading;
      const x = w / 2 + delta * pxPerDeg;
      if (x < -20 || x > w + 20) continue;
      const major = abs % 90 === 0;
      const label = major ? ({0: 'N', 90: 'E', 180: 'S', 270: 'W'})[abs] : (abs % 45 === 0 ? String(abs) : null);
      const fade = 1 - Math.abs(delta) / span;
      ctx.globalAlpha = 0.25 + fade * 0.75;
      if (label) {
        ctx.fillStyle = major ? '#ffcf8a' : '#9fb0c4';
        ctx.fillText(label, x, h * 0.55);
      } else {
        ctx.fillStyle = '#66748a';
        ctx.fillRect(x - 1, h * 0.30, 2, h * 0.28);
      }
    }
    ctx.globalAlpha = 1;
    // The centre tick, which is what the labels are read against.
    ctx.fillStyle = '#ffb347';
    ctx.beginPath();
    ctx.moveTo(w / 2 - 6, 2); ctx.lineTo(w / 2 + 6, 2); ctx.lineTo(w / 2, 10);
    ctx.fill();
  }

  // ---- events ----------------------------------------------------------------------------------

  hit(headshot) { this.hud.hitmarker({headshot}); }

  /** @param {number} worldAngle bearing of the attacker relative to the player's facing */
  tookDamage(worldAngle, amount) { this.hud.damageFrom(worldAngle, amount); }

  /**
   * Kill feed line. Colours the player's own name so their kills stand out in a busy feed — in a
   * 16-player match most lines are bots killing bots and are pure noise otherwise.
   */
  kill(killerName, victimName, weaponId, {byPlayer = false, headshot = false} = {}) {
    const gun = weaponId ? WEAPONS[weaponId]?.name ?? weaponId : 'the zone';
    this.hud.killfeed(`
      <span class="${byPlayer ? 'nf-you' : ''}">${killerName}</span>
      <em class="${headshot ? 'crit' : ''}">${headshot ? '⌖ ' : ''}${gun}</em>
      <span>${victimName}</span>`, {ttl: byPlayer ? 6500 : 4200});
  }

  toast(html, opts) { this.hud.toast(html, opts); }
  banner(html, opts) { this.hud.banner(html, opts); }

  dispose() {
    this.hud.dispose();
    this.map.dispose();
  }
}

/**
 * Convert a cone half-angle into a pixel radius on screen at the current fov.
 *
 * This is the line that makes the crosshair honest. `tan(cone) / tan(fov/2)` is the cone's extent as
 * a fraction of the half-viewport, at any distance — the distance cancels, which is exactly why a
 * cone is the right model for spread. Multiply by half the viewport height in pixels and the arms sit
 * where the bullets go.
 */
function coneToPixels(cone, camera, viewportHeight) {
  const halfFov = THREE.MathUtils.degToRad(camera.fov) * 0.5;
  return (Math.tan(cone) / Math.tan(halfFov)) * (viewportHeight * 0.5);
}
