# 评估协议质量：接管与使用指南

本目录记录 `codex/evaluation-protocol-quality` 的协议、使用方式与可核验基线。目标是让同一产物、评分点、证据与 judge 的判断准确、可重复、可追溯。难度挖掘另行进行；UNKNOWN 不补零，不能为了压低模型分数改变评分语义。

**最新方法请先看 [评分流程与准出要求 HTML](latest-method.html) 和 [本轮真实任务报告](followup-results.md)。** 本轮补齐父项得分与兄弟项完成度、普通 FAIL 的反例要求、被动视觉观察、原始调用绑定以及图像证据职责。T003 扩展实测暴露了窗口论证错误和宿主误拒绝，不能沿用上一轮的局部高一致率宣布系统已经准确。

上一轮最终选定的 50 个槽位中，48 个首次有效，50 个最终接受；25/25 重复组一致并匹配独立参考。同组首轮基线为 26/50 首次有效。该轮独立记录见 [上一轮分版本实验报告](experiment-results.md) 与 [上一轮脱敏汇总](experiment-results.json)，不能把选定回归当成总体准确率认证。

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

每个原子默认独立判两次，`repeats=2`；静态配置显式使用 `chunk_size=1`，当前实现拒绝未经校准的分组判分。共享截图或执行过程不等于共享判词。混合义务可能需要两个通道分别判断，调用预算应按实际通道槽位计算。

父项已有有效稳定 FAIL 可以为 0，但调度仍完成所有必需兄弟项与重复。汇总中的 `parent_decision_coverage` 只表示父项分数能否确定；`weighted_judgment_completion` 表示所有子项评完的父项权重占比，槽位完成率另计。有效 UNKNOWN 算已判，调用失败、未规划或未执行不算。

正式原子证据校验支持图像的可选 `temporal_role`：省略或 `proof` 保留原有图像时序证明要求；经审核的 `context` 图像仍必须提供，但可由实际 state/event 证明时间关系。角色只由冻结规格决定，不能由 judge 设置。共同要求或所选分支中的任一 proof 仍生效，视频也不能被 context 降级。角色修订须有新规格身份与独立审核。诊断通道的 throughout 连续视觉门控仍保守处理；此字段不代表已经解决连续视觉或观察窗口绑定。

当前不支持的精确几何、音频、视频等义务应明确隔离。路由和 coverage 门控只能检查结构、引用及部分证据充分性条件，不能替代语义审核或证明 judge 的判断正确。

## 2. 接管需要的材料

接管者应取得相互匹配的源码、冻结规格、评估计划、动作计划（如有）、截图与原生证据、通道配置、原始调用目录和参考复核文件。只拿 `result.json` 或旧 `score.json` 不足以认证重复判分。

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
export JUDGE_REASONING_EFFORT=low
export JUDGE_DISABLE_THINKING=0
export JUDGE_MAX_OUTPUT_TOKENS=32768
export JUDGE_USE_CURL=1
```

32k 是初始输出预算，不是实际使用量或完成保证。确需更大预算时可将 `JUDGE_MAX_OUTPUT_TOKENS` 设为 `65536`，使用新的输出目录并重新冻结校准身份；端点是否接受该预算仍须由真实调用确认。输出达到长度上限会被拒绝，不能把截断内容当完整判词。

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

三个配置文件分别指定各自输出目录。pilot 配置中的相对路径按执行时的工作目录解释；跨机接管时应重新生成本地路径配置，保持冻结内容与身份相符。不要把机器专属绝对路径作为公开示例提交。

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

报告写入 `quality-status.json` 与 `quality-status.md`。它重新读取各通道证据，不把旧 `merged.json` 或旧全绿摘要当真值；已有历史摘要保留。只有诊断完成并不表示整题 READY。

### 锁与恢复

三个 judge writer 使用同一套输出锁；同一输出目录已有写入者时会拒绝竞争写入。锁由进程持有，退出后释放，不需要手工删除锁文件来恢复。

中断后使用原 pilot 入口、原配置和原输出根再次执行。它在持有通道输出锁时，先把缺少可用接受缓存的通道复制到相邻的 `pilot-resume-archives/`，记录逐文件 SHA256 并校验副本，再进入 writer；归档失败则不调用 judge。离线预检与只读报告不触发恢复归档。

每次实际请求有新的 invocation 目录，恢复时重用同一个尝试名称也不会覆盖以前的调用。损坏的 JSON 缓存会被保留为带 `.invalid-` 后缀的文件后重新尝试。身份不匹配不会通过改写元数据自动修复，必须另开输出目录。

底层三通道 CLI 可单独运行，但不提供 pilot 的整通道恢复归档。它们仍保留独立调用记录并使用输出锁。遇到鉴权、余额或实际模型身份错误，应处理原因后恢复，不能把这些错误算成游戏 FAIL。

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

## 6. 如何读分母

一次计划槽位是“原子 × 产物变体 × 证据通道 × 一次独立重复”。两次重复构成一个重复组。API 调用数还包括失败与 repair，可能多于计划槽位数。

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

有效 UNKNOWN/UNKNOWN 是三态一致，但没有决定性证据覆盖；失败降级的 UNKNOWN/UNKNOWN 不算有效一致。原始翻转保留在 `raw_verdicts_by_channel`，生产合并为 UNKNOWN。不得使用多数票、补零或另一个通道的稳定 FAIL 掩盖翻转。

静态结果为其他通道保留的 UNKNOWN 占位行，不是静态调用：reader 按 `judged_atom_ids` 汇总，统一验证按冻结计划确定通道分母。混合通道合并的 `repeat_metric_unit` 是“原子在全部必需通道上的一次重复”，不能把它与各通道 API 调用数相加。

coverage 也要分开读：判分完成率、决定性证据覆盖、父项加权覆盖以及题面语义覆盖不是同一指标。视觉／运行时的 `coverage` 字段记录 trigger、branch、window、witness、输入索引、截图标签及缺口；宿主核对实际记录与通道能力。稀疏截图不足以证明整个时间窗口没有事件。

## 7. 冻结 manifest 的独立校准

`protocol_calibration.py` 用于单原子诊断案例。它将参考判断与 judge 输入隔离，并核对实际结果是否属于冻结运行。每个案例在目标通道只能选中声明的一个原子；输出目录不能共享或互相包含。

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

## 8. 旧包、正式门禁与可作出的结论

旧包没有新 receipt 的记录标为 `legacy_unverified` 或 `unverified`，原始判词仍可用于人工回溯。补写字段或复制缓存不能证明此前发生了独立请求。需要新协议认证时应建立新运行，而不是改造历史证据的表面元数据。

诊断与校准始终保持 `formal_ranking=false`；校准报告还明确设置 `accuracy_claim_supported=false`。高一致率不等于高准确率，人工参考匹配也不自动代表总体准确率。旧 score.json 只能用作校准线索。

正式准出仍由 [release_readiness.py](../../scripts/release_readiness.py) 与 [release_artifacts.py](../../app/services/release_artifacts.py) 核对实体文件：完整题目范围、规格语义审核、冲突复核、独立正负对照、可正式计分的候选证据和调用链。`scope_status=READY` 不等于 `task_status=READY`。完整任务范围的批准摘要必须来自外部批准记录，不能从生成报告自动抄回 `--trusted-task-scope-sha256`。

低模型得分不替代质量门禁；高模型得分也不能通过收紧判分或 UNKNOWN 补零解决。难度结果另交挖掘流程。

## 9. 历史基线与本轮实测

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

| 本轮新协议交付项 | 状态 |
|---|---|
| 真实远程校准执行 | V1、V2、最终版分别完成；262 次实际调用，含 repair |
| development／heldout 实际结果 | 首轮固定 48 组、重采集 12 组；V2 选定 18 组；最终选定 25 组，最后一版明确不作新留出集 |
| 重新采集与固定证据对照 | 六题两次执行、60 快照；同版本配对与跨版本参考分开，不宣称逐帧确定性 |
| 远程调用量、耗时、usage | 三版分别汇总于实验 JSON；最终 52 次调用、约 339 秒；token 是 provider 记录，不是账单 |
| 正式准出链演示 | T003 单原子另做 6 次调用；机器曾给局部 READY，独立语义审核后仍需复核，整题不准出 |
| 离线实现回归 | 2,292 passed，31 subtests passed；原始 24 评分点及预处理依赖纳入回归 |
| 总体准确率或整题准出结论 | 未作出 |

首轮 T001/T016 的各一次缺评、V2 T016 的两次缺评、T108 的 UNKNOWN/FAIL 翻转以及最终版两次保守误拒绝均保留。接管时应同时核对 manifest／evaluator 身份、计划分母、首判／repair 分解、原始证据及独立参考依据，不只读取总一致率。

## 10. 仓库内审计依据与回归入口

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
