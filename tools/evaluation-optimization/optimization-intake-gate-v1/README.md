# optimization-intake-gate-v1 — P3-2 任务入场可行性门禁

HardBench37 评估协议优化 **P3-2** 交付。设计来源：
`/Users/yuanhang.xiao/Desktop/HardBench37-评估系统质量审核证据与优化方案-20261116.md` 第三部分 P3 第2条
（任务入场可行性门禁缺失：本批代价最贵的几类问题本可以在入场时零成本发现）。

**管线位置（新批次集成顺序，优化文档第三部分）**：
`intake门禁(P3-2，本件) → builder合同(P3-1) → P0-B预筛 → P0-A模板实例化launcher → P1-B限流包装 → P1-A派生actor判票 → P2-C核验 → 批量编排(P3-3)`；级联取证(P3-5)改变第4-6步结构。
即：**intake 在管线最前端**——build/准备任何候选之前，先逐 atom 判"可采/不可采/需协议补救"。

零 API、零凭据、零网络；游戏源码目录只读（仅做 regex 扫描 + sha256 记录）。

## 用法

```bash
cd /Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111

# 单题（atom级精确视图：step-specifications）
python3 -I optimization-intake-gate-v1/intake_check.py \
    --spec step-specifications/T035.json \
    --game  output-glm-t035-c6-11-fixed-v77/T035/C6#11/source \
    --json  out.json

# 单题（503父项视图：specifications，rubric级；有atom分解者自动rollup）
python3 -I optimization-intake-gate-v1/intake_check.py \
    --spec specifications/T010.json --game <游戏source目录>

# 回溯/新批次全量：37题自动发现 spec + 每题 pinned source
python3 -I optimization-intake-gate-v1/intake_check.py --all     # 报告写 reports/

# 测试套（27例：合成单元 + 三真例集成）
python3 -I optimization-intake-gate-v1/test_intake_check.py      # 或 pytest -q
```

退出码：`0`=全部可采；`1`=存在需协议补救；`2`=存在不可采（阻断入场）；`3`=加载错误。

## 检查维度（通道目录 data/channel-catalog.json 驱动 + 源码扫描）

| 维度 | 检查 | 三档判定来源 |
|---|---|---|
| ① event 类 | 原生事件导出通道扫描：**持久日志**（`log: S.log.slice(-40)` 型导出）/ **每步清空**（`S.events.length=0`、drain 型）/ **仅回调槽**（`makeEvents()`+`PEVENTS.onX=`）/ 无 | 持久=可采；清空/仅回调=需补救（目录里有先例补救：只读克隆/镜像插入）；无=需补救+人工复核 |
| ② image 类 | 渲染面存在性（`<canvas>`/`getContext('webgl'/'2d')`/`WebGLRenderer`/`new THREE.`） | 有面=可采；无面=不可采 |
| ③ 逐帧类 | 可插装帧循环点（`requestAnimationFrame(`/`.render(`），且合同文本含逐帧/每帧/连续采样措辞 | 有帧点=可采+注记（须走原生帧通道 `sample_interval_ms=0`，duo-v85 拒例）；无帧点=不可采 |
| ④ 静态 source 类 | 冻结runtime `static_source` 路由 | 直接可采 |
| ⑤ 音频类 | 游戏侧 WebAudio 存在性 + **冻结runtime采集面**（audio∉RUNTIME_KINDS；史上 audio-kind 判票 6/6 全 UNKNOWN） | 游戏侧合成存在≠可采——**audio kind 一律不可采**（目录条目 `audio-analyser-taps` 状态 not_accepted） |
| ⑥ state 类 | `__arena_state`（及 `window.__xxx` 句柄 / `render_game_to_text` 型）导出键解析 vs 合同要求的数据（如"存活缓冲/纹理/程序计数"） | 导出面覆盖=可采；合同要求浏览器级计数而游戏不导出=**不可采**（`webgl-counting-wrapper-collector` 状态 not_accepted，T035/H05 v81 G1-G8） |

辅助维度：`geometry`/`video` kind（冻结runtime `UNSUPPORTED_RUNTIME_KINDS`）→ 需协议补救（目录有先例：C3 静态复算 / T099 合取承载）；`evidence_any_of` 分支择优；rubric 级文本推断（仅判确定性类别：音频/计数措辞，其余默认可采待atom级复核）。

## 通道清单知识库 data/channel-catalog.json

本 session 已实证通道事实的结构化落盘（每条带源码行号证据），供 intake 查询 + 可扩展，同时是优化文档末条"通道清单知识库并入 P0-B C4"的数据源：

- **runtime能力面**：`RUNTIME_KINDS={state,image,hud,console,event}`、`UNSUPPORTED_RUNTIME_KINDS={geometry,video,audio}`（actor-bc-v1/scripts/evidence_routing.py L6-9,92）。
- **游戏通道事实**（5条，各带证据行）：T151 持久日志（L1335/L2639/L2702）；T010 仅回调槽无持久数组（L1774/L1778/L3490）；T021 每步清空+快照无events字段（L354/L2081/L2087-2088）；T035 状态导出无WebGL计数（L2589/L2622/L548）；T100 WebAudio合成存在但kind不可采（L1230/L1234/L1270）。
- **补救条目**（7条，各带先例与status）：`read-only-bounded-event-clone`（trio v82-85过审/灰区）、`read-only-event-mirror-insertion`（T010/C6#1 v87 + H02 blocker option a）、`static-geometry-recompute`（C3）、`conjunction-facet-substitution-video`（T099/H14 PASS×2）、`webgl-counting-wrapper-collector`（**not_accepted**，v81 G1-G8）、`audio-analyser-taps`（**not_accepted**，从未实际采到）。
- **扩展方式**：新批次新游戏族→append `game_channel_facts`/`remediations`/`scan_signatures`，不改已有条目 id；补救被接受后翻 status，intake verdict 随目录自动更新（如计数包装采集器过 G1-G8 验收后 T035/H05 翻为需补救）。

## 回溯验证（deliverable 2，2026-11-16，reports/）

对全部 **37 题**（specifications 503 父项 + step-specifications 1618 原子 × 每题 pinned source）跑一遍：

### 三个已知真例零漏报

| 真例 | 预报 | 依据（零成本入场可见） |
|---|---|---|
| **T035/H05 不可采** | `NOT_ACQUIRABLE`（counter_not_exported）✓ | 合同要求存活缓冲/纹理/程序计数；游戏导出面41键无此数据（L2622 deepFreeze 无计数字段）；补救=计数包装采集器 v81 判 can_enter_formal_collection_now=False（G1-G8） |
| **T010/H02 无 event 通道** | 5/5 原子 `NEEDS_REMEDIATION`（callback_slots_only）✓ | 全部事件仅经 PEVENTS/KEVENTS 回调槽（L1774/L1778），无持久数组，`__arena_state`（L3490 Object.freeze）无事件记录——与 h02-blocker-v87 的 channel_precheck_finding 一致 |
| **T100 音频不可采** | 3/3 audio 原子 `NOT_ACQUIRABLE` ✓ | audio∉RUNTIME_KINDS；归档视频非可听证据（v41 forbidden list）；史上 audio-kind 判票 6/6 全 UNKNOWN（T102/T111）。游戏侧 WebAudio 合成存在（L1230起）但不改变判定 |

### 503 父项可行性分布（specifications 最终 checkpoint 父项；390 有原子分解用最差原子 rollup，113 无分解用文本推断）

| verdict | 父项数 | 占比 |
|---|---|---|
| ACQUIRABLE 可采 | **341** | 67.8% |
| NEEDS_REMEDIATION 需协议补救 | **149** | 29.6% |
| NOT_ACQUIRABLE 不可采 | **13** | 2.6% |

原子级精确视图（step-specifications 1618 原子）：**可采 1038 / 需补救 563 / 不可采 17**。
17 个不可采原子干净分解为两族：**WebGL 计数族 6**（T012/H06、T013/H06、T019/H05×2、T023/H04、T035/H05——与已知真例同构的一整族 GPU 资源泄漏评分点）+ **音频族 11**（T018、T023、T027×4、T100×3、T111、T124）。13 个不可采父项全部由这两族构成。

### 事件通道全景（37 游戏扫描，入场零成本即得）

持久原生日志 3（T009/T151/T165）· 每步清空 9 · 仅回调槽 1（T010）· push未导出 5 · 无识别模式 19（需人工复核/投影补救）。
→ **event 类证据是本批最弱模态**：475 处 event 证据要求中仅 62 原子落在可采通道上（kind 级：event 可采62/需补救410/不可采3）。

### 与历史判票的零误杀验证（2632 张 slot 票只读回填）

| intake verdict | 历史PASS | 历史FAIL | 历史UNKNOWN | 从未获票 |
|---|---|---|---|---|
| ACQUIRABLE (1038原子) | 376 | 74 | 354 | 801 |
| NEEDS_REMEDIATION (563) | 81 | 19 | 163 | 474 |
| **NOT_ACQUIRABLE (17)** | **0** | **0** | 2（T111 creak） | 16 |

**门禁判不可采的 17 原子在全部历史上没有一张 PASS/FAIL 实判**——零误杀；仅有的 2 张票是 UNKNOWN（不可测），与预报一致。历史 550 张 PASS/FAIL 实判的分布：ACQUIRABLE 450（81.8%）/ NEEDS_REMEDIATION 100（18.2%，补救路径历史上确实产出过实判）/ NOT_ACQUIRABLE 0。

### 对新批次能力的量化预测（回答优化文档 P3 验收标准）

- 入场零成本可判：~97% 父项的可行性可即时分档（341 直接可采 + 149 补救路径明确），2.6% 结构性不可采在建任何候选之前拦下——本批这三类问题（T035/H05 诊断两轮 v80/v81 + 3/3 候选预算耗尽、T010/H02 三次语义拒绝+阻断分析、T100 两代 infrastructure 失败）全部为事后中途炸，现在均为入场即报。
- 若本门禁在批次开始时存在：13 个不可采父项不会消耗任何 build/review/capture 预算；149 个需补救父项在 builder 合同（P3-1）里预先带上对应补救条款（事件镜像/只读克隆/静态复算），而不是在 review-1 被拒后重做。

## 文件

- `intake_check.py` — 门禁本体（纯标准库；单题/`--all`回溯/退出码协议）
- `data/channel-catalog.json` — 通道清单知识库（runtime能力面+游戏事实+补救条目+扫描签名，可扩展）
- `test_intake_check.py` — 27 例：五维度合成单元测试 + 目录schema/回归测试 + 三真例真实源码集成 + 回填报告一致性断言
- `reports/backfill-all.json` — 37题逐atom明细（每条finding带 index.html:行号:引文）
- `reports/backfill-summary.json` — 503父项/1618原子分布、blockers、事件通道全景、历史判票相关性

## 已知边界（如实申报）

- **rubric 级文本推断是粗视图**：113 个无原子分解的父项只判确定性类别（音频/计数措辞），其余默认可采——精判以 step-specifications atom 级为准（新批次应先分解后入场）。
- **`no_recognized_event_channel`（19 游戏）与 `persistent_not_exported`（5 游戏）判"需补救+人工复核"**：源码确无已编目模式；这些游戏的事件可能经 state 字段（last_call 类）承载——是否足以满足具体 atom 的 event 证据合同需人工/评审判断，门禁不擅自放行（零漏报优先于零误报）。
- **逐帧类检查只验游戏侧帧点存在性**：宿主侧是否走原生帧通道（`sample_interval_ms=0`）是候选计划质量面，由 P0-B C4 预筛接管（门禁只给注记）。
- **计数缺口检查依赖措辞命中**（存活缓冲/createBuffer−deleteBuffer 等目录签名）：新措辞需扩充 `scan_signatures.counter_requirement_text`；漏命中时该 atom 会按普通 state 类判可采（此时误报方向为漏报，靠 P0-B C4 二道防线）。
- 游戏源码取每题任一 `output-*/TXXX/*/source/`（同题 hash 已核一致）；对 `output-` 目录只读。
