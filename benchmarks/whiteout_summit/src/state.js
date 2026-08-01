function publishState() {
  const pos = G.playerMesh ? G.playerMesh.position : worldPositionFromProgress(G.progress, G.lateral, G.jumpOffset);
  const state = {
    started: G.started,
    paused: G.paused,
    time: Number(G.simTime.toFixed(2)),
    frame: G.frame,
    fps: Number(G.fps.toFixed(1)),
    quality: G.quality,
    player_position: [Number(pos.x.toFixed(2)), Number(pos.y.toFixed(2)), Number(pos.z.toFixed(2))],
    player_speed: Number(G.playerSpeed.toFixed(2)),
    altitude_m: Number(altitudeAt(G.progress).toFixed(2)),
    player_grounded: G.playerGrounded,
    on_ice_face: G.onIceFace,
    brace_mode: CHECKPOINT >= 3 ? G.braceMode : false,
    falling: G.falling,
    slip_events: G.slipEvents,
    stamina: Number(G.stamina.toFixed(1)),
    warmth: Number(G.warmth.toFixed(1)),
    oxygen: Number(G.oxygen.toFixed(1)),
    battery: Number(G.battery.toFixed(1)),
    at_camp: G.atCamp,
    in_shelter: G.inShelter,
    checkpoint_index: G.checkpointIndex,
    checkpoints_total: G.checkpointsTotal,
    anchors_remaining: HAS(2) ? G.anchorsRemaining : 0,
    anchors_placed: HAS(2) ? G.anchorsPlaced : 0,
    rope_clipped: HAS(2) ? G.ropeClipped : false,
    crevasse_crossed: HAS(2) ? G.crevasseCrossed : false,
    wind_active: HAS(2) ? G.windActive : false,
    wind_band_index: HAS(2) ? G.windBandIndex : 0,
    gust_strength: HAS(2) ? Number(G.gustStrength.toFixed(2)) : 0,
    storm_active: HAS(4) ? G.stormActive : false,
    visibility_m: HAS(4) ? Number(G.visibilityM.toFixed(1)) : 180,
    summit_zone: G.summitZone,
    weather_mast_planted: HAS(5) ? G.weatherMastPlanted : false,
    sample_progress: HAS(5) ? Number(G.sampleProgress.toFixed(1)) : 0,
    victory: G.victory,
    game_over: G.gameOver,
    respawns: G.respawns,
    hud_objective: G.hudObjective,
  };

  if (CHECKPOINT < 3) {
    state.jump_available = G.jumpAvailable;
    state.route_ribbon_visible = G.routeRibbonVisible;
  }

  window.__arena_state = state;
}
