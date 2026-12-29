# Working on 3DGameAgentBench

The runner saves game builds. The miner develops checks against requirements and selected builds. The evaluator applies a frozen set of checks to a specific build. Keep the generated game workspace, the miner's discovery inputs and the evaluator's evidence in separate directories.

| Component | Start here | Implementation | Handoff |
| --- | --- | --- | --- |
| Runner | [Batch CLI and preview](authoring_module/README.md) | [Adapters and checkpoints](authoring_module/arena_authoring/) | A run manifest and playable checkpoints |
| Rubric miner | [Local example and workflow](mining_module/README.md) | [Design](app/services/rubric_design/), [decomposition](app/services/rubric_decomposition/), [acceptance](mining_module/), [blind review](scripts/sota_eval/) | Candidate checks, evidence references and calibration reports for review |
| Evaluator | [Command line](scripts/README.md) and [API](app/README.md) | [Pack reader](scripts/pack_reader.py), [scene harness](app/services/scene_harness.py), [scoring](app/services/scoring.py) | Captured evidence, per-check verdicts and summaries |

The [process runtime](runtime_module/README.md) supports the runner. The miner and evaluator share [rubric types](app/services/frozen_rubric.py) and [provenance checks](app/services/frozen_provenance.py). Changes to those contracts need tests on both sides. The evaluator can consume an existing pack without invoking the miner.

## Local checks

From the repository root, install Python 3.12 or newer and uv, then run

```sh
uv sync --frozen
uv run playwright install chromium
uv run python -m pytest -q -m "not live"
```

The [two-turn example](README.md#quick-start) exercises checkpoint selection and evaluation preflight. The [mining example](mining_module/README.md#offline-example) checks a proposed requirement against a deliberately faulty reset. Both use the same cube task and run without provider credentials.

Use synthetic fixtures for new tests. Keep real submissions, identity maps, credentials and judge logs outside version control. Reference a secret through an environment variable or an ignored local file. Before submitting changes, inspect the staged file list and run `git diff --cached --check`.
