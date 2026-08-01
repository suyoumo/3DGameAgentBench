/**
 * Bot brains: grid pathfinding, steering, state machines, line-of-sight and cover scoring.
 *
 * Deliberately geometry-light. A NavGrid only needs a "is this spot blocked" predicate, so a game
 * can build one straight from its own building list before physics.js has baked a single triangle,
 * and rebuild it when a wall comes down. Everything on the per-frame path (steering, follower)
 * writes into caller-supplied vectors so 40 bots cost zero allocations per frame.
 */
import { THREE } from './boot.js';

const SQRT2 = Math.SQRT2;

// 4 orthogonal neighbours first, then the 4 diagonals — the loop uses the index to pick step cost.
const NX = [1, -1, 0, 0, 1, 1, -1, -1];
const NZ = [0, 0, 1, -1, 1, -1, 1, -1];

const _v0 = new THREE.Vector3();
const _v1 = new THREE.Vector3();
const _v2 = new THREE.Vector3();
const _v3 = new THREE.Vector3();
// Separate pair for line-of-sight: callers pass _v* vectors into it, so it must not share them.
const _los0 = new THREE.Vector3();
const _los1 = new THREE.Vector3();

/** Binary heap keyed by f-score. Typed arrays, grows on demand — A* re-pushes on decrease-key. */
class MinHeap {
  constructor(capacity) {
    this.ids = new Int32Array(capacity + 1);
    this.keys = new Float32Array(capacity + 1);
    this.size = 0;
  }

  clear() {
    this.size = 0;
  }

  push(id, key) {
    if (this.size + 2 >= this.ids.length) {
      const ids = new Int32Array(this.ids.length * 2);
      const keys = new Float32Array(this.keys.length * 2);
      ids.set(this.ids);
      keys.set(this.keys);
      this.ids = ids;
      this.keys = keys;
    }
    let i = ++this.size;
    this.ids[i] = id;
    this.keys[i] = key;
    while (i > 1) {
      const p = i >> 1;
      if (this.keys[p] <= this.keys[i]) break;
      this._swap(p, i);
      i = p;
    }
  }

  pop() {
    const top = this.ids[1];
    this.ids[1] = this.ids[this.size];
    this.keys[1] = this.keys[this.size];
    this.size--;
    let i = 1;
    for (;;) {
      const l = i << 1;
      const r = l + 1;
      let m = i;
      if (l <= this.size && this.keys[l] < this.keys[m]) m = l;
      if (r <= this.size && this.keys[r] < this.keys[m]) m = r;
      if (m === i) break;
      this._swap(m, i);
      i = m;
    }
    return top;
  }

  _swap(a, b) {
    const id = this.ids[a];
    const key = this.keys[a];
    this.ids[a] = this.ids[b];
    this.keys[a] = this.keys[b];
    this.ids[b] = id;
    this.keys[b] = key;
  }
}

/** Uniform grid + A* over walkable cells. Cheap enough to rebuild when a level changes. */
export class NavGrid {
  /**
   * @param {object} opts
   * @param {THREE.Box3} opts.bounds                        world extent to cover (y ignored)
   * @param {number} [opts.cell=2]                          cell size in metres
   * @param {(x:number,z:number)=>boolean} [opts.blockedFn]  true = not walkable; omitted = open field
   * @param {(x:number,z:number)=>number} [opts.heightFn]   lifts waypoints onto terrain
   * @param {() => number} [opts.rng=Math.random]           seed it from makeRandom for repeatable spawns
   */
  constructor(opts) {
    const { bounds, cell = 2, blockedFn = null, heightFn = null, rng = Math.random } = opts || {};
    if (!bounds) throw new Error('NavGrid requires opts.bounds');

    this.bounds = bounds;
    this.cell = cell;
    this.blockedFn = blockedFn;
    this.heightFn = heightFn;
    this.rng = rng;

    this.minX = bounds.min.x;
    this.minZ = bounds.min.z;
    this.cols = Math.max(1, Math.ceil((bounds.max.x - bounds.min.x) / cell));
    this.rows = Math.max(1, Math.ceil((bounds.max.z - bounds.min.z) / cell));

    const n = this.cols * this.rows;
    this.grid = new Uint8Array(n); // 1 = walkable
    this._g = new Float32Array(n);
    this._from = new Int32Array(n);
    this._stamp = new Int32Array(n); // search generation, so A* never clears the whole grid
    this._state = new Uint8Array(n); // 1 = open, 2 = closed (valid only when _stamp matches)
    this._gen = 0;
    this._heap = new MinHeap(n);
    this._open = new Int32Array(0); // walkable cell indices, for O(1) randomPoint
    this._openCount = 0;
    this._trail = []; // scratch cell indices for path reconstruction

    // Built here rather than left to the caller: a grid that silently answers [] because nobody
    // called build() is the kind of bug that looks like broken AI.
    this.build();
  }

  /** (Re)sample blockedFn over every cell. Call again after the level geometry changes. */
  build() {
    const { cols, rows, cell, grid, blockedFn } = this;
    const half = cell * 0.5;
    let open = 0;
    for (let cz = 0; cz < rows; cz++) {
      const wz = this.minZ + cz * cell + half;
      for (let cx = 0; cx < cols; cx++) {
        const wx = this.minX + cx * cell + half;
        const walk = blockedFn ? !blockedFn(wx, wz) : true;
        grid[cz * cols + cx] = walk ? 1 : 0;
        if (walk) open++;
      }
    }
    if (this._open.length !== open) this._open = new Int32Array(open);
    this._openCount = open;
    let w = 0;
    for (let i = 0; i < grid.length; i++) if (grid[i] === 1) this._open[w++] = i;
    return this;
  }

  /** @returns {boolean} true when a world point is inside the grid and on a walkable cell. */
  walkable(x, z) {
    const cx = Math.floor((x - this.minX) / this.cell);
    const cz = Math.floor((z - this.minZ) / this.cell);
    return this._cellWalkable(cx, cz);
  }

  /** Carve a doorway open or wall a street off at runtime without a full rebuild. */
  setBlocked(x, z, blocked) {
    const cx = Math.floor((x - this.minX) / this.cell);
    const cz = Math.floor((z - this.minZ) / this.cell);
    if (cx < 0 || cz < 0 || cx >= this.cols || cz >= this.rows) return false;
    const i = cz * this.cols + cx;
    const want = blocked ? 0 : 1;
    if (this.grid[i] === want) return true;
    this.grid[i] = want;
    // randomPoint's index list is now stale; rebuilding it is O(n) but setBlocked is rare.
    this._reindexOpen();
    return true;
  }

  /**
   * A* with an octile heuristic, then string-pulled so bots walk diagonals instead of staircases.
   * from/to landing on blocked cells snap to the nearest walkable one.
   * @returns {THREE.Vector3[]} waypoints excluding the start; [] when unreachable.
   */
  path(from, to) {
    const out = [];
    const start = this._snap(from.x, from.z);
    const goal = this._snap(to.x, to.z);
    if (start < 0 || goal < 0) return out;

    if (start === goal) {
      out.push(this._point(to.x, to.z, from, to, 1));
      return out;
    }

    const { cols, rows, grid } = this;
    const gen = ++this._gen;
    const heap = this._heap;
    heap.clear();

    this._stamp[start] = gen;
    this._state[start] = 1;
    this._g[start] = 0;
    this._from[start] = -1;
    heap.push(start, this._h(start, goal));

    let found = false;
    while (heap.size > 0) {
      const cur = heap.pop();
      if (this._state[cur] === 2) continue; // stale entry left by a decrease-key push
      this._state[cur] = 2;
      if (cur === goal) {
        found = true;
        break;
      }
      const cx = cur % cols;
      const cz = (cur - cx) / cols;
      const gcur = this._g[cur];
      for (let k = 0; k < 8; k++) {
        const nx = cx + NX[k];
        const nz = cz + NZ[k];
        if (nx < 0 || nz < 0 || nx >= cols || nz >= rows) continue;
        const ni = nz * cols + nx;
        if (grid[ni] === 0) continue;
        // No corner cutting: a diagonal step needs both shared orthogonal cells open, or bots
        // clip through the corner of a building.
        if (k >= 4 && (grid[cz * cols + nx] === 0 || grid[nz * cols + cx] === 0)) continue;
        const ng = gcur + (k >= 4 ? SQRT2 : 1);
        if (this._stamp[ni] !== gen) {
          this._stamp[ni] = gen;
          this._state[ni] = 1;
          this._g[ni] = ng;
          this._from[ni] = cur;
          heap.push(ni, ng + this._h(ni, goal));
        } else if (this._state[ni] === 1 && ng < this._g[ni]) {
          this._g[ni] = ng;
          this._from[ni] = cur;
          heap.push(ni, ng + this._h(ni, goal));
        }
      }
    }
    if (!found) return out;

    const trail = this._trail;
    trail.length = 0;
    for (let i = goal; i !== -1; i = this._from[i]) trail.push(i);
    trail.reverse(); // trail[0] === start

    // String pull: keep a corner only when the straight line from the last kept point to the next
    // candidate would clip a blocked cell.
    const half = this.cell * 0.5;
    let ax = from.x;
    let az = from.z;
    let anchor = 0;
    const last = trail.length - 1;
    const kept = [];
    for (let i = 1; i <= last; i++) {
      const isEnd = i === last;
      const px = isEnd ? to.x : (trail[i] % cols) * this.cell + this.minX + half;
      const pz = isEnd ? to.z : ((trail[i] - (trail[i] % cols)) / cols) * this.cell + this.minZ + half;
      if (this._segmentClear(ax, az, px, pz)) continue;
      // Blocked: keep the previous cell as a corner and retest this candidate from there. `anchor`
      // strictly increases, so this always terminates.
      const j = Math.max(i - 1, anchor + 1);
      const cx = trail[j] % cols;
      const cz = (trail[j] - cx) / cols;
      ax = cx * this.cell + this.minX + half;
      az = cz * this.cell + this.minZ + half;
      anchor = j;
      kept.push(ax, az);
      i = j;
    }
    kept.push(to.x, to.z);

    const count = kept.length / 2;
    for (let i = 0; i < count; i++) {
      out.push(this._point(kept[i * 2], kept[i * 2 + 1], from, to, (i + 1) / count));
    }
    return out;
  }

  /**
   * Random walkable point — spawn positions, patrol goals, "run somewhere else" panic targets.
   * @param {THREE.Vector3|null} [near] centre of the search
   * @param {number} [radius] metres from `near`
   * @param {THREE.Vector3} [out] written instead of allocating
   * @returns {THREE.Vector3|null} null when nothing walkable is in range
   */
  randomPoint(near = null, radius = Infinity, out = null) {
    const target = out || new THREE.Vector3();
    if (this._openCount === 0) return null;
    const half = this.cell * 0.5;

    if (!near || !Number.isFinite(radius)) {
      const i = this._open[Math.min(this._openCount - 1, (this.rng() * this._openCount) | 0)];
      const cx = i % this.cols;
      const cz = (i - cx) / this.cols;
      const x = cx * this.cell + this.minX + half;
      const z = cz * this.cell + this.minZ + half;
      return target.set(x, this._heightAt(x, z, near), z);
    }

    for (let tries = 0; tries < 48; tries++) {
      const a = this.rng() * Math.PI * 2;
      const r = Math.sqrt(this.rng()) * radius;
      const x = near.x + Math.cos(a) * r;
      const z = near.z + Math.sin(a) * r;
      if (this.walkable(x, z)) return target.set(x, this._heightAt(x, z, near), z);
    }
    // Rejection sampling gave up (dense cover, tight radius) — scan the cell box instead.
    const x0 = Math.max(0, Math.floor((near.x - radius - this.minX) / this.cell));
    const x1 = Math.min(this.cols - 1, Math.floor((near.x + radius - this.minX) / this.cell));
    const z0 = Math.max(0, Math.floor((near.z - radius - this.minZ) / this.cell));
    const z1 = Math.min(this.rows - 1, Math.floor((near.z + radius - this.minZ) / this.cell));
    let best = -1;
    let bestKey = Infinity;
    for (let cz = z0; cz <= z1; cz++) {
      for (let cx = x0; cx <= x1; cx++) {
        if (this.grid[cz * this.cols + cx] === 0) continue;
        const key = this.rng();
        if (key < bestKey) {
          bestKey = key;
          best = cz * this.cols + cx;
        }
      }
    }
    if (best < 0) return null;
    const cx = best % this.cols;
    const cz = (best - cx) / this.cols;
    const x = cx * this.cell + this.minX + half;
    const z = cz * this.cell + this.minZ + half;
    return target.set(x, this._heightAt(x, z, near), z);
  }

  /**
   * Nearest walkable world position to a point — use it before teleporting or spawning something
   * a designer placed inside a wall.
   * @returns {THREE.Vector3|null}
   */
  nearestWalkable(v, out = null) {
    const i = this._snap(v.x, v.z);
    if (i < 0) return null;
    const target = out || new THREE.Vector3();
    const cx = i % this.cols;
    const cz = (i - cx) / this.cols;
    const x = cx * this.cell + this.minX + this.cell * 0.5;
    const z = cz * this.cell + this.minZ + this.cell * 0.5;
    return target.set(x, this._heightAt(x, z, v), z);
  }

  _reindexOpen() {
    let open = 0;
    for (let i = 0; i < this.grid.length; i++) if (this.grid[i] === 1) open++;
    if (this._open.length < open) this._open = new Int32Array(open);
    this._openCount = open;
    let w = 0;
    for (let i = 0; i < this.grid.length; i++) if (this.grid[i] === 1) this._open[w++] = i;
  }

  _cellWalkable(cx, cz) {
    if (cx < 0 || cz < 0 || cx >= this.cols || cz >= this.rows) return false;
    return this.grid[cz * this.cols + cx] === 1;
  }

  _h(i, j) {
    const cols = this.cols;
    const ax = i % cols;
    const bx = j % cols;
    const dx = Math.abs(ax - bx);
    const dz = Math.abs((i - ax) / cols - (j - bx) / cols);
    return dx + dz + (SQRT2 - 2) * Math.min(dx, dz);
  }

  /** Cell index for a world point, snapped outward in rings to the nearest walkable cell. */
  _snap(x, z) {
    let cx = Math.floor((x - this.minX) / this.cell);
    let cz = Math.floor((z - this.minZ) / this.cell);
    cx = Math.min(this.cols - 1, Math.max(0, cx));
    cz = Math.min(this.rows - 1, Math.max(0, cz));
    if (this.grid[cz * this.cols + cx] === 1) return cz * this.cols + cx;

    const maxR = Math.min(24, Math.max(this.cols, this.rows));
    for (let r = 1; r <= maxR; r++) {
      let best = -1;
      let bestD = Infinity;
      for (let dz = -r; dz <= r; dz++) {
        const edge = Math.abs(dz) === r;
        for (let dx = -r; dx <= r; dx += edge ? 1 : 2 * r) {
          const nx = cx + dx;
          const nz = cz + dz;
          if (!this._cellWalkable(nx, nz)) continue;
          const d = dx * dx + dz * dz;
          if (d < bestD) {
            bestD = d;
            best = nz * this.cols + nx;
          }
        }
      }
      if (best >= 0) return best;
    }
    return -1;
  }

  /** Amanatides–Woo cell traversal: exact, so a thin diagonal wall is never string-pulled through. */
  _segmentClear(x0, z0, x1, z1) {
    const cell = this.cell;
    let cx = Math.floor((x0 - this.minX) / cell);
    let cz = Math.floor((z0 - this.minZ) / cell);
    const ex = Math.floor((x1 - this.minX) / cell);
    const ez = Math.floor((z1 - this.minZ) / cell);
    const dx = x1 - x0;
    const dz = z1 - z0;
    const stepX = dx > 0 ? 1 : dx < 0 ? -1 : 0;
    const stepZ = dz > 0 ? 1 : dz < 0 ? -1 : 0;
    let tMaxX = stepX === 0
      ? Infinity
      : (this.minX + (cx + (stepX > 0 ? 1 : 0)) * cell - x0) / dx;
    let tMaxZ = stepZ === 0
      ? Infinity
      : (this.minZ + (cz + (stepZ > 0 ? 1 : 0)) * cell - z0) / dz;
    const tDeltaX = stepX === 0 ? Infinity : cell / Math.abs(dx);
    const tDeltaZ = stepZ === 0 ? Infinity : cell / Math.abs(dz);

    let guard = (this.cols + this.rows) * 2 + 8;
    while (guard-- > 0) {
      if (!this._cellWalkable(cx, cz)) return false;
      if (cx === ex && cz === ez) return true;
      if (tMaxX < tMaxZ) {
        cx += stepX;
        tMaxX += tDeltaX;
      } else {
        cz += stepZ;
        tMaxZ += tDeltaZ;
      }
    }
    return false;
  }

  _heightAt(x, z, ref) {
    if (this.heightFn) return this.heightFn(x, z);
    return ref && ref.y !== undefined ? ref.y : this.bounds.min.y;
  }

  _point(x, z, from, to, t) {
    const y = this.heightFn ? this.heightFn(x, z) : from.y + (to.y - from.y) * t;
    return new THREE.Vector3(x, y, z);
  }
}

/** Follow a path with arrival + look-ahead. The one steering helper every NPC needs. */
export class PathFollower {
  /**
   * @param {object} [opts]
   * @param {number} [opts.speed=3]          cruise speed, m/s
   * @param {number} [opts.arriveRadius=1.2] how close counts as reaching a waypoint
   * @param {number} [opts.lookAhead=2]      metres of path to aim past the current waypoint, so
   *                                         corners are cut smoothly instead of pivoted on
   */
  constructor({ speed = 3, arriveRadius = 1.2, lookAhead = 2 } = {}) {
    this.speed = speed;
    this.arriveRadius = arriveRadius;
    this.lookAhead = lookAhead;
    this.points = [];
    this.index = 0;
    this._lengths = [];
    this._total = 0;
    this._travelled = 0;
    this._stuck = 0;
    this._lastD = Infinity;
    this._out = new THREE.Vector3();
  }

  /** @param {THREE.Vector3[]} points typically straight from NavGrid.path(). */
  setPath(points) {
    this.points = points || [];
    this.index = 0;
    this._travelled = 0;
    this._stuck = 0;
    this._lastD = Infinity;
    this._lengths.length = 0;
    this._total = 0;
    for (let i = 1; i < this.points.length; i++) {
      const d = this.points[i].distanceTo(this.points[i - 1]);
      this._lengths.push(d);
      this._total += d;
    }
    return this;
  }

  /**
   * @param {number} dt
   * @param {THREE.Vector3} position current agent position
   * @param {THREE.Vector3} [target] written instead of allocating
   * @returns {THREE.Vector3} desired velocity; zero when the path is finished.
   */
  update(dt, position, target) {
    const out = target || this._out;
    out.set(0, 0, 0);
    const pts = this.points;
    if (this.index >= pts.length) return out;

    // Consume every waypoint already inside the arrival radius (a fast bot can pass two per frame).
    while (this.index < pts.length) {
      _v0.copy(pts[this.index]).sub(position);
      _v0.y = 0;
      if (_v0.lengthSq() > this.arriveRadius * this.arriveRadius) break;
      if (this.index < this._lengths.length) this._travelled += this._lengths[this.index];
      this.index++;
      this._lastD = Infinity;
    }
    if (this.index >= pts.length) return out;

    // Aim `lookAhead` metres down the path so the agent leans into the next corner.
    _v1.copy(pts[this.index]);
    let budget = this.lookAhead;
    let i = this.index;
    while (budget > 0 && i + 1 < pts.length) {
      const seg = this._lengths[i] || 0;
      if (seg <= 0) {
        i++;
        continue;
      }
      const take = Math.min(budget, seg);
      _v2.copy(pts[i + 1]).sub(pts[i]).multiplyScalar(take / seg);
      _v1.add(_v2);
      budget -= take;
      i++;
    }

    _v0.copy(_v1).sub(position);
    _v0.y = 0;
    const d = _v0.length();
    if (d < 1e-5) return out;

    // Ease off on the last leg only, so the agent stops on the goal instead of orbiting it.
    const onLast = this.index >= pts.length - 1;
    const slow = onLast ? Math.min(1, d / Math.max(0.001, this.arriveRadius * 2)) : 1;
    out.copy(_v0).multiplyScalar((this.speed * slow) / d);

    // Stuck detection: distance to the current waypoint stopped shrinking. Games use this to
    // repath around a car that parked in the alley.
    if (d > this._lastD - this.speed * dt * 0.25) this._stuck += dt;
    else this._stuck = 0;
    this._lastD = Math.min(this._lastD, d);
    return out;
  }

  get done() {
    return this.index >= this.points.length;
  }

  /** 0..1 along the path by arclength, so a game can show "almost there" without maths. */
  get progress() {
    if (this._total <= 0) return this.done ? 1 : 0;
    return Math.min(1, this._travelled / this._total);
  }

  /** Seconds spent making no progress toward the current waypoint. Repath above ~1 s. */
  get stuckTime() {
    return this._stuck;
  }
}

/** Classic steering behaviours. Every one writes into `out` and returns it — no allocation. */
export const Steering = {
  /** Straight at the target at full speed. */
  seek(position, target, maxSpeed, out) {
    out.set(target.x - position.x, 0, target.z - position.z);
    const len = out.length();
    return len > 1e-6 ? out.multiplyScalar(maxSpeed / len) : out.set(0, 0, 0);
  },

  /** Directly away from a threat — grenade dodges, civilians scattering. */
  flee(position, threat, maxSpeed, out) {
    out.set(position.x - threat.x, 0, position.z - threat.z);
    const len = out.length();
    return len > 1e-6 ? out.multiplyScalar(maxSpeed / len) : out.set(0, 0, 0);
  },

  /** Seek that ramps down inside `slowRadius`, so bots stop on a mark instead of overshooting. */
  arrive(position, target, maxSpeed, slowRadius, out) {
    out.set(target.x - position.x, 0, target.z - position.z);
    const len = out.length();
    if (len < 1e-6) return out.set(0, 0, 0);
    const speed = slowRadius > 0 ? maxSpeed * Math.min(1, len / slowRadius) : maxSpeed;
    return out.multiplyScalar(speed / len);
  },

  /**
   * Drunk-walk heading integrator for idle patrols and ambient traffic.
   * @param {{angle:number, jitter?:number, rng?:()=>number}} state persisted per agent
   */
  wander(state, dt, maxSpeed, out) {
    const rng = state.rng || Math.random;
    const jitter = state.jitter === undefined ? 2.2 : state.jitter;
    state.angle = (state.angle || 0) + (rng() - 0.5) * jitter * dt * 6;
    return out.set(Math.sin(state.angle) * maxSpeed, 0, Math.cos(state.angle) * maxSpeed);
  },

  /**
   * Inverse-square push away from crowded neighbours; without it a squad walks single-file
   * through the same cell and looks like one bot.
   * @param {Array<THREE.Vector3|{position:THREE.Vector3}>} neighbours
   */
  separate(position, neighbours, radius, out) {
    out.set(0, 0, 0);
    if (!neighbours || neighbours.length === 0) return out;
    const r2 = radius * radius;
    let hits = 0;
    for (let i = 0; i < neighbours.length; i++) {
      const n = neighbours[i];
      const p = n && n.position ? n.position : n;
      if (!p || p === position) continue;
      const dx = position.x - p.x;
      const dz = position.z - p.z;
      const d2 = dx * dx + dz * dz;
      if (d2 > r2 || d2 < 1e-8) continue;
      const inv = 1 / d2;
      out.x += dx * inv;
      out.z += dz * inv;
      hits++;
    }
    if (hits === 0) return out;
    const len = out.length();
    return len > 1e-6 ? out.multiplyScalar(radius / len) : out.set(0, 0, 0);
  },

  /**
   * Lateral dodge around the nearest sphere blocking a forward whisker. Cheap stand-in for real
   * avoidance: enough to stop bots hugging lamp posts, and it never fights the path follower
   * because it only fires when something is actually in the way.
   * @param {Array<{position:THREE.Vector3, radius?:number}|THREE.Vector3>} obstacles
   */
  avoidObstacles(position, forward, obstacles, lookAhead, out) {
    out.set(0, 0, 0);
    if (!obstacles || obstacles.length === 0) return out;
    _v0.set(forward.x, 0, forward.z);
    const fl = _v0.length();
    if (fl < 1e-6) return out;
    _v0.multiplyScalar(1 / fl);

    let bestT = Infinity;
    let bestSide = 0;
    let bestDepth = 0;
    for (let i = 0; i < obstacles.length; i++) {
      const o = obstacles[i];
      const p = o && o.position ? o.position : o;
      if (!p) continue;
      const r = (o && o.radius) || 0.6;
      const dx = p.x - position.x;
      const dz = p.z - position.z;
      const along = dx * _v0.x + dz * _v0.z;
      if (along < -r || along > lookAhead + r) continue;
      const side = dx * _v0.z - dz * _v0.x; // signed perpendicular distance
      const depth = r - Math.abs(side);
      if (depth <= 0) continue;
      if (along < bestT) {
        bestT = along;
        bestSide = side;
        bestDepth = depth;
      }
    }
    if (bestT === Infinity) return out;
    // Push perpendicular, away from the side the obstacle centre sits on.
    const sign = bestSide >= 0 ? -1 : 1;
    const mag = Math.min(1, bestDepth / Math.max(0.001, lookAhead));
    out.set(_v0.z * sign, 0, -_v0.x * sign).multiplyScalar(mag);
    return out;
  },
};

/** Named-state machine with enter/update/exit and a timer, so AI reads as behaviour not spaghetti. */
export class FSM {
  /**
   * Handlers get the shared context so states stay pure functions of the bot they drive:
   *   enter(ctx, payload) / update(dt, ctx, fsm) / exit(ctx, nextName)
   * The initial state's `enter` runs on the first update(), not in the constructor, because ctx
   * does not exist yet at construction time.
   * @param {Record<string,{enter?:Function, update?:Function, exit?:Function}>} states
   * @param {string} initial
   */
  constructor(states, initial) {
    this.states = states || {};
    this.name = initial;
    this.prev = null;
    this.payload = null;
    this._t = 0;
    this._entered = false;
  }

  /** Transition. Safe to call from inside a state's update — the new state runs next frame. */
  set(name, payload = null) {
    if (!this.states[name]) {
      console.warn(`FSM: no state "${name}"`);
      return false;
    }
    if (name === this.name && this._entered) {
      this.payload = payload;
      this._t = 0;
      return true;
    }
    const from = this.states[this.name];
    if (this._entered && from && from.exit) from.exit(this._ctx, name);
    this.prev = this.name;
    this.name = name;
    this.payload = payload;
    this._t = 0;
    this._entered = false;
    return true;
  }

  /** @param {*} ctx anything the handlers need — usually the bot itself. */
  update(dt, ctx) {
    this._ctx = ctx;
    const s = this.states[this.name];
    if (!s) return this.name;
    if (!this._entered) {
      this._entered = true;
      if (s.enter) s.enter(ctx, this.payload);
      // enter() may have transitioned already; let the new state start clean next frame.
      if (this.states[this.name] !== s) return this.name;
    }
    this._t += dt;
    if (s.update) s.update(dt, ctx, this);
    return this.name;
  }

  get state() {
    return this.name;
  }

  get timeInState() {
    return this._t;
  }
}

/**
 * True when nothing static blocks the segment. The gate for every "can the bot see me" check.
 * `ignoreRadius` trims both ends so a bot leaning on a wall, or a target flush against one, is
 * not permanently blind.
 * @param {{raycast:Function}} collider WorldCollider (or anything with the same raycast contract)
 */
export function hasLineOfSight(collider, from, to, ignoreRadius = 0.2) {
  if (!collider || typeof collider.raycast !== 'function') return true;
  _los0.copy(to).sub(from);
  const dist = _los0.length();
  if (dist < 1e-5) return true;
  _los0.multiplyScalar(1 / dist);
  const span = dist - ignoreRadius * 2;
  if (span <= 0) return true;
  _los1.copy(from).addScaledVector(_los0, ignoreRadius);
  return collider.raycast(_los1, _los0, span) === null;
}

/**
 * Best cover point: hidden from `threat`, close to `from`, not already claimed.
 * Scores hidden × near × unclaimed and returns the *original* entry (so the caller can
 * `claimed.add(result)`), or null when every candidate is a bad idea — a bot that stands still is
 * better than one that sprints into the open.
 * @param {Array<THREE.Vector3|{position:THREE.Vector3}>} coverPoints
 * @param {Set|Map|Array|null} [claimed] points other bots have taken
 * @param {object} [opts]
 * @param {number} [opts.maxRange=45]     candidates further than this score 0
 * @param {number} [opts.standHeight=1.5] eye height tested for full cover
 * @param {number} [opts.crouchHeight=0.7] eye height tested for partial (crouch) cover
 * @param {number} [opts.minRange=0]      ignore cover the bot is already standing on
 */
export function pickCover(coverPoints, from, threat, collider, claimed = null, opts = {}) {
  if (!coverPoints || coverPoints.length === 0) return null;
  const maxRange = opts.maxRange === undefined ? 45 : opts.maxRange;
  const standHeight = opts.standHeight === undefined ? 1.5 : opts.standHeight;
  const crouchHeight = opts.crouchHeight === undefined ? 0.7 : opts.crouchHeight;
  const minRange = opts.minRange === undefined ? 0 : opts.minRange;

  const isTaken = claimed
    ? typeof claimed.has === 'function'
      ? (p) => claimed.has(p)
      : (p) => claimed.indexOf(p) >= 0
    : () => false;

  _v3.set(threat.x - from.x, 0, threat.z - from.z);
  const towardThreat = _v3.lengthSq() > 1e-8 ? _v3.normalize() : null;

  let best = null;
  let bestScore = 0;
  for (let i = 0; i < coverPoints.length; i++) {
    const entry = coverPoints[i];
    const p = entry && entry.position ? entry.position : entry;
    if (!p || isTaken(entry)) continue;

    const dx = p.x - from.x;
    const dz = p.z - from.z;
    const dist = Math.sqrt(dx * dx + dz * dz);
    if (dist > maxRange || dist < minRange) continue;

    _v1.set(p.x, p.y + standHeight, p.z);
    let hidden = hasLineOfSight(collider, threat, _v1) ? 0 : 1;
    if (hidden === 0) {
      // Standing is exposed; crouching behind this may still work, at a discount.
      _v1.set(p.x, p.y + crouchHeight, p.z);
      if (!hasLineOfSight(collider, threat, _v1)) hidden = 0.45;
    }
    if (hidden === 0) continue;

    const near = 1 - dist / maxRange;
    let score = hidden * (0.25 + 0.75 * near * near);
    // Cover past the threat means running through their fire to get there.
    if (towardThreat && dist > 1e-4) {
      const align = (dx * towardThreat.x + dz * towardThreat.z) / dist;
      if (align > 0) score *= 1 - 0.55 * align;
    }
    if (score > bestScore) {
      bestScore = score;
      best = entry;
    }
  }
  return bestScore > 0 ? best : null;
}

/**
 * Deterministic PRNG — the games seed it so a "random" city looks the same every load.
 * mulberry32: 32 bits of state, passes practrand's small crush, one multiply-shift per call.
 * @param {number|string} seed
 * @returns {() => number} in [0,1)
 */
export function makeRandom(seed = 1) {
  let a;
  if (typeof seed === 'string') {
    a = 2166136261 >>> 0;
    for (let i = 0; i < seed.length; i++) {
      a ^= seed.charCodeAt(i);
      a = Math.imul(a, 16777619);
    }
    a >>>= 0;
  } else {
    a = (Math.abs(Math.trunc(seed)) || 1) >>> 0;
  }
  return function random() {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
