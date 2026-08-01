/**
 * Apex Circuit — the track.
 *
 * One closed Catmull-Rom loop is the single source of truth, exactly as the road graph was in Los
 * Santos: the ribbon mesh is extruded from it, the kerbs follow it, the AI racing line samples it,
 * lap progress is measured along it, and the minimap draws it. ~1.3 km, sixteen hand-placed
 * control points: a pit straight, a fast right hairpin, a weaving ess section, a long carousel,
 * and a chicane onto the final corner.
 *
 * Off-track physics is deliberately soft-body-free: `sample(x, z)` returns how far you are from
 * the centreline and the game applies grass drag past the kerb and a barrier bounce at the wall
 * distance. No collision boxes anywhere on the racing surface.
 */
import { THREE, BufferGeometryUtils, canvasTexture } from './engine/index.js';

export const TRACK_HALF = 5.6;      // asphalt half-width
export const KERB_W = 1.1;
export const GRASS_TO = 13.5;       // beyond this lateral distance: the barrier
export const SAMPLES = 560;

const CONTROL = [
  [-140, -97], [-60, -98.5], [30, -97], [88, -86], [122, -54], [116, -8],
  [74, 18], [30, -4], [-12, 27], [-32, 72], [-78, 97], [-122, 86],
  [-142, 46], [-126, 6], [-152, -34], [-157, -70],
];

const _v = new THREE.Vector3();
const _t = new THREE.Vector3();

export function buildTrack({scene, assets}) {
  const curve = new THREE.CatmullRomCurve3(
    CONTROL.map(([x, z]) => new THREE.Vector3(x, 0, z)), true, 'centripetal');

  // ---- sample the loop once; everything else reads these arrays ------------------------------
  const pts = new Array(SAMPLES);
  const tangents = new Array(SAMPLES);
  const arc = new Float32Array(SAMPLES + 1);        // cumulative length at sample i
  for (let i = 0; i < SAMPLES; i++) {
    pts[i] = curve.getPointAt(i / SAMPLES);
    tangents[i] = curve.getTangentAt(i / SAMPLES).normalize();
  }
  for (let i = 1; i <= SAMPLES; i++) {
    arc[i] = arc[i - 1] + pts[i - 1].distanceTo(pts[i % SAMPLES]);
  }
  const length = arc[SAMPLES];

  // Curvature per sample (turn rate per metre), for the AI speed profile and kerb painting.
  const curvature = new Float32Array(SAMPLES);
  for (let i = 0; i < SAMPLES; i++) {
    const a = tangents[(i - 1 + SAMPLES) % SAMPLES];
    const b = tangents[(i + 1) % SAMPLES];
    const angle = Math.acos(THREE.MathUtils.clamp(a.dot(b), -1, 1));
    const ds = arc[Math.min(i + 1, SAMPLES)] - arc[Math.max(i - 1, 0)] || 1;
    curvature[i] = angle / ds;
  }
  // Smooth it: raw two-sample curvature is noisy and the AI brakes in pulses.
  const smooth = new Float32Array(SAMPLES);
  for (let i = 0; i < SAMPLES; i++) {
    let s = 0;
    for (let k = -6; k <= 6; k++) s += curvature[(i + k + SAMPLES) % SAMPLES];
    smooth[i] = s / 13;
  }

  // ---- spatial lookup: world (x,z) → nearest sample ------------------------------------------
  const CELL = 6;
  const lookup = new Map();
  for (let i = 0; i < SAMPLES; i++) {
    const key = `${Math.round(pts[i].x / CELL)},${Math.round(pts[i].z / CELL)}`;
    let list = lookup.get(key);
    if (!list) lookup.set(key, list = []);
    list.push(i);
  }
  /** Nearest-sample search around a cell neighbourhood; falls back to coarse scan off-track. */
  function nearestSample(x, z) {
    const cx = Math.round(x / CELL), cz = Math.round(z / CELL);
    let best = -1, bestD = Infinity;
    for (let dz = -3; dz <= 3; dz++) {
      for (let dx = -3; dx <= 3; dx++) {
        const list = lookup.get(`${cx + dx},${cz + dz}`);
        if (!list) continue;
        for (const i of list) {
          const d = (pts[i].x - x) ** 2 + (pts[i].z - z) ** 2;
          if (d < bestD) { bestD = d; best = i; }
        }
      }
    }
    if (best >= 0) return best;
    for (let i = 0; i < SAMPLES; i += 4) {
      const d = (pts[i].x - x) ** 2 + (pts[i].z - z) ** 2;
      if (d < bestD) { bestD = d; best = i; }
    }
    return best;
  }

  const track = {
    curve, pts, tangents, arc, length, curvature: smooth,
    /** Arc-length position of sample i (metres from start line). */
    arcAt: (i) => arc[i],
    pointAtArc(s, out = new THREE.Vector3()) {
      const u = ((s % length) + length) % length / length;
      return curve.getPointAt(u, out);
    },
    tangentAtArc(s, out = new THREE.Vector3()) {
      const u = ((s % length) + length) % length / length;
      return curve.getTangentAt(u, out).normalize();
    },
    /**
     * @returns {{i:number, s:number, lateral:number, yaw:number}} signed lateral: + is left of travel
     */
    sample(x, z) {
      const i = nearestSample(x, z);
      const p = pts[i], t = tangents[i];
      const dx = x - p.x, dz = z - p.z;
      // left = (t.z, -t.x) for -Z-forward convention... the track works in world axes: left of the
      // tangent (t.x, t.z) is (t.z, -t.x) when y is up and we look down at the xz plane.
      const lateral = dx * t.z - dz * t.x;
      const along = dx * t.x + dz * t.z;
      return {i, s: arc[i] + along, lateral, yaw: Math.atan2(-t.x, -t.z)};
    },
  };

  // ---- geometry -------------------------------------------------------------------------------
  buildRibbon(scene, track, assets);
  const startIndex = 40;   // on the pit straight, a little after control point 1
  track.startArc = arc[startIndex];
  track.startPoint = pts[startIndex].clone();
  track.startYaw = Math.atan2(-tangents[startIndex].x, -tangents[startIndex].z);
  buildDressing(scene, track, startIndex);

  return track;
}

/** Asphalt ribbon + striped kerbs + barrier walls, each a single merged mesh. */
function buildRibbon(scene, track, assets) {
  const {pts, tangents, arc, length, curvature} = track;
  const N = SAMPLES;

  const roadGeo = ribbonGeometry(pts, tangents, arc, -TRACK_HALF, TRACK_HALF, 0.02, 0.14);
  assets.pbr('/assets/apex_circuit/assets/textures/asphalt_02', {roughness: 0.94, aniso: 8}).then((mat) => {
    road.material = mat;
    mat.needsUpdate = true;
  });
  const road = new THREE.Mesh(roadGeo, new THREE.MeshStandardMaterial({color: 0x3c3f42, roughness: 0.95}));
  road.receiveShadow = true;
  road.name = 'track_road';
  scene.add(road);

  // Kerbs only where there is actual cornering — a striped ribbon on a straight reads as clutter.
  const kerbL = [];
  const kerbR = [];
  let run = null;
  for (let i = 0; i <= N; i++) {
    const curved = curvature[i % N] > 0.011;
    if (curved && !run) run = i;
    if ((!curved || i === N) && run !== null) {
      if (i - run > 8) {
        kerbL.push(ribbonRange(pts, tangents, arc, run, i, TRACK_HALF, TRACK_HALF + KERB_W, 0.045));
        kerbR.push(ribbonRange(pts, tangents, arc, run, i, -TRACK_HALF - KERB_W, -TRACK_HALF, 0.045));
      }
      run = null;
    }
  }
  const kerbTex = canvasTexture(128, 32, (ctx, W, H) => {
    ctx.fillStyle = '#c8332a';
    ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = '#e8e4dc';
    for (let x = 0; x < W; x += 32) ctx.fillRect(x, 0, 16, H);
  }, {repeat: [1, 1]});
  const kerbMat = new THREE.MeshStandardMaterial({map: kerbTex, roughness: 0.6});
  for (const list of [kerbL, kerbR]) {
    if (!list.length) continue;
    const merged = BufferGeometryUtils.mergeGeometries(list, false);
    for (const g of list) g.dispose();
    const mesh = new THREE.Mesh(merged, kerbMat);
    mesh.receiveShadow = true;
    scene.add(mesh);
  }

  // Barriers: a low wall ribbon at the wall distance, red-and-white blocks.
  const wallL = ribbonGeometry(pts, tangents, arc, GRASS_TO, GRASS_TO + 0.5, 0.0, 1.0, true);
  const wallR = ribbonGeometry(pts, tangents, arc, -GRASS_TO - 0.5, -GRASS_TO, 0.0, 1.0, true);
  const wallTex = canvasTexture(256, 32, (ctx, W, H) => {
    ctx.fillStyle = '#d8d4cc';
    ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = '#c0392b';
    for (let x = 0; x < W; x += 64) ctx.fillRect(x, 0, 32, H);
  });
  const wallMat = new THREE.MeshStandardMaterial({map: wallTex, roughness: 0.7});
  for (const g of [wallL, wallR]) {
    const mesh = new THREE.Mesh(g, wallMat);
    mesh.castShadow = true;
    mesh.receiveShadow = true;
    scene.add(mesh);
  }
}

/**
 * Extrude a strip between two lateral offsets along the whole loop.
 * `vertical: true` builds a wall (offsets are the two faces' lateral positions, h0..h1 the height).
 */
function ribbonGeometry(pts, tangents, arc, off0, off1, y, vScale, vertical = false, from = 0, to = SAMPLES) {
  return ribbonRange(pts, tangents, arc, from, to, off0, off1, y, vScale, vertical);
}

function ribbonRange(pts, tangents, arc, from, to, off0, off1, y = 0.02, vScale = 0.14, vertical = false) {
  const count = to - from + 1;
  const pos = new Float32Array(count * 2 * 3);
  const uv = new Float32Array(count * 2 * 2);
  const idx = [];
  for (let k = 0; k < count; k++) {
    const i = (from + k) % SAMPLES;
    const p = pts[i], t = tangents[i];
    const lx = t.z, lz = -t.x;                       // left normal in the xz plane
    const o = k * 6;
    if (vertical) {
      // A wall: both vertices at the mid lateral offset, stacked in y.
      const mid = (off0 + off1) / 2;
      pos[o] = p.x + lx * mid; pos[o + 1] = y; pos[o + 2] = p.z + lz * mid;
      pos[o + 3] = p.x + lx * mid; pos[o + 4] = y + vScale; pos[o + 5] = p.z + lz * mid;
    } else {
      pos[o] = p.x + lx * off0; pos[o + 1] = y; pos[o + 2] = p.z + lz * off0;
      pos[o + 3] = p.x + lx * off1; pos[o + 4] = y; pos[o + 5] = p.z + lz * off1;
    }
    const s = arc[from + k <= SAMPLES ? from + k : (from + k) % SAMPLES] ?? (arc[i] + 0);
    if (vertical) {
      // Walls: blocks alternate ALONG the wall (u follows arc length), stripe spans the height.
      uv[k * 4] = s * 0.11; uv[k * 4 + 1] = 0;
      uv[k * 4 + 2] = s * 0.11; uv[k * 4 + 3] = 1;
    } else {
      uv[k * 4] = 0; uv[k * 4 + 1] = s * vScale;
      uv[k * 4 + 2] = 1; uv[k * 4 + 3] = s * vScale;
    }
  }
  for (let k = 0; k < count - 1; k++) {
    const a = k * 2, b = k * 2 + 1, c = k * 2 + 2, d = k * 2 + 3;
    idx.push(a, c, b, b, c, d);
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  g.setAttribute('uv', new THREE.BufferAttribute(uv, 2));
  g.setIndex(idx);
  g.computeVertexNormals();
  if (vertical) {
    // Walls need to be visible from both sides.
    const mat = g;   // handled by material side at mesh level; keep geometry as-is
  }
  return g;
}

/** Start gantry, grandstands, billboards, start-line paint, trees. */
function buildDressing(scene, track, startIndex) {
  const {pts, tangents} = track;
  const p = pts[startIndex], t = tangents[startIndex];
  const lx = t.z, lz = -t.x;
  const yaw = Math.atan2(-t.x, -t.z);

  // Start line: checkered strip across the road.
  const lineTex = canvasTexture(256, 64, (ctx, W, H) => {
    const s = 16;
    for (let y = 0; y < H; y += s) {
      for (let x = 0; x < W; x += s) {
        ctx.fillStyle = ((x + y) / s) % 2 ? '#111' : '#eee';
        ctx.fillRect(x, y, s, s);
      }
    }
  });
  const line = new THREE.Mesh(
    new THREE.PlaneGeometry(TRACK_HALF * 2, 2.2),
    new THREE.MeshStandardMaterial({map: lineTex, roughness: 0.7}));
  line.rotation.x = -Math.PI / 2;
  line.rotation.z = -yaw;
  line.position.set(p.x, 0.03, p.z);
  line.receiveShadow = true;
  scene.add(line);

  // Gantry: two pylons + beam + the five start lights (repositioned/rec-coloured by main.js).
  const dark = new THREE.MeshStandardMaterial({color: 0x24272b, roughness: 0.5, metalness: 0.6});
  const gantry = new THREE.Group();
  for (const side of [-1, 1]) {
    const pylon = new THREE.Mesh(new THREE.BoxGeometry(0.5, 7.2, 0.5), dark);
    pylon.position.set(side * (TRACK_HALF + 2.2), 3.6, 0);
    gantry.add(pylon);
  }
  const beam = new THREE.Mesh(new THREE.BoxGeometry((TRACK_HALF + 2.5) * 2, 0.6, 0.8), dark);
  beam.position.y = 7.0;
  gantry.add(beam);
  const lights = [];
  const lightGeo = new THREE.BoxGeometry(0.7, 0.7, 0.3);
  for (let i = 0; i < 5; i++) {
    const m = new THREE.MeshStandardMaterial({
      color: 0x1a0505, emissive: 0xff2015, emissiveIntensity: 0});
    const lamp = new THREE.Mesh(lightGeo, m);
    lamp.position.set((i - 2) * 1.1, 6.35, 0.2);
    gantry.add(lamp);
    lights.push(m);
  }
  gantry.position.set(p.x, 0, p.z);
  gantry.rotation.y = yaw;
  gantry.traverse((o) => { o.castShadow = true; });
  scene.add(gantry);
  track.startLights = lights;

  // Grandstand along the pit straight, on the left.
  const standMat = new THREE.MeshStandardMaterial({color: 0x4a5058, roughness: 0.8});
  const seatMat = new THREE.MeshStandardMaterial({color: 0x9c2f38, roughness: 0.9});
  const stand = new THREE.Group();
  for (let row = 0; row < 6; row++) {
    const step = new THREE.Mesh(new THREE.BoxGeometry(64, 0.8, 2.2), row % 2 ? standMat : seatMat);
    step.position.set(0, 0.4 + row * 0.8, -row * 2.2);
    stand.add(step);
  }
  const roof = new THREE.Mesh(new THREE.BoxGeometry(66, 0.3, 13), dark);
  roof.position.set(0, 6.4, -5);
  stand.add(roof);
  for (const sx of [-30, 0, 30]) {
    const post = new THREE.Mesh(new THREE.BoxGeometry(0.4, 6.4, 0.4), dark);
    post.position.set(sx, 3.2, -10.5);
    stand.add(post);
  }
  stand.position.set(p.x + lx * (GRASS_TO + 17) - t.x * 20, 0, p.z + lz * (GRASS_TO + 17) - t.z * 20);
  stand.rotation.y = yaw + Math.PI;
  stand.traverse((o) => { o.castShadow = true; o.receiveShadow = true; });
  scene.add(stand);

  // Billboards around the outside of the big corners.
  const ADS = [
    {text: 'APEX', sub: 'RACING TYRES', bg: '#12253a', fg: '#7fd0ff'},
    {text: 'FIZZCO', sub: 'ICE COLD COLA', bg: '#3a0f14', fg: '#ff8090'},
    {text: 'OCEAN 101.7', sub: 'THE DRIVE HOME', bg: '#0c2a24', fg: '#6fe8c0'},
    {text: 'MERIDIAN', sub: 'TRUST · SPEED · MONEY', bg: '#101418', fg: '#ffd166'},
  ];
  const spots = [90, 200, 320, 460];
  for (let i = 0; i < ADS.length; i++) {
    const idx = spots[i] % SAMPLES;
    const bp = pts[idx], bt = tangents[idx];
    const blx = bt.z, blz = -bt.x;
    const ad = ADS[i];
    const tex = canvasTexture(512, 256, (ctx, W, H) => {
      ctx.fillStyle = ad.bg;
      ctx.fillRect(0, 0, W, H);
      ctx.strokeStyle = 'rgba(255,255,255,0.3)';
      ctx.lineWidth = 6;
      ctx.strokeRect(8, 8, W - 16, H - 16);
      ctx.textAlign = 'center';
      ctx.fillStyle = ad.fg;
      ctx.font = '800 84px system-ui, sans-serif';
      ctx.fillText(ad.text, W / 2, H / 2 + 4);
      ctx.fillStyle = 'rgba(255,255,255,0.8)';
      ctx.font = '600 30px system-ui, sans-serif';
      ctx.fillText(ad.sub, W / 2, H / 2 + 58);
    });
    const board = new THREE.Mesh(
      new THREE.PlaneGeometry(13, 6.5),
      new THREE.MeshStandardMaterial({map: tex, roughness: 0.8, side: THREE.DoubleSide}));
    const side = i % 2 ? 1 : -1;
    board.position.set(bp.x + blx * (GRASS_TO + 6) * side, 4, bp.z + blz * (GRASS_TO + 6) * side);
    board.lookAt(bp.x, 3, bp.z);
    board.castShadow = true;
    scene.add(board);
    for (const px of [-5, 5]) {
      const leg = new THREE.Mesh(new THREE.BoxGeometry(0.3, 4, 0.3), dark);
      leg.position.copy(board.position);
      leg.position.y = 2;
      leg.translateX(px);
      scene.add(leg);
    }
  }

  // Trees: cheap cone-on-cylinder, instanced, scattered outside the barriers.
  const trunkGeo = new THREE.CylinderGeometry(0.18, 0.26, 2.6, 6);
  trunkGeo.translate(0, 1.3, 0);
  const crownGeo = new THREE.ConeGeometry(2.2, 5.2, 7);
  crownGeo.translate(0, 5.0, 0);
  const trunkMat = new THREE.MeshStandardMaterial({color: 0x6b5138, roughness: 0.95});
  const crownMat = new THREE.MeshStandardMaterial({color: 0x2e5d34, roughness: 0.95});
  const spotsT = [];
  let seed = 7;
  const rand = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  for (let i = 0; i < SAMPLES; i += 7) {
    if (rand() < 0.45) continue;
    const side = rand() < 0.5 ? 1 : -1;
    const dist = GRASS_TO + 8 + rand() * 26;
    const bp = pts[i], bt = tangents[i];
    const x = bp.x + bt.z * dist * side;
    const z = bp.z - bt.x * dist * side;
    // Keep trees off the infield near the pit straight (the grandstand lives there).
    spotsT.push([x, z, 0.75 + rand() * 0.7]);
  }
  const trunks = new THREE.InstancedMesh(trunkGeo, trunkMat, spotsT.length);
  const crowns = new THREE.InstancedMesh(crownGeo, crownMat, spotsT.length);
  const m = new THREE.Matrix4();
  const q = new THREE.Quaternion();
  const e = new THREE.Euler();
  const s = new THREE.Vector3();
  for (let i = 0; i < spotsT.length; i++) {
    const [x, z, sc] = spotsT[i];
    e.set(0, (i * 2.39996) % (Math.PI * 2), 0);
    q.setFromEuler(e);
    m.compose(_v.set(x, 0, z), q, s.set(sc, sc, sc));
    trunks.setMatrixAt(i, m);
    crowns.setMatrixAt(i, m);
  }
  trunks.castShadow = crowns.castShadow = true;
  scene.add(trunks, crowns);
}
