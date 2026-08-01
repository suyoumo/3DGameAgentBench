globalThis.__apexCheckpoint = 4;
/**
 * Apex Circuit — orchestration.
 *
 * A 3-lap arcade race against seven rivals: F1-style five-light start, checkpoint-validated laps,
 * drift scoring with a combo, grass that punishes and barriers that bounce. The player drives the
 * Ferrari on the full vehicle sim; the rivals are kinematic speed-profile followers (see
 * rivals.js) — one physics car, eight-car race, 120 fps.
 */
import {
  THREE, Engine, Input, attachInput, AssetKit, AudioKit, FXKit, SkySystem,
  Vehicle, VEHICLE_PRESETS, createGround, setFog, LoadingScreen, Screen,
} from './engine/index.js';
import { buildTrack, TRACK_HALF, KERB_W, GRASS_TO } from './track.js';
import { RivalField, RIVAL_SPECS } from './rivals.js';
import { ApexHUD } from './hud.js';

const LAPS = 3;
const BASE_FOV = 60;
const CHECKPOINT = Number(globalThis.__apexCheckpoint ?? 4);
const HAS_DRIFT = CHECKPOINT >= 2;
const MANUAL_START = CHECKPOINT >= 3;
const HAS_BEST_LAP = CHECKPOINT >= 4;

const _v = new THREE.Vector3();
const _v2 = new THREE.Vector3();
const _fwd = new THREE.Vector3();

async function boot() {
  const loading = new LoadingScreen({
    title: 'APEX CIRCUIT',
    subtitle: 'three laps · seven rivals · one racing line',
    accent: '#7fd0ff',
    tips: [
      'Brake <b>before</b> the corner, throttle out of it. The rivals already know this.',
      '<b>Space</b> snaps the rear loose — held drifts build a combo multiplier.',
      'Grass is slow. Kerbs are free. Walls are neither.',
      'Every checkpoint must be crossed for a lap to count — no shortcuts.',
      '<b>R</b> rescues a wrecked or stranded car back onto the track.',
    ],
  });

  const engine = new Engine({
    fov: BASE_FOV, far: 1500, shadows: 'high',
    // No bloom: at a 10:24 sun the sky shader's solar disc is radiometrically huge, and Unreal
    // bloom smears it into a full-screen veil (verified by toggling the pass live). A daytime
    // circuit gains nothing from bloom worth that risk.
    bloom: false,
    exposure: 0.92,
  });
  engine.setShadowExtent(160);

  const assets = new AssetKit({renderer: engine.renderer});
  assets.onProgress(({ratio, label}) => loading.setProgress(ratio * 0.9, shortLabel(label)));
  const input = new Input({canvas: engine.renderer.domElement});
  attachInput(engine, input);
  const audio = new AudioKit({volume: 0.75});

  // ---- world -----------------------------------------------------------------------------------
  const grassMat = await assets.pbr('/assets/apex_circuit/assets/textures/aerial_grass_rock',
    {roughness: 1.0, aniso: 8});
  createGround(engine.scene, {size: 1500, material: grassMat, uvScale: 0.045});
  // Mid-morning: high sun, crisp shadows, blue sky — a race broadcast, not a mood piece. The fog
  // starts far out; at golden hour it swallowed the whole circuit in white.
  setFog(engine.scene, {color: 0xbcd0e2, near: 260, far: 1300});
  const sky = new SkySystem(engine, {hour: 10.4, turbidity: 4, envIntensity: 0.6, stars: false});

  const track = buildTrack({scene: engine.scene, assets});
  const rivals = new RivalField({scene: engine.scene, track, laps: LAPS});
  rivals.placeOnGrid();

  // ---- the player's car ------------------------------------------------------------------------
  loading.setProgress(0.94, 'fuelling the ferrari');
  const gltf = await assets.gltf('/assets/gta5_city/assets/ferrari.glb');
  const car = gltf.scene;
  car.traverse((o) => {
    if (!o.isMesh) return;
    o.castShadow = true;
    o.receiveShadow = true;
    if (o.material?.name === 'Body_Color') {
      o.material = new THREE.MeshPhysicalMaterial({
        name: 'Body_Color', color: new THREE.Color(0x2c62b8),
        metalness: 0.65, roughness: 0.3, clearcoat: 1, clearcoatRoughness: 0.06,
      });
    }
  });
  engine.scene.add(car);
  const vehicle = new Vehicle({
    object: car, collider: null,
    params: {...VEHICLE_PRESETS.sports, grip: 13.2, downforce: 0.8, power: 3.55e4},
  });
  const startPose = rivals.gridPose(7);
  vehicle.resetTo(_v.set(startPose.x, 0, startPose.z), startPose.yaw);

  const hud = new ApexHUD({track});
  const fx = new FXKit(engine, {maxParticles: 900, decals: 0, lights: 2});

  // Minimap blips: player + rivals.
  const playerBlip = {position: vehicle.position};
  hud.track(playerBlip, {color: '#7fd0ff', shape: 'arrow', size: 7});
  for (const r of rivals.rivals) {
    hud.track({position: r.model.position}, {color: '#' + r.spec.color.toString(16).padStart(6, '0'), shape: 'dot', size: 4});
  }

  // ---- race state ------------------------------------------------------------------------------
  const race = {
    phase: 'grid',            // grid → lights → race → done
    phaseT: 0,
    lightCount: 0,
    time: 0,
    lapStart: 0,
    lap: 1,
    cpMask: 0,                // bit 0: 1/3 point, bit 1: 2/3 point
    best: null,
    lastRel: 0,
    finished: false,
    finishTime: null,
    position: 8,
    drift: {score: 0, bank: 0, streak: 0, cooldown: 0, active: false, combo: 1},
    elapsed: 0,
  };
  const L = track.length;
  const cp1 = (track.startArc + L / 3) % L;
  const cp2 = (track.startArc + (2 * L) / 3) % L;
  race.lastRel = ((track.sample(vehicle.position.x, vehicle.position.z).s % L) + L) % L;

  let engineLoop = null, skidLoop = null, windLoop = null, music = null;
  const ensureLoops = () => {
    if (!audio.ready || engineLoop) return;
    engineLoop = audio.engine({cylinders: 8, gain: 0.2});
    skidLoop = audio.tyreSkid();
    windLoop = audio.wind();
    music = audio.musicBed('menu');
  };

  function crossed(prev, cur, mark) {
    // Did the arc position pass `mark` this frame, allowing for the wrap?
    const d = ((cur - prev) % L + L) % L;
    if (d <= 0 || d > 60) return false;
    const dm = ((mark - prev) % L + L) % L;
    return dm > 0 && dm <= d;
  }

  function rescue() {
    const s = track.sample(vehicle.position.x, vehicle.position.z);
    track.pointAtArc(s.s, _v);
    vehicle.resetTo(_v, s.yaw);
    vehicle.repair();
    race.drift.streak = 0;
    hud.toast('back on track');
  }

  function finishRace() {
    race.finished = true;
    race.finishTime = race.time;
    race.phase = 'done';
    music?.setMood(race.position <= 3 ? 'victory' : 'calm');
    document.exitPointerLock?.();

    // Standings: finishers by real time; everyone else projected at current pace.
    const rows = [{name: 'YOU', you: true, time: race.finishTime, color: '#7fd0ff'}];
    for (const r of rivals.rivals) {
      const projected = r.finishTime ??
        race.time + Math.max(0, (LAPS + 1) * L - r.totalArc) / Math.max(8, r.v);
      rows.push({name: r.spec.name, time: projected,
                 color: '#' + r.spec.color.toString(16).padStart(6, '0')});
    }
    rows.sort((a, b) => a.time - b.time);
    const place = rows.findIndex((r) => r.you) + 1;

    setTimeout(() => {
      new Screen({
        title: place === 1 ? 'VICTORY' : `P${place} — ${place <= 3 ? 'PODIUM' : 'FINISHED'}`,
        accent: place === 1 ? '#ffd166' : '#7fd0ff',
        html: `
          <div class="rows">${rows.map((r, i) => `
            <div class="row ${r.you ? 'hi' : ''}">
              <span><b style="color:${r.color}">■</b>&nbsp; P${i + 1} &nbsp;${r.name}</span>
              <span class="v">${fmtTime(r.time)}</span>
            </div>`).join('')}
          </div>
          <p style="margin:14px 0 0; color: var(--ink-dim); font-size: 13px">
            best lap <b style="color:var(--ink)">${race.best ? fmtTime(race.best) : '—'}</b>
            &nbsp;·&nbsp; drift score <b style="color:var(--ink)">${Math.round(race.drift.bank)}</b></p>`,
        buttons: [
          {label: 'RACE AGAIN', primary: true, onClick: () => location.reload()},
          {label: 'RESET', onClick: () => { location.reload(); }},
        ],
      }).open();
    }, 1600);
  }

  // ---- fixed step ------------------------------------------------------------------------------
  engine.onFixed((dt) => {
    const racing = race.phase === 'race' || race.phase === 'done';
    const driftEnabled = HAS_DRIFT;
    const fwd = racing && !race.finished && (input.down('KeyW') || input.down('ArrowUp')) ? 1 : 0;
    const back = (input.down('KeyS') || input.down('ArrowDown')) ? 1 : 0;
    const steer = ((input.down('KeyA') || input.down('ArrowLeft')) ? 1 : 0)
                - ((input.down('KeyD') || input.down('ArrowRight')) ? 1 : 0);
    vehicle.update(dt, {
      throttle: fwd, brake: back, steer,
      handbrake: driftEnabled && racing && input.down('Space'),
    });

    const s = track.sample(vehicle.position.x, vehicle.position.z);
    const absLat = Math.abs(s.lateral);
    const kmh = vehicle.speedKmh;

    // Grass: heavy scrub past the kerb.
    if (absLat > TRACK_HALF + KERB_W) {
      vehicle.velocity.multiplyScalar(Math.max(0, 1 - 1.3 * dt));
      if (kmh > 40 && Math.random() < dt * 14) {
        _v.set(vehicle.position.x, 0.2, vehicle.position.z);
        fx.dust(_v, {scale: 1.2});
      }
      race.drift.streak = 0;
    }

    // Barrier: bounce back in. If the car somehow ended up beyond the wall (two track sections run
    // close at the last corner, and the nearest-sample snap can flip the normal there), rejoin
    // rather than argue with geometry.
    if (absLat > GRASS_TO + 3) {
      rescue();
    } else if (absLat > GRASS_TO - 0.9) {
      const i = s.i;
      const t = track.tangents[i];
      const sign = Math.sign(s.lateral);
      const nx = -t.z * sign, nz = t.x * sign;     // normal pointing back onto the track
      const over = absLat - (GRASS_TO - 0.9);
      vehicle.position.x += nx * over;
      vehicle.position.z += nz * over;
      const impact = vehicle.deflect(nx, nz, 1.2);
      if (impact > 3) {
        engine.addShake(Math.min(0.45, impact * 0.03), 0.5);
        fx.sparks(_v.set(vehicle.position.x, 0.8, vehicle.position.z), _v2.set(nx, 0.4, nz));
        audio.impact('metal', {gain: Math.min(0.8, impact * 0.06)});
        race.drift.streak = 0;
      }
    }

    // Rival contact: a firm shoulder, not a crash.
    for (const r of rivals.rivals) {
      const dx = r.model.position.x - vehicle.position.x;
      const dz = r.model.position.z - vehicle.position.z;
      const d2 = dx * dx + dz * dz;
      if (d2 < 2.6 * 2.6 && d2 > 0.001) {
        const d = Math.sqrt(d2);
        const nx = -dx / d, nz = -dz / d;
        vehicle.position.x += nx * (2.6 - d) * 0.6;
        vehicle.position.z += nz * (2.6 - d) * 0.6;
        vehicle.deflect(nx, nz, 1.1);
        r.v *= 0.96;
        engine.addShake(0.12, 0.3);
        audio.impact('metal', {gain: 0.35});
      }
    }

    if (!racing || race.finished) { race.lastRel = ((s.s % L) + L) % L; return; }

    // Lap + checkpoint accounting.
    const rel = ((s.s % L) + L) % L;
    if (crossed(race.lastRel, rel, cp1)) race.cpMask |= 1;
    if (crossed(race.lastRel, rel, cp2) && (race.cpMask & 1)) race.cpMask |= 2;
    if (crossed(race.lastRel, rel, track.startArc)) {
      if (race.cpMask === 3) {
        const lapTime = race.time - race.lapStart;
        if (HAS_BEST_LAP) {
          if (!race.best || lapTime < race.best) {
            race.best = lapTime;
            hud.toast(`best lap <b>${fmtTime(lapTime)}</b>`);
            audio.ui('confirm', {gain: 0.4});
          } else {
            audio.pickup({gain: 0.35});
          }
        } else {
          audio.pickup({gain: 0.35});
        }
        race.lap++;
        race.lapStart = race.time;
        race.cpMask = 0;
        if (race.lap > LAPS) finishRace();
        else hud.banner(race.lap === LAPS ? 'FINAL LAP' : `LAP ${race.lap}`,
                        {ttl: 1600, color: race.lap === LAPS ? '#ffd166' : '#7fd0ff'});
      }
      race.cpMask = 0;
    }
    race.lastRel = rel;

    // Drift scoring. `vehicle.slip` cannot be the signal — this velocity-follows-heading model
    // never develops a real slip angle at speed (measured: 0.01 at full lock + handbrake at
    // 214 km/h). What *is* measurable is commitment: handbrake + meaningful lock + speed, or the
    // genuine low-speed slides the slip value does catch.
    const d = race.drift;
    d.combo = 1;
    if (HAS_DRIFT) {
      const committed = input.down('Space') && Math.abs(steer) > 0.3 && kmh > 50;
      const drifting = (committed || vehicle.slip > 0.5) && kmh > 50 && absLat < TRACK_HALF + KERB_W;
      if (drifting) {
        d.streak += dt;
        d.cooldown = 0.7;
        const combo = 1 + Math.min(3, d.streak * 0.4);
        d.score += dt * kmh * 0.055 * combo;
        d.active = true;
        d.combo = combo;
      } else if (d.active) {
        d.cooldown -= dt;
        if (d.cooldown <= 0) {
          if (d.score > 250) hud.toast(`drift <b>+${Math.round(d.score)}</b>`);
          d.bank += d.score;
          d.score = 0;
          d.streak = 0;
          d.active = false;
          d.combo = 1;
        }
      }
    } else {
      d.score = 0;
      d.bank = 0;
      d.streak = 0;
      d.cooldown = 0;
      d.active = false;
    }
  });

  // ---- per-frame -------------------------------------------------------------------------------
  engine.onUpdate((dt) => {
    race.elapsed += dt;
    ensureLoops();

    // Start sequence: wait on the grid (slow orbit camera) until the player asks for the lights.
    race.phaseT += dt;
    if (race.phase === 'grid') {
      hud.setCountdown('<span class="ax-press">press <b>W</b> when ready</span>');
      if (!MANUAL_START || input.down('KeyW') || input.down('ArrowUp')) {
        race.phase = 'lights';
        race.phaseT = 0;
        race.lightCount = 0;
        hud.setCountdown('');
        music?.setMood('tension');
      }
    } else if (race.phase === 'lights') {
      const want = Math.min(5, 1 + Math.floor(race.phaseT / 0.8));
      if (want > race.lightCount) {
        race.lightCount = want;
        for (let i = 0; i < 5; i++) {
          track.startLights[i].emissiveIntensity = i < want ? 3.4 : 0;
        }
        audio.ui('countdown', {gain: 0.3});
        hud.setCountdown(`<span class="ax-lights">${'●'.repeat(want)}${'○'.repeat(5 - want)}</span>`);
      }
      if (race.phaseT > 0.8 * 5 + 0.9) {
        race.phase = 'race';
        race.phaseT = 0;
        race.time = 0;
        race.lapStart = 0;
        for (const m of track.startLights) {
          m.emissive.setHex(0x22ff66);
          m.emissiveIntensity = 3.4;
        }
        hud.setCountdown('<span class="ax-go">GO</span>');
        audio.ui('confirm', {gain: 0.5});
        music?.setMood('chase');
        setTimeout(() => {
          for (const m of track.startLights) m.emissiveIntensity = 0;
          hud.setCountdown('');
        }, 1800);
      }
    } else if (race.phase === 'race' && !race.finished) {
      race.time += dt;
    }

    if (input.pressed('KeyR') && race.phase === 'race') rescue();
    if (vehicle.health <= 0) rescue();

    // Rivals.
    const rel = race.lastRel;
    rivals.update(dt, race.phase === 'race' || race.phase === 'done',
      {s: rel, lap: race.lap}, race.time);

    // Position: compare total arc.
    const playerTotal = race.lap * L + rel;
    let ahead = 0;
    for (const r of rivals.rivals) if (r.totalArc > playerTotal) ahead++;
    race.position = 1 + ahead;

    // Audio.
    if (engineLoop) {
      engineLoop.setRPM(vehicle.rpm);
      engineLoop.setLoad(input.down('KeyW') ? 1 : 0.15);
      skidLoop.setIntensity(vehicle.slip * (vehicle.speedKmh > 25 ? 1 : 0));
      windLoop.setIntensity(Math.min(1, vehicle.speedKmh / 260));
    }
    _fwd.set(-Math.sin(vehicle.rotationY), 0, -Math.cos(vehicle.rotationY));
    audio.setListener(vehicle.position, _fwd);

    fx.update(dt);
    engine.followShadow(vehicle.position);
    sky.update(dt, 0.0006);

    // HUD.
    hud.setRace({position: race.position, total: 8, lap: race.lap, laps: LAPS});
    hud.setTimes({
      race: race.time,
      lap: race.phase === 'race' ? race.time - race.lapStart : 0,
      best: race.best,
    });
    hud.setVehicle(vehicle);
    hud.setDrift(HAS_DRIFT ? race.drift.score + race.drift.bank : 0,
                 HAS_DRIFT ? (race.drift.combo ?? 1) : 1,
                 HAS_DRIFT && race.drift.active);
    hud.update(vehicle.position);

    publishState();
  });

  // ---- chase camera (plus a slow grid-orbit before the lights) ---------------------------------
  const camPos = new THREE.Vector3();
  let camInit = false;
  engine.onLateUpdate((dt) => {
    const cam = engine.camera;
    if (race.phase === 'grid' || race.phase === 'lights') {
      // Cinematic orbit around the grid while everyone waits on the lights.
      const a = race.elapsed * 0.28;
      _v.set(
        vehicle.position.x + Math.sin(a) * 8.5,
        2.6 + Math.sin(race.elapsed * 0.5) * 0.4,
        vehicle.position.z + Math.cos(a) * 8.5);
      camPos.lerp(_v, camInit ? 1 - Math.exp(-3 * dt) : 1);
      camInit = true;
      cam.position.copy(camPos);
      cam.lookAt(vehicle.position.x, 1.1, vehicle.position.z);
      return;
    }
    const speedK = Math.min(1, vehicle.speedKmh / 240);
    const dist = 6.6 + speedK * 2.8;
    const height = 2.6 + speedK * 0.4;
    const yaw = vehicle.rotationY;
    _v.set(
      vehicle.position.x + Math.sin(yaw) * dist,
      vehicle.position.y + height,
      vehicle.position.z + Math.cos(yaw) * dist);
    if (!camInit) { camPos.copy(_v); camInit = true; }
    camPos.lerp(_v, 1 - Math.exp(-6.5 * dt));
    cam.position.copy(camPos);
    _v2.set(
      vehicle.position.x - Math.sin(yaw) * 5 * speedK,
      vehicle.position.y + 1.0,
      vehicle.position.z - Math.cos(yaw) * 5 * speedK);
    cam.lookAt(_v2);
    const wantFov = BASE_FOV + speedK * 16;
    if (Math.abs(cam.fov - wantFov) > 0.25) {
      cam.fov += (wantFov - cam.fov) * Math.min(1, 4 * dt);
      cam.updateProjectionMatrix();
    }
  });

  function publishState() {
    const state = {
      game: 'apex_circuit',
      time: +race.elapsed.toFixed(2),
      phase: race.phase,
      countdown_lights: race.phase === 'lights' ? race.lightCount : (race.phase === 'grid' ? 0 : 5),
      started: race.phase === 'race' || race.phase === 'done',
      race_over: race.finished,
      race_time: +race.time.toFixed(2),
      player_x: +vehicle.position.x.toFixed(2),
      player_z: +vehicle.position.z.toFixed(2),
      speed_kmh: Math.round(vehicle.speedKmh),
      lap: race.lap,
      total_laps: LAPS,
      checkpoint_mask: race.cpMask,
      race_position: race.position,
      rivals_total: RIVAL_SPECS.length,
      car_health: Math.round(vehicle.health),
    };
    if (HAS_DRIFT) {
      state.drift_live_score = Math.round(race.drift.score);
      state.drift_bank = Math.round(race.drift.bank);
      state.drift_combo = +((race.drift.combo ?? 1)).toFixed(2);
      state.drift_active = race.drift.active;
    }
    if (HAS_BEST_LAP) {
      state.best_lap = race.best ? +race.best.toFixed(2) : 0;
    }
    window.__arena_state = state;
  }

  window.__game = {engine, track, rivals, vehicle, race, sky};

  loading.setProgress(1, 'grid is set');
  await loading.done();
  hud.toast('<b>WASD</b> drive · <b>Space</b> drift · hold for the lights', {ttl: 5000, big: true});
  engine.start();
}

function fmtTime(t) {
  if (!t || t < 0) t = 0;
  const m = Math.floor(t / 60);
  const s = t - m * 60;
  return `${m}:${s < 10 ? '0' : ''}${s.toFixed(2)}`;
}

function shortLabel(url) {
  const m = /([^/]+)\/[^/]+$/.exec(String(url));
  return (m ? m[1] : String(url)).replace(/[_-]/g, ' ').slice(0, 34);
}

boot().catch((err) => {
  console.error('[apex] boot failed', err);
  document.body.insertAdjacentHTML('beforeend',
    `<div style="position:fixed;inset:0;display:grid;place-items:center;background:#0a0c10;
       color:#ff8f8f;font:14px/1.6 ui-monospace,monospace;padding:40px;white-space:pre-wrap">
       Apex Circuit failed to start:\n${String(err?.stack ?? err)}</div>`);
});
