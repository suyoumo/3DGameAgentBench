# Apex Circuit

A migrated long-horizon benchmark package derived from `games/apex-circuit/`.

This suite is intended to preserve the original game's strongest system coupling rather than flatten it into a generic racer:

- one Catmull-Rom loop as the single truth for road geometry, checkpoint/lap logic, rival racing line, and minimap
- one player physics car plus seven kinematic rivals with speed profiles driven by curvature and grip
- five-light race start, lap validation, and drift/combo scoring

## Status

**All three admission gates passed (2026-08-01):**

- `task_admission`: A-待golden验证 tier, **E=0 W=0**
- `golden_replay`: **cp1–cp4 all PASS** (57 deterministic assertions) + **cross-discrimination 3/3 PASS**
- `mutation_gate`: **M3 fake_telemetry kill rate 100%** (16/16 assertion×golden pairs)

Per the TASK_STANDARD v2 tiering rules this meets **A-合格**. Remaining before leaderboard
registration: one real `run_change_experiment` probe run (S5) plus a disputed-row human review,
and a `flake_check` pass to confirm assertion stability across repeated replays.

Known mutation-gate edge (non-blocking): a few boot-time snapshot assertions
(`idle_stays_grid`, `health_starts_full`, `best_lap_starts_zero`, etc.) survive `M5_kill_raf`
because their expected values are readable before the first animation frame. M3 — the hard
gate — kills everything.

## Source of truth

The original game remains preserved at:

- `games/apex-circuit/`

Do not modify the original in place as part of benchmark migration. This package is the benchmark-facing migration target.

## Current package layout

- `src/` — benchmark-local Apex source plus a copied local engine subtree; `main.js` is
  checkpoint-aware (`globalThis.__apexCheckpoint` gates drift / manual start / best_lap)
- `assets/textures/` — benchmark-local grass and asphalt textures used by the migrated runtime
- `reference/` — runnable package produced by `tools/build.py`
- `tools/build.py` — copies benchmark-local source into `reference/` and regenerates
  `golden/cpK_pkg/` + `golden/cpK_index.html` for K=1..4 with the matching checkpoint flag
- `tools/verify.py` — serves the reference package and probes it with Playwright
- `golden/` — real per-checkpoint oracle packages (cp1..cp4), each a full runnable game slice

## Runtime migration notes

This first migration pass already removes the key runtime dependencies that made the original game unsuitable as a benchmark package:

- runtime imports now resolve inside `benchmarks/apex_circuit/src/engine/`
- texture paths now resolve through `/assets/apex_circuit/assets/textures/*`
- `window.__arena_state` is published as a fresh plain object assignment each frame instead of mutating a previously published object
- post-race reset no longer sends the user back to `/games/`

## Intended workflow

1. edit benchmark-local files in `src/`
2. run `benchmarks/apex_circuit/tools/build.py` (also refreshes golden checkpoint packages)
3. run `benchmarks/apex_circuit/tools/verify.py`
4. re-run the admission chain:
   `task_admission.py --suite apex_circuit` → `golden_replay.py --suite apex_circuit`
   → `mutation_gate.py --suite apex_circuit`
