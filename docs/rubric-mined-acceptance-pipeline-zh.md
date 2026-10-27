# 挖掘评分点流水线与验收规程

> 版本：2026-10-27（v3：主锚改为末轮计数判定——opus5.5 与 opus5 中至少 2 个的末轮分 ≤0.65；取消 overall 判定）。
> 本文规定一道题如何从"挖掘候选"走到"允许合入"和"难度达标"，并给出可执行命令、判定口径和团队分工。
>
> 与《评分点拆分 → 实机评测 → 弱项挖掘闭环手册》配套使用：前者负责生成与执行评分规格，本文负责 mined 的结构预检和统计验收。
>
> 本文的验收阈值是权威口径。`3DGameAgentBench_DataSet` 里 `挖掘评分点_逐题建议_20261026.md` 的"题级区分度"锚（合并通过率降 ≥15pt 等）降级为**诊断信号**，不再单独决定通过与否；`提交规范/05-hidden-test-mining.md` 的操作纪律（只挂末轮、必须有 would_fail 取证）继续有效，阈值以本文为准。

## 1. 目标与边界

挖掘的目的不是增加评分点数量，而是让真实、合理的检查暴露能力缺口。

必须区分三件事：

1. **末轮难度**：新增点让最后一轮分数降到目标带内；
2. **整题趋势**：overall 是否同向变化（诊断）；
3. **长程回归得到证明**：同一能力在多个 checkpoint 的对照中退化（分析证据）。

第 3 项只在需要证明"这是长程退化而非末轮难度"时才做，不作为每批 mined 的合入条件。

### 1.1 为什么主锚是末轮而不是 overall

这是本规程最重要的一条口径，v1 的 `overall_delta >= 0.10` 是错的。

只挖最后一轮时，`overall` 是各轮等权平均，因此：

```text
overall_delta = (public_final − merged_final) / N = final_delta / N
```

其中 N 是轮数。这个恒等式在全部 201 条真实（题, 模型）轨迹上验证过，无反例。它的直接后果：

```text
overall_delta ≤ public_final / N ≤ 1 / N
```

- N ≥ 11 时，`overall_delta` 的理论上限 < 0.0909，**无论挖出多难的点都不可能达到 0.10**；
- N = 10 时上限恰好 0.10，要求末轮现在是满分且 mined 点全挂；
- 实测：给 T098（N=10）注入 1 个所有模型全挂的 mined 点，`overall_delta` 只有 0.0019；把该点权重从 1 加到 1000，`overall_delta` 只升到 0.0711 就封顶（天花板 = 0.7273/10）。

按旧口径复算 42 道有完整 overall 的题，**只有 4 道理论上可能同时满足两个锚**。也就是说旧口径不是"严格"，而是对多数题数学上不可达。

因此：**末轮分数是硬锚，overall 只作诊断。** 判定书必须输出 `overall_delta_ceiling = public_final / N`，让读者能看出 overall 降幅的上限，避免把"天花板只有 0.073"误读成"挖得不够"。

### 1.2 SOTA 按"个数"判定，不看平均分

v1 按 `overall` 取最大值来选 SOTA 模型，这是错的：加 mined 点会改变 overall，**被测分数反过来决定裁判是谁**。

v2 改成取固定模型组的平均末轮分，仍然有问题：**平均分会掩盖单个模型的高分**。`{"opus5.5": 1.00, "opus5": 0.40}` 的平均是 0.70，看着达标，但其实只有 1 个模型掉下来了——另一个满分通过，题目对它没有区分度。

本规程按个数判定：

```text
SOTA 组 = ["opus5.5", "opus5"]（固定，来自配置）
要求：至少 sota_required_below = 2 个模型，各自的末轮 merged 分 <= stretch_max = 0.65
```

判定顺序：

| 条件 | band | 结果 |
|---|---|---|
| 至少 2 个模型各自 ≤0.65 | `STRETCH` | PASS（达标） |
| 没有任何模型超过 0.75 | `TARGET` | PASS（`reason=stretch_not_reached`） |
| 没有任何模型超过 0.80 | `WARNING` | PASS + warning |
| 有模型超过 0.80 | `FAIL` | FAIL |

**为什么保留 TARGET / WARNING 两档**：0.65 是难度目标，但一刀切会让差 0.01 的题整题不合格。四档结构下，0.65 是"达标"、0.75 是"可接受"、0.80 是"容忍上限"，超过 0.80 才是真的不够难。

`gpt6astra` 不进 SOTA 组：它的 `run_status` 里 `low_effort` 有 9 条、`partial` 有 38 条，末轮分会因为运行质量问题被打到 0.000（实测 low_effort 的 9 题里 7 题是 0 分）。用这样的分数做参照会让判定失真，需要先确认它跑的是 `valid` 才有意义。

### 1.3 每题都必须真的挖过

`min_mined_parents = 1`：每道题至少要有一个 mined 父项。

这条不是数量考核，而是防止"本来就够难的题直接免检"。一道题现在 0.60，不代表它没有弱点——只代表现有评分点没测到。加 1 个点做最小覆盖，比放行更诚实。

末轮已经 ≤0.65 的题不要求继续压分：**低分只有在"点是真实弱点"时才有意义**，为了压分而压分会把 SOTA 打到 0.37 这种不可解区间。这类题只要求覆盖，不给分数目标。

## 2. 输入与产物

每道题需要：

- 原始 `Txxx.decomposition.json`：各轮 public/hidden 父项与原子；
- 原始 `Txxx.score.json`：各模型、各轮判定；
- `Txxx.mined.json`：新增挖掘父项、原子、track、落轮和 would_fail 证据；
- 可选历史 score：用于增量一致性检查；
- `gate.yaml`：阈值配置（内容是 JSON）。

基线必须保持独立：不得为了降低 public 分数而改写原 public 规格；原评分点需要修复时，必须单独记录 `change_reason`、原文依据和原/新规格哈希。

输入带 `replay_only: true`、`production_acceptance: false` 或 `source: replay|proxy` 时，**直接返回 `INSUFFICIENT_DATA / replay_only_input`**，不得产生生产裁决。

## 3. 总体流程

```text
风险清单与 mined spec
  → Stage 1 结构预检（含证据可核对）
  → 原子化与规格冻结
  → 同规格、同模型逐轮评分
  → Stage 2 统计验收
  → PASS / PASS+WARNING / FAIL / INSUFFICIENT_DATA
```

### 挖掘落点

- `hidden_implicit` 只放最后一轮，检查累计状态、跨系统交互、回归和最终一致性；
- `public_sharpened` 可在功能原生轮次补充边界或组合检查；
- 原生轮次没有明确风险就不补，主要工作量仍放最后一轮；
- 不强制 `verify_checkpoints`，不强制同一父项跨轮重复出现。

不得把 mined 直接并入"原 public 基线"。即使落在原生轮次，也要单独登记 `mined_track` 和 `source_round`。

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
| **would_fail 结构** | 每个父项至少一条 `file + quote` 引用 | FAIL |
| **would_fail 可核对** | 每个父项的至少一条引用必须能被验证：`file` 是绝对路径且真实存在，`quote` 去掉空白后是该文件的子串 | FAIL |
| 精确重复 | 不允许完全重复 ID | FAIL |
| 近似重复 | 仅提示，不凭文本相似度单独否决 | WARN |
| 数量与类别 | 建议数和类别仅作提示，不设数量门槛 | WARN |
| 组校验器 | 可选；默认 `validator_enabled=false` | 按配置记录 |

**证据必须真的存在。** v1 只检查引用非空，于是一份引用了不存在的文件、引文纯属编造的 spec 也能拿到 PASS。现在 S1-3 会打开文件核对引文，判定书输出：

```json
{ "evidence_verified": true, "verified_refs": 2, "unverified_refs": 0 }
```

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
- 缺轮不能把已有轮次冒充完整 overall；
- **末轮分数不依赖完整轨迹**：只要最后一轮有主分，末轮锚就可用；此时 overall 为 null，`overall_delta_verified=false`，但判定仍可基于末轮做出。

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

可选覆盖：

```bash
  --stretch-max 0.65           # 达标线：需有多少个模型低于它
  --target-max 0.75            # 可接受上限
  --warning-max 0.80           # 容忍上限
  --required-below 2           # 至少几个 SOTA 模型要低于 stretch
  --sota-model opus5.5 --sota-model opus5   # 固定 SOTA 模型组
```

### 6.1 有效判定率

```text
effective = 有 strict 主分的父项 weight / 声明父项 weight
```

- mined 有效判定率必须 `>= 0.60`；
- 不足时返回 `INSUFFICIENT_DATA`，不能靠大量 UNVERIFIABLE 制造降分；
- 末轮 public 的有效率同样必须 `>= 0.60`，否则不允许用该末轮做锚。

### 6.2 主锚：末轮计数判定

```text
对 SOTA 组里每个模型 m：
    m.final = m 自己的末轮 merged 分

below_stretch = [m for m in SOTA if m.final <= stretch_max]
```

判定按**个数**，不按平均：

| 条件 | band | 结果 |
|---|---|---|
| `len(below_stretch) >= sota_required_below`（默认 2） | `STRETCH` | PASS（达标） |
| 否则，没有模型超过 `target_max`(0.75) | `TARGET` | PASS，`reason=stretch_not_reached` |
| 否则，没有模型超过 `warning_max`(0.80) | `WARNING` | PASS + warning |
| 有模型超过 0.80 | `FAIL` | FAIL，`reason=final_score_above_warning` |

同时输出 `final_delta = sota_public_final − sota_final_score`，其中两侧都是同一固定模型组的平均，只用于说明末轮降了多少。

**SOTA 没有下限。** 0.30、0.20 的低分不会因"过低"而失败——只要点是真实弱点，低分是正确结果，不是异常。

### 6.3 诊断量（不参与判定）

```text
public_overall, overall_score          # 各轮等权平均
overall_delta = public_overall − overall_score
overall_delta_ceiling = sota_public_final / N
mining_effective = overall_delta >= 0.10 且 mined 有效率 >= 0.60
difficulty_target_reached = overall_score <= 0.75
affected_rounds, regression_pairs, rounds_with_drop
```

这些字段**只用于解释挖到了什么、降分发生在哪一轮**，不决定 verdict。特别地：

- `overall_delta` 恒被 `overall_delta_ceiling` 封顶，凡是 `overall_delta` 接近天花板而 `overall_delta >= 0.10` 不成立，都说明是轮数稀释而非挖掘无效；
- `mining_effective` 保留为兼容字段，v1 的判定依赖它，现在不再使用；
- `final_delta` 从诊断量升级为主锚的组成部分。

### 6.4 判定矩阵

| 条件 | 结果 |
|---|---|
| 结构或一致性失败 | FAIL |
| 输入带 replay/proxy 标记 | INSUFFICIENT_DATA，`reason=replay_only_input` |
| 缺最后一轮 | INSUFFICIENT_DATA，`reason=final_round_missing` |
| 缺 mined 判分、mined 有效率 <0.60 | INSUFFICIENT_DATA |
| mined 父项数 < `min_mined_parents` | INSUFFICIENT_DATA，`reason=mined_coverage_below_minimum` |
| SOTA 模型组测得数量 < `sota_required_below` | INSUFFICIENT_DATA，`reason=too_few_sota_models_measured` |
| 至少 2 个 SOTA 模型各自 ≤0.65 | PASS（`STRETCH`） |
| 无模型 >0.75 | PASS（`TARGET`，`reason=stretch_not_reached`） |
| 无模型 >0.80 | PASS + warning（`WARNING`） |
| 有模型 >0.80 | FAIL（`reason=final_score_above_warning`） |
| public 末轮不完整，mined 有效率足够且 `mined_score < 0.60` | 有限 PASS，`acceptance_scope=mined_absolute_fallback` |
| 回退场景中 `mined_score ≥ 0.60` | FAIL，`reason=mined_absolute_too_high` |

`need_more_mined` 不再作为独立分支：它原本的意思是"overall 没降够，再补点"，而 overall 已降级为诊断。末轮未达标时 `next_action=add_mined_to_10_and_rescore` 仍会给出，但只是建议，不是判定链的一环。

### 6.5 public 不完整回退

public 末轮无法形成有效判定时，可以用 `mined_score < 0.60` 判断新增点本身是否足够难，但必须同时输出：

```json
{
  "acceptance_scope": "mined_absolute_fallback",
  "sota_band_verified": false,
  "overall_delta_verified": false
}
```

这只表示 mined-only 候选可继续评审，不表示末轮难度带或 overall 已验收。

## 7. 结果示例

### 例 A：达标（两个模型都掉到 0.65 以下）

```text
opus5.5.final = 0.72 → 0.42
opus5.final   = 0.68 → 0.48
below_stretch = ["opus5.5", "opus5"]   count=2 >= required=2
final_band    = STRETCH
overall_delta = 0.030   (N=10，ceiling=0.078)
→ PASS
```

注意 `overall_delta` 只有 0.030——按 v1 口径会被判 need_more_mined，这正是需要废弃的判定。

### 例 B：只有一个模型掉下来（平均分会骗人）

```text
opus5.5.final = 0.40
opus5.final   = 1.00
mean          = 0.70   < 0.75 看着达标
below_stretch = ["opus5.5"]   count=1 < 2
above_warning = ["opus5"]     → band=FAIL
→ FAIL
```

这就是为什么必须按个数判定：0.70 的平均掩盖了 opus5 满分通过的事实。

### 例 C：没到 0.65 但都在 0.75 以内

```text
opus5.5.final = 0.70
opus5.final   = 0.74
below_stretch = []    count=0 < 2
above_target  = []    → band=TARGET
reason        = stretch_not_reached
→ PASS（可接受，但不记为达标）
```

### 例 D：落在容忍带

```text
opus5.5.final = 0.78
opus5.final   = 0.76
above_target  = ["opus5.5", "opus5"]
above_warning = []    → band=WARNING
→ PASS + warning（必须记录 warning，不能当作干净达标）
```

### 例 E：末轮仍高

```text
opus5.5.final = 0.86
→ above_warning=["opus5.5"]  band=FAIL
reason = final_score_above_warning
→ FAIL，next_action=add_mined_to_10_and_rescore
```

## 8. 配置与退出码

`gate.yaml` 示例（内容是 JSON，不是 YAML；按 YAML 习惯加注释会解析失败）：

```json
{
  "effective_min": 0.60,
  "sota_models": ["opus5.5", "opus5"],
  "sota_required_below": 2,
  "stretch_max": 0.65,
  "target_max": 0.75,
  "warning_max": 0.80,
  "min_mined_parents": 1,
  "delta_min": 0.10,
  "sota_max": 0.75,
  "mined_absolute_max": 0.60,
  "target_mined_count": 10,
  "unverifiable_sensitivity": 0.5,
  "validator_enabled": false
}
```

`sota_models` / `sota_required_below` / `stretch_max` / `target_max` / `warning_max` / `min_mined_parents` 决定 verdict；其余是诊断或兼容字段。配置校验会强制 `stretch_max <= target_max <= warning_max`，以及 `sota_required_below <= len(sota_models)`。

退出码：

| verdict | 退出码 | 含义 |
|---|---:|---|
| PASS | 0 | 达到末轮难度带（STRETCH / TARGET / WARNING） |
| FAIL | 1 | 数据足够但未达标，或存在一致性冲突 |
| INSUFFICIENT_DATA | 2 | 缺文件、缺 mined 判分、有效率不足、缺轮、mined 覆盖不足、SOTA 组测得不足、或输入是 replay |

`--output` 保存的 JSON 与 stdout 相同。普通异常也应输出结构化 JSON，而不是 traceback。

## 9. 判定书应包含的字段

- `schema_version / stage / task / group / verdict / exit_code`
- `checks[]`：每项状态、metrics、evidence、errors、warnings
- **主锚**：`sota_models_requested / sota_models_used / sota_models_missing`、`sota_final_score`、`sota_public_final`、`final_delta`、`stretch_max / target_max / warning_max / sota_required_below / below_stretch / below_stretch_count / final_band / sota_per_model_final`
- **诊断**：`public_overall / overall / overall_delta / overall_delta_ceiling / round_total / affected_rounds`
- `final_baseline_available`：末轮锚是否可用（不要求完整轨迹）
- `overall_delta_verified`：只有整条轨迹完整时才为 true
- `acceptance_scope / reason / next_action`
- `provenance`：输入路径、SHA256、配置（含 `sota_models`）、`replay_only`

`overall_delta_ceiling` 不是可选字段：没有它，读者无法判断 overall 降幅是真的低还是被轮数封顶。

## 10. 团队分工

| 角色 | 责任 |
|---|---|
| 题面负责人 | 维护新增/保留/删除能力及原生轮次，不凭模型名次写规则 |
| 挖掘作者 | 写父项、原子、落轮和 would_fail，不为了降分凑数量 |
| 独立 reviewer | 检查题面依据、合法替代、重复、过松/过严和不可执行契约 |
| 执行者 | 使用同一冻结规格跑全部相关模型与轮次，保留原始终态 |
| 验收者 | 复算 `sota_final_score`、`final_delta`、overall 诊断量、SOTA 模型组和回退状态 |

每个父项至少应有：`parent_id`、`mined_track`、`source_round`、atoms、would_fail evidence_refs（必须可核对）、`change_reason`（修复旧点时）。

## 11. 真实回放与禁止事项

- 没有真实 mined 判分，生产模式必须返回 `INSUFFICIENT_DATA`，不得伪造 PASS；
- `replay_only=true` 或 `production_acceptance=false` 的代理输入只用于演示，**代码会直接拦成 INSUFFICIENT_DATA**，不能用于提交、验收或排名；
- 不把 UNVERIFIABLE 当 FAIL，不靠删除未测项提高通过率；
- 不用文本相似度替代语义去重审查；
- **不用 overall_delta 判定末轮挖掘**：它被 `public_final / N` 封顶，N≥11 时数学上不可能达标；
- **不按分数选 SOTA 模型**：被测分数不能决定裁判；
- 不用最终低分单独证明长程退化；
- 不用增加数量代替修复低质量评分点；
- 不把 public_sharpened 混入原 public 基线；
- 不为凑 `final_band` 而调高 `stretch_max` / `target_max` / `warning_max`，阈值变更必须在判定书 config 哈希里可追溯；
- 不用平均分代替逐模型判定。

## 12. 合入前最小检查清单

1. mined 结构、落轮、原子、would_fail 均通过 Stage 1，且 `evidence_verified=true`；
2. 全部模型使用同一冻结规格完成相关轮次评分；
3. 末轮 public 有效率 ≥0.60，mined 有效率 ≥0.60；
4. `sota_final_score ≤ 0.75`（或 ≤0.80 且已记录 warning）；
5. `sota_models` 与配置一致，判定书里能看到 requested/used/missing；
6. `final_delta` 与 `sota_final_score` 可由原始父项/原子重算；
7. `overall_delta_ceiling` 已记录，overall 诊断量不被当作判定依据；
8. public 末轮不完整时，明确标为 mined-only 回退，不宣称末轮带已验收；
9. 所有输入、规格、审查与配置哈希可追溯，`replay_only` 为 false。
