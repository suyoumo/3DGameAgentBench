# Rubric 评测管线总览

先用 [v1.9 输入核对及时间表拆分](rubric-workflow-v1.9-zh.md) 检查评分题面与归档运行是否一致；音频排除和旧稿迁移见 [v1.11 工作流](rubric-workflow-v1.11-zh.md)，时序证据检查和固定证据重复判分见 [v1.10 工作流](rubric-workflow-v1.10-zh.md)，使用入口见 [v1.7 hidden 联合生成与批量实测](rubric-workflow-v1.7-zh.md) 和 [v1.6 父子评分点与实机校准](rubric-workflow-v1.6-zh.md)。当轮真实 prompt、必要历史和原表共同生成父项与原子，独立审查列具体发现，有界修订后进入实机。审查无需批准票，生成成功也不代表实际可评。

生成、拆分、文本审查、场景构建和判分默认使用 `codex+gpt-6-astra`。显式 harness 优先，历史工件与分数保留真实模型；改变模型须使用新输出和独立评分条件。此默认仅用于 rubric/原生场景链路，不修改全局模型预设或归档生成默认。

`repeat_atomic_judgment.py` 的新实验也默认 Astra，可用 `--harness` 指定模型。它以原捕获的 harness 校验证据，分别记录 `source_judge_harness` 和本次 `judge_harness`；改用其他模型重判属于新判分条件。底层 `repeat_judgment(..., harness_id=None)` 保留归档模型以兼容原样复现。不重玩游戏的固定证据实验不能证明新取证链路的可靠性。

## 1. 推荐流程

```mermaid
flowchart TD
    A[当轮题面 + 必要历史 + 原评分表] --> B[联合生成新父项与原子、原表审计及覆盖台账]
    B --> C[独立审查：列具体问题]
    C --> D[有界定向修订，保留未决]
    D --> E[按取证路线分组实机校准]
    E --> F[查看逐原子判定、证据与覆盖]
    F --> G[题面或父项问题：改标准]
    F --> H[拆分额外加严或遗漏：改原子]
    F --> I[有意义但测不到：修适配器或证据能力]
    G --> B
    H --> B
    I --> E
    F --> J[冻结同一版本，在五模型全部评分]
```

最终需要的是有父项、语义合理且实际可评的原子。UNKNOWN 只是诊断起点，不能直接归因于题目或删掉难项。有效观测到的游戏违例是 FAIL；无效适配器是评估器错误。父项已有确定 FAIL，也不能隐藏其他子项尚未测到的事实。

评分时只判定原子子项及其 case，父项由程序汇总，不再独立判分：任一子项 FAIL，父项就是 FAIL；没有 FAIL 且全部子项完整 PASS，父项才是 PASS。仍有 UNKNOWN、未执行或适配器阻断时不能判父项 PASS。父项失败后，其他子项的未测状态和证据仍需保留，不能把“父项已决定”当作“所有子项已测完”。

## 2. 入口

| 工作 | 命令 | 说明 |
| --- | --- | --- |
| 推荐：题目驱动父子联合生成 | `python scripts/author_atomic_rubrics.py --task-id T001 --input <CP.json> --output <new-dir> --harness codex+gpt-6-astra --max-attempts 2` | public；独立 advisory 审查，无批准票 |
| 推荐：分组实机校准 | `python scripts/calibrate_authored_rubrics.py --specification <new-spec.json> --source <resource-root> --entry index.html --output <new-dir>` | 默认最多3个相关父项共同规划，兼容原子可共享场景但独立判分；`--group-size 1` 隔离，可用 `--parent-ids` 选项及 `--feedback-from <prior-calibration-dir>` 补评 |
| 推荐：最终轮 hidden 父子生成 | `python scripts/author_hidden_atomic_rubrics.py --input <design-request> --public-specifications <all-public-specs> --output <new-dir>` | 全部题面、冻结 public；默认五候选，可显式声明三候选探索；advisory审查，最终轮单独评分 |
| 固定证据重复判分诊断 | `python scripts/repeat_atomic_judgment.py --attempt <completed-evidence-attempt> --output <new-dir> --repeats 3` | 核验已完成捕获后分别判分，保留错误及 UNKNOWN；不代表全链路可靠性达标 |
| 已准入旧捕获批量恢复 | `python scripts/recover_atomic_batch.py --manifest <admission.json> --output <new-dir> --dry-run` | 先核验完整捕获；移除dry-run执行，成功项哈希复用、外部错误停止新调度，详见v1.12 |
| 旧表最小审计与修订 | `python scripts/audit_parent_rubrics.py --input <CP.json> --output <new-dir>` | 旧批准协议，保留供复现 |
| 旧表可选：批量父项审计 | `python scripts/audit_rubric_batch.py --manifest <manifest.json> --output <new-dir>` | 来源绑定、单项失败隔离；不是推荐联合生成的前置门 |
| 旧表可选：固定修订稿检查 | `python scripts/review_rubric_revisions.py --original <original.json> --proposed <proposed.json> --output <new-dir>` | 只改父项正文；该工具保留旧批准协议 |
| 旧表可选：差分拆分 | `python scripts/decompose_rubric_delta.py --review <review.json> --input <full-request.json> --ids <changed-id> --output <new-dir>` | 按1–2父项分组，保留完整分母；不能当成整轮规格 |
| 诊断旧拆分 | `python scripts/audit_rubric_split.py --parent-audit <audit.json> --specification <old-spec.json> --output <new-dir>` | 区分父项与拆分问题，不产生游戏分数 |
| 旧 public/hidden 设计 | `python scripts/design_rubrics.py --input <design-request> --output <new-dir>` | 完整逐轮题面及五候选匿名证据；仍有旧审批门 |
| 旧单轮拆分 | `python scripts/decompose_rubrics.py --input <request.json> --output <new-dir>` | 忠实拆分原父项；会读取当轮题面和历史作为上下文 |
| 批量轨迹评分 | `python scripts/run_folder_trajectory.py <manifest> --id <id> --api <service>` | 冻结规格、预检及恢复规则见专门指南 |

使用既有 compass 网关时，CLI 与服务均设置 `ARENA_CODEX_BASE_URL=http://compass.llm.shopee.io/compass-api/v1`。命令中的路径均需替换；选择新目录，不覆盖旧标准或分数。

public 首次生成不会读取游戏产物；显式接收实测反馈的修订会标记产物接触来源，要求依据仍须来自题面。声明候选的匿名产物用于校准和 hidden 发现，所有候选采用同一冻结标准。三候选须显式使用 `three_candidate_exploratory`，只表示发现材料范围，不代表五模型评分已完成。public 工件中的 `hidden_status=NOT_GENERATED` 仅描述该 public 调用；v1.7 的 hidden 独立入口另产出父子规格，按最终轮单独校准和分账。

## 3. 结果怎么读

同类原子不需要各自调用一次模型。校准先按共同执行线索或相同取证路线分组，再核对前置条件、原生输入及观察要求，允许跨父项共享场景。最终每个原子/case仍有独立结果与证据，父项仅做程序汇总；详情及容量、采样故障排查见 [v1.12 工作流](rubric-workflow-v1.12-zh.md)。

先看真实 evidence 和逐原子结果，再看分数、覆盖率与未决项。`execution_finished` 仅表示尝试结束；`all_selected_parents_decided` 和 `all_selected_measured` 分别表示父项已决定及所选子项无剩余未测。校准保留完整父项分母与分数上下界，`formal_ranking_ready` 不自动转为 true。

已接入原始源码引用、原生 `file://` 打开和只读 rAF 状态采集；三者各有证据边界。源码不能代替实际运动或画面，rAF 状态不是所有物理子步或连续视觉录像。音频和原始视频直接判读仍未接入。详细契约、错误分账与限制见 v1.6。

对已经查明取证缺口的父项，使用 `--feedback-from` 在新输出中接续校准。入口核对旧校准的源文件、入口、完整规格及报告/试验记录的一致性，并归档来源文件哈希；只把本次所选父项的诊断交给场景构建器。仍需重新采集证据、审查和判分，不导入旧分数。规格已修改时此入口会拒绝，须按新规格重新校准；原子标准的修订使用生成入口的 `--revise-from --calibration-reports`。

当前十题任务已明确排除音频。新版 direct/hidden 联合生成支持 `--exclude-audio --scope-exclusions <逐字原文清单>`：排除项进入范围外台账，混合父项保留非音频部分，有效分母只包含新范围内的父项与原子。现有冻结规格不会自动改变；先在新目录修订和审查，再校准、评分，保留旧音频 UNKNOWN 的历史记录。结构校验、范围沿革和仍需语义审查的边界见 v1.11。

public 的 `coverage` 只记录当轮题面引用。完整 `evaluation_scope` 继续携带历史音频排除；历史非音频要求用父项 `prompt_refs`、原子 `source_refs` 引用，再由当轮的保留/回归条款建立覆盖关系。生成输入中的 `current_scope_coverage_template` 列出当轮排除项和必须保留的非音频片段；作者仍须填写真实父项 ID、补齐其他覆盖，不会由程序自动修补草稿。校验失败会列出缺失、意外引用及所在轮次，供有界修订使用。

如果冻结清单漏了真实音频片段，应在新清单版本中补上逐字排除及相邻非音频义务，并在新目录重新生成。不能修改正在运行的清单、扩大整句排除，或通过放松引用校验让旧稿通过。结构通过仍只表示可进入审查和实测，不证明每个原子都可评或判分准确。

## 4. 文档地图

| 文档 | 内容 |
| --- | --- |
| [当前拆分与评估流程方案](rubric-current-split-evaluation-zh.md) | 最新 main 的拆分、复核、冻结、实机取证、单一正式评分、历史兼容与 macOS SOP |
| **[题目生产三段流程](rubric-three-flows-zh.md)** | **入口文档**：拆分评分 → 挖掘评分 → 最终准出，三段各自的判据、命令与边界。新同学从这里开始 |
| [v1.12 工作流](rubric-workflow-v1.12-zh.md) | 相关父项合批、跨父项共场景、独立原子判分、无损传输与采样预检 |
| [v1.11 工作流](rubric-workflow-v1.11-zh.md) | Astra 默认、音频排除台账、旧稿复用、原子判定与父项汇总、证据传输 |
| [v1.10 工作流](rubric-workflow-v1.10-zh.md) | 代表输入与规则边界、时序证据校验、模型进程回收、固定证据重复判分 |
| [v1.9 工作流](rubric-workflow-v1.9-zh.md) | 归档运行题面核对、不同交付条件分账、时间表原子粒度 |
| [v1.8 工作流](rubric-workflow-v1.8-zh.md) | 原始代码与真实运行联合取证、过强时序要求及视角误判修正 |
| [v1.7 工作流](rubric-workflow-v1.7-zh.md) | hidden联合生成、共享取证、十题批跑与限制 |
| [v1.6 工作流](rubric-workflow-v1.6-zh.md) | 当前联合生成、审查循环、实机反馈、使用命令和能力边界 |
| [v1.5 工作流](rubric-workflow-v1.5-zh.md) | 旧版质量门、批准协议及当时的 T068 实测记录 |
| [父项审计与拆分归因](rubric-parent-audit-zh.md) | 原表最小修订和旧拆分诊断 |
| [Public / hidden 设计](rubric-design-public-hidden-zh.md) | 旧版题面来源、匿名发现、分账及导出 |
| [固定修订稿检查](rubric-revision-review-zh.md) | 旧表人工最小修订的来源绑定与独立检查 |
| [差分拆分](rubric-delta-decomposition-zh.md) | 已审变更父项的分组拆分及完整分母 |
| [Rubric CP 协议](rubric-cp-evaluation.md) | rubric_cp_v1 计分和恢复规则 |
| `output/pdf/rubric-decomposition-runbook-zh.md` | 旧拆分输入和运行方式 |
| `output/pdf/rubric-eval-run-guide-zh.md` | 服务、批跑、预检、结果与错误排查 |
