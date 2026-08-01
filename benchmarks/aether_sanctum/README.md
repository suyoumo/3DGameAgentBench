# AETHER SANCTUM — 归墟圣殿

A single-file Three.js action game for the arena harness: a warden ferries four
relics to four braziers on a floating ritual plaza while sentinels rise from the
stone. Every brazier lit turns the time of day — golden hour → ember fall →
blue hour → deep night — and escalates the pressure, until the Harbinger of the
Long Dark answers and victory brings first light.

The playable artifact is **`reference/index.html`** — one self-contained file,
no CDN, all assets served from the benchmark tree per the arena contract.

## Play it

```sh
.venv/bin/python benchmarks/aether_sanctum/tools/devserver.py        # --port, default 8899
# then open http://127.0.0.1:8899/
```

| input | action |
|---|---|
| WASD | move |
| mouse / Q E | look / yaw (R V pitch) |
| LMB / J | aether beam |
| RMB / K | light pulse (knockback + stagger — staggered enemies take 2.6× beam) |
| Shift | dash (i-frames) · hold to run |
| Space | leap |
| F (hold) | take a relic / pour it into a brazier |
| P | pause |

The loop: relics rest on the outer pedestal ring; braziers stand on the inner
ring. Carrying slows you. Lit ground is the only safe ground — inside a glow
zone the beam hits 2.15×, aether regenerates fast, and wounds mend. Light all
four and the boss comes; break it and the sun clears the cloud sea.

## How this repo slice is organised

```
aether_sanctum/
├── reference/index.html   ← BUILT artifact — never edit by hand
├── src/                   ← the source of truth, 12 ordered chunks
│   ├── core.js        config, PHASES (time-of-day table), G state, math kit
│   ├── textures.js    every texture is generated on a canvas at boot
│   ├── world.js       island, plaza, obelisk, colonnade, colliders, sky furniture
│   ├── look.js        renderer, sun/hemi/rim rig, sky, post chain + grade shader
│   ├── vfx.js         sparks, beams, rings, decals — pooled, additive
│   ├── enemy.js       sentinels + Harbinger, wave director, wound/ring look
│   ├── player.js      warden movement, camera (LOS march), combat, wisp fox
│   ├── objectives.js  relic ferry, braziers, phase advancement
│   ├── hud.js         DOM HUD, minimap, banners, victory/defeat cards
│   ├── audio.js       WebAudio synth — no audio files
│   ├── main.js        boot, system wiring, __arena_state publisher
│   └── style.css      HUD styles, damage overlays
└── tools/
    ├── build.py       concatenates src/* into reference/index.html
    ├── devserver.py   serves the repo the way the harness does (/assets/…)
    └── verify.py      real-browser check: --scenario boot|combat|tour|long
```

All chunks share **one module scope** — `core.js` declares what `player.js`
uses. Order is fixed in `build.py`.

### The edit loop

```sh
vim benchmarks/aether_sanctum/src/whatever.js
.venv/bin/python benchmarks/aether_sanctum/tools/build.py
.venv/bin/python benchmarks/aether_sanctum/tools/verify.py --scenario combat
cp benchmarks/aether_sanctum/reference/index.html benchmarks/aether_sanctum/golden/cp8_index.html
```

**The golden copy step is not optional.** `golden/cp8_index.html` is what the
mutation gate (`probe_longhorizon/mutation_gate.py --suite aether_sanctum`)
mutates to prove the suite's assertions can actually fail; a stale golden
quietly tests last week's game.

`verify.py` drives a real Chromium: boots the page, plays scripted input,
samples `window.__arena_state`, measures frame times, and drops screenshots
into `shots/<scenario>/`. `--scenario long` runs a passive 45 s soak (the
bot dies on schedule — that is the point: `hits_taken` must rise unattended).

## Contract notes (things that will bite)

- `window.__arena_state` is published **every frame** with the exact shape
  from suite section 9. `hud_objective` carries the objective *banner* text
  (the current goal), falling back to the interaction prompt — never null
  during play.
- `assets_ready` must stay honest: a failed GLB keeps the game alive but
  publishes the shortfall. The M4 mutation class is caught through this.
- The importmap must point at `/assets/_shared/three/…` and boot through
  `arena-boot.js`. No CDN, no second `<script type="module">`.
- `THREE.Clock deprecated` console warning comes from `arena-engine.js`
  itself — benign, not ours to fix.

## Hard-won tuning notes

- **AgX clips saturated emissives above ~3** — ramping `emissiveIntensity`
  past that turns hue into flat white through bloom. Half the gain reads
  *hotter* because the colour survives.
- **Additive glow must stay smaller than the thing it haloes** — a 1.5 m
  sprite on a 0.85 m fox (or a 2 m sentinel) repaints the body into a flat
  cutout. Small and hot beats large and washed.
- **Emissive vs diffuse on characters**: keep emissive *under* the sun's
  diffuse term in daylight so form shading survives, and it will still win in
  shadow — an animal by day, a spirit by dusk, both correct.
- **Third-person camera occlusion is a line-of-sight problem**, not an
  endpoint test: march outward from the head and stop at the last visible
  sample; give colliders heights so waist-high furniture can't eat the lens.
- **Deep shadow is a ratio problem**: sun 3.2 vs fill <0.5 lands past 1:10 and
  AgX renders it as black slabs. `sun.shadow.intensity = 0.88` (r166+) is the
  cleanest lift — bounce light without a fourth light source.
- Screen damage feedback stacks three systems (two DOM overlays + the grade
  shader's `uBlight`) — tune them **as a set**, gradients starting outside the
  action (r² ramp 0.17–0.50, DOM gradients from 52 %/58 %).

## Performance

Measured through `verify.py` on this machine (M-series, 1280×720, headless
Chromium): **median 8.3–9.3 ms, p95 ≤ 17 ms, ~300 draw calls, ~0.8 M tris**.
The quality governor steps the tier down if the frame budget is blown; an
exactly-60 fps reading from a probe usually means vsync, not a regression —
check `median_ms` before believing it.
