function createHud() {
  const overlay = document.createElement('div');
  overlay.className = 'hud-overlay';
  overlay.innerHTML = `
    <div class="hud-top">
      <div class="hud-title">
        <span class="eyebrow">WHITEOUT SUMMIT</span>
        <h1>Storm ascent protocol</h1>
        <p id="hudObjective">Press Enter to begin the ascent.</p>
      </div>
      <div class="hud-status">
        <div class="pill"><span>Checkpoint</span><strong id="checkpointLabel">0 / 4</strong></div>
        <div class="pill"><span>Wind</span><strong id="windLabel">Calm</strong></div>
        <div class="pill"><span>Visibility</span><strong id="visibilityLabel">180 m</strong></div>
      </div>
    </div>
    <div class="hud-bars">
      <div class="bar-card"><span>Stamina</span><div class="bar"><i id="staminaBar"></i></div><strong id="staminaLabel">100</strong></div>
      <div class="bar-card"><span>Warmth</span><div class="bar"><i id="warmthBar"></i></div><strong id="warmthLabel">100</strong></div>
      <div class="bar-card"><span>Oxygen</span><div class="bar"><i id="oxygenBar"></i></div><strong id="oxygenLabel">100</strong></div>
      <div class="bar-card"><span>Battery</span><div class="bar"><i id="batteryBar"></i></div><strong id="batteryLabel">100</strong></div>
    </div>
    <div class="hud-bottom">
      <div class="stack">
        <div class="chip" id="modeChip">Ready</div>
        <div class="chip" id="ropeChip">Rope idle</div>
        <div class="chip" id="summitChip">Summit locked</div>
      </div>
      <div class="sample-card">
        <span>Weather sampling</span>
        <div class="bar sample"><i id="sampleBar"></i></div>
        <strong id="sampleLabel">0%</strong>
      </div>
    </div>
  `;
  document.body.appendChild(overlay);
  G.overlay = overlay;
  G.labels = {
    objective: overlay.querySelector('#hudObjective'),
    checkpoint: overlay.querySelector('#checkpointLabel'),
    wind: overlay.querySelector('#windLabel'),
    visibility: overlay.querySelector('#visibilityLabel'),
    stamina: overlay.querySelector('#staminaLabel'),
    warmth: overlay.querySelector('#warmthLabel'),
    oxygen: overlay.querySelector('#oxygenLabel'),
    battery: overlay.querySelector('#batteryLabel'),
    mode: overlay.querySelector('#modeChip'),
    rope: overlay.querySelector('#ropeChip'),
    summit: overlay.querySelector('#summitChip'),
    sample: overlay.querySelector('#sampleLabel'),
  };
  G.bars = {
    stamina: overlay.querySelector('#staminaBar'),
    warmth: overlay.querySelector('#warmthBar'),
    oxygen: overlay.querySelector('#oxygenBar'),
    battery: overlay.querySelector('#batteryBar'),
    sample: overlay.querySelector('#sampleBar'),
  };
}

function setBar(el, value) {
  el.style.width = `${clamp(value, 0, 100)}%`;
}

function updateHud() {
  if (!G.overlay) return;
  G.labels.objective.textContent = G.hudObjective;
  G.labels.checkpoint.textContent = `${G.checkpointIndex} / ${G.checkpointsTotal}`;
  G.labels.wind.textContent = G.windActive ? `Band ${G.windBandIndex} · gust ${G.gustStrength.toFixed(2)}` : 'Calm';
  G.labels.visibility.textContent = `${Math.round(G.visibilityM)} m`;
  G.labels.stamina.textContent = Math.round(G.stamina);
  G.labels.warmth.textContent = Math.round(G.warmth);
  G.labels.oxygen.textContent = Math.round(G.oxygen);
  G.labels.battery.textContent = Math.round(G.battery);
  G.labels.mode.textContent = !G.started ? 'Ready gate' : G.braceMode ? 'Brace mode' : G.onIceFace ? 'Ice face' : G.stormActive ? 'Storm phase' : 'Traverse';
  G.labels.rope.textContent = HAS(2) ? (G.ropeClipped ? `Rope clipped · ${G.anchorsPlaced} anchor` : `Anchors ${G.anchorsRemaining}`) : 'No rope system';
  G.labels.summit.textContent = HAS(5) ? (G.weatherMastPlanted ? 'Mast planted' : 'Summit mast pending') : (G.summitZone ? 'Summit reached' : 'Summit locked');
  G.labels.sample.textContent = `${Math.round(G.sampleProgress)}%`;
  setBar(G.bars.stamina, G.stamina);
  setBar(G.bars.warmth, G.warmth);
  setBar(G.bars.oxygen, G.oxygen);
  setBar(G.bars.battery, G.battery);
  setBar(G.bars.sample, G.sampleProgress);
}
