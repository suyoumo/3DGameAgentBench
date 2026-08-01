/* ═══════════════════════════════════════════════════════════════════════════
   TEXTURES — everything is generated on a canvas at boot. No image files, so
   the build stays hermetic (the eval sandbox has no network) and still gets
   veined marble, brushed metal, glyph rings and soft particle sprites.
   ═══════════════════════════════════════════════════════════════════════════ */

const noise3 = new ImprovedNoise();

/** Fractal brownian motion over ImprovedNoise. */
function fbm(x, y, z, octaves = 5, lac = 2.03, gain = 0.5) {
  let a = 1, f = 1, sum = 0, norm = 0;
  for (let i = 0; i < octaves; i++) {
    sum += a * noise3.noise(x * f, y * f, z * f);
    norm += a; a *= gain; f *= lac;
  }
  return sum / norm;                        // roughly -1..1
}

function makeCanvas(size) {
  const c = document.createElement('canvas');
  c.width = c.height = size;
  return c;
}

function toTexture(canvas, { repeat = 1, srgb = false, aniso = 4 } = {}) {
  const t = new THREE.CanvasTexture(canvas);
  t.wrapS = t.wrapT = THREE.RepeatWrapping;
  t.repeat.set(repeat, repeat);
  t.anisotropy = aniso;
  if (srgb) t.colorSpace = THREE.SRGBColorSpace;
  t.needsUpdate = true;
  return t;
}

/** Sobel a height field into a tangent-space normal map. */
function heightToNormal(height, size, strength = 2.2) {
  const out = makeCanvas(size);
  const ctx = out.getContext('2d');
  const img = ctx.createImageData(size, size);
  const at = (x, y) => height[((y + size) % size) * size + ((x + size) % size)];
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const dx = (at(x + 1, y) - at(x - 1, y)) * strength;
      const dy = (at(x, y + 1) - at(x, y - 1)) * strength;
      const len = Math.hypot(dx, dy, 1);
      const i = (y * size + x) * 4;
      img.data[i] = ((-dx / len) * 0.5 + 0.5) * 255;
      img.data[i + 1] = ((-dy / len) * 0.5 + 0.5) * 255;
      img.data[i + 2] = (1 / len) * 0.5 * 255 + 127;
      img.data[i + 3] = 255;
    }
  }
  ctx.putImageData(img, 0, 0);
  return out;
}

/** Veined marble: pale base, warm ochre veins, subtle grain. Returns {map, roughnessMap, normalMap}. */
function marbleSet(size = 512) {
  const alb = makeCanvas(size), rgh = makeCanvas(size);
  const ac = alb.getContext('2d'), rc = rgh.getContext('2d');
  const ai = ac.createImageData(size, size), ri = rc.createImageData(size, size);
  const height = new Float32Array(size * size);
  const s = 4.2 / size;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const n = fbm(x * s, y * s, 11.3, 5);
      // turbulent vein field: ridged noise banded through a sine
      const vein = Math.abs(Math.sin((x * s * 1.7 + y * s * 0.6 + n * 2.6) * 3.1));
      const v = Math.pow(1 - vein, 7);                     // sharp thin veins
      const grain = fbm(x * s * 9, y * s * 9, 3.7, 3) * 0.5 + 0.5;
      const base = 0.74 + n * 0.10 + grain * 0.06;
      const i = (y * size + x) * 4;
      // albedo: cool white marble tinted warm inside the veins
      ai.data[i]     = clamp(base * 226 + v * 34, 0, 255);
      ai.data[i + 1] = clamp(base * 219 + v * 6, 0, 255);
      ai.data[i + 2] = clamp(base * 206 - v * 22, 0, 255);
      ai.data[i + 3] = 255;
      // veins are polished (dark = smooth in a roughness map), field is satin
      const rough = clamp(0.52 - v * 0.34 + grain * 0.16, 0.05, 1);
      ri.data[i] = ri.data[i + 1] = ri.data[i + 2] = rough * 255;
      ri.data[i + 3] = 255;
      height[y * size + x] = v * 0.6 + grain * 0.25;
    }
  }
  ac.putImageData(ai, 0, 0); rc.putImageData(ri, 0, 0);
  return {
    map: toTexture(alb, { srgb: true }),
    roughnessMap: toTexture(rgh),
    normalMap: toTexture(heightToNormal(height, size, 1.5)),
  };
}

/** Dark volcanic stone for the architecture: pitted, matte, faint mineral speckle. */
function obsidianSet(size = 512) {
  const alb = makeCanvas(size), rgh = makeCanvas(size);
  const ac = alb.getContext('2d'), rc = rgh.getContext('2d');
  const ai = ac.createImageData(size, size), ri = rc.createImageData(size, size);
  const height = new Float32Array(size * size);
  const s = 6.5 / size;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const n = fbm(x * s, y * s, 3.1, 5) * 0.5 + 0.5;
      const pit = Math.pow(clamp01(fbm(x * s * 3.3, y * s * 3.3, 8.8, 4) * 0.5 + 0.5), 3.4);
      const fleck = fbm(x * s * 22, y * s * 22, 1.5, 2) > 0.42 ? 1 : 0;
      const i = (y * size + x) * 4;
      const base = 0.16 + n * 0.16 - pit * 0.10;
      ai.data[i]     = clamp(base * 255 * 0.92 + fleck * 46, 0, 255);
      ai.data[i + 1] = clamp(base * 255 * 0.98 + fleck * 52, 0, 255);
      ai.data[i + 2] = clamp(base * 255 * 1.12 + fleck * 60, 0, 255);
      ai.data[i + 3] = 255;
      const rough = clamp(0.82 - fleck * 0.34 + pit * 0.14, 0.1, 1);
      ri.data[i] = ri.data[i + 1] = ri.data[i + 2] = rough * 255;
      ri.data[i + 3] = 255;
      height[y * size + x] = n * 0.5 - pit * 0.8 + fleck * 0.2;
    }
  }
  ac.putImageData(ai, 0, 0); rc.putImageData(ri, 0, 0);
  return {
    map: toTexture(alb, { srgb: true }),
    roughnessMap: toTexture(rgh),
    normalMap: toTexture(heightToNormal(height, size, 1.3)),
  };
}

/** Concentric brushed-metal ring, used for the plaza inlay and machine parts. */
function brushedMetal(size = 512) {
  const c = makeCanvas(size);
  const ctx = c.getContext('2d');
  const img = ctx.createImageData(size, size);
  const height = new Float32Array(size * size);
  const cx = size / 2, cy = size / 2;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const a = Math.atan2(y - cy, x - cx);
      const r = Math.hypot(x - cx, y - cy);
      const streak = Math.sin(a * 220 + r * 0.05) * 0.5 + 0.5;
      const n = fbm(x * 0.06, y * 0.06, 5.5, 3) * 0.5 + 0.5;
      const v = clamp(0.36 + streak * 0.16 + n * 0.2, 0, 1);
      const i = (y * size + x) * 4;
      img.data[i] = img.data[i + 1] = img.data[i + 2] = v * 255;
      img.data[i + 3] = 255;
      height[y * size + x] = streak * 0.3 + n * 0.2;
    }
  }
  ctx.putImageData(img, 0, 0);
  return { roughnessMap: toTexture(c), normalMap: toTexture(heightToNormal(height, size, 1.1)) };
}

/** Radial soft blob — particles, glows, light shafts. */
function glowSprite(size = 128, inner = 'rgba(255,255,255,1)', mid = 'rgba(255,255,255,0.28)') {
  const c = makeCanvas(size);
  const ctx = c.getContext('2d');
  const g = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
  g.addColorStop(0, inner);
  g.addColorStop(0.28, mid);
  g.addColorStop(1, 'rgba(255,255,255,0)');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, size, size);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

/** Four-point star flare, for the brightest sparks. */
function sparkSprite(size = 128) {
  const c = makeCanvas(size);
  const ctx = c.getContext('2d');
  ctx.translate(size / 2, size / 2);
  const g = ctx.createRadialGradient(0, 0, 0, 0, 0, size / 2);
  g.addColorStop(0, 'rgba(255,255,255,1)');
  g.addColorStop(0.2, 'rgba(255,255,255,0.5)');
  g.addColorStop(1, 'rgba(255,255,255,0)');
  ctx.fillStyle = g;
  ctx.beginPath(); ctx.arc(0, 0, size * 0.34, 0, TAU); ctx.fill();
  ctx.globalCompositeOperation = 'lighter';
  for (let k = 0; k < 4; k++) {
    ctx.rotate(Math.PI / 2);
    const lg = ctx.createLinearGradient(0, 0, size / 2, 0);
    lg.addColorStop(0, 'rgba(255,255,255,0.9)');
    lg.addColorStop(1, 'rgba(255,255,255,0)');
    ctx.fillStyle = lg;
    ctx.beginPath();
    ctx.moveTo(0, -size * 0.028); ctx.lineTo(size / 2, 0); ctx.lineTo(0, size * 0.028);
    ctx.closePath(); ctx.fill();
  }
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

/** Glyph ring: concentric arcs + tick marks + fake script. Alpha-only, tinted by material. */
function glyphRing(size = 512) {
  const c = makeCanvas(size);
  const ctx = c.getContext('2d');
  const R = size / 2;
  ctx.translate(R, R);
  ctx.strokeStyle = '#fff';
  ctx.lineCap = 'butt';

  const ring = (r, w, alpha, dash) => {
    ctx.globalAlpha = alpha; ctx.lineWidth = w;
    ctx.setLineDash(dash || []);
    ctx.beginPath(); ctx.arc(0, 0, r, 0, TAU); ctx.stroke();
    ctx.setLineDash([]);
  };
  ring(R * 0.95, size * 0.008, 0.95);
  ring(R * 0.90, size * 0.004, 0.5);
  ring(R * 0.62, size * 0.006, 0.8, [size * 0.05, size * 0.028]);
  ring(R * 0.40, size * 0.004, 0.45, [size * 0.012, size * 0.02]);
  ring(R * 0.16, size * 0.010, 0.9);

  // radial ticks
  for (let i = 0; i < 48; i++) {
    const a = (i / 48) * TAU;
    const long = i % 4 === 0;
    ctx.globalAlpha = long ? 0.9 : 0.4;
    ctx.lineWidth = long ? size * 0.007 : size * 0.003;
    const r0 = R * (long ? 0.66 : 0.72), r1 = R * 0.88;
    ctx.beginPath();
    ctx.moveTo(Math.cos(a) * r0, Math.sin(a) * r0);
    ctx.lineTo(Math.cos(a) * r1, Math.sin(a) * r1);
    ctx.stroke();
  }
  // pseudo-glyphs between the inner rings
  ctx.globalAlpha = 0.85;
  for (let i = 0; i < 24; i++) {
    const a = (i / 24) * TAU + 0.06;
    ctx.save();
    ctx.rotate(a); ctx.translate(R * 0.51, 0); ctx.rotate(Math.PI / 2);
    ctx.lineWidth = size * 0.006;
    const w = size * 0.022, h = size * 0.03;
    ctx.beginPath();
    const form = i % 5;
    if (form === 0) { ctx.moveTo(-w, -h); ctx.lineTo(0, h); ctx.lineTo(w, -h); }
    else if (form === 1) { ctx.moveTo(-w, -h); ctx.lineTo(w, -h); ctx.moveTo(0, -h); ctx.lineTo(0, h); }
    else if (form === 2) { ctx.arc(0, 0, w, 0.4, Math.PI * 1.6); }
    else if (form === 3) { ctx.moveTo(-w, h); ctx.lineTo(0, -h); ctx.lineTo(w, h); ctx.closePath(); }
    else { ctx.moveTo(-w, 0); ctx.lineTo(w, 0); ctx.moveTo(0, -h); ctx.lineTo(0, h); }
    ctx.stroke();
    ctx.restore();
  }
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

/** Obelisk face skin: a glowing rune channel, used as an emissiveMap. One tile
 *  per hexagonal face (repeat.x = 6), so the light follows the taper exactly
 *  instead of needing separate seam geometry. */
function obeliskSkin(size = 256) {
  const c = makeCanvas(size);
  const ctx = c.getContext('2d');
  ctx.fillStyle = '#000';
  ctx.fillRect(0, 0, size, size);

  // Soft-edged vertical channel down the middle of the face. Narrow on purpose: the
  // first pass ran a 32%-wide band with a fully white core, which on a 2.6 m face is
  // an 80 cm glow strip — sliced into segments it read as a stack of fluorescent
  // tubes bolted to a black slab rather than light coming up out of carved stone.
  // A rune channel is a groove, so keep it thin and let the falloff do the work.
  const g = ctx.createLinearGradient(size * 0.42, 0, size * 0.58, 0);
  g.addColorStop(0.00, 'rgba(255,255,255,0)');
  g.addColorStop(0.30, 'rgba(255,255,255,0.26)');
  g.addColorStop(0.47, 'rgba(255,255,255,1)');
  g.addColorStop(0.53, 'rgba(255,255,255,1)');
  g.addColorStop(0.70, 'rgba(255,255,255,0.26)');
  g.addColorStop(1.00, 'rgba(255,255,255,0)');
  ctx.fillStyle = g;
  ctx.fillRect(size * 0.42, 0, size * 0.16, size);

  // cut the channel into stacked rune segments
  ctx.globalCompositeOperation = 'destination-out';
  ctx.fillStyle = '#000';
  for (let i = 0; i <= 26; i++) {
    const y = (i / 26) * size;
    ctx.fillRect(0, y - size * 0.009, size, size * 0.018);
  }
  ctx.globalCompositeOperation = 'source-over';

  // side ticks flanking the channel, dimmer
  ctx.fillStyle = 'rgba(255,255,255,0.26)';
  for (let i = 0; i < 8; i++) {
    const y = (i + 0.4) / 8 * size;
    ctx.fillRect(size * 0.315, y, size * 0.05, size * 0.006);
    ctx.fillRect(size * 0.635, y, size * 0.05, size * 0.006);
  }
  // a few brighter nodes where the runes swell
  ctx.fillStyle = 'rgba(255,255,255,0.9)';
  for (let i = 0; i < 5; i++) {
    const y = (i + 0.5) / 5 * size;
    ctx.beginPath();
    ctx.ellipse(size * 0.5, y, size * 0.055, size * 0.018, 0, 0, TAU);
    ctx.fill();
  }
  return toTexture(c, { srgb: true });
}

/** Tileable value-noise, r=fine g=medium b=coarse, for shader-side detail. */
function noiseTexture(size = 256) {
  const c = makeCanvas(size);
  const ctx = c.getContext('2d');
  const img = ctx.createImageData(size, size);
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const i = (y * size + x) * 4;
      img.data[i]     = (fbm(x * 0.10, y * 0.10, 1.1, 4) * 0.5 + 0.5) * 255;
      img.data[i + 1] = (fbm(x * 0.04, y * 0.04, 7.7, 3) * 0.5 + 0.5) * 255;
      img.data[i + 2] = (fbm(x * 0.015, y * 0.015, 13.3, 2) * 0.5 + 0.5) * 255;
      img.data[i + 3] = 255;
    }
  }
  ctx.putImageData(img, 0, 0);
  return toTexture(c);
}

/** Built once at boot, shared by every material in the game. */
const TEX = {};
function buildTextures() {
  TEX.marble = marbleSet(512);
  TEX.obsidian = obsidianSet(512);
  TEX.metal = brushedMetal(512);
  TEX.glow = glowSprite();
  TEX.glowSoft = glowSprite(128, 'rgba(255,255,255,0.75)', 'rgba(255,255,255,0.14)');
  TEX.spark = sparkSprite();
  TEX.glyph = glyphRing();
  TEX.obelisk = obeliskSkin(256);
  TEX.noise = noiseTexture();
}
