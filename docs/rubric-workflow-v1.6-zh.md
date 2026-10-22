# 题目驱动的父子评分点生成与实机校准（v1.6）

新版入口把当轮实际 prompt、必要历史和已有评分表一起交给生成器，直接产生新的父评分点与原子子项。已有评分表是待检查的参考资料；保留合理要求，纠正与题面冲突的要求，补充原表遗漏的明确要求。父项和原子共同生成，仍分别检查父项来源和拆分等价性。

工作顺序为：**联合生成 → 独立审查列问题 → 有界修订 → 真实游戏校准 → 按证据修评分标准或评估器 → 冻结同一版本评分五模型**。独立审查是另一调用，不再需要一张 `approved=true` 的批准票才能继续。结构错误、伪造证据和已知无效的适配器仍不能充当有效测试。

旧的 `audit_parent_rubrics.py`、`design_rubrics.py`、`decompose_rubrics.py` 保留原协议，便于复现；它们没有全部切成 advisory 模式。新流程请使用本文两个入口，不能用旧拆分 resume 接续新版规格。

## 1. 改造解决什么

| 问题 | 新处理 |
| --- | --- |
| 原表错了，忠实拆分仍然错 | 从实际题面重建本轮父项；每条原父项留下 keep/revise/block、来源引文及修改理由 |
| 父项正常，原子新增了要求 | 独立审查同时检查父项与题面、原子与父项；特别检查时点、合法替代、AND/OR、取证要求和 cases |
| 文本审查反复拒绝，走不到真实评分 | 最多按预算修订；发布最后一份结构合法且实际审查过的草稿，保留具体问题，不伪造批准 |
| 普通工程检查被升级成不可证明的全称命题 | 区分游戏要求与有限实验安排；例如用原生移动的真实位置和可信时长测速度，不自动要求证明每个物理子步 |
| 评估器能力不够，反过来删掉有意义的标准 | 单独记录缺口；新增原始源码证据、原生 file:// 打开和只读 rAF 状态采集，不能靠放宽游戏规则消除 UNKNOWN |
| 一个适配器错误拖垮所有原子 | advisory 场景审查按场景列出 adapter/measurement/specification 问题；有界修复后只执行安全子计划，其他 case 进入 blocked-adapter 账本 |
| 有一个子项 FAIL 就被说成全部测完 | 父项判定和原子测量覆盖分开报告；已知父项 FAIL 可以成立，但未测子项仍需修复 |

合理的“按键约一秒”“重载几次”可以是实验安排。只有把额外时限、精度或行为写成游戏必须满足的新条件，才构成加严。真实全过程要求仍需覆盖指定观察区间，不能仅看端点。采集精度和游戏容差也要区分。

## 2. 生成父项与原子

输入沿用一轮 `DecompositionRequest`：`checkpoint`、真实 `task_prompt`、原表 `rubrics: [{id,text,weight}]` 和此前轮次 `history`。不要拿最终轮 prompt 代替每轮 prompt。

```bash
python scripts/author_atomic_rubrics.py \
  --task-id T001 --input /path/to/CP01.json \
  --output /path/to/new-authoring \
  --harness codex+gpt-6-astra --timeout 1500 --max-attempts 2
```

主要输出：

- `input.json`：原题面、原父项及历史。
- `request.json`：新父项表，保留原题面及历史。
- `detailed_rubrics.json`：可直接给实机评估器使用的父子冻结规格。
- `authoring.json`：原表审计、题面覆盖、原父项映射、独立审查发现、能力缺口和哈希。
- `attempt-*`：每次实际生成、审查与定向修订的材料和模型调用日志。

新父项每项权重为 1，不按原子数量分权。它是新评分标准版本，不能覆盖旧分数或直接与旧表分数混算。实际生成/审查使用显式传入的 harness；示例为 `gpt-6-astra`、medium reasoning，独立性来自分开的调用。

未决台账的 `source_quote` 可以引用新父项或输入中已经提供的当轮/历史题面连续原文，避免将英文原题改写为中文父项后丢失来源。可评分的 `requirements` 和原子 requirement 引用仍必须来自当前新父项；此例外不授权新增评分要求，旧批准协议也不接受它。

若仅因协议修复需要接续已有生成稿，可加 `--reuse-draft /path/to/prior/attempt-01/author/response.json`。相邻 `request.json` 和 `prompt.txt` 必须存在；任务、当轮题面、历史、旧表和能力配置必须完全相同。新目录保留原稿与原生成提示的哈希，始终重新调用独立审查，不复用批准或审查结果。输入改变就重新生成。

当前新入口生成 **public**。产物经 `--evidence` 传入时仅核验归档，不会被偷偷送进 public 生成或审查。`hidden_status=NOT_GENERATED` 如实表示未生成 hidden；旧 public/hidden 设计工具仍有审批门，本版尚未将其改成联合父子生成。不能把两条路径混称为已经完整打通。

## 3. 逐父项实机校准

先选有代表性的父项试跑，检查实际原子结果及证据，再扩展范围。省略 `--parent-ids` 会校准全部新父项，每个父项有独立执行目录。

```bash
python scripts/calibrate_authored_rubrics.py \
  --specification /path/to/new-authoring/detailed_rubrics.json \
  --source /path/to/original-game-root --entry index.html \
  --parent-ids T001-CP01-P02 T001-CP01-P04 \
  --output /path/to/new-native-calibration \
  --harness codex+gpt-6-astra --timeout 1500 --max-attempts 2
```

`--source` 是实际资源根；历史入口可能是 `--entry rounds/cp1/index.html`，不能一律假设根下 index.html。归档漏部署的原始共享依赖要核验原包哈希、另建 staging 并记录条件，不应下载其他版本替代或修游戏代码。

校准保留完整父项分母。未选择或执行失败的父项记 `spec_unavailable`，不能因缩小样本得到“整轮已完成”。`result.json` 包含：

| 字段 | 含义 |
| --- | --- |
| `execution_finished` | 所选父项都结束了尝试，不等于全部有分 |
| `all_selected_parents_decided` | 所选父项都有可信 PASS/FAIL；其中一个原子 FAIL 即可决定父项 FAIL |
| `all_selected_measured` | 所选父项已判定，且没有仍为 UNKNOWN/blocked 的子项或执行失败 |
| `measurement_feedback` | 保留具体 parent/atom/case、缺口理由和处理方向，不从 UNKNOWN 自动推断“评分点坏了” |
| `scoring.coverage` | 完整父项分母上的已判覆盖率；条件分数须与它同时看 |
| `score_bounds` | 未测父项按全失败/全通过计算的上下界，适用于本入口等权父项 |
| `formal_ranking_ready` | 当前固定 false；校准不自动宣布排行榜就绪 |

源码和评估器代码哈希在开始、逐父项及结束时核对。途中变更会保留原始试验材料，但废弃这次合并分数；修改后另建目录重跑。当前校准 CLI 不支持断点续跑。

## 4. 真实评分反馈怎么归因

先对照题面、父项、原子及实际证据，不能仅凭状态统计裁决原因。

| 发现 | 修复对象 |
| --- | --- |
| 父项与题面冲突、未定义关键条件或重复扣分 | 父评分标准；保留引文、反例及版本变化 |
| 父项合理，原子增加时限、错误枚举 OR 分支、要求额外取证 | 拆分契约 |
| 有可行原生路线，但计划读错状态、没保持输入、写入了被测结果 | 评估器场景适配器 |
| 要求有意义，缺少时钟、状态采集、源码或其他证据通道 | 评估器能力；保留要求，补通道并重新校准 |
| 有效试验实际观察到违例 | 游戏结果 FAIL；仍保留其他未测子项 |
| 来源和证据不足，尚不能定位 | 保留未决与诊断，不判游戏失败，也不直接删评分点 |

场景审查中的 measurement/specification 发现不会自动阻止安全取证。adapter 发现最多触发一次定向修复，之后宿主隔离仍有问题的场景和必要依赖；`BLOCKED_ADAPTER` 是评估器错误，不是有效测试的 UNKNOWN，也不是游戏 FAIL。全局桥接安全性不明时不会安装或执行它。旧的 saved-evidence recovery 仍要求旧协议批准，尚不支持 advisory 安全子计划恢复。

## 5. 新证据能力及边界

**原始源码**：原子明确声明 `evidence.kind=source`。judge 引用原始供审文件的 `path`、宿主提供的 `sha256` 和逐字 `quote`，宿主校验文件范围、原始快照、哈希及引文。生成桥接和未供审文件不能冒充源码。静态源码原子为 LOGIC、非运行时序；混合证据契约还须取得其运行证据。源码不能替代视觉、音频、实际速度或运行计时。

**直接打开文件**：场景设置 `transport=file`，宿主真实使用 file URI。没有 HTTP/资源回退，也不放宽浏览器文件安全；记录实际导航 URL、transport 和重载。默认仍为 HTTP。HTTP 启动成功不能证明 file:// 交付通过。

**rAF 状态**：场景显式列 `frame_state_paths`，例如 `["playerPosition", "cameraYaw"]`，与旧 `sample_interval_ms` 互斥。固定采集器仅在 hold/wait 内读取 `window.__arena_state` 下的数据属性；不执行 getter，不接受任意表达式，不包裹游戏 API。归档固定采集代码及哈希、逐帧页面时钟、可见性、实际间隔、截断和读取错误。

rAF 采集是一组宿主观察回调中的状态读取，不保证每个物理子步、所有游戏回调、回调间行为或完整视觉覆盖。视频仍仅归档，judge 不直接读取原始视频；音频证据尚未接入。已发现的帧违例可以作反例，PASS 仍要对照真正的契约范围和覆盖。
