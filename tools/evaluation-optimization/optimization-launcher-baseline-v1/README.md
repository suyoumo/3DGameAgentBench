# HardBench37 共享 hardened launcher 基线 v1（optimization P0-A）

日期：2026-11-16。来源：`HardBench37-评估系统质量审核证据与优化方案-20261116.md` 第三部分 P0-A。
分支更新：2026-11-18（gate-branch：新增组件 9 触发预检 + 组件 10 grouped/复判预备分支，
见文末两节）。
工作根目录：`/Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111`（下文相对路径基于此）。

目标：终结 Q2/Q3（克隆缺陷率 ~25%、离线测试缺真实路径覆盖）。做法：把 ~25 个
launcher 中反复踩坑的 8 个必含组件固化进**一个参数化模板 + 一个 profile JSON**，
配六类历史缺陷的真实布局负向复现与真实路径测试模板。**修复进入共享基线，
而不是留在某个 agent 恰好找到的旧版本里。**

## 交付物清单

| 文件 | 内容 |
|---|---|
| `launch_template.py` | 模板 launcher（唯一实现，参数化，零 API 零凭据） |
| `profiles/t092-v97-example.json` | 示例 profile：绑定**真实 T092 v97 材料**（冻结 v94 批、v94 已批 review 导入、v97 通道映射） |
| `test_launch_template.py` | 离线套件 33 项：组件正测 + 六类历史缺陷负向复现 + 组件 9/10（触发预检三态、真实 v97 捕获零误伤锚点、grouped 推导/复判/默认不变回归） |
| `test_realpath_template.py` | 真实路径测试模板 2 项：真 frozen driver 走到首个 acquire 派发（49s 实捕）+ N2 级驱动内拒绝复现 |
| `README.md` | 本文件 |

## 快速使用

```bash
PY=../preparation-minimax-t092-c10-1-v97-poincare/.venv/bin/python

# 1) 离线校验（零调用零凭据；含 v89 三方等同离线复算）
$PY launch_template.py --profile profiles/t092-v97-example.json --check

# 2) 材料构建完成后，同步生成 acceptance 模板（组件3：防 sha=None/过期）
$PY launch_template.py --profile <你的profile> --write-acceptance-template

# 3) MAIN 审批后唯一派发入口
$PY launch_template.py --profile <你的profile> --launch \
    --main-acceptance <profile目录>/main-acceptance.json

# 4) 全套测试（离线 + 真实路径）
$PY -m pytest test_launch_template.py test_realpath_template.py -q
```

`--check` 严格离线：不写 launch-claim/launch-state/dispatch、不读凭据、零模型调用。
`--launch` 是唯一会派发的入口，且只接受 profile 目录下 freshly 重算等于期望的
`main-acceptance.json`。

## Profile 参数化面

一个 profile JSON 表达全部自由度（示例见 `profiles/t092-v97-example.json`）：

- `policy`：provider/model/端点（`harness`/`base_url`）、协议、超时、并发、
  max_attempts=1、judgment_grouping=single —— 必须逐字等于冻结 manifest 的 policy。
- `identity.policy_mode`：**fresh 或 frozen-continuation 二选一，结构上不可混**
  （fresh 禁止一切导入与 origin 回执，且 manifest/registry 必须在 profile 目录内；
  frozen-continuation 必须逐字节复用原批 manifest/registry，sha 钉到 origin
  frozen-batch 回执）。
- `identity.imports[]`：导入清单（kind=review 或 evidence），origin 必须与派发批
  绑定同一 manifest sha（否则 verify_import 直接拒绝）。
- `parents[]`：每父项的场景→证据通道映射、`imported_slots`、`fresh_review_calls`。
- `guard.acquire_decision_timeout_s`：钉住冻结候选的 uniform decision_timeout_s
  （≤180 且 < 传输超时）；`judgment_send_whitelist` 可选钉扎（必须等于推导值）。
- `budget`：四项预算（fresh review / judgment / adaptive / slot_files / 总硬顶），
  必须等于推导值，否则 profile 被拒。
- `concurrency`：`policy`（=冻结 policy 并发）+ `effective_send_gate`（发送门）。
- `pinned`：任意额外 sha 钉扎（先例 T092 v97 的 PINNED 表）。

profile 表达不了的东西，**改模板文件本身，不要绕开模板克隆**。

## 必含组件与蓝本映射表（每个组件的已审先例）

| # | 组件 | 模板位置 | 蓝本先例（已审） |
|---|---|---|---|
| 1 | 按调用类型 guard：acquire=`decision_timeout_s` 钉死（cap 180），review/judgment=`timeout_seconds`；harness 双分支绝对绑定 | `Guard.reserve_call` 前段 + `derive_profile` 的 uniform-timeout 推导 | 修复先例 GLM v84（`preparation-glm-t021-trio-v84-poincare`）；成熟形态 T092 v95/v96/v97 `launch_main_once.py:399-407`；缺陷先例 GLM v83 `:437`、T092 v94 `:285`（负向复现 N1） |
| 2 | 槽计数 = scenarios×atomic_checks×2，三层集合等价（计划名推导 = atom×2 = 磁盘槽文件 = guard ledger） | `planned_jobs` / `derive_profile` / `Guard.verify_judgments` | T012 duo v87 修复（对 v86 `:331` 把 atom-case 数当文件数）；T092 v97 `planned_jobs/verify_judgments`；v86 carson 审计报告背书（负向复现 N3） |
| 3 | acceptance 在材料构建后同步生成；期望读 live pins；`*_sha256` 必须 64-hex；--launch 字节语义等值重验 | `expected_acceptance` / `validate_acceptance` / `--write-acceptance-template` | T012 duo v85（import 时 manifest 未生成 → sha=None）与 GLM duo v87 F2（重钉链后模板未同步）两个教训（负向复现 N4）；正例 T092 v97 `write_acceptance_template.py` |
| 4 | 参数 env 钉扎：`JUDGE_API_PROTOCOL/JUDGE_REASONING_EFFORT/JUDGE_MAX_OUTPUT_TOKENS` 钉到冻结 policy，矛盾即响亮停止 | `pin_parameter_env`（launch 前调用；可注入测试 env） | T092 v97 `launch()` env 钉扎块（导入的 scene/stage 回执在此 env 下重算身份） |
| 5 | 发送门 Semaphore(effective_send_gate) 包住每次模型发送；峰值记录并在完成时断言 | `Guard.send_gated` / `guarded_runner.invoke` | GLM next3 v90 `send_gated`（`preparation-glm-next3-v90-poincare/launch_main_once.py:661-669`，429/1302 教训 4→2）；GLM duo v97 夜间 Semaphore(2) |
| 6 | 闩锁：exclusive launch-claim（os.link）、exclusive `<output>.dispatch.json`、正式 OUTPUT 预存在拒绝、first-failure 闩（"no further calls"）、终态 RESERVED/STOPPED/COMPLETED_NO_RELAUNCH | `Guard.__init__/stop/require` + `launch()` 预存在检查 | v90/v97 Guard claim+reservation；v86 carson 审计 "latches" 项逐条背书 |
| 7 | 防重发：judgment 派发必须在"计划槽−已导入槽、仅 a1"推导白名单内；导入槽永不重发；重复身份拒绝；导入 review = 零新 review 调用；run 后 ledger 必须恰等于白名单 | `derived_send_whitelist` / `Guard.reserve_call` judgment 分支 / `launch()` run 后断言 | GLM next3 v90 `T023_ALLOWED_SENDS`（`:711-714`）；GLM c6x8 v99 九名白名单；T092 v97 review-import（负向复现 N6） |
| 8 | 身份策略 XOR + v89 三方等同：fresh 禁导入；frozen-continuation 逐字节复用原批 + 离线 prepare-only 复算 frozen-batch 必须逐字节等于 origin 回执；导入 origin 的 frozen-parent 必须绑同一批 | `load_profile` 结构校验 / `recompute_batch_identity` / `verify_import` | GLM v89、T092 v96、GLM c6x8 v99（v88/v95/v98 "Frozen parent changed" 死锁的修复线）；负向可执行证明 `test_realpath_template.py::test_real_driver_refuses_the_rebuilt_batch_layout`（复现 v95 死亡回执） |

## 六类历史缺陷负向复现（P0-A 验收要求）

全部 fixture 为**真实历史布局**（引用原路径，只读）：

| 类 | 测试 | 真实 fixture | 证明的拒绝 |
|---|---|---|---|
| N1 调用类型盲 guard | `test_n1_blind_guard_replay_on_real_v94_signature` | 真 v94 冻结计划签名（decision_timeout_s=120）+ 真 v94 死亡回执（"Model condition changed"）+ GLM v83/T092 v94 盲条件语义 | 盲条件对真签名必拒；模板分化 guard 对同一签名 live 接受 |
| N2 frozen-parent 身份死锁（v88/v95/v98 式） | `test_n2a/b/c` + 真实路径 `test_real_driver_refuses_the_rebuilt_batch_layout` | 真 v95 重建 manifest/registry、真 v94 origin frozen-batch 回执、真 v95 死亡回执、真 GLM duo v97 / v94 交叉批 | 重建批（即使自洽钉扎）过不了三方等同；外批 origin 导入在 verify_import 即拒；真 driver 对重建布局 PAUSED 于 "Frozen parent changed"，零调用 |
| N3 槽文件计数错（T012 v86 式） | `test_n3_t012_v86_slot_count_replay` | 真 v86 registry/plan（1 atom-case）+ v86 launcher 源码 `:331` 断言在位 | budget 钉 atom 数(1) ≠ 推导(2) 即拒；正确推导=0001-r1/r2 两文件 |
| N4 acceptance sha 不同步（v85 sha=None / v87 F2 过期） | `test_n4_acceptance_sha_desync_both_ways` | 模板 live pins + 两类手工污染（None / 串sha） | 字段级 walk 拒 None（点名 v85 类）；语义等值重算拒过期（点名 v87 F2 类） |
| N5 测试污染真实 OUTPUT（T082 v80 式） | autouse `offline_and_write_sandbox` + `test_n5_polluting_write_into_real_output_is_blocked` | 真实正式输出路径 | T.write 沙箱化：写到 tmp/profile 目录外即 AssertionError；fixture 前后断言正式输出不存在 |
| N6 导入票白名单外重发 | `test_n6_import_ticket_resend_outside_whitelist` | 真 v90 `t023-evidence-import-v90.json`（0001-r1/0002-r1 已导入票）+ 真 v87 批 | 导入槽 a1 重发拒；a2 重试在 one-shot a1 白名单外拒；已派发身份重复拒 |

## 基线相对蓝本的有意收窄（非缺陷，README 申明）

1. **One-shot a1**：基线白名单只含 a1 首发发送。嵌套 retry session（v90 语义）、
   32768→65536 升档（duo v97 平顶决策）是**有意的扩展点**：需要时改
   `derived_send_whitelist` 并把 retry 预算写进 profile，而不是克隆整个 launcher。
   （P1-B 的限流自适应包装器也落在 `send_gated` 这一扩展点。）
2. **通道门为通用版**：state/event/image/source 四类通道等价（v90 `channel_report`
   语义）。游戏语义深化（T092 的 `channel_gate_v97.py` 十一场景逐场景门）继续作为
   profile 侧扩展点，门接口签名不变。
3. **单文件模板**：不引入包结构，保持"一个文件 + 一个 profile"可整体 sha 钉扎、
   可整体进审计。

## 组件 9：触发预检 trigger gate（2026-11-18 gate-branch，已批准实现）

与 channel gate 同层同构的**判票发送前本地检查**（`trigger_report`，纯本地零 API）。
对每个 scenario 检查 runtime 证据中的触发痕迹：

1. **actions 轨迹覆盖 plan 动作序列**：plan 场景的 `actions`（浮点 640.0）必须作为
   有序子序列出现在 runtime 轨迹（int 640，数值归一化比较；自适应/native 额外输入
   可穿插）。adaptive 场景 plan 动作为空，其触发痕迹 = 非空的实际决策轨迹。
2. **ready_js 达成快照**：`preparation.validated == true` 且带归档的 `readiness`
   快照（真实 v97 offline-run 显示 publication-wait 可把 initial_result 从 false
   等到 true，故以 validated 为准，不要求 initial_result）。
3. **observe 投影非空**：`events[].state`（observe_js 投影）或 `samples[].state`
   （sample_observe_js 投影）至少一条非空。

**检查不到触发痕迹的 case：不送判、标记 not_triggered、slots 记 UNKNOWN-with-reason。**
机制（不动冻结 actor）：

- `Guard.apply_trigger_gate`（mark_capture / mark_imported_capture 在 channel gate
  通过后调用）把 `trigger_report`/`trigger_problems`/`not_triggered`/`
  not_triggered_slots` 写进 **launch-state**（与 channel_report 同构，供审计）；
- 对 gated 槽位预写 `slots/<stem>.json`：`verdict=UNKNOWN`、`judgment_completed=false`、
  `preflight_error="not_triggered: <原因>"` —— 这是**冻结 driver 自己的**
  preflight_error 跳过契约（single 的缓存槽早退路径与 grouped 的 terminal 集合都会
  跳过它们），导入槽（字节钉扎）永不覆写；
- `reserve_call` 对 gated 场景的判票发送抛 **`NotTriggered`（ValueError 子类、
  非闩锁）**：driver 的 per-attempt 异常族恰好接住它，把槽记为 UNKNOWN-with-reason
  并继续下一个 case —— **不停批、零 API、可复判**（后续 continuation 按可变槽导入
  契约接管这些槽）；
- `verify_judgments` 把 gated 槽作为"已记录的 UNKNOWN-with-reason"审计（丢失标记
  或被派发都会被拒）；`verify_run_completion`/`verify_run_ledger`（自 launch() 抽出
  的可测方法）接受 **completed == planned − gated**、状态 NEEDS_RETRY（无 gated 时
  仍严格 COMPLETED），ledger 等于"白名单 − gated"。

保守性设计：channel gate 失败仍然是硬停（基线语义不变）；trigger gate 永不停批。
source 证据行（acquisition_mode=source / capture_status=source_only）与 channel
gate 同口径地按 source 证明放行。

## 组件 10：grouped + 复判预备分支（默认关闭，等 diagnostic-grouped-exp 三门槛结论）

**profile 一字段启用**：`policy.judgment_grouping = "single"（默认，现行为零变化）
| "grouped"（实验值）`。冻结 driver 自己的词汇是 `scene`（run_full_task_evaluation
仅认 single/scene）；launcher 的 manifest-policy 等值检查按
`DRIVER_GROUPING = {single: single, grouped: scene}` 映射，其余字段逐项相等。
实验过关后 MAIN 的启用面 = **新批 manifest 带 judgment_grouping=scene + 新 profile
带 grouped**（一个 profile 字段；模板无代码开关，分支语义即本地修改）。

grouped 模式（launcher 只做 gate/白名单/budget 适配，grouped 能力全部复用冻结
driver）：

- **白名单/预算 per-group 语义**：精确 group id 由 driver 的兼容性分桶自行枚举
  （`judgment-<group>-rN-a1`，group=单场景 case 集的单 repeat 切片），launcher 推导
  **包络**：组发送数 ≤ 计划新鲜槽数（最坏每 case 独立成组），`_rejudge_allowance`
  = 新鲜槽数（最坏每槽一复判），计入 `total_model_call_hard_ceiling`；grouped 禁止
  钉扎精确白名单（`guard.judgment_send_whitelist` 被拒），预算走
  `budget.rejudge_calls` 钉扎。`reserve_call` 校验组调用形态、成员
  （check_scope 必须是同一场景的冻结 (scenario, atom, case) 集）、重复身份与顶；
  `judgment-prepare` 是 driver 分组前的本地容量探针（prepare_only 零 API），不入
  ledger。run 后 `verify_judgments` 用保留的 `judgment-groups.json`（atomic-judge-
  groups/v1）对账：分组必须划分计划槽、每组单场景单 repeat、派发组 ⊆ 保留分组、
  派发覆盖 = 计划 − 导入 − not_triggered − driver 侧 preflight 丢弃；成员槽的接受
  票别名绑定组调用（`batch_attempt` 指回 `judgment-batches/<group>-a1.json`）。
- **发送前先跑触发预检（组件 9）**：gated 槽以 preflight_error 预写后，driver 的
  call_group 把它们排除出 pending（不进组合并调用）；对覆盖 gated 场景的组发送，
  guard 以非闩锁 `NotTriggered` 拒绝。
- **复判逻辑**：grouped 响应解析并 verify 后，`plan_rejudge_slots`（纯函数）对
  **verdict=UNKNOWN** 或 **所在组含 FAIL** 的每个槽排一个 single 复判
  （`judgment-<slot>-a2`，计入 budget；未送出/preflight 丢弃的槽不复判）。
  `Guard.schedule_rejudge` 把计划写进 launch-state 并落盘 `rejudge-plan.json`
  （continuation 契约：冻结 driver 对已接受票只复用回执，复判发送由拥有这些槽的
  continuation profile 派发——v90 imported-slot 白名单模式；本 run 内 guard 恰好
  接受这些 a2 名）。
- **双判独立性不变**：verify_judgments 断言同一 case 的两个 repeat 槽永不共享一次
  调用（两票两调用；single 模式沿用逐槽 invocation 唯一性）。

**默认 single 零变化**（回归证明）：`test_default_single_mode_is_byte_for_byte_
baseline` + 既有 18 项离线/2 项真实路径全绿；single profile 推导 rejudge=0、
拒收组调用名与 prepare 探针、manifest 绑定仍为 single、acceptance/limits 无
grouped 字段。

## 自验结果

- 2026-11-16 基线：离线 `18 passed`（~5s）；真实路径 `2 passed`（49.2s+2.3s）；
  `--check` 对真实 T092 v97 材料通过（三方等同、22 槽/70 硬顶、导入 review 零新调用）。
- 2026-11-18 gate-branch：离线 `33 passed`（原 18 + 触发预检三态×放行/拦截/标记
  与真实 v97 零误伤锚点 7 项 + grouped 推导/包络/复判/默认不变/触发交互 8 项）；
  真实路径 `2 passed`。
- 零 API、零凭据；全部历史工件只读（负向复现与真实材料锚点均引用原路径）。
