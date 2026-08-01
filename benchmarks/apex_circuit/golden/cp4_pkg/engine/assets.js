/**
 * Loading and material assembly for the arcade.
 *
 * Three things every three.js game gets wrong on its own, all of them cache-shaped, so they live
 * behind one object:
 *
 *   1. A skinned GLB handed out twice shares one skeleton, so two NPCs animate as one puppet.
 *   2. A tiling texture handed out twice shares one `repeat`, so the last caller wins and the
 *      other surface silently rescales.
 *   3. Colour maps need `SRGBColorSpace` and data maps (normal / AO / roughness / metalness) must
 *      stay linear. Get it backwards and every material looks like plastic.
 *
 * `AssetKit` is the only place in the engine that touches a loader.
 */
import { THREE, GLTFLoader, DRACOLoader, RGBELoader, SkeletonUtils, DRACO_PATH } from './boot.js';

const WRAP_MODES = {
  repeat: THREE.RepeatWrapping,
  clamp: THREE.ClampToEdgeWrapping,
  mirror: THREE.MirroredRepeatWrapping,
};

/** The three files a Poly Haven set ships as, and which material slots each one drives. */
const PBR_FILES = [
  { file: 'diff.jpg', srgb: true },
  { file: 'nor_gl.jpg', srgb: false },
  { file: 'arm.jpg', srgb: false },
];

export class AssetKit {
  #renderer;
  #draco;
  #gltfLoader;
  #texLoader;
  #hdrLoader;
  #pmrem = null;

  #gltfCache = new Map();   // url -> Promise<{scene, animations, clips}>  (the master, never handed out)
  #texCache = new Map();    // cacheKey -> Promise<THREE.Texture>
  #hdrCache = new Map();    // url -> Promise<{envMap, source, target}>
  #materials = [];          // everything pbr() built, so dispose() can free it

  #progressFns = [];
  #total = 0;
  #settled = 0;
  #files = 0;
  #bytes = 0;
  #cacheHits = 0;
  #disposed = false;

  /** @param {object} [opts] @param {THREE.WebGLRenderer} [opts.renderer] needed for HDRI PMREM. */
  constructor(opts = {}) {
    this.#renderer = opts.renderer ?? null;

    // Every repo GLB goes through one loader pair so the Draco decoder workers are shared.
    this.#draco = new DRACOLoader().setDecoderPath(opts.dracoPath ?? DRACO_PATH);
    this.#gltfLoader = new GLTFLoader().setDRACOLoader(this.#draco);
    this.#texLoader = new THREE.TextureLoader();
    this.#hdrLoader = new RGBELoader();
  }

  /**
   * Subscribe to aggregate load progress — this is what drives `LoadingScreen.setProgress`.
   * Fires on every start and every settle, so `ratio` is monotone within one `loadAll` batch.
   * @param {(p:{loaded:number,total:number,label:string,ratio:number})=>void} fn
   */
  onProgress(fn) {
    if (typeof fn === 'function') this.#progressFns.push(fn);
  }

  /**
   * GLB → `{scene, animations, clips}` where `clips` is `{name: AnimationClip}` so a game can write
   * `mixer.clipAction(gltf.clips.Walk)` without hunting through an array. Parsed once per URL and
   * handed out as an independent `SkeletonUtils.clone`, which is the whole point: 40 bots off one
   * file each get their own skeleton and animate independently.
   * @param {string} url
   * @returns {Promise<{scene:THREE.Object3D, animations:THREE.AnimationClip[], clips:Record<string,THREE.AnimationClip>}>}
   */
  async gltf(url) {
    return this.#instance(await this.#master(url));
  }

  /**
   * Load n independent clones in one call — spawning a crowd off a single file without writing the
   * same `Promise.all` in three games.
   * @param {string} url
   * @param {number} count
   * @returns {Promise<Array<{scene:THREE.Object3D, animations:THREE.AnimationClip[], clips:Record<string,THREE.AnimationClip>}>>}
   */
  async gltfClones(url, count) {
    const master = await this.#master(url);
    const out = new Array(Math.max(0, count | 0));
    for (let i = 0; i < out.length; i++) out[i] = this.#instance(master);
    return out;
  }

  /**
   * A single texture with the colour space and tiling a game actually asked for. Cached by URL
   * *and* repeat/wrap/aniso: distinct repeats get distinct `Texture` objects sharing one GPU upload,
   * because mutating `repeat` on a shared texture is the classic three.js asset bug.
   * @param {string} url
   * @param {object} [opts]
   * @param {[number,number]} [opts.repeat=[1,1]]
   * @param {boolean} [opts.srgb=true]      false for normal / AO / roughness / metalness data maps
   * @param {number} [opts.aniso=4]
   * @param {'repeat'|'clamp'|'mirror'} [opts.wrap='repeat']
   * @returns {Promise<THREE.Texture>}
   */
  async texture(url, {repeat = [1, 1], srgb = true, aniso = 4, wrap = 'repeat'} = {}) {
    const rx = repeat[0] ?? 1;
    const ry = repeat[1] ?? 1;
    const key = `${url}|${srgb ? 's' : 'l'}|${wrap}|${aniso}|${rx}x${ry}`;

    const hit = this.#texCache.get(key);
    if (hit) { this.#cacheHits++; return hit; }

    const base = this.#baseTexture(url, srgb);
    // The unmodified variant *is* the base texture; only distinct tiling needs its own object.
    // A clone shares the base's `Source`, so the extra object costs no second GPU upload.
    const pending = base.then((tex) => {
      const wrapMode = WRAP_MODES[wrap] ?? THREE.RepeatWrapping;
      if (tex.repeat.x === rx && tex.repeat.y === ry &&
          tex.wrapS === wrapMode && tex.anisotropy === aniso) return tex;
      const out = tex.clone();
      out.wrapS = out.wrapT = wrapMode;
      out.repeat.set(rx, ry);
      out.anisotropy = aniso;
      out.needsUpdate = true;
      return out;
    });

    this.#texCache.set(key, pending);
    return pending;
  }

  /**
   * Assemble a Poly Haven texture set into one material.
   * Directory layout: `<dir>/diff.jpg`, `<dir>/nor_gl.jpg`, `<dir>/arm.jpg`
   * `arm` is AO(R) / Roughness(G) / Metalness(B) — three.js reads exactly those channels, so the
   * one image drives `aoMap` + `roughnessMap` + `metalnessMap` and there is nothing to unpack.
   * Missing files degrade silently to a plain material, so a half-downloaded art pack still runs.
   * @param {string} dir  directory with no trailing slash, e.g. '/games/assets/textures/asphalt_02'
   * @param {object} [opts] `repeat`/`aniso` go to the textures, everything else to the material
   * @returns {Promise<THREE.MeshStandardMaterial>}
   */
  async pbr(dir, {repeat = [1, 1], aniso = 4, ...materialOpts} = {}) {
    const root = dir.replace(/\/+$/, '');
    const [diff, nor, arm] = await Promise.all(PBR_FILES.map(({file, srgb}) =>
      this.texture(`${root}/${file}`, {repeat, srgb, aniso}).catch(() => null)));

    const params = {
      name: root.slice(root.lastIndexOf('/') + 1),
      map: diff ?? undefined,
      normalMap: nor ?? undefined,
      // aoMap reads UV channel 0 in r185, so a plane's default UV set is enough — no uv1 needed.
      aoMap: arm ?? undefined,
      roughnessMap: arm ?? undefined,
      metalnessMap: arm ?? undefined,
      // three multiplies map by scalar, so both scalars must be 1 for the packed map to read as
      // authored. Leaving metalness at its 0 default would zero the metalness channel outright.
      roughness: arm ? 1 : 0.85,
      metalness: arm ? 1 : 0,
    };
    if (!diff) params.color = 0x8d8d8d;
    for (const [k, v] of Object.entries(materialOpts)) if (v !== undefined) params[k] = v;
    for (const k of Object.keys(params)) if (params[k] === undefined) delete params[k];

    const mat = new THREE.MeshStandardMaterial(params);
    this.#materials.push(mat);
    return mat;
  }

  /**
   * Equirect `.hdr` → PMREM environment map, which is what makes metal and car paint read as metal.
   * `background:true` also puts the sky on screen, honouring `backgroundBlurriness` /
   * `backgroundIntensity` (both live on `Scene` in r185, so no skybox mesh is involved).
   * @param {string} url
   * @param {object} [opts]
   * @param {THREE.Scene} [opts.scene]          receives `environment` (+ `background` if asked)
   * @param {boolean} [opts.background=false]
   * @param {number} [opts.backgroundBlur=0]    0..1; >0 makes the background a blurred CubeUV
   * @param {number} [opts.intensity=1]         scales both environment and background
   * @returns {Promise<THREE.Texture|null>} null when no renderer was given
   */
  async hdri(url, {scene = null, background = false, backgroundBlur = 0, intensity = 1} = {}) {
    if (!this.#renderer) {
      console.warn('AssetKit.hdri: constructed without a renderer, so no PMREM is possible.');
      return null;
    }

    let pending = this.#hdrCache.get(url);
    if (pending) this.#cacheHits++;
    else {
      pending = this.#track(url, this.#hdrLoader.loadAsync(url).then((source) => {
        this.#recordLoad(url);
        source.mapping = THREE.EquirectangularReflectionMapping;
        this.#pmrem ??= new THREE.PMREMGenerator(this.#renderer);
        this.#pmrem.compileEquirectangularShader();
        const target = this.#pmrem.fromEquirectangular(source);
        return {envMap: target.texture, source, target};
      }));
      this.#hdrCache.set(url, pending);
    }

    const {envMap, source} = await pending;
    if (scene) {
      scene.environment = envMap;
      scene.environmentIntensity = intensity;
      if (background) {
        scene.background = source;
        scene.backgroundBlurriness = backgroundBlur;
        scene.backgroundIntensity = intensity;
      }
    }
    return envMap;
  }

  /**
   * Fire-and-forget parallel load for a whole level's asset list. Rejects only if a *required*
   * entry fails, so an art pack with a hole in it still boots.
   * @param {Record<string,{url:string, kind:'gltf'|'texture'|'pbr'|'hdri', opts?:object,
   *                        optional?:boolean}>} spec
   * @returns {Promise<Record<string, any>>} missing optional entries are null
   */
  async loadAll(spec) {
    const names = Object.keys(spec);
    const results = await Promise.allSettled(names.map((name) => {
      const {url, kind, opts} = spec[name];
      switch (kind) {
        case 'gltf': return this.gltf(url);
        case 'texture': return this.texture(url, opts);
        case 'pbr': return this.pbr(url, opts);
        case 'hdri': return this.hdri(url, opts);
        default: return Promise.reject(new Error(`AssetKit.loadAll: unknown kind '${kind}' for '${name}'`));
      }
    }));

    const out = {};
    for (let i = 0; i < names.length; i++) {
      const name = names[i];
      const r = results[i];
      if (r.status === 'fulfilled') { out[name] = r.value; continue; }
      if (!spec[name].optional) throw r.reason;
      out[name] = null;
    }
    return out;
  }

  /** @returns {{files:number, bytes:number, cacheHits:number}} for the loading screen's footer. */
  get stats() {
    return {files: this.#files, bytes: this.#bytes, cacheHits: this.#cacheHits};
  }

  /** Free every GPU resource this kit created, including the Draco decoder workers. */
  dispose() {
    if (this.#disposed) return;
    this.#disposed = true;

    for (const pending of this.#texCache.values()) pending.then((t) => t.dispose(), () => {});
    for (const pending of this.#gltfCache.values()) {
      pending.then((master) => master.scene.traverse(disposeNode), () => {});
    }
    for (const pending of this.#hdrCache.values()) {
      pending.then(({source, target}) => { source.dispose(); target.dispose(); }, () => {});
    }
    for (const mat of this.#materials) mat.dispose();

    this.#texCache.clear();
    this.#gltfCache.clear();
    this.#hdrCache.clear();
    this.#materials.length = 0;
    this.#progressFns.length = 0;

    this.#pmrem?.dispose();
    this.#pmrem = null;
    this.#draco.dispose();
  }

  /** Parse a GLB at most once per URL. The result is the master — callers only ever see clones. */
  #master(url) {
    const hit = this.#gltfCache.get(url);
    if (hit) { this.#cacheHits++; return hit; }

    const pending = this.#track(url, this.#gltfLoader.loadAsync(url).then((gltf) => {
      this.#recordLoad(url);
      gltf.scene.traverse((node) => {
        if (!node.isMesh) return;
        node.castShadow = true;
        node.receiveShadow = true;
        // A skinned mesh's bounding box is its bind pose, so an animation that reaches outside it
        // makes the whole character pop out of view. Culling it per-instance is not worth that.
        if (node.isSkinnedMesh) node.frustumCulled = false;
      });
      const clips = {};
      for (const clip of gltf.animations) clips[clip.name] = clip;
      return {scene: gltf.scene, animations: gltf.animations, clips};
    }));

    this.#gltfCache.set(url, pending);
    return pending;
  }

  /** One independent instance of a parsed GLB: fresh skeleton, shared geometry and clips. */
  #instance(master) {
    return {
      scene: SkeletonUtils.clone(master.scene),
      animations: master.animations.slice(),
      clips: {...master.clips},
    };
  }

  /** One `Texture` per URL+colour space; `texture()` clones it for each distinct tiling. */
  #baseTexture(url, srgb) {
    const key = `${url}|${srgb ? 's' : 'l'}|base`;
    const hit = this.#texCache.get(key);
    if (hit) return hit;

    const pending = this.#track(url, this.#texLoader.loadAsync(url).then((tex) => {
      this.#recordLoad(url);
      tex.colorSpace = srgb ? THREE.SRGBColorSpace : THREE.NoColorSpace;
      tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
      tex.anisotropy = 4;
      return tex;
    }));

    this.#texCache.set(key, pending);
    return pending;
  }

  /** Count a request into the aggregate progress, whatever it turns out to be. */
  #track(label, promise) {
    this.#total++;
    const settle = () => { this.#settled++; this.#emit(label); };
    promise.then(settle, settle);
    this.#emit(label);
    return promise;
  }

  #emit(label) {
    if (this.#progressFns.length === 0) return;
    const p = {
      loaded: this.#settled,
      total: this.#total,
      label,
      ratio: this.#total === 0 ? 1 : this.#settled / this.#total,
    };
    for (const fn of this.#progressFns) {
      try { fn(p); } catch (err) { console.warn('AssetKit: progress listener threw', err); }
    }
  }

  /** Byte count comes from resource timing — three's loaders do not report size for images. */
  #recordLoad(url) {
    this.#files++;
    try {
      const href = new URL(url, location.href).href;
      const entries = performance.getEntriesByName(href, 'resource');
      const entry = entries[entries.length - 1];
      if (entry) this.#bytes += entry.encodedBodySize || entry.transferSize || 0;
    } catch { /* resource timing is a nicety, never a failure */ }
  }
}

function disposeNode(node) {
  node.geometry?.dispose();
  const mat = node.material;
  if (!mat) return;
  for (const m of Array.isArray(mat) ? mat : [mat]) {
    for (const value of Object.values(m)) if (value?.isTexture) value.dispose();
    m.dispose();
  }
}

/**
 * Canvas-drawn textures, so the games get signage, lane paint and gauge faces with zero downloads.
 * @param {number} width
 * @param {number} height
 * @param {(ctx:CanvasRenderingContext2D, width:number, height:number)=>void} draw
 * @param {object} [opts]
 * @param {boolean} [opts.srgb=true]  false when the canvas encodes data rather than colour
 * @param {[number,number]} [opts.repeat=[1,1]]
 * @returns {THREE.CanvasTexture}
 */
export function canvasTexture(width, height, draw, {srgb = true, repeat = [1, 1]} = {}) {
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, width | 0);
  canvas.height = Math.max(1, height | 0);
  const ctx = canvas.getContext('2d');
  draw(ctx, canvas.width, canvas.height);

  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = srgb ? THREE.SRGBColorSpace : THREE.NoColorSpace;
  tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
  tex.repeat.set(repeat[0] ?? 1, repeat[1] ?? 1);
  tex.anisotropy = 4;
  tex.needsUpdate = true;
  return tex;
}

/**
 * Vertical gradient sky fallback for when no HDRI is present — assign it to `scene.background`.
 * Also useful as a cheap ramp for sprite tinting.
 * @param {Array<string|[number,string]|{offset:number,color:string}>} stops CSS colours, either
 *   evenly spaced top→bottom or with explicit 0..1 offsets
 * @param {number} [size=256]
 * @returns {THREE.CanvasTexture}
 */
export function gradientTexture(stops, size = 256) {
  const list = stops && stops.length ? stops : ['#8ec5ff', '#dfeeff'];
  const height = Math.max(2, size | 0);
  const canvas = document.createElement('canvas');
  canvas.width = 1;
  canvas.height = height;

  const ctx = canvas.getContext('2d');
  const grad = ctx.createLinearGradient(0, 0, 0, height);
  for (let i = 0; i < list.length; i++) {
    const s = list[i];
    const even = list.length === 1 ? 0 : i / (list.length - 1);
    if (Array.isArray(s)) grad.addColorStop(THREE.MathUtils.clamp(s[0], 0, 1), s[1]);
    else if (typeof s === 'object') grad.addColorStop(THREE.MathUtils.clamp(s.offset ?? even, 0, 1), s.color);
    else grad.addColorStop(even, s);
  }
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, 1, height);

  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.wrapS = tex.wrapT = THREE.ClampToEdgeWrapping;
  tex.minFilter = THREE.LinearFilter;   // a 1px-wide strip has nothing useful to mip
  tex.magFilter = THREE.LinearFilter;
  tex.generateMipmaps = false;
  tex.needsUpdate = true;
  return tex;
}
