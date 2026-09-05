# Arena Authoring

这是从 3DGameAgentBench 拆出的独立长程 Three.js 造题器，包含：

- 5–12 轮任务草稿、评分点和版本历史；
- LLM 智能导入与任务包导入/导出；
- Harness 探测、Build、Checkpoint、重试/续跑/重建；
- 浏览器 Checkpoint 试玩和人工 `pass / fail / untested` 复核；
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

## CLI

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

GPT-6 的 Harness ID 为 `codex+gpt-6-astra`；造题器也提供
`codex-acp+gpt-6-astra`，均使用模型 `gpt-6-astra`。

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

## 安全说明

本地 Harness 会以当前用户身份执行。工作目录、环境变量 allowlist 和进程树管理不是
容器级安全边界；只应启用已安装且受信任的 Harness。自定义 Harness 在没有宿主提供的
隔离能力报告时保持 fail-closed。
