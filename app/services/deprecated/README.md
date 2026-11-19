# Deprecated evaluators

`checkpoint_judge.py` and `checkpoint_evaluation.py` are archived implementations. Active API, UI, batch runners and acceptance runs must not import or schedule them.

Use `rubric_cp_v1 + scene_harness` for new evaluations. Frozen plugin starts and complete evidence recovery remain active in `atomic_plugin*.py`, `scene_harness.py` and `scene_recovery.py`.

Historical checkpoint artifacts remain readable through the replay and acceptance-report compatibility paths. Those paths do not execute this evaluator or resume old runs.

## Historical whole-run judge

The whole-run judge moved from `app/services/judge.py` to `app/services/deprecated/judge.py`.
There is no shim at the old import path. Explicit Python callers can import
`app.services.deprecated.judge`; shared browser, replay, and scoring helpers remain
under `app.services`.

- Use `scoring_mode: "scene_harness"` for new folder evaluations. The folder UI selects it by default.
- The combined generate-and-judge routes (`POST /api/eval` and `POST /api/suites/run`) only implement whole-run judging. They and `POST /api/folder-eval` require `scoring_mode: "legacy"` to run that judge; an omitted mode or `scene_harness: false` is not an opt-in. Folder evaluation still accepts `scene_harness: true`.
- Existing results and evidence remain viewable. Rejudging a run recorded as legacy requires `POST /api/eval/{task_id}/rejudge?scoring_mode=legacy`. A task with missing, conflicting, mixed, or archived mode metadata remains inspectable but cannot be rejudged.
- The historical probe CLIs (`run_probe.py`, `run_experiment.py`, `run_change_experiment.py`, and `judge_variance.py` under `probe_longhorizon/`) require `--allow-legacy-judge`. The smoke check remains a browser-only liveness check.
