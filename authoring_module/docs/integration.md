# 宿主集成契约

推荐把造题器作为独立进程启动，再由宿主通过链接或 iframe 打开。这样造题器拥有自己的数据库、
Sandbox、Preview 端口和升级周期，宿主不需要导入它的 SQLAlchemy 模型。

```html
<iframe id="arena-authoring" src="http://127.0.0.1:8400/"></iframe>
<script>
  window.addEventListener('message', event => {
    if (event.origin !== 'http://127.0.0.1:8400') return;
    if (event.data?.type !== 'arena-authoring:handoff') return;
    startEvaluation({authoringExportVersionId: event.data.export_version_id});
  });
</script>
```

同窗口集成可以监听 `arena-authoring:handoff` CustomEvent。两种传输的公共字段相同：

| 字段 | 含义 |
|---|---|
| `export_version_id` | 必需；已冻结、不可变的 Author-Kit 版本 ID |
| `draft_id` | 来源草稿 ID，仅用于追踪 |
| `lane_set_id` | 来源 Build 集合 ID，仅用于追踪 |
| `source_fingerprint_sha256` | 冻结来源指纹 |

交接事件不会包含演示 Lane 的人工 `pass / fail / untested` 结论，也不会自动创建评测运行。
宿主应在自己的权限和数据边界内显式消费 `export_version_id`。

## Python/ASGI

`arena_authoring.main:create_app` 和 `create_preview_app` 是稳定的应用工厂，适合由 ASGI
进程管理器在各自端口启动。当前版本不建议直接把控制应用 mount 为 FastAPI 子应用，因为
子应用 lifespan 是否由宿主执行取决于宿主栈；若 lifespan 未执行，数据库恢复和 Preview
服务也不会启动。进程级集成是当前受支持的插件边界。

若控制页面由反向代理挂在路径前缀下，静态资源和 API 默认使用相对 URL；也可以在页面加载前
设置 `window.ARENA_AUTHORING_API_BASE` 显式覆盖 API 前缀。
