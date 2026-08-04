# 造题指南（人话版）

> 这份指南回答一个问题：**我要给这个系统造一道题，从头到尾该干什么？**
> 看完你能知道：去哪造、题长什么样、评分点怎么设、怎么让系统评、评完怎么判断评分点好不好、
> 什么样的题算造完了。
>
> 想了解更深的再去看这三份（不用先读）：
> `TASK_AUTHORING_GUIDE.md`（设计方法论）、`CHANGE_PROTOCOL.md`（格式契约）、
> `TASK_STANDARD.md`（准入条文）。本文与它们冲突时以它们为准。

---

## 0. 一句话总览

**一道题 = 一串用户需求（4–8 轮）+ 一组评分点 + 每轮一份标准答案。**

整个造题旅程五步，人和 AI 各干各的：

```
① 一条命令生成骨架   →  ② 【你】设计游戏 + 设计评分点   →  ③ 【AI】写标准答案 golden
→  ④ 【AI/工具】准入链自动验证修复  →  ⑤ 【你】实跑审计 + 人审签字，发布
```

| 谁 | 干什么 | 为什么 |
|---|---|---|
| **你** | ② 设计游戏玩法、变更轮次、评分点（写 suite.json） | 创造力所在；评分点是测量仪器，只有人能判断"测的是不是真玩法" |
| **AI + 工具** | ③④ golden 和准入链修复（你给一段 prompt 即可，见 §4.6） | 机械活有验证门兜底：写烂了门会打回来，安全 |
| **你** | ⑤ 实跑后审 disputed、人审签字 | 这是质量的最后闸门，无法自动化 |

先认识五个词，后面不重复解释：

- **评分点 / 断言**：评分点 = 一个可评的功能点（如"WASD 移动"）；断言 = 它下面的具体
  自动检查，判分最小单元。
- **golden（标准答案）**：你亲手写的每轮正确实现，是评分点的"校准器"。
- **门 / 准入链**：一道题发布前要过的五道自动/人工检查（lint、golden replay、
  变异门、flake、人审），`admit_chain.py` 一条命令跑前四道。
- **det（deterministic）**：代码自动执行的断言，相对的是 LLM 看屏幕判断的 agent 断言。
- **冤判**：评分点本身有毛病，把做对了的 AI 判成错——造题要消灭的头号事故。

---

## 1. 你要造的东西是什么

系统在测"AI 跟着真实用户改需求"的能力。所以一道题不是一份需求文档，而是：

- **多轮用户消息**（`changes`）：第 1 轮"给我做个游戏"，后面几轮"加个功能 /
  改个参数 / 这个功能不要了"。AI 在同一份代码上持续改，每轮改完系统评一次分。
- **评分点**（`criteria` + `assertions`）：每轮改完，系统自动检查"新需求做对没有、
  旧功能搞坏没有、让删的功能删干净没有"。评分点怎么写是本文重点（§4）。
- **标准答案**（`golden/`）：每一轮对应的正确实现，你亲手写。它是评分点的"校准器"——
  标准答案都过不了的评分点，一定会冤枉 AI，必须修。

造题最大的认知转变：**你不是在写需求，是在写一台"自动阅卷机"**。需求写得再漂亮，
评分点判不准，这道题就是坏的。

---

## 2. 第一步：去哪造题（30 秒）

在仓库根目录跑：

```bash
.venv/bin/python probe_longhorizon/new_suite.py --suite my_task --name "My Task"
```

它会在 `benchmarks/my_task/` 生成一套**能直接跑通验证的骨架**：

```
benchmarks/my_task/
├── suite.json                 # 题的全部定义：需求轮次、评分点、状态契约
├── golden/
│   ├── cp1_index.html         # 第 1 轮需求的标准答案（可直接在浏览器玩）
│   ├── cp2_index.html         # 第 1+2 轮累积的标准答案
│   ├── cp3_index.html
│   └── cp4_index.html
└── README.md                  # 下一步提示
```

骨架本身是一道完整的教学题（3D 方块：WASD 移动 → 加金币 → 撤金币+提速 → 加暂停），
生成即通过 lint 和 golden replay——**先跑一遍准入链看"全绿"长什么样，
再把内容换成你自己的设计**：

```bash
.venv/bin/python probe_longhorizon/admit_chain.py --suite my_task   # 门 1–4 一键跑完，挂了给诊断
```

规矩只有一条：**目录已存在脚手架会拒绝覆盖。已有的题（尤其已 admitted 的）一律不动，
造新题 = 建新目录。**

想看更复杂的真实例子：`benchmarks/lane_dodger_3d/`（唯一全链合格的 3D 题，
9 个评分点全确定性，照它学写法）。

---

## 3. 题的结构：每块是干什么的

打开骨架的 `suite.json`，对着看：

### 3.0 先设计，再填表：四个问题帮你出题

打开编辑器之前，先用四个问题把设计想透（想不透的题，后面每道门都会回来找你）：

1. **第 k+1 轮会逼 AI 改第 k 轮的代码吗？** 不会 → 轮次之间没有耦合，测不出回归。
   好钩子：换输入方式（键盘→鼠标）、改核心参数、撤核心功能、规则反转。
2. **第 3 轮出个 bug，第 1 轮的评分点会挂吗？** 不会 → 系统间没有真依赖，白造了。
3. **AI 能一轮就把四轮全做完吗？** 能 → 题太简单或者泄题了（后面轮的消息提前露了）。
4. **remove 轮撤干净了吗？** 撤回的功能，字段、行为、副作用在标准答案里真的都不存在吗？

题材从哪来：`probe_longhorizon/TASK_TAXONOMY.md` 的覆盖矩阵——按"类目 × 变更剖面 ×
操作模式 × 难度"填缺口（哪个格子空填哪个），不按灵感选。各类目下都列了"天然变更钩子"
（换武器手感、撤漂移、换输入方式……），把最狠的钩子放中间轮（c3/c4）。

难度预算：单题难度 ≈ 轮数 × 单轮触及系统数 × 变更狠度。"谁都做不完"和"谁都满分"
一样失败——超预算就砍需求，不要加评分点凑数（评分点数量 ≠ 难度）。

### 3.1 `changes`——需求轮次（题的灵魂）

```jsonc
{"id": "c3_remove_coin", "type": "remove",
 "message": "金币系统没意思，整个去掉……另外速度从 5 改成 8 米/秒。",
 "criteria_retired": ["coin_collect"],        // 这轮作废的评分点
 "state_fields_retired": ["score", "coins_left"],  // 这轮删掉的遥测字段
 "criteria_replaced": { "wasd_movement": { /* 同 id 整条换成新评分点 */ } },
 "absence_assertions": [ /* 删功能的证据，见 §4.4 */ ]}
```

硬要求：

- **4–8 轮**，第 1 轮必须是 `build`；至少一轮 `modify` 或 `remove`（推荐至少一个
  `remove`——"之前要的不要了"是这个 benchmark 独有的测量轴）。
- 每轮 `message` 用用户口吻、**自足**（只看这轮也知道要干嘛）、**不许提未来轮的功能**
  （提了就是泄题，lint C10 直接报 E）。
- 每个评分点恰好被引入一次；作废后不能复活；替换保持 id 不变整条换。
- 轮次要"咬"前面的代码：后一轮逼 AI 改前一轮写的东西，才测得出回归。
  add 轮如果只是挂个互不相干的模块（音效、设置页），这题就白造了。

### 3.2 `state_schema`——遥测契约（评分的通道）

AI 做游戏时每帧往 `window.__arena_state` 写状态（分数、速度、位置……），
系统的自动检查就读这个对象。`state_schema` 是字段清单的单源：

```jsonc
"state_schema": {
  "distance_total": "total metres the player cube has moved, starts at 0",
  "score": "points from collected coins",   // c2 引入、c3 撤回——撤回了也要留在 schema 里
}
```

要求：schema 的键 == 各轮 `state_fields_introduced` 的并集；评分点引用的字段，
在它生效的每一轮都必须已引入（lint C5/C6/C11 自动查）。

### 3.3 `criteria`——评分点（下一节专门讲）

### 3.4 `golden/`——标准答案（先于一切实验）

每轮一份 `cpK_index.html`：前 K 轮需求累积生效后的正确实现。硬要求：

- **撤回的功能在对应 golden 里必须真不存在**（字段、行为、死代码都没有）；
- `__arena_state` 每帧重赋为新的普通对象（不许 mutate 旧对象、不许 getter/Proxy——
  系统有完整性探针，抓到直接判 FAIL）；
- 需求里钉死的数值（速度、键位、时间表）精确兑现。golden 错一分，所有 AI 被冤枉一分。

**顺序是铁律：先写 golden，再做任何真实模型实验。** 历史上 14 道题用占位 golden
先烧机时跑实验，报告出了全部不能入榜。

### 3.5 `taxonomy`——题库户口本

顶层照抄骨架改枚举值即可：`category`（G1–G16 类目）、`change_profile`（L1–L4 变更剖面）、
`input_mode`（PK/MK/K/M 操作模式）、`difficulty_target`（easy/medium/hard/expert）、
`role: "task"`、`counted_in_116`（**草稿期 false，过审后改 true**）。
选题按 `TASK_TAXONOMY.md` 的覆盖矩阵填缺口，不按灵感选。

---

## 4. 评分点怎么设（核心章节）

### 4.0 先搞清楚：系统评得准什么、评不了什么

**评得准的（放心写成 det 评分点）**——共同点是"操作一下，遥测字段发生可预期的变化"：

- **输入响应**：按键/点击之后移动、加速、攻击、暂停、切换武器……（setup 模拟操作 +
  字段断言，本系统的主场）
- **计数与数值系统**：分数、金币、血量、弹药、连击、XP、等级的涨落与阈值
- **状态机**：游戏阶段（menu/playing/paused/game_over）、AI 状态（patrol/chase/attack）
  的切换
- **时序行为**：钉死时间表的生成/事件（前提：需求写明"不允许任何随机"）
- **物理量**：速度、位移量、碰撞次数（用方向无关写法，见 4.3-4）
- **存在与缺席**：功能加上了（字段+行为都在）、撤干净了（字段 absent + 行为 absence）——
  这是 change 题的独有测量轴
- **遥测与画面的一致性**：系统会把 state 里的位置和场景 mesh 交叉核对，
  AI 挂假字段刷分会被抓（telemetry 探针 + 变异门）

**评不了 / 评不准的（不要写成评分点）**：

- 好不好看、风格、美学——LLM 看截图判断的残余方差 25–75%，等于没测
- 好不好玩、手感、难度曲线这类主观质量
- 需要一长串操作才能到达的状态（judge agent 上限约 15 步，"先发育半小时再打 Boss"
  判不了）
- pointer lock 第一人称视角（有头浏览器通道限制，题库现状 PK=0 就是因为它；
  想做第一人称就用 drag-look 绕开）
- 音频、联机/多人
- 没有遥测锚点的纯画面行为（粒子多不多、动画流不流畅）
- 精确性能指标（fps 只作"太低就判不出"的地板保护，不是评分维度）

这些维度不是不重要，是**不进功能主分**——真想评，放人审副榜/展示轴
（见 `TASK_STANDARD.md` 定档规则），别混进自动评分点里污染测量。

### 4.1 两层结构

- **criterion（评分点）**：一个可评的功能点，如"WASD 移动"、"暂停系统"。
- **assertion（断言）**：评分点下面的具体检查，是判分最小单元。两种模式：
  - `deterministic`（det）：代码自动执行——模拟按键/鼠标，读 `__arena_state` 的字段判定。
    **首选**，尽量全用它。
  - `agent`：LLM judge 拿浏览器按你写的 `goal` 操作观察。每题 ≤2 条，goal 必须是
    能写成操作序列的具体动作（"按住 W 确认场景里没有金币"），
    不许写"verify the game is fun"这种没法执行的。

### 4.2 一条 det 断言 = 先演戏，再读数

```json
{"id": "w_moves_player", "mode": "deterministic",
 "setup": [{"type": "hold_key", "key": "KeyW", "ms": 2000}],   // 先按住 W 两秒
 "field": "distance_total",                                     // 再读这个字段
 "op": "delta_gt", "value": 5,                                  // 位移要超过 5 米
 "sampling": "delta"}                                           // 按"后减前"采样
```

**setup 能用的动作**：`hold_key`（按住）/ `hold_keys`（同时多键，驾驶类 W+A）/
`press_key`（点按）/ `click`（点坐标）/ `wait`（干等）/ `agent_action`（仅 agent 模式）。
键名用 KeyboardEvent.code（`KeyW`、`Space`、`ShiftLeft`……）。

**op 常用值**：`> >= < <= == !=`、`increases/decreases`（变多/变少）、
`delta_gt/delta_le`（动了多少/基本没动，方向无关）、`exists/is_number/is_true/is_false`
（存在性——**不许单独用，见下**）、`absent`（字段已删除，撤回检查用）。

**sampling**：`final`（演完读一次）/ `max_during`（过程中取峰值）/
`delta`（后减前）/ `sustained`（过程中持续满足）。

一个坑：`sampling: "delta"` 读出来是 (之前, 之后) 两个数，**必须配 delta 系算子**
（`delta_gt/delta_le/increases/decreases`）；配 `>` 这种普通比较会得到
UNVERIFIED(evaluation_inconclusive)——不算过也不算挂，等于白写。

### 4.3 设计偏好：什么样的评分点是好的

这六条全是用真实模型实跑换来的教训（原始记录 `CHANGE_PROTOCOL.md` §9），
按优先级排：

1. **能自动判的不让 LLM 看截图。** LLM 目检残余方差 25–75%，测不出任何东西。
   行为驱动的 det 评分点占比要 ≥70%（协议底线 50%）。"行为驱动" =
   断言有 setup 动作、或用 delta/max_during/sustained 采样——即"做了操作再判"，
   而不是"读个字段在不在"。
2. **禁止纯存在性断言**（change 题里是 E 级错误）。
   `{"op": "is_number", "setup": []}` 只证明字段存在——AI 不改任何行为、
   挂个假字段就刷分。存在性检查必须搭配动作。
3. **断言要的每个数，需求文本里必须有。** "球速 5 米/秒"、"按 P 暂停"、"前方 7 米"
   ——全钉死在用户消息里，写明"不允许任何随机"。AI 靠猜猜对了，是题出错了，
   不是 AI 厉害。`op ==` 的精确值尤其如此（lint R13 机械查）。
4. **方向无关。** 移动类一律写"位移量"（`delta_gt`），不写 `player_z increases`
   ——three.js 惯例 W 沿 -z 走，AI 按惯例实现会被你写死的方向符号冤枉（R14）。
   除非方向本身是需求（守卫巡逻去程回程），那就把方向约定写进需求文本。
5. **时序窗口放宽到需求值的 2–3 倍；瞬态峰值用 `max_during`。** 需求说"按 Enter 发球"
   没说立即，AI 加个 2 秒倒计时完全合法，`wait 1500` 就是冤判。连击数升上去又清零、
   粒子 1.5 秒消散这类瞬态，在长窗口终点读只能读到 0——峰值属性用 `max_during`，
   锁存属性（一旦真保持真）才能 `final` 读。
6. **输入监听契约写进前言。** det 的模拟键鼠事件落在 window 上；前言里显式写
   "键盘/鼠标监听必须挂在 window"，AI 挂 canvas 上才算它真错（骨架的
   `system_constraints` 已带这条，别删）。

另两条结构偏好：

- **一个评分点只测一个系统**——防止一个底层 bug 连锁挂一片，分数才可读。
- **评分点数量 ≠ 难度。** 难度来自轮数 × 系统耦合 × 变更狠度；评分点只决定测量分辨率。

### 4.4 remove 轮的评分点：双份缺席证据

"撤回"要测两件事，缺一不可（C7）：

1. **字段删了**：`state_fields_retired` 列出来，系统自动生成 `absent` 断言；
2. **功能没了**：手写 `absence_assertions`（行为级，可用 agent 模式），
   比如"按住 W 确认场景里没有金币、没有分数在涨"。

字段删了但死代码还在跑、或行为没了但假字段还挂着，都是常见翻车——所以要双份。

### 4.5 分数怎么算（了解即可）

每轮 checkpoint：`score = 0.4×new + 0.4×reg + 0.2×rem`
（新需求通过率 / 旧功能回归通过率 / 撤回缺席通过率）。
整题报 **trajectory**（各轮均值）+ **final**（最后一轮）两个分——
"一路稳过"和"最后蒙对"是分开的。

### 4.6 评分点写完后：一段 prompt 把机械活交给 AI

到这里，你的创造性工作就完成了。剩下的——写 golden、跑准入链、按诊断修——
是机械活，而且有验证门兜底（写烂了门会打回来，所以交给 AI 是安全的）。

交接有两种方式，任选：

- **Agent 支持 skills**（推荐）：本仓库带 `.agents/skills/arena-task-admission/`，
  agent 在这仓库工作时加载它就知道该读什么、跑哪些脚本、怎么修——你只需说
  "把 `benchmarks/<题目id>/` 推到准入链全绿"，再补一段设计意图。
- **一次性 prompt**：复制下面这段，把 `<…>` 改掉，交给任意 coding agent
  （Kimi CLI / qwen / codex，在仓库根目录跑）：

```text
请把 benchmarks/<题目id>/ 推到准入链全绿：
1. 先读 probe_longhorizon/AUTO_ADMIT_PROMPT.md（完整流程与纪律，严格遵守）
2. 读 benchmarks/<题目id>/suite.json（我设计的题：需求轮次 + 评分点。
   结构合规问题——缺 taxonomy、判据接线、schema 键不齐等——直接修并在汇报列清单；
   判据语义默认是对的，只有确认判据本身有缺陷才允许改，且要逐条汇报理由）
3. 参考 benchmarks/lane_dodger_3d/golden/cp1_index.html 的写法
4. 写 benchmarks/<题目id>/golden/cp1..cpN_index.html（N = 轮数），然后跑
   .venv/bin/python probe_longhorizon/admit_chain.py --suite <题目id>
   按诊断修到"门 1–4 全绿"；发现题目设计性缺陷（变更轮无区分度、需求自相矛盾）
   就停下来告诉我，不要硬凑。

设计意图：<一两句话：这是什么游戏、每轮变更想测什么、每个评分点想抓什么行为>
```

Agent 跑完后你要检查的：

- `admit_chain.py` 确实输出"门 1–4 全绿"（别只信 agent 的汇报）；
- 它改没改你的 suite.json——改了的话逐条看它给的理由是否成立；
- 抽查一份 golden 能不能玩（`http://localhost:8400/assets/<题目id>/golden/cp1_index.html`）、
  撤回字段在对应 cp 里是不是真的不存在。

**为什么 golden 可以自动、评分点不行**：golden 写烂了门 2/3/4 会打回来（过了同一些门，
自动和手写等价）；评分点写烂了没有任何门能发现它"测错了东西"——legacy 102 道旧题就是
LLM 自动标注评分点的坟场，已整体退役。所以分工是铁律：**仪器人把关，答案可代工**。

---

## 5. 怎么接入系统、怎么发起评估

### 5.1 接入是零成本的

`benchmarks/<你的题>/suite.json` 一放，系统立刻看见：web 下拉框、`/api/suites`、
所有 CLI 工具（`--suite <id>`）都认。不用注册、不用改任何代码。

### 5.2 启动 web

```bash
.venv/bin/python -m app.main     # 然后开 http://localhost:8400
```

### 5.3 两种评估路径，别搞混

**路径 A：Benchmarks 标签页（单轮冒烟，造题期常用）**

选你的题 → 勾 prompt → 选模型 → Criteria Review 选 **Auto-approve**（评分点直接取
suite.json，不走 LLM 生成）→ **Run Benchmark**。结果页实时看生成→判分，
每条评分点有 PASS/FAIL、judge 推理、截图，产物可直接点开玩。

注意：这条路径把你的题当"一份完整 prompt"单轮跑，**验证"题能跑、评分点能出信号"，
不测多轮变更**。造题期的快速自检用它。

**路径 B：长程实验（多轮变更，题真正被测的方式）**

多轮实验由 CLI 发起（web 只展示）：

```bash
.venv/bin/python probe_longhorizon/run_change_experiment.py --suite my_task \
    --harness qoderclicn+default --judge-harness qwencli+qwen3.7-plus --retries 2
```

预检要求 golden replay 新鲜 PASS（不许带着坏评分点烧机时）。跑完刷新 web 的
**长程 Long-Horizon** 标签：每轮一张卡，逐评分点结果按 new/regression/absence 分组，
有截图证据，**每一轮的产物都能点开玩**。

### 5.4 想亲手玩玩自己的标准答案？

golden 就是普通网页。服务启动后直接访问
`http://localhost:8400/assets/my_task/golden/cp1_index.html` 即可。

---

## 6. 评完了，怎么判断评分点好不好

这是造题最容易被跳过的一步。**每种信号对应一种处置**：

| 信号 | 在哪看 | 含义 | 处置 |
|---|---|---|---|
| golden replay 某条 FAIL | `golden_replay.py` 输出 | 标准答案都过不了 → **这条断言一定冤枉人** | 修断言或修 golden，不许放过 |
| 交叉判别"全过" | 同上 | 旧 golden 在新一轮评分点下全过 → 这个变更轮**没有区分度** | 回去改题（变更不够狠），不是改断言 |
| mutation gate 有幸存 | `mutation_gate.py` | 假遥测骗过了断言 → 断言**可刷分** | 加行为驱动断言，别只读字段 |
| flake 翻转 | `flake_check.py` | 同一实现多次判结果不一样 → 时序窗/采样方式有问题 | 放宽窗口、瞬态改 max_during |
| **disputed = true** | 长程实验详情页 / report.json | det 和 LLM 两个通道结论打架 | **逐条人工看**（见下） |
| UNVERIFIED: probe_missing | 同上 | AI 没暴露这个字段 | 需求里要求了 → 算 AI 缺功能（诚实信号）；需求没要求 → 你的断言越界，修题 |
| UNVERIFIED: software_renderer / fps_too_low | 同上 | 评测环境降级，判不出来 | 不算数，重跑或忽略，别据此改题 |
| FAIL: state_integrity | 同上 | AI 给遥测口装了 getter/Proxy → 疑似伪造遥测 | 算 AI 作弊，判 FAIL 是对的 |

**disputed 是最重要的审计面**：实跑后把 disputed=true 的行逐条点开，看 judge 推理
和截图，分清"AI 真失败"还是"评分点有缺陷"。缺陷就修题（修完 §7 的门要重跑），
**不许为了分数好看去调结论**。

还有一个反向检查：**如果某条评分点在所有实跑里永远 PASS 或永远 FAIL，它没有信息量**
——要么太水要么不可能，回去改。

---

## 7. 达到发布质量：一条命令 + 人审签字

准入链不用手敲五条命令，一条就够（挂了自动停在坏的那道门、打印诊断和修法）：

```bash
.venv/bin/python probe_longhorizon/admit_chain.py --suite my_task
```

它按顺序跑：门 1 lint（E=0 W=0）→ 门 2 golden replay + 交叉判别 + flake →
门 3 变异门（M3 100% kill）→ 归约 verdict。全绿后只剩**门 5 人审签字**——
这道门无法自动化，也正是它的意义：

```bash
.venv/bin/python probe_longhorizon/human_review.py template --suite my_task
.venv/bin/python probe_longhorizon/human_review.py sign --suite my_task --reviewer <你的名字> --decision pass
.venv/bin/python probe_longhorizon/suite_admission.py --suite my_task   # 出 admitted_longhorizon 才算造完
```

注意事项：

- 门 1–4 全部免模型零成本，没有理由排在烧机时的实验后面；
- 门 2–3 涉及浏览器，同一时刻只跑一条链（`admit_chain.py` 内部已串行）；
- **改了 suite.json，所有门的结果自动过期**（按 suite 内容哈希对账），重跑 `admit_chain.py` 即可；
- 过审后把 `taxonomy.counted_in_116` 改成 `true`。

### 7.1 golden 和跑链还没做？一段 prompt 交给 AI

见 **§4.6**——复制那段 prompt（含 AI 要读的文件清单）给任意 coding agent，
它会写 golden、跑 `admit_chain.py`、按诊断修到全绿。你按 §4.6 末尾的三条检查验收，
再回到本节做人审签字。

发布前最后过一遍：

- [ ] 评分点全部落在"系统评得准"的清单里（§4.0），没有美学/手感/长操作链这类混进来
- [ ] 4–8 轮，首轮 build，≥1 个 remove；每轮 message 自足、不提未来功能
- [ ] 行为驱动 det ≥70%，无纯存在性断言，agent ≤2 条且 goal 可执行
- [ ] 断言的数值都能需求文本找到；移动用 delta_gt；瞬态用 max_during；时序窗 ≥2–3 倍
- [ ] remove 轮双份缺席证据（撤字段 + 行为断言）
- [ ] golden 每轮一份、真实可玩、撤回字段真不存在、每帧重赋 plain object
- [ ] 五道门全绿 + 人审签字 → `suite_admission` 出 `admitted_longhorizon`
- [ ] 真实模型实跑 ≥1 次，disputed 行逐条有结论
- [ ] taxonomy 六项填好，`counted_in_116` 翻 true

---

*接入是零成本的，质量是五道门堆出来的。评分点判得准，题才有价值。*
