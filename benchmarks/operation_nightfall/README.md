# Operation Nightfall

A migrated long-horizon benchmark package derived from `games/nightfall/`.

This suite is intended to preserve the original game's strongest system coupling rather than flatten it into a generic shooter:

- player and bot share the same `resolveShot` ballistic path
- a shrinking zone and last-light pacing create survival pressure instead of a static arena duel
- weapons, armour, loot, and endgame resolution form one combat-survival loop
- bots are intentionally defeatable in a legible way rather than being opaque aimbots

## Status

Scaffold only. This package is not leaderboard-ready yet.

Missing before admission:

- completed `suite.json` with final change turns, state contract, and criteria
- migrated benchmark-local source implementation under `src/`
- `tools/build.py` and `tools/verify.py` execution path
- real `golden/cpK_index.html` files
- passing `task_admission`, `golden_replay`, and `mutation_gate`

## Source of truth

The original game remains preserved at:

- `games/nightfall/`

Do not modify the original in place as part of benchmark migration. This package is the benchmark-facing migration target.

## Intended package workflow

- author benchmark-local source in `src/`
- build runnable artifact to `reference/index.html`
- verify via `tools/verify.py`
- maintain one real golden per checkpoint under `golden/`
