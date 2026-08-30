# Arena Authoring

这是从 3DGameAgentBench 拆出的独立长程 Three.js 造题器，包含：

- 5–12 轮任务草稿、评分点和版本历史；
- LLM 智能导入与任务包导入/导出；
- Harness 探测、Build、Checkpoint、重试/续跑/重建；
- 浏览器 Checkpoint 试玩和人工 `pass / fail / untested` 复核；
- 单题及批量 CLI。

它与宿主共用 `../runtime_module`（ACP 协议、命令解析和进程树管理）；导出或发布时同时带上
`authoring_module/` 与 `runtime_module/`，即可保持单一实现，不需要在宿主和插件各维护一份。

## 独立启动

```powershell
cd authoring_module
uv sync
uv run arena-authoring
```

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
