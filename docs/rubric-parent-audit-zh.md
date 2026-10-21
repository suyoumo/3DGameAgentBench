# 原始父项审计与拆分归因

父项正确不保证拆分正确。父项有缺陷、拆分新增约束、工具缺证据、场景方案错误是不同问题，可以同时发生。失败次数不能直接当作根因占比。

本轮改造全貌、两条使用路径、模型设置及 T068 实际试跑限制见[评分点流程 v1.5](rubric-workflow-v1.5-zh.md)。

## 拆分前：独立体检原表

`audit_parent_rubrics.py` 是独立轻量入口，不重新生成 public/hidden，也不看原子规格、游戏产物或旧分数。它只处理当前 CP 原表，完整题面与 history 用于解释含义和检查前后冲突。

1. 审计每个父项的物理量、参考系、判定时点、条件可达性、歧义、重复、遗漏、题外要求及合法例外。
2. 每条发现记录来源层 parent/prompt/measurement、原表与题面引文、解释、具体误判反例和处理建议。
3. 正常项 keep，原文不变。题面依据唯一、可明确修正的原表项 revise，输出最小完整修订稿。题面自身有未决冲突时 block，不猜作者意图。
4. 新的独立调用复核全部父项，既查漏报，也查“把正常项挑成坏题”的误报。核对修订是否保留未受影响的要求，是否借修题新增/删除标准。
5. 拒绝后给同一原稿和具体反馈定向修订；原样被拒稿不重新抽审批。预算有界，首次通过即冻结。

正常复合父项不因包含多个属性而判错；亚秒级玩法不因难执行而判错。证据通道不足记 measurement，kind=UNSUPPORTED_EVIDENCE，保留原标准为 keep，不改成更容易的玩法。明确原表冲突可以在题面依据唯一时修订，但原表原口径不再用于新评分；题面也冲突时只能 block。

```bash
python scripts/audit_parent_rubrics.py \
  --input /path/to/original/CP01.json \
  --output /path/to/new-parent-audit \
  --harness codex+gpt-6-astra --timeout 900 --max-attempts 2
```

输入使用既有拆分请求结构：checkpoint、task_prompt、rubrics、history。可用 `--capabilities /path/to/capabilities.json` 显式声明下游能力，格式与 public/hidden 设计的 Capabilities 一致。默认没有连续状态、连续画面、音频或源码判分通道；源码作为场景构造参考不等于源码要求可计分。

输出包括 `input.json`、各次 audit/review 的请求/schema/响应/提示词及传输日志、`parent-audit.json`、可读的 `parent-audit.md`。所有父项必须出现一次，ID、顺序、权重、题面和历史由宿主保留，模型只能建议文本修订。任何 block 均不导出整轮的 corrected-request.json，不通过删掉难项降低分母。完整审计仍保留正常父项与明确修订建议，可在裁定后生成下一版。

没有 block 时，输出 `corrected-request.json`。它仍不表示实机可测。测量缺口在进入拆分前默认阻断，显式 `--allow-capability-gaps` 只允许探索校准，不解决缺口、不赋游戏分数。

```bash
python scripts/decompose_rubrics.py \
  --input /path/to/new-parent-audit/corrected-request.json \
  --parent-audit /path/to/new-parent-audit/parent-audit.json \
  --output /path/to/new-atoms \
  --harness codex+gpt-6-astra --timeout 1500 --max-attempts 3
```

`--parent-audit` 重新核验审计哈希、独立复核覆盖和修订导出，拒绝旧父项、手改文本或不同题面混入。它与 `--design` 是两个入口，不同时使用。已有 public/hidden 设计工作流保留；需要重新设计时，可把修订后的各轮请求作为该工作流的原表输入，保留上游审计目录以追溯改动。新入口不会自动迁移旧队列、原子规格或分数。

## 拆分后：与父项审计分开复核

`audit_rubric_split.py` 用新的一次语义复核检查旧冻结拆分；复核者只看当时的原请求与原子候选，不看父项审计结论和修订稿，减少相互迎合。复用已有完整的 SemanticReview 协议，逐项检查原文、requirements、expected、conditions、evidence、observation、cases 与 unresolved。

```bash
python scripts/audit_rubric_split.py \
  --parent-audit /path/to/new-parent-audit/parent-audit.json \
  --specification /path/to/old/detailed_rubrics.json \
  --output /path/to/new-split-audit \
  --harness codex+gpt-6-astra --timeout 900
```

旧规格必须完整匹配所审原请求；不能拿修订后的父项与旧原子比较后宣称拆分改错了，也不能静默忽略未发布父项。目前这个诊断入口要求完整规格；部分规格须先明确审计范围，不能直接混入全轮结论。

宿主在两次盲审结束后机械对照：

| 原父项审计 | 拆分复核 | 应解释为 |
| --- | --- | --- |
| keep | 无发现 | 暂未发现语义问题，仍需校准 |
| keep | 有具体差异 | 重点排查拆分新增、削弱或错误证据契约 |
| revise/block | 无发现 | 原表问题可能被忠实照搬，拆分通过不证明原表正确 |
| revise/block | 有具体差异 | 两层分别核查，不能自动只归一个原因 |

输出 `split-audit.json` 保留逐父项原审计状态和拆分问题、原文、原子ID、具体反例。`split_issue_on_kept_parent` 是两次评审的诊断交集，不是机器证明，仍须核查反例。不会修改旧规格、重新赋分或替作者修订原子。

典型问题：父项只要求“按R后比分归零”，拆分添加“200ms内归零”，一个300ms完成的合法实现会被误拒；父项只要求结果页显示最终比分，拆分要求整个结果区间每一帧都采截图，会制造额外取证门槛。相反，父项明确要求整个区间无穿模时，不能为了降低UNKNOWN改成仅首尾不穿模。

## 修订之后

原表修订、public/hidden重新设计、原子拆分分别留版本。对受影响父项重新拆分、复核、实机校准，再对五模型按统一版本重评。原游戏生成产物可复用；旧分数不能直接挂到新规格。以有效判定覆盖、语义误判、成本和可恢复性验收，不以 completed 数量验收。

本工具发现质量依赖模型复核；通过结构检查不能证明没有漏报和误报。首次真实试跑应纳入已确认冲突、正常父项和“父项正常但拆分变严”的对照，不把构造测试等同于真实数据集检出率。
