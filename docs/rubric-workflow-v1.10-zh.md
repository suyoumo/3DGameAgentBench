# v1.10：时序证据校验与固定证据重复判分

本版继续修正联合生成和评分中的具体问题，并提供固定原生证据的重复判分工具。它不证明十题已经完成，也不证明评估准确性或 95% 以上重复一致率已经达标。

## 1. 原子不能把建议操作变成新规则

生成与 advisory 审查共同区分三类数值：真实规则边界、题面明确算例、代表操作目标。前两类保留，第三类用于采集建议。例如迟放规则为 δ > +0.05 s 时速度 55，建议在 +0.2 s 松开；实测 +0.208333 s 仍应按真实输入所在分支核验，不能因没有命中恰好 +0.2 s 而拒绝评分。

题面明确的 50% → 45 m/s 算例仍需验证。契约允许且证据充分时，可用完整实际分支与原生运动联合核验；不能把实测 0.506944 冒充 0.5，也不能以相邻采样替代独立边界分支。未规定的实现选择不应变成永久未决义务；真实冲突、遗漏和评估范围内的能力缺口仍须记录。这些是生成和审查指导，已有冻结规格不会被自动放宽。

## 2. 时序 PASS 必须有对应模态的证据

- `rendered_sequence` 要有同一时钟上的不同时间图像；逻辑状态不能冒充图片。
- `sampled_state` 要有同一时钟上的不同时间实际状态或几何读数；准备状态、重复读数和图片不能充数。
- 不混合不同页面的时间原点。跨 reload 的图像只有共同的真实 host 时钟才可合并计时。
- 持续视觉按冻结契约的采样要求和观察窗口判定。`throughout` 元数据本身不新增逐帧义务；明确要求每帧连续外观时，图片间未观测区间仍是缺口，源码不能补足画面。
- 两次时间观测、持续场景的三个采样点只是结构下限，不等于完整覆盖或足够精度。没有放宽题面亚秒级时限。
- 重复的 `unplannable` 原子/case 声明会被拒绝，避免重复计入诊断。

## 3. 调用结束后回收自身进程，源码省略需验证字节

模型 CLI 使用独立 POSIX 进程组或 Windows kill-on-close Job，普通退出、超时、取消及启动交接取消时均回收本调用的进程树。`*-process.json` 和日志保留状态及清理结果，避免 wrapper 退出后留下实际模型进程。普通退出后的清理失败记录为基础设施故障 `process_cleanup`，不接受该次结果；清理期间到达的取消会在完成回收后继续抛出，不回传成功。Windows 行为有 mock 回归，尚未在本机做 Windows 实测。

源码材料只省略与仓库内两份 Three.js 引擎文件字节完全相同的文件。未知或改动过的同名 `three.js` 仍提供正文；文件名不能证明它是可信库。此变化可能使旧捕获的审查材料与当前版本不一致，恢复或重复工具会拒绝不匹配材料，不能通过补写哈希绕过。

## 4. 固定证据重复判分怎么用

在代码固定的 checkout 中，指定已完成的单个原生 evidence attempt 和全新输出目录：

```bash
python scripts/repeat_atomic_judgment.py \
  --attempt /path/to/evidence/attempt-1-xxxx \
  --output /path/to/new-repeat-experiment \
  --repeats 3 \
  --timeout 1500
```

入口核对原审查、插桩、运行记录、源码、规格和结果绑定，拒绝执行或清理不完整的捕获。它复制证据白名单，不把旧 judgment、旧 result 或失败修复历史传给新判分；旧分不作为真值。首次判分恢复入口仍只接受等待首次判断的捕获，其限制未放宽。

每次重复只进行一次 host judgment attempt，不做纠错重试、不挑选成功结果；大材料可能分批远程调用，但每个 scoped case 只在该 attempt 中判分一次。使用捕获请求记录的 judge harness；它不另选生成模型，也不重新玩游戏。

输出包括：

- `experiment.json`：规格、证据及 evaluator 代码哈希、judge harness 和实验约束。
- `repeat-NNN/`：独立证据副本、判分材料、日志及该次结果。
- `runs.json`：所有成功和失败的重复。
- `report.json`：逐 case 状态、PASS/FAIL 翻转、描述性一致率、每个原子的全部 case 是否测定，以及未决要求。

UNKNOWN、缺失和调用错误不计入有效 PASS/FAIL 一致。全配对一致率仅作描述；单侧 95% 置信下界按每个 case 的不重叠 run pairs 计算，不跨 case 混合。默认三次只能形成一个不重叠 pair，用于发现明显不稳定，不能证明 95% 一致率；即使同一 case 的 59 个独立 pairs 全部一致，也仅在独立同分布假设下得到该 case 的下界超过 95%，不代表全题准确率或同时保证。

这项实验隔离判分随机性。全链路可靠性还需独立重建场景、重新采集证据，并用人工核验案例检查判断是否正确。

## 5. v1.10 交付时的边界

本节记录 v1.10 交付时的状态，后续音频范围支持及当前默认模型见 [v1.11](rubric-workflow-v1.11-zh.md)。当时十题完整 public、五模型评分和 hidden 尚未全部收尾；重复判分工具完成本地回归，真实远端重复实验尚未执行。

当前任务不评估音频。范围外台账、纯音频父项移出分母、混合父项保留非音频部分及旧规格定向迁移仍待实现，不能把此前音频 UNKNOWN 当作正式结果。新规格需明确记载这一评估范围后再冻结；不直接改写旧分或旧规格哈希。

本次本地联合回归 557 项通过，根 CI 对应测试另有 67 项和 30 个子测试通过。覆盖生成、规格、证据校验、原生采集、恢复、重复判分及进程回收；CLI `--help` 和 `git diff --check` 通过。Windows Job 分支使用 mock，其余进程回收包含本机真实子进程测试。CI 上 authoring 模块仍有失败项，不能把上述结果称为全仓 CI 全绿。

## 6. 三候选探索与旧表工具的兼容入口

默认仍按五候选发现 hidden；已有三个候选时，可以在输入准备阶段显式声明 `three_candidate_exploratory`。三个匿名候选必须各有证据且覆盖相同 CP 范围，不能用重复身份或空候选补数。新版 `author_hidden_atomic_rubrics.py` 接收这种请求，将探索范围保存在模型材料、规格和 authoring 工件中，保持 `formal_ranking_ready=false`；默认五候选不增加探索 scope 字段，缺省模式的旧输入仍按原字段归档。三候选范围只描述发现材料，不替代最终五模型共同标准与完整评分。

```bash
python scripts/prepare_rubric_design.py \
  --task-id T003 --requests /path/to/all-round-requests \
  --candidates /path/to/three-candidates.json \
  --discovery-mode three_candidate_exploratory --output /path/to/new-input

python scripts/author_hidden_atomic_rubrics.py \
  --input /path/to/new-input/request.json \
  --public-specifications /path/to/public/CP*/detailed_rubrics.json \
  --output /path/to/new-hidden --harness codex+gpt-6-astra
```

`--public-specifications` 接收每轮实际 JSON 文件的列表，需恰好覆盖全部轮次；示例通配符应替换成实际目录布局。

`audit_rubric_batch.py`、`review_rubric_revisions.py` 和 `decompose_rubric_delta.py` 是旧表的可选批审、固定修订稿检查和小组拆分工具，默认使用 Astra，可显式指定其他模型。它们保留自身的来源与批准验证，不给新版 public/hidden advisory 流程新增审批依赖。差分组不是完整 checkpoint，未选父项仍保留在完整分母；单个批审基础设施失败记录在对应单元，不让其他单元的审查结果丢失。

原生评分继续使用本版完整进程回收、来源校验和时序证据规则。旧表拆分可表达充分录像契约，但原始视频直接判读仍未接入：只有实际送入判分的充分渲染图像证据才能支持相应结论，归档录像不能替代。新版联合生成的 image 要求及音频待办范围均保持。

三候选及旧表工具整合时的本地联合回归为 739 项通过、30 个子测试通过，涵盖原评分链路、三个新 CLI、当时的默认模型与显式 harness、三候选 hidden 范围、批审基础设施失败隔离、取消传播和录像契约的实际图像证据要求。此结果不表示新增真实游戏评分，也不代替前述 CI 与音频待办。
