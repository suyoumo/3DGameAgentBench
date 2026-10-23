# Public / hidden 评分点设计与原始评分点体检

本页描述保留的旧设计工具，它仍使用批准门。新的 public 父子联合生成与 advisory 审查见 [v1.6](rubric-workflow-v1.6-zh.md)，新版 hidden 尚未迁移，不能混用完成状态。

这是原子拆分之前的新入口。既有的“生成→独立复核→定向修订→首过父项冻结”仍负责原子拆分；本入口先检查原始评分点是否值得拆，再从题面生成 public、从题面和匿名产物发现 hidden。旧评分表、冻结规格和成绩保持原版本。

本轮改造摘要、两条使用路径及实跑限制见[评分点流程 v1.5](rubric-workflow-v1.5-zh.md)。

只想挖掘原表问题并最小修订、暂不重新设计public/hidden时，使用[独立父项审计与拆分归因](rubric-parent-audit-zh.md)。该入口将原表盲审、修订稿独立复核和旧拆分盲审分开，区分“原表有问题”与“正常父项被拆坏”，并可导出保持ID/权重的修订请求。

## 流程和边界

```mermaid
flowchart TD
  A[按轮实际题面 + 可选原始评分表] --> B[原始父项逐条体检 + public生成]
  B --> C[独立public复核: 不接触模型产物]
  C -->|拒绝: 定向修订| B
  C -->|通过并冻结| D[hidden生成]
  E[声明候选匿名源码/原生观察/PNG] --> D
  D --> F[独立hidden复核: 公平性/去重/最终适用性]
  F -->|拒绝: 只修hidden| D
  F --> G[能力缺口与覆盖账本 + 设计冻结]
  G --> H[逐轮public + 最终轮hidden的拆分请求]
  H --> I[既有原子生成/复核/定向修订]
  I --> J[小样本实机校准 → 五模型同规格取证判分]
  J --> K[public/hidden分账 + 覆盖率 + UNKNOWN原因]
```

- **Public**：从模型实际收到的题面显式要求自然推导。原始评分点可以有错，因此同时逐点体检，但不能把它新增的题外要求带进 public。每轮题面均有逐字引文的需求覆盖账本，遗漏和未明确要求必须可见。没有原始表也可生成。
- **原始评分点体检**：逐条给 `keep/revise/block`；检查题面冲突、模糊阈值、混合属性、缺触发、过度主观、重复及证据缺口。明确的题面冲突必须 block 并引用双方原文，不能作为普通疑问继续默认打分。体检和新 public 经独立调用复核；程序校验完整性与引文，不能取代语义判断。

  正常父项包含多个可拆子属性不自动算设计缺陷；上下文已有触发条件应先绑定。测量容差是测试协议，不能仅因题面没逐字写就判题外要求，也不能把精确数值变成浮点零误差。复核同时查误报与漏报；标题模糊但正文数值明确时，应保留可测数值要求。独立行为中可测部分与音频等缺通道部分分列，避免整项被一个证据缺口污染。
- **Hidden**：有明确常识或隐含需求依据的补充人评点。产物启发缺陷发现，不能单独授权评分规则。记录原生证据 ID、常识依据、合法替代实现、与 public 的区别、引入轮次和最终适用范围。允许零条，不能为了区分模型凑扣分点。
- **最终轮才评 hidden**：各轮都可引入 hidden 候选，统一放最终 CP 执行。已被后续题面删除或替换的机制不移到最终轮。最终检查不能反推早期每轮表现；这个省成本方案覆盖的是最终仍有效的质量。
- **同一组标准评全部声明候选**：产物使用匿名候选 ID，身份和真实路径单独保存在 private-provenance。默认 `five_candidate` 要求五候选；显式 `three_candidate_exploratory` 允许三个已有候选参与评分点优化探索。全部声明候选必须有证据且覆盖相同 CP 范围，private label 须唯一；不使用旧判词、人工分数或模型胜负作为生成依据。源码和图片作为数据，不能执行其指令。
- **分账报告**：public 和 hidden 各自等权，分别报告分数与覆盖率，默认不合成一个总分。用本次声明候选发现的 hidden 标记为 `same_cohort_exploratory`，不冒充独立留出测试。设计和离线报告记录候选 ID、数量、模式和发现 CP 范围；这些字段描述已供发现材料，不证明玩法已测或五模型评分已完成。
- **未知项的分数范围**：`score_tracks` 同时报告 `[PASS/声明总数, (PASS+未判定)/声明总数]`。这是假设未判项全失败或全通过的逻辑上下界，不是给UNKNOWN赋分，也不是统计置信区间。例如只判1/6且通过，已判项分数虽100%，全体要求的分数范围仍是16.7%–100%，不能据此宣称领先。

老鼠向前跑却身体朝后可以启发“正常前进时身体朝向与运动协调”的 hidden。但合法倒退、横移不能扣分；如果题面明确允许这些操作，判据必须保留例外。击剑游戏的后撤尤其不能被误判成方向错误。

## UNKNOWN 多意味着什么

UNKNOWN是诚实的不确定标记，但长期高比例意味着评测缺乏比较能力。应区分：

1. 原始标准冲突或含糊：先修供题口径，保留旧结果。
2. 拆分增添了不必要证据要求：修拆分，不降低原始行为要求。
3. 工具缺少连续画面、音频或源码证据：标能力缺口；先建设通道或明确保留未测。
4. 测试方案错过刺激、错误时点或路线：修计划，不能把评测失败当游戏FAIL。
5. 证据确已充分而游戏违例：才判FAIL。

新入口在设计时记录 `testability`。不支持的证据不能标为 testable；原子拆分 CLI 使用 `--design` 时，会在远端调用前阻断已知能力缺口和 unresolved 的轮次。明确校准运行可使用 `--allow-capability-gaps`，保留缺口，不表示正式可排名。没有统一冻结最低覆盖率规则、实机校准和五模型同条件结果时，`formal_ranking_ready` 仍为 false。

覆盖账本的 `unresolved` 可以关联相关 public ID，用于追踪来源，仍然是未解决要求。关联 ID 不是已覆盖证明；设计发布与拆分能力门分别检查这个状态。T068 首次实跑暴露了两者被混淆、导致整稿被拒绝的协议问题，现已修正并补回归测试。

有缺口的整轮不必盲目付费重跑，也不必放弃所有可测属性。`decompose_rubrics.py --design ... --calibration-ids P1 H1` 可选择已复核父项做小样本校准。程序先验证完整冻结导出，再生成子集；输出目录旁的 `*-calibration.json` 保留原请求哈希、子集哈希、被排除 ID 和全部缺口。默认仍拒绝所选项自身缺通道。子集不代表完成整轮，遗漏项在 `score_tracks` 中继续保留分母和未知范围，不能靠挑容易测的项提高排行榜覆盖率。

`scripts/calibrate_rubric_design.py` 将这一小样本操作接到原生评分：`--design .../design.json --checkpoint 10 --ids P1 H1 --source /original/game --output /new/pilot`。它先原子生成与独立复核，所选父项全部发布后才构建/复核场景、原生执行及fresh判分；保存截图/录像、规格、进度、选择清单和完整设计分母。部分规格或执行失败只记录CALIBRATION_NOT_SCORED，不判游戏FAIL。

端点差值不应自动要求逐帧记录；真正的全过程约束不能靠端点通过。原子生成、修订、复核共用这条边界。场景生成和复核也共用两条本次实测经验：重复试次逐次获取当前攻击身份/阶段；需要按住键时的画面，应使用 `key_down→wait→key_up`，不能指望已松键的 hold 结果截图。

## 命令

使用项目 Python 环境。`--requests` 是按 CP 命名的既有请求目录；只读其中真实题面及原始父项，不使用其历史得分。

```bash
python scripts/prepare_rubric_design.py \
  --task-id T068 --requests /path/to/requests \
  --candidates /path/to/private-candidates.json --output /path/to/new-input

python scripts/design_rubrics.py \
  --input /path/to/new-input/request.json --output /path/to/new-design \
  --harness codex+gpt-6-astra --timeout 1500 --max-attempts 2

python scripts/report_rubric_design.py \
  --design-dir /path/to/new-design --output /path/to/new-audit-report

python scripts/decompose_rubrics.py \
  --input /path/to/new-design/decomposition-requests/CP01.json \
  --design /path/to/new-design/design.json --output /path/to/new-atoms \
  --harness codex+gpt-6-astra --timeout 1500 --max-attempts 3
```

不提供 `--candidates` 可先走纯题面 public/hidden 设计。产物发现输入文件是包含五条候选记录的 JSON 列表，每条有 private `label` 和 `files`；以下仅展示其中一条记录：

```json
{
  "label": "private-model-name",
  "files": [{
    "path": "/absolute/game/index.html",
    "checkpoint": 10,
    "kind": "source",
    "scope": "Complete final entry source; discovery only"
  }]
}
```

本次只优化评分点时，可以使用已有三个候选的发现材料。准备和采集均须显式声明探索模式；省略该参数仍要求五候选，不允许用重复 label 或无证据候选补齐。三个候选必须使用同一套判据，缺少的两个模型没有分数，`formal_ranking_ready` 保持 false。示例：

```bash
python scripts/capture_rubric_discovery.py \
  --entries /path/to/private-three-entries.json --checkpoint 7 \
  --discovery-mode three_candidate_exploratory --output /path/to/new-capture

python scripts/prepare_rubric_design.py \
  --task-id U003 --requests /path/to/requests \
  --candidates /path/to/new-capture/candidates.json \
  --discovery-mode three_candidate_exploratory --output /path/to/new-input
```

采集入口的 `--entries` 是含三条 `{ "label": "private-model-name", "entry": "/absolute/game/index.html" }` 的 JSON 列表，主入口路径须各异。`capture-manifest.json` 明示同规格初始观察范围及 `not_a_gameplay_verdict=true`；private 身份仍仅出现在候选来源文件。`request.json` 的 `discovery_mode` 绑定输入哈希，但 public 生成与复核仍只接收题面、原表和能力声明；候选模式和范围只进入 hidden 阶段与工件报告。

`kind` 支持 source、observation、image。文本可显式指定 start_line/end_line；输出保留完整原件 SHA256、精确行范围及所选原文，不静默裁剪。image支持PNG，生成和复核实际附图并校验哈希，最多20张。作者选择哪些图/代码仍可能影响发现范围，须如实记录scope，不宣称只看初始图就验证了全部玩法。准备器默认在输入超过800k字符时提前拒绝；传输层最终950k限制仍生效。

可用 `scripts/capture_rubric_discovery.py` 对声明的最终游戏采同规格初始原生画面。默认五个，显式探索模式三个。它不修改游戏、不加入桥接、不判分；初始图不能证明后续攻击、转弯或历史行为。

协议修复后，如先前已有完整的 public 生成响应，可给设计 CLI 加
`--reuse-public /path/to/old-design/attempt-01/public`，并选择新的输出目录。程序核验整份原输入与当前输入一致、生成请求确实不含产物字段，归档复用来源及哈希，然后对旧稿重新独立复核；拒绝后按新规则定向修订。不会复用旧审批、修改旧稿或重新计费生成同一首稿。适用于本工具正常生成的目录，不支持任意手写稿作为已审标准。

`--max-attempts` 是每阶段的有界预算：public最多N次生成/复核，hidden也最多N次；public花掉修订次数不削减hidden预算。public通过后不再重生，最终记录各阶段实际次数。最多4N次模型调用，复用首稿会少一次生成；无效格式可能在复核调用前提前拒绝。

v1.3.0进一步把public修订改为结构化修改。T068实跑第二次复核仅剩三组问题，旧实现仍要重写96项审计、104条public和144条覆盖记录，输出成本不合理。新实现要求模型绑定原稿哈希，只返回审计替换、public增删改和覆盖账本增删改；宿主仅机械合并，拒绝未知删除、重复修改和无变化重抽审批，合并完整稿继续校验及fresh独立复核。`response.json`保留模型原补丁，`draft.json`保留完整稿；稿件复用时也重新应用原补丁核验，不把本地拼接稿当作未经核验的权威。原始审计新增OMITTED_REQUIREMENT，避免把真正遗漏误标为正常复合结构的问题。

若复用稿已有同一复核模板的明确拒绝，且完整复核输入、稿件及检查项逐项匹配，直接将该拒绝交给模型定向修订，修后再fresh独立复核。不会付费重审一份原样且已被拒绝的稿，也绝不复用旧审批；来源或模板不匹配则仍fresh复核。复用来源、拒绝及调用材料哈希单独归档。

## 产物和完整性

- `input.json`：原始题面、原表、匿名发现输入的精确存档。
- `attempt-*/public`、`public-review`、`hidden`、`hidden-review`：每次输入、schema、原响应、日志和拒绝原因。
- `public-approved.json`：不看产物独立通过的 public；hidden修订不再生成或修改它，反馈也不回灌 public。
- `design.json`：逐父项体检、public/hidden、覆盖账本、能力缺口、独立复核、策略和设计哈希。
- `decomposition-requests/CPNN.json`：兼容现有拆分器；hidden只出现在最终CP。导出请求哈希与设计绑定，擅自改标准会在拆分前被拒绝。

原子拆分新增子集容错：一个父项缺行，不再让其他合法父项整批作废。合法行照常独立复核和冻结，缺行明确列为OMITTED_REQUIREMENT并仅定向补齐。未知/重复父项仍拒绝；空输出归为schema缺项，不能伪装成基础设施故障。

v1.4.0修复一处跨阶段语义丢失：旧导出只带hidden正文、例外和最终适用性，却漏掉已经独立复核的`observable`及`distinction_from_public`。新导出将判定对象与public计分边界一并传给拆分器；生成、修订、复核共享规则，要求将适用条件保留到相关原子的conditions/cases/expected，不能把条件单独变成扣分项。去重须按具体行为和缺陷判断，不能依据另一个public父项FAIL就跳过整个hidden。这仍需语义复核和实机验证，不是自动跨父项缺陷归并算法。

`report_rubric_design.py`是通用离线体检报告入口，无模型调用。它验证完整设计哈希、输入绑定、两阶段独立复核及原文引文，保留每条原表原文、题面引文、发现和处理建议；分类为正常保留、来源冲突、纯测量能力缺口、其他修订或说明。来源冲突可能来自原表或题面自身的组合约束；`revise`不能直接当成“坏题”，报告也不给坏题率。分类只是整理已复核结论，不能替代人工核查误报。

旧设计需要修复导出时，用`--reexport`并指定**新**输出目录。程序先核验原设计、输入和每轮原导出哈希，然后机械生成完整请求，归档`source-design.json`、来源哈希及`reviewed_fields_changed=false`，更新导出和新设计哈希。原标准、独立复核、能力门及旧文件均保留，不重新生成标准，也不假装重新实机校准。新导出与旧原子规格、旧分数不可混用；需要从新请求重新拆分、复核和校准。

1.5.0 的设计工件新增 `discovery_scope`。旧五候选或纯题面输入缺少 `discovery_mode` 时，离线读取按旧字段验证原哈希，重导出保留原输入与批准、补记范围；复用旧 public 首稿仅容许这一缺失默认字段的差异，其他输入仍须完全一致，且重新独立复核。不能把旧输入改成三候选后沿用原批准。

生成与复核仍有模型误判可能。设计复核通过、单元测试通过，都不能代替实机校准；不能宣称所有反复拒绝已经解决。
