# Builder 合同 v2 文本（P3-1）

- 注入点: `app/services/scene_harness.py` 的 `BUILD_PROMPT` 常量末段之后（单 hunk 纯增量）
- 精确注入字节: `builder_contract_v2.txt`（ASCII、英文、随既有 prompt 语言）
- 机器校验标记: 每条以 `Clause <n> (` 开头，标题行含 `BUILDER CONTRACT v2`

## 条款 ↔ 夜间教训 ↔ 先例 ↔ P0-B 检查对照

| 条款 | 任务书夜间教训 | 历史 first-review 拒绝先例（本 session） | P0-B 预筛检查 |
|---|---|---|---|
| Clause 1 exact-substring citations | 全部 source_evidence 引文必须是源码精确子串（逐条可校验） | T021/H02 v87 拒因2：S13/S14/S21 单空格拼接相邻行（3 处 miss）；修复先例 H02 v88 = 22/22 全精确 | C1 `quote-not-exact` |
| Clause 2 lazy instrumentation | 插装必须惰性（禁 createWorld 式主动包装/逐帧钩子/写被测状态） | T027/C7#11 v93 拒因1（createWorld 包装对菜单世界也生效）；T021/H12 v92 拒因2（逐帧 tick 内含 applyFixture）；T021/H02 v88 拒因1（逐帧 S.events 克隆，分歧灰区） | C2 `engine-wrap-on-load` / `per-frame-adapter-hook` |
| Clause 3 geometry recomputed from source | 空间关系场景必须按源码复算几何（方位/弧度/可达性） | T012/H12 v90 拒因1（方位 301.5° > 30° 炮弧）；T021/H12 v92 拒因1（桥内 POST_Z=4.525 vs 源码网柱 sz*5.4）；T017/C6#1 v95 拒因1（Enter 清键簇 + KeyW 单次按下跨 6 次 Enter） | C3 GEO-001/GEO-002/ACQ-003 |
| Clause 4 evidence-kind projection per atom | 逐 atom 对照 spec 的 evidence kinds 设计 observe_js 投影（event 类必须有可读原生导出） | T151 v74 五票判拒（`window.__arena_state.log = S.log.slice(-40)` 存在而 observe 漏读）；H02 ready_js 键名 rally/rally_state 错读；T012/H09 v85 拒因1（50ms 采样冒充逐帧义务） | C4 `kind-event-log-unread` / `per-frame-vs-host-sampler` |
| Clause 5 fixture permissions | fixture 仅限 case 文本许可的预设项，不写被测结果 | T012/H12 v90 拒因2（`S.ai=null` 越权白名单外）；T027 v93 拒因2（`sp.panicT=-303`，源码 init 0 只 `+= dt`） | C5 `behavior-override` / `unreachable-state-preset` / `beyond-preset-whitelist` |
| Clause 6 screenshot windows | 截图动作必须覆盖关键事实窗口 | T012/H09 v85 拒因2（弹道飞行窗口仅两动作+终止长等待必漏拍）；H02 v87 落点覆盖不足 | C6 `flight-window-unshot` |

## 设计要点（为什么这样写）

1. **不加新宿主门禁**：合同是 prompt 侧义务；宿主侧机械强制由 P0-B 预筛器承担
   （本目录 `prescreen_gate.py` 级联），两侧一一对应（上表第 4 列）。
2. **每条都写成 builder 可执行的动作**（"recompute and encode the numbers"、
   "count the key presses the route actually survives"），不是抽象原则——夜间教训
   的共同根因是 builder 知道原则但不知道具体校验动作。
3. **分歧灰区如实处理**：Clause 2 允许"reading an existing native log in a bounded
   way ... only when the game already exports it"——对应 trio v82-v85 过审先例与
   v88 裁定的分歧区，不单方面站队（P0-B C2 同口径默认 WARN）。
4. **与既有 BUILD_PROMPT 不冲突**：原文本已有 "Do not replace functions, install
   hooks..." 等总则；合同是对同一原则的失败模式具体化 + 自检义务，不放松也不
   收紧评分语义（末段明示 "add no scoring requirement and change no frozen
   contract"）。
5. **自检段**（"Self-check before returning"）：P0-B night_lesson_self_check 模式
   的 prompt 侧移植——builder 在返回前对六条自检，预筛在送审前机械复核，双层。
