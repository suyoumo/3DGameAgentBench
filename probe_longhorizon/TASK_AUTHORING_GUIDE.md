# 长程 3D 游戏造题指南（change 协议版 v2）

> 本文是"怎么设计一道好题"的方法论，不是校验条文。机器校验的权威定义在
> `probe_longhorizon/CHANGE_PROTOCOL.md`（协议）与 `probe_longhorizon/TASK_STANDARD.md`（准入标准）；
> 类目、配比与难度结构在 `probe_longhorizon/TASK_TAXONOMY.md`。
>
> **v2（2026-08-01）**：旧 milestone 切片体系（M1–Mn）已退役为 legacy，新题一律走 change 协议。
> 旧版指南（milestone 时代）作废。

---

## 一、什么题算"长程变更题"

一道题 = 一串用户消息（4–8 轮），模型在**同一份 index.html** 上持续改：

- 第 1 轮 build：从零造一个可玩的核心循环
- 中间轮 add / modify / remove：加需求、**改已交付的行为**、**撤回已经要过的功能**
- 每轮结束评估一次：当前生效判据全集（新增 + 回归）+ 撤回判据的缺席检查

计分三分量（change_scoring）：

- **new**（0.4）：本轮新需求做对没有
- **reg**（0.4）：旧功能被搞坏没有
- **rem**（0.2）：撤回的功能撤干净没有（字段缺席 + 行为缺席）

**rem 是本 bench 的独有维度**——"之前要的不要了"是真实开发里最常见的变更，绝大多数
benchmark 不测。一道没有 remove 轮的题等于自废一个测量轴（协议底线是"至少一个 modify 或
remove"，方法论上推荐每题至少一个 remove）。

与旧 milestone 体系的区别：旧体系把一份冻结需求机械切片，测"按计划做加法"；change 体系测
"跟着真实用户改需求"。防泄漏天然成立——第 k 轮消息只说第 k 轮的事，不需要正则切片那套
间接机制。

---

## 二、底线规则（违反即不合格，括号内是机器校验）

1. **4–8 轮**（上限测量 boss 题 9–12 轮，约占题库 10%：必须 L3/L4 剖面 + ≥4 系统交织，
   每 3–4 轮一个小节主题，撤回/修改轮全程间隔分布，不许堆在末尾），首轮必须 build；
   至少一个 modify 或 remove 轮（C1/C9）。4 轮是下限不是目标；
   L1 增量剖面的题应有 5–8 轮。
2. **判据单源**：每条判据恰好被引入一次；retire 后不可复活；replace 保持 id 不变、整条替换
   （C2/C3/C4）。
3. **防泄漏**：第 k 轮 message 不得提及未来轮才引入的字段/功能（C10）；判据引用的字段当轮
   必须可见（C5）；撤回字段不得被仍生效的判据引用（C6）。
4. **state_schema 是字段单源**：键集 == 各轮 introduced 并集，已撤回字段也必须留在 schema
   里（C11）。
5. **确定性优先**：行为驱动 det 判据占比 ≥50% 是协议底线（R10），本指南要求 **≥70%**；
   禁止纯存在性 det 断言（`exists`/`is_number` 且无 setup——模型挂个假字段就刷分，R9 在
   change 题是 E 级）。
6. **remove 轮必须有双份缺席证据**：撤回 state 字段（自动 absent 断言）+ 行为级
   `absence_assertions`（C7）。"字段删了"和"功能没了"是两件事，都要测。
7. **golden 先于实验**：每个 checkpoint 一份真实 oracle（cp1..cpN）。golden replay 全 PASS +
   交叉判别通过 + 变异门 M3 100% kill 之前，不许跑真实模型实验（R11，2026-08-01 改序；
   教训：14 道题用占位 golden 先烧机时跑实验，报告出了但全部不能入榜）。
8. **taxonomy 元数据块随题入库**（R15）：suite.json 顶层 `taxonomy` 键——
   category / change_profile / input_mode / difficulty_target / role / counted_in_116，
   全库配比由 taxonomy_lint 核对。

---

## 三、够不够长程：四问

1. **第 k+1 轮会逼模型改第 k 轮的代码吗？** add 轮如果只是挂一个独立模块（音效、设置页），
   回归信号为零——重新设计耦合。
2. **c3 有 bug，c1 的判据会 FAIL 吗？** 不会 → 系统间没有真耦合，测不到回归。
3. **模型能一轮把四轮全做完吗？** 能 → 题太简单或泄露了。
4. **remove 轮撤干净了吗？**（v2 新增）撤回的功能，它的字段、行为、副作用在 golden 里真的
   不存在吗？留了死代码/假字段，缺席检查抓得到吗？

---

## 四、变更轮设计

- 每题标一个变更剖面（taxonomy §3）：L1 增量主导 / L2 参数调优 / L3 机制变更 / L4 需求反复。
  难题优先 L3/L4；易题用 L1/L2 短链。
- 故事线素材库 = TASK_TAXONOMY 各类目的"钩子"行（换武器手感、撤漂移、规则反转、
  换输入方式……）。
- 已验证判别力最强的变更：**换输入方式**（target_range c3 交叉判别挂 12 条）和撤核心功能。
  把最狠的钩子放 c3/c4。
- **难度预算**：单题难度 ≈ 轮数 × 单轮触及系统数 × 变更狠度。超预算就砍需求——
  "谁都做不完"（trajectory <0.1）和"谁都满分"一样失败。
- **判据数不是难度**：判据数只影响测量分辨率。不要用"判据多"假装"题难"。
- **判据级联防范**：一条判据只测一个系统，避免一个底层 bug 连锁挂一片。

---

## 五、断言写作规范（全部来自实跑教训，原始记录见 CHANGE_PROTOCOL §9）

1. **输入监听契约钉死**：需求文本显式写"键盘/鼠标监听挂在 window"。det 的合成事件落在
   window；模型把监听器挂 canvas 上（不可聚焦）会被冤判。
2. **`op ==` 的数值必须出现在需求文本**（turn message / 前言 / state_schema），否则测的是
   oracle 的实现选择而不是需求（R13 机械检查）。"X 不动"类断言用 `delta_le`，不锚具体坐标。
3. **断言要的每个数值，模型必须能从需求得知**：出场时间表、初始速度、判定窗——钉死在需求
   文本里，写明"不允许任何随机"。模型靠猜猜对了，是题目缺陷不是模型能力。
4. **时序窗按需求值的 2–3 倍余量写**。需求说"按 Enter 发球"没说立即，模型加 2s 倒计时是
   合法实现，wait 1500ms 就是冤判。
5. **瞬态峰值用 max_during，latch 属性才能 final 读**。combo 升到 2 后清零、粒子 1.5s 消散——
   在 8s 长窗终点读只能读到 0/False。
6. **方向无关断言**：移动类一律写 `delta_gt` 位移量（three.js 惯例 W 沿 -z 前进，写死
   `z increases` 是冤判源，R14）；除非方向本身就是语义（守卫巡逻去程/回程）——那就把方向
   约定写进需求文本。多键动作用 `hold_keys`（`hold_key` 表达不了"按住 W 同时按 A"）。
7. **能 det 的不 agent**：agent 断言 ≤2 条/题，goal 必须是 judge 用 browser_tool 能执行的
   具体操作。策略级判据尽量拆成 det 子步（"跑完一圈"拆成"过检查点 1–4"四条 det）。

---

## 六、Golden 写作规范

`golden/cpK_index.html` = 前 K 轮需求累积生效后的**正确实现**，每轮一份：

- **撤回字段在对应 cp 里必须不存在**。`__arena_state` 每帧重赋值为 plain object literal——
  不允许拿旧对象继续 mutate，否则 remove 轮的缺席检查无法证明字段真被删掉。
- **诚实遥测**：不许对 `__arena_state` 或其任何字段用 defineProperty / Proxy / getter/setter——
  完整性探针检出即 FAIL；变异门 M3 专杀假遥测，golden 必须能被自己的判据"打死变异体"。
- **需求钉死的数值精确兑现**：出场时间表、键位映射、初始参数。golden 是唯一标准答案，
  它错一分，所有模型被冤一分。
- **交叉判别自检**：cpK 的 golden 在 cp{K+1} 判据下必须挂至少一条。诚实的累积实现通常自动
  满足；若全过，说明这个变更轮没有区分度——回去改题，不是改断言。
- **浏览器串行纪律**：golden replay / mutation_gate 同一时刻只跑一个（GPU 争抢会污染 FPS
  类测量）。
- 模板：`benchmarks/lane_dodger_3d/golden/cp1..cp4_index.html`。

---

## 七、解剖模板：lane_dodger_3d

当前唯一全链 A-合格的 3D change 题，新题照它抄结构：

- 四轮：c1 build（三车道躲闪核心循环：6 判据、9 字段）→ c2 add（跳跃 + 金币收集）→
  c3 remove+modify（**撤掉金币系统**，同轮 replace 跳跃与变道两条判据）→
  c4 modify+add（调初始速度 + 加暂停系统）
- 9 条判据、16 条 det 断言、**0 条 agent**——100% 确定性
- state_schema 11 字段；c3 撤回 `coins`，cp3/cp4 的 golden 里该字段不存在
- taxonomy：G6 / L4 / K / hard

看它学什么：remove 轮怎么写（撤字段 + 同轮 replace 判据）、100% 确定性怎么做到（生成时刻表
钉死、"不允许任何随机"写进需求）、golden 怎么逐轮累积演化。

---

## 八、入库流水线（顺序即铁律）

1. 按 TASK_TAXONOMY 覆盖矩阵选题（类目 × 剖面 × 操作模式 × 难度，填空格，不按灵感选题）
2. 写 suite.json（taxonomy 块 + state_schema + changes + criteria）
3. **写 golden cp1..N——必须先写，不得用占位桩先跑实验**
4. `task_admission.py --suite <id>` → 0E 0W
5. `golden_replay.py --suite <id>` → 全 PASS（含交叉判别）
6. `mutation_gate.py --suite <id>` → golden 上 M3 100% kill
7. `flake_check.py --suite <id>` → flake rate = 0（同一冻结 golden 重跑 N 轮全部 det 断言）
8. ≥1 次真实 harness 试跑 + disputed 行抽查（分清"模型真失败"与"判据缺陷"；判据缺陷修题，
   不刷分）
9. 入库；taxonomy_lint 更新全库配比；tier 待 ≥2 个参考 harness（1 前沿 + 1 开源）实测锚定

**第 4–7 步全部免模型零成本**，没有任何理由排在烧机时的实验后面。

---

## 九、反模式

- ❌ add-only 功能堆叠（没有 modify/remove 轮——协议直接判不合格）
- ❌ remove 轮只撤字段不撤行为（或反过来）——缺席证据要双份
- ❌ 判据全靠 LLM 看截图——残余方差 25–75%，测不出任何东西
- ❌ 精确值断言锚定 oracle 的实现选择（"球静止在 y=520"）
- ❌ 时序窗卡死合法实现（需求没钉死的时序，窗口必须宽）
- ❌ 方向符号写死（`z increases`）
- ❌ 占位 golden 先跑实验（机时烧了、报告出了、不能入榜）
- ❌ 用判据数假装难度
- ❌ 2D 新题——3D 优先；2D 只有 ez_breakout_change 一个协议教学样例（不计入 116 口径）

---

## 十、造完一题的自检清单

- [ ] 4–8 轮（boss 题 9–12 轮，撤回/修改轮全程间隔分布），≥1 个 modify 或 remove（底线）；≥1 个 remove（推荐）
- [ ] 每轮 message 自足、用户口吻、不提未来功能
- [ ] 行为驱动 det 判据 ≥70%，无纯存在性断言
- [ ] 每条 `op ==` 的数值都能在需求文本中找到
- [ ] 时序窗 ≥ 需求值 2–3 倍；瞬态用 max_during；移动用 delta_gt
- [ ] remove 轮：撤回字段 + 行为级 absence_assertions，双份缺席证据
- [ ] golden cp1..N 真实可玩、撤回字段不存在、每帧重赋 plain object
- [ ] task_admission 0E0W → golden_replay PASS（交叉判别过）→ mutation_gate M3 100% →
      flake_check 0
- [ ] taxonomy 块五项 + counted_in_116 填好，taxonomy_lint 0E
- [ ] 实跑 ≥1 次，disputed 行逐条有结论

---

*指南结束。创新在题材与钩子，底线在协议与判据。*
