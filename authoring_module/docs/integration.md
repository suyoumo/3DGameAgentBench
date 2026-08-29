# 宿主集成契约

推荐把造题器作为独立 sidecar 进程运行。插件拥有自己的数据库、Sandbox、Preview
端口和生命周期；宿主只负责发现、启动、健康检查、iframe 和评测 handoff。

## 发现与启动

安装包通过 Python entry point `arena.plugins` 暴露轻量 descriptor：

```python
from importlib.metadata import entry_points

descriptor = entry_points(group="arena.plugins", name="authoring")[0].load()()
```

descriptor 不导入数据库或 Web 应用。宿主按其中的 `serve_module` 启动进程，并用
`manifest_path` 确认插件 ID 与协议版本。不要把插件 FastAPI 应用 mount 成子应用；
数据库恢复和 Preview server 依赖插件自己的 lifespan。

## HTTP API

| 路径 | 用途 |
|---|---|
| `GET /api/plugin/v1/manifest` | 插件身份、协议和能力 |
| `GET /api/plugin/v1/health` | sidecar 健康状态 |
| `GET /api/plugin/v1/handoffs/{draft_id}/{lane_set_id}/{version_id}` | 已复验的不可变任务与规范化评测契约 |

handoff API 会重新验证 Author-Kit archive 和来源指纹。宿主应保存
`plugin_id`、`version_id`、`source_fingerprint_sha256` 及规范化契约；开始评测后
不再依赖插件数据库在线。

## iframe handoff

```html
<iframe id="arena-authoring" src="http://127.0.0.1:8500/"></iframe>
<script>
  const pluginOrigin = 'http://127.0.0.1:8500';
  window.addEventListener('message', event => {
    if (event.origin !== pluginOrigin) return;
    if (event.data?.type !== 'arena-authoring:handoff') return;
    openNewEvaluation(event.data);
  });
</script>
```

公共事件字段为 `export_version_id`、`draft_id`、`lane_set_id` 和
`source_fingerprint_sha256`。插件使用父页面 referrer 的精确 origin 发送消息，不使用
通配符 origin。事件只打开显式的 New Eval 流程，不会自动启动评测，也不包含演示 Lane
的人工结论。
