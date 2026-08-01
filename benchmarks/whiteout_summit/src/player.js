function createPlayer() {
  const group = new THREE.Group();

  const body = new THREE.Mesh(
    new THREE.CapsuleGeometry(0.45, 1.0, 4, 8),
    new THREE.MeshStandardMaterial({ color: 0x3f596f, roughness: 0.72, metalness: 0.1 })
  );
  body.castShadow = true;
  body.receiveShadow = true;
  group.add(body);

  const parka = new THREE.Mesh(
    new THREE.CapsuleGeometry(0.5, 0.62, 4, 8),
    new THREE.MeshStandardMaterial({ color: 0xdf5f3c, roughness: 0.88, metalness: 0.04 })
  );
  parka.position.y = 0.24;
  parka.castShadow = true;
  group.add(parka);

  const pack = new THREE.Mesh(
    new THREE.BoxGeometry(0.58, 0.78, 0.24),
    new THREE.MeshStandardMaterial({ color: 0x20374c, roughness: 0.8 })
  );
  pack.position.set(0, 0.5, -0.38);
  pack.castShadow = true;
  group.add(pack);

  const visor = new THREE.Mesh(
    new THREE.SphereGeometry(0.24, 12, 12),
    new THREE.MeshStandardMaterial({ color: 0x9edfff, roughness: 0.08, metalness: 0.3, transparent: true, opacity: 0.9 })
  );
  visor.position.set(0, 0.9, 0.28);
  group.add(visor);

  const iceAxe = new THREE.Group();
  const shaft = new THREE.Mesh(
    new THREE.CylinderGeometry(0.04, 0.04, 1.35, 8),
    new THREE.MeshStandardMaterial({ color: 0x5f6d78, roughness: 0.48, metalness: 0.2 })
  );
  shaft.rotation.z = 0.18;
  iceAxe.add(shaft);
  const pick = new THREE.Mesh(
    new THREE.BoxGeometry(0.46, 0.08, 0.1),
    new THREE.MeshStandardMaterial({ color: 0xdcecf8, roughness: 0.2, metalness: 0.55 })
  );
  pick.position.y = 0.6;
  pick.rotation.z = 0.38;
  iceAxe.add(pick);
  iceAxe.position.set(0.42, 0.54, 0.12);
  group.add(iceAxe);

  const rope = new THREE.Mesh(
    new THREE.CylinderGeometry(0.05, 0.05, 3.2, 8),
    new THREE.MeshStandardMaterial({ color: 0x78e2ff, emissive: 0x3fb9ee, emissiveIntensity: 0.28, transparent: true, opacity: 0.9 })
  );
  rope.visible = false;
  group.add(rope);

  G.playerMesh = group;
  G.playerMesh.userData.iceAxe = iceAxe;
  G.playerMesh.userData.rope = rope;
  G.scene.add(group);
}

function isDriftWindow() {
  return G.windActive && !G.ropeClipped;
}

function resetPlayerToCheckpoint() {
  G.progress = G.lastCheckpointProgress;
  G.lateral = 0;
  G.lateralVelocity = 0;
  G.jumpOffset = 0;
  G.jumpVelocity = 0;
  G.playerGrounded = true;
  G.falling = false;
  G.braceMode = false;
  G.campRecoveryFlash = 1.0;
  G.warmth = Math.max(G.warmth, 62);
  G.stamina = Math.max(G.stamina, 74);
  G.oxygen = Math.max(G.oxygen, 70);
  G.respawns += 1;
}

function applyMovement(dt) {
  if (!G.started || G.paused || G.victory || G.gameOver) {
    G.playerSpeed = 0;
    return;
  }

  const throttle = holdIntent('KeyW', 'ArrowUp') ? 1 : 0;
  const steer = (holdIntent('KeyD', 'ArrowRight') ? 1 : 0) - (holdIntent('KeyA', 'ArrowLeft') ? 1 : 0);
  const sprint = holdIntent('ShiftLeft', 'ShiftRight');

  const baseSpeed = sprint ? 10.2 : 7.4;
  let speed = throttle ? baseSpeed : 0;
  if (G.braceMode && HAS(3) && G.onIceFace) speed *= 0.46;
  if (G.windActive && !G.ropeClipped) speed *= 0.82;
  if (G.stormActive) speed *= 0.84;
  if (G.sampleProgress > 0 && !G.victory) speed *= 0.7;

  const slope = clamp((altitudeAt(G.progress + 0.004) - altitudeAt(G.progress)) * 18, 0, 1.8);
  const effective = speed / ROUTE_LENGTH;
  G.progress = clamp(G.progress + effective * dt, 0, 0.999);
  G.playerSpeed = speed;

  const steerAccel = steer * (G.onIceFace ? 2.8 : 4.4);
  G.lateralVelocity += steerAccel * dt;
  G.lateralVelocity *= G.onIceFace ? 0.92 : 0.82;

  let windPush = 0;
  if (G.windActive) {
    windPush = G.gustStrength * (G.ropeClipped ? 0.23 : 1.0);
    if (G.braceMode && HAS(3)) windPush *= 0.22;
    G.lateralVelocity += windPush * dt * 1.35;
  }
  if (G.stormActive) {
    const stormPush = G.inShelter ? 0 : 0.28;
    G.lateralVelocity += stormPush * dt;
  }

  G.lateral += G.lateralVelocity * dt;
  const lateralLimit = G.onIceFace ? 2.6 : 3.0;
  if (Math.abs(G.lateral) > lateralLimit) {
    G.slipEvents += 1;
    if (!G.braceMode && G.onIceFace) {
      G.lateral += Math.sign(G.lateral) * 0.3;
      G.progress = Math.max(0, G.progress - 0.012);
    }
  }
  G.lateral = clamp(G.lateral, -3.4, 3.4);

  if (CHECKPOINT < 3 && pressLatched('Space') && G.playerGrounded) {
    G.jumpVelocity = 7.8;
    G.playerGrounded = false;
  }
  if (CHECKPOINT >= 3) {
    G.braceMode = G.onIceFace && holdIntent('Space');
    if (G.onIceFace && !G.braceMode) {
      G.progress = Math.max(0, G.progress - 0.018 * dt);
      G.slipEvents += dt > 0 ? 0.12 : 0;
    }
  }

  if (!G.playerGrounded) {
    G.jumpVelocity -= 18 * dt;
    G.jumpOffset += G.jumpVelocity * dt;
    if (G.jumpOffset <= 0) {
      G.jumpOffset = 0;
      G.jumpVelocity = 0;
      G.playerGrounded = true;
    }
  }

  if (HAS(2) && pressLatched('KeyF')) {
    if (zone(G.progress, MARKERS.anchor, 0.032) && G.anchorsRemaining > 0 && !G.ropeClipped) {
      G.anchorsRemaining -= 1;
      G.anchorsPlaced += 1;
      G.ropeClipped = true;
    } else if (HAS(5) && G.summitZone && !G.weatherMastPlanted) {
      G.weatherMastPlanted = true;
    }
  }

  const campRecovery = G.atCamp ? 16 : 0;
  G.stamina = clamp(G.stamina - (throttle ? (4.2 + slope * 2.6 + (sprint ? 4.4 : 0)) : -campRecovery) * dt, 0, 100);
  const warmthDrain = 1.2 + (G.stormActive ? 3.4 : 0) - (G.inShelter ? 2.2 : 0) - (G.atCamp ? 2.4 : 0);
  G.warmth = clamp(G.warmth - warmthDrain * dt, 0, 100);
  G.oxygen = clamp(G.oxygen - (0.55 + Math.max(0, altitudeAt(G.progress) - 30) * 0.028) * dt + (G.atCamp ? 0.8 * dt : 0), 0, 100);

  if (G.warmth <= 0 || G.oxygen <= 0) {
    G.gameOver = true;
  }
  if (Math.abs(G.lateral) > 3.25 && G.onIceFace && !G.ropeClipped && !G.braceMode) {
    G.falling = true;
    resetPlayerToCheckpoint();
  }
}

function syncPlayerVisuals(dt) {
  const worldPos = worldPositionFromProgress(G.progress, G.lateral, G.jumpOffset);
  G.playerMesh.position.copy(worldPos);

  const frame = routeFrame(G.progress);
  const tangentYaw = Math.atan2(frame.tangent.x, frame.tangent.z);
  G.playerFacing = lerp(G.playerFacing, tangentYaw - G.lateralVelocity * 0.12, Math.min(1, dt * 6));
  G.playerMesh.rotation.y = G.playerFacing;

  const bob = G.started ? Math.sin(G.elapsed * (G.playerSpeed > 0.1 ? 10 : 4)) * (G.playerSpeed > 0.1 ? 0.05 : 0.015) : 0;
  G.playerMesh.position.y += bob;
  G.playerMesh.userData.iceAxe.rotation.z = G.braceMode ? -0.86 : 0.18 + Math.sin(G.elapsed * 8) * 0.06;
  G.playerMesh.userData.iceAxe.position.x = G.braceMode ? 0.22 : 0.42;
  G.playerMesh.userData.rope.visible = G.ropeClipped;
  if (G.ropeClipped) {
    G.playerMesh.userData.rope.position.set(-0.3, 0.6, -1.1);
    G.playerMesh.userData.rope.rotation.z = Math.PI / 2;
    G.playerMesh.userData.rope.scale.y = 0.7 + Math.abs(G.lateral) * 0.08;
  }
}
