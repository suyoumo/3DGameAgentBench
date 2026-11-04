# 题目生产三段流程：拆分评分 → 挖掘评分 → 最终准出

> 版本：2026-10-28。
> 本文是**入口文档**，把三道流程串成一条线，并给出每段的权威出处和验收判据。
> 详细规格不在这里复述，指到对应文档；本文只保证"从哪进、按什么顺序、什么算过"。

## 0. 一图看清

```text
原始 prompt + 原始父评分点
    │
    ├─ 第一段：拆分评分 ──────────────────────────────
    │    父项 → requirement / atom / case
    │    结构校验 → 独立语义复核(strict) → 冻结 detailed_rubrics.json
    │    冻结 plan.json → 宿主回放 → judge 逐 atom 判分
    │    聚合：case → atom → parent → CP 分 + 覆盖率
    │    ✅ 通过判据：规格发布、评分完整、覆盖率达标
    │
    ├─ 第二段：挖掘评分 ──────────────────────────────
    │    从分歧项 / 盲区找弱点 → 写成 mined 父项(只挂末轮)
    │    Stage 1：结构预检 + 证据核对
    │    同规格五模型重跑 → Stage 2：末轮计数判定
    │    ✅ 通过判据：opus5.5 与 opus5 末轮都 ≤0.65
    │
    └─ 第三段：最终准出 ──────────────────────────────
         三段数据齐备 + 哈希可追溯 + 无回放污染
         ✅ 准出判据：全部硬门槛通过，才进排名
```

> **路线边界**：第一段正式评分只使用 `rubric_cp_v1 + scene_harness`。`checkpoint_judge` 已废弃并移入 `app/services/deprecated/`，旧任务只能查看证据，不能创建、续跑或重评。离线 `functional_judge` 只辅助代码／状态取证，固定 `formal_ranking=false`。scene 报 `unmeasurable` 表示本次评估未完成，应修复规格、适配器、执行或判词，不能换路线出分后仍按同口径比较。

---

# 第一段：拆分评分流程

**权威出处**：[`rubric-current-split-evaluation-zh.md`](rubric-current-split-evaluation-zh.md)（主文档）
**配套**：[`rubric-design-public-hidden-zh.md`](rubric-design-public-hidden-zh.md)、[`rubric-parent-audit-zh.md`](rubric-parent-audit-zh.md)、[`rubric-revision-review-zh.md`](rubric-revision-review-zh.md)、[`rubric-cp-evaluation.md`](rubric-cp-evaluation.md)

## 1.1 五步拆分

| 步骤 | 做什么 | 产物 |
|---|---|---|
| 1 | 建立要求清单：从原始父项逐条提取 requirement | `requirements[]` |
| 2 | 确定原子粒度：一个 atom 只测一个属性 | `atoms[]` |
| 3 | 填三维 taxonomy：维度 / 类别 / 角色 | atom 元数据 |
| 4 | 填声明式测试契约：`check/when/do/expect/evidence` | atom 契约 |
| 5 | 程序结构校验：字段完整性、原文保留 | 校验报告 |

**不可变边界**：场景构建器只决定"怎么测"，**不能改写"测什么"**。原父项文本和权重一律不动。

## 1.2 复核模式

| 模式 | 行为 | 何时用 |
|---|---|---|
| `strict` | 语义问题阻断发布 | **默认**，正式跑分 |
| `advisory` | 只记录 finding，不阻断 | 显式选择的实验，或明确接受后续人工复核 |

注意 `advisory_audit`（direct/hidden 联合 authoring 的安全审计协议）**不是** `review_mode=advisory` 的同义词，不能混用规则。

## 1.3 冻结与执行

```bash
uv run python scripts/decompose_rubrics.py \
  --input /abs/path/request.json \
  --output /abs/path/specs/game-cp1 \
  --harness codex+gpt-6-astra \
  --review-mode strict \
  --max-attempts 3 --timeout 3600
```

输出目录必须不存在。随后：

1. 人工验收 `publication`（full / partial）与 `parent_status`；
2. 冻结 `detailed_rubrics.json`，记录 **SHA256**；
3. 准备 manifest（`scoring_protocol=rubric_cp_v1`、`scoring_mode=scene_harness`）；
4. 场景构建生成 `plan.json`，独立适配器复核后冻结；
5. 宿主按冻结 plan 回放，只允许 `press/hold/click/move/wait/key_down/key_up/mouse_down/mouse_up/wheel/reload`；
6. judge 逐 atom/case 判 `PASS / FAIL / UNKNOWN`。

**`prepare_js` 只建立经审查的前提，`observe_js` 只读**，都不能代替待测原生行为。

## 1.4 计分公式（照抄权威定义）

```text
状态优先级: FAIL > BLOCKED_ADAPTER > UNKNOWN > PASS

score                = Wpass / Wmeasured          （Wmeasured=0 时为 null）
weighted_coverage    = Wmeasured / Wall
spec_coverage        = (Wall - WspecUnavailable) / Wall
judged_coverage      = Wmeasured / (Wall - WspecUnavailable)
end_to_end_coverage  = Wmeasured / Wall
unknown_weight       = Wall - WspecUnavailable - Wmeasured
spec_unavailable_weight = WspecUnavailable
```

**关键含义**：分数只描述已测部分，覆盖率描述测到了多少。**不能只报分数而隐藏大量 UNKNOWN。**

多 CP 轨迹：`trajectory` 是各 CP score 的等权平均，只有 CP 连续且每轮都有非空 score 时 `complete=true`。

## 1.5 第一段通过判据

- [ ] `publication` 已知（partial 需列出未发布父项及原因）
- [ ] strict 模式下 `semantic_review` 无未决 issue
- [ ] atom 单属性，原文的数量/否定/条件/AND-OR 全部保留
- [ ] `unresolved` 确属不可表达，不是逃避难点
- [ ] 规格 SHA256 已记录
- [ ] 每个原子/case 都有 `evidence-contract/1`：实际 judge/effort、规格/源码/plan/runtime/评估代码 SHA、证据引用和三种状态齐全
- [ ] 只有 `accepted` 的 PASS/FAIL 进入 measured；辅助 codejudge 保持 diagnostic，视觉/音频纯 code PASS 被拒绝
- [ ] 每个原始父项恰好一行评分，未声明/重复判词已丢弃

---

# 第二段：挖掘评分流程

**权威出处**：[`rubric-mined-acceptance-pipeline-zh.md`](rubric-mined-acceptance-pipeline-zh.md)（425 行，方法论）
**可执行规格**：[`mining-acceptance-rule-zh.md`](mining-acceptance-rule-zh.md)（174 行，可直接交给 agent）
**验证器**：[`eval-methodology/mining-gate/`](eval-methodology/mining-gate/README.md)（`audit` / `stage1` / `stage2`，50 tests）

## 2.1 一句话规则

> **每一轮都要有评分；最后一轮 `opus5.5` 和 `opus5` 两个模型的分数都低于 0.65。挖掘点放 public 还是 hidden 不限。**

## 2.2 三步

```bash
GATE=docs/eval-methodology/mining-gate

# ① 先体检：这道题的分数可信吗
python3 $GATE/mining_gate.py audit --task T063 --group 3组
python3 $GATE/mining_gate.py audit --all-tasks          # 全库扫描

# ② 结构预检：mined spec 可评分吗、证据真实吗
python3 $GATE/mining_gate.py stage1 --task T098 --group 5组 --mined /path/T098.mined.json

# ③ 统计验收：末轮达标吗
python3 $GATE/mining_gate.py stage2 --task T098 --group 5组 \
  --score-current /path/T098.score.mined.json \
  --score-history /path/T098.score.json \
  --mined /path/T098.mined.json --output /path/T098.gate.json
```

退出码：`0` PASS / `1` FAIL / `2` INSUFFICIENT_DATA。

**必须先跑 audit。** 实测有 10 道题末轮只判了 8%–38% 的父项就报出分数（T063 报 1.000 但 11 个父项只判 2 个），这类分数不能用来判断难度。

## 2.3 判定矩阵

```text
SOTA 组 = ["opus5.5", "opus5"]     固定，不按分数挑
stretch_max = 0.65   target_max = 0.75   warning_max = 0.80
required_below = 2
```

| 条件 | band | 结果 |
|---|---|---|
| 两个模型都 ≤0.65 | `STRETCH` | PASS（达标） |
| 无模型 >0.75 | `TARGET` | PASS（`stretch_not_reached`） |
| 无模型 >0.80 | `WARNING` | PASS + warning |
| 有模型 >0.80 | `FAIL` | FAIL |

**必须按个数判，不能按平均判**：`opus5.5=0.40, opus5=1.00` 平均 0.70 看着达标，但 opus5 满分通过。

## 2.4 为什么不用 overall 降分

只挖末轮时 `overall_delta = final_delta / N`，恒被 `public_final / N` 封顶。N≥11 时上限 <0.0909，**数学上不可能达到 0.10**。实测 42 题按旧口径只有 4 题可行。`overall_delta` 现在是诊断量，判定书必须输出 `overall_delta_ceiling`。

## 2.5 第二段通过判据

- [ ] `audit` 显示末轮有效率 ≥0.60
- [ ] Stage 1 `evidence_verified=true`（引文真的在文件里）
- [ ] mined 有效判定率 ≥0.60，`mined_count >= min_mined_parents(1)`
- [ ] `below_stretch_count >= 2`
- [ ] `provenance.replay_only = false`
- [ ] 每题至少 1 个 mined 父项（已 ≤0.65 的题只要求覆盖，不再压分）

---

# 第三段：最终准出流程

> ⚠️ **本段是新增提案。** 仓库此前没有准出/发布流程文档（全库检索 `准出` / `usable_for_ranking` 零命中）。
> 以下判据由前两段的既有规则推导而来，**需要团队确认后才算生效**。

## 3.1 准出三问

一道题要进排名，必须同时回答：

1. **测到了吗**——规格是否发布、评分是否完整、覆盖率是否够？
2. **够难吗**——末轮 SOTA 是否达标？
3. **可信吗**——哈希是否可追溯、有无回放污染、判定是否可复算？

## 3.2 准出判据

| 类别 | 判据 | 来源 |
|---|---|---|
| 规格 | `publication=full`，或 partial 已列出未发布项且有结论 | 第一段 |
| 规格 | `spec_coverage ≥ 0.90`（未发布父项权重占比 ≤10%） | **提案** |
| 评分 | 每个 CP 都有非空 score，`judged_coverage ≥ 0.60` | 第一段 + 第二段 audit 同源阈值 |
| 评分 | 五模型齐全（含 opus5.5、opus5、gpt5.6、gpt6astra、kimik3） | 第二段 SOTA 组定义 |
| 难度 | 至少 2 个 SOTA 模型末轮 ≤0.65；或 ≤0.75 记 TARGET | 第二段 |
| 挖掘 | 每题至少 1 个 mined 父项且有效率 ≥0.60 | 第二段 |
| 溯源 | 规格 / 评分 / 配置三者 SHA256 齐全 | 第一段 §5.4、第二段 §9 |
| 洁净 | `replay_only=false`、`production_acceptance≠false`、无 `source_changed` | 第一段 §5.3、§11 |

**任一硬项不满足 → 不准出。**

## 3.3 准出状态

```text
RELEASED      全部判据通过，可进排名
PENDING_MINE  评级合格但末轮未达标 → 回第二段继续挖
PENDING_SCORE 拆分合格但评分不全 → 回第一段补评分
BLOCKED       规格未发布 / 覆盖率不足 / 有回放污染 → 回第一段重修
```

## 3.4 准出前必查（可执行）

```bash
# 1) 覆盖率与分数（第一段）
python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print({k:d[k] for k in ('score','weighted_coverage','judged_coverage','unknown_weight')})" spec.json

# 2) 末轮难度（第二段）
python3 $GATE/mining_gate.py stage2 --task Txxx --group N组 \
  --score-current /path/Txxx.score.mined.json \
  --score-history /path/Txxx.score.json \
  --mined /path/Txxx.mined.json --output /path/Txxx.gate.json
echo "exit=$?"    # 0=准出候选 1=回第二段 2=补数据

# 3) 溯源与洁净
python3 -c "
import json,sys
d=json.load(open(sys.argv[1]))
p=d['provenance']
assert p['replay_only'] is False, '回放污染'
assert all(i.get('sha256') for i in p['inputs']), '缺哈希'
print('✅ 溯源完整')
" /path/Txxx.gate.json
```

## 3.5 准出判定书模板

```text
题目：Txxx（N组，N 轮）
结论：RELEASED / PENDING_MINE / PENDING_SCORE / BLOCKED

规格：publication=full, spec_coverage=0.95, sha256=abcd…
评分：judged_coverage=0.92, 五模型齐全
难度：opus5.5.final=0.58, opus5.final=0.62, below_stretch_count=2/2 → STRETCH
挖掘：mined_count=3, mined 有效率=1.00, S1-3 evidence_verified=true
诊断：overall_delta=0.031（N=10，ceiling=0.078，不参与判定）
溯源：config sha256=ef01…, replay_only=false
```

---

# 附：三段之间的边界

| 问题 | 属于哪段 | 不该在哪段解决 |
|---|---|---|
| 原子写得不可判 | 第一段 | 不要靠调 judge 或改阈值糊过去 |
| 覆盖率低 | 第一段 | 不要在第二阶段用"分数低"掩盖"没测" |
| 末轮分数不够低 | 第二段 | 不要回头改原 public 规格 |
| 想靠加数量凑降分 | 第二段 | 数量不是难度 |
| 准出判据想放宽 | 第三段 | 不要为了准出改 `stretch_max` |

**一句话**：第一段保证"测得对"，第二段保证"够难"，第三段保证"可信"。三者都不能互相顶替。

---

## 文档地图

| 段 | 主文档 | 配套 |
|---|---|---|
| 一、拆分评分 | [`rubric-current-split-evaluation-zh.md`](rubric-current-split-evaluation-zh.md) | [`rubric-split-eval-mining-handbook-zh.md`](rubric-split-eval-mining-handbook-zh.md)、[`rubric-parent-audit-zh.md`](rubric-parent-audit-zh.md)、[`rubric-design-public-hidden-zh.md`](rubric-design-public-hidden-zh.md)、[`rubric-revision-review-zh.md`](rubric-revision-review-zh.md)、[`rubric-cp-evaluation.md`](rubric-cp-evaluation.md)、[`rubric-delta-decomposition-zh.md`](rubric-delta-decomposition-zh.md) |
| 二、挖掘评分 | [`rubric-mined-acceptance-pipeline-zh.md`](rubric-mined-acceptance-pipeline-zh.md) | [`mining-acceptance-rule-zh.md`](mining-acceptance-rule-zh.md)、[`eval-methodology/mining-gate/`](eval-methodology/mining-gate/README.md)、[`eval-methodology/defect-mining/`](eval-methodology/defect-mining/README.md) |
| 三、最终准出 | 本文 §3 | — |
