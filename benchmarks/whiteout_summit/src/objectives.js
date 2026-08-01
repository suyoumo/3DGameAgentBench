const CHECKPOINT_MARKS = [MARKERS.checkpoint1, MARKERS.crevasseExit, MARKERS.highCamp, MARKERS.summitZone];

function updateObjectives(dt) {
  G.atCamp = zone(G.progress, 0.03, 0.045) || zone(G.progress, MARKERS.highCamp, 0.05);
  G.inShelter = HAS(4) && zone(G.progress, MARKERS.shelter, 0.045);
  G.onIceFace = zone(G.progress, MARKERS.iceFaceStart + 0.05, 0.09);
  G.summitZone = zone(G.progress, MARKERS.summitZone, 0.02);

  if (HAS(2) && !G.ropeClipped && G.progress > 0.468) {
    G.progress = 0.468;
    G.lateralVelocity *= 0.4;
    if (G.windActive) {
      G.slipEvents += dt * Math.max(0.8, G.gustStrength * 2.4);
    }
  }
  if (HAS(2) && G.ropeClipped && G.progress > 0.5) {
    G.crevasseCrossed = true;
  }

  for (let i = 0; i < CHECKPOINT_MARKS.length; i++) {
    const mark = CHECKPOINT_MARKS[i];
    if (G.progress >= mark && G.checkpointIndex < i + 1) {
      G.checkpointIndex = i + 1;
      G.lastCheckpointProgress = Math.max(G.lastCheckpointProgress, Math.max(0, mark - 0.01));
      G.campRecoveryFlash = 1.0;
    }
  }

  if (G.weatherMastPlanted && G.summitZone && !G.victory) {
    G.sampleProgress = clamp(G.sampleProgress + dt * 10, 0, 100);
    G.battery = clamp(G.battery - dt * 1.15, 0, 100);
    if (G.sampleProgress >= 100) G.victory = true;
  } else if (HAS(5) && G.weatherMastPlanted && !G.summitZone && !G.victory) {
    G.sampleProgress = clamp(G.sampleProgress - dt * 3.5, 0, 100);
  }

  if (!G.weatherMastPlanted && G.summitZone && HAS(5)) {
    G.hudObjective = 'Press F to plant the weather mast.';
  } else if (HAS(5) && G.weatherMastPlanted && !G.victory) {
    G.hudObjective = `Hold the summit position until sampling reaches 100%. (${Math.round(G.sampleProgress)}%)`;
  } else if (HAS(4) && G.stormActive && !G.inShelter) {
    G.hudObjective = 'Whiteout in progress. Push for shelter or keep climbing through the gusts.';
  } else if (HAS(4) && G.inShelter && G.stormActive) {
    G.hudObjective = 'Shelter found. Warmth drain reduced while the storm passes.';
  } else if (HAS(3) && G.onIceFace) {
    G.hudObjective = 'Blue ice face ahead. Hold Space to brace with the ice axe.';
  } else if (HAS(2) && !G.ropeClipped && zone(G.progress, MARKERS.anchor, 0.036)) {
    G.hudObjective = 'Anchor point reached. Press F to clip the rope before the crevasse.';
  } else if (HAS(2) && G.windActive && !G.crevasseCrossed) {
    G.hudObjective = 'Crosswind ridge active. Rope up and keep your line across the crevasse.';
  } else if (G.checkpointIndex === 0) {
    G.hudObjective = 'Leave base camp and climb to the first checkpoint.';
  } else if (G.checkpointIndex === 1) {
    G.hudObjective = HAS(2) ? 'Reach the ridge anchor and cross the crevasse.' : 'Climb from the ridge into the upper mountain.';
  } else if (G.checkpointIndex === 2) {
    G.hudObjective = 'Push to high camp and recover before the summit wall.';
  } else if (G.checkpointIndex === 3) {
    G.hudObjective = HAS(5) ? 'Reach the summit instruments and finish the mission.' : 'Reach the summit zone.';
  } else if (G.victory) {
    G.hudObjective = 'Sampling complete. Whiteout Summit secured.';
  }

  G.routeRibbonVisible = CHECKPOINT < 3;
  if (G.ribbon) G.ribbon.visible = G.routeRibbonVisible;
  if (G.anchorBeacon) G.anchorBeacon.visible = HAS(2) && !G.ropeClipped;
  if (G.mast) G.mast.visible = HAS(5);
  if (G.summitBeacon) {
    G.summitBeacon.material.emissive = new THREE.Color(G.summitZone ? 0xffd377 : 0x000000);
    G.summitBeacon.material.emissiveIntensity = G.summitZone ? 0.35 : 0.0;
  }
  if (G.shelterMesh) {
    G.shelterMesh.material.emissive = new THREE.Color(G.inShelter ? 0x6eb6ff : 0x000000);
    G.shelterMesh.material.emissiveIntensity = G.inShelter ? 0.15 : 0.0;
  }
  for (let i = 0; i < G.checkpointMeshes.length; i++) {
    G.checkpointMeshes[i].material.opacity = i < G.checkpointIndex ? 1 : 0.55;
    G.checkpointMeshes[i].material.transparent = true;
    G.checkpointMeshes[i].material.emissiveIntensity = i < G.checkpointIndex ? 0.35 : 0.08;
  }
}
