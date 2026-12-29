# Blind review and weakness mining

This optional workflow stages anonymous game builds for review and proposes additional checks from the reviewers’ evidence. The indexer expects the historical 187-task and user-task archives. Its model lists and difficulty bands refer to that study. For a new game or the local example, see the [rubric miner](../../mining_module/README.md).

Run the Python tools from the repository root. The two `*_workflow.js` files are templates for an agent host that provides `args`, `agent`, and `log`. The Python commands work independently. Staging copies the selected builds so that later source edits cannot change the review snapshot. Identical reruns can reuse it. Choose a fresh output root for a new round, cohort or changed file. Keep the identity mapping, source files, and review outputs out of version control.

```sh
uv sync --frozen
uv run playwright install chromium
```

## Path Configuration

`build_index.py` and `extract_rubrics.py` accept explicit CLI paths. The same values can be supplied through environment variables:

| Purpose | CLI option | Environment variable |
|---|---|---|
| Model result folders | `--results-root` | `SOTA_EVAL_RESULTS_ROOT` |
| 187-task specifications | `--spec-187-root` | `SOTA_EVAL_SPEC_187_ROOT` |
| User tasks 2–38 | `--user-a-root` | `SOTA_EVAL_USER_A_ROOT` |
| User tasks 39–53 | `--user-b-root` | `SOTA_EVAL_USER_B_ROOT` |
| Harness output root | `--output-root` | `SOTA_EVAL_OUTPUT_ROOT` |

General optional settings:

| Environment variable | Default | Purpose |
|---|---|---|
| `SOTA_EVAL_REPO_ROOT` | repository inferred from this directory | Repository root passed to tools and agents |
| `SOTA_EVAL_OUTPUT_ROOT` | `OUTPUT_DATA/sota_eval` | Indexes, rubrics, staged candidates, reviews and summaries |
| `SOTA_EVAL_REPORT_DIR` | `$SOTA_EVAL_OUTPUT_ROOT/reports` | Human-readable reports |
| `SOTA_EVAL_PROGRESS_REPORT` | `$SOTA_EVAL_REPORT_DIR/review-progress.md` | Aggregate progress report override |
| `SOTA_EVAL_RATER_REPORT` | `$SOTA_EVAL_REPORT_DIR/rater-agreement.md` | Inter-rater report override |
| `SOTA_EVAL_BACKUP_DIR` | unset | Optional rolling copy of resumable review state |
| `SOTA_EVAL_PYTHON` | `$SOTA_EVAL_REPO_ROOT/.venv/bin/python` | Python path shown to review agents |

Relative configured paths are resolved from the current working directory. Input directories are validated before scanning starts.

## Typical Run

Set the four input roots once:

```bash
export SOTA_EVAL_RESULTS_ROOT=/path/to/model-results
export SOTA_EVAL_SPEC_187_ROOT=/path/to/187-task-specs
export SOTA_EVAL_USER_A_ROOT=/path/to/user-tasks-2-38
export SOTA_EVAL_USER_B_ROOT=/path/to/user-tasks-39-53
```

Build the artifact index and extract rubrics:

```bash
./.venv/bin/python scripts/sota_eval/build_index.py
./.venv/bin/python scripts/sota_eval/extract_rubrics.py
```

Stage anonymous final-round candidates and run deterministic smoke checks:

```bash
./.venv/bin/python scripts/sota_eval/stage_blind.py --round final
./.venv/bin/python scripts/sota_eval/smoke_rounds.py --workers 4
./.venv/bin/python scripts/sota_eval/audit_runs.py
```

Run `review_workflow.js` through a compatible agent-workflow host with `repoRoot` set to the repository root and the desired `keys`. The workflow resumes partial `reviews/<KEY>.json` files, performs the gated verifier pass, and refreshes the aggregate report after each completed task.

After reviews are available:

```bash
./.venv/bin/python scripts/sota_eval/aggregate.py
./.venv/bin/python scripts/sota_eval/compare_raters.py
```

Run `weakness_workflow.js` with `repoRoot` and a list such as `items: [{key: "T001", strong: ["B", "A"]}]` to generate vetted weakness reports and proposed scoring points.

The bundled reviewer prompts assume the default `OUTPUT_DATA/sota_eval` layout. If you configure a custom output root, point the host prompts at that same directory. Review proposals against the request history and original evidence before passing them to the mining gate.

## Resume Behavior

- `smoke_rounds.py` skips task/model/round records already present in `smoke.jsonl`.
- Review prompts require agents to write partial results after each layer and resume existing files.
- `aggregate.py` refreshes `remaining_keys.json`, `partial_reviews.json`, `pipeline_backlog.json` and `progress_log.jsonl`.
- Setting `SOTA_EVAL_BACKUP_DIR` mirrors the small resumable state files after each aggregate refresh.

## Focused Commands

```bash
./.venv/bin/python scripts/sota_eval/build_index.py --help
./.venv/bin/python scripts/sota_eval/extract_rubrics.py --help
./.venv/bin/python scripts/sota_eval/stage_blind.py --tasks T001,U010
./.venv/bin/python scripts/sota_eval/smoke_rounds.py --tasks T001 --workers 1
./.venv/bin/python scripts/sota_eval/needs_verify.py T001
```
