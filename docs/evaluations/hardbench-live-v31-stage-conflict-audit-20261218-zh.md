# HardBench live_v3.1 Stage 1 / Stage 2 冲突审计与 deepseekv4flashvision 修正

日期：2026-12-18

## 1. 问题

`live_v3.1` 官方结果按「Stage 1 优先」合并：同一原子只要 `stage1_route_a_v5` 判出 PASS/FAIL，就直接采用，不再看 `stage2_hybrid_v2`。
但 Stage C 曾对 live 模型做过 Stage 1 超时/0 截图恢复；恢复后的 Stage 1 结论可能与更早落盘的 Stage 2（源码）结论相反。归档里两份结果都还在，最终聚合会静默沿用 Stage 1。

本次审计工具：`scripts/hardbench_release/audit_live_v31_stage_conflicts.py`。
它不调用 judge，只读取归档中 `stage1_route_a_v5` / `stage2_hybrid_v2` 的 `result.json`，列出冲突原子并按冻结清单复算 IRT-DW2。

## 2. deepseekv4flashvision 审计结果

数据来自 `eval_results_12models/12m_05_deepseek_models.tar.zst` 内 `deepseekv4flashvision/` 的 Stage 归档：

- 580 个原子；Stage 1 结果 580 个（decided 124），Stage 2 结果 493 个（decided 316）
- **10 个 Stage 1 / Stage 2 冲突原子**（权重合计 9.6703）：
  - 9 个 `Stage 1 PASS / Stage 2 FAIL`
  - 1 个 `Stage 1 FAIL / Stage 2 PASS`：`T013.cp7.C7#1.a03`（w 0.067）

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

另有 `T100.cp10.H09.a01`（w 3.109）：`stage1 PASS`，**没有 Stage 2 记录**；2026-12-17 Codex 判官判 FAIL，其他 8 个模型的 Codex 同原子结果为 0P/8F。该原子需要官方补跑一次 Stage 2（源码判定）确认，若确认为 FAIL 则一并修正。本报告修正分采用 overrides 文件将其设为 FAIL。

权重最高的 4 个冲突 `T063 / T100 / T105 / T111` 合计权重 11.49，约占 3.95pp IRT-DW2。

### 主要原子为什么是 Stage 2 对

- `T063.cp10.H20.a01`：Stage 1 说“标题页声音图标会变化”，Stage 2 检索源码 `index.html` 全文件未发现 sound button/mute 控件；Codex 也 FAIL。
- `T105.cp10.H09.a01` / `T111.cp10.H12.a01`：Stage 1 运行时采样认为慢帧时间被完整计入；Stage 2 直接指出 `elapsed/dt` 被 clamp 到 0.1s / 0.25s 后加入固定步累加器，慢帧时间永久丢弃。Codex 的 FAIL 理由引用同一源码。
- `T100.cp10.H09.a01`：`stage1 PASS` 无对应 Stage 2；Codex 与 8 个 peer 模型同原子 Codex 结果 0P/8F 都指向 FAIL，建议官方补判 Stage 2 确认。

## 3. 分数修正

| 口径 | PASS / FAIL / UNKNOWN | decided | IRT-DW2 | Raw-DW2 | θ |
|---|---:|---:|---:|---:|---:|
| 归档基线（Stage 1 优先，重放） | 232 / 171 / 177 | 69.48% | **32.50%** | 30.58% | +0.3104 |
| 官方文档当前值（快照略异） | 233 / 169 / 178 | 69.3% | **33.3%** | 31.5% | +0.330 |
| 采用 Stage 2 覆盖 10 个冲突（不含 T100 override） | 224 / 179 / 177 | 69.48% | **28.69%** | 26.14% | +0.200 |
| **再叠加 `T100.H09.a01` → FAIL（推荐修正）** | **223 / 180 / 177** | **69.48%** | **27.56%** | **24.69%** | **+0.1874** |
| 对照：Codex 判官 20261217 重评 | 204 / 157 / 219 | 62.24% | **26.86%** | 27.51% | +0.0479 |

修正后官方分 **27.56%** 与 Codex 26.86% 相差约 **−0.7pp**，回到 Codex−官方/final 历史正常范围（−3.8 ~ +0.4pp）。修正前 33.3% 相对 Codex 是 −6.4pp 的离群值，主要来自上述 4 个高权重冲突（≈ −3.95pp）。

### 同批其他 live 模型

- `mimov2.6`：Stage 1/Stage 2 无 PASS→FAIL 矛盾（只有 5 个 FAIL→PASS）。
- `geminineon`：无 PASS→FAIL 矛盾（只有 1 个 FAIL→PASS）。
- 其余 live 模型本次未解压审计，建议合并前对全部 live_v3.1 模型跑一遍本工具。

## 4. 修正规则建议

1. **Stage 冲突不得静默采用 Stage 1**：同一原子同时有 Stage 1 和 Stage 2 决定结论且不一致时，必须至少满足其一：
   - 源码可证条目（state_only / geometry / 固定步长 / 无 UI 按钮等）采用 Stage 2 源码结论；
   - 或标记 `stage_conflict` 进入人工复核/重判，并保留两阶段证据。
2. Stage 1 恢复/重跑后，应使对应旧 Stage 2 结果失效或重跑 Stage 2（记录版本/时间戳关联），避免残留旧 Stage 2 与新 Stage 1 矛盾。
3. 官方汇总脚本应输出冲突清单与 `stage_conflict` 计数作为发布门槛；存在未处理冲突时不应静默出分。

## 5. 复现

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

- overrides 文件：`docs/evaluations/hardbench-live-v31-stage-conflict-deepseekv4flashvision-20261218-overrides.json`
- 完整审计输出：`docs/evaluations/hardbench-live-v31-stage-conflict-deepseekv4flashvision-20261218-audit.json`
- 本次 PR 只新增审计/修正工具与报告，不改动冻结 manifest、不改动 HF 上的历史归档；官方分是否按本修正落盘由维护者确认后更新。
