# optimization-build-guard-v1 — build 浪费治理三件套（第 3 层快速止损）

HardBench37 评估协议优化（第 3 层快速止损）。日期：2026-11-16。
工作根目录：`/Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111`（下文相对路径基于此）。

## 实证基础

`diagnostic-anonymous-review-v4b/summary.md` E2：build 阶段是最大消耗与浪费源
——MiniMax provider 时间 820,159 调用秒中 build 占 58.6%，**55.0% build 调用失败**、
纯失败浪费 199,389s=55.4h，**step build 失败率 76%**。76% 的构成：

| 占比 | 形态 | 本目录对策 |
|---|---|---|
| ~90% | **瞬时 DNS 失败**：curl 退出码 6、`api.minimax.cn` 解析失败、**0 秒即失败**（连接从未建立） | `dns_preflight.py`：build 发出前 ~1s 预检，不可达不发 |
| ~8% | **65536 max_tokens 一刀切大输出**在慢服务窗口下 **600 秒超时** | `build_budget.py`：按复杂度分档 max_output_tokens + p75 超时 + 每父项 build 上限 3 |

零 API、零凭据、零网络（测试态）：探测函数/时钟/睡眠/transport 全部可注入，
全部行为由 `synthetic_transport.py` 合成复现，67 项测试全绿。

## 交付物

| 文件 | 内容 |
|---|---|
| `dns_preflight.py` | 三件套 1/3：build 前 DNS/端点健康预检——1s 轻量 HEAD/OPTIONS 探测；失败按 5s/15s/45s 指数退避重探；连续 3 次失败标记 `dns_window_closed` 并暂停该 provider 的 build 队列；成功结果缓存 TTL 自适应（`max(30s, 2×上次成功build时长)`，P6-3）；`is_dns_failure` 判据供作废缓存复用；窗口状态原子落盘 + 事件账本。接口 `check_endpoint(provider_config) -> PreflightResult` |
| `build_budget.py` | 三件套 2/3：build 输出预算——复杂度（atom 数×场景数）三档 max_output_tokens；超时=历史成功 build p75（<3 样本退 600s）；每父项 build 计数器+上限 3，超出需 MAIN 批准并记 escalation。接口 `recommend_budget(spec) -> BuildBudget` |
| `build_guard.py` | 三件套 3/3：集成适配器——把两件挂到 P0-A 基线 launcher 的 invoke 链 `guard → dns_preflight → prescreen_gate → build_budget → invoke_json`；`install_build_guard()` 上下文管理器 + `wrap_invoke_with_build_guard()` 包装工厂 |
| `synthetic_transport.py` | 零 API 合成基座：脚本化探测（ok/dns/connect/timeout/http_500，curl-6 形态逐字）+ 脚本化 build transport（success / 0 秒 dns_fail / 65536 大包 600s 慢窗口超时） |
| `test_dns_preflight.py` | 20 项：可达/不可达/退避序列（5,15）/关窗/关窗期拒绝/45s 重探重开/重探失败保持关窗/瞬时自愈/缓存 30s 过期/作废/窗口跨进程持久化/操作员重开/事件账本/自定义策略 |
| `test_build_budget.py` | 24 项：三分档边界（4/5/15/16）/atoms-only/列表键/兜底中档/p75 手算/地板与封顶/计数器 3 次+第 4 次拒绝+MAIN 批准放行/per-parent 隔离/状态持久化/事件账本/历史封顶 |
| `test_build_guard.py` | 23 项：正路径（预检缓存 1 次探测、分档注入 16384/32768/65536、显式 kwarg 不覆盖、timeout 不覆盖、非 build 穿透）/负路径（dns_window_closed 不发 build 不耗预算、cap 超限不发、MAIN kwarg 放行）/链序断言（guard→dns→prescreen→budget→invoke_json 精确顺序）/installer 恢复/慢窗口场景回放 |

运行：

```bash
cd optimization-build-guard-v1
python3 -m unittest test_dns_preflight test_build_budget test_build_guard -v
# 或 pytest test_dns_preflight.py test_build_budget.py test_build_guard.py
python3 -I dns_preflight.py --self-check     # 离线引擎冒烟
python3 -I build_budget.py --spec spec.json  # 离线预算建议
```

已验证：python3.9（系统）/ 3.11 / 3.13 三解释器、unittest 与 pytest 双运行器，
67/67 全绿（2026-11-16）。

## 1. dns_preflight.py — build 前主动预检

```python
result = await preflight.check_endpoint(provider_config)   # -> PreflightResult
# result.decision: "proceed" | "dns_window_closed"
```

行为（对应任务条款）：

1. **一次轻量探测**（默认 `http_head`，探针超时 1.0s；可选 `http_options` /
   `one_token_completion` 语义由注入的 probe_fn 实现）。任何 2xx-4xx HTTP 应答
   都算可达——不带凭据的 HEAD 收到 401/403/404/405 恰恰证明 DNS+TCP+TLS+HTTP
   全通；5xx 算"可达但不健康"（探测失败）。
2. **退避重探**：失败#1 → sleep 5s → 失败#2 → sleep 15s → 失败#3 = **连续 3
   次失败** → `decision="dns_window_closed"`，该 provider 的 build 队列暂停
   （`paused_providers()` 可查）。退避表末位 45s = 关窗后的重探间隔：到点再探，
   成功 → 重开窗口（`reopened=true`），失败 → 保持关闭、再等 45s。
3. **缓存 TTL 自适应**（P6-3 修复）：有效 TTL = `max(cache_ttl_seconds=30,
   2 × 上次成功 build 时长)`——适配器在每个成功 build 后回喂
   `preflight.note_build_success()`，缓存窗口自动跟上 build 批次节奏（实证
   build 中位间隔 178s，固定 30s 的稳态命中率≈0%）；节奏随窗口状态落盘，
   重启不丢。build 调用**仅在 DNS 相关失败**（`dns_preflight.is_dns_failure`：
   gaierror / curl(6) 形态）时作废缓存；budget/prescreen 拒绝与端点健康
   无关，不再作废。
4. **与 P1-B throttle 的分工**：throttle（`optimization-adaptive-throttle-v1`）
   是**事后自适应**——真实调用被 429/1302/1308/0 字节拒绝之后才收缩容量，
   必须先浪费一次调用；preflight 是**事前主动预检**——DNS 失败在 build 发出
   之前就被拦下，build 尝试预算零消耗。两者可叠加（一个管"发不发"，一个管
   "发了被拒之后怎么收缩"）。

状态与账本：窗口状态 `preflight-window-state.json`（tmp+`os.replace` 原子写，
launcher 崩溃重启后暂停仍然生效；缓存不跨进程）；每次决策追加
`preflight-events.jsonl`。`default_probe` 是本模块唯一可能触网的入口（裸
HEAD、零凭据），仅由操作员代码显式启用；离线测试一律注入合成 probe。

## 2. build_budget.py — build 输出预算

```python
budget = manager.recommend_budget(spec)     # -> BuildBudget
# spec: {"parent": "T0XX/CN#N", "atoms": 4, "scenarios": 3, ...}
```

1. **复杂度分档**（复杂度 = atom 数 × 场景数；`complexity_from_spec` 宽松解析
   atoms/atom_count/atomic_checks 与 scenarios/scenario_count，int 或 list 长度；
   scenarios 缺失按 1 计 = 纯 atom 数分档）：

   | 档 | 复杂度 | max_output_tokens |
   |---|---|---|
   | 简单 | score < 5 | 16384 |
   | 中等 | 5 ≤ score ≤ 15 | 32768 |
   | 复杂 | score > 15 | **65536** |

   分档值 = 冻结 driver 已认可的 token_budgets 阶梯等值对（16K/32K/64K）。
   **用户裁决 2026-11-16**：复杂档 65536（曾拟 49152 被否——无实证支持，历史
   多个 build/review 在 64K 处发生 64000 截断，复杂场景需要完整 64K）；配置
   层拒绝超过 64K 阶梯顶格的自造档位。废除的是"65536 **一刀切**"——简单/
   中等 spec 不再背着 64K 大包在慢窗口里陪跑超时（76% 中的 ~8% 形态）；
   spec 不可得时兜底中档 32768，绝不因"不知道"上 64K。
2. **超时 = 历史 p75**（线性插值）而非固定 600s：≥3 个成功 build 样本时
   `timeout_seconds = ceil(p75)`（floor 60s、可选 cap），`timeout_basis=
   "p75_history"`；样本不足退 600s fallback。历史随每次成功 build 自学习
   （`note_build_success`），封顶 200 样本。
3. **每父项计数器 + 上限 3**：第 4 个 build 起需要 `spec["main_approval"]`
   （如 `{"approved_by": "MAIN"}`）。无批准 → `allowed=false` + escalation
   事件 `build_cap_exceeded_escalation`（**拒绝不消耗名额**）；有批准 → 放行
   + 事件 `build_cap_exceeded_main_approved`。计数器与历史落盘
   `build-budget-state.json`（原子写，跨重启），全部决策/escalation 追加
   `build-budget-events.jsonl`。

## 3. build_guard.py — 集成适配器（链序）

```
guard → dns_preflight → prescreen_gate → build_budget → invoke_json
```

- **dns_preflight 层**只对 build 调用（`build`/`build-N`，覆盖实证 build-1..4
  重试梯）预检：`dns_window_closed` → 抛 `BuildWindowClosed`，**build 不发**。
- **prescreen_gate 层**经 `gate_wrapper` 组合真实 P0-B/P3-1 门（与
  `optimization-builder-contract-v1/prescreen_gate.wrap_invoke_with_gate` 已验证
  可组合）：只拦首次 review 调用，与 build 拦截各管各的调用名。
- **build_budget 层**只对 build 调用做预算：拒绝 → 抛 `BuildBudgetBlocked`；
  放行 → 注入分档 `max_output_tokens`（仅当调用方未显式携带；env 钉扎部署设
  `inject_max_output_tokens=False`）。**timeout 建议只记录不覆盖**——P0-A
  组件 1 把 timeout 绝对绑定冻结 policy，改了会被 guard 以 "Model condition
  changed" 响亮拒绝；p75 建议落在事件账本与 `BuildBudget.timeout_seconds`，
  由操作员回填 profile。

在 P0-A 基线（`optimization-launcher-baseline-v1/launch_template.py` 的
`guarded_runner`）上的标准落法——先装本模块，再进 `guarded_runner`，guard
自然成为最外层：

```python
import sys
import build_guard, dns_preflight, build_budget
sys.path.insert(0, str(HERE.parent / "optimization-builder-contract-v1"))
import prescreen_gate                                            # P3-1 门（目录名含 '-'，按路径导入）

pf = dns_preflight.EndpointPreflight(state_dir=str(HERE))       # 生产注入 default_probe
bm = build_budget.BuildBudgetManager(state_dir=str(HERE))

with build_guard.install_build_guard(
        [driver, full, scene],                                   # 有 invoke_json 的模块
        preflight=pf, budget=bm,
        provider_config={"provider": "minimax",
                         "base_url": "https://api.minimax.cn/v1"},
        gate_wrapper=lambda inner: prescreen_gate.wrap_invoke_with_gate(
            inner, guard=guard, state_dir=str(HERE)),
        spec_resolver=lambda work, name, kw: load_spec(work)) as stack:
    with guarded_runner(profile, modules, guard):                # P0-A 基线
        ...                                                      # launch()
# stack.completion_summary(): dispatch/blocked 计数、暂停 provider、最后预算
```

`BuildGuardStack` 提供 `completion_summary()` / `paused_providers()`；
`order_log` 参数可记录每层穿行轨迹（测试据此断言精确链序）。
build 成功时适配器回喂时长（自适应缓存 TTL）；build 失败**仅在 DNS 相关**
（`dns_preflight.is_dns_failure`）时作废该 provider 的成功缓存（下一个 build
重新预检）；budget/prescreen 拒绝不作废（P6-3）。

## 设计要点

- **零 API / 零凭据 / 零网络（测试态）**：probe_fn / clock / sleep_fn / transport
  全部注入；`FakeClock + SleepRecorder` 离线确定性推进退避与缓存时序。
- **通用性**：无任何本 37 题硬编码——provider 名、端点、work 路径、spec 键名
  全部由调用方给定（键名宽松解析，int/list 皆可）。
- **单事件循环临界区无 await**（与 P1-B 同约定），per-provider asyncio.Lock
  防并发重复探测。
- **原子写 + append-only 账本**：所有状态 tmp+`os.replace`；事件逐行 JSONL，
  可审计复演（preflight-events / build-budget-events / build-guard-events）。
- **python3.9 兼容**（无 match/新式 typing 语法），3.9/3.11/3.13 三解释器验证。

## 自验结果（2026-11-16）

- `test_dns_preflight`：20 passed；`test_build_budget`：24 passed；
  `test_build_guard`：23 passed（unittest 与 pytest 双运行器、3.9/3.11/3.13
  三解释器全绿，合计 67 项）。
- `dns_preflight.py --self-check` 离线冒烟通过（关窗→拒绝→重开→缓存）。
- 与真实 `prescreen_gate.wrap_invoke_with_gate` 组合验证通过（build 调用带
  分档 16384 注入、prescreen 层穿透无冲突）。
