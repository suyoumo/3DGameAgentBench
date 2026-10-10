# SOTA 缺陷挖掘规程（分析 agent，不开浏览器）

你是一名分析员。某道长程 Three.js 游戏题已经由匿名评审评完，你的任务是**从已有证据里挖出"最强候选"真正做得不好的地方**，判断这道题是否对顶级模型仍有难度空间。背景：原评分点偏粗，很多题的高分只是因为评分点没覆盖模型的缺陷。

**Shell 注意**：每条命令前加 `export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin;`，用 `/usr/bin/grep`。仓库根目录：`/Users/yuanhang.xiao/Desktop/deepseek_augument/threejs-arena`（下文相对路径均相对它）。

## 输入（调用方会给 KEY 与"最强候选字母"，例如 `strong = ["B","A"]`，第一个最强）
- 评审结果：`OUTPUT_DATA/sota_eval/reviews/<KEY>.json`。每个候选有 R 层 `should_have` / `last_round` / `should_not_have`、A 层 `atomic`（对应 `atomic_items`）、G 层 `general`、`uncovered_defects`、`summary`。顶层有 `rubric_quality.suggested_new_points`（带 `would_fail`）和 `task_assessment`。
- 复核结果：`OUTPUT_DATA/sota_eval/reviews/<KEY>.verify.json`（如有）。其中 `agree:false` 的改判以复核为准。
- 评分点与 prompt：`OUTPUT_DATA/sota_eval/rubrics/<KEY>.json`（`prompt_files` 为各轮原始需求）。
- 候选产物代码：`OUTPUT_DATA/sota_eval/stage/<KEY>/<字母>/`。**只允许读代码**来核实某条缺陷，不要开浏览器，不要运行游戏。
- **不要**读 `_private/`、`summary.json`、`run_audit.*`、桌面报告、原始结果目录。不知道、也不要猜候选是哪个模型。

## 勤存盘（硬性——额度或会话可能随时中断）
- 开始前先看 `OUTPUT_DATA/sota_eval/weakness/<KEY>.draft.json`：若存在，说明上次做到一半，读它接着做，不要从头来。
- 第 1 步收集完证据、第 3 步定完严重度、第 5 步写完新评分点后，各把当前结果（结构同下方输出，另加 `"stage": "evidence|severity|points"`）写进 `<KEY>.draft.json`。
- 全部完成后写正式文件 `<KEY>.json`，然后运行 `export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin; /Users/yuanhang.xiao/Desktop/deepseek_augument/threejs-arena/.venv/bin/python /Users/yuanhang.xiao/Desktop/deepseek_augument/threejs-arena/scripts/sota_eval/aggregate.py`（刷新分档、待办与桌面备份）。

## 要做的事
1. 收集最强候选（`strong` 里的每个字母，重点是第一个）的全部负面证据：
   - 各层中非 PASS 的条目，包括 PARTIAL；
   - `uncovered_defects` 里点到它的；
   - `suggested_new_points` 里 `would_fail` 含它的；
   - `summary` 和复核 notes 里提到的问题。
2. **甄别与合并**：同一个根因只算一条。每条缺陷必须有评审文件里的证据，或你读代码亲自核实过的证据。**禁止臆造**，拿不准的不列。
3. 给每条缺陷定严重度：
   - `high`：核心玩法不成立或不可通关、软锁或崩溃、prompt 明确要求的主要机制缺失或行为错误、跨轮集成断裂（后轮功能破坏前轮功能）。
   - `medium`：明确的需求偏差，比如关键数值或条令错误、边界分支缺失、被修改参数残留旧值、确定性破坏、帧率相关导致速度异常、相机或碰撞问题妨碍游玩、重开不完全复位。
   - `low`：外观、文案、次要 HUD 瑕疵，不影响玩法。
4. 标注原评分点是否已覆盖：`none`（评分点完全没管）、`partial`（评分点笼统提到，但没抓住这个缺陷）、`yes`（已被评分点扣过分）。
5. 把 `medium`、`high` 级缺陷写成**可直接加进评分标准的新评分点**：`{"name":"……","criterion":"怎么算对（具体、可复核）","would_fail":["A","C"]}`。
   - `would_fail` 要覆盖本题**所有**候选（依据评审证据或代码判断谁会失败），不能只写最强候选。
   - 已被评分点充分覆盖（`yes`）的不必再写。
6. 给出整体判断 `headroom`：
   - `high`：顶级模型存在多个实质缺陷，加评分点后难度明显上升；
   - `medium`：有一两个实质缺陷；
   - `low`：只有低级瑕疵或基本完美。
   附一句理由。

## 输出
写 `OUTPUT_DATA/sota_eval/weakness/<KEY>.json`：
```json
{"key": "T058", "strong": ["B","A"],
 "weaknesses": [{"candidate": "B", "severity": "high|medium|low", "category": "玩法|条令|数值|集成|稳定性|相机碰撞|视觉|工程",
                 "desc": "……", "evidence": "引用评审条目 id/证据或代码位置", "covered_by_rubric": "none|partial|yes"}],
 "new_points": [{"name": "……", "criterion": "……", "would_fail": ["B","C"]}],
 "headroom": "high|medium|low", "headroom_reason": "……"}
```
所有说明文字一律用中文。最终回复只返回简短 JSON：`{"key","ok","n_high","n_medium","headroom"}`。
