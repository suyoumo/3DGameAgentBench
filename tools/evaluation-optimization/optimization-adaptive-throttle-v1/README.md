# optimization-adaptive-throttle-v1 — P1-B 限流自适应包装器

HardBench37 评估协议优化 P1-B 交付。基于本 session 实证的 provider 行为，把四类
故障映射为一张策略表，并在 launcher 的 send gate（`asyncio.Semaphore` 层）提供
**容量可动态收缩** 的包装。零 API、零凭据、零网络：全部行为由合成 transport
离线确定性复现（`FakeClock` + 注入 sleep），测试 37/37 绿。

## 交付物

| 文件 | 内容 |
|---|---|
| `adaptive_throttle.py` | 核心模块：错误分类器（429/1302/1308/0字节区分）→ 策略表 → `ShrinkableSemaphore`（可收缩信号量）→ `AdaptiveThrottle`（策略引擎 + 恢复点 + 事件账本）→ `AdaptiveSendGate`（drop-in send gate） |
| `launcher_integration.py` | 与 launcher send gate 的集成接口：`ThrottledGuard`（v89/v97 `Guard` 同构样例）、自由函数 `send_gated()`、`wrap_existing_semaphore()` |
| `synthetic_transport.py` | 零 API 合成 transport：按脚本复现四类实证故障，wire 字节逐字取自真实产物 |
| `test_adaptive_throttle.py` | 37 项测试：分类器单测 / 1308 重置解析单测 / 信号量收缩 / 每类错误的策略断言 / 端到端场景回放（v87/v97/v89/v75）/ launcher 集成回放 |

运行：`python3 -m unittest test_adaptive_throttle -v`（或 `pytest test_adaptive_throttle.py`）。
已验证：python3.9（系统）与 python3.11（homebrew）双解释器、unittest 与 pytest 双运行器全绿。

## 策略表 ← 本 session 实证事件引用

### 1. HTTP 429 + code 1302（账户级分钟限流）→ 并发减半 + 指数退避 30s 起

- **实证事件（风暴形态）**：2026-11-15T11:07Z，GLM duo v87（`preparation-glm-next3-v87-poincare`，
  并发 8）8 发判票中 **6 发被拒 HTTP 429 code 1302**，运行在 0004-r1 以
  `JudgeInfrastructureInterrupted` 终止。
  - wire 字节：`output-glm-next3-v87/T023/C7#3/invocations/809d96b2b4a349e09761ea13b121a37e/api-response.json`
    （`"code":"1302"`，message `[1302][您的账户已达到速率限制，请您控制请求频率][202611151907455470ac4b89464af7]`）
  - 汇总记录：`preparation-glm-next3-v90-poincare/rate-limit-incident-v90.json` `storm_1`：
    "6 of 8 concurrent judgment sends refused HTTP 429 code 1302"
  - 独立审核：`diagnostic-glm-duo-v87-independent-carson/`（并发 8 三处交叉校验）
- **策略**：`storm_window_seconds=60` 内 ≥`storm_threshold=2` 个 1302 判定为账户风暴 →
  容量减半（`max(min_capacity, capacity//2)`，8→4→2→1）+ 全局指数退避
  `backoff_base_seconds=30`、`×2`（30→60→120→240→480，`backoff_cap_seconds=600` 封顶）。
  **风暴闩锁**：退避生效期内抵达的后续拒收属同一场风暴（v87 的 6 连拒只减半一次，
  不叠加多轮减半）。退避过期后出现成功 → 下一场风暴退避重新从 30s 起算。
- **测试**：`Policy1302StormTests`（减半/指数/封顶/重置）、
  `ScenarioV87StormTests`（8 并发 6 拒回放 → 容量 8→4、退避 30s、无恢复点）。

### 2. HTTP 429 + code 1302（孤立、槽级）→ 单槽退避，不全局停

- **实证事件**：2026-11-15T19:40Z，GLM duo v97 槽 `0002-r2` 单发 429/1302，**同批其余判票
  全部 200，运行续走 313.9s** 后以该槽 `{'kind': 'rate_limit', 'slot': '0002-r2.json'}`
  终止。
  - wire 字节：`output-glm-duo-v97/T017/C6#8/judgment-0002-r2-a1-response-wire.bin`
    （request_id `20261116033957cae4ccb440aa4f9a`）
  - 终止记录：`output-glm-duo-v97/progress.json`
    （`error: Judge infrastructure interrupted: {'kind': 'rate_limit', 'slot': '0002-r2.json'}`，
    `wall_seconds_this_run: 313.9`）
- **策略**：窗口内 1302 数 < 阈值（其余并发发送成功）→ 只对该槽
  `slot_backoff_seconds=60` 冷却；容量不变、无全局暂停（其余槽继续放行）。
- **测试**：`Policy1302StormTests.test_isolated_1302_is_slot_backoff_only_v97`、
  `ScenarioV97IsolatedTests`（4 槽回放：1 拒 3 成，运行续走、`gate_max_in_flight=4`、
  仅失败槽冷却 60s）。

### 3. HTTP 429 + code 1308（五小时账户配额窗口）→ 解析重置时间戳 → 窗口暂停 + 恢复点落盘/载入

- **实证事件**：2026-11-15T12:08-12:09Z，v89 恢复派发 **7 连拒 1308**（6×a2 重试 +
  0005-r1 首发），报文内嵌可解析的重置点 `2026-11-15 21:41:40`；21:41:40 前
  send gate 4 并发无济于事（"the send gate of 4 could not and cannot fix an exhausted quota"）。
  - wire 字节（7 份同构）：`output-glm-next3-v90/T023/C7#3/judgment-000{1..5}*-a*-api-response.json`
    （message `[1308][已达到 5 小时的使用上限。您的限额将在 2026-11-15 21:41:40 重置。][202611152008426186deff7d7143fc]`）
  - 汇总记录：`preparation-glm-next3-v90-poincare/rate-limit-incident-v90.json` `storm_2`
    （7 个 request_id 逐槽在 `evidence`；`root_cause`；`lessons_entered_into_v90`）
  - 独立审核：`diagnostic-glm-duo-v89-independent-carson/`（retry session 原生语义、
    6a2+4a1 白名单、send gate 4）；`diagnostic-glm-duo-v90-independent-carson/`
- **策略**：`parse_1308_reset()` 解析报文重置点（默认本地时区，可 `assume_tz` 显式指定）→
  全局暂停至 `重置点 + quota_resume_margin_seconds(60s)`；报文无时间戳时兜底暂停
  `quota_fallback_pause_seconds=5h`；**同一窗口的后续 1308 幂等**（七连拒不延长暂停）。
  同时落盘恢复点 `throttle-recovery-checkpoint.json`（原子写）：
  `pending_slots`、容量快照、证据（code/request_id/报文）、`recovery_session`、
  **嵌套 session 恢复语义**（引用 v89/v90 先例：每次进一步拒收终局消耗该槽嵌套额度，
  再一轮恢复需新的 MAIN 签发 preparation；恢复点只恢复 gate 放行，不授权任何调用）。
  `restore()` 在新实例载入后保持暂停直到重置点+margin（v90 lesson: "dispatch only
  after the account window has actually reset"）。
- **测试**：`Parse1308ResetTests`（实证报文/显式时区/T 分隔/分钟精度/无时间戳→None/
  英文 reset 语序/尾括号 request_id 兜底）、`Policy1308WindowTests`（暂停 660s=600+60、
  恢复点 schema/pending_slots/evidence/嵌套语义注记、无时间戳兜底 5h、跨实例 restore）、
  `ScenarioV89WindowTests`（首发 1308 → 暂停+恢复点；其余 6 发被 gate 扣住至重置点后
  放行、全部 1308 拒绝——与实证七连拒同构）。

### 4. 0 字节硬超时（`_TransportFailure`/`kind=service`）→ 大包窗口关闭 + 建议错峰（小探针过 ≠ 大包过）

- **实证事件（MiniMax 大包服务窗口波动）**：T151/C5#1 判票批次
  （单调用硬超时 1200s，launcher `timeout=1200`）：
  - **v75**（2026-11-14T18:52-19:18Z，wall 1589.9s）：4 票大包 **1200s 硬超时、
    `response-wire.bin` 恰 0 字节**（`output-minimax-t151-c5-1-v75/T151/C5#1/invocations/*/response-wire.bin`
    4 份 0 字节），slot 记 `last_error_type=_TransportFailure / last_error_kind=service`
    （`slots/0003-r2.json`），父项 `{'kind': 'service', 'slot': '0003-r2.json'}` 终止
    （`progress.json`）。
  - **v76**（20:20Z 前后）：同批 5 票 **52.05-54.87s 全 200**
    （`output-minimax-t151-c5-1-v76/T151/C5#1/judgment-*-a1-process.json` 的
    `duration_seconds`）。
  - **v77**（23:28-23:56Z）：同批再派发**又 0 字节**（2 调用，
    `preparation-minimax-t151-c5-1-v77-laplace/launch-exit.json`：
    `first_failure: judgment-0001-r2-a1: dispatch failure`，STOPPED_NO_REFUND）。
  - 结论：**小探针过 ≠ 大包过**——服务窗口以小时为粒度波动，任何小流量健康信号
    都不能担保下一批大包。
- **策略**：`bytes_received==0` 且命中硬超时（或 `_TransportFailure`/service 形态）→
  关闭 provider 大包窗口 `zero_byte_cooldown_seconds=1800s` + 记录错峰建议
  （v75→v76→v77 波动链写入决策与账本）；`big_only=True`：**小探针仍可放行**（探测
  服务健康），但**探针成功不重开窗口**；窗口重开仅由 cooldown 到期或操作员显式
  `reopen_provider_window()`。
- **测试**：`ClassifierTests.test_classify_v75_zero_byte_hard_timeout`、
  `PolicyZeroByteTests`（窗口关闭 1800s、off-peak 建议含 v75 引用、探针放行、
  探针成功不重开、cooldown 到期重开）、
  `ScenarioV75ZeroByteTests`（1200s 0 字节回放端到端）。

### 5. 健康恢复（附属于策略 1）→ 容量保守 +1

- **实证依据**：v90 lessons（`rate-limit-incident-v90.json`）：窗口重置后
  "effective send concurrency cut to 2 (from 4) … the 10-send T023 ladder tolerates
  the added wall time"——收缩后保持保守。
- **策略**：连续 `recover_successes=6` 次成功且距上次收缩 ≥`recover_min_gap_seconds=600s` →
  容量 +1，上限 `initial_capacity`。
- **测试**：`PolicyZeroByteTests.test_capacity_recovers_after_healthy_streak`（4→2→3）。

## 集成接口（launcher send gate / Semaphore 层）

对照实证调用点 `preparation-glm-next3-v89-poincare/launch_main_once.py:565-566,618-626`
（`Guard.send_gate = asyncio.Semaphore(EFFECTIVE_SEND_CONCURRENCY)`；`send_gated`
在信号量内记账 `gate_in_flight/gate_max_in_flight`；完成时断言 `:916
gate_max_in_flight <= EFFECTIVE_SEND_CONCURRENCY`）：

```python
from launcher_integration import ThrottledGuard

guard = ThrottledGuard(EFFECTIVE_SEND_CONCURRENCY, provider="glm",
                       state_dir=str(HERE))          # HERE 下落账本+恢复点
result = await guard.send_gated_slot(               # 或 send_gated（匿名槽）
    "judgment-0002-r2-a1", invoke, ...,
    payload_bytes=len(wire), batch_size=len(slots))
...
assert all(guard.completion_assertions().values())   # 完成时断言（自适应版）
```

- `asyncio.Semaphore` 的裸 `async with self.send_gate:` 用法保持兼容（`AdaptiveSendGate`
  实现了 `__aenter__/__aexit__`）；带槽语义用 `gate.slot(name, payload_bytes=, batch_size=)`。
- 异常透传：`TransportFailure` 分类上报后**原样重抛**；闩锁/no-resume/no-refund 语义
  仍归 launcher。
- 既有 Guard 最小替换：`launcher_integration.wrap_existing_semaphore(guard.send_gate, ...)`。
- 断言上限仍是 *initial* capacity：收缩只会更严，不会放宽（对应 v89 冻结 policy
  并发不可变 + v90 有效并发只降不升的合取）。

## 设计要点

- **零 API / 零凭据**：模块不发起任何网络请求；只消费调用方上报的异常
  （`TransportFailure` 结构化字段）或结果（`record_failure/record_success`）。
- **可注入时间**：`SystemClock`/`FakeClock` + `sleep_fn` 注入；被扣住的 acquire 以
  “计算等待→sleep→重试”循环实现，测试中由假钟自推进，全离线确定性。
- **单事件循环内临界区无 await**：`ShrinkableSemaphore` 状态读写天然原子，无需锁。
- **事件账本**：`state_dir/throttle-events.jsonl` append-only（每行一个 JSON 事件：
  分类、决策、容量变化、退避、恢复点），供审核复演。
- **恢复点**：`state_dir/throttle-recovery-checkpoint.json`（tmp+`os.replace` 原子写）；
  schema `adaptive-throttle-recovery-checkpoint/v1`。

## 复现实证 wire（测试内嵌字节来源）

| 类别 | 来源文件（本仓库根相对路径） |
|---|---|
| 1302 | `output-glm-next3-v87/T023/C7#3/invocations/809d96b2b4a349e09761ea13b121a37e/api-response.json`；`output-glm-duo-v97/T017/C6#8/judgment-0002-r2-a1-response-wire.bin` |
| 1308 | `output-glm-next3-v90/T023/C7#3/judgment-0004-r2-a2-api-response.json`（7 份同构）；汇总 `preparation-glm-next3-v90-poincare/rate-limit-incident-v90.json` |
| 0 字节 | `output-minimax-t151-c5-1-v75/T151/C5#1/invocations/*/response-wire.bin`（4×0 字节）、`slots/0003-r2.json`、`progress.json`；v76 `judgment-*-a1-process.json`；v77 `launch-exit.json` |
| 事件语义 | v89/v90 嵌套恢复：`diagnostic-glm-duo-v89-independent-carson/README.md` §2 retry session；`rate-limit-incident-v90.json` lessons |
