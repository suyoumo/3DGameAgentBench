function installInput() {
  const latch = (code) => G.inputLatched.set(code, performance.now() + 160);
  window.addEventListener('keydown', (event) => {
    G.keyHeld[event.code] = true;
    if (!event.repeat) latch(event.code);
    if (event.code === 'Enter' && !event.repeat) {
      if (!G.started) {
        G.started = true;
        G.startStamp = G.elapsed;
        G.hudObjective = 'Climb out from base camp to the first checkpoint.';
      }
    }
    if (event.code === 'KeyP' && !event.repeat && G.started && !G.victory && !G.gameOver) {
      G.paused = !G.paused;
      G.hudObjective = G.paused ? 'Paused. Press P to resume the ascent.' : G.hudObjective;
    }
  });
  window.addEventListener('keyup', (event) => {
    G.keyHeld[event.code] = false;
  });
}

function createRenderer() {
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(window.innerWidth, window.innerHeight);
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  document.body.appendChild(renderer.domElement);
  G.renderer = renderer;
  window.__arena_renderer = renderer;

  const camera = new THREE.PerspectiveCamera(58, window.innerWidth / window.innerHeight, 0.1, 400);
  G.camera = camera;
  window.__arena_scene = G.scene;

  window.addEventListener('resize', () => {
    G.camera.aspect = window.innerWidth / window.innerHeight;
    G.camera.updateProjectionMatrix();
    G.renderer.setSize(window.innerWidth, window.innerHeight);
  });
}

function updateCamera(dt) {
  const frame = routeFrame(G.progress);
  const playerPos = G.playerMesh.position;
  const back = frame.tangent.clone().multiplyScalar(-8.8);
  const side = frame.right.clone().multiplyScalar(2.6 + clamp(G.lateral * 0.22, -0.8, 0.8));
  const lift = new THREE.Vector3(0, 4.4 + (G.stormActive ? 0.4 : 0), 0);
  const targetPos = playerPos.clone().add(back).add(side).add(lift);
  G.camera.position.lerp(targetPos, Math.min(1, dt * 3.6));
  const lookAt = playerPos.clone().add(frame.tangent.clone().multiplyScalar(8)).add(new THREE.Vector3(0, 1.4, 0));
  G.camera.lookAt(lookAt);
}

function updateFps(dt) {
  G.fpsAccumulator += dt;
  G.fpsFrames += 1;
  if (G.fpsAccumulator >= 0.4) {
    G.fps = G.fpsFrames / G.fpsAccumulator;
    G.fpsFrames = 0;
    G.fpsAccumulator = 0;
    G.quality = G.fps > 55 ? 'high' : G.fps > 38 ? 'medium' : 'low';
  }
}

function tick(now) {
  const dt = clamp((now - G.frameClock) / 1000, 0.001, 0.05);
  G.frameClock = now;
  G.frame += 1;
  G.elapsed += dt;
  if (G.started && !G.paused && !G.gameOver && !G.victory) {
    G.simTime += dt;
  }

  updateFps(dt);
  if (!G.paused) {
    applyMovement(dt);
    updateObjectives(dt);
    updateWeather(dt);
    syncPlayerVisuals(dt);
    updateCamera(dt);
  }
  updateHud();
  publishState();
  G.renderer.render(G.scene, G.camera);
  requestAnimationFrame(tick);
}

function boot() {
  createWorld();
  createPlayer();
  createHud();
  createRenderer();
  installInput();
  G.lastCheckpointProgress = 0.0;
  syncPlayerVisuals(0);
  updateObjectives(0);
  updateWeather(0);
  updateCamera(0.016);
  publishState();
  requestAnimationFrame(tick);
}

boot();
