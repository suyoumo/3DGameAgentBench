# HardBench37 评估系统质量审核证据与优化方案

- 写作时间：2026-11-16 12:30 JST；**五件套完成更新：2026-11-16 13:00 JST**
- 写作目的：向后续执行优化的 agent 提供完整审核证据、依据论证与可执行优化方案
- 证据基线：本session（2026-11-15 02:39 → 2026-11-16 12:00，约34小时）约30次正式运行、~25个launcher构建、~20次独立审核
- 工作根目录：`/Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111`（下文相对路径均基于此）
- 当前进度：466/503终态（353完成+113已审查结论收口）、活跃37
- 核心结论：**证据完整性/反篡改性=强（零混票、零污染）；工程可复用性=最大短板（克隆缺陷率~25%）；分诊"零票=便宜"假设已证伪（首审拒绝率~67-70%）**

## B3/视频策略最终裁决（2026-11-16 17:20 用户再次否决选择性方案）

用户裁决：**全模型默认录制视频，不做选择性开关**。理由：视频是对每个模型做得不好的地方、判分准不准的校验和审核方式——全部保留比只保留基准三模型更有审计价值。选择性方案（gpt6astra/opus5.5/opus5开其余关）已产出但不部署；optimization-video-policy-v1/保留为归档不进PR。v3审核B3（全关）与本选择性方案均被否决，最终方案=维持现状全开。

## B3 提案裁决（2026-11-16 16:40 用户否决）

第三轮匿名审核B3（record_video默认关）**用户裁决：不采纳，保留视频**。理由：raw video虽经合同确认判票永不消费，但它是可疑判票人工复查的取证回放通道——与系统证据优先哲学一致；10-30%采集墙钟节省不值得损失审计回溯能力。B3从排期移除。

## ★★ P3 第一批执行结果（2026-11-16 15:40 全部交付+独立验收 PASS 3/3）

| 件 | 交付物 | 验收 |
|---|---|---|
| P3-5 级联取证（用户提案） | optimization-cascade-evidence-v1/（classify/code_package/gate/route+actor-cascade-v1[f03db7de]；含总审C2类全集+C4身份两修） | ✅ PASS（审核独立重跑3598原子冒烟零异常+imports[]确不存在+翻转4/4+86/86） |
| P3-1 builder合同+预筛级联 | optimization-builder-contract-v1/（actor-bc-v1[4b80b4c2]单hunk+63行+prescreen_gate挂invoke seam；回溯投影6/9前置阻断、残余拒率~16%） | ✅ PASS（R1-R7全过；链1链2同常量继承核验；门零发送+repair_feedback走既有通道；全量12例重跑复现） |
| P3-2 intake门禁 | optimization-intake-gate-v1/（intake_check.py六维度+channel-catalog.json[5游戏事实+7补救]；回溯503父项=341可采/149需补救/13不可采；零误杀2632票回填） | ✅ PASS（三真例独立重跑+1618原子×历史票交叉表逐格一致+27/27） |

**新批次证据获取层重构完成（离线验证）**：intake门禁→builder合同→预筛→代码包级联→实机取证（仅升级父项）→双判。全部离线验收通过；实战暴露=0（匿名总审B节开口仍在，待实战验证批次）。

## ★ 五件套执行结果（2026-11-16 13:00 全部交付+独立验收 PASS 5/5）

| 件 | 交付物 | 自验 | 独立验收 |
|---|---|---|---|
| P0-A 共享launcher基线 | optimization-launcher-baseline-v1/（launch_template.py 61KB参数化+8组件+六类历史缺陷真实布局负向复现+真实路径测试模板） | 20/20 | PASS（diagnostic-optimization-p0a-independent-carson/，负向复现对原始源码逐字核实） |
| P0-B 候选预筛器 | optimization-candidate-prescreener-v1/（prescreen.py 六项检查C1-C6+回溯验证器） | 16/16；捕获6/9阻断级+0/3误报 | PASS（验收方全精度复算GEO规则+12 ground truth逐份复核；泛化边界：C1/C2/C4可整体迁移、C3/C5/C6先例有界需新批增补） |
| P1-A 判票prompt证据类强化 | optimization-prompt-evidence-v1/（actor-pe-v1派生+单hunk纯增量+翻转证明） | 29/29翻转+352/352+137/137零回归 | PASS（R1-R7全过，独立diff逐字节+4历史票重映射） |
| P1-B 限流自适应包装器 | optimization-adaptive-throttle-v1/（四类错误→策略表+ShrinkableSemaphore+恢复点） | 37/37双解释器 | PASS（策略与实证wire逐字对齐+审核方独立探针复验） |
| P2-C 跨runner配置核验 | optimization-config-verifier-v1/（verify_configs.py六项核验+期望矩阵+P2B补强规格） | 248 workspace/32873 invocations自验，正式输出零新warn | PASS（混合血统修复行为验证+P2B数字独立复算：实际覆盖99.92%>声称99.86%，偏差方向保守） |

**集成建议**（新批次管线组装顺序）：intake门禁(P3-2)→builder合同(P3-1)→P0-B预筛→P0-A模板实例化launcher→P1-B限流包装（挂在P0-A的send gate扩展点）→P1-A派生actor判票→P2-C核验（收尾审计）→批量编排(P3-3)串全链。级联取证(P3-5)改变第4-6步结构（代码包先行）。



---

## 第一部分：质量审计发现（每条含证据路径与合理性论证）

### Q1. 遗留候选质量差——"零票传输失败=便宜快赢"假设证伪 【严重度：高】

**现象**：分诊tier1中"从未通过review的候选"首审拒绝率极高。

**证据（本session 9例首审拒绝，每例的完整拒绝理由在其validation-status.json）**：
| 父项 | 输出路径 | 拒绝要点 |
|---|---|---|
| T012/C5#11 | output-minimax-step-recovery-pool-2-v11b | 9项物理/几何实质问题（v85审计F3复核） |
| T016/H07 | output-minimax-step-recovery-pool-2-v11b | 网顶物理不可达+双试验被缩一 |
| T010/C6#1 | output-glm-next3-v90/T010/C6#1 | Scripted drive 必然 stall |
| T010/H02 | （glm批次排除记录 h02-blocker-v87.json） | 2次语义拒绝+无可读事件通道 |
| T012/H12 | output-minimax2-t012-duo-v87 与 v90（两次） | v87三条/bare-sail绑定+几何+S.ai越权 |
| T021/H12 | output-minimax2-next3-v92/T021/H12 | 网柱几何误认+违禁逐帧日志 |
| T027/C7#11 | output-minimax-t027-c7-11-v93/T027/C7#11 | createWorld包装=主动补丁非惰性观察者 |
| T017/C6#1 | output-glm-next3-v95/T017/C6#1 | Fatal throttle gap at race transition |
| T019/C7#5 | output-glm-c7x5-v98/T019/C7#5 | boss-phase场景问题 |

**根因**：这些父项历史上build/传输先死，**候选从未见审**，潜在语义缺陷被基础设施失败掩盖。分诊（diagnostic-triage-remaining-157-poincare/queue.json）按"零票+传输类失败"归为tier1便宜项，假设错误。

**为什么是问题**：每项实际成本=1次review调用+一轮处方修复准备（30-60分钟agent工作）+1次重审，而非预期的"直接跑完"。93个历史同类项在批量收口中已按"已审查结论"终态处理（diagnostic-batch-terminal-adjudication-20261116/main-ruling.json），但若未来重开此类，需按真实成本规划。

**合理性论证**：9/12本session首审被拒（75%），加上历史≥2拒的93项，统计上显著。反例：过审候选的恢复链（T023、T009、T012/H09）成功率100%（3/3）——**分界线就在"候选是否通过过review"**。

### Q2. Launcher克隆缺陷率~25%且同类复发 【严重度：高——优化P0目标】

**现象**：~25个launcher构建中6-7个有缺陷，全部在启动后被门禁/运行时拦截（损失≈0次API调用，但每次浪费30-60分钟准备+审核周期）。**同类缺陷在不同agent的克隆中反复出现**。

**证据（按缺陷类型）**：
1. **调用类型盲guard ×2**：
   - GLM v83：preparation-glm-t021-trio-v83-poincare/launch_main_once.py:437（要求所有调用timeout==1200，adaptive decision用120）
   - T092 v94：preparation-minimax-t092-c10-1-v94-poincare/launch_main_once.py:285（同型）
   - 修复先例（未被带入克隆）：preparation-glm-t021-trio-v84-poincare（按调用类型分化guard）
2. **frozen-parent身份死锁 ×3**：
   - duo v88（"Acquisition reuse receipt changed"）
   - T092 v95（"Frozen parent changed"，死点=冻结driver run_artifact_validation.py:1326身份等式）
   - C6#8 v98（同上，单父项manifest与duo批次身份不符）
   - 修复先例（有效但未被带入）：GLM v89（逐字节复用原批manifest/registry）、T092 v96（同）、T092 v97三重实证续接不可行（scene-continuation-research-v97.json）
3. **槽文件计数错误 ×1**：T012 duo v86 line 331（预期atom-case数1、实际每case×2repeat=2文件）
4. **验收sha不匹配 ×2**：T012 duo v85首次（import时manifest未生成sha=None）；GLM duo v87 F2重钉链后模板未同步

**根因**：**每个准备agent从各自找到的旧版本克隆，修复没有进入共享基线**。GLM侧与MiniMax侧各自重复踩坑。

**为什么是问题**：每次缺陷=一次"准备→审核→启动→秒败→诊断→再准备"循环（60-120分钟）。34小时中约6-8小时耗在这类可预防循环上。

**合理性论证**：缺陷全部是"已有修复先例但克隆源过旧"——纯工程债，非新问题。真实路径测试（见Q3）在T092 v96/v97、T009 v93加入后，**同类缺陷再未漏过**——证明可防。

### Q3. 离线测试普遍缺"真实路径"覆盖 【严重度：高——与Q2同根】

**现象**：5+次失败发生在全套测试绿灯之后。

**证据**：
- duo v88死锁：45项测试全绿→启动1.9秒死
- T092 v94盲guard：20项全绿→首adaptive派发死
- T092 v95身份死锁：21项全绿→预发送死
- C6#8 v98身份死锁：30项全绿→3票重验后死

**事后补的真实路径测试（每次都拦住了历史缺陷）**：
- T092 v96：test_realpath_first_adaptive.py（真frozen driver走到首个acquire派发，49秒）
- T092 v97：test_realpath_continuation.py（对真driver复现拒绝=可执行负向证明）
- T009 v93/v94：真实路径测试走到judgment派发点

**根因**：mock型测试验证launcher自身逻辑，不验证"launcher×冻结driver×导入布局"的组合身份/签名。身份检查发生在driver内部（run_artifact_validation.py:1326、verify_capture_receipt），只有真driver能执行。

### Q4. 模型侧引用方差造成判票浪费 【严重度：中——优化P1目标】

**现象**：判票Prompt未硬性列举必引证据类，模型按倾向引用，部分槽位单掷失败率30-50%。

**证据**：
- T151 v76：0001-r2缺state类、0003-r2引driver-input冒充event（同为模型侧、两种不同遗漏）；v78重掷即过
- T009 v93/v94：r1两掷分别"缺state"/"只引event"（往返摆动）；r2与第3掷一次引全即过
- 修复成本：每掷1次调用+一轮12分钟准备克隆

**为什么是问题**：纯浪费——证据都在，模型只是没引全。T009三掷边界、T151多轮共消耗~8次多余调用+4轮准备。

### Q5. Provider配额/限流特性未建模 【严重度：中——优化P1目标】

**证据**：
- GLM账户级1302/429（duo v87：并发8风暴）；1308五小时窗口（v89七连拒、两个准备agent死亡，窗口重置前全停）
- MiniMax大包（~30MB）服务窗口波动（T151 v75四票1200秒0字节→v76五票52-55秒→v77又0字节）
- **小探针（1.3秒HTTP200）不能预测大包成功率**——多次实证

### Q6. 证据门禁体系本身有效（正面发现，应保持）

**证据**：
- review拦下9个潜在缺陷候选（Q1表）；宿主校验拦下全部不合格票（Q4的拒收全部正确）
- 门禁修正走完整链且被实战验证：recentEvents修正（diagnostic-t009-recentevents-v91-jason/，翻转证明+352/352零回归+独立审）→T009三掷16/16闭环
- 零混票/零污染：~30次运行全部有ledger审计背书；T082 v80的测试污染被autouse守卫类根除后未再发
- 边界纪律兑现：H02六审封存、T009三掷、T092最后机会——全部预登记机读、事后守约

---

## 第二部分：效率审计发现

| 指标 | session初 | session末 | 证据 |
|---|---|---|---|
| 准备周期 | 1.5-2h（全量） | 克隆20-40min；机械拆分10-20min；单掷件12min | T009 v95、T027 v93、GLM duo v96 |
| 审核周期 | 30-60min全量 | 快审5-15min（按克隆/拆分/门禁修正分层） | ~20次快审记录 |
| 恢复成本 | 整父项重跑 | 证据/票字节导入，只补缺失 | T009终掷=1调用；T023=10槽 |
| 路由利用 | 串行单路由 | 双路由并行+每账户单run+并发实测校准（8→4→2） | v90并发2无限流成功 |
| 深尾处理 | 逐个修 | 批量"已审查结论"终态（113项一轮收口） | main-ruling.json |

**仍低效项**：每父项独立agent准备（无共享基线）；身份链手工艺；无候选静态预筛；限流无自适应；无实时看板。

---

## 第三部分：优化方案（给执行agent的可执行指引）

### P0-A：共享hardened launcher基线模板

**目标**：消除克隆缺陷复发（Q2/Q3）。

**实现指引**：
1. 以最成熟的两个launcher为蓝本合并：`preparation-minimax-t092-c10-1-v97-poincare/launch_main_once.py`（含：冻结批复用v89模式、review字节导入、按调用类型分化guard、参数env钉扎、真实路径测试）与 `preparation-glm-next3-v90-poincare/launch_main_once.py`（含：嵌套retry session、send gate信号量、225文件导入）
2. 固化必含组件（每个都有已审先例）：
   - 按调用类型guard（先例v84/v95：acquire=decision_timeout_s钉死、review/judgment=1200）
   - 身份策略二选一且不可混：fresh批（不导入任何回执）或冻结批逐字节续接（先例v89/v96）
   - 槽文件计数=scenarios×atomic_checks×2（先例T012 v87三层集合等价）
   - acceptance与材料sha同步生成（模板在材料构建后生成，先例duo v87 F2教训）
   - 参数env钉扎（先例T092 v97）
   - send gate Semaphore（并发可配）
3. **强制附件：真实路径测试模板**（真frozen driver走到首个判票/acquire派发点+对历史死锁布局的负向复现；先例test_realpath_first_adaptive.py、test_realpath_continuation.py）
4. 验收：对全部6类历史缺陷（Q2清单）各做一个负向复现测试通过；基线自身经一次独立审

### P0-B：候选静态预筛器（零API）

**目标**：把首审拒绝率从~70%压到<30%（Q1）。

**实现指引**：一个离线脚本（参考preparation流程中的night_lesson_self_check模式，如preparation-minimax-next3-v87-poincare/02-contract-channel-precheck.json），对候选做6项自动检查，输出PASS/FAIL+具体行：
1. 引用精确子串校验：候选全部source_evidence引文对游戏源码逐条子串验证（先例：H02 v88的D2修复22/22验证法、T012/H09 v86拒因#1）
2. 插装惰性lint：检测createWorld式主动包装/逐帧钩子/写状态（先例：T027 v93拒因、T021/H02 v88拒因#2——"adapter不得加hooks或逐帧日志"）
3. 几何/方位源码复算：对涉及空间关系的场景，按源码复算可达性（先例：T012/H12 v90拒因——方位301.4°超30°炮弧）
4. 证据类覆盖：逐atom对照spec的evidence kinds vs observe_js投影可读键（先例：T151 v75根因、H02 ready_js键名错）
5. fixture权限边界：预设仅限case文本许可项，不写被测结果（先例：T092 v90的S.ai=null被拒——越权清单外）
6. 图像时刻覆盖：截图动作是否覆盖关键事实窗口（先例：T012/H09 v86拒因#2、H02 v87落点覆盖）

### P1-A：判票Prompt证据类强制清单（需actor修正链）

**实现指引**：这是冻结actor变更，走完整链（先例：recentEvents修正 diagnostic-t009-recentevents-v91-jason/ 的五步：隔离actor派生→修正→翻转证明→零回归352/352→独立审）。修改判票Prompt：在每atom的判票指令中**显式枚举该atom合同要求的evidence kinds**并声明"PASS票必须逐类引用至少一条"。验收：T151/T009历史失败槽的prompt重放中引用完整率100%。

### P1-B：限流自适应包装器

**实现指引**：在launcher的invoke层（已有send gate位置）加：429/1302/1308识别→指数退避（30s/2min/10min）→并发自动减半→1308类窗口暂停并落盘恢复点。参考v90的嵌套session恢复语义（配额重置后增量续跑已验证）。

### P3：新批次泛化能力【用户2026-11-16指定新增验收标准：新一批准出题目（~30-50题）到来时能否低成本高质量完成评估】

**逐件泛化能力评估（现有五件）**：
| 优化件 | 泛化性 | 说明 |
|---|---|---|
| P0-A launcher基线 | ✅ 完全泛化 | 任务无关模板+profile注入 |
| P0-B 预筛器 | ⚠️ 部分 | 6项检查中引用子串/证据类覆盖/fixture权限/图像时刻/插装惰性是通用的；几何复算规则是游戏特定的——必须数据驱动（读spec+源码派生）而非硬编码 |
| P1-A prompt强化 | ✅ 完全泛化 | 从spec的evidence kinds派生，任务无关 |
| P1-B 限流包装器 | ✅ 完全泛化 | provider行为驱动 |
| P2-C 配置核验 | ✅ 完全泛化 | 记录schema驱动 |

**新批次特有的四个缺口（本批37题没暴露或不充分的）**：
1. **构建阶段未优化（最大缺口）**：本批痛苦几乎全在"恢复既有候选"，新批次从零build——9类首审拒因同样可能被builder生成出来。需要：**Builder prompt合同v2**——把六条夜间教训（引用精确子串/插装惰性/几何源码复算/证据类覆盖/fixture权限/图像时刻）写进builder的系统指令，让候选"生而合规"；P0-B预筛器必须同时跑在builder输出上（目前设计只跑恢复候选）。
2. **任务入场可行性门禁缺失**：本批代价最贵的几类问题（T035/H05合同要求游戏不暴露的buffer计数、T010/H02无事件导出通道、T100音频模态不可采）本可以在入场时零成本发现。需要：**intake可行性检查器**（零API）——逐atom对照spec的evidence kinds vs 游戏源码可读导出通道，build之前就判"该atom可采/不可采/需协议补救"，避免中途才发现结构性不可行。
3. **批量编排自动化**：本批每父项都需要agent准备+MAIN签收——新批次50题×~14父项=700父项不可能逐个手工。需要：**batch runbook**（队列→P0-A模板实例化→P0-B预筛→review→capture→judge→审计的自动循环），MAIN只处理异常与抽样签收。
4. **预筛器学习环**：新题目会带来新缺陷类。需要：每次review拒绝→自动生成"新规则候选"进入预筛器规则库（人工批准后生效），使首审拒绝率随批次持续下降。

5. **级联取证（P3-5，用户2026-11-16指定）**：代码可确定的评分点不做视觉实机取证，但所有评分点仍双判。设计（基于本session实证）：
   - 两铁律：①同一证据包内双判（禁跨模态配对）；②级联在证据包层面。
   - 三级流程：第1级代码包双判（无浏览器/截图，包体KB级）→双FAIL(source_proven_missing)=终态[T115/H01、T099/H12先例]；双UNKNOWN/混合=升级；双PASS时静态合同原子(spec证据类={source})=终态、行为合同原子(含image/event/state)=**代码包PASS仅弱证据自动升级**[T011/H05 v79被拒先例：代码写了≠玩起来发生]。第2级=现行实机取证双判。
   - 宿主门禁防线：行为类原子的代码包选票只接受FAIL/UNKNOWN，代码包PASS一律拒收并触发升级。
   - 分类器零新造成本：spec冻结evidence kinds即标签；不确定的原子由级联自然处理（先代码、判不出升级）。
   - 预期：capture失败面缩~40%+（锁屏/时钟/限流/adaptive只暴露给升级父项）、30MB传输问题基本消失、FAIL方向大部分第1级终结。
   - 代价声明：行为类PASS不变快（刻意：代码证明不了行为）；最终报告须注明判定来自第1/第2级证据包。

**P3 最终排期（2026-11-16 13:30 依匿名审核 diagnostic-anonymous-review-ten-proposals/ 修正）**：
- 第一批（直接开工）：P3-5 级联取证（用户提案，包级升级不破身份链，匿名审核未覆盖但风险模式已规避）＋ #3 预筛级联并入 P3-1 builder 合同流程（预筛PASS才进review）＋ P3-2 intake 门禁——三者合计构成新批次"证据获取层"重构。
- 第二批（前置条件达成后）：P3-3 批量编排（含 #8 批量签收，条件=P0-A基线经一次实战父项验证）；#6 拒绝自动修补（限C1/C4机械类白名单+人工签收，F2类summary修正不自动化）；#1 判票分组（条件=v79修复包的P1域18个external-regression失败清零；收益按实测1.8×重报，不按2-4×）。
- 搁置（证据反对）：#2 共享采集、#4 采集内流水线、#7 混合对第三票（属评分协议变更）、#9 浏览器池。
- 收益存疑待数据：#5 经验路由（需先积累GLM大包样本）；#10 投影缓存的合法变体（原生通道清单知识库）并入P0-B C4扩展。
- 杠杆排序采纳匿名审核修正：质量杠杆(builder合同/intake/预筛) > 工程杠杆(P0-A基线/P1-B限流) > 流程杠杆(级联取证/分组)。共同红线：任何优化不得以打破整父项身份链为代价。
- 首审通过率：~30%（仅P0-B）→ **目标>70%**（+builder合同+intake门禁）
- 单父项平均周期：~2-4h（本批含失败循环）→ **目标30-60min**（模板实例化+预筛前置）
- 人工监督：本批每父项MAIN签收 → **目标异常驱动**（预筛FAIL/review拒/混合对才升级人工）
- 证据质量：保持本批标准（双判+宿主校验+零混票全部继承——这些与题目无关）

### P2-A：实时看板（审计刷新自动化+终态口径仪表盘）

### P2-B：记录补强（明文base_url、逐调用prompt_sha256、统一UTC时间戳）

### P2-C：跨workspace judge配置核验工具【用户2026-11-16指定新增】

**目标**：多runner场景（如50题×5人×5模型）下，自动化判定各家judge配置是否正确、是否互相一致。

**实现指引**：
1. 输入：N个workspace根目录列表 + 期望配置矩阵（模型名/端点/参数集/评估器指纹/spec版本）
2. 遍历各workspace全部invocations/manifests/frozen-parents，逐runner×逐task×逐调用输出偏差报告，核验六项：①请求模型名vs服务端回显模型名（api-response.json的model字段）②endpoint_sha256跨runner一致 ③参数实发集（reasoning_effort/max_output_tokens/thinking/temperature）④evaluator指纹（同题同版本judge harness）⑤同一父项r1/r2配置同质性 ⑥spec_sha256（同题同版本题面）
3. 自验：对当前workspace（hardbench35-final-20261111）跨GLM/MiniMax/Step三血统跑一遍自测——应正确识别合法差异（不同模型不同端点）与真实偏差
4. 配套输出P2-B三项记录补强的patch规格（不动冻结actor，只做规格+可选的非冻结仪表）

---

## 第四部分：多runner多model场景的judge配置核验能力（回答：50题×5人×5模型，能否从记录判断各家judge配置是否正确）

### 现有记录盘点（每次调用已记录的配置字段）

每个invocation目录（invocations/<uuid>/）记录：`model`（请求模型名）、`api-response.json`的`model`字段（**服务端回显的实际模型**，如actual_model=glm-5.3-flashx）、`endpoint_sha256`、`reasoning_effort`、`temperature`（含not_sent状态）、`max_output_tokens`、`request_parameters.sent`（thinking类型/effort/stream等实发字段集）。manifest记录：harness、base_url、timeout、concurrency、token_budgets、max_attempts。frozen-parent记录：spec_sha256、evaluator指纹。launch-state/ledger记录：每次调用的harness+timeout绑定。

### 可以核验的（现有记录已足够）
1. **请求模型名 vs 服务端回显模型名**一致性（防挂羊头卖狗肉）
2. **端点**一致性（endpoint_sha256跨runner比对）
3. **参数集**一致性（reasoning effort/max_tokens/thinking类型/temperature是否发送及取值）
4. **评估器代码版本**一致性（evaluator指纹——同一题不同runner是否用同一版judge harness）
5. **同一父项双判的配置同质性**（r1/r2两次invocation的上述字段必须一致——防同票不同配）
6. **spec版本**一致性（frozen-parent的spec_sha256——5人跑的同一题是否同一版题面）

### 缺口（当前无法直接核验，需补）
1. **无跨工作区统一登记**：所有记录在各runner自己的输出树里，需一个聚合校验器遍历5个workspace比对（工具不存在——建议实现，输入=N个workspace根目录+期望配置矩阵，输出=逐runner×逐题×逐调用的偏差报告）
2. **base_url明文**：只有endpoint_sha256，建议api-response或request补记明文URL（sha可对拍但不可读）
3. **判票Prompt版本**：prompt由冻结actor生成，evaluator指纹间接锚定，但无prompt文本sha逐调用记录——建议在invocation补记prompt_sha256
4. **时间戳基准**：各记录用本地/UTC混用（本session出现过JST/UTC混淆），跨runner排序需统一UTC

### 结论
**记录本身基本全面（模型名回显+参数实发集+指纹+endpoint sha都有），核验能力=80%**；缺的是一个跨workspace聚合校验工具与三个小补记（明文URL、prompt sha、统一UTC）。实现该工具后，"5人×5模型的配置是否各自正确、是否互相一致"可以完全自动化判定。

---

## 附：关键参考文件索引（优化执行agent的起点）

- 批量收口登记册：diagnostic-batch-terminal-adjudication-20261116/{candidates.json,main-ruling.json}
- 最成熟launcher（MiniMax线）：preparation-minimax-t092-c10-1-v97-poincare/
- 最成熟launcher（GLM线）：preparation-glm-next3-v90-poincare/ 与 preparation-glm-duo-v97-poincare/（平顶64K决策）
- 门禁修正完整链先例：diagnostic-t009-recentevents-v91-jason/（actor派生+翻转证明+零回归）
- 身份死锁研究：preparation-minimax-t092-c10-1-v97-poincare/scene-continuation-research-v97.json
- 真实路径测试先例：preparation-minimax-t092-c10-1-v96-poincare/test_realpath_first_adaptive.py
- 分诊与失败分类：diagnostic-triage-remaining-157-poincare/queue.json
- 本session完整时间线：/Users/yuanhang.xiao/Desktop/HardBench20-评估续接进度-20261114.md
- 统一审计：goal-progress.json（audit_goal_progress.py刷新）
