# Asset pool — verified inventory

Everything here is on disk already. **Do not download anything new**, and do not guess at clip or
node names: they were extracted from the GLB JSON chunks and they are not what you would expect
(`xbot` is lowercase, `robot` says `Walking` not `Walk`). A wrong clip name fails silently — the
mesh just stands still — so copy them from this table.

## Characters (animated, skinned)

| File | Clips | Notes |
|---|---|---|
| `/assets/gta5_city/assets/soldier.glb` | `Idle` `Walk` `Run` `TPose` | 2.1 MB. The best fit for armed humans — player hands, bots, police. Skip `TPose`. |
| `/assets/gta5_city/assets/xbot.glb` | `idle` `run` `walk` `agree` `headShake` `sad_pose` `sneak_pose` | 2.8 MB, **lowercase**. Untextured grey — good as a pedestrian when tinted per-instance. |
| `/assets/gta5_city/assets/robot.glb` | `Idle` `Walking` `Running` `Jump` `Punch` `Death` `Dance` `Sitting` `Standing` `Wave` `Yes` `No` `ThumbsUp` `WalkJump` | 456 KB and 14 clips — by far the richest. `Death` and `Punch` exist, which no other model has. |
| `/assets/underwater_explorer/assets/fox.glb` | `Survey` `Walk` `Run` | 160 KB. Wildlife / stray dogs. |
| `/assets/_shared/assets/cesium_man.glb` | 1 unnamed clip | 428 KB. Reference only; prefer the above. |

Clips are exposed as `gltf.clips[name]`, so `mixer.clipAction(gltf.clips.Walk)`. Every call to
`AssetKit.gltf()` returns an independent `SkeletonUtils.clone`, so 40 bots off one file animate
independently — that is what the API is for.

## Vehicles

| File | Wheel nodes | Notes |
|---|---|---|
| `/assets/gta5_city/assets/ferrari.glb` | `wheel_fl` `wheel_fr` `wheel_rl` `wheel_rr` (each holding `rim_*` + `tire` + `brake`) | 1.6 MB, 58 nodes, properly separated wheels — spin all four, steer the front two. Also has `steering_wheel` worth rotating in a cockpit view. Duplicate at `/assets/racing_time_trial/assets/ferrari.glb`. |
| `/assets/gta5_city/assets/truck.glb` | `Wheels`, `Wheels.001` (+ a `Wheels` clip) | 364 KB, 6 nodes, low-poly. Ideal for traffic — cheap enough to instance dozens. |

`Vehicle` discovers these by name; `vehicle.wheels` is `[]` if a model exposes none, so a game must
tolerate that (the truck's two grouped wheel nodes are not four).

The ferrari's materials are named, which is free variety — clone the GLB, find the material called
`Body_Color` and set a new `.color` per traffic car instead of shipping five models. The full list:
`Body_Color` `Ferrari_Yellow` `_0098_DodgerBlue` `Carbon_Fiber` `Tires` `metal_chrome` `Glass_Gray`
`Taillight_Glass` `Projector_Glass` `Turn_Signal_LED` `Leather` `Leather_red` `Interior_dark`
`Interior_light` `Carpet` `plastic_gray` `metal_gray`. Give `Body_Color` a `clearcoat` of 1 and the
paint reads as automotive rather than plastic; `Taillight_Glass` and `Turn_Signal_LED` take
`emissive` for working brake lights and indicators.

## Static geometry

| File | Use |
|---|---|
| `/games/assets/models/collision-world.glb` | 92 KB, MIT (three.js examples). The canonical `Octree` test level — ramps, stairs, walls. Good for a shooter's interior block and for smoke-testing `WorldCollider`. |
| `/assets/dungeon_crawler/assets/dungeon.glb` | 7.6 MB corridor set. |
| `/assets/underwater_explorer/assets/{damaged_helmet,lantern,pool}.glb` | Props. `damaged_helmet` is the classic PBR showcase — nice as a loot/objective object. |

## Textures — Poly Haven, CC0 1.0

`/games/assets/textures/<slug>/{diff,nor_gl,arm}.jpg`, 1k JPG. Load with
`assets.pbr('/games/assets/textures/<slug>', {repeat: [n, n]})` — one call, one material, all five
maps wired. `arm` is AO(R)/Roughness(G)/Metalness(B), exactly the channels three.js samples.

- **Roads / ground:** `aerial_asphalt_01` `asphalt_02` `pavement_02` `concrete_floor_worn_001`
- **Walls:** `concrete_wall_008` `painted_plaster_wall` `brick_wall_10`
- **Cover / industrial:** `container_side` (shipping containers — the shooter's cover props)
  `rusty_corrugated_iron` `metal_plate`
- **Terrain:** `aerial_grass_rock` `dirt_floor` `gravel_floor` `coast_sand_rocks_02`

## HDRI — Poly Haven, CC0 1.0

`/games/assets/hdri/<name>_1k.hdr`, load with `assets.hdri(url, {scene, background: false})` and
hand the PMREM result to `SkySystem` as `envMap` — the procedural sky stays the visible background
while the HDRI does reflections.

| File | Mood |
|---|---|
| `kloofendal_43d_clear_puresky_1k.hdr` | Bright clear midday. Default. |
| `venice_sunset_1k.hdr` | Golden hour. |
| `industrial_sunset_02_puresky_1k.hdr` | Hazy dusk, warm. |
| `dikhololo_night_1k.hdr` | Night. |

## Audio

There are no audio files and there should not be. `AudioKit` synthesises everything with WebAudio —
no licences, no download, works offline.

Full licence text and provenance: `/games/assets/manifest.json` and `ASSETS.md`.
