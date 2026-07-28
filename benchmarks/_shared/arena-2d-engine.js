/**
 * Arena 2D Engine v1.0 — Pre-built 2D game foundation for Canvas-based game evaluation.
 * Covers: platformer, fighter, beat-em-up, bullet-hell, tower-defense, turn-based RPG.
 *
 * Usage: <script src="/assets/_shared/arena-2d-engine.js"></script>
 * Then: const game = new Arena2D.Game({width:800, height:600}); game.start();
 *
 * Global namespace: window.Arena2D
 */
(function () {
  'use strict';

  // ═══════════════════════════════════════════
  // Vec2 — 2D vector math
  // ═══════════════════════════════════════════
  class Vec2 {
    constructor(x = 0, y = 0) { this.x = x; this.y = y; }
    add(v) { return new Vec2(this.x + v.x, this.y + v.y); }
    sub(v) { return new Vec2(this.x - v.x, this.y - v.y); }
    mul(s) { return new Vec2(this.x * s, this.y * s); }
    len() { return Math.sqrt(this.x * this.x + this.y * this.y); }
    norm() { const l = this.len(); return l > 0 ? this.mul(1 / l) : new Vec2(); }
    dist(v) { return this.sub(v).len(); }
    clone() { return new Vec2(this.x, this.y); }
    set(x, y) { this.x = x; this.y = y; return this; }
    copy(v) { this.x = v.x; this.y = v.y; return this; }
  }

  // ═══════════════════════════════════════════
  // InputManager — keyboard + gamepad
  // ═══════════════════════════════════════════
  class InputManager {
    constructor(canvas) {
      this.keys = {};
      this.justPressed = {};
      this._prev = {};
      this.mouse = { x: 0, y: 0, down: false, clicked: false };
      this._mouseDown = false;
      window.addEventListener('keydown', e => { this.keys[e.code] = true; });
      window.addEventListener('keyup', e => { this.keys[e.code] = false; });
      if (canvas) {
        canvas.addEventListener('mousemove', e => {
          const r = canvas.getBoundingClientRect();
          this.mouse.x = e.clientX - r.left;
          this.mouse.y = e.clientY - r.top;
        });
        canvas.addEventListener('mousedown', () => { this._mouseDown = true; this.mouse.down = true; });
        canvas.addEventListener('mouseup', () => { this._mouseDown = false; this.mouse.down = false; });
      }
    }
    update() {
      for (const k in this.keys) this.justPressed[k] = this.keys[k] && !this._prev[k];
      this._prev = { ...this.keys };
      this.mouse.clicked = this._mouseDown && !this.mouse._prevDown;
      this.mouse._prevDown = this._mouseDown;
    }
    isDown(c) { return !!this.keys[c]; }
    pressed(c) { return !!this.justPressed[c]; }
    get left() { return this.isDown('KeyA') || this.isDown('ArrowLeft'); }
    get right() { return this.isDown('KeyD') || this.isDown('ArrowRight'); }
    get up() { return this.isDown('KeyW') || this.isDown('ArrowUp'); }
    get down() { return this.isDown('KeyS') || this.isDown('ArrowDown'); }
    get jump() { return this.pressed('Space') || this.pressed('KeyW') || this.pressed('ArrowUp'); }
    get attack() { return this.pressed('KeyJ') || this.pressed('KeyZ'); }
    get special() { return this.pressed('KeyK') || this.pressed('KeyX'); }
    get block() { return this.isDown('KeyL') || this.isDown('KeyC'); }
    get interact() { return this.pressed('KeyE'); }
    get pause() { return this.pressed('Escape'); }
    get confirm() { return this.pressed('Enter') || this.pressed('Space'); }
  }

  // ═══════════════════════════════════════════
  // SpriteRenderer — draw shapes/sprites without external images
  // ═══════════════════════════════════════════
  class SpriteRenderer {
    constructor(ctx) { this.ctx = ctx; }
    /** Draw a colored rectangle character (stick figure alternative) */
    drawCharacter(x, y, w, h, color, facing = 1, options = {}) {
      const ctx = this.ctx;
      ctx.save();
      ctx.translate(x, y);
      ctx.scale(facing, 1);
      // Body
      ctx.fillStyle = color;
      ctx.fillRect(-w / 2, -h, w, h);
      // Head
      ctx.beginPath();
      ctx.arc(0, -h - w * 0.4, w * 0.4, 0, Math.PI * 2);
      ctx.fill();
      // Eyes
      ctx.fillStyle = '#fff';
      ctx.fillRect(w * 0.05, -h - w * 0.5, w * 0.15, w * 0.15);
      // Health bar
      if (options.hp !== undefined && options.maxHp) {
        const bw = w * 1.5;
        ctx.fillStyle = '#333';
        ctx.fillRect(-bw / 2, -h - w * 1.2, bw, 4);
        ctx.fillStyle = options.hp / options.maxHp > 0.3 ? '#4f4' : '#f44';
        ctx.fillRect(-bw / 2, -h - w * 1.2, bw * (options.hp / options.maxHp), 4);
      }
      // Name tag
      if (options.name) {
        ctx.fillStyle = '#fff';
        ctx.font = '10px monospace';
        ctx.textAlign = 'center';
        ctx.fillText(options.name, 0, -h - w * 1.4);
      }
      ctx.restore();
    }
    /** Draw a projectile */
    drawBullet(x, y, radius, color) {
      const ctx = this.ctx;
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(x, y, radius, 0, Math.PI * 2);
      ctx.fill();
    }
    /** Draw text with shadow */
    drawText(text, x, y, { size = 16, color = '#fff', align = 'left', shadow = true } = {}) {
      const ctx = this.ctx;
      ctx.font = `${size}px monospace`;
      ctx.textAlign = align;
      if (shadow) { ctx.fillStyle = '#000'; ctx.fillText(text, x + 1, y + 1); }
      ctx.fillStyle = color;
      ctx.fillText(text, x, y);
    }
    /** Draw a rectangle with border */
    drawRect(x, y, w, h, fill, stroke) {
      const ctx = this.ctx;
      if (fill) { ctx.fillStyle = fill; ctx.fillRect(x, y, w, h); }
      if (stroke) { ctx.strokeStyle = stroke; ctx.strokeRect(x, y, w, h); }
    }
    /** Draw a filled circle */
    drawCircle(x, y, r, fill) {
      const ctx = this.ctx;
      ctx.fillStyle = fill;
      ctx.beginPath();
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  // ═══════════════════════════════════════════
  // Physics2D — gravity, AABB collision, platform detection
  // ═══════════════════════════════════════════
  class Physics2D {
    constructor(gravity = 980) { this.gravity = gravity; }
    /** Apply gravity and velocity to an entity */
    applyGravity(entity, dt) {
      entity.vy = (entity.vy || 0) + this.gravity * dt;
    }
    /** Move entity by velocity */
    moveEntity(entity, dt) {
      entity.x += (entity.vx || 0) * dt;
      entity.y += (entity.vy || 0) * dt;
    }
    /** AABB collision check */
    checkAABB(a, b) {
      return a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
    }
    /** Resolve entity vs platform (solid rect). Returns collision info */
    resolvePlatform(entity, platform) {
      if (!this.checkAABB(entity, platform)) return null;
      const overlapX = Math.min(entity.x + entity.w - platform.x, platform.x + platform.w - entity.x);
      const overlapY = Math.min(entity.y + entity.h - platform.y, platform.y + platform.h - entity.y);
      if (overlapX < overlapY) {
        if (entity.x < platform.x) entity.x = platform.x - entity.w;
        else entity.x = platform.x + platform.w;
        entity.vx = 0;
        return 'x';
      } else {
        if (entity.y < platform.y) { entity.y = platform.y - entity.h; entity.vy = 0; entity.grounded = true; return 'top'; }
        else { entity.y = platform.y + platform.h; entity.vy = 0; return 'bottom'; }
      }
    }
    /** Resolve entity vs multiple platforms */
    resolveAllPlatforms(entity, platforms) {
      entity.grounded = false;
      for (const p of platforms) this.resolvePlatform(entity, p);
    }
    /** Distance-based collision */
    checkCircle(a, b, radius) {
      const dx = (a.x + (a.w || 0) / 2) - (b.x + (b.w || 0) / 2);
      const dy = (a.y + (a.h || 0) / 2) - (b.y + (b.h || 0) / 2);
      return Math.sqrt(dx * dx + dy * dy) < radius;
    }
  }

  // ═══════════════════════════════════════════
  // Camera2D — follow, bounds, parallax
  // ═══════════════════════════════════════════
  class Camera2D {
    constructor(viewW, viewH) {
      this.x = 0; this.y = 0;
      this.viewW = viewW; this.viewH = viewH;
      this.target = null;
      this.bounds = null; // {x, y, w, h}
      this.lerp = 5;
    }
    follow(entity) { this.target = entity; }
    setBounds(x, y, w, h) { this.bounds = { x, y, w, h }; }
    update(dt) {
      if (!this.target) return;
      const tx = this.target.x + (this.target.w || 0) / 2 - this.viewW / 2;
      const ty = this.target.y + (this.target.h || 0) / 2 - this.viewH / 2;
      this.x += (tx - this.x) * (1 - Math.exp(-this.lerp * dt));
      this.y += (ty - this.y) * (1 - Math.exp(-this.lerp * dt));
      if (this.bounds) {
        this.x = Math.max(this.bounds.x, Math.min(this.x, this.bounds.x + this.bounds.w - this.viewW));
        this.y = Math.max(this.bounds.y, Math.min(this.y, this.bounds.y + this.bounds.h - this.viewH));
      }
    }
    apply(ctx) { ctx.save(); ctx.translate(-Math.round(this.x), -Math.round(this.y)); }
    restore(ctx) { ctx.restore(); }
    screenToWorld(sx, sy) { return new Vec2(sx + this.x, sy + this.y); }
  }

  // ═══════════════════════════════════════════
  // StateMachine — generic FSM
  // ═══════════════════════════════════════════
  class StateMachine {
    constructor() { this.states = {}; this.current = null; this.prev = null; }
    add(name, { enter, update, exit, draw } = {}) {
      this.states[name] = { enter, update, exit, draw };
    }
    transition(name, data) {
      if (this.current && this.states[this.current]?.exit) this.states[this.current].exit(data);
      this.prev = this.current;
      this.current = name;
      if (this.states[name]?.enter) this.states[name].enter(data);
    }
    update(dt, ctx) { if (this.states[this.current]?.update) this.states[this.current].update(dt, ctx); }
    draw(ctx) { if (this.states[this.current]?.draw) this.states[this.current].draw(ctx); }
  }

  // ═══════════════════════════════════════════
  // AnimationPlayer — frame-based sprite animation
  // ═══════════════════════════════════════════
  class AnimationPlayer {
    constructor() { this.anims = {}; this.current = null; this.frame = 0; this.timer = 0; this.speed = 10; }
    add(name, frameCount, speed = 10, loop = true) {
      this.anims[name] = { frameCount, speed, loop };
    }
    play(name) {
      if (this.current === name) return;
      this.current = name;
      this.frame = 0;
      this.timer = 0;
    }
    update(dt) {
      if (!this.current || !this.anims[this.current]) return;
      const anim = this.anims[this.current];
      this.timer += dt;
      if (this.timer >= 1 / anim.speed) {
        this.timer = 0;
        this.frame++;
        if (this.frame >= anim.frameCount) {
          if (anim.loop) this.frame = 0;
          else this.frame = anim.frameCount - 1;
        }
      }
    }
    get frameIndex() { return this.frame; }
  }

  // ═══════════════════════════════════════════
  // ParticleSystem — visual effects
  // ═══════════════════════════════════════════
  class ParticleSystem {
    constructor() { this.particles = []; }
    emit(x, y, count, { color = '#ff0', speed = 100, life = 0.5, size = 3, gravity = 0 } = {}) {
      for (let i = 0; i < count; i++) {
        const angle = Math.random() * Math.PI * 2;
        const spd = speed * (0.5 + Math.random() * 0.5);
        this.particles.push({
          x, y, vx: Math.cos(angle) * spd, vy: Math.sin(angle) * spd,
          life, maxLife: life, size: size * (0.5 + Math.random()), color, gravity
        });
      }
    }
    update(dt) {
      for (let i = this.particles.length - 1; i >= 0; i--) {
        const p = this.particles[i];
        p.x += p.vx * dt;
        p.y += p.vy * dt;
        p.vy += p.gravity * dt;
        p.life -= dt;
        if (p.life <= 0) this.particles.splice(i, 1);
      }
    }
    draw(ctx) {
      for (const p of this.particles) {
        ctx.globalAlpha = p.life / p.maxLife;
        ctx.fillStyle = p.color;
        ctx.fillRect(p.x - p.size / 2, p.y - p.size / 2, p.size, p.size);
      }
      ctx.globalAlpha = 1;
    }
  }

  // ═══════════════════════════════════════════
  // ProjectileSystem — bullets, missiles, spells
  // ═══════════════════════════════════════════
  class ProjectileSystem {
    constructor() { this.projectiles = []; }
    spawn(x, y, vx, vy, { damage = 10, radius = 4, color = '#ff0', owner = null, lifetime = 5, pierce = false, type = 'bullet' } = {}) {
      this.projectiles.push({ x, y, vx, vy, damage, radius, color, owner, lifetime, age: 0, pierce, type, alive: true });
    }
    /** Spawn a spread of bullets (for bullet hell) */
    spawnSpread(x, y, count, speed, { angleOffset = 0, spread = Math.PI * 2, ...opts } = {}) {
      for (let i = 0; i < count; i++) {
        const angle = angleOffset + (spread / count) * i - spread / 2;
        this.spawn(x, y, Math.cos(angle) * speed, Math.sin(angle) * speed, opts);
      }
    }
    /** Spawn aimed bullet toward target */
    spawnAimed(x, y, target, speed, opts = {}) {
      const dx = target.x - x, dy = target.y - y;
      const len = Math.sqrt(dx * dx + dy * dy) || 1;
      this.spawn(x, y, dx / len * speed, dy / len * speed, opts);
    }
    update(dt) {
      for (let i = this.projectiles.length - 1; i >= 0; i--) {
        const p = this.projectiles[i];
        p.x += p.vx * dt;
        p.y += p.vy * dt;
        p.age += dt;
        if (p.age >= p.lifetime) { this.projectiles.splice(i, 1); }
      }
    }
    draw(ctx) {
      for (const p of this.projectiles) {
        ctx.fillStyle = p.color;
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.radius, 0, Math.PI * 2);
        ctx.fill();
      }
    }
    /** Check collision with a rect entity, returns array of hit projectiles */
    checkHits(entity) {
      const hits = [];
      for (const p of this.projectiles) {
        if (!p.alive || p.owner === entity) continue;
        if (p.x > entity.x && p.x < entity.x + entity.w && p.y > entity.y && p.y < entity.y + entity.h) {
          hits.push(p);
          if (!p.pierce) p.alive = false;
        }
      }
      this.projectiles = this.projectiles.filter(p => p.alive);
      return hits;
    }
    clear() { this.projectiles = []; }
  }

  // ═══════════════════════════════════════════
  // FighterFrameData — fighting game frame data system
  // ═══════════════════════════════════════════
  class FighterFrameData {
    constructor() {
      this.moves = {};
    }
    /** Define a move with startup/active/recovery frames and hitbox */
    addMove(name, { startup, active, recovery, hitbox, damage, knockback, hitstun, blockstun, cancelInto = [] } = {}) {
      this.moves[name] = { startup, active, recovery, hitbox, damage, knockback, hitstun, blockstun, cancelInto, totalFrames: startup + active + recovery };
    }
    /** Get frame info at a given frame number */
    getFramePhase(moveName, frame) {
      const m = this.moves[moveName];
      if (!m) return 'none';
      if (frame < m.startup) return 'startup';
      if (frame < m.startup + m.active) return 'active';
      if (frame < m.totalFrames) return 'recovery';
      return 'done';
    }
    /** Get hitbox rect at current frame (relative to fighter position) */
    getHitbox(moveName, frame, fighterX, fighterY, facing) {
      const m = this.moves[moveName];
      if (!m || !m.hitbox) return null;
      if (this.getFramePhase(moveName, frame) !== 'active') return null;
      const hb = m.hitbox;
      return {
        x: fighterX + (facing === 1 ? hb.ox : -hb.ox - hb.w),
        y: fighterY + hb.oy,
        w: hb.w, h: hb.h
      };
    }
  }

  // ═══════════════════════════════════════════
  // TurnBattle — turn-based RPG battle system
  // ═══════════════════════════════════════════
  class TurnBattle {
    constructor() {
      this.combatants = [];
      this.turnOrder = [];
      this.currentTurn = 0;
      this.state = 'idle'; // idle | selecting | animating | result
      this.log = [];
    }
    addCombatant(c) { this.combatants.push(c); }
    initTurnOrder() {
      this.turnOrder = [...this.combatants].sort((a, b) => (b.speed || 0) - (a.speed || 0));
      this.currentTurn = 0;
      this.state = 'selecting';
    }
    get current() { return this.turnOrder[this.currentTurn % this.turnOrder.length]; }
    nextTurn() {
      // Remove fainted
      this.turnOrder = this.turnOrder.filter(c => c.hp > 0);
      if (this.turnOrder.length === 0) { this.state = 'result'; return; }
      this.currentTurn = (this.currentTurn + 1) % this.turnOrder.length;
      this.state = 'selecting';
    }
    /** Execute an action: { type: 'attack'|'skill'|'item', target, power, ... } */
    executeAction(action) {
      const attacker = this.current;
      const log = [];
      if (action.type === 'attack') {
        const dmg = Math.max(1, Math.floor((action.power || attacker.atk || 10) - (action.target.def || 0) + (Math.random() * 4 - 2)));
        action.target.hp = Math.max(0, action.target.hp - dmg);
        log.push(`${attacker.name} attacks ${action.target.name} for ${dmg} damage!`);
        if (action.target.hp <= 0) log.push(`${action.target.name} fainted!`);
      } else if (action.type === 'skill') {
        const dmg = Math.max(1, Math.floor((action.power || 20) * (attacker.atk || 10) / 10 - (action.target.def || 0)));
        action.target.hp = Math.max(0, action.target.hp - dmg);
        log.push(`${attacker.name} uses ${action.skillName}! ${dmg} damage!`);
        if (action.target.hp <= 0) log.push(`${action.target.name} fainted!`);
      } else if (action.type === 'heal') {
        const heal = action.power || 20;
        action.target.hp = Math.min(action.target.maxHp, action.target.hp + heal);
        log.push(`${attacker.name} heals ${action.target.name} for ${heal} HP!`);
      }
      this.log.push(...log);
      return log;
    }
    isOver() {
      const teams = new Set(this.combatants.filter(c => c.hp > 0).map(c => c.team));
      return teams.size <= 1;
    }
    getWinner() {
      const alive = this.combatants.filter(c => c.hp > 0);
      return alive.length > 0 ? alive[0].team : null;
    }
  }

  // ═══════════════════════════════════════════
  // Pathfinding — simple grid-based A* for tower defense
  // ═══════════════════════════════════════════
  class GridPathfinder {
    constructor(gridW, gridH, cellSize) {
      this.gridW = gridW; this.gridH = gridH; this.cellSize = cellSize;
      this.grid = Array.from({ length: gridH }, () => Array(gridW).fill(0)); // 0=walkable, 1=blocked
    }
    setBlocked(gx, gy, blocked = true) { if (gx >= 0 && gx < this.gridW && gy >= 0 && gy < this.gridH) this.grid[gy][gx] = blocked ? 1 : 0; }
    worldToGrid(x, y) { return { gx: Math.floor(x / this.cellSize), gy: Math.floor(y / this.cellSize) }; }
    gridToWorld(gx, gy) { return { x: gx * this.cellSize + this.cellSize / 2, y: gy * this.cellSize + this.cellSize / 2 }; }
    /** A* pathfinding, returns array of {x,y} world positions */
    findPath(startX, startY, endX, endY) {
      const s = this.worldToGrid(startX, startY);
      const e = this.worldToGrid(endX, endY);
      const open = [{ ...s, g: 0, h: 0, f: 0, parent: null }];
      const closed = new Set();
      const key = (n) => `${n.gx},${n.gy}`;
      const heuristic = (a, b) => Math.abs(a.gx - b.gx) + Math.abs(a.gy - b.gy);
      open[0].h = heuristic(s, e);
      open[0].f = open[0].h;
      while (open.length > 0) {
        open.sort((a, b) => a.f - b.f);
        const current = open.shift();
        if (current.gx === e.gx && current.gy === e.gy) {
          const path = [];
          let n = current;
          while (n) { path.unshift(this.gridToWorld(n.gx, n.gy)); n = n.parent; }
          return path;
        }
        closed.add(key(current));
        const dirs = [[0, -1], [1, 0], [0, 1], [-1, 0]];
        for (const [dx, dy] of dirs) {
          const nx = current.gx + dx, ny = current.gy + dy;
          if (nx < 0 || nx >= this.gridW || ny < 0 || ny >= this.gridH) continue;
          if (this.grid[ny][nx] === 1) continue;
          if (closed.has(`${nx},${ny}`)) continue;
          const g = current.g + 1;
          const existing = open.find(n => n.gx === nx && n.gy === ny);
          if (existing) { if (g < existing.g) { existing.g = g; existing.f = g + existing.h; existing.parent = current; } }
          else { const h = heuristic({ gx: nx, gy: ny }, e); open.push({ gx: nx, gy: ny, g, h, f: g + h, parent: current }); }
        }
      }
      return []; // No path
    }
  }

  // ═══════════════════════════════════════════
  // HUD2D — overlay UI for 2D games
  // ═══════════════════════════════════════════
  class HUD2D {
    constructor(ctx, viewW, viewH) { this.ctx = ctx; this.viewW = viewW; this.viewH = viewH; }
    drawHealthBar(x, y, w, h, current, max, color = '#4f4') {
      const ctx = this.ctx;
      ctx.fillStyle = '#333'; ctx.fillRect(x, y, w, h);
      ctx.fillStyle = current / max > 0.3 ? color : '#f44';
      ctx.fillRect(x, y, w * Math.max(0, current / max), h);
      ctx.strokeStyle = '#fff'; ctx.strokeRect(x, y, w, h);
    }
    drawText(text, x, y, { size = 14, color = '#fff', align = 'left' } = {}) {
      const ctx = this.ctx;
      ctx.font = `bold ${size}px monospace`;
      ctx.textAlign = align;
      ctx.fillStyle = '#000'; ctx.fillText(text, x + 1, y + 1);
      ctx.fillStyle = color; ctx.fillText(text, x, y);
    }
    drawPanel(x, y, w, h, { bg = 'rgba(0,0,0,0.7)', border = '#555' } = {}) {
      const ctx = this.ctx;
      ctx.fillStyle = bg; ctx.fillRect(x, y, w, h);
      ctx.strokeStyle = border; ctx.strokeRect(x, y, w, h);
    }
  }

  // ═══════════════════════════════════════════
  // Game — main 2D game class
  // ═══════════════════════════════════════════
  class Game {
    constructor({ width = 800, height = 600, bgColor = '#111' } = {}) {
      this.width = width; this.height = height; this.bgColor = bgColor;
      this.canvas = document.createElement('canvas');
      this.canvas.width = width; this.canvas.height = height;
      this.canvas.style.cssText = `display:block;margin:0 auto;background:${bgColor};image-rendering:pixelated;`;
      document.body.style.margin = '0'; document.body.style.background = '#000';
      document.body.appendChild(this.canvas);
      this.ctx = this.canvas.getContext('2d');
      this.input = new InputManager(this.canvas);
      this.physics = new Physics2D();
      this.camera = new Camera2D(width, height);
      this.sprites = new SpriteRenderer(this.ctx);
      this.particles = new ParticleSystem();
      this.projectiles = new ProjectileSystem();
      this.hud = new HUD2D(this.ctx, width, height);
      this.entities = [];
      this.platforms = [];
      this._running = false;
      this._lastTime = 0;
      this.timeScale = 1;
      this.paused = false;
      this.score = 0;
      this.state = new StateMachine();
      // Expose for testing
      window.__arena_state = {};
      window.__arena_canvas = this.canvas;
    }
    addEntity(e) { this.entities.push(e); return e; }
    removeEntity(e) { this.entities = this.entities.filter(x => x !== e); }
    addPlatform(p) { this.platforms.push(p); }
    start() {
      this._running = true;
      this._lastTime = performance.now();
      this._loop();
    }
    stop() { this._running = false; }
    _loop() {
      if (!this._running) return;
      requestAnimationFrame(() => this._loop());
      const now = performance.now();
      const dt = Math.min((now - this._lastTime) / 1000, 0.05) * this.timeScale;
      this._lastTime = now;
      this.input.update();
      if (this.input.pause) this.paused = !this.paused;
      if (!this.paused) {
        this.update(dt);
        this.particles.update(dt);
        this.projectiles.update(dt);
        this.camera.update(dt);
      }
      this.render();
    }
    update(dt) { this.state.update(dt, this); }
    render() {
      const ctx = this.ctx;
      ctx.fillStyle = this.bgColor;
      ctx.fillRect(0, 0, this.width, this.height);
      this.camera.apply(ctx);
      this.state.draw(ctx);
      this.projectiles.draw(ctx);
      this.particles.draw(ctx);
      this.camera.restore(ctx);
      // HUD drawn in screen space
      this.drawHUD(ctx);
    }
    drawHUD(ctx) {} // Override
    /** Utility: get all entities with a tag */
    getByTag(tag) { return this.entities.filter(e => e.tags && e.tags.has(tag)); }
    /** Utility: find nearest entity with tag */
    nearestWithTag(x, y, tag) {
      let best = null, bestDist = Infinity;
      for (const e of this.entities) {
        if (!e.tags || !e.tags.has(tag)) continue;
        const d = Math.sqrt((e.x - x) ** 2 + (e.y - y) ** 2);
        if (d < bestDist) { bestDist = d; best = e; }
      }
      return best;
    }
  }

  // ═══════════════════════════════════════════
  // Export
  // ═══════════════════════════════════════════
  window.Arena2D = {
    Vec2, Game, InputManager, SpriteRenderer, Physics2D, Camera2D,
    StateMachine, AnimationPlayer, ParticleSystem, ProjectileSystem,
    FighterFrameData, TurnBattle, GridPathfinder, HUD2D,
  };
})();
