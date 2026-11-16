# optimization-candidate-prescreener-v1 (优化文档 P0-B)

候选**静态预筛器**：在花费首审（review-1）模型调用之前，对候选父项目录
（如 `output-minimax-t027-c7-11-v93/T027/C7#11`）做 6 项零 API 静态检查，
输出 `PASS / NOTE / WARN / FAIL` + 行级证据 + 先例引用。
目标：把首审拒绝率 ~70% 压到 <30%（按历史拒因结构：本工具以 0 个阻断级误报
拦截 6/9 的历史首审拒绝 → 残余 ≈ 70%×(1−66.7%) ≈ 23%）。

零 API、零凭据；对全部历史输出只读；仅写入本目录与 `--json` 指定的报告。

## 用法

```bash
cd /Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111
python3 -I optimization-candidate-prescreener-v1/prescreen.py \
    "output-<run>/T0XX/CN#N" [--json out.json] [--strict-event-hooks]
python3 -I optimization-candidate-prescreener-v1/backfill_verify.py   # 回溯验证+指标
python3 -I optimization-candidate-prescreener-v1/test_prescreen.py   # 或 pytest -q
```

退出码：0=PASS/WARN，1=FAIL（阻断，先修再送审），2=加载错误。

## 六项检查与先例

### C1 引用精确子串校验 `quote-not-exact` / `cited-artifact-missing` / `sha-pin-mismatch`
- 对每条 `source_evidence` 中 `exact quote: …` 逐条与 sha 钉住的 source 做**字节级子串验证**。
- 先例：**T021/H02 v87** 拒因 2（S13/S14/S21 用单空格拼接相邻源码行，非精确引用）→
  本工具在该候选上复现出**恰好 3 处 miss**；**H02 v88 修复**以 22/22 全精确过审（"22/22法"）。
- 附带：引用未随附的运行产物（`offline-runs/…`）判 FAIL。先例：**T027/C7#11 v93** 拒因 6。

### C2 插装惰性 lint `engine-wrap-on-load` / `per-frame-adapter-hook` / `api-wrapper-delegate-record` / `load-time-round-keying`
- (a) 加载期主动包装/改写原生引擎函数并经其改状态 → FAIL。先例：**T027 v93** 拒因 1
  （`createWorld` 包装对每个新世界含菜单世界生效）。
- (b) 锚在逐帧/事件泄流点（`S.events.length = 0`、`events.splice(0)`、`renderer.render(` 等）的
  适配器 hook：纯只读克隆 → **WARN**（灰区）；hook 内做 fixture 应用/写状态 → FAIL。
  先例：**T021/H02 v88** 拒因 1 与 **T021/H12 v92** 拒因 2 条款
  *"adapter 不得加 hooks 或逐帧日志"*。
  **分歧先例声明**：**T021/C5#7 trio v82–v85 过审** 明确认可同构的只读有界 S.events 克隆是
  event 证据的唯一合法通道——因此默认 WARN（送审前裁决），`--strict-event-hooks` 升级为 FAIL
  （v88 裁定）；v92 的 tick 因内含 `applyFixture()` 判 FAIL。
- (c) `保存原函数→记录→原样委托` 的 API wrapper（如 v90 `onBallHit`）→ WARN（v88 文本"API wrappers
  remain forbidden" vs v88 修复指令与 v87/v90 审计认可的惰性接触缓冲——分歧灰区）。

### C3 几何/方位源码复算钩子（可扩展规则框架 + 3 条已证规则）
- **GEO-001 舷炮方位 vs 炮弧**：解析 `place()` 预置坐标与源码 `CFG.gunArcDeg`/SHOT `range`，
  复算 `bearingTo` 与两舷 beam 夹角。先例：**T012/H12 v90** 拒因 1——方位 301.5°（评审文 301.4°）
  vs 左舷 270°，31.5° > 30° 炮弧，链弹必然脱靶。
- **GEO-002 断言几何常数 vs 源码**：POST 类断言只对"多行共识的 cyl 装配 z 值"匹配
  （柱=杆+座+帽≥2 行；单行 z 是天线/条纹）。先例：**T021/H12 v92** 拒因 1——桥内
  `POST_Z=4.525`（网边条纹/天线位）vs 源码网柱 cyl 三行 `sz*5.4`。
- **ACQ-003 输入清零油门缺口**：源码含 `keys.up=…=false` 清零簇 + 计划 Enter≥2 次且某移动键
  全程仅按下 1 次。先例：**T017/C6#1 v95** 拒因 1（classifyRace 每场结束 Enter 清键，KeyW 只
  key_down 一次跨 6 次 Enter）。
- 扩展点：`RULE_REGISTRY`（`Rule.applies/evaluate`）；新游戏族按先例新增规则即可。

### C4 证据类覆盖 `kind-event-log-unread` / `per-frame-vs-host-sampler` / `cadence-gaps` 等
- 逐 atom 对照 spec `contract.evidence[].kind` 与 observe_js/sample_observe_js/frame_state_paths 投影。
- **event 类**：源码已导出持久原生事件日志而投影未读 → FAIL。先例：**T151 v74 五票判拒**
  （`window.__arena_state.log = S.log.slice(-40)`，index.html L2702，observe 投影漏读；
  v75 修复=补 `events: s.log || []`）；键名错读类（H02 的 rally/rally_state）同属此检查面。
- **逐帧**：frozen case 含 `逐帧` 且 `sample_interval_ms>0` → FAIL。先例：**T012/H09 v85** 拒因 1
  （50ms 采样器 ≈ 60Hz 下每 3 帧取 1）；v87 过审判别=sample_interval_ms=0+原生 frame_state_paths。
- **每0.1s 连续性**：多动作边界引入未观测间隙 → WARN。先例：**T027 v93** 拒因 5。

### C5 fixture 权限边界 `behavior-override` / `unreachable-state-preset` / `beyond-preset-whitelist`
- case 文本含 `仅预置/只预置/仅前置` 时启用白名单（舰位/朝向/速度/帆档/装弹/堵漏 → 字段映射）。
- `.ai/.brain/.controller` 写 → FAIL。先例：**T012/H12 v90** 拒因 2（`S.ai=null` 越权——任务书所称
  "T092 v90"经核对即此工件 output-minimax2-t012-h12-v90 的 S.ai=null 条款）。
- 负值预置 + 源码生命周期为"初始化 0 且只 `+=`/清 0" → FAIL（不可达前置状态）。先例：
  **T027 v93** 拒因 2（`sp.panicT=-303`；源码 L629 init 0、L718 仅 `+= dt`）。

### C6 图像时刻覆盖 `flight-window-unshot`
- image 类 atom + press 触发后仅 ≤2 个动作且为单一终止长等待 + `sample_interval_ms>0` 且无
  frame_state_paths + 弹道/球类关键词 → FAIL（截图只在动作边界，飞行瞬间必漏拍）。
  先例：**T012/H09 v85** 拒因 2（任务书称 "v86 拒因#2"；工件核对为 duo-v85 评审 issue 2，
  v86 评审已过审）；v87 过审=9 动作网格+原生帧通道（判别条件与 C4 逐帧一致）。

## 回溯验证（deliverable 2，2026-11-16）

9 个首审被拒候选（Q1 表重建自 diagnostic-batch-terminal-adjudication-20261116/candidates.json
的 tonight_rejection_outputs + 各 review-1-parsed.json 逐一只读复核）：

| 候选 | 评审 | 预筛 | 捕获的拒因 |
|---|---|---|---|
| duo-v85/T012/H09 | REJECTED | FAIL | C4 逐帧采样 + C6 图像窗口（拒因 1+2 全中） |
| duo-v87/T012/H12 | REJECTED | NOTE | 未捕获（需吊臂间隙模拟/门控绑定/接触坐标深度——v1 规则外，如实申报） |
| glm-h02-v87/T021/H02 | REJECTED | FAIL | C1 三处非精确引用（拒因 2） |
| glm-h02-v88/T021/H02 | REJECTED | WARN | C2 逐帧克隆 hook（拒因 1；分歧裁定，--strict 升 FAIL） |
| glm-next3-v90/T010/C6#1 | REJECTED | NOTE | 未捕获（驾驶可行性需仿真——v1 规则外） |
| t012-h12-v90/T012/H12 | REJECTED | FAIL | C3/GEO-001 301.5°超弧 + C5 S.ai=null（拒因 1+2） |
| minimax2-next3-v92/T021/H12 | REJECTED | FAIL | C3/GEO-002 网柱4.525vs5.4 + C2 逐帧tick（拒因 1+2 全中） |
| minimax-t027-v93/T027/C7#11 | REJECTED | FAIL | C2 createWorld包装 + C5 panicT=-303 + C1 离线引用（拒因 1+2+6；拒因5 WARN） |
| glm-next3-v95/T017/C6#1 | REJECTED | FAIL | C3/ACQ-003 油门缺口（拒因 1） |

**捕获率：6/9 = 66.7%（≥1 FAIL）；7/9 = 77.8%（含 WARN）。
issue 级：28 条拒因中 11 条 FAIL 级捕获 + 2 条 WARN 级 + 15 条 v1 规则外（申报）。**

过审候选（brief 指定 3 例；"T021 trio v87 的 C5#7"磁盘上无 trio-v87 输出，映射到 trio 血统
最新过审 C5#7＝output-glm-t021-trio-v85，已注明）：

| 候选 | 评审 | 预筛 | 说明 |
|---|---|---|---|
| duo-v87/T012/H09 | APPROVED | NOTE | 零阻断、零警告 |
| trio-v85/T021/C5#7 | APPROVED | WARN | 仅事件克隆灰区 WARN（分歧先例，非阻断） |
| glm-duo-v97/T017/C6#8 | APPROVED | NOTE | 零阻断、零警告 |

**误报率：阻断级(FAIL) 0/3 = 0%；灰区 WARN 1/3（已归档的分歧裁定）。**

规则加验（判票级先例）：T151 v74（五票因 event 证据无原生记录被拒）→ C4 `kind-event-log-unread`
FAIL ✓。

对首审拒绝率的投影：历史 9 拒中 6 例会在送审前被阻断 → 残余拒绝质量 ≈ 70%×3/9 ≈ 23% < 30%。

## 文件
- `prescreen.py` — 预筛器本体（六项检查 + C3 规则框架，纯标准库）
- `backfill_verify.py` — 回溯验证与指标生成（写 `reports/backfill-summary.json`）
- `test_prescreen.py` — 16 例测试（捕获矩阵 + 0 误报断言 + 复算数学校验；pytest 兼容）
- `reports/` — 运行产物（backfill-all.json 全量、backfill-summary.json 指标）

## 已知边界（如实申报）
- 需要仿真才能判定的拒因不在 v1 范围：T010 驾驶失速、T012 v87 吊臂净距、T027 水流熔岩路线。
- 事件克隆 hook 为双先例分歧区：默认 WARN 送审前裁决；两个方向的裁定文都已在 finding 的
  precedent 字段里给出。
- C6 图像时刻规则目前限定弹道/球类事实窗口（先例唯一）；横幅边界类（T027 拒因 4）暂仅由
  C4 cadence WARN 部分覆盖。
