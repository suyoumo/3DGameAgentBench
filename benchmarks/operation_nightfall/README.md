# Operation Nightfall

A migrated long-horizon benchmark package derived from `games/nightfall/`.

This suite is intended to preserve the original game's strongest system coupling rather than flatten it into a generic shooter:

- player and bot share the same `resolveShot` ballistic path
- a shrinking zone and last-light pacing create survival pressure instead of a static arena duel
- weapons, armour, loot, and endgame resolution form one combat-survival loop
- bots are intentionally defeatable in a legible way rather than being opaque aimbots

## Status

**All three admission gates passed (2026-08-02):**

- `task_admission`: A-待golden验证 tier, **E=0 W=0**
- `golden_replay`: **cp1–cp4 all PASS** (47 deterministic assertions) + **cross-discrimination 3/3 PASS**
- `mutation_gate`: **M3 fake_telemetry kill rate 100%** (14/14 assertion×golden pairs)

Per the TASK_STANDARD v2 tiering rules this meets **A-合格**. Remaining before leaderboard
registration: one real `run_change_experiment` probe run (S5), a disputed-row human review,
and a `flake_check` pass.

Known mutation-gate edge (non-blocking, same pattern as apex_circuit and aether_sanctum):
boot-time snapshot assertions (`sixteen_at_boot`, `meds_start_two`, `armour_starts_zero`,
`zone_starts_warn`, `placement_zero_live`, `mag_refills`) survive `M5_kill_raf` because their
expected values are readable before the first animation frame. M3 — the hard gate — kills
everything.

## Change turns

| turn | type | adds / modifies |
|---|---|---|
| c1_build | build | movement, click-to-fire (edge-latched), reload, sky clock, 15 seeded bots that fight each other, 16-operator ledger |
| c2_add_loot | add | seeded loot, 2 medkits, F-hold heal channel (demonstrable at full health; kit consumed only when hurt), armour from 0 |
| c3_add_zone | add | shrinking zone: warn → closing → final, wall shader, outside_zone exposure |
| c4_harden_zone | **modify** | zone damage ×2 (`zone_dps_multiplier`), healing blocked outside the wall, endgame placement ledger |

## Package layout

- `src/` — benchmark-local Nightfall source (7 modules) + engine subtree; `main.js` is
  checkpoint-aware (`globalThis.__nightfallCheckpoint` gates loot / zone / hardened rules)
- `assets/textures/` — six benchmark-local PBR texture sets
- `reference/` — runnable package produced by `tools/build.py`
- `tools/build.py` — copies src into reference/ and regenerates `golden/cpK_pkg/` + entry HTML
- `tools/verify.py` — serves the package and smoke-tests it with Playwright
- `golden/` — real per-checkpoint oracle packages (cp1..cp4)

## Source of truth

The original game remains preserved at:

- `games/nightfall/`

Do not modify the original in place as part of benchmark migration. This package is the benchmark-facing migration target.

## Intended package workflow

- author benchmark-local source in `src/`
- build runnable artifact to `reference/index.html`
- verify via `tools/verify.py`
- maintain one real golden per checkpoint under `golden/`
