# CLAUDE.md — Three.js Arena Architecture Map

One-page orientation for AI coding agents working on the active HardBench / Three.js Arena evaluation stack. See `AGENTS.md` for behavioral guidelines and archive-run rules.

## Core Active Evaluation Files

| File | Role |
|---|---|
| `app/services/scene_harness.py` | Browser scene execution harness (Playwright, clock/input control, capture orchestration) |
| `app/services/atomic_scene.py` | Atomic per-parent scene setup, action planning, and execution |
| `app/services/scene_adaptive.py` | Adaptive scene probing and dynamic frame/state acquisition |
| `app/services/scene_repeat.py` | Repeated-run determinism and stability verification |
| `app/services/deepseek_judge.py` | Primary LLM judge transport (OpenAI/Anthropic/Codex protocols, retry & envelope parsing) |
| `app/services/judge_provenance.py` | Judge model, harness, transport, and reasoning-effort provenance tracking |
| `app/services/evidence_contract.py` | Machine-checkable evidence schema, admission rules, and `EVALUATOR_FILES` fingerprint list |
| `app/services/trajectory_evaluator.py` | Trajectory-level evaluator fingerprint (`evaluator_files()`, `LOADED_EVALUATOR_SHA256`) and drift guards |
| `app/services/lean_assertion/agent_loop.py` | Lean browser-assertion agent loop (stepped clock, state export, direct verdicts) |
| `app/services/lean_assertion/recovery.py` | Recovery and retry logic for lean assertion runs |
| `app/services/lean_assertion/visual.py` | Visual screenshot capture and assertion channel for lean runs |
| `app/services/lean_assertion/presplit.py` | Pre-splitting rubric parents/assertions for lean evaluation |

## Primary Evaluation Entrypoints

- **`scripts/launch_eval_from_pack.py`** — Unified HardBench-v5 launcher: discovers runs + rubric pack, slices final-round parents, spins up an isolated Arena instance, supports `--prepare-only` and resume. Full operator guide: `docs/EVAL_LAUNCHER_GUIDE.md`.
- **`scripts/run_student_eval.py`** — Student/model evaluation runner against prepared rubric tasks.
- **`scripts/run_final_only_shards.py`** — Final-round per-parent sharded evaluator for multi-round trajectories.
- **`scripts/run_folder_trajectory.py`** — Folder-based trajectory evaluation runner binding artifacts to frozen evaluator identity.
- **`scripts/hardbench_release/codex_eval/run_codex_eval.py`** — Codex-subscription judge (`gpt-6.1-terra`) for one model's 65 final-round tasks: `check` / `run` / `status` / `summary`. Step-by-step guide for operators and helper agents: `docs/CODEX_EVAL_GUIDE.md`.

## DO-NOT-SEARCH / LEGACY Zones

Hidden via `.claudeignore` and `.rgignore`. Do not search, import from, or build new evaluation features on top of these unless explicitly asked:

- `app/services/deprecated/` — Retired service modules.
- `app/services/executor.py` — Deprecated legacy executor (still hashed in `trajectory_evaluator.py`, not an evaluation entrypoint).
- `tools/evaluation-optimization/` — Historical optimization/audit batch tooling.
- `results/`, `benchmarks/`, `output/` — Large generated evaluation outputs and benchmark dumps.
- `probe_longhorizon/`, `games/`, `annotator/`, `docs/evaluation-protocol-quality/` — Auxiliary probing, manual game assets, annotator UI, and protocol-quality archives.

## Fast Offline Verification

Run offline unit/contract tests without network or live browser capture:

```bash
PYTHONPATH=".:runtime_module:authoring_module" .venv/bin/python -m pytest \
  tests/test_evidence_contract.py \
  tests/test_judge_provenance.py \
  tests/test_hardbench_results.py \
  tests/test_hardbench_direct_api.py \
  tests/test_shared_atomic_execution.py \
  tests/test_scene_recovery.py \
  -k 'not real_scene_capture' -q
```

For targeted suites or single test files, always set `PYTHONPATH=".:runtime_module:authoring_module"` so editable packages `arena_runtime` and `arena_authoring` resolve to this checkout (enforced by `trajectory_evaluator.require_loaded_evaluator`).

## Evaluator Fingerprint Boundary Rules

Two registries define the cryptographic `evaluator_sha256` bound into every formal evaluation receipt:

1. **`app/services/evidence_contract.py::EVALUATOR_FILES`** — Static tuple of all atomic/scene/judge/rubric modules and vendor Three.js files.
2. **`app/services/trajectory_evaluator.py::evaluator_files()`** — Union of `EVALUATOR_FILES`, orchestration files, `app/services/rubric_decomposition/*.py`, `runtime_module/arena_runtime/**/*.py`, `authoring_module/arena_authoring/**/*.py`, and `app/services/lean_assertion/*.{py,js}`.

Rules:
- Any new module imported at runtime that affects evidence collection, prompting, or verdicts **must** be added to `EVALUATOR_FILES` (or covered by `evaluator_files()`).
- Never bypass or silence `EvaluatorMismatch` in formal runs; `ARENA_EVALUATOR_DRIFT=warn` is strictly an operational escape hatch for mid-batch edits and still stamps the actual `evaluator_sha256`.
- Restart the Arena worker after modifying any fingerprinted file so `LOADED_EVALUATOR_SHA256` matches disk.

## Non-Negotiable Accuracy & Security Invariants

- **Fail-closed**: Unmeasurable, missing, or malformed evidence must emit `UNKNOWN` / `BLOCKED_ADAPTER` / `rejected` — never silently coerce to `PASS` or `FAIL`, and never fabricate verdicts.
- **Independent dual-judge**: Keep judge evaluations independent; never leak one judge's verdict or hidden rubric answers into another judge's prompt or reuse stale/cross-model caches as fresh evidence.
- **Keep video enabled by default in formal runs**: Never pass `--no-video` or disable video capture by default in formal HardBench evaluations; visual evidence is required for auditability.
- **Never leak API keys**: Pass secrets only via `JUDGE_API_KEY`, `ARENA_*` env vars, or untracked `--env-file`s. Never commit `.env*` (except `.env.example`), log keys, or embed keys in command templates/artifacts.
