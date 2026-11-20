# 评测已有游戏目录

在 **New Eval → 评测已有游戏 · 从本机文件夹导入** 中：

1. 输入 Arena 服务所在电脑上的绝对文件夹路径并点击“扫描文件夹”。例如本机的 `C:\Github\3dgamebench_tasks\Built_Games`。不是浏览器上传，也不需要重新生成游戏。
2. 勾选需要比较的 HTML 入口。路径保留游戏、模型目录和 cp 轮次信息；同目录优先选择 `index.html`，不重复列出 standalone 版本。
3. 填写评分标准，每行一条，或粘贴 criteria JSON 数组。JSON 可保留 `check_type`、`verification_hint`、`assertions` 等字段。不会自动读取 Markdown 中的历史人工得分，也不会自动生成 rubric。
4. **录制 Judge 评测视频**默认开启，可取消以节省磁盘和编码资源；关闭后仍保留截图和动作记录。在下方选择已安装、已登录的 **Judge Agent** 和 **Judge Timeout**，点击“仅评测所选产物”。生成模型配置不参与这次执行。
5. 在 Results → 查看证据 / 录像中查看逐条判分、截图和录像（WebM，无音频）。旧评测没有录像时会明确提示，不自动补录或重评。导入产物不能 Improve / Continue 生成。

同一批产物共享同一套标准。比较不同模型时请选择相同游戏、相同要求阶段的产物。早期 cp 不应直接按最终 cp 的全部要求评分；不同 rubric 应分批创建任务。导入项使用独立的 `imported:<入口路径>` 标识，不冒充已知生成 harness。

## 支持范围

- 仅支持已经构建好的 HTML 网页游戏，不解压 ZIP，不运行 npm/build 或其他源码构建命令。
- 根目录必须包含游戏使用的共享资源。每个产物复制一份独立网页资源快照，保留根目录下的相对路径；评测和预览访问快照，原目录不变。
- 保留常见网页、3D 模型、音视频、字体资源；跳过隐藏文件/目录、链接、node_modules 和压缩包。CDN 资源仍需要网络；依赖自定义后端或根绝对 URL 的游戏不保证可用。
- 单次最多选 32 个入口，快照合计上限 2 GiB。扫描整个 Built_Games 会复制其中其他游戏的网页资源；建议缩小到单个游戏根目录以减少磁盘占用，同时不要丢掉共享 assets。
- 执行链路：扫描 → 创建快照和 EvalTask/ModelRun → `run_rejudge` → Playwright 采证与 Judge CLI → 原有结果页。不会调用生成 harness。

接口：`POST /api/folder-eval/scan`（`root`）；`POST /api/folder-eval`（`root`、`entries`、`criteria`、`scoring_mode`、`judge_harness`、`judge_timeout`、`record_video`，录像默认 `true`）。这些接口读取服务端本机目录，Arena 控制服务应仅供可信本机用户使用。

界面默认选择 `scene_harness`。API 请传 `scoring_mode: "scene_harness"`；`scene_harness: true` 仍兼容。已废弃的整局 Judge 仅供历史对照，必须显式传 `scoring_mode: "legacy"`，省略模式或传 `scene_harness: false` 不会启用它。旧结果、截图和录像仍可查看；已记录为 legacy 的任务如需重评，须调用 `POST /api/eval/{task_id}/rejudge?scoring_mode=legacy`。参见[迁移说明](../app/services/deprecated/README.md)。

测试：`.venv/Scripts/python.exe -m pytest tests/test_folder_eval.py -q`。浏览器测试需要 `python -m playwright install chromium`；模型判分在测试中替换为固定结果，不消耗 Judge 额度。
