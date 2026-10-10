# 如何生成拆分 rubric（冻结规格）runbook

> 拆分 = 把每轮**原评分表**里的父评分点，拆成带判定契约的**原子项 + 测试 case**，经独立语义复核后固化为**冻结规格**（`SPECIFICATION_ONLY` artifact），供实机评测复用。
> 代码位置：**main 分支（`a593d89` 及之后）**，模块 `app/services/rubric_decomposition/`。
> 怎么用规格跑分见同目录 `rubric-eval-run-guide-zh.md`；网页操作图解见 `rubric-decomposition-guide-zh.pdf`。

## 1. 输入 / 输出

**输入**（一个 CP 一份 request JSON）：

```json
{
  "checkpoint": 3,
  "task_prompt": "该 CP 的原始 prompt 全文",
  "rubrics": [
    {"id": "cp3.r1", "text": "评分点：…\n判定标准：…", "weight": 1}
  ],
  "history": [ /* 此前各轮的 {checkpoint, task_prompt, rubrics}，仅作上下文，不追加为评分项 */ ]
}
```

- `rubrics` 的 id/text/weight 必须与后续评测清单里的 criteria **逐字一致**（校验时文本只容忍首尾空白）。
- 历史人工得分、备注一律不进输入。

**输出**：完整冻结规格 artifact（核心是 `detailed_rubrics.json`，含逐父项的原子项、case、判定契约），加上 `input`、`semantic_review`、prompt 哈希等元数据。**这一整个 artifact 才是"冻结规格"**，缺任何一块都过不了校验。

**校验规则**（`app/services/rubric_specification.py::validate_rubric_specification`）：

- 必须是 `rubric_decomposition` 模块产物，版本/状态匹配，带 `prompt_sha256`、`review_prompt_sha256`；
- 语义复核不得有未解决的拒绝项；
- 挂到评测任务时：criteria 必须与冻结的父评分点 **id、文本、权重一一对应**；task prompt 必须与冻结输入一致。
- 规格 SHA-256 指纹会写进任务响应（`rubric_specification_sha256`），跨模型对比时应核对同一指纹。

## 2. 方式 A：网页单 CP（自动拆分，最省事）

`New Eval → 评测已有游戏` → 勾选 **拆分评分点后评测** 并填该 CP 原始 prompt 与 CP 编号。服务端自动：拆分 → 独立复核 → 校验冻结 → 进入实机评测。固定 GPT-6 Astra medium。失败任务即停，不会降级为普通评分。逐步截图见 PDF 手册。

## 3. 方式 B：批量流程内自动拆分（推荐给正式跑分）

`scripts/run_folder_trajectory.py` 正式执行时，每个 CP 先拆分+复核再评测；**成功保存的拆分不重做**，`--resume` 直接复用。首轮跑完后，把生成的规格固定为清单里的 `rubric_specification_file`，供后续模型/复跑使用——**不要给每个模型重新拆分**，否则跨模型分数不可比。

## 4. 方式 C：独立脚本（只想生成规格，不跑游戏）

`scripts/decompose_rubrics.py`：只拆分，无游戏输入、无实机评分。

```bash
uv run python -X utf8 scripts/decompose_rubrics.py \
  --input cp3-request.json \
  --output data/rubric-specs/dirge-cp3 \
  --harness codex+gpt-6-astra \
  --timeout 300 --max-attempts 2
```

- `--input`：第 1 节格式的 request JSON；`--output`：**新目录**（已存在则拒绝，产物永不覆盖）。
- `--harness` 默认是 `codex+gpt-5.6-sol`；**要与评测管线口径一致请显式传 `codex+gpt-6-astra`**。
- 成功时打印 `detailed_rubrics.json` 路径与父项/原子项/未解析数量；失败打印原因且不发布规格。
- 产物目录里同时落 `prompt.txt`、`review_prompt.txt`、schema 与每次尝试的请求/响应，可审计。

## 5. Golden20 taxonomy 结果能不能直接拿来用？——不能直接用

`results/golden20-taxonomy-2026-10-09/accepted_rubrics.json`（57 个通过批次、201/512 条父项、874 原子项）**只是拆分阶段的成果发布**，且发布时做了裁剪：每个批次只有 `detailed_rubrics` + 原 artifact 的 SHA-256，** deliberately 省略了 `input`、`semantic_review` 等"全量输入历史"字段**（README 与文件内 `scope` 字段都写明了）。而 `validate_rubric_specification` 要求完整 artifact——所以这份文件**无法直接作为 `rubric_specification_file`** 挂进评测清单。

两条可行路径：

1. **找回完整 artifact**：taxonomy 运行时的完整产物"留存于执行环境，未上传"。如果那台环境还在，把每个任务的完整规格（含 input/semantic_review/哈希）取回，即可直接复用这 201 条已验收父项，并保证与当时的拆分口径完全一致。
2. **用管线重新拆分**（默认选择）：把 Golden20 各题做成清单（注意：`prepare_rubric_cp_inputs.py` 只内置三游戏，Golden20 需要新写清单生成，见 run guide 第 3.2 节），让方式 B 现拆现冻结。代价是重新调用模型，且复核拒绝率会同样存在；好处是规格天然完整、可直接跑。

## 6. 质量口径（必读，避免误读 39.3%）

Golden20 taxonomy 这轮（生成 gpt-6-astra / 复核 gpt-5.6-sol，均 medium）的结果：

- 136 批次全部完成评测，0 个未解决运行故障；通过 57（41.9%），语义复核拒绝 44（32.4%），结构/引用/来源校验失败 30（22.1%），格式错误 5（3.7%）。
- **父项发布覆盖率 39.3%（201/512）是"覆盖率"，不是准确率**；29 个片段仍标为未解析。
- 主要阻断点是**语义复核**与**来源/引用校验**；拒绝可能来自生成、复核或规则本身，不能直接归因于 taxonomy。
- 已知待办（README 原文归纳）：优化引用约束、人工抽查遗漏指控、对齐未解析项口径。这些是**质量提升项，不是跑分的硬阻塞**——未拆出/未解析的父项在评测中记 UNKNOWN，代价是覆盖率下降。

因此决策口径建议：**先用现有管线开跑（接受首轮覆盖率偏低），同时并行补 rubric 质量**；而不是等 512 条全部拆净再开跑。

## 7. 成本与注意事项

- 拆分/复核各是每 CP 一次模型调用链（medium effort），失败自动重试至多 `--max-attempts` 次；大批量前先小规模试跑估算用量。
- 冻结规格不可手改：任何字段改动都会导致哈希/校验不过或 resume 指纹不匹配。要改口径 = 重新生成规格 + 换新报告 ID。
- 跨模型比较的铁律：**同一道题、同一份冻结规格**（核对 `rubric_specification_sha256`），否则分数不可比。
