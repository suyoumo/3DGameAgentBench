# 既有视觉问题：本机复核入口

更新：2026-11-09。[机器索引](visual-review-index.json) 汇集两个既有 T016 实验的 **8条明确问题和9条采样充分性分歧**。索引不修改原判、分数或准出，也不代表全部历史问题已经列完。参考者知道变体身份，不是外部人工盲审。

| 实验 | 已确认误 PASS | 已确认误 FAIL | UNKNOWN 漏反例 | 标签有依据但解释错误 | 采样分歧 |
|---|---:|---:|---:|---:|---:|
| 完整父项：48槽、38份接受判词 | 2 | 0 | 1 | 3 | 9 |
| 标题输入 A/B：8槽 | 1 | 0 | 0 | 1 | 0 |

同一原子、同一图像的重复和两批实验不能当成不同题目计算总体准确率。采样分歧不是已确认误 FAIL。解释错误单列，不能将仍有原图支持的标签直接删掉。旧误判继续保留，不因后续修复回填成功。

每条记录包含实验、原子、重复、调用身份、原判、复核分类、计分影响、处理意见，以及原答、真实请求、宿主决定、运行记录、原图和独立审计的文件位置。全部路径相对于 `accuracy-evidence-audit-20261109/complete-parent-followup`。每个 SHA256 对应明确路径所指文件的原始字节，`hash_object=file_bytes`。尤其注意：旧标题审计的 `raw_answer_sha256` 实际对应 **parsed.json**，不是 raw-response.txt；索引已明确区分两者。

从仓库根目录执行以下命令。将证据根指向本机实际交接目录，并为输出选择新的路径；已有报告不会覆盖：

```sh
.venv/bin/python -m scripts.report_evaluation_record \
  /path/to/complete-parent-followup/frozen-judgment-run \
  --verify \
  --output /path/to/new-report/complete-parent.json \
  --html /path/to/new-report/complete-parent.html \
  --reviews docs/evaluation-protocol-quality/visual-review-index.json \
  --evidence-root /path/to/complete-parent-followup
```

页面中的调用消耗只统计第一个目录；复核区按索引分别展示两个实验。要看标题 A/B 的8次调用，将第一个目录改为 `complete-parent-followup/title-input-ab-run`，使用另一个新输出文件。旧的仅 JSON 命令仍然可用，不要求提供 `--html` 或 `--reviews`。

本机静态 HTML 无脚本、不联网，不会调用模型或重新取证。展开问题可以打开原件；文件链接只允许证据根目录内的文件，越界和外指符号链接不会生成链接。证据缺失或哈希不符会保留问题条目并明确提示。文件哈希一致只证明记录可对应，宿主接受只表示结构接受，两者都不等于判词正确。

复核时先看原子契约和原答，再看实际原图与 runtime 的 event/action 映射，最后核对独立审计结论。运动反例使用实际 Enter 前的 event4、event5 原图；已有局部放大图只供说明，不能冒充当时发给 judge 的输入。

更早的 T175 箱体误认、T016 缺 R 说明的稳定误 PASS，以及修复后的局部结果，仍见[准确性实验](accuracy-results.md)、[实践报告](practical-results.md)和[后续实验](followup-results.md)。本索引未将这些历史统计混入上述两个实验。
