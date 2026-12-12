#!/usr/bin/env python3
"""Recover ALL timeout / wall-cap / 0-shot Stage 1 scenarios and incomplete tasks
across all 9 live models, then pipeline Stage 2 UNKNOWN re-unlocks.

Why timeouts happened:
  1. Four orphaned (PPID=1) SwiftShader chrome-headless-shell processes burned ~900% CPU.
  2. High concurrent browser contexts starved WebGL, causing 240s hard timeouts.

This script:
  1. Discovers entry_html for all 9 live models (including MiniMax-M4 60-task pkg,
     deepseekv4flashvision 65 tasks, qwen3.8-max 58 tasks, and the 6 earlier live models).
  2. Identifies every task that has >=1 timeout / wall-cap / 0-shot scenario OR is
     missing `summary.json`.
  3. Clears ONLY those bad scenario dirs + `summary.json` + Stage 1 UNKNOWN atoms +
     Stage 2 UNKNOWN atoms (preserving `cartographer_plan.json`, healthy scenarios,
     and all already-decided PASS/FAIL verdicts).
  4. Runs pipelined Stage 1 -> Stage 2 across CH1-CH3 (45 API conc) with safe global
     browser cap (`--max-browser 4` by default) to prevent any repeat 240s timeouts.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
import json
import os
from pathlib import Path
import shutil
import sys
import time
from typing import Any

OUT_12M = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
RUNS_17M = Path(os.environ.get("HARDBENCH_RUNS_17M", "./runs_17models"))
SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(OUT_12M))

import run_multi_models_4ch_v31 as R  # noqa: E402
import run_fix_all_affected_s2_4ch as FIX  # noqa: E402
import run_pair_20261210_opt_v31 as OPT  # noqa: E402
import run_3models_45c_v31 as M3  # noqa: E402

ALL_9_MODELS = [
    "deepseekv4flashvision",
    "qwen3.8-max",
    "MiniMax-M4",
    "step5preview_66_20261210",
    "geminineon",
    "mimov2.6",
    "gemini3.8",
    "longcat",
    "step5preview",
]


def discover_all_9_entries(model: str, official_set: set[str]) -> dict[str, str]:
    if model == "deepseekv4flashvision":
        raw = M3.discover_deepseek_entries(M3.PKG_DEEPSEEK, official_set)
        return {k: v for k, v in raw.items() if k in official_set}
    if model == "qwen3.8-max":
        raw = M3.discover_qwen_entries(M3.PKG_QWEN, official_set)
        return {k: v for k, v in raw.items() if k in official_set}
    if model == "MiniMax-M4":
        # Merge old 43-task pkg and new 60-task pkg (new takes precedence where both exist)
        e_old = FIX.discover_entries_any("MiniMax-M4")
        e_new = M3.discover_minimax_entries(M3.PKG_MINIMAX, official_set)
        merged = {k: v for k, v in e_old.items() if k in official_set}
        merged.update({k: v for k, v in e_new.items() if k in official_set})
        return merged
    raw = FIX.discover_entries_any(model)
    return {k: v for k, v in raw.items() if k in official_set}


def find_timeout_or_incomplete_tasks(
    model: str,
    *,
    include_zero_shots: bool = True,
) -> dict[str, list[str]]:
    """Return {task_id: [bad_scenario_names]} for tasks with timeout/0-shot scenarios or missing summary."""
    s1_dir = OUT_12M / model / "stage1_route_a_v5" / model
    targets: dict[str, list[str]] = {}
    if not s1_dir.is_dir():
        return targets
    for td in sorted(s1_dir.iterdir()):
        if not td.is_dir():
            continue
        tid = td.name
        no_sum = not (td / "summary.json").is_file()
        bad_scens: list[str] = []
        for ep in sorted(td.glob("scenarios/*/evidence_pack.json")):
            try:
                pk = json.loads(ep.read_text(encoding="utf-8"))
            except Exception:
                bad_scens.append(ep.parent.name)
                continue
            shots = pk.get("shots") or []
            errs = pk.get("errors") or []
            is_to = any("timeout" in str(e).lower() or "wall cap" in str(e).lower() for e in errs)
            is_z = include_zero_shots and (len(shots) == 0)
            if is_to or is_z:
                bad_scens.append(ep.parent.name)
        if bad_scens or no_sum:
            targets[tid] = bad_scens
    return targets


def clean_targets(model: str, targets: dict[str, list[str]]) -> tuple[int, int, int]:
    s1_dir = OUT_12M / model / "stage1_route_a_v5" / model
    s2_dir = OUT_12M / model / "stage2_hybrid_v2" / model
    rm_sc = rm_s1 = rm_s2 = 0
    for tid, scens in sorted(targets.items()):
        t_s1 = s1_dir / tid
        for sname in scens:
            sp = t_s1 / "scenarios" / sname
            if sp.exists():
                shutil.rmtree(sp, ignore_errors=True)
                rm_sc += 1
        (t_s1 / "summary.json").unlink(missing_ok=True)
        if (t_s1 / "atoms").is_dir():
            for rp in (t_s1 / "atoms").glob("*/result.json"):
                try:
                    st = json.loads(rp.read_text(encoding="utf-8")).get("status")
                except Exception:
                    st = "UNKNOWN"
                if st not in {"PASS", "FAIL"}:
                    rp.unlink(missing_ok=True)
                    rm_s1 += 1
        t_s2 = s2_dir / tid
        if t_s2.is_dir():
            for rp in t_s2.glob("*/result.json"):
                try:
                    st = json.loads(rp.read_text(encoding="utf-8")).get("status")
                except Exception:
                    st = "UNKNOWN"
                if st not in {"PASS", "FAIL"}:
                    rp.unlink(missing_ok=True)
                    rm_s2 += 1
    return rm_sc, rm_s1, rm_s2


async def main_async(args: argparse.Namespace) -> int:
    t_all = time.monotonic()
    env = R.load_env(R.ENV_FILE)
    manifest = json.loads(R.V31_MANIFEST.read_text(encoding="utf-8"))
    official_set = {r["task_id"] for r in manifest}
    models = [m.strip() for m in args.models.split(",") if m.strip()]

    entries_by_model: dict[str, dict[str, str]] = {}
    by_mt: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    before_stats: dict[str, dict[str, Any]] = {}

    tot_tasks = 0
    tot_scens = 0
    for m in models:
        before = OPT.score_model(m, manifest)
        before_stats[m] = before
        entries = discover_all_9_entries(m, official_set)
        entries_by_model[m] = entries
        R.inject_model_entries(manifest, m, entries)

        targets = find_timeout_or_incomplete_tasks(m, include_zero_shots=not args.timeout_only)
        # Restrict to tasks we have entry_html for
        targets = {tid: scs for tid, scs in targets.items() if tid in entries}
        sc_n = sum(len(v) for v in targets.values())
        tot_tasks += len(targets)
        tot_scens += sc_n
        print(
            f"[BEFORE {m:26s}] tasks={before['tasks']:2d}/65 Dec={before['decided_pct']:5.1f}% "
            f"IRT={before['irt_dw2_pct']:5.1f}% UNK={before['counts'].get('UNKNOWN',0):3d} "
            f"| target_tasks={len(targets):2d} bad_scens={sc_n:3d}",
            flush=True,
        )
        if not args.dry_run and not args.resume_only and targets:
            rm_sc, rm_s1, rm_s2 = clean_targets(m, targets)
            print(
                f"[CLEAN  {m:26s}] removed scenarios={rm_sc}, s1_unk={rm_s1}, s2_unk={rm_s2}",
                flush=True,
            )
        for r in manifest:
            tid = r["task_id"]
            if tid in targets:
                by_mt[(m, tid)].append(r)

    print(
        f"=== TOTAL RECOVERY TARGETS: {tot_tasks} tasks / {tot_scens} bad scenarios across {len(models)} models ===",
        flush=True,
    )
    if args.dry_run:
        return 0

    await M3.run_pipelined(
        models,
        by_mt,
        entries_by_model,
        env,
        s1_tasks_per_ch=args.s1_tasks_per_ch,
        s2_slots_per_ch=args.s2_slots_per_ch,
        max_browser=args.max_browser,
        batch_size=4,
        max_source_chars=520000,
    )

    print("\n=== FINAL BEFORE -> AFTER SUMMARY ===", flush=True)
    for m in models:
        b = before_stats[m]
        a = OPT.score_model(m, manifest)
        print(
            f"[AFTER  {m:26s}] Dec: {b['decided_pct']:5.1f}% -> {a['decided_pct']:5.1f}% "
            f"| IRT-DW2: {b['irt_dw2_pct']:5.1f}% -> {a['irt_dw2_pct']:5.1f}% "
            f"| Raw: {a['raw_dw2_pct']:5.1f}% | theta: {a['theta']:+.3f} | counts={a['counts']}",
            flush=True,
        )
    print(f"=== ALL DONE for {models} in {time.monotonic()-t_all:.1f}s ===", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default=",".join(ALL_9_MODELS))
    ap.add_argument("--timeout-only", action="store_true", help="Only clean timeout/wall-cap scenarios (skip 0-shot without timeout)")
    ap.add_argument("--s1-tasks-per-ch", type=int, default=6, help="Stage 1 tasks per channel (default 6 -> 18 total)")
    ap.add_argument("--s2-slots-per-ch", type=int, default=8, help="Pipelined Stage 2 workers per channel (default 8 -> 24 total)")
    ap.add_argument("--max-browser", type=int, default=4, help="Global max concurrent Chromium scenarios (default 4)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--resume-only", action="store_true")
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
