# optimization-attribution-ledger-v1 — P5-D 归因分解账本

HardBench37 评估协议优化 P5-D。上游动机：Agent C
（`diagnostic-anonymous-quality-v5`）发现 63.7%（137/215）的 FAIL criterion
是 `evidence_type='undiscover'`（原子全 UNKNOWN，行为既未被证明也未被证伪），
即"证据管线未采到"而非"游戏缺行为"。本账本按 host-validation 拒收原因把
全部 FAIL 票/FAIL criterion 重新归因，给出"真失败率 vs 表观失败率"的修正数，
使跨模型比较建立在可比口径上。

零 API、零凭据、对全部输入只读；所有产物仅写入本目录（增量、可重跑）。

## 运行

```bash
cd optimization-attribution-ledger-v1
python3 attribution_ledger.py            # 默认 root=上一级目录, out=本目录
python3 -m pytest tests -q               # 单元+端到端测试（合成夹具，无网络）
```

可选参数：`--root <workspace>`、`--gp <goal-progress.json>`、`--out <dir>`。
重跑结果确定（除 `generated_at`）。

## 数据口径（与 Agent C 完全对齐，已逐一复核）

- 父项：`goal-progress.json` → `parent_records` 中 `status=COMPLETED` 的
  343 项（judge：MiniMax 307 / step 30 / glm 6；同一 (task,parent) 无重复）。
- 票：`<output>/<task>/<parent>/<selected_attempt>/slots/*.json`
  （`judgment_completed=true` 的最终票，共 1950 张 = 975 对 × 2；FAIL 195 张）。
- host 拒收：`invocations/<id>/host-validation.json`（经 `process.json.name`
  索引到 `judgment-<slot>-aN`；COMPLETED 集内 judgment 尝试 2124 次、拒收 174 次）。
- criterion：同目录 `result.json` 的 `results[]`（343 行：PASS 128 / FAIL 215，
  其中 scene FAIL 78 + undiscover 137 —— 复现 Agent C 的 63.7%）。
- 对级口径复核：PP 496 / UU 350 / FF 89 / 分歧 40（U/P 23、U/F 8、P/F 9），
  与 Agent C Q2 表完全一致。

## 归因类别与判定规则

| 类别 | 判定规则 |
|---|---|
| `game_behavior_absent`（真失败） | 最终 FAIL 票被 host 采信（valid=true）且带决定性证据：`failure_evidence.basis='observed_counterexample'`（运行时反例）或 `failure_basis='source_proven_missing'`/`missing_feature_evidence.scope='necessary_behavior_absent'`（源码证明缺失） |
| `evidence_pipeline_gap`（管线失败） | ① host 拒收原因属引用/模态/锚点类（见下表）；② criterion 全 UNKNOWN 且零拒收（计划/采集未演示该行为，对应 Agent C 的 T035 C6#12 桥塌案例）；③ 重复判票分歧（repeat split）被协议归为 undiscover |
| `binding_defect`（绑定缺陷） | host 拒收原因属 required_phase / observe_window / trigger_phase / document-clock 结构性规则 |
| `unknown_attribution` | 磁盘证据不足以归因（如 parsed 缺失且无可用拒收原因） |

拒收原因子类表（`classify_rejection_reason`，绑定类优先于管线类）：

- binding_defect：`required_phase_document_clock`、`observe_window_pre_input`、
  `required_phase_not_established`、`trigger_phase_navigation`
- evidence_pipeline_gap：`native_event_record_missing`、
  `contract_evidence_kind_missing`（模态缺失）、`no_post_action_evidence`、
  `source_attribution_incomplete`、`atomic_evidence_reference_invalid`、
  `contract_quote_mismatch`（引用错误）、`rendered_evidence_insufficient`、
  `judge_output_non_object`

关键裁决（详见 report Caveats）：

1. 修复后仍达决定性 FAIL 的票保持 `game_behavior_absent`，拒收史保留在
   `prior_rejection_subtypes`（195 张 FAIL 票中 18 张曾遭拒收后修复）。
2. **repeat split 归管线不归游戏**：14 行 undiscover 的槽里存在决定性 FAIL 票，
   但其 repeat 判成 UNKNOWN/PASS，协议把分歧 resolve 成 UNKNOWN。两次采集同一
   冻结场景不一致是采集一致性失败，不是游戏缺行为的证明
   （票混：FAIL/PASS 7、FAIL/UNKNOWN 6、FAIL/UNKNOWN/PASS 1）。
3. T111/H08 的 `required_phase_not_established` 拒收在重试中被修复，其行
   undiscover 的直接原因是 repeat split，故归管线（拒收子类仍记录在案）。

## 结果（2026-11-17 全量运行）

Criterion 级（343 判 128 过）：

| 归因 | 行数 | 占 343 | 占 215 FAIL |
|---|---|---|---|
| 表观 FAIL（官方口径） | 215 | 62.68% | 100% |
| `game_behavior_absent`（真失败） | 78 | **22.74%** | 36.28% |
| `evidence_pipeline_gap` | 137 | 39.94% | 63.72% |
| └ judge_unknown_no_host_rejection | 95 | | 44.19% |
| └ host_rejected_then_unknown | 28 | | 13.02% |
| └ repeat_split_disagreement | 14 | | 6.51% |
| `binding_defect` | 0 | 0% | 0% |
| `unknown_attribution` | 0 | 0% | 0% |

- **修正结论：表观失败率 62.68% → 真失败率 22.74%**
  （敏感区间 [22.74%, 26.82%]，上界=把 14 行 split FAIL 票算作游戏侧）。
  63.72% 的表观 FAIL 不主张"游戏缺行为"，与 Agent C 的 63.7% 完全吻合。
- 票级：195/1950 张 FAIL 票全部带决定性 host 采信证据
  （175 observed_counterexample + 20 source_proven_missing）；
  表观=真=10.0%（票级没有管线稀释——稀释发生在 criterion 汇总层）。
- 被 host 拒掉的 FAIL 尝试票 24 张（8 缺合同证据模态、7 引文不精确、
  6 缺原生事件记录、2 缺动作后证据、1 required_phase）——这些票从未进入
  任何统计，是"FAIL 被管线吞掉"的直接痕迹。
- 双 FAIL 对（89 对）：归因一致率 100%（89/89），决定性依据一致率 95.51%
  （85/89）——**双 FAIL 判定在归因维度高度可重复**，跨模型比较用真失败率
  不会引入判票噪声。
- 任务级修正幅度差异巨大（真/表观）：T097 50.0/87.5、T115 50.0/100.0、
  T010 9.09/100.0、T003 0/83.33、T014 0/35.71 —— 任何任务维度的模型对比
  必须用本账本的分任务表（attribution-summary.json `per_task`）。
- binding_defect=0 的原因：Agent C 验证过的绑定缺陷范例（T012/C5#10
  observe_window、T017/C6#10 document clock）已收口不在 COMPLETED 集；
  集内唯一绑定类拒收（T111/H08）已被重试修复。分类法保留，供收口人群
  （P3-2 intake 门禁的 149 项"需补救"）复用。

## 产物清单

| 文件 | 内容 |
|---|---|
| `attribution_ledger.py` | 主脚本：分类器 + 双层账本 + 双 FAIL 对交叉 + 汇总/报告生成 |
| `ledger-votes.json` | 195 张最终 FAIL 票逐张归因（含拒收史）+ 24 张被拒 FAIL 尝试票 |
| `ledger-criteria.json` | 215 行 FAIL criterion 逐行归因（含子类、票混、拒收子类） |
| `attribution-summary.json` | 全局/分任务/分 judge 汇总、修正率、敏感区间、FF 对交叉 |
| `attribution-report.md` | 人读版报告（本 README 数字的单次快照以 report 为准） |
| `manifest.json` | 运行参数、规模、问题清单（problems） |
| `tests/test_attribution_ledger.py` | 21 项测试：分类法逐条、合并优先级、端到端夹具、确定性 |

## 使用建议（跨模型比较）

1. 主指标用 `per_task` 的 `true_fail_rate_pct`（下界）并在脚注给出上界
   `true_fail_rate_upper_bound_pct`；不要直接用表观 FAIL 率。
2. `judge_unknown_no_host_rejection`（95 行）是最大的单一管线桶——它混合了
   "计划采不到"与"采集执行失败"，如需进一步拆分需读各父项采集日志（本账本
   未越权改判）。
3. 本 workspace 343 父项全部为 opus5.5 构建；跨模型结论需在其他模型的
   COMPLETED 集上重跑本脚本后按同口径合并。
