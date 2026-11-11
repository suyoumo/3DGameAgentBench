# 评估协议质量：接管与使用指南

本目录记录评估协议、使用方式与可核验基线。目标是让同一产物、评分点、证据与 judge 的判断准确、可重复、可追溯。难度挖掘另行进行；不能为了压低模型分数改变评分语义。

**当前入口（2026-11-11）：[最新代码、评估方法与准出要求 HTML](latest-method.html)。** 包含完整流程、源码／原生／自主取证、父子项双判演示、每轮与末轮三轨计分、模型参数／tokens／耗时记录，以及批次恢复命令。此前长篇方法细节保留为[历史归档](method-detail-history-20261111.html)；下面较早更新均按各自时间点阅读。

**最新代码已通过 PR #100 合入 main（`7438200b`）。最新全局统计为 v5：839/5,616 已知槽可计，61/225 父项双判齐全，正式整题 0/20。** 原始范围仍为 20 题、225 父项，20 份合同缺口尚未计入最终槽分母。52 槽恢复及随后 32 槽续评已完成增量对账，不能再重复相加。另有 T052.r8 的 16 槽来源核验通过，因观察窗口等语义疑点单列、尚未并账。见[最新发布与缺口](current-method-publication-20261111.md)及[便携统计与来源哈希](golden20-current-snapshot-20261111.json)。这些入口优先于下文历史快照。

**此前 52 槽恢复：52/52 有效，最终双判 25/26 一致。** 复用八个部分采证父项的独立成功场景，零新增规划／审核／浏览器。62 次新调用共 16,562,727 tokens，两池分别经过 673.50／181.25 秒。当时其他 64 槽仍缺材料，没有新增完整父项或整题；该增量现已并入 v5，后续补采另见最新发布。不以高一致率充当准确率。见[该批范围、来源与限制](partial-capture-recovery-20261111.md)。合入前回归另修复了诊断入口把已隔离争议误作可计零分 UNKNOWN 的问题。

**2026-11-11 效率审计：** 已确认过度展开、非行为case和局部复核拖累整项的问题；当前完整Golden20仍为0/20，不能宣布端到端优化完成。保留两次独立判分与逐项一致率，验证父项／兼容场景组一次返回全部原子结果的方式。详见[工作量、复核减负与父项批量判分](scoring-workload-overview-20261111.md)。分组校准不替换旧票，历史单case入口与在跑快照不自动迁移。

**2026-11-11 用户明确的新计分口径：只有 PASS 得分，有效 UNKNOWN 记0；原始 UNKNOWN 不改成 FAIL。** UNKNOWN 统一表示“尚无充分依据确认通过”，缺证据、缺前置或两判分歧只是原因。已知能力不支持的点在评分前跳过，记录 `capability_unavailable` 零调用处置；网络、截断和解析失败仍未完成，不能伪造有效 UNKNOWN 或模型零分。共享统计器对完整处理且 UNKNOWN 均有有效判分的范围输出实际分数，同时保留证据上下界和未知数量。public、hidden、combined、每轮及跨轮使用同一口径。冻结中的历史实验保持原版本与原分数，新口径另作派生统计。详见[计分规则](score-statistics.md)。

**当前重点是可用、可信的日常评分，不是要求每道题先完成一套严格认证。** 所有兄弟评分点都须有可核验的处理结果；支持判分的 case 仍须独立重复，确认的能力缺口另作处置。有效 UNKNOWN 不要求无限补采，缺评如实标未完成。题目质量、参考匹配、重复一致性、覆盖率和取证成本分别报告，作为诊断与改进依据，不因质量报告不全、个别冗余或缺少逐原子对照而任意卡题。已确认的误判必须隔离其评分影响，不能以“质量仅作建议”为由继续计分。

流程可视化见 [评分流程与准出要求 HTML](latest-method.html)，本轮可达性与原题范围分析见 [准出可行性记录](readiness-feasibility.md)。[V2/V3 真实任务回归](followup-results.md) 和 [更早的分版本实验](experiment-results.md) 是历史证据，其中“严格门禁未通过”须按当时协议解释，不能继续充当日常准出的统一定义。

**取证计划整体审查（2026-11-11）：计划有必要，当前实现偏重。** 合同规定测什么，方案决定如何取得材料，实际轨迹证明发生了什么，judge负责判定。新候选仍统一生成并独立审核，尚无简单静态或初始画面的自动免规划分支；每case只有一个场景owner、局部问题整项返工都拖累完成。固定、条件反馈、自主操作按需求使用，不用正则猜语义，不要求每原子生成插件。U008另发现10份双判一致但无充分依据的FAIL，已列评分隔离，原票不改；稳定不等于准确。容量修复后的三父项22个缺槽已复用完整取证评完，零新规划和采集。分析与有限改进顺序见[取证计划审查](acquisition-plan-review-20261111.md)。

**跨模型应共用方法，分别记录真实表现。** T003、T005各一份最小原生方案，已在Opus5.5、GPT5.6、Kimi K3六份真实产物上完成启动观察，每份2.82–5.34秒，零规划／审核／judge调用；这不是复杂评分或整题完成证明。同产物换judge可直接复用合格证据；换产物仍需自己的执行。默认直接批次尚未优先选择共用方法，源码桥也不能照搬旧源码审核。见[真实实验与接入边界](cross-artifact-method-reuse.md)。

工作树已纠正规划提示的默认源码桥倾向和已知特殊键名大小写。同一待完成候选的固定、无插件场景恢复也已离线验证，只补未完成场景；尚未进入在跑冻结快照，不能宣称已有线上提速。跨候选局部修复、自主／插件恢复、忠实分段及入口能力声明一致性仍有限制，不增加准出门槛。

**Golden20 当前工作（2026-11-11）：20题末轮真实验证与断点恢复。** 12:03–12:05（东京）按原始225父项核对，196已接入、29缺合同；1,313原子、2,672 case、5,344独立判分槽。616份完成票来源核验通过，隔离16份已知问题后为600份；45个父项完整双判，64个父项完成采集身份核验，97个父项耗尽候选，原题完整仍为0/20。容量续评22票已纳入原分母；来源验证不等于准确率认证。磁盘保护保留；旧冻结批次未启用进度插件，不声称其已有降本收益。详见[末轮实跑与恢复](golden20-final-round-recovery.md)、[取证审查及当前统计](acquisition-plan-review-20261111.md)及[插件装配](../atomic-progress-plugin-zh.md)。

**最新独立审查（2026-11-10）：只修已有证据不能送评和中断后的重复调用。** 三名隔离历史的审核者分别检查真实案例、通道合同和恢复流程。截断取消恢复补丁及兼容路径通过39项相关测试，并只读核对三份真实回执。HUD四字段的合同拆分另成候选版本，距离义务保留。还发现原始末轮距离要求的来源范围争议，不能把稳定FAIL直接宣传成已确认模型错误。整题实践仍在原冻结版本上继续。详见[独立审查、修复及停止条件](practical-audit-20261110.md)。

**记录模块（2026-11-09）：普通场景与三通道已接入模型、tokens、耗时及证据索引的自动汇总。** 已有88次真实调用只读对账通过，没有新增在线准确性样本；详细口径和验证见[记录检查](record-completeness.md)。

**整题实践正在验证长证据传输。** T145原始五轮及独立末轮累计表全部完成取证，整题评分尚未完成。166个实际输入通过容量与无损检查；一个此前反复耗尽32K的长场景原子，改用可读数据块、精确目标和原始事件编号后，两次输出为2,302/1,435 tokens，目标、7→7事实和关键引用均正确。旧截断、错目标及错引全部保留，不能用这一个原子的改善宣称整题已经准出。详见[整题范围](full-task-plan.md)和[输出预算实测](output-budget-repair.md)。

上一轮评分逻辑版本`e1612981`（作者更正后`30e8e7a6`）修复合法初始截图被强制要求动作后证据的问题；采集时钟不再被误当成时间性评分要求；纯图像单原子判分保留完整题意、实际图像和阶段，移除实现源码及无关状态。当时根测试 **3,241 passed、31 subtests passed**，针对回归148项通过。视觉收益已做限定8槽标题对照，结论只适用于该样本，不能用工程测试代替。

**完整父项实验已收尾，负结果保留。** `9d983040` 上48/48槽终态、38槽有效，完整重复对14/17一致（82.35%），确认2次误PASS；80次实际调用中32次为修复，已知5,174,405 tokens，3次网络失败用量未知。缺R说明和缺Enter启动路径稳定检出；缺标题和Ready裁判运动被漏检。所有兄弟仍被处理，父项归零不冒充兄弟评完。见[完整结果与成本](complete-parent-results.md)及[机器摘要](complete-parent-results.json)。随后仅追加8槽标题输入对照，无无限重试，也不要求视觉100%正确才可日常使用。

**8槽输入对照也已结束，保留窄视觉投影。** 完整输入对缺标题给出FAIL/PASS，窄输入为FAIL/FAIL；正常图两臂均PASS/PASS。8次全部首答有效；窄输入的输入tokens减少63.0%。一份正确FAIL解释仍错写Enter事件编号，原答保留。此结果只支持这个已知错误上的局部改善，不证明其他视觉点都可靠；本轮不追加调用。见[对照结果与限制](title-input-ab.md)。

**源码引用接口的独立实测继续保留。** `9d983040` 支持原文件哈希与行区间，宿主解析原文，旧精确引文检查不变。原四槽完成3/4，缺一槽来自三次网络失败；单独补充首答有效，正常与错误分别已有PASS/PASS、FAIL/FAIL，原账本不改。成本与范围见[源码引用实测](citation-interface.md)。旧六次失败仍全部按原规则拒绝，见[历史计时报告](timing-precision.md)。

**历史原始需求复核：普通入口的无关通道预检障碍已经修复。** T005/T016/T108/T122 四题的 7 批次、8 个变体只读回放，从全部预检失败变成全部诊断完成；446 个原始文件保持不变。这是 20 条历史判词的流程验证，不是新增在线准确率样本。逐项完成情况、未兑现要求和下一步见 [需求对照与质量结论](requirements-audit.md)，该阶段工程验证见 [实用性验证](workflow-audit-results.json)。

**旧版视觉扩样曾暴露准确性问题，失败记录继续保留。** T175 首轮 8/8 首判有效，但仅 3/4 组一致；一次把黄色箱体说成人物而误 PASS，最终因重复翻转保留 UNKNOWN。增加视觉定位提示词后，固定全部证据重判仍为 3/4，未观察到收益，已通过 `025a7df8` 撤回试验提交 `1e88bdfc`。同时 T016 回归 8/8 匹配参考、4/4 组稳定。24 次新请求完整保留，包含撤回方案的 16 次实验；不能统称为当前方法的成功样本。该阶段复杂视觉未达 >90% 一致性目标，后续同批复测另见 [准确性报告](accuracy-results.md)。

独立复核还发现正确标签中的颜色、位置和记分牌文字错误；T016 说明项缺少“遗漏说明”负对照，尚未验证其遗漏检出能力。原始判词和逐调用复核保留于本轮增量证据包 `evaluation-workflow-audit-20261109.tar.gz`。该包包含本轮新证据与报告，不包含全部历史源档案；T016 复判与旧档案回放的外部依赖、校验清单和跨机说明见包内 `README.md`。

该阶段代码封存在 `9188403d`，评估器指纹 `bd282655810958c630795f7f33355c1b8da26f6e4aef610bfa8eee2c46f54d3c`；根目录回归 **2,666 passed、31 subtests passed**，2 条依赖警告。修复包括只运行所需通道、状态与计分分离、几何外观误路由、旧截图动作索引、空拆分提示及临时 429 恢复。单通道合并 CLI 也不再强制要求 static。

此前 T003 48/48 槽完成，24/24 重复组稳定（含两组 UNKNOWN），六种变体的原父项范围均为 READY；真实错误 8/8 检出、正常 36/36 PASS。T016 两个视觉原子 8/8 首判有效、4/4 组稳定。它们仍是局部开发回归，独立复核发现过标签正确但视觉解释错误的判词；详见 [此前实测](practical-results.md)。其在线代码 `8fcc0ef2`／指纹 `e739a089…` 和后续读取代码 `1e895017`／指纹 `a6157a11…` 均保留，不以本轮版本替换旧运行身份。

## 1. 当前协议与入口

| 环节 | 约束 | 实现 |
|---|---|---|
| 逐原子计划 | 根据所需事实与证据选择通道；VISUAL/LOGIC 只是语义标签；保留 AND 要求并冻结所选 OR 分支 | [plan_evaluation.py](../../scripts/plan_evaluation.py) |
| 静态 | 只判断有源码证据支持的义务；精确引文须存在于原文件；不能用常量证明运行时事实 | [static_evidence_judge.py](../../scripts/static_evidence_judge.py) |
| 视觉 | 确定性浏览器执行与截图判分；输入、截图和页面记录必须能对应 | [native_visual_judge.py](../../scripts/native_visual_judge.py) |
| 运行时 | 使用已冻结的原生状态、输入、事件及相关截图；缺前置、缺分支或窗口不足不能判 FAIL | [runtime_evidence_judge.py](../../scripts/runtime_evidence_judge.py) |
| 调用核验与合并 | 核验原始调用链；保留原始重复判词；任一必需通道翻转则最终 UNKNOWN，不做多数票提升 | [merge_evidence_scores.py](../../scripts/merge_evidence_scores.py) |
| 统一诊断入口 | 输入预检、三通道执行、恢复归档、离线状态报告 | [judge_quality_pilot.py](../../scripts/judge_quality_pilot.py) |
| 独立参考校准 | 冻结 manifest，绑定参考标签、输入与实际运行身份，分组报告结果 | [protocol_calibration.py](../../scripts/protocol_calibration.py) |

支持判分的每个原子／case 默认独立判两次，`repeats=2`；静态配置显式使用 `chunk_size=1`，当前实现拒绝未经校准的分组判分。共享截图或执行过程不等于共享判词。混合义务可能需要两个通道分别判断，调用预算应按实际通道槽位计算。经正式 reader 核验的能力缺口可以零调用处置，不能算作两次 UNKNOWN 判分。

父项已有有效稳定 FAIL 可以为 0，但仍须处理所有必需兄弟项和 case，不在第一个 FAIL 后短路：支持判分的项完成独立重复，真实不支持的能力形成可核验处置。`parent_decision_coverage` 只表示父项分数能否确定；`weighted_judgment_completion` 仍表示实际判分完成的父项权重占比，不能把零调用处置算成双次判分。处理完成、判分完成与槽位完成率分开报告。有效 judge UNKNOWN 必须来自真实、完整、可核验的独立判词并说明原因；超时、截断、解析失败及支持项漏调用产生的 UNKNOWN 占位不算已判。

| 全部兄弟项的情况 | 父项 AND 计分 | 完成状态 |
|---|---|---|
| 每项均完成独立重复，聚合为 PASS | 1 | 处理与判分均完成 |
| 存在有效稳定 FAIL，其余已完成判分或有经核验的能力缺口处置 | 0；UNKNOWN 原样保留 | 处理完成；有能力处置时不称为全部判分完成 |
| 只有 PASS 与有效 UNKNOWN，没有稳定 FAIL，所有判分已完成 | 0；保留 `[0,1]` 证据区间和 UNKNOWN 原因 | 处理与判分完成，实际给分可用 |
| 能力缺口或已确认误判影响父项，且无独立可靠 FAIL | 保留 `[0,1]` 区间，不伪造模型零分 | 能力处置可以处理完成；该父项无完整单分数 |
| 存在 FAIL，但还有应判未判的 missing／失败槽位 | 已知反例可以支持父项为 0，不能据此省略剩余评分 | 未完成 |

原始重复翻转时，该 case 的计分结论为 UNKNOWN，按规则不给分；完整的两份原始判词仍保留，翻转另列，不用多数票抹平。有效 judge UNKNOWN、能力缺口处置与 missing 分开记录；三者不能互相冒充。总分始终保留原父项权重与完整分母：下界只计已通过父项，上界还包含未定父项，不删除未知项，也不把 UNKNOWN 的零分称为已证实 FAIL。

正式原子证据校验支持图像的可选 `temporal_role`：省略或 `proof` 保留原有图像时序证明要求；承担背景职责的 `context` 图像仍必须提供，但可由实际 state/event 证明时间关系。角色只由冻结规格决定，不能由 judge 设置。共同要求或所选分支中的任一 proof 仍生效，视频也不能被 context 降级。角色修订记录原题依据、字段差异和新规格身份，独立复核用于发现是否误删证明义务，不扩展为所有题的额外审批。诊断通道的 throughout 连续视觉门控仍保守处理；此字段不代表已经解决连续视觉或观察窗口绑定。

实用准出的正式 reader 可根据冻结规格与已验证路由，为实际选中的不支持证据能力生成 `capability_unavailable`。它记录 `processing_completed=true`、`judgment_completed=false`、`repeats=0`、`verdicts=[]`、`stable=null`，计分为 UNKNOWN。当前这条处置支持确需 geometry／audio／video 的能力缺口；只有 unsupported 标签、强制改路由或运行事实误写为 code-only 都不能豁免实际判分。每个 case 仍须有原计划绑定或合法 unplannable 声明、逐项诊断及对应身份，不能只填写“跳过”。

不要求为已知能力缺口付费两次来取得 UNKNOWN，也不要求所有新通道建成后整道题才可使用。支持的 case 若漏调、超时、截断、解析失败、缺动作或证据不足，仍须真实处理，不能凭调用失败获得能力豁免。缺口处置保留原父项、原权重和未知区间；路由与 coverage 门控仍不能替代语义审核或证明 judge 判对。

## 2. 接管需要的材料

接管者应取得相互匹配的源码、冻结规格、评估计划、动作计划（如有）、截图与原生证据、通道配置、原始调用目录以及已有的参考复核文件。只拿 `result.json` 或旧 `score.json` 不足以认证重复判分。

运行身份绑定规格、源码文件集合、证据实际字节、评估计划、动作计划、提示词、judge、provider 参数及评估器代码指纹。源码或评估规则改变、32k 改为 64k、更换 judge 或端点等都要建立新的输出身份，保留旧记录。原始游戏产物和大体积证据由交接包提供，不要求提交到主仓库。

所有示例命令从仓库根目录执行，使用已准备好的项目 Python 环境。以下相对路径是使用示意，不是已交付实验目录。

## 3. 配置 Step-5 与调用预算

被评产物的 `model` 与判分模型的 `judge_model` 分别填写。使用 Step-5 时，三个通道的 `judge_model` 设为 `step-5-preview`；不要把产物模型名称一起改掉。

通道配置至少显式固定以下参数，并填写本地输入与输出路径：

```json
{
  "task": "T001",
  "checkpoint": 1,
  "model": "opus5.5",
  "judge_model": "step-5-preview",
  "repeats": 2,
  "workers": 2,
  "max_attempts": 3,
  "timeout": 600,
  "chunk_size": 1
}
```

`chunk_size` 用于静态配置。复用证据的视觉／运行时配置还需要 `evidence_dir` 和 `capture: false`。源码目录与输出目录分开；校准案例的输出目录也不能互相包含。

凭据通过安全环境注入，不写进 JSON、命令记录、报告或 Git。客户端读取 `JUDGE_API_KEY`，不读取 `STEP_API_KEY`。确认当前环境已设置批准的 `JUDGE_BASE_URL`，再固定预算参数：

```sh
export JUDGE_TRANSPORT=stepfun-openai-chat
unset JUDGE_REASONING_EFFORT
export JUDGE_DISABLE_THINKING=0
export JUDGE_MAX_OUTPUT_TOKENS=32768
export JUDGE_USE_CURL=1
```

该配置保留Step-5的provider默认推理设置；本轮未证明降低reasoning effort能维持准确性，不以`low`作为推荐。请显式设置上面的`JUDGE_MAX_OUTPUT_TOKENS=32768`：provider通用代码未配置时的默认仍是4096，并非全系统自动32K。32K是输出预算，不是实际使用量或完成保证。确需更大预算时可设为`65536`，使用新的输出目录并重新冻结校准身份；端点是否接受该预算仍须由真实调用确认。输出达到长度上限会被拒绝，不能把截断内容当完整判词。

每个通道最多两个并发请求；pilot 的通道与变体串行，校准案例也串行。这个限制不是跨机器、跨进程的全局限流器，多个任务共享端点时仍需控制合计并发。`--preflight-only` 不测试连通性、余额或模型服务能力。

## 4. Pilot：先预检，再执行或只读报告

统一入口使用以下目录关系：

```text
runs/pilot/
  T001/
    specification.json
    evaluation-plan.json
    candidate/
      static-config.json
      visual-config.json
      runtime-config.json
      static/
      visual/
      runtime/
```

**只创建冻结计划实际需要的配置。** 纯视觉只需 `visual-config.json`，纯运行时只需 `runtime-config.json`；code AND image 仍须 static 和 visual 两个配置。无关通道显示 `NOT_REQUIRED`，不要求伪造证据、结果或发起空调用。视觉／运行时需要先完成取证，再用 `evidence_dir` 与 `capture:false` 进入 pilot。

各必需配置指定独立输出目录。pilot 配置中的相对路径按执行时的工作目录解释；跨机接管时应重新生成本地路径配置，保持冻结内容与身份相符。不要把机器专属绝对路径作为公开示例提交。

先检查输入、计划、源码与证据身份：

```sh
.venv/bin/python -m scripts.judge_quality_pilot runs/pilot --preflight-only
```

执行已批准的判分任务：

```sh
.venv/bin/python -m scripts.judge_quality_pilot runs/pilot
```

只核验已有记录并生成状态报告，不调用 judge 或重新采集：

```sh
.venv/bin/python -m scripts.judge_quality_pilot runs/pilot --report-only
```

报告写入 `quality-status.json` 与 `quality-status.md`。它重新读取各必需通道证据，不把旧 `merged.json` 或旧全绿摘要当真值；已有历史摘要保留。

`processing_completed`、`judgment_completed`、`usable_signal` 与 `release_checks` 分开。有效 UNKNOWN 或翻转可以已完成判分；全部 UNKNOWN 为 `INCONCLUSIVE`，不是有效可用的评分信号。缺调用、失败槽位、空父项／漏拆父项仍显示未完成；漏拆不妨碍其余已定义原子运行。附加质量材料损坏另列 `quality_notes`；有效的未决冲突会把对应计分效果隔离为 UNKNOWN，原始判词和一致率不变。声明 `diagnostic_atom_subset` 或 `parent_score_authorized:false` 时不输出父项分数或区间。只有诊断完成并不表示整题 READY。

### 锁与恢复

三个 judge writer 使用同一套输出锁；同一输出目录已有写入者时会拒绝竞争写入。锁由进程持有，退出后释放，不需要手工删除锁文件来恢复。

中断后使用原 pilot 入口、原配置和原输出根再次执行。它在持有通道输出锁时，先把缺少可用接受缓存的通道复制到相邻的 `pilot-resume-archives/`，记录逐文件 SHA256 并校验副本，再进入 writer；归档失败则不调用 judge。离线预检与只读报告不触发恢复归档。

每次实际请求有新的 invocation 目录，恢复时重用同一个尝试名称也不会覆盖以前的调用。损坏的 JSON 缓存会被保留为带 `.invalid-` 后缀的文件后重新尝试。身份不匹配不会通过改写元数据自动修复，必须另开输出目录。

底层三通道 CLI 可单独运行，但不提供 pilot 的整通道恢复归档。它们仍保留独立调用记录并使用输出锁。遇到鉴权、余额或实际模型身份错误，应处理原因后恢复，不能把这些错误算成游戏 FAIL。

临时 HTTP 429 现在按可重试限流处理，遵循有界 `Retry-After`（最多 60 秒），仍受每槽位 `max_attempts` 限制。余额耗尽和鉴权错误不可重试，失败调用不会变成有效 UNKNOWN。整轮余额熔断与同通道逐原子的 DeepSeek→StepFun 自动补缺仍未实现；目前模型身份严格隔离，不要把跨通道模型策略理解为同通道混用缓存。

## 5. 审计链：哪些文件是依据

每个原子／重复工作目录保留初始 `prompt.txt`，实际请求则位于 `invocations/<invocation_id>/`。静态工作目录使用 `repeat-XX/chunk-NNN`；视觉与运行时使用原子目录下的 `repeat-XX`。

| 文件 | 作用与关键字段 |
|---|---|
| `run-identity.json` | 冻结输入与策略；包含 `identity_sha256`、`effective_config`、`provider`、源码／规格／计划／评估器哈希 |
| `invocations/.../request.json`、`prompt.txt` | 实际发送的请求体和实际提示词；repair 的提示词可能不同于初始提示词 |
| `process.json` | `invocation_id`、尝试名称、请求／提示词哈希、请求模型、实际模型、端点哈希、输出预算、推理配置、开始／结束时间、状态与 usage |
| `response-wire.bin`、`api-response.json` | 原始 HTTP 正文及 provider envelope；HTTP 错误或非 JSON 响应仍保留可取得的原始字节 |
| `raw-response.txt`、`parsed.json` | provider 返回的文本及实际解析结果；解析器参与评估器指纹 |
| `host-validation.json` | `valid`、`normalized`、`error`，以及对应 invocation、解析对象和归一化结果的哈希；拒绝的首响应也保留 |
| `accepted.json` 与 `judgment.json` | 接受缓存携带 `judge_provenance` receipt，绑定具体 invocation、原始解析结果、宿主校验及接受对象；缓存另含 `accepted_attempt` 和初始提示词哈希 |

`process.status=completed` 只说明客户端取得并解析了结果，不等于宿主已接受该判词。接受凭证还必须验证 `host-validation.json` 和 `accepted.json`。模型调用未提供 invocation 的普通 dict mock 会被标为 `unverified`，不能由 reader 计作独立完成的判分。

`judgment-process.json` 等按名称保存的文件是兼容别名，不是接受调用的权威索引。合并和报告使用 invocation 链，拒绝跨 repeat 复用同一 invocation 或同一 provider response ID。离线 mock HTTP 可以用于测试这条结构链，但测试材料不能宣称为真实远程运行。

能力缺口处置不制造 provider 回复或接受凭证。reader 将其绑定到规格、源码、计划、运行记录、评估器、具体路由与能力表的哈希；已有被接受的原始判词不能通过删 repeat 清单隐藏后改称零调用。原有两次有效 UNKNOWN 仍保留为真实重复。曾发生但未被接受的失败调用留在档案中，不产生稳定票，也不单独证明缺少能力。这里的 `repeats=0` 表示没有有效重复判词，不会把已发生的失败请求次数或成本改成 0；能力处置本身不再追加两次付费 UNKNOWN。

## 6. 如何读分母

一次计划判分槽位是“原子 × 产物变体 × 证据通道 × 一次独立重复”。两次真实判词构成一个重复组。API 调用数还包括失败与 repair，可能多于计划槽位数。经核验的零调用能力处置不占 judge 槽位，也不进入首判或重复一致率分子／分母；它仍计入原题处理范围与原分数分母。不能在支持项调用失败后把该项从原计划槽位中删去。

| 指标 | 分子／分母及解释 |
|---|---|
| `first_attempt_recorded_judgments` | 能从最早 invocation 核验首响应情况的槽位数；不是成功数 |
| `first_attempt_validity_rate` | 首次通过宿主校验的槽位／全部计划槽位；若仍有首响应情况未知的槽位则为 `null` |
| `first_attempt_pair_completion_rate` | 首次就完成全部重复的原子组／全部计划原子组 |
| `first_attempt_stability` | 首次判词一致的完整组／首次完整组；必须连同完整率阅读 |
| `stability`、`final_stability` | 最终接受判词一致的完整组／最终完整组；可能包含 repair，不能冒充固定原始提示词的首判一致率 |
| `repair_assisted_repeats` | 最终被接受且此前已有尝试的槽位数；不是 repair API 调用总数 |
| `missing_judgments` | 计划槽位减去已核验接受的槽位；全失败和未跑不能从该分母消失 |
| `definitive_stability` | 全部重复均为 PASS／FAIL 的完整组中的一致率；有效 UNKNOWN 不进入此决定性样本 |

无 accepted cache 的全失败槽位仍会核验最早调用，通过绑定模板哈希的原始 prompt 解析其 atom 映射，保留首判失败。没有可验证调用记录时保持未知。恢复时本地 attempt 编号重新从 1 开始，也不能覆盖真正的首响应历史。

有效 UNKNOWN/UNKNOWN 是三态一致，但没有决定性证据覆盖；失败降级的 UNKNOWN/UNKNOWN 不算有效一致。原始翻转保留在 `raw_verdicts_by_channel`，生产合并为 UNKNOWN，实际不给分。不得使用多数票或另一个通道的稳定 FAIL 掩盖翻转；零分也不能冒充稳定 FAIL。

静态结果为其他通道保留的 UNKNOWN 占位行，不是静态调用：reader 按 `judged_atom_ids` 汇总，统一验证按冻结计划确定通道分母。混合通道合并的 `repeat_metric_unit` 是“原子在全部必需通道上的一次重复”，不能把它与各通道 API 调用数相加。

coverage 也要分开读：处理完成率、实际判分完成率、决定性证据覆盖、父项加权覆盖以及题面语义覆盖不是同一指标。正式 reader 的 `capability_unavailable_cases` 单列能力处置数量；若没有真实重复组，一致率为 `null`、样本数为 0，不能显示为 100%。视觉／运行时的 `coverage` 字段记录 trigger、branch、window、witness、输入索引、截图标签及缺口；宿主核对实际记录与通道能力。稀疏截图不足以证明整个时间窗口没有事件。

## 7. 冻结 manifest 的独立校准

`protocol_calibration.py` 用于单原子诊断案例。它将参考判断与 judge 输入隔离，并核对实际结果是否属于冻结运行。每个案例在目标通道只能选中声明的一个原子；输出目录不能共享或互相包含。这是可选的方法质量实验，其参考复核和留出集要求不等于每道题日常使用前都必须补齐的认证材料。

### 冻结顺序

1. 固定源码、规格、评估／动作计划与原生证据。视觉和运行时必须提供已存在的 `evidence_dir`，并设 `capture=false`。
2. 生成通道配置，显式固定重复次数、预算和 judge；静态配置含 `chunk_size=1`。校准配置的路径按配置文件所在目录解析，manifest 中的文件路径按 manifest 所在目录解析。
3. 用 `freeze_input_identity(config, channel)` 计算输入身份；传入的配置路径需先解析为实际路径。它冻结 source、evidence、evaluation/action plan 与完整 run identity。顶层 `evaluator_code_sha256` 使用当前 `evaluator_fingerprint()` 的聚合指纹，不是 Git commit 字符串。
4. 参考标签作者给出 `expected` 和依据，由不同的审核者独立复核。`reference_sha256(case)` 绑定案例、标签、输入和配置；审核文件同时保存文件 SHA256。审核者不能与 `reference_author` 相同，分歧未解决的案例不能标为 `agreed`。
5. 最后计算 `manifest_sha256`：对去掉该字段的 manifest 使用 `canonical_hash`。参考标签不得放入 judge 配置，运行时也不把 manifest 的 expected 发送给 judge。

结构示意如下；其中标注为 `SHA256` 的值必须由真实文件与 helper 计算，不能直接执行此示意：

```json
{
  "schema": "protocol-calibration/v1",
  "judge_model": "step-5-preview",
  "repeats": 2,
  "evaluator_code_sha256": "SHA256",
  "cases": [{
    "id": "heldout-example-runtime",
    "task": "T001",
    "task_family": "independent-mechanism-family",
    "atom_id": "T001.cp1.C1.a1",
    "split": "heldout",
    "channel": "runtime",
    "expected": "UNKNOWN",
    "reference_author": "reference-author",
    "config": {"path": "cases/runtime-config.json", "sha256": "SHA256"},
    "specification": {"path": "inputs/specification.json", "sha256": "SHA256"},
    "input_identity": {
      "source_sha256": "SHA256",
      "evidence_sha256": "SHA256",
      "evaluation_plan_sha256": "SHA256",
      "action_plan_sha256": null,
      "run_identity_sha256": "SHA256"
    },
    "reference_review": {
      "status": "agreed",
      "reviewer": "independent-reviewer",
      "reference_sha256": "SHA256",
      "evidence": {"path": "reviews/runtime-review.md", "sha256": "SHA256"}
    }
  }],
  "manifest_sha256": "SHA256"
}
```

开始前可用离线报告检查 manifest 与计划槽位，此时未运行案例显示为 `UNJUDGED`：

```sh
.venv/bin/python -m scripts.protocol_calibration runs/calibration/manifest.json \
  --report-only --output runs/calibration/preflight-report.json
```

运行已冻结且已批准的案例：

```sh
.venv/bin/python -m scripts.protocol_calibration runs/calibration/manifest.json \
  --output runs/calibration/report.json
```

该入口没有单独的 `--preflight-only` 参数。运行前会验证当前评估器与完整输入／provider 身份，首次执行要求干净输出，并原子创建 `manifest.json.run.json`。不能给已经跑出的结果补写 receipt 来冒充预先冻结。

中断后使用同一命令和身份恢复；新 invocation 保留之前的尝试。该入口直接调用受锁保护的三通道 writer，**不提供 pilot 的整通道恢复归档**。更换 manifest、预算或评估器后使用新的输出与 receipt。只读历史报告核对冻结结果，不要求当前 shell 仍使用历史端点凭据；它不会为未完成案例调用模型。

### development、heldout 与 recapture

`development` 用于诊断和后续协议修改；`heldout` 用于检验冻结协议在未用于修改的案例上的表现。程序禁止同一任务、任务族、源码身份或证据身份跨两侧出现，避免复制同一案例制造留出集。运行按 development 在前、heldout 在后的顺序执行，但一次冻结运行中不能中途改协议；协议修改后另立版本和结果。

**recapture 是另一条实验轴，不是当前 manifest 支持的第三种 split。** 固定证据重复只测试给定证据下的 judge 稳定性。重新执行相同原生动作、采集另一份截图／状态后，还需要比较执行与证据变化；新证据有新的 capture 与 evidence 身份，另建案例及 manifest，并在独立报告中配对比较。不要覆写旧 `evidence_dir`，也不要把同一任务的重采集副本放到 development 的对面充当 heldout。

`new_game_execution` 表示本次是否真的执行采集；`evidence_new_game_execution` 表示所复用证据的来源。重判旧原生证据时前者为 false，后者可以为 true。

校准报告按 split／channel 输出混淆计数、误 PASS、误 FAIL、参考匹配、首判和最终重复指标。`PARTIAL`、`UNJUDGED`、`FLIP` 与有效 UNKNOWN 分开，生产 verdict 则保守映射为 UNKNOWN。全部计划案例与已完成案例的参考匹配率分别报告；区间基于案例计数，同题案例相关性仍需单独考虑。

## 8. 日常准出、严格认证与结论范围

旧包没有新 receipt 的记录标为 `legacy_unverified` 或 `unverified`，原始判词仍可用于人工回溯。补写字段或复制缓存不能证明此前发生了独立请求。需要新协议认证时应建立新运行，而不是改造历史证据的表面元数据。

诊断与校准始终保持 `formal_ranking=false`；校准报告还明确设置 `accuracy_claim_supported=false`。高一致率不等于高准确率，人工参考匹配也不自动代表总体准确率。旧 score.json 只能用作校准线索。

网页／普通`evaluate_scenes`入口默认执行两次独立判分，各槽最多三次尝试，按atom/case融合；重复翻转为UNKNOWN，缺一槽仍未完成，实际独立判断数如实记录。正常与恢复入口使用相同默认值。有效UNKNOWN算实际判断，但一个槽不能顶替两个槽；零调用能力处置记为0，格式修复、重建和证据恢复不冒充独立重复。该入口仍按既有场景分批，分数与区间只作诊断，`formal_ranking=false`，两判一致不自动上榜。需要正式准出时准备正式规格和独立原始判分归档，再运行下面的`release_readiness`。pilot诊断不能仅改标签转为正式档案，质量建议也不因此成为新材料门槛。

### 默认日常准出

[release_readiness.py](../../scripts/release_readiness.py) 与 [release_artifacts.py](../../app/services/release_artifacts.py) 已默认使用 `practical` 策略，重点核对真实范围、独立重复、证据身份和可追溯评分。候选可以正确得到 FAIL，不必每项 PASS；有效 UNKNOWN 和已保守处理的翻转也不自动使整道题失去使用资格。全部完成但没有任何可信的决定性结果时，报告为 INCONCLUSIVE，不将“全部不知道”称为 READY。

题面／评分点审核、代表性正负对照和质量指标进入 `quality_notes`、`evaluation_issues`，用于找出真实错误、覆盖缺口和改进方向。没有逐原子对照、某份审核材料缺失或评分点有冗余，不单独构成日常准出的否决条件。代表性正反例仍值得做，但不把“每个原子 × 候选／正对照／负对照 × 两判”变成所有题的强制预算。可选 controls 的容器、集合、逐条记录或 expected 格式有误时，只记 `quality_notes.status=invalid` 与原因；不破坏已验证的候选，也继续核验其他有效对照。坏资料不算对照通过或准确性证据。

可信度要求继续保留：原始请求与响应、实际 judge／provider、输入和证据身份须可核验；不能复制同一调用充当重复，不能用源码常量证明运行事实、用状态字符串证明视觉内容，也不能在缺前置、缺分支或窗口不足时硬判 FAIL。伪造、错配、缺失或未完成的实际判分不会因为有一份质量报告就变成有效结果。

已确认误判通过 `known_judgment_errors` 指向具体 `run_id`、checkpoint、atom／case；只隔离对应候选的评分影响为 UNKNOWN，保留原始判词与问题记录。对照实验的问题应带对照的 `run_id`，避免误伤同 ID 的候选结果。已因翻转降为 UNKNOWN 的 case 不重复扩大为整题阻断；无关父项仍按真实证据计分。

前置项的计分结论不是有效稳定 PASS 时，依赖它的下游项递归隔离为 UNKNOWN，原始判词不改写；独立兄弟项仍继续评分。声明了 `required_phase` 的原生义务还须引用同页实际阶段：其他原子的 PASS、一次按键或源码分支不能代替真实进入该阶段。T003 启动失败时，计时／距离项可以完整判为 UNKNOWN，启动问题由独立原子记录。

| 报告字段／对象 | 含义 | 不能据此宣称 |
|---|---|---|
| `result_status=COMPLETED`／`processing_completed=true` | 本次声明范围的所有 case 有可核验处理结果：真实判分，或确认的能力缺口处置 | 每个 case 都调用过 judge，或未选兄弟项、未跑轮次已完成 |
| `judgment_completed=true` | 本次范围的每个 case 均完成至少两次独立有效判分，包括有效 judge UNKNOWN | 零调用处置也属于重复判分 |
| `capability_unavailable_cases` | 已核验的零调用能力处置数量；对应 case 为 UNKNOWN、`judgment_completed=false` | 用能力处置隐藏支持项缺评或计入重复稳定样本 |
| `scope_status=READY` | 本次所选范围通过日常评分可信度核验 | 单原子或父项 pilot 已代表整题 |
| `task_status=READY` | 在上述基础上覆盖原题必需轮次、原父项和原子，且误判／依赖隔离后仍有可用信号 | 每个子项都有明确 PASS／FAIL，或总体评估器已获认证 |
| `usable_signal=false`／`task_status=INCONCLUSIVE` | 完整范围已处理，但隔离后没有可信的决定性结果；全量有效 UNKNOWN 可以给0，质量仍不确定 | 全部完成或零分就证明评估准确 |
| `score_status=EXACT`／`candidate_score_exact` | 当前最终轮次父项证据没有未知，分数精确 | 其他轮次也精确 |
| `score_status=SCORED_WITH_UNKNOWN`／`candidate_score_available=true` | 当前轮已完整判分，有效 UNKNOWN 给0，另报证据区间 | UNKNOWN 已成为证实的游戏错误 |
| `score_status=INTERVAL` | 能力缺口、隔离误判或缺评影响实际给分，展示原分母下的证据区间 | 把缺评时的零宽区间当作完整成绩 |
| `full_score_exact` | 完整题目范围与所有必需轮次均无证据未知 | 只要能给分，证据就完全确定 |
| `formal_ranking` | 题目可用、范围与必需轮次完整、所有实际分数可用；允许有效 UNKNOWN 给0 | 局部低分或高一致率即可完整排名 |

日常任务范围按原题的轮次、父项和原子核对，不额外要求一份外部批准摘要才能使用。主分数固定使用 `input.rubrics` 的全部原父项和权重，`score_scope=original_parent_rubrics`；遗漏拆分或未选中的父项仍进入未知区间。`scoped_parent_scores` 只列局部触及的父项，不另造一个较小的总分分母。真实拆分遗漏、越界或语义错误应修正其实际评分影响；材料组织、缺少审核签名等改进意见另列，不能混为同一层阻断。

实践模式的 `evaluator_certified=false` 明确不主张总体认证。兼容字段 `quality_ready`／`scope_quality_ready` 表示相应范围的日常可用状态，不表示质量意见已全部清零或准确率已经获证。

已有真实评分归档后，日常直接运行：

```sh
.venv/bin/python -m scripts.release_readiness runs/release/input.json \
  --output runs/release/practical-report.json
```

`input.json` 必须引用实际规格、判词、证据和运行归档，不能用手写分数摘要代替；其中的文件引用相对于该 JSON 所在目录解析。此命令只读取已有档案，不调用 judge 或重新取证。输出 JSON 分别给出完成度、范围、可用信号和分数区间；退出码仅在报告状态为 READY 时为 0，其他情况应读取具体字段，区分未完成、局部范围与 INCONCLUSIVE。

### 可选严格认证

需要更强的专项认证时显式启用 `--strict-certification`，API 对应 `strict_certification=True`。该模式保留原来的完整语义审核、明确稳定的二元判词、逐原子正负对照及外部批准范围核验，不接受只有处理结果、没有真实判分的能力处置。它与日常准出分别出报告；未满足严格认证，不应被改写成“日常评分一律不可用”。

```sh
.venv/bin/python -m scripts.release_readiness runs/release/input.json \
  --strict-certification --trusted-task-scope-sha256 APPROVED_SHA256 \
  --output runs/release/strict-report.json
```

`APPROVED_SHA256` 是示意值，须替换为实际外部批准记录的摘要；此参数仅属于严格认证，不要从生成报告自动抄回以伪造批准。

两种模式的正式 reader 仍读取正式 rubric-decomposition 档案。能力处置只打通这个正式归档入口；普通 static／native／runtime 诊断输出、`judge_quality_pilot` 的状态规则和 legacy 规格仍保留各自入口，不能宣称已经自动迁入 formal。质量评分卡仍面向真实计划的双次判分，不得为 disposition 虚构 repeat 行。现有 `legacy-decomposition` 视觉诊断规格不能只改 `module` 标签就冒充正式结果；迁移应保留原规格、原始证据和历史身份。T016 两原子试点可以验证评分修复，但不能因此宣称六轮整题已准出。

低模型得分不证明评估准确；不能为降低高分修改判分标准。有效 UNKNOWN 的统一零分是计分政策，不是增加题目难度或证明检出真实错误。难度结果另交挖掘流程。

## 9. 本轮进展与历史实验

### 本轮状态：已完成的实测与剩余整题工作

| 本轮工作 | 当前状态 |
|---|---|
| 日常准出实现 | 策略、可用信号、前置依赖隔离、阶段核验、能力处置与原父项分母均已实现；在线冻结版测试 2,537 passed，最终工程验证另见本轮报告 |
| 旧核心 T003 48 槽基线 | 已完成；48/48 最终有效，35/48 首判有效，20/24 重复组稳定；按旧身份保留 |
| 新核心 T003 48 槽回归 | 48/48 完成，41/48 首判有效，24/24 组稳定；错误检出 8/8、正常 36/36 PASS，六个变体均为父项范围 READY |
| T016 50 项错误 geometry 声明 | 六轮独立修订规格与逐项差异、哈希已生成；只改变冗余证据声明，没有在线验证全部 50 项 |
| T016 新视觉实验 | 8/8 首判有效，4/4 重复组稳定；正常情况 6/6 PASS，缺标题情况 2/2 FAIL，标题失败后的操作说明仍完成两判 |
| 总体准确率或整题准出 | 未作出结论；本轮仍是代表性局部应用，不能外推为全部原子或完整题目已验证 |

T016 的修订保留 **6 轮、67 个诊断父项（59 原父项＋8 扩展）、289 原子、原 ID 和顺序**，只从 50 个已核对的视觉原子中删除没有独立测量义务的裸 `geometry` 声明；expected、来源、触发条件、容差和其余证据不变。规划由 **233 runtime＋56 unsupported** 改为 **233 runtime＋50 visual＋6 unsupported**。这修正的是无效通道要求，**可路由不等于已经评准或完成在线验证**；真实接触几何和其他未解决义务保留，不能借删标签放宽题面。

复现包中的 `t016-readiness-audit/visual-repair-ledger.json` 保存逐项前后差异及 SHA256；逆向还原能恢复原 JSON。六份规格仍是 legacy 诊断格式，正式 schema 对原件和修订件有相同的既有拒绝，不能写成“正式规格校验已通过”。这是接口与档案格式的事实，不是额外的题目质量否决。

新增的 8 槽只验证 `T016.cp1.C1#1.a01`（Ready 标题）和 `a02`（全部操作说明）。单独的实验规格澄清：原生打开后的 Ready 是观察起点，Enter 是窗口终点而非这两个显示原子的必要输入；没有改写六轮修订规格。原始候选与 `no_visible_title` 均用 file:// 和 wait-only 原生取证，没有状态注入。结果为 **8/8 首判有效、4/4 重复组稳定；6/6 正常槽位 PASS、2/2 缺标题槽位 FAIL**。标题失败后，兄弟操作说明仍独立两判并 PASS。旧的“只隐藏中央标题”控制因其他区域仍有同名文字，被保留为有歧义的历史对照，不计作可靠 FAIL 标签。这说明两个原子的试点评分符合本次图片与补丁审核参考；该参考不等于独立人工真值，也不认证全部 50 个修订原子、289 原子或六轮整题。

### 历史基线：按当时身份解释

本轮旧核心的 T003 基线是 CP1 一个父项、四个兄弟原子、六个变体，共 48 槽；它与已经完成的新核心 48 槽是两批实验。旧基线最终 48/48 有效，首判有效 35/48（72.92%），稳定组 20/24（83.33%），含 2 组稳定 UNKNOWN、4 组翻转，实际调用 61 次。真实错误检出 6/8，误 PASS 1/8，剩余负例槽位为 UNKNOWN；正常槽位 29/36 PASS，其余 7 槽 UNKNOWN。`wrong_start` 的 a03/a04 共四个 FAIL 属于契约歧义／证据不足，不能直接写成四次已证实误 FAIL。这批结果没有达到重复一致率 >90% 的目标，问题与后续修复分别保留，不能以 T016 小试点覆盖该负结果。

[Step32k 聚合 JSON](step32k-repeatability-baseline.json) 保存了旧 T016／T108 诊断的回溯计数：

| 项目 | 历史记录 |
|---|---:|
| 计划重复组／计划槽位 | 18／36 |
| API 调用，含 repair | 40 |
| 首次有效槽位 | 32／36 |
| 首次完整重复组 | 15／18 |
| 首次完整组内一致 | 15／15 |
| 最终完整且一致的重复组 | 18／18 |
| repair 调用 | 4 |

这些数的分母是“原子 × 变体 × 通道”，与仅按“原子 × 变体”统计的历史段落不同。独立 T003 正式局部实验不计入这里。JSON 明确为 `legacy_unverified`；18／18 的最终一致不能替代首次有效性，更不能证明总体准确率。

更早一轮最终选定的 50 个槽位中，48 个首次有效，50 个最终接受；25/25 重复组一致并匹配独立参考，同组首轮为 26/50 首次有效。该轮记录见 [历史分版本实验](experiment-results.md) 与 [脱敏汇总](experiment-results.json)，不能把选定回归当成总体准确率认证，也不能与本轮两批 T003 48 槽混为一批。

| 历史协议交付项 | 当时记录 |
|---|---|
| 真实远程校准执行 | V1、V2、最终版分别完成；262 次实际调用，含 repair |
| development／heldout 实际结果 | 首轮固定 48 组、重采集 12 组；V2 选定 18 组；最终选定 25 组，最后一版明确不作新留出集 |
| 重新采集与固定证据对照 | 六题两次执行、60 快照；同版本配对与跨版本参考分开，不宣称逐帧确定性 |
| 远程调用量、耗时、usage | 三版分别汇总于实验 JSON；最终 52 次调用、约 339 秒；token 是 provider 记录，不是账单 |
| 正式准出链演示 | T003 单原子另做 6 次调用；机器曾给局部 READY，独立语义审核后仍需复核，整题不准出 |
| 离线实现回归 | 2,292 passed，31 subtests passed；原始 24 评分点及预处理依赖纳入回归 |
| 总体准确率或整题准出结论 | 未作出 |

其后的 [历史 V2/V3 评分流程回归](followup-results.md) 另记录了 83 次真实调用、56 份接受记录，以及 V3 同证据 16 槽中 15 个有效判词。该轮暴露了观察窗口误用、图像职责过约束和缺评；其中 V3 的父项可判 0，但兄弟完成度仍是 7/8。历史离线测试数为 2,371 passed，31 subtests passed。这些都不是本轮 48＋8 槽的结果。

历史首轮 T001/T016 的各一次缺评、V2 T016 的两次缺评、T108 的 UNKNOWN/FAIL 翻转、保守误拒绝和 T003 越窗证据均保留。接管时应同时核对 manifest／evaluator 身份、计划分母、首判／repair 分解、原始证据及独立参考依据，不只读取总一致率。

## 10. 仓库内审计依据与回归入口

模型、请求参数、tokens、耗时及复核入口已统一到自动生成的 `evaluation-record.json`；普通场景与三个评分通道均接入。API、CLI结构事件及外部agent自报按来源区分，参数逐项注明已发送、未发送或未知。详见 [最小记录与90调用核验](record-completeness.md)、[视觉复核入口](visual-review-index.md)。成本汇总不改变准出规则；网络未知用量和CLI未输出的实际模型仍明确显示。旧实验提交ID在作者更正后可查 [原/新提交映射](commit-author-map.json)，实验文件内容和当时的代码指纹没有重写。

| 主题 | 可追溯材料 |
|---|---|
| 两分支取舍与工程入口 | [评估质量整合](../evaluation-quality-integration.md) |
| 本轮问题范围与验收方法 | [评估协议质量优化计划](../evaluation-protocol-quality-plan.md) |
| 历史实验语境 | [DeepSeek 基线记录](../evaluation-quality-pilot-20261108.md)、[Step-5 复判记录](../evaluation-quality-step5-20261108.md)；历史结论按当时身份解释 |
| 首判、repair 与缺评分母 | [judge_repeat_metrics.py](../../app/services/judge_repeat_metrics.py)、[指标测试](../../tests/test_judge_repeat_metrics.py)、[合并与失败槽位测试](../../tests/test_merge_evidence_scores.py) |
| 请求／响应／接受链与模型身份 | [judge_provenance.py](../../app/services/judge_provenance.py)、[凭证测试](../../tests/test_judge_provenance.py) |
| 覆盖与危险误路由 | [diagnostic_coverage.py](../../app/services/diagnostic_coverage.py)、[覆盖测试](../../tests/test_diagnostic_coverage.py)、[路由反例](../../tests/test_protocol_routing_regressions.py) |
| 真实采集记录 | [原生采集协议测试](../../tests/test_native_capture_protocol.py) |
| 统一状态、恢复归档及只读模式 | [pilot 测试](../../tests/test_judge_quality_pilot.py)、[验证报告测试](../../tests/test_evaluation_validation.py) |
| 冻结校准与参考隔离 | [protocol_calibration.py](../../scripts/protocol_calibration.py) |

可先运行相关离线回归，再由主任务执行仓库完整回归：

```sh
.venv/bin/python -m pytest -q \
  tests/test_judge_repeat_metrics.py tests/test_judge_provenance.py \
  tests/test_merge_evidence_scores.py tests/test_evaluation_validation.py \
  tests/test_judge_quality_pilot.py tests/test_diagnostic_coverage.py \
  tests/test_protocol_routing_regressions.py
```

测试通过证明实现满足对应回归条件，不是新的远程实验完成记录，也不认证 judge 的总体准确率。公开交付以仓库相对文档和可核验文件哈希索引为准，不在 README 放入凭据或个人机器路径。
