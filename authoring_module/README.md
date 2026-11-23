# Arena Authoring

这是从 3DGameAgentBench 拆出的独立长程 Three.js 造题器，包含：

- 5–12 轮任务草稿和版本历史；当前只需填写每轮需求，无需评分点；
- LLM 智能导入与任务包导入/导出；
- Harness 探测、Build、Checkpoint、重试/续跑/重建；
- 浏览器 Checkpoint 试玩；
- 单题及批量 CLI。

ACP、命令解析和进程树管理都包含在本目录内；单独复制或发布 `authoring_module/`
即可安装运行，不依赖 3DGameAgentBench 宿主源码。

## 独立启动

Windows 可双击 `启动造题器.bat`；macOS/Linux 可在终端运行：

```bash
sh ./启动造题器.sh
```

两个脚本都会在本目录按 `uv.lock` 准备依赖并启动造题器。也可以手动运行：

```powershell
cd authoring_module
uv sync --frozen --no-dev
uv run --frozen --no-dev playwright install chromium
uv run --frozen --no-dev arena-authoring
```

启动脚本会自动准备 Chromium。每轮成功生成后，造题器会在发布 checkpoint 前
真实启动页面，并拒绝启动异常、本地资源加载失败和运行时外部网络请求。

默认控制页面为 `http://127.0.0.1:8400/`，Checkpoint Preview 为
`http://127.0.0.1:8401/health`。

也可以直接用模块入口启动：

```powershell
uv run python -m arena_authoring.main
```

## 网页跑题教程

本节根据[造题器使用教程](https://hcnxqqmz1mv2.feishu.cn/wiki/BjqUwWEwfinZHdk23TEcizKKnWb)整理，并按当前版本更新。
**现在只需要每轮 Prompt，不需要填写评分点，也不需要先做人工复核才能构建。**
以下截图于 2026-09-10 从当前版本的本地造题器实际截取，展示无评分点的草稿编辑、GPT-6 Astra 配置和已完成的《地下挽歌》构建记录。

### 1. 新建或打开任务草稿

启动造题器并打开 `http://127.0.0.1:8400/`，在任务草稿列表点击「新建任务草稿」，或打开已有草稿。
已有任务包也可使用「导入任务包 ZIP」或「导入文件夹」。

![任务草稿列表](docs/images/tutorial/01-draft-list.jpg)

### 2. 填写每轮需求

填写任务名称，准备 **5–12 个连续轮次**。每轮选择 `build`（构建）、`add`（新增）、`modify`（修改）或 `remove`（移除），在「本轮用户需求」中写明这一步要完成的内容。第一轮建立游戏基础，后续轮次在同一游戏上继续迭代。

只描述当前轮次的需求，不提前泄露后续任务。可通过轮次操作插入、复制、移动或删除轮次。
草稿检查只需确认轮数、轮次类型和每轮需求完整。

![轮次类型和本轮用户需求，无评分点编辑区域](docs/images/tutorial/02-round-prompt.jpg)

### 3. 或者使用 LLM 智能导入设计案

如果已有完整的多轮设计稿，点击「LLM 智能导入设计案」，选择可用的解析 Harness，粘贴设计稿，再点击「解析并替换当前草稿」。设计稿用 `Round 1`、`Round 2` 等标题划分各轮即可，无需附带评分点。

解析完成后逐轮检查需求、顺序和轮次类型，再保存草稿。解析会替换当前未保存的草稿内容，不会自动开始构建。

![粘贴多轮设计稿，使用 Codex + GPT-6-Astra 解析](docs/images/tutorial/03-smart-import.jpg)

### 4. 保存并配置 Harness

修正「草稿检查」中阻止构建的问题，点击「保存草稿」，然后进入构建页面。在「Harness / Model」中选择配置并添加；如果不可用，按页面提示完成安装、登录，再刷新 Harness 状态。

Codex 已统一为 `codex+<model>`，例如 **`codex+gpt-6-astra`**。不需要再分别选择 Codex 和 Codex ACP。
可以选择 1–10 个 Harness；「运行至轮次」留空表示跑完全部轮次，填写数字则只运行到指定轮次。

![保存草稿并进入构建](docs/images/tutorial/04-enter-build.jpg)

![选择 Codex / GPT-6-Astra 并按提示检测配置](docs/images/tutorial/05-select-harness.jpg)

### 5. 构建并查看运行记录

可逐轮运行，也可点击「批量构建」让所选 Harness 按顺序执行各轮。不同 Harness 拥有各自独立的构建记录。
展开对应的 Harness Build，在 **Build conversation** 中查看每轮输入、Agent 回复、工具调用及原始日志；「尝试记录」可以回看不同轮次和重试记录。

![真实构建记录与 Build conversation](docs/images/tutorial/06-build-conversation.jpg)

### 6. 试玩 Checkpoint，继续或重建

成功构建后，在 Checkpoint 列表点击「加载 cpN 预览」或「在新标签页打开 cpN」试玩对应轮次。
逐轮运行时，确认效果后运行下一轮；需要重新生成时使用当前轮次的重建入口。失败时先查看对应尝试的错误日志，再重试或恢复运行。

![每轮 Checkpoint、继续构建与试玩入口](docs/images/tutorial/07-checkpoints.jpg)

下图为第 7 轮 Checkpoint 的实际游戏预览。试玩时按游戏页面的操作提示控制角色；切换 Checkpoint 可以对照不同轮次的结果。

![地下挽歌第 7 轮的实际游戏预览](docs/images/tutorial/08-game-preview.jpg)

Checkpoint 是同一工作区逐轮迭代后的快照，入口为根目录的 `index.html`。点击「基于 cpN 构建第 N+1 轮」可从对应快照继续；达到计划轮数且最后一个 Checkpoint 已发布后，本次跑题完成。截图中的历史导入 Prompt 可能包含 `rounds/cpN` 路径，新设计稿请按下文「多轮产物契约」编写。

## CLI 跑题教程

本节根据[CLI 跑题教程](https://hcnxqqmz1mv2.feishu.cn/wiki/TCpmwdDigi9gnPkxQVecQFKynSe)更新。以下命令均在 `authoring_module` 目录执行，使用独立模块的 `arena-authoring-batch` 入口。CLI 无需先启动网页服务，但需要先完成上面的依赖安装和 Harness 登录。

### 准备游戏目录

根目录下每个一级子文件夹对应一个游戏，每个游戏放置 5–12 个从 1 开始、编号连续的 Prompt 文件。文件只写本轮需求，不需要评分点。例如：

```text
游戏题目/
  cat_cafe_manager_3d/
    round1_prompt.md
    round2_prompt.md
    round3_prompt.md
    round4_prompt.md
    round5_prompt.md
  another_game/
    round1_prompt.md
    ...
    round7_prompt.md
```

### 检查 Harness 和输入

```powershell
uv run arena-authoring-batch adapters --refresh
uv run arena-authoring-batch scan "C:\游戏题目"
```

使用探测结果中标记为 `eligible` 的完整 Harness ID。Codex 示例为 `codex+gpt-6-astra`，Gemini 示例为 `geminicli+default`；其他 Harness 和动态模型以本机探测结果为准。

### 单个游戏跑题

```powershell
uv run arena-authoring-batch import "C:\游戏题目" --harness codex+gpt-6-astra --game "cat_cafe_manager_3d"
```

### 批量跑题

```powershell
uv run arena-authoring-batch import "C:\游戏题目" --harness codex+gpt-6-astra geminicli+default --concurrency 3
```

需要单独指定解析 Harness 或先只跑前几轮时：

```powershell
uv run arena-authoring-batch import "C:\游戏题目" --harness codex+gpt-6-astra --parser geminicli+default --through-round 3
```

| 参数 | 用法 |
| --- | --- |
| `ROOT_PATH` | 必填，包含各游戏子文件夹的根目录；路径含空格时加引号。 |
| `--harness ADAPTER [ADAPTER ...]` | 必填，1–10 个不重复的目标 Harness ID。 |
| `--parser ADAPTER` | 解析 Prompt 的 Harness，默认使用第一个目标 Harness。 |
| `--game GAME_FOLDER` | 只跑指定游戏文件夹；可重复传入，最多 200 个；省略则跑全部。 |
| `--concurrency N` | 同时运行的 Harness 任务数，正整数；当前默认 **8**。 |
| `--through-round N` | 每个游戏只跑到第 N 轮；不能超过任一所选游戏的轮数；省略则跑完。 |
| `-h` / `--help` | 查看命令帮助。 |

#### 倒序排队（`ARENA_GAME_ORDER`）

默认按目录名升序排队（`T001`、`T003` … `U046`）。大批次跑不完时，升序会让每次
重新导入都先重排 `T001`，尾部题目一直排不上。设置环境变量可反转排队顺序，把
剩余预算用在尾部：

```bash
ARENA_GAME_ORDER=reverse uv run arena-authoring-batch import "<数据集>" \
  --harness mimo+mimo-v2.6-pro --concurrency 10
```

| 值 | 排队顺序 |
| --- | --- |
| `asc`（默认，未设置或无法识别的值） | `T001` → `U046` |
| `desc` / `reverse` | `U046` → `T001` |

**只影响排队顺序**，不影响选中哪些游戏、也不改变单题的扫描结果与产物格式。
无法识别的值静默回退到升序。`--game` 与本变量同时使用时，以 `--game` 选中的
集合为准，顺序仍由本变量决定。

### 查看状态和停止任务

启动时会输出 Batch ID，将下面的 `BATCH_ID` 替换为该值：

```powershell
uv run arena-authoring-batch status BATCH_ID
uv run arena-authoring-batch status BATCH_ID --json
uv run arena-authoring-batch cancel BATCH_ID
```

`completed` 表示全部完成；`partial` 或 `failed` 时查看具体游戏 / Harness 的错误信息。
再次导入时会补齐缺失的 Harness 轮次。`draft_parse` 阶段失败表示设计稿尚未解析成功，不是游戏代码的构建失败，应先检查解析 Harness 的可用性和错误日志。

## 运行数据与 Token 统计

```powershell
uv run arena-authoring-batch adapters --refresh
uv run arena-authoring-batch import ROOT_PATH --harness HARNESS_ID
```

所有运行数据默认保存在当前目录的 `data/` 与 `sandbox/`。可继续使用原有
`ARENA_*` 环境变量配置端口、路径、Harness 和执行限制。

每次造题执行结束（包括失败、取消）后，会在该 Lane 的 `logs/` 目录、
`attempt-<id>.jsonl` 旁自动写入 `attempt-<id>.usage.json`。
文件包含执行/轮次/模型信息、`records` 明细和 `totals` 输入、输出、总 token 数，
以及后端提供的缓存和推理 token 数。统计来自 ACP prompt response 或 CLI usage；
CLI 最终汇总替代中间消息计数，重试调用的消耗累计。未返回统计时为
`status: "unavailable"`，未知字段为 `null`，不按零消耗处理。
缓存和推理字段是明细，不再次加到总数；上下文窗口占用不作为消耗统计。

ACP 日志对同一次工具调用的连续进度快照保存可逆增量，保留工具结束、错误和会话事件。
读取完整事件流时，将日志文本传给 `arena_authoring.services.attempt_logs.iter_log_lines`。
任务包 v2 的 `conversations/*.json` 通过 `history.log_path` 引用同一 build 下的事件流，
避免把完整事件复制两次。新版仍可导入包含内嵌对话的 v1 任务包。

GPT-6 的 Harness ID 为 `codex+gpt-6-astra`，使用模型 `gpt-6-astra`。
造题器统一显示 Codex，内部使用 ACP；旧 `codex-acp+…` ID 继续兼容。

## 产物目录契约

用 `arena-authoring-batch import` 跑题，产物目录**由跑题器自动生成，不需要手工整理**。
每个「题目 × Harness × 批次」三元组对应一个目录：

```
OUTPUT_DATA/<题目>/<harness-id>/<batch-id>/
├── run.json                              # 运行元信息：状态、错误码、轮次、耗时、模型与配置
├── token-usage.json                      # 整题 token 汇总
├── checkpoints/
│   ├── cp1/game/                         # 第 1 轮结束时冻结的完整工作区
│   └── cp2/game/                         # 第 N 轮同上，不可变
├── logs/
│   ├── round-01-attempt-01-<uuid>.jsonl  # 该轮完整对话、工具调用与 trace
│   └── attempt-<uuid>.usage.json         # 该轮 token 明细
└── final/game/                           # 最终工作区（含交付的 index.html）
```

`run.json` 记录每题的完整可追溯信息：

```json
{
  "schema_version": 1,
  "game_name": "U003",
  "adapter_id": "deepseek-harness+model-947f03b3c9d15a63",
  "status": "failed",
  "error_code": "process_failed",
  "completed_rounds": [],
  "total_rounds": 6,
  "elapsed_seconds": 1832.44,
  "elapsed_by_round": { "1": 1832.44 },
  "harness_run": {
    "execution_mode": "dsh_session",
    "binary": "dsh",
    "binary_version": "0.1.7-rc.2",
    "provider": "deepseek-official",
    "model": "deepseek-v4-flash",
    "dsh_preset": "minimal",
    "acp_thought_level": null
  },
  "token_usage": { "status": "reported", "totals": { "input_tokens": 1574 } }
}
```

- `harness_run` 说明**这次到底跑的是什么**：执行模式、CLI 二进制与版本、模型
  provider 与 id、preset 变体（如 dsh 的 `minimal` / `standard`）、ACP 思考档位。
  它取自 lane 快照与 harness 自身的生效配置，不是人工填写的。
- `elapsed_seconds` 是整题墙钟耗时，`elapsed_by_round` 按轮次拆分。
- `token_usage.status`：`reported` 表示后端返回了真实用量；`estimated` 表示后端未
  返回、由本地按文本估算；`unavailable` 表示无法统计。三者不可混为一谈。

**导出时机**：`run.json` / `token-usage.json` / `checkpoints` / `final` 在**整个批次结束
时**统一写入（`cli.py` 在 `import` 返回前调用 `materialize_batch_results`），不是每轮
实时落盘。中途拷贝 `OUTPUT_DATA` 会拿到不完整目录。中途的实时产物在
`sandbox/authoring-lanes/<lane-set>/lane-N/workspace/index.html`。

以下情况会产生「看起来不像这个格式」的目录，请对照排查：

- 没有用 `arena-authoring-batch import`，而是在 Web UI 里单题执行或直接调 CLI；
- 批次尚未结束就拷走了 `OUTPUT_DATA`；
- 只拷了 `workspace/index.html`，没拷 `OUTPUT_DATA/`（前者是工作区，不是交付目录）；
- 把不同批次/不同 Harness 的目录混在一起比较（`batch-id` 段不同即为不同批次）。

## 多轮产物契约

同一条 Lane 的所有轮次持续修改工作区根目录的同一份 `index.html` 及其配套资源。
支持原生会话的 Harness 在各轮之间复用同一会话；每轮成功后，Arena 将当前完整工作区
冻结为不可变 Checkpoint。`rounds/cpN/` 不是模型交付目录，另建逐轮页面或未修改现有
产品都不会被接受为成功轮次。

正常续轮始终沿用当前会话。重建历史轮次时，Arena 先把共享工作区恢复到所选前序
Checkpoint，再创建新的会话分支，只向它重放该 Checkpoint 之前的有效对话，避免被
已废弃的后续轮次污染。进程失败会恢复前序 Checkpoint，并在重试时采用同样的新分支；
超时或服务重启造成的中断则保留现场和会话，以便续传未完成的同一轮。

## 嵌入宿主

安装后通过 `arena.plugins` entry point 发现插件。推荐由宿主启动独立 sidecar 进程，
再用 iframe 打开其 Web UI；不要把造题器的 Router、SQLAlchemy Model 或 lifespan
复制/挂载进宿主。稳定接口为：

- `GET /api/plugin/v1/manifest`
- `GET /api/plugin/v1/health`
- `GET /api/plugin/v1/handoffs/{draft_id}/{lane_set_id}/{version_id}`

前端在用户选择“交给评测模块”时发送 `arena-authoring:handoff`，父窗口按精确 origin
接收；宿主通过 handoff API 复验不可变版本和指纹，再保存规范化评测契约。

完整的 iframe、事件字段和 ASGI 生命周期边界见 [docs/integration.md](docs/integration.md)。

## Gemini 3.8 Flash 配置

要求 Gemini CLI 0.56.0，并在 ~/.gemini/settings.json 中配置：

{
  "experimental": {
    "dynamicModelConfiguration": true
  },
  "modelConfigs": {
    "customAliases": {
      "gemini-3.8-flash": {
        "extends": "chat-base-3",
        "modelConfig": {
          "model": "gemini-3.8-flash",
          "generateContentConfig": {
            "maxOutputTokens": 32768,
            "thinkingConfig": {
              "includeThoughts": true,
              "thinkingLevel": "HIGH"
            }
          }
        }
      }
    }
  }
}

API Key 通过 GEMINI_API_KEY 或 GOOGLE_API_KEY 提供，不要写入仓库。

## 运行单个游戏

PYTHONPATH=authoring_module:runtime_module uv run arena-batch import \
  "/path/to/INPUT_DATA/game_name" \
  --harness geminicli+gemini-3.8-flash \
  --concurrency 1

## 结果目录

OUTPUT_DATA/<game>/<adapter>/<run_id>/

run.json 保存运行状态和 session 连续性。
token-usage.json 保存游戏总 Token 统计。
final/ 保存最终产品。
checkpoints/ 保存各轮 checkpoint。

## 中断与恢复

按 Ctrl+C 后 Arena 会取消当前 batch 并保存结果。
再次运行相同输入时优先恢复原 session；如果原 session 不可恢复，
Arena 会从 checkpoint 和历史提示重建新 session。

## 超时

默认单轮硬超时为 3600 秒，wall_timeout 和 ACP 请求错误最多重试 3 次。

ARENA_AUTHORING_ATTEMPT_WALL_TIMEOUT_SECONDS=7200
ARENA_AUTHORING_ATTEMPT_RETRY_COUNT=5
