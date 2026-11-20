# optimization-batch-orchestrator-v1 — P5-B 批量编排自动化

HardBench37 评估协议优化 **P5-B**（新批次就绪度最后一件）。上游依据：
`diagnostic-anonymous-review-v4b/summary.md` S2-3/附A（13 步最短路径中 8 步已
自动化、5 步 agent/人工、2 件缺失）；P5-A（`optimization-actor-merge-v1`）补齐
缺失件之一后，本件把**从 spec 到 final report 的 14 步**串成一条
`batch_orchestrator.py` 编排链：自动执行、状态落盘、断点续跑、失败暂停通知。

管线位置（intake README 顺序）：`intake门禁 → builder合同 → P0-B预筛 →
DNS预检 → build预算 → P0-A实例化launcher → P1-B限流 → **MAIN签收（人工闸）**
→ launch+监控 → 审计 → P2-C核验 → P5-D归因 → 终态收口判定 → 报告`。

编排器自身零 API、零凭据、零网络（步骤 09 真跑模式除外——那是 MAIN 触发的
launcher 本体）；`--dry-run` 对合成材料全链演练零外部依赖。

## 交付物

| 文件 | 内容 |
|---|---|
| `batch_orchestrator.py` | 核心编排器：14 步注册表 + 状态机 + 断点恢复 + 异常暂停 + 报告生成 |
| `test_batch_orchestrator.py` | 27 项测试（合成 spec/game/候选，零API零凭据）：正常路径 / 失败暂停不重试 / 断点恢复 / intake 不可采短路 / 状态机杂项 |
| `README.md` | 本文件：使用指南 + 14 步自动化矩阵 |

## r11 复审后的语义更新（2026-11-18）

- **step_02**：生产 actor 为 `actor-merged-v2`（P6-5 折叠）。`apply_p6_fold.py` 位于派生链**末尾**（全部验证之后）；v1 已发布而 v2 缺失时 `actor_v2_fold_missing` 失败（不回退 v1）；fold 对半建 v2 树（无指纹）自动清除重建。
- **step_10 / step_14**：内置泛化审计引擎先写本批诊断，核验与裁决通过后才写正式 `goal-progress.json`。
- **step_13**：gate 人裁消费扫描 run-output 的 `gate--*.json`——**生产 launcher 尚未接线 prescreen-gate**（r11 R11-03 诚实标注），扫描保留、接线后即生效。

## 用法

```bash
cd /Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111

# 0) 查看 14 步自动化矩阵
python3 -I optimization-batch-orchestrator-v1/batch_orchestrator.py --list-steps

# 1) dry-run 全链演练（合成/真实材料均可，零API零凭据）：
#    离线工具真跑（intake/prescreen/dns --self-check/build_budget/
#    verify_configs/限流库导入），不可离线步骤返回 MOCK/SKIP；
#    --auto-accept 用模拟 MAIN 签收贯通步骤 09-14。
python3 -I optimization-batch-orchestrator-v1/batch_orchestrator.py \
    --spec-dir <step-specifications> --game-dir <游戏源码根> \
    --candidates-dir <候选根> --output-dir batch-out \
    --judge-config judge-config.json --dry-run --auto-accept

# 2) 真·新批次（分三段）：
#    2a) 前段（步骤 01-07，全部离线或预检）：
python3 -I optimization-batch-orchestrator-v1/batch_orchestrator.py \
    --spec-dir ... --game-dir ... --candidates-dir ... \
    --output-dir batch-out --judge-config judge-config.json
#        → 停在步骤 08 AWAITING_MAIN，notifications/ 下有 MAIN 签收指引
#    2b) MAIN 审查模板与限额后把签收写入 profile 目录 main-acceptance.json
#        （accepted=true），然后：
python3 -I optimization-batch-orchestrator-v1/batch_orchestrator.py \
    --output-dir batch-out --resume --profile <launch-profile.json>
#    2c) 步骤 09 真跑（唯一需 JUDGE_API_KEY 的环节，由 MAIN 注入环境变量，
#        编排器子进程主动剔除凭据环境、自身不读凭据）
# 3) 断点续跑 / 显式重试（编排器从不自动重试失败步骤）：
python3 -I optimization-batch-orchestrator-v1/batch_orchestrator.py \
    --output-dir batch-out --resume                       # 从任意断点续跑
python3 -I ... --output-dir batch-out --resume \
    --force-rerun 03_prescreen                            # 根因修复后重置该步及后续
```

退出码：`0` 表示受控停止，不一定已发布。查看 `batch-state.json` 的 `batch_status`
及步骤 14 的 `publication.status`。`2` 表示步骤失败暂停；`3` 表示用法或状态错误。

真实批次需要冻结的 `actor-evidence-v61` 和与 `--root` 匹配的审计层计划；
普通代码 checkout 不包含历史语料。步骤 06 会在 launcher 预检前离线验证审计计划，
不会使用当前 `app/` 代替冻结 runner。步骤 09 真派发前要求当前进程已对相同 profile
完成这两项检查；旧状态的 MOCK/PASS 或 `--steps` 子集不会跳过检查。
用独立审计根时，须将 `HARDBENCH_AUDIT_LAYER_PLAN`
设为对应计划的绝对路径。正式配置允许实发采样参数时，在 `expect_matrix` 中声明期望值，
不要用警告豁免代替参数校验。

### 参数

| 参数 | 说明 |
|---|---|
| `--spec-dir` | step-specifications 目录（`T###.json`，detailed_rubrics 结构） |
| `--game-dir` | 游戏源码根：按 `<game-dir>/T###/source/index.html` → `<game-dir>/T###/` → `<game-dir>/source/` → `<game-dir>/` 顺序解析 |
| `--output-dir` | 批次输出根：`batch-state.json`、`logs/`、`artifacts/`、`notifications/`、`profiles/`、`run-output/`（dry-run）、`final-report.md` |
| `--judge-config` | judge 配置（schema `batch-orchestrator-judge-config/v1`，见下） |
| `--candidates-dir` | 候选父项根（`…/T###/C##[#N]/candidate.json`，供步骤 03/05） |
| `--profile` | P0-A launch profile JSON（真跑步骤 06 `--check`、08 模板、09 `--launch` 必需） |
| `--root` | 编排工具与正式审计语料根；必须匹配审计层计划中的 `root` |
| `--dry-run` | 零API零凭据全链演练 |
| `--auto-accept` | **仅 dry-run**：模拟 MAIN 签收贯通 09-14 |
| `--resume` / `--force-rerun <step>` / `--force-restart` | 断点续跑 / 显式重置（失败步骤断不会自动重试）/ 归档旧状态重开 |
| `--steps` | 只跑子集（如 `01_intake_gate,05_build_budget`），批状态置 PARTIAL |
| `--launch-timeout` / `--audit-timeout` / `--goal-progress` | 首次监控等待、审计超时、归因输入覆盖。监控超时不终止 launcher；不支持替换内置审计脚本 |

### judge-config（schema `batch-orchestrator-judge-config/v1`）

```jsonc
{
  "schema": "batch-orchestrator-judge-config/v1",
  "judge_model": "…",                    // 步骤 09 dry-run 合成 invocation 用
  "policy": { … },                       // P0-A profile policy 键（步骤 06 骨架）
  "concurrency": {"effective_send_gate": 4},
  "providers": [{"name": "glm", "base_url": "https://…"}],  // 步骤 04 预检
  "expect_matrix": "path/to/expect.json",   // 可选：步骤 11 --expect
  "known_differences": "path/to/known.json",// 可选：步骤 11 --known
  "preregistered_boundaries": { … }      // 可选：步骤 13 预注册边界（覆盖默认）
}
```

## 14 步自动化矩阵

| # | step-id | 步骤 | 工具/件 | 真跑自动化 | dry-run 策略 | 失败/特判语义 |
|---|---|---|---|---|---|---|
| 01 | `01_intake_gate` | 入场可行性门禁 | P3-2 `intake_check.py` | **全自动** | 真跑（零API） | exit2 不可采→02-12 短路 SKIP（BLOCKED 不算失败）；exit1 需补救→WARN 继续 |
| 02 | `02_actor_derive` | 生产 actor 合成 | P5-A `optimization-actor-merge-v1` 五步链 | **全自动**（publish-once 幂等：已发布→PASS(already_published)，未发布→derive→apply→flip→tests→report） | MOCK（记录 would_run） | 链上任一脚本非零→FAILED 暂停 |
| 03 | `03_prescreen` | 候选预筛 | P0-B `prescreen.py` | **全自动** | 真跑（零API） | exit1 FAIL 机械类→FAILED（候选回修后 `--force-rerun`）；exit3 不可核验→WARN；无候选→SKIP |
| 04 | `04_dns_preflight` | DNS/端点预检 | `dns_preflight.py` | **全自动**（真跑 `--probe`，裸 HEAD 零凭据） | 真跑 `--self-check`（离线引擎冒烟） | 端点不可达→FAILED 暂停（build 队列停，无自动重试）；无 providers→SKIP |
| 05 | `05_build_budget` | build 预算 | `build_budget.py` | **全自动**（编排器从任务 spec 派生带 `parent` 的按父项预算 spec） | 真跑（零API） | 预算拒绝（父项上限3）→FAILED 暂停（需 MAIN 批准） |
| 06 | `06_launcher_instantiate` | launcher 实例化 | P0-A `launch_template.py --check` | **全自动**（需 `--profile`）；无 profile→写骨架 profile 记 MOCK | MOCK（不触冻结 runner/prepare-only 重算） | `--check` 非零→FAILED 暂停 |
| 07 | `07_throttle_integration` | 限流集成 | P1-B `launcher_integration.py` | **全自动**（库导入真验证 + 发出 wiring manifest：Semaphore(N)→AdaptiveSendGate(N)） | 库导入真验证，wiring 记 MOCK | 导入/导出缺失→FAILED |
| 08 | `08_main_acceptance` | MAIN 签收 | `launch_template.py --write-acceptance-template` + 编排器模板 | **人工闸**（自动生成模板后 `AWAITING_HUMAN` 暂停，通知 MAIN；签收物就位后 `--resume` 自动放行） | MOCK 模板；`--auto-accept` 模拟签收（仅 dry-run 合法） | acceptance 存在但 accepted≠true→FAILED |
| 09 | `09_launch_monitor` | 启动、监控和补评 | `launch_template.py --launch` + 回执核验 | 原批只派发一次；符合条件时最多启动一次有界补评 | MOCK：合成 run-output 树供步骤 11 核验 | 未见终态→等待；不合格缺评→WARN；无法核验→FAILED |
| 10 | `10_audit_refresh` | 批次诊断 | `audit_goal_progress_v2.py --diagnostic-batch` | 仅写本批 `artifacts/diagnostic-goal-progress.json` | SKIP（合成批无可验回执） | 非零→FAILED |
| 11 | `11_config_verify` | 配置核验 | P2-C `verify_configs.py` | **全自动** | 真跑（对 dry-run 合成树真扫 C1-C6） | exit1 warn_new>0→WARN，阻止正式发布；exit2→FAILED |
| 12 | `12_attribution` | 归因分解 | P5-D `attribution_ledger.py` | **全自动**（默认使用步骤 10 的批次诊断） | SKIP（合成数据出无意义比率） | 非零→FAILED；无输入→SKIP |
| 13 | `13_terminal_adjudication` | 终态收口判定 | 内置引擎 + 预注册边界 | **自动判定 + 人工逃生口** | 真跑（基于 MOCK launch 指标，标注 basis=MOCK） | 见下「预注册边界」 |
| 14 | `14_report` | 发布与报告 | 内置生成器 + 正式审计 | 仅在配置、全量判票和批次裁决通过后发布；否则仅报告 | 只报告，不发布 | 正式审计失败→FAILED；从不把缺评合入正式结果 |

（`--list-steps` 输出同款矩阵。）

## 状态机与恢复

`<output-dir>/batch-state.json`（原子写）记录每步 `status/attempts/started_at/
finished_at/duration_seconds/mode/exit_code/cmd/artifacts/result/error` 与批次级
`batch_status ∈ {RUNNING, AWAITING_MAIN, WAITING_FOR_RECEIPT, PAUSED, COMPLETED,
PARTIAL, PARTIAL_COMPLETED_WITH_FAILURES, NEEDS_HUMAN}`。

- 步骤状态：`PENDING → RUNNING → {PASS, WARN, MOCK, SKIP, BLOCKED, FAILED,
  AWAITING_HUMAN}`；全部终态除 `AWAITING_HUMAN`（每次 `--resume` 会话开头重置为
  PENDING 以复查签收物）。
- **断点续跑**：`--resume` 跳过全部终态步骤，从第一个 PENDING 继续；带
  `spec_dir/game_dir/output_dir/dry_run` 身份校验，错配即拒绝（exit 3）。
- **监控恢复**：步骤 09 在启动前按正式输出独占记录派发意图。新状态若在记录意图前中断，
  `--resume` 可继续首次派发；若已有意图或 launcher claim，则只核对回执，不重发原批或补评。
  意图存在但没有 claim 时无法证明子进程未启动，不自动重试。旧状态若没有可信派发记录则暂停复核。
  缺评未补齐时保留已验收槽位及失败原因，只做诊断，不发布。
- **有界补评**：冻结 `single` 批次的全部父项必须已有完整审核和取证；仅对可核验的
  `service` / `rate_limit` 失败槽发 `a2`、确认从未发送的槽发原额度 `a1`。
  不重采、不重审、不重发有效 `UNKNOWN`，不处理分组缺员、触发门缺项或保护停机。
  每个原批只有一个 `transient-continuation/` 签收目录和独立的输出目录。
  在步骤 08 **签收前**于原 profile 设置 `"allow_transient_continuation": true`，
  则原签收会列出最多一轮、每失败槽最多一次以及全批调用上限；符合条件的补评可无人值守启动。
  没有该授权的旧批生成独立签收模板，MAIN 签收后 `--resume`。已结束的旧批需要
  `--resume --force-rerun 09_launch_monitor` 才会重新进入步骤 09；不会重发原批。
- **发布**：步骤 14 重新核对原签收、补评签收、完整结果与计分证据的哈希。
  配置警告、未完成、证据变化或审计拒绝均不写正式 `goal-progress.json`。
  审计中断后可复用相同批准。配置报告和裁决若仅重新生成时间戳或耗时，保留原报告字节；
  实质变化仍拒绝复用批准。
- **失败不自动重试**：存在 FAILED 步骤时 `--resume` 直接再次暂停并通知（含每步
  失败原因）；根因修复后用 `--resume --force-rerun <step>` 显式重置该步及其后续。
- **人工闸可重入**：步骤 08 的 `AWAITING_HUMAN` 不锁死批次——MAIN 写入
  `main-acceptance.json`（`accepted=true`）后 `--resume` 自动识别并放行。
- `--force-restart` 归档旧状态到 `<output-dir>/states/` 后重开。
- `--steps` 子集运行置批状态 `PARTIAL`，可配合 `--resume` 增量推进。

## 异常处理

任何步骤失败 → 该步 `FAILED`（记录 reason/details/stdout-stderr 尾部/命令/退出码
到 state 与 `logs/<step>.console.log`）→ 批次 `PAUSED` → `notifications/MAIN-
step-failure-pause-*.md` 写明失败原因与 `--force-rerun` 恢复命令 → 进程 exit 2。
编排器**不自动重试**失败步骤；编排器级内部异常同样走暂停路径（internal_error）。

## 终态收口判定（步骤 13，预注册边界）

默认边界（`judge-config.preregistered_boundaries` 可覆盖对应列表）：

- **AUTO BLOCKED_AT_INTAKE**：intake 判 NOT_ACQUIRABLE（短路路径）。
- **AUTO COMPLETE**：无失败步骤 ∧ launch 终态 COMPLETED_NO_RELAUNCH ∧ 全部
  父项槽位完成 ∧ config_verify PASS ∧ 入场通过；真实运行还要求已签收且无待裁决的门禁警告。
- **NEEDS_HUMAN**：存在失败步骤 / launch 未完成 / 槽位不齐 / config_verify
  未通过 / intake 需补救未解决——写 `adjudication-needs-human` 通知，批次照常
  出报告，终态裁决挂起待 MAIN。
- dry-run 下基于 MOCK launch 指标判定的结果带 `basis: MOCK` 标注，真跑后须重判。

判定书落盘 `artifacts/adjudication.json`（边界全文 + 事实快照 + 决定），
`final_verdict` 写入 state 与报告。

## dry-run 行为规约（零API零凭据）

| 真跑（离线工具） | MOCK | SKIP |
|---|---|---|
| 01 intake、03 prescreen、05 build_budget | 02 actor 派生链（publish-once 不演练） | — |
| 04 dns `--self-check`（离线引擎冒烟） | 06 launcher 实例化（不触冻结 runner） | — |
| 07 限流库导入验证（wiring 记 MOCK） | 08 模板+`--auto-accept` 模拟签收 | — |
| 11 verify_configs（对合成 run 树真扫） | 09 launch（合成 run-output 树） | 10 审计（无可验回执） |
| 13/14 内置引擎/报告（真跑） | — | 12 归因（无真 goal-progress） |

凭据纪律：编排器自身与一切 dry-run/预检/核验子进程主动剔除 `JUDGE_API_KEY`；
唯一例外是真跑步骤 09 的 `--launch` 子进程——透传 MAIN 注入的环境（P0-A
组件 6 闩锁语义：launcher 只认环境注入；编排器自身不读、不记任何凭据值）。

## 测试

```bash
cd optimization-batch-orchestrator-v1
python3 -I test_batch_orchestrator.py    # 或: python3 -m pytest -q
```

27 项全绿（2026-11-17，python3.9）：

- **NormalPathTest**（8）：全链 dry-run 正常路径——状态矩阵逐步断言
  （PASS/MOCK/SKIP 精确分布）、限流库真导入、verify_configs 对合成树真扫
  （invocations=2, warn_new=0）、判定 AUTO COMPLETE（basis=MOCK）、报告/通知/状态完整性。
- **FailurePauseAndNoRetryTest**（5）：prescreen FAIL（C1 quote-not-exact 合成候选）
  → exit 2 / PAUSED / 错误详情落盘 / MAIN 通知含恢复命令；未修复 `--resume`
  不重试（attempts 不变）；修复后 `--force-rerun 03_prescreen` 贯通（03 重跑 2 次、
  01 保持 1 次）。
- **ResumeFromAcceptanceTest**（4）：停在步骤 08 AWAITING_MAIN → `--resume
  --auto-accept` 续跑 COMPLETED；已终态步骤 attempts/finished_at 零变化。
- **IntakeShortCircuitTest**（4）：无 canvas+image 证据类 → 01 BLOCKED（非 FAILED）、
  02-12 SKIP(SHORT_CIRCUIT)、13 AUTO BLOCKED_AT_INTAKE、报告含 NOT_ACQUIRABLE。
- **StateMachineMiscTest**（5）：`--list-steps`、resume 身份错配拒绝（exit 3）、
  无 --resume 二次启动拒绝 + `--force-restart` 归档重开、`--steps` 子集 PARTIAL、
  `--auto-accept` 越出 dry-run 拒绝。

## 与既有件的接口契约

| 步骤 | 调用形态 | 对接文件 |
|---|---|---|
| 01 | `intake_check.py --spec <T.json> --game <dir> --json <out>`；exit 0/1/2/3 → ACQUIRABLE/需补救/不可采/错误 | `optimization-intake-gate-v1/intake_check.py` |
| 02 | 已发布判定 = `actor-merged-v1/` + `actor-fingerprint.json` 在位；否则按序执行五脚本（venv python 优先） | `optimization-actor-merge-v1/README.md` 复现节 |
| 03 | `prescreen.py <parent…> --json <out>`；exit 0/3/1/2 | `optimization-candidate-prescreener-v1/prescreen.py` |
| 04 | `dns_preflight.py --probe <provider.json>`（真）/ `--self-check`（dry-run） | `optimization-build-guard-v1/dns_preflight.py` |
| 05 | `build_budget.py --spec <派生预算spec> --state-dir <out>`（带 `parent`+`atoms/scenarios`） | `optimization-build-guard-v1/build_budget.py` |
| 06/08/09 | `launch_template.py --profile P --check / --write-acceptance-template / --launch --main-acceptance A`；终态读 profile 目录 `launch-state.json` | `optimization-launcher-baseline-v1/launch_template.py` |
| 07 | `python3 -c "import launcher_integration"`（cwd=组件目录）+ wiring manifest | `optimization-adaptive-throttle-v1/launcher_integration.py` |
| 10 / 14 | `audit_goal_progress_v2.py --diagnostic-batch` / `--require-approved-batch` | `optimization-audit-generalize-v1/audit_goal_progress_v2.py` |
| 11 | `verify_configs.py --workspace <run-output> --spec-dir … [--expect --known] --out …` | `optimization-config-verifier-v1/verify_configs.py` |
| 12 | `attribution_ledger.py --gp <goal-progress.json> --out <dir>` | `optimization-attribution-ledger-v1/attribution_ledger.py` |

## 已知边界（如实声明）

- 正式发布还需通过泛化审计的冻结输入和延续性校验；写出批准文件不代表已发布。
- 步骤 06 真跑 `--check` 会执行冻结 actor 的 prepare-only 重算（离线但重）；
  无完整冻结材料（manifest/registry/parents）时编排器只产出骨架 profile（MOCK）。
- 步骤 09 真跑的输出根 = `ROOT/<profile.output_name>`（P0-A 语义），编排器将其
  记入 state 供步骤 11 复用；dry-run 用 `<output-dir>/run-output/`。
- 本件不含凭据、不代签 MAIN：`--auto-accept` 仅 dry-run 合法，真批签收必须由
  MAIN 写入 acceptance 文件。
