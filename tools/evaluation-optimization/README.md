# Evaluation Optimization Toolkit (v1, 2026-11-16)

Five independently-reviewed deliverables from the HardBench37 evaluation-system
optimization program. Each shipped with its own test suite and passed an
independent acceptance review (see `diagnostic-optimization-*-independent-carson/`
reports in the evaluation workspace).

| Piece | Directory | What it does | Tests | Key metric |
|---|---|---|---|---|
| P0-A hardened launcher baseline | `optimization-launcher-baseline-v1/` | Parameterized one-shot launcher template embedding all 8 mandatory components (per-call-type guard, slot-count triple equivalence, acceptance sync, env pinning, send-gate semaphore, latch, anti-resend, frozen-batch identity XOR) + real-path test templates + negative replications of all six historical launcher defect classes | 20/20 | Six historical defect classes structurally prevented |
| P0-B candidate pre-screener | `optimization-candidate-prescreener-v1/` | Zero-API static checks (C1 exact-substring quotes, C2 insertion inertness, C3 geometry rules framework, C4 evidence-kind coverage, C5 fixture permission, C6 image-timing) run before review | 16/16 | Backfill: 6/9 first-review rejections caught, 0/3 false blocks; projected rejection rate 70%→23% |
| P1-A judgment prompt evidence-kind hardening | `optimization-prompt-evidence-v1/` | Single-hunk actor patch (scene_payload.py) deriving per-atom `mandatory_evidence_kinds` into the judgment prompt; reproducible via `derive_actor.py` + `prompt-fix.patch` | 29/29 flip + 352/352 + 137/137 zero-regression | Model citation-variance waste eliminated by design |
| P1-B adaptive throttle wrapper | `optimization-adaptive-throttle-v1/` | Error classifier (429/1302/1308/zero-byte) → policy table → shrinkable semaphore + recovery points; drop-in for launcher send gates | 37/37 | Policy table anchored to observed provider incidents |
| P2-C cross-runner config verifier | `optimization-config-verifier-v1/` | Six-check verification (model echo, endpoint sha, parameter sent-set, evaluator fingerprint, r1/r2 homogeneity, spec sha) across N workspaces + P2B recording-hardening spec | self-run 248 workspaces / 32873 invocations, zero new warns on formal outputs | Multi-runner judge-config audits automated |

Integration order for a new evaluation batch (see `OPTIMIZATION-DESIGN.md` §P3):
intake gate → builder contract → pre-screen → baseline launcher (+ throttle on the
send gate) → hardened-actor judgments → config verification at audit time.

Red line (empirically enforced): no optimization may break whole-parent
identity chains.
