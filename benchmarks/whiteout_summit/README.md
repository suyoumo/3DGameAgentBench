# Whiteout Summit

A package-local hard 3D change suite for the threejs-arena benchmark set. The game is a deterministic snow-mountain ascent with route-linked traversal, rope and anchor usage, gust bands, brace-mode ice climbing, whiteout storms, shelter mitigation, and a sampled summit ending.

The playable artifact is **`reference/index.html`**. Authoring happens in **`src/`**, and `tools/build.py` regenerates both the reference artifact and the checkpoint golden files.

## Package layout

```text
whiteout_summit/
├── README.md
├── suite.json
├── src/
│   ├── core.js
│   ├── world.js
│   ├── player.js
│   ├── weather.js
│   ├── objectives.js
│   ├── hud.js
│   ├── state.js
│   ├── main.js
│   └── style.css
├── reference/index.html
├── golden/cp1_index.html ... cp5_index.html
└── tools/
    ├── build.py
    └── verify.py
```

## Workflow

```sh
.venv/bin/python benchmarks/whiteout_summit/tools/build.py
.venv/bin/python benchmarks/whiteout_summit/tools/verify.py
```

`build.py` is the single source for the generated HTML outputs. Do not hand-edit `reference/index.html` or the golden checkpoint files.

## Runtime contract notes

- Keyboard listeners are attached to `window`, so the harness can drive the game without clicking first.
- Enter is the universal start gate. Before Enter, the world is frozen and the ascent has not begun.
- `window.__arena_state` is reassigned every frame as a fresh plain object. The c3-retired fields `jump_available` and `route_ribbon_visible` are present before c3 and absent from c3 onward.
- The package is deterministic: route geometry, hazard windows, storm timing, anchor point, shelter zone, and summit sample gating are fixed. No random number generation is used in gameplay.

## Checkpoint intent

- `cp1` is the baseline ascent with jump and route ribbon still active.
- `cp2` adds anchor placement, rope clipping, and gust-band traversal.
- `cp3` removes jump and route ribbon, replacing Space with brace mode on the ice face.
- `cp4` adds a fixed whiteout storm window plus shelter mitigation.
- `cp5` changes the summit ending so victory requires planting a weather mast and holding position until sampling reaches 100%.
