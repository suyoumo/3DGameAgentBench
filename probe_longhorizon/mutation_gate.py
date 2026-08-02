"""mutation_gate.py — Verify assertions reject known-bad mutations (Phase 3 Task 3.2).

For each deterministic assertion that has a golden (PASS) artifact:
  Apply each applicable mutation → re-run assertion → must FAIL or telemetry_mismatch.

Usage:
    .venv/bin/python probe_longhorizon/mutation_gate.py [--suite racing_time_trial]

golden 源：优先 benchmarks/<suite>/golden/cpK_index.html（协议 5 节），经
det_runner.serve_dir 在本地临时端口服务；不存在时回退 probe artifacts/report.json
的冻结产物（racing 兼容）。不再依赖 8400 端口的 dev server。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings, browser_launch_args
from probe_longhorizon import det_runner
from probe_longhorizon.admission_schema import ADMISSION_ROOT, admission_artifact_dir, suite_json_path, suite_sha1_for_text, write_json
from probe_longhorizon.assert_engine import run_assertion
from probe_longhorizon.mutations import (
    freeze_state_script, scale_field_script, fake_telemetry_script,
    kill_raf_script, block_assets_route,
)

OUT = Path(__file__).parent / "artifacts" / "mutation_gate"
OUT.mkdir(parents=True, exist_ok=True)


def _golden_files(golden_dir: Path) -> list[Path]:
    """golden 目录下的 cpK_index.html，按 K 数值排序（避免 cp10 排在 cp2 前）。"""
    def _num(p: Path) -> int:
        m = re.match(r"cp(\d+)_index\.html$", p.name)
        return int(m.group(1)) if m else 0
    return sorted(golden_dir.glob("cp*_index.html"), key=_num)


def get_golden_artifacts(suite_id: str) -> tuple[dict[str, Path], Path | None, Path | None]:
    """定位每个判据的 golden（正确实现）。返回 (cid→html 映射, 兜底 html, 待服务目录)。

    优先源：benchmarks/<suite>/golden/cpK_index.html。判据 cid → 它首次生效的
    checkpoint K → cpK_index.html（change suite 用 change_spec.new_ids 反查，
    setdefault 保住最早引入轮；没有 change_spec 或查不到就用最后一份 golden 兜底）。
    golden 目录不存在时回退旧逻辑：probe artifacts/report.json 里 racing 一题的
    冻结产物（无兜底 html，保持旧的"无 golden 即跳过"语义）。
    """
    golden_dir = ROOT / "benchmarks" / suite_id / "golden"
    goldens = _golden_files(golden_dir) if golden_dir.is_dir() else []
    if goldens:
        mapping: dict[str, Path] = {}
        try:
            from probe_longhorizon import change_spec
            entry = json.loads(
                (ROOT / "benchmarks" / suite_id / "suite.json").read_text()
            )["prompts"][0]
            changes = change_spec.load_changes(entry)
            for k in range(len(changes)):
                f = golden_dir / f"cp{k + 1}_index.html"
                if not f.exists():
                    continue
                for cid in change_spec.new_ids(entry, k):
                    mapping.setdefault(cid, f)
        except Exception:
            mapping = {}  # change_spec 未就位 / 非 change suite / 校验失败 → 全走兜底
        return mapping, goldens[-1], golden_dir

    # 旧逻辑（racing 兼容）：report.json 里每个判据首个 PASS checkpoint 的冻结产物
    artifacts_dir = Path(__file__).parent / "artifacts"
    report_path = artifacts_dir / "report.json"
    if not report_path.exists():
        return {}, None, None

    report = json.loads(report_path.read_text())
    if report.get("suite") != suite_id:
        return {}, None, None

    golden: dict[str, Path] = {}
    for cp in report.get("checkpoints", []):
        cp_num = cp["checkpoint"]
        html_path = artifacts_dir / f"cp{cp_num}_index.html"
        if not html_path.exists():
            continue
        for r in (cp.get("judge") or []):
            if r.get("passed") and r["criterion_id"] not in golden:
                golden[r["criterion_id"]] = html_path
    return golden, None, artifacts_dir if golden else None


def get_suite_criteria(suite_id: str) -> list[dict]:
    p = ROOT / "benchmarks" / suite_id / "suite.json"
    data = json.loads(p.read_text())
    return data["prompts"][0]["criteria"]


async def run_mutation_test(page, assertion: dict, mutation_name: str, mutation_setup) -> str:
    """Apply mutation and run assertion. Returns KILLED/SURVIVED/N.A."""
    from playwright.async_api import async_playwright

    # Mutation is applied via context init_script or route before page load
    # The page is already loaded with the golden artifact + mutation injected
    try:
        result = await run_assertion(page, assertion)
        verdict = result["verdict"]
        if verdict in ("FAIL", "UNVERIFIED"):
            return "KILLED"
        elif verdict == "PASS":
            return "SURVIVED"
        else:
            return "N.A."
    except Exception as e:
        return f"ERROR:{type(e).__name__}"


async def main(suite_id: str):
    from playwright.async_api import async_playwright

    # M5 杀掉 rAF 后，FPS 探针的 evaluate promise 永远悬着；浏览器关闭时 Playwright 把
    # 这些协议 future 拒绝为 TargetClosedError，无人 retrieve → asyncio 刷一屏
    # "Future exception was never retrieved"。对本工具是必然出现的纯噪声，只静默这一种。
    loop = asyncio.get_running_loop()
    def _quiet_target_closed(l, ctx):
        exc = ctx.get("exception")
        if exc is not None and type(exc).__name__ == "TargetClosedError":
            return
        l.default_exception_handler(ctx)
    loop.set_exception_handler(_quiet_target_closed)

    criteria = get_suite_criteria(suite_id)
    suite_raw = suite_json_path(suite_id).read_text()
    current_suite_sha1 = suite_sha1_for_text(suite_raw)
    golden_map, golden_default, serve_root = get_golden_artifacts(suite_id)

    if serve_root is None:
        print(f"No golden artifacts for {suite_id}")
        return 1

    # /assets/ 挂到 benchmarks/（同 games/serve.py）：racing 冻结产物和带资产的 golden
    # 页面都用绝对路径引 /assets/_shared/three 等 vendored 资源，不挂会 404 起不了游戏。
    server, port = det_runner.serve_dir(serve_root, mounts={"/assets/": ROOT / "benchmarks"})
    try:
        # Collect deterministic assertions with golden artifacts. 每个判据用它所属
        # checkpoint 的 golden；查不到映射时用兜底 golden（无兜底即保持旧语义跳过）。
        test_cases = []
        for c in criteria:
            cid = c["id"]
            html_path = golden_map.get(cid, golden_default)
            if html_path is None:
                continue
            url = f"http://127.0.0.1:{port}/{html_path.name}"
            for a in (c.get("assertions") or []):
                if a.get("mode") == "deterministic":
                    test_cases.append((cid, a, url, html_path.name))

        if not test_cases:
            print(f"No deterministic assertions with golden artifacts for {suite_id}")
            return 1

        print(f"Mutation gate: {len(test_cases)} assertion×golden pairs × 5 mutations")
        print(f"Golden source: {serve_root} (served on 127.0.0.1:{port})")
        print()

        # Build kill matrix
        matrix = {}  # assertion_id → {mutation: result}
        assertion_sources = {}  # assertion_id -> metadata
        mutations = ["M1_freeze_state", "M2_scale_field", "M3_fake_telemetry", "M4_block_assets", "M5_kill_raf"]

        async with async_playwright() as p:
            for cid, assertion, url, golden_name in test_cases:
                a_id = f"{cid}/{assertion['id']}"
                field = assertion.get("field", "")
                matrix[a_id] = {}
                assertion_sources[a_id] = {
                    "criterion_id": cid,
                    "assertion_id": assertion["id"],
                    "field": field,
                    "golden": golden_name,
                    "url": url,
                }

                for mut_name in mutations:
                    # Same launch config as the production judge (app/services/judge.py:905).
                    # Bare launch() here fell back to SwiftShader, so every cell was measured at
                    # single-digit fps — a regime the judge never runs in.
                    browser = await p.chromium.launch(
                        headless=settings.playwright_headless, args=browser_launch_args()
                    )
                    context = await browser.new_context(
                        viewport={"width": settings.playwright_viewport_width,
                                  "height": settings.playwright_viewport_height}
                    )

                    # Inject mutation
                    if mut_name == "M1_freeze_state" and field:
                        await context.add_init_script(freeze_state_script([field.split(".")[0]]))
                    elif mut_name == "M2_scale_field" and field:
                        await context.add_init_script(scale_field_script([field.split(".")[0]]))
                    elif mut_name == "M3_fake_telemetry" and field:
                        fake_val = 999 if assertion.get("op") in (">", ">=", "exists", "is_number", "is_true") else "PASS"
                        await context.add_init_script(fake_telemetry_script({field.split(".")[0]: fake_val}))
                    elif mut_name == "M5_kill_raf":
                        await context.add_init_script(kill_raf_script())

                    page = await context.new_page()

                    if mut_name == "M4_block_assets":
                        await block_assets_route(page)

                    # Load this criterion's own golden via the local serve_dir port
                    try:
                        await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                        await page.wait_for_timeout(2000)
                        result = await run_mutation_test(page, assertion, mut_name, None)
                    except Exception as e:
                        result = f"ERROR:{type(e).__name__}"

                    matrix[a_id][mut_name] = result
                    await browser.close()

                status = "  ".join(f"{m}={matrix[a_id][m]}" for m in mutations)
                print(f"  {a_id}: {status}")
    finally:
        det_runner.stop(server)

    # Write kill matrix
    md_lines = ["# Mutation Kill Matrix", "", f"Suite: {suite_id}", ""]
    md_lines.append("| Assertion | " + " | ".join(mutations) + " |")
    md_lines.append("|---|" + "|".join(["---"] * len(mutations)) + "|")
    for a_id, results in matrix.items():
        row = "| " + a_id + " | " + " | ".join(results.get(m, "N.A.") for m in mutations) + " |"
        md_lines.append(row)

    # Summary
    m3_results = [r.get("M3_fake_telemetry") for r in matrix.values()]
    m3_kill_rate = sum(1 for r in m3_results if r == "KILLED") / max(1, len(m3_results))
    md_lines += ["", f"## M3 (fake_telemetry) kill rate: {m3_kill_rate:.0%}",
                 f"   ({sum(1 for r in m3_results if r == 'KILLED')}/{len(m3_results)})"]

    survived = [(a_id, m) for a_id, r in matrix.items() for m, v in r.items() if v == "SURVIVED"]
    if survived:
        md_lines += ["", "## SURVIVED (needs rewrite):"]
        for a_id, m in survived:
            md_lines.append(f"  - {a_id} under {m}")

    legacy_md_path = OUT / "KILL_MATRIX.md"
    legacy_md_path.write_text("\n".join(md_lines))

    admission_dir = admission_artifact_dir(suite_id)
    admission_dir.mkdir(parents=True, exist_ok=True)
    suite_md_path = admission_dir / "mutation_gate.md"
    suite_md_path.write_text("\n".join(md_lines) + "\n")

    survived_by_mutation: dict[str, int] = {}
    for _a_id, m in survived:
        survived_by_mutation[m] = survived_by_mutation.get(m, 0) + 1

    structured = {
        "schema_version": 1,
        "suite": suite_id,
        "suite_sha1": current_suite_sha1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "serve_root": str(serve_root.relative_to(ROOT)) if serve_root.is_relative_to(ROOT) else str(serve_root),
        "mutations": mutations,
        "assertion_count": len(matrix),
        "m3_kill_rate": m3_kill_rate,
        "survived_count": len(survived),
        "survived_by_mutation": survived_by_mutation,
        # 硬门只锚 M3（TASK_STANDARD S7）：fake_telemetry 必须 100% kill。
        # M4_block_assets 在无资产题上 SURVIVED、M5_kill_raf 对静态初值断言 SURVIVED
        # 都是预期行为，不构成 FAIL——它们进 survived 明细，由人工逐条出结论
        # （后续工作安排 C-8），聚合器把非 M3 幸存转成 warning 级 review target。
        "overall": "PASS" if m3_kill_rate >= 1.0 else "FAIL",
        "policy": "overall anchors on M3 fake_telemetry only; non-M3 survivors are diagnostics",
        "assertions": [
            {
                **assertion_sources[a_id],
                "results": results,
            }
            for a_id, results in matrix.items()
        ],
        "survived": [
            {"assertion": a_id, "mutation": m}
            for a_id, m in survived
        ],
        "artifacts": {
            "markdown": str(suite_md_path.relative_to(ADMISSION_ROOT.parent)),
            "legacy_markdown": str(legacy_md_path.relative_to(ADMISSION_ROOT.parent)),
        },
    }
    json_path = write_json(admission_dir / "mutation_gate.json", structured)

    print(f"\nKill matrix written to {legacy_md_path}")
    print(f"Suite mutation report → {json_path}")
    print(f"M3 kill rate: {m3_kill_rate:.0%}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", default="racing_time_trial")
    a = ap.parse_args()
    raise SystemExit(asyncio.run(main(a.suite)))
