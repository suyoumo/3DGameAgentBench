#!/usr/bin/env python3
"""CLI runner for Task-Level Full-Source Cartographer + Real-Input Playwright Evaluator (Route A).

Secrets are read strictly from environment variables (`JUDGE_BASE_URL`, `JUDGE_API_KEY`, `JUDGE_MODEL`).
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "runtime_module"))
sys.path.insert(0, str(ROOT / "authoring_module"))

from app.services.lean_assertion.cartographer import (
    _safe,
    judge_scenario_atoms,
    make_openai_llm_caller,
    merge_scenario_verdicts,
    run_task_cartographer,
)


def load_legacy_pass_ids(eval_dir: Path, model_name: str, tid: str) -> set[str]:
    """Return atom_ids already decisively PASS in prior result buckets (including flat state_pass JSONs)."""
    passed: set[str] = set()
    # Flat state_pass/<model>/<tid>.json (diagnostics[] format)
    sp_file = eval_dir / "state_pass" / model_name / f"{tid}.json"
    if sp_file.is_file():
        try:
            doc = json.loads(sp_file.read_text(encoding="utf-8"))
            for row in doc.get("diagnostics") or []:
                if isinstance(row, dict) and row.get("status") == "PASS":
                    aid = row.get("atom_id") or row.get("id")
                    if aid:
                        passed.add(str(aid))
        except Exception:
            pass
    # Per-atom result.json directories
    for bucket_dir in ("state_pass", "pure_visual", "visual_hybrid", "state_geom_v2"):
        d = eval_dir / bucket_dir / model_name / tid
        if not d.is_dir():
            continue
        for rf in d.rglob("result.json"):
            try:
                obj = json.loads(rf.read_text(encoding="utf-8"))
                if obj.get("status") == "PASS" and obj.get("atom_id"):
                    passed.add(str(obj["atom_id"]))
            except Exception:
                continue
    return passed


async def rejudge_existing_task(
    model_name: str,
    tid: str,
    atoms: list[dict],
    src_root: Path,
    out_root: Path,
    call_llm,
    *,
    judge_effort: str = "high",
    force: bool = False,
) -> dict | None:
    """Zero-browser re-judge of already-captured `evidence_pack.json` files from `src_root` into `out_root`."""
    t0 = time.monotonic()
    src_sc_dir = src_root / model_name / tid / "scenarios"
    if not src_sc_dir.is_dir():
        return None
    task_dir = out_root / model_name / tid
    task_dir.mkdir(parents=True, exist_ok=True)
    summary_file = task_dir / "summary.json"
    if summary_file.is_file() and not force:
        existing = json.loads(summary_file.read_text(encoding="utf-8"))
        print(f"[SKIP-REJUDGE {model_name} {tid}] Already completed: {existing.get('status_counts')}", flush=True)
        return existing

    packs = []
    for p in sorted(src_sc_dir.glob("*/evidence_pack.json")):
        try:
            packs.append(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            continue
    if not packs:
        return None

    atoms_map = {it["atom_id"]: it for it in atoms}
    per_sc_verdicts = list(
        await asyncio.gather(*(judge_scenario_atoms(pk, atoms_map, call_llm, judge_effort=judge_effort) for pk in packs))
    )
    merged = merge_scenario_verdicts(per_sc_verdicts)

    final_cnt: Counter[str] = Counter()
    for it in atoms:
        aid = it["atom_id"]
        v = merged.get(aid) or {
            "status": "UNKNOWN",
            "reason": "not_covered_by_scenario",
            "reasoning": "no scenario covered this atom",
            "slots": [],
            "agreed": False,
        }
        final_cnt[v["status"]] += 1
        rf = task_dir / "atoms" / _safe(aid) / "result.json"
        rf.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "task_id": tid,
            "model": model_name,
            "atom_id": aid,
            "parent_id": it["parent_id"],
            "bucket": it["bucket"],
            "check": (it["atom"].get("check") or it["atom"].get("text") or "").strip(),
            "route_a_v1": True,
            "route_a_version": "v4_rejudge",
            **v,
        }
        rf.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

    wall = round(time.monotonic() - t0, 1)
    dec = final_cnt["PASS"] + final_cnt["FAIL"]
    summary = {
        "task_id": tid,
        "model": model_name,
        "route_a_version": "v4_rejudge",
        "total_atoms": len(atoms),
        "scenarios": len(packs),
        "wall_seconds": wall,
        "status_counts": dict(final_cnt),
        "decided_pct": round(dec / max(1, len(atoms)) * 100, 1),
        "unknown_pct": round(final_cnt["UNKNOWN"] / max(1, len(atoms)) * 100, 1),
    }
    summary_file.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"=== REJUDGE DONE {model_name} {tid}: {len(atoms)} atoms ({len(packs)} packs) in {wall}s | "
        f"P={final_cnt['PASS']} F={final_cnt['FAIL']} U={final_cnt['UNKNOWN']} | "
        f"decided={summary['decided_pct']}% ===",
        flush=True,
    )
    return summary


async def main_async(args: argparse.Namespace) -> int:
    base_url = os.environ.get("JUDGE_BASE_URL", "").strip()
    api_key = os.environ.get("JUDGE_API_KEY", "").strip()
    model = os.environ.get("JUDGE_MODEL", "").strip()
    if not base_url or not api_key or not model:
        raise SystemExit("JUDGE_BASE_URL, JUDGE_API_KEY, and JUDGE_MODEL env vars are required.")

    step1_effort = os.environ.get("STEP1_REASONING_EFFORT", "max").strip()
    cartographer_effort = os.environ.get("CARTOGRAPHER_REASONING_EFFORT", "xhigh").strip()
    repair_effort = os.environ.get("REPAIR_REASONING_EFFORT", "max").strip()
    judge_effort = os.environ.get("JUDGE_REASONING_EFFORT", "xhigh").strip()
    call_llm = make_openai_llm_caller(
        base_url=base_url,
        api_key=api_key,
        model=model,
        api_concurrency=args.api_concurrency,
        max_rpm=args.max_rpm,
    )

    all_items = json.loads(Path(args.atoms_file).read_text(encoding="utf-8"))
    tasks = [t.strip() for t in args.tasks.split(",") if t.strip()]
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    out_root = Path(args.out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    legacy_root = Path(args.skip_legacy_pass_dir) if args.skip_legacy_pass_dir else None
    rejudge_root = Path(args.rejudge_from_dir) if args.rejudge_from_dir else None

    by_task: dict[str, list[dict]] = defaultdict(list)
    for it in all_items:
        if not tasks or it["task_id"] in tasks:
            by_task[it["task_id"]].append(it)

    task_sem = asyncio.Semaphore(max(1, int(args.task_concurrency)))

    async def _run_one(m: str, tid: str) -> None:
        target_atoms = by_task[tid]
        if legacy_root is not None:
            already_pass = load_legacy_pass_ids(legacy_root, m, tid)
            filtered = [it for it in target_atoms if it["atom_id"] not in already_pass]
            if not filtered:
                print(f"[SKIP {m} {tid}] All {len(target_atoms)} atoms already PASS in legacy", flush=True)
                return
            if len(filtered) < len(target_atoms):
                print(
                    f"[FILTER {m} {tid}] Skipping {len(target_atoms)-len(filtered)} legacy PASS atoms "
                    f"-> running {len(filtered)}/{len(target_atoms)}",
                    flush=True,
                )
            target_atoms = filtered
        async with task_sem:
            try:
                if rejudge_root is not None:
                    await rejudge_existing_task(
                        m,
                        tid,
                        target_atoms,
                        rejudge_root,
                        out_root,
                        call_llm,
                        judge_effort=judge_effort,
                        force=args.force,
                    )
                else:
                    await run_task_cartographer(
                        m,
                        tid,
                        target_atoms,
                        out_root,
                        call_llm,
                        step1_effort=step1_effort,
                        cartographer_effort=cartographer_effort,
                        repair_effort=repair_effort,
                        judge_effort=judge_effort,
                        scenario_concurrency=args.scenario_concurrency,
                        force=args.force,
                    )
            except Exception as exc:
                print(f"[TASK-ERR {m} {tid}] {type(exc).__name__}: {exc}", flush=True)

    jobs = [(m, tid) for m in models for tid in (tasks or sorted(by_task)) if tid in by_task]
    await asyncio.gather(*(_run_one(m, tid) for m, tid in jobs))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Run Route A Full-Source Cartographer + Real-Input Playwright Evaluator")
    ap.add_argument("--atoms-file", required=True, help="Path to non-code atoms index JSON")
    ap.add_argument("--out-dir", required=True, help="Permanent output directory for Route A artifacts and verdicts")
    ap.add_argument("--models", required=True, help="Comma-separated model names")
    ap.add_argument("--tasks", default="", help="Optional comma-separated task IDs (default: all tasks in index)")
    ap.add_argument("--api-concurrency", type=int, default=8, help="Max concurrent LLM/VLM API calls")
    ap.add_argument("--max-rpm", type=float, default=0.0, help="Optional sliding-window RPM cap (0 = unlimited)")
    ap.add_argument("--task-concurrency", type=int, default=3, help="Concurrent tasks to overlap browser & API stages")
    ap.add_argument("--scenario-concurrency", type=int, default=3, help="Concurrent Playwright scenarios per task")
    ap.add_argument("--skip-legacy-pass-dir", default="", help="Optional prior eval dir to skip already-PASS atoms")
    ap.add_argument("--rejudge-from-dir", default="", help="Optional existing Route A dir for zero-browser re-judging")
    ap.add_argument("--force", action="store_true", help="Re-run tasks even if summary.json already exists")
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
