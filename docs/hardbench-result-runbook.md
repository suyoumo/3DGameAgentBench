# HardBench v5：从跑题产物开始评估

这是**评估方私有包**。不要把这个目录、隐藏评分点、评分原文或运行工作目录给生成游戏的模型。跑题端只交付每轮游戏快照和 runner 的原始 `run.json`。评估机需要本版本仓库、已安装的 Python 环境及可用的本地 Arena 评测服务。默认通过 Codex CLI 调用 judge；也可以显式选择下述直连 API。

在分发包所在目录执行：

```bash
./evaluate "/路径/到/某题/某模型/某批次" --preflight-only
./evaluate "/路径/到/某题/某模型/某批次"
```

第一条只验证本地输入和代码，不连接 Arena 或调用模型；第二条自动绑定、复核评分规格、生成取证计划、运行游戏并评分。预检输出 `evaluator_sha256`、`judge_harness` 及每轮模型可见源码的字符数 `source_prompt_chars`；仅源码就超过 950000 字符上限的轮次无法评分，预检直接失败。同一版本和输入重复执行会复用同一份报告。默认 API 为 `http://127.0.0.1:8404`，可用 `--api` 指定实际端口。换机器先设置 `BENCH_REPO` 为安装了此版本的仓库绝对路径；默认使用该目录的 `.venv/bin/python`。API 服务与启动器需要在可读同一快照路径的机器上运行。

**发布时把包与代码一起冻结。** 从本次发布的 Git 提交（不要用会移动的分支名）建立评估 worktree，从该 checkout 再构建评估包，并从同一 checkout 启动 Arena。旧版包里的 `evaluate` 可能默认指向旧 worktree，且不会主动核对版本，不要用旧包的入口开正式批次。新版启动器内置构建包时的指纹；正式调用模型前比对 Arena 的 `/api/folder-eval/evaluator`，再从 `/api/folder-eval/bound` 提交。上一个进程、旧 editable 依赖、错版本任务或缺少判分发布指纹的成绩均不接受。发生代码升级时新建运行 ID，旧成绩原样保留；`--accept-evaluation-code-change` 不可跳过正式指纹校验。

**直连 Terra API**：在预检和正式命令中都加 `--judge-harness deepseek-api+gpt-6.1-terra@xhigh`，可与 `--final-round-only` 合用。`deepseek-api+` 是现有执行器的命名前缀，不会把请求送到 DeepSeek。启动器和 Arena 服务都需要从环境取得 `JUDGE_API_KEY` 和 `JUDGE_BASE_URL`；后者须为获准使用该模型的服务商 HTTPS API 基址（如 `https://api.openai.com/v1`）或完整 Chat Completions 地址，不要填代理地址、URL 密钥或查询参数。不要将密钥写入命令、配置文件或评估包。

规格复核、场景构建、进度和判分使用同一模型；直接发送 `reasoning_effort=xhigh` 和 `max_completion_tokens`（默认 32768，可通过 `JUDGE_MAX_OUTPUT_TOKENS` 调整），不发送 `max_tokens` 或 `temperature`。不支持其他协议、禁用推理、curl 或替代传输。预检只检查本地配置，不验证账号权限；正式运行在复核前核对 Arena 的非密设置。端点哈希、协议、模型和实发参数属于运行身份；改变端点或预算需新运行，只轮换密钥不改变运行 ID。连接失败或服务商返回不同模型时不切换到 Codex。

已有 Arena 只有在指纹相同时才可复用，续跑时还要保留原服务数据库。首次部署、且希望数据库和录像缓存也不占用代码仓库时，可在发布 checkout 根目录运行（先执行 `uv sync` 安装本 checkout 的依赖）：

```bash
cache="$HOME/Desktop/3DGameAgentBench_DataSet/正式提交/.arena"
ARENA_DATA_DIR="$cache/data" ARENA_SANDBOX_DIR="$cache/sandbox" ARENA_SERVER_PORT=8404 \
  .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8404
```

用 `curl -fsS http://127.0.0.1:8404/api/folder-eval/evaluator` 检查实际运行中的 Arena。返回的 `evaluator_sha256` 要与预检一致；404 表示服务太旧，409 表示需要修正运行环境或重启。

评估命令返回 `3` 表示已生成报告但未达到完整评分条件，不应用作完成成绩。

正式导出包校验失败时，可在仓库运行 `.venv/bin/python scripts/inspect_authoring_package.py "/导出包根目录"`，查看清单中哪些文件缺失、变更、多出或为链接。该命令只读，不解压日志，不调用 judge。返回 `0` 只说明清单匹配，不能证明题面、模型身份或游戏来源已经核实；它不能生成或授权排名。

只评最后一轮时，预检和正式运行都加 `--final-round-only`。结果仍须包含全部轮次快照以核对跑题身份，但只复核、取证和评判最终检查点；较早轮次只作为该轮题面历史，因此冻结输入与完整运行的最后一轮相同。范围写入运行身份：运行ID不同，不会续跑或混入完整轨迹报告。报告的 `summary.evaluation_scope` 为 `final_checkpoint`，`evaluated_checkpoints` 为最后一轮；此时 `summary.complete` 只表示该轮评分完整，`trajectory` 与 `trajectory_scores` 为 `null`，只使用 `final`/`final_scores`，不能当作轨迹成绩。不加该参数时行为与以前相同。

| 跑题产物 | 评估器怎样处理 |
| --- | --- |
| 正式 `arena-authoring-task-package` 导出目录 | 仅有一个 build 时直接传包根；有多个模型或多次运行时传原包内对应的 `builds/<build>/`，不要把它单独拷走。读取该次生成的模型回执、已发布的逐轮入口，并将冻结题面与评分包对照。 |
| `run.json` + `checkpoints/cp1/game/index.html` 等 | 读取实际运行标识、adapter、模型和已完成轮次；按准确题名或 `Txxx` 识别题。 |
| 单个 archive-v3 `builds/<build>/` | 从 `task.json`、`build.json` 取题名和运行身份；逐轮比对原始题面哈希。 |
| `rounds/cp1/index.html` 或 `每轮快照/round-1/index.html` 等 | 只取本轮网页和资源；不读取旁边的历史评判。无结构化运行回执时只记为未具名产物，不推断模型或思考档。 |
| 旧题名不含题号 | 已确认同题后加 `--task T003` 等题号。题号冲突、缺轮、重复入口或只有 `final/` 时停止，不猜测。 |

`run.json` 没有逐轮题面哈希时，报告会记录这一限制。题名和轮数相同不代表题面版本相同；正式比较应使用本包的原题面运行新模型。原始生成思考档缺失时也不补填。

`prompt_path` 和 `rubric_path` 已在包内补全，保留原文和 SHA-256。评分以 v5 **当轮活跃的**公开/隐藏父项、权重和原子为准，不用旧分数，不恢复已剔除项。不可按原证据规则判定的事项在导入审计中列明，不伪造得分。独立复核是评估程序的一步，不需要同学手编场景计划或填写审核结果。

默认输出到 `~/Desktop/3DGameAgentBench_DataSet/正式提交/<题号>/<运行ID>/`，不需要把成绩写入评估代码仓库。要换位置，运行 `./evaluate "/跑题产物" --output-dir "/评估结果"`；同一轮续跑沿用同一个输出目录。不同模型或不同内容分别保存，不覆盖同题其他运行。没有搬迁或重算历史结果。

| 同一次运行下的文件 | 用途 |
| --- | --- |
| `<运行ID>.json` | 逐轮报告，也是中断续跑的依据。只有 `summary.complete` 和 `source_unchanged` 均为 `true` 才是完整结果；文件存在不等于完成。 |
| `<运行ID>.specifications/` | 当轮复核记录和冻结的评分规格。 |
| `result-binding.json`、`inputs/import-audit.json` | 跑题身份、游戏与输入哈希、不可判定项。预检仅准备输入，不生成成绩报告。 |

该目录是评估侧私有运行目录，不应整目录交给跑题模型。Arena 服务的数据库和取证缓存仍由服务自身配置；换输出目录不迁移这些服务数据。此入口使用 `rubric_cp_v1`，不会自动批准发布实验批次。

HardBench v5 `evaluate` 入口默认使用 `codex+gpt-6.1-terra@xhigh`：评分规格复核、场景构建、判分及启用的进度模型使用同一选择器。CLI 发出 `-m gpt-6.1-terra -c model_reasoning_effort="xhigh"`。所选模型写入运行身份；用 `--judge-harness codex+gpt-6.2-sol@xhigh` 做独立实验，不覆盖或续跑 Terra 报告。复现旧条件时，使用旧结果所绑定的模型和冻结代码版本。

更新后重启 Arena；使用 Codex 时，启动器和服务的 `PATH` 都需要能访问已登录、获准使用目标模型的 `codex`。不要设置 `ARENA_JUDGE_TRANSPORT=zcode-agent`。judge 默认值不改变游戏生成侧的模型或历史成绩。
