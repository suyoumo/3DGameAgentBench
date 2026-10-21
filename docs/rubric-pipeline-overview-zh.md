# Rubric 评测管线总览（一站式导航）

> 本文回答"现在这套东西整体是个什么流程、每一步从哪进、细节在哪份文档"。
> 各环节有自己的专门文档（见文末地图）；这里只讲全局。

## 0. 一句话现状

输入是**人工评分点**（分工包 131 题数据底盘），输出是**逐题逐轮的实机评分**
（PASS/FAIL/UNKNOWN + 分数 + 分层覆盖率），并且可以**循环自我加难**
（从评审证据挖掘 SOTA 也会挂的新评分点回注评分表）。

## 1. 全流程

新增前置入口：原始评分点逐条体检 → 仅据题面生成 public 并独立复核 → 五候选匿名产物启发 hidden 并独立复核 → 能力缺口检查 → 下面的原子拆分。hidden默认仅最终轮执行，public/hidden分账；旧分数不覆盖。命令和边界见 [Public / hidden 设计流程](rubric-design-public-hidden-zh.md)。

```
┌─ 数据底盘（3DGameAgentBench_DataSet 分工包，131 题）
│    每题：prompts/round-NN.md（归一化原始输入）+ 评分表_增强版.json（1040 轮 / 9235 点）
│
├─ ① 可选：缺陷挖掘新增点（难度自进化入口）
│    scripts/mine_new_points.py T005 --dataset-root <分工包>
│    评审轨迹证据 → N## 新点入表（草案，作者复核后转正）
│    详见 → output/pdf/rubric-mining-runbook-zh.md、docs/eval-methodology/defect-mining/
│
├─ ② 拆分（评分点 → 原子规格）
│    生成→复核→[拒绝→定向修订]→父项级发布（首过即冻结；一条烂父项不再遮蔽同批）
│    产物：detailed_rubrics.json 冻结规格（full|partial + parent_status 六态）
│    详见 → output/pdf/rubric-decomposition-runbook-zh.md
│
├─ ③ 实机评分（规格 → 游戏判定）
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
└─ ⑤ 回到 ①：新一轮评审证据 → 再挖掘 → 更难的评分点
```

## 2. 每步的入口命令

| 步骤 | 命令 | 前置 |
|---|---|---|
| 挖掘新点 | `python3 scripts/mine_new_points.py <KEY> --dataset-root <分工包>` | 评审轨迹在题目录 |
| 原始点体检 + public/hidden设计 | `scripts/design_rubrics.py --input <design-request> --output <new-dir>` | 完整逐轮题面；可选原表及五候选匿名证据 |
| 单 CP 拆分 | `scripts/decompose_rubrics.py --input <request.json> --output <dir> --harness codex+gpt-6-astra --timeout 1500 --max-attempts 5` | request = {checkpoint, task_prompt, rubrics, history} |
| 批量拆分 | `rubric-probe/bulk_optimize.py`（读增强表自动生成 request，3 并发，断点续跑） | 增强表完整（131 题已达标） |
| 实机评分（网页单 CP） | Arena → New Eval → 评测已有游戏 → 勾"拆分评分点后评测"（图解 PDF） | 服务已起 |
| 实机评分（批量 CLI） | `scripts/run_folder_trajectory.py <清单> --id <报告ID> --api <服务>`（断点 `--resume`） | 冻结规格或现拆 |
| 静态体检 | `scripts/static_measurability_lint.py <规格或accepted_rubrics>` | 无（零成本） |

环境：codex 走 compass 网关时服务与 CLI 均需 `ARENA_CODEX_BASE_URL=http://compass.llm.shopee.io/compass-api/v1`。

本工作树未找到旧文档引用的 `scripts/mine_new_points.py`，不要把该旧命令当作已验证入口；新设计入口独立可用，见上文。新设计导出的拆分请求应带 `--design <design.json>`，在调用模型前校验冻结哈希和已知取证缺口。

## 3. 关键机制一句话版（为什么可信）

- **修订环**：复核拒绝后定向修订而非盲重掷（实证：八连败题 → 9/9 父项 29 分钟拿下）
- **父项级发布**：好父项首过即冻结，partial 规格照常挂载（实证：失败 CP 中 78% 父项本可救）
- **unplannable 出口**：真不可测的 case 记 UNKNOWN（待仲裁）而非整题作废；复核审计防滥用
- **judge 分批**：大证据量按尺寸切批，批内只带本批 runtime
- **全部判定带证据链**：截图、原生按键记录、时间戳、逐字引文，落盘可审计

## 4. 人工治理点（机器不替你做的决定）

1. 挖掘/重建类草案（`*-pending-review`）的**作者复核转正**
2. 复核员误拒率的人工裁定（校准素材：各 attempt 链已在盘）
3. 对外排名前的最低 coverage 门槛冻结（分层口径已就位）

## 5. 文档地图

| 文档 | 内容 |
|---|---|
| 本文 | 全流程导航 |
| `output/pdf/rubric-decomposition-runbook-zh.md` | 拆分：输入格式、三种方式、冻结校验、质量口径 |
| `output/pdf/rubric-eval-run-guide-zh.md` | 跑分：环境、服务、清单、预检、断点、结果判读、错误速查 |
| `output/pdf/rubric-decomposition-guide-zh.pdf` | 网页单 CP 图解操作（4 页） |
| `output/pdf/rubric-mining-runbook-zh.md` | 挖掘流水线：SOP 机器化、格式对齐、验证记录 |
| `output/pdf/rubric-probe-and-lint-zh.md` | 可判性探针与静态 lint（三层方案） |
| `output/pdf/probe-branch-change-log.md` | 机制层改动的完整论证（为什么这么改） |
| `docs/rubric-cp-evaluation.md` | 协议细则（rubric_cp_v1 计分/恢复/口径） |
| `docs/eval-methodology/defect-mining/` | 团队挖掘方法学与实操手册（235 题实跑经验） |
| DataSet 仓库 `评分点覆盖审计_20261010.md` | 数据底盘覆盖盘点 |
