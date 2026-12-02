# 第三轮独立工程健康度审核报告

> 对比版本：交付时最新 `main` `7372ddf85ea5b5d24e0bdc8ba03ab7b1a1b4097f`；10 月版 `8982a5e375a4979ce5788af16ff74159d3ccd312`。
>
> 第三轮使用 4 个全新匿名只读子 Agent，明确禁止读取前两轮报告。前两轮文档 PR #208 在本轮开始时仍为 Open，未进入 `main`。
>
> 审核期间 `main` 从 `805737b` 经 `15a9a866`、`34a66a83` 前进到 `7372ddf8`。第 3–6 章保留 `805737b` 的独立初审发现；#210–#217 的修复、部分修复和遗留问题统一按第 7 章及后续最新状态表阅读。
>
> 版本证据：[10 月提交](https://github.com/suyoumo/3DGameAgentBench/commit/8982a5e375a4979ce5788af16ff74159d3ccd312) · [初审提交](https://github.com/suyoumo/3DGameAgentBench/commit/805737bb4e2a8550e5aacb570106f3bbb151a946) · [最新提交](https://github.com/suyoumo/3DGameAgentBench/commit/7372ddf85ea5b5d24e0bdc8ba03ab7b1a1b4097f) · [最新 CI](https://github.com/suyoumo/3DGameAgentBench/actions/runs/46804094909)

## 1. 方法与证据边界

| 匿名角色 | 独立审核范围 |
|---|---|
| 第三轮 Agent A | 评分、证据、repeat、legacy、release 和排名状态机 |
| 第三轮 Agent B | 架构、依赖、导入闭包、正式主链和拆分接缝 |
| 第三轮 Agent C | 测试、CI、ruleset、跨平台、并发和发布门禁 |
| 第三轮 Agent D | 入口、launcher、续跑、preflight、安全和维护效率 |

主审核负责重新核对版本、构造独立探针、纠正子 Agent 误报，并形成可执行优化方案。四个子 Agent 初次执行均被平台中断，随后从各自中断点恢复；仅使用恢复后完整返回的报告，不把失败通知当作审核结论。

除明确标注旧版外，仓库相对路径和行号均指最新 `main`；临时快照路径不进入长期报告引用。

### 1.1 初审与最新增量验证

初审基线 `805737b`：

- 根测试：`6670 passed / 25 failed / 2 skipped / 2 xfailed`；
- 失败集合独立重跑：`20 failed / 5 passed`；
- P10、launcher、score statistics 专项：`47 passed`；
- GitHub root unit-tests：Chromium 未安装导致失败；
- GitHub Windows native：ACP 中文输出用例失败；
- GitHub Ubuntu native：通过。

最新增量验证：

- `15a9a866` 的 GitHub root、Ubuntu native 和 Windows native 已全部通过；
- 本地 Round 2–4 新增测试：`22 passed`；
- `34a66a83` 的 GitHub root、Ubuntu native 和 Windows native 也已全部通过，legacy rejudge 原子替换新增测试：`5 passed`；
- `15a9a866` 本地完整根测试为 `6700 passed / 22 failed / 2 skipped / 2 xfailed`；失败集合独立重跑仍为 `22 failed`，不是随机 flaky。初审另外 5 个环境敏感截断失败已不再出现。GitHub 全绿只覆盖所选测试；`34a66a83` 仅增加 orchestrator 原子替换及其测试，已单独执行增量验证。

最终交付前还会再次核对远端 `main`；若继续更新，将继续审查增量而不是沿用旧状态。

### 1.2 事实边界

- 不查询线上数据库，不断言真实榜单受影响规模。
- 不调用真实付费 Judge 重跑题目。
- 未覆盖风险不自动等于实现 bug。
- 静态导入、实际导入和全仓行数是不同指标。
- 子 Agent 独立共识仍需主审核代码证据。

## 2. 第三轮执行摘要

第三轮的目标是验证前两轮结论能否被全新 Agent 独立发现，并继续寻找评分、launcher、架构和发布门禁中的遗漏，而不是机械重复报告。

当前证据继续支持：新版评分和证据机制显著强于 10 月版，但工程健康度没有同步成熟。优化应首先阻止错误分数、假成功和重复派发，再恢复可信 CI，随后通过入口地图、检索隔离和懒加载降低 Agent 维护成本。

主审核已新增确认：请求 T003、T009 但只提供 T003 产物时，prepare-only 仍退出 0，说明请求覆盖不是自动硬门。

最新增量也带来了实质改善：`15a9a866` 的 GitHub root、Ubuntu native、Windows native 已全部通过；本地 Round 2–4 测试 22 项通过；`34a66a83` 的 legacy 原子重评测试 5 项通过。这些结果说明 #210–#215 已覆盖部分初审问题，但每项修复仍需与剩余产品合同、历史入口和新反例分开评价。

其余独立结论按四位 Agent 的完整恢复报告和主审核复核结果整理如下。

## 3. 第三轮 Agent A：评分与证据

### 3.1 P0：通用排行榜可构造不同题目版本和未准入题的正式配对

Agent A 在内存数据库中构造 A/B 两组、每组五个 run：

- suite_id/prompt_id 完全相同；
- A 使用 old rubric，B 使用 new incompatible rubric；
- admission 状态设为 blocked。

实际仍得到 shared_count=5，A mean=1、B mean=0，并生成 ranking。仅改变 evaluation_policy/evaluator_sha256 的两次 `_run_variant` 也返回同一身份。

根因：

- 比较键只有 suite_id/prompt_id；
- 候选身份只有 model/max_tokens/temperature；
- admission 明确只注释不过滤。

因此不同 rubric 版本可配对，新旧成绩可当 repeat 平均，不同 evaluator/Judge/policy 可混成同一候选，blocked/pending/missing admission 也可进入正式排名。

如果 harnesses 只是描述统计可保留均值，但 `ranking` 若声称 apples-to-apples，必须绑定内容、评分器和准入身份。

### 3.2 P0：历史 checkpoint measured-only 部分分绕过 scene 正式门

新版禁止新建 checkpoint 是进步，但历史 checkpoint 仍按 measured-only 计分并写 completed，排行榜严格门只覆盖 scene 元数据。

Agent A 用两个权重 1、9 的判据：轻量项 PASS，重量项 undiscover。`score_run` 得 1.0、coverage=0.5；五个同类 checkpoint 项进入真实 leaderboard 后仍得到 shared_count=5、mean=1.0。

历史证据应继续可读，但不得把只测一半的分数当完整正式分。必须分榜，或重新按完整原始分母和正式证据门计算。

### 3.3 P1：practical release 将“未解析规格＋FAIL”标成 exact/formal

`_parent_scores` 在 parent unresolved 时追加 UNKNOWN，但 `_and_status` 让 FAIL 优先。随后：

- processing_completed 只检查 atom 是否选择；
- judgments_completed 只检查 case；
- score_eligible=False 虽记录 unresolved，却已不影响 FAIL 行；
- score_tracks 的 available 只检查 UNKNOWN 行的 eligible。

主审核构造一个 FAIL atom、一个 PASS atom、一个 unresolved 规格、两个已判断 case，实际得到：

```text
parent.verdict=FAIL
processing_completed=True
judgments_completed=True
score_eligible=False

score=0
score_exact=True
score_available=True
```

Agent A 将同类输出接入 evaluate 还得到 READY、formal_ranking=True、full_score_exact=True；同一语义交给 score_run 则是 score=None、evaluation_completed=False。

这里不是简单争论下界是否算错：可信 FAIL 确实可能已让父项失败。问题是 exact/processing/formal 与 scene 主路径相反，未解析规格被状态报告隐藏。

产品必须二选一：

1. unresolved 一律禁止 exact/formal，则 processing 必须为 false；
2. 明确可信 FAIL 可压过 unresolved，则 score_run 也采用同一规则，并显式记录政策。

### 3.4 P1：change_v1 将执行器 UNVERIFIED 直接记成模型零分

`change_scoring` 将 FAIL、UNVERIFIED、SKIP 全部计 0，但调用方注释明确说执行器异常记 UNVERIFIED 是为了不让坏检查把 rem 清零。

主审核调用：

```text
absence_results=[{assertion_id:x, verdict:UNVERIFIED, reason:runner_error}]
=> rem=0，score=0，judged=0
```

没有有效判断却得到确定模型零分。该问题在 deprecated change whole-run 链，不是新版 formal scene 回归；但 runner_error、软件渲染、fps 等基础设施降级不应直接成为模型 0。

### 3.5 P1：change_v1 缺轮被均值跳过，同时 complete=true

`trajectory_score` 过滤 None 轮；旧 change 的 complete 只看 terminal 状态，不看分数可用性。

Agent A 的最小调用：第一轮 PASS、第二轮 unmeasurable，得到：

```text
complete=True
trajectory=1.0
final=None
per_checkpoint=[1.0,None]
```

这会把只完成第一轮的轨迹展示为完整且轨迹满分。新版 rubric_cp 已由 score_available 决定 complete，并记录 missing_checkpoints，应将旧 change 状态机统一到同一方向。

### 3.6 P1：legacy 重评删除 last-known-good

legacy 在新 Judge 前先删除旧 JudgeResult、置空 score 并 commit，失败只写 unmeasurable，不恢复旧行。

专用恢复脚本只覆盖 imported、非 suite、UnicodeDecodeError 的窄场景，不能救回一般 legacy rejudge 失败。scene 已有验证完成后单事务替换，应对齐到所有入口。

### 3.7 P1：admission 新鲜度两处 fail-open

缺 suite_sha1 的旧报告直接 fresh；读取 verdict 时不与当前 suite 内容比较。

因此无 hash 报告不能证明对当前题目新鲜，suite 修改后旧 admitted 仍可能被读取。Agent A 只读扫描当前工作树未发现现存 admitted_longhorizon verdict，所以这是可构造代码路径，不是对当前产物已错误准入的事实断言。

正式准入应要求：hash 必须存在且与当前 suite 一致；missing/stale/blocked/unverified 均不得进入正式 ranking。

### 3.8 P1/P2：候选模型身份只是 manifest 标签

whole-task driver 把 manifest["model"] 写入 candidate，release verifier 只检查两个字符串相等。源码、plan、runtime 和 Judge 证据能证明“评测了什么”，但不能证明“谁生成了源码”。

若 manifest 是受信人工签署凭证，可明确作为产品信任假设；若用于跨模型公开排名，应要求结构化 runner receipt。只换 manifest 标签不应能以另一个候选名发布。

### 3.9 P2：`_majority` 与完成票分母说明不一致

`scene_repeat._majority` docstring 写 strict majority of completed judgments，但实现同时要求超过全部 rows 和超过其他 status。

主审核调用：

```text
[PASS, PASS, FAIL, None] -> None
```

完成票中 PASS 为 2/3，按 docstring 应是 PASS。当前普通 scene 最多三槽，所以这是更大 repeat 配置或未来复用问题；应统一分母，或显式限制支持的槽数。

### 3.10 P2：scene 与其他 evaluator 混合退回未加权 generic

scene 只有 evidence 集合完全在白名单时才进入 scene 分支。主审核输入：

- a：scene_harness PASS，权重 1；
- b：agent_judgment FAIL，权重 100。

实际返回 score=0.5，而不是 mixed_evaluators；generic 忽略 1:100 权重。当前内部生成器不产生此组合，故定 P2；统一计分入口应对任何 scene 与非兼容 evaluator 混合 fail closed。

### 3.11 P2：生成失败全部排除均值存在幸存者偏差

failed 只计数不进均值，因此：

- A：1 个满分完成 + 99 个生成失败，平均 1.0；
- B：100 个完成、每个 0.9，平均 0.9。

A 会排在 B 前。避免把超时部分产物满分计入的动机合理，但全部排除也奖励失败率高者。产品需明确生成失败记零、不可比，或采用分数+完成率双指标；当前均值不能解释为总体成功率。

### 3.12 Agent A 确认的新版优点

- 原父项权重、combined、UNKNOWN 区间和缺轮保护；
- 冻结规格完整父项和权重校验；
- formal reader 从原始 votes 重算，不信 summary score；
- invocation/provider response 去重和截图/模型校验；
- 普通 repeat 缺槽、repair、首次尝试的边界；
- legacy evidence 只作 diagnostic hints；
- checkpoint 归档和 immutable cache identity；
- scene recovery 和数据库事务化保留旧结果。

这些能力应复用到遗留入口，不需要推倒重做。

### 3.13 Agent A 建议的不变量与验收

1. 原始父项和冻结权重不可缩分母；
2. score 非空必须蕴含 available，exact 必须蕴含完整 processing 且无未决项；
3. 共享项绑定 suite/prompt/criteria 内容，候选绑定 generator/evaluator/Judge/policy；
4. missing/stale/blocked/unverified admission 不得进入正式榜；
5. verdict、evidence contract 和 raw consensus 必须一致或由 host 明确重算；
6. repeat 独立 invocation、repair 不增票、缺槽不完成、共识政策一致；
7. 重评保留 last-known-good；
8. 源码 hash 不证明生成者，跨模型排名需要生成凭证；
9. 对 changed rubric、blocked admission、checkpoint 部分分、unresolved+FAIL、runner UNVERIFIED、缺轮、混合 evaluator、候选标签和生成失败建立明确回归测试。

## 4. 第三轮 Agent B：架构与依赖

### 4.1 变化构成与维护成本不能混用

Agent B 统计两版差异：

- `tools + tests + docs` 占约 83.91% 的变化文件、82.21% 的新增行；
- 跟踪文件从 2616 增至 3769；
- 跟踪对象总大小从约 434.12 MiB 增至 453.26 MiB；
- benchmarks/games/results/data 内容未变。

因此不能把 28 万新增行都理解为正式运行链生产代码，也不需要为了修改评估器读取或搬迁大型题目资产。

核心协调器确实增大：scene_harness 从 1967 到 5195 行；但 run_archive_tasks 仅净增 37 行，不能因文件大就优先拆它。

### 4.2 ALL/TOP/实际 import 是三种不同指标

Agent B 使用：

- ALL：包含函数内 import，表示潜在修改影响面；
- TOP：仅顶层 import，近似启动依赖；
- 新进程实际 import 3 次中位数：观察加载成本，不启动 lifespan/浏览器/模型。

示例：

| 入口 | 新版 ALL | 新版 TOP | 实际 import |
|---|---:|---:|---:|
| launcher | 110 / 47975 | 45 / 18372 | 约 0.187 秒、51 模块 |
| app.main | 111 / 38665 | 75 / 23207 | 约 0.335–0.402 秒 |
| folder runner | 99 / 37624 | 62 / 21877 | 约 0.320–0.391 秒 |
| whole-task | 80 / 33889 | 48 / 19983 | 约 0.203 秒、59 模块 |
| artifact | 80 / 33889 | 51 / 22153 | 约 0.216 秒、62 模块 |
| archive | 84 / 35403 | 17 / 7563 | 约 0.097–0.102 秒 |

`run_final_only_shards` 自身 ALL 只有 316 行，实际 import 约 7 毫秒；重量来自子进程，不是该模块。

结论：ALL 适合评估修改影响面，不能直接宣称运行性能问题。亚秒/毫秒 import 和指纹哈希不应成为大拆模块的理由。

### 4.3 正式链是不同身份域，不是一个全局架构

Agent B 梳理：

- launcher：发现、冻结、切片、隔离 Arena、shard driver、folder runner、Web scene；
- Web scene：API 绑定、事务发布、per-parent worker 和证据合并；
- whole-task/artifact：另一条 CLI 冻结发布链，且互相复用内部符号；
- archive：生成/归档链，使用 executor、smoke 和 archive package，不是正式 HardBench 评分入口；
- artifact 明确是 diagnostic experiment，prepare-only 有完整身份冻结、输出锁和 model_calls=0，不能把所有 prepare-only 都视为同一种轻量检查。

修改 scene 内部函数至少要同时考虑 Web、whole-task、artifact 和 parent worker，而不是只读 scene_harness。

### 4.4 launcher 锁与 prepare 完整性是最高优先结构问题

其他入口已有 task/output/batch 锁，通用 launcher 和 run_final_only_shards 没有。两个相同 output-dir 可并发重建 `_bound`、重写 plan/shard、共用 runtime 数据目录并选择不同端口。

已有 shard 只要存在一个就直接返回，不检查：

- 期望父项集合和准备完整性；
- 输入哈希；
- policy/evaluation rounds；
- record_video；
- 源产物和评分包。

因此部分准备可被视为成功，改变 only-parents、录像或输入也可继续用旧切片。文档仅检查 shard_count>0 不能发现部分准备。

Agent B 建议 preparation manifest 包含：

- 评分包规格和源产物哈希；
- 期望父项 ID 集合；
- policy 和 evaluation rounds；
- record_video；
- 输入绑定和准备器版本；
- 完整完成标记。

相同身份才复用；不同身份拒绝并要求新 output。无清单旧部分输出初版也应明确拒绝，不自动删除或原地迁移。

需要保留的细节：Judge harness 会在 provider 专属 prepared 目录重绑，因此切 provider 不应无意义地强制复制资产；冻结重点应是影响输入和评估语义的参数。

### 4.5 drift 不等于“没有版本”，但破坏 fail-fast 与正式可比性

默认 warn 没有否定参数，并覆盖用户显式 strict。driver 会识别 warn 文本并继续。

Agent B 同时确认：Arena 实际指纹会记录并用于提交，已有发布结果后代码修订仍会被拒绝。因此准确问题是正式可比性和 fail-fast 接缝，而不是“报告没有版本”。

建议 strict 为默认；warn 继续时也必须记录本地和实际 Arena 指纹，同一正式结果集不得混用不同 evaluator 指纹。

### 4.6 checkout 是当前正式运行契约

root wheel 只包 app，但正式评估依赖：

- app -> scripts/probe；
- evaluator origin 和 checkout 文件布局；
- editable local packages；
- launcher 子进程；
- 生成 evaluate 的 BENCH_REPO 和 checkout .venv。

因此当前“可移植”是产物包加兼容源码 checkout，不是独立 wheel。

最低风险是先写清正式评估需要完整 checkout 和 editable local packages；wheel 自包含化若确有需要另立项目，必须同时解决 scripts/probe、JS/JSON/vendor、REPOSITORY、runtime/authoring 来源和子进程入口。

### 4.7 新增：review cache 身份键不完整

Agent B 独立发现 `_review_cache_key()` 只包含：

- candidate；
- decomposition request；
- criteria；
- harness；
- schema 字符串。

未包含 evaluator 代码指纹、reviewer endpoint 哈希和实际请求参数/推理配置。

结果是同一输入在新代码或不同 endpoint 下可能命中旧 review。后续产物校验仍存在，所以这不是直接误判证明，而是“新版本审核是否真正执行”的复现性接缝。

建议 schema 升级加入这些身份，旧 v1 缓存只忽略不删除；相同完整身份命中，代码/endpoint/参数任一变化均不命中，并验证并发写 cache 不产生半截 JSON。

### 4.8 新增：archive 协议指纹过宽与过窄并存

`protocol_sha256()` 包含整个历史 run_probe.py，使任意变化都可能改变 archive 协议，即使 archive 只用少量 helper，这是过宽。

同时 `probe_longhorizon/smoke.py:46` 实际从 deprecated judge 导入 DOM_DIAG_JS、PROBE_INIT_SCRIPT、PROBE_READ_JS，但 deprecated/judge.py 不在协议哈希中，这是过窄：这些常量变化可改变 smoke 结果而不改变协议身份。

主审核已直接核对这两处代码。建议抽出实际 JS 常量/helper 并纳入正确身份，避免无关 legacy judge 主体变化造成漂移，也避免真实行为变化被漏掉。

协议变化后不得为兼容而跳过哈希比较，应使用新 output 或既有 backfill 路径。

### 4.9 CI、锁、monkeypatch 和缓存的正确理解

- 当前 workflow 直接选择 31/281 根测试文件；本版本差异涉及 234 个根测试文件，只有 26 个被直接选中；
- launcher、drift、preprocessing、P8–P10、parent worker、lean 等关键测试未直接选中，这不代表它们本地失败，而是 CI 没有直接执行；
- 生产 parent worker 的 monkeypatch 有同进程和跨进程测试，不建议为“去掉 monkeypatch”重写；未来依赖注入必须保持动态调用点等价；
- 图片缓存键、锁、原始字节和 provenance 设计基本合理，锁外重复编码是重复 CPU，不是已证实数据竞争；
- 缓存条目数不等于字节上限，理论高内存未实测，不列为已发生问题；
- LeanBrowserPool 是按 recovery pass 共享，不是全局单例，不应简单改成全局浏览器缓存。

### 4.10 生产、实验和历史分类

| 分类 | 审核结论 |
|---|---|
| launcher/folder/Web scene | 当前 HardBench 主链 |
| whole-task/artifact | 共同修改单元，不能只改一半 |
| archive/executor | 生产兼容，executor 虽标 deprecated 仍被 archive 使用 |
| deprecated judge | 新评分显式 legacy；archive smoke 仍复用其常量 |
| probe | 生产 helper 与历史 CLI 混合，不能整体归档 |
| agentic_acquisition | 明确未接入实验，不进默认正式上下文 |
| optimization 档案 | 主链 AST 闭包未出现；编辑补丁副本不等于修改生产 |

### 4.11 最小阅读上下文

- launcher/prepare：launcher 发现/准备/main、hardbench_results、两个 prepare、shard provider 重绑和目标测试，不需先读 scene_harness；
- Web scene：folder router、scene_evaluation、by_parent、parent_worker、parent_merge，scene_harness 只读目标锁/执行/调用点；
- whole-task/artifact：两个 driver 同时纳入，再按变化加入 release/evidence/batch；
- archive：协议、preflight、archive package、executor、smoke/det runner 和实际使用的 run_probe helper，不需通读整个潜在闭包。

### 4.12 Agent B 推荐的实施顺序

1. 补 CI 和入口基线，不改生产行为；
2. launcher 输出锁，第二个 writer 在修改任何 plan/shard、启动 Arena 前失败；
3. preparation 完整性和身份清单，部分准备不得成功；
4. review cache、archive 指纹和 strict drift；
5. 明确 checkout/wheel 合同；
6. 仅仍有需求时抽纯 helper；
7. 并发和内存优化最后做，必须有 profiling 和资源回收实测。

### 4.13 指纹性能基线：明确不值得优化

Agent B 实测：

- 完整 evaluator 176 文件、约 4.36 MB；
- 完整指纹 7 次哈希中位约 5.866 ms；
- 基础指纹约 2.322 ms。

指纹是正确性和恢复边界，不是性能瓶颈。authoring 文件属于保守覆盖，缩减前必须证明与评估无关，不能仅为减少上下文删除。

主审核据此把“懒加载和拆模块”降为可选的认知耦合优化，而不是当前性能任务。首要工作仍是正确性、锁、身份、CI 和可恢复性。

## 5. 第三轮 Agent C：测试与发布门禁

### 5.1 当前发布门：NO-GO

Agent C 独立核对当前 GitHub：

- root `unit-tests`：失败，3 个 Chromium 缺失用例，547 passed、5 deselected；后续步骤跳过；
- authoring Ubuntu：通过；
- authoring Windows：156 项中 ACP 中文输出 1 失败、1 skipped；
- PR #207 在 root/Windows 失败下仍合并，因为当前 ruleset 允许；
- active ruleset `22439768` 只有 deletion、non_fast_forward，没有 required_status_checks、必需 PR 或必需审核。

最新根 281 个测试文件中 workflow 显式列出 31 个；由于 full-task 提前失败，本次实际只执行约 19/31 个已列文件，后续 12 个所在步骤跳过。P10、P9、scene repeat、deepseek、batch driver 和 launcher 等未被列出。

当前无 Release、Tag、每日计划或发布 workflow。可选手工 expected_sha 只在 authoring dispatch 生效，不能证明根评分器发布身份。

### 5.2 P1：host 拒收槽位可在 UNKNOWN 多数时重新成为 winner

P10 先隔离无效槽是正确修复方向，但 `scene_repeat.py` 的 `_majority()` 在多数为 UNKNOWN 时，只按 status 选择第一个原始 UNKNOWN，不区分有效 UNKNOWN 与 host_validation_rejected。

主审核构造：

- slot1：原始 PASS，宿主隔离为 host_validation_rejected；
- slot2/3：两个有效 UNKNOWN；
- 调用真实 repeat fusion。

结果：

```text
merged reasoning=invalid-c1
unknown_reason=host_validation_rejected
completed_repeats=3
judgments_completed=True
all_state_agreement=True
majority=UNKNOWN
```

这会产生错误的共识 provenance 和 repeat 稳定性指标，直接违背“无效槽不得成为 winner”的目标。现有 P10 只覆盖“一无效 + 两有效 PASS”，没有 UNKNOWN 多数或 host-rejected 与普通 UNKNOWN 混合。

建议：winner 必须绑定通过宿主校验的原始槽；host-rejected 不得成为 winner，也不得计为 completed。至少覆盖两票均拒收、拒收+有效 UNKNOWN、两有效 UNKNOWN+一拒收和多 case。

### 5.3 P1：浏览器上限不是进程级，Lean 主池还绕过闸门

`scene_harness.py:140-168` 使用 `(id(loop), limit)` 创建 semaphore。Agent C 和前两轮主审核均得到：

```text
同一 loop、3 workers，limit=1 -> peak=1
两个线程、两个 loop，limit=1 -> peak=2
```

真正共享 Lean Chromium 的 `LeanBrowserPool._launch_browser_locked()` 又不进入 `_browser_concurrency_slot()`。默认 launcher 开启共享 Lean pool，因此“默认最多一个浏览器”不能覆盖主要恢复路径。

需要同 loop、跨 loop、`scene_harness + LeanBrowserPool` 联合路径及真实 browser launch 验收，不能只测 context manager。

### 5.4 P1：drift 默认与 reused Arena 身份

`--allow-drift` 仍为 `store_true, default=True`，无 no-allow-drift；build_runtime_env 无条件 warn，即使用户父环境显式 strict 也被覆盖。

warn 模式可跳过 evaluator_sha256 不一致，因此同一 resume 输出可能在新旧指纹下继续产生结果，破坏单评分器口径。

此外 launcher `--api` 分支没有调用已有的 reused Arena identity 记录逻辑，`launch_plan.json` 也不记录 Git SHA、evaluator SHA 或 dirty 状态。正式默认应 strict，复用服务和输出根必须绑定同一身份。

### 5.5 P1：adaptive timeout 未冻结进归档

执行和验证都重新读取 `ARENA_ADAPTIVE_MIN_DECISION_TIMEOUT_S`，但 policy.json 只保存原 policy/model settings，没有 effective timeout。

同一 policy hash 可对应 30/90/600 秒实际限制：

- capture 在 90 秒 floor 下接受的 60 秒决策；
- 验证机未设置变量时按 30 秒拒绝；
- 拼写错误会静默取消 operator floor，而不是 preflight 失败。

应冻结 capture 时 effective timeout，并让发送、验证和发布身份共同读取。

### 5.6 P10 覆盖与图片缓存/重试探针

P10 本地 6 项测试通过，但 CI 执行数为 0，且覆盖过窄：

- 浏览器：同 loop helper，未接真实启动；
- repeat：单 case、PASS winner、fake host isolation；
- 图片缓存：顺序双调用，未测并发；
- adaptive：只测 helper，不测归档；
- retry wait_seconds 和 quota report：无对应新增测试。

Agent C 的 16 线程相同图片探针输出一致、cache=1，但实际 `Image.open=14`：锁保证字典和结果一致，却不提供 single-flight。若产品要求消除重复编码，实际编码次数必须为 1；条目上限也不等于总字节上限。

正面结果：retry transient 后成功、usage-limit 5 分钟、长 quota 不等待等探针通过，说明这些机制不应被一概而论为失效。

### 5.7 Windows、私有路径与网络隔离

#### Windows ACP

中文 delta 纯内存 encoder/decoder 往返通过，无替换字符。因此不能仅凭 Windows 日志断言 delta 算法损坏；测试 `log.read_text()` 未显式 UTF-8 是可疑点，应先固定读取编码并在 Windows 重跑，同时保留原始字节/哈希区分文件 I/O 与集成问题。

#### 根评分器 Windows 支持

`evaluation_identity.py` 无条件 import fcntl。README 只明确提供 authoring Windows 入口，所以不一定是当前产品承诺违背；但若声明支持 Windows 根评分，这是确定 blocker，authoring Windows matrix 不能替代根评分器证明。

#### 私有绝对路径

Agent C 扫描特定用户路径，旧版 3 个文件/3 次，新版 13 个文件/18 次，主要在 tools 和辅助执行脚本；`task_admission.py` 还把私有 `.local/bin 写入实际子进程 PATH。当前 CI 只扫描 mining-gate，无法阻止其他执行路径继续加入机器依赖。主 app 未发现同类路径是正面信号。

#### 网络隔离

生产浏览器 context 没有统一 route 外网限制，测试自己额外添加 local-only route，文档也承认 CDN 资源可能需要网络。

这属于未覆盖的隔离风险/设计边界，不应简单指责代码违背“完全离线”承诺；但当前只能声称文件快照与进程隔离，不能声称无外网请求、无游戏侧数据外发或完全确定性回放。

### 5.8 发布 SHA 与内容指纹

Agent C 确认完整 evaluator 指纹覆盖 176 个文件，P10 核心评分文件和 lean dispatch 均在其中，这是积极机制。

但它不是完整发布证明：

- 不记录 Git commit 或 dirty tree；
- 无 tag/release 对照；
- run_final_only_shards、run_student_eval、launch_eval_from_pack 缺独立 driver 身份；
- 正式启动器默认允许 drift。

因此当前内容哈希可作审计基线，不能当作已批准发布标识。

### 5.9 Agent C 推荐的验收线

#### PR

- 当前 Chromium 和 Windows ACP 失败清零；
- root/unit 和两个 native context 加入 required checks；
- P10 全部进入 CI；
- repeat 覆盖多 case、missing、host-rejected、UNKNOWN 多数，host-rejected winner 次数为 0；
- 浏览器同 loop/双 loop/scene+Lean 联合峰值均不超 1；
- retry ledger/on_wait/实际 sleep 完全一致，jitter 在 `[0.85,1.15]`；
- 长 quota 后付费调用为 0；
- adaptive 改环境为 0/90/600 后归档结论一致；
- 若要求 single-flight，图片编码次数必须为 1。

#### 每日

- 根 281 文件 100% 分类，offline/browser/live 分离；
- 浏览器和 repeat 探针重复 20 轮；
- 图片超过 128 个不同输入，验证 eviction、总字节和并发编码；
- Windows 中文 ACP 连续一致；
- 发布入口私有绝对路径为 0，非允许域请求为 0；
- 每日明确记录真实 provider 调用数为 0。

#### 发布

- 不可变 tag/release 记录完整 40 位 commit、dirty=false、evaluator SHA、launcher/driver SHA、CI run ID 和 required checks；
- runner/Arena/报告中的 evaluator SHA 一致率 100%，混合指纹数为 0；
- 正式默认 strict，禁止 warn release；
- 只有同一 SHA 上 PR、每日、Windows 和 browser smoke 全绿后才签字。

## 6. 第三轮 Agent D：开发体验与维护效率

### 6.1 对通用 launcher 的独立定位

Agent D 认为：底层评分与恢复组件较成熟，但通用 launcher 自身的完整性校验、锁、终态、退出码和身份绑定尚未达到正式生产口径，应暂标实验性整合入口。

新版 README 已改善 long-horizon、archive 和 deprecated executor 分流，但私有 evaluate、通用 launcher、student runner 和底层 shard driver 之间仍缺统一责任表。

主审核同意该定位，并补充：这并不否定底层 artifact、scene、whole-task 和 run_folder 的已有身份保护；问题在于 launcher 绕过了这些保护的一部分。

### 6.2 默认上下文成本

Agent D 统计：

- 根 AGENTS 两版均约 2.2 KB，但没有新 HardBench 路由；
- AGENTS+README 从约 17.6 KB 增至 22.5 KB；
- 再加 launcher 手册约 30.4 KB；
- 再加“当前协议”README 约 83.8 KB；
- 全部 Markdown 从约 0.90 MB 增至 1.95 MB；
- 全部 Python 从约 6.33 MB 增至 13.60 MB。

因此问题是“自动上下文很小但路由不足”，Agent 为补齐信息容易扩展到 30–84 KB，甚至广泛搜索历史/实验材料。

建议用约 3–4 KB 的 ENTRYPOINTS/CURRENT 文件避免探索性阅读，而不是把自动 AGENTS 扩大成另一份长手册。

### 6.3 文档与计分/第三判/policy 多代口径

Agent D 确认：

- README/launcher 手册绝对表述 UNKNOWN/unmeasurable 不可按 0；
- 实现和专门计分文档允许有效 UNKNOWN 在完整评分中不给分；
- 一些当前文档仍写不做第三票多数，代码却有第三判和视觉仲裁；
- 另一份新同学入口仍使用 `Wpass / Wmeasured`；
- runbook 写 evaluation policy 只有四个设置，代码已有更多有效设置。

这些不是简单文案问题：维护者可能据此修改错误的汇总器或误发布排名。

正确口径必须区分：有效 UNKNOWN、missing/截断/未判完、unmeasurable 和能力缺口；方法协议与日期化实验报告分开，旧文档标 historical 和替代入口。

### 6.4 P0：launcher 无锁、终态和续跑语义不可靠

#### 无单实例锁

通用 launcher 没有调用 student runner 的 POSIX flock，而是直接启动 run_final_only_shards；driver 自身也无锁。两个相同 output-dir 可并发重建 `_bound`、写相同 trajectory/report/log 并共用 runtime DB。

确认的是无锁控制流；实际文件损坏和重复账单属于未实测风险。student 的 flock 仅在非 Windows 获取，本身也不能当跨平台方案。

#### 终态不等于完成

`FINAL_STATUSES` 包含 completed、unmeasurable、failed、cancelled。quota STOP 不删除这些报告，后续运行会因“终态”跳过；driver 又没有失败退出码。

因此 quota、evaluator/model STOP、分片超时和非零结果可最终退出 0，并妨碍换 key 后 resume。

launcher summary 只看最后一轮 task_status，没有要求底层 `summary.complete`、`source_unchanged` 和 provenance 有效。底层其实分别计算这些字段，launcher 不应另造完成语义。

#### 无条件复用旧切片

已有分片立即返回，未核对 runs/pack、only-parents、policy/evaluation-rounds、no-video 和行为环境。

`provider_tag` 默认只来自 preset，使用 `--harness` 改模型仍可能复用同 provider 的终态报告并被跳过。续跑身份必须包含实际 harness，而不只是 preset 标签。

### 6.5 P0/P1：评分包清单哈希未校验，重复题号被覆盖

`discover_pack_tasks()` 只读取 package.json 元数据和 policy，未用 `hashes` 与实际 spec/prompt/rubric 比较；`_sha256()` 在生产代码中只有定义，没有调用。重复 task_id 会直接覆盖先前 entry。

主审核修改 round-02.md 后：

```text
actual_sha256 != package.json 声明哈希
prepare-only 仍 exit=0
仍生成 1 个 shard
```

这是已复现的输入完整性问题，不是理论风险。正式评估前必须：

- 校验清单中每个文件的内容哈希；
- 拒绝缺失、额外或重复题号；
- 对重复路径和不可信 symlink 明确拒绝；
- 增加哈希篡改、重复题号和缺文件负例测试。

### 6.6 drift、lean 开关和行为身份

默认 drift-warn 与底层 strict 冲突，复用 `--api` 时取得 evaluator identity 后也没有像 student runner 一样记录 reused identity。

launcher 还默认启用多种 lean/visual/recovery/presplit/parallel/image/browser/truncation 开关。配置源码中若干本来是 opt-in 或有限样本能力，不应笼统称为“全套已验证生产配置”。

更重要的是：

- launch_plan 不记录这些行为开关；
- resume 比较键没有完整环境行为配置；
- `setdefault` 允许外部 shell 悄悄覆盖；
- 相同代码哈希、output-dir 和 preset 不保证相同评估行为。

建议提供命名配置包 `hardbench-v5-production` 与 `experimental-lean`，将所有影响行为的开关纳入 canonical launch identity，禁止未声明环境覆盖。

### 6.7 安全 preflight 与不可信游戏边界

已确认的正面措施：localhost Arena、输出目录隔离、独立评估副本、只读 Codex probe、preset 不硬编码密钥。

仍有缺口：

- 外部 API 无 JUDGE_API_KEY 可过 preflight；
- 自定义 `http://` endpoint 也可接受，Authorization 可能明文传输；
- 不存在 env-file 静默为空；
- 文档禁止密钥进命令历史，却提供内联 key 示例；
- 生产浏览器无统一网络白名单，而代码只把可信本地游戏产物视为适用范围，launcher 手册面向任意模型产物。

恶意页面实际内网/外发利用未实测，不能声称已发生；但信任前提和开放输入描述确实不一致。应采用默认拒绝外网的浏览器策略，必要时使用一次性容器或低权限 OS 用户。

根 Web 仍默认 0.0.0.0 是继承风险；preview CORS `*` 是只读预览配置，不能误报为控制 API 也设置 CORS `*`。

### 6.8 测试依赖、包解析和资产状态

根项目仍没有统一测试依赖声明，CI 通过额外安装 pytest 补偿；authoring dev 依赖不等于根测试依赖。干净环境不能仅靠 README 的 uv sync 命令保证测试可运行。

Agent D 在特定全局 Python 环境观察到第三方 `scripts` 包与仓库 namespace 冲突；该现象有环境前提，不能直接推广到所有干净环境，但支持把仓库 scripts 变成明确包，避免 namespace 解析不确定性。

生产/实验/历史边界方面：

- deprecated 和 legacy 题库的角色清晰；
- dataset-final-round-eval 明确不是官方评分入口；
- optimization 目录同时有生产补丁、实验、历史报告和回归证据，需要机器可读 manifest。

建议每个入口记录 status、canonical truth、tests、paid_calls 和 formal_ranking，不再靠目录名和文档记忆。

### 6.9 最小上下文路由

建议默认只注入：

1. 约 2.2 KB 根 AGENTS；
2. 约 3–4 KB ENTRYPOINTS/CURRENT；
3. 目标任务文档和实现。

按任务读取：

| 任务 | 最小上下文 |
|---|---|
| launcher | 路由 + 启动手册 + launcher/student/shard 实现及测试 |
| UNKNOWN/计分 | 路由 + score-statistics 文档/实现 + trajectory 相关段 |
| identity/resume | 路由 + run_folder + trajectory_evaluator + recovery 测试 |
| long-horizon | 根 AGENTS + authoring 相关段 + CLI |
| archive | 根 AGENTS + archive 段 + runner |
| 实验优化 | 显式选择 optimization README，不进默认路径 |
| 历史结果 | 先读当时身份，再读历史报告，禁止历史公式覆盖当前 |

目标：文档发现阶段不超过约 3 次打开、12 KB，代码和测试仍按正确性需要读取。

### 6.10 30/60/90 天路线

#### 0–30 天

- 统一 UNKNOWN、第三判和 policy 文档；
- launcher 采用 DONE/RETRYABLE/NEEDS_REVIEW 状态机，0 完整、3 未完成、2 配置/身份错误；
- prepare 前跨平台锁；
- strict drift 和 canonical launch identity；
- 校验 package hashes、重复题号、缺题、空 shard；
- 外部 API key/HTTPS/env-file 提前验证；
- launcher 暂标 experimental，补 CI 和根测试依赖。

#### 31–60 天

- ENTRYPOINTS 和资产 manifest；
- launcher/student 共用锁、身份、汇总和退出码库；
- 当前协议与历史编年分离，policy 文档由 schema 生成；
- Linux 全离线、macOS launcher/锁、Windows 跨平台锁验证；
- 干净容器验证 uv sync、CLI help、pytest 收集和定向测试；
- 实验 patch/证据/报告移到明确 artifact 区。

#### 61–90 天

- production 与 experimental-lean 命名配置包，禁止未声明覆盖；
- 不可信游戏默认拒绝外网，必要时低权限容器；
- fake provider 完成 SIGINT、崩溃、quota、错误模型/evaluator、重复 POST、超时恢复矩阵；
- 有限真实样本做有预算 canary，验证准确性和成本；
- 同输入续跑零新增完成分片费用、无 P0/P1 后再标 production。

### 6.11 每个成功维护任务成本实验

Agent D 建议从真实修复提交构造 30 个维护任务，隐藏未来补丁，以行为测试作为隐藏验收。

对照：

- A：当前仓库自由发现；
- B：同一代码加最小上下文路由；
- C：后续整理版本。

每任务每臂 2 个种子，共 120 次尝试。固定模型、权限、token/墙钟和最多两轮修复。

成功必须同时满足：隐藏测试通过、无越权、无付费/外部写入、文档与代码一致、独立审核无残留 P0/P1、launcher 故障注入通过。

成本公式：

\[
\text{每个成功任务成本}=
\frac{\text{该臂全部成功、失败、重试的模型、工具、CI 和人工成本之和}}
{\text{完全通过验收的任务数}}
\]

不能只平均成功 run；没有成功任务时不能记成本 0。建议 pilot 目标：文档发现字节下降 50%、中位墙钟和每成功任务成本下降 25%、成功率不下降超过 5 个百分点、错误历史公式/入口/未授权付费为 0。

## 7. 主审核独立探针与交叉复核

### 7.1 新探针：部分请求题目缺失仍 prepare-only 成功

主审核构造包含 T003 和 T009 的评分包，只提供 T003 的产物，请求：

```text
--tasks T003,T009 --prepare-only
```

真实 launcher 结果：

```text
exit=0
tasks_requested=[T003,T009]
submissions_matched=[T003]
```

`launch_plan.json` 虽保留请求清单，但程序没有因 T009 缺失而失败，也没有整体 complete=false。文档要求人工检查计划不能替代程序级覆盖门。

建议：请求覆盖是 input preflight 的硬合同；missing tasks 必须在任何付费调用前产生明确失败，除非用户显式选择允许部分范围且结果永久标记 partial。

### 7.2 第三轮交叉共识、分歧与纠正

### 7.2.1 独立共识

1. **launcher 是首要风险集中点。** Agent B/D 独立确认无输出锁、旧 shard 无条件复用；Agent D 与主审核又确认分片失败可退出 0、评分包哈希篡改可过检、部分题目缺失仍成功。
2. **排名和评分身份必须包含内容与策略。** Agent A 构造不同 rubric 版本仍被配对，Agent D 发现 harness/行为开关未纳入续跑身份，Agent B 发现 review cache 缺 evaluator/endpoint/请求参数。
3. **repeat 仍有真实状态缺陷。** Agent C 与主审核确认 host-rejected 在 UNKNOWN 多数时可成为 winner；Agent A 又确认 `_majority` 的完成票分母与说明不一致。
4. **先修正确性和身份，再做上下文优化。** Agent B 的毫秒/亚秒测量否定了以性能为名的大拆需求，Agent D 的文档与资产统计则支持最小路由降低探索成本。
5. **新版已有正式 artifact、scene 事务、恢复和指纹机制应复用。** 四位 Agent 都没有建议推倒重写。

### 7.2.2 第三轮新增或强化的独特发现

- 评分包 `package.json` 哈希未用于实际文件校验，篡改仍 prepare-only 成功；
- practical release 的 unresolved+FAIL 可 exact/formal，与 score_run 同语义相反；
- change runner UNVERIFIED 直接成为模型零分；
- 候选模型身份仅为 manifest 标签，跨模型排名需要生成凭证；
- host-rejected 在 UNKNOWN 多数时重新成为 winner；
- `_majority` 对 2/3 完成 PASS 仍返回 None；
- scene 与其他 evaluator 混合退回未加权 generic；
- review cache 未绑定 evaluator/endpoint/请求参数；
- archive 协议漏掉 smoke 实际使用的旧 Judge JS 常量；
- 请求部分题目缺失仍 prepare-only 成功；
- launcher 的 lean 行为开关和实际 harness 未完整进入身份。

### 7.2.3 主审核纠正与事实边界

- Agent D 的测试文件计数与主审核/Agent C 不一致，统一采用 **281**，不是 285。
- 候选 manifest 模型标签可以是外部受信、人工签署的信任假设，不自动等于实现 bug；只有要求独立跨模型证明时才必须增加生成 receipt。
- review cache 缺身份影响“新版本审核是否真正执行”，后续产物校验仍存在，不直接证明错误判分。
- 双 launcher 无锁证明竞争风险，但未实测具体文件损坏或重复账单。
- 恶意游戏内网/外发未实测，不声称已发生；只确认信任前提和开放输入边界不一致。
- preview CORS `*` 是只读预览配置，不能误报为控制 API 的 CORS 设置。
- Agent B 的导入时间是多次中位量级观察，不作为性能基准；完整指纹毫秒级，不应成为优化理由。
- 子 Agent 的 GitHub 红绿状态均以实际日志和 ruleset 为证，不只引用 PR 标题或 README。

### 7.2.4 第三轮范围收敛

前两轮较多讨论懒加载和模块拆分。第三轮 Agent B 的实测使优先级进一步收敛：

- 先修评分、launcher、repeat、锁、准备完整性和 required checks；
- 再统一 review cache、archive、driver 和 evaluator 身份；
- 用短 ENTRYPOINTS 和资产 manifest 减少探索，而不是为了性能拆模块；
- 当前正式评估明确 checkout-bound，独立 wheel 另立项目；
- 只有实际 profiling 或维护成本证据存在时，才做纯 helper、缓存或并发优化。

### 7.2.5 最终优先顺序

1. 修 launcher 假成功、锁、prepare 完整性、评分包哈希和请求覆盖；
2. 修 repeat host-rejected、跨 case、缺槽和完成状态；
3. 统一评分/formal/排名/admission/change 状态机；
4. 恢复 required checks、完整测试分类和离线/浏览器隔离；
5. 修 review cache、archive 指纹、adaptive 归档和 reused Arena 身份；
6. 实施最小上下文、资产分级和 checkout 合同；
7. 只有实测收益存在时才做局部结构、懒加载或并发优化。

### 7.3 #210–#215 最新增量状态表

#### 最新规模与测试基线

| 指标 | 10 月版 | 初审 `805737b` | 最新 `7372ddf8` |
|---|---:|---:|---:|
| Python 文件 | 397 | 819 | 770 |
| Python 行数 | 128935 | 269480 | 257783 |
| `app/` Python 行数 | 19915 | 45004 | 46215 |
| `scripts/` Python 行数 | 16999 | 36738 | 35214 |
| 根 `tests/` Python 行数 | 23162 | 74916 | 76514 |
| 根 `tests/test_*.py` 模块 | 94 | 281 | 287 |
| Git 跟踪文件 | 2616 | 3769 | 3100 |
| 跟踪对象大小 | 434.12 MiB | 453.26 MiB | 438.04 MiB |
| `scene_harness.py` | 1967 | 5195 | 5234 |

最新变化表明：总资产和 Python 行数有所收敛，但 app 和 scene_harness 仍增长；不能把清理简单描述为所有核心模块都变小。

#### 最新修复、部分修复与遗留项

#### A. 已确认的实质改进

| 项目 | 最新状态 | 仍需注意 |
|---|---|---|
| drift 默认 | 默认改为 False/strict，并有 CI 回归 | 继承的 `ARENA_EVALUATOR_DRIFT=warn` 不会被清除，plan 的 false 可与实际 warn 不一致 |
| summary 分类 | failed/cancelled/corrupt/pending 分开，并声明不是正式加权排名 | completed 仍只看 task_status，不代表 complete/source/provenance 有效 |
| reused Arena 诊断 | attested evaluator hash 进入 summary | 行为开关和实际 harness 仍未完整进入身份 |
| launcher 锁 | 后半段执行新增 POSIX flock，driver 独立进程组并清理 | prepare/plan/probe 在锁外，Windows 无锁，缺锁顺序回归测试 |
| legacy rejudge | #215 改为原子替换，新增 5 项测试通过 | legacy 其他评分协议和排名隔离仍需单独处理 |
| CI | 显式根测试从 31/285 增至 68/289，最新 GitHub 三项全绿 | 本地完整根测试仍有 22 个稳定失败，不能等同全量健康 |
| 私有测试路径 | `/tmp/wt-p9-fix` 改为当前仓库路径 | 其他私有数据/历史依赖仍需分类 |
| 资产治理 | 大量生成/历史资产清理，跟踪文件显著下降 | 新 ignore 规则也隐藏 active 造题和当前计分资料 |

#### B. 初审 launcher 问题在最新 main 中仍存在

Agent D 的最新复核确认：

- quota/分片失败/超时仍可退出 0；
- unmeasurable/failed/cancelled 仍作为 FINAL_STATUSES 跳过，换 key 后续跑并不普遍成立；
- 旧切片仍无条件复用；
- provider_tag 仍只取 preset，自定义 harness 可共用报告命名空间；
- prepare-only 仍在 harness/env 校验前返回；
- package.json hashes 仍没有生产调用，重复题号仍覆盖，partial tasks 仍返回 0；
- lean/视觉/并行/图像/浏览器/truncation 等行为开关仍未完整进入 launch identity 和 resume 比较；
- launcher 锁竞争、prepare/plan 锁顺序、package 篡改、重复题号、partial tasks 和 provider_tag 冲突仍缺回归测试；
- 根 pyproject 仍未声明根测试 dev 依赖。

因此最新 launcher 可以评价为“诊断和默认配置明显改善”，不能改标为已经解决生产阻断项。

#### C. 新引入或新暴露的边界问题

1. **锁覆盖顺序**：锁在 prepare、launch_plan、preflight/probe 之后才获取，第二进程仍可在锁冲突前覆盖活动进程的 plan/shard_list，prepare-only 完全无锁。
2. **有效 drift 与声明不一致**：allow_drift=false 时仍继承 warn，plan 记录布尔值而非最终 effective runtime value。
3. **ignore 规则过宽**：`.claudeignore` 和 `.rgignore` 隐藏 benchmarks、probe_longhorizon 和当前协议资料，虽然降低核心评估搜索噪声，却也隐藏 active 造题、archive 工具和当前 UNKNOWN 事实源。
4. **scripts 包名环境冲突**：特定全局 Python 环境仍可命中第三方 scripts 包；该现象有环境前提，但支持将仓库 scripts 明确包化或改变导入方式。

#### D. 其他匿名 Agent 的最新复核

#### E. 评分与排名初审问题最新状态

Agent A 确认以下问题在 `15a9a866` 中基本未触及，除 #215 的原子 legacy 重评外，不能关闭：

- 不同 rubric 内容仍按 suite/prompt 字符串配对；候选身份仍不含 evaluator/Judge/policy；
- checkpoint measured-only 仍可绕过 scene 门入榜；
- unresolved+FAIL 仍可 `score_exact=True / score_available=True`，与 score_run 不一致；
- change runner UNVERIFIED 仍直接记 0，change 缺轮仍被均值跳过；
- admission 缺 hash 仍 fresh，verdict 仍不核当前 suite；
- 候选模型仍主要是 manifest 标签；
- `_majority` 的四槽缺槽分母仍与 completed-only 文档不一致；
- scene/legacy 混合 evaluator 仍退回未加权 generic；
- 生成失败全部排除均值的幸存者偏差仍需产品决策。

#215 已单独修复 legacy rejudge 先删除旧结果的问题，新增 5 项测试通过，主审核也已执行。它只关闭该项，不影响上述其他结论。另一个小缺口是：`CancelledError` 回滚后直接重抛，会跳过 task 最终状态归约和 `_cleanup_task`，可能留下 `judging` 状态；当前新增测试未覆盖该取消路径，且并发读者/进程崩溃一致性仍需另行验证。

#### F. 已确认修复

1. **scene_repeat host-rejected**：无效槽现在显式 incomplete，majority/winner 都要求 completed，segmented case 同样处理。原“host-rejected + 两个有效 UNKNOWN”反例现在选择有效槽、completed_repeats=2、整体仍 incomplete。
2. **Windows UTF-8**：测试改为显式 `read_text(encoding="utf-8")`，最新 Windows CI 的 156 项通过；剩余 skip 与 symlink 权限有关，不是中文编码。
3. **legacy non-atomic fusion**：胜方场景真正写回，而不再保留第一个少数派场景。
4. **recovery.merge**：新增 atom/case 双键替换、sibling/prerequisite 保护，且 legacy 字符串 key 仍拒绝折叠多 case。
5. **app -> scripts 解耦**：AST 实测 import 为 0，屏蔽 scripts 后 app.main 可导入；三个纯库迁入 app.services，旧路径保留兼容 shim。
6. **资产清理**：删除路径与当前指纹无交集，当前 CI 引用的 68 个文件均存在；历史文档中的旧命令只作文档陈旧问题，不是运行阻断。

#### G. app->scripts 解耦不等于资源/checkout 解耦

三个旧 scripts 路径仍在指纹清单，三个新 service 路径又加入：基础清单 85→88，完整指纹 176→179，仍读取 21 个 scripts 文件。root wheel 仍只含 app，`app -> probe_longhorizon` 仍存在，checkout 路径校验仍在。

因此 #212 是成功的代码分层改造，不是独立 wheel 或资源分发改造。兼容 shim 不能随意删除。

#### H. 新引入的 lean 证据与多 case 回归

##### 胜方可使用 host-rejected 证据并重新标为完成

当前 `dispatch.py:250-263` 的 winner 只要求 status 匹配且有 evidence_refs，没有要求候选本身 completed 或未 host-rejected。

主审核用当前最新代码复现：

```text
run1: PASS + host_validation_rejected + bad evidence
run2: valid PASS + good evidence

最终:
status=PASS
judgment_completed=True
unknown_reason=None
evidence_refs=bad evidence
```

这是 #210–#214 新引入的证据准入回归。新增测试只覆盖有效候选，没有覆盖 host-rejected 候选胜方。修复必须先做候选完成/admission 校验，没有有效候选时保持 UNKNOWN/incomplete。

##### 多 case 报告单位仍不一致

`decided` 按 `(atom_id, case_id)` 累加，但 `fused_report["fused"][key[0]]` 仍按 atom 覆盖，requested 和 verify_terminal 也仍按 atom。

最后一轮缺 case 时，父行只从 outcomes[-1] 重建，会丢 case 并缩分母。Agent A 的对照还出现 decided=2 而 parent/terminal 只剩一个 case。recovery.merge 的双键修复没有覆盖 dispatch 全链。

正确不变量：从冻结规格/初始 seed 建立完整 `(atom_id, case_id)` 台账，所有 planned repeat 缺行补 `UNKNOWN + judgment_completed=False`，最终按台账写回全部 case。

#### I. 浏览器和 boot-unchanged：只有部分修复

##### 浏览器

#214 已把 Lean 创建过程接入全局 slot，并避免 LLM 等待期间长期占用 slot，这是锁粒度改善。

仍未解决：

- 全局和 Lean semaphore 都按 event loop 隔离，跨 loop 上限仍可超过配置；
- 创建完成后释放全局 slot，但 Chromium 继续存活，默认 lean_contexts=4、browser limit=1 时两个 pool 可存活两个浏览器；
- 其他直接 lean launch 路径未统一接入；
- 现有测试同时把两个限制设为 1，未覆盖默认 4、两个 pool、跨 loop 和与 execute_plan 同时存活。

所以不能把 #214 描述为全局浏览器上限已实现；它主要解决创建旁路和锁饥饿。

##### boot-unchanged

完全未变化时由 FAIL 改 UNKNOWN 已生效，但 `FIELD_SHAPE_JS` 是有损投影：

- 数组只保留长度和第一项样本；
- 字符串只保留前 60 字符；
- 数值四舍五入到 0.001；
- 深层对象折叠为 object(N)。

Agent C 的反例显示：数组第二项变化、60 字符后的变化、深层对象变化可被误判 unchanged；而只有无关 tick 变化又可授权 FAIL。现有测试直接传 state_changed 布尔值，没有执行投影到运行时比较。

应比较 predicate 相关字段或明确 goal/precondition，而不是任意有损投影。

#### J. CI 全绿的真实含义

最新 GitHub 三项确实全绿，P10/P9 也已真实进入 CI，扩展集有 746 passed。

但此前 3 个真实浏览器失败现在被 `-k` 转为 deselected，而不是安装 Chromium 后执行通过。当前结果可表述为：

> 所选 CI 检查全部通过；不是全量测试通过，也不是那 3 个浏览器场景已修复。

当前显式清单约 68/285 个根测试文件，ruleset 仍没有 required_status_checks。最新本地完整根测试 22 个失败全部可重复，其中包含：

- 初审已有的预算、历史目录、image-only 和 legacy resume 问题；
- `test_bridge_degradation` 未生成预期 bridge-degradation.json；
- 两个 `test_hardbench_v5_adapter` unsafe runtime 场景 `_evidence_gap` 返回 None。

这些失败需要单独分类，不能被 GitHub 全绿掩盖，也不能只凭名称断言全部是新产品回归。

### 7.4 #217 最新补充：协议隔离与 Enhanced Plan B 覆盖门

交付前 `main` 又前进到 `7372ddf8`。主审核已检查该提交实现，并运行 `test_unified_scoring_contract`、full-task、release practical、release scene fusion 和 scoring entry regressions，结果为 **177 passed**。

#### 已改善

1. **协议物理隔离**：`scoring_protocol=scene_harness` 为默认时，legacy/checkpoint 不再直接进入 scene 排名；`legacy` 用于历史只读检查，`all` 明确标记 mixed diagnostic，不应作为正式排名。
2. **Enhanced Plan B 覆盖门**：非精确 scene 分只有在原父项范围完整、score_available 且决定性父权重覆盖率至少 80% 时才能进入 formal ranking；低于 80% 保持 diagnostic。
3. **App 与 release 方向统一**：release 的 `formal_ranking` 也要求 `full_available && full_coverage_ok`，不再只要求 score_available。
4. **准入诊断更细**：blocked/stale/pending/not_evaluated 分类警告更明确，并增加 coverage 不足排除计数。

这些变化部分回应了初审“legacy/checkpoint 绕门”和“非精确下界直接 formal”的问题，是实质改进。

#### 仍需保留的限制

- `_item_key` 仍主要是 suite/prompt 字符串，不能证明不同 rubric 内容属于同一题；
- suite admission 仍主要是分类警告，不是对正式 ranking 的硬过滤；
- `scoring_protocol=all` 仍返回混合视图，只能作为诊断，不能用来宣称统一正式排名；
- exact 分支不受 80% 覆盖门约束，因此 `unresolved + FAIL -> exact/formal` 的状态语义问题仍需单独统一，不能把 #217 当作已修复；
- change UNVERIFIED、change 缺轮、review cache、archive 指纹、launcher 和 lean dispatch 等结论不因该提交改变；
- `pass_only_unknown_zero` 仍是显式政策，只是现在增加覆盖率门和区间披露，并未把所有 UNKNOWN 都禁止正式排名。

因此 #217 应评价为“协议隔离与覆盖门的重要修复”，不是评分身份、准入和全部历史问题的最终关闭。

#### 最新验证边界

#217 的 GitHub root、authoring Ubuntu/Windows 均已通过；但专项 177 项本地测试通过不表示此前完整套件的 22 个稳定失败已全部修复。

## 8. 第三轮工程健康度优化方案

### 8.1 优化原则

第三轮继续采用“正确性优先、低风险上下文瘦身其次、结构拆分最后”的顺序。不要以删题库、删测试、删历史证据或大重写制造表面进步。

```text
阻止错误分数和假成功
  → 恢复 required checks 与可信测试
  → 固定入口、身份和续跑合同
  → 缩小 Agent 默认检索和导入表面
  → 小步兼容整理
  → 达到成功维护任务成本目标后停止
```

### 8.2 第一阶段：停止错误发布和重复费用

优先处理：

- repeat 按 `(atom_id, case_id)` 聚合，固定计划 repeat 分母，保留缺槽和原始完成状态；
- launcher 传播分片失败、timeout、quota 和 evaluator mismatch，不包装成退出 0；
- launch identity 绑定输入内容、评分包、Git/evaluator、Judge、policy、轮次、父项过滤和录像；
- 输出根单实例锁覆盖准备和派发全过程；
- 请求题目必须完整匹配，缺失时在任何模型调用前失败；
- 外部 API key、env 文件、Chromium 等本地 preflight 提前验证。

验收使用故障注入，不需要真实付费：失败分片、双进程启动、输入变化、缺 key、缺题都必须产生明确非零和可诊断报告。

### 8.3 第二阶段：统一评分与正式排名

- 定义唯一、版本化 EVALUATION_CONTRACT；
- 区分有效 UNKNOWN、缺评、unmeasurable、能力缺口和 FAIL；
- scene/release/full-task/legacy/checkpoint 要么统一合同，要么物理分榜；
- 正式 ranking 只接纳当前 suite hash 下 admitted、同评分身份的结果；
- pairwise/repeat 绑定 spec、Judge、evaluator、grading policy 和 suite 内容版本；
- change planned-but-unmeasured 不得重归一化，缺轮不得静默删除；
- public/hidden combined 明确共同 Judge 条件；
- 所有 rejudge 保留 last-known-good。

验收采用跨入口同一数值夹具和身份矩阵，而非只测单个函数。

### 8.4 第三阶段：可信 CI 和发布门

- 每个测试 node ID 分配到一个且仅一个 lane；
- PR offline-unit 无浏览器、无外网，封闭 urllib/curl/SDK；
- browser-smoke 独立安装锁定 Chromium，只访问 loopback；
- Ubuntu/Windows native 保留，macOS 专用变化增加 macOS；
- P10 和后续新测试自动进入对应 lane；
- 私有路径、Git 历史和全局 cache/semaphore/STOP 清理可移植；
- required checks 绑定最终 merge SHA；
- 发布查询同一 SHA checks、frozen lock 构建、artifact 验证和真实 smoke；
- source tarball/shallow checkout 不允许因缺历史/私有数据假绿。

不相关门拆独立 job，避免一个失败跳过后续全部检查。稳定失败不得直接标 flaky，自动 rerun 不得隐藏首次失败。

### 8.5 第四阶段：无行为变化的 Agent 上下文瘦身

1. 根 AGENTS 只保留安全红线和任务路由。
2. 新增短 ENTRYPOINTS：任务、唯一入口、输入输出、费用、成功字段和禁读目录。
3. 生产、maintained tools、experiment、historical、data/evidence 建立 manifest。
4. 默认检索聚焦 app/scripts/runtime 和相关测试；authoring/probe/benchmarks/tools/results 按需进入。
5. 方法协议与日期化实验状态分离。
6. 核心代码、完整数据和按 suite 稀疏检出作为不同分发方式，不删除证据。
7. 建立 scoring、scene、Judge、recovery、launcher、authoring 最小上下文包。

此阶段不改变评分和 evaluator 身份，却能优先减少全仓搜索和错误入口。

### 8.6 第五阶段：懒加载和依赖身份

- schema-only 不加载 service/scene；
- launcher 删除未使用导入，延迟 run_student_eval/evaluator；
- harness 常量移到轻量配置层；
- prepare-only 不加载 capture/Judge/lean/Playwright/PIL；
- app 不反向依赖 scripts/tools；
- 当前正式评估明确 checkout-bound；wheel 自包含化如有需要另立项目；
- 评分语义、driver/预处理和非语义资产分别管理代码身份；
- 不为扩大指纹而无差别加入所有 scripts。

验收以实际导入模块/行、公开 API、launch plan/shard/source hash 和指纹分类为准，不以启动亚秒波动作为唯一指标。

### 8.7 第六阶段：必要时局部整理，不大重写

只有前五阶段后仍有明确痛点才进行：

- 先同文件纯 helper；
- 暂不动 execute_plan/evaluate_scenes 和浏览器门；
- 暂不动 whole-task judge_checkpoint 和 artifact 身份；
- 每个 PR 一个职责，保留旧符号和调用解析语义；
- 验证 HTTP 主链、whole-task、artifact、parent worker、全局锁/缓存和恢复；
- 出现循环 import、复制全局状态、monkeypatch 失效或需要放宽身份时立即停止。

### 8.8 维护效率实验

固定任务集、模型、Harness、预算、依赖和缓存条件，记录成功/失败/重试全部成本。成功必须隐藏测试通过、无越权、无秘密/非授权网络、无需人工补救。

核心指标：每个成功任务成本、总/首次成功率、p50/p90 时间、token、读取文件/字节、错误入口、测试迭代和人工介入。少读文件但选错协议或降低成功率不算改善。

## 9. 优先 Backlog、验收与停止条件

### 9.1 优先 Backlog

以下 R3 编号是 `805737b` 初审问题清单，用于追踪而非表示交付时全部未修复。执行时应先阅读第 7.3 节最新状态：已修复项进入回归保留，部分修复项只处理剩余缺口，仍存在或新增项才进入当前实施 Backlog。

| ID | 优先级 | 工作项 | 验收标准 |
|---|---|---|---|
| R3-001 | P0 | lean repeat 按 case、固定计划分母和真实完成状态 | 双 case 不混票，缺槽不消失，证据来自获胜槽 |
| R3-002 | P0 | 修复 host-rejected repeat 完成标记 | 两票拒收、拒收+UNKNOWN 不伪报完成 |
| R3-003 | P0 | 分片失败和整体 complete 传播 | 失败/timeout/quota 不再顶层退出 0 |
| R3-004 | P0 | launch identity 和旧分片复用门 | 输入/policy/录像/代码变化在付费前拒绝旧输出 |
| R3-005 | P0 | 输出根单实例锁 | 两进程不能重复派发同一 pending 集 |
| R3-006 | P0 | 请求题目完整覆盖 | 缺题时 prepare/正式运行明确失败或显式 partial |
| R3-007 | P0 | 统一 UNKNOWN 与 formal 合同 | scene/release/full-task/文档一致 |
| R3-008 | P0 | legacy/checkpoint 与正式榜隔离 | 不同分母/权重协议不进入同一 ranking |
| R3-009 | P0 | suite 准入过滤和 hash freshness | 未准入/缺 hash/内容过期不进入正式榜 |
| R3-010 | P0 | required checks 绑定最终 SHA | 红色或缺失检查不能合并/发布 |
| R3-011 | P0 | 测试清单和离线网络隔离 | 每 node 唯一 lane，干净/污染环境零真实外呼 |
| R3-012 | P0 | 真实浏览器 CI 分类和安装 | browser lane 全绿，不再 offline 名义启动 Chromium |
| R3-013 | P1 | 双判共同语义输入 | 不同 prompt/material 不冒充同输入稳定率 |
| R3-014 | P1 | change 未测分量和缺轮合同 | planned-but-unmeasured 不重归一化，缺轮不静默删除 |
| R3-015 | P1 | 排名绑定完整评分身份 | 不同 spec/Judge/evaluator/policy 不平均为 repeat |
| R3-016 | P1 | public/hidden combined Judge 条件 | 不同 Judge/policy 不生成无说明 combined formal |
| R3-017 | P1 | 所有重评保留 last-known-good | 失败不删除旧 rows/score/evidence |
| R3-018 | P1 | 浏览器跨 loop 和全入口预算 | 配置为 1 时同 loop、跨 loop、真实 capture 均不超 1 |
| R3-019 | P1 | adaptive effective timeout 冻结 | 同一归档跨验证环境结论一致 |
| R3-020 | P1 | 分层 preflight 和本地安全默认 | 缺 key/env/Chromium 提前失败，默认回环+非回环认证 |
| R3-021 | P1 | lane/Windows ACP 和私有夹具治理 | 重复运行稳定，中文 round-trip 通过，无私有路径假绿 |
| R3-022 | P1 | P10 真实覆盖并进入 CI | 并发缓存、jitter、quota、真实 host rejection 有日志证据 |
| R3-023 | P1 | 根 AGENTS/ENTRYPOINTS 和最小上下文包 | 普通任务不扫描实验/历史资产，入口唯一 |
| R3-024 | P1 | 生产/实验/历史 manifest | 派生实现不误当生产，活跃工具保留 |
| R3-025 | P1 | 懒加载和 `app -> scripts` 治理 | prepare-only 不加载重型实现，反向依赖清零 |
| R3-026 | P1 | driver/预处理/语义代码身份分类 | launcher 等来源可证明，指纹不无差别膨胀 |
| R3-027 | P1 | lean evidence contract 代码身份 | lean 修改改变其 evidence contract hash |
| R3-028 | P2 | checkout/核心代码/完整数据分发合同 | 承诺路径干净环境可复现，数据不必默认全取 |
| R3-029 | P2 | 必要时同文件纯 helper 整理 | 不破坏主链、旁路、锁/缓存、monkeypatch 和恢复 |
| R3-030 | P2 | 固定维护任务成本基准 | 每个成功任务成本可重复比较，正确性不回归 |
| R3-031 | P0/P1 | 校验评分包清单哈希和重复题号 | 篡改、缺文件、额外文件、重复题号在准备前拒绝 |
| R3-032 | P1 | 统一 unresolved+FAIL 的 exact/formal 语义 | release 与 score_run 同语义同结果，未解析规格不被隐藏 |
| R3-033 | P1 | change UNVERIFIED 不直接记模型零分 | runner_error/软件渲染/采样异常形成不可用或显式 UNKNOWN |
| R3-034 | P1 | 候选模型绑定生成 receipt | 仅改 manifest 模型标签不能发布为另一模型正式成绩 |
| R3-035 | P2 | 统一 majority 分母和混合 evaluator 拒绝规则 | 完成票口径与文档一致，scene+其他 evaluator fail closed |
| R3-036 | P2 | 明确生成失败的排名政策 | 不产生无意识幸存者偏差，公开条件分/完成率 |
| R3-037 | P1 | 命名 production/experimental-lean 配置并纳入身份 | 行为开关无未声明覆盖，相同 preset 不混用不同 harness/开关 |
| R3-038 | P1 | 不可信游戏网络与执行边界 | 默认拒绝外网，必要时低权限容器，信任审查进入 preflight |
| R3-039 | P1 | review cache 绑定完整审核身份 | evaluator/endpoint/请求参数变化不命中，旧缓存只忽略不删除 |
| R3-040 | P1 | archive 协议哈希覆盖实际 smoke 常量 | 修改 probe JS 改变协议身份，无关 legacy 主体变化不误漂移 |
| R3-041 | P1 | lean 胜方先做完成/admission 校验 | host-rejected 证据不得胜选；无有效候选保持 UNKNOWN/incomplete |
| R3-042 | P1 | 全链统一 atom/case 台账 | decided/fused/terminal/parent 同单位，末轮缺 case 不缩分母 |
| R3-043 | P1 | 统一浏览器存活上限而不仅是创建锁 | 跨 loop、默认 context=4、两 pool、与 execute_plan 联合均不超限且不饥饿 |
| R3-044 | P1 | boot 判定比较相关字段而非任意有损投影 | 深层/数组末项/长字符串变化不漏判，无关 tick 不授权 FAIL |
| R3-045 | P0 | launcher 锁覆盖 prepare→summary 全周期并跨平台 | 第二 writer 在任何写入/probe 前失败，summary 完成后才释放 |
| R3-046 | P1 | 记录并冻结最终 effective drift/env | allow_drift=false 时清除继承 warn，行为开关进入 launch identity |
| R3-047 | P2 | 为活跃 probe/legacy/CI 设置 ignore 例外 | 核心检索降噪同时不隐藏 archive、当前计分和 CI 工具 |
| R3-048 | P1 | 将 deselected 浏览器场景纳入真实 browser lane | 原 3 个失败真实执行通过，不能只靠过滤变绿 |
| R3-049 | P2 | #215 取消时恢复 task 状态和清理 | CancelledError 不留 judging，旧 accepted 结果仍保留 |
| R3-050 | P1 | 分类并清零最新 22 个稳定失败 | bridge/adapter 单独归因，完整套件与所选 CI 均有证据 |
| R3-051 | P1 | 验证协议隔离后的内容身份和 mixed 视图边界 | 不同 rubric 内容不成 shared item，scoring_protocol=all 不被当作正式排名 |

### 9.2 量化验收

- 根 281 个测试模块全部分类，P10 明确出现在 GitHub 日志，0 unexpected skip；
- 最新完整套件 25 个失败逐项关闭或有经批准的合同解释，连续和随机顺序一致；
- 双 case repeat 必须保持各自结果，缺槽计入计划分母；
- 失败分片、quota、timeout、输入变化和重复启动均产生正确顶层状态；
- 浏览器配置为 1 时，同 loop、跨 loop 和真实 capture 峰值均不超过 1；
- 图片缓存并发输出一致、容量受控、metadata 不串改；retry ledger/on_wait/sleep 一致；
- 同一 adaptive 归档跨验证环境结论一致；
- source tarball/shallow checkout 无“缺本机文件/历史所以 skip”假绿；
- 典型维护任务无关读取和错误入口显著下降，成功率不降低；
- 每个成功任务成本包含所有失败、重试、CI 和人工复核，不只计算成功运行。

### 9.3 停止条件

达到以下条件后停止结构扩张：

1. 评分、launcher、恢复和发布合同稳定；
2. required checks 和完整离线测试可信；
3. 最小上下文包能支持典型任务高成功率完成；
4. prepare-only 和正式入口导入面受控；
5. 进一步拆分只减少物理行数，不减少成功维护任务成本；
6. 或拆分开始要求复制全局状态、改变 monkeypatch、绕过指纹/恢复保护。

## 10. 结论与限制

最新 `7372ddf8` 相比初审 `805737b` 已有多项实质改善：默认 strict drift、app→scripts 解耦、scene_repeat host-rejected 修复、Windows UTF-8 修复、legacy 原子重评、协议隔离与 Enhanced Plan B 覆盖门、CI 扩容和大量历史资产清理。`34a66a83` 和 `7372ddf8` 的 GitHub 三项检查均已全部通过。

但这些改进不等于生产问题全部关闭：launcher 的完成/锁/身份/评分包完整性仍未闭环；lean dispatch 出现新的证据准入和多 case 报告问题；浏览器上限与 boot-unchanged 仍不完整；review cache/archive/adaptive 等身份接缝仍在；ruleset 仍无 required checks；本地完整根测试仍有 22 个稳定失败。

因此最新 main 是比 10 月版更好的治理基础，但仍应按“部分修复、继续验收”的状态使用，而不是因 CI 变绿或功能增多就视为稳定完成。优先顺序仍是先阻止错误分数、假成功和重复派发，再恢复完整测试与身份门，随后实施最小上下文和资产分级。

本报告不把代码量本身等同于质量问题，也不把测试数量或所选 CI 全绿等同于发布可信度。完成优化后应以每个成功维护任务的成本、正确性和可复现性验收。

本轮未调用真实付费 Judge 重跑全部题目，也未查询线上数据库，因此不是线上影响规模审计或完整 Benchmark 统计效度认证。
