# Golden20：接入已有合同，按缺口恢复

2026-11-10。代码分支 `codex/golden20-gap-closure`，基于主仓库 PR #98 的合并提交 `d4f290c0`；DataSet 固定为 `43b6fa932f84f12b638bdac2289e634cb14243e6`。本轮不提高准出门槛，不改已有判词，不重新评分已完成的兄弟项。

## 当前可以直接使用的部分

新增 `scripts/assemble_dataset_rubrics.py`，沿 DataSet 当前执行状态、registry、selection 和审核包声明的来源及 SHA256，装配后10题的原生评分规格。父项必须匹配当前题面、历史、父文和权重；来源丢失时只接受明确引用的相同内容副本。没有把旧版合同按题号强行套到新版题目上。

| 后10题接入结果 | 数量 | 含义 |
|---|---:|---|
| 可导出的轮次 | 69/69 | 全部通过现有整题入口的规格校验 |
| 已装配父项 | 715 | 含105项原来源已有的 unresolved，未抹除限制 |
| 已装配原子 | 4,052 | 复用原合同和审核，不新增模型拆分 |
| 缺少确切来源的父项 | 54 | 保留在769个评分父项分母内 |
| 非评分共享引用 | 1 | `U009.cp10.r5` 单列，不当成漏分 |

196个父项的原始语义审核 findings 继续保留。它们用于复核和改进，不能被悄悄删除，也没有被统一变成新的准出阻塞。装配完成表示能够接入后续取证、判分；不表示这些题已经评分完成或准出。

修复了 `AUDIO` 标签的兼容缺口：允许保留原标签，但合同仍须要求真实音频。由此恢复2个父项、4个原子；当前音频能力不足的路由仍为 `runtime_unsupported`，不会用截图或源码冒充听觉证据。独立代码审核还发现标准中额外父项可能被静默漏掉，现已拒绝这种不匹配并加入回归用例。

```sh
python scripts/assemble_dataset_rubrics.py \
  --dataset-root /path/to/3DGameAgentBench_DataSet \
  --output-dir /path/to/new-assembly \
  --path-map /root/worktrees/dataset-golden20-atomic-scoring=/path/to/3DGameAgentBench_DataSet \
  --path-map /root/worktrees/dataset-golden20-rubric-opt=/path/to/3DGameAgentBench_DataSet
```

输出包含逐轮 `rubric_specification.json`、`rubric-input.json` 及总表 `assembly.json`。输出目录应独立于 DataSet，保留原库。

## 未发布父项的恢复工具

新增 `scripts/recover_dataset_publications.py`，每次处理一个冻结 checkpoint，只生成尚未发布的父项，默认每批不超过3项，并使用完整原题面与历史。现有602个已发布父项及其审核原样复用。

生成、独立审核和至多一次语义修订分别保存。审核失败后续跑可复用候选，不再重新生成；每阶段最多3次传输尝试，预算跨恢复累计。鉴权、余额等问题暂停执行，未发送的阶段不消耗预算。已收到 provider 响应或已发布规格但状态文件尚未写完的中断也可恢复，避免重做成功阶段。

新发布采用 `mixed/import` 并逐项标注旧来源、新调用及新审核，不能冒称原模型已经批准。用 `--prepare-only` 离线固定输入和调用身份，后续使用相同参数与 `--resume` 接续：

```sh
python scripts/recover_dataset_publications.py \
  --source /path/to/original-specification.json \
  --output /path/to/recovery \
  --harness deepseek-api+MiniMax-M3.1-Flash \
  --timeout 600 --prepare-only
```

本轮尚未启动144个未发布父项的在线批量恢复，不能把工具就绪写成144项已补齐。最新来源盘点找到 T005 的8项同源候选，以及 T122 的2项跨轮同文参考；它们不能直接继承原审批，需要重新对齐并审核。普通1–10组的111题与 Golden20 20题没有交集，不能用其他组的完成数填补这里的缺口。

## MiniMax 接口与实际验证

现有数据式 judge 入口增加显式 `JUDGE_API_PROTOCOL=anthropic`。原 OpenAI 协议保持兼容；`deepseek-api+MODEL` 是沿用的通用入口名称，不代表请求一定发给 DeepSeek。

凭据通过运行环境注入 `JUDGE_API_KEY`，不写入配置、报告或仓库。MiniMax 使用以下非敏感配置：

```sh
export JUDGE_BASE_URL=https://api.minimax.cn/anthropic
export JUDGE_API_PROTOCOL=anthropic
export JUDGE_TRANSPORT=minimax-anthropic-messages
export JUDGE_REASONING_EFFORT=max
export JUDGE_MAX_OUTPUT_TOKENS=32768
export JUDGE_DISABLE_THINKING=0
export JUDGE_USE_CURL=1
```

请求发送原生图片、`thinking.type=adaptive` 和 `output_config.effort=max`。完整原始响应、实际模型、参数与用量保留；只解析 text，thinking 不当成判词。`stop_reason=max_tokens` 仍按截断处理，不产生有效评分。

Anthropic 的总输入按新增输入、缓存创建和缓存读取三部分合计；输出中的 thinking 已包含在 `output_tokens` 内，不重复相加。超时未报告的用量保留未知，不补零。更换模型、协议或参数使用新的调用身份，不静默混用 Step-5 旧票。

T086 只补 `T086.cp1.r3 / r3.a4 / default`。已有 a1–a3、旧 a4 UNKNOWN 和所有失败调用均保留。正式对照使用相同评分正文、相同11张截图和状态/输入记录，没有重复采证，也没有把人工分析或旧判词传给新 judge。最终获得两份有效 FAIL，第二槽经历一次格式失败续评；180秒对照的6次超时仍保留。详见 [T086大请求、超时与续评实测](t086-minimax-validation-20261110.md)，不能外推为20题总体准确率。

## 验证与交接

最终完整回归为 **3,751 passed、31 subtests passed**，226.53秒。首次全测有一次已有 Playwright 截图测试返回 `Unable to capture screenshot`；未改代码的单项复测2项通过，随后完整复测全通过。两份完整日志均保留。

本机交付目录为 `golden20-gap-closure-20261110/`，包含最新装配输出 `assembled-last10-audio/`、54项来源缺口 `assembly-gaps-audio.json`、最新来源盘点 `current-source-followup.md/json`、144项恢复输入、T086原始采证与逐次调用、测试记录。大体积证据不提交主仓库。

下一步按实际队列推进：验证新 judge 的大请求稳定性，再从未发布项的小批试点开始恢复；54项缺源需要取得明确引用的原文件或以新作者流程重新建立合同。已成功接入和判分的部分继续复用，不要求所有题重新拆分或重跑。
