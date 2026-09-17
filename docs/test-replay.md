# 测试回放与证据

在 Results 的游戏卡片上点击 **查看证据 / 录像**。默认按 rubric 浏览：左侧每项显示 PASS/FAIL 和截图数量，右侧同时显示该项原始 Judge 评价、录像入口和整组证据缩略图。实际录像与重新执行输入的实时回放是两种不同功能。

- **查看录像**：展开原始评测视频，支持播放、暂停、进度拖动和全屏，不重新运行游戏。录像不会自动播放；关闭面板或切换评测时停止播放并释放视频源。
- **从头实时回放**：展开“实时回放（重新运行输入）与原始动作”，服务在独立 Playwright Chromium 中打开原游戏快照，按原始间隔重放键鼠事件。前端接收 JPEG 实时画面。这不是视频回放，不调用 LLM，不改变分数。
- **停止**或关闭面板：结束独立浏览器。前端断联超过 90 秒时服务也会停止回放。服务最多允许两个并行回放。
- **跟随回放动作查看证据**：按时间线切换动作及其标记的评分项。手动选择动作会退出跟随；选择动作不会跳转游戏状态。可从头再次回放。
- **证据截图**：每个 rubric 可以关联多张图，以动作时间排序；提供缩略图、总张数、“第 N / M 张”和上一张/下一张。点击大图可单独打开原图。
- **公共 / 未归属**：初始采证、整轮共享标记或没有明确归属的图片单独保留，不重复塞入每一项。零截图 rubric 仍显示 Judge 判词，并提供公共证据入口。**全部截图**始终保留完整相册。
- **旧评测**：没有 `replay.jsonl` 时禁用开始按钮，但保留全部截图和评分展示。旧记录不会生成伪造的动作时间线，也不会自动重评。

## 评测录像

New Eval 和文件夹导入均提供默认勾选的 **录制 Judge 评测视频**。`POST /api/eval`、`POST /api/folder-eval` 和 `POST /api/suites/run` 接受 `record_video`（默认 `true`）；设置随 EvalTask 持久化，自动重试及重新评测沿用该设置。旧数据库在服务启动时自动增加此列，不改变历史判分。

- Playwright 录制 Judge 动态交互浏览器的 **1280×720 WebM，无音频**；包括该页面从加载到关闭的实际画面，不是拼接截图或动作重放生成的视频。
- 不包含前置固定采证浏览器和独立确定性验证浏览器。每个 Judge attempt 各自存储录像，预览选择与当前判词相同的 attempt。整段录像跨多个 rubric，不宣称是精确的逐 rubric 剪辑；视频进度与截图时间线独立。
- 产物在 `judge_<run>[_retry]/videos/*.webm`，`video.json` 记录状态和本次文件。正常完成、超时、取消时优先通过浏览器命令关闭 context，等待视频写完；强制退出导致未完成的文件不会标成可播放。
- 关闭开关只停用录像，截图和输入日志保留。启动录像失败（如 Playwright 的 ffmpeg 缺失）时继续评测并显示录像失败，不改变评分。视频占用额外磁盘和编码资源。
- 证据 API 返回 `video.status`（`available` / `disabled` / `recording` / `failed` / `missing`），可播放时返回 `video.url`。文件接口提供 `video/webm` 和 HTTP Range，以便播放器拖动进度。
- 历史记录不会自动补视频。需要开启录像后重新评测，才能获得新的原始录像；直接观看已有录像不消耗 Judge 配额。

## 记录来源

`judge.py` 将 `browser_tool.py` 与独立的 `replay_recording.py` 复制到 Judge 工作区。浏览器启动后，记录器持续追加 `replay.jsonl`：

- 元信息：版本、1280×720 视口、HTML SHA-256。
- 输入事件：时间戳、键盘 code、鼠标坐标/按键/滚轮、是否原生事件。
- Judge 命令：开始/结束时间、命令及参数、返回值、当前评分项 ID。

Judge 在每项测试前调用 `bt mark criterion_id`，切换测试时重新标记。确实跨项的测试可以使用多个 ID，但不能整轮一直标记全部 rubric。截图命名为 `criterion_id_description.png`；多步骤或前后变化应保存相关截图序列。

展示分组采用以下顺序，不改写日志或判分：

1. 实际截图命令（含组合命令）的具体 rubric 标记优先；共享给部分 rubric 的图可以出现在多个证据组。
2. 缺少具体标记或整轮标记全部 rubric 时，只按文件名开头的**完整 rubric ID**补充分组，并明确显示“按文件名归类”。不凭画面语义、`victory` 等名称猜测归属。
3. 其余图片进入公共 / 未归属。相同文件名被覆盖时，仅关联最后一次保存的命令，并提示当前文件不是之前各次截图。

API 每张截图附带 `criterion_ids`、`association_source`、`command_index`、`t_ms`、`capture_count`。其中 `t_ms` 是命令开始时间；组合命令中的截图不宣称有逐张精确采集时刻。旧记录无时间字段时保持文件名排序。

记录器在页面 capture 阶段监听输入，因此也能捕获 Judge 通过 `eval` 派发的 DOM 键鼠事件。回放器只执行经过白名单校验的 Playwright 键鼠输入，不执行日志中的 shell 或 JavaScript 文本。允许用户在参数区查看这些文本。

## 复现边界

这是输入序列复现，不保证画面逐帧一致。帧率、页面加载、随机数、网络、合成事件目标差异都可能改变进度。`eval` 内部修改的游戏状态不属于键鼠输入，回放不会重做这些修改；相关记录会显示警告。

改变 HTML、日志损坏/截断、记录中出现页面跳转时拒绝回放。快照中的其他资源与外部 CDN 仍可能影响复现。录制不包含固定初始采证浏览器的动作，仅包含随后交给 Judge 的交互浏览器；固定采证截图仍可查看。

API：

- `GET /api/eval/{task}/runs/{run}/replay-evidence`
- `POST /api/eval/{task}/runs/{run}/replay`
- `GET /api/replays/{session}` 与 `/frame`
- `DELETE /api/replays/{session}`

测试：`python -m pytest tests/test_video_recording.py tests/test_evidence_groups.py tests/test_replay.py tests/test_folder_eval.py -q`。其中包含真实 Chromium 录像/解码/播放/跳转进度、Range 响应、录像开关与失败清理、历史数据库迁移、面板关闭释放视频源，以及原有 rubric/多图联动与输入回放测试；不消耗模型额度。
