# HardBench v5：从跑题产物开始评估

这是**评估方私有包**。不要把这个目录、隐藏评分点、评分原文或运行工作目录给生成游戏的模型。跑题端只交付每轮游戏快照和 runner 的原始 `run.json`。评估机需要支持本包协议的仓库、已安装的 Python 环境及可用的本地 Arena 评测服务。默认通过 Codex CLI 调用 judge；也可以显式选择下述直连 API。

在分发包所在目录执行：

```bash
export BENCH_REPO="/绝对路径/3DGameAgentBench"
./evaluate "/路径/到/某题/某模型/某批次" --preflight-only
./evaluate "/路径/到/某题/某模型/某批次"
```

预检只验证本地输入和代码，不连接 Arena 或调用模型；去掉 `--preflight-only` 才复核评分规格、生成取证计划、运行游戏并评分。预检输出 `evaluator_sha256`、`judge_harness` 及每轮模型可见源码的字符数 `source_prompt_chars`；仅源码就超过 950000 字符上限的轮次无法评分，预检直接失败。同一版本和输入重复执行会复用同一份报告。默认 API 为 `http://127.0.0.1:8404`，可用 `--api` 指定实际端口。可用 `BENCH_PYTHON` 覆盖默认的 `$BENCH_REPO/.venv/bin/python`。API 服务与启动器需要在可读同一快照路径的机器上运行。

**分发包不锁定代码版本。** `./evaluate` 使用 `BENCH_REPO` 中的入口，不与构包时的代码指纹比较。实际本地指纹会写入绑定和报告；题面、游戏快照、评分规格和包清单仍需完整匹配。默认建议从同一个 checkout 启动 Arena，避免部署或协议差异。代码升级后用新运行，旧报告原样保留。

**评估方法策略（evaluation policy）。** 一次运行的可选评估行为由一份完整策略决定，策略是运行身份的一部分：换策略就是新运行，旧报告原样保留。四个设置：`advisory_model_rounds`（写计划次数：一次完整构建加若干次定向修复）、`withhold_scope`（复核发现适配器缺陷时按 `scenario` 整场景还是按 `atom` 只扣受影响的原子）、`freeze_clock`（`preparation` 表示准备状态发布后、第一次输入前由宿主暂停页面时钟）、`shared_trigger_scope`（同一父项原子共用一段触发流程时，每个原子只对自己 check 声明的观察项负责）。

策略的来源按优先级：命令行 `--evaluation-policy <名称>`、该题的包内标记（`package.json` 的 `tasks.<题号>.evaluation_policy`）、包的标记（`package.json` 的 `evaluation_policy`，构包时用 `build --evaluation-policy` 写入）、题号规则（`app/services/evaluation_policies.json` 的 `task_rules`）、默认策略 `default`。来源只作溯源记录，写在 `result-binding.json` 的 `evaluation_policy_source` 与预检输出里，不进入运行 ID；因此显式写 `--evaluation-policy default` 与不写是同一个运行。

内置策略：`default`（2 轮、原子级扣下、准备期冻结时钟）与 `legacy-v5`（策略机制之前的行为：2 轮、按场景扣下、不冻结）。

**修复轮数按需开启。** 默认 2 轮（一次完整构建加一次定向修复）。需要第二次定向修复时三种开法，只改轮数、其余设置不动：单次运行加 `--evaluation-rounds 3`（1–5 均可）；构包时 `build --evaluation-rounds 3` 写入包标记；或在 `evaluation_policies.json` 的 `task_rules` 里给某题加 `"settings": {"advisory_model_rounds": 3}`。题号规则已为 T009、T016 开启 3 轮（第 1 组补丁报告：这两题一轮修复补不完）。轮数是运行身份的一部分，改轮数即新运行；`legacy-v5` 仍是 2 轮。`shared-trigger-scope` 是 `default` 之上再启用共享触发范围解读，题号规则已按 54 题扫描结果登记了需要的题（第 1 组 9 题及 T091/T092/T099/T102/T110/T089/T090/T165/T122）。不带策略的运行与 `legacy-v5` 完全一致；Arena 不支持该字段时会先报错，不会静默按自己的行为评估。

报告的 `summary.evaluation_policy` 复记本次运行的策略，`summary.atom_statistics` 给出末个已评估检查点的原子级计数（PASS/FAIL/UNKNOWN/扣下、未决前置的影响、两次判分不一致的原因、任一判分位 PASS 的比例）。父项仍是全或无，原子统计是诊断，不替代父项分。想对已有报告离线重算，无需新运行：

```bash
.venv/bin/python scripts/hardbench_atom_pass_rate.py "/输出目录/<运行ID>.json" [更多报告 ...] [--json 明细.json]
```

**证据量超出模型输入预算时**，宿主先按既有方式压缩传输；仍超限且场景的每个选择项都绑定到单个可稀疏判定的冻结原子时，会对**该次判分的每个场景**做确定性抽稀：每个场景保留全部锚点（首尾、读取错误、动作边界）并按比例均匀保留其余样本，逐场景在 `judgment_sample_thinning` 里声明原始数量、实际供给数量和被省略的原始下标区间，判分模型只能引用实际供给的下标。归档的 `runtime.json`、图片、事件和动作不受影响；单场景判分与批量判分同一规则。

**直连 Terra API**：在预检和正式命令中都加 `--judge-harness deepseek-api+gpt-6.1-terra@xhigh`，可与 `--final-round-only` 合用。`deepseek-api+` 是现有执行器的命名前缀，不会把请求送到 DeepSeek。启动器和 Arena 服务都需要从环境取得 `JUDGE_API_KEY` 和 `JUDGE_BASE_URL`；后者须为获准使用该模型的服务商 HTTPS API 基址（如 `https://api.openai.com/v1`）或完整 Chat Completions 地址，不要填代理地址、URL 密钥或查询参数。不要将密钥写入命令、配置文件或评估包。

规格复核、场景构建、进度和判分使用同一模型；直接发送 `reasoning_effort=xhigh` 和 `max_completion_tokens`（默认 32768，可通过 `JUDGE_MAX_OUTPUT_TOKENS` 调整），不发送 `max_tokens` 或 `temperature`。不支持其他协议、禁用推理、curl 或替代传输。预检只检查本地配置，不验证账号权限；正式运行在复核前核对 Arena 的非密设置。端点哈希、协议、模型和实发参数属于运行身份；改变端点或预算需新运行，只轮换密钥不改变运行 ID。连接失败或服务商返回不同模型时不切换到 Codex。

续跑需要保留原服务数据库和本次运行绑定的 evaluator。首次部署、且希望数据库和录像缓存也不占用代码仓库时，可在所选 checkout 根目录运行（先执行 `uv sync` 安装本 checkout 的依赖）：

```bash
cache="$HOME/Desktop/3DGameAgentBench_DataSet/正式提交/.arena"
ARENA_DATA_DIR="$cache/data" ARENA_SANDBOX_DIR="$cache/sandbox" ARENA_SERVER_PORT=8404 \
  .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8404
```

用 `curl -fsS http://127.0.0.1:8404/api/folder-eval/evaluator` 检查实际运行中的 Arena。新入口接受能够接收冻结规格、回报版本和任务指纹的兼容服务。报告的 `evaluator_sha256` 是本地版本，`arena_binding.evaluator_sha256` 是 Arena 版本；不同会记录 `arena_binding.version_mismatch: true`，不因差异拒绝提交。没有受支持的 API（如 404）、服务无法证明实际版本（如 409）、错题、错规格或错 judge 仍会报错。续跑沿用已绑定的服务地址、版本、任务 ID 和数据库；遇到这类错误先核对启动路径和服务日志。

| 结果 | 如何使用 |
| --- | --- |
| 退出 `0`，`summary.complete: true` 且 `source_unchanged: true` | 本次所选范围评分完整。完整报告也不等于获准发布排名。 |
| 退出 `0`，`summary.execution_status: completed_with_known_gaps` | 可执行检查已经完成，只剩导入审计登记的证据缺口。`summary.known_gap_atom_ids_by_checkpoint` 列出原子 ID，`summary.complete` 仍为 `false`。可查看诊断分、分数区间和覆盖，不纳入完整成绩。 |
| 退出 `3` | 已有报告，但存在未完成的可执行检查，或无法确认它们已完成。查看逐轮状态、judge 判词和 Arena 日志；不要填 0 分。 |
| 其他非零 | 输入、服务、评估程序或运行状态出错。保留日志和报告，处理该题后再续跑；其他题可以独立开始。 |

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
