# U002 场景采证失败隔离审查（2026-11-11）

结论：已在生产代码上用合成游戏复现。首场景的采证条件超时会退出整个 `execute_plan`，使不依赖它的后续场景没有执行机会。当前不能只加 `except/continue` 就安全交付：U002 后续 7 场景均为 adaptive，现有 checkpoint 不支持它们；完整采证、审查投影、判分和汇总仍要求一致的全场景输入。本轮未修改生产运行代码，未重跑 U002，未增加预算，也未调用线上模型。

本地审查包：

`/Users/yuanhang.xiao/Downloads/评估协议优化/golden20-real-artifacts-validation-20261110/u002-scene-isolation-audit-20261111`

包内 `actual-failure.json` 是历史记录的只读摘录；`test_scene_isolation_audit.py`、`pytest-final.xml`、`pytest-final-output.txt` 和 `audit-result.json` 保留复现、断言、结果及生产代码哈希。7 项测试全部通过，耗时 4.39 秒。13 个读取的历史输入文件在测试前后哈希一致。

## 实际失败及影响范围

历史候选路径：

`u002-same-candidate-host-recovery-20261111/output/U002/U002.cp10.r4/acquisition-attempts/003`

- 父项终态为 `ERROR / CandidateFailure`。`validation-status.json` 的父项计时为 208.4997 秒；调用方报告的 216.99 秒属于外层运行计时，两者不能混用。
- 第一个场景 `a01_unexpanded_shared_tank` 的零基 action 9 是 `hold d`，上限 2000 ms，条件为 `window.__evalHarness.snapshot().player.x >= 7.8`。归档的 condition polls 均未满足条件。
- runtime 只有这一行，保留了 10 个 action record、11 个 event、按下/释放输入边沿、`acquisition_failure`、视频及未完成的错误收集状态；计划有 16 个 action。它是失败诊断，不能提交为完成场景。
- 失败快照的 `observe_js` 比原始 bridge 的 `snapshot()` 窄。诊断里没有 `player` 不能证明条件引用了不存在的字段；原始 bridge 的 snapshot 有 player 坐标。本审查没有据此更改动作或断言游戏缺陷。
- 候选目录没有 `scene-capture-identity.json`、`capture-runs`、`scene-assembly.json`、`capture-completed.json` 或 adaptive `acquisition` 目录。该候选没有已完成场景 checkpoint 可复用。

| 场景 | 模式 | case 数 | 对前序 case 的必要评分依赖 |
|---|---|---:|---|
| a01_unexpanded_shared_tank | fixed，超时 | 3 | 无 |
| expanded_quality_and_row_irrigation | adaptive，未执行 | 10 | 无 |
| a02_post_irrigation_decay | adaptive，未执行 | 5 | 其中 1 个依赖 A18/case-3 |
| a03_rain_wets_and_starts | adaptive，未执行 | 4 | 其中 2 个依赖 A18/case-3 |
| a07_fertility_survives_row_irrigation | adaptive，未执行 | 3 | 其中 1 个依赖 A18/case-3 |
| original_quality_harvests | adaptive，未执行 | 11 | 无 |
| a19_visible_moisture | adaptive，未执行 | 3 | 其中 1 个依赖 A18/case-3 |
| a01_expanded_tank_refill | adaptive，未执行 | 1 | 无 |

全部场景的 `depends_on=[]`。A18/case-3 归 `expanded_quality_and_row_irrigation` 所有。7 个后续场景都不依赖失败的 A01，但它们之间并非完全没有评分依赖。

完整分母仍为 **63 cases / 126 slots**：本次超时 3 cases / 6 slots，其他已审查场景 37 cases / 74 slots，原 host-withheld 23 cases / 46 slots。目前完成票数仍为 0。74 只是后续场景的潜在判分槽数，不是已获得或保证能获得的票数。

## 复现与具体阻塞

| 位置 | 当前行为及复现结果 |
|---|---|
| `scene_harness.execute_plan`，约 1989–2055 行 | 条件超时保存诊断后重新抛出 `InvalidAttempt`。场景清理执行，但异常穿过整个 for 循环。合成 fixed→adaptive 计划只创建 1 个 browser context，actor 未调用。 |
| `run_artifact_validation._acquire_candidate`，约 876–915 行 | 只有全 fixed/source 计划才创建 checkpoint store；混合 adaptive 计划不创建。异常成为整候选 capture failure，无完成凭据、判分槽或结果。原地再次调用也在保留的失败采证处拒绝，没有追加模型调用或覆盖 runtime。 |
| `scene_checkpoint.prepare/new_run/commit`，约 132–205 行 | prepare 明确拒绝 adaptive。new_run 不复制父 `request.json`；仅放开模式限制会使 adaptive 请求缺失原合同和 parent-request 哈希。commit 的 evidence 集合也没有归档 adaptive policy、decision 和 invocation 树。 |
| `scene_adaptive._request/AdaptiveCapture/captured_adaptive_actions`，约 192–397 行 | actor 输入绑定 request、截图、原始模型响应、策略和动作预算。`acquisition/<scene>` 使用 `exist_ok=False`，中断后的活浏览器不可由缓存输入重建。换目录重跑会重新获得整套 decision/action allowance，不能自动这样续跑。 |
| `scene_checkpoint.assemble`，约 243 行 | 要求全计划所有场景均有完整 receipt，否则抛出 `Full plan is not complete; partial judging is forbidden`。失败行不能伪装成 receipt。 |
| `scene_harness.validate_captured_runtime`，约 1612 行 | 要求全计划场景顺序完全匹配；完整单场景还须错误收集完成、动作和 event 完整、条件满足。补入失败行仍被拒绝；删掉失败行会造成计划不匹配。将失败截图留在投影目录也被精确截图集合校验拒绝。 |
| `run_full_task_evaluation.advisory_blocked_cases`，约 274 行 | 从原 candidate 和原独立审查重建同一个 safe plan。把超时场景删掉或塞进 `blocked-adapter.json` 会破坏该绑定，也会把运行故障错误表述为审查结论。只读历史测试确认其拒绝。 |
| `run_full_task_evaluation.judge_checkpoint`，约 435 行 | 对含 adaptive 的计划立即校验完整 runtime。只读调用历史失败目录时，在任何 judge dispatch 前拒绝。随后 jobs 和冻结身份也以完整计划为基础。 |
| `run_full_task_evaluation.build_result` / `atomic_scene.aggregate_atomic` | `unjudged_scenarios` 表示没有接受的判分调用，仍要求每个计划场景存在 runtime，并使用空 `missing_judgment` 诊断；它不是采证失败收据。直接复用会丢失采证故障原因。 |
| `run_artifact_validation.run_parent`，约 1099–1135 行 | 从完整 `capture-completed.json` 构建 frozen judge 输入；当前没有“有完整场景但仍有采证失败”的路径。若只返回部分数据，也不能把已生成 jobs 数当成完整分母。 |

独立的 adaptive 合成场景用进程内假 provider 返回一次原生按键和一次 stop，真实浏览器完成采证，并通过原有完整校验。测试保留了真实格式的 actor 输入/响应凭据；没有把 validator 或 actor provenance 校验关闭。浏览器仅允许 localhost、data/about，模型传输均由本地 fixture 接管。

## 最小阶段切分

以下是后续实现边界，不是已完成的修复。三个阶段应联动验收后才允许新的正式运行；只采下后续场景却无法验证、复用和计账，会白白消耗 actor 预算。

1. **扩展现有整场景 checkpoint，使完成的 adaptive 场景可复用。** 保留现有 store、run_id、原始时钟、原子 completion marker 和完整性验证；不另建通用调度框架。新 run 必须绑定/提供原 request 的精确字节，commit 和重载必须验证并绑定该场景完整的 `acquisition/<scene>` 树及 actor 执行代码/配置。未完成 adaptive 场景只保留诊断和已消费 allowance，不做中途浏览器恢复，不自动重新领取预算。验收：跨进程跳过已经完成的 adaptive 场景、零额外 actor 调用；篡改 request、policy、decision、响应、图片或 invocation 时，在执行前拒绝。

2. **只隔离已识别的场景条件超时，继续与它无依赖的整场景。** 在现有场景边界新增带原因、身份和 run 绑定的失败记录；保持失败 row、输入边沿、视频和 condition polls。完成场景仍只能走原 complete-scene validator/commit。清理必须成功且冻结输入未变，才允许下一场景进入新 context。本次故障首先只支持这种结构化条件超时；不要捕获所有 `InvalidAttempt` 或 `BaseException`。取消、全局服务/鉴权/配额停止、身份漂移和清理失败仍停止运行。依赖判断使用原 scene 和 case 绑定，不能用“同一个 atom”推断依赖；也不能把 case 评分依赖当成跨场景共享物理状态。U002 的 7 个后续场景均满足相对 A01 的独立性，无需重写计划、拆 case 或重排动作。

3. **新增明确的部分采证清单，贯通 judge 和完整分母。** 原 candidate、独立 review、safe plan 和 `blocked-adapter.json` 保持原义。清单绑定哪些完整场景 receipt 被选择、哪些采证失败、哪些因依赖不可评分或因中断未执行。只把验证通过的完整场景送入 judge；失败诊断和残留媒体不进入其证据目录。可在内部对完成场景使用投影进行现有严格 runtime 校验，但投影不得覆盖已审查 plan。judge 身份和重放绑定清单、所选 receipt、actor 记录；聚合保留全部 63 cases / 126 slots，采证失败和中断记为 host 未完成/evaluator_error，不能生成游戏 FAIL 或伪造 judge UNKNOWN。父项维持 `NEEDS_ATTENTION`/中断状态；独立场景若有有效反例，保留其自身 verdict，但不能以失败采证本身推出游戏结论。

阶段 3 的改动至少涉及 `_acquire_candidate`/`run_parent` 的完成边界、`judge_checkpoint` 的任务选择和冻结身份、`build_result`/`aggregate_atomic` 的 host 缺失原因，以及汇总记录对完整分母的保留。这正是当前不能靠局部 `continue` 修复的存储和判分边界。

连续性证据仍限定在原 owner 场景的同一次完整采证中。不同场景或不同 run 的单调时钟不能拼接为一个持续区间；case prerequisite 仅提供评分上下文，不转移截图、动作、frame sample 或状态历史。部分场景完成、action budget 耗尽、取消或缺失媒体都不能放宽这个边界。

现有 fixed/source checkpoint 的完整场景复用、全局截图精确匹配、全计划 assembly 和篡改拒绝测试应保留。旧 U002 包缺少此类 receipt，不能事后按新格式补签。任何后续正式实验应另行冻结新运行边界；本轮没有启动它。
