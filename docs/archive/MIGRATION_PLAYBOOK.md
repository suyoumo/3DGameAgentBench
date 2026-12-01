# 手工游戏 → 长程 Change Benchmark 迁移模板
# Migration Playbook: Hand-Built Game → Long-Horizon Change Suite

> 本文档是 `apex_circuit` 迁移全程验证过的方法论总结（2026-08-01 三关准入全过实测）。
> 后续迁移 `operation_nightfall`、`los_santos_drive` 或任何 `games/` 级手工游戏时照此执行。
>
> 权威规则以 `probe_longhorizon/CHANGE_PROTOCOL.md` 与 `probe_longhorizon/TASK_STANDARD.md` 为准；
> 本文是**执行手册**，不替代协议。

---

## 0. 成果基准：什么算迁移完成

一道迁移题达到 **A-合格**，必须三关全过（缺一不可）：

| 关卡 | 命令 | 通过标准 |
|---|---|---|
| 静态准入 | `.venv/bin/python probe_longhorizon/task_admission.py --suite <id>` | 0 ERROR 0 WARN |
| Golden 回放 | `.venv/bin/python probe_longhorizon/golden_replay.py --suite <id>` | 每个 cpK 全 PASS + 相邻交叉判别全 PASS |
| 变异门 | `.venv/bin/python probe_longhorizon/mutation_gate.py --suite <id>` | M3 fake_telemetry 100% kill |

入榜前的建议项（非阻塞 A-合格，但标杆题应补）：

- S5 实跑：`run_change_experiment.py --suite <id> --retries 2`（约 2-3 小时机时）
- flake 检测：`golden_replay.py --suite <id> --flake N`
- disputed 行人审：实跑后抽查 det FAIL ∧ LLM PASS 的行

`apex_circuit` 实测结果（可作对照）：admission 0E 0W → replay cp1–cp4 全 PASS（57 条 det 断言）
+ 交叉判别 3/3 → M3 100%（16/16）。

---

## 1. 迁移前：备份与目录约定

### 1.1 原作是不可变输入，永不 in-place 改造

```
games/<原作>/          ← 只读。迁移期间一个字节都不改
benchmarks/<suite_id>/ ← 迁移目标，全新目录
```

动手前先做归档备份（tar.gz + SHA-256 manifest），放到仓库外：

```
~/Desktop/threejs-arena-pre-migration-backups/<日期>/
  games-<name>.tgz
  manifest.json        ← 源路径、文件数、字节数、sha256
```

### 1.2 benchmark 包的标准结构（对齐 aether_sanctum 工作流）

```
benchmarks/<suite_id>/
├── suite.json          ← change 协议单源（criteria + changes + state_schema）
├── README.md           ← 题意、迁移来源、验证状态、作者工作流
├── src/                ← 作者可编辑源码（含本地 engine/ 子树）
├── assets/             ← 仅该题专用的资产（纹理等）；共享资产走 /assets/_shared/
├── reference/          ← build.py 产出的可运行包（评测入口）
├── tools/
│   ├── build.py        ← src/ → reference/ + 刷新 golden 包
│   └── verify.py       ← 本地起服 + Playwright 冒烟（console/liveness/state）
└── golden/
    ├── cp1_pkg/ … cpN_pkg/       ← 每个 checkpoint 的完整可运行 oracle 包
    └── cp1_index.html … cpN_index.html  ← 各 checkpoint 的入口 HTML
```

**运行时禁止依赖** `games/serve.py`、`games/tools/*`、`games/engine/*` 或 `/games/...` 路径。
需要的引擎代码复制进 `src/engine/`；纹理复制进 `assets/` 并改走
`/assets/<suite_id>/assets/...` 路径。

---

## 2. 核心技术模式（apex 验证过的五个关键做法）

### 2.1 Checkpoint-aware 单源 oracle（最重要的一个模式）

不要手写 N 份 golden HTML。让源码自己按 checkpoint 开关功能：

```js
// src/main.js 顶部
const CHECKPOINT = Number(globalThis.__apexCheckpoint ?? 4);  // 缺省 = 最终形态
const HAS_DRIFT     = CHECKPOINT >= 2;   // c2 引入
const MANUAL_START  = CHECKPOINT >= 3;   // c3 modify
const HAS_BEST_LAP  = CHECKPOINT >= 4;   // c4 引入
```

`build.py` 为每个 checkpoint 生成一份包：复制整个 runtime 到 `golden/cpK_pkg/`，
在其 `main.js` 头部注入 `globalThis.__apexCheckpoint = K;`，再写一个指向
`./cpK_pkg/main.js` 的 `cpK_index.html`。

好处：改一处源码，四个 oracle 同步刷新；checkpoint 之间的差异就是 change 轮次的差异，
交叉判别天然成立。

### 2.2 `__arena_state` 必须每帧字面量重赋值 + 按 checkpoint 裁剪字段

```js
function publishState() {
  const state = { /* 基础字段 */ };
  if (HAS_DRIFT)    { state.drift_bank = ...; state.drift_active = ...; }
  if (HAS_BEST_LAP) { state.best_lap = ...; }
  window.__arena_state = state;   // 整对象替换，绝不 mutate 旧对象
}
```

原作常见的 `const st = window.__arena_state ?? (window.__arena_state = {})` 然后逐字段
mutate 的写法**必须改掉**——否则 remove 轮的缺席检查（absent 算子）永远测不出字段消失，
mutation gate 的存取器探针语义也会失真。

后续轮次才引入的字段，早期 checkpoint 里**不得出现**（哪怕是 null）——golden_replay 的
交叉判别靠"旧 golden 缺新字段 → probe_missing"来证明 add 轮有判别力。

### 2.3 断言采样方式的选择（协议 §9 的教训，apex 全部踩过）

| 值的性质 | 正确采样 | 反例（会冤判正确实现） |
|---|---|---|
| 瞬态峰值（漂移分、连击、粒子在屏） | `max_during` | 长窗结束后 `final` 读——结算后归零，读到 0 |
| 锁存值（一旦为真保持为真） | `final` | — |
| 位移/变化量 | `delta` + `delta_gt`（方向无关） | `increases` 钉死 +z 方向——模型按 -z 前进被冤判 |
| "没动"断言 | `delta_le` | 锚定具体坐标 |
| 结算类（drift_bank：先 0 后正） | **`max_during`**，窗口覆盖结算时刻 | `final` 单点读——差一帧就是 0 |

apex 最后一条失败断言（`drift_bank_positive`）就是 `final` → `max_during` 一改就过的。

### 2.4 断言锚点选状态机里"最稳"的字段

同一个语义可以有多个可测锚点，选跨 checkpoint 语义最一致的那个：

- ✅ `started is_false`（idle 时未开赛）——对自动发车和手动发车的 checkpoint 都成立
- ❌ `countdown_lights == 0`（idle 时灯必须灭）——自动发车的 cp1/cp2 灯会自己亮，冤判

同理：`phase == "grid"` 这类字符串状态检查对时序敏感（读的瞬间刚好切换就挂），
布尔锁存字段（`started` / `race_over`）远比枚举字符串稳。

### 2.5 驾驶/连续控制类动作用一段式 `hold_keys`

- ❌ 串行：`hold_key W 5400ms` → `hold_keys [W,D,Space] 2000ms`——两段之间的松开/重按
  会让速度掉下阈值，drift 触发条件断裂
- ✅ 一段到底：`hold_keys [W,D,Space] 7000ms`——让游戏自己经历 建速→入弯→漂移→结算

窗口宽度取需求值的 2-3 倍余量（协议 §9.5）；精确数值（`== 100`、`== 7`）必须写进
需求文本，否则 R13 报 golden 过拟合。

---

## 3. 标准执行流程（8 步）

```
1. 备份原作（tar.gz + manifest，放仓库外）
2. 建包骨架（README/suite.json/src/tools/golden 目录）
3. 源码迁入：复制原作 + engine 到 src/，改 import 路径、资产路径、
   __arena_state 发布方式；砍掉跳转 /games/ 的出口
4. 定 change 轮次：4-6 轮，必含 ≥1 个 modify/remove；从原作真实系统耦合里抽
   （不是机械加功能）。写 suite.json：state_schema / criteria / changes
5. 源码加 checkpoint 开关（§2.1），build.py 生成 cpK 包
6. 跑 task_admission → 修到 0E 0W
   （常见修法：精确值写进题面、判据描述带字段锚点、hint 与断言同源）
7. 跑 golden_replay → 逐条修失败断言
   ⚡ 提速技巧：用 det_runner 单点验证一条断言（几十秒），确认过了再跑全量（十几分钟）
8. 跑 mutation_gate → M3 必须 100%；然后补 S5 实跑 + flake_check
```

### 单点验证一条断言的方法（省大量时间）

```python
# .venv/bin/python 里直接跑；与 golden_replay 完全同一条执行链路
from probe_longhorizon import det_runner
server, port = det_runner.serve_dir(GOLDEN_DIR, mounts={"/assets/": BENCHMARKS_DIR})
results = await det_runner.run_det_assertions(
    f"http://127.0.0.1:{port}/cp2_index.html", [assertion], reuse_page=True)
```

改一条断言 → 单点验证 → 过了才跑全量 replay。apex 后期全部这样迭代。

---

## 4. 调试速查表（症状 → 根因 → 修法）

| replay 症状 | 根因 | 修法 |
|---|---|---|
| `probe_missing: field not in state` | golden 页面没真正跑起来，或该 checkpoint 不该有此字段 | 查 cpK_index.html 是否正确指向 cpK_pkg；查字段是否按 checkpoint 裁剪 |
| `evaluation_inconclusive`（字符串 ==） | 采样瞬间状态机刚好切换 | 换布尔锁存锚点（§2.4）；或加宽 setup 窗口 |
| `op_failed: 0 > 0`（结算类值） | `final` 单点读错过了结算时刻 | 换 `max_during`（§2.3） |
| drift/连招类断言时过时不过 | 串行 setup 断裂了连续动作 | 一段式 `hold_keys`（§2.5） |
| 交叉判别 "cpK 变更轮无判别力" | 新轮次没有产生可检测差异 | 给该轮加一条立即可测的 criterion（如 best_lap 从缺失变为 0） |
| 交叉判别无判别力（行为在断言窗内观察不到） | 旧行为存在但触发点太远/太晚（los_santos：任务环离出生点 25m，6s 窗内开不到） | 把触发物移进断言窗可达范围（环移到出生点旁 3m），让旧行为可观察，判别力才成立 |
| 撞不到目标 / 碰撞类断言测不出 | 直线行驶太"干净"，golden 车技太好 | 设计确定性的脏路线（W+A 定时转向怼固定建筑/静止车），网格标定 hold 时长 |
| 需要撞"会动的目标"（行人/车流） | 固定键盘脚本对移动目标不可确定 | 拆两条：det 断言锚定初值/边界（heat==0、上限），行为本身交给 1 条 agent 断言 |
| admission R13 精确值警告 | 断言里的数值没写进需求文本 | 把数值写进 prompt text / turn message |
| admission A1 无字段锚点 | 判据描述里没提到任何 state 字段名 | 描述里点名字段（countdown_lights、car_health…）——注意 criteria_replaced 里的新版描述同样要带锚点 |
| admission C6 引用已撤回字段 | remove 轮的新判据 hint 里提到了被撤字段名 | hint 措辞避开该字段名；缺席证据交给 absence_assertions |
| M5_kill_raf survived（开机快照断言） | 值在第一帧前就可读，杀 rAF 不影响 | 非阻塞（M3 才是硬门）；要补则加 renderFrame 前置 |
| S5 实跑：模型代码正确但功能全灭 | 模型模仿 oracle 工具链自造 `__xxCheckpoint` 门控，运行时无人注入 → 功能永久关闭 | 判 instruction_following 公正；预防可在题面加一句"当前轮功能必须默认生效，不得置于任何开关/flag 之后" |

---

## 5. 性能与时间预算

- `golden_replay` 全量一轮 ≈ **10-15 分钟**（apex 实测 868s）：逐断言干净页面回放
  + 交叉判别，纯 Playwright，**不依赖 LLM**
- 提速已做：`run_det_assertions(reuse_page=True)`——复用 page 但逐断言 `goto`，
  语义不变（golden_replay 已默认走此路径）
- `mutation_gate` 一轮 ≈ 10-20 分钟（断言数 × 5 变异 × 独立浏览器）
- `run_change_experiment`（S5 实跑）≈ **2-3 小时**（真实模型逐轮生成 + judge）
- 迭代纪律：**改断言用单点验证，改源码才跑全量**

---

## 6. 机评 / 人评边界（题目质量的双轨验收）

- **机评（榜上主分）**：admission + replay + mutation + 实跑 checkpoint 判分
  （new/reg/rem → trajectory/final）。可重复、可比较。
- **人评（准入与审计，不进主分）**：
  1. 题目准入人审——玩法是否真实完整、change 轮是否在改旧系统而非堆功能、
     agent-only criteria 是否必要且可操作、视觉/资产完成度
  2. 运行结果审计——只抽 disputed 行、agent 判据、异常分
- 美术/性能作为独立展示轴（visual_floor / fps / draw calls），不混入功能主榜。

---

## 7. apex_circuit 参考实现索引

| 文件 | 看什么 |
|---|---|
| `benchmarks/apex_circuit/src/main.js` | checkpoint 开关 + 按轮裁剪的 publishState |
| `benchmarks/apex_circuit/tools/build.py` | reference + golden cpK 包一键生成 |
| `benchmarks/apex_circuit/suite.json` | 4 轮 change 结构、max_during/delta_gt 断言写法 |
| `benchmarks/apex_circuit/tools/verify.py` | 本地起服 + Playwright 冒烟模板 |
| `probe_longhorizon/artifacts/golden_replay/apex_circuit.json` | 全绿 replay 报告样例 |
| `probe_longhorizon/artifacts/admission/apex_circuit/mutation_gate.json` | M3 100% 报告样例 |
