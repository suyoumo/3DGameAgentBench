/**
 * Engine: renderer, scene, camera, post chain, and the update loop everything else hangs off.
 *
 * Three callback lists rather than one, because the ordering bugs they prevent are the expensive
 * kind: physics that jitters when the frame rate changes (needs a fixed step), and a chase camera
 * that lags one frame behind the car it follows (needs to run after everything else has moved).
 */
import {
  THREE, EffectComposer, RenderPass, UnrealBloomPass, OutputPass, ShaderPass, VignetteShader,
} from './boot.js';

/** The physics tick. 60 Hz regardless of display rate, so a 144 Hz monitor does not change handling. */
export const FIXED_DT = 1 / 60;

/** Quality tiers. `pixelRatio` is a cap, not a target — a 1x display never renders at 2x. */
const QUALITY = {
  ultra:  {pixelRatio: 2,    shadowMapSize: 2048, bloom: true},
  high:   {pixelRatio: 1.5,  shadowMapSize: 2048, bloom: true},
  medium: {pixelRatio: 1.25, shadowMapSize: 1024, bloom: true},
  low:    {pixelRatio: 1,    shadowMapSize: 512,  bloom: false},
};
const LADDER = ['low', 'medium', 'high', 'ultra'];

const _v = new THREE.Vector3();

export class Engine {
  /**
   * @param {object} [opts]
   * @param {HTMLElement} [opts.container=document.body]
   * @param {number} [opts.fov=70]
   * @param {number} [opts.near=0.1]
   * @param {number} [opts.far=2000]
   * @param {'high'|'medium'|'low'|'off'} [opts.shadows='high']
   * @param {boolean} [opts.bloom=true]
   * @param {number} [opts.bloomStrength=0.35]
   * @param {number} [opts.bloomThreshold=0.85]
   * @param {boolean} [opts.vignette=true]
   * @param {number} [opts.exposure=1.0]
   * @param {number} [opts.pixelRatioCap=2]
   * @param {boolean} [opts.adaptiveQuality=true]
   */
  constructor(opts = {}) {
    this.opts = {
      container: document.body, fov: 70, near: 0.1, far: 2000, shadows: 'high',
      bloom: true, bloomStrength: 0.35, bloomThreshold: 0.85, vignette: true,
      exposure: 1.0, pixelRatioCap: 2, adaptiveQuality: true, ...opts,
    };
    const o = this.opts;

    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(o.fov, this.#aspect(), o.near, o.far);
    this.camera.position.set(0, 2, 6);

    this.renderer = new THREE.WebGLRenderer({antialias: true, powerPreference: 'high-performance'});
    // ACES stays on the renderer even with the composer active: OutputPass copies this value into
    // its own shader, and three.js already skips tone mapping when drawing into a render target.
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = o.exposure;
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.shadowMap.enabled = o.shadows !== 'off';
    // PCFSoftShadowMap is deprecated in r185 and silently falls back to PCF anyway, so ask for what
    // we actually get. Softness at the 'high'/'ultra' tiers comes from map size and a tuned radius
    // instead — see #configureShadow.
    this.renderer.shadowMap.type = THREE.PCFShadowMap;
    // The frame's draw-call count is only truthful if we own the reset. three.js clears
    // `renderer.info` at the top of every `render()`, so with an EffectComposer the number left
    // standing at the end of a frame is the final fullscreen pass — 1 — no matter how large the
    // scene is. Reset once per frame in #tick, and the count covers shadow maps and all passes.
    this.renderer.info.autoReset = false;
    const cv = this.renderer.domElement;
    cv.style.cssText = 'position:fixed;inset:0;display:block;width:100%;height:100%;touch-action:none';
    o.container.appendChild(cv);

    this.sunLight = new THREE.DirectionalLight(0xfff3e0, 2.4);
    this.sunLight.position.set(60, 90, 40);
    this.sunLight.castShadow = o.shadows !== 'off';
    this.sunLight.shadow.mapSize.set(2048, 2048);
    // Shadow acne on a shallow-lit ground plane is the single most common way an otherwise good
    // scene looks amateur. normalBias offsets the lookup along the surface normal, which fixes it
    // without the peter-panning that a large constant bias causes; the small constant bias mops up
    // the flat surfaces where the normal offset does nothing.
    this.sunLight.shadow.bias = -0.0006;
    this.sunLight.shadow.normalBias = 0.035;
    this.scene.add(this.sunLight, this.sunLight.target);

    this.hemiLight = new THREE.HemisphereLight(0xbfd8ff, 0x4a4034, 0.55);
    this.scene.add(this.hemiLight);

    // A three-line timer instead of THREE.Clock, which is deprecated in r185 and logs a warning on
    // construction — and a console warning is noise every game would inherit forever.
    this.clock = new Timer();
    this.elapsed = 0;
    this.stats = {fps: 0, ms: 0, frame: 0, drawCalls: 0, triangles: 0};
    /** Set by `attachInput`; the loop drives its frame edges. */
    this.input = null;

    // Adaptive quality may drop below this but never climbs above it.
    this.#requested = 'ultra';
    this.quality = {level: 'ultra', ...QUALITY.ultra};

    this.#updates = []; this.#fixed = []; this.#late = []; this.#resizes = [];
    this.#onResize = () => this.#resize();
    window.addEventListener('resize', this.#onResize);

    this.setShadowExtent(80);
    this.#buildPost();
    this.#resize();

    window.__arena_state ??= {};
  }

  #updates; #fixed; #late; #resizes; #onResize;
  #raf = 0; #paused = false; #running = false;
  #accum = 0; #trauma = 0; #traumaDecay = 2;
  #bloomPass = null; #vignettePass = null;
  #fpsSamples = new Float32Array(30); #fpsIndex = 0; #fpsFilled = 0;
  #slowFrames = 0; #fastFrames = 0; #requested = 'ultra';
  #shadowExtent = 80;

  #aspect() {
    const c = this.opts.container;
    const w = c === document.body ? window.innerWidth : c.clientWidth;
    const h = c === document.body ? window.innerHeight : c.clientHeight;
    return w / Math.max(1, h);
  }

  #size() {
    const c = this.opts.container;
    return c === document.body
      ? [window.innerWidth, window.innerHeight]
      : [c.clientWidth || window.innerWidth, c.clientHeight || window.innerHeight];
  }

  // ---- callbacks -----------------------------------------------------------------------------

  /** Variable-step: anything that reads input or drives visuals. `dt` is clamped to 0.1 s. */
  onUpdate(fn) { this.#updates.push(fn); return fn; }
  /** Fixed-step at exactly FIXED_DT. Physics and anything else that must be frame-rate-independent. */
  onFixed(fn) { this.#fixed.push(fn); return fn; }
  /** After all updates, before render — camera rigs belong here or they lag a frame. */
  onLateUpdate(fn) { this.#late.push(fn); return fn; }
  onResize(fn) { this.#resizes.push(fn); return fn; }
  /** Remove from whichever list holds it. */
  off(fn) {
    for (const list of [this.#updates, this.#fixed, this.#late, this.#resizes]) {
      const i = list.indexOf(fn);
      if (i >= 0) list.splice(i, 1);
    }
  }

  // ---- loop ----------------------------------------------------------------------------------

  start() {
    if (this.#running) return;
    this.#running = true;
    this.clock.start();
    const frame = () => {
      this.#raf = requestAnimationFrame(frame);
      this.#tick();
    };
    this.#raf = requestAnimationFrame(frame);
  }

  stop() {
    this.#running = false;
    cancelAnimationFrame(this.#raf);
    this.#raf = 0;
    this.clock.stop();
  }

  /** Pause updates but render one more frame, so a pause menu is not laid over a blank canvas. */
  setPaused(paused) {
    const was = this.#paused;
    this.#paused = !!paused;
    if (this.#paused && !was) this.#render();
    if (!this.#paused) this.clock.getDelta();   // discard the gap so nothing sees a 20 s dt
  }
  get paused() { return this.#paused; }

  /** Smoothed frames per second. A convenience so HUD code can read `engine.fps` without
   *  reaching into `engine.stats`, which is otherwise an internal bag. */
  get fps() { return this.stats.fps; }

  #tick() {
    const raw = this.clock.getDelta();
    if (this.#paused) return;
    const dt = Math.min(raw, 0.1);
    this.elapsed += dt;

    // Trauma decays on wall-clock time so shake feels the same at any frame rate.
    if (this.#trauma > 0) this.#trauma = Math.max(0, this.#trauma - dt * this.#traumaDecay);

    // Input edges are snapshotted here rather than by a registered callback, so they are correct
    // for every game callback regardless of the order the game registered them in.
    this.input?.beginFrame();

    for (const fn of this.#updates) fn(dt, this.elapsed);

    // Fixed steps, capped: a 2 s stall must not trigger 120 catch-up ticks and stall again.
    this.#accum += dt;
    let steps = 0;
    while (this.#accum >= FIXED_DT && steps < 5) {
      for (const fn of this.#fixed) fn(FIXED_DT, this.elapsed);
      this.#accum -= FIXED_DT;
      steps++;
    }
    if (steps === 5) this.#accum = 0;

    for (const fn of this.#late) fn(dt, this.elapsed);

    this.input?.endFrame();

    this.#render();
    this.#measure(dt);
  }

  #render() {
    this.renderer.info.reset();   // we own the reset; see the autoReset note in the constructor
    if (this.composer) this.composer.render();
    else this.renderer.render(this.scene, this.camera);
  }

  #measure(dt) {
    const s = this.stats;
    s.frame++;
    s.ms = dt * 1000;
    const info = this.renderer.info;
    s.drawCalls = info.render.calls;
    s.triangles = info.render.triangles;

    this.#fpsSamples[this.#fpsIndex] = dt > 0 ? 1 / dt : 0;
    this.#fpsIndex = (this.#fpsIndex + 1) % this.#fpsSamples.length;
    this.#fpsFilled = Math.min(this.#fpsFilled + 1, this.#fpsSamples.length);
    let sum = 0;
    for (let i = 0; i < this.#fpsFilled; i++) sum += this.#fpsSamples[i];
    s.fps = Math.round(sum / this.#fpsFilled);

    const st = window.__arena_state;
    if (st) {
      st.fps = s.fps; st.quality = this.quality.level;
      // Publishing the draw-call count is what lets an automated check tell "the renderer drew a
      // frame" apart from "a requestAnimationFrame callback ran". A WebGL drawing buffer cannot be
      // read back after the render turn, so this is the only honest liveness signal from inside.
      st.drawCalls = s.drawCalls; st.renderFrame = s.frame;
    }

    if (this.opts.adaptiveQuality && this.#fpsFilled === this.#fpsSamples.length) this.#adapt(s.fps);
  }

  /**
   * Hysteresis, not a thermostat: step down only after 1.5 s of sustained bad frames and back up
   * only after 5 s of good ones, so a single hitch never causes visible flip-flopping.
   */
  #adapt(fps) {
    const at = LADDER.indexOf(this.quality.level);
    if (fps < 45) { this.#slowFrames++; this.#fastFrames = 0; } else
    if (fps > 58) { this.#fastFrames++; this.#slowFrames = 0; } else
    { this.#slowFrames = 0; this.#fastFrames = 0; }

    if (this.#slowFrames >= 90 && at > 0) {
      this.#slowFrames = 0;
      this.setQuality(LADDER[at - 1]);
    } else if (this.#fastFrames >= 300 && at < LADDER.indexOf(this.#requested)) {
      this.#fastFrames = 0;
      this.setQuality(LADDER[at + 1]);
    }
  }

  // ---- camera / quality ----------------------------------------------------------------------

  /** First-person and chase views are different camera objects; swap which one renders. */
  setCamera(camera) {
    this.camera = camera;
    camera.aspect = this.#aspect();
    camera.updateProjectionMatrix();
    if (this.composer) {
      for (const pass of this.composer.passes) if (pass.camera) pass.camera = camera;
    }
  }

  setQuality(level) {
    if (!QUALITY[level]) return;
    if (LADDER.indexOf(level) > LADDER.indexOf(this.#requested)) this.#requested = level;
    this.quality = {level, ...QUALITY[level]};
    this.sunLight.shadow.mapSize.set(this.quality.shadowMapSize, this.quality.shadowMapSize);
    // PCF samples at a radius measured in texels, so a fixed radius gets blurrier as the map shrinks.
    // Scale it against the 2048 reference and the penumbra stays visually the same width at every
    // tier — quality changes then read as "slightly softer", not as a different art direction.
    this.sunLight.shadow.radius = Math.max(1, 2.5 * (this.quality.shadowMapSize / 2048));
    // The shadow map is allocated lazily from mapSize; drop the old one so the new size takes.
    this.sunLight.shadow.map?.dispose();
    this.sunLight.shadow.map = null;
    this.#buildPost();
    this.#resize();
  }

  #buildPost() {
    const wantBloom = this.opts.bloom && this.quality.bloom;
    const wantPost = wantBloom || this.opts.vignette;

    // Dispose before replacing: composers own float render targets, and leaking two of them per
    // quality change is how a long session ends in a context loss.
    if (this.composer) {
      for (const pass of this.composer.passes) pass.dispose?.();
      this.composer.dispose();
      this.composer = null;
    }
    this.#bloomPass = this.#vignettePass = null;
    if (!wantPost) return;

    const [w, h] = this.#size();
    this.composer = new EffectComposer(this.renderer);
    this.composer.addPass(new RenderPass(this.scene, this.camera));
    if (wantBloom) {
      this.#bloomPass = new UnrealBloomPass(
        new THREE.Vector2(w, h), this.opts.bloomStrength, 0.6, this.opts.bloomThreshold);
      this.composer.addPass(this.#bloomPass);
    }
    if (this.opts.vignette) {
      this.#vignettePass = new ShaderPass(VignetteShader);
      this.#vignettePass.uniforms.offset.value = 1.1;     // where the darkening starts
      this.#vignettePass.uniforms.darkness.value = 1.05;  // barely there; it should not be noticed
      this.composer.addPass(this.#vignettePass);
    }
    this.composer.addPass(new OutputPass());   // must be last: it does the sRGB + tone map
  }

  /**
   * Fit the sun's shadow frustum to the world the game actually shows. A corridor shooter wants
   * 60 m of crisp shadow; a city needs 300 m and accepts the softness.
   */
  setShadowExtent(radius) {
    this.#shadowExtent = radius;
    const s = this.sunLight.shadow;
    s.camera.left = -radius; s.camera.right = radius;
    s.camera.top = radius;   s.camera.bottom = -radius;
    s.camera.near = 0.5;
    s.camera.far = radius * 6;
    // Bias has to scale with the frustum: a value that hides acne at 60 m lets shadows detach from
    // their casters at 300 m.
    s.bias = -0.00012 * (radius / 80);
    s.normalBias = 0.02 + radius * 0.0006;
    s.camera.updateProjectionMatrix();
  }
  get shadowExtent() { return this.#shadowExtent; }

  /** Keep the shadow box centred on the player, or a big world shadows only its origin. */
  followShadow(position) {
    _v.copy(this.sunLight.position).sub(this.sunLight.target.position);
    this.sunLight.target.position.copy(position);
    this.sunLight.position.copy(position).add(_v);
    this.sunLight.target.updateMatrixWorld();
  }

  #resize() {
    const [w, h] = this.#size();
    const dpr = Math.min(window.devicePixelRatio || 1,
                         Math.min(this.opts.pixelRatioCap, this.quality.pixelRatio));
    this.renderer.setPixelRatio(dpr);
    this.renderer.setSize(w, h, false);
    this.composer?.setPixelRatio(dpr);
    this.composer?.setSize(w, h);
    this.#bloomPass?.setSize(w, h);
    this.camera.aspect = w / Math.max(1, h);
    this.camera.updateProjectionMatrix();
    for (const fn of this.#resizes) fn(w, h);
  }

  // ---- shake ---------------------------------------------------------------------------------

  /** Additive trauma. Camera rigs read `engine.shake` and offset themselves by it. */
  addShake(amount, decay = 0.5) {
    this.#trauma = Math.min(1, this.#trauma + amount);
    this.#traumaDecay = 1 / Math.max(0.05, decay);
  }
  get shake() { return this.#trauma; }

  dispose() {
    this.stop();
    window.removeEventListener('resize', this.#onResize);
    if (this.composer) {
      for (const pass of this.composer.passes) pass.dispose?.();
      this.composer.dispose();
      this.composer = null;
    }
    this.scene.traverse((o) => {
      o.geometry?.dispose?.();
      const m = o.material;
      if (Array.isArray(m)) m.forEach((x) => x.dispose?.());
      else m?.dispose?.();
    });
    this.renderer.dispose();
    this.renderer.domElement.remove();
    this.#updates.length = this.#fixed.length = this.#late.length = this.#resizes.length = 0;
  }
}

/**
 * Delta-time source with THREE.Clock's contract: `getDelta()` returns seconds since the last call,
 * and returns 0 while stopped so a paused tab cannot hand the loop a twenty-second step.
 */
class Timer {
  #last = 0; #running = false;
  start() { this.#running = true; this.#last = performance.now(); }
  stop() { this.#running = false; }
  getDelta() {
    if (!this.#running) return 0;
    const now = performance.now();
    const dt = (now - this.#last) / 1000;
    this.#last = now;
    return dt > 0 ? dt : 0;
  }
}

/** fps without an Engine — the launcher page uses this to show a live number per game card. */
export class FpsMeter {
  #last = 0; #fps = 0; #acc = 0; #n = 0;
  tick(now = performance.now()) {
    if (this.#last) {
      const dt = (now - this.#last) / 1000;
      if (dt > 0) { this.#acc += 1 / dt; this.#n++; }
      if (this.#n >= 15) { this.#fps = Math.round(this.#acc / this.#n); this.#acc = 0; this.#n = 0; }
    }
    this.#last = now;
    return this.#fps;
  }
  get fps() { return this.#fps; }
}
