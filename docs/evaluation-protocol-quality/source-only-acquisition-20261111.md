# T078 source-only acquisition: integration and offline verification

Status (2026-11-11): explicit source acquisition is integrated into the scene
schema, atomic coverage, harness, capture validation and scene checkpoints.
Local Chromium tests used synthetic localhost games; online/model API calls
remain zero. No running package, previous candidate, review, judgment or consumed
retry budget was changed. The artifact driver still needs the two hooks listed
below; its owner is handling that file separately.

## Observed failure

The inspected artifact is
`golden20-real-artifacts-validation-20261110/four-new-contract-parent-validation-20261111/output/T078/T078.cp9.r8`.
Its third candidate passed the reviewer's earlier native-route concerns but was
rejected for `source-chart-audit.observe_js`. The redundant
`countsBySong[*].duals` expression neither selected a song nor returned a proper
Boolean predicate; it also discarded dual ID zero. The independent review
correctly identified this as an adapter error. Ignoring a bad read after review
would change the reviewed plan and is not the proposed fix.

The frozen parent has 39 cases: 29 source-only cases in atoms a5–a14 and 10
rendered/runtime cases in a1–a4. Two judgments per case explain the 78 unavailable
slots. The 29 source cases have explicit `claim_type=static_fact` and common
`evidence.kind=source`, without runtime alternatives or runtime obligations in
their evidence routes. This does not make the remaining 10 cases static.

The first and second candidate reviews rejected native wall schedules; the
second also rejected a readiness predicate requiring the independently tested
`totalJudgments === 171`. Source acquisition alone does not repair those native
routes or establish any game verdict.

Read-only inspection verified these original files remained unchanged:

| File | SHA256 |
| --- | --- |
| `request.json` | `57c557bf6d8a860464c85ef09728a56114ba26313b2d66b09f161c3a718404c1` |
| `acquisition-attempts/003/plan.json` | `ebeadb1e9dd2dc3295201b2b7452d3b9bc4422faab6302b51fb57b996c0c733e` |
| `acquisition-attempts/003/review.json` | `6069aea91fe3a497bee87650d7bd91a5745e6a2e62a2819ef9dd2ff22241fe49` |
| `validation-status.json` | `8973657d1928f787a2ea4a4cc60a3d66a5ef166dba84a5ec857c6134a560ca89` |

## Existing mechanisms retained

- `scripts/evidence_routing.py:evidence_selection` already resolves a complete
  `static_source` route while retaining every common requirement.
- `rubric_semantics.py:evidence_semantics_gap` already rejects source-only proof
  for declared runtime claims and legacy temporal atoms. Explicit static timing
  algorithms keep their existing exception. Natural-language meaning remains an
  independent review responsibility; the helper performs no keyword classifier.
- `atomic_scene.py:_runtime_refs` already validates original supplied-source
  scope, file SHA256 and exact quotes or original line ranges.
- `aggregate_atomic` already accepts source references without runtime events;
  ordinary FAIL counterexamples and the separate narrow missing-implementation
  FAIL route retain their existing requirements.
- `missing_reason` is an absence hint, not a source-audit mode. It must not be
  repurposed to skip a healthy static check.

The new capability is an explicit browser-free acquisition choice in the
existing scene pipeline. Existing fixed/adaptive behavior remains available;
source scenes use their own validated capture path.

## Source mode and compatibility

`app/services/scene_source_acquisition.py` provides:

- `SOURCE_ACQUISITION_RULES`: builder/reviewer protocol text.
- `validate_source_scenario(scenario, cases)`: validate the explicit mode, empty
  runtime work, exact frozen owner/case binding and an existing complete source
  route. `cases` is the existing `atomic_cases` index keyed by `(atom_id, case_id)`.
- `source_runtime_record(scenario, cases)`: validate and create an honest
  `capture_status="source_only"` row with `browser_executed=False`, no events,
  actions or completed browser error collections. This row is not a verdict.
- `validate_source_runtime_record(scenario, row)`: require that exact source row;
  fabricated navigation, preparation, screenshots, samples or runtime facts fail.

The source plan has `acquisition_mode="source"`, `actions=[]`, `boot_js="true"`,
`ready_js="true"`, `prepare_js="null"`, `observe_js="null"`, no sampling, no adaptive
policy, no missing hint and no native timing/phase bindings. Existing fixed or
adaptive plans are never automatically converted. The reviewed source excerpts
still come from the original snapshot, not `source_evidence` prose.

There is no `source_only` scenario input field in the inspected current or
earlier worktree. `source_only=True` remains an unknown-field error. The runtime
marker `capture_status="source_only"` is preserved and paired with the exact
Boolean `browser_executed=False`.

The original third candidate fails this helper if merely labelled `source`.
An in-memory prospective copy with its unnecessary browser work removed passes
for all 29 source cases. That copy was not saved as a candidate or approval.

## Integrated behavior

- `Scenario.acquisition_mode` accepts `fixed|adaptive|source`. The fixed-mode
  serializer remains unchanged. Atomic coverage validates each source scene
  against its frozen case and owner before review. Non-atomic plans cannot opt
  into source acquisition.
- Current atomic `BUILD_RULES` and `REVIEW_RULES` include
  `SOURCE_ACQUISITION_RULES` once each. The harness advisory review path and
  `driver_contract.source_acquisition` include the rules. Full textual contract
  review and malformed-read rejection remain required. This integration does
  not change historical judge prompts or capability versions.
- `execute_plan` reads and validates source rows from the original
  `work/request.json` before checkpoint rebinding. All-source pending work
  returns before importing Playwright or constructing an HTTP server. Mixed
  execution preserves scene order and opens contexts only for native scenes.
  No new execution parameter is required for source acquisition.
- Capture validation requires the exact source metadata row, with no navigation,
  preparation, state, screenshots, video or completed error collection. Source
  scenes contribute zero images. Browser cleanup errors are not appended to
  these rows.
- `SceneCheckpointStore` supports fixed/source scenes and omits
  `asset-serving.json` from source receipts. The full frozen plan, source and
  code identity still bind each receipt. Source-only and mixed interrupted runs
  resume without duplicating completed source rows.
- Source scenes reject atomic-plugin contexts and plugin epoch ledgers until
  that combination has an explicit integration. The helper is registered in
  checkpoint code identity and `evidence_contract.EVALUATOR_FILES`.

## Artifact driver handoff

`scripts/run_artifact_validation.py` is owned separately and was not changed in
this work. Its inspected state still needs:

1. Allow `scene.acquisition_mode in {"fixed", "source"}` in the condition that
   enables scene checkpoints.
2. Append `SOURCE_ACQUISITION_RULES` to its advisory review prompt. Its strict
   build/review paths already obtain the rules from atomic BUILD/REVIEW rules.

No new `execute_plan` argument is needed. New source plans need a fresh evaluator
identity/package and normal independent review. This work does not revive
consumed candidate allowances or relabel T078's 78 missing judgments.

## Related acquisition corrections

- A `move` action now rejects nonzero `dx`/`dy`: the browser dispatches absolute
  `x`/`y`, so the old action shape could log a delta without moving the pointer.
  Wheel deltas remain supported. Build and driver text require actual native
  observations for displacement/camera claims. Existing adaptive action
  validation applies the same boundary. Old logs and judgments are untouched.
- Atomic planning reads `driver_contract.image_budget` and the current action
  schema limits instead of the stale 46-action/10,000-ms limits. Adaptive
  fragments retain their stricter schema/policy bounds.
- Current atomic BUILD/REVIEW text distinguishes mandatory scored
  `contract.cases` from non-scoring `contract.suggested_cases`. Suggestions add
  no score slots or pass conditions, and cannot hide any obligation in the full
  `contract.expected`. Historical contracts are not migrated.

## Offline verification

The broad offline regression run covered:

```sh
python -B -m pytest \
  tests/test_scene_source_acquisition.py \
  tests/test_scene_pointer_actions.py \
  tests/test_atomic_source_evidence.py \
  tests/test_scene_source_line_references.py \
  tests/test_source_reference_feedback.py \
  tests/test_llm_rubric_semantics.py \
  tests/test_atomic_scene.py \
  tests/test_scene_checkpoint.py \
  tests/test_scene_acquisition.py \
  tests/test_scene_harness.py \
  tests/test_scene_adaptive.py -q
```

Result: **468 passed, 1 failed**. The only failure was an existing atomic test
stub that did not accept the newly supplied `judge_harness` keyword. That stub
was fixed separately.

After the final BUILD/REVIEW guidance, ran the source and pointer suites plus
both affected atomic stage tests:

```sh
python -B -m pytest \
  tests/test_scene_source_acquisition.py \
  tests/test_scene_pointer_actions.py \
  tests/test_atomic_scene.py::test_frozen_specification_is_supplied_to_all_stages_and_all_retries \
  tests/test_atomic_scene.py::test_all_model_stages_receive_identical_actual_acquisition_limits -q
```

Result: **70 passed**. This includes the previously failing test, all-source
capture with Playwright/server use forbidden, mixed native/source capture and
interruption recovery, exact runtime-marker checks, original-source proof
validation, plugin rejection, zero-image accounting and native mousemove
coordinate verification. Local synthetic browser execution occurred; model
calls were mocked and no online API calls occurred.
