"""synthetic_transport — 零 API 合成 transport：按脚本复现四类实证故障。

每类故障的 wire 字节均逐字取自本 session 的真实产物（路径见 README.md），
测试与演示均不触网、不读凭据：

  1302（账户分钟限流）:
    {"type":"error","error":{"type":"rate_limit_error","code":"1302",
     "message":"[1302][您的账户已达到速率限制，请您控制请求频率]
     [202611151907455470ac4b89464af7]"},"request_id":"202611151907455470ac4b89464af7"}
    — output-glm-next3-v87/T023/C7#3/invocations/809d96b2…/api-response.json（HTTP 429）
      与 output-glm-duo-v97/T017/C6#8/judgment-0002-r2-a1-response-wire.bin（同一形态）

  1308（五小时配额窗口，报文带重置点）:
    {"type":"error","error":{"type":"rate_limit_error","code":"1308",
     "message":"[1308][已达到 5 小时的使用上限。您的限额将在 2026-11-15 21:41:40 重置。]
     [202611152008426186deff7d7143fc]"},"request_id":"202611152008426186deff7d7143fc"}
    — output-glm-next3-v90/T023/C7#3/judgment-0004-r2-a2-api-response.json 等 7 份（HTTP 429）

  0 字节硬超时（MiniMax 大包服务窗口波动）:
    v75: 1200s 硬超时、response-wire.bin 恰 0 字节、slot 记
         last_error_type=_TransportFailure / last_error_kind=service
         （output-minimax-t151-c5-1-v75/…/slots/0003-r2.json；4 份 0 字节 wire）
    v76: 同批 5 票 52.05-54.87s 全 200（…/judgment-*-a1-process.json duration_seconds）
    v77: 同批再派发又 0 字节（launch-exit.json first_failure: dispatch failure）

  成功: 200 + assistant message 体（v76 judgment-0001-r2-a1-api-response.json 形态）
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from adaptive_throttle import TransportFailure

# ---- 实证 wire 模板（逐字，仅 request_id 可参数化） -------------------------

ERROR_1302_TEMPLATE = (
    '{{"type":"error","error":{{"type":"rate_limit_error","code":"1302",'
    '"message":"[1302][您的账户已达到速率限制，请您控制请求频率][{rid}]"}},'
    '"request_id":"{rid}"}}'
)

ERROR_1308_TEMPLATE = (
    '{{"type":"error","error":{{"type":"rate_limit_error","code":"1308",'
    '"message":"[1308][已达到 5 小时的使用上限。您的限额将在 {reset} 重置。][{rid}]"}},'
    '"request_id":"{rid}"}}'
)

RESET_AT_V89 = "2026-11-15 21:41:40"  # v90 incident: window_reset_recorded_by_main

SUCCESS_TEMPLATE = (
    '{{"id":"{rid}","type":"message","role":"assistant","model":"{model}",'
    '"content":[{{"type":"text","text":"{{\\"valid\\":true,\\"issues\\":[],'
    '\\"scenarios\\":[]}}"}}]}}'
)

HARD_TIMEOUT_SECONDS = 1200.0  # v75/v77 判票硬超时（launcher timeout=1200）


def _request_id(seed: int) -> str:
    # 实证形态：32 hex（v90 evidence 的 request_id 形态）
    return f"20261115200842{seed:018x}"[:32]


@dataclass
class ScriptedOutcome:
    """一次调用的脚本化结局。"""

    kind: str  # "success" | "1302" | "1308" | "zero_byte"
    duration_seconds: float = 52.0  # v76 实测 52.05-54.87s
    payload_bytes: int = 60000      # 判票大包（request.json 数十 KB 量级）
    batch_size: int = 5             # v75=4 票 / v76=5 票 / v89=7 连拒
    reset_at: str = RESET_AT_V89
    request_id: Optional[str] = None


@dataclass
class CallRecord:
    slot: str
    outcome: ScriptedOutcome
    elapsed_seconds: float
    payload_bytes: Optional[int] = None
    batch_size: Optional[int] = None


class SyntheticTransport:
    """脚本化 transport：按 outcomes 序列依次返回成功/四类故障。

    用法::

        transport = SyntheticTransport([
            ScriptedOutcome("1302"), ScriptedOutcome("1302"),   # v87 风暴 2 连拒
            ScriptedOutcome("success"),
            ScriptedOutcome("1308"),                              # v89 窗口耗尽
            ScriptedOutcome("zero_byte", duration_seconds=1200), # v75/v77
        ])
        async with gate.slot("judgment-0001-r1-a1", payload_bytes=60000, batch_size=6):
            await transport.call("judgment-0001-r1-a1")

    call() 成功返回 dict（解析后的 assistant message）；失败抛 TransportFailure
    （携带 http_status/body/bytes_received/elapsed_seconds 等分类字段）。
    """

    def __init__(
        self,
        outcomes: Sequence[ScriptedOutcome],
        *,
        clock=None,
        sleep_fn=None,
    ) -> None:
        self.outcomes: List[ScriptedOutcome] = list(outcomes)
        self.calls: List[CallRecord] = []
        self._cursor = 0
        self._clock = clock
        self._sleep = sleep_fn

    @property
    def exhausted(self) -> bool:
        return self._cursor >= len(self.outcomes)

    async def _advance(self, seconds: float) -> None:
        # 离线确定性：让出事件循环使并发发送真正交织；不真睡时长
        # （时长只进 CallRecord.elapsed_seconds 记录）。
        if self._sleep is not None:
            await self._sleep(0)
        else:
            await asyncio.sleep(0)

    async def call(
        self,
        slot: str,
        *,
        payload_bytes: Optional[int] = None,
        batch_size: Optional[int] = None,
        outcome: Optional[ScriptedOutcome] = None,
    ) -> Dict[str, Any]:
        if outcome is None:
            if self.exhausted:
                outcome = ScriptedOutcome("success")
            else:
                outcome = self.outcomes[self._cursor]
                self._cursor += 1
        rid = outcome.request_id or _request_id(self._cursor + 424242)
        await self._advance(0)  # 入口让出一次，模拟网络提交点
        if outcome.kind == "success":
            await self._advance(min(outcome.duration_seconds, 0.0))
            wire = SUCCESS_TEMPLATE.format(rid=rid, model="MiniMax-M3.1-Flash")
            record = CallRecord(slot, outcome, 0.0, payload_bytes, batch_size)
            self.calls.append(record)
            return {"http_status": 200, "wire": wire, "parsed": json.loads(wire)}

        if outcome.kind == "1302":
            wire = ERROR_1302_TEMPLATE.format(rid=rid)
            self.calls.append(CallRecord(slot, outcome, 0.2, payload_bytes, batch_size))
            raise TransportFailure(
                "[1302][您的账户已达到速率限制，请您控制请求频率]",
                slot=slot,
                http_status=429,
                body=json.loads(wire),
                bytes_received=len(wire.encode("utf-8")),
                elapsed_seconds=0.2,
                payload_bytes=payload_bytes,
                batch_size=batch_size,
            )

        if outcome.kind == "1308":
            wire = ERROR_1308_TEMPLATE.format(reset=outcome.reset_at, rid=rid)
            self.calls.append(CallRecord(slot, outcome, 0.2, payload_bytes, batch_size))
            raise TransportFailure(
                f"[1308][已达到 5 小时的使用上限。您的限额将在 {outcome.reset_at} 重置。]",
                slot=slot,
                http_status=429,
                body=json.loads(wire),
                bytes_received=len(wire.encode("utf-8")),
                elapsed_seconds=0.2,
                payload_bytes=payload_bytes,
                batch_size=batch_size,
            )

        if outcome.kind == "zero_byte":
            elapsed = outcome.duration_seconds or HARD_TIMEOUT_SECONDS
            self.calls.append(
                CallRecord(slot, outcome, elapsed, payload_bytes, batch_size)
            )
            # v75/v77 形态：硬超时到点、0 字节、_TransportFailure/service
            raise TransportFailure(
                "hard timeout with 0 bytes received",
                slot=slot,
                http_status=None,
                body=None,
                bytes_received=0,
                elapsed_seconds=elapsed,
                hard_timeout_seconds=HARD_TIMEOUT_SECONDS,
                error_type="_TransportFailure",
                error_kind="service",
                payload_bytes=payload_bytes,
                batch_size=batch_size,
            )

        raise ValueError(f"unknown scripted kind: {outcome.kind!r}")


def v87_storm_script(concurrency: int = 8, refusals: int = 6) -> List[ScriptedOutcome]:
    """v87 duo 风暴：8 并发中 6 拒（1302），其余成功。"""
    outcomes: List[ScriptedOutcome] = []
    for index in range(concurrency):
        kind = "1302" if index < refusals else "success"
        outcomes.append(ScriptedOutcome(kind, duration_seconds=0.2))
    return outcomes


def v89_window_script(sends: int = 7) -> List[ScriptedOutcome]:
    """v89 恢复派发：7 连拒 1308（同一五小时窗口）。"""
    return [ScriptedOutcome("1308") for _ in range(sends)]


def v75_zero_byte_script(votes: int = 4) -> List[ScriptedOutcome]:
    """v75：votes 票大包全部 0 字节 1200s 硬超时。"""
    return [
        ScriptedOutcome("zero_byte", duration_seconds=HARD_TIMEOUT_SECONDS,
                        batch_size=votes)
        for _ in range(votes)
    ]


def v97_isolated_script() -> List[ScriptedOutcome]:
    """v97 duo：单槽 1302/429（0002-r2），同批其余槽成功（运行续走 313.9s）。"""
    return [
        ScriptedOutcome("success", duration_seconds=300.0),
        ScriptedOutcome("1302", duration_seconds=0.2),
        ScriptedOutcome("success", duration_seconds=310.0),
        ScriptedOutcome("success", duration_seconds=313.9),
    ]


__all__ = [
    "SyntheticTransport",
    "ScriptedOutcome",
    "CallRecord",
    "ERROR_1302_TEMPLATE",
    "ERROR_1308_TEMPLATE",
    "SUCCESS_TEMPLATE",
    "RESET_AT_V89",
    "HARD_TIMEOUT_SECONDS",
    "v87_storm_script",
    "v89_window_script",
    "v75_zero_byte_script",
    "v97_isolated_script",
]
