"""flake_check.py — golden oracle 的 det 断言抖动率检测（fusion_replay.py 原型的通用化）。

用法：
    .venv/bin/python probe_longhorizon/flake_check.py --suite <id> [--rounds N]

流程：
1. 与 golden_replay 相同口径读 suite + serve golden 目录
   （复用其 _load_change_spec/_det_assertions/_run_set，不重写 serve 逻辑）
2. 对每个 cpK 的生效 det 断言集独立跑 N 轮（run_det_assertions 每条断言开新 page，
   轮间天然互不污染，等于每轮全新 page load）
3. 逐断言把 N 轮 verdict 二值化成 pass/fail：结论翻转 → FLAKY；
   sampled_value 等数值的合法波动不算抖动，只看 pass/fail 翻转
4. 报告写 probe_longhorizon/artifacts/flake_check/<suite>.json；任何断言抖动 → 退出码 1

抖动断言是冤判/漏判的抛硬币源：oracle 自己都稳定复现不了，判模型时同一实现
这轮 PASS 下轮 FAIL。golden_replay --flake N 会在回放后调本模块并把报告嵌进
golden replay 报告的 flake 段；task_admission R16 对每条抖动断言发 W。
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from probe_longhorizon import det_runner, golden_replay

BENCHMARKS = ROOT / "benchmarks"
OUT = Path(__file__).parent / "artifacts" / "flake_check"


def _passed(verdict: str) -> bool:
    """pass/fail 二值化：仅 PASS 记过；FAIL/UNVERIFIED/SKIP 一律记没过。

    与 golden_replay 的冤判口径一致（FAIL 和 UNVERIFIED 都是"没过"），
    因此 FAIL↔UNVERIFIED 互翻不算抖动，PASS↔任何非 PASS 才算。
    """
    return verdict == "PASS"


def analyze_rounds(rounds_rows: list[list[dict]]) -> dict:
    """N 轮 det 结果（每轮 = run_det_assertions 返回的 verdict 行列表）→ 逐断言抖动分析。

    纯函数：只读 verdict 行 dict，不碰浏览器，单测直接喂假数据。
    行里的 kind/criterion_id（golden_replay._run_set 并入的）透传到报告便于定位。
    """
    slots: dict[str, dict] = {}
    order: list[str] = []
    for rows in rounds_rows:
        for r in rows:
            aid = r.get("assertion_id", "unknown")
            slot = slots.get(aid)
            if slot is None:
                slot = {"assertion_id": aid,
                        "kind": r.get("kind"),
                        "criterion_id": r.get("criterion_id"),
                        "verdicts": []}
                slots[aid] = slot
                order.append(aid)
            slot["verdicts"].append(r.get("verdict", "UNVERIFIED"))
    assertions = []
    for aid in order:
        slot = slots[aid]
        outcomes = [_passed(v) for v in slot["verdicts"]]
        # 抖动 = pass/fail 结论在多轮间不一致；数值波动不进入此判定
        flaky = any(o != outcomes[0] for o in outcomes)
        assertions.append({**slot, "passes": sum(outcomes), "flaky": flaky})
    return {
        "det_assertion_count": len(assertions),
        "flaky_count": sum(1 for a in assertions if a["flaky"]),
        "assertions": assertions,
    }


async def check(suite_id: str, rounds: int = 5) -> dict:
    """对 suite 的 golden 跑 N 轮 det 断言抖动检测，返回报告 dict（同时写 artifacts JSON）。"""
    report_path = OUT / f"{suite_id}.json"
    report: dict = {
        "suite": suite_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "rounds": rounds,
        "checkpoints": [],
        "flaky_count": 0,
        "errors": [],
        "overall": "ERROR",
    }
    try:
        cs = golden_replay._load_change_spec()
        suite_path = BENCHMARKS / suite_id / "suite.json"
        if not suite_path.exists():
            raise golden_replay.GoldenReplayError(f"suite.json 不存在: {suite_path}")
        try:
            suite_raw = suite_path.read_text()
            entry = json.loads(suite_raw)["prompts"][0]
        except (json.JSONDecodeError, KeyError, IndexError) as e:
            raise golden_replay.GoldenReplayError(f"suite.json 格式错误: {type(e).__name__}: {e}")
        # 同 golden_replay：报告头写 suite 哈希，开跑前删旧报告防陈旧结果残留
        report["suite_sha1"] = hashlib.sha1(suite_raw.encode()).hexdigest()[:12]
        if report_path.exists():
            report_path.unlink()
        if not cs.is_change_suite(entry):
            raise golden_replay.GoldenReplayError(f"{suite_id} 不是 change suite（prompt entry 无 changes 字段）")
        try:
            changes = cs.load_changes(entry)
        except Exception as e:
            raise golden_replay.GoldenReplayError(f"change_spec 校验失败: {type(e).__name__}: {e}")
        if rounds < 2:
            raise golden_replay.GoldenReplayError(f"rounds={rounds} < 2，单轮无从判定抖动（至少 2 轮）")

        n = len(changes)
        golden_dir = BENCHMARKS / suite_id / "golden"
        missing = [f"cp{K}_index.html" for K in range(1, n + 1)
                   if not (golden_dir / f"cp{K}_index.html").exists()]
        if missing:
            raise golden_replay.GoldenReplayError(f"golden 缺失（R11）: {', '.join(missing)}")

        # /assets/ 挂到 benchmarks/（同 golden_replay），golden 页面引 vendored 资源时不 404
        server, port = det_runner.serve_dir(golden_dir, mounts={"/assets/": BENCHMARKS})
        try:
            for K in range(1, n + 1):
                items, _ = golden_replay._det_assertions(cs, entry, K - 1)
                url = f"http://127.0.0.1:{port}/cp{K}_index.html"
                rounds_rows = [await golden_replay._run_set(url, items) for _ in range(rounds)]
                report["checkpoints"].append({
                    "checkpoint": K, "golden": f"cp{K}_index.html",
                    **analyze_rounds(rounds_rows),
                })
                report["flaky_count"] += report["checkpoints"][-1]["flaky_count"]
        finally:
            det_runner.stop(server)
    except golden_replay.GoldenReplayError as e:
        report["errors"].append(str(e))

    if not report["errors"]:
        report["overall"] = "FLAKY" if report["flaky_count"] else "STABLE"

    OUT.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    return report


def print_summary(report: dict) -> None:
    """stdout 摘要：每 checkpoint 一行 + 每条抖动断言一行 + 总体结论。"""
    print(f"flake_check: {report['suite']} ({report['rounds']} 轮)")
    for e in report["errors"]:
        print(f"  ERROR: {e}")
    for c in report["checkpoints"]:
        print(f"  cp{c['checkpoint']}: {c['det_assertion_count']} det assertions, flaky={c['flaky_count']}")
        for a in c["assertions"]:
            if a["flaky"]:
                print(f"    FLAKY {a['assertion_id']} ({a.get('criterion_id')}): "
                      f"PASS {a['passes']}/{len(a['verdicts'])} 轮 — {a['verdicts']}")
    print(f"总体: {report['overall']}  (flaky={report['flaky_count']}, "
          f"报告: {OUT / (report['suite'] + '.json')})")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", required=True)
    ap.add_argument("--rounds", type=int, default=5,
                    help="每 checkpoint 独立回放轮数（默认 5，至少 2 才能判定抖动）")
    a = ap.parse_args()
    report = asyncio.run(check(a.suite, rounds=a.rounds))
    print_summary(report)
    sys.exit(0 if report["overall"] == "STABLE" else 1)


if __name__ == "__main__":
    main()
