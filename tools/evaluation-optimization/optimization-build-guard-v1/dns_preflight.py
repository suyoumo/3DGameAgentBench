"""dns_preflight — build 调用前的 DNS/端点健康预检（build 浪费治理三件套 1/3）。

实证基础（diagnostic-anonymous-review-v4b/summary.md E2：step build 失败率 76%）：
76% 的 build 失败中 ~90% 是**瞬时 DNS 失败**——curl 退出码 6、
``api.minimax.cn`` 域名解析失败、**0 秒即失败**（连接根本没建立）。
这类失败毫无信息量却每次烧掉一次 build 尝试；正确做法是**在 build 发出之前**
先花 ~1 秒确认端点可达，不可达就不发 build，指数退避后重探，连续失败则
宣布该 provider 的 DNS 窗口关闭、暂停其 build 队列。

与 P1-B（optimization-adaptive-throttle-v1）的分工（刻意不同层）：

  P1-B throttle   = **事后自适应**：真实调用已被拒（429/1302/1308/0 字节）之后，
                    收缩 send gate 容量、退避、窗口暂停。它必须先**浪费一次调用**。
  本模块 preflight= **事前主动预检**：在 build 调用发出之前用轻量探测
                    （HEAD/OPTIONS ~1s，或 1-token completion）确认端点可达；
                    DNS 解析失败在 build 之前就被拦下，build 尝试预算零消耗。
  两者可叠加：preflight 管"发不发"，throttle 管"发了被拒之后怎么收缩"。

行为规约（对应任务条款）：

  1. 一次轻量 HTTP HEAD/OPTIONS（或 1-token completion）探测，探针超时
     ``probe_timeout_seconds``（默认 1.0s）。任何 2xx-4xx HTTP 应答都证明
     DNS+TCP+TLS+HTTP 全通（405 Method Not Allowed / 401 未带凭据同样是
     "可达"的证明）；5xx 视为服务端不健康（探测失败）。
  2. 探测失败 → 指数退避（5s/15s/45s）后重探：失败#1 → sleep 5s → 失败#2 →
     sleep 15s → 失败#3（**连续 3 次失败**）→ 标记 ``dns_window_closed`` 并
     暂停该 provider 的 build 队列；45s（退避表末位）为窗口关闭后的重探间隔，
     到点再探：成功 → 重开窗口，失败 → 保持关闭、再等 45s。
  3. 探测成功结果缓存，TTL 自适应批次节奏（P6-3 修复）：有效 TTL =
     ``max(cache_ttl_seconds, 2 × 上次成功 build 时长)``。build 适配器
     （build_guard）在每次 build 成功后回喂 ``note_build_success(provider_
     config, duration_seconds)``；无成功 build 记录时保持下限（默认 30s）。
     实证：build 中位间隔 178s，固定 30s TTL 的稳态命中率≈0%，探针时间
     被浪费；2× 成功时长让缓存窗口自动覆盖到下一次 build 的节奏。
     成功缓存**仅在 DNS 相关失败**（``is_dns_failure``：gaierror /
     curl(6) 形态文本）时作废——budget/prescreen 拒绝与端点健康无关，
     不再作废（P6-3 修复②）。
  4. 窗口状态（open/closed）落盘 ``preflight-window-state.json``（原子写），
     launcher 崩溃重启后 build 队列的暂停仍然生效；每次决策追加
     ``preflight-events.jsonl`` 事件账本（可审计复演）。

接口：``EndpointPreflight.check_endpoint(provider_config) -> PreflightResult``。

零 API、零凭据、零网络（测试态）：探测函数 ``probe_fn``、时钟 ``clock``、
睡眠 ``sleep_fn`` 全部可注入；默认探针 ``default_probe`` 是本模块唯一可能
触网的入口（裸 HEAD、不带任何凭据），离线测试从不调用它。
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

SCHEMA = "dns-preflight/v1"
WINDOW_STATE_SCHEMA = "dns-preflight-window-state/v1"
EVENTS_NAME = "preflight-events.jsonl"
WINDOW_STATE_NAME = "preflight-window-state.json"

# curl(1) 退出码 6 = "Couldn't resolve host"——实证 build 失败的主体形态。
CURL_EXIT_COULD_NOT_RESOLVE = 6

# [P6-3] 自适应缓存 TTL：有效 TTL = max(cache_ttl_seconds, 该倍数 × 上次成功
# build 时长)。2 倍让"成功 build 期间 + 与其等长的缓冲"都被缓存覆盖，
# 自动跟上 build 批次节奏（中位间隔 178s），无需手工调 TTL。
TTL_BUILD_DURATION_MULTIPLIER = 2.0

# [P6-3] DNS 相关失败签名（小写子串匹配，跨平台 curl(6)/getaddrinfo 文本形态）。
# 作废成功缓存只应发生在端点解析层劣化时；budget/prescreen 拒绝、普通超时、
# 连接层失败都不在此列。
DNS_FAILURE_SIGNATURES = (
    "could not resolve",            # curl: (6) Could not resolve host: ...
    "couldn't resolve",             # curl 原文 apostrophe 形态
    "name or service not known",    # Linux gaierror [Errno -2]
    "nodename nor servname",        # macOS gaierror [Errno 8]
    "temporary failure in name resolution",  # gaierror [Errno -3]
    "curl(6)", "curl: (6)",         # curl 退出码 6 的两种文本形态
    "getaddrinfo",                  # Python/socket 栈包裹的解析失败
)


# --------------------------------------------------------------------- clocks
class SystemClock:
    """真实时钟（生产默认）。"""

    def now(self) -> float:
        return time.time()

    def mono(self) -> float:
        return time.monotonic()


class FakeClock:
    """离线测试时钟：手动推进 wall 与 monotonic，保持二者同步偏移。"""

    def __init__(self, start_wall: float = 1763000000.0, start_mono: float = 0.0):
        self._wall = float(start_wall)
        self._mono = float(start_mono)

    def now(self) -> float:
        return self._wall

    def mono(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        self._wall += float(seconds)
        self._mono += float(seconds)


async def _system_sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


# ----------------------------------------------------------------- outcomes
@dataclass
class ProbeOutcome:
    """一次探测的结局（真实或合成）。"""

    ok: bool
    kind: str  # "ok" | "dns" | "connect" | "timeout" | "http_status" | "protocol" | "unknown"
    detail: str = ""
    http_status: Optional[int] = None
    latency_seconds: float = 0.0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok, "kind": self.kind, "detail": self.detail,
            "http_status": self.http_status,
            "latency_seconds": self.latency_seconds,
        }


ProbeFn = Callable[[Dict[str, Any], float], Any]  # (provider_config, timeout) -> ProbeOutcome | awaitable
SleepFn = Callable[[float], Awaitable[None]]


class PreflightConfig:
    """预检策略参数。默认值即任务条款：1s 探针 / 5-15-45 退避 / 连续 3 失败关窗 /
    成功缓存 TTL 下限 30s（P6-3：有效 TTL = max(cache_ttl_seconds,
    TTL_BUILD_DURATION_MULTIPLIER × 上次成功 build 时长)，由
    ``EndpointPreflight.note_build_success`` 回喂自学习）。"""

    def __init__(
        self,
        *,
        probe_timeout_seconds: float = 1.0,
        backoff_schedule: Sequence[float] = (5.0, 15.0, 45.0),
        consecutive_failures_to_close: int = 3,
        cache_ttl_seconds: float = 30.0,
        window_recheck_seconds: Optional[float] = None,
        probe_kind: str = "http_head",
    ) -> None:
        self.probe_timeout_seconds = float(probe_timeout_seconds)
        self.backoff_schedule = tuple(float(s) for s in backoff_schedule)
        self.consecutive_failures_to_close = int(consecutive_failures_to_close)
        self.cache_ttl_seconds = float(cache_ttl_seconds)
        self.probe_kind = str(probe_kind)
        if self.consecutive_failures_to_close < 1:
            raise ValueError("consecutive_failures_to_close must be >= 1")
        if len(self.backoff_schedule) < self.consecutive_failures_to_close:
            raise ValueError(
                "backoff_schedule must have at least consecutive_failures_to_close "
                f"entries (need {self.consecutive_failures_to_close}, "
                f"got {len(self.backoff_schedule)}); the final entry doubles as the "
                "closed-window recheck interval")
        if window_recheck_seconds is None:
            self.window_recheck_seconds = self.backoff_schedule[-1]
        else:
            self.window_recheck_seconds = float(window_recheck_seconds)
        if self.cache_ttl_seconds < 0:
            raise ValueError("cache_ttl_seconds must be >= 0")


def _provider_key(provider_config: Dict[str, Any]) -> Tuple[str, str]:
    """(provider, endpoint) 归一化键。provider 必填；endpoint 取 base_url/url。"""
    if not isinstance(provider_config, dict):
        raise ValueError("provider_config must be a dict")
    provider = provider_config.get("provider")
    if not provider or not isinstance(provider, str):
        raise ValueError("provider_config['provider'] (non-empty str) is required")
    endpoint = provider_config.get("base_url") or provider_config.get("url") or ""
    return provider, str(endpoint)


# ------------------------------------------------------------------ results
@dataclass
class PreflightResult:
    """check_endpoint 的返回值：决策 + 证据，可整体落账本。"""

    provider: str
    endpoint: str
    probe_kind: str
    decision: str            # "proceed" | "dns_window_closed"
    ok: bool
    source: str              # "probe" | "cache" | "window_state" | "window_recheck"
    attempts: List[Dict[str, Any]] = field(default_factory=list)
    latency_seconds: Optional[float] = None
    error: Optional[Dict[str, Any]] = None
    consecutive_failures: int = 0
    reopened: bool = False
    window: Dict[str, Any] = field(default_factory=dict)
    checked_at: float = 0.0

    @property
    def provider_paused(self) -> bool:
        return self.decision == "dns_window_closed"

    def as_dict(self) -> Dict[str, Any]:
        return {
            "schema": SCHEMA,
            "provider": self.provider,
            "endpoint": self.endpoint,
            "probe_kind": self.probe_kind,
            "decision": self.decision,
            "ok": self.ok,
            "source": self.source,
            "attempts": list(self.attempts),
            "latency_seconds": self.latency_seconds,
            "error": self.error,
            "consecutive_failures": self.consecutive_failures,
            "reopened": self.reopened,
            "provider_paused": self.provider_paused,
            "window": dict(self.window),
            "checked_at": self.checked_at,
        }


# ------------------------------------------------------------- default probe
def classify_exception(exc: BaseException) -> str:
    """把异常映射到探测失败类别（curl 语义对齐）。"""
    if isinstance(exc, socket.gaierror):
        return "dns"  # curl(6): Couldn't resolve host
    if isinstance(exc, (socket.timeout, TimeoutError, asyncio.TimeoutError)):
        return "timeout"
    if isinstance(exc, (ConnectionRefusedError, ConnectionResetError,
                        BrokenPipeError, ConnectionAbortedError)):
        return "connect"
    if isinstance(exc, OSError):
        return "connect"
    return "unknown"


def is_dns_failure(error: Optional[BaseException], *, max_depth: int = 6) -> bool:
    """异常（含其 cause/context 链）是否为 DNS 解析相关失败。

    [P6-3 修复②] 作废成功缓存的判据：只有解析层劣化（``socket.gaierror``，
    或消息里带 curl(6)/getaddrinfo 等签名）才说明"缓存的可达结论"可疑；
    budget/prescreen 拒绝（``BuildBudgetBlocked``、门禁异常）、普通超时、
    连接层失败与 DNS 无关，作废只会白扔仍有效的缓存。
    """
    if not isinstance(error, BaseException):
        return False
    seen = set()
    current: Optional[BaseException] = error
    depth = 0
    while current is not None and depth < max_depth and id(current) not in seen:
        seen.add(id(current))
        if classify_exception(current) == "dns":  # 含 socket.gaierror
            return True
        text = f"{type(current).__name__}: {current}".lower()
        if any(signature in text for signature in DNS_FAILURE_SIGNATURES):
            return True
        current = current.__cause__ or current.__context__
        depth += 1
    return False


def default_probe(provider_config: Dict[str, Any], timeout_seconds: float) -> ProbeOutcome:
    """生产默认探针：裸 HTTP HEAD（不带任何凭据），stdlib-only。

    这是本模块唯一可能触网的函数，且只由操作员代码显式启用；离线测试
    一律注入合成 probe_fn，从不调用它。2xx-4xx = 可达（含 401/403/404/405：
    DNS+TCP+TLS+HTTP 全通本身就是我们要的答案），5xx = 服务端不健康。
    """
    endpoint = provider_config.get("base_url") or provider_config.get("url")
    if not endpoint:
        raise ValueError("default_probe needs provider_config['base_url']")
    import http.client  # 延迟导入：离线使用本模块不加载网络栈

    parts = urlsplit(str(endpoint))
    host = parts.hostname
    if not host:
        raise ValueError(f"cannot parse host from endpoint: {endpoint!r}")
    started = time.monotonic()
    try:
        if parts.scheme == "https":
            conn = http.client.HTTPSConnection(host, parts.port or 443,
                                               timeout=timeout_seconds)
        elif parts.scheme == "http":
            conn = http.client.HTTPConnection(host, parts.port or 80,
                                              timeout=timeout_seconds)
        else:
            raise ValueError(f"unsupported scheme in endpoint: {endpoint!r}")
        path = parts.path or "/"
        try:
            conn.request("HEAD", path, headers={"User-Agent": "dns-preflight/1"})
            status = conn.getresponse().status
            conn.close()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - classify, never crash the gate
        kind = classify_exception(exc)
        detail = (f"curl({CURL_EXIT_COULD_NOT_RESOLVE})-equivalent {kind} failure: "
                  f"{type(exc).__name__}: {exc}") if kind == "dns" else (
            f"{kind} failure: {type(exc).__name__}: {exc}")
        return ProbeOutcome(ok=False, kind=kind, detail=detail,
                            latency_seconds=time.monotonic() - started)
    latency = time.monotonic() - started
    if status >= 500:
        return ProbeOutcome(ok=False, kind="http_status",
                            detail=f"endpoint reachable but unhealthy: HTTP {status}",
                            http_status=status, latency_seconds=latency)
    return ProbeOutcome(ok=True, kind="ok",
                        detail=f"HTTP {status} (any 2xx-4xx proves DNS+TCP+TLS+HTTP up)",
                        http_status=status, latency_seconds=latency)


# -------------------------------------------------------------------- engine
class EndpointPreflight:
    """每 provider 的预检引擎：缓存 / 退避重探 / 窗口关闭 / 账本 / 窗口落盘。

    单事件循环内使用（与 P1-B 相同的约定：临界区无 await，天然原子）。
    """

    def __init__(
        self,
        *,
        probe_fn: Optional[ProbeFn] = None,
        config: Optional[PreflightConfig] = None,
        clock=None,
        sleep_fn: Optional[SleepFn] = None,
        state_dir: Optional[str] = None,
    ) -> None:
        self.config = config or PreflightConfig()
        self.probe_fn = probe_fn  # None -> default_probe（唯一触网入口，显式启用）
        self.clock = clock or SystemClock()
        self.sleep_fn = sleep_fn or _system_sleep
        self.state_dir = os.path.abspath(state_dir) if state_dir else None
        # provider_key -> {"window": {...}, "cache": {...}}
        self._providers: Dict[str, Dict[str, Any]] = {}
        self._locks: Dict[str, asyncio.Lock] = {}
        self._load_window_state()

    # -- 键与状态 ---------------------------------------------------------
    def provider_key(self, provider_config: Dict[str, Any]) -> str:
        provider, endpoint = _provider_key(provider_config)
        return f"{provider}|{endpoint}"

    def _state(self, key: str) -> Dict[str, Any]:
        if key not in self._providers:
            self._providers[key] = {
                "window": {"state": "open", "closed_at": None,
                           "recheck_at": None, "consecutive_failures": 0},
                "cache": {"ok": None, "checked_at": None},
                # [P6-3] 批次节奏：上次成功 build 时长 -> 自适应缓存 TTL
                "build_rhythm": {"last_success_duration_seconds": None},
            }
        if "build_rhythm" not in self._providers[key]:  # 旧快照兼容
            self._providers[key]["build_rhythm"] = {
                "last_success_duration_seconds": None}
        return self._providers[key]

    def _lock_for(self, key: str) -> asyncio.Lock:
        if key not in self._locks:
            self._locks[key] = asyncio.Lock()
        return self._locks[key]

    # -- 主接口：check_endpoint(provider_config) -> PreflightResult --------
    async def check_endpoint(self, provider_config: Dict[str, Any]) -> PreflightResult:
        key = self.provider_key(provider_config)
        provider, endpoint = _provider_key(provider_config)
        async with self._lock_for(key):
            state = self._state(key)
            now = self.clock.now()
            # (a) 窗口关闭期：未到重探点 -> 直接拒绝（不探测、不发 build）
            if state["window"]["state"] == "closed":
                if now < (state["window"]["recheck_at"] or 0):
                    result = PreflightResult(
                        provider=provider, endpoint=endpoint,
                        probe_kind=self.config.probe_kind,
                        decision="dns_window_closed", ok=False,
                        source="window_state",
                        consecutive_failures=state["window"]["consecutive_failures"],
                        window=self._window_view(state, now),
                        checked_at=now,
                        error=state["window"].get("last_error"),
                    )
                    self._emit(result, event="window_closed_refusal")
                    return result
                # (b) 到点重探：成功 -> 重开；失败 -> 保持关闭、顺延 recheck
                outcome = await self._probe(provider_config)
                if outcome.ok:
                    state["window"] = {"state": "open", "closed_at": None,
                                       "recheck_at": None,
                                       "consecutive_failures": 0}
                    self._store_cache(state, now, outcome)
                    self._save_window_state()
                    result = PreflightResult(
                        provider=provider, endpoint=endpoint,
                        probe_kind=self.config.probe_kind,
                        decision="proceed", ok=True, source="window_recheck",
                        attempts=[outcome.as_dict()],
                        latency_seconds=outcome.latency_seconds,
                        reopened=True,
                        window=self._window_view(state, now),
                        checked_at=now,
                    )
                    self._emit(result, event="window_reopened")
                    return result
                state["window"]["consecutive_failures"] += 1
                state["window"]["recheck_at"] = now + self.config.window_recheck_seconds
                state["window"]["last_error"] = {
                    "kind": outcome.kind, "detail": outcome.detail,
                    "http_status": outcome.http_status}
                self._save_window_state()
                result = PreflightResult(
                    provider=provider, endpoint=endpoint,
                    probe_kind=self.config.probe_kind,
                    decision="dns_window_closed", ok=False,
                    source="window_recheck",
                    attempts=[outcome.as_dict()],
                    latency_seconds=outcome.latency_seconds,
                    error=state["window"]["last_error"],
                    consecutive_failures=state["window"]["consecutive_failures"],
                    window=self._window_view(state, now),
                    checked_at=now,
                )
                self._emit(result, event="window_recheck_failed")
                return result
            # (c) 窗口开放：成功缓存在有效 TTL 内直接复用（条款 3；P6-3：
            #     有效 TTL = max(cache_ttl_seconds, 2 × 上次成功 build 时长)）
            cache = state["cache"]
            if cache.get("ok") and now - cache["checked_at"] < self._effective_ttl_seconds(state):
                result = PreflightResult(
                    provider=provider, endpoint=endpoint,
                    probe_kind=self.config.probe_kind,
                    decision="proceed", ok=True, source="cache",
                    latency_seconds=cache.get("latency_seconds"),
                    consecutive_failures=0,
                    window=self._window_view(state, now),
                    checked_at=now,
                )
                self._emit(result, event="cache_hit")
                return result
            # (d) 现探：失败则 5s/15s 退避后重探，连续 3 次失败关窗（条款 2）
            attempts: List[Dict[str, Any]] = []
            failures = 0
            outcome: Optional[ProbeOutcome] = None
            while True:
                outcome = await self._probe(provider_config)
                attempts.append(outcome.as_dict())
                if outcome.ok:
                    break
                failures += 1
                state["window"]["consecutive_failures"] = failures
                if failures >= self.config.consecutive_failures_to_close:
                    break
                await self.sleep_fn(self.config.backoff_schedule[failures - 1])
            now = self.clock.now()
            if outcome is not None and outcome.ok:
                state["window"] = {"state": "open", "closed_at": None,
                                   "recheck_at": None, "consecutive_failures": 0}
                self._store_cache(state, now, outcome)
                self._save_window_state()
                result = PreflightResult(
                    provider=provider, endpoint=endpoint,
                    probe_kind=self.config.probe_kind,
                    decision="proceed", ok=True, source="probe",
                    attempts=attempts,
                    latency_seconds=outcome.latency_seconds,
                    window=self._window_view(state, now),
                    checked_at=now,
                )
                self._emit(result, event="probe_ok")
                return result
            # 连续 N 次失败 -> dns_window_closed，暂停该 provider 的 build 队列
            state["window"] = {
                "state": "closed", "closed_at": now,
                "recheck_at": now + self.config.window_recheck_seconds,
                "consecutive_failures": failures,
                "last_error": {"kind": outcome.kind if outcome else "unknown",
                               "detail": outcome.detail if outcome else "",
                               "http_status": outcome.http_status if outcome else None},
            }
            self._save_window_state()
            result = PreflightResult(
                provider=provider, endpoint=endpoint,
                probe_kind=self.config.probe_kind,
                decision="dns_window_closed", ok=False, source="probe",
                attempts=attempts,
                latency_seconds=outcome.latency_seconds if outcome else None,
                error=state["window"]["last_error"],
                consecutive_failures=failures,
                window=self._window_view(state, now),
                checked_at=now,
            )
            self._emit(result, event="dns_window_closed")
            return result

    # -- 辅助接口 ---------------------------------------------------------
    async def _probe(self, provider_config: Dict[str, Any]) -> ProbeOutcome:
        probe = self.probe_fn or default_probe
        value = probe(provider_config, self.config.probe_timeout_seconds)
        if asyncio.iscoroutine(value) or hasattr(value, "__await__"):
            value = await value
        if not isinstance(value, ProbeOutcome):
            raise TypeError(
                f"probe_fn must return ProbeOutcome, got {type(value).__name__}")
        return value

    def _store_cache(self, state: Dict[str, Any], now: float,
                     outcome: ProbeOutcome) -> None:
        state["cache"] = {"ok": True, "checked_at": now,
                          "latency_seconds": outcome.latency_seconds}

    def _window_view(self, state: Dict[str, Any], now: float) -> Dict[str, Any]:
        window = state["window"]
        return {
            "state": window["state"],
            "closed_at": window.get("closed_at"),
            "recheck_at": window.get("recheck_at"),
            "seconds_until_recheck": (
                max(0.0, window["recheck_at"] - now)
                if window.get("recheck_at") is not None else None),
        }

    def invalidate(self, provider_config: Dict[str, Any]) -> bool:
        """作废成功缓存。返回是否作废。

        [P6-3 修复②] 调用方应仅在 **DNS 相关失败**（``dns_preflight.
        is_dns_failure`` 为真）时调用——budget/prescreen 拒绝、普通超时与
        连接层失败不代表解析层劣化，作废只会丢掉仍有效的缓存。
        """
        key = self.provider_key(provider_config)
        state = self._providers.get(key)
        if state and state["cache"].get("ok"):
            state["cache"] = {"ok": None, "checked_at": None}
            return True
        return False

    # -- 自适应缓存 TTL（P6-3 修复①）--------------------------------------
    def note_build_success(self, provider_config: Dict[str, Any],
                           duration_seconds: float) -> float:
        """回喂一次成功 build 的时长；返回该 provider 的最新有效缓存 TTL。

        build_guard 在每个成功 build 之后调用。有效 TTL =
        ``max(cache_ttl_seconds, TTL_BUILD_DURATION_MULTIPLIER × 时长)``，
        自动适应 build 批次节奏（中位间隔 178s >> 固定 30s 下限）。时长
        <= 0 忽略（同步测试时钟不推进时不清空既有节奏）。节奏随窗口状态
        落盘，launcher 崩溃重启后自适应 TTL 不丢。
        """
        key = self.provider_key(provider_config)
        state = self._state(key)
        duration = float(duration_seconds)
        if duration > 0:
            state["build_rhythm"]["last_success_duration_seconds"] = duration
            self._append_event({
                "event": "build_success_noted", "provider_key": key,
                "duration_seconds": duration,
                "effective_cache_ttl_seconds": self._effective_ttl_seconds(state),
                "at": self.clock.now()})
            self._save_window_state()
        return self._effective_ttl_seconds(state)

    def effective_cache_ttl(self, provider_config: Dict[str, Any]) -> float:
        """该 provider 当前的有效缓存 TTL（无成功 build 记录时 = 配置下限）。"""
        return self._effective_ttl_seconds(self._state(self.provider_key(
            provider_config)))

    def _effective_ttl_seconds(self, state: Dict[str, Any]) -> float:
        duration = (state.get("build_rhythm") or {}).get(
            "last_success_duration_seconds")
        if duration is None:
            return self.config.cache_ttl_seconds
        return max(self.config.cache_ttl_seconds,
                   TTL_BUILD_DURATION_MULTIPLIER * float(duration))

    def reopen_provider(self, provider_config: Dict[str, Any]) -> bool:
        """操作员显式重开窗口（不经重探，与 P1-B reopen_provider_window 对齐）。"""
        key = self.provider_key(provider_config)
        state = self._providers.get(key)
        if not state or state["window"]["state"] != "closed":
            return False
        state["window"] = {"state": "open", "closed_at": None,
                           "recheck_at": None, "consecutive_failures": 0}
        self._save_window_state()
        self._append_event({"event": "operator_reopen", "provider_key": key,
                            "at": self.clock.now()})
        return True

    def provider_paused(self, provider_config: Dict[str, Any]) -> bool:
        state = self._providers.get(self.provider_key(provider_config))
        return bool(state) and state["window"]["state"] == "closed"

    def paused_providers(self) -> List[str]:
        return sorted(key for key, state in self._providers.items()
                      if state["window"]["state"] == "closed")

    def snapshot(self) -> Dict[str, Any]:
        return {
            "schema": WINDOW_STATE_SCHEMA,
            "providers": {
                key: {"window": dict(state["window"]), "cache": dict(state["cache"]),
                      "build_rhythm": dict(state.get("build_rhythm") or {
                          "last_success_duration_seconds": None})}
                for key, state in self._providers.items()
            },
        }

    # -- 账本与窗口落盘 ----------------------------------------------------
    def _emit(self, result: PreflightResult, *, event: str) -> None:
        payload = result.as_dict()
        payload["event"] = event
        self._append_event(payload)

    def _append_event(self, payload: Dict[str, Any]) -> None:
        if not self.state_dir:
            return
        os.makedirs(self.state_dir, exist_ok=True)
        path = os.path.join(self.state_dir, EVENTS_NAME)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")

    def _save_window_state(self) -> None:
        if not self.state_dir:
            return
        os.makedirs(self.state_dir, exist_ok=True)
        path = os.path.join(self.state_dir, WINDOW_STATE_NAME)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(self.snapshot(), handle, ensure_ascii=False, indent=1)
        os.replace(tmp, path)

    def _load_window_state(self) -> None:
        if not self.state_dir:
            return
        path = os.path.join(self.state_dir, WINDOW_STATE_NAME)
        if not os.path.isfile(path):
            return
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.loads(handle.read())
        except (OSError, ValueError):
            return  # 账本损坏不打断预检；最坏情况是多探一次
        if data.get("schema") != WINDOW_STATE_SCHEMA:
            return
        for key, state in (data.get("providers") or {}).items():
            window = state.get("window") or {}
            rhythm = state.get("build_rhythm") or {}
            last = rhythm.get("last_success_duration_seconds")
            self._providers[key] = {
                "window": {
                    "state": window.get("state") or "open",
                    "closed_at": window.get("closed_at"),
                    "recheck_at": window.get("recheck_at"),
                    "consecutive_failures": int(window.get("consecutive_failures") or 0),
                    **({"last_error": window["last_error"]}
                       if window.get("last_error") else {}),
                },
                "cache": {"ok": None, "checked_at": None},  # 缓存不跨进程
                # [P6-3] 批次节奏跨进程保留（缓存本身仍不跨进程）
                "build_rhythm": {"last_success_duration_seconds": (
                    float(last) if isinstance(last, (int, float))
                    and not isinstance(last, bool) and last > 0 else None)},
            }


# ----------------------------------------------------- module-level facade
_SHARED: Optional[EndpointPreflight] = None


async def check_endpoint(provider_config: Dict[str, Any],
                         **engine_kwargs: Any) -> PreflightResult:
    """便捷入口：模块级 ``check_endpoint(provider_config) -> PreflightResult``。

    首次调用建共享引擎（参数可透传）；后续复用同一实例，缓存/窗口状态在
    进程内连续。生产代码建议显式持有 ``EndpointPreflight`` 实例。
    """
    global _SHARED
    if engine_kwargs:
        return await EndpointPreflight(**engine_kwargs).check_endpoint(
            provider_config)
    if _SHARED is None:
        _SHARED = EndpointPreflight()
    return await _SHARED.check_endpoint(provider_config)


def main(argv=None) -> int:  # pragma: no cover - 操作员入口
    """CLI。``--probe`` 是唯一触网入口（裸 HEAD、零凭据）；``--self-check``
    纯离线：用脚本化结局冒烟整个引擎（可达/退避/关窗/缓存/重开）。"""
    import argparse

    parser = argparse.ArgumentParser(description=(
        "HardBench dns_preflight (build 浪费治理 1/3): pre-build DNS/endpoint "
        "health probe with 5/15/45 backoff, dns_window_closed, adaptive cache "
        "TTL (>=30s floor, 2x last successful build duration)"))
    parser.add_argument("--probe", metavar="PROVIDER_JSON",
                        help="network entry: probe this provider config "
                             "(bare HEAD, no credentials) - default_probe")
    parser.add_argument("--probe-kind", default="http_head",
                        choices=("http_head", "http_options", "one_token_completion"))
    parser.add_argument("--self-check", action="store_true",
                        help="offline smoke: scripted outcomes through the engine")
    args = parser.parse_args(argv)

    if args.self_check:
        import tempfile

        clock = FakeClock()

        async def fake_sleep(seconds: float) -> None:
            clock.advance(seconds)

        script = [
            ProbeOutcome(False, "dns", "curl(6)-equivalent: synthetic resolve failure"),
            ProbeOutcome(False, "dns", "curl(6)-equivalent: synthetic resolve failure"),
            ProbeOutcome(False, "dns", "curl(6)-equivalent: synthetic resolve failure"),
            ProbeOutcome(True, "ok", "HTTP 200", http_status=200, latency_seconds=0.2),
        ]
        cursor = {"i": 0}

        async def probe(_cfg, _timeout):
            outcome = script[cursor["i"] % len(script)]
            cursor["i"] += 1
            return outcome

        with tempfile.TemporaryDirectory() as tmp:
            engine = EndpointPreflight(probe_fn=probe, clock=clock,
                                       sleep_fn=fake_sleep, state_dir=tmp)
            cfg = {"provider": "self-check", "base_url": "https://example.invalid"}

            async def driver():
                first = await engine.check_endpoint(cfg)
                second = await engine.check_endpoint(cfg)  # 关窗期内直接拒绝
                assert first.decision == "dns_window_closed", first.as_dict()
                assert second.source == "window_state", second.as_dict()
                clock.advance(46)  # 过 45s 重探点；script 下一个是 ok
                third = await engine.check_endpoint(cfg)
                assert third.decision == "proceed" and third.reopened, third.as_dict()
                cached = await engine.check_endpoint(cfg)
                assert cached.source == "cache", cached.as_dict()
                # [P6-3] 自适应 TTL：成功 build 89s -> 有效 TTL 178s（>30s 下限）
                ttl = engine.note_build_success(cfg, 89.0)
                assert ttl == 178.0, ttl
                clock.advance(100)  # 早已过固定 30s，仍在 2×89s 内
                warm = await engine.check_endpoint(cfg)
                assert warm.source == "cache", warm.as_dict()
                clock.advance(79)   # 累计 179s > 178s -> 过期重探
                fresh = await engine.check_endpoint(cfg)
                assert fresh.source == "probe", fresh.as_dict()
                return True

            assert asyncio.run(driver())
        print("self-check OK: close -> refusal -> reopen -> cache -> adaptive ttl")
        return 0

    if args.probe:
        with open(args.probe, encoding="utf-8") as handle:
            cfg = json.loads(handle.read())
        outcome = default_probe(cfg, PreflightConfig().probe_timeout_seconds)
        print(json.dumps(outcome.as_dict(), ensure_ascii=False, indent=1))
        return 0 if outcome.ok else 1

    parser.print_help()
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
