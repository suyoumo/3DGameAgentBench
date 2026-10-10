# 实机取证增强（live-evidence）：末段可达、可信输入、HUD 对账、无头兜底

> 定位：[评审规程-完整版.md](../评审规程-完整版.md) 第 4 节"取证手段"的增强模块，解决实机评审三个高频痛点：
> **① 末轮/末段机制自然玩到不了；② 合成键盘事件被游戏忽略；③ 候选没有 `__arena_state` 可对账。**
> 全部手段在 2026-10 的四模型横评上验证过（早餐桌冲刺 / 云端嘉年华卡丁车 / 霓虹前哨站 × GLM-5.3、Step 5 Preview、MiMo-X-Flash、Kimi K2.8，共 12 个候选）。

---

## 增强一：可信输入（trusted input）替代合成 KeyboardEvent

**问题**：`dispatchEvent(new KeyboardEvent(...))` 派发的是合成事件（`isTrusted=false`），部分游戏只认可信输入。
实证：某候选的早餐跑酷对合成 Space 完全无响应（跳跃零触发），换成 Playwright/CDP 真实键盘后立即起跳——差点把"测试手段缺陷"记成"模型缺陷"。

**规则**：
- 按键类评分点一律用 `page.keyboard`（CDP trusted input）；合成事件只用于游戏自身就用 dispatchEvent 模拟的场景。
- 注意 `key` / `code` 双字段：有的游戏读 `e.key`（`'w'`），有的读 `e.code`（`'KeyW'`）。用真实键盘时两者自动齐备，这也是它优于手搓合成事件的又一原因。

## 增强二：注入式进度控制（末段 3 秒可达）

**问题**：末轮大活（倾斜托盘、终局 Boss）在流程极深处，自然试玩 150 秒到不了；自动驾驶到得了的也有运气成分，评分点覆盖率不稳定。

**方法**：在**临时副本**的最后一个 `</script>` 前注入一行，把模块作用域里的闭包变量挂到全局：

```js
window.__INJ = { G, route, segTray, startBossFight, spawnBoss, STATE };
```

然后三种用法：
- **传送**：改 `playerS` / 位置变量，把角色直接挪到末段；
- **构造**：调用当轮的构造函数（`segTray()` / `startBossFight()`），把机制拉出来看；
- **对账**：读注入出的字段，验证机制"在场且在工作"。

实证：早餐托盘段 3 家候选传送后 5 秒内完成倾斜角对账（两家 tilt 持续变化，一家恒 0.057——布景实锤）；前哨站 Boss 战 3 家一键启动，1 家调无可调（源码级缺失实锤）。

**边界（必须知道）**：注入点是 **per-model 定制**的——闭包名、状态写回时机各家不同（有的候选 `distance` 每帧被游戏覆盖，只能传送一次）。本模块固化的是**模式 + 脚手架**，不是即插即用；每个新候选需要 5–10 分钟读源码定位注入点。

**纪律**：只允许在临时副本上注入，原件一个字节不动；判定记录里必须注明"注入验证"。

## 增强三：DOM HUD 对账（没有 `__arena_state` 时）

**问题**：FPS 类候选四家全部没暴露 `__arena_state`（源码 0 处），实机对账一度没有抓手。

**方法**：HUD 文本本身就是逐帧刷新的状态总线。读 DOM 节点做前后对账：开火前弹药 18 → 开火后 17；站桩 16 秒护盾 50→44、血量不动。

**通用性**：比注入更稳（不改游戏代码），只要 HUD 上有数字就能对账；代价是只能对到 HUD 展示的量。

## 增强四：无头 SwiftShader + `canvas.toDataURL` 兜底

- Chrome headless + `--use-angle=swiftshader --enable-unsafe-swiftshader` 可在无 GPU 的 CI 环境跑 WebGL 取证；
- 重场景 `page.screenshot` 超时（观察到 15s 超时）时，用 `canvas.toDataURL()` 导出画布（毫秒级）兜底。

---

## 对判定口径的修订（重要）

1. **双口径呈报**：证据分级（实机证实=1 / 代码证实=0.7 / 代码存在未证实=0.3 / 实机证伪=0）会系统性偏袒"没被测到"的候选——被实机证伪的 bug 候选，和"没测到所以不确定"的候选落在同一分数档并不公平。凡用本模块跑的评审，**证据加权分与"实机证实项数"必须并列呈报**，复核环节照旧。
2. **环境门优先排除**：先确认不是环境门（指针锁定、渲染错误、焦点丢失）再下"功能缺失"结论。实证：某候选"开火不掉弹"是 pointer-lock 门 + WebGL Feedback loop 所致，属环境问题改判存疑；但其 Boss 缺失是源码级证据，不受环境影响，维持原判。
3. **时序类机制降档**：漂移蓄力、滑翔操控、索敌主动性这类依赖操作时序的点，盲开自动驾驶测不到时按"代码佐证"降档计（0.7/0.3），不要记 FAIL。

---

## 工具

| 文件 | 用途 |
|---|---|
| [inject-guide.md](inject-guide.md) | **★ 注入式进度控制操作指南**：方法式五步（找注入点 → 写配方 → 跑 → 判定 → 记录），任何题照此执行 |
| [serve.mjs](serve.mjs) | 本地轮次服务器：`/games/<题>/<模型>/<轮>/index.html` → 同目录 `source.txt` 按 HTML 服务（处理 arena 存档的 source.txt 约定） |
| [lib.mjs](lib.mjs) | 可复用库：无头启动 / 可信键盘 / `__arena_state` 轮询 / HUD 文本读取 / 里程碑连拍 / `stageInject` 注入副本脚手架（单文件与 main.js 三件套两种布局通吃） |
| [examples/inject-run.mjs](examples/inject-run.mjs) | **通用注入验证执行器**：机械活（临时副本/伺服/开始/清理）全在这，题目相关只写配方 |
| [examples/recipes/](examples/recipes/) | 已验证配方：`breakfast-tray.js`（跑酷·传送进托盘+倾斜对账）、`outpost-boss.js`（FPS·构造 Boss+截图留证） |
| [examples/breakfast-check.mjs](examples/breakfast-check.mjs) | 跑酷类点检：换道 / 跳跃 / 收集 / 重置（含换道守卫 bug 的检出模式） |
| [examples/kart-milestones.mjs](examples/kart-milestones.mjs) | 竞速类：自动驾驶 + 里程碑触发连拍（摩天轮 / 回环 / 滑翔证据采集） |
| [examples/outpost-hud-check.mjs](examples/outpost-hud-check.mjs) | FPS 类：HUD 弹药对账 + 站桩承伤 |

**快速开始（常规点检）**：

```bash
npm i playwright-core                     # 唯一依赖；浏览器用本机 Chrome（env CHROME_PATH 可覆盖）
node serve.mjs 8765 /path/to/games        # 终端 1：起服务
node examples/breakfast-check.mjs "http://127.0.0.1:8765/games/1-早餐桌冲刺/GLM-5.3/9/index.html"
```

**快速开始（注入验证，方法见 [inject-guide.md](inject-guide.md)）**：

```bash
# 终端 1 已起服务的前提下——一条命令：生成临时副本 → 传送进托盘 → 倾斜角对账 → 自动清理
node examples/inject-run.mjs /path/to/games/1-早餐桌冲刺/GLM-5.3/9 examples/recipes/breakfast-tray.js

# FPS 末轮 Boss（GLM 用 startBossFight；MiMo 换 spawnBoss，配方头部一行改动）
node examples/inject-run.mjs /path/to/games/2-霓虹前哨站/GLM-5.3/6 examples/recipes/outpost-boss.js
```

新题接入：照 [inject-guide.md](inject-guide.md) 第 1 步 grep 找闭包名 → 抄最近的配方改字段 → 两条命令。**每道题注入的东西不一样**（这正是它 5–10 分钟省不掉的原因——找注入点的过程本身就在读实现，经常顺手拿到代码级证据）；示例脚本是工作样例，状态字段名（`target_lane` vs `lane`）因候选而异。
