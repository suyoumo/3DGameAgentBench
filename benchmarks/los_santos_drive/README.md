# Los Santos Drive

A migrated long-horizon benchmark package derived from `games/losantos/`.

This suite preserves the original game's strongest system coupling rather than flattening it into a generic open-world sandbox:

- one road graph shared across city traversal, traffic, missions, and police response
- vehicle control, heat, wanted pressure, and mission progression live in the same gameplay loop
- the city remains a performance-conscious driving space rather than a scenery-only backdrop
- time-of-day advances continuously; windows come on at dusk

## Status

**All admission gates passed + real probe run complete (2026-08-02):**

- `task_admission`: A-待golden验证 tier, **E=0 W=0**
- `golden_replay`: **cp1–cp5 all PASS** (69 deterministic assertions) + **cross-discrimination 4/4 PASS**
- `mutation_gate`: **M3 fake_telemetry kill rate 100%** (17/17 assertion×golden pairs)
- `flake_check`: **STABLE** (3 rounds, flaky=0 across all 69 assertions)
- **S5 probe run** (qwencli+qwen3.7-plus): trajectory **0.68**, final 0.84,
  per_checkpoint [1.0, 0.5, 0.31, 0.75, 0.84], STALLED at cp3, zero full rewrites

Disputed-row audit: all 15 FAIL rows reviewed, **zero wrongful verdicts**. The dominant model
failure was genuinely interesting: the model wrapped its own police/on-foot systems behind a
`globalThis.__lsCheckpoint` gate it invented (mimicking oracle tooling patterns), leaving
correctly-written code permanently disabled at runtime — a long-horizon delivery-semantics
failure no single-turn benchmark would catch. Difficulty stratification is real: the same
model scores 0.875 on `apex_circuit` (L3) and 0.68 here (L4).

## Why this suite is deliberately hard (L4 profile, 5 turns)

Designed to probe the failure modes real change-experiment data shows models struggle with:

1. **c1 build** — five systems at once (driving, missions, day/night, traffic, economy);
   big build turns are where runs die early
2. **c2 add wanted/heat** — the decay is a *negative-condition* rule: heat only falls while no
   cop is within 170 m AND no crime for 6 s AND a 4 s escape delay has elapsed. Models tend to
   write a simple timer decay; "losing the police is a verb" is the original game's core design
3. **c3 add on-foot** — dual-mode state machine (drive/foot) that couples into speed reporting
   and crime attribution (carjacking occupied cars reports a crime, borrowing parked ones doesn't)
4. **c4 modify** — mission acceptance changes from ring-proximity auto-start to explicit KeyM;
   the model must *find and remove* c1 behaviour, not add code
5. **c5 remove** — the whole money economy is withdrawn for reputation; `money` must genuinely
   disappear from `__arena_state` (absence-checked)

Cross-discrimination is real at both hard turns: cp3's golden auto-starts a mission and fails
cp4's `ring_does_not_autostart`; cp4's golden still publishes `money` and fails cp5's absence check.

## Source of truth

The original game remains preserved at `games/losantos/`. Do not modify the original in place;
this package is the benchmark-facing migration target.

## Package layout

- `src/` — benchmark-local source (9 game modules + engine subtree); `main.js` is
  checkpoint-aware (`globalThis.__lsCheckpoint` 1..5 gates police / on-foot / mission-key / economy)
- `assets/textures/` — 8 benchmark-local texture sets used by the migrated runtime
- `reference/` — runnable package produced by `tools/build.py`
- `tools/build.py` — copies src/ into reference/ and regenerates `golden/cpK_pkg/` +
  `golden/cpK_index.html` for K=1..5 with the matching checkpoint flag
- `tools/verify.py` — serves the reference package and probes boot + driving with Playwright
- `golden/` — real per-checkpoint oracle packages, each a full runnable game slice

## Calibration notes (what it took to pass replay)

- `collisions_cost_health`: straight-line driving never crashes on the spawn avenue; the
  deterministic setup is a hard left veer (`W+A 2500ms`) into the block instead
- heat-raising via scripted keyboard input is not deterministic (moving pedestrians/traffic);
  split into a deterministic zero-baseline assertion + one agent assertion that drives into a
  pedestrian and reads the 1.2 heat jump
- the idle job ring was moved next to the spawn so cp3's auto-accept behaviour is observable
  within an assertion window — that observability is exactly what gives c4 its discrimination

## Workflow

1. edit benchmark-local files in `src/`
2. run `benchmarks/los_santos_drive/tools/build.py` (refreshes golden checkpoint packages)
3. run `benchmarks/los_santos_drive/tools/verify.py`
4. re-run the admission chain:
   `task_admission.py --suite los_santos_drive` → `golden_replay.py --suite los_santos_drive`
   → `mutation_gate.py --suite los_santos_drive`
