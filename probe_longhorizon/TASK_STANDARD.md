# 任务准入标准（TASK_STANDARD）

> 一道题（suite + milestones 标注）**合格 = 同时满足 S1-S5**。
> 验收工具映射在每条标准后注明。

---

## S1 结构完整

**定义**：suite 的 milestones 标注通过 `milestones.py::split_milestones` 的全部 4 道校验：
1. 编号小节存在且无重复
2. 并集覆盖全部 feature sections（state section 除外）
3. criteria 并集 == 原 criteria 全集
4. state_fields 并集 == 状态块全部字段，且无字段被两个里程碑同时 claim

**验收工具**：`probe_longhorizon/task_admission.py`（规则 S1，调用 split_milestones）

**自动化程度**：全自动，一条命令。

---

## S2 语义对齐

**定义**：suite 通过 `task_admission.py` 的规则组，无 ERROR：

| 规则 | 含义 | 严重度 |
|---|---|---|
| R1 | 每个里程碑的 state_fields 非空（纯展示里程碑除外） | W |
| R2 | criteria 的 hint/assertions 引用的字段在其里程碑累积可见集内 | E |
| R3 | criteria 引用的资产在其里程碑可见集内 | E(hint) / W(desc) |
| R4 | 数值阈值只出现在 assertions，description 不含比较数字（单源规则） | E(有assertions时) / W(无assertions时) |
| R5 | 每条 criterion 引用了所属里程碑至少一个新增字段 | W |
| R6 | check_type 归一化后在 judge 路由表内 | E |
| R7 | milestones.py 与 suite.json 标注一致（单源：suite.json） | E |
| R8 | assertions 结构合法（id/mode/field/op/sampling 枚举正确） | E |
| A1 | state 类判据有至少一个字段锚点 | W |

**验收工具**：`probe_longhorizon/task_admission.py`

**自动化程度**：全自动。

---

## S3 可评估

**定义**：
1. 每条 criterion 都有 `assertions` 数组（至少一条 assertion）
2. 每条 assertion 明确 `mode`（deterministic 或 agent）
3. deterministic assertions 通过变异门：M3 (fake_telemetry) 必须 100% kill
4. agent assertions 的 `setup[].goal` 必须是 judge 可用 browser_tool 完成的**具体操作**（写得出操作序列）

**不合格示例**：
- `"goal": "verify the game is fun"` — 不可操作
- `"goal": "check visual quality"` — 不可操作

**合格示例**：
- `"goal": "drive through all 8 checkpoints and verify lap counter increments"` — 可操作
- `"goal": "hold W for 3 seconds, verify speed_kmh > 50"` — 可操作（且应写成 deterministic）

**验收工具**：
- 结构校验：`task_admission.py`（R8 规则）
- 变异门：`probe_longhorizon/mutation_gate.py`
- agent goal 可操作性：人审（LLM 辅助 C-HINT 评分作参考）

**自动化程度**：半自动（schema + mutation_gate 自动；goal 质量人审）。

---

## S4 回归信号设计

**定义**：设计文档（或 suite.json 的 milestone 注释）中，每个 Mi（i≥2）写明：
1. "必须修改前面哪个里程碑的哪个系统"（如 M2 摆荡必须覆盖 M1 的速度积分）
2. 至少一条前置 criterion 预期受其影响（即预期可能回归的 criterion）

没有跨系统依赖的题**测不出回归** —— 不合格。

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

## 定档规则

| 档位 | 条件 | 含义 |
|---|---|---|
| **A-合格** | S1✅ S2✅(0E 0W) S3✅ S4✅ S5✅ | 可直接进主实验 |
| **B-需人审** | S1✅ S2✅(0E) S3部分 S4代理≥0.3 | 进实验前需补 assertions + 人审 S4 |
| **C-需修** | 存在任何 E 级违规 | 判定链会在这道题上冤枉模型或被骗，必须修 |

---

## 验收命令汇总

```bash
# S1 + S2 全自动
.venv/bin/python probe_longhorizon/task_admission.py --suite <name>

# S3 结构部分
.venv/bin/python probe_longhorizon/task_admission.py --suite <name>  # R8 规则

# S3 变异门
.venv/bin/python probe_longhorizon/mutation_gate.py --suite <name>

# S5 实跑
.venv/bin/python probe_longhorizon/run_experiment.py --suite <name> --retries 2

# 全量扫描
.venv/bin/python probe_longhorizon/task_admission.py
```
