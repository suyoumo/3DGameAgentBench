# optimization-audit-generalize-v1 — 审计脚本泛化（P6-1）

工作根目录：`/Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111`
（下文称 `ROOT/`；本目录为 `ROOT/optimization-audit-generalize-v1/`。）

## 1. 问题

`ROOT/audit_goal_progress.py`（v1，4,108 行）把 37 题评估的全部历史批次结构硬编码在 Python
字面量里。每出一个新批次，终报（goal-progress.json）链路必须先改脚本加映射，否则新批次在
审计中不可见（v8a/v7 评审判定为“新批次终报必断链”的硬阻断）。验证时实测：ROOT 下有
92 个带 progress.json 但 v1 未登记的 output 目录（v85–v102 时代的重试/失败/收口证据批次）。

## 2. v1 硬编码结构分析

| 类别 | 内容 | v1 中的形态 | v2 处理 |
| --- | --- | --- | --- |
| 批次映射（output→manifest） | 24 个 collect 层字典 + BASE_OUTPUTS(10) + T095 优先级(10)，共 145 对绑定；另 16 个 resource-only 输出（无 manifest） | 模块级字面量常量（第 15–343 行） | 外部 plan JSON（成员）+ 运行期 sha 解析（绑定） |
| 质量 hold / overlay 注册表 | quality-holds 主册 + supplemental/coverage/sourceproof/h11 + event-evidence + rubric contract review×4 + final review×4 + T121/T151 专项，共 16 个 JSON | 已经是外部文件，但文件路径硬编码为常量 | 路径作为数据钉在 plan；处理逻辑逐字保留 |
| 收口附录 | `diagnostic-batch-terminal-adjudication-20261116/main-ruling.json`（终态裁决 + supplementary_appendix） | v1 完全不加载 | 自动发现 + sha 校验 + 新报告字段 |
| 通用逻辑 | collect/守卫/lineage 校验/质量 overlay/资源核算/报告生成（约 3,700 行） | 通用但与常量耦合 | 逐字保留，改为消费 plan 派生的同名常量 |

### 2.1 v1 映射的三种绑定形态（v2 解析器的依据）

1. **内容寻址（主流）**：输出目录内 `frozen-batch.json` 的 `manifest_sha256` 唯一指向某个
   manifest 文件。实测 145 对绑定中 142 对可纯 sha 解析，且全库 243 个候选 manifest 零 sha 碰撞。
   版本漂移（v36b→v36、v13b→v13、v67→v68、trio-v83/v85→manifest-trio-v82）天然被吸收。
2. **同目录 manifest**：嵌套布局 `pending-*/t0XX-cY-N/output` ↔ 同级 `manifest.json`（3 对）。
3. **命名约定（兜底）**：`output-shard-NN-vK`→`manifest-shard-NN.json`、`output-tXXX-vK`→
   `manifest-tXXX.json`、`output-<label>`→`manifest-<label>.json`（1 个目录不存在的 v52 走此路径）。

## 3. v2 设计（audit_goal_progress_v2.py）

核心原则：**层次语义保留、成员关系数据化、绑定关系运行期解析、新批次零登记**。

```
audit-layer-plan-hardbench37-v1.json   ← export_layer_plan.py 从 v1 一次性导出的数据
        │  25 个层（成员=输出目录列表，顺序保留 v1 应用序）
        │  base_outputs(10) + resource_only(16) + registries(16) + t095 外部根
        │  new_batch_policy.cutoff = 计划内批次最大 finished_at
        ▼
audit_goal_progress_v2.py
  ├─ resolve_manifest()      sha→同目录→命名约定 三级解析（无硬编码映射）
  ├─ discover_unknown_batches() 检查直接子目录，并递归扫描批次前缀目录（含 t095-repair 外部根）
  │     ├─ FINISHED + cutoff 之后的 finished_at + 有效审批 → continuation 校验
  │     └─ 在途 / 部分完成 / 未批准 / 绑定失败 → 不进入正式选择与资源记账
  ├─ discover_main_ruling()  自动加载收口附录（schema+candidates.json sha 校验）
  ├─ 质量hold/overlay        外部 JSON 注册表驱动（逻辑逐字保留 v1）
  └─ main()                  与 v1 相同的选择管线（含全部守卫与 lineage 校验器）
```

### 3.1 新批次语义（泛化目标）

- **先诊断，后审批**：步骤 10 仅生成本批诊断。步骤 14 在真实批次通过终态裁决和配置核验
  后，先原子写入 run output 内的 `publication-approval.json`，再调用正式审计。
  发现要求 `status=FINISHED` 与 cutoff 之后带时区的 `finished_at`；`started_at` 不作兜底。
- **部分完成不发布**：步骤 09 返回 `PARTIAL_COMPLETED_WITH_FAILURES` 时，即使 driver
  已写 `FINISHED`、步骤 14 已生成批次报告，也只能做本批诊断。已留存的健康父项和缺评
  仍可见，但不改变全局选择、正式资源记账或报告历史。
- **整批校验后应用**：新批次需通过双判、wire、调用条件、分组重放及冻结绑定校验。
  所有父项通过后才应用替换；后续父项失败不会留下前面父项的更新。
  若指定批次未发现、未获批准或校验延期，正式审计以非零退出，不替换正典报告。
- **次序确定**：按 `finished_at` 对应的实际时间及路径排序；同父级最早的 `COMPLETED`
  先入选，后续批次不覆盖已完成结果。
- **历史不可变**：已冻结的 plan 映射不要求新回执。旧资源目录来自 plan 和 SHA 固定的
  `goal-progress-v2-run.json`；不再扫描未获批准的新目录来扩展资源账本。
- cutoff 随 plan 数据推进（重新导出 plan 时自动取计划内批次的最大 finished_at），也可用
  `HARDBENCH_AUDIT_LAYER_PLAN` 环境变量指向修改过 cutoff 的 plan 副本。

### 3.2 输出兼容性

`goal-progress.json` 保持 schema `hardbench37-goal-progress/v1` 与 v1 全部既有字段；
仅新增（向后兼容）：

- `audit_engine`（引擎标识、plan 路径+sha256、manifest 绑定策略、cutoff、已应用新批次）
- `discovery`（扫描/已知/未知/合格计数；沙箱报告另含 deferred 校验错误）
- `discovered_unregistered_batches`（未入选未知批次明细，仅沙箱报告保留）
- `discovered_batch_status` / `discovered_continuation_attempts`（新批次的运行状态与尝试记录）
- `closure_main_ruling`（收口附录全文 + sha + candidates 校验 + 补充附录证据检查）

### 3.3 审批回执

`publication-approval.json` 的 `schema` 为 `hardbench37-publication-approval/v1`。
必填字段：`batch_id`、`output`、`manifest`、`manifest_sha256`、`frozen_batch_sha256`、
`progress_sha256`、`adjudication`、`adjudication_sha256`、`config_report`、
`config_report_sha256`、`guard_state`、`guard_state_sha256`。
路径为解析后的绝对路径，哈希按文件原始字节计算。`output` 必须与实际输出匹配，manifest
还必须匹配 `frozen-batch.json`。裁决须绑定相同批次与 `facts.run_output`，为非 dry-run 的
`AUTO/COMPLETE`，确认 `REAL`、`COMPLETED_NO_RELAUNCH`、`config_verify=PASS` 及所有父项
槽位完成。配置核验须绑定相同 workspace 且 `warn_new=0`；guard 须为真实的
`COMPLETED_NO_RELAUNCH`。回执校验绑定本地文件，不替代 orchestrator 对实际 launcher 和
MAIN 接受记录的核验。

## 4. 使用

```bash
cd ROOT/optimization-audit-generalize-v1

# 校验而不写任何文件（与 v1 --prepare-only 相同口径）
python3 -I audit_goal_progress_v2.py --prepare-only

# 写全量沙箱报告（不动正典、历史快照或冻结兼容报告）
python3 -I audit_goal_progress_v2.py --output ./goal-progress-sandbox.json

# 只诊断指定批次；解析器找不到 manifest 时显式提供，仍校验冻结哈希
python3 -I audit_goal_progress_v2.py \
  --diagnostic-batch /path/to/run-output --diagnostic-manifest /path/to/manifest.json \
  --output ./diagnostic-goal-progress.json

# 正式发布（orchestrator 先写审批回执）
python3 -I audit_goal_progress_v2.py --require-approved-batch /path/to/run-output

# 兼容性验收（v2 vs 正典报告 + v2 vs 现盘 v1）
python3 -I run_compat_check.py

# 离线测试（私有历史数据不在本机时跳过兼容回放）
python3 -m pytest -q
```

正式写入要求 `--require-approved-batch`；`--output` 可省略或指定 `ROOT/goal-progress.json`。
正式审计从重算到替换均持有 `.goal-progress.lock`，替换前复核审批哈希并写内容寻址历史
快照。正式与本地报告均原子替换。诊断要求显式本地 `--output`，不写正式锁或历史；
`--prepare-only` 不写文件。脚本不在 `ROOT` 下时，用 `HARDBENCH_AUDIT_ROOT` 指定评估根，
该根须与 `HARDBENCH_AUDIT_LAYER_PLAN` 或默认 plan 一致。

## 5. 兼容性验证结果（2026-11-17，37 题全量数据）

`run_compat_check.py` 判定 **PASS**：

| 对比项 | 结果 |
| --- | --- |
| `completed_by_judge` | IDENTICAL（MiniMax 307 / step 30 / glm 6） |
| `status_counts` | IDENTICAL（COMPLETED 343 / ERROR 138 / PAUSED 5 / NEEDS_RETRY 4 / SKIPPED_SATURATED 11 / NEEDS_ATTENTION 1 / INCOMPLETE_DO_NOT_JUDGE 1） |
| `judgment_pair_metrics` | IDENTICAL（975 对，agreeing 935，decisive 585，issues 空） |
| `parent_records`（超出要求的加强项） | 503 条逐字段全等 |
| `tasks` / `batch_status` / 全部质量字段（holds、rubric overlay、strict 口径） | IDENTICAL |
| 现盘 v1 重跑 vs v2（74 个共享汇总键） | 零分歧 |

已知且有意为之的差异（非选择语义）：

1. `output_mappings` 中 3 个 resource-only 列表改为**排序后输出**（v1 渲染 Python set 的
   hash 迭代序，跨运行不确定；集合成员完全一致）。
2. 2026-11-17 兼容回放的 `resource_outputs` 固定为历史资源集合的一部分，保留当时已
   记账的批次。此后的未知目录不会因在途或输出命名被记账；须获批准并通过审计。
3. 新增字段与 `generated_at`（见 §3.2）。

## 6. v1 → v2 的编辑面（审计要点）

- 头部 333 行字面量常量 → plan 加载器 + 解析器 + 自动发现引擎（约 400 行新代码）。
- `manifest_for` 委托 `resolve_manifest`；`apply_continuation_outputs` 参数化
  （mappings/statuses_sink/defensive）并拆出单批次核心 `_apply_continuation_batch`；
  新批次先校验整个 continuation 再更新父项；正式发布与本批诊断使用不同的 CLI 路径。
- 其余约 3,700 行（含全部 lineage 校验器、质量 overlay、continuation wire/条件/分组校验）
  逐字保留，通过同名常量消费 plan 数据。两模块 API 面差异见 `test_compat_v1_v2.py`
  （v1 无缺失常量/函数）。

## 7. 文件清单

| 文件 | 说明 |
| --- | --- |
| `audit_goal_progress_v2.py` | 泛化版审计引擎（自包含，不 import v1） |
| `audit-layer-plan-hardbench37-v1.json` | 外部层次计划（25 层，历史映射不变） |
| `export_layer_plan.py` | 一次性导出器（v1 常量 → plan JSON，含 cutoff 计算） |
| `run_compat_check.py` | 兼容性验收脚本（PASS/FAIL 判定） |
| `test_discovery.py` | 合成夹具：发现、审批、部分完成诊断、事务性校验、原子替换及跨进程锁 |
| `test_compat_v1_v2.py` | 历史选择、映射及报告兼容性 |
| `goal-progress-v2-run.json` | 2026-11-17 冻结兼容报告，提供 SHA 固定的旧资源目录集合；不可覆盖 |
| `conftest.py` / `pytest.ini` | 测试配置 |

## 8. 限制与后续

- rubric contract/final review 注册表目前固定为 group 1–4 的形状
  （`final_review_overlay` 按组号取 items/reviews/decisions 字段）；出现 group 5+ 需要
  同步扩展该函数与 plan 数据（质量 overlay 领域的既有约束，与批次映射无关）。
- v1 deep lineage 校验器（v27/v29/v33–v38/v45 血缘、T095 零票终态断言等）在 v2 中逐字保留
  并继续对 plan 层生效；它们锚定的个别历史证据文件路径（如
  `manifest-step-t100-c10-7-prebuilt-v42.json` 的 v42_recovery）仍在 main() 内联引用——
  属一次性历史取证，冻结不动。
- 沙箱 `discovery` 明细用于排查拒绝和延期，不参与正式选择。
