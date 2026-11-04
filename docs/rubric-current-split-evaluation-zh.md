# 3DGameAgentBench：当前评分点拆分与评估流程方案

> 基准版本：`main@3157773`（PR #76、#77 已合并）  
> 适用范围：macOS；以当前代码为准，不以历史 PR 或旧文档中的已变更行为为准。  
> 核心原则：**评分标准先冻结，执行方案后绑定；原子独立判定，父项程序聚合； UNKNOWN 不当作 FAIL，评测器故障不当作游戏缺陷。**

## 0. 一页结论

正式跑分推荐采用：

```text
原始 prompt + 原始父评分点 + 必要历史
  → 父项逐个拆成 requirement / atom / case
  → 结构校验 + 独立语义复核
  → strict 默认阻断问题项；advisory 仅显式选择
  → 冻结 detailed_rubrics.json 并记录 SHA256
  → 场景构建器只决定“怎么测”，不能改写“测什么”
  → 独立适配器复核
  → 宿主按冻结 plan.json 回放原生 action，并采集只读观察与截图
  → judge 对每个 atom/case 独立判 PASS / FAIL / UNKNOWN
  → case → atom → 原始父项聚合
  → 按父项原权重计算 CP 分数，同时公布覆盖率
  → 所有 CP 有分后才计算轨迹总分
```

### 0.1 action 回放在当前主评分中的准确地位

当前主路线是**冻结动作计划的宿主回放评分**：

- 场景构建阶段生成 `plan.json`，经独立 review 后冻结；
- 执行阶段由 `execute_plan` 和 Playwright 逐条回放动作，LLM 不在执行过程中自由操作游戏；
- 动作只允许 `press / hold / click / move / wait / key_down / key_up / mouse_down / mouse_up / wheel / reload`，不允许把任意 JS 当作测试动作；
- `prepare_js` 只建立经审查的前提，不能代替待测原生行为；`observe_js` 只读；
- 每个动作记录 input edges、主机时间边界、动作后观察和截图，judge 根据这些真实证据评分；
- UI 的 scene replay 会再次执行哈希校验后的同一冻结计划，不调用 LLM、不更新分数。

它不是“先把某个 agent 的一次操作录下来，再对所有模型原样重放”的 golden trace。当前每个模型产物会单独构建和审查 action plan；跨模型默认共享的是**评分规格**，不是同一份动作文件。若要求跨模型逐动作完全一致，需要另建正式的 plan 共享/绑定入口，不能把现有 checkpoint 录像当成该能力。

历史 `checkpoint_judge` 也不是 action-replay：它由旧 judge agent 现场操作，`replay.jsonl` 只用于审计。该执行器现已废弃，不能用于新评测或续评。

三个配置维度不要混淆：

| 维度 | 可选值 | 当前建议 |
|---|---|---|
| 拆分复核 `review_mode` | `strict` / `advisory` | 默认 `strict`；`advisory` 只用于明确接受非阻断语义发现的实验或人工后续复核 |
| 正式评分协议 | `rubric_cp_v1 + scene_harness` | 当前唯一正式路线：冻结原子规格、真实场景取证、原子评分 |
| 历史评分方式 | `checkpoint_judge` / 旧 `legacy` | checkpoint 已废弃且历史证据只读；legacy 仅保留旧 API 兼容，不用于正式对比 |

另有一个 `assurance_mode=advisory_audit`，属于 direct/hidden 联合 authoring 的安全审计协议，**不是** `review_mode=advisory` 的同义词，不能混用 resume 或把两者的规则互相套用。

已验证进度插件可通过显式 `atomic_plugin` 批量配置接入这条冻结原子路线；仍使用
`scene_harness`，不会改用 `checkpoint_judge`。每个完整 case 的宿主许可、保护字段、
历史上界和原始历史SHA必须单独提供，详见[原子评分接入进度插件](atomic-progress-plugin-zh.md)。

---

## 1. 角色、输入和不可变边界

### 1.1 三类核心对象

1. **父评分点（parent rubric）**
   - 人工原始评分标准，字段为 `id / text / weight`。
   - 是最终计分和权重归属的单位。
2. **要求清单（requirement）**
   - 从父项原文提取的一个明确可观察属性。
   - 保存父项逐字 `source_quote` 和 `observable`。
3. **原子评分点（atom）及 case**
   - 一个 requirement 恰好对应一个 atom。
   - 一个 atom 在明确前提下，只判断一个目标的一个被测属性及预期关系。
   - case 是同一属性的不同对象、参数、姿态或分支，不得用来藏另一项独立属性。

### 1.2 输入边界

拆分请求包含：

```json
{
  "checkpoint": 2,
  "task_prompt": "当前轮原始需求",
  "rubrics": [
    {"id": "r1", "text": "左键发射1颗子弹，并留下彩虹轨迹。", "weight": 2}
  ],
  "history": [
    {
      "checkpoint": 1,
      "task_prompt": "上一轮原始需求",
      "rubrics": [{"id": "r0", "text": "上一轮评分点", "weight": 1}]
    }
  ]
}
```

必须遵守：

- 当前 `rubrics` 才是本轮待拆、待评分全集；history 只用于定义、指代和 NEW/FIX/KEEP 判断。
- history 不会自动全部变成本轮 KEEP，也不会自动扩大分母。
- 父项 ID、原文、权重必须保留；权重未给时为 `null`，实际计分默认 1。
- 拆分阶段没有游戏代码、截图、实测结果，不判断游戏 PASS/FAIL。
- 跨模型评分必须复用同一份冻结规格，不能给不同模型重新拆标准。

### 1.3 不可变边界

冻结后必须保持一致：

- 当前 CP、prompt、criteria、history 和 decomposition request；
- 父项原文和权重；
- 拆分模型、场景模型、judge 模型及各自真实 harness 标签；
- 游戏源文件哈希；
- 规格、runner、judge、browser 和评估代码哈希；
- `review_mode`、评分协议和 checkpoint/plugin 绑定。

任何变化都应新建规格或新报告，不应在原结果目录静默改变口径。

---

## 2. 拆分流程：父项如何变成原子规格

### 2.1 第一步：建立要求清单

对每个父项先提取 `requirements`：

- `id`：父项内唯一；
- `source_quote`：当前父项中的逐字连续片段；
- `observable`：实际要观察的单一属性。

可以拆出的要求是同时满足以下条件的要求：

1. 上下文能定位定义或判定方式；
2. 存在状态、事件、几何或画面等可观察属性；
3. 不是纯整体主观评价。

无法定义的原文、来源冲突、纯主观部分放入 `unresolved`，保留逐字原文和原因。不能为了得到完整规格而编阈值，也不能把可表达要求藏进 `unresolved`。

### 2.2 第二步：确定原子粒度

基本原则：

- requirement 与 atom **一一对应**；
- `atom.requirement_id` 指回 requirement；
- `atom.template.observable` 与 requirement 的 `observable` 完全一致；
- 一个 atom 只判断一个独立属性；
- 同一属性的不同实例或方向通常放 `cases`；
- 移动、瞄准、射击是不同属性，不能打包成“行为重演”；
- 文字内容和文字显示时长必须分开；
- 同一动作引发的两个不同结果仍拆成两个 atom，可用 `shared_execution_id` 提示共享执行。

示例：

```text
父项：左键发射1颗子弹，并留下彩虹轨迹。

Atom A：LOGIC × MECHANICS，本次发射的主子弹数量=1。
Atom B：VISUAL × ENTITY，本次子弹实际渲染出彩虹轨迹。

两者可共享一次左键操作，但必须分别判定。
不得自行增加射速、伤害、轨迹持续时间等要求。
```

### 2.3 第三步：填写三维 taxonomy

**dimension：按待判断事实分类，而不是按工具分类。**

- `LOGIC`：真实状态、规则、事件、几何、行为；静态源码只能在授权范围内使用。
- `VISUAL`：实际渲染内容；必须关联真实 image/video 证据，内部变量不能替代画面。

**category：**

| 类别 | 内容 |
|---|---|
| `WORLD` | 场景布局、物体数量、地图、地形、环境 |
| `ENTITY` | 角色、敌人、武器、道具的外观、结构、尺寸、动画 |
| `UI` | HUD、文本、布局、状态显示、控件反馈、显示时序 |
| `CAMERA` | 视角、跟随、旋转缩放、碰撞、切换 |
| `SPATIAL_RELATION` | 生成位置、距离方向、接触穿透、轨迹和转向 |
| `MECHANICS` | 生命周期、数值结算、条件分支、事件和时序规则 |

**role：**

- `NEW`：本轮新增或改变规则；
- `FIX`：规则目标不变，本轮修复明确错误；
- `KEEP`：此前要求继续有效；
- 信息不足时为 `null`，同时写 `open_questions`；role 未知不等于游戏行为 UNKNOWN。

### 2.4 第四步：填写声明式测试契约

每个 atom 都必须完整填写：

| 字段 | 作用 |
|---|---|
| `target` | 目标是谁，如何持续识别同一对象 |
| `conditions` | 必要前提和刺激；不能假设待测结果已经成立 |
| `input_or_trigger` | 原生输入、事件或纯观察过程 |
| `expected` | 当前唯一属性的明确预期，不混入第二个判定 |
| `evidence` | 共同必需的证据，组内为 AND |
| `evidence_any_of` | 可选替代充分路线：外层 OR、路线内 AND |
| `observation` | 起止事件、时钟、采样要求 |
| `tolerance` | 原文容差及依据；未定义就留空，不猜数值 |
| `cases` | 同一属性的不同测试实例或明确分支 |

模板附加字段：

- `numeric_mode`：`absolute / delta / ratio / null`；
- `temporal_mode`：`duration / response_delay / interval / sequence / null`；
- `throughout=true`：整个观察区间都必须成立，不能只测两端。

上下文只能补定义、指代和角色沿革，不能授权新增检查属性。例如题面能解释“提示”指哪种 Toast，但不能把“出现提示”自动加强为“逐字显示 1.5 秒”。

### 2.5 第五步：程序结构校验

程序不会替模型补写原子，只验证候选：

- checkpoint、父项 ID、原文、权重未被修改；
- 每个待处理父项恰好一行，无未知 ID；
- requirement 与 atom 一一对应；
- atom ID 全局唯一，包括已冻结父项；
- requirement 引用确实来自当前父项；
- 每个 atom 至少引用当前父项作为 `requirement`；
- 其他来源只能来自提供的当前轮或历史，并且 quote 逐字存在；
- `VISUAL` 有渲染证据要求；
- evidence 结构、cases 和 schema 合法。

结构合法不代表语义正确，所以还需要独立复核。

---

## 3. 独立语义复核、定向修订和父项冻结

### 3.1 独立复核检查什么

复核是另一次模型调用，不运行游戏、不修补候选。它必须回到原始父项，而不是只检查 requirement 与 atom 是否自洽。

发现类型：

- `MERGED_PROPERTIES`：多个独立属性被合进一个 atom；
- `ADDED_REQUIREMENT`：添加原文未授权的检查属性；
- `OMITTED_REQUIREMENT`：遗漏原要求或错误藏入 unresolved；
- `WEAKENED_REQUIREMENT`：候选能通过但原要求实际不满足；
- `STRENGTHENED_REQUIREMENT`：擅自增加精度、期限、实现方式或证据门槛。

每条 issue 必须有父项逐字 quote、相关 atom IDs、解释和具体反例。程序会拒绝伪造 quote 或未知 atom 引用。

### 3.2 `strict`：默认正式模式

- 只有结构合法且 review 无 findings 的父项才冻结为 `PUBLISHED`。
- 有语义 findings 的父项不发布，进入定向修订。
- 修订只处理仍失败的父项，已经冻结的父项不重新生成。
- 未覆盖、schema 错误、引用错误、review 缺失仍会阻断对应父项。
- 批量轨迹默认首轮加最多两次修订，即 `max_attempts=3`；单独 CLI 默认 2，可显式设为 3。

### 3.3 `advisory`：显式非阻断模式

- 仍然真实执行并保存同一份独立语义复核，不是跳过 review。
- 结构合法且 review 覆盖完整的父项，即使有语义 findings 也可发布。
- `parent_status.review_findings` 记录发现数量，原始 issues 完整保留。
- 不把有 findings 的父项伪造成 clean approval。
- review 缺失、非法 quote、未知 atom、结构错误仍然阻断。
- resume 禁止在 strict/advisory 之间混用。

**使用建议：**正式对比默认 strict。advisory 适合“先保留完整候选供人工复核”或研究非阻断复核影响，不能把其分数直接当作与 strict 完全同口径的结果。

### 3.4 父项独立冻结与 partial 规格

每个父项独立进入终态：

- `PUBLISHED`
- `SEMANTIC_REJECTED`
- `SCHEMA_INVALID`
- `REVIEW_INCOMPLETE`
- `OUTPUT_FORMAT_INVALID`
- `INFRA_FAILED`

一个父项失败不会使同批其他父项重新拆分。全部未发布才抛出 `InvalidDecomposition`；部分成功可生成 `publication=partial` 的规格。

partial 不是把未发布父项删除：

- 清单仍保留全部原始父项和权重；
- 未发布父项评为 `SPEC_UNAVAILABLE`；
- 它进入规格覆盖率分母，但不进入已判定分数分母；
- 可用相同输入、harness、review mode 从新目录 resume，继承已冻结父项。

### 3.5 规格产物

重点查看：

```text
<output>/
  input.json
  prompt.txt / review_prompt.txt / revise_prompt.txt
  schema.json
  attempt-01/ ... attempt-NN/
  parent_status.json
  detailed_rubrics.json
```

`detailed_rubrics.json` 是完整 artifact，包含输入、review、父项状态、prompt 哈希和 detailed rubrics。挂载规格时传整份文件，不是只取其中的 `detailed_rubrics` 子对象。

---

## 4. 正式评估流程：冻结规格如何变成实测结果

### 4.1 阶段 A：预检和冻结

`run_folder_trajectory.py` 在 `rubric_cp_v1` 下：

1. 校验 CP 从 1 连续；
2. 校验每轮 prompt、criteria 非空且 ID 唯一；
3. 检查 entry 存在、源码可读取；
4. 计算输入和游戏源码哈希；
5. 有 `rubric_specification_file` 就校验并复用，没有就先拆分；
6. 规格与当前 CP、prompt、criteria、history、decomposition harness 必须一致；
7. 服务端也必须支持冻结规格，runner 通过 OpenAPI 预检，不会静默降级。

规格在任务提交前冻结并写入任务；轮询时还会比较服务端与 runner 的规格 SHA256。

### 4.2 阶段 B：展开 atom/case 清单

宿主按冻结规格生成稳定 case：

- 有 cases：`case-1 ... case-N`；
- 无 cases：`default`。

每个 `(atom_id, case_id)` 必须出现且只出现一次。场景构建器只能绑定 HOW，不能改 WHAT：

- 不能拆、并、增、删 atom/case；
- 不能改目标、条件、预期、容差、观察窗口；
- 不能用更方便的 HUD 替代真实库存等原目标；
- 不能为通过测试而写入待测结果。

### 4.3 阶段 C：生成场景和独立适配器复核

场景规划规则：

- 每个 atom/case 恰好一个 owning scenario；
- 前提、原生输入和观察兼容时，可跨父项共享场景；
- 共享执行不共享判定，每个 atom/case 仍独立评分；
- 每个 case 所需证据必须在自己的 owner 场景中采集，不能跨场景借证据；
- 不建空的“纯取证场景”；
- 原生路线确实不可行时才可声明 `unplannable`，结果是 UNKNOWN，不是 FAIL；
- 不方便、路线很长、尚未分析完都不是 unplannable 的理由；
- unresolved 由宿主记 UNKNOWN，不为其编测试。

随后另一次 review 检查：

- atom/case 覆盖是否完整；
- 目标和证据模态是否被替换；
- 准备操作是否直接写入待测结果；
- 采样、截图、时钟是否覆盖契约；
- 依赖是否过宽；
- 可修复的适配器问题必须拒绝并重试，不能洗成 UNKNOWN。

主 strict 场景链要求 review approved，默认最多 3 次场景尝试。失败尝试只写 `invalid.json`，不覆盖既有有效结果。

### 4.4 阶段 D：安全执行与真实取证

执行前：

- 原始 source 与 game 工作副本分离；
- 只允许在 game 副本进行经审查的 additive insertion；
- 校验源文件未改、插入审计和 JS 语法；
- 冻结 request、plan、source/game 哈希；
- 游戏由浏览器通过原生输入运行，不能用脚本直接赋值代替玩法触发。

动作回放顺序固定为：

```text
打开独立页面上下文
→ 校验 boot
→ original 观察与截图
→ 经审查的 preparation + ready 校验
→ prepared 观察与截图
→ 逐条执行冻结 action
→ 每个 action 后立即 observe，再截图并记录时间边界
→ 保存 runtime.json、input edges、样本、错误采集和录像
```

截图 I/O 会消耗真实时间，不是固定 200ms 的动作间隔。需要过程证据时，应使用契约允许的采样、短 wait 图片序列或 rAF 只读观察，不能把动作边界截图当作完整逐帧覆盖。录像用于审计和回放，模型实际判分仍依靠传入的状态与图片序列。

主要证据：

| 证据 | 可以证明 | 不能据此声称 |
|---|---|---|
| state / event / geometry | 真实运行状态、原生事件、位置和运动 | 画面外观或未记录区间内所有变化 |
| image | 指定时刻的真实渲染 | 两张图之间持续成立 |
| video 契约 | 足够、带时间的渲染帧序列 | judge 已直接观看原始视频文件 |
| source | 经路径、SHA256、逐字 quote 校验的原始源码事实 | 实际运动、视觉、声音或精确运行时长 |
| rAF 状态采集 | 指定 render-frame observer 回调时的只读状态 | 每个物理子步、每个游戏回调或连续视觉 |
| host navigation/error records | 导航及明确范围内的错误采集 | 范围外无错误或精确内部事件时刻 |

原始录像可归档，但当前 judge 实际读取的是状态与图片序列，不是直接解码整段视频。

源码-only PASS 只适用于授权的 LOGIC、非 temporal 静态契约。`source_runtime` 可结合源码控制流不变量与真实运行观察，但必须说明执行路径、不变量、区间和运行时绑定。

`source_proven_missing` 是狭窄 FAIL 路径：只有完整检查所有相关原始实现路径，证明目标或必要行为确实不存在时才可用；不能从源码判断外观、颜色、可辨识度、声音或精确时序。

### 4.5 阶段 E：逐 atom/case 判分

judge 只接收冻结规格、已审 plan、真实 runtime、原始源码和截图等材料，不修改文件、不重新执行测试。

每个 case 输出：

- `PASS`：完整契约均被真实证据满足；
- `FAIL`：有真实反例，或满足严格的 source-proven-missing 条件；
- `UNKNOWN`：证据不足、规格歧义、无法到达、合法路线不可规划等，必须给 `unknown_reason`。

宿主再次验证：

- 每个场景、atom/case 恰好判定一次；
- evidence ref 指向真实存在的 event/sample/screenshot/source；
- 图像引用确实有截图，sample 不得冒充图片；
- source 引用路径、哈希和 quote 与原始快照一致；
- PASS 的证据类型满足契约；
- 有替代路线时，PASS 必须显式选择有效 `evidence_route`；
- temporal/throughout PASS 必须说明实际覆盖、时钟和采样；
- UNKNOWN 不得被用来掩盖伪造证据或修复性适配器错误。

原子判分输出若未通过宿主校验，最多进行 3 次完整 judgment 尝试；不会自动把坏判词变成 UNKNOWN 或 FAIL。

### 4.6 依赖传播

strict 原子模式可声明真正必要的先决条件：

- 前置 FAIL 传播为 FAIL；
- 前置 UNKNOWN 会使非 FAIL 的后续项为 UNKNOWN；
- 已观测到的真实 FAIL 仍保留 FAIL；
- 诊断保留 `observed_status` 和依赖明细。

优先使用 atom/case 级 `prerequisites`，谨慎使用场景级 `depends_on`，避免把无关的声音、画面或精确时序 UNKNOWN 传播给已经独立观察到的机制。`advisory_audit` 则保留独立判断，不继承前置分数。

---

## 5. 聚合和计分公式

### 5.1 case → atom → parent

状态优先级：

```text
FAIL > BLOCKED_ADAPTER > UNKNOWN > PASS
```

因此：

- 任一组成 case FAIL，atom FAIL；所有 case PASS，atom 才 PASS；否则 UNKNOWN/阻断。
- 父项下任一 atom/case FAIL，父项 FAIL；
- unresolved 固定记为 UNKNOWN；没有 FAIL 但仍有 UNKNOWN 或其他未决项时，父项不能 PASS；
- 全部可评组成都 PASS，父项才 PASS；
- 未发布父项单独为 `SPEC_UNAVAILABLE`，不是游戏 FAIL。

即使父项已因一个 atom FAIL，其他 atom/case 的实测结果和 UNKNOWN 仍要保留，不能提前隐藏覆盖率问题。

### 5.2 单 CP 分数

设：

- `Wpass`：PASS 父项的权重和；
- `Wmeasured`：真实判为 PASS/FAIL 的父项权重和；
- `Wall`：全部原始父项权重和；
- `WspecUnavailable`：未发布规格父项权重和。

则：

```text
score = Wpass / Wmeasured                （Wmeasured = 0 时为 null）
weighted_coverage = Wmeasured / Wall
spec_coverage = (Wall - WspecUnavailable) / Wall
judged_coverage = Wmeasured / (Wall - WspecUnavailable)
end_to_end_coverage = Wmeasured / Wall
unknown_weight = Wall - WspecUnavailable - Wmeasured
spec_unavailable_weight = WspecUnavailable
```

条数覆盖率另行计算：

```text
coverage = 已判定父项数 / 原始父项总数
```

关键含义：**分数只描述已测部分，覆盖率描述测到了多少。不能只报分数而隐藏大量 UNKNOWN。**

### 5.3 多 CP 轨迹

- `per_checkpoint`：各 CP 的 score；
- `final`：最后一个 CP 的 score，即使整轨迹未完整也可单独展示；
- `trajectory`：所有 CP score 的等权平均；
- 只有 CP 连续且每个 CP 都有非空 score 时，`complete=true` 且 trajectory 非空；
- 游戏源码在评测中变化时，报告标记 `source_changed`，完整轨迹结果失效。

### 5.4 统一发布校验

所有 `ModelRun.score` 都经 `score_run()`：

- 丢弃未声明 criterion 和重复判词；scene 模式下重复/缺失会使整个结果不可发布；
- 每个原始父项必须恰好一行；
- UNKNOWN、spec unavailable 不进入 measured；
- 评测器故障抛 `JudgeUnmeasurable`，不是 0 分；
- 结果行、score、证据指针在一个数据库事务发布；
- 重评失败保留此前已接受的结果和证据。

---

## 6. 单一正式评分与历史兼容

### 6.1 主路线：`rubric_cp_v1 + scene_harness`

适合：

- 需要把复合父项拆细；
- 需要逐 atom/case 证据和失败归因；
- 需要冻结标准后跨模型公平比较；
- 需要规格覆盖率、判分覆盖率、UNKNOWN 原因和源码/时序证据校验。

这是当前唯一正式方案。新任务、批量 runner 和 acceptance 均使用这条链；`atomic_plugin` 只是同一 evaluator 的可选起点配置，不是另一套评分协议。

### 6.2 已废弃：`checkpoint_judge`

历史链路是：

```text
普通父评分点（不拆 atom 规格）
  → 可选已验证 progress plugin 起点
  → 将评分项映射到 plugin start 或 fresh load
  → 按 start 分组
  → 每组调用原有 judge_run
  → 父项直接判 PASS / FAIL / UNKNOWN
```

它不接受 `rubric_specification`，使用旧 judge agent 现场操作、deterministic fusion 和旧 `change_v1` 轨迹汇总。这些判定与计分差异不会并入 scene。旧实现已移至 `app/services/deprecated/checkpoint_judge.py` 和 `app/services/deprecated/checkpoint_evaluation.py`，仅供历史复现。

当前边界：

- 新任务选择 `scoring_mode=checkpoint_judge` 返回 **410 Gone**；
- 旧任务不能 rejudge，旧 `resume-checkpoint-evaluation` 同样返回 410；
- 历史证据和报告仍可只读查看，响应固定 `deprecated=true`、`resumable=false`；
- 插件起点、逐 case policy、哈希绑定和完整证据恢复保留在 scene 的 `atomic_plugin*.py` 与 `scene_recovery.py`；
- 不按组续跑旧 checkpoint。scene 使用同一冻结 plan 的完整证据恢复，避免把旧分组提交混入整体覆盖和依赖校验。

### 6.3 历史差异为什么不能再混用

`review_mode=strict/advisory` 只控制拆分阶段的语义 findings 是否阻断父项发布；历史 `checkpoint_judge` 曾控制另一套实际评估方式，从来不是 strict 的替代配置。

| 对比项 | 正式 scene/atomic（通常 strict 拆分） | 已废弃 checkpoint_judge |
|---|---|---|
| 评分输入 | 冻结的 atom/case 规格 | 普通父评分点，无原子规格 |
| 判定粒度 | 每个 atom/case 独立判定，再程序聚合父项 | 旧 judge 直接判父项 |
| 执行方案 | 为当前规格生成并独立复核场景 | 可选复用已验证 plugin start，按 start 分组 |
| 评委 | 固定契约和 runtime 的原子 judge | 原有 `judge_run` 浏览器 agent |
| 证据校验 | 宿主校验逐条 evidence ref、模态、路线和时序 | 使用旧 judge 的结果和 deterministic fusion，不走 atomic 宿主校验 |
| deterministic fusion | 不使用这条旧融合路径 | 历史路径可使用 |
| 单次 run 计分 | 父项原权重，UNKNOWN 排除分母 | 相同 |
| 批量轨迹汇总 | `rubric_cp_v1` 的父项加权 CP 分及多层覆盖率 | 旧 `change_v1` 的 new/reg/rem 分组通过率及 0.4/0.4/0.2 合成 |
| 恢复 | 冻结规格、任务及有限完整证据恢复 | 每组独立提交，续跑缺失组，不重选 plugin |

因此，即使单次 run 都使用权重，两个路线的**判定粒度、证据协议和轨迹汇总也不同**，不能把轨迹总分当成同口径指标。历史 checkpoint 结果继续按原 evaluator 标签展示，但不与 scene 混算排名。

### 6.4 历史 checkpoint fusion 审核记录

历史审核发现过非空 plugin start 的 deterministic fusion 状态错配：`checkpoint_judge` 通过 `before_agent` 在 LLM agent 开始前完成插件跳转，但 fusion 自己新开页面并在 assertion 前再次 `page.goto`，因此可能用 fresh-load 初始状态覆盖跳转后判词。

PR #79 曾在非空 checkpoint start 显式关闭 fusion、fresh-load 组保留 fusion；主 scene/atomic action-replay 路线不受这条旧融合路径影响。相关历史结果应按新旧 fusion 条件分账，不能静默改标为同口径。

checkpoint 的组提交、request、plugin、source 和 code 完整性校验也不等价于 scene recovery 的全量运行证据哈希和逐 atom/case 证据模态校验。审计历史结果时应同时检查组判词、judge 目录、录像和 replay，不能只看 group JSON 的哈希存在。

### 6.5 legacy

未显式选择新评分方式时，API 为兼容旧调用仍可使用 legacy。它不是本文推荐的新正式路线，也不应与 scene 或历史 checkpoint 结果混在同一任务中。

### 6.6 离线 functional_judge：可选辅助取证，不是另一套正式评分

`scripts/functional_judge/run.py` 提供 SHA 固定的 Source／spec／policy／review／native evidence 输入、按题适配的代码与状态检查、原生 plan 采集、缓存断点和本地报告。它用于整理和复核证据，不连接默认评测 API，结果固定为 `formal_ranking=false`。

它不是 `scene_harness` 的替代配置，也不生成 `rubric_cp_v1` 或 `change_v1` 正式轨迹分。其 UNKNOWN 保留在得分上下界中，不自动记为游戏 FAIL；结果不能与正式评分或历史 checkpoint 结果混算。具体用法见[代码／状态优先的功能 judge](../scripts/functional_judge/README.md)。

遇到 scene 的 `unmeasurable` 时，应按 G3–G5 区分适配器、执行和判词问题并修复，不能为了“出分”改用已废弃 checkpoint，或把 functional judge 的辅助结果宣称为同一正式口径。

### 6.7 机器可校验的证据契约

**统一的是评分协议和证据准入，不是强制所有原子使用同一种执行器。** 每条原子/case 诊断在发布前写入 `evidence_contract`，至少包含：

```json
{
  "contract_version": "evidence-contract/1",
  "protocol_version": "rubric_cp_v1",
  "evaluation_mode": "code|scene|source_runtime|human",
  "evidence_method": "static_source|offline_codejudge|component_test|manual_source_review|native_scene|source_runtime|human_review",
  "evidence_protocol": "scene_harness/native_scene-v1",
  "judge_model": "实际模型或明确的外部传输标识",
  "judge_harness": "codex+gpt-6-astra",
  "reasoning_effort": "medium（按实际记录，不能伪写 xhigh）",
  "spec_sha256": "...",
  "source_sha256": "...（完整源码哈希映射的规范化 SHA256）",
  "plan_sha256": "...",
  "runtime_sha256": "...",
  "evidence_refs": [],
  "observed_verdict": "PASS",
  "execution_status": "completed",
  "coverage": 1.0,
  "admission_status": "accepted",
  "unknown_reason": null,
  "evaluator_code_sha256": "...",
  "reviewed_at": "ISO-8601 时间"
}
```

实现位于 `app/services/evidence_contract.py`。`scene_harness.py` 在原子证据校验通过后附加契约，`scoring.py` 再次阻止非 accepted 的 PASS/FAIL 进入 measured 分母。计划、运行和评估代码变化会改变相应身份，不得沿用旧分数静默覆盖。

证据方式由评分点性质决定，但均须满足原冻结契约的最低充分证据：

| 评分点性质 | 合法方式与边界 |
|---|---|
| 常量、公式、阈值、固定步长、枚举、分支存在性 | `code + static_source`，原始路径、SHA 和逐字 quote 必须可校验 |
| 复杂算法、排序、图搜索、数值结算 | `component_test` 与数值证书；离线 codejudge 只能先作 diagnostic，不能自动晋级 |
| 输入后移动、碰撞、状态转换、帧时序 | `native_scene`，真实输入与运行观察 |
| 画面、可读性、遮挡、音频 | 真实图像/音频或经授权的人工复核；纯 code PASS 被拒绝 |
| 静态实现存在且实际生效 | `source_runtime`，同时绑定原始源码与真实运行调用 |

三个概念严格分开：

- `observed_verdict`：实际观察的 PASS / FAIL / UNKNOWN；
- `execution_status`：completed / blocked_adapter / unmeasurable；
- `admission_status`：accepted / diagnostic / rejected。

accepted UNKNOWN 是合法但尚未测到的记录，coverage 为 0，不进入 measured 分母；blocked_adapter 为 rejected，不是游戏 FAIL。unmeasurable 仍是整个评测器失败，不转为游戏 0 分。

新 acceptance 运行写入 `evidence-contract/1`。报告逐案核对协议、judge harness、真实 effort、规格/源码/plan/runtime/评估代码哈希、执行与准入状态；缺契约、模型不符、证据不可解析、视觉/音频纯 code PASS、非 accepted 判定和低覆盖完成均成为 integrity problem。总览同时显示分数、覆盖率与 `code / scene / source_runtime / human` 占比。没有新契约版本的历史报告继续只读，方式记为 `unreported`，不伪装成已通过新门禁。

**旧结果只用于评分点构建诊断。** `scripts/import_legacy_evidence.py` 将 scene、functional、golden candidates 等历史结果规范为 `legacy-evidence/v1`，保留原文件 SHA、协议、原规格/源码信息、原 `how`、弱原子和 uncovered defects，并固定 `admission_status=diagnostic`、`reuse_scope=rubric_authoring_hints_only`。缺少的来源写入 `provenance_gaps`，不得补猜。

```bash
uv run python scripts/import_legacy_evidence.py old-result.json imported-legacy.json
uv run python scripts/decompose_rubrics.py \
  --input /abs/path/request.json \
  --output /abs/path/new-spec \
  --legacy-evidence /abs/path/old-result.json
```

导入的旧原子契约、目标、条件、预期和证据缺口可帮助发现遗漏与执行难点；当前题面和原始父项仍是唯一需求权威。旧 PASS/FAIL 不进入新分母，也不替代当前证据。新规格保存完整导入清单及 SHA；resume 必须使用同一旧证据包，来源变化须新建版本。

---

## 7. 推荐正式执行 SOP（macOS）

以下命令在仓库根目录执行，路径替换为实际绝对路径。

### 步骤 1：准备拆分请求

准备 `request.json`，确保原始父项、prompt、history 已人工核对，不混入历史得分或评委备注。

### 步骤 2：单 CP 拆分并复核

```bash
uv run python scripts/decompose_rubrics.py \
  --input /abs/path/request.json \
  --output /abs/path/specs/game-cp1 \
  --harness codex+gpt-6-astra \
  --review-mode strict \
  --max-attempts 3 \
  --timeout 3600
```

输出目录必须不存在。当前拆分/场景/judge harness 在 `rubric_cp_v1` 中要求为 Codex 系列；不是必须全部等于 Astra，但正式对比要固定并记录真实选择。

若明确需要非阻断复核：

```bash
uv run python scripts/decompose_rubrics.py \
  --input /abs/path/request.json \
  --output /abs/path/specs/game-cp1-advisory \
  --harness codex+gpt-6-astra \
  --review-mode advisory \
  --max-attempts 3
```

### 步骤 3：人工验收规格

至少检查：

- `publication` 是 full 还是 partial；
- `parent_status` 是否有未发布项；
- strict 下 `semantic_review` 是否无未决 issues；
- advisory 下 findings 是否已人工接受；
- atom 是否单属性，原文数量、否定、条件、AND/OR 是否保留；
- unresolved 是否确属不可表达，而不是逃避难点；
- evidence、observation、cases 是否额外加严；
- 原父项文本和权重是否未变。

partial resume 示例：

```bash
uv run python scripts/decompose_rubrics.py \
  --input /abs/path/request.json \
  --output /abs/path/specs/game-cp1-resume \
  --harness codex+gpt-6-astra \
  --review-mode strict \
  --resume-specification /abs/path/specs/game-cp1/detailed_rubrics.json
```

### 步骤 4：准备批量 manifest

```json
{
  "scoring_protocol": "rubric_cp_v1",
  "scoring_mode": "scene_harness",
  "title": "game / candidate-model",
  "root": "/abs/path/game",
  "review_mode": "strict",
  "decomposition_harness": "codex+gpt-6-astra",
  "progress_harness": "codex+gpt-6-astra",
  "judge_harness": "codex+gpt-6-astra",
  "judge_timeout": 3600,
  "task_timeout": 21600,
  "record_video": true,
  "checkpoint_concurrency": 1,
  "rounds": [
    {
      "checkpoint": 1,
      "entry": "cp1/index.html",
      "prompt_file": "/abs/path/cp1-prompt.md",
      "criteria_file": "/abs/path/cp1-criteria.json",
      "rubric_specification_file": "/abs/path/specs/game-cp1/detailed_rubrics.json"
    }
  ]
}
```

`criteria_file` 内容是父项数组，`description` 对应拆分请求中的 `text`。内存有限先用 `checkpoint_concurrency=1`，稳定后再提高到 2；允许范围是 1–4。

### 步骤 5：离线预检

```bash
uv run python scripts/run_folder_trajectory.py \
  /abs/path/manifest.json --preflight-only
```

预检不调用模型。先解决入口、规格、原文、权重和哈希问题。

### 步骤 6：启动服务并正式跑分

```bash
export ARENA_DATA_DIR=/abs/path/arena-data
uv run arena
```

另开终端，使用同一个 `ARENA_DATA_DIR`：

```bash
export ARENA_DATA_DIR=/abs/path/arena-data
uv run python scripts/run_folder_trajectory.py \
  /abs/path/manifest.json \
  --id game-candidate-rubric-v1 \
  --api http://127.0.0.1:8400
```

runner 默认端口是 8404，因此建议始终显式传 `--api`，以实际服务地址为准。

### 步骤 7：中断恢复

```bash
uv run python scripts/run_folder_trajectory.py \
  /abs/path/manifest.json \
  --id game-candidate-rubric-v1 \
  --api http://127.0.0.1:8400 \
  --resume
```

恢复行为：

- 已冻结规格不重拆；
- 已有 task ID 不重复 POST；
- 已终态任务刷新结果；
- 输入、源码、模型、review mode 或评估代码指纹不一致则拒绝；
- 不确定的提交状态要求先人工核对，不盲目重发；
- 已完成取证的有限中断可走 scene recovery，重新判分而不重玩游戏；
- 只有尚未发布任何结果时，才可审慎使用 `--accept-evaluation-code-change`；已有结果后禁止换评估代码续跑。

### 步骤 8：跨模型对比

- 每个候选模型使用不同 report ID 和对应游戏产物；
- 所有模型复用同一份 `rubric_specification_file`；
- 固定 judge/progress harness、超时、录像和评分协议；
- 正式取证使用宿主 action 回放，不用现场 agent 的临场发挥替代；
- 每个游戏产物独立生成并审查 plan，核对 plan/runtime 后再比分数；不要默认不同产物动作逐条相同；
- 不根据某个模型的 UNKNOWN 临时修改规格或动作计划；
- 规格确需修改时，发布新版本并对所有模型重跑。

---

## 8. 结果验收和质量门

### G0：输入门

- 原始 prompt/父项/权重来源明确；
- 没有人工得分、历史 judge 结论泄漏成标准；
- CP 与 entry 一一对应。

### G1：拆分明细门

- 原子粒度、taxonomy、引用和契约合格；
- strict 无语义 findings；advisory 有明确人工处置记录；
- partial 的未发布父项及原因清楚。

### G2：冻结门

- 规格 SHA256 与任务、报告一致；
- 游戏源码哈希固定；
- 所有模型共享同一规格。

### G3：适配器门

- atom/case 覆盖完整；
- 原生路线和证据可满足契约；
- 独立 review 通过；
- 不存在写入待测结果、伪造观察或伪造证据引用。

### G4：执行门

- source 未改，game 仅有审查后的 additive insertion；
- 浏览器真实输入和真实观察完成；
- runtime、截图、源码及代码哈希完整；
- 无未处理执行/清理异常。

### G5：判分门

- 每个 atom/case 恰好判定一次；
- PASS/FAIL 有符合契约的证据；
- UNKNOWN 原因具体；
- judge 输出通过宿主校验。

### G6：结果门

- 分数和覆盖率同时查看；
- spec unavailable、unknown、adapter blocked 分开归因；
- 不用高分低覆盖结果宣称整体优于高覆盖结果；
- trajectory 仅在 complete 时作为完整总分。

建议结果审查顺序：

```text
source/specification 一致性
→ adapter/runtime 是否有效
→ 逐 case 证据和状态
→ UNKNOWN 与 SPEC_UNAVAILABLE
→ 父项及 CP 分数
→ 覆盖率和轨迹总分
```

---

## 9. 常见异常如何归因

| 现象 | 正确归因和处理 |
|---|---|
| 父项 schema/quote 错 | 拆分候选问题；修订，不能改程序放行 |
| strict semantic rejected | 拆分语义问题；按 findings 定向修订 |
| advisory 有 findings | 已保留真实风险，不代表 clean approval；人工复核 |
| SPEC_UNAVAILABLE | 规格未发布，不是游戏 FAIL；补规格并复跑 |
| UNKNOWN / undiscover | 当前合法测试未充分判定；查证据、路线或歧义，不直接算游戏坏 |
| BLOCKED_ADAPTER | 评测器适配器被阻断，不是游戏 FAIL |
| judge 引用不存在截图/状态 | 判词无效，重新 judgment；不得自动转 UNKNOWN |
| 场景准备直接写待测状态 | 适配器无效，拒绝执行 |
| 源码常量正确 | 不能单独证明运行行为或视觉 PASS |
| 两张截图之间没有变化 | 不能证明整个过程持续满足 |
| 模型/auth/quota/服务故障 | 基础设施问题，unmeasurable 或恢复，不计 0 分 |
| 游戏源码中途变化 | 报告来源失效，恢复源文件或新报告 |
| checkpoint plugin 两次跳转失败 | 该组 UNKNOWN/plugin；不是直接给游戏 FAIL |

---

## 10. action 回放链路质量审核

当前主路线的工程设计是扎实且适合作为正式取证方式的：

- **动作受控**：封闭 action 类型，不允许任意 JS 驱动待测行为；
- **计划可审**：build 与 review 分离，计划、插入和源文件均有冻结校验；
- **执行可证**：记录真实 input edges、动作时间边界、观察、截图和错误采集；
- **判分可核**：judge 的每条证据引用由宿主回查，不能凭文本虚构；
- **回放不污染分数**：UI 重放冻结计划但不调用 LLM、不更新结果；
- **失败分账明确**：动作获取失败、适配器错误、UNKNOWN 和真实游戏 FAIL 不混为一谈。

仍有四个边界需要在结果解读时保留：

1. 当前是 per-run plan replay，不是跨模型统一 golden action trace；动作计划不同会增加执行条件差异。
2. 回放能重复输入，不能保证不同帧率、异步时序和随机性下每次游戏状态完全相同，必须看真实 runtime 而非只看动作文件。
3. 动作边界截图和离散采样不等于连续全过程；证据不足应为 UNKNOWN，不能为了“回放成功”强行 PASS。
4. UI 回放证明同一计划可再次执行，不等于原评分证据重新通过校验，也不会重新评分。

---

## 11. 当前边界与实施建议

1. **新正式评分只用 scene/atomic 的宿主 action 回放。**checkpoint_judge 已废弃，旧实现放入 `app/services/deprecated/`；历史结果只读，不与 scene 共享分数表或直接横比覆盖率。
2. **strict 保持默认。**advisory 的价值是保留真实 findings 同时不阻断，不是降低结构、引用或证据要求。
3. **优先提升有效覆盖，而不是单纯追分。**先解决 SPEC_UNAVAILABLE、错误适配器和可修复 UNKNOWN。
4. **不要用 UNKNOWN 反向改松标准。**先区分原标准歧义、拆分问题、执行路线问题和真实证据缺口。
5. **固定规格做跨模型评估。**模型间重拆会把标准变化混入模型差异；同时明示各产物的 action plan 是否一致。
6. **旧文档仅作背景。**当前代码已经支持严格原始源码引用；`rubric_cp_v1` 的 harness 规则是 Codex 系列而非全部固定 Astra。执行时以本文和当前代码为准。
7. **浏览器原生能力测试用真实窗口。**Pointer Lock 测试需要 headed Chromium 和明确的页面/iframe 焦点；不应通过伪造锁定状态让测试通过。

---

## 12. 关键代码索引

| 内容 | 文件 |
|---|---|
| 拆分主流程、父项冻结、strict/advisory | `app/services/rubric_decomposition/service.py` |
| 拆分 schema 和逐字引用校验 | `app/services/rubric_decomposition/schema.py` |
| 生成、复核、修订提示和共享边界 | `app/services/rubric_decomposition/prompt.py` |
| 冻结规格校验和 SHA256 | `app/services/rubric_specification.py` |
| 单 CP 拆分 CLI | `scripts/decompose_rubrics.py` |
| 批量预检、冻结、提交、恢复 | `scripts/run_folder_trajectory.py` |
| CP 编译、分数和覆盖率汇总 | `app/services/trajectory_eval.py` |
| 场景构建、执行、judgment | `app/services/scene_harness.py` |
| atom/case 证据校验和聚合 | `app/services/atomic_scene.py` |
| scene 事务发布 | `app/services/scene_evaluation.py` |
| 统一分数发布与准入复核 | `app/services/scoring.py` |
| 机器可校验证据契约、实际 judge 与代码身份 | `app/services/evidence_contract.py` |
| 历史结果诊断导入 | `app/services/legacy_evidence.py`、`scripts/import_legacy_evidence.py` |
| 已废弃 checkpoint 实现（不可新跑） | `app/services/deprecated/checkpoint_judge.py`、`app/services/deprecated/checkpoint_evaluation.py` |
| 完整取证恢复 | `app/services/scene_recovery.py` |
| 历史 PR73 结果和失败分析边界 | `results/README.md` |

当前基线验证：完整测试 **1673 passed，31 subtests passed**；PR #77 修复了 macOS 上真实 Pointer Lock 测试的窗口和 iframe 焦点条件。
