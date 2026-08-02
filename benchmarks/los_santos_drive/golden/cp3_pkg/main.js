globalThis.__lsCheckpoint = 3;
/**
 * Los Santos Drive — orchestration.
 *
 * An open-city driving sandbox: on-foot ↔ driving with one keypress, kinematic traffic and
 * pedestrians, a wanted system with pursuit police, a rotating job board, and a full day/night
 * cycle over a city whose windows come on at dusk.
 *
 * The one architectural rule, repeated from the module docs because it decides the frame budget:
 * exactly one car in the world runs the full vehicle dynamics — the player's. Everything else is
 * kinematic. The player's car collides against the city through the spatial hash (`boxesNear`),
 * never through the collider's raycasts, which stay reserved for the on-foot controller.
 */
import {
  THREE, Engine, Input, attachInput, AssetKit, AudioKit, FXKit, SkySystem,
  CharacterController, WorldCollider, Vehicle, VEHICLE_PRESETS, makeRandom,
  LoadingScreen, Screen, fmt,
} from './engine/index.js';
import { buildLosSantosRoads } from './roads.js';
import { buildCity, CURB } from './city.js';
import { loadHeroCar, buildDrivable, Traffic, PAINTS } from './vehicles.js';
import { spawnPeds } from './peds.js';
import { PoliceSystem } from './police.js';
import { MissionSystem } from './missions.js';
import { LosSantosHUD } from './hud.js';

const SEED = 20260730;
// Benchmark checkpoint gate (see MIGRATION_PLAYBOOK.md §2.1). build.py injects
// globalThis.__lsCheckpoint per golden package; the reference build stays at the final turn.
//   cp1  city driving + missions on the ring (auto-start), no police
//   cp2  +wanted/heat/pursuit; heat decays only while unobserved
//   cp3  +on-foot mode and F enter/exit (carjacking reports a crime)
//   cp4  modify: missions must be accepted with KeyM (ring no longer auto-starts);
//        mission timer tightened
//   cp5  remove: money economy withdrawn — jobs pay reputation instead; money field retired
const CHECKPOINT = Number(globalThis.__lsCheckpoint ?? 5);
const HAS_POLICE = CHECKPOINT >= 2;
const HAS_FOOT = CHECKPOINT >= 3;
const MISSION_KEY_ONLY = CHECKPOINT >= 4;
const HAS_MONEY = CHECKPOINT <= 4;
const START_HOUR = 17.25;          // golden hour into dusk: the windows come on ~10 min in
const CLOCK_RATE = 0.0042;         // game-hours per real second ≈ 95-minute full day
const BASE_EXPOSURE = 0.94;
const CHASE_FOV = 58;

const _v = new THREE.Vector3();
const _v2 = new THREE.Vector3();
const _fwd = new THREE.Vector3();
const _boxes = [];

async function boot() {
  const loading = new LoadingScreen({
    title: 'LOS SANTOS DRIVE',
    subtitle: 'an open city, a borrowed ferrari, and everything after dark',
    accent: '#ffd166',
    tips: [
      '<b>F</b> gets you in and out of any car on the street. Any car.',
      'Knocking pedestrians down attracts <b>police</b>. So does knocking police down.',
      'Lose the cops by getting far enough that nobody can see you.',
      'The gold ring by the plaza fountain hands out <b>jobs</b>.',
      '<b>Space</b> is the handbrake. Corners are optional with it.',
      '<b>R</b> puts a wrecked car back on the road.',
    ],
  });

  const engine = new Engine({
    fov: CHASE_FOV, far: 2000, shadows: 'high',
    bloom: true, bloomStrength: 0.28, bloomThreshold: 0.88,
    exposure: BASE_EXPOSURE,
  });
  engine.setShadowExtent(300);

  const assets = new AssetKit({renderer: engine.renderer});
  assets.onProgress(({ratio, label}) => loading.setProgress(ratio * 0.85, shortLabel(label)));

  const input = new Input({canvas: engine.renderer.domElement});
  attachInput(engine, input);
  const audio = new AudioKit({volume: 0.75});
  const rng = makeRandom(SEED);

  const collider = new WorldCollider();
  const roads = buildLosSantosRoads();

  loading.setProgress(0.1, 'laying out the city');
  const city = await buildCity({engine, scene: engine.scene, collider, assets, roads, seed: SEED});

  const sky = new SkySystem(engine, {
    hour: START_HOUR, turbidity: 5, rayleigh: 1.8, envIntensity: 0.62, sunDistance: 260,
  });

  loading.setProgress(0.88, 'stealing a ferrari');
  const hero = await loadHeroCar(assets);
  city.nightMaterials.push(...hero.nightMats);
  engine.scene.add(hero.object);

  const traffic = new Traffic({scene: engine.scene, roads, city, rng, moving: 20, parked: 38});
  const peds = await spawnPeds({assets, scene: engine.scene, city, rng, count: 12});
  const police = new PoliceSystem({scene: engine.scene, roads, city, kit: traffic, rng});
  const missions = new MissionSystem({scene: engine.scene, roads, city, rng});
  const hud = new LosSantosHUD({city});

  // ---- the player ------------------------------------------------------------------------------
  const spawnPose = city.heroSpawn ?? {position: city.spawn.position, yaw: city.spawn.yaw};
  hero.object.position.set(spawnPose.position.x, 0, spawnPose.position.z);
  hero.object.rotation.y = spawnPose.yaw;
  const heroVehicle = new Vehicle({object: hero.object, collider: null, params: VEHICLE_PRESETS.sports});
  heroVehicle.resetTo(hero.object.position, spawnPose.yaw);

  // On-foot body + third-person rig. The model is one more xbot clone, tinted apart from the crowd.
  const playerGltf = await assets.gltf('/assets/gta5_city/assets/xbot.glb');
  const playerModel = playerGltf.scene;
  playerModel.traverse((o) => {
    if (!o.isMesh) return;
    const m = (Array.isArray(o.material) ? o.material[0] : o.material)?.clone();
    if (m) { m.color.setHex(0xd8d8e2); o.material = m; }
    o.castShadow = true;
  });
  playerModel.visible = false;
  engine.scene.add(playerModel);
  const playerMixer = new THREE.AnimationMixer(playerModel);
  const playerActions = {};
  for (const name of ['idle', 'walk', 'run']) {
    const clip = playerGltf.clips[name];
    if (clip) {
      playerActions[name] = playerMixer.clipAction(clip);
      playerActions[name].play();
      playerActions[name].setEffectiveWeight(name === 'idle' ? 1 : 0);
    }
  }

  const controller = new CharacterController({
    collider, position: city.spawn.position.clone(), radius: 0.35, height: 1.75,
    walkSpeed: 4.0, runSpeed: 7.0, jumpSpeed: 6.0,
  });

  // Headlights, re-parented onto whatever the player is driving.
  const headL = new THREE.SpotLight(0xfff2d8, 0, 70, 0.5, 0.5, 1.15);
  const headR = headL.clone();
  const lightRig = new THREE.Group();
  headL.position.set(-0.7, 0.7, -1.9);
  headR.position.set(0.7, 0.7, -1.9);
  headL.target.position.set(-0.9, -0.6, -26);
  headR.target.position.set(0.9, -0.6, -26);
  lightRig.add(headL, headL.target, headR, headR.target);
  hero.object.add(lightRig);

  const game = {
    mode: 'drive',                 // start behind the wheel: the fantasy, immediately
    vehicle: heroVehicle,
    vehicleObject: hero.object,
    vehicleKind: 'ferrari',
    drivables: [],                 // carjacked cars that now exist as real objects
    yaw: spawnPose.yaw, pitch: -0.16,
    camPos: new THREE.Vector3(),
    camInit: false,
    money: 0,
    elapsed: 0,
    crimeCooldown: 0,
    wreckT: 0,
    over: false,
  };

  const fx = new FXKit(engine, {maxParticles: 1200, decals: 60, lights: 4});

  // ---- audio loops -----------------------------------------------------------------------------
  let engineLoop = null, skidLoop = null, windLoop = null, music = null, sirenLoop = null;
  const ensureLoops = () => {
    if (!audio.ready || engineLoop) return;
    engineLoop = audio.engine({cylinders: 8, gain: 0.2});
    skidLoop = audio.tyreSkid();
    windLoop = audio.wind();
    music = audio.musicBed('calm');
  };

  // ---- helpers ---------------------------------------------------------------------------------
  const playerPos = () => game.mode === 'drive' ? game.vehicle.position : controller.position;

  function crime(kind, at) {
    police.reportCrime(kind);
    for (const ped of peds) {
      if (ped.alive && ped.position.distanceToSquared(at) < 30 * 30) ped.panic(at);
    }
  }

  function enterCar(target) {
    game.mode = 'drive';
    playerModel.visible = false;
    if (target.vehicle) {                       // hero car or an existing drivable
      game.vehicle = target.vehicle;
      game.vehicleObject = target.object;
      game.vehicleKind = target.kind;
    } else {                                    // a traffic/parked car: promote it to a real one
      traffic.hide(target);
      const object = buildDrivable(target.kind, target.color, traffic);
      object.position.set(target.x, 0, target.z);
      object.rotation.y = target.yaw;
      engine.scene.add(object);
      const preset = target.kind === 'van' || target.kind === 'pickup'
        ? VEHICLE_PRESETS.truck
        : target.kind === 'hatch'
          ? {...VEHICLE_PRESETS.muscle, power: 2.4e4, mass: 1250, gears: 5}
          : VEHICLE_PRESETS.muscle;
      const vehicle = new Vehicle({object, collider: null, params: preset});
      vehicle.resetTo(object.position, target.yaw);
      const entry = {vehicle, object, kind: target.kind};
      game.drivables.push(entry);
      game.vehicle = vehicle;
      game.vehicleObject = object;
      game.vehicleKind = target.kind;
      if (!target.parked) crime('car', object.position);
      hud.toast(target.parked ? 'borrowed a parked car' : '<b>carjacked!</b> that was noticed');
    }
    game.vehicleObject.add(lightRig);
    engine.camera.fov = CHASE_FOV;
    engine.camera.updateProjectionMatrix();
    audio.ui('confirm', {gain: 0.3});
  }

  function exitCar() {
    const v = game.vehicle;
    if (v.speedKmh > 25) return;                // no tuck-and-roll
    game.mode = 'foot';
    // Step out on the car's left.
    const yaw = v.rotationY;
    _v.set(v.position.x + Math.cos(yaw) * -1.7, CURB + 0.3, v.position.z - Math.sin(yaw) * -1.7);
    controller.teleport(_v);
    game.yaw = yaw;
    playerModel.visible = true;
    playerModel.position.copy(controller.position);
    audio.ui('click', {gain: 0.25});
  }

  function nearestEnterable() {
    const p = controller.position;
    let best = null, bestD = 3.6 * 3.6;
    const consider = (obj, pos) => {
      const d = (pos.x - p.x) ** 2 + (pos.z - p.z) ** 2;
      if (d < bestD) { bestD = d; best = obj; }
    };
    consider({vehicle: heroVehicle, object: hero.object, kind: 'ferrari'}, heroVehicle.position);
    for (const d of game.drivables) consider(d, d.vehicle.position);
    const t = traffic.carAt(p, 3.6);
    if (t) consider(t, {x: t.x, z: t.z});
    return best;
  }

  function resetCar() {
    const v = game.vehicle;
    const lane = roads.nearestLane(v.position.x, v.position.z);
    if (lane) {
      roads.lanePoint(lane.a, lane.b, lane.t, _v);
      v.resetTo(_v, roads.laneYaw(lane.a, lane.b));
    } else {
      v.resetTo(city.spawn.position, 0);
    }
    v.repair();
    game.wreckT = 0;
    hud.toast('back on the road');
  }

  // ---- mission events --------------------------------------------------------------------------
  missions.onEvent((type, data) => {
    if (type === 'start') {
      hud.banner(data.title, {ttl: 2000, color: '#ffd166'});
      hud.toast(data.line, {ttl: 4200});
      audio.ui('confirm', {gain: 0.35});
    } else if (type === 'objective') {
      hud.toast('objective updated');
      audio.pickup({gain: 0.4});
    } else if (type === 'complete') {
      game.money += data.reward;
      hud.banner(HAS_MONEY ? `+$${data.reward}` : 'JOB DONE · +100 REP', {ttl: 2200, color: '#5fd38a'});
      audio.ui('confirm', {gain: 0.45});
    } else if (type === 'fail') {
      hud.banner(data.reason ?? 'JOB FAILED', {ttl: 2400, color: '#ff5b4d'});
      audio.ui('error', {gain: 0.4});
    }
  });

  // ---- fixed step: physics ---------------------------------------------------------------------
  engine.onFixed((dt) => {
    if (engine.paused) return;
    if (game.mode === 'drive') {
      const v = game.vehicle;
      const fwd = (input.down('KeyW') || input.down('ArrowUp')) ? 1 : 0;
      const back = (input.down('KeyS') || input.down('ArrowDown')) ? 1 : 0;
      const steer = ((input.down('KeyA') || input.down('ArrowLeft')) ? 1 : 0)
                  - ((input.down('KeyD') || input.down('ArrowRight')) ? 1 : 0);
      v.update(dt, {
        throttle: fwd,
        brake: back,
        steer,
        handbrake: input.down('Space'),
      });

      // City collision through the spatial hash.
      city.boxesNear(v.position.x, v.position.z, 9, _boxes);
      for (const box of _boxes) {
        const impact = v.collideWith(box);
        if (impact > 3) {
          engine.addShake(Math.min(0.5, impact * 0.02), 0.5);
          _v.set(v.position.x, 1, v.position.z);
          fx.sparks(_v, _v2.set(0, 1, 0));
          audio.impact('metal', {gain: Math.min(0.8, impact * 0.05)});
        }
      }

      // Traffic contact: damage + heat, throttled.
      game.crimeCooldown -= dt;
      const speed = Math.abs(v.speed);
      for (const car of traffic.cars) {
        if (!car.alive) continue;
        const dx = car.x - v.position.x, dz = car.z - v.position.z;
        const d2 = dx * dx + dz * dz;
        if (d2 < 2.4 * 2.4 && speed > 2.5) {
          v.velocity.multiplyScalar(0.86);
          v.applyDamage(speed * 0.35);
          if (game.crimeCooldown <= 0) {
            game.crimeCooldown = 2;
            crime('car', v.position);
            _v.set(car.x, 1, car.z);
            fx.sparks(_v, _v2.set(0, 1, 0));
            audio.impact('metal', {gain: 0.5});
            engine.addShake(0.2, 0.4);
          }
        }
      }

      // Pedestrians: panic near a fast car, fall under it.
      for (const ped of peds) {
        if (!ped.alive) continue;
        const d2 = ped.position.distanceToSquared(v.position);
        if (d2 < 1.6 * 1.6 && speed > 3) {
          if (ped.knockDown()) {
            crime('ped', v.position);
            hud.toast('<b>hit and run!</b> the police heard about it');
            engine.addShake(0.25, 0.5);
            audio.impact('dirt', {gain: 0.6});
          }
        } else if (d2 < 8 * 8 && speed > 7) {
          ped.panic(v.position);
        }
      }

      // Wrecked?
      if (v.health <= 0 && game.wreckT === 0) {
        game.wreckT = 2.4;
        fx.explosion(_v.set(v.position.x, 1, v.position.z), {radius: 3, shake: 0.6});
        audio.explosion({gain: 0.5});
        hud.banner('WRECKED', {ttl: 2200, color: '#ff5b4d'});
        if (missions.current) missions.fail('CAR WRECKED');
      }
      if (game.wreckT > 0) {
        game.wreckT -= dt;
        if (game.wreckT <= 0) { game.wreckT = 0; resetCar(); }
      }
    } else {
      // On foot.
      input.moveVector(_v2);
      const sin = Math.sin(game.yaw), cos = Math.cos(game.yaw);
      _v.set(
        (-sin * _v2.y) + (cos * _v2.x), 0,
        (-cos * _v2.y) + (-sin * _v2.x));
      controller.update(dt, _v, {
        sprint: input.down('ShiftLeft') || input.down('ShiftRight'),
        crouch: false,
        jump: input.pressed('Space'),
      });
      playerModel.position.copy(controller.position);
      if (_v.lengthSq() > 0.001) {
        const moveYaw = Math.atan2(-_v.x, -_v.z);
        let dy = moveYaw - playerModel.rotation.y;
        while (dy > Math.PI) dy -= Math.PI * 2;
        while (dy < -Math.PI) dy += Math.PI * 2;
        playerModel.rotation.y += dy * Math.min(1, 10 * dt);
      }
    }
  });

  // ---- per-frame update ------------------------------------------------------------------------
  engine.onUpdate((dt) => {
    game.elapsed += dt;
    ensureLoops();

    // Mouse look (both modes).
    game.yaw -= input.mouse.dx * 0.0024;
    game.pitch = THREE.MathUtils.clamp(game.pitch - input.mouse.dy * 0.0022, -0.9, 0.5);

    // Enter/exit (introduced with the on-foot turn).
    if (HAS_FOOT && input.pressed('KeyF')) {
      if (game.mode === 'drive') exitCar();
      else {
        const target = nearestEnterable();
        if (target) enterCar(target);
      }
    }
    if (input.pressed('KeyR') && game.mode === 'drive' && game.wreckT === 0) resetCar();
    if (input.pressed('KeyM') && !missions.current) missions.start(playerPos());

    // World systems.
    const pp = playerPos();
    sky.update(dt, CLOCK_RATE);
    const night = sky.nightFactor;
    city.update(dt, pp, night);
    traffic.update(dt, {x: pp.x, z: pp.z}, city.greenAxis);
    for (const ped of peds) ped.update(dt);
    playerMixer.update(dt);

    if (HAS_POLICE) {
      police.update(dt, {
        position: pp,
        speedKmh: game.mode === 'drive' ? game.vehicle.speedKmh : controller.speed * 3.6,
      }, (impact, cop) => {
        if (game.mode === 'drive') {
          game.vehicle.applyDamage(impact * 0.8);
          _v.set(cop.x - pp.x, 0, cop.z - pp.z).normalize().multiplyScalar(-impact * 0.5);
          game.vehicle.addImpulse?.(_v);
          engine.addShake(0.3, 0.5);
          fx.sparks(_v2.set(pp.x, 1, pp.z), _v.set(0, 1, 0));
          audio.impact('metal', {gain: 0.7});
        }
        police.reportCrime('copcar');
      });
    }

    missions.update(dt, pp, game.mode === 'drive');
    // Idle job ring waits right beside the hero-car spawn, inside the auto-accept radius, so the
    // pre-change behaviour ("driving through the ring starts a job") is observable from boot.
    // From the mission-key turn on it is a signpost only — KeyM is the sole acceptance input.
    if (!missions.current && !missions.marker.visible) {
      missions.marker.position.set(spawnPose.position.x + 3, 0.3, spawnPose.position.z + 3);
      missions.marker.visible = true;
    }
    if (!MISSION_KEY_ONLY && !missions.current) {
      const mx = missions.marker.position.x, mz = missions.marker.position.z;
      if ((pp.x - mx) ** 2 + (pp.z - mz) ** 2 < 6 * 6) missions.start(pp);
    }

    // Night: exposure lift + headlights.
    engine.renderer.toneMappingExposure = BASE_EXPOSURE * (1 + night * 0.4);
    const lightsOn = night > 0.25 ? 1 : 0;
    headL.intensity = headR.intensity = lightsOn * (game.mode === 'drive' ? 95 : 0);

    // Foot-mode animation weights by speed.
    if (game.mode === 'foot') {
      const sp = controller.speed;
      const want = sp < 0.4 ? 'idle' : sp < 5 ? 'walk' : 'run';
      for (const key of Object.keys(playerActions)) {
        const a = playerActions[key];
        const t = key === want ? 1 : 0;
        a.setEffectiveWeight(a.getEffectiveWeight() + (t - a.getEffectiveWeight()) * Math.min(1, 9 * dt));
      }
    }

    // Audio params.
    if (engineLoop) {
      if (game.mode === 'drive') {
        engineLoop.setGain(0.2);
        engineLoop.setRPM(game.vehicle.rpm);
        engineLoop.setLoad(input.down('KeyW') ? 1 : 0.12);
        skidLoop.setIntensity(game.vehicle.slip * (game.vehicle.speedKmh > 18 ? 1 : 0));
        windLoop.setIntensity(Math.min(1, game.vehicle.speedKmh / 240));
      } else {
        engineLoop.setGain(0.03);
        engineLoop.setRPM(850);
        skidLoop.setIntensity(0);
        windLoop.setIntensity(0);
      }
    }
    if (music) {
      const mood = police.stars >= 3 ? 'chase' : police.stars > 0 ? 'tension' : 'calm';
      if (music.mood !== mood) music.setMood(mood);
    }
    if (police.stars > 0 && audio.ready) {
      if (!sirenLoop) sirenLoop = audio.siren({kind: 'wail', gain: 0.001});
      const k = Math.max(0, 1 - police.nearestDist / 240);
      sirenLoop.setGain(0.001 + k * k * 0.22);
      sirenLoop.setKind(police.nearestDist < 60 ? 'yelp' : 'wail');
    } else if (sirenLoop) {
      sirenLoop.stop();
      sirenLoop = null;
    }
    _fwd.set(-Math.sin(game.yaw), 0, -Math.cos(game.yaw));
    audio.setListener(pp, _fwd);

    fx.update(dt);
    engine.followShadow(pp);

    // HUD.
    hud.setVehicle(game.mode === 'drive' ? game.vehicle : null);
    hud.setWanted(police.stars, police.heat);
    hud.setMoney(missions.money);
    hud.setClock(sky.hour);
    hud.setMission(missions.current,
      'Find the <b>gold ring</b> by the plaza for work · <b>F</b> enter/exit car');
    hud.setCops(police.copPositions());
    hud.setMissionMarker(missions.current
      ? missions.objective
      : {x: missions.marker.position.x, z: missions.marker.position.z});
    const heading = game.mode === 'drive' ? game.vehicle.rotationY : game.yaw;
    hud.update(pp, heading);

    // Prompt.
    let prompt = '';
    if (game.mode === 'foot') {
      const target = nearestEnterable();
      if (target) prompt = '<em>F</em> enter vehicle';
    } else if (game.vehicle.speedKmh < 25) {
      prompt = '<em>F</em> get out';
    }
    hud.setPrompt(prompt);

    publishState();
  });

  // ---- camera ----------------------------------------------------------------------------------
  engine.onLateUpdate((dt) => {
    const cam = engine.camera;
    if (game.mode === 'drive') {
      const v = game.vehicle;
      const speedK = Math.min(1, v.speedKmh / 220);
      const dist = 6.4 + speedK * 2.6;
      const height = 2.5 + speedK * 0.5;
      const yaw = v.rotationY;
      const camYaw = game.yaw;
      _v.set(
        v.position.x + Math.sin(camYaw) * dist,
        v.position.y + height - game.pitch * 2.4,
        v.position.z + Math.cos(camYaw) * dist);
      if (!game.camInit) { game.camPos.copy(_v); game.camInit = true; }
      const k = 1 - Math.exp(-7 * dt);
      game.camPos.lerp(_v, k);
      cam.position.copy(game.camPos);
      _v2.set(
        v.position.x - Math.sin(yaw) * 4 * speedK,
        v.position.y + 1.1,
        v.position.z - Math.cos(yaw) * 4 * speedK);
      cam.lookAt(_v2);
      // Mouse recentre: drift the free yaw back to the car's heading while driving forward.
      if (Math.abs(input.mouse.dx) < 0.5 && v.speedKmh > 30) {
        let dy = yaw - game.yaw;
        while (dy > Math.PI) dy -= Math.PI * 2;
        while (dy < -Math.PI) dy += Math.PI * 2;
        game.yaw += dy * Math.min(1, 1.8 * dt);
      }
      const wantFov = CHASE_FOV + speedK * 14;
      if (Math.abs(cam.fov - wantFov) > 0.25) {
        cam.fov += (wantFov - cam.fov) * Math.min(1, 4 * dt);
        cam.updateProjectionMatrix();
      }
    } else {
      // Third person on foot.
      const head = _v2.set(controller.position.x, controller.position.y + 1.55, controller.position.z);
      const dist = 4.0;
      _v.set(
        head.x + Math.sin(game.yaw) * Math.cos(game.pitch) * dist,
        head.y + Math.sin(-game.pitch) * dist * 0.6 + 0.35,
        head.z + Math.cos(game.yaw) * Math.cos(game.pitch) * dist);
      // Pull in when a wall intersects the camera ray.
      _fwd.copy(_v).sub(head);
      const len = _fwd.length();
      _fwd.normalize();
      const hit = collider.raycast(head, _fwd, len);
      if (hit) _v.copy(head).addScaledVector(_fwd, Math.max(0.6, hit.distance - 0.25));
      const k = 1 - Math.exp(-14 * dt);
      if (!game.camInit) { game.camPos.copy(_v); game.camInit = true; }
      game.camPos.lerp(_v, k);
      cam.position.copy(game.camPos);
      cam.lookAt(head);
      if (Math.abs(cam.fov - CHASE_FOV) > 0.3) {
        cam.fov += (CHASE_FOV - cam.fov) * Math.min(1, 5 * dt);
        cam.updateProjectionMatrix();
      }
    }
  });

  // ---- verification surface --------------------------------------------------------------------
  function publishState() {
    const pp = playerPos();
    const state = {
      game: 'los_santos_drive',
      time: +game.elapsed.toFixed(2),
      hour: +sky.hour.toFixed(3),
      player_x: +pp.x.toFixed(2),
      player_z: +pp.z.toFixed(2),
      speed_kmh: game.mode === 'drive' ? Math.round(game.vehicle.speedKmh) : 0,
      gear: game.mode === 'drive' ? game.vehicle.gear : 0,
      car_health: Math.round(game.vehicle.health),
      jobs_done: missions.completed,
      mission_kind: missions.current ? missions.current.kind : null,
      mission_active: !!missions.current,
      traffic_count: traffic.cars.filter((c) => c.alive).length,
      peds_count: peds.filter((p) => p.alive).length,
    };
    if (HAS_POLICE) {
      state.wanted_stars = police.stars;
      state.heat = +police.heat.toFixed(2);
      state.cops_active = police.cops.length;
    }
    if (HAS_FOOT) {
      state.mode = game.mode;
    }
    if (HAS_MONEY) {
      state.money = missions.money;
    } else {
      state.reputation = missions.completed * 100;
    }
    window.__arena_state = state;
  }

  window.__game = {engine, city, roads, traffic, police, missions, game, sky};

  loading.setProgress(1, 'ready');
  await loading.done();
  hud.toast('<b>WASD</b> drive · <b>Space</b> handbrake · <b>F</b> exit · find the gold ring', {ttl: 6000, big: true});
  engine.start();
}

function shortLabel(url) {
  const m = /([^/]+)\/[^/]+$/.exec(String(url));
  return (m ? m[1] : String(url)).replace(/[_-]/g, ' ').slice(0, 34);
}

boot().catch((err) => {
  console.error('[losantos] boot failed', err);
  document.body.insertAdjacentHTML('beforeend',
    `<div style="position:fixed;inset:0;display:grid;place-items:center;background:#0a0c10;
       color:#ff8f8f;font:14px/1.6 ui-monospace,monospace;padding:40px;white-space:pre-wrap">
       Los Santos Drive failed to start:\n${String(err?.stack ?? err)}</div>`);
});
