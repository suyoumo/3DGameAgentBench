"""GameLogicBench-inspired Mutant / negative-control calibration for evaluator FAIL Recall.

Why this exists
---------------
High PASS agreement alone can hide false PASSes (WebGameBench / GameGen-Verifier both showed
that a lenient judge can look 100% consistent while passing ~30-45% broken builds).
GameLogicBench calibrates judges against `naive`/broken variants: a valid evaluator must catch
deliberately broken game builds instead of rubber-stamping PASS.

This script takes completed shards with known PASS atoms, creates disposable mutated copies of
each game build (e.g. blanking the canvas/WebGL render, disabling keyboard input handlers, or
freezing state updates), and checks how the evaluator's channels behave on those broken builds:
  * **False PASS**: mutant still scored PASS -> red flag (lenient judge / vacuous predicate).
  * **Caught (FAIL)**: mutant flipped PASS -> FAIL -> true positive defect detection.
  * **UNKNOWN**: mutant could not be decided -> safe abstention (does not inflate false PASS).

Usage:
    # 1) Offline dry-run: discover PASS candidates and inspect generated mutants
    python scripts/calibrate_mutant_recall.py /path/to/specs --limit 20 --dry-run

    # 2) Live visual dual-judge mutant calibration (e.g. with cheap MiniMax-M3.1-Flash)
    JUDGE_BASE_URL=https://api.minimax.cn/anthropic JUDGE_API_KEY=... JUDGE_API_PROTOCOL=anthropic \\
      python scripts/calibrate_mutant_recall.py /path/to/specs --limit 10 \\
        --harness deepseek-api+MiniMax-M3.1-Flash --output /tmp/mutant_calibration.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))


MUTATION_KINDS = ("blank_canvas", "disable_input", "freeze_raf")


def mutate_html(html: str, kind: str) -> str:
    """Apply a deterministic, reversible-free mutation to a disposable HTML game copy.

    Every mutation preserves valid HTML so the page still loads (testing behavioral/visual
    detection rather than syntax crashes):
      * ``blank_canvas``  -- hides all `<canvas>` and HUD overlays via CSS so nothing renders.
      * ``disable_input`` -- swallows keydown/keyup/pointerdown/mousedown events in capture phase.
      * ``freeze_raf``    -- turns `requestAnimationFrame` into a no-op so simulation never ticks.
    """
    if kind == "blank_canvas":
        patch = (
            "<style id='__mutant_blank'>"
            "canvas, #hud, .hud, #ui, .ui, #overlay, .overlay { display: none !important; opacity: 0 !important; }"
            "body { background: #000 !important; color: #000 !important; }"
            "</style>"
        )
    elif kind == "disable_input":
        patch = (
            "<script id='__mutant_no_input'>(function(){"
            "for (const ev of ['keydown','keyup','keypress','mousedown','mouseup','pointerdown','click']) {"
            "  window.addEventListener(ev, function(e){ e.stopImmediatePropagation(); e.preventDefault(); }, true);"
            "}"
            "})();</script>"
        )
    elif kind == "freeze_raf":
        patch = (
            "<script id='__mutant_freeze_raf'>(function(){"
            "window.requestAnimationFrame = function(){ return 0; };"
            "})();</script>"
        )
    else:
        raise ValueError(f"Unknown mutation kind: {kind!r}; expected one of {MUTATION_KINDS}")

    head_match = re.search(r"<head[^>]*>", html, flags=re.IGNORECASE)
    if head_match:
        idx = head_match.end()
        return html[:idx] + "\n" + patch + "\n" + html[idx:]
    return patch + "\n" + html


def materialize_mutant(source_dir: Path, entry: str, kind: str, dest_dir: Path) -> Path:
    """Copy ``source_dir`` to ``dest_dir`` and apply ``kind`` mutation to ``entry``."""
    shutil.copytree(source_dir, dest_dir)
    target = dest_dir / entry
    if not target.is_file():
        raise FileNotFoundError(f"Missing entry in copied game: {target}")
    raw = target.read_text(encoding="utf-8", errors="replace")
    target.write_text(mutate_html(raw, kind), encoding="utf-8")
    return target


def discover_pass_samples(spec_root: Path, *, limit: int = 20, route_filter: str = "all") -> list[dict[str, Any]]:
    """Collect distinct PASS atoms from completed shard reports whose game directory exists.

    When ``route_filter`` is not ``"all"`` (e.g. ``"pure_visual"``), filter by
    ``presplit.classify_atom_route`` against the diagnostic's frozen contract so visual
    mutations calibrate genuine visual atoms rather than dynamic state/trajectory checks.
    """
    from app.services.lean_assertion.presplit import classify_atom_route

    samples: list[dict[str, Any]] = []
    seen_atoms: set[tuple[str, str, str]] = set()
    for report in sorted(spec_root.glob("*/*/parent_shards/*/report_*/*.json")):
        if ".specifications" in report.as_posix():
            continue
        try:
            doc = json.loads(report.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rounds = doc.get("rounds") or []
        if not rounds or rounds[-1].get("task_status") != "completed":
            continue
        root = doc.get("root") or ""
        entry = rounds[-1].get("entry") or "index.html"
        if not root or not (Path(root) / entry).is_file():
            continue
        task_id = report.parents[4].name
        model = report.parents[3].name
        shard = report.parents[1].name
        run = rounds[-1].get("run") or {}
        for jr in run.get("judge_results") or []:
            fusion = jr.get("fusion") or {}
            for diag in fusion.get("diagnostics") or []:
                if diag.get("status") != "PASS":
                    continue
                route = classify_atom_route({"contract": diag.get("contract") or {}})
                if route_filter != "all" and route != route_filter:
                    continue
                atom_id = str(diag.get("atom_id") or "")
                key = (task_id, model, atom_id)
                if not atom_id or key in seen_atoms:
                    continue
                seen_atoms.add(key)
                samples.append({
                    "task": task_id,
                    "model": model,
                    "shard": shard,
                    "atom_id": atom_id,
                    "route": route,
                    "criterion_id": jr.get("criterion_id"),
                    "case_text": diag.get("case_text") or jr.get("criterion_description") or "",
                    "root": root,
                    "entry": entry,
                    "report": str(report),
                })
                if len(samples) >= limit:
                    return samples
    return samples


def summarize_calibration(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute FAIL Recall, False-PASS rate, and abstention (UNKNOWN) rate."""
    total = len(records)
    caught = sum(1 for r in records if r.get("mutant_status") == "FAIL")
    false_pass = sum(1 for r in records if r.get("mutant_status") == "PASS")
    unknown = sum(1 for r in records if r.get("mutant_status") == "UNKNOWN")
    errors = sum(1 for r in records if r.get("mutant_status") not in {"PASS", "FAIL", "UNKNOWN"})
    decided = caught + false_pass
    return {
        "total_mutants": total,
        "caught_fail": caught,
        "false_pass": false_pass,
        "abstained_unknown": unknown,
        "errors": errors,
        "fail_recall_overall": round(caught / total, 4) if total else None,
        "fail_recall_among_decided": round(caught / decided, 4) if decided else None,
        "false_pass_rate": round(false_pass / total, 4) if total else None,
    }


async def _capture_screenshot(entry: Path, out_png: Path) -> None:
    from playwright.async_api import async_playwright
    from app.config import browser_launch_args
    from app.services.lean_assertion.state_pass import _serve

    server, url = _serve(entry.resolve())
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=browser_launch_args())
            context = await browser.new_context(viewport={"width": 1280, "height": 720})
            page = await context.new_page()
            await page.goto(url, wait_until="load", timeout=30000)
            await page.wait_for_timeout(800)
            await page.screenshot(path=str(out_png))
            await browser.close()
    finally:
        server.shutdown()
        server.server_close()


async def run_visual_mutant_calibration(
    samples: list[dict[str, Any]],
    *,
    harness: str,
    mutation: str = "blank_canvas",
    repeats: int = 2,
    timeout: int = 180,
) -> dict[str, Any]:
    """Capture screenshots of mutated games and run `dual_judge_visual` on each."""
    from app.services.deepseek_judge import invoke_deepseek_json, run_judge_api
    from app.services.lean_assertion.visual import dual_judge_visual

    model = harness.split("+", 1)[1] if "+" in harness else harness
    records: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="arena-mutant-cal-") as tmp:
        tmp_root = Path(tmp)
        for idx, sample in enumerate(samples, 1):
            work = tmp_root / f"case_{idx:03d}"
            work.mkdir(parents=True)
            game_copy = work / "game"
            shot = work / "mutant.png"
            try:
                mutated_entry = materialize_mutant(Path(sample["root"]), sample["entry"], mutation, game_copy)
                await _capture_screenshot(mutated_entry, shot)
            except Exception as exc:  # noqa: BLE001
                records.append({**sample, "mutation": mutation, "mutant_status": "ERROR",
                                "error": f"{type(exc).__name__}: {exc}"[:300]})
                continue

            call_idx = {"n": 0}

            async def _model_call(messages, _harness_id, _timeout, images=None):
                call_idx["n"] += 1
                prompt = "\n\n".join(m.get("content") or "" for m in messages["messages"])
                img_paths = [Path(p) for p in (images or [])]
                return await run_judge_api(
                    invoke_deepseek_json,
                    work,
                    prompt,
                    f"mutant_judge_{call_idx['n']}",
                    model,
                    _timeout,
                    img_paths,
                )

            verdict = await dual_judge_visual(
                model_call=_model_call,
                harness_id=harness,
                timeout=timeout,
                images=[str(shot)],
                check=sample["case_text"] or sample["atom_id"],
                repeats=repeats,
            )
            records.append({
                "task": sample["task"],
                "model": sample["model"],
                "atom_id": sample["atom_id"],
                "mutation": mutation,
                "original_status": "PASS",
                "mutant_status": verdict["status"],
                "unknown_reason": verdict.get("unknown_reason"),
                "agreed": verdict.get("agreed"),
                "reasoning": verdict.get("reasoning", "")[:300],
            })
    return {"harness": harness, "mutation": mutation, "summary": summarize_calibration(records), "records": records}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spec_root", type=Path)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--route", choices=("all", "pure_visual", "source_only", "geometry", "general_scene"),
                        default="all", help="Filter PASS samples by presplit route bucket")
    parser.add_argument("--mutation", choices=MUTATION_KINDS, default="blank_canvas")
    parser.add_argument("--harness", default="deepseek-api+MiniMax-M3.1-Flash")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path.home() / "Desktop" / "3DGameAgentBench_Results" / "mutant_calibration.json",
        help="Output JSON path (default: ~/Desktop/3DGameAgentBench_Results/mutant_calibration.json)",
    )
    args = parser.parse_args(argv)

    samples = discover_pass_samples(args.spec_root.resolve(), limit=args.limit, route_filter=args.route)
    if args.dry_run:
        out = {"dry_run": True, "discovered_pass_samples": len(samples), "samples": samples}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if not os.environ.get("JUDGE_BASE_URL") or not (os.environ.get("JUDGE_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")):
        raise SystemExit("Set JUDGE_BASE_URL and JUDGE_API_KEY before running live mutant calibration.")

    report = asyncio.run(run_visual_mutant_calibration(
        samples, harness=args.harness, mutation=args.mutation, repeats=args.repeats))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
