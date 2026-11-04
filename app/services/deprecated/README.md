# Deprecated evaluators

`checkpoint_judge.py` and `checkpoint_evaluation.py` are archived implementations. Active API, UI, batch runners and acceptance runs must not import or schedule them.

Use `rubric_cp_v1 + scene_harness` for new evaluations. Frozen plugin starts and complete evidence recovery remain active in `atomic_plugin*.py`, `scene_harness.py` and `scene_recovery.py`.

Historical checkpoint artifacts remain readable through the replay and acceptance-report compatibility paths. Those paths do not execute this evaluator or resume old runs.
