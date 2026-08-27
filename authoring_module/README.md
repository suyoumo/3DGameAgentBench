# Arena Authoring

这是从 3DGameAgentBench 拆出的独立长程 Three.js 造题器，包含：

- 5–12 轮任务草稿、评分点和版本历史；
- LLM 智能导入与任务包导入/导出；
- Harness 探测、Build、Checkpoint、重试/续跑/重建；
- 浏览器 Checkpoint 试玩和人工 `pass / fail / untested` 复核；
- 单题及批量 CLI。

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

Python 宿主可以导入 `arena_authoring.main:create_app` 和
`arena_authoring.main:create_preview_app`。前端在用户选择“交给评测模块”时发送
`arena-authoring:handoff` 浏览器事件，并向父窗口发送同名 `postMessage`；宿主只需消费
其中的不可变 `export_version_id`，不需要读取造题器数据库。

完整的 iframe、事件字段和 ASGI 生命周期边界见 [docs/integration.md](docs/integration.md)。

## 安全说明

本地 Harness 会以当前用户身份执行。工作目录、环境变量 allowlist 和进程树管理不是
容器级安全边界；只应启用已安装且受信任的 Harness。自定义 Harness 在没有宿主提供的
隔离能力报告时保持 fail-closed。
