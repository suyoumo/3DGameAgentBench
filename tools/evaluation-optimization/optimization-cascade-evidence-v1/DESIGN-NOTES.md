# P3-5 级联取证 — 实现决策日志（增量落盘）

日期：2026-11-16。设计来源：`/Users/yuanhang.xiao/Desktop/HardBench37-评估系统质量审核证据与优化方案-20261116.md` 第三部分 P3 第5条（级联取证）。
工作根目录：`/Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111`（下文相对路径基于此）。

本文件是增量决策日志（前任教训：不落盘=中断即全丢）。每步实现前先记决策，写完即存。

## D0. 先例数据盘点（2026-11-16 探查确认）

| 先例 | spec证据类（request.json→rubric_specification.detailed_rubrics.rubrics[].atoms[].contract.evidence[].kind） | 历史票 | 历史结局 | 在级联中的角色 |
|---|---|---|---|---|
| T115/H01（output-minimax-t115-h01-sourceproof-v51/） | `["source","state"]`（行为原子） | r1=FAIL(source_proven_missing), r2=FAIL(source_proven_missing)，slots/0001-r1.json、0001-r2.json | 终态FAIL，两票均被宿主接受 | **双FAIL(spm)=第1级终态**的成立先例（行为原子上同样成立） |
| T099/H12（output-minimax-t099-h12-sourceproof-v65/） | `["source","state"]`（行为原子） | r1=FAIL(spm), r2=FAIL(spm) | 终态FAIL | 同上，第二先例 |
| T011/H05 v79（output-step-t011-h05-sourceproof-v79/） | `["state","image"]`（行为原子） | 未到判票：review阶段拒绝（validation-status.json，error=invalid_scene_attempt，5条理由，核心="source-only acquisition fields...reserved for static implementation facts"+"cannot relax the contract's PASS evidence requirements"） | 拒绝 | **行为原子代码包PASS拒收**的先例（代码写了≠玩起来发生） |

## D1. 分类器（cascade/classify.py）【2026-11-16 C1修正版】

- **C1缺陷（匿名系统总审v2抓出，已修）**：原实现把证据类全集当作evidence_contract.py:203的运行时引用集{source,state,event,geometry,image}——错。合同全集=scripts/evidence_routing.py的KNOWN_KINDS。修正后全集派生自冻结evidence_routing常量（tests/test_kind_universe.py逐字节钉扎）：RUNTIME{state,image,hud,console,event} | UNSUPPORTED_RUNTIME{geometry,video,audio} | CODE{code,source}（+legacy "other"占位）。
- 语义映射（依总审指示）：
  - **static** ⇔ kinds非空且 ⊆ CODE_KINDS={source,code}（code是source形态满足者）
  - **behavior** ⇔ kinds ∩ {state,image,hud,console,event,video,audio} ≠ ∅（全部运行时模态——可采与否都要求实机取证才能PASS；video/audio不可采但仍是行为合同）
  - **uncertain** ⇔ 其余：{geometry}、{geometry,source}、空、缺evidence、legacy "other"、未知类（未知类记录在行级unknown_kinds，可见不中止——C1教训：分类器必须能分类它读的语料）
- 全语料冒烟（tests/test_corpus_smoke.py + verification/corpus-smoke-report.json）：specifications/+step-specifications/共74文件、3598原子、零异常、零未知类；kind分布与总审地面真值逐项一致（state 3104/image 2465/source 1232/event 1082/geometry 424/video 71/audio 24）；13个受影响任务（含T099自己的H14 video原子）全部正常分类。
- **uncertain的级联处理**（设计第192行）：门禁上按 behavior 对待（代码包PASS不可终态，FAIL/UNKNOWN路由照常开放）。

## D2. 代码包构造器（cascade/code_package.py）

- 包体=纯代码证据：源码逐字引用（每条带path+sha256+quote，构造时对sha钉扎文件做子串复验——P0-B C1先例）+ 合同文本（target/conditions/input_or_trigger/expected/evidence requirements）+ 判读指令（tests文本）+ 禁令（no browser/no runtime/no hooks，T115 plan.forbidden先例）。
- KB级约束：引用总字节预算（默认24,576B=24KB），超预算构造失败（响亮，不静默截断）。
- 包身份：canonical JSON sha256（package_sha256），双判两票必须引用同一package_sha256（铁律①）。
- 兼容历史格式解析：T115/T099 plan.source_evidence的字符串格式（`path (sha256 XXX), anchor: "quote"`）可解析为结构引用（翻转证明需要从历史票重建包身份）。

## D3. 级联门禁（cascade/gate.py，纯函数核心）

两级职责分离：
1. **选票准入（admit_vote）**——actor层防线：
   - behavior类原子 + 第1级(代码包) + PASS → 拒收，reason_code=`invalid_scene_attempt`，escalate=True（T011/H05 v79先例）。
   - behavior类 + 第1级 + FAIL/UNKNOWN → 准入。
   - static类 + 第1级 + PASS/FAIL/UNKNOWN → 准入。
   - 第2级（实机包）任何票 → 准入（第2级=现行流程，不改动）。
2. **级联裁决（cascade_decide）**——双判合成：
   - 铁律①校验：两票package_id与package_sha256必须一致，否则`invalid_cross_package_pair`（禁跨模态/跨包配对）。
   - 双FAIL且两票failure_basis均为source_proven_missing → `FINAL_FAIL_L1`（T115/T099先例）。
   - 第1级FAIL但failure_basis≠source_proven_missing → 不具终态资格（代码包无runtime观测，普通FAIL不可信）→ 升级。
   - static + 双PASS → `FINAL_PASS_L1`。
   - 双UNKNOWN → `ESCALATE_L2`。
   - 混合（含被拒收票、非spm FAIL、PASS+FAIL等）→ `ESCALATE_L2`。
   - 每个终态裁决带`evidence_package_level`（1或2）——设计第194行代价声明："最终报告须注明判定来自第1/第2级证据包"。

## D4. 升级路由（cascade/route.py）【2026-11-16 C2修正版：双独立lineage】

- **C2缺陷（匿名系统总审v2抓出，已修）**：原设计D7声称"第2级launcher的identity.imports[]以evidence导入承接"——在P0-A身份XOR下不成立（fresh批禁一切导入；frozen-continuation批要求逐字节同plan，而第2级plan必然不同）。**修正语义**：代码包与实机包=两个各自完整的独立取证lineage（各own frozen批/review/plan）；升级=新起一个完整的第2级fresh lineage（实机包从自己的review/capture开始），**不存在任何跨包导入**；两lineage仅由升级记录做**记录级链接**（审计+终报级别归属）。铁律①（同包双判）因每包各自内部双判而天然保持，由gate.py按package_sha256执行，与driver身份机制无关。
- 输入：门禁/裁决的escalate输出；输出：升级记录JSON（action=escalate_level_2、原因码、第1级工件冻结快照、lineage_policy五字段：level_1_lineage/level_2_lineage/cross_package_import=forbidden/record_linkage=audit-only/iron_rule_1=per-package）。
- 第2级=现行实机取证流程（P0-A基线launcher，不改动任何一行）。

## D5. actor层挂载（actor-hook/，recentEvents修正链模式）

- 模式照抄 diagnostic-t009-recentevents-v91-jason/：derive_actor.py（冻结actor-evidence-v61 code-only allowlist逐字节复制+sha钉扎校验，仅atomic_scene.py可写）→ 补丁（纯增量：新增`_cascade_l1_code_package_pass_gap`函数+aggregation循环内4行钩子）→ finalize_identity。
- 钩子点：atomic_scene.py aggregate_atomic循环（:1281 validate_atomic_evidence调用处），scenario（Scene模型：actions/adaptive_policy）与atom（spec dict：contract.evidence[].kind）同时在作用域。
- 代码包场景标记（结构判据）：`not scenario.actions and scenario.adaptive_policy is None`（Plan校验:292保证无actions必有missing_reason=source acquisition；:214排除adaptive）。
- 触发条件（三者同时）：代码包场景 ∧ 原子合同证据类∩{state,event,image}≠∅ ∧ check.status=="PASS" → InvalidAttempt("invalid_scene_attempt: ...")。
- 零回归论证：钩子只在"代码包场景+PASS"触发；冻结actor现有全部测试用例中不存在该组合（现有PASS场景均有actions或adaptive），故行为零改变；另以全量atomic测试套计数+运行双验证。

## D6. 验证设计

1. **翻转证明（tests/test_flip_proof.py + verification/flip-proof-report.json）**：
   - T115/H01 r1+r2（FAIL/FAIL spm）重放新门禁 → 准入+FINAL_FAIL_L1 = 历史结局（FAIL终态）。✓方向一致
   - T099/H12 同上。✓
   - T011/H05 v79：以其plan（代码包）+ spec（{state,image}行为原子）构造"若判票为PASS"的模拟票 → 新门禁拒收invalid_scene_attempt+escalate = 历史结局（invalid_scene_attempt拒绝）。✓方向一致
   - 反向翻转 sanity：若把T115票改成PASS → 新门禁拒收（历史无此票，证明门禁确实收紧）。
2. **零回归（verification/zero-regression-*.json）**：派生actor vs 冻结base的全量atomic测试套（12个test_atomic*.py）collect-only计数一致 + 实跑计数一致；gate-fix测试（新增）单独绿。
3. **端到端离线演练（drills/）**：静态原子模拟包（{source}）+ 行为原子模拟包（{source,state}）各走：分类→构造→双判准入→裁决→（升级路由）全程离线，产物落盘。

## D7. 与P0-A基线launcher的衔接（README记录）【2026-11-16 C2修正版】

优化文档第20行管线：…→③P0-B预筛→④P0-A模板实例化launcher→⑤P1-B限流包装→⑥P1-A派生actor判票→…。"级联取证(P3-5)改变第4-6步结构（代码包先行）"：
- 第4步实例化时：级联分类器先跑（读spec），产出逐原子级联计划（哪些原子第1级代码包先行、哪些直接第2级）。
- 第4-5步之间：代码包构造器产出第1级包（KB级），判票走⑥的派生actor（含本门禁补丁），双判合成按本gate。
- 终态（FINAL_*_L1）父项跳过capture（第2级）；升级父项按现行P0-A流程原样走（实机capture+判票，零改动）。
- 身份衔接（C2修正）：**两包=两个独立完整lineage**。第1级代码包自身是一个完整driver运行（T115式，own frozen批+frozen-parent）；升级后第2级是**新起的fresh批**（own review/capture），不导入第1级任何回执——P0-A身份XOR（fresh禁导入/frozen逐字节续接）不被触碰。升级记录只做记录级链接（审计+终报级别归属），不进driver身份机制。

## D8. 匿名系统总审v2两修记录（2026-11-16，diagnostic-anonymous-system-review-v2/report.json）

- **C1（高危）分类器全集取错** → 已修（见D1）：全集=evidence_routing.KNOWN_KINDS（含video/audio/code/hud/console），video/audio映射行为类（必须实机取证）、code映射source形态满足；全74 spec/3598原子冒烟零异常（verification/corpus-smoke-report.json，kind分布与总审地面真值逐项一致）；actor门禁的kind集同步扩为全部运行时模态（见D5修订）。
- **C2（高危）升级身份机制与P0-A XOR矛盾** → 已修（见D4/D7）：删除identity.imports[]承接；双独立lineage语义写入route.py（lineage_policy）与测试（test_route.py::test_lineage_policy_is_dual_independent_no_cross_import）。
- 两修后全套验证重跑：见verification/（flip-proof-report、zero-regression-report、corpus-smoke-report）与tests/全套计数。

## D9. 已知分歧记录：冻结基座 action_timing 的 evidence_any_of 并集语义（P6，2026-11-17）

匿名代码审 v8a 发现「cascade 与 intake 对 evidence_any_of 语义相反」。核实结论：

- **判分侧（canonical）**：`evidence_routing.selected_obligations` 与 `evidence_contract` 均为「common 逐项 AND + 任选一条完整路线」（OR-across-routes，`evidence_route` 只能选一条）。
- **intake 侧**：`intake_check.evaluate_atom` 逐分支评估 `common | route`，同为单一路线语义 ✅。
- **分歧点**：冻结基座 `app/services/action_timing.py`（action_response_contract_gap）以**全路线并集**授权 `{"state","event"}`（及 pending 的 source）。当 state 与 event 分属不同可选路线且 common 不全含时，并集授权通过，但任何单一冻结路线都不完整——判分时绑定必然半非法（一半证据永远不在所选路线上）。

**处置决策（基座冻结不破）**：
1. 基座 actor-evidence-v61 的 action_timing.py **保持字节不动**（生产 actor-merged-v1 指纹链不作废）。
2. 在 **intake gate 原子级评估**加显式形状检查（P6 修复）：`temporal_mode=response_delay` 且无任何 `common|route` 同时含 `{state,event}` → `NEEDS_REMEDIATION`（result=timing_route_split），入场即要求作者把两类证据并入 common 或同一完整路线。回归测试 3 个（分裂拦截/合并放行/非时序不误伤），test_intake_check.py 30/30。
3. 非时序原子的分路线形状（如「state 导出或 event 日志二选一」）是合法 OR 取证模式，不受此检查影响。

**历史数据影响评估**：当前 37 题已冻结 spec 中，时序原子（response_delay）的 state+event 均在 common（schema.py 直接作者路径生成 common 含两类），分裂形状仅可能出自手写合同错误路径；本次修复只影响新批次入场，不改写任何已有判定。
