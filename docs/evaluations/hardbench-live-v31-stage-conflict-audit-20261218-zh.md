# HardBench live_v3.1 Stage 1 / Stage 2 冲突审计与修正

日期：2026-12-18

## 1. 问题

`live_v3.1` 官方结果按「Stage 1 优先」合并：同一原子只要 `stage1_route_a_v5` 判出 PASS/FAIL，就直接采用，不再看 `stage2_hybrid_v2`。
但 Stage C 曾对 live 模型做过 Stage 1 超时/0 截图恢复；恢复后的 Stage 1 结论可能与更早落盘的 Stage 2（源码）结论相反。归档里两份结果都还在，最终聚合会静默沿用 Stage 1。

本次新增审计工具：`scripts/hardbench_release/audit_live_v31_stage_conflicts.py`。
它不调用 judge，只读取归档中 `stage1_route_a_v5` / `stage2_hybrid_v2` 的 `result.json`，列出冲突原子并按冻结清单复算 IRT-DW2（没有覆盖的题按 `SKIP_MISSING_TASK` 处理，支持 51/58/61 题等部分覆盖模型）。

## 2. 全部 live_v3.1 模型审计结果

对 12m 归档中可解出的 9 个 live 模型（含旧 step5preview / 部分覆盖模型）审计：

| 模型（覆盖题数） | 冲突数 (P→F / F→P) | 冲突权重 | 基线 IRT | 修正 IRT | Δ | doc 当前值 | 结论 |
|---|---:|---:|---:|---:|---:|---:|---|
| **deepseekv4flashvision (65)** | 10 (9 / 1) | 9.67 | 32.50% | **27.56%**（含 T100 override；仅 stage2 覆盖为 28.69%） | **−4.94pp** | 33.3% | **需修正**，overrides 见下 |
| **step5preview_66_20261210 (65)** | 1 (1 / 0) | 3.11 | 37.47% | **36.32%** | **−1.15pp** | 38.2% | **需修正**（`T115.cp10.H12.a01`→FAIL） |
| **gemini3.8 (51)** | 4 (4 / 0) | 1.53 | 29.21% | **28.29%** | **−0.92pp** | 29.2% | **建议修正/复核** 4 个原子 |
| qwen3.8-max (58) | 4 (2 / 2) | 0.79 | 15.52% | 15.33% | −0.19pp | 16.1% | 影响很小 |
| MiniMax-M4 (61) | 1 (1 / 0) | 0.25 | 44.08% | 43.91% | −0.17pp | 45.1% | 影响很小 |
| mimov2.6 (65) | 5 (0 / 5) | 1.02 | 29.91% | 30.43% | +0.52pp | 29.4% | 仅 F→P，无虚高，可不动 |
| geminineon (65) | 1 (0 / 1) | 0.20 | 41.33% | 41.47% | +0.14pp | 40.5% | 仅 F→P，可不动 |
| step5preview 旧 (37) | 1 (0 / 1) | 0.33 | 22.31% | 22.59% | +0.28pp | 22.2% | 仅 F→P，可不动 |
| longcat (40) | 0 | 0 | 25.21% | 25.21% | 0 | 25.6% | 无冲突 |

> 注：
> - 部分覆盖模型的 IRT 只按其已覆盖题（`SKIP_MISSING_TASK`）计算；基线与 doc 的小差异来自归档快照/阶段结果小版本差。
> - frozen_17m 模型在 12m 归档里 `stage1_route_a_v5` 只保留了部分增量结果（61 题 362 原子），无法完成全量 stage 冲突审计。
> - `stage2_overrides_conflicts` 对 F→P 冲突同样采用 Stage 2 结论，所以 mimov2.6 / geminineon / step5preview 旧 的分数会略升；本次 doc 表格把它们列为「可不动」，如需统一规则可一并应用。

### 2.1 deepseekv4flashvision（重点，需修正）

归档 `12m_05_deepseek_models.tar.zst / deepseekv4flashvision`：
- Stage 1: 580 个结果，decided 124；Stage 2: 493 个结果，decided 316
- 10 个冲突（权重合计 9.6703）：9 个 `Stage 1 PASS / Stage 2 FAIL` + 1 个 `Stage 1 FAIL / Stage 2 PASS`（`T013.cp7.C7#1.a03`, w 0.067）
- 另有 `T100.cp10.H09.a01`（w 3.109）：仅 stage1 PASS、无 stage2 记录；Codex 20261217 判 FAIL、其他 8 模型同原子 Codex 0P/8F。建议官方补跑一次 Stage 2；overrides 文件先按 FAIL 计入。

9 个 `PASS → FAIL` 冲突：

| 原子 | 权重 | Stage 1 | Stage 2 | Codex 20261217 | 其他 8 模型 Codex |
|---|---:|---|---|---|---|
| `T063.cp10.H20.a01` | 3.566 | PASS | **FAIL** | FAIL | 1P/3F/4U |
| `T105.cp10.H09.a01` | 2.422 | PASS | **FAIL** | FAIL | 1P/7F |
| `T111.cp10.H12.a01` | 2.393 | PASS | **FAIL** | FAIL | 1P/7F |
| `T035.cp6.H11.a01` | 0.734 | PASS | **FAIL** | UNKNOWN | — |
| `T059.cp10.R2#04.a01` | 0.156 | PASS | **FAIL** | FAIL | 3P/5F |
| `T008.cp9.H06.a03` | 0.136 | PASS | **FAIL** | FAIL | 5P/1F/2U |
| `T145-CP05-P08.a11` | 0.086 | PASS | **FAIL** | UNKNOWN | — |
| `T073.cp9.C9#11.a19` | 0.056 | PASS | **FAIL** | UNKNOWN | — |
| `T089.cp11.H06.a03` | 0.054 | PASS | **FAIL** | FAIL | — |

主要原子为什么是 Stage 2 对：
- `T063.cp10.H20.a01`：Stage 1 说标题页声音图标会变化；Stage 2 检索 `index.html` 全文件无 sound/mute 控件；Codex 也 FAIL。
- `T105.cp10.H09.a01` / `T111.cp10.H12.a01`：Stage 1 运行时采样认为慢帧时间计入；Stage 2 指出 `dt/elapsed` 被 clamp 到 0.1s/0.25s 后加入固定步累加器，慢帧时间永久丢弃。Codex FAIL 引用同一源码。
- `T100.cp10.H09.a01`：`stage1 PASS` 无对应 Stage 2；Codex + 8 个 peer Codex 0P/8F 均指向 FAIL，建议官方补判。

修正后 **27.56%** 与 Codex 26.86% 差约 **−0.7pp**，回到 Codex−官方/final 历史正常范围（−3.8 ~ +0.4pp）；修正前 33.3% vs Codex 26.9%（−6.4pp）为离群。

### 2.2 step5preview_66_20261210（同类问题）

唯一冲突 `T115.cp10.H12.a01`（w 3.109，state_only，`PASS/FAIL`）：
- Stage 1 运行时 PASS；Stage 2 源码 FAIL：`index.html:545` 固定步长 1/60，`3298-3309` 把 elapsed 钳到 ≤0.2s，350ms 慢帧丢 ~150ms，steps 达到 12 还会清空 accumulator。
- 与 deepseekv4flashvision 的 T105/T111 属同一类「固定步长/慢帧时间钳制」可证条目。
- `--stage2-overrides-conflicts` 结果：PASS 259→258，FAIL 147→148，IRT 37.47%→**36.32%**（−1.15pp）；doc 38.2% 约降至 ~37.0%。

### 2.3 gemini3.8（4 个 P→F 冲突）

`T086 H09.A1`(w1.16)、`T069.cp11.C11#SP01.a01`(w0.29)、`T012.cp5.C5#1.a04`(w0.06)、`T091.cp11.C11#6.a6`(w0.03)；全部 Stage 1 PASS / Stage 2 FAIL，合权重 1.53，IRT 29.21%→**28.29%**（−0.92pp）。建议优先复核 `T086 H09.A1`（stage2 指源码风扭矩符号/公式问题）。

### 2.4 其他小影响模型

- `MiniMax-M4`：`T102.cp10.H07.a01`（w0.25）PASS→FAIL，44.08%→43.91%（−0.17pp）。
- `qwen3.8-max`：4 个冲突（`T145-CP05-P08.a11` w0.086 P→F、`T124.cp10.C10#7.s.empty-stamina` w0.028 F→P 以及另两个小权重），15.52%→15.33%（−0.19pp）；脚本已生成审计与修正 verdicts。

## 3. 修正规则建议

1. **Stage 冲突不得静默采用 Stage 1**：同一原子同时有 Stage 1 和 Stage 2 决定结论且不一致时，必须至少满足其一：
   - 源码可证条目（state_only / geometry / 固定步长 / 无 UI 按钮等）采用 Stage 2 源码结论；
   - 或标记 `stage_conflict` 进入人工复核/重判，并保留两阶段证据。
2. Stage 1 恢复/重跑后，应使对应旧 Stage 2 结果失效或重跑 Stage 2（记录版本/时间戳关联），避免残留旧 Stage 2 与新 Stage 1 矛盾。
3. 官方汇总脚本应输出 `stage_conflict` 清单/计数作为发布门槛；存在未处理冲突时不应静默出分。

## 4. 本目录附件与复现

本 PR 新增的审计/修正产物（仅审计与建议数据，不改动冻结 manifest 或 HF 历史归档）：

- `hardbench-live-v31-stage-conflict-deepseekv4flashvision-20261218-audit.json`
- `hardbench-live-v31-stage-conflict-deepseekv4flashvision-20261218-overrides.json`
- `hardbench-live-v31-stage-conflict-deepseekv4flashvision-20261218-corrected-verdicts.json`
- `hardbench-live-v31-stage-conflict-step5preview_66_20261210-20261218-audit.json` / `-corrected-verdicts.json`
- `hardbench-live-v31-stage-conflict-gemini3.8-20261218-audit.json` / `-corrected-verdicts.json`
- `hardbench-live-v31-stage-conflict-qwen3.8-max-20261218-audit.json` / `-corrected-verdicts.json`
- `hardbench-live-v31-stage-conflict-MiniMax-M4-20261218-audit.json` / `-corrected-verdicts.json`

复现命令（以 deepseekv4flashvision 为例；其他模型去掉 `--override-file`）：

```bash
python scripts/hardbench_release/audit_live_v31_stage_conflicts.py \
  --manifest /path/to/hardbench_frozen_AG_V3_H4_IRT_DW2.json \
  --model-dir /path/to/eval_results_12models/deepseekv4flashvision \
  --model deepseekv4flashvision \
  --stage2-overrides-conflicts \
  --override-file docs/evaluations/hardbench-live-v31-stage-conflict-deepseekv4flashvision-20261218-overrides.json \
  --json-out audit.json \
  --verdicts-out corrected_verdicts.json
```

官方分是否按本修正落盘由维护者确认后更新；`T100.H09.a01` 建议补充一次官方 Stage 2 判定确认。
