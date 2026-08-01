/**
 * HUD, minimap, loading screen and modals — all DOM, no canvas text.
 *
 * Canvas text is the usual way to draw a HUD in a three.js game and it is the wrong one: it is
 * blurry on a 2× display unless you manage the backing scale yourself, it cannot be selected or
 * read by a screen reader, and every layout change means re-measuring glyphs. DOM over the canvas
 * is crisp at any DPI for free, animates on the compositor, and lets the stylesheet below carry the
 * visual identity of all three games at once.
 *
 * The one exception is the minimap, which is genuinely a per-frame raster and belongs on a canvas.
 */
import { THREE } from './boot.js';

const STYLE_ID = 'arena-ui-styles';
const _p = new THREE.Vector3();

/**
 * Inject the shared stylesheet once and set the accent colour.
 *
 * Idempotent, so every class can call it defensively in its constructor and a game that creates a
 * loading screen, a HUD and three modals still ends up with exactly one `<style>`.
 */
export function injectStyles(accent = '#7dd3fc') {
  document.documentElement.style.setProperty('--accent', accent);
  if (document.getElementById(STYLE_ID)) return;
  const el = document.createElement('style');
  el.id = STYLE_ID;
  el.textContent = CSS;
  document.head.appendChild(el);
}

const CSS = /* css */`
:root {
  --accent: #7dd3fc;
  --ui-font: -apple-system, BlinkMacSystemFont, 'Inter', 'Segoe UI', system-ui, sans-serif;
  --ui-mono: ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Consolas, monospace;
  --panel: rgba(10, 13, 18, 0.62);
  --panel-solid: rgba(10, 13, 18, 0.94);
  --hair: rgba(255, 255, 255, 0.09);
  --ink: rgba(255, 255, 255, 0.94);
  --ink-dim: rgba(255, 255, 255, 0.55);
}
.arena-hud, .arena-overlay {
  position: fixed; inset: 0; font-family: var(--ui-font);
  color: var(--ink); -webkit-font-smoothing: antialiased; user-select: none;
}
.arena-hud { pointer-events: none; z-index: 10; overflow: hidden; }
.arena-hud * { box-sizing: border-box; }

/* Panels and text ---------------------------------------------------------------------------- */
.arena-el { position: absolute; }
.arena-panel {
  background: var(--panel); backdrop-filter: blur(14px) saturate(1.25);
  -webkit-backdrop-filter: blur(14px) saturate(1.25);
  border: 1px solid var(--hair); border-radius: 12px; padding: 10px 13px;
  box-shadow: 0 8px 28px rgba(0, 0, 0, 0.42), inset 0 1px 0 rgba(255, 255, 255, 0.055);
  font-size: 13px; line-height: 1.45;
}
.arena-text { text-shadow: 0 1px 3px rgba(0, 0, 0, 0.85); letter-spacing: 0.01em; }
.arena-mono { font-family: var(--ui-mono); font-variant-numeric: tabular-nums; letter-spacing: 0; }
.arena-label {
  font-size: 10px; font-weight: 650; letter-spacing: 0.13em; text-transform: uppercase;
  color: var(--ink-dim);
}
.arena-accent { color: var(--accent); }
.arena-big { font-size: 38px; font-weight: 700; letter-spacing: -0.02em; }

/* Bars -------------------------------------------------------------------------------------- */
.arena-bar {
  position: absolute; border-radius: 999px; overflow: hidden;
  background: rgba(255, 255, 255, 0.11);
  box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.32), 0 1px 2px rgba(0, 0, 0, 0.4);
}
.arena-bar > i {
  display: block; height: 100%; width: 0%; border-radius: 999px;
  background: var(--accent);
  transition: width 120ms linear, background-color 220ms ease;
}
.arena-bar.seg { background: none; box-shadow: none; display: flex; gap: 3px; overflow: visible; }
.arena-bar.seg > s {
  flex: 1; height: 100%; border-radius: 2px; background: rgba(255, 255, 255, 0.14);
  box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.3);
  transition: background-color 110ms linear;
}
.arena-bar.seg > s.on { background: var(--accent); }
.arena-bar-label {
  position: absolute; bottom: calc(100% + 4px); left: 0;
  font-size: 10px; font-weight: 650; letter-spacing: 0.12em; text-transform: uppercase;
  color: var(--ink-dim); text-shadow: 0 1px 3px rgba(0, 0, 0, 0.85);
}

/* Crosshair --------------------------------------------------------------------------------- */
.arena-cross { position: absolute; left: 50%; top: 50%; width: 0; height: 0; }
.arena-cross > b {
  position: absolute; background: #fff; border-radius: 1px;
  box-shadow: 0 0 2px rgba(0, 0, 0, 0.9);
  transition: transform 70ms ease-out;
}
.arena-cross > u {
  position: absolute; border-radius: 50%; background: #fff;
  box-shadow: 0 0 2px rgba(0, 0, 0, 0.9);
}
.arena-cross.hit > b { background: #ff5a5a; }
.arena-hitmark { position: absolute; left: 50%; top: 50%; width: 0; height: 0; }
.arena-hitmark > b {
  position: absolute; width: 12px; height: 2px; border-radius: 1px;
  background: #fff; box-shadow: 0 0 3px rgba(0, 0, 0, 0.9);
  animation: arena-hit 260ms ease-out forwards;
}
.arena-hitmark.crit > b { background: #ffd166; height: 3px; width: 15px; }
@keyframes arena-hit {
  0% { opacity: 0; transform: var(--t) scale(0.4); }
  22% { opacity: 1; transform: var(--t) scale(1); }
  100% { opacity: 0; transform: var(--t) scale(1.5); }
}

/* Damage direction + low-health vignette ----------------------------------------------------- */
.arena-dmg {
  position: absolute; left: 50%; top: 50%; width: 62vmin; height: 62vmin;
  margin: -31vmin 0 0 -31vmin; border-radius: 50%; pointer-events: none;
  background: conic-gradient(from -22deg,
    rgba(255, 40, 40, 0.85), rgba(255, 40, 40, 0.12) 24deg, transparent 44deg);
  -webkit-mask: radial-gradient(circle, transparent 58%, #000 82%, transparent 100%);
  mask: radial-gradient(circle, transparent 58%, #000 82%, transparent 100%);
  animation: arena-dmg 780ms ease-out forwards;
}
@keyframes arena-dmg {
  0% { opacity: 0; } 12% { opacity: 1; } 100% { opacity: 0; }
}
.arena-vig {
  position: absolute; inset: 0; opacity: 0; transition: opacity 260ms ease;
  background: radial-gradient(ellipse at center,
    transparent 38%, rgba(150, 0, 0, 0.42) 78%, rgba(120, 0, 0, 0.72) 100%);
}

/* Killfeed / toasts / banners ---------------------------------------------------------------- */
.arena-feed {
  position: absolute; top: 14px; right: 14px; display: flex; flex-direction: column;
  align-items: flex-end; gap: 5px; max-width: 44vw;
}
.arena-feed > div {
  background: var(--panel); backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px);
  border: 1px solid var(--hair); border-left: 2px solid var(--accent);
  border-radius: 7px; padding: 5px 9px; font-size: 12.5px; font-weight: 550;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.8);
  animation: arena-slide-in 220ms cubic-bezier(0.2, 0.9, 0.3, 1);
}
.arena-feed > div.out { animation: arena-fade-out 300ms ease forwards; }
@keyframes arena-slide-in {
  from { opacity: 0; transform: translateX(24px); } to { opacity: 1; transform: none; }
}
@keyframes arena-fade-out { to { opacity: 0; transform: translateX(18px); } }

.arena-toasts {
  position: absolute; left: 50%; bottom: 13%; transform: translateX(-50%);
  display: flex; flex-direction: column; align-items: center; gap: 7px;
}
.arena-toasts > div {
  background: var(--panel); backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px);
  border: 1px solid var(--hair); border-radius: 999px; padding: 7px 16px;
  font-size: 13px; font-weight: 600; white-space: nowrap;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.8);
  animation: arena-rise 240ms cubic-bezier(0.2, 0.9, 0.3, 1);
}
.arena-toasts > div.big { font-size: 17px; padding: 10px 22px; }
.arena-toasts > div.out { animation: arena-fade-out 280ms ease forwards; }
@keyframes arena-rise {
  from { opacity: 0; transform: translateY(14px) scale(0.96); } to { opacity: 1; transform: none; }
}

.arena-banner {
  position: absolute; left: 50%; top: 34%; transform: translate(-50%, -50%);
  text-align: center; font-size: clamp(30px, 6.2vw, 76px); font-weight: 800;
  letter-spacing: -0.025em; line-height: 1.05;
  text-shadow: 0 4px 26px rgba(0, 0, 0, 0.85), 0 1px 0 rgba(0, 0, 0, 0.6);
  animation: arena-banner 420ms cubic-bezier(0.15, 1.2, 0.3, 1);
}
.arena-banner small {
  display: block; font-size: 0.3em; font-weight: 650; letter-spacing: 0.16em;
  text-transform: uppercase; color: var(--ink-dim); margin-top: 0.5em;
}
.arena-banner.out { animation: arena-banner-out 420ms ease forwards; }
@keyframes arena-banner {
  from { opacity: 0; transform: translate(-50%, -50%) scale(1.22); }
  to { opacity: 1; transform: translate(-50%, -50%) scale(1); }
}
@keyframes arena-banner-out {
  to { opacity: 0; transform: translate(-50%, -50%) scale(0.94); }
}

/* World markers ----------------------------------------------------------------------------- */
.arena-marker {
  position: absolute; transform: translate(-50%, -50%); white-space: nowrap;
  font-size: 11.5px; font-weight: 650; letter-spacing: 0.02em;
  text-shadow: 0 1px 3px rgba(0, 0, 0, 0.95); will-change: transform, opacity;
}
.arena-marker .dist { font-family: var(--ui-mono); opacity: 0.65; font-weight: 500; }

/* Minimap ----------------------------------------------------------------------------------- */
.arena-minimap {
  position: absolute; border: 1px solid var(--hair);
  background: rgba(8, 11, 15, 0.58); backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  box-shadow: 0 8px 26px rgba(0, 0, 0, 0.5), inset 0 1px 0 rgba(255, 255, 255, 0.06);
  overflow: hidden;
}
.arena-minimap.circ { border-radius: 50%; }
.arena-minimap.rect { border-radius: 12px; }
.arena-minimap canvas { display: block; width: 100%; height: 100%; }

/* Loading screen ---------------------------------------------------------------------------- */
.arena-loading {
  position: fixed; inset: 0; z-index: 60; display: flex; flex-direction: column;
  align-items: center; justify-content: center; gap: 18px;
  background: radial-gradient(ellipse at 50% 42%, #131a24 0%, #080a0e 62%, #05070a 100%);
  font-family: var(--ui-font); color: var(--ink); transition: opacity 380ms ease;
}
.arena-loading h1 {
  margin: 0; font-size: clamp(28px, 5.4vw, 62px); font-weight: 800; letter-spacing: -0.03em;
  text-align: center;
}
.arena-loading .sub {
  margin: -10px 0 6px; font-size: 12px; font-weight: 650; letter-spacing: 0.22em;
  text-transform: uppercase; color: var(--ink-dim); text-align: center;
}
.arena-loading .track {
  width: min(420px, 74vw); height: 4px; border-radius: 999px;
  background: rgba(255, 255, 255, 0.1); overflow: hidden;
}
.arena-loading .track > i {
  display: block; height: 100%; width: 0%; border-radius: 999px;
  background: linear-gradient(90deg, var(--accent), #fff);
  transition: width 200ms ease;
}
.arena-loading .status {
  font-family: var(--ui-mono); font-size: 11.5px; color: var(--ink-dim);
  min-height: 1.3em; text-align: center;
}
.arena-loading .tip {
  position: absolute; bottom: 8%; max-width: min(560px, 82vw); text-align: center;
  font-size: 13px; line-height: 1.6; color: var(--ink-dim);
  transition: opacity 420ms ease;
}
.arena-loading .tip b { color: var(--accent); font-weight: 650; }
.arena-loading.err .track > i { background: #ff5a5a; }
.arena-loading .err-msg {
  max-width: min(620px, 84vw); font-family: var(--ui-mono); font-size: 12px;
  color: #ff8f8f; text-align: center; white-space: pre-wrap;
}

/* Modal screens ----------------------------------------------------------------------------- */
.arena-overlay {
  z-index: 50; display: flex; align-items: center; justify-content: center;
  background: rgba(4, 6, 9, 0.66); backdrop-filter: blur(7px);
  -webkit-backdrop-filter: blur(7px); animation: arena-fade-in 180ms ease;
}
@keyframes arena-fade-in { from { opacity: 0; } to { opacity: 1; } }
.arena-modal {
  min-width: min(460px, 88vw); max-width: min(700px, 92vw);
  max-height: 86vh; overflow-y: auto;
  background: var(--panel-solid); border: 1px solid var(--hair); border-radius: 18px;
  padding: 26px 28px; box-shadow: 0 30px 90px rgba(0, 0, 0, 0.6);
  animation: arena-pop 220ms cubic-bezier(0.2, 1.05, 0.35, 1);
}
@keyframes arena-pop {
  from { opacity: 0; transform: translateY(14px) scale(0.975); } to { opacity: 1; transform: none; }
}
.arena-modal h2 {
  margin: 0 0 4px; font-size: 26px; font-weight: 800; letter-spacing: -0.025em;
}
.arena-modal .body { font-size: 13.5px; line-height: 1.65; color: rgba(255, 255, 255, 0.78); }
.arena-modal .body b, .arena-modal .body strong { color: var(--ink); font-weight: 650; }
.arena-modal .body kbd {
  display: inline-block; min-width: 1.5em; padding: 2px 6px; margin: 0 1px;
  font-family: var(--ui-mono); font-size: 11px; text-align: center;
  background: rgba(255, 255, 255, 0.09); border: 1px solid var(--hair);
  border-bottom-width: 2px; border-radius: 5px; color: var(--ink);
}
.arena-modal .body table { width: 100%; border-collapse: collapse; margin: 8px 0; }
.arena-modal .body td { padding: 4px 0; vertical-align: top; }
.arena-modal .body td:first-child { width: 34%; white-space: nowrap; }
.arena-modal .rows { display: grid; gap: 7px; margin: 14px 0 2px; }
.arena-modal .row {
  display: flex; justify-content: space-between; align-items: baseline; gap: 12px;
  padding: 8px 11px; border-radius: 9px; background: rgba(255, 255, 255, 0.045);
  font-size: 13px;
}
.arena-modal .row .v { font-family: var(--ui-mono); font-variant-numeric: tabular-nums; }
.arena-modal .row.hi { background: color-mix(in srgb, var(--accent) 16%, transparent); }
.arena-actions { display: flex; gap: 9px; margin-top: 20px; flex-wrap: wrap; }
.arena-btn {
  flex: 1 1 auto; min-width: 116px; padding: 11px 18px; border-radius: 11px; cursor: pointer;
  font-family: inherit; font-size: 13.5px; font-weight: 650; letter-spacing: 0.01em;
  color: var(--ink); background: rgba(255, 255, 255, 0.07);
  border: 1px solid var(--hair); transition: background-color 130ms ease, transform 90ms ease;
}
.arena-btn:hover { background: rgba(255, 255, 255, 0.13); }
.arena-btn:active { transform: translateY(1px); }
.arena-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.arena-btn.primary {
  background: var(--accent); border-color: transparent; color: #06121a; font-weight: 750;
}
.arena-btn.primary:hover { filter: brightness(1.1); }
.arena-btn .k {
  display: inline-block; margin-left: 7px; opacity: 0.55; font-family: var(--ui-mono);
  font-size: 11px;
}
`;

const ANCHORS = {
  tl: 'left top', tr: 'right top', bl: 'left bottom', br: 'right bottom',
  tc: 'center top', bc: 'center bottom', cc: 'center center',
  cl: 'left center', cr: 'right center',
};

/** Place an absolutely-positioned element by anchor + inset, keeping transforms composable. */
function applyAnchor(el, anchor, x, y) {
  const [h, v] = (ANCHORS[anchor] ?? ANCHORS.tl).split(' ');
  el.style.left = el.style.right = el.style.top = el.style.bottom = '';
  let tx = '', ty = '';
  if (h === 'left') el.style.left = `${x}px`;
  else if (h === 'right') el.style.right = `${x}px`;
  else { el.style.left = '50%'; el.style.marginLeft = `${x}px`; tx = '-50%'; }
  if (v === 'top') el.style.top = `${y}px`;
  else if (v === 'bottom') el.style.bottom = `${y}px`;
  else { el.style.top = '50%'; el.style.marginTop = `${y}px`; ty = '-50%'; }
  el.style.transform = tx || ty ? `translate(${tx || '0'}, ${ty || '0'})` : '';
}

export class HUD {
  /**
   * @param {object} [opts]
   * @param {string} [opts.accent='#7dd3fc']
   * @param {HTMLElement} [opts.container=document.body]
   */
  constructor(opts = {}) {
    injectStyles(opts.accent ?? '#7dd3fc');
    this.root = document.createElement('div');
    this.root.className = 'arena-hud';
    (opts.container ?? document.body).appendChild(this.root);
    this.#els = new Map();
    this.#markers = new Map();
  }

  #els; #markers;
  #feed = null; #toasts = null; #vig = null; #cross = null; #banner = null;
  #spread = 0; #crossOpts = null; #hitTimer = 0;

  // ---- static elements -------------------------------------------------------------------------

  /** Translucent panel. Returns the element so a game can populate it however it likes. */
  panel(id, {anchor = 'tl', x = 16, y = 16, className = '', html = ''} = {}) {
    const el = this.#make(id, 'div', `arena-el arena-panel arena-text ${className}`);
    applyAnchor(el, anchor, x, y);
    el.innerHTML = html;
    return el;
  }

  text(id, {anchor = 'tl', x = 16, y = 16, size = 14, weight = 500, color, mono = false,
            className = '', html = ''} = {}) {
    const el = this.#make(id, 'div', `arena-el arena-text ${mono ? 'arena-mono' : ''} ${className}`);
    applyAnchor(el, anchor, x, y);
    el.style.fontSize = `${size}px`;
    el.style.fontWeight = String(weight);
    if (color) el.style.color = color;
    el.innerHTML = html;
    return el;
  }

  /** Set text content. Accepts HTML because HUDs are full of tiny spans. */
  set(id, textOrHtml) {
    const el = this.#els.get(id);
    if (el) el.innerHTML = textOrHtml;
  }

  /**
   * Bar. `segments > 0` draws discrete blocks — the right choice for ammo or lives, where the
   * player wants a count they can read without looking.
   * @param {object} opts
   * @param {string|((v:number)=>string)} [opts.color]  may depend on the value
   */
  bar(id, {anchor = 'tl', x = 16, y = 16, width = 180, height = 8, color, label = '',
           segments = 0} = {}) {
    const el = this.#make(id, 'div', `arena-bar ${segments > 0 ? 'seg' : ''}`);
    applyAnchor(el, anchor, x, y);
    el.style.width = `${width}px`;
    el.style.height = `${height}px`;
    el.innerHTML = '';
    if (segments > 0) {
      for (let i = 0; i < segments; i++) el.appendChild(document.createElement('s'));
    } else {
      el.appendChild(document.createElement('i'));
    }
    if (label) {
      const l = document.createElement('div');
      l.className = 'arena-bar-label';
      l.textContent = label;
      el.appendChild(l);
    }
    this.#barMeta.set(id, {segments, color});
    this.setBar(id, 1);
    return el;
  }
  #barMeta = new Map();

  /** @param {number} value 0..1 */
  setBar(id, value) {
    const el = this.#els.get(id);
    const meta = this.#barMeta.get(id);
    if (!el || !meta) return;
    const v = Math.max(0, Math.min(1, value));
    const col = typeof meta.color === 'function' ? meta.color(v) : meta.color;
    if (meta.segments > 0) {
      const on = Math.round(v * meta.segments);
      const kids = el.querySelectorAll('s');
      for (let i = 0; i < kids.length; i++) {
        kids[i].classList.toggle('on', i < on);
        if (col) kids[i].style.background = i < on ? col : '';
      }
    } else {
      const fill = el.querySelector('i');
      if (fill) {
        fill.style.width = `${v * 100}%`;
        if (col) fill.style.background = col;
      }
    }
  }

  // ---- crosshair -------------------------------------------------------------------------------

  /** Four arms plus an optional centre dot; `setSpread` pushes the arms out as accuracy drops. */
  crosshair({color = '#ffffff', thickness = 2, length = 8, gap = 4, dot = true} = {}) {
    const el = this.#cross ?? document.createElement('div');
    el.className = 'arena-cross';
    el.innerHTML = '';
    this.#crossOpts = {color, thickness, length, gap, dot};
    for (let i = 0; i < 4; i++) {
      const b = document.createElement('b');
      b.style.background = color;
      if (i < 2) {
        b.style.width = `${thickness}px`;
        b.style.height = `${length}px`;
        b.style.left = `${-thickness / 2}px`;
        b.style.top = i === 0 ? `${-gap - length}px` : `${gap}px`;
      } else {
        b.style.height = `${thickness}px`;
        b.style.width = `${length}px`;
        b.style.top = `${-thickness / 2}px`;
        b.style.left = i === 2 ? `${-gap - length}px` : `${gap}px`;
      }
      el.appendChild(b);
    }
    if (dot) {
      const u = document.createElement('u');
      const d = Math.max(1.5, thickness - 0.5);
      u.style.width = u.style.height = `${d}px`;
      u.style.left = u.style.top = `${-d / 2}px`;
      u.style.background = color;
      el.appendChild(u);
    }
    if (!this.#cross) { this.#cross = el; this.root.appendChild(el); }
    this.setSpread(this.#spread);
    return el;
  }

  /** @param {number} px extra distance of each arm from centre */
  setSpread(px) {
    this.#spread = Math.max(0, px);
    if (!this.#cross) return;
    const arms = this.#cross.querySelectorAll('b');
    const s = this.#spread;
    if (arms[0]) arms[0].style.transform = `translateY(${-s}px)`;
    if (arms[1]) arms[1].style.transform = `translateY(${s}px)`;
    if (arms[2]) arms[2].style.transform = `translateX(${-s}px)`;
    if (arms[3]) arms[3].style.transform = `translateX(${s}px)`;
  }

  /** The single clearest "you hit them" signal there is. Headshots get their own colour. */
  hitmarker({headshot = false} = {}) {
    const el = document.createElement('div');
    el.className = `arena-hitmark ${headshot ? 'crit' : ''}`;
    const angles = [45, 135, 225, 315];
    for (const a of angles) {
      const b = document.createElement('b');
      const t = `rotate(${a}deg) translateX(7px)`;
      b.style.setProperty('--t', t);
      b.style.transform = t;
      el.appendChild(b);
    }
    this.root.appendChild(el);
    setTimeout(() => el.remove(), 300);
    if (this.#cross) {
      this.#cross.classList.add('hit');
      clearTimeout(this.#hitTimer);
      this.#hitTimer = setTimeout(() => this.#cross?.classList.remove('hit'), 110);
    }
  }

  // ---- damage feedback -------------------------------------------------------------------------

  /**
   * Red arc pointing at the source.
   * @param {number} angleRad 0 = in front of the player, growing clockwise (screen space)
   * @param {number} amount 0..1, scales the opacity
   */
  damageFrom(angleRad, amount = 1) {
    const el = document.createElement('div');
    el.className = 'arena-dmg';
    // The gradient's bright edge sits at the top of the element, so rotating by the angle points it
    // at the attacker. 180° offset because "in front" is up-screen.
    el.style.transform = `rotate(${(angleRad * 180) / Math.PI + 180}deg)`;
    el.style.opacity = String(Math.max(0.25, Math.min(1, amount)));
    this.root.appendChild(el);
    setTimeout(() => el.remove(), 820);
  }

  /** @param {number} intensity 0..1 red edge; drive it from missing health. */
  vignette(intensity) {
    if (!this.#vig) {
      this.#vig = document.createElement('div');
      this.#vig.className = 'arena-vig';
      this.root.insertBefore(this.#vig, this.root.firstChild);
    }
    this.#vig.style.opacity = String(Math.max(0, Math.min(1, intensity)));
  }

  // ---- transient text --------------------------------------------------------------------------

  killfeed(html, {ttl = 5000} = {}) {
    if (!this.#feed) {
      this.#feed = document.createElement('div');
      this.#feed.className = 'arena-feed';
      this.root.appendChild(this.#feed);
    }
    const el = document.createElement('div');
    el.innerHTML = html;
    this.#feed.appendChild(el);
    while (this.#feed.children.length > 6) this.#feed.firstChild.remove();
    setTimeout(() => {
      el.classList.add('out');
      setTimeout(() => el.remove(), 320);
    }, ttl);
    return el;
  }

  toast(html, {ttl = 2200, big = false} = {}) {
    if (!this.#toasts) {
      this.#toasts = document.createElement('div');
      this.#toasts.className = 'arena-toasts';
      this.root.appendChild(this.#toasts);
    }
    const el = document.createElement('div');
    el.className = big ? 'big' : '';
    el.innerHTML = html;
    this.#toasts.appendChild(el);
    while (this.#toasts.children.length > 4) this.#toasts.firstChild.remove();
    setTimeout(() => {
      el.classList.add('out');
      setTimeout(() => el.remove(), 300);
    }, ttl);
    return el;
  }

  /** Centred announcement. `ttl = 0` leaves it up until the next banner or `remove('__banner')`. */
  banner(html, {ttl = 2600, color} = {}) {
    this.#banner?.remove();
    const el = document.createElement('div');
    el.className = 'arena-banner';
    el.innerHTML = html;
    if (color) el.style.color = color;
    this.root.appendChild(el);
    this.#banner = el;
    if (ttl > 0) {
      setTimeout(() => {
        el.classList.add('out');
        setTimeout(() => { el.remove(); if (this.#banner === el) this.#banner = null; }, 440);
      }, ttl);
    }
    return el;
  }
  clearBanner() { this.#banner?.remove(); this.#banner = null; }

  // ---- world markers ---------------------------------------------------------------------------

  /** Screen-space label for a world position: objectives, teammate names, waypoint distance. */
  marker(id, {html = '', color, maxDistance = 400, className = ''} = {}) {
    let m = this.#markers.get(id);
    if (!m) {
      const el = document.createElement('div');
      el.className = `arena-marker ${className}`;
      this.root.appendChild(el);
      m = {el, maxDistance};
      this.#markers.set(id, m);
    }
    m.maxDistance = maxDistance;
    m.el.innerHTML = html;
    if (color) m.el.style.color = color;
    return m.el;
  }

  /**
   * Project and place. Hidden behind the camera and past `maxDistance`, and faded with distance so
   * a screen full of markers still reads.
   */
  updateMarker(id, worldPos, camera) {
    const m = this.#markers.get(id);
    if (!m) return;
    _p.copy(worldPos).project(camera);
    const dist = camera.position.distanceTo(worldPos);
    if (_p.z > 1 || dist > m.maxDistance) { m.el.style.display = 'none'; return; }
    const w = window.innerWidth, h = window.innerHeight;
    m.el.style.display = '';
    m.el.style.transform =
      `translate(-50%,-50%) translate(${(_p.x * 0.5 + 0.5) * w}px, ${(-_p.y * 0.5 + 0.5) * h}px)`;
    m.el.style.opacity = String(Math.max(0.35, 1 - dist / m.maxDistance));
  }

  removeMarker(id) {
    this.#markers.get(id)?.el.remove();
    this.#markers.delete(id);
  }

  // ---- plumbing --------------------------------------------------------------------------------

  #make(id, tag, className) {
    let el = this.#els.get(id);
    if (!el) {
      el = document.createElement(tag);
      this.#els.set(id, el);
      this.root.appendChild(el);
    }
    el.className = className;
    return el;
  }

  get(id) { return this.#els.get(id) ?? null; }
  show(id, visible) {
    const el = this.#els.get(id);
    if (el) el.style.display = visible ? '' : 'none';
  }
  remove(id) {
    this.#els.get(id)?.remove();
    this.#els.delete(id);
    this.#barMeta.delete(id);
  }

  dispose() {
    clearTimeout(this.#hitTimer);
    for (const m of this.#markers.values()) m.el.remove();
    this.#markers.clear();
    this.#els.clear();
    this.#barMeta.clear();
    this.root.remove();
  }
}

// ------------------------------------------------------------------------------------------------
// Minimap
// ------------------------------------------------------------------------------------------------

export class Minimap {
  /**
   * @param {object} [opts]
   * @param {number} [opts.size=190]         widget size in px
   * @param {number} [opts.worldSize=400]    metres the backdrop covers, centred on the origin
   * @param {number} [opts.viewSize]         metres visible at once; defaults to worldSize
   * @param {'radar'|'map'} [opts.mode='radar']  radar rotates so the player faces up
   * @param {boolean} [opts.circular=true]
   * @param {string} [opts.accent]
   * @param {string} [opts.anchor='br'] @param {number} [opts.x=16] @param {number} [opts.y=16]
   * @param {HTMLElement} [opts.container]   defaults to a fixed layer of its own
   */
  constructor(opts = {}) {
    injectStyles(opts.accent);
    this.size = opts.size ?? 190;
    this.worldSize = opts.worldSize ?? 400;
    this.viewSize = opts.viewSize ?? this.worldSize;
    this.mode = opts.mode ?? 'radar';
    this.accent = opts.accent ?? (getComputedStyle(document.documentElement)
      .getPropertyValue('--accent').trim() || '#7dd3fc');

    this.el = document.createElement('div');
    this.el.className = `arena-minimap arena-el ${opts.circular === false ? 'rect' : 'circ'}`;
    this.el.style.width = this.el.style.height = `${this.size}px`;
    applyAnchor(this.el, opts.anchor ?? 'br', opts.x ?? 16, opts.y ?? 16);

    this.canvas = document.createElement('canvas');
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    this.canvas.width = this.canvas.height = Math.round(this.size * dpr);
    this.ctx = this.canvas.getContext('2d');
    this.ctx.scale(dpr, dpr);
    this.el.appendChild(this.canvas);

    const host = opts.container ?? this.#ownLayer();
    host.appendChild(this.el);

    // The backdrop is rasterised once at a resolution independent of the widget, then blitted with
    // a transform each frame. Redrawing 400 buildings per frame would cost more than the 3D scene.
    this.#backRes = 1024;
    this.#back = document.createElement('canvas');
    this.#back.width = this.#back.height = this.#backRes;
    this.#backCtx = this.#back.getContext('2d');
    this.#blips = [];
  }

  #back; #backCtx; #backRes; #blips; #overlayFn = null; #hasBack = false; #layer = null;

  #ownLayer() {
    let layer = document.querySelector('.arena-hud.minimap-layer');
    if (!layer) {
      layer = document.createElement('div');
      layer.className = 'arena-hud minimap-layer';
      document.body.appendChild(layer);
    }
    this.#layer = layer;
    return layer;
  }

  /**
   * Draw the static world once.
   * @param {(ctx:CanvasRenderingContext2D, helpers:{size:number, worldSize:number,
   *          toPx:(x:number,z:number)=>[number,number], scale:number}) => void} fn
   */
  drawBackdrop(fn) {
    const res = this.#backRes;
    const k = res / this.worldSize;
    this.#backCtx.clearRect(0, 0, res, res);
    fn(this.#backCtx, {
      size: res,
      worldSize: this.worldSize,
      scale: k,
      toPx: (x, z) => [(x + this.worldSize / 2) * k, (z + this.worldSize / 2) * k],
    });
    this.#hasBack = true;
  }

  /** Per-frame overlay in widget pixels, drawn after the blips. */
  drawOverlay(fn) { this.#overlayFn = fn; }

  /**
   * @param {{position:THREE.Vector3, rotation?:{y:number}}} obj tracked live, no copying
   * @param {object} [opts]
   * @param {string} [opts.color] @param {'dot'|'ring'|'triangle'|'square'|'arrow'} [opts.shape]
   * @param {number} [opts.size=4] @param {string} [opts.label='']
   * @param {boolean} [opts.edge=false] pin to the rim when off-map instead of hiding
   */
  track(obj, {color = '#fff', shape = 'dot', size = 4, label = '', edge = false} = {}) {
    this.#blips.push({obj, color, shape, size, label, edge});
    return obj;
  }
  untrack(obj) {
    const i = this.#blips.findIndex((b) => b.obj === obj);
    if (i >= 0) this.#blips.splice(i, 1);
  }

  setZoom(viewSize) { this.viewSize = Math.max(10, viewSize); }

  /**
   * @param {THREE.Vector3|{x,z}} centerPos
   * @param {number} [yaw] player heading; only used in radar mode
   */
  update(centerPos, yaw = 0) {
    const ctx = this.ctx;
    const S = this.size;
    const half = S / 2;
    const k = S / this.viewSize;                     // widget px per world metre
    const rot = this.mode === 'radar' ? yaw : 0;
    const cos = Math.cos(rot), sin = Math.sin(rot);

    ctx.clearRect(0, 0, S, S);

    if (this.#hasBack) {
      ctx.save();
      ctx.translate(half, half);
      ctx.rotate(rot);
      const scale = (this.worldSize * k) / this.#backRes;
      ctx.scale(scale, scale);
      // Backdrop pixel of the centre position, so the player's location lands on the widget centre.
      const bx = ((centerPos.x + this.worldSize / 2) / this.worldSize) * this.#backRes;
      const bz = ((centerPos.z + this.worldSize / 2) / this.worldSize) * this.#backRes;
      ctx.drawImage(this.#back, -bx, -bz);
      ctx.restore();
    }

    for (const b of this.#blips) {
      const p = b.obj.position ?? b.obj;
      if (!p) continue;
      const dx = (p.x - centerPos.x) * k;
      const dz = (p.z - centerPos.z) * k;
      // Rotate the offsets rather than the canvas, so labels and triangles stay upright.
      let px = dx * cos - dz * sin;
      let py = dx * sin + dz * cos;
      const r = Math.hypot(px, py);
      if (r > half - b.size) {
        if (!b.edge) continue;
        const s = (half - b.size - 1) / r;
        px *= s; py *= s;
      }
      const x = half + px, y = half + py;
      ctx.fillStyle = b.color;
      ctx.strokeStyle = b.color;
      switch (b.shape) {
        case 'ring':
          ctx.lineWidth = 1.7;
          ctx.beginPath();
          ctx.arc(x, y, b.size, 0, Math.PI * 2);
          ctx.stroke();
          break;
        case 'square':
          ctx.fillRect(x - b.size, y - b.size, b.size * 2, b.size * 2);
          break;
        case 'triangle':
        case 'arrow': {
          // Point the marker the way the object faces, in the map's rotated frame.
          const a = (b.obj.rotation?.y ?? 0) - rot;
          ctx.save();
          ctx.translate(x, y);
          ctx.rotate(-a);
          ctx.beginPath();
          ctx.moveTo(0, -b.size * 1.5);
          ctx.lineTo(b.size, b.size);
          ctx.lineTo(0, b.size * 0.45);
          ctx.lineTo(-b.size, b.size);
          ctx.closePath();
          ctx.fill();
          ctx.restore();
          break;
        }
        default:
          ctx.beginPath();
          ctx.arc(x, y, b.size, 0, Math.PI * 2);
          ctx.fill();
      }
      if (b.label) {
        ctx.font = '600 9px ui-monospace, SFMono-Regular, Menlo, monospace';
        ctx.textAlign = 'center';
        ctx.fillStyle = 'rgba(255,255,255,0.85)';
        ctx.fillText(b.label, x, y - b.size - 3);
      }
    }

    if (this.#overlayFn) {
      ctx.save();
      this.#overlayFn(ctx, {size: S, half, scale: k, rot,
                           toPx: (wx, wz) => {
                             const ox = (wx - centerPos.x) * k, oz = (wz - centerPos.z) * k;
                             return [half + ox * cos - oz * sin, half + ox * sin + oz * cos];
                           }});
      ctx.restore();
    }

    // Player chevron, always dead centre and always pointing up.
    ctx.save();
    ctx.translate(half, half);
    ctx.fillStyle = this.accent;
    ctx.strokeStyle = 'rgba(0,0,0,0.6)';
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(0, -7);
    ctx.lineTo(5, 6);
    ctx.lineTo(0, 3);
    ctx.lineTo(-5, 6);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
    ctx.restore();
  }

  /** Repoint the widget without rebuilding it (e.g. moving the map for a cinematic). */
  setAnchor(anchor, x = 16, y = 16) { applyAnchor(this.el, anchor, x, y); }
  show(visible) { this.el.style.display = visible ? '' : 'none'; }

  dispose() {
    this.el.remove();
    this.#blips.length = 0;
    if (this.#layer && !this.#layer.children.length) this.#layer.remove();
  }
}

// ------------------------------------------------------------------------------------------------
// Loading screen
// ------------------------------------------------------------------------------------------------

export class LoadingScreen {
  /**
   * @param {object} [opts]
   * @param {string} [opts.title] @param {string} [opts.subtitle]
   * @param {string[]} [opts.tips] rotated every 4.5 s @param {string} [opts.accent]
   */
  constructor(opts = {}) {
    injectStyles(opts.accent);
    this.el = document.createElement('div');
    this.el.className = 'arena-loading';
    this.el.innerHTML = `
      <h1></h1>
      <div class="sub"></div>
      <div class="track"><i></i></div>
      <div class="status">initialising</div>
      <div class="tip"></div>`;
    this.el.querySelector('h1').textContent = opts.title ?? 'Loading';
    this.el.querySelector('.sub').textContent = opts.subtitle ?? '';
    document.body.appendChild(this.el);

    this.#fill = this.el.querySelector('.track > i');
    this.#status = this.el.querySelector('.status');
    this.#tipEl = this.el.querySelector('.tip');
    this.#tips = opts.tips ?? [];
    if (this.#tips.length) {
      this.#showTip();
      this.#timer = setInterval(() => this.#showTip(), 4500);
    }
  }

  #fill; #status; #tipEl; #tips; #timer = 0; #tipIndex = -1; #failed = false;

  #showTip() {
    this.#tipIndex = (this.#tipIndex + 1) % this.#tips.length;
    this.#tipEl.style.opacity = '0';
    setTimeout(() => {
      this.#tipEl.innerHTML = this.#tips[this.#tipIndex];
      this.#tipEl.style.opacity = '1';
    }, this.#tipIndex === 0 ? 0 : 420);
  }

  /** @param {number} ratio 0..1 @param {string} [label] what is loading right now */
  setProgress(ratio, label = '') {
    if (this.#failed) return;
    this.#fill.style.width = `${Math.max(0, Math.min(1, ratio)) * 100}%`;
    if (label) this.#status.textContent = label;
  }

  /**
   * Fade out and resolve once the element is gone, so the caller can start the loop on a clean
   * frame rather than fighting a fading overlay for the first 400 ms.
   */
  async done() {
    if (this.#failed) return;
    clearInterval(this.#timer);
    this.setProgress(1, 'ready');
    await new Promise((r) => setTimeout(r, 90));
    this.el.style.opacity = '0';
    await new Promise((r) => setTimeout(r, 400));
    this.el.remove();
  }

  /** Leave the screen up with the reason visible — a blank canvas tells the player nothing. */
  fail(message) {
    this.#failed = true;
    clearInterval(this.#timer);
    this.el.classList.add('err');
    this.#status.textContent = 'failed to load';
    this.#tipEl.remove();
    const m = document.createElement('div');
    m.className = 'err-msg';
    m.textContent = String(message?.stack ?? message ?? 'unknown error');
    this.el.appendChild(m);
  }
}

// ------------------------------------------------------------------------------------------------
// Modal
// ------------------------------------------------------------------------------------------------

export class Screen {
  /**
   * @param {object} opts
   * @param {string} opts.title @param {string} [opts.html] @param {string} [opts.accent]
   * @param {Array<{label:string, onClick?:Function, primary?:boolean, key?:string}>} [opts.buttons]
   * @param {boolean} [opts.dismissible=false] Escape closes it
   * @param {Function} [opts.onClose]
   */
  constructor({title, html = '', accent, buttons = [], dismissible = false, onClose} = {}) {
    injectStyles(accent);
    this.dismissible = dismissible;
    this.onClose = onClose ?? null;
    this.#buttons = buttons;

    this.overlay = document.createElement('div');
    this.overlay.className = 'arena-overlay';
    this.overlay.style.display = 'none';

    this.modal = document.createElement('div');
    this.modal.className = 'arena-modal';
    this.modal.setAttribute('role', 'dialog');
    this.modal.setAttribute('aria-modal', 'true');
    this.modal.innerHTML = `<h2></h2><div class="body"></div><div class="arena-actions"></div>`;
    this.modal.querySelector('h2').textContent = title ?? '';
    this.#body = this.modal.querySelector('.body');
    this.#body.innerHTML = html;
    this.#actions = this.modal.querySelector('.arena-actions');
    this.#renderButtons();

    this.overlay.appendChild(this.modal);
    document.body.appendChild(this.overlay);

    // Key shortcuts are captured at the window so they work whether or not a button has focus, and
    // stopped from propagating so the game underneath does not also act on them.
    this.#onKey = (e) => {
      if (!this.#open) return;
      if (e.key === 'Escape' && this.dismissible) { e.stopPropagation(); this.close(); return; }
      const hit = this.#buttons.find(
        (b) => b.key && (b.key.toLowerCase() === e.key.toLowerCase() || b.key === e.code));
      if (hit) {
        e.preventDefault();
        e.stopPropagation();
        this.#fire(hit);
      }
    };
    window.addEventListener('keydown', this.#onKey, true);
  }

  #body; #actions; #buttons; #onKey; #open = false;

  #renderButtons() {
    this.#actions.innerHTML = '';
    for (const b of this.#buttons) {
      const el = document.createElement('button');
      el.className = `arena-btn ${b.primary ? 'primary' : ''}`;
      el.innerHTML = b.key ? `${b.label}<span class="k">${b.key}</span>` : b.label;
      el.addEventListener('click', () => this.#fire(b));
      this.#actions.appendChild(el);
    }
    this.#actions.style.display = this.#buttons.length ? '' : 'none';
  }

  #fire(b) {
    // Close first: most handlers start the game, and a lingering overlay would swallow the pointer
    // lock request that usually follows.
    this.close();
    b.onClick?.();
  }

  setButtons(buttons) {
    this.#buttons = buttons;
    this.#renderButtons();
  }
  setTitle(t) { this.modal.querySelector('h2').textContent = t; }
  setHtml(html) { this.#body.innerHTML = html; }

  open() {
    this.overlay.style.display = '';
    this.#open = true;
    // Focus the primary action so Enter and Space work without touching the mouse.
    const first = this.#actions.querySelector('.primary') ?? this.#actions.querySelector('button');
    first?.focus({preventScroll: true});
    return this;
  }

  close() {
    if (!this.#open) return;
    this.overlay.style.display = 'none';
    this.#open = false;
    this.onClose?.();
  }

  get isOpen() { return this.#open; }

  dispose() {
    window.removeEventListener('keydown', this.#onKey, true);
    this.overlay.remove();
  }
}

// ------------------------------------------------------------------------------------------------
// Formatting
// ------------------------------------------------------------------------------------------------

/** Every HUD number goes through here, so widths stay stable and nothing ever shows `NaN`. */
export const fmt = {
  int(n) { return String(Math.round(Number.isFinite(n) ? n : 0)); },
  /** Speed with no unit — the HUD labels it. Never negative: reverse still reads as speed. */
  kmh(n) { return String(Math.max(0, Math.round(Number.isFinite(n) ? n : 0))); },
  /** `mm:ss`, or `h:mm:ss` past an hour. */
  time(sec) {
    const s = Math.max(0, Math.floor(Number.isFinite(sec) ? sec : 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const ss = s % 60;
    const pad = (v) => String(v).padStart(2, '0');
    return h > 0 ? `${h}:${pad(m)}:${pad(ss)}` : `${pad(m)}:${pad(ss)}`;
  },
  /** `mm:ss.cc` for lap times, where hundredths are the whole point. */
  lap(sec) {
    if (!Number.isFinite(sec) || sec <= 0) return '--:--.--';
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${String(m).padStart(2, '0')}:${s.toFixed(2).padStart(5, '0')}`;
  },
  /** Three characters wherever possible: 999, 1.2k, 15k, 1.2m. */
  compact(n) {
    const v = Number.isFinite(n) ? n : 0;
    const a = Math.abs(v);
    if (a < 1000) return String(Math.round(v));
    if (a < 10000) return `${(v / 1000).toFixed(1)}k`;
    if (a < 1e6) return `${Math.round(v / 1000)}k`;
    return `${(v / 1e6).toFixed(1)}m`;
  },
  /** Signed, for a delta against a best lap or a score change. */
  delta(n, digits = 2) {
    const v = Number.isFinite(n) ? n : 0;
    return `${v >= 0 ? '+' : '−'}${Math.abs(v).toFixed(digits)}`;
  },
};
