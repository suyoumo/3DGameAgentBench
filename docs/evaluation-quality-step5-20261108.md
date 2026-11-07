# 两分支整合与 Step-5 验证

新分支：`codex/evidence-quality-integration`，从 main `d47b29b3` 出发，未合并 main。核心目标是可靠、可复跑、可审计且能明确报告缺口的评估系统；代表场景用于验证系统，不把局部刷成 READY 当作系统完成。

## 系统保留与修复

- 从 evidence-driven-quality-harness 保留三通道、逐原子证据计划、语义覆盖审核、原生动作计划与源码去重。
- 从 step5-validation-method 吸收原始双判、参考一致性与误判分析、定向取证和正负对照方法，并入同一条验证链。
- 沿用 main / PR #89 的正式证据契约与准入。未整体合并实验树，也未导入凭据 fallback 或多数票提升。
- 修复实际文件身份与缓存隔离、证据 AND/OR 路由、缺评统计、截断/坏响应处理、逐次 repair 留档、精确引文、真实模型身份和正式实体门禁。翻转或缺证保持 UNKNOWN，不能补零。
- StepFun 补充修复：静态 manifest 如实记录请求的推理配置；验收按 API harness 中的模型名核验，不再把模型名误比为 transport 名。

## 最终实验设置

被评产物为 opus5.5 的 T003 cp1、T016 cp1、T108 cp5。实际 judge 为 `step-5-preview`，OpenAI-compatible endpoint 为 `https://api.stepfun.com/step_plan/v1`。每原子两次独立判断，最多两个同时请求；请求 reasoning_effort=low、输出上限32768、硬超时600秒。响应中的 reasoning_tokens=0 不等于请求关闭推理。

T016/T108 使用冻结的真实键盘、截图、页面错误与只读状态证据。T003 正式试点重新独立执行 candidate、positive、negative 三组。候选源码不变；负对照使用独立副本和可审阅补丁。评估器指纹为 `cfe9aa1692a5570236ec26787dee16a6314fd5fb54c148344fbe0f6bdfd3ae1e`。

## 实验结果

| 场景 | 候选 | 负对照 | 能支持的结论 |
|---|---|---|---|
| T003 Enter 启动 | PASS/PASS；独立正对照也 PASS/PASS | 禁用启动 FAIL/FAIL | 单原子正式 scope READY；整题 REVIEW_REQUIRED，formal_ranking=false |
| T016 启动、漏击受方得分、fault 横幅 | 三项均 PASS/PASS | 正常启动 PASS/PASS；错误得分、错误横幅均 FAIL/FAIL | 三个代表原子的诊断对照完成，尚非完整正式题目准出 |
| T108 出生、跑速、英语界面 | 各通道均 PASS/PASS | 出生未改仍 PASS/PASS；减速和中文界面均 FAIL/FAIL | 静态、视觉、运行时对照有效；英语结论只覆盖捕获界面 |
| T108 不可重现随机性 | 新规格下 PASS/PASS | 加入 Math.random 的负对照 FAIL/FAIL | 用户明确允许固定种子；仍有音频时钟依赖待验证，候选不能认证为完整正对照 |

T016 原拆分把“五次合法发球”前置误带入全部9个发球分支原子。修订只改18个条件/触发字段，64个完整原子的 ID、expected、来源、父项与权重均未变；真正要求五次发球的 a09 仍保留要求。这是已复现的拆分可执行性问题。

T108 的旧严格复核把固定种子 PRNG 作为 FAIL 依据。另一位复核者提出解释分歧后，用户明确裁决“允许固定种子，只禁止不可重现的随机性”。新规格只修改随机性原子的 expected/input_or_trigger，其他三个原子不变，旧判词和旧意见原样保留，旧严格 FAIL 不再作为准确率真值。

新的独立复核发现音频噪声片段偏移使用 `AudioContext.currentTime`。本地源码探针证明存在时钟依赖，尚未验证真实浏览器音频重放差异，也没有证明视觉/物理分歧。该点登记为 OPEN_EVIDENCE_GAP，复核状态 UNKNOWN；不能据此直接判游戏 FAIL，也不能用原 PASS/PASS 认证全部可重现。音频验证作为独立缺口保留，本轮不扩展该支线。

## 可靠性、成本与边界

最终 Step-5 共46次请求、全部 API completed、0次 API failed：诊断40次（含4次引文修正），发布36/36计划判词；T003正式6次，发布6/6。诊断14个原子×变体上下文重复一致，正式三个变体重复一致。**这不是总体准确率认证。**

诊断墙钟791.986秒（约13.2分钟），不含采证；正式判分210.895秒（约3.5分钟）。诊断请求P50为27.114秒、最大123.284秒；视觉4次请求P50为112.405秒，是该小样本中明显较慢的通道。总usage为3,364,479 tokens，包含缓存输入，不是费用估算。

有5次有效响应超过4096输出tokens，最大7840。32k轮没有截断。此前4k对照保存44次尝试：36 completed、7截断失败、1主动中断；另有6条已返回响应被精确引文检查拒绝，不能当成6个不同原子失败。4k轮因预算升级而中断，正式试点未启动，不能拿部分总耗时与完整32k轮比较。此前另有6次接口探针，因此本次Step-5全部阶段共记录96次尝试（6探针+44中断对照+46最终轮），不隐藏调试成本；其中主动中断请求是否计费未知。

排除语义变更后，28个槽位实际输入相同；4k已有26个宿主有效/25个已发布，32k为28/28。两边均已发布的25个判词全部一致。另4槽位因随机性规则澄清排除，4槽位在4k未启动。在32k配置下，本批完成性改善；预算、超时同时变化且缓存热度未控制，不是预算单因素试验，也不足以证明对所有题都能提高准确率。

缓存探针在复制的12份通道输出（8个有判词通道、4个空通道）上重放，远程调用为0；换judge或修改截图字节均被拒绝，原始输出未改。完整工程测试在Python3.12下通过：1977 passed、31 subtests passed（含统一入口与续跑归档测试）。

T003的scope仅一个原子；T016本轮选3个原子，T108选4个。T016/T108目前使用诊断规格，实体门禁均为 REVIEW_REQUIRED，不能靠更改状态位升级为正式成绩。完整题目仍需要正式规格、完整语义覆盖、所需独立对照及未决冲突处理。

## 怎样使用与继续迭代

统一使用仓库 `scripts/judge_quality_pilot.py` 读取任务/变体的三通道配置，沿用现有 judge、merge、validate 和 release 规则：

```sh
python scripts/judge_quality_pilot.py RUN_ROOT --preflight-only
python scripts/judge_quality_pilot.py RUN_ROOT
python scripts/judge_quality_pilot.py RUN_ROOT --report-only
```

预检列出计划判词槽位、不支持的原子及文件/身份错误；不调用模型，也不声称检查了端点余额或可用性。报告从原始通道重新验证，生成 `quality-status.json/md`，分列执行、独立复核、正式准出和下一动作，不把旧merged或手填READY作为真值。真实32k目录的两个离线模式已在封锁judge入口和socket的条件下验收，341个已有文件的内容及mtime均未变。

T108 candidate的主表同时显示原判词4/4 PASS、执行完成和独立复核OPEN，因此总状态REVIEW_REQUIRED。固定种子合法的裁决不会掩盖新的证据缺口。正式状态仍由 `release_readiness` 读取实体核验。

同身份失败续跑曾存在同名过程记录覆盖风险。统一入口现会在重试未缓存的通道前归档原输出并核验逐文件哈希，归档失败不调用judge；成功缓存直接复用。报告显示归档索引，旧merged和耗时摘要保留，最新状态从原始通道重新验证。低层judge独立调用不提供这层归档，因此续跑也统一走该入口。

配置中的model是被评产物模型，judge_model才是评分模型。Step-5采用文档中的32k环境配置，新模型、新规格或新证据用新目录。

后续优先完善通用工作流：评分前检查可执行性，评分后列清完成、缺证、冲突和下一动作。T108音频疑点进入待办，不为一个局部点无限增加实验；也不把这批试点扩成131题全量评分。

现有证据更支持四类瓶颈：拆分前置错误、证据不可达、请求/引文修复放大、各组“完成”口径不一。PR84与历史记录中没有同输入的GPT6.1sol对照，不能据此归因于该模型或同学积极性。难度挖掘继续单独处理。

## 证据目录

最终诊断：`integration-pilot-20261108-step5-32k`；正式局部：`integration-formal-t003-step5-32k`。包括配置、原始响应与修复链、哈希、判词、对账、用户澄清、独立复核、系统测试和复跑脚本。诊断配置引用旧 `integration-pilot-20261108-final` 中的原生capture与负对照源码；跨机复现需一并带走这些目录，以及另行传递的opus5.5源码。凭据不在复现文件中。

旧DeepSeek、4k、初始探针与失败formal均保留，不混成新结果。详见 `process-metrics.md`、`diagnostic-independent-review.md`、`integrity-probes.json`、`conflict-review.json`，以及正式目录的 `readiness.json`。
