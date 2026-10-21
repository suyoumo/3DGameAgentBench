# Rubric 评测管线总览（一站式导航）

> 本文回答"现在这套东西整体是个什么流程、每一步从哪进、细节在哪份文档"。
> 各环节有自己的专门文档（见文末地图）；这里只讲全局。

**本轮改造摘要、可复制命令、使用边界及 T068 试跑状态见[评分点流程 v1.5](rubric-workflow-v1.5-zh.md)。** 实现了质量门和新入口，不代表 T068 已跑通或五模型已完成评分。

## 0. 一句话现状

输入是**逐轮真实题面与已有父评分点**（分工包 131 题数据底盘），先审计父项、检查拆分质量，再以统一冻结规格产生**逐题逐轮的实机评分**
（PASS/FAIL/UNKNOWN + 分数 + 分层覆盖率）。可增加 public/hidden 设计环节；新点须复核和校准，不能发现缺陷后直接回注旧分数。

## 1. 全流程

前置入口有两条：只检查并最小修订原表，见[父项审计与拆分归因](rubric-parent-audit-zh.md)；需要重新设计评分点，见[Public / hidden 设计流程](rubric-design-public-hidden-zh.md)。后者先仅据题面生成并冻结 public，再由五候选匿名产物启发 hidden，分阶段独立复核。hidden 默认仅最终轮执行，public/hidden 分账；旧分数不覆盖。

```
┌─ 数据底盘（3DGameAgentBench_DataSet 分工包，131 题）
│    每题：prompts/round-NN.md（归一化原始输入）+ 评分表_增强版.json（1040 轮 / 9235 点）
│
├─ ① 父项质量门 / 可选重设计
│    原表独立审计 → keep/revise/block → 最小修订与独立复核
│    或：逐轮public生成与复核 → 冻结 → hidden发现与复核
│    产物：parent-audit.json + corrected-request.json，或 design.json + 逐轮请求
│    阻断：题意未决、复核未通过、已知取证缺口；不靠删难项缩小分母
│
├─ ② 拆分（评分点 → 原子规格）
│    生成→复核→[拒绝→定向修订]→父项级发布（首过即冻结；一条烂父项不再遮蔽同批）
│    产物：detailed_rubrics.json 冻结规格（full|partial + parent_status 六态）
│    详见 → output/pdf/rubric-decomposition-runbook-zh.md
│
├─ ③ 实机校准 → 统一规格评分（规格 → 游戏判定）
│    清单(manifest) → Arena 服务 → 场景绑定（不可规划 case 走 unplannable→UNKNOWN）
│    → 浏览器原生输入执行 → judge 分批判定（80图/400k字符批上限）
│    产物：逐父评分点 PASS/FAIL/UNKNOWN + 证据（截图/时间戳/判定理由）
│    详见 → output/pdf/rubric-eval-run-guide-zh.md、docs/rubric-cp-evaluation.md
│
├─ ④ 统计与判读
│    score = 通过权重/已判定权重；分层覆盖率 spec/judged/end_to_end；
│    SPEC_UNAVAILABLE（无规格）与 UNKNOWN（证据不足）分账
│    详见 → output/pdf/rubric-eval-run-guide-zh.md 第 6 节
│
└─ ⑤ 回到 ①/②/③：按证据区分原表、拆分、计划、工具问题，再定向修复
     新发现可进入hidden候选；修订标准后重新冻结与重评，不静默修改旧成绩
```

## 2. 每步的入口命令

| 步骤 | 命令 | 前置 |
|---|---|---|
| 原表独立审计 | `scripts/audit_parent_rubrics.py --input <CP.json> --output <new-dir> --harness codex+gpt-6-astra` | 实际题面、完整原表及历史，不读产物或旧分数 |
| 旧拆分独立诊断 | `scripts/audit_rubric_split.py --parent-audit <audit.json> --specification <old-spec.json> --output <new-dir>` | 已审父项与匹配原始请求的完整旧规格 |
| 原始点体检 + public/hidden设计 | `scripts/design_rubrics.py --input <design-request> --output <new-dir>` | 完整逐轮题面；可选原表及五候选匿名证据 |
| 单 CP 拆分 | `scripts/decompose_rubrics.py --input <request.json> --output <dir> --harness codex+gpt-6-astra --timeout 1500 --max-attempts 5` | request = {checkpoint, task_prompt, rubrics, history} |
| 批量拆分 | `rubric-probe/bulk_optimize.py`（读增强表自动生成 request，3 并发，断点续跑） | 增强表完整（131 题已达标） |
| 原生小样本校准 | `scripts/calibrate_rubric_design.py --design <design.json> --checkpoint <N> --ids <ID...> --source <game> --output <new-dir>` | 已复核设计中无已知能力缺口的所选项；内部重新拆分 |
| 实机评分（网页单 CP） | Arena → New Eval → 评测已有游戏 → 勾"拆分评分点后评测"（图解 PDF） | 服务已起 |
| 实机评分（批量 CLI） | `scripts/run_folder_trajectory.py <清单> --id <报告ID> --api <服务>`（断点 `--resume`） | 冻结规格或现拆 |
| 静态体检 | `scripts/static_measurability_lint.py <规格或accepted_rubrics>` | 无（零成本） |

环境：codex 走 compass 网关时服务与 CLI 均需 `ARENA_CODEX_BASE_URL=http://compass.llm.shopee.io/compass-api/v1`。

表中脚本均通过 `python scripts/...` 执行。旧文档的 `scripts/mine_new_points.py` 在本工作树不存在，仅保留相关历史方法文档，不作为可运行入口。新设计导出的拆分请求应带 `--design <design.json>`；独立审计的修订请求应带 `--parent-audit <parent-audit.json>`，二选一，在调用模型前校验冻结哈希和已知取证缺口。批量拆分旧入口不等于已自动接入这两种前置门。

## 3. 关键机制一句话版（为什么可信）

- **独立质量门**：父项审计、拆分复核与实机校准分别判断来源、等价性和可取证性
- **修订环**：复核拒绝后定向修订而非盲重掷；原样拒稿不反复抽审批
- **父项级发布**：好父项首过即冻结，partial 规格可挂载，但缺失项保留覆盖率分母
- **unplannable 出口**：真不可测的 case 记 UNKNOWN（待仲裁）而非整题作废；复核审计防滥用
- **judge 分批**：大证据量按尺寸切批，批内只带本批 runtime
- **全部判定带证据链**：截图、原生按键记录、时间戳、逐字引文，落盘可审计

这些约束和结构校验不能证明语义判断准确。T068 最新父项修订仍被独立复核拒绝，尚无该路径下的新游戏分数；细节见 v1.5 指南的实测状态。

## 4. 人工治理点（机器不替你做的决定）

1. 挖掘/重建类草案（`*-pending-review`）的**作者复核转正**
2. 复核员误拒率的人工裁定（校准素材：各 attempt 链已在盘）
3. 对外排名前的最低 coverage 门槛冻结（分层口径已就位）

## 5. 文档地图

| 文档 | 内容 |
|---|---|
| 本文 | 全流程导航 |
| [评分点流程 v1.5](rubric-workflow-v1.5-zh.md) | 改造点、模型、两条使用路径、校准与评分、真实试跑限制 |
| [父项审计与拆分归因](rubric-parent-audit-zh.md) | 原表最小修订、独立复核、旧拆分盲审及归因边界 |
| [Public / hidden 设计](rubric-design-public-hidden-zh.md) | 题面来源、匿名产物发现、结构化修订、分账及导出校验 |
| `output/pdf/rubric-decomposition-runbook-zh.md` | 拆分：输入格式、三种方式、冻结校验、质量口径 |
| `output/pdf/rubric-eval-run-guide-zh.md` | 跑分：环境、服务、清单、预检、断点、结果判读、错误速查 |
| `output/pdf/rubric-decomposition-guide-zh.pdf` | 网页单 CP 图解操作（4 页） |
| `output/pdf/rubric-mining-runbook-zh.md` | 挖掘流水线：SOP 机器化、格式对齐、验证记录 |
| `output/pdf/rubric-probe-and-lint-zh.md` | 可判性探针与静态 lint（三层方案） |
| `output/pdf/probe-branch-change-log.md` | 机制层改动的完整论证（为什么这么改） |
| `docs/rubric-cp-evaluation.md` | 协议细则（rubric_cp_v1 计分/恢复/口径） |
| `docs/eval-methodology/defect-mining/` | 团队挖掘方法学与实操手册（235 题实跑经验） |
| DataSet 仓库 `评分点覆盖审计_20261010.md` | 数据底盘覆盖盘点 |
