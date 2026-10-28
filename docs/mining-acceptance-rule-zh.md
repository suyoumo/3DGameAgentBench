# 挖掘验收规则（可执行规格）

> 适用：3DGameAgentBench 长程多轮任务的新增挖掘评分点（mined）。
> 本文是一份**可以直接交给 agent 执行、并让 agent 自己验证是否达标**的规则书。
> 权威口径来源：`docs/rubric-mined-acceptance-pipeline-zh.md`；验证器：`挖掘验收验证器/mining_gate.py`。

---

## 0. 一句话规则

> **每一轮都要有评分；最后一轮，`opus5.5` 和 `opus5` 两个模型的分数都低于 0.65。挖掘点放 public 还是 hidden 不限。**

---

## 1. 判定输入

必须准备齐以下文件，缺任何一个都判 `INSUFFICIENT_DATA`，不要出结论：

| 文件 | 作用 | 必需 |
|---|---|---|
| `Txxx.score.mined.json` | 加了 mined 点之后的五模型逐轮评分 | 是 |
| `Txxx.score.json`（public 基线） | 未加 mined 点的历史评分 | 是（做增量一致性检查） |
| `Txxx.decomposition.json` | 原始各轮 public/hidden 父项定义 | 是 |
| `Txxx.mined.json` | 新增 mined 父项、原子、轨道、would_fail 证据 | 是 |
| `gate.yaml` | 阈值配置 | 否（有默认值） |

**数据可信度前置检查**：末轮 public 的 `effective_rate`（有主分的父项权重 / 声明父项权重）必须 `>= 0.60`。低于 0.60 的题分数不可信——实测题库里有 10 道题末轮只判了 9%~46% 的父项就报出分数，这类题必须先补评分，不能拿来判定。

---

## 2. 判定规则

### 规则一：每一轮都必须有分

- `decomposition` 里出现的每一轮，模型的 `rounds` 里都必须有该轮记录，且 `round_status = scored`；
- 任何一轮缺失 → `INSUFFICIENT_DATA`，`reason=final_round_missing` / `round_missing`；
- **不能把已有轮次的平均冒充整题分数**。缺轮就是缺轮。

### 规则二：最后一轮两个 SOTA 模型都低于 0.65

```text
SOTA 组 = ["opus5.5", "opus5"]          # 固定，不许按分数挑
stretch_max = 0.65
sota_required_below = 2                 # 两个都必须低于，不是至少一个
```

对每个模型 m 计算它自己最后一轮的 merged 分：

```text
m.final = Σ(strict_parent_score × weight) / Σ(有主分父项的 weight)
          只统计最后一轮；
          strict_parent_score: 任一 atom FAIL/PARTIAL → 0
                               有 UNVERIFIABLE/MISSING 且无 FAIL/PARTIAL → 该父项不计入
                               全部 PASS → 1
```

判定：

| 条件 | band | verdict |
|---|---|---|
| 两个模型都 `<= 0.65` | `STRETCH` | **PASS（达标）** |
| 没到 0.65，但没有模型 `> 0.75` | `TARGET` | PASS（`reason=stretch_not_reached`，不算达标） |
| 没到 0.65，但没有模型 `> 0.80` | `WARNING` | PASS + warning |
| 有模型 `> 0.80` | `FAIL` | FAIL |

**必须按个数判，不能按平均分判。** 反例：`opus5.5=0.40, opus5=1.00`，平均 0.70 看着达标，但 opus5 是满分通过——题目对它没有区分度，这类必须判 FAIL。

### 规则三：mined 点必须真实且覆盖

- 每题至少 `min_mined_parents = 1` 个 mined 父项（`reason=mined_coverage_below_minimum`）；
- mined 父项的有效判定率 `>= 0.60`（有主分权重 / 声明权重），否则 `INSUFFICIENT_DATA`，**不许靠大量 UNVERIFIABLE 制造降分**；
- `public_sharpened` 与 `hidden_implicit` 都可以，**不限**；
- `hidden_implicit` 只能放最后一轮；`public_sharpened` 可以放原生轮次；
- 每个父项的 `would_fail` 必须有至少一条能被核对的证据：`file` 是绝对路径且真实存在，`quote` 去掉空白后是该文件的子串。**伪造证据判 FAIL**。

### 规则四：什么不算数

- **`overall_delta >= 0.10` 不是判定条件**。只挖末轮时 `overall_delta = final_delta / N`，恒被 `public_final / N` 封顶；N≥11 时上限 <0.0909，数学上不可能达到。实测 42 题按旧口径只有 4 题可行。
- `overall`、`affected_rounds`、`multi_round_regression` 都只是**诊断**，用来解释降分发生在哪一轮，不决定 verdict。
- 带 `replay_only: true` / `production_acceptance: false` 的输入直接 `INSUFFICIENT_DATA`，不能用于验收。
- SOTA 分数**没有下限**。0.30、0.20 不是异常——只要点是真实弱点，低分是正确结果。

---

## 3. Agent 执行步骤

```bash
# 步骤 0：环境
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
GATE=/Users/yuanhang.xiao/Desktop/挖掘验收验证器
DATASET=/Users/yuanhang.xiao/Desktop/3DGameAgentBench_DataSet

# 步骤 1：结构预检（含证据可核对 + mined 覆盖率）
python3 $GATE/mining_gate.py stage1 \
  --task T098 --group 5组 \
  --mined /path/to/T098.mined.json
#   期望：exit 0，S1-3 metrics.evidence_verified = true

# 步骤 2：正式评分（五模型 × 全部轮次，同一份冻结规格）
#   产出 T098.score.mined.json，必须每一轮都有 round_status=scored

# 步骤 3：统计验收
python3 $GATE/mining_gate.py stage2 \
  --task T098 --group 5组 \
  --score-current /path/to/T098.score.mined.json \
  --score-history $DATASET/分工包/5组/提交/T098.score.json \
  --mined /path/to/T098.mined.json \
  --output /path/to/T098.gate.json
```

退出码：`0` = PASS，`1` = FAIL，`2` = INSUFFICIENT_DATA。

---

## 4. Agent 自检清单

把下面每一项都答出来，答不出就是没达标：

| # | 检查 | 怎么验 | 达标值 |
|---|---|---|---|
| 1 | 每一轮都有分？ | 比对 `decomposition.rounds` 与 `score.rounds` 的轮号集合 | 完全一致 |
| 2 | 末轮 public 有效率高吗？ | `S2-2.metrics.public_final_effective_rate` | `>= 0.60` |
| 2b | mined 明细 | `S2-1.metrics.mined`（含 `effective_rate` / `measured_weight` / `declared_weight`） | 非 null |
| 3 | 两个 SOTA 都测了吗？ | `S2-2.metrics.sota_per_model_final` 两个键都非 null | 是 |
| 4 | **opus5.5 末轮分** | `sota_per_model_final["opus5.5"]` | `<= 0.65` |
| 5 | **opus5 末轮分** | `sota_per_model_final["opus5"]` | `<= 0.65` |
| 6 | 低于 stretch 的模型数 | `below_stretch_count` | `>= 2` |
| 7 | band | `final_band` | `STRETCH`（TARGET/WARNING 是降级通过） |
| 8 | mined 点数 | `S2-2.metrics.mined_count` | `>= 1` |
| 9 | mined 有效率 | `S2-1.metrics.mined.effective_rate` | `>= 0.60` |
| 10 | 证据可核对 | `S1-3.metrics.evidence_verified` | `true` |
| 11 | 输入不是回放 | `provenance.replay_only` | `false` |
| 12 | 阈值没被改 | `provenance.config.sha256` 与团队基线一致 | 一致 |

**判定句怎么写**（不要含糊）：

```text
结论：PASS / FAIL / INSUFFICIENT_DATA
依据：opus5.5 末轮 0.42，opus5 末轮 0.48，both <= 0.65，below_stretch_count=2/2
诊断：overall_delta = 0.030（N=10，ceiling=0.078，不参与判定）
证据：mined_count=10，mined 有效率 1.00，S1-3 evidence_verified=true
哈希：score=ca4da3…, mined=0624b1…, config=953140…
```

---

## 5. 常见错误

| 错误做法 | 为什么错 |
|---|---|
| 用 `overall_delta >= 0.10` 判定 | N≥11 数学上不可达；N=10 需末轮满分且全挂 |
| 用平均分判定 SOTA | `0.40` 与 `1.00` 平均 0.70 会掩盖单模型满分 |
| 按 `overall` 最高挑 SOTA 模型 | 加 mined 点会改变 overall，被测分数反过来决定裁判 |
| 把 `UNVERIFIABLE` 当 `FAIL` | 会把未测项算成降分，虚高挖掘效果 |
| 只挖末轮就宣称证明长程退化 | 末轮降分 ≠ 跨轮回归；后者需要 checkpoint 对照 |
| 靠加数量凑降分 | 点数不是难度；凑出来的点会稀释权重并推高 UNVERIFIABLE |
| 为了达标调高 `stretch_max` | 阈值变更会被 config 哈希记录，等于自证造假 |

---

## 6. 当前题库状态（2026-10-27 实测）

按本规则复算 45 道有末轮数据的题：

| band | 题数 |
|---|---:|
| `STRETCH`（两模型都 ≤0.65） | 2 |
| `TARGET`（都 ≤0.75） | 4 |
| `WARNING`（都 ≤0.80） | 3 |
| `FAIL`（有模型 >0.80） | 36 |

即 **36 道题需要挖**，另有 **10 道题末轮有效率 <0.60 需先补评分**（T062/T063/T065/T066/T067/T068/T069/T070/T071/T073，有效率 0.08–0.46）。

参考工作量：把末轮从当前分压到 0.65，按当前 26% 的 SOTA 命中率，每题约需 5 个 w=3 的父项（上限 10 个）。已达标的题只要求 1 个点做覆盖，不再压分。
