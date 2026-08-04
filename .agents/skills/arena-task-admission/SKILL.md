---
name: arena-task-admission
description: 把一道人造好的 threejs-arena 题（benchmarks/<id>/suite.json，含需求轮次与评分点）改造到符合接入/准入要求。当用户说"把这道题推到准入链全绿 / 让题目符合接入要求 / 完成准入改造"时使用。人负责设计题目与评分点，本 skill 负责其后的合规化改造：修结构、写 golden、跑准入链。
---

# Arena 造题准入改造

人的创造性工作（设计每轮需求 + 评分点）完成后，由你把题目推到准入链门 1–4 全绿。
这**不是**质量评审（质量由门和人审保证），你的职责是**接入改造**：让题目符合系统的
格式契约与验证要求。

## 先读（按顺序）

1. `benchmarks/<题目id>/suite.json` — 人设计的题（语义默认是对的）。
2. `probe_longhorizon/AUTO_ADMIT_PROMPT.md` — 完整流程、golden 硬规则、三级授权、
   停止条件。**详细规则以它为准，本 skill 只做导航。**
3. `benchmarks/lane_dodger_3d/golden/cp1_index.html` — golden 写法范例。

可选背景：`probe_longhorizon/TASK_ONBOARDING.md`（人话版全局）、
`TASK_STANDARD.md`（R 规则）、`CHANGE_PROTOCOL.md`（C 规则）——lint 报错时按规则号查。

## 要执行的脚本（都在仓库根目录跑）

| 步骤 | 命令 | 通过标准 |
|---|---|---|
| 主循环（一键） | `.venv/bin/python probe_longhorizon/admit_chain.py --suite <id>` | 输出"门 1–4 全绿" |
| 单跑 lint（改结构后快速验证） | `.venv/bin/python probe_longhorizon/task_admission.py --suite <id>` | E=0 W=0 |
| 单跑 golden 自检 | `.venv/bin/python probe_longhorizon/golden_replay.py --suite <id>` | 全 PASS |
| 归约 verdict | `.venv/bin/python probe_longhorizon/suite_admission.py --suite <id>` | 门 1–4 后应为 admission_pending（等人审） |

门 5 人审签字（`human_review.py`）与真实模型实跑（`run_change_experiment.py`）
**不属于你**，完成后交还给人类。

## 工作循环

1. 跑 `admit_chain.py --suite <id>`，挂在哪门修哪门（诊断会直接告诉你修什么）；
2. 缺 `golden/cpK_index.html`（K=1..轮数）就写：cpK = 前 K 轮需求累积的正确实现，
   硬规则见 AUTO_ADMIT_PROMPT（importmap 本地栈 / 监听挂 window / __arena_state 每帧
   重赋 plain object / 撤回字段真不存在 / 禁随机 / 数值精确兑现）；
3. 改 suite.json 按**三级授权**：
   - A 级结构合规化（补 taxonomy、判据接线、schema 键、防泄漏措辞）→ 直接改，汇报列清单；
   - B 级测量语义（升级存在性断言、修算子/采样不匹配、宽时序窗、delta_gt 方向无关化）
     → 可以改，汇报里显著标注+逐条理由；
   - C 级设计缺陷（变更轮无区分度、需求矛盾、测系统评不了的东西）→ 不许改，停手上报；
4. 改完 suite.json 重跑 `admit_chain.py`（产物自动过期，链从头跑很便宜）；
5. 全绿 → 汇报：各门结果、A 级清单、B 级改动及理由、剩余人审步骤。
   5 次循环仍卡同一门 → 停手上报，别硬凑。

## 纪律

- 浏览器串行：同一时刻只跑一条准入链，别再并行起别的 replay/mutation；
- 只动 `benchmarks/<题目id>/`，不碰任何已有 suite；
- `taxonomy.counted_in_116` 保持 `false`（过审后由人类翻 true）；
- 完工前抽查一份 golden 确实可玩（起 `python -m app.main` 后访问
  `http://localhost:8400/assets/<题目id>/golden/cp1_index.html`）。
