"""synthetic_transport — 零 API 合成探测/合成 build transport（三件套测试基座）。

全部结局脚本化、零网络、零凭据（与 P1-B
optimization-adaptive-throttle-v1/synthetic_transport.py 同一纪律）：

  探测侧（喂给 dns_preflight 的 probe_fn）：
    ok          一次 HEAD 成功（HTTP 200，~0.1s）
    dns         curl(6) 形态：``curl: (6) Could not resolve host: api.minimax.cn``，
                **0 秒即失败**——实证 76% build 失败中 ~90% 的主体形态
    connect     TCP 连接层失败
    timeout     探针 1s 超时
    http_500    端点可达但服务端不健康

  build 侧（喂给 build_guard 包装的原始 invoke_json）：
    success              200 + 解析后的候选 JSON
    dns_fail             0 秒 TransportFailure（curl 6 形态）——本应在 build 前
                         被 dns_preflight 拦下，负路径测试证明"没发出去"
    slow_window_timeout  65536 max_tokens 大包在慢服务窗口下 600s 超时——
                         实证 76% build 失败中 ~8% 的形态；build_budget 的
                         分档（16384/32768/65536，仅复杂 spec 顶格 64K）就是
                         为了不再让所有 build 背着 64K 大包
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from dns_preflight import FakeClock, ProbeOutcome

# ---- 实证形态常量（任务证据基线：step build 失败率 76%；其中 ~90% 瞬时 DNS、
#      ~8% 65536-token 慢窗口 600s 超时；锚点 diagnostic-anonymous-review-v4b/summary.md E2）
CURL_EXIT = 6
CURL6_DETAIL = "curl: (6) Could not resolve host: api.minimax.cn"
ONE_SIZE_FITS_ALL_TOKENS = 65536     # 被废除的一刀切 max_tokens
SLOW_WINDOW_TIMEOUT_SECONDS = 600.0  # 65536 大包慢窗口超时
TIER_TOKENS = (16384, 32768, 65536)  # build_budget 三分档（裁决 2026-11-16：复杂档顶格 64K）


# ------------------------------------------------------------ probe side
class ScriptedProbe:
    """按脚本依次返回探测结局的合成 probe_fn。

    耗尽后重复最后一个结局（确定性）；每次调用记录时刻与请求的探针超时。
    """

    def __init__(self, outcomes: Sequence[ProbeOutcome], *, clock=None) -> None:
        self.outcomes: List[ProbeOutcome] = list(outcomes)
        self.calls: List[Dict[str, Any]] = []
        self.clock = clock

    @property
    def call_count(self) -> int:
        return len(self.calls)

    async def __call__(self, provider_config: Dict[str, Any],
                       timeout_seconds: float) -> ProbeOutcome:
        index = min(len(self.calls), len(self.outcomes) - 1)
        self.calls.append({
            "provider": provider_config.get("provider"),
            "timeout_seconds": timeout_seconds,
            "at": self.clock.now() if self.clock else None,
        })
        return self.outcomes[index]


def ok_outcome(latency: float = 0.1, status: int = 200) -> ProbeOutcome:
    return ProbeOutcome(True, "ok", f"HTTP {status} (HEAD probe)",
                        http_status=status, latency_seconds=latency)


def dns_outcome() -> ProbeOutcome:
    # 实证形态：解析失败、0 秒、无 HTTP 应答
    return ProbeOutcome(False, "dns", CURL6_DETAIL, http_status=None,
                        latency_seconds=0.0)


def connect_outcome() -> ProbeOutcome:
    return ProbeOutcome(False, "connect", "curl(7)-equivalent: connection refused",
                        latency_seconds=0.05)


def timeout_outcome() -> ProbeOutcome:
    return ProbeOutcome(False, "timeout", "probe timed out before any response",
                        latency_seconds=1.0)


def http_500_outcome() -> ProbeOutcome:
    return ProbeOutcome(False, "http_status", "endpoint reachable but unhealthy",
                        http_status=503, latency_seconds=0.2)


def always_ok_probe() -> ScriptedProbe:
    return ScriptedProbe([ok_outcome()])


def dns_window_probe() -> ScriptedProbe:
    """3 连 DNS 失败——恰好触发 dns_window_closed。"""
    return ScriptedProbe([dns_outcome(), dns_outcome(), dns_outcome()])


def transient_dns_probe(failures: int = 2) -> ScriptedProbe:
    """瞬时 DNS 失败 ×N 后恢复——check 内退避重探应自愈、不关窗。"""
    return ScriptedProbe([dns_outcome() for _ in range(failures)] + [ok_outcome()])


class SleepRecorder:
    """async sleep 替身：记录每次请求的秒数并推进假钟（离线确定性）。"""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.requests: List[float] = []

    async def __call__(self, seconds: float) -> None:
        self.requests.append(float(seconds))
        self.clock.advance(float(seconds))

    @property
    def total_seconds(self) -> float:
        return sum(self.requests)


# ------------------------------------------------------------ build side
@dataclass
class BuildOutcome:
    """一次 build 调用的脚本化结局。"""

    kind: str  # "success" | "dns_fail" | "slow_window_timeout"
    duration_seconds: float = 120.0    # 成功 build 的典型时长（喂 p75 历史）
    output_tokens: int = 12000
    detail: str = ""


class BuildTransportFailure(Exception):
    """合成 build transport 失败（分类字段与实证 slot 记录同构）。"""

    def __init__(self, kind: str, detail: str, *,
                 elapsed_seconds: float = 0.0,
                 request_max_output_tokens: Optional[int] = None) -> None:
        self.kind = kind
        self.detail = detail
        self.elapsed_seconds = elapsed_seconds
        self.request_max_output_tokens = request_max_output_tokens
        super().__init__(f"{kind}: {detail}")


@dataclass
class BuildCallRecord:
    name: str
    timeout: float
    kwargs: Dict[str, Any]
    outcome: BuildOutcome
    at: Optional[float] = None


class SyntheticBuildInvoke:
    """脚本化 build invoke_json：成功返回解析 dict，失败抛 BuildTransportFailure。

    签名与 launcher invoke 链一致：``(work, prompt, name, harness, timeout, **kwargs)``。
    """

    def __init__(self, outcomes: Sequence[BuildOutcome], *, clock=None,
                 sleep_fn=None) -> None:
        self.outcomes: List[BuildOutcome] = list(outcomes)
        self.calls: List[BuildCallRecord] = []
        self.clock = clock
        self.sleep_fn = sleep_fn

    @property
    def call_count(self) -> int:
        return len(self.calls)

    async def __call__(self, work, prompt, name, harness, timeout, **kwargs):
        index = min(len(self.calls), len(self.outcomes) - 1)
        outcome = self.outcomes[index]
        self.calls.append(BuildCallRecord(
            name=name, timeout=timeout, kwargs=dict(kwargs), outcome=outcome,
            at=self.clock.now() if self.clock else None))
        if self.sleep_fn is not None:
            await self.sleep_fn(0)
        if outcome.kind == "success":
            return {
                "http_status": 200,
                "approved": True,
                "candidate": {"output_tokens": outcome.output_tokens},
                "duration_seconds": outcome.duration_seconds,
            }
        if outcome.kind == "dns_fail":
            raise BuildTransportFailure(
                "dns", CURL6_DETAIL, elapsed_seconds=0.0,
                request_max_output_tokens=kwargs.get("max_output_tokens"))
        if outcome.kind == "slow_window_timeout":
            raise BuildTransportFailure(
                "timeout",
                f"{ONE_SIZE_FITS_ALL_TOKENS}-token build timed out at "
                f"{SLOW_WINDOW_TIMEOUT_SECONDS:.0f}s in a slow service window",
                elapsed_seconds=SLOW_WINDOW_TIMEOUT_SECONDS,
                request_max_output_tokens=kwargs.get("max_output_tokens"))
        raise ValueError(f"unknown scripted kind: {outcome.kind!r}")


def healthy_build_script(count: int = 1, duration: float = 120.0) -> List[BuildOutcome]:
    return [BuildOutcome("success", duration_seconds=duration)
            for _ in range(count)]


def slow_window_script(count: int = 1) -> List[BuildOutcome]:
    """实证 ~8% 形态：65536 大包慢窗口 600s 超时。"""
    return [BuildOutcome("slow_window_timeout") for _ in range(count)]


def instant_dns_script(count: int = 1) -> List[BuildOutcome]:
    """实证 ~90% 形态：0 秒 DNS 失败（预检存在时根本轮不到它）。"""
    return [BuildOutcome("dns_fail") for _ in range(count)]


__all__ = [
    "ScriptedProbe", "always_ok_probe", "dns_window_probe", "transient_dns_probe",
    "ok_outcome", "dns_outcome", "connect_outcome", "timeout_outcome",
    "http_500_outcome", "SleepRecorder",
    "BuildOutcome", "BuildTransportFailure", "BuildCallRecord",
    "SyntheticBuildInvoke", "healthy_build_script", "slow_window_script",
    "instant_dns_script",
    "CURL_EXIT", "CURL6_DETAIL", "ONE_SIZE_FITS_ALL_TOKENS",
    "SLOW_WINDOW_TIMEOUT_SECONDS", "TIER_TOKENS",
]
