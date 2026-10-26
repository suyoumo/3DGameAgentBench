# 挖掘评分点流水线与验收规程

> 版本：2026-10-26。本文规定一道题如何从“挖掘候选”走到“允许合入”和“难度达标”，并给出可执行命令、判定口径和团队分工。
>
> 与《评分点拆分 → 实机评测 → 弱项挖掘闭环手册》配套使用：前者负责生成与执行评分规格，本文负责 mined 的结构预检和统计验收。

## 1. 目标与边界

挖掘的目的不是增加评分点数量，而是让真实、合理的检查暴露能力缺口。

必须区分三件事：

1. **末轮挖掘有效**：新增点让最后一轮分数明显下降；
2. **整题难度达标**：overall 确实下降，且最强模型 overall 不超过目标上限；
3. **长程回归得到证明**：同一能力在多个 checkpoint 的对照中退化。

第 3 项是分析证据，不作为每批 mined 的强制合入条件。只在最后一轮降低分数，不能直接宣称模型长程退化。

## 2. 输入与产物

每道题需要：

- 原始 `Txxx.decomposition.json`：各轮 public/hidden 父项与原子；
- 原始 `Txxx.score.json`：各模型、各轮判定；
- `Txxx.mined.json`：新增挖掘父项、原子、track、落轮和 would_fail 证据；
- 可选历史 score：用于增量一致性检查；
- `gate.yaml`：阈值配置。

基线必须保持独立：不得为了降低 public 分数而改写原 public 规格；原评分点需要修复时，必须单独记录 `change_reason`、原文依据和原/新规格哈希。

## 3. 总体流程

```text
风险清单与 mined spec
  → Stage 1 结构预检
  → 原子化与规格冻结
  → 同规格、同模型逐轮评分
  → Stage 2 统计验收
  → PASS / FAIL / INSUFFICIENT_DATA
```

### 挖掘落点

- `hidden_implicit` 只放最后一轮，检查累计状态、跨系统交互、回归和最终一致性；
- `public_sharpened` 可在功能原生轮次补充边界或组合检查；
- 原生轮次没有明确风险就不补，主要工作量仍放最后一轮；
- 不强制 `verify_checkpoints`，不强制同一父项跨轮重复出现。

不得把 mined 直接并入“原 public 基线”。即使落在原生轮次，也要单独登记 `mined_track` 和 `source_round`。

## 4. Stage 1：结构预检

命令示例：

```bash
python3 mining_gate.py stage1 \
  --task T013 \
  --group 7组 \
  --mined /path/to/T013.mined.json
```

逐项检查：

| 检查 | 通过要求 | 失败处理 |
|---|---|---|
| 文件与题号 | JSON 可读，task/group 匹配 | FAIL；文件不存在为 INSUFFICIENT_DATA |
| 落轮与 track | hidden_implicit 仅末轮；public_sharpened 的 source_round 必须存在 | FAIL |
| ID | parent/atom ID 唯一，不与现有规格冲突 | FAIL |
| 原子 | atoms 非空，`check/when/do/expect/evidence` 非空且 evidence 合法 | FAIL |
| would_fail | 每个父项至少一条 `file + quote` 证据引用 | FAIL |
| 精确重复 | 不允许完全重复 ID | FAIL |
| 近似重复 | 仅提示，不凭文本相似度单独否决 | WARN |
| 数量与类别 | 建议数和类别仅作提示，不设数量门槛 | WARN |
| 组校验器 | 可选；默认 `validator_enabled=false` | 按配置记录 |

Stage 1 通过只表示可以评分，不表示难度或区分度已达标。

## 5. 原子化与逐轮评分

### 5.1 strict 父项计分

```text
任一 atom 为 FAIL 或 PARTIAL → 父项 0
存在 UNVERIFIABLE 或 MISSING，且没有 FAIL/PARTIAL → 父项未测（None）
全部 atom 为 PASS → 父项 1
```

父项不是 atom 平均分。`UNVERIFIABLE` 不直接当 FAIL，`MISSING` 也不直接当 FAIL。

敏感性分析可把 UNVERIFIABLE 记为 0.5，但只作辅助，不改变 strict 主分。

### 5.2 每轮与整题

```text
round_score(model, round)
  = Σ(strict_parent_score × parent_weight)
    / Σ(有主分父项的 parent_weight)

overall_score(model)
  = 各轮 round_score 的等权平均
```

- 各轮等权，不把全部 atom 跨轮 pooling；
- 每轮使用当时有效的规格，新增、保留、删除按该轮题面处理；
- `sota_score = max(overall_score)`，只比较 overall 完整的模型；
- 缺轮不能把已有轮次冒充完整 overall。

## 6. Stage 2：统计验收

命令示例：

```bash
python3 mining_gate.py stage2 \
  --task T013 \
  --group 7组 \
  --score-current /path/to/T013.score.mined.json \
  --score-history /path/to/T013.score.public.json \
  --mined /path/to/T013.mined.json \
  --output /path/to/T013.gate.json
```

### 6.1 有效判定率

```text
effective = 有 strict 主分的父项 weight / 声明父项 weight
```

- mined 有效判定率必须 `>= 0.60`；
- 不足时返回 `INSUFFICIENT_DATA`，不能靠大量 UNVERIFIABLE 制造降分；
- public 基线不完整时，不能伪造 overall 或 delta。

### 6.2 两个结果字段

```text
mining_effective = overall_delta >= 0.10 且 mined 有效判定率 >= 0.60
difficulty_target_reached = sota_score <= 0.75
```

```text
overall_delta = public_overall - overall_score
```

`overall_delta >= 0.10` 表示挖掘有效；SOTA ≤0.75 表示达到难度目标。两者不是同一个结论。

末轮可另记 `final_delta = public_final_score - merged_final_score`，通常以 0.20 作为末轮效果参考，但不能拿它替代 overall。

### 6.3 判定矩阵

| 条件 | 结果 |
|---|---|
| 结构或一致性失败 | FAIL |
| 缺最后一轮、缺 mined 有效判分、mined 有效率 <0.60 | INSUFFICIENT_DATA |
| mining_effective 且 difficulty_target_reached | PASS |
| mining_effective 但 SOTA 过高，mined 少于 10 个 | FAIL，`reason=need_more_mined`，补到 10 个再评 |
| mining_effective 但已满 10 个仍 SOTA 过高 | FAIL，`reason=sota_too_high` |
| overall_delta <0.10 或只有单轮改善，mined 少于 10 个 | FAIL，`reason=need_more_mined` 或 `single_round_improvement_only` |
| 已满 10 个但 overall_delta <0.10 | FAIL，`reason=delta_below_threshold` |
| public 轨迹不完整，mined 有效率足够且 mined_score <0.60 | 有限 PASS，`acceptance_scope=mined_absolute_fallback` |
| 回退场景中 mined_score ≥0.60 | FAIL，`reason=mined_absolute_too_high` |

SOTA 没有下限。0.30、0.20 的低分不因“过低”而失败。

`need_more_mined` 不是游戏 FAIL，也不是合入通过；它表示需要继续补点并重新评分。

### 6.4 public 不完整回退

public 无法形成完整 overall 时，可以用 `mined_score < 0.60` 判断新增点本身是否足够难，但必须同时输出：

```json
{
  "acceptance_scope": "mined_absolute_fallback",
  "sota_band_verified": false,
  "overall_delta_verified": false
}
```

这只表示 mined-only 候选可继续评审，不表示 overall 或 SOTA 上限已验收。

## 7. 结果示例

### 例 A：末轮有效且 overall 达标

```text
public_overall = 0.75
overall_score = 0.55
overall_delta = 0.20
sota_score = 0.55
→ PASS
```

### 例 B：挖掘有效，但还没达到难度目标

```text
public_overall = 0.99
overall_score = 0.88
overall_delta = 0.11
sota_score = 0.88
→ mining_effective = true
→ difficulty_target_reached = false
→ 继续补点，不宣称完成
```

### 例 C：只降低最后一轮

```text
final public = 0.97
final merged = 0.72
final_delta = 0.25
```

这是末轮难度改善，不自动等于长程整体改善；仍需检查 overall 和逐轮轨迹。

## 8. 配置与退出码

`gate.yaml` 示例：

```json
{
  "effective_min": 0.60,
  "delta_min": 0.10,
  "sota_max": 0.75,
  "mined_absolute_max": 0.60,
  "target_mined_count": 10,
  "unverifiable_sensitivity": 0.5,
  "validator_enabled": false
}
```

退出码：

| verdict | 退出码 | 含义 |
|---|---:|---|
| PASS | 0 | 达到相应验收门槛 |
| FAIL | 1 | 数据足够但未达标，或存在一致性冲突 |
| INSUFFICIENT_DATA | 2 | 缺文件、缺 mined 判分、有效率不足或缺轮 |

`--output` 保存的 JSON 与 stdout 相同。普通异常也应输出结构化 JSON，而不是 traceback。

## 9. 判定书应包含的字段

- `schema_version / stage / task / group / verdict / exit_code`
- `checks[]`：每项状态、metrics、evidence、errors、warnings
- `public_average / mined_average / merged_average`
- `public_overall / overall / overall_delta / sota_score / sota_model`
- `mining_effective / difficulty_target_reached`
- `affected_rounds`：各轮 public、merged 和 drop，便于解释 overall 降幅来源
- `acceptance_scope / reason / next_action`
- `provenance`：输入路径、SHA256、配置、`replay_only`

如果需要证明长程回归，再额外生成同一能力的 checkpoint 对照；不要求每个 mined 都有 `verify_checkpoints`。

## 10. 团队分工

| 角色 | 责任 |
|---|---|
| 题面负责人 | 维护新增/保留/删除能力及原生轮次，不凭模型名次写规则 |
| 挖掘作者 | 写父项、原子、落轮和 would_fail，不为了降分凑数量 |
| 独立 reviewer | 检查题面依据、合法替代、重复、过松/过严和不可执行契约 |
| 执行者 | 使用同一冻结规格跑全部相关模型与轮次，保留原始终态 |
| 验收者 | 复算 effective、final_delta、overall_delta、SOTA 和回退状态 |

每个父项至少应有：`parent_id`、`mined_track`、`source_round`、atoms、would_fail evidence_refs、`change_reason`（修复旧点时）。

## 11. 真实回放与禁止事项

- 没有真实 mined 判分，生产模式必须返回 `INSUFFICIENT_DATA`，不得伪造 PASS；
- `replay_only=true` 或 `production_acceptance=false` 的代理输入只用于演示，不能用于提交、验收或排名；
- 不把 UNVERIFIABLE 当 FAIL，不靠删除未测项提高通过率；
- 不用文本相似度替代语义去重审查；
- 不用最终低分单独证明长程退化；
- 不用增加数量代替修复低质量评分点；
- 不把 public_sharpened 混入原 public 基线；
- 不把 `need_more_mined` 写成游戏失败或合入通过。

## 12. 合入前最小检查清单

1. mined 结构、落轮、原子、would_fail 均通过 Stage 1；
2. 全部模型使用同一冻结规格完成相关轮次评分；
3. mined 有效判定率 ≥0.60；
4. final_delta 与 overall_delta 均可由原始父项/原子重算；
5. `mining_effective` 与 `difficulty_target_reached` 分开记录；
6. public 不完整时，明确标为 mined-only 回退，不宣称 overall 已验收；
7. 所有输入、规格、审查与配置哈希可追溯。
