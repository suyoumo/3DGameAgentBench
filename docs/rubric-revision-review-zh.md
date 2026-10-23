# 人工最小修订稿的独立复核

当已有明确原父项问题和人工修订正文时，用 `review_rubric_revisions.py` 直接复核这份固定稿，减少生成器反复重写整表的风险。它与已有父项审计独立分账，不把人稿伪装成既有审计批准；只审真实父项源文，不审旧原子、游戏产物或分数。

本入口保留旧表批准协议，供选择固定人工稿的用户使用；它不接到[新版联合生成的 advisory 审查循环](rubric-pipeline-overview-zh.md)前面。新版流程无需这张批准票。

原稿和修订稿均为完整 `DecompositionRequest`，含 `checkpoint/task_prompt/rubrics/history`。题面、历史、父项 ID、顺序和权重必须相同，只允许 `rubrics[].text` 改变，至少改一项。缺父项、增删项、权重变更或无修改会在调用前拒绝。

可选 `--notes` 为 JSON 列表，仅变更父项可有一条说明：

```json
[
  {
    "criterion_id": "ACTUAL_PARENT_ID",
    "reason": "说明原正文为何与明确题面冲突，并给误判反例。",
    "prompt_refs": [{"checkpoint": 2, "quote": "实际题面的连续原文"}]
  }
]
```

理由未被视为批准依据。额外字段如游戏证据、源码或分数拒绝；引文须位于当前或历史实际题面。独立模型重新核对全部父项，未改项也覆盖，逐项返回批准或问题。模型只给反馈，不生成新正文。整个原表额外缺覆盖的建议独立写 `coverage_suggestions`，不会为了它强迫改写一个正确父项。

```bash
python scripts/review_rubric_revisions.py \
  --original /path/to/CP02.original.json \
  --proposed /path/to/CP02.proposed.json \
  --notes /path/to/CP02.notes.json \
  --output /path/to/new-source-review \
  --harness codex+gpt-6-astra --timeout 900
```

一次执行只有一次独立源文复核调用，使用既有 data-only 模型调用层，默认 `gpt-6-astra`，可显式选择其他 harness；拒绝后只保留稿件、原响应和 `feedback.json`，退出状态非零。修改人稿后选择新输出目录再复核，程序不自动修正文、不抽重试审批。

全部父项批准才写 `revision-review.json` 和 `reviewed-request.json`。记录规范化原/新输入哈希、完整调用输入哈希、模板哈希、逐父项复核及工件哈希。`verify_reviewed_revision()` 在拆分前再次核对所有来源、批准、父项覆盖和精确导出。它不接受改过的正文继续沿用旧批准。

可加 `--decompose-output /path/to/new-atoms`，通过后用同一 harness 调既有拆分器，默认 `--decompose-timeout 1500 --decompose-max-attempts 2`。审核目录的 `decomposition-binding.json` 和拆分目录的 `revision-review-binding.json` 记录审核哈希与 publication；partial 保留 partial，不表示整轮已发布。拆分失败保留已审人稿及失败绑定，不将其变成游戏 FAIL。此选项会产生额外的拆分/语义复核调用，应按调用预算选用。

这个入口不做实机校准。源文审查通过和拆分发布都不能证明玩法行为、所有模型评分完成或正式排行，所有工件 `formal_ranking_ready=false`。
