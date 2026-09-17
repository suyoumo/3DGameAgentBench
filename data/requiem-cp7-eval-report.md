# 地下挽歌 cp7：首次自动评测

结果：**Judge 判定 9/9 通过，得分 100%**。本次真实调用 Codex CLI + GPT-5.6-Sol，未使用模拟判分。

## 实验参数

- 日期：2026-09-12，America/New_York。
- 输入：`C:\Github\3dgamebench_tasks\Built_Games\3drpg_地下挽歌（难度要求不达标）\cursor_opus_5\cp7\index.html`。
- 被测产物：Cursor + Opus 5，cp7。
- 标准：供题文档第 7 轮原始 9 项；排除历史人工得分、末轮追加修改及末轮 23 项综合复核。
- Judge：`codex+gpt-5.6-sol`；超时 3600 秒。使用现有 harness 默认参数，未显式覆盖 reasoning effort。
- 任务 ID：`22e00308-eeb6-4e0f-ae5b-0315e8c66edc`。
- Run ID：`1d3dcf1e-abc2-44a1-9415-01e60d18e4f2`。
- 约 00:12:32 创建快照，00:12:58 启动 Judge 浏览器，00:29:33 写出 verdict；全流程约 17 分钟。
- 原文件、游戏快照与 Judge 参考文件 SHA-256 一致：`EA230A6A04F805C7377F68E1F415B45FB78F6195EAE708D045E17C5E9043CF8D`。评测后原文件哈希未变。

## 逐项结果

| ID | 标准 | Judge | 证据摘要 |
|---|---|---|---|
| cp7_1 | Boss 触发 | PASS | 两个印记、门升高 5；入场后关门，Boss 激活且生命 200，名称和生命条可见。 |
| cp7_2 | 第一阶段追击与近战 | PASS | 位移/时间与约 2.5 米/秒一致；一次近战使生命 45→25。 |
| cp7_3 | 骨矛与三方向灵火 | PASS | 固定交替；骨矛命中生命 90→75；三枚灵火的运行时 damage 字段为 10。 |
| cp7_4 | 转阶段 | PASS | Boss 降至 100 后进入 transition；期间攻击不掉血；约 2.0166 秒后 scale=3，提示文字可见。 |
| cp7_5 | 五方向灵火与冲击波 | PASS | 五枚灵火的运行时 damage 字段为 12；冲击波命中生命 75→50，半径采样到约 9.47。 |
| cp7_6 | 翻滚躲避远程 | PASS | 骨矛、灵火和冲击波接触时无敌标志为 true，生命分别保持 90、90、70，投射物继续运动。 |
| cp7_7 | 胜利状态 | PASS | BossHP=0、phase=defeated、gamePhase=victory；胜利文字可见；等待后 Boss 不再变化。 |
| cp7_8 | 暂停与重开 | PASS | 暂停期间 Boss 位置和冲击波半径不变；进行中、暂停、死亡后 R 重置角色、敌人、印记、门、冷却、粒子、镜头和 Boss。 |
| cp7_9 | 完整流程通关 | PASS | Judge 通过输入操作完成收集、开门、Boss 两阶段与胜利；最终玩家剩余 5 生命。 |

## 结果边界

- 这是一次 LLM Judge 结果，不是独立确定性测试全部通过，也不评价末轮追加需求或美术质量。
- cp7_3 的单枚灵火 10 点伤害、cp7_5 的单枚灵火 12 点伤害，判分理由主要引用运行时 damage 字段；没有在理由中提供单枚命中的独立生命差值。冲击波半径实测到约 9.47，精确 10 米上限也未提供边界采样。因此 100% 不应解释为所有数值都已被严格独立验证。
- 初始浏览器采证显示持续绘制、状态推进，控制台错误为空。检测器将 game_type 标为 2d_canvas，不能据此否定这是 Three.js 3D 游戏；此分类未纳入本次九项判分。

## 产物

- [评测标准 JSON](C:/Github/3DGameAgentBench/data/requiem-cp7-criteria.json)
- [原始 Judge verdict](C:/Github/3DGameAgentBench/sandbox/22e00308-eeb6-4e0f-ae5b-0315e8c66edc/judge_1d3dcf1e-abc2-44a1-9415-01e60d18e4f2/verdict.json)
- [初始浏览器证据](C:/Github/3DGameAgentBench/sandbox/22e00308-eeb6-4e0f-ae5b-0315e8c66edc/judge_1d3dcf1e-abc2-44a1-9415-01e60d18e4f2/scene_info.json)
- [胜利截图](C:/Github/3DGameAgentBench/sandbox/22e00308-eeb6-4e0f-ae5b-0315e8c66edc/judge_1d3dcf1e-abc2-44a1-9415-01e60d18e4f2/screenshots/victory.png)
- [结果 API](http://127.0.0.1:8400/api/eval/22e00308-eeb6-4e0f-ae5b-0315e8c66edc)

本机前端仍运行在 [Arena](http://127.0.0.1:8400)，可从 Tasks 查看该 Folder Eval 任务。
