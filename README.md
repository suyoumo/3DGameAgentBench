# threejs-arena

## 造题与跑题教程

造题器的安装、网页图文操作、单题与批量 CLI 命令见 **[Arena Authoring README](authoring_module/README.md)**。当前造题流程只填写每轮需求、执行 Harness 构建和试玩 Checkpoint，已移除 Draft 评分点填写；下文的评测与标注说明属于独立的评测流程。

**评测（rubric → 拆分 → 实机评分 → 挖掘加难）的完整流程、入口命令与文档导航见 [Rubric 评测管线总览](docs/rubric-pipeline-overview-zh.md)。**

**Agent / 同学一键启动评估（HardBench-v5 末轮全评分点）见 [通用评估启动器说明](docs/EVAL_LAUNCHER_GUIDE.md) 及下文「Agent 如何启动评估」。**

当前评估协议分支的评分步骤、父子项完成规则、证据路由与准出要求见 [交互式流程说明](docs/evaluation-protocol-quality/latest-method.html)，复现入口见 [评估协议使用指南](docs/evaluation-protocol-quality/README.md)。局部实验状态与整题准出分开报告。

当前实测发现与逻辑联合取证见[评分点流程 v1.8](docs/rubric-workflow-v1.8-zh.md)，父子生成、反馈修订及 hidden 命令见 [v1.7](docs/rubric-workflow-v1.7-zh.md)，基础证据契约见 [v1.6](docs/rubric-workflow-v1.6-zh.md)；旧批准协议保留在 [v1.5](docs/rubric-workflow-v1.5-zh.md)。

## Agent 如何启动评估（HardBench-v5 一键评估入口）

如果你是接手评估任务的 **AI Agent** 或同学，用户只需要提供三个信息即可启动完整、隔离、可断点续跑的末轮全评分点评估（详细手册见 **[docs/EVAL_LAUNCHER_GUIDE.md](docs/EVAL_LAUNCHER_GUIDE.md)**）：

1. **`--runs-dir`**：模型跑题产物目录（支持 `arena-authoring-task-package`、`run.json + checkpoints/cp1..cpN`、`build.json + task.json` 或纯 `checkpoints/` / `rounds/` / `每轮快照/` 目录，单题/多题/多模型混合均可自动发现）；
2. **`--pack-dir`**：HardBench-v5 评分包目录（格式如 `HardBench-v5-严格54题-六组评估包-20261121`，自动兼容六组总包、单个 `第X组_XX题` 分组包或独立 `Txxx/Txxx.json` 目录）；
3. **`--tasks`**：要评估的题号列表（例如 `T003,T009,T017` 或 `all`，也可通过 `--task-file` 传入）。

### 标准两步执行流程

```bash
# 第 1 步（推荐）：离线发现、校验并生成末轮父评分点切片（不调用 LLM，10 秒确认输入无误）
.venv/bin/python scripts/launch_eval_from_pack.py \
  --runs-dir "/path/to/跑题产物目录" \
  --pack-dir "/path/to/HardBench-v5-严格54题-六组评估包-20261121" \
  --tasks "T003,T009,T017" \
  --output-dir "/path/to/eval_output" \
  --preset codex \
  --prepare-only

# 第 2 步：启动隔离 Arena 并完成评估（自动分配空闲端口、开启全套已验证准确度与效率开关、支持断点续跑）
.venv/bin/python scripts/launch_eval_from_pack.py \
  --runs-dir "/path/to/跑题产物目录" \
  --pack-dir "/path/to/HardBench-v5-严格54题-六组评估包-20261121" \
  --tasks "T003,T009,T017" \
  --output-dir "/path/to/eval_output" \
  --preset codex \
  --workers 2 \
  --probe-codex
```

### 切换 Judge 模型（内置 `--preset`）

密钥一律通过环境变量 `JUDGE_API_KEY` 或 `--env-file` 传入，**严禁写入代码或提交仓库**：

| `--preset` | Judge Harness | 协议 / 默认端点 |
|---|---|---|
| `codex`（正式默认） | `codex+gpt-6.1-terra@xhigh` | Codex CLI（自动兼容 `~/.codex/config.toml` 自定义 provider） |
| `minimax` | `deepseek-api+MiniMax-M3.1-Flash` | Anthropic / `https://api.minimax.cn/anthropic` |
| `stepfun` | `deepseek-api+step-5-preview` | OpenAI / `https://api.stepfun.com/step_plan/v1` |
| `kimi` / `kimi-fast` | `deepseek-api+k3.1-pro-highspeed` / `kimi-for-coding` | OpenAI / `https://api.kimi.com/coding/v1` |
| `glm` / `glm-flash` | `deepseek-api+glm-5.4` / `GLM-5.3-Flash` | Anthropic / `https://open.bigmodel.cn/api/anthropic` |

外部 API 示例：
```bash
JUDGE_API_KEY="<your-api-key>" \
.venv/bin/python scripts/launch_eval_from_pack.py \
  --runs-dir "/path/to/跑题产物目录" \
  --pack-dir "/path/to/HardBench-v5-严格54题-六组评估包-20261121" \
  --tasks "T003,T009,T017" \
  --output-dir "/path/to/eval_output_minimax" \
  --preset minimax \
  --workers 2
```

### Agent 评估验收要点

- **输出物**：运行结束后在 `--output-dir` 下生成 `launch_plan.json`（匹配清单）、`specs/<TASK>/<MODEL>/parent_shards/...`（逐父评分点完整报告与证据）以及汇总表 **`summary.json` / `summary.md`**。
- **断点续跑**：`--output-dir` 必须位于 `--runs-dir` 与 `--pack-dir` 之外；中断或遇额度上限后，用**完全相同的 `--output-dir` 与 `--preset`** 重跑即可跳过已完成分片、无缝续跑。
- **严谨口径**：默认保留完整录屏（`record_video=True`）、视觉独立双判 + 第 3 判高置信多数仲裁（fail-closed）与宿主证据契约；`UNKNOWN` 和 `unmeasurable` 绝不可按 0 分计入，须检查对应父评分点报告中的 `unknown_reason` / `unmeasurable_reason`。
- **已有预处理切片**：若用户直接提供已切好的 `_local_eval_specs` 目录，可直接用 `scripts/run_student_eval.py <specs目录> --only T001 ... --probe-codex`。

## 这个项目在评什么

现在各种"AI 写代码"的工具（模型 + CLI 的组合，比如 Qwen CLI、Codex、Kimi CLI）号称能写游戏。但绝大多数评测只给 AI **一份一次性的需求文档**，看它一把能写成什么样。

真实用户不是这样干活的。真实用户会说：

> 第 1 轮："给我做个 3D 打地鼠游戏。"
> 第 2 轮："加个连击系统，再加三条命。"
> 第 3 轮："命中分从 10 改成 25。"
> 第 4 轮："加个按 Enter 才开始，再加 30 秒倒计时。"

**这个项目评的就是：AI 跟着一个不断改主意的用户，在同一份代码上连续改 N 轮之后**，代码还好吗？新需求做对了吗？旧功能改坏了吗？让删的东西删干净了吗？

每轮改完，系统自动打开浏览器运行 AI 的代码，用预先设计好的**评分点**自动判分（比如"点击地鼠后分数应该 +25"、"倒计时到 0 游戏应该结束"），最后汇总出每个"模型 + CLI"组合的轨迹分和终态分，上排行榜。

所以仓库里最重要的资产不是代码，是**题目**——一道题 = 一串用户需求（4–8 轮）+ 一组评分点 + 每轮一份标准答案。题出得好，评测才有意义。

## 你可以怎么参与

最需要的参与方式是**造题**，门槛比你想的低：

**你只需要做两件事：想一个好玩的游戏创意 + 设计每一轮的需求和评分点。** 剩下的脏活（写每轮的标准答案、修格式、跑准入验证）都有 AI 代工和自动化工具兜底。

完整旅程五步，人和 AI 各干各的：

```
① 一条命令生成骨架  →  ② 【你】设计游戏 + 评分点  →  ③ 【AI】写标准答案 golden
→  ④ 【AI】准入链自动验证修复  →  ⑤ 【你】实跑审计 + 签字，发布
```

- ② 是创造力的部分：什么样的玩法、第几轮加什么改什么删什么、每个功能怎么自动判分——**评分点必须人写**，因为只有人能判断"这个检查测的是不是真玩法"（历史上 LLM 自动生成的评分点把 102 道旧题全搞废了，那是我们的坟场）。
- ③④ 是机械活：你造好题后对 AI 说一句"把这道题推到准入链全绿"，它会按仓库里的 skill（`.agents/skills/arena-task-admission/`）自动写完标准答案、修好格式、跑通所有验证门，写烂了门会打回来，安全。
- ⑤ 是质量闸门：真实模型实跑一遍，你审一遍判分记录有没有"冤判"（AI 做对了却被判错），签字发布。

**从这份文档开始读：`probe_longhorizon/TASK_ONBOARDING.md`（造题指南·人话版）。** 它假设你完全没接触过这个项目，看完你就知道每一步该干什么。喜欢网页版的话同样内容在 `docs/task-authoring-guide.html`。

## 先把系统跑起来看看

```bash
uv sync                                        # 装依赖（或 pip install -e .）
.venv/bin/playwright install chromium          # 装浏览器（自动判分要用）
uv run arena                                   # 起服务
```

打开 <http://localhost:8400>：

- **发起评估**：选一道题 + 选一个 AI 组合，看它被"用户"连续折腾几轮后拿多少分，过程有实时截图；
- **实验（longhorizon）**：看历史实验的逐轮详情——每一轮 AI 写的游戏都可以直接在浏览器里点开玩，直观感受它第 4 轮比第 1 轮退步了多少；
- **排行榜**：各"模型 + CLI"组合的对比；
- **判据评审**：看每道题的评分点长什么样。
- **构建题目**：由本仓库的 `authoring_module` 插件提供；Arena 会自动启动 sidecar，页面通过 iframe 接入。

跑真实评估需要对应 AI 的 CLI 已安装（qwen / opencode / qodercli / kimi / codex / dsh 等，定义在 `app/config.py::HARNESS_PRESETS`），judge 模型走 `ARENA_CLIPROXY_BASE_URL` 指定的 OpenAI 兼容代理（默认 `http://127.0.0.1:8317/v1`）。服务端口默认 8400，用 `ARENA_SERVER_PORT` 改。

造题器的 UI、CLI、Harness 注册表、数据库、Preview、ACP 和进程运行时都在 `authoring_module/` 内维护，可独立安装运行。根目录的 `runtime_module/` 仅供宿主内部复用，不是造题模块的依赖。默认 sidecar 为 `http://127.0.0.1:8500`，可用 `ARENA_AUTHORING_PLUGIN_URL` 指向外部实例；完整接口见 [`authoring_module/docs/integration.md`](authoring_module/docs/integration.md)。

只启动造题器时，Windows 可双击 `authoring_module/启动造题器.bat`；macOS/Linux 可运行
`sh ./authoring_module/启动造题器.sh`。造题数据库和 Sandbox 保存在造题模块目录内。

## 跑题器路径与产物格式（重要）

### 入口分流（先看这里）

#### 已弃用的根目录实现

`app/services/executor.py` 是根目录旧评估器的内部实现，已弃用，不是跑题启动入口。它仅为根目录 Web/API 和归档 runner 提供兼容代码；不要直接运行或把它当作正式 long-horizon 评测器。正式入口见下方的 `authoring_module/arena_authoring/cli.py`，后者才使用隔离的 Codex 执行环境。

#### 仅归档任务入口

`scripts/run_archive_tasks.py` 是归档型、单文件 `index.html` 任务 runner。它会把结果写成 `report.json`、`ws/index.html` 等运行目录，不会生成正式的 `arena-authoring-task-package` 任务包；不要用它跑需要长期保存多轮历史和标准任务包的题目。旧版 archive runner 的输出目录（如 `*-results-run`）不是正式任务包，其中已有结果不得与新批次混用。

### 正确入口

正式 long-horizon 跑题器入口是 `authoring_module/arena_authoring/cli.py`（等价的模块命令为 `arena-batch` / `python -m arena_authoring.cli`），推荐通过模块命令启动：

```bash
export PYTHONPATH=authoring_module
export ARENA_STRIP_ROUND_HISTORY=1
.venv/bin/python -m arena_authoring.cli import \
  "/absolute/path/to/game-collection" \
  --harness codex+gpt-5.6-sol \
  --concurrency 9
```

**纯跑题（默认）不经过"模型解析题目、构建评分点"环节**：每个 `cN_model_input.md` 原文直接作为该轮输入，导入毫秒级完成、不调用模型；产物任务包照常包含逐轮 checkpoints、logs、conversations 与 token-usage，仅 `rounds-and-scoring.json` 中评分点为空。需要评分点做自动判分的**造题/评测场景**才显式传 `--parser <模型适配器>`（例如 `--parser codex+gpt-5.6-sol`）走模型解析——max 档思考下该步骤可能超过 10 分钟且对超时敏感，不要在纯跑题时使用。

正式 Codex ACP preset 显式使用 `xhigh` 思考强度（`max` 的下一档，轮次耗时约减半）；不要依赖用户目录中的默认 reasoning 配置。

无人值守长跑可使用同一套正式入口的 `scripts/import_supervisor.sh`。它把进度保存到 `data/arena.db` 和 `sandbox/authoring-lanes/`，每个目标完成后自动导出正式任务包（见下）。

### 正式产物

使用 HardBench v5 对已有逐轮产物评分时，从评估方私有包执行 `./evaluate "/跑题产物"`。报告默认按题存入桌面数据集的 `正式提交/`，也可用 `--output-dir` 指定。预检、续跑及完整成绩判定见[从跑题产物开始评估](docs/hardbench-result-runbook.md)。

标准产物是 `arena-authoring-task-package` 任务包目录，而不是 `ws/index.html` 结果目录。任务包根目录应包含 `task.json`、`rounds-and-scoring.json`、`assets/manifest.json`、`package.json`、`manifest.json` 和 `builds/`；每个 build 下保存 `build.json`、逐轮 `checkpoints/cpN/game/`、`logs/`、`conversations/`、`reviews.json` 与 `token-usage.json`。批次目标终态（完成或失败）时会自动调用导出代码生成任务包，落盘在 `sandbox/authoring-task-packages/<package_id>/`。

正式 runner 在 macOS 浏览器验证中使用 `--password-store=basic` 和 `--use-mock-keychain`，不应反复弹出 Chromium Safe Storage 钥匙串密码提示。

## 运行归档多轮任务

只有 prompt、没有 `suite.json` 的外部归档任务统一通过 `scripts/run_archive_tasks.py` 运行。该 runner 面向以自包含 `index.html` 为逐轮交付物的归档题，支持根目录的 `cN_model_input.md`、`roundN_prompt.md` 以及 `prompts/CN.md`；需要保存多文件历史版本或正式任务包时，必须使用上面的 long-horizon runner。协议必须显式选择：`same` 表示每题共享一个原生 CLI 会话，`fresh` 表示仅依靠工作区文件延续、每次调用使用新会话。QoderCLI + Qwen3.8-Max 的标准 1M 条件使用专用 preset `qodercli+qwen3.8-max-1m`。

先执行不消耗模型额度的预检：

```bash
uv run python scripts/run_archive_tasks.py \
  --harness qodercli+qwen3.8-max-1m \
  --session-mode same \
  --gen-timeout 14400 \
  --task "/absolute/path/to/archive-task" \
  --out "/absolute/path/to/results/run-001" \
  --preflight-only
```

预检通过后，用同样参数开始正式运行。`--allow-unsafe-local-agent` 表示输入已经过信任审查，并明确授权 QoderCLI 在本机工作区绕过权限确认：

```bash
uv run python scripts/run_archive_tasks.py \
  --harness qodercli+qwen3.8-max-1m \
  --session-mode same \
  --gen-timeout 14400 \
  --max-concurrency 20 \
  --task "/absolute/path/to/archive-task" \
  --out "/absolute/path/to/results/run-001" \
  --allow-unsafe-local-agent
```

中断后必须使用相同任务列表、Harness、协议、预算参数和输出目录恢复：

```bash
uv run python scripts/run_archive_tasks.py \
  --harness qodercli+qwen3.8-max-1m \
  --session-mode same \
  --gen-timeout 14400 \
  --max-concurrency 20 \
  --task "/absolute/path/to/archive-task" \
  --out "/absolute/path/to/results/run-001" \
  --resume \
  --allow-unsafe-local-agent
```

这里 runner 的 `--resume` 表示恢复磁盘上的任务进度；QoderCLI 的跨进程会话恢复由 runner 内部使用 `-r <session-id>` 完成。根目录 `run.json` 固定整批任务和预算参数，每题 `report.json` 记录调用的 `start`/`resume` 动作、session UUID、模型与上下文参数、输入哈希、产物变化、smoke 结果及超时接受状态。同一 output root 同时只允许一个 runner；新 runner 会拒绝输入漂移或证据损坏的结果目录，不要复用旧实验的 output root。

新运行使用 report schema 3。运行中证据写入 `<task_out>/.archive-v3.inprogress`，只在任务 `complete`、`complete_with_failures` 或明确 chain-aborted 后生成 manifest 并原子重命名为 `<task_out>/archive-v3`。新交付包的主构建位于 `builds/001-<harness-model>/`，名称由所选 Harness ID 转为小写并将非字母数字字符替换为连字符，例如 `kimi+kimi-k3` → `001-kimi-kimi-k3`、`qodercli+qwen3.8-max-1m` → `001-qodercli-qwen3-8-max-1m`。已有 v3 报告沿用 `archive_v3.build` 中记录的目录，不重命名历史归档；恢复时原有代码/输入/预算指纹校验仍然生效。目录内容：`logs/round-NN/attempt-MM/` 保存每次调用的原始/提交/有效 prompt、脱敏 invocation、完整 stdout/stderr、native trace、usage、metrics 和 attempt 结果；`evidence/` 保存 smoke 与真实截图证据；`checkpoints/cpNN/game/` 保存每个 accepted round 的只读完整工作区；`sessions/` 保存终态原生会话和解析摘要。旧的 `report.json`、`artifacts/` 和 `ws/` 仍保留兼容。

schema 2 结果不能直接 `--resume`，需要用只读 backfill 在独立目录生成 v3 package。先运行 `uv run python scripts/backfill_archive_v3.py --task-output /absolute/path/to/task-output --output-root /absolute/path/to/backfilled --dry-run` 检查 session 与边界，再移除 `--dry-run` 生成，最后加 `--verify-only` 校验。批量迁移可重复传 `--task-output` 或使用 `--discover-root`；单题失败不会阻止其他题生成。历史 stdout/stderr 仅有旧 report 中的 tail，历史 checkpoint 或调试截图无法精确恢复时会明确标记 `partial` / `missing`，不会伪装为实时捕获。

正常完成且页面 smoke alive 的轮次允许推进；即使 `index.html` 未变化也会明确标记为 `no_op`，不会伪造变更。归档 runner 每次模型调用默认允许 4 小时；超时只有在本轮确实修改 `index.html`、页面 smoke alive 且原生会话可恢复时才接受，并标记为 `timeout_accepted`，旧页面仍能打开不能掩盖超时失败。普通失败在重试耗尽后记录为 failed，但继续发送后续轮 prompt，最终报告标记 `complete_with_failures`；认证、额度、二进制缺失、取消或 session/provenance 损坏等不可恢复错误才中止整条任务链。模型调用并发默认最多 20，浏览器检查默认最多 4；中断恢复有独立的有限预算，不会无限续跑。

attempt/timeout 的预算和恢复点是所有 Harness 共用的问题，但原生恢复机制取决于 CLI：显式 session-id 型、ACP 型和持久服务型不能混用同一套参数。本 runner 当前只为已经实测的 QoderCLI 开放 `same`，其他 Harness 使用 `fresh`，直到对应 adapter 有独立测试。

## 造题的常用命令

```bash
# 生成题目骨架（目录、suite.json 模板都给你准备好）
.venv/bin/python probe_longhorizon/new_suite.py --suite my_game_3d

# 你在 benchmarks/my_game_3d/suite.json 里设计轮次需求和评分点
# 然后把准入改造交给 AI（见上面"怎么参与"），或手动跑一键准入链：
.venv/bin/python probe_longhorizon/admit_chain.py --suite my_game_3d
# 依次过四道门：格式 lint → 标准答案回放 → 稳定性 → 变异门（故意改坏代码看评分点抓不抓得住）
# 全绿后等门 5 人审签字，就发布了
```

## 题库说明

`benchmarks/` 里每个目录是一道题，但分新老两代体系，**先看 `benchmarks/README.md`（题库注册表）再动手**：

- **change 协议新题**是现行标准，新题一律按这套造，准入链全绿才算合格；
- **legacy 旧题 102 道**已退役为种子库，评分点质量不达标，**别拿它们当模板**；
- 已 admitted 的题一律不要动。

## 其他

```bash
.venv/bin/python -m pytest tests/ -q    # 跑单测
```

| 想知道 | 看哪份 |
|---|---|
| Agent / 同学一键启动 HardBench-v5 评估 | `docs/EVAL_LAUNCHER_GUIDE.md`（入口脚本 `scripts/launch_eval_from_pack.py`） |
| 怎么造一道题（人话，含评分点设计偏好） | `probe_longhorizon/TASK_ONBOARDING.md` / `docs/task-authoring-guide.html` |
| AI 准入改造 runbook（三级授权、golden 硬规则） | `probe_longhorizon/AUTO_ADMIT_PROMPT.md` |
| 准入规则条文（R 规则） | `probe_longhorizon/TASK_STANDARD.md` |
| change 协议格式契约（C 规则） | `probe_longhorizon/CHANGE_PROTOCOL.md` |
| 评估方法论 | `docs/evaluation-method.html` |
| 题库注册表（每道题归属与状态） | `benchmarks/README.md` |
