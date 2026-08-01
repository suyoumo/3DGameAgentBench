function buildMountainSpine() {
  const group = new THREE.Group();

  const baseGeometry = new THREE.CylinderGeometry(32, 56, 22, 8, 1, true);
  const baseMaterial = new THREE.MeshStandardMaterial({
    color: VISUAL.rock,
    roughness: 0.95,
    metalness: 0.02,
    flatShading: true,
  });
  const base = new THREE.Mesh(baseGeometry, baseMaterial);
  base.position.set(0, -5, -74);
  base.rotation.y = Math.PI / 8;
  base.receiveShadow = true;
  base.castShadow = true;
  group.add(base);

  const cap = new THREE.Mesh(
    new THREE.ConeGeometry(38, 48, 10, 8),
    new THREE.MeshStandardMaterial({ color: 0xdce8f5, roughness: 0.9, metalness: 0.01, flatShading: true })
  );
  cap.position.set(0, 18, -86);
  cap.rotation.y = Math.PI * 0.13;
  cap.receiveShadow = true;
  cap.castShadow = true;
  group.add(cap);

  for (let i = 0; i < 18; i++) {
    const ridge = new THREE.Mesh(
      new THREE.ConeGeometry(8 + (i % 4), 14 + i * 0.6, 6, 1, true),
      new THREE.MeshStandardMaterial({ color: i % 2 ? 0xdce7f2 : 0xb0c0cf, roughness: 0.96, flatShading: true })
    );
    const theta = (i / 18) * Math.PI * 2;
    ridge.position.set(Math.cos(theta) * (20 + (i % 3) * 8), 4 + (i % 5) * 3.6, -74 + Math.sin(theta) * 32);
    ridge.rotation.y = theta;
    ridge.receiveShadow = true;
    ridge.castShadow = true;
    group.add(ridge);
  }

  return group;
}

function buildRouteMeshes() {
  const group = new THREE.Group();
  const pathMaterial = new THREE.MeshStandardMaterial({
    color: 0xf8fbff,
    roughness: 0.86,
    metalness: 0.03,
  });
  const iceMaterial = new THREE.MeshStandardMaterial({
    color: VISUAL.ice,
    roughness: 0.18,
    metalness: 0.12,
    transparent: true,
    opacity: 0.92,
  });

  const routePoints = [];
  for (let i = 0; i <= 64; i++) {
    const p = i / 64;
    const frame = routeFrame(p);
    const width = zone(p, MARKERS.iceFaceStart, 0.08) ? 2.6 : TRACK_WIDTH;
    routePoints.push(frame.point.clone().addScaledVector(frame.right, -width * 0.5));
    routePoints.push(frame.point.clone().addScaledVector(frame.right, width * 0.5));
  }

  const routeGeo = new THREE.BufferGeometry();
  const positions = [];
  const normals = [];
  const uvs = [];
  const indices = [];
  for (let i = 0; i < routePoints.length; i += 2) {
    const left = routePoints[i];
    const right = routePoints[i + 1];
    positions.push(left.x, left.y, left.z, right.x, right.y, right.z);
    normals.push(0, 1, 0, 0, 1, 0);
    const v = i / (routePoints.length - 2);
    uvs.push(0, v, 1, v);
    if (i < routePoints.length - 2) {
      const idx = i;
      indices.push(idx, idx + 1, idx + 2, idx + 1, idx + 3, idx + 2);
    }
  }
  routeGeo.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  routeGeo.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3));
  routeGeo.setAttribute('uv', new THREE.Float32BufferAttribute(uvs, 2));
  routeGeo.setIndex(indices);
  const pathMesh = new THREE.Mesh(routeGeo, pathMaterial);
  pathMesh.receiveShadow = true;
  pathMesh.castShadow = true;
  group.add(pathMesh);

  const ice = new THREE.Mesh(
    new THREE.BoxGeometry(4.2, 0.16, 44),
    iceMaterial
  );
  const icePos = worldPositionFromProgress(MARKERS.iceFaceStart + 0.05, 0, 0);
  ice.position.copy(icePos).add(new THREE.Vector3(-0.2, -0.4, -8));
  ice.rotation.x = -0.32;
  ice.rotation.y = -0.15;
  ice.receiveShadow = true;
  group.add(ice);

  const crevasse = new THREE.Mesh(
    new THREE.BoxGeometry(7.5, 3.4, 10),
    new THREE.MeshStandardMaterial({ color: 0x162130, roughness: 0.5, metalness: 0.15 })
  );
  crevasse.position.copy(worldPositionFromProgress(0.45, 0, -0.8)).add(new THREE.Vector3(0, -1.2, 0));
  crevasse.rotation.y = 0.24;
  group.add(crevasse);

  return group;
}

function buildCamp(position, warmColor, scale = 1) {
  const group = new THREE.Group();
  group.position.copy(position);

  const tent = new THREE.Mesh(
    new THREE.ConeGeometry(2.2 * scale, 2.6 * scale, 4),
    new THREE.MeshStandardMaterial({ color: 0x4f6d8d, roughness: 0.88, metalness: 0.04 })
  );
  tent.rotation.y = Math.PI * 0.25;
  tent.castShadow = true;
  tent.receiveShadow = true;
  group.add(tent);

  const floor = new THREE.Mesh(
    new THREE.CylinderGeometry(2.8 * scale, 3.1 * scale, 0.18, 18),
    new THREE.MeshStandardMaterial({ color: 0xeff5fb, roughness: 0.96 })
  );
  floor.position.y = -1.2 * scale;
  floor.receiveShadow = true;
  group.add(floor);

  const lantern = new THREE.Mesh(
    new THREE.CylinderGeometry(0.18 * scale, 0.22 * scale, 0.7 * scale, 8),
    new THREE.MeshStandardMaterial({ color: 0xf9c978, emissive: 0xffb14a, emissiveIntensity: 0.6 })
  );
  lantern.position.set(0.9 * scale, -0.3 * scale, 0.6 * scale);
  lantern.castShadow = true;
  group.add(lantern);

  const glow = new THREE.PointLight(warmColor, 2.2 * scale, 16 * scale, 2);
  glow.position.set(0.9 * scale, 0.5 * scale, 0.6 * scale);
  glow.castShadow = false;
  group.add(glow);
  G.campLights.push(glow);

  return group;
}

function buildCheckpointMarker(progress, color) {
  const frame = routeFrame(progress);
  const group = new THREE.Group();
  group.position.copy(frame.point).add(new THREE.Vector3(0, 0.6, 0));

  const pole = new THREE.Mesh(
    new THREE.CylinderGeometry(0.08, 0.12, 3.8, 6),
    new THREE.MeshStandardMaterial({ color: 0x44596e, roughness: 0.7 })
  );
  pole.position.y = 1.7;
  group.add(pole);

  const flag = new THREE.Mesh(
    new THREE.BoxGeometry(1.2, 0.7, 0.06),
    new THREE.MeshStandardMaterial({ color, emissive: color, emissiveIntensity: 0.15, roughness: 0.8 })
  );
  flag.position.set(0.64, 2.4, 0);
  group.add(flag);
  G.checkpointMeshes.push(flag);
  return group;
}

function buildRouteRibbon() {
  const points = [];
  for (let i = 0; i <= 80; i++) {
    const p = i / 80;
    const frame = routeFrame(p);
    points.push(frame.point.clone().addScaledVector(frame.up, 0.7));
  }
  const curve = new THREE.CatmullRomCurve3(points);
  const geometry = new THREE.TubeGeometry(curve, 160, 0.12, 6, false);
  const material = new THREE.MeshBasicMaterial({ color: 0xaee7ff, transparent: true, opacity: 0.42 });
  const mesh = new THREE.Mesh(geometry, material);
  mesh.visible = G.routeRibbonVisible;
  return mesh;
}

function buildSkyAndSnow() {
  const snowGeo = new THREE.BufferGeometry();
  const count = 700;
  const positions = new Float32Array(count * 3);
  const seeds = new Float32Array(count);
  for (let i = 0; i < count; i++) {
    const angle = i * 0.73;
    positions[i * 3 + 0] = Math.sin(angle * 1.9) * 74;
    positions[i * 3 + 1] = 6 + (i % 31) * 2.1;
    positions[i * 3 + 2] = -18 - (i % 53) * 4.1;
    seeds[i] = (i % 17) / 17;
  }
  snowGeo.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  snowGeo.setAttribute('aSeed', new THREE.BufferAttribute(seeds, 1));
  const snowMat = new THREE.PointsMaterial({ color: 0xffffff, size: 0.22, transparent: true, opacity: 0.84, depthWrite: false });
  const snow = new THREE.Points(snowGeo, snowMat);
  G.snow = snow;
  return snow;
}

function createWorld() {
  const scene = new THREE.Scene();
  scene.background = VISUAL.sky.clone();
  scene.fog = new THREE.FogExp2(VISUAL.fog.clone(), G.fogBaseDensity);

  const ambient = new THREE.HemisphereLight(0xddefff, 0x506070, 1.0);
  scene.add(ambient);
  G.hemi = ambient;

  const sun = new THREE.DirectionalLight(0xfff6dd, 1.5);
  sun.position.set(18, 28, 10);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  sun.shadow.camera.left = -80;
  sun.shadow.camera.right = 80;
  sun.shadow.camera.top = 80;
  sun.shadow.camera.bottom = -80;
  scene.add(sun);
  G.sun = sun;

  scene.add(buildMountainSpine());
  scene.add(buildRouteMeshes());

  const baseCamp = buildCamp(worldPositionFromProgress(0.03, 4.7, 0), 0xffc27c, 1.0);
  scene.add(baseCamp);
  const highCamp = buildCamp(worldPositionFromProgress(MARKERS.highCamp, -5.0, 0), 0xffe1b0, 0.82);
  scene.add(highCamp);

  const shelter = new THREE.Mesh(
    new THREE.BoxGeometry(4.8, 2.8, 4.8),
    new THREE.MeshStandardMaterial({ color: 0x5f7586, roughness: 0.9, metalness: 0.05 })
  );
  shelter.position.copy(worldPositionFromProgress(MARKERS.shelter, 3.4, 0)).add(new THREE.Vector3(0, 0.3, 0));
  shelter.castShadow = true;
  shelter.receiveShadow = true;
  scene.add(shelter);
  G.shelterMesh = shelter;

  const summitBeacon = new THREE.Mesh(
    new THREE.CylinderGeometry(0.6, 1.0, 2.2, 8),
    new THREE.MeshStandardMaterial({ color: 0xa1bbd3, roughness: 0.7, metalness: 0.12 })
  );
  summitBeacon.position.copy(worldPositionFromProgress(MARKERS.summitZone, 0.8, 0)).add(new THREE.Vector3(0, 1.1, -1.5));
  summitBeacon.castShadow = true;
  summitBeacon.receiveShadow = true;
  scene.add(summitBeacon);
  G.summitBeacon = summitBeacon;

  scene.add(buildCheckpointMarker(MARKERS.checkpoint1, 0xffd27f));
  scene.add(buildCheckpointMarker(MARKERS.crevasseExit, 0x93dbff));
  scene.add(buildCheckpointMarker(MARKERS.highCamp, 0xa4ffcd));
  scene.add(buildCheckpointMarker(MARKERS.summitZone, 0xfff7c7));

  G.ribbon = buildRouteRibbon();
  scene.add(G.ribbon);

  const anchorBeacon = new THREE.Mesh(
    new THREE.TorusGeometry(1.0, 0.12, 8, 32),
    new THREE.MeshStandardMaterial({ color: 0x8fd7ff, emissive: 0x8fd7ff, emissiveIntensity: 0.4 })
  );
  anchorBeacon.rotation.x = Math.PI / 2;
  anchorBeacon.position.copy(worldPositionFromProgress(MARKERS.anchor, -1.6, 0)).add(new THREE.Vector3(0, 0.35, 0));
  anchorBeacon.visible = HAS(2);
  scene.add(anchorBeacon);
  G.anchorBeacon = anchorBeacon;

  const mast = new THREE.Group();
  const pole = new THREE.Mesh(
    new THREE.CylinderGeometry(0.12, 0.16, 5.5, 8),
    new THREE.MeshStandardMaterial({ color: 0xd7e7f8, metalness: 0.2, roughness: 0.4 })
  );
  pole.position.y = 2.6;
  mast.add(pole);
  const vane = new THREE.Mesh(
    new THREE.BoxGeometry(1.8, 0.16, 0.28),
    new THREE.MeshStandardMaterial({ color: 0xffc96d, emissive: 0xffbf5f, emissiveIntensity: 0.4 })
  );
  vane.position.set(0.84, 4.5, 0);
  mast.add(vane);
  mast.position.copy(worldPositionFromProgress(MARKERS.summitZone, -1.2, 0)).add(new THREE.Vector3(0, 0, -1.2));
  mast.visible = HAS(5);
  scene.add(mast);
  G.mast = mast;

  const stormShell = new THREE.Mesh(
    new THREE.SphereGeometry(120, 24, 16),
    new THREE.MeshBasicMaterial({ color: 0xe4eef7, transparent: true, opacity: 0.0, side: THREE.BackSide })
  );
  stormShell.position.set(0, 20, -98);
  scene.add(stormShell);
  G.stormShell = stormShell;

  scene.add(buildSkyAndSnow());
  G.scene = scene;
}
