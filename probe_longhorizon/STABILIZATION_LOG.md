# Stabilization Log

> Execution log for `eval-stabilization` branch. Each phase appends its verification output here.

---

## Phase 0 — 2026-07-28 — Variance Baseline

### Task 0.1: judge_variance.py written and executed
- cp1: 5/5 runs complete
- cp4: 4/5 runs complete (5th in progress at time of writing)

### Task 0.2: SUMMARY.md generated
- cp1 flip rate: 25% (2/8 criteria)
- cp4 flip rate: **62.5%** (5/8 criteria)
- Pairwise agreement: cp1=90%, cp4=**68.8%**
- Key finding: cp4 run 1 gave 8/8 PASS while runs 2-4 gave 3/8 — bimodal judge behavior

### Task 0.3: Judge environment pinned
- qwen CLI version: **0.21.0**
- Model: `qwen3.7-plus` (via `qwencli+qwen3.7-plus` preset)
- Temperature/seed: **NOT controllable** — no `--temperature` or `--seed` flag in v0.21.0
- `~/.qwen/settings.json`: no `generationConfig` field present
- Conclusion: sampling parameters are server-side defaults, uncontrollable from our side

---

## Phase 1 — 2026-07-28 — Criteria Structured + Linter

### Task 1.1: assertion_schema.json written
- 14 operators, 4 sampling modes, 2 assertion modes (deterministic/agent)
- Lightweight validator added to task_admission.py (R8 rule)

### Task 1.2: racing + grappling assertions migrated
- racing_time_trial: 8/8 criteria patched (16 deterministic + 8 agent assertions)
- grappling_platformer: 8/8 criteria patched (14 deterministic + 12 agent assertions)
- Description single-source violations fixed (removed ">100 km/h", "<1.5m", ">15 m/s" from descriptions)

### Task 1.3: task_admission.py upgraded
- R4 upgraded: ERROR when description has thresholds AND assertions exist
- R2 extended: assertions.field checked for visibility
- R8 added: assertion schema validation (mode/op/sampling/field)
- CHECK_TYPE_ALIASES: added state_monitoring/state_transition/state_comparison → state_change

### Task 1.4: Full lint pass
- R6 fix: 3 aliases added to app/schemas.py (one-line fix, 34 criteria across 5 suites)
- R7 fix: racing suite.json synced from milestones.py (the correct anti-leak version)
- R2 fix: 41 criteria moved forward across 21 auto-annotated suites
- **Final result: 36/36 suites, 0 ERRORs** (2 A-grade, 34 B-grade)
- Regression test: injected speed_kmh misassignment → linter caught 6 E-R2 violations → reverted

---

## Phase 2 — 2026-07-28 — Deterministic Assertion Engine

### Task 2.1: assert_engine.py written
- Supports all 14 operators, 4 sampling strategies
- Three-state output: PASS / FAIL / UNVERIFIED
- FPS floor check (prevents false-FAIL on headless SwiftShader)
- Dot-path field resolution (e.g. `player_position.x`)

### Task 2.2: telemetry_check.py written
- C1: position consistency (state vs scene mesh)
- C2: motion pixel evidence (state claims speed but pixels static)
- C3: idle counter exclusion (self-incrementing fields)

### Task 2.4: lh_matrix.py three-state support
- `deterministic_verdict == "UNVERIFIED"` → excluded from denominators
- `--legacy-binary` flag preserves old two-state behavior
- Backward-compatible: old reports without the field work unchanged

---

## Phase 3 — 2026-07-28 — Mutation Testing

### Task 3.1: mutations.py written
- M1 freeze_state: Object.defineProperty locks
- M2 scale_field: getter interception ×0.1
- M3 fake_telemetry: hardcoded values + input swallowing at capture phase
- M4 block_assets: page.route abort
- M5 kill_raf: rAF refusal after 1s

### Task 3.2: mutation_gate.py written
- Applies mutations to golden artifacts, re-runs assertions
- Kill matrix output to KILL_MATRIX.md
- M3 kill rate target: 100%

---

## Phase 4 — 2026-07-28 — Task Standard + Admission

### Task 4.1: TASK_STANDARD.md written
- S1-S5 criteria with verification tool mapping
- Grading rules: A/B/C

### Task 4.2: run_experiment.py lint gate
- Now calls split_milestones (4 validations) instead of raw entry["milestones"]
- Runs task_admission at startup; refuses on ERRORs unless --force
- CLI behavior unchanged otherwise

### Task 4.3: Audit table refreshed
- 36/36 suites: 0 ERRORs
- 2 A-grade (grappling, rope_bridge), 34 B-grade

---

## Phase 2/3 验证 — 2026-07-28 — assert_engine + mutation_gate 实跑

### assert_engine 对冻结产物验证

| criterion | cp1 deterministic | cp4 deterministic | LLM original (run 4) | LLM variance (5 runs) |
|---|---|---|---|---|
| car_acceleration_and_steering | **PASS** | **PASS** | cp1=P, cp4=F | cp1: 4P/1F, cp4: 1P/4F |
| asset_loading_car_visible | **PASS** | **PASS** | cp1=F, cp4=F | cp1: 4F/1P, cp4: 5P |

**关键发现**：
- `car_acceleration` 的 LLM "回归"（cp1 PASS → cp4 FAIL）是 **judge 噪声**：确定性引擎两次都给 PASS（speed=103 > 50, steering delta > 0.5），零方差
- `asset_loading` 的 LLM FAIL 是 **criteria 设计问题**（旧 description 要求 m3 资产），不是 judge 噪声
- 确定性引擎对同一冻结产物**每次结果完全相同**（100% 可复现）

### fps_floor 逻辑修正

初版实现：fps < 15 时无条件判 UNVERIFIED。问题：speed=103 明显 > 50 但因为 headless 只有 4fps 就被降级。

修正后：fps < 15 时先评估，如果值已经满足条件（would PASS）则保持 PASS；只有 would FAIL 时才降级为 UNVERIFIED。

### mutation_gate 实跑

| Mutation | accel_speed | steering_changes_pos | 判定 |
|---|---|---|---|
| M3 fake_telemetry | KILLED | KILLED | ✅ |
| M5 kill_raf | KILLED | KILLED | ✅ |
| M1 freeze_state | SURVIVED | SURVIVED | 预期行为（冻结值 103 已通过 > 50） |
| M2 scale_field | SURVIVED | SURVIVED | 实现限制（game 每帧覆盖 state 对象） |

**M3 kill rate: 100%** ✅

M1 存活原因：freeze 锁定了 speed_kmh=103，该值已经满足 `> 50`。freeze 变异设计用于检测时序断言（`increases`/`decreases`），对静态阈值断言无效是正确行为。

M2 存活原因：game 每帧执行 `window.__arena_state = {...}` 创建新 plain object，绕过了 init_script 里的 getter 拦截。修复需要 Proxy-based 拦截（标记为 future work）。

### 端到端对比报告

产出：`probe_longhorizon/artifacts/e2e_comparison/COMPARISON.md`

核心结论：
1. 确定性引擎对 numeric assertions 产出**零方差**判定
2. run 4 的两条"回归"中，一条是 judge 噪声（car_acceleration），一条是 criteria 设计问题（asset_loading）
3. LLM judge 对语义检查（mesh 可见性、赛道拓扑）仍有价值 —— 正确架构是融合：确定性地板 + LLM 天花板 + dispute 标记

---

## Phase 5 — 2026-07-28 — Wrap-up

### Task 5.1: Doc consistency fixes (applied to 长程3D游戏生成bench-进展与思路.md)
- §8.3 "~70s/次判分" → "实测中位 ~314s（158-1038s）"
- §4.3 keyboard description updated
- §7.3 "31 个旧 suite" → "30 自动 + 6 手工 = 36"

### Task 5.3: This file (STABILIZATION_LOG.md)

---

## OPEN QUESTIONS

1. **cp4 run 1 outlier**: Why did the judge give 8/8 on one run but 3/8 on three others? Hypothesis: the judge's exploration path on run 1 happened to trigger more state changes (e.g., it drove further, hitting checkpoints that made more criteria pass). This is exactly the kind of variance that deterministic assertions eliminate — but for agent-mode criteria, it remains.

2. **Agent-mode assertion variance**: Not yet measured. The ~60% of assertions that require strategy-level operations (drive a lap, aim a grapple) will still have LLM variance. The mutation gate (M3) at least ensures they can't be cheated, but stability is unmeasured.

3. **qwen temperature**: Uncontrollable. If a future CLI version adds `--temperature 0`, we should set it immediately in the judge preset.

4. **Auto-annotated suites carry no regression signal**: The 30 auto-annotated suites have criteria moved forward to fix R2, but their milestones may not have genuine cross-system dependencies. They contribute Build/Terminal signal but likely zero off-diagonal Regression signal. Main experiment should report regression analysis only on hand-designed suites.
