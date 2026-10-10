# 拆分评分点实机评测：跑结果教程

> 适用协议：`rubric_cp_v1`（按每轮原始评分表评测已有游戏）。
> 代码位置：**main 分支（`a593d89` 及之后）**。注意：部分工作分支（如 `eval/sota-difficulty-review`）**不包含**这条管线，开跑前先 `git checkout main && git pull`。
> 配套文档：网页单 CP 图解操作见同目录 `rubric-decomposition-guide-zh.pdf`；批量协议细节见 `docs/rubric-cp-evaluation.md`；生成拆分规格见同目录 `rubric-decomposition-runbook-zh.md`。

## 0. 这套流程跑的是什么

对一份**已经生成好的游戏轨迹**（多个 CP 的游戏产物 + 每轮原始 prompt + 评分表）：

```
冻结拆分规格 → 场景绑定(把原子项绑到游戏源码) → 独立审查 → 浏览器真实执行(按键/截图/采样)
→ 逐原子判定 PASS/FAIL/UNKNOWN(附证据) → case→原子→父评分点聚合 → CP 分数 + 覆盖率 → 轨迹分
```

- 每个父评分点：有 FAIL 即 FAIL；否则有 UNKNOWN 即 UNKNOWN；全部 PASS 才 PASS。
- **UNKNOWN 不进已判定分母**：分数 100% + 覆盖率 14.3% 只说明"已判定的部分全过"，不代表整轮通过。看结果必须同时看分数和覆盖率。
- 题目总分 = 所有 CP 分数的等权平均；任一 CP 无分（全 UNKNOWN / 失败 / 缺失）则总分为空。
- 模型/执行器故障属于评测异常，**不产生游戏 FAIL**；重评失败会保留此前有效结果。

## 1. 前置条件（缺一项都起不来）

| 依赖 | 说明 |
|---|---|
| 代码分支 | `main`（含 `app/services/rubric_decomposition/`、`atomic_scene.py`、`scripts/prepare_rubric_cp_inputs.py` 等） |
| Python 依赖 | `uv sync`（或 `pip install -e .`） |
| 浏览器 | `uv run playwright install chromium`（实机执行/截图用） |
| codex CLI | 场景构建、审查、判定、拆分全部走 `codex+gpt-6-astra`，需本机 codex 已安装并登录 |
| 游戏数据 | 游戏产物目录（含各 CP 的 `index.html` 入口）+ 每轮原始 prompt + 原评分表 |
| 磁盘 | 浏览器执行会产出截图/录像，单 CP 可能到几百 MB 量级 |

服务端口默认 8400（`ARENA_SERVER_PORT` 可改）。判分模型默认走 `ARENA_CLIPROXY_BASE_URL` 指定的 OpenAI 兼容代理（默认 `http://127.0.0.1:8317/v1`，key 用 `ARENA_CLIPROXY_API_KEY`）；拆分评分点模式由 codex CLI 直连，不依赖该代理。

## 2. 启动 Arena 服务

```bash
# macOS / Linux
export ARENA_DATA_DIR=/absolute/path/to/arena-data     # 建议固定绝对路径
uv run arena                                           # 默认 http://127.0.0.1:8400

# Windows PowerShell
$env:ARENA_DATA_DIR="C:\arena-data"
uv run arena
```

要点：

- **CLI 和服务必须用同一个 `ARENA_DATA_DIR`**，否则断点报告对不上。
- 服务启动时会**自动补建新增的数据库字段**（如 `rubric_specification_json`）。如果服务是用旧代码起的，重启到新代码。
- 跑批前 runner 会探测服务 OpenAPI 是否支持冻结规格，不支持会直接报"评测服务尚不支持冻结评分规格"——这就是在提醒你重启服务。

## 3. 准备清单（manifest）

### 3.1 三条现成游戏轨迹（地下挽歌 / 未来感枪战 / 猫咖）

`scripts/prepare_rubric_cp_inputs.py` 会从原始任务目录提取每轮 prompt 和原评分表（只读、不调模型；**输出目录必须不存在**）：

```bash
uv run python -X utf8 scripts/prepare_rubric_cp_inputs.py \
  --tasks-root /path/to/3dgamebench_tasks \
  --output data/rubric-cp-inputs/my-run
```

`--tasks-root` 下需要有以下结构（脚本内置三游戏的路由规则）：

```
<Built_Games>/3drpg_地下挽歌（难度要求不达标）/…、3D未来感枪战Game/…、cat_cafe_manager_3d（难度要求不达标）/…
<Task Prompts>/817_1_3drpg_地下挽歌/round{cp}_prompt.md 等
```

产物：`my-run/{dirge,gun,cafe}.json` 三份清单（7/6/7 个 CP，共 20 CP、128 条父评分点）+ `summary.json`。

### 3.2 其他题目（含 Golden20 的 20 题）

`prepare_rubric_cp_inputs.py` 目前**只硬编码了上面三游戏**。跑其他题目需要手工或新写清单，格式：

```json
{
  "scoring_protocol": "rubric_cp_v1",
  "title": "游戏名称 / 模型轨迹",
  "root": "/absolute/path/to/game-root",
  "checkpoint_concurrency": 2,
  "rounds": [
    {
      "checkpoint": 1,
      "entry": "cp1/index.html",
      "prompt_file": "/absolute/path/round1_prompt.md",
      "criteria": [{"id": "cp1.r1", "description": "评分点：…\n判定标准：…", "weight": 1}]
    }
  ]
}
```

- `checkpoint` 必须从 1 连续编号；`criteria` 每项需非空 `id`/`description`，权重缺省 1、必须为正有限数。
- `criteria_file` 可替代内联 criteria；`rubric_specification_file` 可挂**已冻结**的拆分规格（见 runbook 文档），跨模型对比必须复用同一份。
- 注意：**Golden20 taxonomy 已发布产物（`results/golden20-taxonomy-2026-10-09/accepted_rubrics.json`）不能直接当 `rubric_specification_file` 用**——它只含 `detailed_rubrics`，缺冻结校验必需的 `input`/`semantic_review`/prompt 哈希字段，详见 runbook 第 5 节。

## 4. 离线预检（不调模型，先跑这个）

```bash
uv run python -X utf8 scripts/run_folder_trajectory.py \
  data/rubric-cp-inputs/my-run/dirge.json --preflight-only
```

会打印每轮评分点数、源文件数、录像开关、并发数，并校验入口文件存在、源码指纹可计算。有报错先修清单，不要带病进入正式执行。

## 5. 正式执行

```bash
uv run python -X utf8 scripts/run_folder_trajectory.py \
  data/rubric-cp-inputs/my-run/dirge.json \
  --id dirge-astra-cp-v1 \
  --api http://127.0.0.1:8400
```

- `--id` 是报告 ID（字母数字加 `-_`），**一个游戏一个 ID**；枪战、猫咖用各自清单和不同 ID。
- `--api` 必须与服务端口一致（runner 默认是 `http://127.0.0.1:8404`，和服务默认 8400 不同，**务必显式传**）。
- 每个 CP：先拆分+独立复核（codex+gpt-6-astra medium），通过后才生成场景、执行、判分。拆分或审查失败任务即停，可看任务错误信息；**不会自动降级成普通评分**。
- `checkpoint_concurrency` 1–4（默认 2），内存紧张设 1。单任务轮询超时默认 6 小时（清单里 `task_timeout` 可调）。

### 中断续跑

```bash
# 同一清单、同一 --id、同一服务地址，加 --resume
... --id dirge-astra-cp-v1 --api http://127.0.0.1:8400 --resume
```

恢复规则（防止口径漂移，都是故意严格）：

- 已保存的拆分不重做；已创建的任务不重新 POST；已有终态的任务只刷新结果。
- 输入、游戏源码或计分代码变化时**拒绝恢复**。游戏源文件变化会使整份报告作废（不给完整题目总分）。
- 提交状态不确定（如轮询超时）时，报告里保留 task ID，`--resume` 会复用核对。
- 评测代码确有变更且尚无已发布结果时，可加 `--accept-evaluation-code-change` 审计后继续；已发布结果后一律不允许。

## 6. 结果在哪、怎么读

- **批量报告**：`$ARENA_DATA_DIR/trajectories/{report-id}.json`。关键字段：每轮 `score`（已判定项得分率）、`coverage`（项目覆盖率）、`weighted_coverage`（权重覆盖率）、`counts.passed/failed/unknown/evaluated/total`、逐父评分点 `rubrics[].status`；顶层 `trajectory`（全部 CP 有分才有）、`final`（末 CP 分）、`complete`/`finished`、`missing_checkpoints`。
- **网页看证据**：任务结果页展开原评分点的 PASS / FAIL / UNKNOWN，可看原子项、测试 case、截图与录像（`查看证据 / 录像`）。从 `Tasks` 列表可找回任务。
- 判定口径：UNKNOWN = 暂时无法判定（证据不可得、原文歧义、未解析片段等），**不算通过也不算失败**；只有 FAIL 是明确的"要求未通过"。
- 覆盖率异常低时先查：未解析片段（拆分阶段遗留）、证据模态不可得（如要求看整段视频但 judge 只收截图）、执行器长暂停导致的取证无效。

## 7. 网页单 CP 快速路径（对应 PDF 手册）

改一两轮、或先体验流程时用网页（详见同目录 PDF，共 4 页）：

1. `New Eval → 评测已有游戏`：填游戏根目录 → 扫描 → 勾选当前 CP 入口。
2. 评分标准粘贴该 CP 原评分表（每行一条或 criteria JSON；**不要带历史人工得分**）。
3. 勾选 **拆分评分点后评测**，粘贴该 CP 原始 prompt，填 CP 编号。此模式固定 GPT-6 Astra medium，不用选进度控制模型。
4. 点 **仅评测所选产物**，等结果，看 PASS/FAIL/UNKNOWN + 证据。
5. 换下一个 CP 时换入口、prompt、评分表、编号，重复。**不同 CP 分开提交。**

取消勾选即回到原有目录评测流程，互不影响。

## 8. 开跑前 checklist（重要）

1. ☐ 在 `main` 分支（或含本管线的分支），服务已用新代码启动。
2. ☐ codex CLI 已登录且 `gpt-6-astra` 可用；chromium 已安装。
3. ☐ 游戏产物 + 每轮 prompt + 原评分表在本机就位，清单预检通过。
4. ☐ 决定拆分规格来源：**管线现拆**（默认，跨模型对比时把首轮生成的规格固定成 `rubric_specification_file` 复用）还是**挂已有冻结规格**（必须是完整 artifact，见 runbook）。
5. ☐ 先用 1 个 CP（网页）或 1 道题（CLI `--preflight-only` + 正式跑）**冒烟**，确认判分、证据、覆盖率符合预期，再放大批量。批量正式执行截至目前只做过准备与预检，尚未大规模跑过。
6. ☐ 约定报告 ID 命名与 `ARENA_DATA_DIR`，避免续跑时对不上。

## 9. 常见错误速查

| 现象 | 处理 |
|---|---|
| "评测服务尚不支持冻结评分规格" | 服务是旧代码，切 main 重启 |
| "Report exists; use --resume or a new ID" | 同 ID 已有报告，加 `--resume` 或换新 ID |
| Resume fingerprint mismatch | 清单/游戏源码/计分代码变了；恢复原输入，或确认无已发布结果后用 `--accept-evaluation-code-change` |
| "Game sources changed during evaluation" | 游戏文件被动过，报告作废；还原源码或换新 ID 重跑 |
| 任务停在"评测中"很久 | 正常（浏览器执行 + 多阶段模型调用）；默认 6h 轮询超时后可 `--resume` |
| 分数 100% 但覆盖率很低 | 符合协议语义：只统计已判定项；先解决 UNKNOWN 来源再下结论 |
