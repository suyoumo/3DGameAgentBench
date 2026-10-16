# MiMo 多轮会话续跑与并发运行手册

本文说明 `authoring_module` 中 MiMo Desktop 造题任务的续跑语义、相关代码改动，以及推荐的长期运行方式。

## 目标语义

对同一道题，所有轮次必须按以下方式执行：

1. 固定复用同一个 authoring lane、workspace 和 MiMo session。
2. 第 N 轮 prompt 在第 N-1 轮完成后，继续发送到原 MiMo session，保留完整对话上下文。
3. 每轮成功后先保存 ready checkpoint，再推进 `next_round_position`。
4. runner 或终端重启后，使用同一个数据库和 sandbox 目录，直接从最后一个连续 ready checkpoint 继续。
5. 只有明确需要重建失效会话时才删除 `mimo-session.json`；普通失败、重试和进程重启都不应换会话。

持久状态分布如下：

- `workspace/`：下一轮继续编辑的当前产物。
- `checkpoints/cpN/`：第 N 轮已发布的不可变产物。
- `state/mimo-session.json`：lane、模型、workspace 与 MiMo session ID 的绑定。
- `arena.db`：ready checkpoint、`next_round_position`、attempt 和 batch target 状态。

## 本次代码改动

### 跨 import 续跑

- MiMo target 可以继承同一 lane 已有的 ready checkpoints，不再把每次 `import` 当成全新模型运行。
- 启动时按从 cp1 开始的连续 ready checkpoints 计算下一轮，并同步 `authoring_lane_executions.next_round_position`。
- 非 MiMo adapter 仍保持原有隔离语义，不会误继承旧 batch 的 checkpoint。
- repair 和普通重试不再自动 rebase MiMo conversation branch。
- attempt ordinal 改为现存最大值加一，避免历史 attempt 被删除后出现唯一键冲突。

### 会话与 workspace 强绑定

- session 列表保留 MiMo 返回的 `directory`，保存的 session 只有在目录与当前 workspace 匹配时才会复用。
- CDP 创建 session 失败时，使用本机 MiMo engine 创建新的 workspace-bound session。
- 新 session 创建后再次读取 session 列表，验证 session ID 和 workspace directory，再写入 `mimo-session.json`。
- 多并发任务不会再共同抢占一个与 workspace 不匹配的旧 session。

### turn 完成判定

- 新 turn 开始前回放的旧 `idle`、`error` 或 `permission` 事件不会提前结束当前轮次。
- 只有本轮出现 `busy`、`ui` 或 `text-partial` 等活动后，terminal event 才能结束本轮。
- SSE 断开时比较调用前后的 message 数量；只有出现本轮新增消息，才把恢复到的回答认作成功。
- Full Access 自动授权前短暂出现的 `permission` frame 被视为进度事件，不再直接判定需要人工交互。

### 其他配套

- 新增 `mimo+mimo-v2.6-pro` harness preset。
- 补齐 `websockets` lockfile 依赖。
- workspace 提示禁止使用宽泛的 Chrome kill pattern，避免误杀用户自己的浏览器。

## 推荐运行方式

### 前置条件

1. MiMo Desktop 已启动并登录。
2. MiMo 使用 Full Access 自动授权模式。
3. `ARENA_MIMO_CDP_PORT` 指向 MiMo 的 loopback CDP 端口；当前运行使用 `9229`。
4. `/tmp/mimo-engine-auth.json` 存在，且其中的 `state` 指向当前 MiMo user-data 目录。
5. 重启后继续使用相同的 `ARENA_DATA_DIR`、`ARENA_SANDBOX_DIR`、题目源目录和 harness ID。

当前批量调度脚本位于仓库外：

```text
/Users/yuanhang.xiao/Desktop/MiMo_进度家_1012/run_mimo_v4.sh
```

该脚本不会随本仓库提交。仓库负责 durable checkpoint 和 session 续跑语义，脚本负责题目列表、轮询和进程守护。

### 单一 10 并发 runner

最稳妥的方式是只启动一个覆盖完整题目列表的 runner：

```bash
screen -dmS mimo-runner-v10 /bin/bash -lc \
  'export MIMO_MAXJOBS=10; exec /bin/bash /Users/yuanhang.xiao/Desktop/MiMo_进度家_1012/run_mimo_v4.sh'
```

不要同时启动多个覆盖相同题目的 runner。外部脚本中的 stale-target 修复无法可靠区分“进程已死”和“另一 runner 仍在执行”，重叠调度可能误释放活跃 target，继而造成 `target_already_active`、重复 import 或 checkpoint 冲突。

如果需要临时 sidecar 补并发，必须通过 `MIMO_ONLY_GAMES` 保证各 runner 的题目集合完全不重叠，并在任务结束后尽快恢复为单一 runner。

### 查看 runner

```bash
screen -ls
pgrep -f 'arena_authoring.cli import' | wc -l
ps -axo pid,etime,state,command | rg 'arena_authoring.cli import'
tail -f /Users/yuanhang.xiao/Desktop/MiMo_进度家_1012/runner-v4.log
```

停止统一 runner 时使用其 screen 名称，不要对全部 Python 或 MiMo 进程执行宽泛 `pkill`：

```bash
screen -S mimo-runner-v10 -X quit
```

## 进度口径

进度以 ready checkpoint 为准，不以 batch target 的 `current_round` 或屏幕日志为准。一个 checkpoint 只有进入 `publish_state='ready'` 后，才算对应轮次已经持久化并可安全续跑。

查看各题最高连续 checkpoint：

```bash
sqlite3 /Users/yuanhang.xiao/Desktop/MiMo_进度家_1012/data/arena.db <<'SQL'
SELECT s.game_key,
       MAX(t.total_rounds) AS total_rounds,
       MAX(COALESCE(cp.ready_rounds, 0)) AS ready_rounds,
       MAX(cp.last_published_at) AS last_published_at
FROM authoring_batch_targets AS t
JOIN authoring_batch_sources AS s ON s.id = t.source_id
LEFT JOIN (
  SELECT lane_id,
         COUNT(*) AS ready_rounds,
         MAX(published_at) AS last_published_at
  FROM authoring_checkpoints
  WHERE publish_state = 'ready'
  GROUP BY lane_id
) AS cp ON cp.lane_id = t.lane_id
WHERE t.adapter_id LIKE 'mimo%'
GROUP BY s.game_key
ORDER BY ready_rounds DESC, s.game_key;
SQL
```

如果历史数据可能存在 checkpoint 空洞，应额外确认 cp1 到 cpN 连续；runner 和代码只会按连续前缀推进下一轮。

## 重启与续跑

正常重启步骤：

1. 终止旧 runner，等待仍在写 checkpoint 的 import 安全退出；不要删除 sandbox 或数据库。
2. 确认没有覆盖相同题目的残留 import。
3. 保持原 `ARENA_DATA_DIR` 和 `ARENA_SANDBOX_DIR`，重新启动统一 runner。
4. 新 import 读取已有 ready checkpoints，校正 `next_round_position`，再读取原 `mimo-session.json`。
5. 只有 session 仍存在且 directory 与 workspace 一致时才复用；否则创建新的 workspace-bound session。

因此，已经发送过第二轮 prompt 后即使 runner 重启，也不需要重新从第一轮开始。只要第二轮 checkpoint 已 ready，就从第三轮继续；如果第二轮尚未形成 ready checkpoint，则安全重试第二轮。

## 常见故障

### `mimo_no_free_session`

MiMo 当前没有可分配的空闲 session。先确认是否已经达到实际 desktop session 上限，以及旧 session 是否仍为 busy。不要通过让多个题复用同一 session 来绕过限制。

### `mimo_session_creation_failed`

检查 CDP 端口、`/tmp/mimo-engine-auth.json`、MiMo 当前日志中的 engine port，以及 engine 返回的 session directory。创建结果的 directory 不匹配时必须拒绝绑定。

### `checkpoint_invalid`

通常表示 workspace 与 predecessor checkpoint 不一致、`index.html` 缺失，或外部 runner 恢复了错误 lane。应从同一 lane 的最后连续 ready checkpoint 恢复 workspace；不要删除历史 checkpoint，也不要清空 session state。

### `target_already_active`

优先检查是否有另一个 runner 正在执行同一道题。只有确认对应 import 进程已经死亡后，才能把超时 target 标为 `runner_lost`。多 runner 环境下，仅凭更新时间超过 120 秒不足以证明 target 已失效。

### `browser_validation_failed`

先检查当前 checkpoint 产物是否能独立启动，再重试本轮。浏览器清理只能按测试二进制完整名称执行，禁止使用 `killall Chrome`、裸 `chrome` 或 `Google Chrome` 之类会误杀用户浏览器的模式。

## 是否需要额外发布流程

续跑不依赖额外发布流程。每轮的关键提交点是 ready checkpoint；它完成后即可在原 session 发送下一轮 prompt。全部轮次完成后，authoring batch 自身会生成 final/export 产物。所谓“发布”只与最终产物导出有关，不应阻塞轮次间续跑。

## 验证

MiMo adapter 和 session 创建的定向测试：

```bash
./.venv/bin/python -m pytest \
  authoring_module/tests/test_mimo.py \
  authoring_module/tests/test_mimo_ipc.py -q
```

提交前同时检查补丁格式：

```bash
git diff --check
```
