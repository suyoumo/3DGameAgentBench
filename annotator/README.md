# 3DGameAgentBench 独立人工标注器

这是一个可单独拷走和运行的人工标注子项目，不依赖仓库主应用。它只提供数据包导入、游戏试玩、客观/主观标注、证据采集和 JSON 导出。

> **第一次使用？请打开带真实截图和逐步说明的《[人工标注器使用手册](docs/使用手册.md)》。**

## 标注同学：启动与使用

### 一键启动

- macOS：双击 `Start Annotator.command`。
- macOS/Linux 终端：运行 `./start.sh`。
- 首次启动会创建 `.venv` 并安装最小依赖，随后自动打开 `http://127.0.0.1:8400/`。

端口被占用时可覆盖：

```sh
ANNOTATOR_SERVER_PORT=8500 ANNOTATOR_PREVIEW_PORT=8501 ./start.sh
```

控制页面与 API 使用 8400；可玩游戏和录制器只由独立 preview 源 8401 提供。请勿把两个端口设成相同值。

### 标注流程

1. 填写标注员姓名。
2. 上传标准题目 ZIP / TAR / TAR.GZ（带硬链接的大包应使用 TAR.GZ），或把已解压数据包放入 `data/annotation_packs/` 后点击“重新扫描”。
3. 依次选择题目、模型和轮次，加载游戏并逐条选择“通过 / 不通过 / 无法判断”。
4. 游戏画面可一键切换小（640×360）/中（960×540）/大（1280×720）/全宽，也可拖动游戏下沿自由调高，或点“全屏”；尺寸会保存在浏览器中。
5. 点“新标签页评分”可在独立游戏页右侧直接评分、截图和录屏。评分浮层默认展开，可收起为小把手；主标注页需保持打开以接收并同步保存。
6. 不通过与无法判断必须写具体备注；不通过还必须有截图、包含有效操作的至少 3 秒单点录屏，或合格的整场录像片段。
7. 长流程可分阶段录多条整场录像；录制中可暂停填写评分，暂停时间不会进入视频或输入日志时间轴。录制中切换题目/模型/轮次会先提示停止并保存，录像达到 450 MB 会自动保存分段后继续。大视频上传显示真实进度，失败数据保留在页面中供重试。停止后用渐进缩略图胶片带与操作密度条拖选范围。每个评分点保存所属录像、时间引用、切片输入日志和起点截图；未被片段引用的录像默认不导出。
8. 在客观评分下方完成题级主观评分。N/A 不计入均分。
9. 导出前在“选择导出题目”中勾选本次交付范围；默认选择已开始评分的题目，也可全选、全不选或只选已开始的。
10. 点“导出压缩包（含证据）”交付；包内会明确说明全量或选择性导出范围。

运行时文件位于：

- 数据包：`data/annotation_packs/`
- 截图、录屏、输入日志：`data/annotation_evidence/`
- 独立数据库：`data/annotator.db`

## 复用仓库旧数据

默认不会读写主项目的 `data/arena.db`，历史标注记录也不会自动迁移。最简单的兼容方式是复制题目和证据文件：

```sh
cp -R ../data/annotation_packs/. data/annotation_packs/
cp -R ../data/annotation_evidence/. data/annotation_evidence/
```

复制后启动服务或点击“重新扫描”。这会登记题目，但旧 `arena.db` 中的 verdict/subjective 记录不会随文件复制。

也可以临时直接复用旧数据目录中的包和证据文件：

```sh
ANNOTATOR_DATA_DIR="$(cd .. && pwd)/data" ./start.sh
```

注意：此方式会在该目录新建并使用 `annotator.db`，仍不会写 `arena.db`。

> **转换后题目包的搬运警告（含 GLB 的大包尤其重要）**
>
> 转换器会用硬链接让大量资产路径共用一个物理文件。普通 `cp -R` 和普通 ZIP **不会保留硬链接**，会把每个路径展开成真实副本，体积可能膨胀几十倍。真实 L4D 包从 480 MiB 变成 11.68 GB ZIP，解压后占 14 GB。
>
> 最省事、最安全的做法是把转换器的 `OUTPUT` **直接指定到最终 `data/annotation_packs/<pack-id>` 位置**，不要先转再拷。如果必须搬运，请使用保留硬链接的方法：GNU `cp -a`、`rsync -aH`，或 `tar` / `tar.gz`。真实 L4D 用 `tar.gz` 仅 391.7 MB，解压后仍是 480 MiB、17 个唯一 GLB inode。不要用 `cp -R` 或 ZIP 打包这类转换产物。

## 开发者

目录结构：

- `annotator_app/main.py`：控制源与 preview 源。
- `annotator_app/config.py`：仅端口和数据目录配置。
- `annotator_app/database.py` / `models.py`：独立 SQLite 标注表（含整场录像片段引用）。
- `annotator_app/routers/annotation.py`：标注 API、证据与可玩文件路由。
- `annotator_app/static/`：无构建步骤的纯标注前端与 recorder。

新标签页评分采用受限的 `window.opener.postMessage`：preview 页只接受 URL 中明确给出的控制源 origin，主页面也只接受已登记 popup 且来自 preview origin 的消息。这样可复用现有上传与后端校验、不开放跨源 API；代价是保存期间主页面必须保持开启。
- `scripts/convert_asset_pack.py`：旧资产包转换工具。
- `tests/`：API 与转换器测试。

安装开发依赖并测试：

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/pytest
```

转换资产包：

```sh
.venv/bin/python scripts/convert_asset_pack.py SOURCE_DIR OUTPUT_DIR --format auto
```

转换器会保证每轮 `point_id` 唯一：明确标有中文/English 小节且 ID 顺序一致的双语评分表优先保留中文，并把英文写入 `operation_en` / `expected_result_en`；其他重复 ID 会追加 `#2` 等后缀。所有选择或消歧都会写入 `conversion-report.json` 的 `warnings`。导入和重新扫描还会再检查一次并在页面显示坐标告警，避免判定静默覆盖。

配置项：`ANNOTATOR_DATA_DIR`、`ANNOTATOR_SERVER_HOST`、`ANNOTATOR_SERVER_PORT`、`ANNOTATOR_PREVIEW_HOST`、`ANNOTATOR_PREVIEW_PORT`、`ANNOTATOR_PREVIEW_ORIGIN`。端口也兼容旧的 `ARENA_SERVER_PORT` / `ARENA_PREVIEW_PORT` 环境变量。
