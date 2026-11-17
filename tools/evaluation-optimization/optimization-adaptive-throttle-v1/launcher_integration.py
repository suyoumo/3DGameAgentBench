"""launcher_integration — P1-B 与 launcher send gate 的集成接口。

对照实证 launcher（字节级同构的调用点）：

  preparation-glm-next3-v89-poincare/launch_main_once.py:565-566, 618-626
      class Guard:
          def __init__(self):
              self.send_gate = asyncio.Semaphore(EFFECTIVE_SEND_CONCURRENCY)   # :565
              self.gate_max_in_flight = 0                                     # :566
          async def send_gated(self, invoke, *args, **kwargs):
              'Account-rate-limit lesson: at most 4 concurrent sends, ever.'
              async with self.send_gate:                                      # :620
                  self.gate_in_flight += 1
                  self.gate_max_in_flight = max(self.gate_max_in_flight,
                                                self.gate_in_flight)
                  try:
                      return await invoke(*args, **kwargs)
                  finally:
                      self.gate_in_flight -= 1

集成方式（零改动业务路径）：把 ``asyncio.Semaphore(N)`` 换成
``AdaptiveSendGate(N, ...)``，``send_gated`` 换成 ``ThrottledGuard.send_gated``
（或直接复用 ``send_gated()`` 自由函数）。行为差异：

  1. 放行时机受策略表控制（1302 风暴退避 / 1308 窗口暂停 / 0 字节大包窗口
     关闭 / 孤立 429 槽冷却），其余时刻等价于 ``asyncio.Semaphore(N)``；
     等待队列是 FIFO（容量释放同步授予队首，无 50ms 轮询地板，无饥饿）。
  2. ``invoke`` 抛 ``TransportFailure`` 时分类并上报策略引擎后原样重抛；
     业务异常签名、no-resume/no-refund 闩锁语义完全不变。
  3. ``invoke`` 被取消（asyncio.CancelledError）→ 账本记 local_cancelled 行，
     绝不入 provider failure 账本、不收缩容量（评审 v3 C-T1）。
  4. ``invoke`` 抛本地异常（ValueError 等，非 TransportFailure）→ 账本记
     local_error 行并清零成功计数：本地失败绝不能与后续成功拼出容量恢复
     （评审 v3 C-T2）。注意：invoke 以返回值带回结构化失败时必须用
     ``record_failure``/``record_success`` 显式上报，gate 无法代判。

本文件零 API、零凭据、零网络：全部行为可由合成 transport 离线复现
（见 test_adaptive_throttle.py 与 synthetic_transport.py）。
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Optional

from adaptive_throttle import (
    AdaptiveSendGate,
    ShrinkableSemaphore,
    SystemClock,
    ThrottleConfig,
)


class ThrottledGuard:
    """与 v89/v97 launcher ``Guard`` 同构的 send gate 宿主（可复制粘贴的样例）。

    保留 launcher 语义：
    - ``send_gated`` 是唯一的模型调用入口（Semaphore 层包装在此发生）。
    - ``gate_in_flight`` / ``gate_max_in_flight`` 记账与完成时断言
      （v89 :916 ``gate_max_in_flight <= EFFECTIVE_SEND_CONCURRENCY`` 的自适应
      版本：断言上限仍是 *initial* capacity —— 收缩只会更严，不会放宽）。
    - 异常透传（first_failure 闩锁由 launcher 自己处理，此处不吞不转）。
    """

    def __init__(
        self,
        effective_send_concurrency: int,
        *,
        provider: str = "glm",
        state_dir: Optional[str] = None,
        clock=None,
        sleep_fn: Optional[Callable[[float], Awaitable[None]]] = None,
        config: Optional[ThrottleConfig] = None,
        recovery_session: Optional[str] = None,
        gate: Optional[AdaptiveSendGate] = None,
    ) -> None:
        self.effective_send_concurrency = int(effective_send_concurrency)
        self.send_gate: AdaptiveSendGate = gate or AdaptiveSendGate(
            self.effective_send_concurrency,
            provider=provider,
            config=config
            or ThrottleConfig(initial_capacity=self.effective_send_concurrency),
            clock=clock,
            sleep_fn=sleep_fn,
            state_dir=state_dir,
            recovery_session=recovery_session,
        )

    # -- v89 :618-626 的自适应替身 --------------------------------------------
    async def send_gated(self, invoke, *args, **kwargs):
        """Account-rate-limit lesson, adaptive: at most N concurrent sends,
        where N may shrink on classified provider failures (1302 storm/1308
        window/0-byte timeout) and never exceeds the initial N."""
        async with self.send_gate:
            return await invoke(*args, **kwargs)

    # -- 带槽语义的变体（推荐给判票槽） ----------------------------------------
    async def send_gated_slot(
        self,
        slot: str,
        invoke,
        *args,
        payload_bytes: Optional[int] = None,
        batch_size: Optional[int] = None,
        **kwargs,
    ):
        async with self.send_gate.slot(
            slot, payload_bytes=payload_bytes, batch_size=batch_size
        ):
            return await invoke(*args, **kwargs)

    # -- 完成时断言（v89 :916 的自适应版） --------------------------------------
    def completion_assertions(self) -> dict:
        checks = self.send_gate.completion_assertions()
        checks["gate_max_in_flight_within_effective_send_concurrency"] = (
            self.send_gate.gate_max_in_flight <= self.effective_send_concurrency
        )
        return checks

    def snapshot(self) -> dict:
        return self.send_gate.snapshot()


async def send_gated(
    gate: AdaptiveSendGate,
    invoke: Callable[..., Awaitable[Any]],
    *args: Any,
    slot: Optional[str] = None,
    payload_bytes: Optional[int] = None,
    batch_size: Optional[int] = None,
    **kwargs: Any,
) -> Any:
    """自由函数版：已有 Guard 的最小替换体。

        # 原：async with self.send_gate: return await invoke(...)
        # 新：
        return await launcher_integration.send_gated(
            self.send_gate, invoke, ..., slot=name,
            payload_bytes=wire_bytes, batch_size=len(slots))
    """
    if slot is None:
        async with gate:
            return await invoke(*args, **kwargs)
    async with gate.slot(slot, payload_bytes=payload_bytes, batch_size=batch_size):
        return await invoke(*args, **kwargs)


def wrap_existing_semaphore(
    semaphore_shaped: Any,
    *,
    provider: str,
    capacity: Optional[int] = None,
    state_dir: Optional[str] = None,
    clock=None,
) -> AdaptiveSendGate:
    """把一个既有 ``asyncio.Semaphore`` 位形包装成自适应 gate。

    launcher 里 ``Guard.__init__`` 已把 ``send_gate`` 建成 asyncio.Semaphore
    时，可用::

        guard.send_gate = launcher_integration.wrap_existing_semaphore(
            guard.send_gate, provider="glm",
            capacity=EFFECTIVE_SEND_CONCURRENCY, state_dir=HERE)

    原信号量的容量被读取为初始容量（原对象本身不再使用）。
    """
    detected = capacity
    if detected is None:
        detected = getattr(semaphore_shaped, "_value", None)
        bound = getattr(semaphore_shaped, "_bound_value", None)
        detected = bound if bound is not None else detected
    if not isinstance(detected, int) or detected < 1:
        raise ValueError("cannot infer capacity from the existing semaphore; pass capacity=")
    return AdaptiveSendGate(
        detected,
        provider=provider,
        config=ThrottleConfig(initial_capacity=detected),
        clock=clock or SystemClock(),
        state_dir=state_dir,
    )


__all__ = [
    "ThrottledGuard",
    "send_gated",
    "wrap_existing_semaphore",
    "AdaptiveSendGate",
    "ShrinkableSemaphore",
]
