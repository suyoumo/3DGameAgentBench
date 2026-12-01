# HardBench-v5 通用评估启动器使用说明（Agent / 同学操作手册）

本文档面向 **其他 AI Agent** 或 **评估执行者**。只要用户提供了：
1. **跑题目录（`--runs-dir`）**：模型生成的游戏产物目录（单题、多题或多模型混合目录均可）；
2. **题目评分包目录（`--pack-dir`）**：格式同 `HardBench-v5-严格54题-六组评估包-20261121`（多组总包、单个 `第X组_XX题` 分组包，或独立 `Txxx/Txxx.json` 目录均可）；
3. **要跑的题号（`--tasks`）**：例如 `T003,T009,T017` 或 `all`；

即可通过仓库内的统一启动脚本 **`scripts/launch_eval_from_pack.py`** 一键完成**题目匹配 → 冻结轨迹组装 → 末轮父评分点切片 → 独立隔离 Arena 拉起 → 断点续跑评估 → 生成汇总报表（`summary.json` / `summary.md`）**，无需手写任何 `/tmp` 临时脚本。

---

## 一、最小启动命令（直接复制使用）

### 1. 正式通道（默认 C0d3x `codex+gpt-6.1-terra@xhigh`）

```bash
cd /path/to/3DGameAgentBench

# 第一步（强烈推荐）：仅做发现、校验与切片准备，不调用 LLM，10 秒内验证输入是否对齐
.venv/bin/python scripts/launch_eval_from_pack.py \
  --runs-dir "/path/to/跑题产物目录" \
  --pack-dir "/path/to/HardBench-v5-严格54题-六组评估包-20261121" \
  --tasks "T003,T009,T017" \
  --output-dir "/path/to/eval_output_dir" \
  --preset codex \
  --prepare-only

# 第二步：正式启动评估（自动拉起隔离 Arena 端口与数据库、支持 Ctrl-C 后原命令断点续跑）
.venv/bin/python scripts/launch_eval_from_pack.py \
  --runs-dir "/path/to/跑题产物目录" \
  --pack-dir "/path/to/HardBench-v5-严格54题-六组评估包-20261121" \
  --tasks "T003,T009,T017" \
  --output-dir "/path/to/eval_output_dir" \
  --preset codex \
  --workers 2 \
  --probe-codex
```

> **重要**：`--output-dir` 必须位于 `--runs-dir` 和 `--pack-dir` **之外**。中断后用**完全相同的 `--output-dir` 和 `--preset`** 重新运行即可自动断点续跑，已完成的父评分点不会重复扣费。

---

### 2. 外部 API 通道（MiniMax / StepFun / Kimi / GLM）

密钥一律通过环境变量 `JUDGE_API_KEY` 或 `--env-file` 传入，**严禁将密钥写入命令历史、配置文件或提交到仓库**。

```bash
# 示例 A：使用 MiniMax-M3.1-Flash（Anthropic 协议）
JUDGE_API_KEY="<your-minimax-key>" \
.venv/bin/python scripts/launch_eval_from_pack.py \
  --runs-dir "/path/to/跑题产物目录" \
  --pack-dir "/path/to/HardBench-v5-严格54题-六组评估包-20261121" \
  --tasks "T003,T009,T017" \
  --output-dir "/path/to/eval_out_minimax" \
  --preset minimax \
  --workers 2

# 示例 B：使用 --env-file（文件内写 JUDGE_API_KEY=...）
.venv/bin/python scripts/launch_eval_from_pack.py \
  --runs-dir "/path/to/跑题产物目录" \
  --pack-dir "/path/to/HardBench-v5-严格54题-六组评估包-20261121" \
  --tasks "T003,T009" \
  --output-dir "/path/to/eval_out_kimi" \
  --preset kimi \
  --env-file "/path/to/judge.env" \
  --workers 2
```

#### 内置 `--preset` 对照表

| `--preset` | 实际 Judge Harness | 协议 | 默认 Base URL | 默认思考档位 |
|---|---|---|---|---|
| `codex`（默认） | `codex+gpt-6.1-terra@xhigh` | Codex CLI | 本机 `~/.codex/config.toml` 或 `ARENA_C0D3X_BASE_URL` | `xhigh` |
| `minimax` | `deepseek-api+MiniMax-M3.1-Flash` | `anthropic` | `https://api.minimax.cn/anthropic` | `high` |
| `stepfun` | `deepseek-api+step-5-preview` | `openai` | `https://api.stepfun.com/step_plan/v1` | `high` |
| `kimi` | `deepseek-api+k3.1-pro-highspeed` | `openai` | `https://api.kimi.com/coding/v1` | `xhigh` |
| `kimi-fast` | `deepseek-api+kimi-for-coding` | `openai` | `https://api.kimi.com/coding/v1` | `high` |
| `glm` | `deepseek-api+glm-5.4` | `anthropic` | `https://open.bigmodel.cn/api/anthropic` | `high` |
| `glm-flash` | `deepseek-api+GLM-5.3-Flash` | `anthropic` | `https://open.bigmodel.cn/api/anthropic` | `high` |

如需覆写模型或思考强度，可配合 `--harness` 与环境变量 `JUDGE_REASONING_EFFORT`、`JUDGE_BASE_URL`、`JUDGE_API_PROTOCOL`。

---

## 二、支持的目录结构与参数说明

### 1. `--pack-dir` 支持的评分包格式
自动识别以下三种目录结构：
- **六组总包根目录**（如 `HardBench-v5-严格54题-六组评估包-20261121/`）：自动扫描下级 `*/package.json`（如 `第1组_10题` ~ `第6组_4题`）并索引全部题目与 `blind-projections.json`。
- **单组评估包目录**（如 `第1组_10题/`）：直接读取本目录 `package.json`。
- **散装题目目录**：包含 `Txxx/Txxx.json`（schema 为 `rubric-decomposition/v1`）与 `题目源文件/`。

### 2. `--runs-dir` 支持的跑题产物格式
递归扫描以下合法产物目录并自动识别题号（从 `run.json` / `build.json` / `task.json` / 目录名中的 `Txxx` 或题名别名提取）：
- 正式 `arena-authoring-task-package` 导出目录（含 `manifest.json` + `builds/<build>/`）；
- `run.json` + `checkpoints/cp1..cpN/game/index.html`；
- `build.json` + `task.json` + `checkpoints/cp1..cpN/`；
- 纯快照目录：`checkpoints/cp1..cpN`、`rounds/round-1..N` 或 `每轮快照/round-1..N`。

> 注意：必须保留完整 `1..N` 轮快照（与该题 `Txxx.json` 轮数一致），脚本会自动将前序轮次作为冻结题面历史、仅对**最后一轮**拆分成每个公开 + 隐藏父评分点独立切片评估。

### 3. 常用过滤与运维参数

| 参数 | 作用 |
|---|---|
| `--tasks T003,T009` / `--task-file list.txt` | 指定要跑的题号（支持逗号/空格分隔，或传 `all`） |
| `--models opus5.5,gpt6astra` | 当 `--runs-dir` 下有多个模型产物时，按子串过滤要评的模型 |
| `--only-parents C9#1,H01` | 仅跑指定父评分点（适合快速抽检或定向重跑） |
| `--workers N` | 并发父评分点数量（推荐 `2`–`3`；遇限流降为 `1`–`2`） |
| `--prepare-only` | 仅完成发现、校验、切片与 `launch_plan.json` 生成，不启服务不调模型 |
| `--api http://127.0.0.1:8490` | 复用已有 Arena 服务，不新启服务 |
| `--port 8490` | 隔离 Arena 首选端口（被占用时自动递增找空闲端口） |
| `--no-video` | 关闭录像（**默认开启录像**，正式评估请勿关闭） |

---

## 三、输出产物与结果判读（给其他 Agent 的验收标准）

运行完成后，`--output-dir` 下包含：
- `launch_plan.json`：本次匹配到的 `(task_id, model_label, submission_dir, shard_count)` 清单。
- `shard_list.txt`：所有末轮父评分点切片路径列表。
- `specs/<TASK>/<MODEL>/parent_shards/parent_shard_<ID>/report_<tag>/*.json`：每个父评分点的完整评测报告与原子级判词。
- `arena_runtime/`：本次隔离运行的 SQLite 数据库、沙箱证据与 `arena.log`。
- **`summary.json`** 与 **`summary.md`**：按题目 × 模型聚合的最终总表（Completed / Unmeasurable / Pending / PASS / FAIL / UNKNOWN / BLOCKED_ADAPTER）。

### Agent 执行检查清单
1. **先跑 `--prepare-only`**：检查输出的 `launch_plan.json`，确认 `submissions_matched` 包含用户要求的全部题目且 `shard_count > 0`。
2. **检查环境变量/连通性**：Codex 通道加 `--probe-codex`；外部 API 确认已设置 `JUDGE_API_KEY`。
3. **跑完后核对 `summary.json`**：
   - 若 `pending > 0`（例如遇到中途 quota 耗尽早停），换 key 或额度恢复后**用相同 `--output-dir` 重新运行**即可无缝续跑；
   - `unmeasurable` 或 `UNKNOWN` **绝不可当成 0 分**，须查看对应父评分点 `report_<tag>/*.json` 中的 `unmeasurable_reason` / `unknown_reason`。
4. **绝不触碰运行中的代码目录**：如需升级代码，请重启隔离 Arena，切勿在评估运行中修改 `app/` 文件导致指纹漂移。
