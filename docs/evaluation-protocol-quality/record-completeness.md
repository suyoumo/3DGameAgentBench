# 评估记录检查：模型、tokens、耗时与复核证据

更新：2026-11-09。结论：**API、Codex CLI 和外部 agent 现有统一的模型、参数、tokens、耗时与复核入口。外部回报和本机文件核验保留各自来源，不冒充 provider 回执。记录完整不代表判词一定正确；这次不增加准出门槛。**

本轮最终根测试：**3,358 passed、31 subtests passed**，2条既有依赖警告。上一版自动汇总为3,267 passed；本轮本地回执、请求参数与复核页的验证记录见 [本轮验收](record-completion.json)。HTML只做静态检查，未新增浏览器视觉验收或在线准确性实验。

此前逐调用已保存实际请求、原始响应、usage、图片身份、解析和宿主校验，但汇总成本依赖实验脚本和人工计算。普通场景、静态、视觉、运行时三个通道现在都会自动写入 `evaluation-record.json`，结果元数据中也有摘要。`evaluation-records/` 保留每次执行的摘要，重启或缓存读取不会覆盖历史账目。质量报告同时显示各通道的模型、tokens、调用耗时与未知项。

## 日常需要保留什么

| 要回答的问题 | 最少需要的记录 | 本次处理 |
|---|---|---|
| 谁在判分 | 请求 judge、实际返回模型、temperature、top_p、top_k、输出预算、推理参数；被测产物模型另列 | 分开 `requested_models` / `actual_models`；参数逐项保存值、来源及发送状态，实际模型未返回时不能用请求值补填 |
| 花了多少 tokens | 输入、输出、总量；失败和修复也计入；缺失 usage 数量 | 按唯一 invocation 去重，兼容别名和恢复副本不重复计算；缓存、推理tokens作为子项，不再加到总量 |
| 花了多久 | 单次调用耗时、调用累计、并发调用跨度、当前执行墙钟时间 | 新 API 调用使用单调计时；旧记录按 UTC 起止推导并标明来源。429退避计入当前执行墙钟，不伪装为模型生成时间 |
| 怎样复核判词 | 冻结题意和原子、原始源码/引用、实际收到的图像、动作和状态、原始判词、宿主接受/拒收 | 摘要给出逐调用文件位置，沿现有 prompt、request、runtime、input-bindings、host-validation 复核，不再复制一套证据 |
| 准确与否由谁判定 | 参考依据、具体反例、复核结论以及原调用引用 | 保留现有独立复核和冲突记录；provider完成、宿主接纳和语义正确分别看，不能互相替代 |

视频、全量逐帧画面和每个原子的全套正反例不属于所有日常题目的强制材料。时间、运动或遮挡问题按具体评分点补需要的证据；静态点不强加截图，视觉点不能拿源码常量当画面事实。

## 统计口径

- `all_recorded` 是所选输出目录内保留的全部唯一调用，包括失败、修复和旧缓存的历史调用。
- `this_run.new_calls` 只算本次新产生的调用。恢复时复制的旧 invocation 仍属于历史成本；缓存读取不产生新独立样本。
- `tokens.*.known` 是可读取的已报告量，来源区分 provider 响应、CLI 结构事件、外部 agent 自报和旧记录，另列 `unavailable_calls`。所有调用都缺用量时为 null；“本次新增调用为零”时新增消耗为零。删除或未保留的历史调用无法重建。
- `call_seconds_sum` 是逐调用耗时之和，可能因并发而大于实际经过的时间。`recorded_call_span_seconds` 是已记录调用的最早开始到最晚结束；跨天续跑会含停机间隔。
- `this_run.wall_seconds` 是本次评分函数的经过时间，包含函数内取证、校验、重试和等待；不包括前后的统计扫描/写入、入口调用前的排队或另行制作评分点。旧档案没有这个值，不事后猜测。
- `by_role` 区分 build、review、judgment；`by_model` 分开请求/实际返回模型。结果原有的 `model` 仍表示被测产物模型。
- 统计是辅助记录，不改变分数、UNKNOWN、双判、父子项完成要求或准出规则。

## 请求参数怎样记录

`process.json` 与摘要中的 `request_parameters` 包含 `source`、是否观察到完整请求的 `complete_request`、原字段名和值组成的 `sent`，以及便于比较的 `fields`。从实际构造的请求读取，不靠回忆配置或猜服务端默认值：

| 状态 | 含义 |
|---|---|
| `sent` | 已知请求确实包含该字段；保留 `0`、`false`、空数组和显式 `null` |
| `not_sent` | 请求可读，但没有发送这个字段；服务端实际默认值仍未知 |
| `unknown` | 没有完整请求或外部回报，无法判断是否发送 |
| `ambiguous` | 同时出现多个输出预算字段；逐一保留，不擅自选优先级 |

输出预算兼容 `max_tokens`、`max_completion_tokens`、`max_output_tokens`，统一在 `fields.max_output_tokens` 下展示，原名仍保留。`reasoning_effort`、`reasoning`、`thinking`、seed、停止序列等也按原值保留。此改动没有新增模型参数或调高调用预算。

API 请求参数同时进入运行身份与逐次回执；摘要被改动而原请求未变时核验失败。CLI 使用 `source=cli_configuration`，只记录宿主明确传入的控制项，其他 HTTP 参数为 `unknown`；外部 agent 记录其绑定回执中报告的参数。它们不证明服务端实际执行了这些设置，也不把已知 CLI 参数误称为完整 HTTP 请求。CLI／外部传输的重复身份使用宿主派发配置；可选回执有无或自报差异不会改变评分，差异保留在审计摘要。

## CLI 与外部 agent 回执

每次调用保存到唯一 `invocations/<id>/`，兼容旧的 `*-process.json`。请求、prompt、图片、原答及结构日志分别保留哈希，重试和失败各有记录，副本不重复计数。

- Codex 使用 `exec --json`，只读取顶层 `turn.completed.usage`；需要对应的 `turn.started`。从 `input_tokens + output_tokens` 计算总量，缓存和推理子项不重复相加。缺终态、失败、重复终态或计数异常保留问题，用量未知；不从模型文字猜数字。CLI 未提供可核实的实际模型时留空。
- CLI 的耗时包括进程内工具执行，不能称为纯模型生成耗时；外部 agent 的耗时从请求开始计到读取答复，明确包含等待。取消和超时都有终态。
- 外部桥接会同时写 `*-agent-request.json`，其中有调用 ID、prompt 哈希、输出文件名。可选回执与实际原答字节绑定；缺失、格式错误、绑定错误或不可读取不否定有效判词，用量/模型未知并保留可观察的问题。
- `record_verified` 只表示本机记录字节一致。外部模型和用量注明 `external_agent_reported`，不提升现有正式计分资格。

外部 agent 若能得到用量，可按下例写 `*-agent-receipt.json`。ID、哈希和模型值必须来自本次真实调用；以下数值仅作格式示例。`request_parameters` 是实际发送的原参数对象，未知时写 `null`；没有 usage 时写 `null`，不要补零：

```json
{
  "schema": "external-judge-receipt/v1",
  "invocation_id": "copy_from_agent_request",
  "prompt_sha256": "copy_from_agent_request",
  "verdict_sha256": "sha256_of_exact_verdict_file_bytes",
  "actual_model": null,
  "request_parameters": {"temperature": 0, "top_p": 0.9, "top_k": 40, "max_tokens": 32768},
  "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
}
```

先写好回执，再原子发布 verdict 文件，避免宿主读到半成品。没有回执仍兼容原来的 verdict-only 协议。旧目录已存在 verdict 时拒绝静默复用，应使用新的调用目录。

## 真实记录对账

没有调用模型，也没有改写历史记录。使用新工具读取之前的原始请求、图片字节、响应和usage，对账 **88 个唯一 invocation**，校验问题为 0。机器摘要见 [record-completeness.json](record-completeness.json)。

| 历史实验 | 调用 | 已报告输入 / 输出 / 总tokens | 未知usage | 调用累计 | 调用跨度 |
|---|---:|---|---:|---:|---:|
| T016完整父项48槽 | 80，含32次修复 | 4,568,997 / 605,408 / **5,174,405** | 3次 | 7,962.36秒 | 4,417.52秒 |
| 标题A/B 8槽 | 8 | 322,972 / 34,291 / **357,263** | 0次 | 382.06秒 | 211.82秒 |

85次返回的实际模型均为 `step-5-preview`；3次连接失败未返回实际模型或usage。失败消耗仍然未知，已知总量不能当作完整账单。上述耗时来自历史 UTC 记录，不宣称历史已有单调计时。

80次调用中的77次provider完成，**不等于77份有效判词**：完整父项实验最终只有38个槽被宿主接纳，语义复核仍发现2个误PASS。A/B两臂结果、误判和解释错误也原样保留，见 [完整父项](complete-parent-results.md) 和 [标题对照](title-input-ab-audit.md)。

本轮再次核对以上88次调用，并加入T003负例的2次真实调用。原88次的全部聚合结果保持一致；T003修复了把 `capture-process.json` 算成第三次判分的问题，正确已知用量为96,731 tokens，不再虚增一条未知usage或约2.28秒判分耗时。90次请求均为 `temperature=0`、`max_tokens=32768`，`top_p/top_k=not_sent`。审计读取的806个历史文件前后哈希一致，未修改旧记录。

最终代码又合并核验了这些记录与视觉索引，90次调用没有记录问题，150个复核引用全部匹配；本次检查的876个历史文件前后哈希一致。两次只读检查不是新的评分样本，不能扩大准确率分母。

CLI路径用真实本地子进程生成结构日志验证，外部路径用本地生产者写回执验证，均未联网。当前历史包没有可用的真实Codex／外部agent判分日志，因此没有声称完成这两个通道的新在线实测。

## 怎样使用

新评估会自动产出摘要。检查旧包时运行只读汇总，输出到一个新的派生文件：

```sh
.venv/bin/python scripts/report_evaluation_record.py /path/to/evaluation-output \
  --verify --output /path/to/new-evaluation-record.json
```

`--verify` 重新核对请求、图片、响应、解析和usage绑定；不调用judge，不改旧判词，不重新计算得分。失败响应有usage时也会核对原始响应；校验失败的记录不会进入已知token总量。自动汇总只读取元数据，深度核验按需执行，避免每次续跑重复读取大请求。

需要本机复核页时追加 `--html /path/to/new-report.html`。用 `--reviews` 和 `--evidence-root` 可以关联 [现有视觉复核索引](visual-review-index.md)：8条明确问题、9条单列的采样充分性分歧，保留原判与反例。150个证据引用均核对了实际文件字节的SHA256；缺文件和哈希不符会提示，不静默删行。

仍然无法从本地补全网络未返回的usage或CLI没有输出的实际模型。这些值继续未知；视觉误判、参考分歧和小样本边界也原样保留。本次完成记录和查阅功能，没有宣称消除视觉误判。
