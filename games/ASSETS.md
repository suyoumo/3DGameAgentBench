# Assets and credits

Every third-party file in this arcade is CC0 or MIT. Nothing here requires attribution as a
condition of use — the credits below are given because the work deserves it.

## Poly Haven — CC0 1.0 Universal (public domain)

<https://polyhaven.com/> · <https://polyhaven.com/license>

Poly Haven releases its entire library into the public domain. 46 files, ~35 MB, downloaded by
`games/tools/fetch_assets.py` into `games/assets/`.

### HDRI environments (`games/assets/hdri/`, 1k Radiance)

| File | Author credit | Used by |
|---|---|---|
| `kloofendal_43d_clear_puresky_1k.hdr` | Poly Haven | Apex Circuit (clear midday) |
| `venice_sunset_1k.hdr` | Poly Haven | Los Santos Drive (golden hour default) |
| `industrial_sunset_02_puresky_1k.hdr` | Poly Haven | Los Santos Drive (hazy dusk) |
| `dikhololo_night_1k.hdr` | Poly Haven | Operation Nightfall (moonlit night) |

### PBR texture sets (`games/assets/textures/<slug>/`, 1k JPG)

Each set is three files — `diff` (albedo, sRGB), `nor_gl` (OpenGL-convention normal), `arm`
(ambient occlusion / roughness / metalness packed into R / G / B).

`aerial_asphalt_01` · `asphalt_02` · `pavement_02` · `concrete_floor_worn_001` ·
`concrete_wall_008` · `painted_plaster_wall` · `brick_wall_10` · `container_side` ·
`rusty_corrugated_iron` · `metal_plate` · `aerial_grass_rock` · `dirt_floor` · `gravel_floor` ·
`coast_sand_rocks_02`

## three.js — MIT

Copyright © 2010–2025 three.js authors · <https://github.com/mrdoob/three.js>

- **The library itself**, r185, vendored at `benchmarks/_shared/three/` (build + the full `jsm/`
  addon tree). The games use `Octree`, `Capsule`, `Sky`, `PointerLockControls`, `EffectComposer`,
  `UnrealBloomPass`, `SMAAPass`, `OutputPass`, `SkeletonUtils`, `RoundedBoxGeometry`, `ImprovedNoise`
  and the Draco decoder from it.
- **`games/assets/models/collision-world.glb`**, from `examples/models/gltf/`.

## Models reused from this repository's benchmark suites

These were already in `benchmarks/` for the eval tasks; the games reuse them rather than
re-downloading. Provenance is as recorded by the suites that introduced them — three.js example
assets and Khronos glTF-Sample-Models, all MIT or CC-BY.

| File | Origin |
|---|---|
| `ferrari.glb` | three.js `examples/models/gltf/ferrari.glb` |
| `truck.glb`, `soldier.glb`, `robot.glb`, `xbot.glb` | three.js example models |
| `fox.glb` | Khronos glTF-Sample-Models (CC0, PixelMannen) |
| `damaged_helmet.glb`, `lantern.glb`, `pool.glb` | Khronos glTF-Sample-Models |
| `dungeon.glb` | `benchmarks/dungeon_crawler/` |

See `games/assets/POOL.md` for the verified clip and node names in each file.

## Audio — none downloaded

There are no audio files in this project. Every gunshot, engine note, footstep, siren and music
layer is synthesised at runtime by `games/engine/audio.js` using WebAudio oscillators and
procedurally generated noise buffers. That is a deliberate choice: no licensing to track, nothing to
download, and it works with the network unplugged.

## Fonts

System stacks only (`-apple-system`, `Inter`, `system-ui`, and `ui-monospace`/`SF Mono` for
numerals). No webfonts are fetched.

## Regenerating

```
python3 games/tools/fetch_assets.py          # idempotent; skips what is already present
python3 games/tools/fetch_assets.py --jobs 8
```

The script writes `games/assets/manifest.json` recording every file, its source, its licence, and
its intended use — that file is the machine-readable version of this page.
