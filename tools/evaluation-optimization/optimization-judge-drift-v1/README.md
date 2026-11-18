# optimization-judge-drift-v1 — P7 judge 漂移检测：离线基线（最小可行版）

HardBench37 评估协议优化 **P7 第一件**（手册 5.2：judge 漂移检测，锚点=历史 975 pair）。
本目录交付**零 API 零凭据零网络**可完成的部分：基线计算 + 比对引擎 + 判定口径。
不跑任何真判票；不改任何冻结件；对 ROOT 只读。
**统计口径 v1.1**（2026-11-18，修 r14-accuracy 面四 R14-06/07/08 三条统计缺陷；
v1.0 的错误口径如实记录在第 7 节）。

## 1. 问题与设计（为什么这样够用）

手册 5.2 的完整方案是「同一冻结材料隔期重判，PASS 率漂移超阈值告警」。
它拆成两半：

- **离线可做（本件）**：从历史 975 pair 重建锚点表与噪声锚，定义预注册判定口径，
  并提供对新一波数据的同口径比对引擎。新一波不需要真 API——它消费的是
  新批次跑完后**本来就会落盘**的 slots/invocations。
- **在线部分（P6-4 验证波之后）**：对锚点子集（建议 5-10%）隔期重判，把重判
  票喂给本件的 `compare`。脚本不需要改，只需要新的 goal-progress.json。

**噪声锚（核心设计）**：r1-vs-r2 分歧率（历史 4.10% = 40/975）是同一冻结材料、
同一时刻、同一配置下两次独立判票的天然摆动。它是**双票口径**的噪声：
P(r1≠r2)=2p(1-p)≈2p，其中 p 是单票偏离率。由它推导**单票噪声
p̂ = 噪声锚/2**（历史 2.05%）。任何隔期重判的翻转率必须与**同口径**的噪声比较
——低于噪声锚的"漂移"不可当作信号（手册 5.2：修 host validation 假阳/假阴
前必须先做漂移基线，否则无法区分真改善与噪声）。

**锚点为分析单位**：同一锚的 r1/r2 在真实漂移下**成簇翻转**（同一材料同一模型
的两轮一起变），不是两次独立试验。compare 的锚点翻转指标以锚点为分析单位：
每锚点的 r1/r2 先聚合（任一新票落出旧票集合 = 该锚翻转一次），再做锚级二项
检验——这同时让检验统计量与噪声锚同为双票口径。

**任务分层**：19 个 ≥40 票任务的 vote_pass_rate 跨 24.0%–78.8%（任务间 SD
17.3pp）。pass 率指标若全池比较，新波任务组成一变即假 DRIFT。compare 的
pass 率决策指标先任务内分层（CMH 风险差）再合并；任务组成变化单独 NOTE 行。

**混淆控制**：锚点翻转若伴随 prompt_sha256 / actual_model / endpoint_sha256 /
reasoning_effort / evaluator_code_sha256 变化，记 `confounded`（配置漂移，归
P2-C verify_configs 管），不计入漂移证据。evaluator_code_sha256 在当前语料的
goal-progress/parent_records 与 invocations 中不可得，锚点表显式标
`not_collected`（不参与比对，不静默当作一致）。

**预注册口径（防 p-hacking）**：决策指标族固定 5 项（pair 一致率 / 任务内分层
全票 PASS 率 / 任务内分层 decisive PASS 率 / 锚级翻转率 vs 噪声锚 / 单票翻转率
vs p̂），Bonferroni 族校正：p<0.05/5 → WARN，p<0.01/5 → DRIFT。池化 pass 率、
任务组成、分任务数字只进报告不进判定。

## 2. 交付物

| 文件 | 内容 |
| --- | --- |
| `judge_drift.py` | 本体：`build`（基线）/ `compare`（比对）/ `self-check`；纯标准库，python3.9+ |
| `test_judge_drift.py` | 24 项合成测试：统计数学手算核对 / pair 重建 / 漂移检出 / 噪声内不报 / 混淆隔离 / 噪声翻倍检出 / 任务组成不假报 / 锚级独立 / 新 confound 字段 / CLI |
| `reports/baseline-hardbench37.json` | **真实基线**（v1.1 口径，2026-11-18 重建；全部 v1 数字逐格不变，仅新增推导与 confound 字段） |

## 3. 真实基线的关键数字（reports/baseline-hardbench37.json）

与冻结审计口径**零差异重建**（这是本件正确性的最强证据）：

- **975 pairs，一致率 95.897%**（= 正典 judgment_pair_metrics 975/95.90%）；
- mix：PP 496 / UU 350 / FF 89 / 分歧 40（P/U 23、U/F 8、P/F 9）——与
  P5-D attribution ledger 的对级口径复核逐格一致；
- 分 judge 一致率高度稳定：MiniMax 95.95% (790) / glm 96.30% (27) / step 95.57% (158)
  ——跨 judge 的分歧行为同质，噪声锚可共用；
- **噪声锚 disagreement_rate = 0.041026**（4.10%，双票口径）；**单票噪声
  p̂ = 0.020513**（=锚/2）；分层锚：both-decisive 层分歧率 1.52%（594 对）vs
  池化 4.10%，UU 对占 35.9%、含 UNKNOWN 分歧对 31——证据完备度变化会移动
  池化指标，解读漂移时先看分层锚；
- 时间三队列（按 invocation started_at 等分）：一致率带 [95.08%, 96.62%] 平稳，
  但全票 PASS 率带 [47.5%, 58.5%] ——**约 11pp 的批内时序漂移带**。
  注意：各队列锚点材料不同，该带含任务组合效应，只作参考带；
  同材料的真漂移信号用 compare 的锚点翻转率（同锚点、控制配置混淆）。
- anchors 表：975 行（anchor 键 = task#parent#scenario#case#atom，带
  prompt_sha256 / actual_model / endpoint_sha256 / reasoning_effort /
  evaluator_code_sha256=not_collected 供混淆检查），problems=0。

## 4. 用法

```bash
cd /Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111

# 自检（20 项：统计数学 + 四条修复的端到端合成样例）
python3 -I optimization-judge-drift-v1/judge_drift.py self-check

# 测试套
python3 -I optimization-judge-drift-v1/test_judge_drift.py     # 24/24

# 重建基线（确定性；对 ROOT 只读；与正典基线数字逐格一致）
python3 -I optimization-judge-drift-v1/judge_drift.py build \
    --goal-progress goal-progress.json --root . \
    --out optimization-judge-drift-v1/reports/baseline-hardbench37.json

# 新一波判票（重判波或新批次）到来后：
python3 -I optimization-judge-drift-v1/judge_drift.py compare \
    --baseline optimization-judge-drift-v1/reports/baseline-hardbench37.json \
    --goal-progress <新波 goal-progress.json> --root <新ROOT> \
    --out optimization-judge-drift-v1/reports/drift-report.json
# 退出码 0=OK 1=WARN 2=DRIFT 3=用法错
```

compare 的决策指标族（预注册 v1.1）：

| 指标 | 口径 | 零假设 |
| --- | --- | --- |
| `pair_agreement_rate` | 双比例 z（池化） | 基线一致率 |
| `vote_pass_rate_stratified_by_task` | CMH 任务内风险差 | 任务内差=0 |
| `vote_decisive_pass_rate_stratified_by_task` | CMH 任务内风险差 | 任务内差=0 |
| `anchor_flip_rate_vs_noise_anchor` | 二项，n=匹配锚点（锚级单位） | 噪声锚（双票口径） |
| `anchor_flip_rate_per_vote_vs_single_vote_noise` | 二项，n=匹配锚点×2 | p̂=噪声锚/2（单票口径） |

参考行（不进判定）：`vote_pass_rate`/`vote_decisive_pass_rate`（池化，任务组成
敏感）、`task_composition_change`（组成变化 NOTE 行）。

## 5. 与 P6-4/P7 其余件的衔接

- **P6-4 验证波**跑完后，其 goal-progress.json 直接可作为 compare 的新波输入
  （零额外成本得到第一份漂移报告）；若验证波含对历史锚点的重判，锚点翻转率
  立即可算。
- **PASS 侧审计抽样**（P7 第二件）：抽样重判的票落盘后同样走 compare——
  两件事共用一个基线与一个判定口径。
- **host validation 假阳/假阴修复**（v8b 的 9+8 条）：修复前先把受影响锚点集
  交给本件算修复前基线，修复后重判同锚点，翻转率即"修复效果 vs 噪声"的判据。

## 6. 已知边界（如实申报）

- 时间队列 PASS 率带含材料组合效应（各队列锚点不同），只能作粗参考带；
  同材料漂移只认锚点翻转指标。
- compare 不按 judge 分层检验（族校正只覆盖预注册 5 项）；分 judge 数字在
  报告的 by_* 节里供人工复核。若验证波只有单一 judge，锚点匹配天然限定在该
  judge 的历史锚点上，混淆有限。
- 锚级"任一新票落出旧票集合"的翻转定义下，对旧票集合为 {P,U} 这类历史分歧
  锚点，重判落在任一历史票内都不算翻转（保守方向）；噪声锚对这层锚点的换算
  偏保守约 p̂²（0.04pp @ 真实基线），已入 README 第 7 节误差注记。
- evaluator_code_sha256 在当前语料不可得（goal-progress/parent_records 与
  invocations/process.json 均无此字段），锚点表标 `not_collected`；若未来
  落盘该字段，compare 自动开始比对，无需改码。
- 基线锚点 = COMPLETED 父项的最终票；被 host 拒收后重试的中间票不进锚点
  （与正典 975 pair 口径一致）。
- 本件只读 `goal-progress.json` / `slots/*.json` / `invocations/*/process.json`；
  产物只写本目录（`--out` 指定处）。

## 7. 统计口径（v1.1，2026-11-18）与 v1.0 历史口径记录

### 7.1 v1.1 现行口径

**噪声的两个口径**。噪声锚（r1-vs-r2 分歧率，双票口径）度量"同一材料同一配置
下两票互不一致"的概率，P(分歧)=2p(1-p)≈2p；单票噪声 p̂=锚/2 度量"一票偏离
锚点真值"的概率。历史基线：锚 4.1026%，p̂ 2.0513%。**检验统计量必须与零假设
同口径**：

- 锚级翻转（主检验）：分析单位=锚点。锚翻转 = 任一新票（r1 或 r2）落出旧票
  集合 {r1_old, r2_old}。统计量聚合两票，与噪声锚同为双票口径 → 零假设=
  噪声锚本身。同锚两轮成簇翻转只计 1 次试验（独立性成立）。
- 单票翻转（副检验）：n=匹配锚点×2，k=落出旧票集合的新票数（剔除 confounded
  锚），零假设=p̂。与旧口径相比，该行把最小可检翻转率砍半：噪声翻倍
  （p̂→2p̂=锚）在 matched=200 时从"检不出"（p≈0.5）变为 WARN/DRIFT
  （合成验证见 test_noise_doubling_now_detectable）。
- 零假设为 0 的合成基线用 1e-6 下限保护（与 v1.0 同）。

**任务分层（pass 率指标）**。决策指标是 CMH 风险差：对每个两波都有票的任务
计算任务内 baseline-vs-compare 通过率差，按超几何方差合并成 z 检验。任务组成
变化（某任务只出现在一波）不影响该统计量，只触发 `task_composition_change`
NOTE 行。池化 pass 率行保留为参考（decision=false）。

**confound 字段**。锚点表采集 prompt_sha256 / actual_model / endpoint_sha256 /
reasoning_effort / evaluator_code_sha256；翻转锚点若伴随任一字段变化记
confounded（一次一个原因，按上述顺序首个命中），计入分母不计入翻转。任一侧
缺失（含 not_collected）的字段跳过比对。

**预注册族**：5 项决策指标（见第 4 节表），Bonferroni：WARN=p<0.05/5，
DRIFT=p<0.01/5。参考行不进判定、不进族。

### 7.2 v1.0 历史口径（错误，如实记录，勿再使用）

v1.0（2026-11-17）有三条统计结构缺陷，由 r14-accuracy 面四（R14-06/07/08）
指出，蒙特卡洛（20000 次）与基线数值复算证实：

1. **噪声锚口径错配（R14-06，错在功效不足而非虚高）**：把双票口径的噪声锚
   （≈2p）直接当作单票翻转检验的零假设（应为≈p）。最小可检翻转率被抬高约
   2 倍：matched=100/200/500/975 时分别为 12%/9%/7%/6.05%，真实"单票噪声
   翻倍"（2.05%→4.10%）在任何现实样本量下都检不出（二项尾≈0.5）。护栏语义
   （"低于噪声锚不可当信号"）碰巧成立，但"漂移检出器"的灵敏度被砍半以上。
   v1.0 的 compare 以 matched×2 票为 n、以噪声锚为 null 做二项检验。
2. **独立性违反（R14-07）**：同一锚的 r1/r2 被计为两个独立 matched 试验
   （compare 对每锚 matched+=2）。真实漂移下同锚两轮成簇翻转，给定翻转数的
   显著性被高估；成对完全相关翻转的 null 模拟经验假阳率 0.0009 vs 名义
   0.0125（matched=200）——与缺陷 1 的保守效应叠加后净假阳不升，但 p 值
   双向失真、阈值语义不可解释。
3. **任务分层缺失（R14-08）**：指标 2/3（vote_pass_rate 等）全池 z 检验。
   19 个 ≥40 票任务 pass 率跨 24.0%–78.8%（SD 17.3pp），新波判票任务组成
   一变即可在零 judge 漂移下击穿指标 2/3。混淆控制仅覆盖 prompt_sha256 与
   actual_model；endpoint_sha256 已采集（collect_pairs L176）却从不参与比对，
   evaluator_code_sha256 未采集——与 r12-106-4 的钉扎宣称不符。

v1.0 文档中"n=匹配锚点×2 独立轮"与"族=4"的表述随口径废弃；v1.1 基线文件
对 v1.0 全部数字逐格不变（仅新增 single_vote_noise_rate / 分层锚 / 三项
confound 字段），compare 兼容读取 v1.0 基线文件（现场推导 p̂）。

## 8. CHANGELOG

### v1.1（2026-11-18）— 统计口径修复（r14-accuracy R14-06/07/08 + r12 遗留 confound）

- **锚级分析单位 + 双口径翻转检验**（修 R14-06/07）：compare 的锚点翻转指标
  改为以锚点为单位（r1/r2 聚合，双翻计一票），主检验零假设=噪声锚（双票口径
  对齐），新增副检验 anchor_flip_rate_per_vote_vs_single_vote_noise
  （n=锚×2，零假设 p̂=锚/2）。噪声翻倍从"检不出"变为可检出。
- **噪声锚推导**（修 R14-06）：基线 noise_anchor 新增 single_vote_noise_rate
  （=disagreement_rate/2）与推导说明；分层锚子块（both-decisive 层分歧率 /
  UU 占比 / 含 UNKNOWN 分歧对数，兼收 R14-09 的报告面）。disagreement_rate
  及其余 v1 数字不变。
- **pass 率指标任务内分层**（修 R14-08）：新增 vote_pass_rate_stratified_by_task
  与 vote_decisive_pass_rate_stratified_by_task（CMH 风险差，决策行）；池化
  pass 率降级为参考行（decision=false）；新增 task_composition_change
  单独警示行（NOTE，不进判定）。任务组成变化不再触发假 DRIFT。
- **confound 字段补全**（修 R14-08/r12 遗留）：collect_pairs 采集
  endpoint_sha256 / reasoning_effort / evaluator_code_sha256；anchor 表落盘
  三字段（不可得显式标 not_collected）；compare 的 confound 比对扩展到全部
  五字段（缺失侧跳过）。
- **预注册族 4→5**：决策指标族为 pair 一致率 / 分层全票 PASS / 分层 decisive
  PASS / 锚级翻转 / 单票翻转，Bonferroni /5。
- **基线重建验证**：对正典 goal-progress.json 重建，v1 全部数字逐格不变
  （唯一差异=schema 串 v1→v1.1），975 对/95.897%/4.1026% 及 by_*/temporal/
  anchors 旧字段零变化；compare 对正典基线自比对 worst=OK（不漂）。
- **测试 12→24、self-check 8→20**：新增噪声翻倍检出 / CMH 任务组成免疫 /
  锚级独立计数 / endpoint+reasoning confound / not_collected 跳过 / p̂ 推导
  与 v1 回退等用例。
- 兼容：compare 可直接消费 v1.0 基线文件（缺 single_vote_noise_rate 时现场
  推导 p̂=锚/2；缺新 confound 字段时跳过比对）。

### v1.0（2026-11-17）— 初版

- 975 锚点基线 + 噪声锚 + 预注册 4 指标比对 + 12 项测试。统计缺陷见第 7.2 节。
