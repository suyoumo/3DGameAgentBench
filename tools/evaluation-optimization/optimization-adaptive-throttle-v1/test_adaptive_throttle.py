"""test_adaptive_throttle — P1-B 限流自适应包装器测试套（零 API、零凭据、零网络）。

覆盖：
  A. 错误分类器单测：四类实证 wire 字节逐类断言（1302/1308/0字节/其他）。
  B. 1308 重置时间戳解析单测（实证报文、显式时区、T 分隔、分钟精度、缺失、
     英文 reset 语序、request_id 尾括号兜底）。
  C. ShrinkableSemaphore：容量强制、飞行中收缩、暂停/恢复、大包窗口、槽冷却。
  D. 策略引擎：1302 风暴减半+30s 指数退避（30→60→…→600 封顶）、孤立 429 槽级、
     1308 窗口暂停+恢复点落盘/载入、0 字节大包窗口关闭+探针不重开、健康恢复、
     事件账本 jsonl。
  E. 合成 transport 端到端场景：v87 风暴 / v97 孤立 429 / v89 七连拒 1308 /
     v75 0 字节；launcher_integration.ThrottledGuard 集成回放。

运行：python3 -m unittest test_adaptive_throttle -v   （或 pytest test_adaptive_throttle.py）
全部确定性：FakeClock + 注入 sleep，无真实等待。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from adaptive_throttle import (  # noqa: E402
    AdaptiveSendGate,
    AdaptiveThrottle,
    CATEGORY_LOCAL_CANCELLED,
    CATEGORY_LOCAL_ERROR,
    CATEGORY_QUOTA_WINDOW_1308,
    CATEGORY_RATE_LIMIT_MINUTE_1302,
    CATEGORY_SUCCESS,
    CATEGORY_TRANSPORT_OTHER,
    CATEGORY_ZERO_BYTE_TIMEOUT,
    FakeClock,
    POLICY_TABLE,
    ShrinkableSemaphore,
    SystemClock,
    ThrottleConfig,
    TransportFailure,
    classify_exception,
    classify_failure,
    parse_1308_reset,
    parse_error_payload,
)
from launcher_integration import ThrottledGuard  # noqa: E402
from synthetic_transport import (  # noqa: E402
    HARD_TIMEOUT_SECONDS,
    RESET_AT_V89,
    ScriptedOutcome,
    SyntheticTransport,
    v97_isolated_script,
)

# ---- 实证 wire 字节（逐字取自 session 产物，见 README 引用表） ----------------

REAL_1302_BODY = json.loads(
    '{"type":"error","error":{"type":"rate_limit_error","code":"1302",'
    '"message":"[1302][您的账户已达到速率限制，请您控制请求频率]'
    '[202611151907455470ac4b89464af7]"},'
    '"request_id":"202611151907455470ac4b89464af7"}'
)
# v97 孤立槽的原始 wire（response-wire.bin 形态，紧凑 JSON 文本）
REAL_1302_WIRE_TEXT = (
    '{"type":"error","error":{"type":"rate_limit_error","code":"1302",'
    '"message":"[1302][您的账户已达到速率限制，请您控制请求频率]'
    '[20261116033957cae4ccb440aa4f9a]"},'
    '"request_id":"20261116033957cae4ccb440aa4f9a"}'
)
REAL_1308_BODY = json.loads(
    '{"type":"error","error":{"type":"rate_limit_error","code":"1308",'
    '"message":"[1308][已达到 5 小时的使用上限。您的限额将在 '
    '2026-11-15 21:41:40 重置。][202611152008426186deff7d7143fc]"},'
    '"request_id":"202611152008426186deff7d7143fc"}'
)

TZ_PLUS9 = timezone(timedelta(hours=9))  # v90 incident 记录的 local 偏移
EXPECTED_RESET_EPOCH = datetime(
    2026, 11, 15, 21, 41, 40, tzinfo=TZ_PLUS9
).timestamp()


def make_fake_env(start_wall: float = 1763000000.0):
    """FakeClock + 同步推进的假 sleep（任何 wait>0 都推进假钟）。"""
    clock = FakeClock(start_wall=start_wall)

    async def fake_sleep(seconds: float):
        if seconds > 0:
            clock.advance(seconds)
        await asyncio.sleep(0)

    return clock, fake_sleep


# ===========================================================================
# A. 错误分类器
# ===========================================================================


class ClassifierTests(unittest.TestCase):
    def test_policy_table_covers_every_category(self):
        for category in (
            CATEGORY_RATE_LIMIT_MINUTE_1302,
            CATEGORY_QUOTA_WINDOW_1308,
            CATEGORY_ZERO_BYTE_TIMEOUT,
            CATEGORY_TRANSPORT_OTHER,
            CATEGORY_SUCCESS,
        ):
            self.assertIn(category, POLICY_TABLE)

    def test_classify_real_v87_1302_bytes(self):
        result = classify_failure(http_status=429, body=REAL_1302_BODY)
        self.assertEqual(result.category, CATEGORY_RATE_LIMIT_MINUTE_1302)
        self.assertEqual(result.code, "1302")
        self.assertEqual(result.request_id, "202611151907455470ac4b89464af7")
        self.assertIn("速率限制", result.message)
        self.assertIsNone(result.reset_at_epoch)

    def test_classify_v97_raw_wire_text_1302(self):
        result = classify_failure(http_status=429, body=REAL_1302_WIRE_TEXT)
        self.assertEqual(result.category, CATEGORY_RATE_LIMIT_MINUTE_1302)
        self.assertEqual(result.request_id, "20261116033957cae4ccb440aa4f9a")

    def test_classify_real_v90_1308_bytes_parses_reset(self):
        result = classify_failure(
            http_status=429, body=REAL_1308_BODY, assume_tz=TZ_PLUS9
        )
        self.assertEqual(result.category, CATEGORY_QUOTA_WINDOW_1308)
        self.assertEqual(result.code, "1308")
        self.assertEqual(result.request_id, "202611152008426186deff7d7143fc")
        self.assertAlmostEqual(result.reset_at_epoch, EXPECTED_RESET_EPOCH, places=3)

    def test_classify_v75_zero_byte_hard_timeout(self):
        result = classify_failure(
            http_status=None,
            body=None,
            bytes_received=0,
            elapsed_seconds=HARD_TIMEOUT_SECONDS,
            hard_timeout_seconds=HARD_TIMEOUT_SECONDS,
            error_type="_TransportFailure",
            error_kind="service",
        )
        self.assertEqual(result.category, CATEGORY_ZERO_BYTE_TIMEOUT)

    def test_classify_zero_byte_requires_timeout_or_service_kind(self):
        # 0 字节但既未到硬超时也无 service 形态 → 不触发大包窗口策略
        result = classify_failure(
            http_status=500, body=None, bytes_received=0, elapsed_seconds=0.2
        )
        self.assertEqual(result.category, CATEGORY_TRANSPORT_OTHER)

    def test_classify_other_transport_error(self):
        result = classify_failure(
            http_status=503, body={"error": "unavailable"}, bytes_received=120
        )
        self.assertEqual(result.category, CATEGORY_TRANSPORT_OTHER)

    def test_classify_exception_passthrough(self):
        failure = TransportFailure(
            "x", http_status=429, body=REAL_1308_BODY, bytes_received=200
        )
        result = classify_exception(failure, assume_tz=TZ_PLUS9)
        self.assertEqual(result.category, CATEGORY_QUOTA_WINDOW_1308)
        # 一般异常不误触发任何策略
        other = classify_exception(RuntimeError("boom"))
        self.assertEqual(other.category, CATEGORY_TRANSPORT_OTHER)


# ===========================================================================
# B. 1308 重置时间戳解析（单测重点）
# ===========================================================================


class Parse1308ResetTests(unittest.TestCase):
    REAL_MESSAGE = REAL_1308_BODY["error"]["message"]

    def test_real_v89_message_local_tz(self):
        parsed = parse_1308_reset(self.REAL_MESSAGE, assume_tz=TZ_PLUS9)
        self.assertEqual(parsed.year, 2026)
        self.assertEqual((parsed.month, parsed.day, parsed.hour, parsed.minute, parsed.second),
                         (11, 15, 21, 41, 40))
        self.assertAlmostEqual(parsed.timestamp(), EXPECTED_RESET_EPOCH, places=3)

    def test_default_assumes_local_timezone(self):
        parsed = parse_1308_reset(self.REAL_MESSAGE)
        self.assertIsNotNone(parsed)
        local = datetime.now().astimezone().tzinfo
        self.assertEqual(parsed.tzinfo, local)

    def test_iso_t_separator_and_minute_precision(self):
        parsed = parse_1308_reset("reset at 2026-11-15T21:41", assume_tz=TZ_PLUS9)
        self.assertEqual((parsed.hour, parsed.minute, parsed.second), (21, 41, 0))

    def test_english_reset_before_timestamp(self):
        message = "quota exhausted; will reset at 2026-11-16 02:41:40 thank you"
        parsed = parse_1308_reset(message, assume_tz=TZ_PLUS9)
        self.assertEqual((parsed.day, parsed.hour), (16, 2))

    def test_missing_timestamp_returns_none(self):
        self.assertIsNone(parse_1308_reset("[1308][已达到 5 小时的使用上限。][id]"))
        self.assertIsNone(parse_1308_reset(""))
        self.assertIsNone(parse_1308_reset(None))

    def test_bare_timestamp_fallback(self):
        # 无“重置”锚词时兜底取首个完整时间戳
        parsed = parse_1308_reset("window 2026-11-15 21:41:40 end", assume_tz=TZ_PLUS9)
        self.assertIsNotNone(parsed)

    def test_parse_error_payload_tail_request_id(self):
        # 原始文本报文（非 JSON）：消息尾括号内 request_id 兜底提取
        message = REAL_1302_BODY["error"]["message"]
        code, parsed_message, request_id = parse_error_payload(message)
        self.assertEqual(code, "1302")
        self.assertEqual(request_id, "202611151907455470ac4b89464af7")
        self.assertIn("速率限制", parsed_message)


# ===========================================================================
# C. ShrinkableSemaphore（同步判定缝 _wait_seconds + 少量真实 acquire）
# ===========================================================================


class ShrinkableSemaphoreTests(unittest.TestCase):
    def setUp(self):
        self.clock, self.sleep = make_fake_env()
        self.sem = ShrinkableSemaphore(4, clock=self.clock, sleep_fn=self.sleep)

    def test_enforces_capacity_and_tracks_max(self):
        async def scenario():
            for _ in range(4):
                await self.sem.acquire()
            self.assertEqual(self.sem.in_flight, 4)
            self.assertEqual(self.sem.max_in_flight, 4)
            granted, _ = self.sem._wait_seconds(None, False)
            self.assertFalse(granted)
            self.sem.release()
            self.assertEqual(self.sem.in_flight, 3)

        asyncio.run(scenario())

    def test_shrink_while_oversubscribed(self):
        async def scenario():
            for _ in range(4):
                await self.sem.acquire()
            self.sem.set_capacity(2, reason="test shrink")
            self.assertEqual(self.sem.capacity, 2)
            # 4 在途 > 新容量 2：不放行
            granted, _ = self.sem._wait_seconds(None, False)
            self.assertFalse(granted)
            self.sem.release()
            self.sem.release()
            # 排空到 2（== 新容量）仍满：新 acquire 依旧不放行
            granted, _ = self.sem._wait_seconds(None, False)
            self.assertFalse(granted)
            # 排空到 1（< 新容量）恢复放行
            self.sem.release()
            granted, _ = self.sem._wait_seconds(None, False)
            self.assertTrue(granted)

        asyncio.run(scenario())

    def test_pause_until_blocks_then_clears(self):
        self.sem.pause_until(self.clock.mono() + 30, reason="1302 backoff")
        self.assertAlmostEqual(self.sem.paused_for(), 30.0, places=3)
        granted, wait = self.sem._wait_seconds(None, False)
        self.assertFalse(granted)
        self.assertGreaterEqual(wait, 30.0 - 1e-6)
        self.clock.advance(30.5)
        self.assertEqual(self.sem.paused_for(), 0.0)
        granted, _ = self.sem._wait_seconds(None, False)
        self.assertTrue(granted)

    def test_provider_window_big_only(self):
        self.sem.close_provider_window_until(
            self.clock.mono() + 1800, reason="0-byte", big_only=True
        )
        big = self.sem.is_big_batch(payload_bytes=60000, batch_size=5)
        small = self.sem.is_big_batch(payload_bytes=500, batch_size=1)
        self.assertTrue(big)
        self.assertFalse(small)
        granted_big, _ = self.sem._wait_seconds(None, big)
        granted_small, _ = self.sem._wait_seconds(None, small)
        self.assertFalse(granted_big)      # 大包被窗口关住
        self.assertTrue(granted_small)     # 小探针仍可放行
        self.clock.advance(1801)
        granted_big, _ = self.sem._wait_seconds(None, big)
        self.assertTrue(granted_big)       # cooldown 到期自动放行

    def test_slot_cooldown_scoped_to_one_slot(self):
        self.sem.slot_cooldown("0002-r2", self.clock.mono() + 60)
        self.assertAlmostEqual(self.sem.slot_cooldown_for("0002-r2"), 60.0, places=3)
        self.assertEqual(self.sem.slot_cooldown_for("0001-r1"), 0.0)
        granted_failed, _ = self.sem._wait_seconds("0002-r2", False)
        granted_other, _ = self.sem._wait_seconds("0001-r1", False)
        self.assertFalse(granted_failed)   # 该槽冷却
        self.assertTrue(granted_other)     # 其余槽不受影响（不全局停）


# ===========================================================================
# D. 策略引擎（直接 report_failure/report_success，FakeClock 驱动）
# ===========================================================================


def make_throttle(capacity=8, *, provider="glm", state_dir=None, clock=None, sleep=None):
    clock, sleep = make_fake_env() if clock is None else (clock, sleep)
    sem = ShrinkableSemaphore(capacity, clock=clock, sleep_fn=sleep)
    config = ThrottleConfig(initial_capacity=capacity)
    throttle = AdaptiveThrottle(
        provider=provider,
        semaphore=sem,
        config=config,
        clock=clock,
        sleep_fn=sleep,
        state_dir=state_dir,
        assume_tz=TZ_PLUS9,
    )
    return throttle, clock


def classification_1302():
    return classify_failure(http_status=429, body=REAL_1302_BODY)


def classification_1308():
    return classify_failure(http_status=429, body=REAL_1308_BODY, assume_tz=TZ_PLUS9)


def classification_zero_byte():
    return classify_failure(
        bytes_received=0,
        elapsed_seconds=HARD_TIMEOUT_SECONDS,
        hard_timeout_seconds=HARD_TIMEOUT_SECONDS,
        error_type="_TransportFailure",
        error_kind="service",
    )


class Policy1302StormTests(unittest.TestCase):
    def test_storm_halves_concurrency_and_backs_off_30s(self):
        throttle, clock = make_throttle(capacity=8)
        first = throttle.report_failure(classification_1302(), slot="0001-r1")
        self.assertEqual(first["action"], "slot_backoff_only")  # 单发未达阈值
        second = throttle.report_failure(classification_1302(), slot="0002-r1")
        # v87：窗口内第 2 个 1302 → 账户风暴
        self.assertEqual(second["action"], "storm_halve_and_backoff")
        self.assertEqual(second["capacity_before"], 8)
        self.assertEqual(second["capacity_after"], 4)      # 并发减半
        self.assertAlmostEqual(second["backoff_seconds"], 30.0, places=3)
        self.assertAlmostEqual(throttle.semaphore.paused_for(), 30.0, places=3)

    def test_backoff_exponential_and_capped_at_600(self):
        throttle, clock = make_throttle(capacity=8)
        backoffs = []
        capacities = []
        for round_index in range(6):
            # 每轮推进超过退避封顶（600s）：风暴闩锁解锁，制造独立新风暴
            clock.advance(1300)
            throttle.report_failure(classification_1302(), slot=f"a{round_index}")
            decision = throttle.report_failure(
                classification_1302(), slot=f"b{round_index}"
            )
            if decision["action"] == "storm_halve_and_backoff":
                backoffs.append(decision["backoff_seconds"])
                capacities.append(decision["capacity_after"])
        self.assertEqual(backoffs[0], 30.0)
        self.assertEqual(backoffs[1], 60.0)
        self.assertEqual(backoffs[2], 120.0)
        self.assertEqual(capacities[:3], [4, 2, 1])        # 8→4→2→1（下限 1）
        self.assertTrue(all(b <= 600.0 for b in backoffs))
        self.assertEqual(backoffs[-1], 600.0)              # 封顶

    def test_backoff_resets_to_base_after_expiry_and_success(self):
        throttle, clock = make_throttle(capacity=8)
        throttle.report_failure(classification_1302(), slot="s1")
        throttle.report_failure(classification_1302(), slot="s2")  # 风暴 1：30s
        clock.advance(31)
        throttle.report_success(slot="ok")                          # 退避过期+成功
        self.assertEqual(throttle._backoff_next, 30.0)
        clock.advance(120)
        throttle.report_failure(classification_1302(), slot="s3")
        decision = throttle.report_failure(classification_1302(), slot="s4")
        self.assertAlmostEqual(decision["backoff_seconds"], 30.0)  # 重新从基数起算

    def test_isolated_1302_is_slot_backoff_only_v97(self):
        throttle, clock = make_throttle(capacity=4)
        throttle.report_success(slot="0001-r1")
        decision = throttle.report_failure(classification_1302(), slot="0002-r2")
        self.assertEqual(decision["action"], "slot_backoff_only")
        self.assertAlmostEqual(decision["slot_backoff_seconds"], 60.0, places=3)
        self.assertEqual(throttle.semaphore.capacity, 4)   # 不减并发
        self.assertEqual(throttle.semaphore.paused_for(), 0.0)  # 不全局停
        self.assertAlmostEqual(
            throttle.semaphore.slot_cooldown_for("0002-r2"), 60.0, places=3
        )


class Policy1308WindowTests(unittest.TestCase):
    def test_1308_pauses_until_reset_plus_margin_and_writes_checkpoint(self):
        with tempfile.TemporaryDirectory() as state_dir:
            throttle, clock = make_throttle(capacity=4, state_dir=state_dir)
            # 报文重置点 21:41:40+09:00；从 10 分钟前起算
            clock.advance(EXPECTED_RESET_EPOCH - 600 - clock.now())
            decision = throttle.report_failure(
                classification_1308(), slot="judgment-0005-r1-a1"
            )
            self.assertEqual(decision["action"], "window_pause_and_checkpoint")
            self.assertAlmostEqual(
                decision["reset_at_epoch"], EXPECTED_RESET_EPOCH, places=3
            )
            self.assertAlmostEqual(
                decision["resume_after_epoch"],
                EXPECTED_RESET_EPOCH + 60.0,
                places=3,
            )
            self.assertAlmostEqual(decision["pause_seconds"], 660.0, places=3)
            self.assertAlmostEqual(
                throttle.semaphore.paused_for(), 660.0, places=3
            )
            # 恢复点落盘
            path = decision["checkpoint_path"]
            self.assertTrue(path and os.path.exists(path))
            with open(path, encoding="utf-8") as handle:
                checkpoint = json.load(handle)
            self.assertEqual(
                checkpoint["schema"], "adaptive-throttle-recovery-checkpoint/v1"
            )
            self.assertEqual(checkpoint["reason"], "quota_window_1308")
            self.assertAlmostEqual(checkpoint["reset_at_epoch"], EXPECTED_RESET_EPOCH, places=3)
            self.assertEqual(checkpoint["pending_slots"], ["judgment-0005-r1-a1"])
            self.assertEqual(
                checkpoint["evidence"]["request_id"],
                "202611152008426186deff7d7143fc",
            )
            self.assertIn("v89/v90", checkpoint["nested_recovery_semantics"])
            # 窗口重置点+margin 之前不放行；之后放行
            granted, _ = throttle.semaphore._wait_seconds(None, False)
            self.assertFalse(granted)
            clock.advance(661)
            granted, _ = throttle.semaphore._wait_seconds(None, False)
            self.assertTrue(granted)

    def test_1308_without_timestamp_falls_back_to_five_hours(self):
        body = {"error": {"code": "1308", "message": "[1308][已达到 5 小时的使用上限。][x]"}}
        throttle, clock = make_throttle(capacity=4)
        decision = throttle.report_failure(
            classify_failure(http_status=429, body=body), slot="s"
        )
        self.assertAlmostEqual(decision["pause_seconds"], 5 * 3600.0, places=3)

    def test_checkpoint_restore_into_fresh_throttle(self):
        with tempfile.TemporaryDirectory() as state_dir:
            throttle, clock = make_throttle(capacity=4, state_dir=state_dir)
            clock.advance(EXPECTED_RESET_EPOCH - 600 - clock.now())
            decision = throttle.report_failure(
                classification_1308(), slot="judgment-0004-r2-a2"
            )
            # 另一个进程/实例：全新 throttle，其时钟对准到重置点前 10 分钟，
            # 再从恢复点载入（v90 lesson：载入不授权调用，只在窗口重置后放行）
            throttle2, clock2 = make_throttle(capacity=8, state_dir=state_dir)
            clock2.advance(EXPECTED_RESET_EPOCH - 600 - clock2.now())
            checkpoint = throttle2.restore(decision["checkpoint_path"])
            self.assertAlmostEqual(
                throttle2.semaphore.paused_for(), 660.0, places=3
            )
            self.assertEqual(throttle2.semaphore.capacity, 4)  # 容量快照恢复
            self.assertEqual(checkpoint["pending_slots"], ["judgment-0004-r2-a2"])
            granted, _ = throttle2.semaphore._wait_seconds(None, False)
            self.assertFalse(granted)  # 载入即暂停，直到重置点+margin
            clock2.advance(661)
            granted, _ = throttle2.semaphore._wait_seconds(None, False)
            self.assertTrue(granted)


class PolicyZeroByteTests(unittest.TestCase):
    def test_zero_byte_closes_big_batch_window_with_offpeak_suggestion(self):
        throttle, clock = make_throttle(capacity=5, provider="minimax")
        decision = throttle.report_failure(
            classification_zero_byte(),
            slot="judgment-0003-r2-a1",
            payload_bytes=60000,
            batch_size=5,
        )
        self.assertEqual(decision["action"], "close_big_batch_window")
        self.assertTrue(decision["big_batch"])
        self.assertAlmostEqual(decision["window_cooldown_seconds"], 1800.0, places=3)
        self.assertIn("off-peak", decision["suggestion"])
        self.assertIn("v75", decision["suggestion"])
        self.assertAlmostEqual(
            throttle.semaphore.window_closed_for(), 1800.0, places=3
        )

    def test_small_probe_allowed_but_does_not_reopen_window_v77(self):
        throttle, clock = make_throttle(capacity=5, provider="minimax")
        throttle.report_failure(
            classification_zero_byte(), slot="s", payload_bytes=60000, batch_size=5
        )
        # 小探针可放行
        granted_small, _ = throttle.semaphore._wait_seconds(None, False)
        self.assertTrue(granted_small)
        # 探针成功 → 窗口仍然关闭（小探针过 ≠ 大包过）
        throttle.report_success(slot="probe")
        self.assertAlmostEqual(
            throttle.semaphore.window_closed_for(), 1800.0, places=3
        )
        granted_big, _ = throttle.semaphore._wait_seconds(None, True)
        self.assertFalse(granted_big)
        # cooldown 到期才重开
        clock.advance(1801)
        self.assertEqual(throttle.semaphore.window_closed_for(), 0.0)
        granted_big, _ = throttle.semaphore._wait_seconds(None, True)
        self.assertTrue(granted_big)

    def test_capacity_recovers_after_healthy_streak(self):
        throttle, clock = make_throttle(capacity=4)
        throttle.report_failure(classification_1302(), slot="a")
        throttle.report_failure(classification_1302(), slot="b")  # 4→2
        clock.advance(31 + 600)  # 退避过期 + 距收缩 ≥600s
        decisions = [throttle.report_success(slot=f"s{i}") for i in range(6)]
        recoveries = [d for d in decisions if d["action"] == "capacity_recover"]
        self.assertTrue(recoveries)
        self.assertEqual(throttle.semaphore.capacity, 3)  # 2→3，上限 initial 4


class LedgerTests(unittest.TestCase):
    def test_events_persisted_as_jsonl(self):
        with tempfile.TemporaryDirectory() as state_dir:
            throttle, clock = make_throttle(capacity=8, state_dir=state_dir)
            throttle.report_failure(classification_1302(), slot="x")
            throttle.report_success(slot="y")
            path = os.path.join(state_dir, "throttle-events.jsonl")
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as handle:
                lines = [json.loads(line) for line in handle if line.strip()]
            self.assertEqual(len(lines), len(throttle.events))
            self.assertEqual(lines[0]["provider"], "glm")
            self.assertEqual(lines[0]["category"], CATEGORY_RATE_LIMIT_MINUTE_1302)
            self.assertEqual(lines[1]["event"], "success")


# ===========================================================================
# E. 合成 transport 端到端场景（每类实证错误 → 策略行为断言）
# ===========================================================================


def make_gate(capacity, *, provider="glm", state_dir=None, clock=None, sleep=None):
    if clock is None or sleep is None:
        clock, sleep = make_fake_env(
            start_wall=EXPECTED_RESET_EPOCH - 600.0
        )
    gate = AdaptiveSendGate(
        capacity,
        provider=provider,
        config=ThrottleConfig(initial_capacity=capacity),
        clock=clock,
        sleep_fn=sleep,
        state_dir=state_dir,
        assume_tz=TZ_PLUS9,
    )
    return gate, clock


async def send_through(gate, transport, slot, outcome):
    """一次带槽语义的受控发送：TransportFailure 原样上抛（由调用方收集）。"""
    async with gate.slot(
        slot, payload_bytes=outcome.payload_bytes, batch_size=outcome.batch_size
    ):
        return await transport.call(
            slot,
            payload_bytes=outcome.payload_bytes,
            batch_size=outcome.batch_size,
            outcome=outcome,
        )


class ScenarioV87StormTests(unittest.IsolatedAsyncioTestCase):
    """v87 duo：并发 8、其中 6 发 1302 → 风暴：并发减半 + 30s 退避。"""

    async def test_storm_replay_shrinks_concurrency_and_backs_off(self):
        with tempfile.TemporaryDirectory() as state_dir:
            gate, clock = make_gate(8, state_dir=state_dir)
            transport = SyntheticTransport([], clock=clock)
            outcomes = {
                f"judgment-000{i}-r1-a1": ScriptedOutcome(
                    "1302" if i <= 6 else "success", duration_seconds=0.2
                )
                for i in range(1, 9)
            }
            results = await asyncio.gather(
                *(
                    send_through(gate, transport, slot, outcome)
                    for slot, outcome in outcomes.items()
                ),
                return_exceptions=True,
            )
            failures = [r for r in results if isinstance(r, TransportFailure)]
            successes = [r for r in results if isinstance(r, dict)]
            self.assertEqual(len(failures), 6)
            self.assertEqual(len(successes), 2)
            # 策略断言：并发 8→4；全局退避 ≈30s
            self.assertEqual(gate.capacity, 4)
            self.assertGreaterEqual(gate.semaphore.paused_for(), 29.0)
            self.assertLessEqual(gate.semaphore.paused_for(), 30.0 + 1e-6)
            # 1302 风暴不写恢复点（区别于 1308）
            self.assertFalse(
                os.path.exists(
                    os.path.join(state_dir, "throttle-recovery-checkpoint.json")
                )
            )
            # 退避期内不放行；越过退避后放行且容量已收缩为 4
            granted, _ = gate.semaphore._wait_seconds(None, False)
            self.assertFalse(granted)
            clock.advance(31)
            granted, _ = gate.semaphore._wait_seconds(None, False)
            self.assertTrue(granted)
            async with gate:  # 真实 acquire 也能完成
                pass
            self.assertLessEqual(gate.gate_max_in_flight, 8)
            storm_events = [
                e for e in gate.throttle.events if e.get("action") == "storm_halve_and_backoff"
            ]
            self.assertTrue(storm_events)
            self.assertEqual(storm_events[0]["capacity_before"], 8)
            self.assertEqual(storm_events[0]["capacity_after"], 4)


class ScenarioV97IsolatedTests(unittest.IsolatedAsyncioTestCase):
    """v97 duo：单槽 429/1302、同批其余 200 → 槽级退避，不全局停。"""

    async def test_isolated_replay_keeps_run_alive(self):
        gate, clock = make_gate(4)
        transport = SyntheticTransport([], clock=clock)
        script = {
            "judgment-0001-r1-a1": ScriptedOutcome("success", duration_seconds=300.0),
            "judgment-0002-r2-a1": ScriptedOutcome("1302", duration_seconds=0.2),
            "judgment-0003-r1-a1": ScriptedOutcome("success", duration_seconds=310.0),
            "judgment-0004-r1-a1": ScriptedOutcome("success", duration_seconds=313.9),
        }
        results = await asyncio.gather(
            *(send_through(gate, transport, s, o) for s, o in script.items()),
            return_exceptions=True,
        )
        failures = [r for r in results if isinstance(r, TransportFailure)]
        self.assertEqual(len(failures), 1)
        # 运行续走（其余 3 发完成），无全局停、无并发收缩
        self.assertEqual(gate.capacity, 4)
        self.assertEqual(gate.semaphore.paused_for(), 0.0)
        # 只有失败槽进入 60s 冷却
        self.assertAlmostEqual(
            gate.semaphore.slot_cooldown_for("judgment-0002-r2-a1"), 60.0, places=3
        )
        for slot in ("judgment-0001-r1-a1", "judgment-0003-r1-a1", "judgment-0004-r1-a1"):
            self.assertEqual(gate.semaphore.slot_cooldown_for(slot), 0.0)
        self.assertEqual(gate.gate_max_in_flight, 4)
        # gate 把失败透传给 launcher 闩锁层处理（未被吞掉）
        self.assertIn("1302", str(failures[0]))


class ScenarioV89WindowTests(unittest.IsolatedAsyncioTestCase):
    """v89 恢复派发：7 连拒 1308 → 窗口暂停 + 恢复点落盘 + 重置后恢复。"""

    async def test_window_exhaustion_pauses_and_checkpoints(self):
        with tempfile.TemporaryDirectory() as state_dir:
            gate, clock = make_gate(4, state_dir=state_dir)
            transport = SyntheticTransport([], clock=clock)
            # 首发单独等待：确定性拿到暂停/恢复点状态
            with self.assertRaises(TransportFailure):
                await send_through(
                    gate,
                    transport,
                    "judgment-0005-r1-a1",
                    ScriptedOutcome("1308"),
                )
            self.assertEqual(gate.semaphore.paused_for(), 660.0)
            checkpoint_path = os.path.join(
                state_dir, "throttle-recovery-checkpoint.json"
            )
            self.assertTrue(os.path.exists(checkpoint_path))
            with open(checkpoint_path, encoding="utf-8") as handle:
                checkpoint = json.load(handle)
            self.assertAlmostEqual(
                checkpoint["reset_at_epoch"], EXPECTED_RESET_EPOCH, places=3
            )
            self.assertEqual(checkpoint["pending_slots"], ["judgment-0005-r1-a1"])
            self.assertIn("v89/v90", checkpoint["nested_recovery_semantics"])
            # 其余 6 发（v89 的 6×a2 重试）：暂停期内全部被 gate 扣住，
            # 由假钟自推进越过暂停点后逐一放行 → 全部 1308 拒绝（与实证同构）
            remaining = [
                (f"judgment-000{i}-r2-a2", ScriptedOutcome("1308")) for i in range(1, 7)
            ]
            results = await asyncio.wait_for(
                asyncio.gather(
                    *(send_through(gate, transport, s, o) for s, o in remaining),
                    return_exceptions=True,
                ),
                timeout=30,
            )
            self.assertTrue(all(isinstance(r, TransportFailure) for r in results))
            self.assertEqual(len(transport.calls), 7)
            # 窗口重置点+margin 之后 gate 恢复放行（此时钟已被自推进越过）
            self.assertEqual(gate.semaphore.paused_for(), 0.0)
            async with gate:
                pass


class ScenarioV75ZeroByteTests(unittest.IsolatedAsyncioTestCase):
    """v75：大包 0 字节 1200s 硬超时 → 大包窗口关闭 + 建议错峰。"""

    async def test_zero_byte_replay_closes_big_batch_window(self):
        gate, clock = make_gate(5, provider="minimax")
        transport = SyntheticTransport([], clock=clock)
        big = dict(payload_bytes=60000, batch_size=5)
        with self.assertRaises(TransportFailure):
            async with gate.slot("judgment-0003-r2-a1", **big):
                await transport.call("judgment-0003-r2-a1", outcome=ScriptedOutcome(
                    "zero_byte", duration_seconds=HARD_TIMEOUT_SECONDS, batch_size=5
                ), **big)
        self.assertAlmostEqual(
            gate.semaphore.window_closed_for(), 1800.0, places=3
        )
        # 大包 acquire 被窗口扣住（同步判定缝断言，不真实自旋）
        granted_big, _ = gate.semaphore._wait_seconds(None, True)
        self.assertFalse(granted_big)
        # 小探针仍可放行，但探针成功不重开窗口（v77 教训）
        granted_probe, _ = gate.semaphore._wait_seconds("probe-1", False)
        self.assertTrue(granted_probe)
        gate.record_success("probe-1")
        self.assertAlmostEqual(
            gate.semaphore.window_closed_for(), 1800.0, places=3
        )
        # cooldown 到期后大包重新放行（建议错峰由决策记录承载）
        clock.advance(1801)
        granted_big, _ = gate.semaphore._wait_seconds(None, True)
        self.assertTrue(granted_big)
        suggestions = [
            e["suggestion"]
            for e in gate.throttle.events
            if e.get("event") == "failure" and e.get("category") == CATEGORY_ZERO_BYTE_TIMEOUT
        ]
        self.assertTrue(suggestions and "off-peak" in suggestions[0])


class LauncherIntegrationTests(unittest.IsolatedAsyncioTestCase):
    """launcher_integration.ThrottledGuard：v89 launcher send gate 的自适应替身。"""

    async def test_throttled_guard_v87_replay(self):
        with tempfile.TemporaryDirectory() as state_dir:
            clock, sleep = make_fake_env(
                start_wall=EXPECTED_RESET_EPOCH - 600.0
            )
            guard = ThrottledGuard(
                8,
                provider="glm",
                state_dir=state_dir,
                clock=clock,
                sleep_fn=sleep,
            )
            transport = SyntheticTransport([], clock=clock)

            async def invoke(slot, outcome):
                return await transport.call(
                    slot, payload_bytes=outcome.payload_bytes, outcome=outcome
                )

            script = {
                f"judgment-000{i}-r1-a1": ScriptedOutcome(
                    "1302" if i <= 6 else "success"
                )
                for i in range(1, 9)
            }
            results = await asyncio.gather(
                *(
                    guard.send_gated_slot(
                        slot,
                        invoke,
                        slot,
                        outcome,
                        payload_bytes=outcome.payload_bytes,
                        batch_size=outcome.batch_size,
                    )
                    for slot, outcome in script.items()
                ),
                return_exceptions=True,
            )
            self.assertEqual(
                len([r for r in results if isinstance(r, TransportFailure)]), 6
            )
            # 风暴后：有效并发收缩 8→4；越过退避后完成断言全绿
            self.assertEqual(guard.snapshot()["capacity"], 4)
            clock.advance(31)
            checks = guard.completion_assertions()
            self.assertTrue(all(checks.values()), checks)
            self.assertLessEqual(
                guard.send_gate.gate_max_in_flight,
                guard.effective_send_concurrency,
            )

    async def test_gate_reraises_unchanged_transport_failure(self):
        gate, clock = make_gate(2)
        transport = SyntheticTransport([], clock=clock)
        original = ScriptedOutcome("1302")
        with self.assertRaises(TransportFailure) as caught:
            async with gate:
                await transport.call("s", outcome=original)
        self.assertEqual(caught.exception.http_status, 429)
        self.assertEqual(caught.exception.body["error"]["code"], "1302")


# ===========================================================================
# F. 匿名评审 v3 C-T1/C-T2 语义修复：取消记账 / 本地失败不计成功 / FIFO 等待队列
# ===========================================================================


class LocalCancelledTests(unittest.IsolatedAsyncioTestCase):
    """C-T1①：CancelledError 记 local_cancelled，绝不入 provider failure 账本。"""

    def test_classify_exception_categorises_cancelled_as_local(self):
        result = classify_exception(asyncio.CancelledError())
        self.assertEqual(result.category, CATEGORY_LOCAL_CANCELLED)
        # 本地类别都在策略表里有说明行
        self.assertIn(CATEGORY_LOCAL_CANCELLED, POLICY_TABLE)
        self.assertIn(CATEGORY_LOCAL_ERROR, POLICY_TABLE)

    async def test_cancelled_send_never_counts_as_provider_failure(self):
        gate, clock = make_gate(4, provider="glm")
        # 先制造一次真实收缩，验证取消不叠加任何节流动作
        gate.throttle.report_failure(classification_1302(), slot="a")
        gate.throttle.report_failure(classification_1302(), slot="b")
        self.assertEqual(gate.capacity, 2)
        gate.throttle.report_success(slot="warm")  # streak=1，取消后必须保持

        async def cancellable_send():
            async with gate.slot("judgment-0009-r1-a1"):
                await asyncio.Event().wait()  # 模拟在途发送被操作员停止

        task = asyncio.create_task(cancellable_send())
        for _ in range(3):
            await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        events = gate.throttle.events
        self.assertTrue(any(e.get("event") == "local_cancelled" for e in events))
        self.assertFalse(any(e.get("event") == "failure" and
                             e.get("category") not in (CATEGORY_LOCAL_CANCELLED,)
                             and e.get("slot") == "judgment-0009-r1-a1" for e in events))
        cancelled_rows = [e for e in events if e.get("event") == "local_cancelled"]
        self.assertEqual(cancelled_rows[0]["action"], "no_throttle_change")
        # 取消不触发容量收缩/暂停/槽冷却，也不清成功计数
        self.assertEqual(gate.capacity, 2)
        self.assertEqual(gate.semaphore.paused_for(), 0.0)
        self.assertEqual(gate.semaphore.slot_cooldown_for("judgment-0009-r1-a1"), 0.0)
        self.assertEqual(gate.throttle._success_streak, 1)
        # 槽已归还（无泄漏）
        self.assertEqual(gate.gate_in_flight, 0)
        self.assertTrue(gate.completion_assertions()["no_in_flight_leak"])


class LocalStructuredFailureTests(unittest.IsolatedAsyncioTestCase):
    """C-T2②：with 体的本地异常（ValueError 等）不得计为 success / 拼出容量恢复。"""

    async def test_local_valueerror_resets_streak_and_blocks_recovery(self):
        gate, clock = make_gate(4)
        # 1302 风暴：4→2（与既有 test_capacity_recovers_after_healthy_streak 同构）
        gate.throttle.report_failure(classification_1302(), slot="a")
        gate.throttle.report_failure(classification_1302(), slot="b")
        self.assertEqual(gate.capacity, 2)
        clock.advance(31 + 600)  # 退避过期 + 距收缩 ≥ 恢复间隔

        # 5 次真实成功（streak=5）后夹一次本地 ValueError 失败
        for i in range(5):
            async with gate:
                pass
        self.assertEqual(gate.throttle._success_streak, 5)
        with self.assertRaises(ValueError):
            async with gate.slot("local-bad-a1", payload_bytes=10, batch_size=1):
                raise ValueError("structured failure returned by invoke")
        # 本地失败：单独账本行 + 清零成功计数 + 容量不变
        local_rows = [e for e in gate.throttle.events if e.get("event") == "local_error"]
        self.assertTrue(local_rows)
        self.assertEqual(local_rows[0]["error_type"], "ValueError")
        self.assertEqual(local_rows[0]["action"], "reset_success_streak_only")
        self.assertEqual(gate.throttle._success_streak, 0)
        # 再一次成功只到 streak=1：绝不能触发容量恢复（旧缺陷正是在此 +1）
        async with gate:
            pass
        recoveries = [e for e in gate.throttle.events
                      if e.get("action") == "capacity_recover"]
        self.assertEqual(recoveries, [])
        self.assertEqual(gate.capacity, 2)
        # 对照组：随后 6 连续真实成功恢复机制本身未被破坏
        for i in range(6):
            async with gate:
                pass
        self.assertEqual(gate.capacity, 3)
        # 本地失败也不留暂停/槽冷却（不是 provider 信号）
        self.assertEqual(gate.semaphore.paused_for(), 0.0)
        self.assertEqual(gate.semaphore.slot_cooldown_for("local-bad-a1"), 0.0)

    async def test_report_failure_dispatches_local_categories_defensively(self):
        gate, clock = make_gate(4)
        gate.throttle.report_failure(
            classify_exception(asyncio.CancelledError()), slot="s")
        self.assertTrue(any(e.get("event") == "local_cancelled"
                            for e in gate.throttle.events))
        self.assertEqual(gate.capacity, 4)


class FifoWaitQueueTests(unittest.IsolatedAsyncioTestCase):
    """C-T1③：FIFO 等待队列取代 50ms 轮询（asyncio.Queue 同构：deque+事件）。"""

    def _sem(self, clock, sleep):
        return ShrinkableSemaphore(1, clock=clock, sleep_fn=sleep)

    async def test_grant_order_is_strictly_fifo_and_synchronous(self):
        clock, sleep = make_fake_env()
        sem = self._sem(clock, sleep)
        order = []
        await sem.acquire()  # holder（快路径）

        async def waiter(tag):
            await sem.acquire()
            order.append(tag)
            sem.release()

        tasks = [asyncio.create_task(waiter(tag)) for tag in ("A", "B", "C")]
        for _ in range(4):
            await asyncio.sleep(0)
        self.assertEqual(sem.waiting, 3)
        sem.release()
        # FIFO 同步授予：release 的同一临界区内队首 A 已拿到（无 ≤50ms 延迟地板）
        self.assertEqual(sem.in_flight, 1)
        await asyncio.gather(*tasks)
        self.assertEqual(order, ["A", "B", "C"])  # 后到者不可能越过更早者（无饥饿）
        self.assertEqual(sem.in_flight, 0)

    async def test_capacity_waiters_never_poll(self):
        clock = FakeClock()
        sleep_calls = []

        async def counting_sleep(seconds):
            sleep_calls.append(seconds)
            await asyncio.sleep(0)

        sem = self._sem(clock, counting_sleep)
        await sem.acquire()  # holder

        async def waiter(tag):
            await sem.acquire()
            sem.release()

        tasks = [asyncio.create_task(waiter(tag)) for tag in ("A", "B", "C")]
        for _ in range(8):  # 事件循环空转多轮：旧实现每轮 3×0.05 轮询
            await asyncio.sleep(0)
        self.assertEqual(sem.waiting, 3)
        self.assertEqual(sleep_calls, [])  # 纯事件等待，零轮询
        sem.release()
        await asyncio.gather(*tasks)
        self.assertEqual(sleep_calls, [])  # 授予路径同样无需睡眠

    async def test_cancelled_waiter_removed_without_leaking_or_blocking(self):
        clock, sleep = make_fake_env()
        sem = self._sem(clock, sleep)
        order = []
        await sem.acquire()

        async def waiter(tag):
            await sem.acquire()
            order.append(tag)
            sem.release()

        a, b, c = (asyncio.create_task(waiter(tag)) for tag in ("A", "B", "C"))
        for _ in range(4):
            await asyncio.sleep(0)
        self.assertEqual(sem.waiting, 3)
        b.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await b
        self.assertEqual(sem.waiting, 2)  # 出队干净
        sem.release()
        await asyncio.gather(a, c)
        self.assertEqual(order, ["A", "C"])
        self.assertEqual(sem.in_flight, 0)

    async def test_deadline_waiter_does_not_head_block_later_waiters(self):
        # 槽冷却等自身期限不构成队头阻塞：不同槽的后来者照常放行。
        # sleep 只让出不推进假钟（期限等待者保持阻塞，由测试推进时钟）。
        clock = FakeClock()

        async def yielding_sleep(seconds):
            await asyncio.sleep(0)

        sem = ShrinkableSemaphore(2, clock=clock, sleep_fn=yielding_sleep)
        await sem.acquire(slot="warming-slot")  # in_flight=1
        sem.slot_cooldown("cooling-slot", clock.mono() + 60)

        async def cooling():
            await sem.acquire(slot="cooling-slot")  # 只被自身 60s 冷却挡住
            sem.release()

        async def fresh():
            await sem.acquire(slot="fresh-slot")  # 容量尚 1：应立即自授予
            sem.release()

        cooling_task = asyncio.create_task(cooling())
        for _ in range(3):
            await asyncio.sleep(0)
        self.assertGreater(sem.waiting, 0)  # cooling 在队列里睡着等期限
        fresh_task = asyncio.create_task(fresh())
        for _ in range(3):
            await asyncio.sleep(0)
        self.assertTrue(fresh_task.done())  # fresh 不被 cooling 的队头期限阻塞
        await fresh_task
        clock.advance(61)  # 冷却到期：cooling 的下一轮探测自授予
        await cooling_task
        sem.release()  # warming-slot 归还
        self.assertEqual(sem.in_flight, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
