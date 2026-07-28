/**
 * Arena Engine v1.1 — Pre-built foundation for Three.js game evaluation.
 * Models write business logic on top of this; they must NOT rewrite these components.
 *
 * Requires a global `THREE` (r150+ compatible; the arena ships r185). Load it through the
 * boot shim, which sets up the global and then loads this file:
 *
 *   <script type="importmap">
 *   {"imports": {"three": "/assets/_shared/three/build/three.module.min.js",
 *                "three/addons/": "/assets/_shared/three/jsm/"}}
 *   </script>
 *   <script type="module">
 *     import { THREE, Arena } from '/assets/_shared/arena-boot.js';
 *     const game = new Arena.Game(); await game.init(); game.start();
 *   </script>
 *
 * Global namespace: window.Arena
 */
(function () {
  'use strict';

  if (typeof THREE === 'undefined') {
    throw new Error('arena-engine.js: global THREE is missing. Load /assets/_shared/arena-boot.js '
      + 'first (it imports three.js as an ES module and publishes window.THREE).');
  }

  /** GLTFLoader/DRACOLoader may arrive on THREE, on window, or not at all. */
  function resolveClass(name) {
    return (typeof THREE !== 'undefined' && THREE[name])
      || (typeof window !== 'undefined' && window[name])
      || null;
  }

  // ═══════════════════════════════════════════
  // EventBus — global pub/sub
  // ═══════════════════════════════════════════
  class EventBus {
    constructor() { this._listeners = {}; }
    on(event, fn) { (this._listeners[event] ||= []).push(fn); }
    off(event, fn) { this._listeners[event] = (this._listeners[event] || []).filter(f => f !== fn); }
    emit(event, data) { (this._listeners[event] || []).forEach(fn => fn(data)); }
  }

  // ═══════════════════════════════════════════
  // InputManager — keyboard state
  // ═══════════════════════════════════════════
  class InputManager {
    constructor() {
      this.keys = {};
      this.justPressed = {};
      this._prev = {};
      window.addEventListener('keydown', e => { this.keys[e.code] = true; e.preventDefault(); });
      window.addEventListener('keyup', e => { this.keys[e.code] = false; });
    }
    update() {
      for (const k in this.keys) this.justPressed[k] = this.keys[k] && !this._prev[k];
      this._prev = { ...this.keys };
    }
    isDown(code) { return !!this.keys[code]; }
    isJustPressed(code) { return !!this.justPressed[code]; }
    // Convenience
    get forward() { return this.isDown('KeyW') || this.isDown('ArrowUp'); }
    get backward() { return this.isDown('KeyS') || this.isDown('ArrowDown'); }
    get left() { return this.isDown('KeyA') || this.isDown('ArrowLeft'); }
    get right() { return this.isDown('KeyD') || this.isDown('ArrowRight'); }
    get sprint() { return this.isDown('ShiftLeft') || this.isDown('ShiftRight'); }
    get interact() { return this.isJustPressed('KeyE'); }
    get exit() { return this.isJustPressed('KeyF') || this.isJustPressed('KeyE'); }
    get handbrake() { return this.isDown('Space'); }
  }

  // ═══════════════════════════════════════════
  // AssetLoader — GLTFLoader wrapper with progress
  // ═══════════════════════════════════════════
  class AssetLoader {
    constructor() {
      const GLTF = resolveClass('GLTFLoader');
      if (!GLTF) {
        throw new Error('arena-engine.js: GLTFLoader not found. Load /assets/_shared/arena-boot.js, '
          + "or import it yourself from 'three/addons/loaders/GLTFLoader.js' and assign "
          + 'THREE.GLTFLoader before constructing Arena.Game.');
      }
      this._loader = new GLTF();
      // Auto-configure DRACOLoader if available, so Draco-compressed GLBs load
      // transparently. Models using Arena.AssetLoader need not configure it manually.
      const Draco = resolveClass('DRACOLoader');
      if (Draco) {
        try {
          const draco = new Draco();
          // Decoders vendored next to three itself, so decoder and GLTFLoader always match.
          draco.setDecoderPath(window.__arena_draco_path || '/assets/_shared/three/jsm/libs/draco/gltf/');
          this._loader.setDRACOLoader(draco);
        } catch (e) { /* DRACOLoader unavailable — plain GLBs still work */ }
      }
      this._cache = {};
    }
    /** Load a GLB, returns { scene, animations, mixer(root) } */
    async load(url) {
      if (this._cache[url]) return this._clone(this._cache[url]);
      return new Promise((resolve, reject) => {
        this._loader.load(url, gltf => {
          const entry = { scene: gltf.scene, animations: gltf.animations };
          this._cache[url] = entry;
          resolve(this._clone(entry));
        }, undefined, err => reject(new Error(`arena-engine: failed to load ${url} — ${err && err.message || err}`)));
      });
    }
    _clone(entry) {
      const scene = entry.scene.clone();
      // Deep clone materials
      scene.traverse(child => {
        if (child.isMesh) {
          child.material = child.material.clone();
          child.castShadow = true;
          child.receiveShadow = true;
        }
      });
      const mixer = new THREE.AnimationMixer(scene);
      const actions = {};
      entry.animations.forEach(clip => {
        actions[clip.name] = mixer.clipAction(clip);
      });
      return { scene, mixer, actions, animations: entry.animations };
    }
    /** Load multiple assets in parallel, returns map */
    async loadAll(assetMap) {
      const entries = Object.entries(assetMap);
      const results = await Promise.all(entries.map(([k, url]) => this.load(url).then(r => [k, r])));
      return Object.fromEntries(results);
    }
  }

  // ═══════════════════════════════════════════
  // Entity — base class for all game objects
  // ═══════════════════════════════════════════
  class Entity {
    constructor(object3D) {
      this.object = object3D || new THREE.Group();
      this.velocity = new THREE.Vector3();
      this.alive = true;
      this.tags = new Set();
    }
    get position() { return this.object.position; }
    set position(v) { this.object.position.copy(v); }
    get rotation() { return this.object.rotation; }
    get visible() { return this.object.visible; }
    set visible(v) { this.object.visible = v; }
    addTo(scene) { scene.add(this.object); }
    removeFrom(scene) { scene.remove(this.object); }
    update(dt) {} // Override in subclass
    getAABB() {
      const box = new THREE.Box3().setFromObject(this.object);
      return box;
    }
    distanceTo(other) {
      return this.position.distanceTo(other instanceof Entity ? other.position : other);
    }
  }

  // ═══════════════════════════════════════════
  // CharacterEntity — animated character
  // ═══════════════════════════════════════════
  class CharacterEntity extends Entity {
    constructor(loaded) {
      super(loaded.scene);
      this.mixer = loaded.mixer;
      this.actions = loaded.actions;
      this._currentAction = null;
      this.speed = 0;
      this.moveSpeed = 4;
      this.runSpeed = 8;
    }
    playAnimation(name, loop = true) {
      const action = this.actions[name];
      if (!action || action === this._currentAction) return;
      if (this._currentAction) {
        this._currentAction.fadeOut(0.2);
      }
      action.reset().fadeIn(0.2).play();
      action.setLoop(loop ? THREE.LoopRepeat : THREE.LoopOnce);
      this._currentAction = action;
    }
    update(dt) {
      if (this.mixer) this.mixer.update(dt);
    }
    /** Move character in facing direction */
    moveForward(dt, speed) {
      const dir = new THREE.Vector3(0, 0, -1).applyQuaternion(this.object.quaternion);
      this.object.position.addScaledVector(dir, speed * dt);
    }
    /** Rotate to face a direction (Y axis) */
    faceDirection(dir) {
      if (dir.lengthSq() < 0.001) return;
      const angle = Math.atan2(dir.x, dir.z);
      this.object.rotation.y = angle;
    }
  }

  // ═══════════════════════════════════════════
  // VehicleEntity — drivable vehicle with physics
  // ═══════════════════════════════════════════
  class VehicleEntity extends Entity {
    constructor(loaded, options = {}) {
      super(loaded.scene);
      this.mixer = loaded.mixer;
      this.actions = loaded.actions;
      this.speed = 0;
      this.maxSpeed = options.maxSpeed || 33; // ~120 km/h
      this.acceleration = options.acceleration || 15;
      this.brakeForce = options.brakeForce || 25;
      this.drag = options.drag || 3;
      this.turnSpeed = options.turnSpeed || 2.5;
      this.steerAngle = 0;
      this.wheelMeshes = [];
      this._findWheels();
    }
    _findWheels() {
      this.object.traverse(child => {
        if (child.isMesh && child.name.toLowerCase().includes('wheel')) {
          this.wheelMeshes.push(child);
        }
      });
    }
    /** Apply driving input: throttle [-1,1], steer [-1,1], handbrake bool */
    drive(dt, throttle, steer, handbrake) {
      // Acceleration / braking
      if (throttle > 0) this.speed += this.acceleration * throttle * dt;
      else if (throttle < 0) this.speed += this.brakeForce * throttle * dt;
      else this.speed -= Math.sign(this.speed) * this.drag * dt;

      if (handbrake) this.speed *= (1 - 3 * dt);
      this.speed = THREE.MathUtils.clamp(this.speed, -this.maxSpeed * 0.3, this.maxSpeed);
      if (Math.abs(this.speed) < 0.1 && throttle === 0) this.speed = 0;

      // Steering (speed-dependent)
      const speedFactor = 1 - Math.abs(this.speed) / this.maxSpeed * 0.6;
      this.steerAngle = steer * this.turnSpeed * speedFactor;
      if (Math.abs(this.speed) > 0.5) {
        this.object.rotation.y += this.steerAngle * dt * Math.sign(this.speed);
      }

      // Move forward
      const dir = new THREE.Vector3(0, 0, -1).applyQuaternion(this.object.quaternion);
      this.object.position.addScaledVector(dir, this.speed * dt);

      // Wheel rotation
      const wheelRot = this.speed * dt * 3;
      this.wheelMeshes.forEach(w => { w.rotation.x += wheelRot; });

      // Play vehicle animation if available
      if (this.mixer) this.mixer.update(dt);
    }
    get speedKmh() { return Math.abs(this.speed) * 3.6; }
  }

  // ═══════════════════════════════════════════
  // CameraController — third-person follow camera
  // ═══════════════════════════════════════════
  class CameraController {
    constructor(camera) {
      this.camera = camera;
      this.offset = new THREE.Vector3(0, 3, 7);
      this.lookOffset = new THREE.Vector3(0, 1, 0);
      this.lerpSpeed = 5;
      this.target = null;
    }
    follow(entity) { this.target = entity; }
    setOffset(x, y, z) { this.offset.set(x, y, z); }
    update(dt) {
      if (!this.target) return;
      const targetPos = this.target.position || this.target.object.position;
      const quat = this.target.object ? this.target.object.quaternion : new THREE.Quaternion();
      const desiredPos = this.offset.clone().applyQuaternion(quat).add(targetPos);
      const lookAt = targetPos.clone().add(this.lookOffset);
      this.camera.position.lerp(desiredPos, 1 - Math.exp(-this.lerpSpeed * dt));
      this.camera.lookAt(lookAt);
    }
  }

  // ═══════════════════════════════════════════
  // CollisionUtils — simple AABB collision
  // ═══════════════════════════════════════════
  const CollisionUtils = {
    /** Check AABB overlap between two entities */
    checkAABB(a, b) {
      const boxA = a.getAABB();
      const boxB = b.getAABB();
      return boxA.intersectsBox(boxB);
    },
    /** Check distance-based collision */
    checkDistance(a, b, radius) {
      return a.distanceTo(b) < radius;
    },
    /** Resolve: push entity out of a list of static AABBs */
    resolveCollisions(entity, obstacles) {
      const box = entity.getAABB();
      for (const obs of obstacles) {
        const obsBox = obs.getAABB ? obs.getAABB() : new THREE.Box3().setFromObject(obs);
        if (box.intersectsBox(obsBox)) {
          // Push out along smallest axis
          const center = new THREE.Vector3();
          box.getCenter(center);
          const obsCenter = new THREE.Vector3();
          obsBox.getCenter(obsCenter);
          const diff = center.sub(obsCenter);
          const overlap = new THREE.Vector3();
          box.intersectsBox(obsBox); // recalc
          const sizeA = new THREE.Vector3(); box.getSize(sizeA);
          const sizeB = new THREE.Vector3(); obsBox.getSize(sizeB);
          const ox = (sizeA.x + sizeB.x) / 2 - Math.abs(diff.x);
          const oz = (sizeA.z + sizeB.z) / 2 - Math.abs(diff.z);
          if (ox < oz) entity.position.x += Math.sign(diff.x) * ox;
          else entity.position.z += Math.sign(diff.z) * oz;
          box.setFromObject(entity.object);
        }
      }
    }
  };

  // ═══════════════════════════════════════════
  // HUD — overlay UI
  // ═══════════════════════════════════════════
  class HUD {
    constructor() {
      this.el = document.createElement('div');
      this.el.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;pointer-events:none;z-index:100;font-family:monospace;color:#fff;';
      document.body.appendChild(this.el);
      this._elements = {};
    }
    /** Add a text element at position */
    addText(id, { top, left, right, bottom, fontSize = '16px', color = '#fff' } = {}) {
      const el = document.createElement('div');
      el.style.cssText = `position:absolute;top:${top||'auto'};left:${left||'auto'};right:${right||'auto'};bottom:${bottom||'auto'};font-size:${fontSize};color:${color};text-shadow:1px 1px 2px #000;padding:4px 8px;`;
      this.el.appendChild(el);
      this._elements[id] = el;
      return el;
    }
    setText(id, text) { if (this._elements[id]) this._elements[id].textContent = text; }
    setVisible(id, v) { if (this._elements[id]) this._elements[id].style.display = v ? '' : 'none'; }
    /** Show a centered prompt that fades after duration */
    showPrompt(text, duration = 2000) {
      let el = this._elements['_prompt'];
      if (!el) el = this.addText('_prompt', { top: '40%', left: '50%', fontSize: '20px', color: '#ff0' });
      el.style.transform = 'translateX(-50%)';
      el.textContent = text;
      el.style.opacity = '1';
      clearTimeout(this._promptTimer);
      this._promptTimer = setTimeout(() => { el.style.opacity = '0'; }, duration);
    }
  }

  // ═══════════════════════════════════════════
  // Minimap — top-down canvas minimap
  // ═══════════════════════════════════════════
  class Minimap {
    constructor(size = 180) {
      this.size = size;
      this.canvas = document.createElement('canvas');
      this.canvas.width = size;
      this.canvas.height = size;
      this.canvas.style.cssText = `position:fixed;bottom:10px;right:10px;width:${size}px;height:${size}px;border:2px solid #555;border-radius:4px;z-index:100;background:#1a1a1a;`;
      document.body.appendChild(this.canvas);
      this.ctx = this.canvas.getContext('2d');
      this.scale = 2; // world units per pixel
      this.entities = []; // {entity, color, size}
    }
    addEntity(entity, color, size = 3) { this.entities.push({ entity, color, size }); }
    update(centerPos) {
      const ctx = this.ctx;
      const s = this.size;
      ctx.fillStyle = '#1a1a2a';
      ctx.fillRect(0, 0, s, s);
      const cx = centerPos.x, cz = centerPos.z;
      for (const e of this.entities) {
        const pos = e.entity.position || e.entity.object.position;
        const dx = (pos.x - cx) / this.scale + s / 2;
        const dy = (pos.z - cz) / this.scale + s / 2;
        if (dx < 0 || dx > s || dy < 0 || dy > s) continue;
        ctx.fillStyle = e.color;
        ctx.fillRect(dx - e.size / 2, dy - e.size / 2, e.size, e.size);
      }
      // Player marker (center, white)
      ctx.fillStyle = '#fff';
      ctx.fillRect(s / 2 - 2, s / 2 - 2, 4, 4);
    }
  }

  // ═══════════════════════════════════════════
  // WorldBuilder — procedural city generation
  // ═══════════════════════════════════════════
  class WorldBuilder {
    constructor(scene) { this.scene = scene; this.buildings = []; }
    /** Generate a grid city: gridSize x gridSize blocks */
    generateCity(gridSize = 6, blockSize = 30, roadWidth = 12) {
      const totalSize = gridSize * (blockSize + roadWidth);
      const offset = -totalSize / 2;

      // Ground
      const ground = new THREE.Mesh(
        new THREE.PlaneGeometry(totalSize * 1.5, totalSize * 1.5),
        new THREE.MeshStandardMaterial({ color: 0x333333 })
      );
      ground.rotation.x = -Math.PI / 2;
      ground.receiveShadow = true;
      this.scene.add(ground);

      // Roads (horizontal + vertical)
      const roadMat = new THREE.MeshStandardMaterial({ color: 0x444444 });
      for (let i = 0; i <= gridSize; i++) {
        const pos = offset + i * (blockSize + roadWidth) + blockSize + roadWidth / 2;
        // Horizontal road
        const hRoad = new THREE.Mesh(new THREE.PlaneGeometry(totalSize, roadWidth), roadMat);
        hRoad.rotation.x = -Math.PI / 2;
        hRoad.position.set(0, 0.01, pos);
        hRoad.receiveShadow = true;
        this.scene.add(hRoad);
        // Vertical road
        const vRoad = new THREE.Mesh(new THREE.PlaneGeometry(roadWidth, totalSize), roadMat);
        vRoad.rotation.x = -Math.PI / 2;
        vRoad.position.set(pos, 0.01, 0);
        vRoad.receiveShadow = true;
        this.scene.add(vRoad);
      }

      // Buildings per block
      const buildingColors = [0x6688aa, 0x888888, 0xaa6644, 0xcccccc, 0x556677, 0x997755];
      for (let gx = 0; gx < gridSize; gx++) {
        for (let gz = 0; gz < gridSize; gz++) {
          const bx = offset + gx * (blockSize + roadWidth) + blockSize / 2;
          const bz = offset + gz * (blockSize + roadWidth) + blockSize / 2;
          const numBuildings = 2 + Math.floor(Math.random() * 3);
          for (let b = 0; b < numBuildings; b++) {
            const w = 5 + Math.random() * 10;
            const h = 10 + Math.random() * 50;
            const d = 5 + Math.random() * 10;
            const color = buildingColors[Math.floor(Math.random() * buildingColors.length)];
            const mesh = new THREE.Mesh(
              new THREE.BoxGeometry(w, h, d),
              new THREE.MeshStandardMaterial({ color })
            );
            mesh.position.set(
              bx + (Math.random() - 0.5) * (blockSize - w),
              h / 2,
              bz + (Math.random() - 0.5) * (blockSize - d)
            );
            mesh.castShadow = true;
            mesh.receiveShadow = true;
            this.scene.add(mesh);
            this.buildings.push(mesh);
          }
        }
      }

      // Street lights
      const lightMat = new THREE.MeshStandardMaterial({ color: 0x888888 });
      const bulbMat = new THREE.MeshStandardMaterial({ color: 0xffffaa, emissive: 0xffffaa, emissiveIntensity: 0.5 });
      for (let i = 0; i <= gridSize; i++) {
        for (let j = 0; j < totalSize; j += 20) {
          const pos = offset + i * (blockSize + roadWidth) + blockSize + roadWidth / 2;
          const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.1, 0.1, 5), lightMat);
          pole.position.set(pos + roadWidth / 2 - 0.5, 2.5, offset + j);
          this.scene.add(pole);
          const bulb = new THREE.Mesh(new THREE.SphereGeometry(0.3), bulbMat);
          bulb.position.set(pos + roadWidth / 2 - 0.5, 5, offset + j);
          this.scene.add(bulb);
        }
      }

      return { totalSize, offset, blockSize, roadWidth };
    }
    /** Create a checkpoint marker (glowing cylinder) */
    createMarker(x, z, color = 0x00ff00, radius = 2) {
      const geo = new THREE.CylinderGeometry(radius, radius, 4, 16);
      const mat = new THREE.MeshStandardMaterial({ color, emissive: color, emissiveIntensity: 0.6, transparent: true, opacity: 0.7 });
      const mesh = new THREE.Mesh(geo, mat);
      mesh.position.set(x, 2, z);
      this.scene.add(mesh);
      return mesh;
    }
    /** Create a simple tree */
    createTree(x, z) {
      const group = new THREE.Group();
      const trunk = new THREE.Mesh(new THREE.CylinderGeometry(0.2, 0.3, 2), new THREE.MeshStandardMaterial({ color: 0x8B4513 }));
      trunk.position.y = 1;
      group.add(trunk);
      const canopy = new THREE.Mesh(new THREE.SphereGeometry(1.5, 8, 6), new THREE.MeshStandardMaterial({ color: 0x228B22 }));
      canopy.position.y = 3;
      group.add(canopy);
      group.position.set(x, 0, z);
      this.scene.add(group);
      return group;
    }
  }

  // ═══════════════════════════════════════════
  // LoadingScreen — progress overlay
  // ═══════════════════════════════════════════
  class LoadingScreen {
    constructor() {
      this.el = document.createElement('div');
      this.el.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;background:#111;display:flex;flex-direction:column;align-items:center;justify-content:center;z-index:9999;color:#fff;font-family:monospace;';
      this.el.innerHTML = '<div style="font-size:24px;margin-bottom:20px">Loading...</div><div style="width:300px;height:6px;background:#333;border-radius:3px"><div id="_arena_progress" style="width:0%;height:100%;background:#4a9eff;border-radius:3px;transition:width 0.3s"></div></div><div id="_arena_status" style="margin-top:10px;font-size:12px;color:#888"></div>';
      document.body.appendChild(this.el);
    }
    setProgress(pct, text) {
      const bar = document.getElementById('_arena_progress');
      const status = document.getElementById('_arena_status');
      if (bar) bar.style.width = pct + '%';
      if (status) status.textContent = text || '';
    }
    hide() { this.el.style.display = 'none'; }
  }

  // ═══════════════════════════════════════════
  // Game — main game class that ties everything together
  // ═══════════════════════════════════════════
  class Game {
    constructor() {
      this.scene = new THREE.Scene();
      this.clock = new THREE.Clock();
      this.input = new InputManager();
      this.assets = new AssetLoader();
      this.events = new EventBus();
      this.hud = new HUD();
      this.entities = [];
      this._running = false;
    }
    async init(options = {}) {
      // Renderer
      this.renderer = new THREE.WebGLRenderer({ antialias: true });
      this.renderer.setSize(window.innerWidth, window.innerHeight);
      this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
      this.renderer.shadowMap.enabled = true;
      this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
      document.body.appendChild(this.renderer.domElement);
      this.renderer.domElement.style.cssText = 'position:fixed;top:0;left:0;width:100vw;height:100vh;';

      // Camera
      this.camera = new THREE.PerspectiveCamera(60, window.innerWidth / window.innerHeight, 0.1, 1000);
      this.cameraController = new CameraController(this.camera);

      // Lighting
      const ambient = new THREE.AmbientLight(0x404050, 0.6);
      this.scene.add(ambient);
      const sun = new THREE.DirectionalLight(0xffeedd, 1.0);
      sun.position.set(50, 80, 30);
      sun.castShadow = true;
      sun.shadow.mapSize.set(1024, 1024);
      sun.shadow.camera.left = -100;
      sun.shadow.camera.right = 100;
      sun.shadow.camera.top = 100;
      sun.shadow.camera.bottom = -100;
      this.scene.add(sun);

      // Sky gradient
      this.scene.background = new THREE.Color(0x87CEEB);
      this.scene.fog = new THREE.Fog(0x87CEEB, 100, 400);

      // World builder
      this.world = new WorldBuilder(this.scene);

      // Minimap
      this.minimap = new Minimap();

      // Resize
      window.addEventListener('resize', () => {
        this.camera.aspect = window.innerWidth / window.innerHeight;
        this.camera.updateProjectionMatrix();
        this.renderer.setSize(window.innerWidth, window.innerHeight);
      });

      // Expose for automated testing
      window.__arena_scene = this.scene;
      window.__arena_camera = this.camera;
      window.__arena_renderer = this.renderer;
      window.__arena_state = {};
    }
    addEntity(entity) {
      entity.addTo(this.scene);
      this.entities.push(entity);
    }
    removeEntity(entity) {
      entity.removeFrom(this.scene);
      entity.alive = false;
      this.entities = this.entities.filter(e => e !== entity);
    }
    start() {
      this._running = true;
      this.clock.start();
      this._loop();
    }
    stop() { this._running = false; }
    _loop() {
      if (!this._running) return;
      requestAnimationFrame(() => this._loop());
      const dt = Math.min(this.clock.getDelta(), 0.05); // Cap dt
      this.input.update();
      this.entities.forEach(e => { if (e.alive) e.update(dt); });
      this.cameraController.update(dt);
      this.renderer.render(this.scene, this.camera);
    }
  }

  // ═══════════════════════════════════════════
  // Export to global namespace
  // ═══════════════════════════════════════════
  window.Arena = {
    Game,
    Entity,
    CharacterEntity,
    VehicleEntity,
    CameraController,
    InputManager,
    AssetLoader,
    EventBus,
    HUD,
    Minimap,
    WorldBuilder,
    CollisionUtils,
    LoadingScreen,
  };
})();
