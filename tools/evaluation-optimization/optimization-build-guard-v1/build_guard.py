"""build_guard — 把 dns_preflight + build_budget 挂到 P0-A 基线 launcher 的
invoke 链（build 浪费治理三件套 3/3，集成适配器）。

目标链序（任务条款）：

    guard → dns_preflight → prescreen_gate → build_budget → invoke_json

在 P0-A 基线（optimization-launcher-baseline-v1/launch_template.py 的
``guarded_runner``）上的落法：先装本模块的包装（dns → prescreen → budget →
原始 invoke_json），再进 ``guarded_runner``——它进入时捕获的
``original_invoke`` 就是我们的包装，于是 guard 成为最外层：

    with build_guard.install_build_guard([driver, full, scene],
                                         preflight=pf, budget=bm,
                                         provider_config=cfg,
                                         gate_wrapper=gw):      # dns→prescreen→budget
        with guarded_runner(profile, modules, guard):            # guard 最外层
            ...
    # 实际调用顺序：guard.reserve_call/send_gated → dns_preflight →
    #              prescreen_gate（仅拦 review-1）→ build_budget（仅拦 build）→ invoke_json

分层职责互斥、全链穿透：

  - dns_preflight 层只对 **build 调用**（``build``/``build-N``，实证 build-1..4
    重试梯）做端点预检：``dns_window_closed`` 则 **不发 build**，抛
    ``BuildWindowClosed``（build 尝试预算零消耗——这正是"事前预检"对
    P1-B"事后自适应"的差别）；其余调用名纯穿透。成功 build 的时长回喂
    ``preflight.note_build_success``（缓存 TTL 自适应批次节奏，P6-3）；
    失败**仅在 DNS 相关**（``dns_preflight.is_dns_failure``）时作废成功
    缓存——budget/prescreen 拒绝与端点健康无关，不再作废（P6-3）。
  - prescreen_gate 层（optimization-builder-contract-v1/prescreen_gate.py，
    经 ``gate_wrapper=`` 组合进来）只拦 **首次独立 review 调用**，本层对
    build/其他调用纯穿透。
  - build_budget 层只对 **build 调用**做预算：计数超上限且无 MAIN 批准 →
    抛 ``BuildBudgetBlocked``（不发）；批准/未超 → 注入分档
    ``max_output_tokens``（仅当调用方未显式携带；P0-A 组件 4 以 env 钉扎
    选项的部署应设 ``inject_max_output_tokens=False``，绝不覆盖钉扎）。
    超时建议**只记录不覆盖**——P0-A 组件 1 把 timeout 绝对绑定到 policy
    （改了会被 guard 以 "Model condition changed" 响亮拒绝），所以 p75
    建议值落在事件账本与 ``BuildBudget.timeout_seconds`` 上，由操作员
    回填 profile。

零 API、零凭据、零网络：本文件只做组合；探测/transport 由
dns_preflight/build_budget 注入（测试用 synthetic_transport.py 合成）。
"""
from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

import build_budget
import dns_preflight

GUARD_SCHEMA = "build-guard/v1"
EVENTS_NAME = "build-guard-events.jsonl"
BUILD_NAME_RE = re.compile(r"build(?:-\d+)?")
BUILD_STAGE_NAMES = {"build", "build-1"}

InvokeFn = Callable[..., Awaitable[Any]]
GateWrapper = Callable[[InvokeFn], InvokeFn]  # gate(inner) -> wrapped inner


def is_build_call(name: str) -> bool:
    """build 阶段调用名（``build`` / ``build-1``..``build-4`` 重试梯）。"""
    return bool(BUILD_NAME_RE.fullmatch(str(name)))


class BuildWindowClosed(Exception):
    """dns_preflight 判定该 provider 的 DNS 窗口已关闭：build 不发。"""

    def __init__(self, result: "dns_preflight.PreflightResult") -> None:
        self.preflight_result = result
        super().__init__(
            f"dns_window_closed for provider {result.provider}: build not sent "
            f"({result.consecutive_failures} consecutive probe failures; "
            f"window recheck at {result.window.get('recheck_at')})")

    def as_dict(self) -> Dict[str, Any]:
        return {"error": "dns_window_closed",
                "preflight": self.preflight_result.as_dict()}


class BuildBudgetBlocked(Exception):
    """build_budget 拒绝：每父项 build 上限已到且无 MAIN 批准。"""

    def __init__(self, budget: "build_budget.BuildBudget") -> None:
        self.budget = budget
        super().__init__(
            f"build budget blocked for {budget.parent}: attempt "
            f"{budget.build_attempt} > cap {budget.builds_cap} without MAIN "
            f"approval (escalation recorded)")

    def as_dict(self) -> Dict[str, Any]:
        return {"error": "build_budget_blocked", "budget": self.budget.as_dict()}


# ---------------------------------------------------------------- resolvers
def _path_str(work: Any) -> str:
    return str(work).replace(os.sep, "/")


def default_parent_resolver(work: Any, name: str, kwargs: Dict[str, Any]) -> str:
    """父项身份：显式 kwargs['parent'] 优先，否则取 work 路径末两段（通用，
    不假设任何具体题号格式）。"""
    explicit = kwargs.get("parent")
    if isinstance(explicit, str) and explicit:
        return explicit
    parts = [p for p in _path_str(work).split("/") if p]
    if len(parts) >= 2:
        return "/".join(parts[-2:])
    if parts:
        return parts[-1]
    return "unknown-parent"


def default_spec_resolver(work: Any, name: str,
                          kwargs: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """build spec 启发式（通用，无题目硬编码）：

    kwargs['spec'] / kwargs['build_spec']（dict）→ 直接用；
    否则尝试读 ``work/spec.json``（存在才读，键名由
    build_budget.complexity_from_spec 宽松解析）；再无 → None（中档兜底）。
    """
    for key in ("spec", "build_spec"):
        value = kwargs.get(key)
        if isinstance(value, dict):
            return value
    spec_path = Path(str(work)) / "spec.json"
    if spec_path.is_file():
        try:
            data = json.loads(spec_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            return None
    return None


# ------------------------------------------------------------------- stack
class BuildGuardStack:
    """一次安装期的可观测句柄：计数、最后预算、暂停 provider、事件账本。"""

    def __init__(self, *, preflight, budget, state_dir: Optional[str],
                 order_log: Optional[List[str]]) -> None:
        self.preflight = preflight
        self.budget = budget
        self.state_dir = os.path.abspath(state_dir) if state_dir else None
        self.order_log = order_log
        self.builds_dispatched = 0
        self.builds_blocked_dns = 0
        self.builds_blocked_budget = 0
        self.builds_succeeded = 0
        self.last_budget: Optional[Dict[str, Any]] = None
        self.last_preflight: Optional[Dict[str, Any]] = None

    def paused_providers(self) -> List[str]:
        return list(self.preflight.paused_providers()) if self.preflight else []

    def completion_summary(self) -> Dict[str, Any]:
        return {
            "schema": GUARD_SCHEMA,
            "builds_dispatched": self.builds_dispatched,
            "builds_blocked_dns": self.builds_blocked_dns,
            "builds_blocked_budget": self.builds_blocked_budget,
            "builds_succeeded": self.builds_succeeded,
            "paused_providers": self.paused_providers(),
            "last_budget": self.last_budget,
            "last_preflight": self.last_preflight,
        }

    def emit(self, payload: Dict[str, Any]) -> None:
        if not self.state_dir:
            return
        os.makedirs(self.state_dir, exist_ok=True)
        path = os.path.join(self.state_dir, EVENTS_NAME)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False,
                                    sort_keys=True, default=str) + "\n")


# ------------------------------------------------------------ layer factory
def wrap_invoke_with_build_guard(
    original_invoke: InvokeFn,
    *,
    preflight: Optional["dns_preflight.EndpointPreflight"] = None,
    budget: Optional["build_budget.BuildBudgetManager"] = None,
    provider_config: Any = None,
    gate_wrapper: Optional[GateWrapper] = None,
    spec_resolver: Optional[Callable[[Any, str, Dict[str, Any]],
                                     Optional[Dict[str, Any]]]] = None,
    parent_resolver: Optional[Callable[[Any, str, Dict[str, Any]], str]] = None,
    inject_max_output_tokens: bool = True,
    stack: Optional[BuildGuardStack] = None,
    order_log: Optional[List[str]] = None,
    clock=None,
) -> InvokeFn:
    """构造完整 invoke 包装：dns_preflight → prescreen_gate → build_budget → original。

    ``gate_wrapper(inner) -> wrapped``：prescreen 门工厂（例：
    ``lambda inner: prescreen_gate.wrap_invoke_with_gate(inner, guard=guard,
    state_dir=d)``）。它包住 budget 层，保证 review-1 的静态预筛发生在
    invoke 之前、且与本模块的 build 拦截各管各的调用名。

    ``provider_config``：静态 dict，或 ``callable(work, name, kwargs) -> dict|None``
    （None = 该调用跳过 DNS 预检）。``preflight`` 为 None 时整层跳过。

    ``order_log``：可选轨迹列表——每层穿行时追加 ``dns:/prescreen:(由 gate
    记录)/budget:/invoke:`` 前缀标签，测试据此断言链序。
    """
    resolver = parent_resolver or default_parent_resolver
    specs = spec_resolver or default_spec_resolver
    tick = clock or dns_preflight.SystemClock()
    if stack is None and order_log is not None:
        stack = BuildGuardStack(preflight=preflight, budget=budget,
                                state_dir=None, order_log=order_log)

    # 组装顺序：budget 最内（贴着原始 invoke），gate 居中，dns 最外。
    async def budget_layer(work, prompt, name, harness, timeout, **kwargs):
        if stack is not None and stack.order_log is not None:
            stack.order_log.append("budget:" + str(name))
        if not is_build_call(name) or budget is None:
            if stack is not None and stack.order_log is not None:
                stack.order_log.append("invoke:" + str(name))
            return await original_invoke(work, prompt, name, harness, timeout,
                                         **kwargs)
        spec = dict(specs(work, name, kwargs) or {})
        spec.setdefault("parent", resolver(work, name, kwargs))
        if kwargs.get("main_approval") is not None:
            spec.setdefault("main_approval", kwargs["main_approval"])
        decision = budget.recommend_budget(spec)
        if stack is not None:
            stack.last_budget = decision.as_dict()
        if not decision.allowed:
            if stack is not None:
                stack.builds_blocked_budget += 1
                stack.emit({"event": "build_blocked_budget", "name": name,
                            **stack.last_budget})
            raise BuildBudgetBlocked(decision)
        if inject_max_output_tokens and "max_output_tokens" not in kwargs:
            kwargs["max_output_tokens"] = decision.max_output_tokens
        if stack is not None:
            stack.builds_dispatched += 1
            stack.emit({"event": "build_budgeted", "name": name,
                        "tier": decision.tier,
                        "max_output_tokens": decision.max_output_tokens,
                        "injected": inject_max_output_tokens
                        and "max_output_tokens" in kwargs,
                        "timeout_recommendation_seconds": decision.timeout_seconds,
                        "timeout_applied": False,
                        "timeout_note": ("advisory only - P0-A component 1 pins "
                                         "timeout to the frozen policy"),
                        **{"parent": decision.parent}})
        started = tick.mono()
        if stack is not None and stack.order_log is not None:
            stack.order_log.append("invoke:" + str(name))
        result = await original_invoke(work, prompt, name, harness, timeout,
                                       **kwargs)
        duration = tick.mono() - started
        budget.note_build_success(duration, parent=decision.parent)
        if stack is not None:
            stack.builds_succeeded += 1
            stack.emit({"event": "build_success_recorded", "name": name,
                        "parent": decision.parent,
                        "duration_seconds": duration,
                        "build_attempt": decision.build_attempt})
        return result

    gated = gate_wrapper(budget_layer) if gate_wrapper else budget_layer

    async def dns_layer(work, prompt, name, harness, timeout, **kwargs):
        if stack is not None and stack.order_log is not None:
            stack.order_log.append("dns:" + str(name))
        provider_cfg = None
        if preflight is not None and is_build_call(name):
            provider_cfg = (provider_config(work, name, kwargs)
                            if callable(provider_config) else provider_config)
        if provider_cfg is None:
            return await gated(work, prompt, name, harness, timeout, **kwargs)
        result = await preflight.check_endpoint(provider_cfg)
        if stack is not None:
            stack.last_preflight = result.as_dict()
        if result.decision == "dns_window_closed":
            if stack is not None:
                stack.builds_blocked_dns += 1
                stack.emit({"event": "build_blocked_dns_window_closed",
                            "name": name,
                            "provider": result.provider,
                            "attempts": len(result.attempts),
                            **result.as_dict()})
            raise BuildWindowClosed(result)
        try:
            started = tick.mono()
            result = await gated(work, prompt, name, harness, timeout, **kwargs)
        except BaseException as error:
            # [P6-3 修复②] 作废成功缓存仅在 DNS 相关失败时触发：budget/prescreen
            # 拒绝（BuildBudgetBlocked / 门禁异常）根本没碰到端点，与解析层健康
            # 无关；普通超时/连接层失败同样不代表 DNS 劣化。无差别作废会让
            # 30s+ 的有效缓存形同虚设（v8a E2：budget/prescreen 拒绝占失败
            # 主体，30s TTL 被实际废掉）。
            if provider_cfg is not None and dns_preflight.is_dns_failure(error):
                preflight.invalidate(provider_cfg)
            raise
        if provider_cfg is not None:
            # [P6-3 修复①] 成功 build 回喂时长：preflight 缓存 TTL 自适应
            # 批次节奏（max(cache_ttl_seconds, 2 × 上次成功 build 时长)）。
            preflight.note_build_success(provider_cfg, tick.mono() - started)
        return result

    return dns_layer


# --------------------------------------------------------------- installer
@contextmanager
def install_build_guard(
    modules,
    *,
    preflight: Optional["dns_preflight.EndpointPreflight"] = None,
    budget: Optional["build_budget.BuildBudgetManager"] = None,
    provider_config: Any = None,
    gate_wrapper: Optional[GateWrapper] = None,
    spec_resolver=None,
    parent_resolver=None,
    inject_max_output_tokens: bool = True,
    state_dir: Optional[str] = None,
    order_log: Optional[List[str]] = None,
    clock=None,
):
    """把 build guard 包装 patch 到各模块的 ``invoke_json``（可恢复）。

    用法见模块 docstring：先本安装（dns → prescreen → budget → invoke），
    再进 P0-A ``guarded_runner``（guard 变最外层），即得任务要求的链序
    guard → dns_preflight → prescreen_gate → build_budget → invoke_json。
    yield ``BuildGuardStack``（计数/暂停 provider/事件账本/完成摘要）。
    """
    module_list = list(modules)
    originals = []
    for module in module_list:
        if not hasattr(module, "invoke_json"):
            raise TypeError(f"module {module!r} has no invoke_json attribute")
        originals.append(module.invoke_json)
    stack = BuildGuardStack(preflight=preflight, budget=budget,
                            state_dir=state_dir, order_log=order_log)
    wrappers = [
        wrap_invoke_with_build_guard(
            original, preflight=preflight, budget=budget,
            provider_config=provider_config, gate_wrapper=gate_wrapper,
            spec_resolver=spec_resolver, parent_resolver=parent_resolver,
            inject_max_output_tokens=inject_max_output_tokens, stack=stack,
            clock=clock)
        for original in originals
    ]
    saved = []
    try:
        for module, wrapper in zip(module_list, wrappers):
            saved.append((module, module.invoke_json))
            module.invoke_json = wrapper
        yield stack
    finally:
        for module, original in saved:
            module.invoke_json = original


__all__ = [
    "is_build_call", "BUILD_STAGE_NAMES", "BUILD_NAME_RE",
    "BuildWindowClosed", "BuildBudgetBlocked", "BuildGuardStack",
    "wrap_invoke_with_build_guard", "install_build_guard",
    "default_parent_resolver", "default_spec_resolver",
]
