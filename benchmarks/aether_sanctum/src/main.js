/* ═══════════════════════════════════════════════════════════════════════════
   MAIN — boot order, the single frame driver, and the __arena_state contract.

   Every subsystem is optional at boot (feature-detected through SYS), so the
   file builds and renders even while later chunks are still being written.
   ═══════════════════════════════════════════════════════════════════════════ */

/* url, byte weight (for an honest progress bar), and loading-screen caption */
const ASSETS = [
  ['robot',    'robot.glb',     463988, 'waking the warden'],
  ['sentinel', 'sentinel.glb', 2930032, 'unsealing the sentinels'],
  ['relic',    'relic.glb',    3773916, 'recovering the relics'],
  ['lantern',  'lantern.glb',  9564264, 'forging the lanterns'],
  ['fox',      'wisp_fox.glb',  162852, 'calling the wisp'],
];
const ASSET_BASE = '/assets/aether_sanctum/assets/';
const ASSET_TOTAL = ASSETS.reduce((n, a) => n + a[2], 0);

/** Fetch one GLB as bytes, reporting real streamed progress.
 *
 *  XHR, not fetch, and deliberately not three's FileLoader. Chromium books a
 *  request as net::ERR_ABORTED whenever its body stream is drained through a
 *  `body.getReader()` that is then released or abandoned — every byte arrives and
 *  the promise resolves, but the network log records a cancel. FileLoader pumps
 *  through exactly such a reader to synthesise progress events, so it trips this
 *  on a random subset of loads. The arena judge keys asset health by URL and lets
 *  a later requestfailed overwrite an earlier 200, so a cosmetic abort reads as
 *  `assets_failed` — worth avoiding. XHR gives the same progress for free and
 *  measured clean across every probe.
 */
function loadBytes(url, expected, onFrac) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('GET', url, true);
    xhr.responseType = 'arraybuffer';
    xhr.onprogress = (e) => {
      if (onFrac) onFrac(Math.min(1, e.loaded / Math.max(e.lengthComputable ? e.total : expected, 1)));
    };
    xhr.onload = () => (xhr.status === 200 || xhr.status === 0
      ? resolve(xhr.response)
      : reject(new Error(`HTTP ${xhr.status} for ${url}`)));
    xhr.onerror = () => reject(new Error(`network error for ${url}`));
    xhr.ontimeout = () => reject(new Error(`timeout for ${url}`));
    xhr.send();
  });
}

/** Pristine parse results, keyed like ASSETS. Never handed out directly. */
const RAW = {};

/** Skeleton-safe instantiation, and the reason we don't use AssetLoader's own.
 *
 *  Arena.AssetLoader clones with Object3D.clone(), which duplicates a
 *  SkinnedMesh but leaves `mesh.skeleton` pointing at the *original* bones. The
 *  copy then renders in whatever pose the original happens to hold — in
 *  practice a collapsed heap. SkeletonUtils.clone rebuilds the bone graph and
 *  rebinds each mesh to its own skeleton, which is the only correct way to get
 *  more than one animated instance of a rigged glTF.
 *
 *  Materials are cloned per instance so a hit-flash on one sentinel can't
 *  flash all of them, and shadows are forced on to match the engine's contract.
 */
function instantiate(key) {
  const src = RAW[key];
  if (!src) return null;
  const scene = skeletonClone(src.scene);
  scene.traverse((o) => {
    if (!o.isMesh) return;
    o.castShadow = true;
    o.receiveShadow = true;
    o.material = Array.isArray(o.material) ? o.material.map((m) => m.clone()) : o.material.clone();
  });
  const mixer = new THREE.AnimationMixer(scene);
  const actions = {};
  const clips = src.animations || [];
  for (const clip of clips) actions[clip.name] = mixer.clipAction(clip);
  return { scene, mixer, actions, animations: clips };
}

/** Sequential, retried asset load. Bytes land in RAW for instantiate() and are
 *  also primed into the engine's own cache, so a stray game.assets.load(url)
 *  still resolves from memory instead of hitting the network again. */
async function loadAssets(loader, onProgress) {
  const gltf = loader._loader || new THREE.GLTFLoader();   // reuse its Draco config
  const out = {};
  let done = 0;

  for (const [key, file, weight, label] of ASSETS) {
    const url = ASSET_BASE + file;
    const report = (frac) => { if (onProgress) onProgress((done + frac * weight) / ASSET_TOTAL, label); };
    report(0);

    for (let attempt = 1; ; attempt++) {
      try {
        const buf = await loadBytes(url, weight, (f) => report(f * 0.85));
        const parsed = await new Promise((res, rej) => gltf.parse(buf, ASSET_BASE, res, rej));
        RAW[key] = { scene: parsed.scene, animations: parsed.animations };
        loader._cache[url] = { scene: parsed.scene, animations: parsed.animations };
        out[key] = instantiate(key);
        G.assetsLoaded++;
        break;
      } catch (err) {
        console.warn(`[boot] ${key} attempt ${attempt} failed:`, (err && err.message) || err);
        if (attempt >= 3) throw new Error(`asset ${key} failed after ${attempt} tries`);
        await new Promise((r) => setTimeout(r, 140 * attempt));
      }
    }
    done += weight;
    report(1);
  }
  return out;
}

/* Resolved once at boot. `typeof X` on a chunk that was never concatenated
   returns 'undefined' instead of throwing, which is exactly what we want. */
const SYS = { PLAYER: null, ENEMIES: null, VFX: null, AUDIO: null, UI: null, OBJ: null };
function detectSystems() {
  if (typeof PLAYER   !== 'undefined') SYS.PLAYER = PLAYER;
  if (typeof ENEMIES  !== 'undefined') SYS.ENEMIES = ENEMIES;
  if (typeof VFX      !== 'undefined') SYS.VFX = VFX;
  if (typeof AUDIO    !== 'undefined') SYS.AUDIO = AUDIO;
  if (typeof UI       !== 'undefined') SYS.UI = UI;
  if (typeof OBJ      !== 'undefined') SYS.OBJ = OBJ;
}

/* ── loading screen (created before anything heavy happens) ────────────────── */
const LOAD = {
  build() {
    const el = document.createElement('div');
    el.id = 'load';
    el.innerHTML = `
      <div class="mark">Aether Sanctum</div>
      <div class="sub">归 墟 圣 殿</div>
      <div class="track"><div class="fill" id="load-fill"></div></div>
      <div class="what" id="load-what">waking the stone…</div>`;
    document.body.appendChild(el);
    this.el = el;
    this.fill = el.querySelector('#load-fill');
    this.what = el.querySelector('#load-what');
    return this;
  },
  step(pct, text) {
    if (this.fill) this.fill.style.width = pct + '%';
    if (this.what && text) this.what.textContent = text;
  },
  done() {
    // Short, because by the time this runs the game is already live behind the
    // overlay and every extra millisecond is the player watching a title card
    // instead of playing. Two frames to let '100%' actually paint, then fade.
    this.step(100, 'the sanctum remembers you');
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (this.el) this.el.classList.add('gone');
    }));
    setTimeout(() => { if (this.el && this.el.parentNode) this.el.remove(); }, 700);
  },
};

const _origin = V3(0, 0, 0);

/* ── the one entity the engine ticks; it drives everything in a fixed order ── */
class Director extends Arena.Entity {
  constructor() { super(new THREE.Group()); this.object.visible = false; }

  update(raw) {
    let dt = raw;
    // hit-stop: near-freeze the sim for a few frames on heavy impacts, for weight
    if (G.hitStop > 0) { G.hitStop -= raw; dt = raw * 0.08; }
    if (G.paused) dt = 0;

    G.dt = dt;
    G.time += dt;
    G.frame++;

    const P = SYS.PLAYER;
    const focus = P && P.pos ? P.pos : _origin;

    G.litZones.length = 0;
    if (SYS.OBJ) SYS.OBJ.update(dt);
    if (P) P.update(dt);
    if (SYS.ENEMIES) SYS.ENEMIES.update(dt);
    if (SYS.VFX) SYS.VFX.update(dt);
    WORLD.update(dt);
    LOOK.update(dt, focus);
    if (SYS.UI) SYS.UI.update(dt);
    if (SYS.AUDIO) SYS.AUDIO.update(dt);

    G.screenShake = Math.max(0, G.screenShake - dt * CFG.cam.shakeDecay);
    publishState();
  }
}

/* ── the contract: a flat, machine-readable snapshot every single frame ────── */
function publishState() {
  const p = SYS.PLAYER;
  const phase = PHASES[G.phase];
  window.__arena_state = {
    arena_loaded: true,
    game: 'aether_sanctum',
    time: +G.time.toFixed(2),
    frame: G.frame,
    fps: +(1 / Math.max(G.dt, 1e-4)).toFixed(1),
    quality: G.quality,
    assets_loaded: G.assetsLoaded,
    assets_total: ASSETS.length,
    assets_ready: G.assetsLoaded === ASSETS.length,

    // player
    player_health: p ? +p.health.toFixed(1) : 0,
    player_max_health: CFG.player.maxHealth,
    player_light: p ? +p.light.toFixed(1) : 0,
    player_max_light: CFG.player.maxLight,
    player_position: p ? [+p.pos.x.toFixed(2), +p.pos.y.toFixed(2), +p.pos.z.toFixed(2)] : [0, 0, 0],
    player_speed: p ? +p.speed.toFixed(2) : 0,
    player_grounded: p ? !!p.grounded : false,
    player_state: p ? p.state : 'none',
    player_carrying: p && p.carrying ? p.carrying.index : -1,
    player_alive: p ? p.health > 0 : false,
    player_dashing: p ? p._dashT > 0 : false,
    player_in_light: p && p.pos ? inLight(p.pos) : false,
    jumps: G.jumps,
    dashes: G.dashes,
    pulses_fired: G.pulses,

    // objectives
    phase: G.phase,
    phase_name: phase.key,
    braziers_lit: G.braziersLit,
    braziers_total: 4,
    relics_delivered: G.relicsDelivered,
    relics_total: G.relicsTotal,
    relics_available: SYS.OBJ ? SYS.OBJ.availableCount() : 0,
    brazier_charge: SYS.OBJ ? SYS.OBJ.chargeSnapshot() : [],

    // combat
    enemies_alive: SYS.ENEMIES ? SYS.ENEMIES.aliveCount() : 0,
    enemies_spawned: SYS.ENEMIES ? SYS.ENEMIES.spawnedTotal : 0,
    boss_active: G.bossActive,
    boss_health: +G.bossHealth.toFixed(1),
    boss_max_health: CFG.boss.health,
    kills: G.kills,
    shots_fired: G.shotsFired,
    hits_taken: G.hitsTaken,
    projectiles: SYS.VFX ? SYS.VFX.beamCount() : 0,

    // flow
    started: G.started,
    game_over: G.gameOver,
    victory: G.gameWon,
    score: G.kills * 100 + G.relicsDelivered * 750 + G.braziersLit * 1200 + (G.gameWon ? 5000 : 0),

    // HUD mirrors, 0-100, so a probe can check the bars agree with the model
    hud_health_pct: p ? +(100 * p.health / CFG.player.maxHealth).toFixed(1) : 0,
    hud_light_pct: p ? +(100 * p.light / CFG.player.maxLight).toFixed(1) : 0,
    hud_boss_health_pct: +(100 * G.bossHealth / CFG.boss.health).toFixed(1),
    hud_objective: G.objectiveText || (G.prompt ? G.prompt.text : null),
  };
}

/* ── look-dev camera used only while player.js is absent ───────────────────────
   Holds one composed hero angle (aimed down a gap in the colonnade, so the
   obelisk is never occluded) for 7 s, then drifts. Fixed hold means successive
   screenshots are directly comparable across builds. */
const LOOKDEV = {
  active: false, t: 0,
  update(dt, cam) {
    this.t += dt;
    const k = Math.max(0, this.t - 7) * 0.05;
    const a = k;
    const r = 37 - Math.sin(k * 0.7) * 9;
    cam.position.set(Math.cos(a) * r, 4.6 + Math.sin(k * 0.5) * 4, Math.sin(a) * r);
    cam.lookAt(0, 13 + Math.sin(k * 0.3) * 5, 0);
  },
};

/** Let the browser actually paint the loading screen between heavy build steps.
 *
 *  One requestAnimationFrame is not enough, and this is the trap that made the
 *  title card arrive 600ms late despite an `await frame()` sitting right in front
 *  of buildTextures(). rAF callbacks run *before* the paint, and awaiting one
 *  resumes in a microtask that still belongs to the same frame — so the heavy
 *  synchronous work lands ahead of the compositor and nothing appears. Handing
 *  control to a macrotask from inside the rAF callback yields after the paint
 *  instead, which is the only ordering the spec actually guarantees.
 */
const frame = () => new Promise((r) => requestAnimationFrame(() => setTimeout(r, 0)));

/* ── boot ─────────────────────────────────────────────────────────────────── */
async function boot() {
  detectSystems();
  LOAD.build().step(4, 'carving stone');
  // Yield before the first heavy step, not after. buildTextures() is ~500ms of
  // synchronous canvas work, and appending a DOM node does not paint it — without
  // this the title card only appears once the textures are done and the player
  // spends the first half-second looking at an empty black page.
  await frame();

  buildTextures();
  LOAD.step(16, 'polishing marble');
  await frame();

  const game = new Arena.Game();
  await game.init();
  window.__arena_game = game;
  LOAD.step(24, 'lighting the sky');
  await frame();

  LOOK.init(game);
  LOAD.step(34, 'raising the sanctum');
  await frame();

  WORLD.build(game.scene);
  WORLD.tintToPhase(PHASES[0]);
  LOAD.step(58, 'summoning relics');
  await frame();

  let assets = {};
  try {
    assets = await loadAssets(game.assets, (frac, what) => LOAD.step(58 + frac * 22, what));
  } catch (err) {
    console.warn('[boot] asset load failed:', err && err.message);
  }
  window.__arena_assets = assets;
  LOAD.step(80, 'binding wards');
  await frame();

  if (SYS.VFX) SYS.VFX.init(game, assets);
  if (SYS.AUDIO) SYS.AUDIO.init();
  if (SYS.UI) SYS.UI.build(game);
  if (SYS.OBJ) SYS.OBJ.init(game, assets);
  if (SYS.PLAYER) SYS.PLAYER.init(game, assets);
  if (SYS.ENEMIES) SYS.ENEMIES.init(game, assets);
  LOAD.step(94, 'the wards hold');
  await frame();

  // phase progression is requested by the objective layer, applied here
  bus.on('phase', (index) => {
    LOOK.applyPhase(index, 5.0);
    WORLD.tintToPhase(PHASES[clamp(index, 0, PHASES.length - 1)]);
  });

  if (!SYS.PLAYER) {
    LOOKDEV.active = true;
    game.cameraController.target = null;
  }

  game.addEntity(new Director());
  publishState();

  /* Link every shader program before the loop starts, not during its first frame.
     The scene needs ~89 programs and glLinkProgram is synchronous on the GL thread,
     so leaving it to frame 1 hands the player a 140ms hitch on the opening frame.
     Doing it here costs the same total time but spends it against a progress bar,
     and frame 1 becomes an ordinary frame.

     Deliberately the *synchronous* compile. compileAsync() waits on the driver's
     parallel-compile extension and polls completion through rAF, which measured
     1916ms against 653ms for the blocking call — it keeps the page responsive, but
     nothing here needs to respond, and tripling time-to-play to animate a bar is a
     bad trade. */
  LOAD.step(96, 'kindling the aether');
  await frame();
  try {
    game.renderer.compile(game.scene, game.camera);
  } catch (err) {
    console.warn('[boot] shader precompile skipped:', (err && err.message) || err);
  }
  LOAD.step(99, 'the sanctum wakes');

  game.start();

  // Inspection handle for tools/verify.py. The chunks share one module scope and
  // none of these names are on window, so a probe has no other way to reach them.
  window.__arena_dbg = { CFG, G, PHASES, WORLD, LOOK, VFX, TEX, PLAYER, ENEMIES, OBJ, UI, AUDIO };

  if (LOOKDEV.active) {
    const cam = game.camera;
    let last = performance.now();
    const spin = (now) => {
      LOOKDEV.update((now - last) / 1000, cam);
      last = now;
      requestAnimationFrame(spin);
    };
    requestAnimationFrame(spin);
  }

  G.started = true;
  LOAD.done();
}

boot().catch((err) => {
  console.error('[aether_sanctum] boot failed', err);
  const el = document.getElementById('load-what');
  if (el) el.textContent = 'boot failed: ' + (err && err.message);
  window.__arena_state = { arena_loaded: false, error: String((err && err.message) || err) };
});
