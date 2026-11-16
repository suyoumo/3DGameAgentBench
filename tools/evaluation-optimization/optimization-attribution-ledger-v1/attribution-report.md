# P5-D Attribution Decomposition Ledger (optimization-attribution-ledger-v1)

Generated: 2026-11-17T03:06:43+09:00
Scope: 343 COMPLETED parents, 343 judged criteria,
1950 final judgment votes. Read-only analysis of host-validation
rejection reasons; inputs untouched (zero API, zero credentials).

## Headline: apparent vs true failure

| metric | criteria | rate |
|---|---|---|
| judged criteria | 343 | 100% |
| PASS | 128 | 37.32% |
| apparent FAIL (official tally) | 215 | 62.68% |
| **true game-side FAIL** (game_behavior_absent) | 78 | **22.74%** |
| evidence-pipeline FAIL (evidence_pipeline_gap) | 137 | 39.94% |
| binding-defect FAIL (binding_defect) | 0 | 0.0% |
| unattributed FAIL (unknown_attribution) | 0 | 0.0% |

Of the 215 apparent FAIL criteria, 36.28% are genuine
game-behavior failures; 63.72% are evidence-pipeline gaps and
0.0% binding defects -- i.e. **137 of 215
(63.72%) FAIL verdicts do not assert that the game lacks the
behavior**, confirming Agent C's 63.7% finding (137 undiscover rows
re-classified here as 137 pipeline + 0
binding + 0 unattributed).  Because 14 undiscover
rows carry a decisive FAIL vote whose repeat disagreed, the game-side share
has a bounded range: true FAIL rate 22.74%
(lower bound, protocol-strict) to 26.82% (upper bound, counting
split FAIL votes as game-side) vs apparent 62.68%.

Vote level: 195/1950 final votes are FAIL
(10.0%); 195 (10.0%) carry decisive
host-accepted evidence (195 = 175 observed_counterexample +
20 source_proven_missing).

## Attribution categories

| category | meaning | decision rule |
|---|---|---|
| game_behavior_absent | true failure | final FAIL vote host-accepted with decisive basis (runtime observed counterexample, or source-proven necessary-behavior absence) |
| evidence_pipeline_gap | pipeline failure | FAIL attempt/criterion blocked by host rejection for incomplete evidence / missing modality / citation error; or criterion all-UNKNOWN with zero host rejections (plan/capture never demonstrated the behavior) |
| binding_defect | binding defect | required_phase / observe_window / trigger_phase / document-clock rule structurally blocks an admissible decisive vote |
| unknown_attribution | unknown | on-disk evidence insufficient to attribute |

## Criterion attribution x subtype

| attribution | subtype/basis | count |
|---|---|---|
| evidence_pipeline_gap | judge_unknown_no_host_rejection | 95 |
| game_behavior_absent | observed_counterexample | 67 |
| evidence_pipeline_gap | host_rejected_then_unknown | 28 |
| evidence_pipeline_gap | repeat_split_disagreement | 14 |
| game_behavior_absent | source_proven_missing | 7 |
| game_behavior_absent | observed_counterexample+source_proven_missing | 4 |

## Host rejections on judge-claimed-FAIL attempts (votes thrown away)

24 FAIL attempts were host-rejected (they never became final votes):

| attribution | subtype | count |
|---|---|---|
| evidence_pipeline_gap | contract_evidence_kind_missing | 8 |
| evidence_pipeline_gap | contract_quote_mismatch | 7 |
| evidence_pipeline_gap | native_event_record_missing | 6 |
| evidence_pipeline_gap | no_post_action_evidence | 2 |
| binding_defect | required_phase_not_established | 1 |

## Double-FAIL pair attribution cross-check

89 FAIL:FAIL pairs; category agreement 89/89
(100.0%), decisive-basis agreement 85/89
(95.51%). Mismatches: 0.

## Per-task corrected failure rates

| task | FAIL criteria | game_behavior_absent | evidence_pipeline_gap | binding_defect | unknown_attribution | apparent FAIL% | true FAIL% |
|---|---|---|---|---|---|---|---|
| T003 | 5 | 0 | 5 | 0 | 0 | 83.33% | 0.0% |
| T009 | 3 | 1 | 2 | 0 | 0 | 75.0% | 25.0% |
| T010 | 11 | 1 | 10 | 0 | 0 | 100.0% | 9.09% |
| T011 | 8 | 0 | 8 | 0 | 0 | 66.67% | 0.0% |
| T012 | 6 | 5 | 1 | 0 | 0 | 42.86% | 35.71% |
| T013 | 9 | 3 | 6 | 0 | 0 | 56.25% | 18.75% |
| T014 | 5 | 0 | 5 | 0 | 0 | 35.71% | 0.0% |
| T016 | 8 | 2 | 6 | 0 | 0 | 61.54% | 15.38% |
| T017 | 5 | 0 | 5 | 0 | 0 | 71.43% | 0.0% |
| T018 | 10 | 2 | 8 | 0 | 0 | 71.43% | 14.29% |
| T019 | 7 | 4 | 3 | 0 | 0 | 53.85% | 30.77% |
| T020 | 11 | 1 | 10 | 0 | 0 | 84.62% | 7.69% |
| T021 | 12 | 2 | 10 | 0 | 0 | 75.0% | 12.5% |
| T023 | 10 | 2 | 8 | 0 | 0 | 66.67% | 13.33% |
| T025 | 6 | 4 | 2 | 0 | 0 | 46.15% | 30.77% |
| T026 | 13 | 3 | 10 | 0 | 0 | 81.25% | 18.75% |
| T027 | 7 | 3 | 4 | 0 | 0 | 87.5% | 37.5% |
| T035 | 6 | 2 | 4 | 0 | 0 | 54.55% | 18.18% |
| T082 | 8 | 3 | 5 | 0 | 0 | 80.0% | 30.0% |
| T090 | 2 | 2 | 0 | 0 | 0 | 28.57% | 28.57% |
| T091 | 1 | 0 | 1 | 0 | 0 | 33.33% | 0.0% |
| T092 | 4 | 1 | 3 | 0 | 0 | 80.0% | 20.0% |
| T095 | 5 | 3 | 2 | 0 | 0 | 62.5% | 37.5% |
| T097 | 7 | 4 | 3 | 0 | 0 | 87.5% | 50.0% |
| T098 | 2 | 1 | 1 | 0 | 0 | 40.0% | 20.0% |
| T099 | 5 | 3 | 2 | 0 | 0 | 38.46% | 23.08% |
| T100 | 1 | 1 | 0 | 0 | 0 | 25.0% | 25.0% |
| T102 | 4 | 3 | 1 | 0 | 0 | 57.14% | 42.86% |
| T105 | 3 | 2 | 1 | 0 | 0 | 60.0% | 40.0% |
| T108 | 3 | 1 | 2 | 0 | 0 | 60.0% | 20.0% |
| T111 | 6 | 5 | 1 | 0 | 0 | 85.71% | 71.43% |
| T115 | 4 | 2 | 2 | 0 | 0 | 100.0% | 50.0% |
| T121 | 5 | 2 | 3 | 0 | 0 | 62.5% | 25.0% |
| T124 | 2 | 2 | 0 | 0 | 0 | 40.0% | 40.0% |
| T151 | 3 | 3 | 0 | 0 | 0 | 37.5% | 37.5% |
| T165 | 4 | 2 | 2 | 0 | 0 | 57.14% | 28.57% |
| U032 | 4 | 3 | 1 | 0 | 0 | 50.0% | 37.5% |

## Caveats

- FAIL votes with repaired host rejections keep attribution
  game_behavior_absent when the accepted retry carries decisive evidence; the rejection
  history is preserved per-vote in ledger-votes.json
  (18 of 195 FAIL votes had >=1 rejected attempt).
- Repeat-split rows (14 of the 137 pipeline rows): the protocol
  resolves disagreeing repeats (e.g. FAIL vs UNKNOWN/PASS) to
  UNKNOWN/undiscover, so their decisive FAIL votes do NOT count as game-side
  failures here; counting them instead gives the upper bound in the headline.
- Pipeline attribution for judge-UNKNOWN criteria with zero host rejections
  (subtype judge_unknown_no_host_rejection) rests on the undiscover semantics
  (behavior neither proven nor disproven); it matches Agent C's T035 C6#12
  plan/capture-failure exemplar.
- binding_defect is 0 in this COMPLETED population: the verified binding
  exemplars (T012/C5#10 observe_window, T017/C6#10 required_phase document
  clock) were closed out of the COMPLETED set, and the one binding-class
  rejection inside the set (T111/H08 required_phase_not_established) was
  repaired on retry -- its row is undiscover because of a repeat split, not
  because of the binding rule. The binding taxonomy remains in the ledger
  for closed-out populations and for rejected-attempt accounting.
- Judge mix on FAIL votes: MiniMax-M3.1-Flash=177, step-5-preview=18.
