# 3DGameAgentBench

[项目主页](https://3dgameagentbench.github.io/) · [跑题器手册](authoring_module/README.md) · [评分点工作流](docs/rubric-pipeline-overview-zh.md) · [评分启动器](docs/EVAL_LAUNCHER_GUIDE.md)

本仓库用于维护多轮 3D 网页游戏基准。模型在同一份游戏工程上逐轮接收需求，每轮交付一个可运行版本。评估既要检查最后一轮新增的功能，也要确认早先提出、交付时仍然有效的要求。

## 三个模块

| 模块 | 输入和产出 | 代码入口 |
| --- | --- | --- |
| 跑题器 | 分轮需求和资源 → 工作区、逐轮检查点、运行记录与任务包 | [Web 与 CLI](authoring_module/)、[共享进程运行时](runtime_module/) |
| 挖掘器 | 题面、需求历史、候选要求和验证样本 → 经审核、实机校准并冻结的评分包 | [评分点设计](app/services/rubric_design/)、[拆分](app/services/rubric_decomposition/)、[挖掘验收](docs/rubric-mined-acceptance-pipeline-zh.md) |
| 评分器 | 指定版本的游戏和冻结评分包 → 浏览器证据、逐项判决与汇总报告 | [批量入口](scripts/launch_eval_from_pack.py)、[场景评估](app/services/scene_harness.py)、[清单评估](scripts/eval_new_model_hardbench.py) |

论文统计口径为 65 个游戏，529 轮请求，每个游戏 5–11 轮。25 组模型与运行工具组合各交付 65 款游戏。每组共用 1,071 个检查项，归入 443 个功能模块。末轮的 580 项覆盖 65 款游戏，早轮的 491 项覆盖 61 款游戏。两组检查都作用于交付版本。研究功能回归时，还需要在不同版本上核对同一条仍有效的要求。

## 安装与运行

在仓库根目录使用 Python 3.12 或更高版本以及 [uv](https://docs.astral.sh/uv/)。

```sh
uv sync
uv run playwright install chromium
uv run arena-batch --help
uv run python scripts/launch_eval_from_pack.py --help
```

外部模型需要在本机安装并认证相应 CLI，或配置受支持的 API。用本地环境变量或未纳入 Git 的配置文件传递凭据。运行模型会消耗额度，并可能执行模型生成的命令。请使用隔离环境并检查输入、资源和日志。

### 1. 跑题器

每款游戏使用单独的目录，按顺序放入 `round1_prompt.md`、`round2_prompt.md` 等文件和随附资源。评分包和评审记录应放在模型工作区之外。

```sh
uv run arena-batch scan /path/to/tasks
uv run arena-batch adapters --refresh
uv run arena-batch import /path/to/tasks --game T001 --harness "$HARNESS_ID" --concurrency 1
uv run arena-batch status "$BATCH_ID" --json
```

将 `HARNESS_ID` 设为本机可用的适配器 ID。`BATCH_ID` 取自启动时输出。通过 `uv run arena-authoring` 打开 [本地控制台](http://127.0.0.1:8400)，试玩服务默认使用 8401。模块内独立安装时，批处理命令名为 `arena-authoring-batch`。

- CLI 导出位于 `OUTPUT_DATA/<游戏>/<适配器>/<批次>/`。先核对 `run.json` 里的模型、完成状态、轮数，再查看 `checkpoints/cpN/`。中断批次的 `final/` 可能只是最近一次成功的版本。
- 可移交的任务包位于 `sandbox/authoring-task-packages/`。完整文件结构、会话恢复、超时和各适配器设置见[跑题器手册](authoring_module/README.md)。
- 只有分轮提示词的旧归档使用 [run_archive_tasks.py](scripts/run_archive_tasks.py)。先执行 `--preflight-only`，明确选择 `--session-mode same` 或 `fresh`。确认输入可信后才使用 `--allow-unsafe-local-agent`。续跑保持原任务、预算和输出目录并加 `--resume`。`app/services/executor.py` 是兼容实现，正式跑题使用上面的批处理入口。

### 2. 挖掘器与评分包管理

按[管线总览](docs/rubric-pipeline-overview-zh.md)选择与已有工件匹配的步骤。维护人员可从下表直接定位实现。

| 工作 | 入口与依据 |
| --- | --- |
| 核对题面、轮次及运行记录 | [输入核对](scripts/audit_rubric_run_inputs.py) · [时间表与版本对齐](docs/rubric-workflow-v1.9-zh.md) |
| 构建父项和原子项，检查题面覆盖 | [联合生成](scripts/author_atomic_rubrics.py) · [既有评分表拆分](scripts/decompose_rubrics.py) · [修订审核](scripts/review_rubric_revisions.py) |
| 维护增难项并审核适用性 | [隐藏项入口](scripts/author_hidden_atomic_rubrics.py) · [挖掘验收规则](docs/mining-acceptance-rule-zh.md) |
| 实机校准、共享取证和判分 | [校准入口](scripts/calibrate_authored_rubrics.py) · [v1.12 工作流](docs/rubric-workflow-v1.12-zh.md) |
| 冻结与交接 | [数据集拼装](scripts/assemble_dataset_rubrics.py) · [评分包启动手册](docs/EVAL_LAUNCHER_GUIDE.md) |

冻结后保存评分包版本、原子与父项映射、适用轮次及证据要求。修订时另存版本，保留历史运行所用的包。不要将尚未取得有效证据的项直接计为游戏失败。

### 3. 评分器

已有运行结果和评分包时，可以直接执行本节。建议一次选择一个模型和批次，先做离线校验。

```sh
uv run python scripts/launch_eval_from_pack.py \
  --runs-dir /path/to/submissions --pack-dir /path/to/pack \
  --tasks T001 --output-dir results/run-01 --prepare-only
```

检查 `launch_plan.json` 的任务、模型、源码路径以及 `shard_list.txt`。确认无误后，移除 `--prepare-only`，根据需要指定 `--preset`、`--workers` 和 `--env-file`。默认使用 Codex CLI。保持输入、裁判设置与输出目录一致可续跑。最终查看 `summary.json` 和 `summary.md`。用 `--tasks all` 选择评分包中的所有任务。

| 其他评估工作 | 入口 |
| --- | --- |
| 已冻结的逐项 JSON 清单 | [分阶段评估](scripts/eval_new_model_hardbench.py) · [离线汇总](scripts/score_new_model_hardbench.py) |
| 按指定版本执行轨迹 | [轨迹脚本](scripts/run_folder_trajectory.py) · [格式说明](docs/folder-trajectories.md) |
| 复核取证与裁判差异 | [固定证据重判](scripts/hardbench_release/rejudge_fixed_evidence_v31.py) · [重复判分](scripts/repeat_atomic_judgment.py) |
| 诊断与恢复 | [评估协议](docs/evaluation-protocol-quality/README.md) · [恢复已核验的捕获](scripts/recover_atomic_batch.py) |

场景评估中，任一必要子项失败则父项失败，只有全部必要子项通过时父项才通过。其余情况保留未决状态，并保留每个子项的证据。论文的 Module Score 还涉及跨配置联合拟合，单批次的通过率报告不能直接代替论文分数。

## 发布与维护

[发布仓库](https://github.com/suyoumo/3DGameAgentBench) 独立维护跑题器、评分器、运行依赖和合成样例。这里保留完整研发流程和历史记录。导出时只选取运行及判分所需文件，检查代码、测试、文档和资源的依赖闭包。私有历史、评分点构建与增难实现、内部配置、真实评审记录和数据包留在维护侧。

提交前核对 `git remote -v`，防止把本仓库的分支推到同名旧地址。更多专题文档见 [docs](docs/)。
