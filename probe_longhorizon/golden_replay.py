"""golden_replay.py — change suite 准入门：golden oracle 回放（协议 5 节）。

用法：
    .venv/bin/python probe_longhorizon/golden_replay.py --suite <id> [--flake N]

流程：
1. 读 benchmarks/<id>/suite.json，用 change_spec（协议 3 节接口）取各 checkpoint 生效判据
2. 校验 golden/cpK_index.html（K=1..len(changes)）齐全，缺 → ERROR，退出码 1
3. serve_dir(golden) 后对每个 cpK 跑生效判据的全部 deterministic 断言 + det 缺席检查；
   任何 FAIL/UNVERIFIED → 该 checkpoint ERROR（oracle 都过不了的断言是冤判源）
4. 交叉判别：对每个 K≥2，用 cp{K-1} 的 golden 跑 cpK 生效集 + 缺席检查，
   要求至少一条 FAIL 或 probe_missing（golden 诚实暴露契约，缺字段即缺功能；
   全过 → "cpK 变更轮无判别力" ERROR）
5. 报告写 probe_longhorizon/artifacts/golden_replay/<suite>.json；总 ERROR 退出码 1
6. 可选 --flake N：回放完成后跑 N 轮 det 抖动检测（flake_check.check），报告嵌入
   本报告的 flake 段；缺省不跑，行为与旧版逐字节一致
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from probe_longhorizon import det_runner

BENCHMARKS = ROOT / "benchmarks"
OUT = Path(__file__).parent / "artifacts" / "golden_replay"


class GoldenReplayError(Exception):
    """结构性问题（suite 缺失、golden 不齐、change_spec 未就位/校验失败）→ 准入 ERROR。"""


def _load_change_spec():
    """change_spec 由同事并行开发，接口以协议 3 节为准；未就位时准入直接 ERROR。"""
    try:
        from probe_longhorizon import change_spec
    except ImportError as e:
        raise GoldenReplayError(f"change_spec.py 未就位: {e}")
    return change_spec


def _det_assertions(cs, entry: dict, k: int) -> tuple[list[tuple[str, str | None, dict]], int]:
    """checkpoint k（0-based）的确定性断言集 + 被跳过的 agent 模式缺席断言数。

    返回条目为 (kind, criterion_id, assertion)，kind ∈ {criterion, absence}。
    撤字段自动生成的 absent 断言没有 id，补一个可读的 absent:<field> 便于报告定位。
    """
    items: list[tuple[str, str | None, dict]] = []
    for c in cs.active_criteria(entry, k):
        for a in (c.get("assertions") or []):
            if a.get("mode") == "deterministic":
                items.append(("criterion", c["id"], a))
    n_agent_absence = 0
    for a in cs.absence_assertions(entry, k):
        if a.get("mode") == "deterministic":
            aid = a.get("id") or f"absent:{a.get('field')}"
            items.append(("absence", None, {**a, "id": aid}))
        else:
            n_agent_absence += 1
    return items, n_agent_absence


async def _run_set(url: str, items: list[tuple[str, str | None, dict]]) -> list[dict]:
    """跑一组断言并把 kind/criterion_id 并入 verdict 行。"""
    results = await det_runner.run_det_assertions(
        url, [a for _, _, a in items], reuse_page=True)
    return [{"kind": kind, "criterion_id": cid, **r}
            for (kind, cid, _), r in zip(items, results)]


async def replay(suite_id: str) -> dict:
    """对 suite 做 golden 回放 + 交叉判别，返回报告 dict（同时写 artifacts JSON）。"""
    report_path = OUT / f"{suite_id}.json"
    report: dict = {
        "suite": suite_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "checkpoints": [],
        "cross_discrimination": [],
        "errors": [],
        "overall": "ERROR",
    }
    try:
        cs = _load_change_spec()
        suite_path = BENCHMARKS / suite_id / "suite.json"
        if not suite_path.exists():
            raise GoldenReplayError(f"suite.json 不存在: {suite_path}")
        try:
            suite_raw = suite_path.read_text()
            entry = json.loads(suite_raw)["prompts"][0]
        except (json.JSONDecodeError, KeyError, IndexError) as e:
            raise GoldenReplayError(f"suite.json 格式错误: {type(e).__name__}: {e}")
        # 报告头写 suite 哈希 + 生成时刻，并在开跑前删掉旧报告：中途被杀时
        # 陈旧 PASS 不会原样残留误导（target_range_3d 出题时实踩）。
        import hashlib
        report["suite_sha1"] = hashlib.sha1(suite_raw.encode()).hexdigest()[:12]
        if report_path.exists():
            report_path.unlink()
        if not cs.is_change_suite(entry):
            raise GoldenReplayError(f"{suite_id} 不是 change suite（prompt entry 无 changes 字段）")
        try:
            changes = cs.load_changes(entry)
        except Exception as e:
            raise GoldenReplayError(f"change_spec 校验失败: {type(e).__name__}: {e}")

        n = len(changes)
        golden_dir = BENCHMARKS / suite_id / "golden"
        missing = [f"cp{K}_index.html" for K in range(1, n + 1)
                   if not (golden_dir / f"cp{K}_index.html").exists()]
        if missing:
            raise GoldenReplayError(f"golden 缺失（R11）: {', '.join(missing)}")

        # 每个 checkpoint（K=1..n，对应 0-based k=K-1）的确定性断言集只算一次，复用于交叉判别
        det_sets = {K: _det_assertions(cs, entry, K - 1) for K in range(1, n + 1)}

        # /assets/ 挂到 benchmarks/（同 games/serve.py），golden 页面引 vendored 资源时不 404
        server, port = det_runner.serve_dir(golden_dir, mounts={"/assets/": BENCHMARKS})
        try:
            for K in range(1, n + 1):
                items, n_agent_skip = det_sets[K]
                url = f"http://127.0.0.1:{port}/cp{K}_index.html"
                rows = await _run_set(url, items)
                errors = [{"assertion_id": r["assertion_id"], "criterion_id": r["criterion_id"],
                           "verdict": r["verdict"], "reason": r.get("reason")}
                          for r in rows if r["verdict"] in ("FAIL", "UNVERIFIED")]
                report["checkpoints"].append({
                    "checkpoint": K, "golden": f"cp{K}_index.html",
                    "status": "ERROR" if errors else "PASS",
                    "det_assertion_count": len(rows),
                    "agent_absence_skipped": n_agent_skip,
                    "errors": errors, "assertions": rows,
                })

            # 交叉判别：cp{K-1} 的 golden 在 cp{K} 生效集下必须至少挂一条
            for K in range(2, n + 1):
                items, _ = det_sets[K]
                url = f"http://127.0.0.1:{port}/cp{K - 1}_index.html"
                rows = await _run_set(url, items)
                # 判别力 = 旧 golden 在新规则下拿不了满分的判据数。两种都算：
                #   FAIL —— 行为与新规冲突（modify/remove 轮的典型签名）
                #   UNVERIFIED/probe_missing —— 字段根本不存在。golden 是诚实实现，缺字段即
                #   缺功能（add 轮的典型签名）；生产判分里 LLM 也只会判 FAIL。其余 UNVERIFIED
                #   理由（software_renderer 等）不算判别力，单列统计。
                fails = [r for r in rows if r["verdict"] == "FAIL"]
                missing = [r for r in rows if r["verdict"] == "UNVERIFIED"
                           and str(r.get("reason") or "").startswith("probe_missing")]
                n_unv = sum(1 for r in rows if r["verdict"] == "UNVERIFIED") - len(missing)
                discriminating = fails + missing
                message = None
                if not discriminating:
                    message = (f"cp{K} 变更轮无判别力：cp{K-1} golden 在 cp{K} 生效集下 "
                               f"0 FAIL/probe_missing（PASS={len(rows) - len(fails) - len(missing) - n_unv} "
                               f"UNVERIFIED={n_unv}）")
                report["cross_discrimination"].append({
                    "pair": f"cp{K - 1}->cp{K}",
                    "golden": f"cp{K - 1}_index.html", "criteria_checkpoint": K,
                    "fail_count": len(fails),
                    "probe_missing_count": len(missing),
                    "pass_count": len(rows) - len(fails) - len(missing) - n_unv,
                    "unverified_count": n_unv,
                    "failed_assertions": [{"assertion_id": r["assertion_id"],
                                           "criterion_id": r["criterion_id"],
                                           "reason": r.get("reason")} for r in discriminating],
                    "status": "PASS" if discriminating else "ERROR",
                    "message": message,
                })
        finally:
            det_runner.stop(server)
    except GoldenReplayError as e:
        report["errors"].append(str(e))

    if (not report["errors"]
            and all(c["status"] == "PASS" for c in report["checkpoints"])
            and all(x["status"] == "PASS" for x in report["cross_discrimination"])):
        report["overall"] = "PASS"

    OUT.mkdir(parents=True, exist_ok=True)
    try:
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    except TypeError:
        # _Missing 哨兵漏过 _scrub 的罕见路径（高负载下页面瞬态）会让 20 分钟的回放在
        # 最后一行 json.dumps 整体白跑（2026-08-02 museum cp1-cp9 实踩）。哨兵语义等同
        # _scrub 的 None——落盘降级 + 打印泄漏路径供根因排查，产物不丢。
        leaks: list[str] = []

        def _walk(o, path=""):
            if type(o).__name__ == "_Missing":
                leaks.append(path)
            elif isinstance(o, dict):
                for k, v in o.items():
                    _walk(v, f"{path}.{k}")
            elif isinstance(o, (list, tuple)):
                for i, v in enumerate(o):
                    _walk(v, f"{path}[{i}]")

        _walk(report)
        print(f"WARN: 报告含 {len(leaks)} 处 _Missing 哨兵，已按 None 落盘（请排查 _scrub 漏径）:")
        for p in leaks[:20]:
            print(f"  {p}")
        report_path.write_text(json.dumps(
            report, ensure_ascii=False, indent=2,
            default=lambda o: None if type(o).__name__ == "_Missing" else str(o)))
    return report


def _print_summary(report: dict) -> None:
    """stdout 摘要：每 checkpoint 一行 + 交叉判别一行 + 总体结论。"""
    print(f"golden_replay: {report['suite']}")
    for e in report["errors"]:
        print(f"  ERROR: {e}")
    for c in report["checkpoints"]:
        line = f"  cp{c['checkpoint']}: {c['status']} ({c['det_assertion_count']} det assertions)"
        if c["agent_absence_skipped"]:
            line += f" [跳过 agent 缺席断言 {c['agent_absence_skipped']} 条]"
        print(line)
        for err in c["errors"]:
            print(f"    {err['assertion_id']} ({err['criterion_id']}): "
                  f"{err['verdict']} — {err['reason']}")
    for x in report["cross_discrimination"]:
        line = f"  交叉判别 {x['pair']}: {x['status']} (FAIL={x['fail_count']})"
        print(line)
        if x["message"]:
            print(f"    {x['message']}")
    print(f"总体: {report['overall']}  (报告: {OUT / (report['suite'] + '.json')})")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", required=True)
    ap.add_argument("--flake", type=int, default=None, metavar="N",
                    help="回放后追加 N 轮 det 抖动检测（flake_check），报告嵌入 golden replay 的 flake 段")
    a = ap.parse_args()
    report = asyncio.run(replay(a.suite))
    if a.flake is not None:
        # 延迟导入：不带 --flake 时连 import 都不发生，保证默认行为逐字节不变
        from probe_longhorizon import flake_check
        flake_report = asyncio.run(flake_check.check(a.suite, rounds=a.flake))
        report["flake"] = flake_report
        (OUT / f"{a.suite}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
        flake_check.print_summary(flake_report)
    _print_summary(report)
    sys.exit(0 if report["overall"] == "PASS" else 1)


if __name__ == "__main__":
    main()
