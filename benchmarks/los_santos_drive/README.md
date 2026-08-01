# Los Santos Drive

A migrated long-horizon benchmark package derived from `games/losantos/`.

This suite is intended to preserve the original game's strongest system coupling rather than flatten it into a generic open-world sandbox:

- one road graph shared across city traversal, traffic, missions, and police response
- vehicle control, heat, wanted pressure, and mission progression live in the same gameplay loop
- the city remains a performance-conscious driving space rather than becoming a scenery-only backdrop
- time-of-day and city-state changes support mission and pursuit readability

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

- `games/losantos/`

Do not modify the original in place as part of benchmark migration. This package is the benchmark-facing migration target.

## Intended package workflow

- author benchmark-local source in `src/`
- build runnable artifact to `reference/index.html`
- verify via `tools/verify.py`
- maintain one real golden per checkpoint under `golden/`
