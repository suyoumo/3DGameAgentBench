# 任务准入标准（TASK_STANDARD v2）

> **题体系区分（2026-07-31 起）**：题库已按两代体系注册分类，见 `benchmarks/README.md`——
> change 协议新题（17 道，本标准验收）、EXEMPLAR 标杆（aether_sanctum）、legacy 旧题（102 道，
> 退役为种子库，不按本标准验收、与 change 题分榜）。程序判定：suite.json 的 prompt entry
> 含 `changes` 字段即 change 题。
>
> **v2 与 CHANGE_PROTOCOL.md 的关系**：milestone 切片体系（suite + milestones 标注）为 **legacy**；
> 新题一律走 `CHANGE_PROTOCOL.md` 的 **change 协议**（suite 带 `changes` 字段 + `state_schema`）。
> 本文 S1-S5 为 legacy milestone 题标准；change 题适用 S2（v2 规则组）+ S3 + S6 + S7，
> 结构/语义校验以协议 3 节的 C1-C11（经 task_admission R12 执行）为准。
>
> 一道题**合格 = 同时满足其体系要求的全部标准**。验收工具映射在每条标准后注明。

---

## S1 结构完整（legacy milestone 题）

**定义**：suite 的 milestones 标注通过 `milestones.py::split_milestones` 的全部 4 道校验：
1. 编号小节存在且无重复
2. 并集覆盖全部 feature sections（state section 除外）
3. criteria 并集 == 原 criteria 全集
4. state_fields 并集 == 状态块全部字段，且无字段被两个里程碑同时 claim

**change 题替代**：R12 —— suite 通过 `change_spec.load_changes` 的全部 C1-C11 校验
（turn 结构/判据引入唯一性/retire-replace 合法性/逐轮字段可见性/缺席检查/防泄漏/state_schema 一致性，
见 CHANGE_PROTOCOL 3 节）。

**验收工具**：`probe_longhorizon/task_admission.py`（milestone 题规则 S1；change 题规则 R12，
ChangeSpecError 消息中的 C 编号逐条映射为 E 级）

**自动化程度**：全自动，一条命令。

---

## S2 语义对齐

**定义**：suite 通过 `task_admission.py` 的规则组，无 ERROR：

| 规则 | 含义 | 严重度 | 适用 |
|---|---|---|---|
| R1 | 每个里程碑的 state_fields 非空（纯展示里程碑除外） | W | milestone |
| R2 | criteria 的 hint/assertions 引用的字段在其里程碑累积可见集内 | E | milestone（change 题由 change_spec C5 覆盖，不重复查） |
| R3 | criteria 引用的资产在其里程碑可见集内 | E(hint) / W(desc) | milestone |
| R4 | 数值阈值只出现在 assertions，description 不含比较数字（单源规则） | E(有assertions时) / W(无assertions时) | 两者 |
| R5 | 每条 criterion 引用了所属里程碑至少一个新增字段 | W | milestone |
| R6 | check_type 归一化后在 judge 路由表内 | E | 两者 |
| R7 | milestones.py 与 suite.json 标注一致（单源：suite.json） | E | milestone |
| R8 | assertions 结构合法（id/mode/field/op/sampling 枚举正确）；change 题对 criteria 全集 + 每个 turn `criteria_replaced` 的替换判据都查，枚举含协议 6 节的 `absent` 算子 | E | 两者 |
| R9 | det 断言 op ∈ {exists,is_number,is_true,is_false} 且 setup 为空 → 纯存在性断言 | W（change 题中为 E） | 两者（v2 起在 change 题执行） |
| R10 | "行为驱动确定性判据"占比 < 50%（行为驱动 = 有≥1条 det 断言带非空 setup 或 delta/max_during/sustained 采样） | W | change |
| R11 | `benchmarks/<suite>/golden/` 存在且 cpK_index.html（K=1..len(changes)）齐全，且非占位桩（>2KB 且含 `__arena_state` 引用）。**golden 门先于实验（2026-08-01 改序）**：runner 预检要求 R11 通过 **且 golden_replay 报告新鲜 PASS**（suite_sha1 与当前 suite.json 一致），否则拒绝跑实验；`--force` 可强行跳过但 report 标 `golden_validated=false`，禁止入榜 | E | change |
| R12 | change suite 过 change_spec 全部 C1-C11 校验（E 级原样映射；change_spec 缺失时报 I 级不崩） | E | change |
| R13 | `op ==` 精确值断言的数值必须出现在需求文本（turn message/前言/state_schema）中，否则疑似 golden 过拟合（实跑教训见 CHANGE_PROTOCOL §9）；setup 自带坐标豁免 | W | change |
| R14 | 方向敏感断言（increases/decreases 作用于位置/坐标字段）须为方向无关形式（delta_gt 位移量），除非方向约定已写进需求文本 | W | change |
| R15 | change 题必须有合法 taxonomy 元数据块（category/change_profile/input_mode/difficulty_target/role/counted_in_116，枚举合法；exemplar 免查） | E | change |
| R16 | golden replay 报告含 flake 段且存在 flaky 断言（pass/fail 跨轮翻转）→ 每条一个 W（flake_check 结果随 golden replay `--flake N` 落盘） | W | change |
| R17 | remove 轮撤了 `state_fields_retired` 却无行为级 `absence_assertions` 发 W（C7 只要求二选一）：只撤字段抓不到留行为的死代码。2026-08-02 起反向支（有行为断言无撤回字段）不再发 W——无状态字段的机制（纯输入动作）没有字段可撤，行为级断言即完整证据。exemplar 免查 | W | change |
| A1 | state 类判据有至少一个字段锚点 | W | 两者 |

**验收工具**：`probe_longhorizon/task_admission.py`

**自动化程度**：全自动。

---

## S3 可评估

**定义**：
1. 每条 criterion 都有 `assertions` 数组（至少一条 assertion）
2. 每条 assertion 明确 `mode`（deterministic 或 agent）
3. deterministic assertions 通过变异门：M3 (fake_telemetry) 必须 100% kill（change 题见 S7）
4. agent assertions 的 `setup[].goal` 必须是 judge 可用 browser_tool 完成的**具体操作**（写得出操作序列）
5. **禁止纯存在性断言**（R9）：op ∈ {exists,is_number,is_true,is_false} 且 setup 为空的 det 断言
   只证明"字段存在/类型对"，模型不改任何行为、只往 `__arena_state` 挂一个字段即可刷分——
   存在性断言必须搭配行为驱动（非空 setup 或 delta/max_during/sustained 采样）才有判别力。
6. **行为驱动占比**（R10）：suite 级"行为驱动确定性判据"占比 ≥ 50%。
   `task_admission.py` 报告的 `det_pct` 对 change 题按此口径（行为驱动判据数/总判据数）；
   原 S3 hint 子句分类口径保留为 `det_pct_legacy`（strat/sem% 仍按 legacy 口径报告）。
7. **迁移自高价值 3D 手工游戏的题提高门槛**：来自 `games/` 或同等级别完整手工游戏的迁移题，
   deterministic criteria 目标占比应达到 **60–70%**，且至少包含一轮真正的 modify/remove，不能只做
   add-only 的“功能堆叠”。
8. **题目要评真实玩法闭环，不评 judge 友好假字段**：state_schema 应锚定 lap/checkpoint、heat/cops、
   zone/alive、任务推进、资源经济这类真实系统，不应用只服务判分、脱离玩法闭环的 telemetry 分身字段堆分。

**不合格示例**：
- `"goal": "verify the game is fun"` — 不可操作
- `{"op": "exists", "field": "score", "setup": []}` — 纯存在性，可刷分

**合格示例**：
- `"goal": "drive through all 8 checkpoints and verify lap counter increments"` — 可操作
- `{"op": "increases", "field": "score", "sampling": "delta", "setup": [{"type":"agent_action","goal":"break a brick"}]}` — 行为驱动

**验收工具**：
- 结构校验：`task_admission.py`（R8/R9/R10 规则）
- 变异门：`probe_longhorizon/mutation_gate.py`
- agent goal 可操作性：人审（LLM 辅助 C-HINT 评分作参考）

**自动化程度**：半自动（schema + mutation_gate 自动；goal 质量人审）。

---

## S4 回归信号设计（legacy milestone 题）

**定义**：设计文档（或 suite.json 的 milestone 注释）中，每个 Mi（i≥2）写明：
1. "必须修改前面哪个里程碑的哪个系统"（如 M2 摆荡必须覆盖 M1 的速度积分）
2. 至少一条前置 criterion 预期受其影响（即预期可能回归的 criterion）

没有跨系统依赖的题**测不出回归** —— 不合格。

change 题的回归信号由协议结构内建（每轮 checkpoint 重判生效判据全集 + 撤回缺席检查，
见 CHANGE_PROTOCOL 4 节），本条不单独适用。

**验收工具**：人审设计文档。`task_admission.py` 的 S4 代理指标（耦合度 = 读取更早里程碑字段的 criterion 比例）作参考，耦合度 = 0 的题标 W。

**自动化程度**：人审 + 代理指标自动计算。

---

## S5 实跑验证

**定义**：至少 1 次探针实跑（`run_experiment.py`），确认：
1. 无"结构性不可判"的 criterion（如 cp1 要求 anti-leak 下拿不到的资产 → 设计上永远不可能 PASS 的对角线格子）
2. 至少 1 个 checkpoint 冒烟 ALIVE（链条不是从 cp1 就死的）
3. 至少 1 条 criterion 在某个 checkpoint PASS（证明判官能给出正信号）

**验收工具**：`run_experiment.py` 一次运行（~2-3h 机时）

**自动化程度**：需机时，但执行是自动的。

---

## S6 Golden 要求（change 题）

**定义**：`benchmarks/<suite>/golden/` 放**每个 checkpoint 一份 oracle 实现**
（`cp1_index.html … cpN_index.html`，cpK = 前 K 轮需求累积生效后的正确实现），且：
1. **golden replay 100% PASS**：每个 cpK 跑当轮生效判据的全部 deterministic 断言 + 缺席检查，
   任何 FAIL/UNVERIFIED 都不允许（oracle 都过不了的断言是冤判源）
2. **交叉判别通过**：cpK 的 golden 在 cp{K+1} 的生效判据下必须至少挂一条
   （modify/remove 轮有判别力的证明；全过说明该变更轮没有区分度）
3. **迁移题必须提供真实 golden，不能靠占位桩先入库**：来自 `games/` 或其它手工游戏源码的迁移题，
   在作者提交阶段就应把 `golden/cpK_index.html` 作为题包的一部分完成。允许 `run_change_experiment`
   继续对缺 golden 的题做研究性实验，但这种题只能算“可实验”，不能算“已入库可入榜”的 benchmark。

**验收工具**：产物存在性 `task_admission.py`（R11）；replay + 交叉判别 `probe_longhorizon/golden_replay.py`

**自动化程度**：全自动。

---

## S7 变异门（change 题）

**定义**：变异门在 golden 实现上跑，M3 (fake_telemetry) 必须 100% kill——
golden 的每份 cpK 喂给 fake_telemetry 变异体后，生效判据的 det 断言必须全部能打死它
（打不死说明断言可被伪造遥测骗过）。

**验收工具**：`probe_longhorizon/mutation_gate.py`（golden 源：`benchmarks/<suite>/golden/cpK_index.html`）

**自动化程度**：全自动。

---

## Canonical admission verdict（2026-08-02 起，suite 级唯一判定）

各道门的结果不再各自为政：`suite_admission.py` 把 lint（task_admission 现跑）、
golden replay、flake、mutation gate、human review 五个 gate 归约成**每题唯一 verdict**，
写到 `probe_longhorizon/artifacts/admission/<suite>/`：

- `verdict.json` — 机器可读单源（gates / blocking_reasons / review_targets / suite_sha1）
- `SUMMARY.md` — 人可读摘要
- `mutation_gate.json` / `mutation_gate.md` — mutation_gate.py 的 per-suite 结构化产物
  （overall 只锚 M3=100%，非 M3 幸存是诊断项，进 review_targets 供人工逐条出结论）
- `human_review.json` — human_review.py 的人审决议（checklist 六项 + reviewer + 签字）

suite 状态五档：

| 状态 | 含义 |
|---|---|
| `admitted_longhorizon` | 五门全 pass 且 fresh —— **A-合格的系统化形态，唯一入榜判据** |
| `admission_pending` | 有 gate 缺失/待办（flake 没跑、人审没签、lint 有 W） |
| `admission_blocked` | 有 gate 明确 fail |
| `stale` | 有 gate 结果过期（suite.json 改了没重跑对应门） |
| `generic_eval_ready` | lint 无 E，可跑通用 eval / 研究性实验（不代表可入榜） |

新鲜度协议：每个 gate 产物携带 `suite_sha1`（sha1[:12] over suite.json 原文，与
golden_replay 同口径）；与当前 suite.json 不一致即 `stale`。人审签字时刷新 sha——
签的是"当前这版题"，之后改题即失效。

人审 gate（human_review.py）：`template` 生成六项固定 checklist（回归信号真实性 /
remove 双缺席证据 / 数值可从需求得知 / agent 断言必要性 / 真实玩法闭环 / disputed
抽查），`check` 逐项作答，`sign --decision pass|fail` 签字；pass 要求全部作答且无
"no" 项。`import-decisions` 可吸收 review.html 工作台导出的逐 finding 决议。

runner 预检（run_change_experiment.py）：golden replay 仍是硬门；mutation/flake
缺失或过期默认 WARNING 放行（研究性实验），`--strict-admission` 升级硬拦；
快照记入 report 的 `admission_preflight` 字段。

---

## 定档规则

### change 题（CHANGE_PROTOCOL v2）

> **功能主榜与人审/展示轴分离**：change 题的 leaderboard 主分只来自 S2/S6/S7 + 运行时 checkpoint
> 判分链（`new/reg/rem` → trajectory/final）。人评不与主分做简单加权平均，而承担两类职责：
> 1) **题目准入人评**：审查迁移题或新题是否真实可玩、是否有跨系统 modify/remove、agent-only criteria
> 是否必要且可操作；2) **运行结果审计人评**：只对 disputed rows、agent-only criteria、异常高/低分抽检。
> 美术/完成度/性能等维度单独作为展示轴或副榜指标，不混入功能主榜。

| 档位 | 条件 | 含义 |
|---|---|---|
| **A-合格** | S2✅(0E 0W，含 R12 C1-C11) + S6✅(golden replay 100% PASS + 交叉判别) + S7✅(golden 上 M3 100% kill) + flake=0 + 人审签字 —— 即 canonical verdict `admitted_longhorizon` | 可直接进主实验、可入榜 |
| **A-待golden验证** | S2✅(0E 0W) 但 S6/S7 未跑或未过 | task_admission 报告的干净档；进实验前补 golden replay + 变异门 |
| **B-需人审** | 无 E 但有 W | 进实验前需修 W + 人审 |
| **C-需修** | 存在任何 E 级违规 | 判定链会在这道题上冤枉模型或被骗，必须修 |

### legacy milestone 题

| 档位 | 条件 | 含义 |
|---|---|---|
| **A-合格** | S1✅ S2✅(0E 0W) S3✅ S4✅ S5✅ | 可直接进主实验 |
| **B-需人审** | S1✅ S2✅(0E) S3部分 S4代理≥0.3 | 进实验前需补 assertions + 人审 S4 |
| **C-需修** | 存在任何 E 级违规 | 判定链会在这道题上冤枉模型或被骗，必须修 |

---

## 验收命令汇总

```bash
# S1/R12 + S2 全自动（milestone 题与 change 题同一入口，自动分流）
.venv/bin/python probe_longhorizon/task_admission.py --suite <name>

# S3 结构部分（R8/R9/R10）
.venv/bin/python probe_longhorizon/task_admission.py --suite <name>

# S3/S7 变异门
.venv/bin/python probe_longhorizon/mutation_gate.py --suite <name>

# S6 golden replay + 交叉判别（change 题；--flake N 顺带落 flake 报告）
.venv/bin/python probe_longhorizon/golden_replay.py --suite <name> --flake 5

# S5 实跑
.venv/bin/python probe_longhorizon/run_experiment.py --suite <name> --retries 2

# 人审决议（template → check 逐项 → sign）
.venv/bin/python probe_longhorizon/human_review.py template --suite <name>
.venv/bin/python probe_longhorizon/human_review.py sign --suite <name> --reviewer <who> --decision pass

# Canonical verdict（五门归约，唯一入榜判据）
.venv/bin/python probe_longhorizon/suite_admission.py --suite <name>

# 全量扫描
.venv/bin/python probe_longhorizon/task_admission.py
```
