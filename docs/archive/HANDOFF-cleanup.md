# 交接单：threejs-arena 三项遗留清理

写给接手的 agent。上一轮（2026-07-27）已把审查报告 §8 的 P0-1…P1-7 全部修完，详见
`~/Desktop/threejs-arena-benchmark-review.md` 的 §10。**本单只包含那轮有意没动的三件事。**

三个任务互相独立，可按任意顺序做。A 和 B 是纯代码/数据改动，C 要花判分模型调用、**必须先拿到用户
明确同意**。

---

## 0. 通用规则（先读完，这几条会直接决定你会不会白干）

**环境坑（不遵守会浪费很多轮）**

- 这台机器的 zsh PATH 是坏的。**每个 Bash 调用都要以这句开头**：
  ```
  export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin;
  ```
- 工作目录不保证是仓库根。要么把 `cd /Users/yuanhang.xiao/Desktop/threejs-arena &&` 写进同一条命令，
  要么全用绝对路径。`.venv/bin/python` 在别的 cwd 下会报 no such file。
- **zsh 会吞掉未加引号的 glob**：`grep --include=*.py` 会报 `no matches found`，必须写
  `--include='*.py'`。
- **不要在复合命令里用 `rm -rf`**，本会话会被权限拦截。要删文件用 Python 的
  `pathlib.unlink()` / `shutil.rmtree()`。
- **查泄漏浏览器只能用 `pgrep -f ms-playwright`，千万不要用 `pgrep -f chromium`。**
  这台机器上 `chromium` 会匹配到用户自己开着的 Google Chrome（6 个进程）和 ZCode 编辑器的 Electron
  helper，一共 9 个无关进程 —— 按那个判据你会永远等不到 0，或者更糟，**把用户的浏览器杀掉**。
  Playwright 的浏览器装在 `~/Library/Caches/ms-playwright/`，所以路径里带 `ms-playwright` 的才是
  我们的。当前值是 0（干净）。
- 服务器跑在 127.0.0.1:8400，**没有 `--reload`**。改完 Python 代码必须重启才生效：
  ```
  kill $(pgrep -f 'uvicorn app.main:app'); sleep 2
  nohup .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8400 > /tmp/arena-uvicorn.log 2>&1 &
  ```

**改数据库的铁规**

1. 动库之前先备份：`data/arena.db` → `data/arena.db.bak-<任务名>-<时间戳>`。
   参考 `scripts/migrate_p0.py`，它就是这么做的，照抄它的结构。
2. 迁移脚本**默认 dry-run**，加 `--apply` 才写。必须幂等（重跑一遍应该报"0 处要改"）。
3. **绝对不许改动任何 `model_runs.score` 的值。** 这三个任务没有一个需要改分数。
   验收时要证明分数没变（下面每个任务都给了对比命令）。
4. 表名是 `model_runs` / `eval_tasks` / `judge_results`（不是 `eval_runs`，别猜）。

**绝对不要动的东西**

- `benchmarks/*/suite.json` 里的 `criteria` 字段。判分时是从 suite.json 重读的，改了等于给已经生成
  的代码偷换尺子。（`prompts` 可以改，因为 `EvalTask.prompt` 是创建时的副本——但本单不需要改。）
- `judge_results` 上的 UNIQUE 索引 `uq_judge_run_criterion`。
- `app/services/scoring.py` 里生成超时 vs judge 失败的区分：`STATUS_FAILED` 是模型的问题（计入失败），
  `STATUS_UNMEASURABLE` 是我们的问题（不进任何均值）。有 3 个 `status='failed'` 的 run 带着 1.00 分，
  排行榜在取分之前就 `continue` 了 —— **这是正确行为，不要"顺手修好"它**（`leaderboard_router.py:155`
  的注释解释了原因）。

**每个任务做完都要跑的回归**

```
cd /Users/yuanhang.xiao/Desktop/threejs-arena
export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin
.venv/bin/python scripts/verify_three_stack.py       # 期望末行 ALL CHECKS PASSED
.venv/bin/python scripts/retarget_three.py           # 期望 would rewrite 0 suite(s)
curl -s http://127.0.0.1:8400/api/leaderboard | head -c 200   # 期望是 JSON，不是 500
```

---

## 任务 A：清掉僵尸 run 与卡住的 task（数据卫生）

### 现状（已核准）

`model_runs` 有 3 行 `running` + 14 行 `pending`，都是 12–20 小时前的残留；`eval_tasks` 有 2 行卡在
`running`、1 行卡在 `judging`。

| 层 | 状态 | 行数 | 明细 |
|---|---|---|---|
| `model_runs` | `running` | 3 | `ez_tictactoe`（其 task 已是 failed）、`md_space_invaders`、`md_platformer`。三者 `generated_html_path` 均为空 → 生成阶段就没产出任何东西 |
| `model_runs` | `pending` | 14 | 全部挂在 `eval_tasks.status='failed'` 的 task 上，是编排中断留下的孤儿 |
| `eval_tasks` | `running` | 2 | `d32a8551…`(md_space_invaders)、`22c06f2b…`(md_platformer)，对应上面 2 个 running run |
| `eval_tasks` | `judging` | 1 | `3c1e20d6-d1fd-4d73-ba31-fbace10ca76e`(colosseum)，其唯一 run 早已是 `unmeasurable`，只是 task 没跟着收尾 |

**这不只是库里不好看。** 前端 `app/static/app.js:253` 的
`STAGES = [...,'running','judging','completed']` 配合 `:258` 只在 `completed`/`failed` 时隐藏进度条，
所以这 3 个 task 在 UI 上会**永久转圈**。

### 已经替你定好的设计决定（不要再自己判断）

**用现成的 `cancelled`，不要发明新状态。** 理由：

- 前端已经有 `cancelled` 的渲染分支（`app/static/app.js:325` 和 `:340`），不用改 UI 就能正确显示。
- `app/services/scoring.py:48` 的 `JudgeUnmeasurable.NON_RETRYABLE` 里已经有 `"cancelled"`，词表是一致的。
- 语义正好：进程被杀 / 编排中断 = 取消，既不是模型的失败（`failed`），也不是判分失败
  （`unmeasurable` 在 scoring.py:28 的定义明确是 "judging failed"，生成阶段没跑完不属于它）。
- `cancelled` 不在前端 `STAGES` 里，`:258` 的 `idx < 0` 分支会把幽灵进度条隐藏掉。

具体映射：

| 对象 | 改成 |
|---|---|
| 3 个 `running` run + 14 个 `pending` run | `status='cancelled'`，`score` 保持 NULL，在 `error` 里追加一句 `[cancelled] abandoned by orchestrator restart; no artifact produced` |
| 2 个 `running` task | `status='cancelled'` |
| 1 个 `judging` task (colosseum) | `status='unmeasurable'` —— 这不是我编的，`app/services/orchestrator.py:386` 里"全部 run 都 unmeasurable 时 task 该写什么"本来就是这个值，照原本该走到的分支补齐即可 |

### 要改的代码

1. **`app/routers/leaderboard_router.py`**（约 127–175 行那个 `for run in runs:` 循环）

   现在 `cancelled` 会掉进 `:160` 的兜底 `continue`，结果是**一个计数都不留、彻底隐形**。要给它一个
   桶，让它可见：

   - 在 `s = stats.setdefault(...)` 的初始化 dict 里（约 132–144 行）加 `"cancelled_count": 0,`
   - 在 `if run.status == "failed":` 这个分支**之前**加：
     ```python
     if run.status == "cancelled":
         # Abandoned mid-generation (process killed / orchestrator restart). Neither the model's
         # failure nor a judging failure — counted so it stays visible, never folded into a mean.
         s["cancelled_count"] += 1
         continue
     ```
   - 在输出的 per-harness dict 里（约 198 行 `"by_tier"` 附近）把 `cancelled_count` 带出去
   - `:392` 那个 `ModelRun.status.in_([...])` 的过滤器，按该端点的语义决定是否加 `"cancelled"`
     （先读那个函数的 docstring 再定，两种都可以，但要在注释里写明为什么）

2. **`scripts/migrate_cleanup.py`**（新建，照抄 `scripts/migrate_p0.py` 的骨架）

   用**谓词**选行，不要硬编码上面那些 id —— 万一状态又变了，硬编码会改错行：
   ```sql
   -- run 层
   UPDATE model_runs SET status='cancelled' WHERE status IN ('running','pending');
   -- task 层
   UPDATE eval_tasks SET status='cancelled' WHERE status='running';
   UPDATE eval_tasks SET status='unmeasurable' WHERE status='judging';
   ```
   但**执行前必须先断言这些行确实是僵尸**，否则会把真在跑的东西杀掉：
   - 每个待改的 run 必须 `generated_html_path IS NULL` **或** 其 task 已经是 `failed`
   - `pgrep -f 'uvicorn app.main:app'` 之外不能有别的 harness CLI 在跑；
     泄漏的浏览器数 `pgrep -f ms-playwright | wc -l` 应该是 0（判据见 §0）
   - 任何一条断言不成立就**中止并报告**，不要写库

### 验收标准

```
.venv/bin/python -c "
import sqlite3; c=sqlite3.connect('data/arena.db')
print('model_runs:', dict(c.execute('select status,count(*) from model_runs group by 1').fetchall()))
print('eval_tasks:', dict(c.execute('select status,count(*) from eval_tasks group by 1').fetchall()))
"
```
- `model_runs` 里 `running`/`pending` 都变成 0，`cancelled` 是 17
- `eval_tasks` 里 `running`/`judging` 都变成 0，`cancelled` 是 2，`unmeasurable` 是 1
- **`completed`=62 / `failed`=20 / `unmeasurable`=6 三个数一个都不能变**
- 分数零变化：
  ```
  select count(*), round(sum(score),6) from model_runs where score is not null;
  ```
  改前改后必须完全一致（当前应为 65 行）
- 排行榜的 `totals.items_evaluated` 保持 59，每个 harness 的 `avg_score` 一位不变
- 重跑迁移脚本报告 0 处要改（幂等）
- 打开 UI 确认那 3 个 task 不再永久转圈

---

## 任务 B：给 60 个 suite 补 `difficulty_tier`

### 现状（已核准）

81 个 suite 里只有 21 个有 `difficulty_tier`，60 个没有，所以 tier 分层现在基本没用 ——
跑了 42 道题的主力 harness `qwen3.8-max-preview` 是 **42/42 全部 unrated**。

| tier | n | 是哪些 | assets 均值 | criteria/题 | 约束字数 |
|---|---|---|---|---|---|
| `easy` | 8 | 全部 `ez_*` | 0.0 | 5.8 | 721 |
| `medium` | 8 | 全部 `md_*` | 0.0 | 6.5 | 343 |
| `expert` | 5 | card_roguelike, open_world_rpg, roguelike_dungeon, rts_strategy, survival_craft | 4.0 | 10.8 | 2105 |
| 缺 | **60** | 其余全部 | 3.7 | 8.3 | 2378 |

读取方只有一处：`app/routers/leaderboard_router.py:60`（`TIER_ORDER` 在 `:49`）。
suite.json **没有** Pydantic 校验（`app/schemas.py` 里只有 `CriterionSchema` 和 `JudgeResultSchema`），
所以往 suite.json 加字段不会打挂任何校验。

### 已经替你定好的设计决定（这条最容易做错，务必照做）

**60 个全部标成 `difficulty_tier: "hard"`。不要试图把它们分成 easy/medium/expert 三档。**

- `"hard"` 已经在 `TIER_ORDER`（`leaderboard_router.py:49`）里且当前无人使用，加进去不用改代码。
- 上面那张表就是理由：这 60 个在结构上是**和 expert 同一档的同质集合**（几乎都带 4 个 GLB 资产、
  criteria 密度 8.3、约束字数甚至超过 expert），跟 0 资产的 `ez_*`/`md_*` 有清晰断层。
  但它们**内部**没有任何可机验的梯度信号（assets 分布是 {4:50, 2:7, 1:2, 5:1}，不成梯度）。
  硬分三档就是编数据。
- 这样分层结果变成 easy(8) / medium(8) / hard(60) / expert(5)，粗但诚实，而且主力 harness 终于有了
  一个非 unrated 的均值可看。

**⚠️ 绝对不要用分数反推难度。** 这 60 道题绝大多数只有一个 harness 跑过。用"那个模型分低所以题难"
定 tier，再报告"该模型在难题上分低"，是循环论证。审查报告 §9 第 7 条要求难度分级必须实测锚定，
而实测锚定的前提是**同一 suite 至少 2 个能力档位的 harness 跑过** —— 现在还不具备，所以这轮只做
结构分档。

**要留下审计痕迹**：每个被改的 suite.json 除了 `difficulty_tier` 再加一个
```json
"difficulty_tier_basis": "structural: asset-bearing 3D suite, not empirically anchored (needs >=2 harnesses per suite)"
```
让后面的人一眼看出这个 tier 是怎么来的、以及它还不是实测值。顺手把已有的 21 个也补上对应的
basis（`ez_*`/`md_*` 写 `"structural: asset-less 2D/DOM suite"`，5 个 expert 写现有依据或
`"pre-existing, basis unrecorded"`）。

### 怎么改

写一个脚本 `scripts/assign_tiers.py`，同样 dry-run 默认 + `--apply` + 幂等。**关键：写回 JSON 时
必须保住原有格式**，否则 diff 会淹掉真正的改动。照 `scripts/retarget_three.py:203` 的做法：

```python
out = json.dumps(suite, indent=2, ensure_ascii=False) + ("\n" if raw.endswith("\n") else "")
```

再加一条断言：改完后每个 suite 的 `criteria` 总数必须和改前一致（当前全库 660 条）。

### 验收标准

- 81/81 个 suite 都有 `difficulty_tier`，取值只在 `TIER_ORDER` 里；分布是
  easy 8 / medium 8 / hard 60 / expert 5
- 全库 criteria 总数仍是 660，且 `git diff` 里没有任何 criteria 变化（这仓库不是 git repo，
  就用改前的备份文件逐个 diff）
- 排行榜 `by_tier` 里 `hard` 出现了，`unrated` 消失；`tier_order` 变成
  `['easy','medium','hard','expert']`
- **每个 harness 的 `avg_score` 一位不变**（tier 只影响分层展示，不影响总均值）
- 重跑脚本报 0 处要改

---

## 任务 C：重判历史 run —— ⚠️ 未经用户明确同意不要跑全量

### 为什么要重判

输入归因（键盘/鼠标信号分开记录）是上一轮才做出来的能力。在那之前，产物"自走"的状态漂移会被记成
`input_caused_change=true`，交互类标准于是无条件通过。已实测到的实例：

| run | kb_changed | mouse_changed | 自走字段 | 当前分数 |
|---|---|---|---|---|
| `zombie_survival` | ✅ | ✅ | 无 | 1.00（可信） |
| `taj_mahal` | ✅ | ❌ | `peacocks_displaying` | 1.00 |
| `racing_time_trial` | ❌ | ❌ | `lap_time, player_position, rpm, speed_kmh, total_time`（全部） | **1.00（不可信）** |

`racing_time_trial` 5 个状态字段全在自行推进，键鼠都测不出可归因的变化，满分完全建立在自走状态上。

### 范围与成本

- 可重判的 run：**68 个**（`status IN ('completed','unmeasurable')` 且 `generated_html_path` 非空），
  对应 68 个 task。
- 成本 = 68 次判分模型调用 + 68 次 Playwright 证据采集。**这是要花钱的，必须用户点头才能跑全量。**

### 入口与安全性（已核准）

- `POST http://127.0.0.1:8400/api/eval/{task_id}/rejudge`
  → `app/routers/eval_router.py:129` → `app/services/orchestrator.py:222 run_rejudge()`
- **UNIQUE 约束不会打断重判**：`orchestrator.py:264-271` 在重判前会先删掉该 run 的旧
  `judge_results` 并把 `score` 置回 NULL，然后才写新行。（我一开始担心新加的
  `uq_judge_run_criterion` 会撞车，读代码确认了不会。但这一点**你要用下面的冒烟测试亲自验一遍**，
  别只信我。）
- `unmeasurable` 的 run 也能被重判：`orchestrator.py:255-257` 明确放行了。

### 执行顺序（严格照做）

1. **先冒烟测试一个 task**，不要直接跑全量。挑 `racing_time_trial` 那个 task（它是已知的问题实例，
   最能说明重判有没有效）。跑完检查：
   - 没有 `UNIQUE constraint failed` 报错（`/tmp/arena-uvicorn.log` 里搜）
   - 该 run 的 `judge_results` 行数没有翻倍（重判前后行数应相同）
   - 新证据里 `keyboard_caused_change` / `mouse_caused_change` 分别有值
   - 分数变了或没变都可以，但要能解释为什么
2. 冒烟通过后**把结果拿给用户看，等用户说跑再跑全量**。
3. 跑全量时：
   - **串行或低并发**。并行会导致多个 headless Chrome 抢 GPU，而 FPS / draw-call 现在是判分要读的
     指标，抢 GPU 会直接测出错误的性能数据。
   - 开跑前确认没有遗留浏览器进程：`pgrep -f ms-playwright | wc -l` 必须是 0（判据见 §0）。
     （上一轮清掉过 43 个泄漏进程，最老的挂了 12 小时 45 分。）
   - 跑完再查一次，确认没有新的泄漏。
   - 跑之前备份 `data/arena.db`（这个任务会大量改分数，是三个任务里唯一会改分数的）。

### 验收标准

- 68 个 run 全部有新的 judge 结果，`judge_results` 总行数没有异常膨胀
- 每个 run 的证据里 `keyboard_caused_change` 和 `mouse_caused_change` 是两个独立字段
- **产出一份分数变化对照表**（run / suite / 旧分 / 新分 / 差值），把变化最大的几个单独说明原因 ——
  这是这个任务真正的交付物，不是"跑完了"
- `racing_time_trial` 的新分数要能解释：如果还是 1.00，必须说明键鼠归因是怎么通过的

---

## 建议顺序

A 和 B 可以并行做，都是低风险、不动分数的。C 放最后，且**只做到冒烟测试就停下来找用户**。
