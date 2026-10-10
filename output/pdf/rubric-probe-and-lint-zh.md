# Rubric 可判性探针与静态 lint：三层方案（v1）

> 目的：解决"拆分通过率（41.9%）测的是文本质量，不是实机可判性"——把可判性从纸面评审变成可测指标，在烧浏览器和模型调用之前发现问题。
> 状态：第 1 层已落地（含 Golden20 全量数据报告）；第 2 层已备好 T005 双轨迹探针；第 3 层为设计稿，待探针数据回来后定型。

## 第 1 层：静态可判性 lint（零成本，已落地）

**脚本**：`scripts/static_measurability_lint.py`（无仓库依赖，任何分支可跑）。

**输入**：冻结规格 JSON（取 `.detailed_rubrics`）、Golden20 `accepted_rubrics.json`（取 `.batches[]`）、或裸 detailed_rubrics。

```bash
python3 scripts/static_measurability_lint.py <input.json> [--json-out report.json]
```

**规则**（依据 `atomic_scene.py::EVIDENCE_CAPABILITIES` 的执行器能力边界）：

| 规则 | 严重度 | 含义 |
|---|---|---|
| VIDEO_ONLY | HIGH | VISUAL 原子仅以 video 为渲染证据；judge 只收截图，按现状不可判 |
| TEMPORAL_NO_CLOCK | HIGH | duration/interval 无可绑定时钟 |
| THROUGHOUT_NO_STREAM | HIGH | throughout=true 无采样/事件流，两端快照证明不了区间内部 |
| SEQUENCE_NO_ALIGNMENT | MED | sequence 无采样无事件，顺序建立不了 |
| RESPONSE_DELAY_UNPROVABLE | MED | response_delay 仅页面加载上界可证，动作触发型不可推断 |
| VIDEO_ONLY_SOFT | MED | evidence 含 video 但有其他证据补充，可能降级 UNKNOWN |

**Golden20 已发布 874 原子的实测结果**（2026-10-09 数据）：

- **151 个原子（17.3%）静态高险**，222 个原子有各类发现；
- 高险构成：VIDEO_ONLY 141（占绝对大头）、TEMPORAL_NO_CLOCK 10、THROUGHOUT_NO_STREAM 9；
- 高险按维度：VISUAL 142 / LOGIC 9；按类别：UI 67、ENTITY 36、WORLD 27；
- 另有 937 条 open_questions（契约参数缺口）和 29 个未解析片段。

**结论**：即便拆分全通过，也有约 1/6 的原子在实机阶段注定 UNKNOWN——这还只是静态可见的部分。可判性必须实机测量（→ 第 2 层）。

**建议接入点**：长期应挂进 `validate_rubric_specification` 旁（冻结前跑），HIGH 发现不阻断冻结但写入规格元数据。

## 第 2 层：冻结前双轨迹实机探针（已备好，待执行）

**原理**：拆分通过后、正式跑分前，把候选规格指向**两版独立的现成游戏产物**各跑一遍绑定+执行+判定。不产生分数，只产出每条原子的可判性判定。用"两版实现的一致性"代替 golden 当 oracle：都测得出=可判；同因 UNKNOWN=证据模态问题；一 PASS 一 FAIL=真实评测信号（留给正式跑）。

**试点**（已就绪）：
- 题目：T005 Cloud Carnival Kart 3D，CP1（8 条父评分点）
- 双轨迹：`opus5/cp1/` 与 `kimi_k3/rounds/cp1/`（均自包含，本地已确认）
- 清单：`~/Desktop/deepseek_augument/rubric-probe/t005-{opus5,kimik3}-cp1.json`
- prompt 用归一化后的 `prompts/round-01.md`；criteria 取自增强版评分表 C1

**执行**（在 main 分支的 worktree，如 `~/Desktop/deepseek_augument/threejs-arena-probe`）：

```bash
export ARENA_DATA_DIR=~/Desktop/deepseek_augument/rubric-probe/arena-data
uv run arena &                                    # 服务默认 :8400
uv run python -X utf8 scripts/run_folder_trajectory.py \
  ~/Desktop/deepseek_augument/rubric-probe/t005-opus5-cp1.json \
  --id t005-opus5-cp1-probe --api http://127.0.0.1:8400
# 同理 t005-kimik3-cp1.json --id t005-kimik3-cp1-probe
```

**读数**：两份报告的 PASS/FAIL/UNKNOWN 逐原子对照。重点统计：
1. 双轨迹同因 UNKNOWN 的原子（→ 修契约或标注已知不可判）
2. 双轨迹均 PASS 的原子（→ 可判性实证，计为 probe_verified）
3. 分歧原子（→ 保留为正式评测信号；若怀疑绑定错误看证据链）

**成本**：约等于 1 次 CP 评测 × 2 轨迹。正式要跑 K 个模型时，这笔钱从后续避免的无效跑分里赚回。

## 第 3 层：探针元数据进冻结规格（设计稿，待数据定型）

冻结规格增加 `probe_metadata` 块（不改既有字段，schema 版本升级时一并带过）：

```json
"probe_metadata": {
  "probe_runs": [{"trajectory": "opus5", "report_id": "t005-opus5-cp1-probe",
                  "artifact_sha256": "…", "ran_at": "…"}],
  "atoms": {
    "R13-A4": {"verdict": "probe_unknown",
               "cause": "video_only_evidence",
               "decision": "revise_contract" | "accept_known_unknown" | "pending"},
    "…":      {"verdict": "probe_verified"}
  }
}
```

- `verdict ∈ probe_verified / probe_unknown(cause) / probe_conflict(需人裁)`
- 语义复核的拒绝批次 + 探针 conflict 批次合并成**人工仲裁队列**（补上现在缺失的裁定环节）
- 下游覆盖率报告据此区分"文本通过"与"实机验证"，覆盖率有了诚实分母
- 规格**不因探针结果自动改写**：修订 = 重新生成规格 + 新哈希 + 新报告 ID，保持冻结纪律

**定型条件**：T005 双轨迹探针数据回来后，若 probe_unknown 占比显著（>10%），将探针升级为冻结前标准门；否则保持抽样探针。

## 与既有文档的关系

- 跑分流程：`rubric-eval-run-guide-zh.md`；拆分生成：`rubric-decomposition-runbook-zh.md`（同目录）
- 本文档新增的是"冻结质量"维度：lint 管"纸面可判"，探针管"实机可判"，元数据管"结论沉淀"
