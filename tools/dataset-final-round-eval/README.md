# 末轮试跑的离线观察工具

**只观察已有文件，不是官方运行、计费或评分入口。** 背景见[第1组历史审核](../../docs/reviews/group1-final-round-terra-api-audit-20261120-zh.md)。工具只依赖 Python 标准库，路径均由调用者指定；不读凭据、不连网、不扫描兄弟仓库、不写停止文件。无需原始题包、规格或 manifest。

```sh
T=tools/dataset-final-round-eval
python3 "$T/progress_dashboard.py" RUN/progress.json
python3 "$T/spend_monitor.py" receipts RUN
python3 "$T/spend_monitor.py" receipts RUN --rates local-rates.json
python3 "$T/spend_monitor.py" ledger ledger.jsonl
```

- **进度快照**：列出每个任务的状态、当前并行的父项、各状态的父项数，以及本次运行已记录的耗时。`reported_parents` 是已有状态记录的数量；`PAUSED`、`NEEDS_RETRY`、`SKIPPED_SATURATED` 都不是 `COMPLETED`。整个进程 `FINISHED` 也不等于每个父项成功。
- **收据**：按 `RUN/<task>/<parent>/.../invocations/<id>/process.json` 读取 `judge-invocation/v1`。忽略别名、游戏源文件及非 API 记录；同 ID 的归档副本只计一次，归属、用量或模型冲突则报错。失败调用有用量也计入；缺失或不支持的用量单列。这是该目录**留存调用**的计数，可能包含重用的收据，也可能缺少已计费的调用。不是本次增量消费，亦不校验收据真实性。
- **可选估价**：默认仅列 token，不内置任何供应商价格。`priced_calls` 只含用量结构受支持、模型与费率表相符的调用（优先看回执模型，未回显时用请求模型）。`estimated_usd_known` 是这些调用的小计，未估价为 `null`；金额以十进制字符串输出。不要把部分小计或空目录当零账单。
- **旧账本**：按整份 JSONL 读取当时记录的 `cost_usd`，不重新定价，不和收据相加，也不按时间戳分摊给并行的题目。有用量的估价、无用量的显式预留、本地拒发、未知费用分开计数；记录为零但无用量的上游故障归入未知。文件损坏会报出行号。实际花费以服务商账单为准。

费率文件的**虚构示例**（单位 USD / 百万 token；仅用于说明格式）：

```json
{
  "model": "example-judge",
  "standard": {"input": 2, "cached": 0.5, "write": 3, "output": 4},
  "long_above_prompt_tokens": 100,
  "long": {"input": 4, "cached": 1, "write": 6, "output": 8}
}
```

按 Chat Completions 形状的 `prompt_tokens` 和 `completion_tokens` 计量。缓存读写是输入的子集，只按其各自的**完整单价**计一次；未报告缓存明细时按普通输入估价，不另外收取输出中的推理 token。可同时省略 `long` 和阈值；若提供，只有输入**严格超过**阈值才对整次调用使用长档。其他用量结构（例如只有 `input_tokens` 的收据）、不同模型或费率体系不适用。

## #131 十个文件的取舍

对照源 `0d8f59fd` 与基线 `5c405b64` 的三点差异，合并基点为 `37ea107b`。以下仅是移植范围，不是对原路线的认证。

| 原文件 | 保留或舍弃的理由 |
|---|---|
| `group1-final-round-terra-api-audit-20261120-zh.md` | 保留历史正文，包括 S/W/R/T 编号、试跑范围、作废原因及 geometry 更正；在页首标注当时的版本和非官方口径。 |
| `README.md` | 改为离线用法；不保留付费运行命令。 |
| `_roots.py` | 不移植。只读工具使用显式路径，无需定位指定名称的相邻仓库。 |
| `dataset_to_runner_spec.py` | 不移植。public/hidden 混合、引文回退、证据“全部必需”、占位角色及借用复核哈希均未独立复核；schema 合法不等于语义等价。 |
| `make_manifest.py` | 不移植。绑定上述转换、特定目录和模型，还固化了代理、并发与重试策略，会生成可执行的评测配置。 |
| `judge_smoke_test.py` | 不移植。会读取真实凭据、向指定地址发送请求；不是离线测试。 |
| `judge_wire_proxy.py` | 仅提取账本观察与分档估价思路。无服务端、鉴权头透传、上游转发、并发预留或金额上限。不能把客户端收据或固定预留当成实发参数或账单保证。 |
| `test_judge_wire_proxy.py` | 不保留代理集成测试。假上游的成功用例不能证明真实代理安全；改测实际移植的只读 CLI。 |
| `spend_monitor.py` | 保留按父项去重计量和可配置费用观察；不创建 STOP，不从少数已完成父项外推整题费用。未完成父项可能已有支出，各父项成本也并不相同。 |
| `progress_dashboard.py` | 保留各任务和父项的进度快照。移除固定小组布局、按开始时间归因共享账本和基于串行父项的 ETA；并发或续跑时这些推断不可靠。 |

定向测试（全部为临时合成文件，无真实请求）：

```sh
python3 -B -m unittest discover -s tools/dataset-final-round-eval -p 'test_offline*.py' -v
```
