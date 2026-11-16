"""test_build_guard — 集成适配器测试（正路径 / 负路径 / 与 P0-A guard、
prescreen_gate 的链序）。

全部离线：合成 probe（synthetic_transport.ScriptedProbe）+ 合成 build
transport（SyntheticBuildInvoke）+ 假 guard/假 prescreen 层，零网络、零凭据、
无任何题目硬编码。运行：

    python3 -m unittest test_build_guard -v     # 或 pytest test_build_guard.py
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest

import build_guard
from build_guard import (
    BuildBudgetBlocked,
    BuildGuardStack,
    BuildWindowClosed,
    install_build_guard,
    is_build_call,
    wrap_invoke_with_build_guard,
)
from build_budget import BuildBudgetManager
from dns_preflight import EndpointPreflight, FakeClock
from synthetic_transport import (
    CURL6_DETAIL,
    ONE_SIZE_FITS_ALL_TOKENS,
    SLOW_WINDOW_TIMEOUT_SECONDS,
    SleepRecorder,
    ScriptedProbe,
    SyntheticBuildInvoke,
    always_ok_probe,
    BuildOutcome,
    BuildTransportFailure,
    dns_outcome,
    dns_window_probe,
    healthy_build_script,
    ok_outcome,
)

PROVIDER = {"provider": "provider-alpha", "base_url": "https://alpha.example/api"}
WORK = "/tmp-output/run-x/task-aa/parent-01"      # 末两段 -> parent 身份


def make_preflight(probe, *, state_dir=None):
    clock = FakeClock()
    sleep = SleepRecorder(clock)
    engine = EndpointPreflight(probe_fn=probe, clock=clock, sleep_fn=sleep,
                               state_dir=state_dir)
    return engine, clock


def make_budget(state_dir=None):
    return BuildBudgetManager(state_dir=state_dir)


def run(coro):
    return asyncio.run(coro)


class PositivePathTests(unittest.TestCase):
    def test_build_passes_preflight_and_budget_then_invokes(self):
        probe = always_ok_probe()
        preflight, _ = make_preflight(probe)
        budget = make_budget()
        transport = SyntheticBuildInvoke(healthy_build_script(2),
                                         clock=FakeClock())
        order = []
        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=budget,
            provider_config=PROVIDER,
            spec_resolver=lambda w, n, k: {"atoms": 3, "scenarios": 4},
            order_log=order)

        async def main():
            one = await wrapper(WORK, "prompt", "build-1", "openai", 600)
            two = await wrapper(WORK, "prompt", "build-2", "openai", 600)
            return one, two

        one, two = run(main())
        self.assertTrue(one["approved"] and two["approved"])
        self.assertEqual(transport.call_count, 2)
        # DNS 预检只探一次（30s 缓存复用），build-2 无新探测
        self.assertEqual(probe.call_count, 1)
        # 预算注入：复杂度 12 -> 中档 32768（不是 65536）
        for call in transport.calls:
            self.assertEqual(call.kwargs["max_output_tokens"], 32768)
        # 计数器 2、成功时长进 p75 历史
        self.assertEqual(budget.builds_used("task-aa/parent-01"), 2)
        self.assertEqual(len(budget.history), 2)
        # timeout 未被覆盖（P0-A 组件 1 绝对绑定 policy timeout）
        self.assertEqual(transport.calls[0].timeout, 600)

    def test_tier_flows_through_to_the_call(self):
        preflight, _ = make_preflight(always_ok_probe())
        budget = make_budget()
        transport = SyntheticBuildInvoke(healthy_build_script(3))
        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=budget,
            provider_config=PROVIDER,
            spec_resolver=lambda w, n, k: {"atoms": 2, "scenarios": 2})
        # 简单档 16384；中档 32768；复杂档 65536（裁决：复杂顶格 64K，
        # 但简单/中等档不再陪着背 64K 大包）
        specs = [{"atoms": 2, "scenarios": 2}, {"atoms": 4, "scenarios": 3},
                 {"atoms": 9, "scenarios": 9}]
        cursor = {"i": 0}

        def resolver(_w, _n, _k):
            value = specs[cursor["i"]]
            cursor["i"] += 1
            return value

        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=budget,
            provider_config=PROVIDER, spec_resolver=resolver)

        async def main():
            await wrapper(WORK, "p", "build-1", "h", 600)
            await wrapper(WORK, "p", "build-1", "h", 600)
            await wrapper(WORK, "p", "build-1", "h", 600)

        run(main())
        tokens = [call.kwargs["max_output_tokens"] for call in transport.calls]
        self.assertEqual(tokens, [16384, 32768, 65536])
        self.assertLess(tokens[0], ONE_SIZE_FITS_ALL_TOKENS)
        self.assertLess(tokens[1], ONE_SIZE_FITS_ALL_TOKENS)

    def test_explicit_max_output_tokens_never_overridden(self):
        preflight, _ = make_preflight(always_ok_probe())
        budget = make_budget()
        transport = SyntheticBuildInvoke(healthy_build_script(1))
        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=budget,
            provider_config=PROVIDER,
            spec_resolver=lambda w, n, k: {"atoms": 2, "scenarios": 2})

        async def main():
            return await wrapper(WORK, "p", "build-1", "h", 600,
                                 max_output_tokens=8192)

        result = run(main())
        self.assertTrue(result["approved"])
        self.assertEqual(transport.calls[0].kwargs["max_output_tokens"], 8192)

    def test_injection_disabled_mode(self):
        # P0-A 组件 4 以 env 钉扎选项的部署：不注入任何 kwarg
        preflight, _ = make_preflight(always_ok_probe())
        budget = make_budget()
        transport = SyntheticBuildInvoke(healthy_build_script(1))
        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=budget,
            provider_config=PROVIDER,
            spec_resolver=lambda w, n, k: {"atoms": 2, "scenarios": 2},
            inject_max_output_tokens=False)

        async def main():
            return await wrapper(WORK, "p", "build-1", "h", 600)

        run(main())
        self.assertNotIn("max_output_tokens", transport.calls[0].kwargs)

    def test_non_build_calls_pass_through_untouched(self):
        preflight, _ = make_preflight(always_ok_probe())
        budget = make_budget()
        transport = SyntheticBuildInvoke(healthy_build_script(1))
        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=budget,
            provider_config=PROVIDER)

        async def main():
            return await wrapper(WORK, "p", "judgment-0001-r1-a1", "h", 1200,
                                 atomic_scope=("a", "s"), scenario_ids=["s1"])

        result = run(main())
        self.assertTrue(result["approved"])
        # 非构建调用：不探测、不计预算、不注入选项
        self.assertEqual(transport.calls[0].kwargs,
                         {"atomic_scope": ("a", "s"), "scenario_ids": ["s1"]})

    def test_parent_resolution_from_work_path(self):
        preflight, _ = make_preflight(always_ok_probe())
        budget = make_budget()
        transport = SyntheticBuildInvoke(healthy_build_script(1))
        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=budget,
            provider_config=PROVIDER)

        async def main():
            await wrapper(WORK, "p", "build-1", "h", 600)

        run(main())
        self.assertEqual(budget.builds_used("task-aa/parent-01"), 1)


class NegativeDnsTests(unittest.TestCase):
    def test_dns_window_closed_blocks_build_before_sending(self):
        probe = dns_window_probe()                  # 3 连 dns 失败 -> 关窗
        preflight, _ = make_preflight(probe)
        budget = make_budget()
        transport = SyntheticBuildInvoke(healthy_build_script(1))
        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=budget,
            provider_config=PROVIDER,
            spec_resolver=lambda w, n, k: {"atoms": 2, "scenarios": 2})

        async def main():
            with self.assertRaises(BuildWindowClosed) as caught:
                await wrapper(WORK, "p", "build-1", "h", 600)
            second = await wrapper(WORK, "p", "build-1", "h", 600)
            return caught, second

        # 关窗后第二次调用：不再探测（window_state 直接拒绝）
        with self.assertRaises(BuildWindowClosed):
            run(main())
        self.assertEqual(transport.call_count, 0)   # build 从未发出
        self.assertEqual(budget.builds_used("task-aa/parent-01"), 0)
        # 预算也没被消耗——DNS 拦截发生在预算之前（链序 dns -> budget）
        self.assertTrue(preflight.provider_paused(PROVIDER))
        # 3 次探测 + 5s/15s 退避全部来自预检层，~21 秒而非 3 次整 build
        self.assertEqual(probe.call_count, 3)

    def test_blocked_exception_carries_evidence(self):
        probe = dns_window_probe()
        preflight, _ = make_preflight(probe)
        transport = SyntheticBuildInvoke(healthy_build_script(1))
        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=make_budget(),
            provider_config=PROVIDER)

        async def main():
            with self.assertRaises(BuildWindowClosed) as caught:
                await wrapper(WORK, "p", "build-1", "h", 600)
            return caught.exception

        error = run(main())
        self.assertEqual(error.preflight_result.consecutive_failures, 3)
        self.assertIn(CURL6_DETAIL, error.preflight_result.attempts[0]["detail"])
        record = error.as_dict()
        self.assertEqual(record["error"], "dns_window_closed")
        self.assertEqual(record["preflight"]["decision"], "dns_window_closed")

    def test_window_reopens_after_recheck(self):
        probe = ScriptedProbe([dns_outcome(), dns_outcome(), dns_outcome(),
                               ok_outcome()])
        preflight, clock = make_preflight(probe)
        budget = make_budget()
        transport = SyntheticBuildInvoke(healthy_build_script(1))
        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=budget,
            provider_config=PROVIDER)

        async def main():
            with self.assertRaises(BuildWindowClosed):
                await wrapper(WORK, "p", "build-1", "h", 600)
            clock.advance(45)                        # 过重探点
            return await wrapper(WORK, "p", "build-1", "h", 600)

        result = run(main())
        self.assertTrue(result["approved"])
        self.assertEqual(transport.call_count, 1)

    def test_provider_config_resolution_per_call(self):
        probe = always_ok_probe()
        preflight, _ = make_preflight(probe)
        seen = []

        def resolver(work, name, kwargs):
            seen.append((name, kwargs.get("channel")))
            if kwargs.get("channel") == "skip":
                return None                          # 该调用跳过预检
            return PROVIDER

        transport = SyntheticBuildInvoke(healthy_build_script(2))
        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=make_budget(),
            provider_config=resolver)

        async def main():
            await wrapper(WORK, "p", "build-1", "h", 600, channel="probe")
            await wrapper(WORK, "p", "build-1", "h", 600, channel="skip")

        run(main())
        self.assertEqual(seen, [("build-1", "probe"), ("build-1", "skip")])
        self.assertEqual(probe.call_count, 1)        # 只有第一个真的探测了

    def test_build_failure_invalidates_preflight_cache(self):
        probe = ScriptedProbe([ok_outcome(), ok_outcome()])
        preflight, _ = make_preflight(probe)
        transport = SyntheticBuildInvoke(
            [BuildOutcome("success"), BuildOutcome("dns_fail"),
             BuildOutcome("success")])
        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=make_budget(),
            provider_config=PROVIDER)

        async def main():
            await wrapper(WORK, "p", "build-1", "h", 600)   # ok（缓存成功）
            try:
                await wrapper(WORK, "p", "build-1", "h", 600)  # 0s DNS 失败
            except BuildTransportFailure:
                pass
            count_after_failure = probe.call_count
            await wrapper(WORK, "p", "build-1", "h", 600)   # 缓存已作废 -> 重探
            return count_after_failure

        count_after_failure = run(main())
        self.assertEqual(count_after_failure, 1)     # 第二次 build 走了缓存
        self.assertEqual(probe.call_count, 2)        # 第三次 build 重新预检


class NegativeBudgetTests(unittest.TestCase):
    def test_cap_exceeded_blocks_build_without_main_approval(self):
        preflight, _ = make_preflight(always_ok_probe())
        budget = make_budget()
        transport = SyntheticBuildInvoke(healthy_build_script(3))
        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=budget,
            provider_config=PROVIDER,
            spec_resolver=lambda w, n, k: {"atoms": 2, "scenarios": 2})

        async def main():
            for index in range(3):
                await wrapper(WORK, "p", "build-1", "h", 600)
            with self.assertRaises(BuildBudgetBlocked) as caught:
                await wrapper(WORK, "p", "build-1", "h", 600)
            return caught.exception

        error = run(main())
        self.assertEqual(error.budget.build_attempt, 4)
        self.assertEqual(error.budget.builds_cap, 3)
        self.assertEqual(error.budget.escalation["event"],
                         "build_cap_exceeded_escalation")
        self.assertEqual(transport.call_count, 3)    # 第 4 个 build 没发出
        record = error.as_dict()
        self.assertEqual(record["error"], "build_budget_blocked")

    def test_main_approval_kwarg_unblocks(self):
        preflight, _ = make_preflight(always_ok_probe())
        budget = make_budget()
        transport = SyntheticBuildInvoke(healthy_build_script(4))
        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=budget,
            provider_config=PROVIDER,
            spec_resolver=lambda w, n, k: {"atoms": 2, "scenarios": 2})

        async def main():
            for _ in range(3):
                await wrapper(WORK, "p", "build-1", "h", 600)
            with self.assertRaises(BuildBudgetBlocked):
                await wrapper(WORK, "p", "build-1", "h", 600)
            return await wrapper(WORK, "p", "build-1", "h", 600,
                                 main_approval={"approved_by": "MAIN"})

        result = run(main())
        self.assertTrue(result["approved"])
        self.assertEqual(transport.call_count, 4)


class ChainOrderTests(unittest.TestCase):
    """链序 guard → dns_preflight → prescreen_gate → build_budget → invoke_json。"""

    def test_exact_layer_order_for_build_and_review(self):
        order = []

        async def fake_guard_layer(work, prompt, name, harness, timeout, **kw):
            order.append("guard:" + name)
            return await build_guard_layer_inner(work, prompt, name, harness,
                                                 timeout, **kw)

        async def original(work, prompt, name, harness, timeout, **kw):
            order.append("invoke_json:" + name)
            return {"approved": True}

        def gate_wrapper(inner):
            async def gate(work, prompt, name, harness, timeout, **kw):
                order.append("prescreen:" + name)
                return await inner(work, prompt, name, harness, timeout, **kw)
            return gate

        preflight, _ = make_preflight(always_ok_probe())
        stack = BuildGuardStack(preflight=preflight, budget=make_budget(),
                                state_dir=None, order_log=order)
        # dns 层记录 "dns:<name>"，budget 层记录 "budget:<name>"
        # （wrap_invoke_with_build_guard 内部）
        build_guard_layer_inner = wrap_invoke_with_build_guard(
            original, preflight=preflight, budget=make_budget(),
            provider_config=PROVIDER,
            spec_resolver=lambda w, n, k: {"atoms": 2, "scenarios": 2},
            gate_wrapper=gate_wrapper, stack=stack)

        async def main():
            await fake_guard_layer(WORK, "p", "build-1", "h", 600)
            await fake_guard_layer(WORK, "p", "review-1", "h", 600)
            await fake_guard_layer(WORK, "p", "judgment-0001-r1-a1", "h", 1200)

        run(main())
        self.assertEqual(order, [
            "guard:build-1", "dns:build-1", "prescreen:build-1",
            "budget:build-1", "invoke:build-1", "invoke_json:build-1",
            "guard:review-1", "dns:review-1", "prescreen:review-1",
            "budget:review-1", "invoke:review-1", "invoke_json:review-1",
            "guard:judgment-0001-r1-a1", "dns:judgment-0001-r1-a1",
            "prescreen:judgment-0001-r1-a1", "budget:judgment-0001-r1-a1",
            "invoke:judgment-0001-r1-a1", "invoke_json:judgment-0001-r1-a1",
        ])

    def test_dns_blocks_before_budget_and_prescreen(self):
        order = []
        probe = dns_window_probe()
        preflight, _ = make_preflight(probe)

        def gate_wrapper(inner):
            async def gate(work, prompt, name, harness, timeout, **kw):
                order.append("prescreen:" + name)
                return await inner(work, prompt, name, harness, timeout, **kw)
            return gate

        async def original(work, prompt, name, harness, timeout, **kw):
            order.append("invoke_json:" + name)
            return {"approved": True}

        wrapper = wrap_invoke_with_build_guard(
            original, preflight=preflight, budget=make_budget(),
            provider_config=PROVIDER,
            spec_resolver=lambda w, n, k: {"atoms": 2, "scenarios": 2},
            gate_wrapper=gate_wrapper, order_log=order)

        async def main():
            with self.assertRaises(BuildWindowClosed):
                await wrapper(WORK, "p", "build-1", "h", 600)

        run(main())
        # dns 层拒绝时：prescreen / budget / invoke 都没跑到
        self.assertEqual(order, ["dns:build-1"])


class InstallerTests(unittest.TestCase):
    def _driver(self):
        class Driver:
            async def invoke_json(self, work, prompt, name, harness, timeout,
                                  **kwargs):
                return {"approved": True, "name": name}
        return Driver()

    def test_install_patches_and_restores(self):
        driver = self._driver()
        original = driver.invoke_json
        preflight, _ = make_preflight(always_ok_probe())
        with install_build_guard(
                [driver], preflight=preflight, budget=make_budget(),
                provider_config=PROVIDER,
                spec_resolver=lambda w, n, k: {"atoms": 2, "scenarios": 2}) as stack:
            self.assertIsNot(driver.invoke_json, original)

            async def main():
                return await driver.invoke_json(WORK, "p", "build-1", "h", 600)

            result = run(main())
            self.assertTrue(result["approved"])
            self.assertEqual(stack.builds_dispatched, 1)
            self.assertEqual(stack.builds_succeeded, 1)
        self.assertEqual(driver.invoke_json, original)      # 完全恢复

    def test_guarded_runner_style_outer_wrapper_runs_first(self):
        # P0-A 落法：先装 build guard，再装 guarded_runner 式外层 -> guard 最外
        driver = self._driver()
        preflight, _ = make_preflight(always_ok_probe())
        order = []

        with install_build_guard(
                [driver], preflight=preflight, budget=make_budget(),
                provider_config=PROVIDER,
                spec_resolver=lambda w, n, k: {"atoms": 2, "scenarios": 2},
                order_log=order) as stack:

            guarded_original = driver.invoke_json           # = 我们的包装

            async def guarded_runner_invoke(work, prompt, name, harness,
                                            timeout, **kwargs):
                order.append("guard:" + name)
                return await guarded_original(work, prompt, name, harness,
                                              timeout, **kwargs)

            driver.invoke_json = guarded_runner_invoke

            async def main():
                return await driver.invoke_json(WORK, "p", "build-1", "h", 600)

            result = run(main())
            self.assertTrue(result["approved"])

        self.assertEqual(order[:3], ["guard:build-1", "dns:build-1",
                                     "budget:build-1"])
        self.assertTrue(order[-1] == "invoke:build-1")
        summary = stack.completion_summary()
        self.assertEqual(summary["builds_dispatched"], 1)
        self.assertIsNotNone(summary["last_budget"])

    def test_completion_summary_counts_blocks(self):
        driver = self._driver()
        probe = dns_window_probe()
        preflight, _ = make_preflight(probe)
        with install_build_guard(
                [driver], preflight=preflight, budget=make_budget(),
                provider_config=PROVIDER) as stack:

            async def main():
                await driver.invoke_json(WORK, "p", "review-1", "h", 600)
                try:
                    await driver.invoke_json(WORK, "p", "build-1", "h", 600)
                except BuildWindowClosed:
                    pass

            run(main())
        summary = stack.completion_summary()
        self.assertEqual(summary["builds_blocked_dns"], 1)
        self.assertEqual(summary["builds_dispatched"], 0)
        self.assertEqual(summary["paused_providers"],
                         ["provider-alpha|https://alpha.example/api"])

    def test_events_ledger_written(self):
        driver = self._driver()
        preflight, _ = make_preflight(always_ok_probe())
        with tempfile.TemporaryDirectory() as tmp:
            with install_build_guard(
                    [driver], preflight=preflight,
                    budget=make_budget(state_dir=tmp),
                    provider_config=PROVIDER,
                    spec_resolver=lambda w, n, k: {"atoms": 2, "scenarios": 2},
                    state_dir=tmp) as stack:

                async def main():
                    await driver.invoke_json(WORK, "p", "build-1", "h", 600)

                run(main())
            path = os.path.join(tmp, "build-guard-events.jsonl")
            self.assertTrue(os.path.isfile(path))
            events = [json.loads(line) for line in
                      open(path, encoding="utf-8") if line.strip()]
            kinds = [event["event"] for event in events]
            self.assertIn("build_budgeted", kinds)
            self.assertIn("build_success_recorded", kinds)

    def test_install_requires_invoke_json_attribute(self):
        with self.assertRaises(TypeError):
            with install_build_guard([object()]):
                pass


class SlowWindowScenarioTests(unittest.TestCase):
    """实证 ~8% 形态：65536 大包慢窗口 600s 超时——分档预算的动机。"""

    def test_old_world_would_time_out_new_world_budgets_down(self):
        preflight, _ = make_preflight(always_ok_probe())
        budget = make_budget()
        transport = SyntheticBuildInvoke(
            [BuildOutcome("slow_window_timeout"),   # 旧世界：65536 -> 600s 超时
             BuildOutcome("success")])
        wrapper = wrap_invoke_with_build_guard(
            transport, preflight=preflight, budget=budget,
            provider_config=PROVIDER,
            spec_resolver=lambda w, n, k: {"atoms": 2, "scenarios": 2})

        async def main():
            with self.assertRaises(BuildTransportFailure) as caught:
                await wrapper(WORK, "p", "build-1", "h", 600)
            return caught.exception

        # 该场景只证明：wrapper 不吞 transport 失败、请求带的是分档预算
        error = run(main())
        self.assertEqual(error.kind, "timeout")
        self.assertEqual(error.elapsed_seconds, SLOW_WINDOW_TIMEOUT_SECONDS)
        self.assertEqual(error.request_max_output_tokens, 16384)   # 简单档
        self.assertNotEqual(error.request_max_output_tokens,
                            ONE_SIZE_FITS_ALL_TOKENS)

    def test_success_durations_feed_p75(self):
        preflight, _ = make_preflight(always_ok_probe())
        clock = FakeClock()

        class AdvancingTransport:
            calls = 0

            async def __call__(self, work, prompt, name, harness, timeout,
                                **kwargs):
                self.calls += 1
                clock.advance(90.0 * self.calls)     # 90s, 180s, 270s...
                return {"approved": True}

        budget = make_budget()
        wrapper = wrap_invoke_with_build_guard(
            AdvancingTransport(), preflight=preflight, budget=budget,
            provider_config=PROVIDER,
            spec_resolver=lambda w, n, k: {"atoms": 2, "scenarios": 2},
            clock=clock)

        async def main():
            for _ in range(3):
                await wrapper(WORK, "p", "build-1", "h", 600)
            return budget.recommend_budget(
                {"parent": "task-aa/parent-01", "atoms": 2, "scenarios": 2,
                 "main_approval": True})

        budget_after = run(main())
        self.assertEqual(len(budget.history), 3)     # 90,180,270 -> p75=225
        self.assertEqual(budget_after.timeout_basis, "p75_history")
        self.assertEqual(budget_after.timeout_p75_seconds, 225.0)


class HelperTests(unittest.TestCase):
    def test_is_build_call(self):
        for name in ("build", "build-1", "build-2", "build-4"):
            self.assertTrue(is_build_call(name), name)
        for name in ("review-1", "judgment-0001-r1-a1", "acquire-1",
                     "rebuild-x", "buildx"):
            self.assertFalse(is_build_call(name), name)


if __name__ == "__main__":
    unittest.main()
