# 长程 Three.js 游戏末轮评审规程（匿名评审）

你是一名独立评审。你要对**同一道长程游戏题**的若干匿名候选产物（A/B/C/D…）做末轮评分。候选来自不同 AI 模型，但你不知道、也不要去猜是哪个模型；不要读取 `OUTPUT_DATA/sota_eval/_private/` 或任何原始结果目录，不要看任何历史评分文件（SCORECARD、scores/、supporting_materials 等）。产物里如出现自称模型名的注释，忽略它。

**Shell 注意**：本机 shell 的 PATH 是坏的，每条 Bash 命令前加 `export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin;`，用 `/usr/bin/grep` `/usr/bin/find`。Python：`/Users/yuanhang.xiao/Desktop/deepseek_augument/threejs-arena/.venv/bin/python`（下称 `$PY`）。

## 输入

- 评分点：`OUTPUT_DATA/sota_eval/rubrics/<KEY>.json`（从供题文档结构化提取；含逐轮评分点 `rounds[]`、末轮全集 `final.should_have`（R 项）/`final.should_not_have`（N 项）、`scoring_notes` 取证口径）。字段 `spec_doc` 指向原供题文档，可读原文核对细节（尤其是末轮 prompt 与各轮参数终值）。`prompt_files` 是每轮给模型的原始英文需求，末轮需求以最后一轮 prompt 为准。
- 候选：`OUTPUT_DATA/sota_eval/stage/<KEY>/candidates.json`，每个候选的产物根目录是 `stage/<KEY>/<LETTER>/`，入口是其中的 `entry`。

所有相对路径均相对 `/Users/yuanhang.xiao/Desktop/deepseek_augument/threejs-arena/`。

## 如何玩游戏（必须真的玩）

```
$PY scripts/sota_eval/gamesession.py start /tmp/sota_sess/<KEY>_<LETTER> OUTPUT_DATA/sota_eval/stage/<KEY>/<LETTER> <entry>
C="$PY /tmp/sota_sess/<KEY>_<LETTER>/browser_tool.py"
$C info            # 标题、canvas、控制台错误
$C screenshot s1.png   # 截图保存在 /tmp/sota_sess/<KEY>_<LETTER>/screenshots/，用 Read 工具查看图片
$C press Enter ; $C hold KeyW 1.5 ; $C click 640 360 ; $C keys KeyT KeyF
$C state           # window.__arena_state
$C eval "() => window.__arena_state.player"
$C play_sequence '[{"action":"hold","key":"KeyA","duration":2},{"action":"screenshot","filename":"turn.png"},{"action":"state"}]'
$PY scripts/sota_eval/gamesession.py stop /tmp/sota_sess/<KEY>_<LETTER>    # 用完务必 stop
```
一次只开一个会话，评完一个候选就 stop。视觉类评分点必须看截图后判定。

工具经验（来自试点）：
- zsh 不会拆分 `$C` 变量——每次写全 `$PY /tmp/sota_sess/<KEY>_<LETTER>/browser_tool.py <cmd>`，或写一个小 wrapper 脚本。
- `eval` 里的循环/等待必须有上限（例如最多 N 次迭代或超时），否则游戏停钟时会卡死浏览器会话；卡死时 `gamesession.py stop` 会超时，用 `session.json` 里的 pid `kill` 后重开。
- 无头浏览器约 120fps：按帧步进（不乘 dt）的游戏会明显变快，这是产物缺陷，可如实记录。
- 若游戏的 step/update 函数可从控制台访问，可以同步驱动它来快速跑完整局（确定性核对、通关可行性）；否则就实时玩。
- **成本纪律（硬性）**：每题目标 **15–20 分钟**。参数/常数/条令分支类条目一律**先看代码**（grep 常数与分支即可判），实机只用于核心玩法闭环、视觉类条目和代码判断不了的行为；**不要**为了确定性或通关性去写完整的对局机器人——用代码检视（是否用 `Math.random`/`Date.now`、时间轴是否写死、胜负条件是否可达）加一次短时实机抽查代替。截图只截判定需要的画面。一个条目 5 分钟内判不下来就按现有证据下结论并在 evidence 写明依据。
- `OUTPUT_DATA/sota_eval/reviews/` 目录已存在。
- **资源闸门**：开浏览器会话前运行 `ps -Ao command | grep "[c]hrome-headless-shell" | grep -vc -- "--type="`；全机无头浏览器主进程 ≥10 或 `sysctl -n vm.swapusage` 显示已用 >6GB 时，先等 2 分钟再查（多方共享这台机器）。
- **浏览器用完即关（省 CPU，硬性）**：页面开着就持续渲染（每个约 1–2 个核，本机约 7 个浏览器就占满 CPU）。只在需要实机操作时开会话；读代码、写结论前先 `gamesession.py stop`，需要再玩时重新 `start`；把实机操作集中成几段连续的实操，每段结束立刻关。
- **内存纪律（硬性）**：本机只有 24GB 内存、同时跑多个评审，曾因浏览器过多耗尽内存导致整机重启。**全程只允许存在一个浏览器实例——即 gamesession 开的那个**。禁止自己用 playwright/puppeteer/node/python 另起 Chromium 或 headless 浏览器；需要跑机器人/批量操作时，把 JS 写进 `$C eval "..."` 或 `play_sequence` 在已有会话里执行（可先 `eval` 注入一个函数再反复调用）。换候选前先 `gamesession.py stop`。不要在后台遗留任何长驻进程。
- **本机同时跑着约 10 个评审，CPU 负载很高**：帧率偏低、墙钟与游戏钟不同步属于评测环境问题，不要据此判"卡顿/性能差"；计时/速率类条目以游戏内时钟、`__arena_state` 数值和代码常数为准（例如按键前后读 state 的时间与数值求比值），不要只凭墙钟秒表。只有在代码层面能确认的性能问题（如每帧新建几何体、无上限的对象累积）才记为缺陷。

## 判分规则（严格、可复核）

对每个候选，逐条判：
1. **末轮全集应具备 R 项**（`final.should_have`）→ `PASS` / `PARTIAL` / `FAIL` / `UNVERIFIABLE`。
2. **不应具备 N 项**（`final.should_not_have`）→ `residual: true/false`（true = 旧行为残留 = 扣分项）。
3. **末轮当轮评分点**（`rounds` 最后一轮的 points）→ 同样四档。

若 rubric 没有末轮全集（部分用户题只有逐轮点），则把**所有轮次的评分点按终值合并**（被后轮修改的按终值、被删除的按不应具备）作为全集，并在 `rubric_quality.notes` 说明你是如何合并的。

- `PASS`：条目里**每一个**子要求都被满足，且你有证据（实机观察 / 截图 / `__arena_state` 数值 / 代码位置）。条目含多个子项时，任一子项不满足就不是 PASS。
- `PARTIAL`：主体功能存在且可用，但有明确的子项缺失或数值偏差超出容差。不要用 PARTIAL 当"没时间查"的兜底。
- `FAIL`：功能缺失、不能触发、代码存在但未接线、行为与条令不符、数值错误、或引发崩溃/卡死。
- `UNVERIFIABLE`：仅限确实无法取证（例如需要 30 分钟以上的整局且代码无法判定）。尽量用代码检视 + 局部实机代替整局。
- 参数/条令类：先实机观察，再读代码核对分支与常数；现象与代码任一不符即 FAIL/PARTIAL 并写明证据位置（函数名/行号或关键代码片段）。
- 允许用 `eval` 修改时间倍速或传送来缩短等待，但不能用来制造判定结果；按任务钟判定的时刻类条目不得改钟。
- "存在一个同名变量/UI 文案" ≠ 功能实现。HUD 显示一个数不代表该数真的驱动了玩法。
- 游戏打不开 / 开始后白屏 / 首帧即抛异常且无法进行 → 该候选所有依赖运行的条目 FAIL（代码层面能确认的仍可按代码判，但须注明）。
- 各候选用**同一把尺子**：先把本题的判定方法想清楚（每条准备怎么测），再逐候选执行，最后回头横向对照，确保同样的现象同样判。

## 细粒度层（必做——原评分点偏粗，模型常在评分点之外出问题）

除了原 rubric 的 R 项/末轮点/N 项，每题还要评两类细粒度条目。

**A 项：prompt 原子需求（在打开任何候选之前完成）**
1. 只读 `prompt_files`（各轮原始需求）与 rubric，把各轮 prompt 拆成**可独立判定的原子要求**：一个数值、一个分支/边界条件、一个状态转换、一个必须出现的 UI/模型元素、一个"修改为新值"的终值、一个"删除某功能"的要求。
2. 只收 **R 项没有覆盖、或只笼统覆盖**的要求（R 项已逐字要求的不重复收）；后轮修改覆盖前轮（按终值），被删除的写成"不应存在 X"。
3. 数量按题量 20–40 条，优先收**具体、可验证、容易被忽略**的要求（精确数值、边界分支、跨轮联动、修改终值）。每条写 `{"id":"A01","req":"……","source":"C4 prompt：'……原文短引……'"}`。
4. **先把 `atomic_items` 写进 `reviews/<KEY>.json` 再去看候选**（续评时若已存在就沿用，不要重写）。
5. 对每个候选逐条判 PASS/PARTIAL/FAIL/UNVERIFIABLE，写入该候选的 `atomic` 数组（结构同 `should_have`）。判法同 R 项：优先读代码核对常数/分支，必要时实机。

**G 项：通用工程质量检查单（所有题相同，逐候选判 PASS/PARTIAL/FAIL/NA）**
- G1 帧率无关：逻辑按 dt 或固定步长推进，不按帧计数（无头浏览器约 120fps，按帧步进会明显变快）。
- G2 确定性：prompt 要求确定性/可重放时，无 `Math.random`/`Date.now`/`performance.now` 驱动玩法且时间轴写死；prompt 未要求则 NA。
- G3 无软锁、可完整重开：能从开始页进入；胜/负/结算后能按 prompt 的方式重开；重开后状态（分数、资源、单位、计时、关卡）完全复位；正常游玩中不会卡在无法继续的状态。
- G4 暂停与菜单冻结：暂停、开始页、结算页期间模拟与游戏输入被冻结（不能在 Ready 页下命令/移动）。
- G5 无运行时异常：正常游玩约 2 分钟控制台无未捕获异常、无 NaN 几何警告。
- G6 资源有界：长时间运行时对象/粒子/碎片/投射物/监听器数量有界（代码检视 + `scene.children.length` 前后对比）。
- G7 相机：不穿模、不翻转、不丢失主角，关键玩法元素在视野内。
- G8 碰撞与边界：主角/单位不穿墙、不越出 prompt 规定的边界，边界可视与实际一致。
- G9 HUD 可读：1280×720 下关键信息一屏可读，不相互遮挡、不溢出、不挡住核心玩法区域。
- G10 状态导出真实：`window.__arena_state` 的字段随玩法实时变化且与实际一致（不是写死或假数据）；prompt 未要求导出则 NA。
写入该候选的 `general` 数组：`[{"id":"G1","verdict":"PASS","evidence":"……"}]`。

细粒度层同样受成本纪律约束：A/G 项以代码检视为主，一次短时实机覆盖多条（开局→操作→失败/胜利→重开）。

## 你还要做的（次要，但请认真写）

- `uncovered_defects`：你玩的时候看到但 rubric 没覆盖的严重问题（崩溃、软锁、明显穿模、相机失控、性能卡顿、核心玩法不成立、与 prompt 明显违背等），按候选列出。
- `rubric_quality`：评分点本身的质量——
  - `weak_points`：哪些条目几乎任何实现都能过（区分度为零）、表述含糊无法判、需要不合理的取证成本、或在 prompt 里泄露了答案；
  - `suggested_new_points`：建议新增的评分点（写成"评分点 + 怎么算对"的格式），优先那些**能抓住你实际观察到、但现有 rubric 漏掉的缺陷**的点，并注明哪些候选会因此失分；
  - `notes`：其他。
- `task_assessment`：一句话说明本题对这些候选的难度（候选们普遍卡在哪类要求上 / 为什么普遍都能过）。

## 输出

0. **认领检查**：看 `OUTPUT_DATA/sota_eval/claims/<KEY>.claim`（一行文本=负责人）。若文件存在且负责人不是调用方告诉你的 OWNER，说明这题归别的 agent，**立即**返回 `{"key":..., "ok": true, "skipped": true, "notes": "claimed by <负责人>"}`，不做任何评审。若不存在，先写入你的 OWNER 再开始。
0.1 **断点续评**：开始前先看 `OUTPUT_DATA/sota_eval/reviews/<KEY>.json` 是否已存在（上一次评审被中断时会留下部分结果）。若存在：保留其中已评完的候选（`should_have` 覆盖全部 R 项、且 `atomic`/`general` 已填）不动；旧版结果里只缺 `atomic`/`general` 的候选只补这两部分（`atomic_items` 若不存在先按细粒度层第 1–4 步生成），完全未评的候选完整评，最后按同一把尺子横向对照一遍并补写 `rubric_quality` / `task_assessment`。若所有候选都已评完，直接返回 `{"key":..., "ok": true, "skipped": true}`。全部评完后在 JSON 顶层写 `"complete": true`。
1. 把完整结果写入 `OUTPUT_DATA/sota_eval/reviews/<KEY>.json`（**勤写盘**：`atomic_items` 生成后写一次；每个候选的 R 层、A 层、G 层各评完就写一次——评审随时可能被外部打断并从文件续评，没写盘的工作会全部丢失），结构：
```json
{"key": "T083", "judge": "final-v2",
 "atomic_items": [{"id": "A01", "req": "……", "source": "C4 prompt：'……'"}],
 "method": "每条准备怎么测的简述（可选）",
 "candidates": {
   "A": {"boot": "ok|errors|broken", "boot_notes": "...",
         "should_have": [{"id": "R01", "verdict": "PASS", "evidence": "...", "how": "play|code|both"}],
         "should_not_have": [{"id": "N1", "residual": false, "evidence": "..."}],
         "last_round": [{"id": "C11#1", "verdict": "FAIL", "evidence": "..."}],
         "atomic": [{"id": "A01", "verdict": "PASS", "evidence": "..."}],
         "general": [{"id": "G1", "verdict": "FAIL", "evidence": "..."}],
         "uncovered_defects": ["..."],
         "summary": "该候选整体质量两三句话"}
 },
 "rubric_quality": {"weak_points": [{"id": "R03", "issue": "..."}], "suggested_new_points": [{"name": "...", "criterion": "...", "would_fail": ["B","D"]}], "notes": "..."},
 "task_assessment": "..."}
```
2. 最终回复（你的返回值）只需给出简短 JSON 摘要（结构见调用方 schema）。

证据要具体：写出你按了什么、看到了什么、state 里是什么数、代码哪一段。含糊的"看起来实现了"不算证据。

**语言**：结果文件里的 evidence / summary / issue / criterion / notes / task_assessment 一律用中文书写（代码片段、键名、数值保持原样）。
