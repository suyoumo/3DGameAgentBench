"""adaptive_throttle — HardBench37 评估协议优化 P1-B 限流自适应包装器。

本模块将本 session 实证过的四类 provider 故障映射为一张策略表，并在
launcher 的 send gate（asyncio.Semaphore 层）提供可动态收缩的包装：

  错误类                         策略（实证来源见 README.md）
  ------------------------------  -------------------------------------------
  HTTP 429 + code 1302           账户级分钟限流：并发减半 + 全局指数退避
  （账户风暴，≥2 并发拒绝）        30s 起、×2、封顶（v87 duo 8 并发 6/8 拒）
  HTTP 429 + code 1302（孤立）   槽级退避：单槽冷却，不全局停
  （其余并发发送均 200）           （v97 duo 槽 0002-r2 单槽 429，运行续走 313.9s）
  HTTP 429 + code 1308           五小时账户配额窗口：解析报文重置时间戳 →
                                  窗口暂停 + 落盘恢复点（嵌套 session 恢复
                                  语义引用 v89/v90 先例）
  0 字节硬超时（_TransportFailure  大包服务窗口关闭 + 建议错峰；小探针通过
  / kind=service）                 不重开窗口（v75→v76→v77 波动）

零 API、零凭据：模块只消费调用方上报的结果信号（异常或结构化字段），
不发起任何网络请求。时间与睡眠可注入，测试全部离线确定性运行。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections import deque
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

__all__ = [
    "CATEGORY_RATE_LIMIT_MINUTE_1302",
    "CATEGORY_QUOTA_WINDOW_1308",
    "CATEGORY_ZERO_BYTE_TIMEOUT",
    "CATEGORY_TRANSPORT_OTHER",
    "CATEGORY_LOCAL_CANCELLED",
    "CATEGORY_LOCAL_ERROR",
    "CATEGORY_SUCCESS",
    "TransportFailure",
    "FailureClassification",
    "classify_failure",
    "classify_exception",
    "parse_error_payload",
    "parse_1308_reset",
    "SystemClock",
    "FakeClock",
    "ShrinkableSemaphore",
    "AdaptiveThrottle",
    "AdaptiveSendGate",
    "POLICY_TABLE",
]

# --------------------------------------------------------------------------
# 错误类别（策略表主键）
# --------------------------------------------------------------------------

CATEGORY_RATE_LIMIT_MINUTE_1302 = "rate_limit_minute_1302"
CATEGORY_QUOTA_WINDOW_1308 = "quota_window_1308"
CATEGORY_ZERO_BYTE_TIMEOUT = "zero_byte_timeout"
CATEGORY_TRANSPORT_OTHER = "transport_other"
CATEGORY_LOCAL_CANCELLED = "local_cancelled"  # 本地取消：操作员停/父任务取消（C-T1 修复）
CATEGORY_LOCAL_ERROR = "local_error"          # 本地结构化失败：调用方异常，非 provider wire 信号（C-T2 修复）
CATEGORY_SUCCESS = "success"

# 策略表：每类错误 → 人类可读策略说明（真实参数在 AdaptiveThrottle 的默认值里）。
POLICY_TABLE: Dict[str, str] = {
    CATEGORY_RATE_LIMIT_MINUTE_1302: (
        "账户级分钟限流风暴：并发容量减半（下限 min_capacity），全局指数退避 "
        "30s→60s→120s…（封顶 backoff_cap_seconds）；孤立单槽 429 只做槽级冷却，"
        "不全局停 [v87 duo 6/8 并发拒；v97 duo 单槽 429 运行续走]"
    ),
    CATEGORY_QUOTA_WINDOW_1308: (
        "五小时账户配额窗口耗尽：解析报文重置时间戳 → 全局暂停到 重置点+margin；"
        "落盘恢复点（pending slots、证据 request_id、容量快照、嵌套 session 恢复"
        "语义引用 v89/v90）；恢复须窗口实际重置后由恢复点载入 [v89 七连拒 1308，"
        "重置点 2026-11-15 21:41:40；v90 lessons]"
    ),
    CATEGORY_ZERO_BYTE_TIMEOUT: (
        "大包 0 字节硬超时：标记 provider 大包服务窗口关闭 cooldown 秒 + 建议错峰；"
        "小探针（小 payload/小 batch）可放行探测但探针成功不重开窗口；窗口重开"
        "仅由 cooldown 到期或操作员显式重开 [v75 四票 1200s 0字节→v76 五票 52-55s"
        "→v77 又 0字节]"
    ),
    CATEGORY_TRANSPORT_OTHER: "其他传输错误：仅记录账本，不变更节流状态。",
    CATEGORY_LOCAL_CANCELLED: (
        "本地取消（操作员停/父任务取消/场景 watchdog）：既不是 provider 失败事件，"
        "也不触发任何容量收缩/暂停/槽冷却；账本单独记 local_cancelled 行"
        "[匿名代码评审 v3 C-T1：取消记账污染修复]"
    ),
    CATEGORY_LOCAL_ERROR: (
        "本地结构化失败（调用方 ValueError 等异常，非 provider wire 信号）：不计为"
        "success、不参与健康恢复（清零连续成功计数）、不变更容量；账本单独记 "
        "local_error 行 [匿名代码评审 v3 C-T2：drop-in 路径失败误恢复容量修复]"
    ),
    CATEGORY_SUCCESS: (
        "成功：连续成功 streak 达到阈值且距上次收缩足够久 → 容量 +1 恢复"
        "（上限 initial_capacity）[v90 将 4→2 后保持保守]"
    ),
}

# --------------------------------------------------------------------------
# 可注入时钟 / 睡眠
# --------------------------------------------------------------------------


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


def _default_sleep(seconds: float) -> Awaitable[None]:
    return asyncio.sleep(seconds)


# --------------------------------------------------------------------------
# 错误信号与分类器
# --------------------------------------------------------------------------


class TransportFailure(Exception):
    """合成/真实 transport 的统一失败异常。

    携带分类所需的结构化字段；body 可为 dict（anthropic 风格错误 JSON）
    或原始文本。零网络：字段由调用方填入。
    """

    def __init__(
        self,
        message: str = "",
        *,
        slot: Optional[str] = None,
        http_status: Optional[int] = None,
        body: Any = None,
        bytes_received: int = 0,
        elapsed_seconds: float = 0.0,
        hard_timeout_seconds: Optional[float] = None,
        error_type: Optional[str] = None,
        error_kind: Optional[str] = None,
        payload_bytes: Optional[int] = None,
        batch_size: Optional[int] = None,
    ) -> None:
        super().__init__(message or (error_type or "transport failure"))
        self.slot = slot
        self.http_status = http_status
        self.body = body
        self.bytes_received = int(bytes_received)
        self.elapsed_seconds = float(elapsed_seconds)
        self.hard_timeout_seconds = hard_timeout_seconds
        self.error_type = error_type
        self.error_kind = error_kind
        self.payload_bytes = payload_bytes
        self.batch_size = batch_size


from dataclasses import dataclass, field


@dataclass
class FailureClassification:
    """classify_failure 的输出：类别 + 证据 + 解析出的重置点。"""

    category: str
    code: Optional[str] = None
    message: Optional[str] = None
    request_id: Optional[str] = None
    reset_at_epoch: Optional[float] = None  # 1308 报文解析出的窗口重置时刻（wall epoch 秒）
    evidence: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "category": self.category,
            "code": self.code,
            "message": self.message,
            "request_id": self.request_id,
            "reset_at_epoch": self.reset_at_epoch,
            "evidence": self.evidence,
        }


# 1308 实证报文："[1308][已达到 5 小时的使用上限。您的限额将在 2026-11-15 21:41:40 重置。][id]"
_RESET_TS_PATTERNS = [
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M",
]
_RESET_TS_RE = re.compile(
    r"(?:重置|reset)[^0-9]{0,12}(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?)",
    re.IGNORECASE,
)
# 兜底：报文里任何“后面跟着 重置/reset 字样”的完整时间戳，或括号内完整时间戳。
_RESET_TS_FALLBACK_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?)(?:[^0-9]{0,6}(?:重置|reset))?",
    re.IGNORECASE,
)


def parse_1308_reset(message: str, *, assume_tz=None) -> Optional[datetime]:
    """从 1308 错误报文解析窗口重置时间戳。

    实证格式（v89/v90, request_id 202611152008426186deff7d7143fc 等）：
        "[1308][已达到 5 小时的使用上限。您的限额将在 2026-11-15 21:41:40 重置。][<id>]"
    报文本身无时区：默认按本地时区解释（v90 incident 记录为 "local"），
    可用 assume_tz（datetime.tzinfo）显式指定。解析失败返回 None。
    """
    if not message:
        return None
    match = _RESET_TS_RE.search(message)
    if match is None:
        # 无“重置”锚词时兜底取第一个完整时间戳
        match = _RESET_TS_FALLBACK_RE.search(message)
    if match is None:
        return None
    raw = match.group(1).replace("T", " ")
    for fmt in _RESET_TS_PATTERNS:
        try:
            parsed = datetime.strptime(raw, fmt.replace("T", " "))
        except ValueError:
            continue
        if assume_tz is not None:
            parsed = parsed.replace(tzinfo=assume_tz)
        else:
            parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return parsed
    return None


def parse_error_payload(body: Any) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """从 anthropic 风格错误体提取 (code, message, request_id)。

    实证体（v87/v97 1302、v89/v90 1308 完全同构）：
        {"type":"error","error":{"type":"rate_limit_error","code":"1302",
         "message":"[1302][…][<request_id>]"},"request_id":"<request_id>"}
    """
    code: Optional[str] = None
    message: Optional[str] = None
    request_id: Optional[str] = None
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            code = error.get("code") if isinstance(error.get("code"), (str, int)) else None
            message = error.get("message") if isinstance(error.get("message"), str) else None
        elif isinstance(error, str):
            message = error
        rid = body.get("request_id")
        if isinstance(rid, str):
            request_id = rid
    elif isinstance(body, str):
        message = body
        try:
            as_json = json.loads(body)
        except (ValueError, TypeError):
            as_json = None
        if isinstance(as_json, dict):
            code, message, request_id = parse_error_payload(as_json)
            if code is None and message is None:
                message = body
    # 非报文 JSON 的裸 message 也可能是实证括号形态 "[1302][…][<request_id>]"
    if code is None and message:
        head = re.match(r"\s*\[(\d{3,4})\]", message)
        if head:
            code = head.group(1)
    # 消息尾部 [request_id] 括号形态兜底（实证消息第三段就是 request_id）
    if message and request_id is None:
        tail = re.findall(r"\[([0-9a-f]{16,64})\]", message)
        if tail:
            request_id = tail[-1]
    if code is not None:
        code = str(code)
    return code, message, request_id


def classify_failure(
    *,
    http_status: Optional[int] = None,
    body: Any = None,
    bytes_received: int = 0,
    elapsed_seconds: float = 0.0,
    hard_timeout_seconds: Optional[float] = None,
    error_type: Optional[str] = None,
    error_kind: Optional[str] = None,
    assume_tz=None,
) -> FailureClassification:
    """把一次传输失败归类到策略表四类之一（纯函数，零 IO）。

    判定顺序（与实证形态一一对应）：
    1. 错误体 code==1308（HTTP 429 载荷）→ 五小时配额窗口；解析重置时间戳。
    2. 错误体 code==1302（HTTP 429 载荷）→ 账户分钟限流（风暴/孤立由
       AdaptiveThrottle 结合并发上下文决定作用域）。
    3. bytes_received==0 且已耗到硬超时（或 error_type/_kind 为
       _TransportFailure/service）→ 大包 0 字节超时（v75/v77 形态）。
    4. 其余 → transport_other（只记账不变策略）。
    """
    code, message, request_id = parse_error_payload(body)
    evidence: Dict[str, Any] = {
        "http_status": http_status,
        "code": code,
        "bytes_received": int(bytes_received),
        "elapsed_seconds": float(elapsed_seconds),
        "hard_timeout_seconds": hard_timeout_seconds,
        "error_type": error_type,
        "error_kind": error_kind,
    }
    if code == "1308":
        reset_dt = parse_1308_reset(message or "", assume_tz=assume_tz)
        return FailureClassification(
            category=CATEGORY_QUOTA_WINDOW_1308,
            code=code,
            message=message,
            request_id=request_id,
            reset_at_epoch=reset_dt.timestamp() if reset_dt is not None else None,
            evidence=evidence,
        )
    if code == "1302":
        return FailureClassification(
            category=CATEGORY_RATE_LIMIT_MINUTE_1302,
            code=code,
            message=message,
            request_id=request_id,
            evidence=evidence,
        )
    timeout_known = hard_timeout_seconds is not None and hard_timeout_seconds > 0
    hit_hard_timeout = timeout_known and elapsed_seconds >= 0.9 * float(hard_timeout_seconds)
    service_kind = error_kind == "service" or error_type == "_TransportFailure"
    if int(bytes_received) == 0 and (hit_hard_timeout or service_kind):
        return FailureClassification(
            category=CATEGORY_ZERO_BYTE_TIMEOUT,
            code=code,
            message=message,
            request_id=request_id,
            evidence=evidence,
        )
    return FailureClassification(
        category=CATEGORY_TRANSPORT_OTHER,
        code=code,
        message=message,
        request_id=request_id,
        evidence=evidence,
    )


def classify_exception(error: BaseException, *, assume_tz=None) -> FailureClassification:
    """从 TransportFailure（或一般异常）分类；供 send gate 的 __aexit__ 使用。

    asyncio.CancelledError 单独分类为 local_cancelled（C-T1 修复）：操作员
    停止/父任务取消不是 provider 失败事件，绝不能进 failure 账本或触发容量收缩。
    """
    if isinstance(error, asyncio.CancelledError):
        return FailureClassification(
            category=CATEGORY_LOCAL_CANCELLED,
            evidence={
                "local": True,
                "error_type": type(error).__name__,
                "note": "operator stop / parent task cancellation - not a provider failure",
            },
        )
    if isinstance(error, TransportFailure):
        return classify_failure(
            http_status=error.http_status,
            body=error.body,
            bytes_received=error.bytes_received,
            elapsed_seconds=error.elapsed_seconds,
            hard_timeout_seconds=error.hard_timeout_seconds,
            error_type=error.error_type or type(error).__name__,
            error_kind=error.error_kind,
            assume_tz=assume_tz,
        )
    return classify_failure(error_type=type(error).__name__, assume_tz=assume_tz)


# --------------------------------------------------------------------------
# ShrinkableSemaphore：容量可动态收缩/恢复的信号量（send gate 包装层）
# --------------------------------------------------------------------------


class _Waiter:
    """FIFO 等待队列的一个排队者（asyncio.Queue 同构：deque + 每 waiter 事件）。"""

    __slots__ = ("slot", "is_big", "event", "granted")

    def __init__(self, slot: Optional[str], is_big: bool) -> None:
        self.slot = slot
        self.is_big = is_big
        self.event = asyncio.Event()
        self.granted = False


class ShrinkableSemaphore:
    """asyncio.Semaphore 的可收缩替身。

    与 asyncio.Semaphore 的差异：
    - ``set_capacity(n)`` 可在飞行中动态收缩（在途超额自然排空后再放行）
      或恢复；收缩对已持有者不抢占，只约束后续 acquire。
    - ``pause_until(mono_deadline)`` / ``resume()``：全局暂停（1308 窗口）。
    - ``close_provider_window_until(mono_deadline, *, big_only=True)``：
      大包窗口关闭（0 字节超时）；``big_only=True`` 时小探针仍可 acquire
      （用于服务健康探测），``allow`` 依据 payload_bytes/batch_size 判定。
    - ``slot_cooldown(slot, mono_deadline)``：槽级冷却（孤立 429），其余槽
      不受影响。

    等待语义（C-T1 修复③，取代旧版 50ms 全员轮询）：
    - 等待者排 FIFO 队列（deque + 每等待者一个 Event，asyncio.Queue 同构）；
      容量释放时按队列顺序直接授予队首可授予者（无 ≤50ms 放行延迟地板，
      无饥饿——后到者不可能越过更早的容量竞争者）。
    - 被自身期限挡住（全局暂停/大包窗口/槽冷却）的等待者睡到自己的精确
      解禁点（可注入 sleep_fn），不阻塞其后的等待者（无队头阻塞）。
    - 只被容量挡住的等待者纯事件等待（零轮询）：release()/set_capacity()
      等状态变更会立即在同步临界区内完成授予并唤醒。

    实现说明：单事件循环内、临界区无 await，状态读写天然原子；期限等待
    统一经可注入的 sleep_fn 计算-睡眠，配合 FakeClock 确定性测试。
    """

    def __init__(
        self,
        capacity: int,
        *,
        clock=None,
        sleep_fn: Optional[Callable[[float], Awaitable[None]]] = None,
        big_payload_min_bytes: int = 8192,
        big_batch_min_size: int = 4,
    ) -> None:
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        self._capacity = int(capacity)
        self._in_flight = 0
        self._max_in_flight = 0
        self._clock = clock or SystemClock()
        self._sleep = sleep_fn or _default_sleep
        self._pause_until_mono: Optional[float] = None
        self._pause_reason: Optional[str] = None
        self._window_closed_until_mono: Optional[float] = None
        self._window_close_reason: Optional[str] = None
        self._slot_cooldown_until: Dict[str, float] = {}
        self._waiters: "deque[_Waiter]" = deque()
        self.big_payload_min_bytes = int(big_payload_min_bytes)
        self.big_batch_min_size = int(big_batch_min_size)

    # -- 基本属性 ----------------------------------------------------------
    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def in_flight(self) -> int:
        return self._in_flight

    @property
    def max_in_flight(self) -> int:
        return self._max_in_flight

    def set_capacity(self, new_capacity: int, *, reason: str = "") -> int:
        """收缩（或恢复）容量；返回新容量。不抢占在途持有者。"""
        if new_capacity < 1:
            raise ValueError("capacity must be >= 1")
        previous = self._capacity
        self._capacity = int(new_capacity)
        if reason:
            self._note(f"capacity {previous}->{self._capacity}: {reason}")
        self._pump()
        return self._capacity

    # -- 暂停 / 窗口 / 槽冷却 ----------------------------------------------
    def pause_until(self, mono_deadline: float, *, reason: str = "") -> None:
        current = self._pause_until_mono or float("-inf")
        self._pause_until_mono = max(current, float(mono_deadline))
        if reason:
            self._pause_reason = reason

    def resume(self) -> None:
        self._pause_until_mono = None
        self._pause_reason = None
        self._pump()

    def close_provider_window_until(
        self, mono_deadline: float, *, reason: str = "", big_only: bool = True
    ) -> None:
        current = self._window_closed_until_mono or float("-inf")
        self._window_closed_until_mono = max(current, float(mono_deadline))
        if reason:
            self._window_close_reason = reason
        self._big_only_window = big_only

    def reopen_provider_window(self) -> None:
        self._window_closed_until_mono = None
        self._window_close_reason = None
        self._pump()

    def slot_cooldown(self, slot: str, mono_deadline: float) -> None:
        current = self._slot_cooldown_until.get(slot, float("-inf"))
        self._slot_cooldown_until[slot] = max(current, float(mono_deadline))

    _big_only_window = True

    # -- 查询 ---------------------------------------------------------------
    def is_big_batch(self, *, payload_bytes: Optional[int], batch_size: Optional[int]) -> bool:
        if payload_bytes is not None and payload_bytes >= self.big_payload_min_bytes:
            return True
        if batch_size is not None and batch_size >= self.big_batch_min_size:
            return True
        return False

    def paused_for(self) -> float:
        """距全局暂停解除还剩多少秒（未暂停为 0）。"""
        if self._pause_until_mono is None:
            return 0.0
        return max(0.0, self._pause_until_mono - self._clock.mono())

    def window_closed_for(self) -> float:
        if self._window_closed_until_mono is None:
            return 0.0
        return max(0.0, self._window_closed_until_mono - self._clock.mono())

    def slot_cooldown_for(self, slot: str) -> float:
        deadline = self._slot_cooldown_until.get(slot)
        if deadline is None:
            return 0.0
        return max(0.0, deadline - self._clock.mono())

    def _note(self, text: str) -> None:  # 钩子：由 AdaptiveSendGate 覆写记账
        pass

    # -- acquire / release ---------------------------------------------------
    def _probe(
        self, slot: Optional[str], is_big: bool
    ) -> Tuple[bool, float, Optional[str]]:
        """判定此刻能否放行；不能则返回 (False, 需等待秒数, 挡住的原因)。

        原因 ∈ {"pause", "window", "slot", "capacity"}：前三个是等待者自身
        的期限（睡到精确解禁点），capacity 是排队竞争（由 release/_pump 授予）。
        """
        now = self._clock.mono()
        if self._pause_until_mono is not None and now < self._pause_until_mono:
            return False, max(0.05, self._pause_until_mono - now), "pause"
        window_closed = (
            self._window_closed_until_mono is not None
            and now < self._window_closed_until_mono
        )
        if window_closed and (is_big or not getattr(self, "_big_only_window", True)):
            return False, max(0.05, self._window_closed_until_mono - now), "window"
        if slot is not None:
            deadline = self._slot_cooldown_until.get(slot)
            if deadline is not None and now < deadline:
                return False, max(0.05, deadline - now), "slot"
        if self._in_flight >= self._capacity:
            return False, 0.05, "capacity"
        return True, 0.0, None

    def _wait_seconds(
        self, slot: Optional[str], is_big: bool
    ) -> Tuple[bool, float]:
        """判定此刻能否放行；不能则返回需等待的秒数（同步判定缝，测试兼容）。"""
        granted, wait, _reason = self._probe(slot, is_big)
        return granted, wait

    def _grant(self, waiter: _Waiter) -> None:
        """把一个已判定可放行的等待者出队并授予（同步临界区内调用）。"""
        try:
            self._waiters.remove(waiter)
        except ValueError:
            pass
        waiter.granted = True
        waiter.event.set()
        self._in_flight += 1
        self._max_in_flight = max(self._max_in_flight, self._in_flight)

    def _pump(self) -> None:
        """状态变更后：按 FIFO 顺序授予当前所有可授予的等待者。

        只被容量挡住的等待者不轮询——release()/set_capacity() 会在这里被
        同步授予；被自身期限挡住的等待者睡在精确解禁点上，不阻塞后来者。
        """
        for waiter in list(self._waiters):
            if not waiter.granted:
                granted, _wait, _reason = self._probe(waiter.slot, waiter.is_big)
                if granted:
                    self._grant(waiter)

    @property
    def waiting(self) -> int:
        """当前排队等待授予的数量（FIFO 队列长度；测试/观测用）。"""
        return sum(1 for w in self._waiters if not w.granted)

    async def acquire(
        self,
        slot: Optional[str] = None,
        *,
        payload_bytes: Optional[int] = None,
        batch_size: Optional[int] = None,
    ) -> None:
        is_big = self.is_big_batch(payload_bytes=payload_bytes, batch_size=batch_size)
        # 快路径：无人排队且此刻可放行 -> 立即授予（Semaphore 直通语义）
        if not self._waiters:
            granted, _wait, _reason = self._probe(slot, is_big)
            if granted:
                self._in_flight += 1
                self._max_in_flight = max(self._max_in_flight, self._in_flight)
                return
        waiter = _Waiter(slot, is_big)
        self._waiters.append(waiter)
        try:
            while not waiter.granted:
                granted, wait, reason = self._probe(slot, is_big)
                if granted:
                    # 可自授予蕴含此前无更早的容量竞争者（同一容量计数），
                    # 更早的期限阻塞者不被超越语义破坏（FIFO 公平性保持）。
                    self._grant(waiter)
                    return
                if reason == "capacity":
                    # 纯容量竞争：事件等待（零轮询），由 release/_pump 授予。
                    waiter.event.clear()
                    await waiter.event.wait()
                    continue
                # 自身期限（pause/window/slot）：睡到精确解禁点。
                await self._sleep(wait)
        except asyncio.CancelledError:
            if waiter.granted:
                # 授予发生在取消传播之间：把槽还回队列语义（不泄漏容量）。
                waiter.granted = False
                self._in_flight = max(0, self._in_flight - 1)
                self._pump()
            else:
                try:
                    self._waiters.remove(waiter)
                except ValueError:
                    pass
                self._pump()
            raise

    def release(self) -> None:
        if self._in_flight <= 0:
            raise RuntimeError("release() without acquire()")
        self._in_flight -= 1
        # FIFO 授予：容量一释放，队首可授予者立即拿到（无 50ms 延迟地板）。
        self._pump()

    async def __aenter__(self) -> "ShrinkableSemaphore":
        await self.acquire()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        self.release()
        return False


# --------------------------------------------------------------------------
# AdaptiveThrottle：策略引擎（消费分类结果，驱动 ShrinkableSemaphore）
# --------------------------------------------------------------------------

CHECKPOINT_SCHEMA = "adaptive-throttle-recovery-checkpoint/v1"
LEDGER_FILENAME = "throttle-events.jsonl"

# v90 嵌套恢复语义（rate-limit-incident-v90.json lessons_entered_into_v90）：
# 每次进一步拒收都会终局消耗该槽的嵌套额度；第四次恢复需要新的 MAIN 签发
# preparation。恢复点落盘只承载“窗口重置后可续”的事实，不授予任何新调用。
NESTED_RECOVERY_NOTE = (
    "nested recovery semantics per v89/v90: each further refusal terminally "
    "consumes that slot's nested allowance; another recovery round requires a "
    "new MAIN-signed preparation. This checkpoint resumes the *gate* only — "
    "it authorizes no model calls by itself."
)


@dataclass
class ThrottleConfig:
    """策略参数（默认值即策略表；全部来自实证，见 README）。"""

    initial_capacity: int = 4
    min_capacity: int = 1
    backoff_base_seconds: float = 30.0     # 1302：指数退避起点
    backoff_factor: float = 2.0            # 1302：30→60→120…
    backoff_cap_seconds: float = 600.0     # 1302 退避封顶
    storm_window_seconds: float = 60.0     # 该窗口内 ≥storm_threshold 个 1302 视为账户风暴
    storm_threshold: int = 2               # v87=6/8（风暴）；v97=1（孤立）
    slot_backoff_seconds: float = 60.0     # 孤立 429 的槽级冷却
    quota_resume_margin_seconds: float = 60.0   # 1308：重置点后再等的安全边际
    quota_fallback_pause_seconds: float = 5 * 3600.0  # 1308 报文无时间戳时的兜底暂停
    zero_byte_cooldown_seconds: float = 1800.0  # 0 字节：大包窗口关闭时长
    zero_byte_suggestion: str = (
        "big-batch service window closed; prefer off-peak dispatch — window "
        "fluctuates within hours (v75 0B/1200s -> v76 52-55s -> v77 0B again); "
        "a small probe passing does NOT reopen this window"
    )
    recover_successes: int = 6             # 连续成功多少次才考虑容量 +1
    recover_min_gap_seconds: float = 600.0  # 距上次收缩至少多久才恢复


class AdaptiveThrottle:
    """错误分类结果 → 策略表 → 信号量命令 + 恢复点 + 事件账本。"""

    def __init__(
        self,
        *,
        provider: str,
        semaphore: ShrinkableSemaphore,
        config: Optional[ThrottleConfig] = None,
        clock=None,
        sleep_fn: Optional[Callable[[float], Awaitable[None]]] = None,
        state_dir: Optional[str] = None,
        assume_tz=None,
        recovery_session: Optional[str] = None,
    ) -> None:
        self.provider = provider
        self.semaphore = semaphore
        self.config = config or ThrottleConfig()
        self._clock = clock or SystemClock()
        self._sleep = sleep_fn or _default_sleep
        self._state_dir = state_dir
        self._assume_tz = assume_tz
        self.recovery_session = recovery_session
        self._backoff_next = self.config.backoff_base_seconds
        self._backoff_until_mono: Optional[float] = None
        self._recent_1302: List[Tuple[float, str]] = []
        self._success_streak = 0
        self._last_shrink_mono: Optional[float] = None
        self._pending_slots: List[str] = []
        self._reset_at_epoch: Optional[float] = None
        self._quota_resume_after_epoch: Optional[float] = None
        self.events: List[Dict[str, Any]] = []

    # -- 事件账本（内存 + 可选 jsonl 落盘） --------------------------------
    def _emit(self, event: Dict[str, Any]) -> None:
        record = {
            "ts_epoch": self._clock.now(),
            "provider": self.provider,
            **event,
        }
        self.events.append(record)
        if self._state_dir:
            os.makedirs(self._state_dir, exist_ok=True)
            path = os.path.join(self._state_dir, LEDGER_FILENAME)
            # append-only 账本：直接追加单行 JSON（崩溃至多丢当行，不截断历史）
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")

    def _prune_1302_window(self, now_mono: float) -> List[Tuple[float, str]]:
        cutoff = now_mono - self.config.storm_window_seconds
        self._recent_1302 = [item for item in self._recent_1302 if item[0] >= cutoff]
        return self._recent_1302

    # -- 本地事件：取消 / 本地结构化失败（C-T1/C-T2 修复） --------------------
    def report_local_cancelled(self, slot: Optional[str] = None) -> Dict[str, Any]:
        """操作员停/父任务取消：账本单独记行，不动任何节流状态。

        与 provider 失败的区别（匿名评审 v3 C-T1）：取消不是 provider 健康
        信号——不进 failure 账本、不收缩容量、不清成功计数、不触发退避。
        """
        record = {
            "event": "local_cancelled",
            "category": CATEGORY_LOCAL_CANCELLED,
            "slot": slot,
            "action": "no_throttle_change",
            "reason": "operator stop / parent task cancellation - not a provider failure",
        }
        self._emit(record)
        return record

    def report_local_error(
        self,
        error: BaseException,
        *,
        slot: Optional[str] = None,
        payload_bytes: Optional[int] = None,
        batch_size: Optional[int] = None,
    ) -> Dict[str, Any]:
        """本地结构化失败（调用方 ValueError 等，非 TransportFailure）。

        与 success 的区别（匿名评审 v3 C-T2）：drop-in ``async with gate:`` 路径
        里 with 体抛出的本地异常绝不能计入健康恢复——清零连续成功计数，
        使“失败后的成功”无法拼出 recover_successes 条件去错误恢复容量。
        与 provider 失败的区别：非 wire 信号，不收缩容量/不暂停/不槽冷却。
        """
        self._success_streak = 0
        record = {
            "event": "local_error",
            "category": CATEGORY_LOCAL_ERROR,
            "error_type": type(error).__name__,
            "slot": slot,
            "payload_bytes": payload_bytes,
            "batch_size": batch_size,
            "action": "reset_success_streak_only",
        }
        self._emit(record)
        return record

    # -- 核心：上报一次失败 --------------------------------------------------
    def report_failure(
        self,
        classification: FailureClassification,
        *,
        slot: Optional[str] = None,
        payload_bytes: Optional[int] = None,
        batch_size: Optional[int] = None,
    ) -> Dict[str, Any]:
        """应用策略表；返回决策记录（含恢复点路径等）。"""
        category = classification.category
        if category == CATEGORY_LOCAL_CANCELLED:
            # 防御性分发：本地取消绝不能走 provider 失败路径（C-T1）。
            return self.report_local_cancelled(slot=slot)
        if category == CATEGORY_LOCAL_ERROR:
            # 防御性分发：本地失败只清成功计数，不变更容量（C-T2）。
            return self.report_local_error(
                ValueError(classification.message or "local error"),
                slot=slot, payload_bytes=payload_bytes, batch_size=batch_size)
        now_mono = self._clock.mono()
        now_wall = self._clock.now()
        decision: Dict[str, Any] = {
            "event": "failure",
            "category": category,
            "slot": slot,
            "classification": classification.as_dict(),
        }

        if category == CATEGORY_RATE_LIMIT_MINUTE_1302:
            self._recent_1302.append((now_mono, slot or "?"))
            window = self._prune_1302_window(now_mono)
            # 风暴闩锁：退避仍在生效期间抵达的拒收属于同一场风暴
            # （v87 单场 6/8 拒只减半一次；不在途内叠加多轮减半）
            latched = (
                self._backoff_until_mono is not None
                and now_mono < self._backoff_until_mono
            )
            is_storm = len(window) >= self.config.storm_threshold and not latched
            if is_storm:
                capacity_before = self.semaphore.capacity
                new_capacity = max(
                    self.config.min_capacity, capacity_before // 2
                )
                self.semaphore.set_capacity(
                    new_capacity, reason="1302 account storm: halve concurrency"
                )
                self._backoff_until_mono = now_mono + self._backoff_next
                self.semaphore.pause_until(
                    self._backoff_until_mono,
                    reason=f"1302 exponential backoff {self._backoff_next:g}s",
                )
                decision["action"] = "storm_halve_and_backoff"
                decision["capacity_before"] = capacity_before
                decision["capacity_after"] = new_capacity
                decision["backoff_seconds"] = self._backoff_next
                decision["storm_1302_in_window"] = len(window)
                self._backoff_next = min(
                    self._backoff_next * self.config.backoff_factor,
                    self.config.backoff_cap_seconds,
                )
                self._last_shrink_mono = now_mono
                self._success_streak = 0
            elif latched and len(window) >= self.config.storm_threshold:
                decision["action"] = "storm_already_latched"
                decision["storm_1302_in_window"] = len(window)
                self._success_streak = 0
            else:
                # 孤立 429（v97 槽级）：只冷却该槽，不全局停、不减并发
                self.semaphore.slot_cooldown(
                    slot or "?", now_mono + self.config.slot_backoff_seconds
                )
                decision["action"] = "slot_backoff_only"
                decision["slot_backoff_seconds"] = self.config.slot_backoff_seconds

        elif category == CATEGORY_QUOTA_WINDOW_1308:
            self._reset_at_epoch = classification.reset_at_epoch
            if classification.reset_at_epoch is not None:
                resume_after = (
                    classification.reset_at_epoch
                    + self.config.quota_resume_margin_seconds
                )
                pause_seconds = max(1.0, resume_after - now_wall)
            else:
                resume_after = now_wall + self.config.quota_fallback_pause_seconds
                pause_seconds = self.config.quota_fallback_pause_seconds
            # 幂等：同一窗口（同一重置点）的后续 1308 拒收不延长暂停
            # （v89 七连拒全部落在同一个五小时窗口，重置点只有一个）
            same_window = (
                self._quota_resume_after_epoch is not None
                and abs(self._quota_resume_after_epoch - resume_after) < 1e-6
            )
            if not same_window:
                self.semaphore.pause_until(
                    now_mono + pause_seconds, reason="1308 five-hour quota window"
                )
                self._quota_resume_after_epoch = resume_after
            if slot and slot not in self._pending_slots:
                self._pending_slots.append(slot)
            checkpoint_path = self.save_recovery_checkpoint(
                reason="quota_window_1308",
                classification=classification,
                resume_after_epoch=resume_after,
            )
            decision["action"] = "window_pause_and_checkpoint"
            decision["reset_at_epoch"] = classification.reset_at_epoch
            decision["resume_after_epoch"] = resume_after
            decision["pause_seconds"] = pause_seconds
            decision["checkpoint_path"] = checkpoint_path
            self._success_streak = 0

        elif category == CATEGORY_ZERO_BYTE_TIMEOUT:
            is_big = self.semaphore.is_big_batch(
                payload_bytes=payload_bytes, batch_size=batch_size
            )
            deadline = now_mono + self.config.zero_byte_cooldown_seconds
            self.semaphore.close_provider_window_until(
                deadline,
                reason="0-byte hard timeout on big batch",
                big_only=True,
            )
            decision["action"] = (
                "close_big_batch_window" if is_big else "close_window_seen_small"
            )
            decision["window_cooldown_seconds"] = self.config.zero_byte_cooldown_seconds
            decision["suggestion"] = self.config.zero_byte_suggestion
            decision["big_batch"] = is_big
            if slot and slot not in self._pending_slots:
                self._pending_slots.append(slot)
            self._success_streak = 0

        else:
            decision["action"] = "log_only"

        self._emit(decision)
        return decision

    # -- 成功上报：保守容量恢复 ---------------------------------------------
    def report_success(self, slot: Optional[str] = None) -> Dict[str, Any]:
        now_mono = self._clock.mono()
        self._success_streak += 1
        decision: Dict[str, Any] = {
            "event": "success",
            "slot": slot,
            "streak": self._success_streak,
        }
        # 退避已过期且有新成功 → 下一场风暴的指数退避重新从基数起算
        if (
            self._backoff_until_mono is not None
            and now_mono >= self._backoff_until_mono
        ):
            self._backoff_next = self.config.backoff_base_seconds
            self._backoff_until_mono = None
        gap_ok = (
            self._last_shrink_mono is None
            or (now_mono - self._last_shrink_mono)
            >= self.config.recover_min_gap_seconds
        )
        if (
            self.semaphore.capacity < self.config.initial_capacity
            and self._success_streak >= self.config.recover_successes
            and gap_ok
        ):
            capacity_before = self.semaphore.capacity
            self.semaphore.set_capacity(
                min(self.config.initial_capacity, capacity_before + 1),
                reason="healthy streak recovery",
            )
            decision["action"] = "capacity_recover"
            decision["capacity_before"] = capacity_before
            decision["capacity_after"] = self.semaphore.capacity
            self._success_streak = 0
        else:
            decision["action"] = "none"
        self._emit(decision)
        return decision

    # -- 恢复点：落盘 / 载入 --------------------------------------------------
    def save_recovery_checkpoint(
        self,
        *,
        reason: str,
        classification: Optional[FailureClassification] = None,
        resume_after_epoch: Optional[float] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        if not self._state_dir:
            return None
        os.makedirs(self._state_dir, exist_ok=True)
        checkpoint = {
            "schema": CHECKPOINT_SCHEMA,
            "provider": self.provider,
            "created_at_epoch": self._clock.now(),
            "reason": reason,
            "reset_at_epoch": (
                classification.reset_at_epoch if classification else self._reset_at_epoch
            ),
            "resume_after_epoch": resume_after_epoch,
            "capacity_snapshot": self.semaphore.capacity,
            "initial_capacity": self.config.initial_capacity,
            "pending_slots": list(self._pending_slots),
            "recovery_session": self.recovery_session,
            "nested_recovery_semantics": NESTED_RECOVERY_NOTE,
            "probe_policy": "small probe success does not reopen a closed big-batch window",
            "evidence": classification.as_dict() if classification else None,
            "extra": extra or {},
        }
        path = os.path.join(self._state_dir, "throttle-recovery-checkpoint.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(checkpoint, handle, ensure_ascii=False, sort_keys=True, indent=2)
        os.replace(tmp, path)
        self._emit({"event": "checkpoint_saved", "path": path, "reason": reason})
        return path

    def restore(self, checkpoint_path: str) -> Dict[str, Any]:
        """从恢复点载入：恢复容量快照与暂停，直到窗口实际重置之后。

        v90 lesson："dispatch only after the account window has actually reset"
        ——载入本身不授权任何调用；gate 只在 resume_after 之后放行。
        """
        with open(checkpoint_path, "r", encoding="utf-8") as handle:
            checkpoint = json.load(handle)
        if checkpoint.get("schema") != CHECKPOINT_SCHEMA:
            raise ValueError(f"unknown checkpoint schema: {checkpoint.get('schema')!r}")
        now_mono = self._clock.mono()
        now_wall = self._clock.now()
        self.semaphore.set_capacity(
            max(1, int(checkpoint.get("capacity_snapshot") or self.config.min_capacity)),
            reason="restored from recovery checkpoint",
        )
        resume_after = checkpoint.get("resume_after_epoch")
        if resume_after is not None:
            pause_seconds = max(1.0, float(resume_after) - now_wall)
            self.semaphore.pause_until(
                now_mono + pause_seconds, reason="restored 1308 window pause"
            )
        self._pending_slots = list(checkpoint.get("pending_slots") or [])
        self._reset_at_epoch = checkpoint.get("reset_at_epoch")
        record = {
            "event": "checkpoint_restored",
            "path": checkpoint_path,
            "pending_slots": list(self._pending_slots),
            "resume_after_epoch": resume_after,
        }
        self._emit(record)
        return checkpoint

    # -- 状态快照 / 完成时断言素材 -------------------------------------------
    def snapshot(self) -> Dict[str, Any]:
        sem = self.semaphore
        return {
            "provider": self.provider,
            "capacity": sem.capacity,
            "in_flight": sem.in_flight,
            "max_in_flight": sem.max_in_flight,
            "initial_capacity": self.config.initial_capacity,
            "paused_for_seconds": sem.paused_for(),
            "window_closed_for_seconds": sem.window_closed_for(),
            "pending_slots": list(self._pending_slots),
            "reset_at_epoch": self._reset_at_epoch,
            "backoff_next_seconds": self._backoff_next,
        }


# --------------------------------------------------------------------------
# AdaptiveSendGate：launcher send gate 的 drop-in 包装
# --------------------------------------------------------------------------


class AdaptiveSendGate:
    """``asyncio.Semaphore`` 的 drop-in 替身（launcher 集成接口）。

    对应 v89/v97 launcher 的::

        self.send_gate = asyncio.Semaphore(EFFECTIVE_SEND_CONCURRENCY)
        async def send_gated(self, invoke, *args, **kwargs):
            async with self.send_gate:
                self.gate_in_flight += 1
                self.gate_max_in_flight = max(...)
                try: return await invoke(*args, **kwargs)
                finally: self.gate_in_flight -= 1

    替换为::

        self.send_gate = AdaptiveSendGate(EFFECTIVE_SEND_CONCURRENCY, provider="glm")
        async def send_gated(self, invoke, *args, **kwargs):
            async with self.send_gate:            # 兼容裸用（无名槽）
                return await invoke(*args, **kwargs)
        # 或带槽语义（推荐，供槽级退避/恢复点）：
        async with self.send_gate.slot("judgment-0002-r2-a1",
                                       payload_bytes=len(wire), batch_size=6):
            result = await invoke(...)

    行为：
    - with 体成功退出 → report_success（保守容量恢复）。
    - with 体抛 TransportFailure → 分类 → report_failure（策略表四类）→ 原样重抛。
    - with 体抛 asyncio.CancelledError → report_local_cancelled（单独账本行；
      不是 provider 失败，不收缩容量、不清成功计数）→ 原样重抛（C-T1）。
    - with 体抛其他本地异常（ValueError 等）→ report_local_error（清零成功
      计数——本地失败绝不能与后续成功拼出容量恢复条件）→ 原样重抛（C-T2）。
    - gate 本体不改写/吞掉业务异常；节流只通过“放行时机与容量”起作用。
    - max_in_flight 持续记账（完成时断言 max_in_flight <= initial_capacity 语义
      由 ``completion_assertions()`` 提供）。

    drop-in 契约注记（C-T2）：``async with gate:`` 只能观测异常形态的失败。
    invoke 以返回值带回结构化失败（如 429/1308 错误体 dict）时，调用方必须
    用 ``record_failure``/``record_success`` 显式上报，不得让 gate 按成功放行。
    """

    def __init__(
        self,
        capacity: int,
        *,
        provider: str = "default",
        config: Optional[ThrottleConfig] = None,
        clock=None,
        sleep_fn: Optional[Callable[[float], Awaitable[None]]] = None,
        state_dir: Optional[str] = None,
        assume_tz=None,
        recovery_session: Optional[str] = None,
        semaphore: Optional[ShrinkableSemaphore] = None,
    ) -> None:
        self._clock = clock or SystemClock()
        self._sleep = sleep_fn or _default_sleep
        self.semaphore = semaphore or ShrinkableSemaphore(
            capacity, clock=self._clock, sleep_fn=self._sleep
        )
        self.throttle = AdaptiveThrottle(
            provider=provider,
            semaphore=self.semaphore,
            config=config or ThrottleConfig(initial_capacity=capacity),
            clock=self._clock,
            sleep_fn=self._sleep,
            state_dir=state_dir,
            assume_tz=assume_tz,
            recovery_session=recovery_session,
        )
        self._gate_in_flight = 0
        self._gate_max_in_flight = 0
        # 把信号量内部记账桥接到本 gate（同一数值，两个视角）
        self.semaphore._note = self._on_semaphore_note

    # -- 记账桥 ---------------------------------------------------------------
    def _on_semaphore_note(self, text: str) -> None:
        self.throttle._emit({"event": "semaphore_note", "note": text})

    @property
    def gate_in_flight(self) -> int:
        return self._gate_in_flight

    @property
    def gate_max_in_flight(self) -> int:
        return self._gate_max_in_flight

    @property
    def capacity(self) -> int:
        return self.semaphore.capacity

    # -- acquire / release（Semaphore 兼容面） --------------------------------
    async def acquire(
        self,
        slot: Optional[str] = None,
        *,
        payload_bytes: Optional[int] = None,
        batch_size: Optional[int] = None,
    ) -> None:
        await self.semaphore.acquire(
            slot, payload_bytes=payload_bytes, batch_size=batch_size
        )
        self._gate_in_flight += 1
        self._gate_max_in_flight = max(self._gate_max_in_flight, self._gate_in_flight)

    def release(self) -> None:
        self._gate_in_flight = max(0, self._gate_in_flight - 1)
        self.semaphore.release()

    async def __aenter__(self) -> "AdaptiveSendGate":
        await self.acquire()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        try:
            if exc is not None:
                if isinstance(exc, asyncio.CancelledError):
                    # C-T1：取消是本地事件，不是 provider 失败。
                    self.throttle.report_local_cancelled(slot=getattr(exc, "slot", None))
                elif not isinstance(exc, TransportFailure):
                    # C-T2：本地结构化失败（ValueError 等）不得计为 success——
                    # 清零成功计数，杜绝“失败+成功”拼出容量恢复。
                    self.throttle.report_local_error(
                        exc, slot=getattr(exc, "slot", None),
                        payload_bytes=getattr(exc, "payload_bytes", None),
                        batch_size=getattr(exc, "batch_size", None))
                else:
                    classification = classify_exception(exc, assume_tz=self.throttle._assume_tz)
                    self.throttle.report_failure(
                        classification,
                        slot=getattr(exc, "slot", None),
                        payload_bytes=getattr(exc, "payload_bytes", None),
                        batch_size=getattr(exc, "batch_size", None),
                    )
            else:
                self.throttle.report_success()
        finally:
            self.release()
        return False  # 永不吞异常

    # -- 命名槽上下文（推荐用法） ---------------------------------------------
    def slot(
        self,
        name: str,
        *,
        payload_bytes: Optional[int] = None,
        batch_size: Optional[int] = None,
    ) -> "_NamedSlotContext":
        return _NamedSlotContext(self, name, payload_bytes, batch_size)

    # -- 结果显式上报（调用方拿到结构化结果而非异常时使用） ----------------------
    def record_failure(
        self,
        classification: FailureClassification,
        *,
        slot: Optional[str] = None,
        payload_bytes: Optional[int] = None,
        batch_size: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self.throttle.report_failure(
            classification,
            slot=slot,
            payload_bytes=payload_bytes,
            batch_size=batch_size,
        )

    def record_success(self, slot: Optional[str] = None) -> Dict[str, Any]:
        return self.throttle.report_success(slot)

    # -- 完成时断言素材（launcher 完成断言风格） --------------------------------
    def completion_assertions(self) -> Dict[str, bool]:
        return {
            "gate_max_in_flight_within_initial_capacity": (
                self._gate_max_in_flight <= self.throttle.config.initial_capacity
            ),
            "gate_not_paused": not self.semaphore.paused_for() > 0,
            "no_in_flight_leak": self._gate_in_flight == 0,
        }

    def snapshot(self) -> Dict[str, Any]:
        snap = self.throttle.snapshot()
        snap["gate_max_in_flight"] = self._gate_max_in_flight
        return snap


class _NamedSlotContext:
    """``async with gate.slot(name, ...)`` 的异步上下文。"""

    def __init__(
        self,
        gate: AdaptiveSendGate,
        name: str,
        payload_bytes: Optional[int],
        batch_size: Optional[int],
    ) -> None:
        self.gate = gate
        self.name = name
        self.payload_bytes = payload_bytes
        self.batch_size = batch_size

    async def __aenter__(self) -> "_NamedSlotContext":
        await self.gate.acquire(
            self.name, payload_bytes=self.payload_bytes, batch_size=self.batch_size
        )
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        try:
            if exc is not None:
                slot_name = getattr(exc, "slot", None) or self.name
                payload_bytes = getattr(exc, "payload_bytes", None) or self.payload_bytes
                batch_size = getattr(exc, "batch_size", None) or self.batch_size
                if isinstance(exc, asyncio.CancelledError):
                    # C-T1：取消不入 provider failure 账本、不触发容量收缩。
                    self.gate.throttle.report_local_cancelled(slot=slot_name)
                elif not isinstance(exc, TransportFailure):
                    # C-T2：本地结构化失败清零成功计数，不得拼出容量恢复。
                    self.gate.throttle.report_local_error(
                        exc, slot=slot_name,
                        payload_bytes=payload_bytes, batch_size=batch_size)
                else:
                    classification = classify_exception(
                        exc, assume_tz=self.gate.throttle._assume_tz
                    )
                    self.gate.throttle.report_failure(
                        classification,
                        slot=slot_name,
                        payload_bytes=payload_bytes,
                        batch_size=batch_size,
                    )
            else:
                self.gate.throttle.report_success(self.name)
        finally:
            self.gate.release()
        return False
