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
  ├─ discover_unknown_batches() 扫描 output-/prebuilt-/pending-/diagnostic-/formal-
  │     （含 t095-repair 外部根，深度≤3，要求 progress.json+frozen-batch.json，
  │      排除 runner 单测夹具；不跟随 symlink）
  │     ├─ post-cutoff 未知批次 → 视为在途新工作，走 continuation 全量校验后应用
  │     └─ pre-cutoff / 无时间戳 / 绑定失败 → 仅报告，永不入选
  ├─ discover_main_ruling()  自动加载收口附录（schema+candidates.json sha 校验）
  ├─ 质量hold/overlay        外部 JSON 注册表驱动（逻辑逐字保留 v1）
  └─ main()                  与 v1 相同的选择管线（含全部守卫与 lineage 校验器）
```

### 3.1 新批次语义（泛化目标）

- **零改动接入**：新批次放到 `ROOT/output-*`（或嵌套/preparation 布局），只要
  `finished_at > cutoff`，v2 自动按 continuation 语义应用：完整校验（双判完整、wire/条件/
  分组重放、frozen 绑定、judge 一致、completed 保全），仅整父级 COMPLETED 可替换。
- **不再断链**：对自动发现的新批次采用防御模式（`defensive=True`）——单个坏批次记入
  `discovery.deferred_validation_errors` 与 `discovered_batch_status`，不再让整个终报崩溃。
- **次序确定**：多批次按 (finished_at, started_at, 路径) 排序应用；同父级最早的 COMPLETED
  先入选，后续 COMPLETED 记为 preserved（与 v1 字典序语义一致）。
- **历史不可变**：cutoff 之前的未登记目录（92 个失败/重试/被取代批次）只进
  `discovered_unregistered_batches` 报告节，保证 v1  curated 选择可精确复现。
- cutoff 随 plan 数据推进（重新导出 plan 时自动取计划内批次的最大 finished_at），也可用
  `HARDBENCH_AUDIT_LAYER_PLAN` 环境变量指向修改过 cutoff 的 plan 副本。

### 3.2 输出兼容性

`goal-progress.json` 保持 schema `hardbench37-goal-progress/v1` 与 v1 全部既有字段；
仅新增（向后兼容）：

- `audit_engine`（引擎标识、plan 路径+sha256、manifest 绑定策略、cutoff、已应用新批次）
- `discovery`（扫描/已知/未知/合格计数、deferred 校验错误）
- `discovered_unregistered_batches`（pre-cutoff 未登记批次明细：分类、状态计数、manifest）
- `discovered_batch_status` / `discovered_continuation_attempts`（新批次的运行状态与尝试记录）
- `closure_main_ruling`（收口附录全文 + sha + candidates 校验 + 补充附录证据检查）

## 4. 使用

```bash
cd ROOT/optimization-audit-generalize-v1

# 校验而不写任何文件（与 v1 --prepare-only 相同口径）
python3 -I audit_goal_progress_v2.py --prepare-only

# 写报告到沙箱路径（不动 ROOT/goal-progress.json）
python3 -I audit_goal_progress_v2.py --output ./goal-progress-v2-run.json

# 采用 v2 后写正典报告（行为同 v1：先快照旧文件到 goal-progress-history/）
python3 -I audit_goal_progress_v2.py

# 兼容性验收（v2 vs 正典报告 + v2 vs 现盘 v1）
python3 -I run_compat_check.py

# 测试（14 项，含 2 项约 60s 的端到端）
python3 -m pytest -q
```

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
2. `resource_outputs` / `resource_metrics_by_model` 会包含正典报告生成之后落盘的在途批次
   目录（验证时为 `output-minimax2-t012/t017-*-v102-laplace`，2026-11-16 21:4x 创建）——
   **现盘重跑 v1 同样包含它们**（v1 的资源自动发现逻辑相同），属数据演进而非引擎差异。
3. 新增字段与 `generated_at`（见 §3.2）。

## 6. v1 → v2 的编辑面（审计要点）

- 头部 333 行字面量常量 → plan 加载器 + 解析器 + 自动发现引擎（约 400 行新代码）。
- `manifest_for` 委托 `resolve_manifest`；`apply_continuation_outputs` 参数化
  （mappings/statuses_sink/defensive）并拆出单批次核心 `_apply_continuation_batch`；
  `resource_outputs(extra=())`；`write_goal_progress(target=None)`；`main` 加入发现/收口/新字段
  与 `--output` CLI。
- 其余约 3,700 行（含全部 lineage 校验器、质量 overlay、continuation wire/条件/分组校验）
  逐字保留，通过同名常量消费 plan 数据。两模块 API 面差异见 `test_compat_v1_v2.py`
  （v1 无缺失常量/函数）。

## 7. 文件清单

| 文件 | 说明 |
| --- | --- |
| `audit_goal_progress_v2.py` | 泛化版审计引擎（自包含，不 import v1） |
| `audit-layer-plan-hardbench37-v1.json` | 外部层次计划（sha256 `8976df8…dd3a`，25 层） |
| `export_layer_plan.py` | 一次性导出器（v1 常量 → plan JSON，含 cutoff 计算） |
| `run_compat_check.py` | 兼容性验收脚本（PASS/FAIL 判定） |
| `test_discovery.py` | 解析器/自动发现/收口加载单测（合成树，9 项） |
| `test_compat_v1_v2.py` | 端到端兼容测试（2 项 slow + 常量等价 1 项） |
| `goal-progress-v2-run.json` | 沙箱验证产物（本次兼容性运行的 v2 报告） |
| `conftest.py` / `pytest.ini` | 测试配置 |

## 8. 限制与后续

- rubric contract/final review 注册表目前固定为 group 1–4 的形状
  （`final_review_overlay` 按组号取 items/reviews/decisions 字段）；出现 group 5+ 需要
  同步扩展该函数与 plan 数据（质量 overlay 领域的既有约束，与批次映射无关）。
- v1 deep lineage 校验器（v27/v29/v33–v38/v45 血缘、T095 零票终态断言等）在 v2 中逐字保留
  并继续对 plan 层生效；它们锚定的个别历史证据文件路径（如
  `manifest-step-t100-c10-7-prebuilt-v42.json` 的 v42_recovery）仍在 main() 内联引用——
  属一次性历史取证，冻结不动。
- `goal-progress-v2-run.json` 与 `discovery` 报告节会让未登记历史批次首次可见（92 个
  pre-cutoff 目录），供终报对账；它们不参与选择。
