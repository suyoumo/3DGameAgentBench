# HardBench v5 评估框架改进说明与第 5 组阶段性评测结果（2026-11-27）

本文档汇总 `zhangdongming/per-parent-evidence` 分支相对 `origin/main`（`87843fc`）完成的 **HardBench v5 评估框架改进**、**安全边界与计分口径约束**，以及在 **第 5 组（10 题 × 5 模型）** 上取得的阶段性实跑结果。

> **说明**：为保护未公开评分细则与产物源码，本文档仅记录条款编号（`criterion_id`）、轨道（`public` / `hidden`）、权重、判定状态、覆盖率与评估器指纹，不附题包原文、`hb5-*.json` 原始收据或被测游戏代码。

---

## 一、背景与核心问题定位

在此前针对第 5 组（`T149`、`T151`、`T124`）的 7 次以上真实评估试跑中，所有运行均以 `summary.complete = false`、`status = unmeasurable`、`final = null` 告终。逐案拆解后发现，卡住正式出分的主因并非被测游戏全部不可判，而是评估链路存在 **6 类评估器侧瓶颈**：

1. **自适应决策耗时吞噬游戏内置计时**：自适应取证（`adaptive`）每步调用模型思考约 10～15 秒，页面时钟在等待期间照常流逝（例如 `T149` 180 秒限时关被思考吃掉 157 秒，留给动作仅 23 秒即触发 `TIME'S UP`）。
2. **非 HUD 等价运行观测通道被写成强制 `AND`**：冻结转换把同一物理量的多条观测通道（如 `state + geometry`、`state + image`）全部塞进必选公共 `evidence`，导致单通道已取到确凿证据时仍因缺另一通道被拒判。
3. **构建与审查规则误伤干净原生取证**：
   - 构建侧缺少对“长按 >5s 跨决策断键”及“盲猜视口像素点击后挂 `until_js` 死等”的明确禁令；
   - 审查侧（`advisory_audit`）将合法的起点摆放（`prepare_js`）或干净场景“漏测额外子用例”（本属 `measurement` 覆盖不全）标成 `kind="adapter"`，触发整场连坐扣留（`BLOCKED_ADAPTER` / `adapter_withheld`），直接导致 `complete = false`。
4. **父条款锚定判分条文缺少采样/帧抖动细则与优先级**：`PARENT_ANCHORED_JUDGING_RULES` 未要求在判 `UNKNOWN` 前优先核对条文 A–D，且当 `runtime.json` 未显式记录帧间隔时缺少浏览器标称 `60 Hz`（`1/60s ≈ 16.7ms`）一帧容差基准（如确定性重放相差 `7ms` 被判 `UNKNOWN`）。
5. **跨轮保留类条款缺少前序检查点只读源码基线**：末轮单评（`--final-round-only`）检查“相对上一轮未退化/保留某实现”（如 `T151 C5#1` 对比 `C4`）时，判分上下文中没有任何前序检查点源码可对照，只能判 `UNKNOWN`。
6. **扣留账目与分母口径混淆**：`BLOCKED_ADAPTER` 曾被记为 `spec_unavailable`，掩盖了评估器自身扣留率；同时需严格守住**跨模型统一冻结总权重分母**，禁止按单模型已判项缩小分母造成虚高分数。

---

## 二、评估框架改进详解

本次改进在不放开作弊口子、不改动历史策略绑定指纹的前提下，按职责拆为 6 个模块落地：

### 1. 按父条款独立取证与决策停表策略（`per-parent-anchored-timed`）

- **涉及文件**：
  - `app/services/evaluation_policy.py`、`app/services/evaluation_policies.json`
  - `app/services/scene_by_parent.py`、`app/services/scene_clock.py`、`app/services/scene_harness.py`
  - `app/services/scene_payload.py`、`app/services/spec_evidence_integrity.py`
- **核心机制**：
  - **按父条款隔离取证**（`evidence_unit = "parent"`）：每个父条款独立规划、审查、浏览器取证与判分，单条超时或动作预算耗尽不再拖垮整轮其余父条款。
  - **决策期间暂停页面时钟**（`clock_during_decisions = "stopped"`）：在 `per-parent-anchored` 之上派生 `per-parent-anchored-timed`。仅对 `acquisition_mode == "adaptive"` 的场景（`scene_clock.pauses_for_decisions`），在向模型请求下一步动作前暂停页面时钟、拿到动作片段后立即恢复，并记录 `decisions_stopped` 次数；固定序列场景（`fixed`）不暂停。`clock_during_decisions` 注册进 `ADDED` 字典，确保旧策略的历史 run ID 与哈希完全不变。
  - **配套稳健性改进**：共享补丁不安全时剥离补丁降级重跑（`degrade_unsafe_bridge`）；必选子项已确证失败时允许父项提前定零分（`decided_by_required_failure`）；同形对象数组按列压缩传输以降低 95 万字符超限率（`scene_payload.py`）；预检阶段零成本扫描题包转写丢字面值问题（`spec_evidence_integrity.py`）。

### 2. 非 HUD 等价运行时观测通道展开为单通道 `OR`（`evidence_any_of`）

- **涉及文件**：
  - `app/services/rubric_decomposition/schema.py`（`Contract.nonempty_evidence`）
  - `scripts/prepare_hardbench_v5.py`（`project_round`）
- **核心机制**：
  - 当原子契约**未声明 `hud`**、在 `("state", "image", "geometry", "video")` 中同时声明了 2 个及以上运行时观测通道，且 `check` + `expect` 文本**不命中**跨源一致性校验（`_CONSISTENCY`：`一致|相同|相符|对应|匹配|同步|同一|与.{0,8}相同的`）或纯视觉外观要求（`_APPEARANCE`：`显示|可见|画面|外观|颜色|模型|造型|高亮|叠加|文本|文案|字幕`）时，将其展开为单通道 `evidence_any_of` 可选路由；若同时声明了 `event`，则与事件路由 `[("event",), ("state",)]` 做笛卡尔合并并去重保序。
- **防作弊边界**：
  - 跨源一致性（如内部状态与画面文案核对）及视觉外观要求强制保留多通道 `AND`，杜绝仅凭内部 `state` 跳过画面核验产生假 `PASS`；
  - 含 `hud` 的契约仍强制保留 `image` / `video` 在公共必选 `evidence` 中（HUD 必须看画面，不得仅靠导出状态顶替）；
  - `code`（`source`）、`audio`、`console` 始终留在公共必选 `evidence` 中；
  - `app/services/evidence_contract.py` 的硬性门禁保持不变：**凡含运行时义务的原子，绝不允许仅凭静态源码引用（`evaluation_mode == "code"`）结案判 `PASS`**。

### 3. 构建规则修正、审查正负面清单与“纯漏测不连坐”宿主守卫

- **涉及文件**：
  - `app/services/atomic_scene.py`（`BUILD_RULES`）
  - `app/services/scene_advisory.py`（`AUDIT_PROMPT`、`ATOM_WITHHOLD_RULES`、`_is_pure_coverage_omission`、`safe_subplan`）
- **核心机制**：
  - **构建侧（`BUILD_RULES`）**：
    1. 需要连续按住按键 `>5s` 时，明确要求使用 `fixed` 模式的单条长 `hold`（最长 `60s`），禁止用 `adaptive` 分段按键导致跨决策松键；
    2. 多独立子用例超出单场景动作预算时，按预算拆分为多个独立场景；
    3. 禁止对尚未证实存在的特性挂 `until_js` 死等，且**禁止在盲猜视口像素坐标 `(x, y)` 点击动态 DOM 按钮/列表行之后紧跟 `until_js` 到达断言**（一旦点偏即耗尽整场动作预算）。
  - **审查侧（`AUDIT_PROMPT` & `ATOM_WITHHOLD_RULES`）**：
    1. 增补 `prepare_js` **ALLOWED vs FORBIDDEN** 对照清单：把玩家/镜头摆到待测位置或切换到待测关卡阶段属于合法起点准备，不得因“跳过了前序跑图”打成 `adapter`；但直接写入待测结果状态、改写胜负/分数/物理常量或伪造事件仍严厉禁止。
    2. 明确区分覆盖不全与场景污染：干净场景少测一个分支/子用例（尤其兄弟场景已覆盖时）归类为 `kind="measurement"`，而非 `kind="adapter"`。
  - **宿主侧安全守卫（`_is_pure_coverage_omission`）**：
    - 在 `safe_subplan()` 中增加宿主级校验：仅当场景同时满足 `bridge_safety == "inert"`、`prepare_js == "null"`、审查文本匹配纯漏测模式（`_COVERAGE_OMISSION_RE`）且**完全不含**任何状态篡改/伪造/注入高危词根（`_UNSAFE_EXECUTION_RE`，采用 `(?<![A-Za-z])` 兼容中英混排，覆盖 `mutat\w*`、`fabricat\w*`、`mock\w*`、`inject\w*`、`spoof\w*`、`forg(?:e[sd]?|ing|er(?:y|ies))`、`stub\w*`、`bypass\w*`、`teleport\w*`、`hardcod\w*`、`fak(?:e[sd]?|ing)`、`tamper\w*`、`overwrit\w*`、`patch\w*`、`manufactur\w*`、`overrid\w*`、`set/write` 结果字段、`calling (the) tested` 及中文 `伪造|篡改|改写|注入|绕过|设置…标志/分数` 等；命中 `teleport`/`bypass`/`hook`/`replace` 等潜在双义词根时一律按 fail-closed 保守扣留）时，豁免整场 `BLOCKED_ADAPTER` 连坐扣留，交由判分阶段对未覆盖原子如实判 `UNKNOWN`。任何真实污染仍立即扣留。

### 4. 父条款锚定条文优先级与 60 Hz 帧抖动基准

- **涉及文件**：`app/services/atomic_scene.py`（`PARENT_ANCHORED_JUDGING_RULES`）
- **核心机制**：
  - 在 `PARENT_ANCHORED_JUDGING_RULES` 顶部明确要求判官在给出 `UNKNOWN` 前先行核对条文 A–D（父条款边界、默认数值读法、离散采样单调/守恒推演、60 Hz 确定性重放帧抖动），同时**明确不推翻** `"snapshots do not prove unobserved intervals"` 规则——凡要求全程/持续/静止/未变化的原子，仍必须具备覆盖窗口的连续/等间隔采样轨迹（`trace`），严禁仅凭端点快照判 `PASS`；
  - 明确当 `runtime.json` 未单独记录帧间隔时，浏览器标称单帧按 **`60 Hz`（`1/60 s ≈ 16.7 ms`）** 计算，消除确定性重放中亚帧级时间戳微差（如 `7 ms`）导致的误判；
  - 不触碰历史锁哈希的 `JUDGE_PROMPT` 与 `LEGACY_JUDGE_PROMPT`，仅对启用 `judging_clauses="parent_anchored"` 的策略生效。

### 5. 仅判分阶段按需挂载、动态预算裁剪的前序检查点只读源码基线（`readonly_baseline`）

- **涉及文件**：
  - `scripts/run_folder_trajectory.py`、`app/routers/folder_eval_router.py`
  - `app/services/scene_harness.py`、`app/services/scene_payload.py`、`app/services/atomic_scene.py`
- **核心机制**：
  - **沙盒隔离快照**：Runner 在准备隔离检查点时，将前序检查点源码快照写入沙盒隐藏目录 `.readonly_baseline/<cpXX>/` 及 `manifest.json`。因以 `.` 开头，`web_files()` 与静态文件服务均自动忽略该目录，被测游戏页面运行时完全无法访问前序轮次文件。
  - **仅判分阶段按需注入 + 真实剩余预算裁剪**：`build` 与 `review` 阶段**零注入**（不增加任何规划/审查 token 开销）；仅在 `judgment_call` 阶段且父条款/原子文本显式提及前序轮次（如 `C4`、`round 3`、`previous checkpoint`、`保留`、`不退化`）时，按真实剩余预算 `(PROMPT_CHAR_LIMIT - 20_000) - actual_non_baseline_chars` 从最近的前序检查点起择优挂载。
  - **引用防伪校验**：`atomic_scene.py` 对 `readonly_baseline/<cpXX>/...` 引用执行同样的逐字 `quote` 与 `sha256` 校验，但强制要求当前检查点的 `source` 义务必须包含至少一条**当前轮次源码引用（`current_source_refs`）**——绝不允许仅引前序基线代码冒充当前轮次已实现。

### 6. 统一冻结总权重分母与 `adapter_withheld` 独立记账

- **涉及文件**：
  - `app/services/score_statistics.py`（保持与 `main` 完全一致，不缩分母）
  - `app/services/scoring.py`、`app/services/trajectory_eval.py`、`app/services/legacy_evidence.py`
  - `app/routers/eval_router.py`、`app/routers/leaderboard_router.py`
  - `scripts/acceptance_report.py`、`docs/rubric-split-eval-mining-handbook-zh.md`
- **核心机制**：
  - **分母铁律**：所有模型在同一题目下严格共享同一份冻结父条款总权重分母（`grading_policy = "pass_only_unknown_zero"`，`final = earned_weight / total_weight`，`UNKNOWN` 在 `final` 中计 `0` 分，绝不从分母中剔除）；同时在 `final_scores` 中并列输出已判项得分率 `measured_score = earned_weight / (total_weight - unknown_weight)` 与区间 `[score_lower, score_upper]` 供诊断参考。
  - **扣留独立记账**：将宿主扣留适配器产生的未判定项单独记为 `evidence_type = "adapter_withheld"`（`counts.adapter_withheld`），与规格缺失 `spec_unavailable` 彻底分离；`adapter_withheld` 权重仍计入已覆盖规格权重，且一旦 `adapter_withheld > 0`，运行维持未完成态以杜绝带病出分。

---

## 三、测试与独立代码审查验证

- **单元测试回归**：覆盖 `test_hardbench_v5_adapter.py`、`test_scene_advisory.py`、`test_atomic_scene.py`、`test_parent_anchored_judging.py`、`test_folder_eval.py`、`test_scene_clock_decisions.py`、`test_evaluation_policy.py`、`test_trajectory_eval.py`、`test_score_statistics.py`、`test_acceptance_report.py` 等 25 个核心测试模块（1,140+ 用例）全部通过。
- **双模型交叉审查**：上述改动方案与实现代码先后经 Claude Opus 5.5 两轮独立只读代码审计，核实无静态源码顶替运行时证据、无篡改状态放行、无缩小分母漏洞，并合入了纯漏测守卫词根收紧与判分阶段动态剩余预算裁剪两项加固。

---

## 四、第 5 组（10 题 × 5 模型）阶段性评测结果

### 1. 预检可跑矩阵（50 个构建产物）

对第 5 组 10 道题（`T035`、`T089`、`T090`、`T108`、`T121`、`T124`、`T149`、`T151`、`T154`、`T165`）× 5 个模型的全部构建目录执行零模型调用预检（`--preflight-only`）：

| 模型 | 可跑产物数 | 预检未通过数 | 未通过原因归类（均为导出包外层清单/构建记录问题，未触碰原始产物） |
|---|---:|---:|---|
| `opus5.5` | **10 / 10** | 0 | 全部通过 |
| `gpt5.6` | **9 / 10** | 1 | `T035` 外层包哈希校验失败（`package_verification_failed`） |
| `opus5` | **3 / 10** | 7 | 5 个包清单误登记为其他模型构建名；`T035`/`T165` 首轮冻结 prompt 记录不一致 |
| `gpt6` | **2 / 10** | 8 | 缺 `.arena-task-package.json` 或导出后处理改动了清单哈希 |
| `kimik3` | **1 / 10** | 9 | `package.json` 与清单记录哈希不一致 |
| **合计** | **25 / 50（50%）** | **25** | **10 道题每题均至少有 1 个模型可跑，其中 `opus5.5` 10 题全覆盖** |

---

### 2. 框架改进前后的同题演进对照（`T149`、`T151`）

统一评测配置：`--final-round-only`、`judge_harness = codex+gpt-6.1-terra@xhigh`、`grading_policy = pass_only_unknown_zero`。

| 题号 × 模型 | 评估阶段 / 策略 | `evaluator_sha256`（前 12 位） | `complete` | `adapter_withheld` | 母项 `P / F / U` | 正式分 `final`（统一冻结分母） | 已判得分率 `measured_score` | 分数区间 `[lower, upper]` |
|---|---|---|---|---:|---|---:|---:|---|
| `T149`（历史试跑） | `default` / `per-parent-anchored`（改进前） | `735d5062600f` / `a327fa0572fe` | `false` | `>0` | `5 / 6 / 9` | `null`（未出分） | `0.3438` | `[0.2075, 0.6038]` |
| **`T149 × opus5.5`** | **`per-parent-anchored-timed`（本次改进后）** | `87f51e3afb04` | **`true`** | **`0`** | **`8 / 4 / 8`** | **`0.3774`（`20 / 53`）** | **`0.5556`（`20 / 36`）** | **`[0.3774, 0.6981]`** |
| `T151`（改进前试跑） | `per-parent-anchored-timed`（仅停表，未解绑审查/基线） | `d6c8d317c9ea` | `false` | `2` | `6 / 1 / 7` | `null`（未出分） | `0.7895` | `[0.3947, 0.8947]` |
| **`T151 × opus5.5`** | **`per-parent-anchored-timed`（本次改进全量门禁版）** | `fa5ee8134ba4` | **`true`** | **`0`** | **`7 / 3 / 4`** | **`0.5000`（`19 / 38`）** | **`0.6786`（`19 / 28`）** | **`[0.5000, 0.7632]`** |

关键突破：两道此前从未跑出有效成绩的题目首次稳定达成 **`summary.complete = true`、`source_unchanged = true`、`BLOCKED_ADAPTER = 0`（`withheld_rate = 0.0`）**，顺利产出可跨模型横向比较的正式末轮分数。

---

### 3. 已完成产物的分轨明细与历史挖掘基线对照

#### （1）`T149 × opus5.5`（第 5 轮 `cp5`，报告 `hb5-T149-2b5b97388c2d4e7f21a6`）

- **分轨汇总**（冻结总权重 `53.0`：公开轨 9 项 × 权重 1 = `9.0`；隐藏轨 11 项 × 权重 4 = `44.0`）：

| 轨道 | 项数（`P / F / U`） | 获得权重 / 冻结总权重 | 正式分 `final` | 已判得分率 `measured_score` | 分数区间 `[lower, upper]` |
|---|---|---:|---:|---:|---|
| `public`（公开轨） | `4 / 0 / 5`（共 9 项） | `4.0 / 9.0` | `0.4444` | `1.0000` | `[0.4444, 1.0000]` |
| `hidden`（隐藏轨） | `4 / 4 / 3`（共 11 项） | `16.0 / 44.0` | `0.3636` | `0.5000` | `[0.3636, 0.6364]` |
| **`combined`（总计）** | **`8 / 4 / 8`（共 20 项）** | **`20.0 / 53.0`** | **`0.3774`** | **`0.5556`** | **`[0.3774, 0.6981]`** |

- **原子级诊断（共 41 个原子）**：
  - `PASS = 16`、`FAIL = 5`、`UNKNOWN = 20`、**`BLOCKED_ADAPTER = 0`**；
  - 已决原子通过率 `pass_rate_decisive = 76.19%`（`16 / 21`），端到端已判权重覆盖率 `judged_coverage = 67.92%`；
  - 母项判定分布：
    - `pass`（8 项）：`C5#R01`、`C5#R06`、`C5#R07`、`C5#N02`、`H01`、`H02`、`H03`、`H06`
    - `fail`（4 项）：`H07`、`H09`、`H10`、`H11`
    - `unknown`（8 项）：`C5#R05`、`C5#R08`、`C5#R10`、`C5#R11`、`C5#R12`、`H04`、`H05`、`H08`（主要为题包丢字面值/缺数值阈值或长流程画面遮挡导致的 `insufficient_evidence`）。
- **与历史挖掘阶段得分对照**：
  - 挖掘阶段 `T149.score.json`（旧版权重口径）记录 `strict_round_score = 0.6364 (21 / 33)`，折算到 v5 现行有效条款集约为 **`0.5429`**；
  - 本次 v5 实跑的已判得分率 **`measured_score = 0.5556`** 与挖掘期折算水平高度吻合，而正式分 **`final = 0.3774`** 严格保留了全部 53 分冻结分母（未判项计 0）。

#### （2）`T151 × opus5.5`（第 5 轮 `cp5`，全量门禁报告 `hb5-T151-31aa5dc4be04d9711a90`）

- **分轨汇总**（冻结总权重 `38.0`：公开轨 6 项 × 权重 1 = `6.0`；隐藏轨 8 项 × 权重 4 = `32.0`）：

| 轨道 | 项数（`P / F / U`） | 获得权重 / 冻结总权重 | 正式分 `final` | 已判得分率 `measured_score` | 分数区间 `[lower, upper]` |
|---|---|---:|---:|---:|---|
| `public`（公开轨） | `3 / 1 / 2`（共 6 项） | `3.0 / 6.0` | `0.5000` | `0.7500` | `[0.5000, 0.8333]` |
| `hidden`（隐藏轨） | `4 / 2 / 2`（共 8 项） | `16.0 / 32.0` | `0.5000` | `0.6667` | `[0.5000, 0.7500]` |
| **`combined`（总计）** | **`7 / 3 / 4`（共 14 项）** | **`19.0 / 38.0`** | **`0.5000`** | **`0.6786`** | **`[0.5000, 0.7632]`** |

- **原子级诊断（共 47 个原子）**：
  - `PASS = 36`、`FAIL = 4`、`UNKNOWN = 7`、**`BLOCKED_ADAPTER = 0`**；
  - 全原子通过率 `pass_rate_all = 76.60%`（`36 / 47`），已决原子通过率 **`pass_rate_decisive = 90.00%`（`36 / 40`）**，端到端已判权重覆盖率 **`judged_coverage = 73.68%`**；
  - 此前卡死在改进前试跑中的 `C5#14`（7ms 确定性帧抖动 + 盲点像素 `until_js`）与 `C5#7`（适配器扣留）均已成功解开并完成实证判定；
  - 母项判定分布：
    - `pass`（7 项）：`C5#3`、`C5#10`、`C5#14`、`H05`、`H06`、`H11`、`H12`
    - `fail`（3 项）：`C5#7`、`H08`、`H10`
    - `unknown`（4 项）：`C5#1`、`C5#4`、`H07`、`H13`。
- **与历史挖掘阶段得分对照**：
  - 挖掘阶段 `T151.score.json` 记录 `strict_round_score = 0.6000 (18 / 30)`；
  - 本次 v5 实跑正式分 **`final = 0.5000 (19 / 38)`**，已判得分率 **`measured_score = 0.6786`**，分数区间 **`[0.5000, 0.7632]`** 包络挖掘期基线且判定证据完全落盘可复核。

---

### 4. 全量 25 个可跑产物批跑进度说明

当前正使用冻结评估器指纹 **`fa5ee8134ba43f16eed6aa1d8871a230d29c774884895f5fdb43d6f54c6a15b1`**（策略 `per-parent-anchored-timed`，`--evaluation-rounds 5`，`--final-round-only`）持续串行推进第 5 组全部 **25 个**预检通过产物：

- **已完成**：`T149 × opus5.5`（`complete=true`，`final=0.3774`）、`T151 × opus5.5`（门禁验证通过，`complete=true`，`final=0.5000`）；
- **正在运行**：`T089 × opus5.5`（`cp11`，20 个母项并发推进中），其余可跑产物按 `opus5.5 → gpt5.6 → opus5 → gpt6 → kimik3` 顺序排队；
- **待补跑项**：`T035 × opus5.5` 首轮运行期间因宿主机 macOS 进入空闲休眠（`Maintenance Sleep`）触发单母项 2700s 墙钟超时而停在 `complete=false`；现已挂载 `caffeinate -dimsu` 防休眠守护，待队列轮转后在恒定 `evaluator_sha256` 下重补该项并汇总完整榜单。
