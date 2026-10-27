# 按每轮原始评分表评测已有游戏

协议：`rubric_cp_v1`。每个 CP 使用自己原有的 prompt 和评分表；此前轮次仅作为理解上下文，不自动追加为本轮评分项。

网页单 CP 操作见[拆分评分点：操作说明](rubric-option-quickstart.md)。

## 数据与流程

已有 `Task Prompts` 下的逐轮文件直接复用。`scripts/prepare_rubric_cp_inputs.py` 从原评分表提取标题和判据，排除人工得分和备注；不会生成或重写题目。标题与判据冲突时两者都保留。现有三条游戏轨迹共 20 个 CP、128 条父评分点；猫咖的生成模型未记录，清单不猜测其身份。

每个 CP 默认由 `codex+gpt-6-astra` 拆分和独立调用复核，再保存完整 `detailed_rubrics.json`。随后默认使用同一模型生成场景、审查和判分，共享调用层的 reasoning effort 为 `medium`；浏览器负责执行原生输入。清单可显式指定 `decomposition_harness`、`progress_harness` 和 `judge_harness`，这些条件进入恢复身份，不能在原结果目录混用模型。

规格随任务持久化，原始父项 ID、文本、权重必须对应。每个原子及其 case 都要映射到测试场景；同一场景可同时检查同一父项的多个原子，各自判定。跨模型比较应使用相同的 `rubric_specification_file`，避免为每个模型重新拆分评分标准。

partial 规格的清单仍须包含 `input.rubrics` 的全部原父项，逐项保留原文与权重；不能删掉未发布父项，也不能添加其他父项。未发布父项记为 SPEC_UNAVAILABLE，保留在覆盖率分母中。

LOGIC 使用契约指定的真实运行状态、事件、几何或画面测量，不能用源码常量替代；VISUAL 必须使用真实渲染图片。时序要求按契约绑定时钟、观察区间和采样；原生事件日志和连续快照分别说明。`record_video=true` 时保存录像；judge 实际接收状态与图片序列，不能宣称读取了未传入的原始视频。

大证据量按完整场景切成独立 judgment 批次，同一 CP 最多并发两批，按原批次顺序合并。每批使用原契约与完整的本批证据，不拆散单场景或丢图；批次失败时取消并等待其他调用退出，整 CP 不发布部分判分。

执行器记录按键下发、观察与截图的主机时间边界，以及导航和截图的页面时钟。导航触发的 response_delay 上界可用期限内完成的原始截图证明，绑定的期限必须来自冻结规格并经复核；这不证明精确首次出现时间，也不适用于准备后的画面、动作触发、轨迹或 throughout。单步或步骤之间发生超过执行器容限的长暂停时，该次取证无效，不计游戏失败。

对于持续按键的失焦测试，`blur` 携带同一个按键名：执行器通过 CDP 关闭 Playwright 强制的 focus emulation，把同一 browser context 的临时空白页切到前台，有界等待并确认游戏页真实失焦后，在临时页释放该按键，再恢复游戏页焦点。原游戏页不会收到这次 keyup；`focus_cycle` 保存真实焦点与可见性。它不是 synthetic `blur` 事件。macOS 的 Chromium 使用 `ARENA_PLAYWRIGHT_HEADLESS=false`；headless 无法产生原生焦点时不能用假事件替代。焦点切换或恢复失败属于取证异常，不计游戏失败。

`hold` / `wait` 可提供只读布尔表达式 `until_js`，在真实运行状态满足条件后结束获取；此时 `ms` 是最大超时。驱动每次最多等待 50 ms 后再检查（另加观察开销），满足后立即松键，中间不截图，并在 `condition_wait` 保存检查时间与结果。条件不能改写状态或调用待测行为；获取成功不证明评分点通过，超时属于评测异常。状态采样继续按 `sample_interval_ms` 运行，条件轮询不会重置采样时钟。

格式、引用、覆盖和证据模态校验不证明 LLM 语义判断准确。原题歧义和不可得证据可产生 UNKNOWN；错误适配器、伪造引用或缺证据的 PASS/FAIL 必须重试，不能自动转换成可发布的 UNKNOWN。

## 结果与计分

- case → 原子 → 父 rubric：有 FAIL 则 FAIL；否则有 UNKNOWN 则 UNKNOWN；全部 PASS 才 PASS。
- 未解决的原文片段保留为 UNKNOWN 诊断，不丢弃。分类角色未知本身不代表功能未知。
- 每 CP 按父 rubric 原权重计算；未给权重默认 1。显式权重必须为有限正数。
- UNKNOWN 不进已判定分母；同时报告项目覆盖率和权重覆盖率。全 UNKNOWN 的 CP 无分数。
- 题目总分为所有 CP 分数的等权平均，另报最终 CP 分数。任一 CP 缺失、失败或无分时，完整题目总分为空。
- 模型或执行器错误属于评测异常，不产生游戏 FAIL。首次失败任务有终态，重评失败仍保留此前有效结果和证据，并单独记录失败尝试。

旧 change 协议报告继续使用原算法。新协议通过 `scoring_protocol` 显式区分。

## 运行

准备全量清单（只读原题和游戏文件，不调用模型；输出目录必须不存在）：

```powershell
.venv/Scripts/python.exe -X utf8 scripts/prepare_rubric_cp_inputs.py --output data/rubric-cp-inputs/my-run
```

对导出的 owner-check 包，用可移植导入器生成本机清单：

```bash
python scripts/prepare_owner_check_inputs.py --package-root /path/to/owner-check --output data/owner-check-inputs
```

它保留原父项，挂载包内最新完整冻结规格，并核对可用的实际 prompt、各导出清单的一致性与正常 preflight。原清单和游戏文件只读；使用最新规格属于新评测，不能宣称重放历史失败时的旧规格。压缩包内简化 `scoring_points` 不能自动替代分工包 `评分表_增强版.json`；也应检查所谓归一化 prompt 是否混入人工评分或模型得分。

本次已准备 `data/rubric-cp-inputs/three-games-20261004/{dirge,gun,cafe}.json`，分别为 7、6、7 个 CP。

先做离线预检：

```powershell
.venv/Scripts/python.exe -X utf8 scripts/run_folder_trajectory.py data/rubric-cp-inputs/three-games-20261004/dirge.json --preflight-only
```

启动更新后的 Arena 服务，让 CLI 和服务使用同一个 `ARENA_DATA_DIR`。新的数据库字段由服务启动时自动添加。正式执行会先检查服务的 OpenAPI 是否支持固定规格，再调用模型：

```powershell
.venv/Scripts/python.exe -X utf8 scripts/run_folder_trajectory.py data/rubric-cp-inputs/three-games-20261004/dirge.json --id dirge-astra-cp-v1 --api http://127.0.0.1:8430
```

枪战、猫咖使用各自清单和不同 report ID。上述正式执行命令会启动模型调用；本次准备和离线预检没有执行它。

中断后以同一清单、ID、服务地址加 `--resume`。成功保存的拆分不重做，已创建任务不重新 POST，已有终态任务会刷新以获取重评结果。输入、游戏或计分代码变化时拒绝恢复；提交状态不确定时保留 task ID 的核对要求。游戏源文件变化会使报告失效，不再给完整题目分数。

清单格式示例：

```json
{
  "scoring_protocol": "rubric_cp_v1",
  "title": "游戏名称 / 模型轨迹",
  "root": "C:/games/example",
  "rounds": [
    {
      "checkpoint": 1,
      "entry": "cp1/index.html",
      "prompt_file": "C:/tasks/example/round1_prompt.md",
      "criteria": [{"id": "cp1.r1", "description": "原始评分点", "weight": 1}]
    }
  ]
}
```

`criteria_file` 可替代内联 criteria；`rubric_specification_file` 可指定已保存的规格，其 `harness` 必须与清单的 `decomposition_harness` 一致。复用旧规格时须声明其实际生成模型，不能改写历史标签。checkpoint 必须从 1 连续。外部规格的原文、历史和 CP 必须与本次输入一致。`checkpoint_concurrency` 接受 1–4，默认 2；内存有限时设为 1。GET 查询最多重试三次，耗尽后仍保存已提交的 task ID，恢复时复用它。

## 取证与判分的运行边界

嵌套 checkpoint 的 HTML 常使用绝对 `/assets/` URL。原 document root 下资源优先；只有该资源不存在时，驱动才从所选入口旁的 `assets/` 提供同名原文件，路径必须留在该目录内。策略保存到 `asset-serving.json`，不下载资源、不修改游戏。启动失败应先核对资源请求，不能直接计为游戏功能失败。

判分材料使用无损紧凑 JSON，保留全部状态、截图和契约。开始任何判分调用前，检查所有批次的完整 prompt 大小，并保存 `judgment-capacity.json`；超限属于评测容量问题。最多两个批次并发，合并顺序固定。

judge 不接收 `request.previous_candidate` 和 `request.repair_feedback`：它们是已拒绝的构建方案与修复提示，不是当前复核通过的计划。完整原请求仍在归档，当前 `plan.json`、冻结规格、全部 runtime 和图像照常提供；build/review 仍可使用原有修复上下文。

条件获取超时会将场景 ID、动作编号、谓词及超时后的真实观察值写入修复反馈，完整诊断保存在 `runtime.json` 的 `acquisition_failure`。hold 失败先释放本次按键；wait 不改变此前持续按住的键，诊断保留当时实际输入状态。它不会将不完整采集变成有效结果，获取失败仍不产生游戏 FAIL。不要只凭 `until_js` 返回 true 证明触发完成：例如接近终点线还需核对实际过线与横向对齐。

完整取证后的已知判分容量失败可通过 `scene_recovery` 重新判分。恢复仍须核验请求、规格、源码、计划、独立复核、插入、驱动、全部采集与图片哈希；不完整采集或存在清理错误的容量失败不满足该路径。旧批次归档另存为 `recovery-source-judgment-attempts`，避免与新判分尝试冲突。通用恢复会重新判分，不默认信任旧批次结论。

### 原子用例依赖的范围

固定规格场景中，每个 `atomic_checks` 条目可用 `prerequisites: [{"atom_id": "…", "case_id": "…"}]` 声明必要的评分先决条件。引用必须属于更早场景中的唯一原子用例，不能引用自身、同场景、未来或未规划用例。仅选择实际必要的机制，并在场景的 `tests` / `source_evidence` 中解释原因；独立复核应拒绝过宽的依赖。

场景的 `depends_on` 保留旧语义：所引场景全部检查的聚合状态都会传播。新计划应优先使用用例依赖，避免把前置场景中无关的声音或画面证据不足传播到已经独立观测到的后续机制。两种依赖若同时出现则共同生效，均不能跨场景借用证据。判分模型只判断当前检查自己的证据，由宿主传播已声明的先决条件；诊断保留 `observed_status` 和具体先决条件状态。旧结果与旧计划保持原版本，不能仅改依赖字段后静默重算为新正式成绩。

### 事件观察与中间状态采样

`observe_js` 继续用于原始、准备后和每次动作后的完整状态观察及截图。启用状态采样时，可选的 `sample_observe_js` 为 hold/wait 内的中间样本提供较小的只读观察；未指定则沿用 `observe_js`。例如，驾驶期间仅采车体几何、比赛进度与按键，待命期间仍采完整动画状态。独立复核必须确认所有需要区间内部证据的属性仍在采样范围内，不能借此省略必要证据。实际采样表达式归档到 runtime，并在完整取证验证时核对。已有采样和截图不裁剪；观察方案改变后重新复核、执行、判分。

### 宿主记录的证据引用

除了 `event_index` / `sample_index`，原子判分可用 `{"kind":"event","record":"navigation"}` 引用本场景原始页面导航；该引用仅限 `trigger_phase=navigation` 的检查。时间记录须完整，画面可见性仍需对应真实截图；导航时间本身不证明游戏对象出现。

`record=pageerror_collection` 或 `record=console_error_collection` 分别引用已完成的未捕获异常、控制台 error 级消息采集。两类采集均从导航前持续到测试动作结束，各自记录范围、开始/结束时刻与事件；控制台消息另含来源位置。模型须逐条归因原游戏或适配器，适配器造成的错误仍使尝试无效，不能算游戏失败。原游戏错误是否影响评分须按具体契约判断。

旧证据可能没有控制台采集器，不能补写“零错误”或仅凭无 pageerror 宣称覆盖了 console.error。已完成的空采集记录可以证明其范围和区间内无事件；它不覆盖所有被捕获异常、未出现在控制台的网络故障或其他浏览器错误。

### 源码检视要求的证据缺口

当前原子证据类型仅支持运行状态、事件、几何、图像和视频，没有静态源码检查通道。原评分点明确要求源码坐标表或禁止调用某函数时，不能以运行坐标正确或重放一致代替。无法用当前证据类型表达的原要求应逐字保留在 `unresolved`，写明源码证据通道缺失，继续计入父项覆盖率分母并保留 UNKNOWN；同一父项可表达的运行属性继续拆分。生成、修订与独立复核须使用相同边界，避免一方正确保留 unresolved、另一方因要求明确而反复判漏项。

这不表示源码要求已通过或无需检查。若后续增加源码证据协议，须记录原件路径、内容哈希和精确引用，独立校准后发布新版规格及评分；旧结果不静默改分。

### 判分进程中断后的完整取证恢复

磁盘耗尽或宿主退出可能发生在全部场景已采集、最终判词尚未落盘时，甚至来不及写 `invalid.json`。此时不能仅凭队列的 `running` 字段重新跑游戏，也不能复用部分批次的旧判词。

宿主先确认原 worker 已停止并持有该题/模型/CP 的任务锁，再在原目录外登记中断：`status=interrupted_during_judgment`、`worker_stopped=true`、原 attempt 的绝对路径、所有文件的 SHA256 字典 `source_file_sha256` 和非空 `reason`。通过 `evaluate_scenes(recovery_from=..., recovery_interruption_record=...)` 显式提供该登记。登记是调用方对进程状态的确认，恢复器本身不探测远端 worker。

恢复入口仍核对完整输入与规格、原游戏哈希、独立复核时的实际材料、插入审计、全部动作/时间记录、截图和视频。该模式只接受没有最终判词/结果、没有旧拒绝记录、没有清理异常且已经进入判分的目录；任何缺失或变化都拒绝恢复。通过后复制到新目录，完整保留原件及旧批次文件，所有批次重新判分。旧判词移入独立归档，不进入新判分上下文。恢复失败属于评测异常，不计游戏 FAIL。
