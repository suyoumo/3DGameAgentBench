/**
 * Los Santos — the city itself: asphalt, markings, sidewalks, buildings, lights, palms, billboards.
 *
 * Everything visible and static is built here from the road graph, merged aggressively: the whole
 * city renders in ~35 static draw calls. Two decisions carry the look. Buildings are built as
 * *separate wall planes* rather than boxes, so each wall's UVs can be scaled to keep a window
 * exactly 3.2 m wide on every building — a box's shared UVs would stretch windows on every
 * non-square footprint. And the facades are canvas-composited over the downloaded photo textures
 * (brick/concrete/plaster) with a matching roughness/metalness canvas and an emissive-window
 * canvas, so at night the city lights up window-by-window without any extra geometry.
 */
import { THREE, BufferGeometryUtils, canvasTexture, makeRandom, setFog } from './engine/index.js';
import { ROAD_CLASS } from './roads.js';

export const CURB = 0.16;          // sidewalk height; the collider steps up it, cars visually ignore it
export const SIDEWALK_W = 4.2;     // block edge strip reserved for pavement
const STOREY = 3.6;
const GROUND_FLOOR = 4.2;
const WINDOW_W = 3.2;              // one facade window column, metres

const _m = new THREE.Matrix4();
const _q = new THREE.Quaternion();
const _s = new THREE.Vector3(1, 1, 1);
const _p = new THREE.Vector3();
const _e = new THREE.Euler();

/* ------------------------------------------------------------------------------------------------
 * Small geometry helpers. `scaleUV` in engine/world.js is private, so the city carries its own.
 * ---------------------------------------------------------------------------------------------- */

function tileUV(g, su, sv) {
  if (su === 1 && sv === 1) return g;
  const uv = g.attributes.uv;
  for (let i = 0; i < uv.count; i++) uv.setXY(i, uv.getX(i) * su, uv.getY(i) * sv);
  return g;
}

/** Vertical wall quad. PlaneGeometry faces +Z, so yaw 0 = wall whose outside faces +Z. */
function wallGeo(w, h, cx, cy, cz, yaw, su = 1, sv = 1) {
  const g = new THREE.PlaneGeometry(w, h);
  tileUV(g, su, sv);
  g.rotateY(yaw);
  g.translate(cx, cy, cz);
  return g;
}

/** Horizontal quad facing +Y, spanning x (width) and z (depth). */
function floorGeo(w, d, cx, cy, cz, su = 1, sv = 1) {
  const g = new THREE.PlaneGeometry(w, d);
  tileUV(g, su, sv);
  g.rotateX(-Math.PI / 2);
  g.translate(cx, cy, cz);
  return g;
}

function boxG(w, h, d, cx, cy, cz, yaw = 0, su = 1, sv = 1) {
  const g = new THREE.BoxGeometry(w, h, d);
  tileUV(g, su, sv);
  if (yaw) g.rotateY(yaw);
  g.translate(cx, cy, cz);
  return g;
}

function mergeInto(scene, geos, material, name, {shadow = true, receive = true} = {}) {
  if (!geos.length) return null;
  const merged = BufferGeometryUtils.mergeGeometries(geos, false);
  for (const g of geos) g.dispose();
  const mesh = new THREE.Mesh(merged, material);
  mesh.name = name;
  mesh.castShadow = shadow;
  mesh.receiveShadow = receive;
  scene.add(mesh);
  return mesh;
}

/* ------------------------------------------------------------------------------------------------
 * Facade textures.
 *
 * One shared window-rect table drives three canvases (diffuse 1024², ARM 512², emissive 512²), so a
 * lit window at night lands exactly on the glass painted by day. Canvas y ↔ v is `(1 - v) * size`
 * (CanvasTexture flipY), so "lower floor" = larger canvas y — normal drawing intuition holds.
 * ---------------------------------------------------------------------------------------------- */

const FACADE_KINDS = {
  glass:    {rough: 0.35, litRatio: 0.30, photo: null,
             tint: 'rgba(24,32,40,1)'},
  concrete: {rough: 0.72, litRatio: 0.38, photo: 'concrete_wall_008',
             tint: 'rgba(118,112,104,0.82)'},
  brick:    {rough: 0.85, litRatio: 0.42, photo: 'brick_wall_10',
             tint: 'rgba(118,78,60,0.75)'},
  stucco:   {rough: 0.78, litRatio: 0.34, photo: 'painted_plaster_wall',
             tint: 'rgba(146,134,116,0.82)'},
};

/** 8×8 grid of normalized window rects + per-window night state. */
function windowTable(rng, kindName) {
  const rects = [];
  for (let r = 0; r < 8; r++) {
    for (let c = 0; c < 8; c++) {
      let u0, u1, v0, v1;
      if (kindName === 'glass') {          // continuous glazing, thin mullions
        u0 = (c + 0.035) / 8; u1 = (c + 0.965) / 8;
        v0 = (r + 0.06) / 8;  v1 = (r + 0.94) / 8;
      } else if (kindName === 'brick') {   // narrow tall punched windows
        u0 = (c + 0.30) / 8; u1 = (c + 0.70) / 8;
        v0 = (r + 0.18) / 8; v1 = (r + 0.88) / 8;
      } else {                             // square punched windows
        u0 = (c + 0.22) / 8; u1 = (c + 0.78) / 8;
        v0 = (r + 0.24) / 8; v1 = (r + 0.82) / 8;
      }
      rects.push({
        u0, u1, v0, v1, r, c,
        lit: rng() < FACADE_KINDS[kindName].litRatio,
        warm: rng() < 0.72,
        bright: 0.45 + rng() * 0.55,
        curtain: rng() < 0.22,
      });
    }
  }
  return rects;
}

/** Draw the photo texture tiled 2×2 as the base layer, then multiply a tint over it. */
function photoBase(ctx, img, size, tint) {
  if (img) {
    const half = size / 2;
    for (let y = 0; y < 2; y++) for (let x = 0; x < 2; x++) {
      ctx.drawImage(img, x * half, y * half, half, half);
    }
    ctx.globalCompositeOperation = 'multiply';
    ctx.fillStyle = tint;
    ctx.fillRect(0, 0, size, size);
    ctx.globalCompositeOperation = 'source-over';
  } else {
    ctx.fillStyle = tint;
    ctx.fillRect(0, 0, size, size);
  }
}

function facadeDiffuse(kindName, table, img) {
  const S = 1024;
  return canvasTexture(S, S, (ctx) => {
    const kind = FACADE_KINDS[kindName];
    photoBase(ctx, img, S, kind.tint);

    // Floor bands: a subtle darker line at every storey so height reads even at distance.
    ctx.fillStyle = 'rgba(0,0,0,0.16)';
    for (let r = 0; r <= 8; r++) ctx.fillRect(0, (r / 8) * S - 2, S, 4);

    for (const w of table) {
      const x = w.u0 * S, y = (1 - w.v1) * S;
      const ww = (w.u1 - w.u0) * S, wh = (w.v1 - w.v0) * S;
      // Frame first (slightly larger), then glass.
      if (kindName !== 'glass') {
        ctx.fillStyle = kindName === 'brick' ? 'rgba(232,228,218,0.9)' : 'rgba(40,42,46,0.85)';
        ctx.fillRect(x - 3, y - 3, ww + 6, wh + 6);
        // Sill under the window.
        ctx.fillStyle = 'rgba(0,0,0,0.28)';
        ctx.fillRect(x - 4, y + wh + 2, ww + 8, 3);
      }
      // Glass: dark blue-grey with a diagonal sky gradient so panes differ subtly.
      const g = ctx.createLinearGradient(x, y, x + ww, y + wh);
      const k = 0.85 + 0.3 * ((w.r * 13 + w.c * 7) % 5) / 5;
      g.addColorStop(0, `rgb(${34 * k | 0},${46 * k | 0},${58 * k | 0})`);
      g.addColorStop(1, `rgb(${18 * k | 0},${24 * k | 0},${32 * k | 0})`);
      ctx.fillStyle = g;
      ctx.fillRect(x, y, ww, wh);
      if (kindName === 'glass') {
        // Mullion cross on the big panes.
        ctx.fillStyle = 'rgba(10,12,14,0.8)';
        ctx.fillRect(x + ww / 2 - 1.5, y, 3, wh);
      }
    }
    if (kindName === 'stucco') {
      // Balcony band on alternating floors.
      ctx.fillStyle = 'rgba(255,255,255,0.13)';
      for (let r = 0; r < 8; r += 2) ctx.fillRect(0, (1 - (r + 0.16) / 8) * S, S, 8);
    }
  });
}

/** R unused, G = roughness, B = metalness — assigned to both roughnessMap and metalnessMap. */
function facadeARM(kindName, table) {
  const S = 512;
  return canvasTexture(S, S, (ctx) => {
    const rough = FACADE_KINDS[kindName].rough;
    ctx.fillStyle = `rgb(255,${rough * 255 | 0},0)`;
    ctx.fillRect(0, 0, S, S);
    ctx.fillStyle = 'rgb(255,30,76)';           // glass: rough 0.12, metal 0.3
    for (const w of table) {
      ctx.fillRect(w.u0 * S, (1 - w.v1) * S, (w.u1 - w.u0) * S, (w.v1 - w.v0) * S);
    }
  }, {srgb: false});
}

function facadeEmissive(table) {
  const S = 512;
  return canvasTexture(S, S, (ctx) => {
    ctx.fillStyle = '#000';
    ctx.fillRect(0, 0, S, S);
    for (const w of table) {
      if (!w.lit) continue;
      const x = w.u0 * S, y = (1 - w.v1) * S;
      const ww = (w.u1 - w.u0) * S;
      let wh = (w.v1 - w.v0) * S;
      let yy = y;
      if (w.curtain) { wh *= 0.5; yy = y + wh; }   // bottom half lit, curtain above
      const b = w.bright;
      ctx.fillStyle = w.warm
        ? `rgba(255,${207 * b | 0},${143 * b | 0},${b})`
        : `rgba(${207 * b | 0},${230 * b | 0},255,${b})`;
      ctx.fillRect(x, yy, ww, wh);
      // Soft halo so bloom catches the window.
      ctx.fillStyle = w.warm ? 'rgba(255,190,120,0.10)' : 'rgba(190,220,255,0.10)';
      ctx.fillRect(x - 5, yy - 5, ww + 10, wh + 10);
    }
  });
}

/* ------------------------------------------------------------------------------------------------
 * Storefront band: the ground floor every player actually looks at.
 * ---------------------------------------------------------------------------------------------- */

const SHOPS = ['MARKET', 'LAUNDRY', '24H DINER', 'PHARMACY', 'BARBER', 'TACOS', 'LIQUOR',
               'NOODLE BAR', 'COFFEE', 'PAWN SHOP', 'RECORDS', 'FLORIST'];
const SIGN_COLORS = ['#ff9c4a', '#5ad0ff', '#ff6076', '#7dffa8', '#ffd166', '#c792ff'];

function storefrontTextures(rng) {
  const W = 1024, H = 256;               // 3 bays per tile = 19.2 m × 4.2 m
  const bays = [];
  for (let b = 0; b < 3; b++) {
    bays.push({
      shop: SHOPS[Math.floor(rng() * SHOPS.length)],
      color: SIGN_COLORS[Math.floor(rng() * SIGN_COLORS.length)],
      door: rng() < 0.6,
      lit: rng() < 0.55,
    });
  }
  const diff = canvasTexture(W, H, (ctx) => {
    ctx.fillStyle = '#2a2c30';
    ctx.fillRect(0, 0, W, H);
    for (let b = 0; b < 3; b++) {
      const x0 = b * (W / 3), bw = W / 3;
      // Signage band on top.
      ctx.fillStyle = '#17181c';
      ctx.fillRect(x0 + 4, 8, bw - 8, 54);
      ctx.fillStyle = bays[b].color;
      ctx.font = '700 34px system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(bays[b].shop, x0 + bw / 2, 37);
      // Glass with mullions.
      const gy = 70, gh = H - gy - 34;
      ctx.fillStyle = '#101820';
      ctx.fillRect(x0 + 10, gy, bw - 20, gh);
      ctx.fillStyle = '#0a0c10';
      for (let m = 1; m < 4; m++) ctx.fillRect(x0 + 10 + (bw - 20) * m / 4 - 2, gy, 4, gh);
      // Faint interior glow visible through the glass by day.
      const g = ctx.createLinearGradient(0, gy, 0, gy + gh);
      g.addColorStop(0, 'rgba(255,214,150,0.10)');
      g.addColorStop(1, 'rgba(255,214,150,0.02)');
      ctx.fillStyle = g;
      ctx.fillRect(x0 + 10, gy, bw - 20, gh);
      if (bays[b].door) {
        ctx.fillStyle = '#1c2430';
        ctx.fillRect(x0 + bw / 2 - 34, gy + 6, 68, gh - 6);
        ctx.strokeStyle = 'rgba(255,255,255,0.25)';
        ctx.strokeRect(x0 + bw / 2 - 34, gy + 6, 68, gh - 6);
      }
      // Bulkhead at the bottom.
      ctx.fillStyle = '#34363c';
      ctx.fillRect(x0 + 4, H - 30, bw - 8, 30);
    }
  });
  const emit = canvasTexture(W, H, (ctx) => {
    ctx.fillStyle = '#000';
    ctx.fillRect(0, 0, W, H);
    for (let b = 0; b < 3; b++) {
      if (!bays[b].lit) continue;
      const x0 = b * (W / 3), bw = W / 3;
      ctx.fillStyle = bays[b].color;
      ctx.font = '700 34px system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(bays[b].shop, x0 + bw / 2, 37);
      const gy = 70, gh = H - gy - 34;
      // Shop-interior glow: brighter at the top where the ceiling lights would be, cut by the
      // same mullions the diffuse draws — a solid rect here reads as a glowing paper wall at night.
      const g = ctx.createLinearGradient(0, gy, 0, gy + gh);
      g.addColorStop(0, 'rgba(255,196,120,0.34)');
      g.addColorStop(1, 'rgba(255,170,90,0.10)');
      ctx.fillStyle = g;
      ctx.fillRect(x0 + 10, gy, bw - 20, gh);
      ctx.fillStyle = '#000';
      for (let m = 1; m < 4; m++) ctx.fillRect(x0 + 10 + (bw - 20) * m / 4 - 2, gy, 4, gh);
      ctx.fillRect(x0 + bw / 2 - 34, gy + 6, 68, gh - 6);   // the door stays dark
    }
  });
  return {diff, emit};
}

/* ------------------------------------------------------------------------------------------------
 * Billboards. Original names — GTA flavour, no GTA IP.
 * ---------------------------------------------------------------------------------------------- */

const ADS = [
  {top: 'LOS SANTOS', sub: 'THE CITY THAT NEVER SLOWS', bg: '#12253a', fg: '#7fd0ff'},
  {top: 'MERIDIAN TRUST', sub: 'BANK ON IT', bg: '#101418', fg: '#ffd166'},
  {top: 'FIZZCO COLA', sub: 'ICE COLD · ALWAYS', bg: '#3a0f14', fg: '#ff8090'},
  {top: 'SUNSET HILLS', sub: '★ STARS LIVE HERE ★', bg: '#2a1436', fg: '#e0a8ff'},
  {top: 'OCEAN 101.7', sub: 'ALL NIGHT DRIVE', bg: '#0c2a24', fg: '#6fe8c0'},
];

function billboardTexture(ad) {
  return canvasTexture(1024, 512, (ctx, W, H) => {
    const g = ctx.createLinearGradient(0, 0, W, H);
    g.addColorStop(0, ad.bg);
    g.addColorStop(1, '#05070a');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, W, H);
    ctx.strokeStyle = 'rgba(255,255,255,0.28)';
    ctx.lineWidth = 10;
    ctx.strokeRect(14, 14, W - 28, H - 28);
    ctx.textAlign = 'center';
    ctx.fillStyle = ad.fg;
    ctx.font = '800 110px system-ui, sans-serif';
    ctx.fillText(ad.top, W / 2, H / 2 - 20);
    ctx.fillStyle = 'rgba(255,255,255,0.85)';
    ctx.font = '600 52px system-ui, sans-serif';
    ctx.fillText(ad.sub, W / 2, H / 2 + 80);
  });
}

/* ------------------------------------------------------------------------------------------------
 * Palms: bent trunk + frond crown as two InstancedMeshes sharing identical instance matrices.
 * ---------------------------------------------------------------------------------------------- */

function palmGeometries() {
  const h = 6.8, bend = 0.9;
  const trunk = new THREE.CylinderGeometry(0.10, 0.19, h, 7, 6);
  trunk.translate(0, h / 2, 0);
  const pos = trunk.attributes.position;
  for (let i = 0; i < pos.count; i++) {
    const t = pos.getY(i) / h;
    pos.setX(i, pos.getX(i) + bend * t * t);
  }
  trunk.computeVertexNormals();

  const topX = bend, topY = h;
  const fronds = [];
  for (let f = 0; f < 8; f++) {
    const angle = (f / 8) * Math.PI * 2 + 0.35;
    const tilt = 0.42 + (f % 3) * 0.24;
    const len = 2.6 + (f % 2) * 0.5;
    const g = new THREE.PlaneGeometry(len, 0.62, 4, 1);
    // Droop the tip.
    const p = g.attributes.position;
    for (let i = 0; i < p.count; i++) {
      const t = (p.getX(i) / len) + 0.5;
      p.setY(i, p.getY(i) - t * t * 0.7);
    }
    g.rotateX(-Math.PI / 2);
    g.translate(len / 2, 0, 0);
    g.rotateZ(-tilt);
    g.rotateY(angle);
    g.translate(topX, topY, 0);
    fronds.push(g);
  }
  const crown = BufferGeometryUtils.mergeGeometries(fronds, false);
  for (const g of fronds) g.dispose();
  crown.computeVertexNormals();
  return {trunk, crown};
}

function frondTexture() {
  return canvasTexture(128, 64, (ctx, W, H) => {
    ctx.clearRect(0, 0, W, H);
    // A feather of leaflets along the midrib; transparent gaps between them.
    ctx.strokeStyle = '#3d6b2f';
    ctx.lineWidth = 3;
    ctx.beginPath(); ctx.moveTo(0, H / 2); ctx.lineTo(W, H / 2); ctx.stroke();
    for (let i = 0; i < 26; i++) {
      const x = 6 + (i / 26) * (W - 10);
      const l = 22 * (1 - Math.abs(i / 26 - 0.45) * 0.8);
      const green = 96 + ((i * 37) % 46);
      ctx.strokeStyle = `rgb(${green * 0.42 | 0},${green},${green * 0.4 | 0})`;
      ctx.lineWidth = 4;
      ctx.beginPath(); ctx.moveTo(x, H / 2); ctx.lineTo(x + 7, H / 2 - l); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(x, H / 2); ctx.lineTo(x + 7, H / 2 + l); ctx.stroke();
    }
  });
}

/* ------------------------------------------------------------------------------------------------
 * The city builder.
 * ---------------------------------------------------------------------------------------------- */

export async function buildCity({engine, scene, collider, assets, roads, seed = 20260729}) {
  const rng = makeRandom(seed);
  const root = new THREE.Group();
  root.name = 'city';
  scene.add(root);

  const city = {
    root,
    buildings: [],
    boxes: [],
    blocks: [],
    parking: [],
    spawn: null,
    heroSpawn: null,
    greenAxis: 'x',
    nightMaterials: [],       // {mat, base, scale}
  };

  // ---- materials -------------------------------------------------------------------------------
  const [asphaltMat, pavementMat, grassMat, roofMat, dirtMat] = await Promise.all([
    assets.pbr('/assets/los_santos_drive/assets/textures/asphalt_02', {roughness: 0.96, aniso: 8}),
    // The flagstone diff runs orange; the grey tint pulls it back to LA concrete.
    assets.pbr('/assets/los_santos_drive/assets/textures/pavement_02', {roughness: 0.92, aniso: 8, color: 0x9fa4a6}),
    assets.pbr('/assets/los_santos_drive/assets/textures/aerial_grass_rock', {roughness: 1.0, aniso: 4}),
    assets.pbr('/assets/los_santos_drive/assets/textures/concrete_floor_worn_001', {roughness: 0.95, aniso: 4}),
    assets.pbr('/assets/los_santos_drive/assets/textures/dirt_floor', {roughness: 1.0, aniso: 4, color: 0xa8a49c}),
  ]);

  // Photo bases for the facade composites. `texture()` resolves once the image has loaded.
  const photoImgs = {};
  await Promise.all(Object.entries(FACADE_KINDS).map(async ([name, kind]) => {
    if (!kind.photo) { photoImgs[name] = null; return; }
    try {
      const tex = await assets.texture(`/assets/los_santos_drive/assets/textures/${kind.photo}/diff.jpg`);
      photoImgs[name] = tex.image;
    } catch { photoImgs[name] = null; }
  }));

  const facadeMats = {};
  for (const kindName of Object.keys(FACADE_KINDS)) {
    const table = windowTable(rng, kindName);
    const mat = new THREE.MeshStandardMaterial({
      name: `facade_${kindName}`,
      map: facadeDiffuse(kindName, table, photoImgs[kindName]),
      roughnessMap: facadeARM(kindName, table),
      metalnessMap: null,
      roughness: 1, metalness: 1,
      emissive: 0xffffff,
      emissiveMap: facadeEmissive(table),
      emissiveIntensity: 0.05,
    });
    mat.metalnessMap = mat.roughnessMap;
    facadeMats[kindName] = mat;
    city.nightMaterials.push({mat, base: 0.05, scale: 1.15});
  }

  const storefrontMats = [];
  for (let i = 0; i < 2; i++) {
    const {diff, emit} = storefrontTextures(rng);
    const mat = new THREE.MeshStandardMaterial({
      name: `storefront_${i}`, map: diff, roughness: 0.4, metalness: 0.1,
      emissive: 0xffffff, emissiveMap: emit, emissiveIntensity: 0.06,
    });
    storefrontMats.push(mat);
    city.nightMaterials.push({mat, base: 0.06, scale: 1.35});
  }

  const markWhite = new THREE.MeshStandardMaterial({color: 0xdfe3e6, roughness: 0.7, metalness: 0});
  const markYellow = new THREE.MeshStandardMaterial({color: 0xd8a018, roughness: 0.7, metalness: 0});
  const darkMetal = new THREE.MeshStandardMaterial({color: 0x23262a, roughness: 0.55, metalness: 0.7});
  const parapetMat = new THREE.MeshStandardMaterial({color: 0x66625c, roughness: 0.9, metalness: 0});

  // ---- ground ----------------------------------------------------------------------------------
  {
    const g = floorGeo(1700, 1700, 0, -0.02, 0, 1700 / 5, 1700 / 5);
    const mesh = new THREE.Mesh(g, dirtMat);
    mesh.receiveShadow = true;
    mesh.name = 'city_ground';
    root.add(mesh);
    collider.addBox(new THREE.Box3(
      new THREE.Vector3(-850, -4, -850), new THREE.Vector3(850, 0, 850)), {kind: 'ground'});
  }

  // ---- roads: asphalt, markings, crosswalks ----------------------------------------------------
  {
    const asphalt = [];
    const white = [];
    const yellow = [];
    const MARK_Y = 0.04;

    for (const seg of roads.segments) {
      const na = roads.node(seg.a), nb = roads.node(seg.b);
      const alongX = seg.axis === 'x';
      const trimA = na.width * 0.5, trimB = nb.width * 0.5;
      const cx = (na.x + nb.x) / 2, cz = (na.z + nb.z) / 2;
      const fullLen = alongX ? Math.abs(nb.x - na.x) : Math.abs(nb.z - na.z);
      const len = fullLen - trimA - trimB;
      if (len <= 2) continue;
      // Shift centre if the two trims differ.
      const shift = (trimA - trimB) / 2;
      const mx = alongX ? cx + shift : cx;
      const mz = alongX ? cz : cz + shift;

      const w = seg.width;
      asphalt.push(alongX
        ? floorGeo(len, w, mx, 0, mz, len / 6, w / 6)
        : floorGeo(w, len, mx, 0, mz, w / 6, len / 6));

      // Marking quads. All positions are offsets across the road (o) at stations along it (t).
      const quad = (t, o, lw, ll, mat) => {
        const g = alongX
          ? floorGeo(ll, lw, mx - len / 2 + t, MARK_Y, mz + o)
          : floorGeo(lw, ll, mx + o, MARK_Y, mz - len / 2 + t);
        (mat === markYellow ? yellow : white).push(g);
      };

      if (w >= ROAD_CLASS.avenue.width) {
        // Double yellow centre.
        for (const o of [-0.2, 0.2]) {
          const g = alongX
            ? floorGeo(len, 0.14, mx, MARK_Y, mz + o)
            : floorGeo(0.14, len, mx + o, MARK_Y, mz);
          yellow.push(g);
        }
        // Dashed lane dividers and solid edges.
        for (const o of [-4.7, 4.7]) {
          for (let t = 1.2; t + 2.4 < len; t += 5.6) quad(t + 1.2, o, 0.14, 2.4, markWhite);
        }
        for (const o of [-9.8, 9.8]) {
          const g = alongX
            ? floorGeo(len, 0.14, mx, MARK_Y, mz + o)
            : floorGeo(0.14, len, mx + o, MARK_Y, mz);
          white.push(g);
        }
      } else {
        // Street: dashed yellow centre, solid white edges.
        for (let t = 1.2; t + 2.4 < len; t += 5.6) quad(t + 1.2, 0, 0.14, 2.4, markYellow);
        for (const o of [-5.9, 5.9]) {
          const g = alongX
            ? floorGeo(len, 0.14, mx, MARK_Y, mz + o)
            : floorGeo(0.14, len, mx + o, MARK_Y, mz);
          white.push(g);
        }
      }

      // Stop bars just before each intersection.
      const barW = w * 0.42;
      if (alongX) {
        white.push(floorGeo(0.5, barW, na.x + trimA + 0.7, MARK_Y, na.z + w * 0.25));
        white.push(floorGeo(0.5, barW, nb.x - trimB - 0.7, MARK_Y, nb.z - w * 0.25));
      } else {
        white.push(floorGeo(barW, 0.5, na.x - w * 0.25, MARK_Y, na.z + trimA + 0.7));
        white.push(floorGeo(barW, 0.5, nb.x + w * 0.25, MARK_Y, nb.z - trimB - 0.7));
      }
    }

    // Intersection patches + zebra crossings at the avenue nodes.
    for (const node of roads.nodes) {
      const w = node.width;
      if (w <= 0) continue;
      asphalt.push(floorGeo(w, w, node.x, 0.004, node.z, w / 6, w / 6));
      if (w >= ROAD_CLASS.avenue.width) {
        const half = w / 2;
        for (const side of [-1, 1]) {
          for (let i = 0; i < 8; i++) {
            const o = -half + 1.6 + i * (w - 3.2) / 7;
            white.push(floorGeo(0.6, 3.0, node.x + o, 0.042, node.z + side * (half + 2.1)));
            white.push(floorGeo(3.0, 0.6, node.x + side * (half + 2.1), 0.042, node.z + o));
          }
        }
      }
    }

    mergeInto(root, asphalt, asphaltMat, 'asphalt', {shadow: false});
    const wm = mergeInto(root, white, markWhite, 'markings_white', {shadow: false});
    const ym = mergeInto(root, yellow, markYellow, 'markings_yellow', {shadow: false});
    if (wm) wm.castShadow = false;
    if (ym) ym.castShadow = false;
  }

  // ---- blocks: kind assignment, sidewalks, contents --------------------------------------------
  const blocks = roads.blocks(0);
  let plazaIdx = -1, plazaScore = -1;
  for (let i = 0; i < blocks.length; i++) {
    const b = blocks[i];
    const d = Math.hypot(b.cx, b.cz);
    let kind = 'build';
    if ((b.ix + b.iz * 3) % 7 === 2 && d > 110) kind = 'park';
    else if ((b.ix * 5 + b.iz) % 11 === 4) kind = 'lot';
    const score = d < 150 ? b.w * b.d : -1;
    if (score > plazaScore) { plazaScore = score; plazaIdx = i; }
    city.blocks.push({...b, kind});
  }
  if (plazaIdx >= 0) city.blocks[plazaIdx].kind = 'plaza';

  {
    const walks = [];
    for (const b of city.blocks) {
      const w = b.maxX - b.minX, d = b.maxZ - b.minZ;
      walks.push(boxG(w, CURB, d, b.cx, CURB / 2, b.cz, 0, w / 3, d / 3));
      collider.addBox(new THREE.Box3(
        new THREE.Vector3(b.minX, 0, b.minZ), new THREE.Vector3(b.maxX, CURB, b.maxZ)),
        {kind: 'sidewalk'});
    }
    mergeInto(root, walks, pavementMat, 'sidewalks', {shadow: false});
  }

  // ---- buildings -------------------------------------------------------------------------------
  const facadeGeos = {glass: [], concrete: [], brick: [], stucco: []};
  const storeGeos = [[], []];
  const roofGeos = [];
  const parapetGeos = [];
  const awningGeos = [[], [], []];
  const kindNames = Object.keys(FACADE_KINDS);

  const addWalls = (list, minX, maxX, minZ, maxZ, y0, y1, svFloors) => {
    const h = y1 - y0, cy = (y0 + y1) / 2;
    const w = maxX - minX, d = maxZ - minZ;
    const suW = Math.max(1, Math.round(w / WINDOW_W)) / 8;
    const suD = Math.max(1, Math.round(d / WINDOW_W)) / 8;
    const sv = svFloors / 8;
    list.push(
      wallGeo(w, h, (minX + maxX) / 2, cy, maxZ, 0, suW, sv),
      wallGeo(w, h, (minX + maxX) / 2, cy, minZ, Math.PI, suW, sv),
      wallGeo(d, h, maxX, cy, (minZ + maxZ) / 2, Math.PI / 2, suD, sv),
      wallGeo(d, h, minX, cy, (minZ + maxZ) / 2, -Math.PI / 2, suD, sv),
    );
  };

  const addRoof = (minX, maxX, minZ, maxZ, y) => {
    const w = maxX - minX, d = maxZ - minZ;
    roofGeos.push(floorGeo(w, d, (minX + maxX) / 2, y, (minZ + maxZ) / 2, w / 6, d / 6));
    const t = 0.35, ph = 0.6;
    parapetGeos.push(
      boxG(w + t, ph, t, (minX + maxX) / 2, y + ph / 2, maxZ, 0),
      boxG(w + t, ph, t, (minX + maxX) / 2, y + ph / 2, minZ, 0),
      boxG(t, ph, d - t, maxX, y + ph / 2, (minZ + maxZ) / 2, 0),
      boxG(t, ph, d - t, minX, y + ph / 2, (minZ + maxZ) / 2, 0),
    );
  };

  const billboardHosts = [];

  for (const b of city.blocks) {
    if (b.kind !== 'build') continue;
    const innerMinX = b.minX + SIDEWALK_W, innerMaxX = b.maxX - SIDEWALK_W;
    const innerMinZ = b.minZ + SIDEWALK_W, innerMaxZ = b.maxZ - SIDEWALK_W;
    const w = innerMaxX - innerMinX, d = innerMaxZ - innerMinZ;
    if (w < 14 || d < 14) continue;
    const nx = Math.max(1, Math.round(w / 30));
    const nz = Math.max(1, Math.round(d / 30));
    let builtAny = false;

    for (let iz = 0; iz < nz; iz++) {
      for (let ix = 0; ix < nx; ix++) {
        const isLast = iz === nz - 1 && ix === nx - 1;
        if (rng() < 0.1 && !(isLast && !builtAny)) continue;   // empty lot, but never an empty block
        builtAny = true;

        const minX = innerMinX + (w * ix) / nx, maxX = innerMinX + (w * (ix + 1)) / nx;
        const minZ = innerMinZ + (d * iz) / nz, maxZ = innerMinZ + (d * (iz + 1)) / nz;
        const cx = (minX + maxX) / 2, cz = (minZ + maxZ) / 2;
        const dist = Math.hypot(cx, cz);

        let floors;
        if (dist < 130) floors = 8 + Math.floor(rng() * 13);
        else if (dist < 240) floors = 3 + Math.floor(rng() * 6);
        else floors = 1 + Math.floor(rng() * 3);
        const h = CURB + GROUND_FLOOR + floors * STOREY;

        const kindName = kindNames[Math.floor(rng() * (floors > 10 ? 2 : 4)) % 4] === 'glass' && floors <= 4
          ? 'stucco' : kindNames[Math.floor(rng() * 4)];
        const kind = floors > 12 && rng() < 0.6 ? 'glass' : kindName;

        // Storefront band 0.16 → 4.36, facade above.
        const storeIdx = (ix * 7 + iz * 3 + b.ix) % 2;
        const storeList = storeGeos[storeIdx];
        const y0 = CURB, y1 = CURB + GROUND_FLOOR;
        const suStoreW = Math.max(1, Math.round((maxX - minX) / 19.2));
        const suStoreD = Math.max(1, Math.round((maxZ - minZ) / 19.2));
        storeList.push(
          wallGeo(maxX - minX, GROUND_FLOOR, cx, (y0 + y1) / 2, maxZ, 0, suStoreW, 1),
          wallGeo(maxX - minX, GROUND_FLOOR, cx, (y0 + y1) / 2, minZ, Math.PI, suStoreW, 1),
          wallGeo(maxZ - minZ, GROUND_FLOOR, maxX, (y0 + y1) / 2, cz, Math.PI / 2, suStoreD, 1),
          wallGeo(maxZ - minZ, GROUND_FLOOR, minX, (y0 + y1) / 2, cz, -Math.PI / 2, suStoreD, 1),
        );

        addWalls(facadeGeos[kind], minX, maxX, minZ, maxZ, y1, h, floors);
        addRoof(minX, maxX, minZ, maxZ, h);

        // Tower crown: an inset stack of two extra floors.
        if (floors > 12) {
          const inset = 2.5;
          const h2 = h + 2 * STOREY;
          addWalls(facadeGeos[kind], minX + inset, maxX - inset, minZ + inset, maxZ - inset, h, h2, 2);
          addRoof(minX + inset, maxX - inset, minZ + inset, maxZ - inset, h2);
        }

        // Awnings on edges that face the street (block boundary edges only).
        const canAwn = floors <= 8 && rng() < 0.7;
        if (canAwn) {
          const ci = Math.floor(rng() * 3);
          const aw = Math.min(6, (maxX - minX) * 0.4);
          const ad = Math.min(6, (maxZ - minZ) * 0.4);
          const mk = (wdt, x, z, yaw) => {
            const g = boxG(wdt, 0.09, 1.25, 0, 0, 0.62, 0);
            g.rotateX(-0.22);
            g.rotateY(yaw);
            g.translate(x, CURB + 3.35, z);
            awningGeos[ci].push(g);
          };
          if (iz === nz - 1 && Math.abs(maxZ - innerMaxZ) < 0.01) mk(aw, cx, maxZ, 0);
          if (iz === 0 && Math.abs(minZ - innerMinZ) < 0.01) mk(aw, cx, minZ, Math.PI);
          if (ix === nx - 1 && Math.abs(maxX - innerMaxX) < 0.01) mk(ad, maxX, cz, Math.PI / 2);
          if (ix === 0 && Math.abs(minX - innerMinX) < 0.01) mk(ad, minX, cz, -Math.PI / 2);
        }

        const box = new THREE.Box3(
          new THREE.Vector3(minX, 0, minZ), new THREE.Vector3(maxX, h, maxZ));
        collider.addBox(box, {kind: 'building'});
        city.boxes.push(box);
        city.buildings.push({minX, maxX, minZ, maxZ, cx, cz, h, box});
        if (h > 36 && h < 62 && dist > 110 && dist < 260) billboardHosts.push(city.buildings.at(-1));
      }
    }
  }

  for (const kindName of kindNames) {
    mergeInto(root, facadeGeos[kindName], facadeMats[kindName], `facades_${kindName}`);
  }
  mergeInto(root, storeGeos[0], storefrontMats[0], 'storefronts_a');
  mergeInto(root, storeGeos[1], storefrontMats[1], 'storefronts_b');
  mergeInto(root, roofGeos, roofMat, 'roofs', {shadow: false});
  mergeInto(root, parapetGeos, parapetMat, 'parapets');
  const awningMats = [0xb03a30, 0x2a7d76, 0xd8cba8].map((c) =>
    new THREE.MeshStandardMaterial({color: c, roughness: 0.85, metalness: 0}));
  for (let i = 0; i < 3; i++) mergeInto(root, awningGeos[i], awningMats[i], `awnings_${i}`);

  // ---- parks / plaza / lots --------------------------------------------------------------------
  const palmSpots = [];
  {
    const grass = [];
    const lotAsphalt = [];
    const lotLines = [];
    for (const b of city.blocks) {
      const w = b.maxX - b.minX - SIDEWALK_W * 2, d = b.maxZ - b.minZ - SIDEWALK_W * 2;
      if (b.kind === 'park' || b.kind === 'plaza') {
        grass.push(floorGeo(w, d, b.cx, CURB + 0.01, b.cz, w / 4, d / 4));
        for (let i = 0; i < 6; i++) {
          palmSpots.push([b.cx + (rng() - 0.5) * w * 0.8, b.cz + (rng() - 0.5) * d * 0.8]);
        }
      } else if (b.kind === 'lot') {
        lotAsphalt.push(floorGeo(w, d, b.cx, CURB + 0.005, b.cz, w / 6, d / 6));
        // Stall lines: two rows along x.
        for (const rowZ of [b.cz - d * 0.22, b.cz + d * 0.22]) {
          for (let x = b.minX + SIDEWALK_W + 2; x < b.maxX - SIDEWALK_W - 2; x += 3.2) {
            lotLines.push(floorGeo(0.12, 5.4, x, CURB + 0.02, rowZ));
          }
        }
      }
    }
    mergeInto(root, grass, grassMat, 'park_grass', {shadow: false});
    mergeInto(root, lotAsphalt, asphaltMat, 'lot_asphalt', {shadow: false});
    const ll = mergeInto(root, lotLines, markWhite, 'lot_lines', {shadow: false});
    if (ll) ll.castShadow = false;

    // Plaza fountain.
    const plaza = city.blocks.find((b) => b.kind === 'plaza');
    if (plaza) {
      const f = new THREE.Group();
      f.name = 'fountain';
      const basin = new THREE.Mesh(new THREE.CylinderGeometry(4.2, 4.5, 0.9, 24), roofMat);
      basin.position.y = CURB + 0.45;
      const pedestal = new THREE.Mesh(new THREE.CylinderGeometry(0.5, 0.9, 2.4, 12), parapetMat);
      pedestal.position.y = CURB + 1.6;
      const water = new THREE.Mesh(
        new THREE.CircleGeometry(3.9, 24),
        new THREE.MeshStandardMaterial({
          color: 0x3f7fa8, roughness: 0.15, metalness: 0.1, transparent: true, opacity: 0.82,
        }));
      water.rotation.x = -Math.PI / 2;
      water.position.y = CURB + 0.78;
      f.add(basin, pedestal, water);
      f.position.set(plaza.cx, 0, plaza.cz);
      f.traverse((o) => { o.castShadow = true; o.receiveShadow = true; });
      root.add(f);
      collider.addBox(new THREE.Box3(
        new THREE.Vector3(plaza.cx - 4.6, 0, plaza.cz - 4.6),
        new THREE.Vector3(plaza.cx + 4.6, CURB + 1.2, plaza.cz + 4.6)), {kind: 'fountain'});
      city.spawn = {
        position: new THREE.Vector3(plaza.cx + 9, CURB + 0.05, plaza.cz + 6),
        yaw: Math.PI * 0.25,
      };
    }
  }

  // ---- kerbside parking poses ------------------------------------------------------------------
  for (const seg of roads.segments) {
    if (seg.length < 60) continue;
    const na = roads.node(seg.a), nb = roads.node(seg.b);
    const alongX = seg.axis === 'x';
    const off = seg.width / 2 - 1.5;
    for (const side of [1, -1]) {
      const from = side > 0 ? na : nb, to = side > 0 ? nb : na;
      const yaw = roads.laneYaw(from.id, to.id);
      const start = Math.max(na.width, nb.width) * 0.5 + 8;
      for (let t = start; t < seg.length - start; t += 6.5) {
        if (rng() > 0.5) continue;
        const fx = (to.x - from.x) / seg.length, fz = (to.z - from.z) / seg.length;
        const rx = -fz, rz = fx;   // right of travel
        city.parking.push({
          position: new THREE.Vector3(from.x + fx * t + rx * off, 0, from.z + fz * t + rz * off),
          yaw,
        });
      }
    }
  }
  if (!city.spawn) {
    city.spawn = {position: new THREE.Vector3(4, CURB + 0.05, 4), yaw: 0};
  }
  // Hero car: the parking pose nearest the spawn.
  let bestD = Infinity;
  for (const p of city.parking) {
    const d = p.position.distanceToSquared(city.spawn.position);
    if (d < bestD) { bestD = d; city.heroSpawn = p; }
  }

  // ---- street lamps: 3 instanced meshes + a pool of point lights --------------------------------
  const lamps = [];
  for (const seg of roads.segments) {
    const na = roads.node(seg.a), nb = roads.node(seg.b);
    const alongX = seg.axis === 'x';
    const off = seg.width / 2 + 1.6;
    const start = Math.max(na.width, nb.width) * 0.5 + 6;
    let flip = 1;
    for (let t = start; t < seg.length - start; t += 30) {
      const fx = (nb.x - na.x) / seg.length, fz = (nb.z - na.z) / seg.length;
      const x = na.x + fx * t + -fz * off * flip;
      const z = na.z + fz * t + fx * off * flip;
      lamps.push({x, z, yaw: alongX ? (flip > 0 ? Math.PI : 0) : (flip > 0 ? Math.PI / 2 : -Math.PI / 2)});
      flip = -flip;
    }
  }
  const lampHeadMat = new THREE.MeshStandardMaterial({
    color: 0x2b2e33, emissive: 0xffb45c, emissiveIntensity: 0.25, roughness: 0.4, metalness: 0.6,
  });
  city.nightMaterials.push({mat: lampHeadMat, base: 0.2, scale: 3.2});
  {
    const postGeo = new THREE.CylinderGeometry(0.07, 0.1, 5.6, 6);
    postGeo.translate(0, 2.8, 0);
    const armGeo = new THREE.BoxGeometry(0.09, 0.09, 2.0);
    armGeo.translate(0, 5.5, -1.0);
    const headGeo = new THREE.BoxGeometry(0.34, 0.14, 0.8);
    headGeo.translate(0, 5.48, -1.9);
    const mk = (geo, mat) => {
      const im = new THREE.InstancedMesh(geo, mat, lamps.length);
      im.castShadow = false;
      im.receiveShadow = false;
      root.add(im);
      return im;
    };
    const posts = mk(postGeo, darkMetal);
    const arms = mk(armGeo, darkMetal);
    const heads = mk(headGeo, lampHeadMat);
    for (let i = 0; i < lamps.length; i++) {
      _e.set(0, lamps[i].yaw, 0);
      _q.setFromEuler(_e);
      _p.set(lamps[i].x, CURB, lamps[i].z);
      _m.compose(_p, _q, _s);
      posts.setMatrixAt(i, _m);
      arms.setMatrixAt(i, _m);
      heads.setMatrixAt(i, _m);
    }
    posts.name = 'lamp_posts';
  }
  const lampLights = [];
  for (let i = 0; i < 8; i++) {
    const l = new THREE.PointLight(0xffb45c, 0, 34, 2);
    l.castShadow = false;
    root.add(l);
    lampLights.push(l);
  }

  // ---- palms: boulevard rows + parks -----------------------------------------------------------
  for (const seg of roads.segments) {
    if (seg.width < ROAD_CLASS.avenue.width) continue;
    const na = roads.node(seg.a), nb = roads.node(seg.b);
    const off = seg.width / 2 + 2.6;
    const start = Math.max(na.width, nb.width) * 0.5 + 7;
    for (let t = start; t < seg.length - start; t += 24) {
      const fx = (nb.x - na.x) / seg.length, fz = (nb.z - na.z) / seg.length;
      for (const side of [1, -1]) {
        palmSpots.push([na.x + fx * t + -fz * off * side, na.z + fz * t + fx * off * side]);
      }
    }
  }
  {
    const {trunk, crown} = palmGeometries();
    const trunkMat = new THREE.MeshStandardMaterial({color: 0x7a6248, roughness: 0.95, metalness: 0});
    const crownMat = new THREE.MeshStandardMaterial({
      map: frondTexture(), transparent: true, alphaTest: 0.4, side: THREE.DoubleSide,
      roughness: 0.9, metalness: 0, color: 0xffffff,
    });
    const trunks = new THREE.InstancedMesh(trunk, trunkMat, palmSpots.length);
    const crowns = new THREE.InstancedMesh(crown, crownMat, palmSpots.length);
    trunks.castShadow = true;
    crowns.castShadow = true;
    for (let i = 0; i < palmSpots.length; i++) {
      const [x, z] = palmSpots[i];
      _e.set((rng() - 0.5) * 0.08, rng() * Math.PI * 2, (rng() - 0.5) * 0.08);
      _q.setFromEuler(_e);
      _p.set(x, CURB, z);
      const sc = 0.85 + rng() * 0.4;
      _m.compose(_p, _q, _s.set(sc, sc, sc));
      trunks.setMatrixAt(i, _m);
      crowns.setMatrixAt(i, _m);
    }
    _s.set(1, 1, 1);
    trunks.name = 'palm_trunks';
    root.add(trunks, crowns);
  }

  // ---- traffic lights at avenue nodes ----------------------------------------------------------
  const tl = {nodes: [], phase: 'x', timer: 0, green: 8, amber: 2.5, amberLeft: 0, inAmber: false};
  {
    const poleGeos = [];
    const headSlots = {x: [], z: []};    // world positions of {red, amber, green} slots per head
    for (const node of roads.nodes) {
      if (node.width < ROAD_CLASS.avenue.width) continue;
      tl.nodes.push(node);
      const half = node.width / 2;
      // Two poles per axis on diagonal corners, arm reaching over the incoming lane.
      const corners = [
        {px: half + 1.0, pz: half + 1.0, axis: 'x', ax: -1, az: 0},
        {px: -half - 1.0, pz: -half - 1.0, axis: 'x', ax: 1, az: 0},
        {px: half + 1.0, pz: -half - 1.0, axis: 'z', ax: 0, az: 1},
        {px: -half - 1.0, pz: half + 1.0, axis: 'z', ax: 0, az: -1},
      ];
      for (const c of corners) {
        const bx = node.x + c.px, bz = node.z + c.pz;
        poleGeos.push(boxG(0.14, 5.6, 0.14, bx, CURB + 2.8, bz));
        poleGeos.push(new THREE.BoxGeometry(
          Math.abs(c.ax) * 3.4 + 0.12, 0.12, Math.abs(c.az) * 3.4 + 0.12)
          .translate(bx + c.ax * 1.7, CURB + 5.5, bz + c.az * 1.7));
        const hx = bx + c.ax * 3.2, hz = bz + c.az * 3.2;
        poleGeos.push(boxG(0.4, 1.05, 0.4, hx, CURB + 4.9, hz));
        headSlots[c.axis].push([
          [hx, CURB + 5.22, hz],   // red
          [hx, CURB + 4.9, hz],    // amber
          [hx, CURB + 4.58, hz],   // green
        ]);
      }
    }
    mergeInto(root, poleGeos, darkMetal, 'traffic_poles');

    const lampGeo = new THREE.BoxGeometry(0.46, 0.24, 0.46);
    tl.mats = {
      x: new THREE.MeshStandardMaterial({color: 0x111111, emissive: 0x22ff66, emissiveIntensity: 2.4}),
      z: new THREE.MeshStandardMaterial({color: 0x111111, emissive: 0xff3b30, emissiveIntensity: 2.4}),
    };
    tl.meshes = {
      x: new THREE.InstancedMesh(lampGeo, tl.mats.x, Math.max(1, headSlots.x.length)),
      z: new THREE.InstancedMesh(lampGeo, tl.mats.z, Math.max(1, headSlots.z.length)),
    };
    tl.slots = headSlots;
    for (const axis of ['x', 'z']) {
      tl.meshes[axis].castShadow = false;
      tl.meshes[axis].instanceMatrix.setUsage(THREE.DynamicDrawUsage);
      root.add(tl.meshes[axis]);
    }
    setTrafficLamps(tl, 'x');
  }

  // ---- billboards ------------------------------------------------------------------------------
  {
    const frameGeos = [];
    const used = new Set();
    for (let i = 0; i < Math.min(5, billboardHosts.length); i++) {
      let host = null;
      for (let tries = 0; tries < 12 && !host; tries++) {
        const cand = billboardHosts[Math.floor(rng() * billboardHosts.length)];
        if (!used.has(cand)) { host = cand; used.add(cand); }
      }
      if (!host) break;
      const ad = ADS[i % ADS.length];
      const w = 11, h = 5.5;
      const yaw = Math.atan2(-host.cx, -host.cz) + (rng() - 0.5) * 0.6;  // roughly face downtown
      const y = host.h + 3.6;
      const tex = billboardTexture(ad);
      const mat = new THREE.MeshStandardMaterial({
        map: tex, emissive: 0xffffff, emissiveMap: tex, emissiveIntensity: 0.35,
        roughness: 0.8, metalness: 0,
      });
      city.nightMaterials.push({mat, base: 0.35, scale: 1.5});
      const panel = new THREE.Mesh(new THREE.PlaneGeometry(w, h), mat);
      panel.position.set(host.cx, y, host.cz);
      panel.rotation.y = yaw;
      panel.castShadow = false;
      root.add(panel);
      // Frame + legs merged dark.
      frameGeos.push(boxG(w + 0.5, h + 0.5, 0.22, 0, 0, -0.13, 0).rotateY(yaw)
        .translate(host.cx, y, host.cz));
      for (const sx of [-w * 0.36, w * 0.36]) {
        const g = boxG(0.24, 3.8, 0.24, sx, -h / 2 - 1.9, -0.3, 0);
        g.rotateY(yaw);
        g.translate(host.cx, y, host.cz);
        frameGeos.push(g);
      }
    }
    mergeInto(root, frameGeos, darkMetal, 'billboard_frames');
  }

  // ---- horizon skyline ring --------------------------------------------------------------------
  {
    const geos = [];
    for (let i = 0; i < 70; i++) {
      const a = (i / 70) * Math.PI * 2 + rng() * 0.06;
      const r = 560 + rng() * 200;
      const h = 18 + rng() * 77;
      const w = 24 + rng() * 36;
      geos.push(boxG(w, h, w * (0.6 + rng() * 0.5),
        Math.cos(a) * r, h / 2 - 1, Math.sin(a) * r, a + rng()));
    }
    const mat = new THREE.MeshStandardMaterial({
      color: 0x39414d, roughness: 0.9, metalness: 0,
      emissive: 0x24303f, emissiveIntensity: 0.0,
    });
    city.nightMaterials.push({mat, base: 0.0, scale: 0.5});
    const mesh = mergeInto(root, geos, mat, 'skyline', {shadow: false, receive: false});
    if (mesh) mesh.castShadow = false;
  }

  setFog(scene, {color: 0x9fb4c8, near: 90, far: 880});

  // ---- spatial hash over collision boxes -------------------------------------------------------
  const CELL = 60;
  const grid = new Map();
  for (let i = 0; i < city.boxes.length; i++) {
    const b = city.boxes[i];
    const x0 = Math.floor(b.min.x / CELL), x1 = Math.floor(b.max.x / CELL);
    const z0 = Math.floor(b.min.z / CELL), z1 = Math.floor(b.max.z / CELL);
    for (let zz = z0; zz <= z1; zz++) for (let xx = x0; xx <= x1; xx++) {
      const key = xx + ',' + zz;
      let arr = grid.get(key);
      if (!arr) grid.set(key, arr = []);
      arr.push(b);
    }
  }
  city.boxesNear = (x, z, r, out = []) => {
    out.length = 0;
    const x0 = Math.floor((x - r) / CELL), x1 = Math.floor((x + r) / CELL);
    const z0 = Math.floor((z - r) / CELL), z1 = Math.floor((z + r) / CELL);
    for (let zz = z0; zz <= z1; zz++) for (let xx = x0; xx <= x1; xx++) {
      const arr = grid.get(xx + ',' + zz);
      if (arr) for (const b of arr) if (!out.includes(b)) out.push(b);
    }
    return out;
  };

  // ---- runtime ---------------------------------------------------------------------------------
  let lastNight = -1;
  let lampAnchorX = 1e9, lampAnchorZ = 1e9;

  city.setNight = (n) => {
    if (Math.abs(n - lastNight) < 0.01) return;
    lastNight = n;
    for (const e of city.nightMaterials) e.mat.emissiveIntensity = e.base + n * e.scale;
    const lampOn = THREE.MathUtils.smoothstep(n, 0.12, 0.5);
    for (const l of lampLights) l.intensity = lampOn * 42;
  };

  city.update = (dt, playerPos, night) => {
    city.setNight(night);

    // Traffic light phase.
    tl.timer += dt;
    if (tl.inAmber) {
      if (tl.timer >= tl.amber) {
        tl.inAmber = false;
        tl.timer = 0;
        tl.phase = tl.phase === 'x' ? 'z' : 'x';
        city.greenAxis = tl.phase;
        setTrafficLamps(tl, tl.phase);
      }
    } else if (tl.timer >= tl.green) {
      tl.inAmber = true;
      tl.timer = 0;
      setTrafficLamps(tl, tl.phase, true);
    }

    // Reassign the lamp light pool only when the player has moved.
    if (playerPos) {
      const dx = playerPos.x - lampAnchorX, dz = playerPos.z - lampAnchorZ;
      if (dx * dx + dz * dz > 36) {
        lampAnchorX = playerPos.x;
        lampAnchorZ = playerPos.z;
        const nearest = lamps
          .map((l) => ({l, d: (l.x - playerPos.x) ** 2 + (l.z - playerPos.z) ** 2}))
          .sort((a, b) => a.d - b.d)
          .slice(0, lampLights.length);
        for (let i = 0; i < lampLights.length; i++) {
          const src = nearest[i]?.l;
          if (src) lampLights[i].position.set(src.x, CURB + 5.3, src.z);
        }
      }
    }
  };

  city.greenAxis = tl.phase;

  /** Backdrop painter for the HUD minimap: blocks dark, roads light. */
  city.drawMinimap = (ctx, {size, toPx}) => {
    ctx.fillStyle = 'rgba(16,20,26,0.9)';
    ctx.fillRect(0, 0, size, size);
    ctx.fillStyle = 'rgba(122,130,140,0.85)';
    for (const seg of roads.segments) {
      const na = roads.node(seg.a), nb = roads.node(seg.b);
      const [ax, az] = toPx(na.x, na.z);
      const [bx, bz] = toPx(nb.x, nb.z);
      const w = Math.max(2, seg.width * (size / 600));
      ctx.strokeStyle = seg.width >= 21 ? 'rgba(150,158,170,0.95)' : 'rgba(112,120,130,0.85)';
      ctx.lineWidth = w;
      ctx.lineCap = 'round';
      ctx.beginPath(); ctx.moveTo(ax, az); ctx.lineTo(bx, bz); ctx.stroke();
    }
    for (const b of city.blocks) {
      if (b.kind !== 'park' && b.kind !== 'plaza') continue;
      const [x0, z0] = toPx(b.minX, b.minZ);
      const [x1, z1] = toPx(b.maxX, b.maxZ);
      ctx.fillStyle = 'rgba(58,102,66,0.7)';
      ctx.fillRect(x0, z0, x1 - x0, z1 - z0);
    }
  };

  city.dispose = () => {
    root.traverse((o) => {
      o.geometry?.dispose();
      const m = o.material;
      if (m) for (const mm of Array.isArray(m) ? m : [m]) {
        for (const v of Object.values(mm)) if (v?.isTexture) v.dispose();
        mm.dispose();
      }
    });
    root.removeFromParent();
  };

  return city;
}

/** Park the two lit-lamp instanced meshes on the correct slot and colour for this phase. */
function setTrafficLamps(tl, greenAxis, amber = false) {
  for (const axis of ['x', 'z']) {
    const mesh = tl.meshes[axis];
    const slots = tl.slots[axis];
    const isGreen = axis === greenAxis;
    // green slot 2, amber slot 1, red slot 0.
    const slot = isGreen ? (amber ? 1 : 2) : 0;
    tl.mats[axis].emissive.setHex(isGreen ? (amber ? 0xffb020 : 0x22ff66) : 0xff3b30);
    for (let i = 0; i < slots.length; i++) {
      const [x, y, z] = slots[i][slot];
      _p.set(x, y, z);
      _m.makeTranslation(_p.x, _p.y, _p.z);
      mesh.setMatrixAt(i, _m);
    }
    mesh.count = slots.length;
    mesh.instanceMatrix.needsUpdate = true;
  }
}
