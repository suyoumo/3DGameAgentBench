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

## P3 Batch-1 (2026-11-16, all independently reviewed PASS 3/3)

| Piece | Directory | What it does | Tests | Key metric |
|---|---|---|---|---|
| P3-5 cascade evidence | `optimization-cascade-evidence-v1/` | Per-atom evidence-package cascade: code-only package dual-judgment first (KB-size), escalate to real capture only when needed; behavioral-atom code-PASS always rejected+escalated; classifier derived from frozen `KNOWN_KINDS` (74 specs / 3598 atoms smoke, zero exceptions); dual independent lineages, zero cross-package import | 86/86 + 11/11 gate | Flip proof 4/4 on historical votes; 352/352 zero regression |
| P3-1 builder contract + prescreen cascade | `optimization-builder-contract-v1/` | Six-lesson contract injected into builder prompt (single-hunk actor derivation); prescreen gate before review — FAIL never sends review, feeds back via existing repair channel | 27/27 + 11/11 + 38/38 | Retro-projection: 6/9 historical rejections blocked pre-review; residual rejection ~16% |
| P3-2 intake gate | `optimization-intake-gate-v1/` | Task-onboarding feasibility check (six dimensions + channel catalog); retro on all 503 parents: 341 acquirable / 149 needs-remediation / 13 not-acquirable (WebGL-counter ×6, audio ×11); zero false-kill vs 2632 historical votes | 27/27 | Three known true cases zero miss |

## P4 (2026-11-16 17:20)

| Piece | Directory | What it does | Tests | Key metric |
|---|---|---|---|---|
| B1+B2 verify dedup | `optimization-verify-dedup-v1/` | Derived actor (vd-v1): verify() batch-incremental + material two-level cache | 750/750 zero regression | **4.6× speedup, judgment CPU −78.3%** (measured on real work dir) |
| C-fixes (4 items) | `optimization-v3-fixes-v1/` + in-place fixes to prescreener/throttle/cascade/builder-gate | prescreener spec-missing→SKIP (not silent PASS); throttle CancelledError/local-error/FIFO; cascade evidence_any_of alignment; gate pre-check before attempt write | 26 new tests all green | Cross-piece zero drift (backfill metrics byte-identical) |

Video policy (selective on/off) was produced but user ruled: all models record video by default — full audit replay capability for every model's scoring quality.

## Build Guard (2026-11-16 18:10)

| Piece | Directory | What it does | Tests |
|---|---|---|---|
| DNS preflight + build budget + integration | `optimization-build-guard-v1/` | Pre-build DNS health probe (1s, 3-strike window close); complexity-tiered max_tokens (16K/32K/64K per user ruling); per-parent build cap=3 with MAIN escalation; P0-A invoke chain integration | 67/67 (3 interpreters, 2 runners) |
