"""mutation_gate.py — Verify assertions reject known-bad mutations (Phase 3 Task 3.2).

For each deterministic assertion that has a golden (PASS) artifact:
  Apply each applicable mutation → re-run assertion → must FAIL or telemetry_mismatch.

Usage:
    .venv/bin/python probe_longhorizon/mutation_gate.py [--suite racing_time_trial]

Requires dev server running on port 8400.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings
from probe_longhorizon.assert_engine import run_assertion
from probe_longhorizon.mutations import (
    freeze_state_script, scale_field_script, fake_telemetry_script,
    kill_raf_script, block_assets_route,
)

OUT = Path(__file__).parent / "artifacts" / "mutation_gate"
OUT.mkdir(parents=True, exist_ok=True)


def get_golden_artifacts(suite_id: str) -> dict[str, Path]:
    """Find the best (PASS) artifact per criterion from probe artifacts."""
    # Use run4 artifacts as golden source
    artifacts_dir = Path(__file__).parent / "artifacts"
    report_path = artifacts_dir / "report.json"
    if not report_path.exists():
        return {}

    report = json.loads(report_path.read_text())
    if report.get("suite") != suite_id:
        return {}

    # For each criterion, find the checkpoint where it PASSED
    golden: dict[str, Path] = {}
    for cp in report.get("checkpoints", []):
        cp_num = cp["checkpoint"]
        html_path = artifacts_dir / f"cp{cp_num}_index.html"
        if not html_path.exists():
            continue
        for r in (cp.get("judge") or []):
            if r.get("passed") and r["criterion_id"] not in golden:
                golden[r["criterion_id"]] = html_path
    return golden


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

    criteria = get_suite_criteria(suite_id)
    golden = get_golden_artifacts(suite_id)

    # Collect deterministic assertions with golden artifacts
    test_cases = []
    for c in criteria:
        cid = c["id"]
        if cid not in golden:
            continue
        for a in (c.get("assertions") or []):
            if a.get("mode") == "deterministic":
                test_cases.append((cid, a, golden[cid]))

    if not test_cases:
        print(f"No deterministic assertions with golden artifacts for {suite_id}")
        return

    print(f"Mutation gate: {len(test_cases)} assertion×golden pairs × 5 mutations")
    print()

    # Build kill matrix
    matrix = {}  # assertion_id → {mutation: result}
    mutations = ["M1_freeze_state", "M2_scale_field", "M3_fake_telemetry", "M4_block_assets", "M5_kill_raf"]

    async with async_playwright() as p:
        for cid, assertion, html_path in test_cases:
            a_id = f"{cid}/{assertion['id']}"
            field = assertion.get("field", "")
            matrix[a_id] = {}

            for mut_name in mutations:
                browser = await p.chromium.launch(headless=True)
                context = await browser.new_context()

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

                # Load the golden artifact
                url = f"http://127.0.0.1:{settings.server_port}/sandbox/lh_probe_racing/judge_cp1/index.html"
                # Use the actual golden path via file serving
                # For now, use the frozen judge artifacts that are already served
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

    (OUT / "KILL_MATRIX.md").write_text("\n".join(md_lines))
    print(f"\nKill matrix written to {OUT / 'KILL_MATRIX.md'}")
    print(f"M3 kill rate: {m3_kill_rate:.0%}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", default="racing_time_trial")
    a = ap.parse_args()
    asyncio.run(main(a.suite))
