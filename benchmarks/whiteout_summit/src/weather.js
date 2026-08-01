function updateWeather(dt) {
  G.windActive = HAS(2) && zone(G.progress, 0.43, 0.09);
  G.windBandIndex = G.windActive ? 1 : 0;

  if (G.windActive) {
    const pulse = Math.sin(G.simTime * 2.4) + 0.45 * Math.sin(G.simTime * 4.8 + 0.8);
    G.gustStrength = clamp(0.55 + pulse * 0.35, 0.08, 1.2);
  } else {
    G.gustStrength = 0;
  }

  G.stormActive = HAS(4) && G.simTime >= 20 && G.simTime <= 38;
  G.visibilityM = G.stormActive ? (G.inShelter ? 86 : 34) : 180;

  const fogDensity = G.stormActive ? (G.inShelter ? 0.02 : 0.06) : G.fogBaseDensity;
  G.scene.fog.density = lerp(G.scene.fog.density, fogDensity, Math.min(1, dt * 1.8));
  G.scene.fog.color.lerp(G.stormActive ? VISUAL.stormFog : VISUAL.fog, Math.min(1, dt * 1.4));
  G.scene.background.lerp(G.stormActive ? VISUAL.stormFog : VISUAL.sky, Math.min(1, dt * 1.2));

  G.sun.intensity = G.stormActive ? 0.45 : 1.55;
  G.hemi.intensity = G.stormActive ? 0.75 : 1.05;
  G.stormShell.material.opacity = lerp(G.stormShell.material.opacity, G.stormActive ? 0.42 : 0.0, Math.min(1, dt * 2));

  const particles = G.snow.geometry.attributes.position;
  for (let i = 0; i < particles.count; i++) {
    const ix = i * 3;
    const phase = i * 0.37 + G.simTime * (G.stormActive ? 1.6 : 0.5);
    particles.array[ix + 0] += Math.sin(phase) * (G.stormActive ? 0.22 : 0.05);
    particles.array[ix + 1] -= G.stormActive ? 0.55 : 0.18;
    if (particles.array[ix + 1] < 0) {
      particles.array[ix + 1] = 72;
      particles.array[ix + 0] = Math.sin(i * 0.73) * 76;
      particles.array[ix + 2] = -18 - ((i * 7) % 53) * 4.1;
    }
  }
  particles.needsUpdate = true;
}
