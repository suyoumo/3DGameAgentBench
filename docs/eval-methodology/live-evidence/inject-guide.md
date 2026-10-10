# 注入式进度控制操作指南（任何题照此执行）

> 读前须知：**每道题能注入的东西不一样**（闭包名、状态字段、构造函数都是题目自己的），所以本模块交付的不是即插即用的脚本，而是一套**方法**：通用执行器 [examples/inject-run.mjs](examples/inject-run.mjs) 负责所有机械活（临时副本、伺服、开始、清理），**每道题你只写一个几行的配方文件**，写法就是本指南的第 1、2 步。
> 判定纪律不变：只在临时副本上注入（原件一个字节不动）、用完即删、判定记录注明"注入验证"。

## 0. 什么时候用

评分点满足任一条就值得注入，不值得硬玩：

- 机制在流程**极深处**（末轮大活：终局 Boss、末段特殊地形），自然试玩 150 秒到不了；
- 机制依赖**低概率条件**（特定波次组合、特定道具衔接）；
- 自动驾驶跑到了但**不稳定**，重复取证成本高。

不适用：开局就能验证的（直接可信输入测）、纯视觉类（直接截图比对）。

## 1. 找注入点（读源码，5–10 分钟）

目标：在**模块作用域**里找到三类东西——状态对象、位置/进度变量、末段构造函数。grep 顺序：

```sh
# ① 状态对象（最值钱：一个 G/STATE 里啥都有）
grep -n '__arena_state' source.txt          # 暴露表里读 G.xxx → 反推 G 就是状态对象
grep -nE '(const|let|var) (G|STATE|game|S) *=|window\.(G|gamestate)' source.txt

# ② 进度/位置变量（传送用）
grep -nE 'playerS|progress|dist(ance)? *[+:]?=' source.txt | head

# ③ 末段构造/启动函数（构造用）
grep -nE 'function (seg|build|make|start|spawn)[A-Za-z]*(' source.txt
```

判定技巧：
- `__arena_state = { phase: G.phase, ... }` 这种暴露表，冒号右边就是状态对象的字段名，**照抄进配方**；
- 段落型地形（跑酷/竞速）通常有 `route.segs` / `segments` 数组，段对象里带 `type / s0 / s1`，传送目标 = 段起点；
- Boss / 大活通常有 `startBossFight / spawnBoss / enterPhase` 之类动词函数，直接调用即"构造"；
- 三件套布局（source.txt + main.js + styles.css）时闭包在 **main.js** 里，`stageInject` 会自动处理。

## 2. 写配方（recipe）

在 `examples/recipes/` 下新建一个文件，只导出两样东西：

```js
// recipes/我的题-我的段.js
export const inject = 'G, route';            // 第 1 步找到的闭包名，逗号分隔
export async function run({ page, state, press, waitForTimeout, screenshot }) {
  // 三种用法按需组合（见第 3 节），返回值会被打印成 JSON 判定记录
}
```

`run` 拿到的工具：`page`（Playwright 页面）、`state()`（读 `__arena_state`）、`press/hold/release`（**可信**键盘）、`waitForTimeout`、`screenshot`。`window.__INJ` 里就是你在 `inject` 里挂的闭包。

## 3. 三种用法（配方里写什么）

| 用法 | 写法 | 判定问句 | 真实案例 |
|---|---|---|---|
| **传送** | `__INJ.G.playerS = 找到的段起点` | 人在机制里了吗？状态字段动了吗？ | 早餐托盘：5 个深度探针 tilt = 0 → 0.025 → -0.115 → 0.074 → -0.126 随位置变化 = 托盘在工作；另一家恒 0.057 = 布景实锤 |
| **构造** | `__INJ.startBossFight()` | 机制拉得出来吗？拉不出来就是源码级缺失 | 前哨站：3 家一键出 Boss；1 家注入行直接 `startBossFight is not defined`——末轮需求整体缺失的源码级证据（该报错本身会被 pageErrors 记下来当证据） |
| **对账** | 传送/构造后采样 `state()` 字段 | 数值在变化（活）还是恒定（布景）还是 NaN/报错（翻车） | 开火弹药 18→17、站桩护盾 50→44（无 `__arena_state` 时改读 HUD 文本，见 lib.mjs `diffHud`） |

### 传送的三个实战模式（踩坑换来的，通用）

1. **懒构建过路**：路线/关卡常按玩家推进逐段生成（`while (builtTo < playerS + 视距)`），开局直接 `find` 目标段会扑空。先逐步推 `playerS`（步长 ≤150，每步等 30ms 让 update 跑）直到目标段出现。**过路期间每步强制 `if (G.phase!=='running') G.phase='running'`**——途中撞障碍死掉会被下一帧救活，只有最终落位后停止干预（落位点选机制安全区）。
2. **多点探测**：位置编排的机制（关键帧倾斜表、程序化地形）不等时间——玩家走得极慢，等时间序列要几十秒。直接传到 5 个深度各读一次数，把位置函数映射出来。判定用"非零值随深度变化"（恒定非零 = 布景）。
3. **避开动态障碍读数**：横扫型障碍（摆动餐刀、巡逻怪）会把固定探针打死。探针深度避开源码里的障碍位；落位后若死了，复活一次再读，`alive` 标记随报告输出，判定只统计存活探针。

## 4. 跑起来（两条命令）

```sh
# 终端 1：起服务（games 根目录 = <题>/<模型>/<轮> 的上三层）
node serve.mjs 8765 /path/to/games

# 终端 2：跑配方（输出即判定记录；临时副本自动生成、自动删除）
node examples/inject-run.mjs /path/to/games/1-早餐桌冲刺/GLM-5.3/9 examples/recipes/breakfast-tray.js
```

## 5. 已验证配方速查

| 配方 | 题型 | inject | 传送/构造点 | 源码定位线索 |
|---|---|---|---|---|
| [recipes/breakfast-tray.js](examples/recipes/breakfast-tray.js) | 跑酷·末段地形 | `G, route` | 懒构建过路（推 `playerS`+每步复活）→ 5 深度多点探测 tilt | `__arena_state` 暴露表有 `in_tray_section / tray_tilt_angle` |
| [recipes/outpost-boss.js](examples/recipes/outpost-boss.js) | FPS·终局 Boss | `startBossFight`（GLM）／`spawnBoss`（MiMo） | 直接调用 | `function startBossFight(` |

新题照第 1 步 grep 一遍 → 抄最近的配方改字段名 → 第 4 节两条命令。**配方里的字段名是题目自己的**，这 5–10 分钟省不掉，也不应该省——找注入点的过程本身就在读实现，经常顺手就拿到了代码级证据。

## 6. 边界与坑（实证过）

- **状态写回时机**：有的候选 `distance` 每帧被游戏循环覆盖，传送一次会被冲掉——应对：在 `run` 里循环 re-set，或改写源头变量（route 表）而不是派生变量。
- **环境门先排除**：指针锁定（FPS 不锁鼠标场景冻结、开火无效）、渲染错误会让"功能缺失"误判。先在配方里 `document.body.click()` / 强制解锁试一次，再下结论；环境问题记存疑，源码级缺失才记 FAIL。
- **构造函数别随手调**：`segTray()` 这类函数会往 `route.segs` 里再 push 一段（且以当前 `builtTo` 为起点），优先 `find` 已有段；确要构造时先想清楚副作用。
- **注入不存在的名字会在加载期抛错**：注入行 `{ startBossFight }` 对未定义标识符直接 ReferenceError——这不是事故，正是"机制不存在"的第一手证据（recipe 里 `typeof` 检查给出 FAIL 判定，报错进 pageErrors）。
- **游戏开始方式**：默认按 Enter；要点击开始按钮的题，在配方 `run` 里自己 `page.click(...)`（可以导出 `export const start = []` 跳过默认按键）。
- 判定口径遵循 [README.md](README.md) 的三条修订：双口径呈报、环境门排除、时序机制降档。

## 7. 验收状态

以下命令在本仓库按 README 快速开始实跑通过（2026-10，GLM-5.3 / Step 5 Preview 两家候选）：

| 命令 | 结果 |
|---|---|
| `inject-run …/1-早餐桌冲刺/GLM-5.3/9 recipes/breakfast-tray.js` | PASS：5 探针全存活，tilt 随深度 0→0.025→-0.115→0.074→-0.126 |
| `inject-run …/2-霓虹前哨站/GLM-5.3/6 recipes/outpost-boss.js` | PASS：Boss 构造成功，HUD 出现 Boss 条目 |
| `inject-run …/2-霓虹前哨站/Step5-Preview/6 recipes/outpost-boss.js` | FAIL（正确区分）：注入目标不存在 + pageErrors 留下 ReferenceError；三件套布局（main.js）分支同时验证 |

临时副本零残留（`.inj-*` 用完即删），原始 `source.txt` 未动。
