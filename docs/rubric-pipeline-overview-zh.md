# Rubric 评测管线总览

当前推荐入口见 [v1.6 父子评分点生成与实机校准](rubric-workflow-v1.6-zh.md)。它直接结合当轮真实 prompt、必要历史和原表生成父项与原子，独立审查提供具体发现，有界修订后进入真实游戏校准。审查不再要求批准票；规格生成成功也不代表实际可评。

## 1. 推荐流程

```mermaid
flowchart TD
    A[当轮题面 + 必要历史 + 原评分表] --> B[联合生成新父项与原子、原表审计及覆盖台账]
    B --> C[独立审查：列具体问题]
    C --> D[有界定向修订，保留未决]
    D --> E[逐父项实机校准]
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

## 2. 入口

| 工作 | 命令 | 说明 |
| --- | --- | --- |
| 推荐：题目驱动父子联合生成 | `python scripts/author_atomic_rubrics.py --task-id T001 --input <CP.json> --output <new-dir> --harness codex+gpt-6-astra --max-attempts 2` | public；独立 advisory 审查，无批准票 |
| 推荐：逐父项实机校准 | `python scripts/calibrate_authored_rubrics.py --specification <new-spec.json> --source <resource-root> --entry index.html --output <new-dir>` | 直接使用新原子，不再重复拆分；可指定 `--parent-ids` |
| 旧表最小审计与修订 | `python scripts/audit_parent_rubrics.py --input <CP.json> --output <new-dir>` | 旧批准协议，保留供复现 |
| 诊断旧拆分 | `python scripts/audit_rubric_split.py --parent-audit <audit.json> --specification <old-spec.json> --output <new-dir>` | 区分父项与拆分问题，不产生游戏分数 |
| 旧 public/hidden 设计 | `python scripts/design_rubrics.py --input <design-request> --output <new-dir>` | 完整逐轮题面及五候选匿名证据；仍有旧审批门 |
| 旧单轮拆分 | `python scripts/decompose_rubrics.py --input <request.json> --output <new-dir>` | 忠实拆分原父项；会读取当轮题面和历史作为上下文 |
| 批量轨迹评分 | `python scripts/run_folder_trajectory.py <manifest> --id <id> --api <service>` | 冻结规格、预检及恢复规则见专门指南 |

使用既有 compass 网关时，CLI 与服务均设置 `ARENA_CODEX_BASE_URL=http://compass.llm.shopee.io/compass-api/v1`。命令中的路径均需替换；选择新目录，不覆盖旧标准或分数。

新版 public 生成不会读取游戏产物。五候选匿名产物应在校准和 hidden 发现阶段使用，全部候选必须采用相同的冻结评分标准。新版联合入口目前如实输出 `hidden_status=NOT_GENERATED`；旧 hidden 入口存在，不等于它已迁移到新 advisory 链路。完整迁移仍是待完成工作。

## 3. 结果怎么读

先看真实 evidence 和逐原子结果，再看分数、覆盖率与未决项。`execution_finished` 仅表示尝试结束；`all_selected_parents_decided` 和 `all_selected_measured` 分别表示父项已决定及所选子项无剩余未测。校准保留完整父项分母与分数上下界，`formal_ranking_ready` 不自动转为 true。

已接入原始源码引用、原生 `file://` 打开和只读 rAF 状态采集；三者各有证据边界。源码不能代替实际运动或画面，rAF 状态不是所有物理子步或连续视觉录像。音频和原始视频直接判读仍未接入。详细契约、错误分账与限制见 v1.6。

## 4. 文档地图

| 文档 | 内容 |
| --- | --- |
| [v1.6 工作流](rubric-workflow-v1.6-zh.md) | 当前联合生成、审查循环、实机反馈、使用命令和能力边界 |
| [v1.5 工作流](rubric-workflow-v1.5-zh.md) | 旧版质量门、批准协议及当时的 T068 实测记录 |
| [父项审计与拆分归因](rubric-parent-audit-zh.md) | 原表最小修订和旧拆分诊断 |
| [Public / hidden 设计](rubric-design-public-hidden-zh.md) | 旧版题面来源、匿名发现、分账及导出 |
| [Rubric CP 协议](rubric-cp-evaluation.md) | rubric_cp_v1 计分和恢复规则 |
| `output/pdf/rubric-decomposition-runbook-zh.md` | 旧拆分输入和运行方式 |
| `output/pdf/rubric-eval-run-guide-zh.md` | 服务、批跑、预检、结果与错误排查 |
