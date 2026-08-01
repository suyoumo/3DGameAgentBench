/* ═══════════════════════════════════════════════════════════════════════════
   LOOK — renderer, sky, light rig, image-based lighting, time-of-day, and the
   post chain. The engine owns renderer.render(); we hook it so the composer
   drives every frame without touching arena-engine.js.

   Chain:  RenderPass → GTAO → Bloom → OutputPass → SMAA → Grade(screen)
   Bloom runs in linear HDR (before tone mapping) so only genuinely bright
   things bloom; grain/vignette/aberration run after, in display space.
   ═══════════════════════════════════════════════════════════════════════════ */

const GradeShader = {
  uniforms: {
    tDiffuse:   { value: null },
    uTime:      { value: 0 },
    uVignette:  { value: 0.42 },
    uGrain:     { value: 0.030 },
    uChroma:    { value: 0.18 },
    uSat:       { value: 1.06 },
    uContrast:  { value: 1.045 },
    uWarm:      { value: 0.55 },
    uFlash:     { value: 0 },
    uBlight:    { value: 0 },
    uLift:      { value: new THREE.Vector3(0.004, 0.005, 0.012) },
    uGain:      { value: new THREE.Vector3(1.0, 0.995, 0.985) },
    uRipple:    { value: new THREE.Vector4(0.5, 0.5, 0, 0) },
  },
  vertexShader: /* glsl */`
    varying vec2 vUv;
    void main() {
      vUv = uv;
      gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
    }`,
  fragmentShader: /* glsl */`
    uniform sampler2D tDiffuse;
    uniform float uTime, uVignette, uGrain, uChroma, uSat, uContrast, uWarm, uFlash, uBlight;
    uniform vec3 uLift, uGain;
    uniform vec4 uRipple;
    varying vec2 vUv;

    float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123); }

    void main() {
      vec2 uv = vUv;

      // expanding shockwave: pushes pixels outward in a thin gaussian band
      if (uRipple.w > 0.0001) {
        vec2 d = uv - uRipple.xy;
        float r = length(d);
        float band = exp(-pow((r - uRipple.z) / 0.075, 2.0) * 3.0);
        uv += normalize(d + 1e-5) * band * uRipple.w * 0.028;
      }

      vec2 c = uv - 0.5;
      float r2 = dot(c, c);

      // lateral chromatic aberration, zero at centre, only really visible at corners
      float ca = uChroma * (0.10 + r2 * 3.2) * 0.010;
      vec3 col;
      col.r = texture2D(tDiffuse, uv + c * ca).r;
      col.g = texture2D(tDiffuse, uv).g;
      col.b = texture2D(tDiffuse, uv - c * ca).b;

      col = col * uGain + uLift;

      float l = dot(col, vec3(0.2126, 0.7152, 0.0722));
      col = mix(vec3(l), col, uSat);
      col = (col - 0.5) * uContrast + 0.5;

      // split tone: warm highlights, cool shadows — the classic golden-hour read
      col += vec3(0.050, 0.014, -0.038) * uWarm * smoothstep(0.34, 1.0, l);
      col += vec3(-0.026, 0.0, 0.048) * uWarm * (1.0 - smoothstep(0.0, 0.46, l));

      // Blight: radial rot creeping in from the edges while the player is hurt.
      // r2 only reaches 0.5 in the corners, so a ramp starting at 0.04 is not a rim
      // at all — it was two thirds of the frame, and under sustained attack the
      // whole shot went salmon and lost its contrast exactly when the player most
      // needed to read it. Start the ramp out past the action and keep the channel
      // crush gentle; the vignette and the DOM pulse carry the rest of the message.
      col = mix(col, vec3(col.r * 1.16, col.g * 0.58, col.b * 0.66),
                uBlight * smoothstep(0.17, 0.50, r2));

      col *= 1.0 - uVignette * smoothstep(0.16, 0.80, r2);

      float g = hash(vUv * 1024.0 + fract(uTime * 1.7) * 137.0) - 0.5;
      col += g * uGrain * (1.18 - l * 0.8);

      col = mix(col, vec3(1.0), uFlash);
      gl_FragColor = vec4(max(col, 0.0), 1.0);
    }`,
};

const LOOK = {
  sunDir: V3(0, 1, 0),
  _shadowDir: V3(0, 1, 0),
  sunColor: new THREE.Color(),
  _fromPhase: null,
  _toPhase: 0,
  _t: 1,          // transition progress
  _dur: 1,
  _pmremDue: 0,
  _fpsAcc: 0, _fpsFrames: 0, _badTime: 0,
  _ripT: -1, _ripPos: new THREE.Vector2(0.5, 0.5),
  _flash: 0, _blight: 0,

  init(game) {
    this.game = game;
    const R = this.renderer = game.renderer;
    const scene = this.scene = game.scene;
    const cam = this.camera = game.camera;

    // ── strip the engine's placeholder look ──────────────────────────────────
    for (const child of [...scene.children]) if (child.isLight) scene.remove(child);
    scene.background = null;
    scene.fog = null;

    R.toneMapping = THREE.AgXToneMapping;
    R.toneMappingExposure = 1.0;
    R.outputColorSpace = THREE.SRGBColorSpace;
    R.shadowMap.enabled = true;
    R.shadowMap.type = THREE.VSMShadowMap;      // set once: changing it later recompiles everything
    R.setPixelRatio(Math.min(devicePixelRatio, CFG.quality[G.quality].pixelRatio));
    cam.fov = CFG.cam.fov;
    cam.near = 0.15;
    cam.far = 2600;
    cam.updateProjectionMatrix();

    // ── sky: r185's Sky has volumetric clouds built into the shader ─────────
    const sky = this.sky = new Sky();
    sky.scale.setScalar(45000);
    sky.frustumCulled = false;
    scene.add(sky);
    const u = this.su = sky.material.uniforms;
    u.cloudScale.value = 0.00034;
    u.cloudSpeed.value = 0.00042;
    u.cloudElevation.value = 0.40;
    u.showSunDisc.value = true;

    // ── light rig: key sun + sky bounce + cool rim ───────────────────────────
    const sun = this.sun = new THREE.DirectionalLight(0xffe6c4, 4);
    sun.castShadow = true;
    const q = CFG.quality[G.quality];
    sun.shadow.mapSize.set(q.shadowMap, q.shadowMap);
    const S = 46;
    sun.shadow.camera.left = sun.shadow.camera.bottom = -S;
    sun.shadow.camera.right = sun.shadow.camera.top = S;
    sun.shadow.camera.near = 1;
    sun.shadow.camera.far = 260;
    sun.shadow.radius = 5.2;
    sun.shadow.blurSamples = 12;
    sun.shadow.bias = -0.0004;
    sun.shadow.normalBias = 0.028;
    /* A golden-hour sun at 3.2 against ambient fill under 0.5 puts shadowed ground
     * past 1:10 — through AgX the colonnade's long shadows landed as flat black
     * slabs across half the plaza. Long shadows are the drama we want; black holes
     * are not. shadow.intensity lets 12% of the sun through everywhere, which reads
     * as bounce light without inventing a fourth fill source. */
    sun.shadow.intensity = 0.88;
    this.sunTarget = new THREE.Object3D();
    scene.add(this.sunTarget);
    sun.target = this.sunTarget;
    scene.add(sun);

    this.hemi = new THREE.HemisphereLight(0x9fc4e0, 0x1a1410, 0.26);
    scene.add(this.hemi);

    // rim light from behind-opposite the sun: separates silhouettes from the sky
    this.rim = new THREE.DirectionalLight(0x74a8ff, 0.45);
    this.rim.target = this.sunTarget;
    scene.add(this.rim);

    this.ambient = new THREE.AmbientLight(0x3d4f63, 0.5);
    scene.add(this.ambient);

    scene.fog = new THREE.FogExp2(0xb9c6cf, 0.0032);

    // ── image-based lighting straight off the sky, no HDRI file needed ───────
    this.pmrem = new THREE.PMREMGenerator(R);
    this.pmrem.compileEquirectangularShader();
    this._envRT = null;

    // ── post chain ───────────────────────────────────────────────────────────
    const W = innerWidth, H = innerHeight;
    const composer = this.composer = new EffectComposer(R);
    composer.setSize(W, H);
    composer.setPixelRatio(R.getPixelRatio());
    composer.addPass(new RenderPass(scene, cam));

    this.gtao = new GTAOPass(scene, cam, W, H);
    this.gtao.output = GTAOPass.OUTPUT.Default;
    /* GTAO multiplies the COMPOSITE — emissives included. At 0.85 a crowded corner
     * (obelisk base + bodies) drives AO toward zero and multiplies the wisp fox's
     * glow into a black cutout; no material value can win against that. 0.6 keeps
     * the contact grounding but floors the darkening at ~0.4× so emissive things
     * stay emissive. */
    this.gtao.blendIntensity = 0.6;
    this.gtao.updateGtaoMaterial({
      radius: 0.42, distanceExponent: 1.25, thickness: 0.9,
      scale: 1.05, samples: 16, screenSpaceRadius: false,
    });
    this.gtao.enabled = q.ao;
    composer.addPass(this.gtao);

    // Threshold is in *linear* HDR, not display units, because bloom runs before
    // OutputPass. The Sky shader alone puts the daylight dome well above 1.0, so a
    // threshold near 1 makes the whole sky qualify and the bloom becomes a milky
    // full-frame veil that flattens every contrast in the scene. 4.0 sits above the
    // sky and below the emissives we actually want to glow — runes, braziers, aether.
    this.bloom = new UnrealBloomPass(new THREE.Vector2(W, H), 0.42, 0.66, 4.0);
    composer.addPass(this.bloom);

    composer.addPass(new OutputPass());          // tone map + sRGB happens here
    this.smaa = new SMAAPass();
    composer.addPass(this.smaa);
    this.grade = new ShaderPass(GradeShader);
    composer.addPass(this.grade);
    this.gu = this.grade.uniforms;

    // ── drive the composer from the engine's render call ─────────────────────
    // renderer.info resets itself on every render(); with a composer the last
    // inner render is the fullscreen grade quad, so the stats would always read
    // "1 draw call". Reset manually at the top of the real frame instead.
    R.info.autoReset = false;
    let reentrant = false;
    const rawRender = R.render.bind(R);
    R.render = (s, c) => {
      if (reentrant) { rawRender(s, c); return; }   // shadow / cube / pmrem passes
      reentrant = true;
      R.info.reset();
      try { composer.render(); } finally { reentrant = false; }
    };
    this._rawRender = rawRender;

    addEventListener('resize', () => this.resize());
    this.applyPhase(0, 0);
    window.__arena_look = this;   // inspection handle for tools/verify.py --eval
    return this;
  },

  resize() {
    const W = innerWidth, H = innerHeight;
    this.camera.aspect = W / H;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(W, H);
    this.composer.setSize(W, H);
    this.composer.setPixelRatio(this.renderer.getPixelRatio());
    this.gtao.setSize(W, H);
    this.bloom.setSize(W, H);
  },

  /* ── time of day ─────────────────────────────────────────────────────────── */
  applyPhase(index, dur = 5.0) {
    index = clamp(index, 0, PHASES.length - 1);
    if (dur <= 0) {
      this._fromPhase = null;
      this._toPhase = index;
      this._t = 1; this._dur = 1;
      this._writePhase(PHASES[index], PHASES[index], 1);
      this._regenEnv();
      return;
    }
    // freeze the current interpolated look as the new "from"
    this._fromPhase = this._snapshot();
    this._toPhase = index;
    this._t = 0; this._dur = dur;
    this._pmremDue = 0;
  },

  _snapshot() {
    const a = this._fromPhase || PHASES[this._toPhase];
    const b = PHASES[this._toPhase];
    const k = this._t;
    const out = {};
    for (const key of ['sunEl', 'sunAz', 'turbidity', 'rayleigh', 'mie', 'mieG',
                       'cloudCoverage', 'cloudDensity', 'exposure', 'sunIntensity',
                       'ambientI', 'fogDensity', 'envIntensity', 'bloom', 'grade']) {
      out[key] = lerp(a[key], b[key], k);
    }
    for (const key of ['sunColor', 'ambient', 'fogColor']) {
      out[key] = new THREE.Color(a[key]).lerp(new THREE.Color(b[key]), k).getHex();
    }
    return out;
  },

  _writePhase(a, b, k) {
    const V = (key) => lerp(a[key], b[key], k);
    const C = (key, out) => out.set(a[key]).lerp(_c1.set(b[key]), k);

    const el = THREE.MathUtils.degToRad(V('sunEl'));
    const az = THREE.MathUtils.degToRad(V('sunAz'));
    this.sunDir.set(Math.cos(el) * Math.sin(az), Math.sin(el), Math.cos(el) * Math.cos(az)).normalize();

    const u = this.su;
    u.sunPosition.value.copy(this.sunDir);
    u.turbidity.value = V('turbidity');
    u.rayleigh.value = V('rayleigh');
    u.mieCoefficient.value = V('mie');
    u.mieDirectionalG.value = V('mieG');
    u.cloudCoverage.value = V('cloudCoverage');
    u.cloudDensity.value = V('cloudDensity');

    this.renderer.toneMappingExposure = V('exposure');

    C('sunColor', this.sun.color);
    this.sunColor.copy(this.sun.color);
    this.sun.intensity = V('sunIntensity');
    // keep the sun above the horizon for shadow purposes even at night (moonlight)
    const sy = Math.max(this.sunDir.y, 0.22);
    this._shadowDir.set(this.sunDir.x, sy, this.sunDir.z).normalize();

    C('ambient', this.ambient.color);
    this.ambient.intensity = V('ambientI');
    this.hemi.intensity = lerp(0.38, 0.10, invLerp(0, -13, V('sunEl')));
    this.hemi.color.copy(this.ambient.color).lerp(_c1.set(0xbcd8f0), 0.5);

    this.rim.position.copy(this.sunDir).multiplyScalar(-70).setY(34);
    this.rim.intensity = lerp(0.28, 0.62, 1 - clamp01(V('sunEl') / 16));

    C('fogColor', this.scene.fog.color);
    this.scene.fog.density = V('fogDensity');
    this.scene.environmentIntensity = V('envIntensity');
    this.bloom.strength = V('bloom');

    // grade drifts cooler / grainier / more vignetted as night falls
    const g = V('grade');
    this.gu.uVignette.value = lerp(0.40, 0.60, g);
    this.gu.uGrain.value = lerp(0.026, 0.048, g);
    this.gu.uSat.value = lerp(1.07, 1.0, g);
    this.gu.uWarm.value = lerp(0.62, 0.20, g);
    this.gu.uLift.value.set(lerp(0.004, 0.002, g), lerp(0.005, 0.006, g), lerp(0.012, 0.026, g));
    G.phase = this._toPhase;
    G.phaseBlend = k;
  },

  _regenEnv() {
    const old = this._envRT;
    // the sky is a giant box; render just it into a small PMREM cube
    this._envRT = this.pmrem.fromScene(this.sky, 0.04);
    this.scene.environment = this._envRT.texture;
    if (old) old.dispose();
  },

  /* ── per-frame ───────────────────────────────────────────────────────────── */
  update(dt, focus) {
    const u = this.su;
    u.time.value = G.time;

    if (this._t < 1) {
      this._t = clamp01(this._t + dt / this._dur);
      const k = smoothstep(this._t);
      this._writePhase(this._fromPhase || PHASES[this._toPhase], PHASES[this._toPhase], k);
      this._pmremDue -= dt;
      if (this._pmremDue <= 0) { this._regenEnv(); this._pmremDue = 1.2; }
      if (this._t >= 1) { this._fromPhase = null; this._regenEnv(); }
    }

    // keep the shadow frustum tight around the player
    if (focus) {
      this.sunTarget.position.copy(focus);
      this.sun.position.copy(focus).addScaledVector(this._shadowDir, 90);
    }

    // grade uniforms
    const gu = this.gu;
    gu.uTime.value = G.time;
    this._flash = Math.max(0, this._flash - dt * 3.2);
    this._blight = Math.max(0, this._blight - dt * 1.9);
    gu.uFlash.value = this._flash * this._flash * 0.9;
    // G.playerHealth is published by PLAYER every frame. It used to be read here
    // before anything wrote it, so hpLow was permanently 0 and the low-health read
    // was dead code — the entire damage signal came from stacked per-hit pulses.
    const hpLow = 1 - clamp01(G.playerHealth / 34);
    gu.uBlight.value = clamp01(this._blight + hpLow * 0.30);
    gu.uChroma.value = 0.18 + this._blight * 0.34 + hpLow * 0.26;

    if (this._ripT >= 0) {
      this._ripT += dt;
      const k = this._ripT / 0.62;
      if (k >= 1) { this._ripT = -1; gu.uRipple.value.w = 0; }
      else gu.uRipple.value.set(this._ripPos.x, this._ripPos.y, k * 0.9, (1 - k) * (1 - k));
    }

    this._autoQuality(dt);
  },

  _autoQuality(dt) {
    this._fpsAcc += dt; this._fpsFrames++;
    if (this._fpsAcc < 1) return;
    const fps = this._fpsFrames / this._fpsAcc;
    this._fpsAcc = 0; this._fpsFrames = 0;
    if (fps < 42) {
      this._badTime += 1;
      if (this._badTime >= 3) {
        this._badTime = 0;
        if (G.quality === 'high') this.setQuality('medium');
        else if (G.quality === 'medium') this.setQuality('low');
      }
    } else this._badTime = Math.max(0, this._badTime - 1);
  },

  setQuality(name) {
    if (!CFG.quality[name] || G.quality === name) return;
    G.quality = name;
    const q = CFG.quality[name];
    this.sun.shadow.mapSize.set(q.shadowMap, q.shadowMap);
    if (this.sun.shadow.map) { this.sun.shadow.map.dispose(); this.sun.shadow.map = null; }
    this.gtao.enabled = q.ao;
    this.renderer.setPixelRatio(Math.min(devicePixelRatio, q.pixelRatio));
    this.composer.setPixelRatio(this.renderer.getPixelRatio());
    this.resize();
    bus.emit('quality', name);
  },

  /* ── screen-space feedback ───────────────────────────────────────────────── */
  flash(a = 1) { this._flash = Math.max(this._flash, a); },
  hurt(a = 1) { this._blight = Math.min(1.0, this._blight + a); },
  shake(a) { G.screenShake = Math.min(2.4, G.screenShake + a); },
  hitStop(s) { G.hitStop = Math.max(G.hitStop, s); },
  ripple(worldPos, strength = 1) {
    _v1.copy(worldPos).project(this.camera);
    this._ripPos.set(_v1.x * 0.5 + 0.5, _v1.y * 0.5 + 0.5);
    this._ripT = 0;
    this.gu.uRipple.value.w = strength;
  },
};

const _c1 = new THREE.Color();
const _v1 = V3();
