# Neon Outpost cp6：纯评测

## 实验参数

- 模式：已有游戏快照 + LLM Judge；不生成游戏、不生成新 rubric、不修改原游戏。
- 原成品：`C:/Github/3dgamebench_tasks/Built_Games/3D未来感枪战Game/opus5_rounds/cp6/index.html`。
- 标准：C6 当轮人工评分表的 10 项。description 已逐项与原表“怎么算对”列完全核对；历史人工结果未提供给 Judge。第 10 项“拾取数值整数显示”为原表的附加检查；不采用最终 47 项综合复核。
- Judge：`codex+gpt-5.6-sol`，超时 3600 秒，未覆盖 harness 默认参数。未调用 rubric 生成模型。
- 开始时间：2026-09-12 09:40:42 America/New_York。
- Task：`88997e56-750a-4796-b2e9-21e8b0cc6651`。
- Run：`f6582474-a1d6-473c-b67b-ec3937d4d9c6`。
- 初始校验：cp6 全部 33 个文件的快照哈希与原文件一致；入口、主脚本、本地 Three.js 资源 HTTP 检查均为 200。

## 结果

评测完成。Judge 于 2026-09-12 10:11:00 America/New_York 写出 verdict（距离创建任务约 30 分钟）。API 原始得分为 **1/10，10%**。

**这个 10% 不能解释为游戏只有 10% 的功能正确。** 唯一 PASS 是 cp6_7，置信度 92%；其余九项全部标记 `incomplete`，置信度 45%–48%，理由是未取得完整运行时证据。自动玩家只推进到第二波，没有进入 Boss 战。

| 评分项 | Judge 原始结果 | 实际证据范围 |
|---|---|---|
| cp6_1–cp6_6：Boss 流程、阶段、部位、硬直、选招 | FAIL / incomplete | 打过第一波、进入第二波，未到第五波和 Boss；不是已证实 Boss 功能缺失。 |
| cp6_7：回声记录与重演 | PASS / 92% | 六秒记录时移动与朝向变化、弹匣 18→0；回声位置、朝向与射击序列支持 Judge 的结论。未做独立逐帧一致性验证。 |
| cp6_8：回声交互与冷却 | FAIL / incomplete | 观察到冷却计时，但未完整验证伤害、击杀、导弹/部位交互、不受伤及不拾取。 |
| cp6_9：场景破坏与结算 | FAIL / incomplete | 观察到重开恢复及少量物体受击；多阶段破坏、碰撞/寻路、范围伤害和 Boss 结算未覆盖。 |
| cp6_10：三类拾取整数显示 | FAIL / incomplete | 备用弹药拾取 0→24 可见；生命与防护增量未覆盖。 |

当前评分器把 Judge 明确返回的 `passed=false` 计入分母，前端因此显示九项 FAIL 和 10%；本报告保留原始分数，没有把它改写为九个已确认游戏缺陷。

## 证据验收

- 保存 133 张 PNG、123 条工具命令、2,718 个键鼠事件；回放时间线长 26:01.847。
- 全部 133 张图片 HTTP GET 均为 200 且内容非空。
- 126 张图片有 Judge 的具体 rubric 标记，另 7 张公共/未归属。标记常为多项共享，因此各 rubric 的截图数量相加会大于总图片数。
- cp6_7 关联 41 张；cp6_2–cp6_6 各 0 张，反映 Boss 子项的采证空缺。
- 评测结束后再次校验：原成品及运行快照的全部 33 个 cp6 文件与运行前哈希一致。
- 测试过程中出现过 Windows 命令参数引用/JSON 格式错误；原日志保留了失败尝试，后续正常动作也一并记录。
- 前端实测：打开本任务、切换 cp6_7，显示 PASS/92%、41 张关联截图，并成功切换到判词引用的 `cp6_7_complete_record_start.png`。实际启动回放，观察到自动进入游戏、受伤和死亡画面，抽查至约 2:21 后停止；停止按钮确认禁用。未验证完整 26 分钟的轨迹一致性，抽查中重放得分与原始截图不同，因此应以原始截图和日志为判分证据。

## 查看证据

在[前端](http://127.0.0.1:8402/)打开 Tasks → `Folder Eval: 3D未来感枪战Game` → `回放测试 / 查看证据`。

- [固定评分项](C:/Github/3DGameAgentBench/data/neon-outpost-cp6-criteria.json)
- [实验参数和运行前哈希](C:/Github/3DGameAgentBench/data/neon-outpost-cp6-eval-run.json)
- [截图分组与回放 API](http://127.0.0.1:8402/api/eval/88997e56-750a-4796-b2e9-21e8b0cc6651/runs/f6582474-a1d6-473c-b67b-ec3937d4d9c6/replay-evidence)
- [原始 verdict](C:/Github/3DGameAgentBench/sandbox/88997e56-750a-4796-b2e9-21e8b0cc6651/judge_f6582474-a1d6-473c-b67b-ec3937d4d9c6/verdict.json)
- [原始动作日志](C:/Github/3DGameAgentBench/sandbox/88997e56-750a-4796-b2e9-21e8b0cc6651/judge_f6582474-a1d6-473c-b67b-ec3937d4d9c6/replay.jsonl)
- [回声：开始记录](http://127.0.0.1:8402/judge-evidence/88997e56-750a-4796-b2e9-21e8b0cc6651/f6582474-a1d6-473c-b67b-ec3937d4d9c6/screenshots/cp6_7_complete_record_start.png)、[记录中射击](http://127.0.0.1:8402/judge-evidence/88997e56-750a-4796-b2e9-21e8b0cc6651/f6582474-a1d6-473c-b67b-ec3937d4d9c6/screenshots/cp6_7_complete_record_firing.png)、[回声重演](http://127.0.0.1:8402/judge-evidence/88997e56-750a-4796-b2e9-21e8b0cc6651/f6582474-a1d6-473c-b67b-ec3937d4d9c6/screenshots/cp6_7_complete_echo_replay3.png)

## 解读边界

- 截图数量不代表子条件覆盖程度。Judge 的 rubric 标记可能把同一截图关联到多项；关联本身不证明截图足以支持这些项。
- 未实际到达 Boss 战的条目不能据此断言游戏实现错误。需区分观察到的缺陷、测试操作困难和未覆盖条件。
- 回放重执行记录的输入，不重新判分，也不保证与原轨迹逐帧一致。
