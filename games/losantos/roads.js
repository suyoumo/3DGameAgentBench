/**
 * The road network — the single structure the whole city is derived from.
 *
 * This file is deliberately the first one written and the one with no THREE dependencies beyond
 * `Vector3`, because five separate systems have to agree about where a road is: the geometry builder
 * lays asphalt on it, traffic drives lanes along it, the police route down it, missions place
 * checkpoints on it, and the minimap draws it. Every one of those was a separate hard-coded list in
 * the first draft and they immediately disagreed — a mission checkpoint inside a building, traffic
 * driving through a park. One graph, five readers, no duplication.
 *
 * The graph is a grid, and the grid is *unevenly spaced* on purpose. A perfect Manhattan lattice
 * reads as a test scene: every corner looks like every other corner and the player has no landmarks
 * to navigate by. Varying the spacing 72–90 m gives short blocks downtown and long ones at the edge,
 * which is what a real city does and what makes "two blocks north of the tower" a usable thought.
 *
 * ## Lanes
 *
 * Right-hand traffic, one lane each way, lane centre `LANE` metres right of the centreline. "Right"
 * is `(-f.z, 0, f.x)` for a forward `f` — check it against the engine's -Z forward: f = (0,0,-1)
 * gives (1,0,0) = +X, which is the right hand of something facing north. Get this backwards and every
 * car in the city drives head-on into oncoming traffic, which is a very funny bug to look at once.
 *
 * ## Corners
 *
 * A car that steers straight at the next intersection's lane point and then switches lanes on
 * arrival cuts the corner across oncoming traffic. So a route through a node produces *two* points
 * either side of it — `entry` on the inbound lane, `exit` on the outbound — and the car drives
 * through both. That single change is the difference between traffic that turns and traffic that
 * pivots like a tank.
 */
import { THREE } from '../engine/index.js';

/** Metres from a road's centreline to the middle of a travel lane. */
export const LANE = 3.4;

/** How far before/after an intersection a turning car aims, so corners are rounded not clipped. */
export const CORNER = 8.5;

/** Road classes. `width` is asphalt only — sidewalks are added outside it by the city builder. */
export const ROAD_CLASS = {
  avenue: {width: 21, speed: 22, lanes: 2},
  street: {width: 13, speed: 15, lanes: 1},
};

const _f = new THREE.Vector3();

/**
 * @typedef {object} RoadNode
 * @property {number} id
 * @property {number} x @property {number} z
 * @property {number} ix @property {number} iz  grid indices, for neighbour lookup
 * @property {number[]} links  neighbouring node ids
 * @property {number} width    widest road meeting here, for the intersection patch
 */

/**
 * @typedef {object} RoadSegment
 * @property {number} a @property {number} b   node ids, a < b
 * @property {'x'|'z'} axis
 * @property {'avenue'|'street'} cls
 * @property {number} width @property {number} speed
 * @property {number} length
 */

export class RoadNetwork {
  /**
   * @param {object} opts
   * @param {number[]} opts.xs   world x of each grid column, ascending
   * @param {number[]} opts.zs   world z of each grid row, ascending
   * @param {number[]} [opts.avenueRows]  grid row indices that are wide avenues
   * @param {number[]} [opts.avenueCols]
   */
  constructor({xs, zs, avenueRows = [], avenueCols = []}) {
    this.xs = xs;
    this.zs = zs;
    this.avenueRows = new Set(avenueRows);
    this.avenueCols = new Set(avenueCols);

    /** @type {RoadNode[]} */
    this.nodes = [];
    /** @type {RoadSegment[]} */
    this.segments = [];
    this.#index = new Map();   // 'ix,iz' -> node id

    for (let iz = 0; iz < zs.length; iz++) {
      for (let ix = 0; ix < xs.length; ix++) {
        const id = this.nodes.length;
        this.nodes.push({id, x: xs[ix], z: zs[iz], ix, iz, links: [], width: 0});
        this.#index.set(`${ix},${iz}`, id);
      }
    }

    // Every orthogonally adjacent pair gets a segment. Deliberately no holes: a missing interior
    // edge makes dead ends, and a dead end is where traffic piles up and a pursuit becomes a
    // stalemate. Variety comes from what fills the *blocks*, not from an irregular graph.
    for (let iz = 0; iz < zs.length; iz++) {
      for (let ix = 0; ix < xs.length; ix++) {
        if (ix + 1 < xs.length) this.#link(ix, iz, ix + 1, iz, 'x');
        if (iz + 1 < zs.length) this.#link(ix, iz, ix, iz + 1, 'z');
      }
    }

    this.bounds = {
      minX: xs[0], maxX: xs[xs.length - 1],
      minZ: zs[0], maxZ: zs[zs.length - 1],
    };
    this.extent = Math.max(this.bounds.maxX - this.bounds.minX,
                           this.bounds.maxZ - this.bounds.minZ);
  }

  #index;
  /** Adjacency as a Map<`a,b`, segment> so `segmentBetween` is O(1) in the hot AI path. */
  #edges = new Map();

  #link(ix1, iz1, ix2, iz2, axis) {
    const a = this.#index.get(`${ix1},${iz1}`);
    const b = this.#index.get(`${ix2},${iz2}`);
    const na = this.nodes[a], nb = this.nodes[b];
    // A segment is an avenue if the *line it runs along* is one: a horizontal segment inherits from
    // its row, a vertical one from its column.
    const isAvenue = axis === 'x' ? this.avenueRows.has(iz1) : this.avenueCols.has(ix1);
    const cls = isAvenue ? 'avenue' : 'street';
    const c = ROAD_CLASS[cls];
    const seg = {
      a, b, axis, cls, width: c.width, speed: c.speed,
      length: Math.hypot(nb.x - na.x, nb.z - na.z),
    };
    this.segments.push(seg);
    na.links.push(b);
    nb.links.push(a);
    na.width = Math.max(na.width, c.width);
    nb.width = Math.max(nb.width, c.width);
    this.#edges.set(`${a},${b}`, seg);
    this.#edges.set(`${b},${a}`, seg);
  }

  node(id) { return this.nodes[id]; }
  nodeAt(ix, iz) { return this.nodes[this.#index.get(`${ix},${iz}`)] ?? null; }
  segmentBetween(a, b) { return this.#edges.get(`${a},${b}`) ?? null; }

  /**
   * Lane point: the middle of the right-hand travel lane, `t` of the way from node `a` to node `b`.
   *
   * `t` is a fraction so callers do not have to know segment lengths, and the offset is applied
   * *after* the interpolation so it is exactly LANE metres off the centreline at every t rather than
   * pinched at the ends.
   */
  lanePoint(a, b, t, out = new THREE.Vector3()) {
    const na = this.nodes[a], nb = this.nodes[b];
    const dx = nb.x - na.x, dz = nb.z - na.z;
    const len = Math.hypot(dx, dz) || 1;
    const fx = dx / len, fz = dz / len;
    const lanes = ROAD_CLASS[this.segmentBetween(a, b)?.cls ?? 'street'].lanes;
    // Two-lane avenues put through traffic in the outer lane, which keeps the inner one clear for
    // the player to overtake in. It is also just what a wide road looks like when it is busy.
    const off = lanes > 1 ? LANE * 1.75 : LANE;
    return out.set(
      na.x + dx * t + -fz * off,
      0,
      na.z + dz * t + fx * off);
  }

  /** Distance `d` metres along a→b instead of a fraction. Clamped to the segment. */
  lanePointAt(a, b, d, out = new THREE.Vector3()) {
    const seg = this.segmentBetween(a, b);
    const len = seg ? seg.length : 1;
    return this.lanePoint(a, b, THREE.MathUtils.clamp(d / len, 0, 1), out);
  }

  /** Yaw for a car travelling a→b, in the engine's -Z-forward convention. */
  laneYaw(a, b) {
    const na = this.nodes[a], nb = this.nodes[b];
    return Math.atan2(-(nb.x - na.x), -(nb.z - na.z));
  }

  /**
   * Where a route may go next.
   * @param {number} at   node being entered
   * @param {number} from node just left, excluded so cars do not U-turn on open road
   * @returns {number[]} at least one id; a dead end returns `[from]` rather than nothing
   */
  exitsFrom(at, from) {
    const links = this.nodes[at].links;
    if (from === -1 || links.length === 1) return links;
    const out = links.filter((n) => n !== from);
    return out.length ? out : links;
  }

  /**
   * Turn a node sequence into the point list a vehicle actually drives.
   *
   * Each interior node contributes two points — one on the inbound lane before it, one on the
   * outbound lane after it. See the file header: aiming at the node itself makes cars cut corners
   * across the oncoming lane.
   *
   * @param {number[]} route node ids, length >= 2
   * @returns {THREE.Vector3[]}
   */
  pathPoints(route) {
    const pts = [];
    if (route.length < 2) return pts;
    pts.push(this.lanePointAt(route[0], route[1], 0));
    for (let i = 1; i < route.length - 1; i++) {
      const prev = route[i - 1], at = route[i], next = route[i + 1];
      const inLen = this.segmentBetween(prev, at)?.length ?? 40;
      pts.push(this.lanePointAt(prev, at, Math.max(inLen * 0.5, inLen - CORNER)));
      pts.push(this.lanePointAt(at, next, CORNER));
    }
    const last = route.length - 1;
    pts.push(this.lanePointAt(route[last - 1], route[last],
                              this.segmentBetween(route[last - 1], route[last])?.length ?? 40));
    return pts;
  }

  /**
   * Shortest route by road distance. Dijkstra over 49 nodes is microseconds, and the alternative —
   * "drive at the target and hope" — walks police cars into buildings for twenty seconds at a time.
   * @returns {number[]} node ids from `start` to `goal`, or `[]` if unreachable
   */
  route(start, goal) {
    if (start === goal) return [start];
    const n = this.nodes.length;
    const dist = new Float64Array(n).fill(Infinity);
    const prev = new Int32Array(n).fill(-1);
    const done = new Uint8Array(n);
    dist[start] = 0;
    for (;;) {
      let u = -1, best = Infinity;
      for (let i = 0; i < n; i++) if (!done[i] && dist[i] < best) { best = dist[i]; u = i; }
      if (u === -1) break;
      if (u === goal) break;
      done[u] = 1;
      for (const v of this.nodes[u].links) {
        if (done[v]) continue;
        const w = this.segmentBetween(u, v)?.length ?? 1;
        if (dist[u] + w < dist[v]) { dist[v] = dist[u] + w; prev[v] = u; }
      }
    }
    if (dist[goal] === Infinity) return [];
    const out = [goal];
    for (let at = goal; prev[at] !== -1; at = prev[at]) out.unshift(prev[at]);
    return out;
  }

  /** Nearest intersection to a world point. */
  nearestNode(x, z) {
    let best = 0, bd = Infinity;
    for (const nd of this.nodes) {
      const d = (nd.x - x) ** 2 + (nd.z - z) ** 2;
      if (d < bd) { bd = d; best = nd.id; }
    }
    return best;
  }

  /**
   * The lane a world point is closest to, as a directed pair plus how far along it.
   *
   * This is what turns "the player is somewhere" into "the player is on 5th heading north", which is
   * what a pursuit needs in order to route to them and what the GPS needs in order to draw a line.
   * @returns {{a:number, b:number, t:number, distance:number}}
   */
  nearestLane(x, z) {
    let best = {a: 0, b: 1, t: 0, distance: Infinity};
    for (const seg of this.segments) {
      const na = this.nodes[seg.a], nb = this.nodes[seg.b];
      const dx = nb.x - na.x, dz = nb.z - na.z;
      const len2 = dx * dx + dz * dz;
      const t = THREE.MathUtils.clamp(((x - na.x) * dx + (z - na.z) * dz) / len2, 0, 1);
      const px = na.x + dx * t, pz = na.z + dz * t;
      const d = Math.hypot(x - px, z - pz);
      if (d >= best.distance) continue;
      // Direction is decided by which side of the centreline the point is on, because that is what
      // decides which lane it is *in*. Right of the a→b direction means it is travelling a→b.
      const len = Math.sqrt(len2);
      const side = (x - px) * (-dz / len) + (z - pz) * (dx / len);
      best = side >= 0
        ? {a: seg.a, b: seg.b, t, distance: d}
        : {a: seg.b, b: seg.a, t: 1 - t, distance: d};
    }
    return best;
  }

  /** Is this point on asphalt? Used to keep pedestrians on the pavement and to score off-roading. */
  onRoad(x, z, margin = 0) {
    for (const seg of this.segments) {
      const na = this.nodes[seg.a], nb = this.nodes[seg.b];
      const dx = nb.x - na.x, dz = nb.z - na.z;
      const len2 = dx * dx + dz * dz;
      const t = THREE.MathUtils.clamp(((x - na.x) * dx + (z - na.z) * dz) / len2, 0, 1);
      const px = na.x + dx * t, pz = na.z + dz * t;
      if (Math.hypot(x - px, z - pz) <= seg.width * 0.5 + margin) return true;
    }
    return false;
  }

  /**
   * Blocks: the rectangles *between* four adjacent intersections, inset by each road's half width.
   *
   * The city builder fills these. Returning them as data rather than building geometry here keeps
   * this file free of art decisions — a block is a fact about the road grid, what goes in it is not.
   * @returns {Array<{minX:number,maxX:number,minZ:number,maxZ:number,ix:number,iz:number,
   *                  cx:number,cz:number,w:number,d:number}>}
   */
  blocks(pad = 1.5) {
    const out = [];
    for (let iz = 0; iz + 1 < this.zs.length; iz++) {
      for (let ix = 0; ix + 1 < this.xs.length; ix++) {
        const wLeft = (this.avenueCols.has(ix) ? ROAD_CLASS.avenue : ROAD_CLASS.street).width;
        const wRight = (this.avenueCols.has(ix + 1) ? ROAD_CLASS.avenue : ROAD_CLASS.street).width;
        const wTop = (this.avenueRows.has(iz) ? ROAD_CLASS.avenue : ROAD_CLASS.street).width;
        const wBot = (this.avenueRows.has(iz + 1) ? ROAD_CLASS.avenue : ROAD_CLASS.street).width;
        const minX = this.xs[ix] + wLeft * 0.5 + pad;
        const maxX = this.xs[ix + 1] - wRight * 0.5 - pad;
        const minZ = this.zs[iz] + wTop * 0.5 + pad;
        const maxZ = this.zs[iz + 1] - wBot * 0.5 - pad;
        if (maxX - minX < 8 || maxZ - minZ < 8) continue;
        out.push({
          minX, maxX, minZ, maxZ, ix, iz,
          cx: (minX + maxX) * 0.5, cz: (minZ + maxZ) * 0.5,
          w: maxX - minX, d: maxZ - minZ,
        });
      }
    }
    return out;
  }

  /**
   * A random legal spawn pose in a travel lane.
   * @param {() => number} rng
   * @returns {{position:THREE.Vector3, yaw:number, from:number, to:number, t:number}}
   */
  randomLanePose(rng, {minLength = 30} = {}) {
    const candidates = this.segments.filter((s) => s.length >= minLength);
    const seg = candidates[Math.floor(rng() * candidates.length)] ?? this.segments[0];
    const flip = rng() < 0.5;
    const from = flip ? seg.b : seg.a;
    const to = flip ? seg.a : seg.b;
    const t = 0.12 + rng() * 0.76;
    return {
      position: this.lanePoint(from, to, t),
      yaw: this.laneYaw(from, to),
      from, to, t,
    };
  }

  /** Unit forward of a→b, for anything that needs to face along a lane. */
  laneForward(a, b, out = _f) {
    const na = this.nodes[a], nb = this.nodes[b];
    return out.set(nb.x - na.x, 0, nb.z - na.z).normalize();
  }
}

/**
 * Los Santos' own grid.
 *
 * Spacings run 78–96 m and are not symmetric, so no two blocks are the same size and the player
 * builds a mental map from shapes rather than from counting. The two avenues cross at the origin,
 * which puts the widest intersection in the middle of downtown — where the tallest towers go, where
 * traffic is densest, and where a pursuit is hardest. That is one decision doing three jobs.
 */
export function buildLosSantosRoads() {
  return new RoadNetwork({
    xs: [-246, -158, -80, 0, 90, 174, 252],
    zs: [-252, -162, -84, 0, 78, 168, 246],
    avenueRows: [3],
    avenueCols: [3],
  });
}
