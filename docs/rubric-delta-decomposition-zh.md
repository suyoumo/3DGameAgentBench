# 只拆已审变更父项

完整 CP 原子输出较长时，`decompose_rubric_delta.py` 按 1–2 个父项一组拆已审人工修订点，保留整份已审请求作上下文，减少每次调用输出规模。它不生成整轮替代规格，也不修改原长调用目录。

这是旧表流程的可选工具，不是[父子联合生成与 advisory 实测链路](rubric-pipeline-overview-zh.md)的前置批准门。新题或整轮重建设计仍优先使用联合生成入口。

```bash
python scripts/decompose_rubric_delta.py \
  --review /path/to/source-review/revision-review.json \
  --input /path/to/source-review/reviewed-request.json \
  --ids ACTUAL_CHANGED_PARENT_ID \
  --output /path/to/new-delta --group-size 1 \
  --harness codex+gpt-6-astra --timeout 1500 --max-attempts 2
```

先加 `--preflight-only` 可核验完整审核工件与精确请求、已变更 ID、完整分母及排除项，不调用模型、不创建输出。默认 `--group-size 1`，可设 2；至少选一个真实已审变更父项，重复、未知或未改 ID 拒绝。当前入口接受 `review_rubric_revisions.py` 的已审固定稿；独立新增 public 需先经完整源文复核，不能借旧批准插入。

每组规格的 `input.rubrics` 保留实际子集，题面与历史原样保留。拆分和独立原子复核调用另外接收 `full_reviewed_request_context` 与 `delta_scope`：全部同轮父项作语境，输出仍严格限定选中父项。宿主不改原子或批准，不禁用录像证据，不用当前评分通道缺口改标准。

这不新增原始视频判读能力：当前原生评分继续使用实际送给判分器的图像及时间证据，归档录像本身不能获得 PASS。录像契约需有充分且实际被判断的渲染帧覆盖，缺口保留 UNKNOWN；新版 public/hidden 联合生成仍按当前采集能力要求 image，时序和持续视觉校验不放宽。

输出包括原审核、完整已审请求、子集请求、`selection.json`、每组独立拆分目录、`delta-binding.json`、`status.json` 和 `delta-bundle.json`。记录审核哈希、完整请求哈希、实际组请求哈希、全声明父项 ID/数量、选中/排除 ID 和规格哈希。返回规格再次检查实际输入、harness和独立语义复核；失败组保留真实失败记录，其余组继续。

组内 `publication=full` 仅表示该 1–2 父项组齐备；`complete_checkpoint_publication=false` 始终保留。partial 仍为 partial，未选项继续存在于完整分母，不拼出虚构完整 CP 规格。三个候选校准可挂同一真实子集规格，报告要引用对应 delta binding 与选择范围；本入口不运行实机校准，不发布分数或排名。
