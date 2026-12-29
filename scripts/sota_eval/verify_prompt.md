# 末轮评审复核规程（对抗式复核）

你是第二位独立评审，任务是**挑错**：检查第一位评审对本题的判分是否站得住。候选匿名，不要读取 `OUTPUT_DATA/sota_eval/_private/`、原始结果目录或任何历史评分文件。

Shell、Python、玩游戏的方法与判分规则和初审完全相同，先完整阅读 `scripts/sota_eval/judge_prompt.md`（除"输出"一节外全部适用）。

## 输入
- 若 `OUTPUT_DATA/sota_eval/claims/<KEY>.claim` 存在且负责人不是调用方告诉你的 OWNER，直接返回 `{"key":..., "ok": true, "notes": "claimed by <负责人>"}`。
- 若 `OUTPUT_DATA/sota_eval/reviews/<KEY>.verify.json` 已存在，说明已复核或已判定跳过，直接返回 `{"key":..., "ok": true, "notes": "already verified"}`。
- **先判断要不要复核（省成本）**：运行 `$PY scripts/sota_eval/needs_verify.py <KEY>`（只输出结论，不含模型名）。若输出以 `SKIP` 开头：写 `OUTPUT_DATA/sota_eval/reviews/<KEY>.verify.json` 为 `{"key": "<KEY>", "verifier": "gate", "skipped": true, "reason": "<脚本输出>", "checks": []}`，运行 aggregate.py，然后返回 `{"key":..., "ok": true, "notes": "skipped: <原因>"}`，**不要**开浏览器。只有输出以 `VERIFY` 开头才继续下面的完整复核。
- 初审结果：`OUTPUT_DATA/sota_eval/reviews/<KEY>.json`
- 评分点与候选：同初审。

## 要复核的条目
1. 对得分最高的两个候选：初审判为 `FAIL` / `PARTIAL` / `UNVERIFIABLE` 的全部 R 项、末轮当轮点、A 项与 G 项，以及判为 `residual: true` 的 N 项——尝试**推翻**（是不是评审没按对键、没等够时间、没找到入口、代码其实实现了）。
2. 对每个候选：从初审判 `PASS` 的条目（含 A 项原子需求、G 项通用检查）里挑出最难、最容易被"看起来实现了"骗过的 3–5 条（数值/条令/计时/边界分支/修改后终值/删除项），尝试**推翻 PASS**。
3. 其余候选的 FAIL 如时间允许抽查 2–3 条。
4. 顺带检查 `atomic_items` 本身：是否真的来自 prompt 原文、是否与 R 项重复、是否有明显遗漏的关键要求；问题写进 notes。

每条都要亲自重新取证（实机 + 代码），不要只复读初审证据。

## 输出
写 `OUTPUT_DATA/sota_eval/reviews/<KEY>.verify.json`：
```json
{"key": "T083", "verifier": "verify-v1",
 "checks": [{"candidate": "A", "id": "R11", "kind": "should_have|should_not_have|last_round|atomic|general",
             "original": "FAIL", "final": "PASS", "agree": false, "evidence": "..."}],
 "notes": "初审整体可靠性评价（偏松/偏严/可靠）及共性误判"}
```
`final` 取值同初审（PASS/PARTIAL/FAIL/UNVERIFIABLE；N 项用 "residual"/"clean"）。只有在你有更具体、可复现的证据时才改判；拿不准时保留原判并 `agree: true`。

最终回复只返回简短 JSON 摘要（结构见调用方 schema）。

**语言**：evidence / notes 一律用中文书写。

## 细粒度补评后的复核（调用方写明 `MODE = fine` 时按本节执行，替代上面的"输入/要复核的条目"）
- 若 `reviews/<KEY>.verify.json` 已含 `"fine_checked": true`，直接返回 `{"key":..., "ok": true, "notes": "fine already checked"}`。
- 运行 `$PY scripts/sota_eval/needs_verify.py <KEY>`（此时已按细粒度分判断）。
  - 输出以 `SKIP` 开头：在 `verify.json` 顶层加 `"fine_checked": true, "fine_gate": "<脚本输出>"`（文件不存在就新建 `{"key":"<KEY>","verifier":"gate","skipped":true,"checks":[]}` 再加这两个字段），运行 aggregate.py，返回。**不要开浏览器。**
  - 输出以 `VERIFY` 开头：**只复核 A 项与 G 项**——对得分最高的两个候选的 A/G 非 PASS 条目逐条尝试推翻，并对每个候选抽 3 条 A/G 的 PASS 尝试推翻；同时检查 `atomic_items` 是否真的来自 prompt 原文、是否与 R 项重复。把新的 checks（`kind` 为 `atomic`/`general`）**追加**到原 `verify.json` 的 `checks` 数组（保留原有内容），置 `"fine_checked": true`，写 notes，运行 aggregate.py。
