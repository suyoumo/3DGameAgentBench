# Judge-only checkpoint trajectories

Run all rounds of an existing game without invoking a generation agent:

Use `"scoring_mode": "scene_harness"` for a new trajectory. The `rubric_cp_v1`
protocol selects scene scoring even when the mode is omitted. Other manifests
must name a mode explicitly. For historical Neon Outpost comparisons, copy the
example spec and add `"scoring_mode": "legacy"` to the copy before running:

```powershell
.\.venv\Scripts\python.exe scripts/run_folder_trajectory.py data/neon-outpost-legacy-copy.json --preflight-only
.\.venv\Scripts\python.exe scripts/run_folder_trajectory.py data/neon-outpost-legacy-copy.json --id neon-outpost-legacy-comparison --api http://127.0.0.1:8410
```

Use `--resume` with the same arguments after interruption. The script stores each
task ID before waiting, limits concurrency to two, and rejects changed fingerprints.
The judge move and mode changes can invalidate older fingerprints; keep the old
reports for inspection and use a new run ID for a new comparison.
An uncertain POST is deliberately not retried: inspect Tasks and reconcile its ID
before resuming. A failed or completed task is not silently rejudged.

The existing Judge orchestrator may retry a retryable infrastructure failure
(including timeout) once inside a task. `judge_timeout` is per attempt, not a
combined wall-clock limit for both attempts. A valid FAIL verdict does not trigger
this retry. The evidence inspector identifies the attempt whose evidence it shows;
after scoring, screenshots, video and verdicts all use the scored attempt. Earlier
attempt files remain in the sandbox and are not mixed into that verdict.

The spec declares per-round introduced criteria, retired IDs and optional field/
behavior absence checks. Replacements need new version IDs. Later rounds retain
all active criteria, independent of prior PASS/FAIL. Each round gets an independent
copy of the existing web resources and a fresh Judge session. No historical scores
or generation conversation are sent to the Judge.

Open **Tasks → a game item → 游戏 / 评测详情**. The all-round summary is at the top of the same page; selecting a round changes the game and rubric details below it. Legacy `/?trajectory=REPORT_ID` links open the latest available round in this combined page. The read-only summary pulls live
judgments from the database. The selected game's evidence button opens the existing rubric inspector with
multiple screenshots, the original WebM video (no audio), verdicts and an optional
input replay. Replaying inputs is not the original recording and may diverge.

## Metric semantics

- New: newly effective criteria, including replacements.
- Regression: previously introduced, still-active criteria; higher is better.
- Removal: absence checks, field/behavior separately.
- Explicit LLM FAIL is a failed judgment even if its reason is lack of evidence.
  Only missing/not_evaluated judgments and infra-invalid runs are excluded.
- Survival(k,n): criteria passing at introduction k that pass at n. Retired
  versions are censored explicitly; any missing current judgment makes that cell
  N/A rather than shrinking its denominator. Survival can recover after a FAIL.
- PASS→FAIL events compare adjacent rounds of the same active criterion. Missing
  judgments do not create events. `touched_ids` omitted means unknown, not untouched.
- Composite 0.4/0.4/0.2 is leaderboard-only, renormalized for unavailable components.
  Trajectory averages measured rounds; final is the last round. Partial results
  are labeled. No one-shot comparator / independent repetitions means no Tax/pass^n.

For this Neon Outpost import, human rubrics do not supply deterministic assertions
or an asset/state contract. Do not label its LLM runtime checks as full protocol
validation. The existing generation trajectory was not recreated under the paper's
fresh-session generation protocol. cp6's replacement of the wave-five victory rule
is explicitly versioned. The behavior absence check overlaps part of the new Boss
flow requirement; retain this caveat when interpreting composite scores.
