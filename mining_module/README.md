# Rubric mining

[Module map](../CONTRIBUTING.md) · [Scoring CLI](../scripts/README.md) · [Blind review](../scripts/sota_eval/README.md)

A scoring point should identify a behavior a player can observe. A **parent** describes the requirement. Its **atoms** specify the initial state, player action, observation and expected result. A proposal also records when the requirement became active and where to find evidence that an implementation can violate it.

## Offline example

In the [cube task](../examples/tasks/T001/), the second request turns the cube orange. The [supplied scoring pack](../examples/evaluation/T001/T001.json) checks that Reset clears the score. A [faulty implementation](../examples/mining/counterexample.js) clears the score but also restores the old blue color. The [proposal](../examples/mining/T001.mined.json) adds a separate color check tied to turn two.

Run from the repository root. Choose an unused output directory to keep prior evidence intact.

```sh
uv sync --frozen
uv run python examples/mining/prepare.py --output results/mining-demo
uv run arena-mining-gate stage1 \
  --task T001 --group 1组 --dataset-root results/mining-demo \
  --mined results/mining-demo/T001.mined.json \
  --output results/mining-demo/stage1.json
```

The preparation command builds two checkpoint requests and a design input from the existing task. It resolves the counterexample path locally. The gate checks the proposal's structure, IDs, checkpoint references and source quote. Expect `PASS` with one verified reference under `S1-3`. A single-checkpoint proposal cannot establish a regression across builds. The gate reports that limitation as a warning.

This example makes no model calls. It leaves the scoring pack unchanged. A passing structural check says nothing about a submitted game's score.

## Design and review

Each row below describes a separate entry point. Use `uv run python scripts/<name>.py --help` for the full argument list. Generation, semantic review and calibration may call a configured model. Use trusted inputs and isolate browser execution.

| Goal | Command | Inputs or output |
| --- | --- | --- |
| Check archived prompt identity | [audit_rubric_run_inputs.py](../scripts/audit_rubric_run_inputs.py) | Match each checkpoint to archived prompts and manifest hashes. |
| Write parents and atoms together | [author_atomic_rubrics.py](../scripts/author_atomic_rubrics.py) | Supply a single checkpoint request, such as `requests/CP02.json`. Inspect the draft, audit and any emitted specification. |
| Split existing parents | [decompose_rubrics.py](../scripts/decompose_rubrics.py) | Preserve the original rubric IDs and review the proposed decomposition. [Delta decomposition](../scripts/decompose_rubric_delta.py) handles changes. |
| Assemble discovery inputs | [prepare_rubric_design.py](../scripts/prepare_rubric_design.py) | Combine `CP01.json`, `CP02.json` and subsequent requests. Optional evidence uses five candidates or three in explicit exploratory mode. Keep `private-provenance.json` private. |
| Review a design or revision | [design_rubrics.py](../scripts/design_rubrics.py), [review_rubric_revisions.py](../scripts/review_rubric_revisions.py) | Compare the proposal with source requirements and prior decisions. |
| Add hidden checks | [author_hidden_atomic_rubrics.py](../scripts/author_hidden_atomic_rubrics.py) | Supply the full design request and frozen public specifications. Check the new criteria against the active requirements. |
| Check feasibility | [static_measurability_lint.py](../scripts/static_measurability_lint.py), [calibrate_authored_rubrics.py](../scripts/calibrate_authored_rubrics.py) | Inspect evidence requirements, then exercise the checks on the intended game build. |
| Propose checks from existing reviews | [Blind review workflow](../scripts/sota_eval/README.md) | Review uncovered defects against archived evidence and identify which candidates would fail. |

## Acceptance and handoff

The gate exposes the same commands through `arena-mining-gate` and [scripts/mining_gate.py](../scripts/mining_gate.py). Use an explicit dataset root. The historical dataset layout is `分工包/<group>/提交/<task>.decomposition.json` with a neighboring `<task>.score.json`.

- `stage1` checks a mined proposal. Supply an absolute path for each evidence file. The gate reads the file to verify its quote.
- `stage2` checks actual measurements against the specified reference models and thresholds. Keep the model set fixed across runs. Use `--score-current` for current scores and `--score-history` to check earlier decisions. The cube example contains no model measurements.
- `audit` checks score coverage for one task or a dataset. Missing measurements can require a rerun before a proposal can be assessed.

The JSON verdict and process exit code agree. `PASS` returns 0, `FAIL` returns 1 and `INSUFFICIENT_DATA` returns 2. Inspect warnings and confirm that the referenced builds, source requests and evidence match before approving any change. Gate thresholds are for rubric development. They do not calculate the paper's leaderboard.

Keep approved revisions in a new versioned pack with the original prompts, checkpoint bindings and provenance. Use [the pack launcher](../scripts/README.md#evaluate-a-final-checkpoint-from-a-pack) with `--prepare-only` to verify the handoff. The [legacy assembly tool](../scripts/assemble_dataset_rubrics.py) expects a Golden20 registry and runs dataset-supplied Python. Review that code before explicitly enabling `--trust-dataset-verifier`.
