# threejs arena — the games

Three complete games on one shared engine, written for this repo's vendored **three.js r185**.
No build step, no bundler, no audio files: open the arcade and play.

```bash
python3 games/serve.py          # → http://localhost:8800/games/
```

| Game | Genre | One line |
|------|-------|----------|
| [`nightfall/`](nightfall/) | Battle royale | 16 operators, a coastal freight yard, a shrinking zone, and a sun that sets over the final circle. |
| [`losantos/`](losantos/) | Open city | A Ferrari, ~150 procedural buildings whose windows come on at dusk, traffic, pedestrians, jobs, and 1–5 star police pursuit. |
| [`apex-circuit/`](apex-circuit/) | Circuit racer | 3 laps vs 7 profile-driven rivals: five red lights, checkpoint-honest laps, drift combos. |

Every game passes the automated gate (`games/tools/check.py`): zero console errors, zero failed
requests, live draw-call counter, input-response assertion — plus screenshot review by eye,
which is where all the real defects were found.

```bash
.venv/bin/python games/tools/check.py /games/losantos/ --keys KeyW,KeyA,Space
```

## The engine (`games/engine/`, 10 modules)

| Module | What it owns |
|--------|--------------|
| `boot.js` | one import surface over vendored three.js + addons, DRACO path |
| `core.js` | render loop, fixed-step physics tick, bloom/vignette post chain, adaptive quality, screen shake, draw-call telemetry (`window.__arena_state`) |
| `input.js` | keyboard/mouse/pointer-lock/gamepad behind an action-binding layer; playable without pointer lock (that's what makes it testable headless) |
| `assets.js` | GLTF (cached masters, SkeletonUtils clones), PBR texture sets, HDRI → PMREM, canvas textures |
| `world.js` | Preetham sky driven by a clock hour — sun, hemisphere, fog tint, stars and sky-baked IBL move together; terrain + ground + scatter |
| `physics.js` | capsule character controller (step-up, coyote time), box collider world, **arcade vehicle dynamics** (slip-curve tyres, weight transfer, handbrake drift, 5 presets), hitscan helpers |
| `ai.js` | steering behaviours, nav grid, FSM, line-of-sight, cover pick, seeded RNG |
| `ui.js` | HUD panels/bars/killfeed/markers, radar & map minimap, loading screen, modal screens — all DOM, crisp at any DPI |
| `fx.js` | pooled particles: muzzle flash, tracers, impacts, decals, explosions, dust, weather |
| `audio.js` | **everything synthesised**: layered gunshots, an engine loop with real firing-order harmonics, tyre skid, sirens, wind, and a four-layer adaptive music bed |

### Design rules the games share

- **One source of truth per world.** Nightfall's yard, Los Santos' road graph and Apex's spline
  each feed geometry, AI, missions and the minimap from one structure, so they cannot disagree.
- **Full simulation only where the player feels it.** Exactly one car runs the vehicle sim —
  the player's. Traffic follows lanes, rivals follow speed profiles, police route on the graph.
- **Merge or instance everything static.** Los Santos draws its entire city in ~35 static calls;
  every traffic car in town goes through 16 InstancedMeshes.
- **Verify with pixels, not with `ok: true`.** The gate catches dead pages; screenshots caught
  the fish-eye FOV, the blown-out facades, the paper-lantern storefronts and the bloom veil.

## Assets

- Models reused from the repo pool (`benchmarks/gta5_city/assets/`): `ferrari.glb`,
  `soldier.glb`, `xbot.glb`, `truck.glb` (+ `robot.glb`, unused).
- Textures: 14 Poly Haven CC0 PBR sets + 4 HDRIs under `games/assets/` — see `games/ASSETS.md`.
- Audio: none on disk, by design.
