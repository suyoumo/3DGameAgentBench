#!/usr/bin/env python3
"""Managed HardBench-Core v3.1 evaluation runner for the Web Monitor.

Supports:
  - Flat `manifest.csv` packages (e.g. step5preview_准出67题_..., MiniMax-M4_...)
  - Standard nested model directories (`discover_model_entries`)
  - Modes: `full` (Stage1 + Stage2), `stage1-only`, `stage2-only`, `stage2-reunlock`
  - Reads concurrency settings from `concurrency_config.json` (with safe defaults)
  - Emits real-time JSON telemetry to `_monitor_state/<job_id>.json` for live
    concurrency utilization, throughput, and ETA display.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
import csv
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
RELEASE_DIR = SCRIPT_DIR.parent
OUT_12M = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
MONITOR_DIR = Path(os.environ.get("HARDBENCH_MONITOR_DIR", str(OUT_12M / "eval_monitor")))
STATE_DIR = MONITOR_DIR / "_monitor_state"
CONC_FILE = MONITOR_DIR / "concurrency_config.json"

sys.path.insert(0, str(RELEASE_DIR))
import run_multi_models_4ch_v31 as R  # noqa: E402
from codex_llm_caller import bind_output_root, channel_configured, judge_identity  # noqa: E402
import score_model_irt_dw2 as S  # noqa: E402
from app.services.lean_assertion.run_discovery import html_entry_rank  # noqa: E402


def task_id_from_slug(slug: str) -> str | None:
    m = re.match(r"^[Tt]0*(\d+)[_-]?", slug)
    if m:
        return f"T{int(m.group(1)):03d}"
    m = re.match(r"^[Uu]_?0*(\d+)[_-]?", slug)
    if m:
        return f"U{int(m.group(1)):03d}"
    return None


def discover_package_entries(package_dir: Path) -> dict[str, str]:
    """Discover {task_id: entry_html} from any package layout."""
    entries: dict[str, str] = {}
    manifest_csv = package_dir / "manifest.csv"
    if manifest_csv.is_file():
        with manifest_csv.open(encoding="utf-8-sig", newline="") as fh:
            for row in csv.reader(fh):
                if not row:
                    continue
                slug = row[0].strip()
                tid = task_id_from_slug(slug)
                task_root = package_dir / slug
                if tid and task_root.is_dir() and task_root.resolve().is_relative_to(package_dir.resolve()):
                    from app.services.lean_assertion.run_discovery import game_html_files
                    choices = game_html_files(task_root)
                    if choices:
                        if tid in entries:
                            raise ValueError(f"Duplicate manifest task {tid}")
                        entries[tid] = str(max(choices, key=lambda p: html_entry_rank(p.relative_to(task_root))))
        if entries:
            return entries

    # Fallback: scan subdirectories for index.html (preferring /game/index.html or highest cpN)
    by_tid: dict[str, list[Path]] = defaultdict(list)
    for hp in package_dir.rglob("index.html"):
        if any(part.lower() in {"vendor", "assets", "_shared", "node_modules", "__macosx"}
               for part in hp.relative_to(package_dir).parts):
            continue
        rel_parts = hp.relative_to(package_dir).parts
        tid = None
        for part in rel_parts:
            t = task_id_from_slug(part)
            if t:
                tid = t
                break
        if tid:
            by_tid[tid].append(hp)

    for tid, cands in by_tid.items():
        entries[tid] = str(max(cands, key=lambda p: html_entry_rank(p.relative_to(package_dir))))
    return entries


def load_conc_config() -> dict[str, Any]:
    default_cfg = {
        "channels": {
            "CH1": {"enabled": True, "api_conc": 15, "rpm": 0.0, "s1_task_conc": 2, "s1_scen_conc": 1, "s2_batch_conc": 8},
            "CH2": {"enabled": True, "api_conc": 15, "rpm": 0.0, "s1_task_conc": 2, "s1_scen_conc": 1, "s2_batch_conc": 8},
            "CH3": {"enabled": True, "api_conc": 15, "rpm": 0.0, "s1_task_conc": 2, "s1_scen_conc": 1, "s2_batch_conc": 8},
            "CH4": {"enabled": True, "api_conc": 5, "rpm": 42.0, "s1_task_conc": 1, "s1_scen_conc": 1, "s2_batch_conc": 2},
        },
        "batch_size": 4,
        "max_source_chars": 520000,
    }
    if CONC_FILE.is_file():
        try:
            loaded = json.loads(CONC_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and "channels" in loaded:
                return loaded
        except Exception:
            pass
    return default_cfg


def write_state(job_id: str, payload: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    payload["updated_at"] = time.time()
    tmp = STATE_DIR / f"{job_id}.json.tmp"
    dst = STATE_DIR / f"{job_id}.json"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(dst)


def clean_s2_unknowns(model: str, only_tasks: set[str] | None = None) -> int:
    s2_root = OUT_12M / model / "stage2_hybrid_v2"
    bak = OUT_12M / model / "stage2_hybrid_v2_bak_pre_opt"
    if s2_root.exists() and not bak.exists():
        shutil.copytree(s2_root, bak)
    s2_dir = s2_root / model
    if not s2_dir.exists():
        return 0
    removed = 0
    for rp in s2_dir.glob("*/*/result.json"):
        if only_tasks and rp.parent.parent.name not in only_tasks:
            continue
        try:
            st = json.loads(rp.read_text(encoding="utf-8")).get("status")
        except Exception:
            st = "UNKNOWN"
        if st not in {"PASS", "FAIL"}:
            rp.unlink()
            removed += 1
    return removed


def clean_s1s2_recover(model: str, only_tasks: set[str]) -> tuple[int, int, int]:
    """Clean poisoned Stage 1 scenarios (0-shot or errors), S1 UNKNOWNs, and S2 UNKNOWNs for selected tasks."""
    s1_dir = OUT_12M / model / "stage1_route_a_v5" / model
    s2_dir = OUT_12M / model / "stage2_hybrid_v2" / model
    rm_scen = rm_s1 = rm_s2 = 0
    for tid in sorted(only_tasks):
        t_s1 = s1_dir / tid
        if t_s1.is_dir():
            shotless = R.shotless_by_design(t_s1)
            for ep in sorted(t_s1.glob("scenarios/*/evidence_pack.json")):
                try:
                    pk = json.loads(ep.read_text(encoding="utf-8"))
                    bad = R.unexpected_zero_shots(pk, shotless) or bool(R.transient_errors(pk))
                except Exception:
                    bad = True
                if bad:
                    shutil.rmtree(ep.parent, ignore_errors=True)
                    rm_scen += 1
            (t_s1 / "summary.json").unlink(missing_ok=True)
            for rp in t_s1.glob("atoms/*/result.json"):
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
    return rm_scen, rm_s1, rm_s2


def audit_model_health(model: str, manifest: list[dict[str, Any]], *, min_unk_heal: int = 2) -> dict[str, Any]:
    """Audit final model evaluation health: Dec%, IRT-DW2%, S2 tier%, S1 0-shot%, judge_errors, poisoned tasks."""
    s1_dir = OUT_12M / model / "stage1_route_a_v5" / model
    s2_dir = OUT_12M / model / "stage2_hybrid_v2" / model
    s1_tasks = {d.name for d in s1_dir.iterdir() if d.is_dir()} if s1_dir.exists() else set()

    s1_map: dict[tuple[str, str], dict[str, Any]] = {}
    tot_scens = zero_shots = err_scens = 0
    bad_scens_by_tid: dict[str, int] = defaultdict(int)
    if s1_dir.exists():
        for td in s1_dir.iterdir():
            if not td.is_dir():
                continue
            shotless = R.shotless_by_design(td)
            for ep in td.glob("scenarios/*/evidence_pack.json"):
                tot_scens += 1
                try:
                    pk = json.loads(ep.read_text(encoding="utf-8"))
                    z = R.unexpected_zero_shots(pk, shotless)
                    e = bool(R.transient_errors(pk))
                    if z:
                        zero_shots += 1
                    if e:
                        err_scens += 1
                    if z or e:
                        bad_scens_by_tid[td.name] += 1
                except Exception:
                    err_scens += 1
                    bad_scens_by_tid[td.name] += 1
        for rp in s1_dir.glob("*/atoms/*/result.json"):
            try:
                d = json.loads(rp.read_text(encoding="utf-8"))
                if d.get("task_id") == rp.parents[2].name and d.get("model") == model:
                    s1_map[d["task_id"], d["atom_id"]] = d
            except Exception:
                pass

    s2_map: dict[tuple[str, str], dict[str, Any]] = {}
    s2_exact = s2_shots = judge_errs = 0
    unk_by_tid: Counter[str] = Counter()
    if s2_dir.exists():
        for rp in s2_dir.glob("*/*/result.json"):
            try:
                d = json.loads(rp.read_text(encoding="utf-8"))
                aid = d.get("atom_id") or rp.parent.name
                if d.get("task_id") != rp.parents[1].name or d.get("model") != model:
                    continue
                s2_map[d["task_id"], aid] = d
                prov = d.get("provenance") or {}
                if prov.get("scenario_match_tier") == "exact_or_parent":
                    s2_exact += 1
                if (prov.get("attached_shots_count") or 0) > 0:
                    s2_shots += 1
                slots = d.get("slots") or []
                if slots and all(s.get("unknown_reason") == "judge_error" for s in slots):
                    judge_errs += 1
            except Exception:
                judge_errs += 1

    verdicts: list[str] = []
    cnt: Counter[str] = Counter()
    for r in manifest:
        tid, aid = r["task_id"], r["atom_id"]
        if tid not in s1_tasks:
            verdicts.append("SKIP_MISSING_TASK")
            continue
        from app.services.lean_assertion.run_discovery import is_valid_route_a_verdict
        v1 = is_valid_route_a_verdict(s1_map.get((tid, aid)) or {})
        v2 = is_valid_route_a_verdict(s2_map.get((tid, aid)) or {})
        st = v1 if v1 in {"PASS", "FAIL"} else (v2 if v2 in {"PASS", "FAIL"} else "UNKNOWN")
        verdicts.append(st)
        cnt[st] += 1
        if st == "UNKNOWN":
            unk_by_tid[tid] += 1

    reg = float(manifest[0].get("irt_calibration_reg", 0.50))
    sc = S.score_from_frozen(manifest, verdicts, reg=reg)
    heal_tids = sorted(tid for tid, u in unk_by_tid.items() if u >= min_unk_heal and bad_scens_by_tid.get(tid, 0) > 0)
    return {
        "tasks": len(s1_tasks),
        "counts": dict(cnt),
        "decided_pct": round(sc["decided_pct"], 1),
        "irt_dw2_pct": round(sc["irt_dw2_pct"], 1),
        "raw_dw2_pct": round(sc["raw_dw2_pct"], 1),
        "theta": round(sc["theta"], 3),
        "s2_total": len(s2_map),
        "s2_exact_tier_pct": round(s2_exact / max(1, len(s2_map)) * 100.0, 1),
        "s2_with_shots_pct": round(s2_shots / max(1, len(s2_map)) * 100.0, 1),
        "s1_scenarios": tot_scens,
        "s1_zero_shots_pct": round(zero_shots / max(1, tot_scens) * 100.0, 1),
        "judge_errors": judge_errs,
        "heal_candidate_tasks": heal_tids,
    }


async def main_async(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    job_id = args.job_id or f"job_{args.model}_{int(time.time())}"
    package_dir = Path(args.package_dir)
    model = args.model.strip()
    cfg = load_conc_config()
    env = R.load_env(R.ENV_FILE)

    s1_cfgs: list[tuple[str, int, float, int, int]] = []
    s2_cfgs: list[tuple[str, int, float, int]] = []
    for ch in ("CH1", "CH2", "CH3", "CH4"):
        c = (cfg.get("channels") or {}).get(ch) or {}
        if not c.get("enabled"):
            continue
        if not channel_configured(env, ch):
            continue
        s1_cfgs.append((ch, int(c.get("api_conc", 15)), float(c.get("rpm", 0.0)), int(c.get("s1_task_conc", 2)), int(c.get("s1_scen_conc", 1))))
        s2_cfgs.append((ch, int(c.get("api_conc", 15)), float(c.get("rpm", 0.0)), int(c.get("s2_batch_conc", 8))))

    if not s1_cfgs:
        print("[ERR] No enabled channels configured!", flush=True)
        return 1
    # Before anything is written: a Codex run needs its own output root (never the API one).
    identity = judge_identity(env, [c[0] for c in s1_cfgs])
    bind_output_root(OUT_12M, identity)
    print(f"[JUDGE] {identity} -> {OUT_12M}", flush=True)

    rows = json.loads(R.V31_MANIFEST.read_text(encoding="utf-8"))
    official_tids = {r["task_id"] for r in rows}
    only_tasks = {t.strip() for t in (args.tasks or "").split(",") if t.strip()} or None
    if str(package_dir) == "__AUTO__":
        entries = R.discover_model_entries(R.RUNS_17M, model_name=model)
        if not entries and (R.RUNS_17M / model).is_dir():
            entries = discover_package_entries(R.RUNS_17M / model)
    else:
        entries = discover_package_entries(package_dir)
    if only_tasks:
        entries = {k: v for k, v in entries.items() if k in only_tasks}
    cov_tids = sorted(set(entries) & official_tids)
    extra_tids = sorted(set(entries) - official_tids)

    (OUT_12M / model / "stage1_route_a_v5").mkdir(parents=True, exist_ok=True)
    (OUT_12M / model / "stage2_hybrid_v2").mkdir(parents=True, exist_ok=True)

    R.inject_model_entries(rows, model, entries)
    by_mt: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if r["task_id"] in entries:
            by_mt[(model, r["task_id"])].append(r)

    state = {
        "job_id": job_id,
        "model": model,
        "package_dir": str(package_dir),
        "mode": args.mode,
        "pid": os.getpid(),
        "status": "running",
        "phase": "init",
        "started_at": time.time(),
        "covered_tasks": len(cov_tids),
        "covered_atoms": sum(len(by_mt[(model, t)]) for t in cov_tids),
        "extra_tasks": extra_tids,
        "channels": [c[0] for c in s1_cfgs],
        "total_api_conc": sum(c[1] for c in s1_cfgs),
        "s1_task_conc": sum(c[3] for c in s1_cfgs),
        "s2_batch_conc": sum(c[3] for c in s2_cfgs),
        "log_file": args.log_file or "",
    }
    write_state(job_id, state)

    print(
        f"=== MANAGED EVAL {job_id}: model={model} mode={args.mode} "
        f"tasks={len(cov_tids)}/65 atoms={state['covered_atoms']}/{len(rows)} "
        f"api_conc={state['total_api_conc']} s1_conc={state['s1_task_conc']} ===",
        flush=True,
    )

    try:
        if args.mode == "s1s2-recover":
            rm_sc, rm_s1, rm_s2 = clean_s1s2_recover(model, set(cov_tids))
            print(f"[CLEAN {model}] s1s2-recover tasks={cov_tids} removed scenarios={rm_sc} s1_unk={rm_s1} s2_unk={rm_s2}", flush=True)

        if args.mode in ("full", "stage1-only", "s1s2-recover"):
            state["phase"] = "stage1"
            write_state(job_id, state)
            await R.run_stage1_multi(by_mt, env, s1_cfgs)

        if args.mode == "stage2-reunlock":
            removed = clean_s2_unknowns(model, only_tasks=only_tasks)
            print(f"[CLEAN {model}] removed s2_unknowns={removed}", flush=True)

        if args.mode in ("full", "stage2-only", "stage2-reunlock", "s1s2-recover"):
            state["phase"] = "stage2"
            write_state(job_id, state)
            await R.run_stage2_multi(
                [model],
                by_mt,
                {model: entries},
                env,
                s2_cfgs,
                batch_size=int(cfg.get("batch_size", 4)),
                max_source_chars=int(cfg.get("max_source_chars", 520000)),
            )

        # Auto-Audit & 1-pass bounded self-heal gate (for full runs)
        audit = audit_model_health(model, rows, min_unk_heal=2)
        print(
            f"[AUDIT {model}] tasks={audit['tasks']}/65 Dec={audit['decided_pct']}% "
            f"IRT-DW2={audit['irt_dw2_pct']}% Raw={audit['raw_dw2_pct']}% theta={audit['theta']:+.3f} "
            f"| s2_tier={audit['s2_exact_tier_pct']}% s1_0shot={audit['s1_zero_shots_pct']}% "
            f"j_err={audit['judge_errors']} heal_cands={len(audit['heal_candidate_tasks'])}",
            flush=True,
        )
        if args.mode == "full" and not args.no_auto_heal and audit["heal_candidate_tasks"]:
            heal_tids = set(audit["heal_candidate_tasks"])
            print(
                f"[AUTO-HEAL {model}] Running 1-pass self-heal on {len(heal_tids)} task(s): {sorted(heal_tids)}",
                flush=True,
            )
            state["phase"] = "auto_heal"
            write_state(job_id, state)
            rm_sc, rm_s1, rm_s2 = clean_s1s2_recover(model, heal_tids)
            print(f"[AUTO-HEAL-CLEAN {model}] removed scenarios={rm_sc} s1_unk={rm_s1} s2_unk={rm_s2}", flush=True)
            heal_by_mt = {(model, tid): by_mt[(model, tid)] for tid in heal_tids if (model, tid) in by_mt}
            await R.run_stage1_multi(heal_by_mt, env, s1_cfgs)
            await R.run_stage2_multi(
                [model],
                heal_by_mt,
                {model: entries},
                env,
                s2_cfgs,
                batch_size=int(cfg.get("batch_size", 4)),
                max_source_chars=int(cfg.get("max_source_chars", 520000)),
            )
            audit = audit_model_health(model, rows, min_unk_heal=2)
            print(
                f"[AUDIT-FINAL {model}] tasks={audit['tasks']}/65 Dec={audit['decided_pct']}% "
                f"IRT-DW2={audit['irt_dw2_pct']}% Raw={audit['raw_dw2_pct']}% theta={audit['theta']:+.3f} "
                f"| s2_tier={audit['s2_exact_tier_pct']}% s1_0shot={audit['s1_zero_shots_pct']}% "
                f"j_err={audit['judge_errors']} remaining_heal_cands={len(audit['heal_candidate_tasks'])}",
                flush=True,
            )

        state["audit"] = audit
        state["status"] = "completed"
        state["phase"] = "done"
        state["elapsed_s"] = round(time.monotonic() - t0, 1)
        write_state(job_id, state)
        print(f"=== MANAGED EVAL DONE {job_id} in {state['elapsed_s']}s ===", flush=True)
        return 0
    except Exception as exc:
        state["status"] = "failed"
        state["error"] = f"{type(exc).__name__}: {exc}"
        state["elapsed_s"] = round(time.monotonic() - t0, 1)
        write_state(job_id, state)
        raise


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--package-dir", required=True)
    ap.add_argument("--mode", choices=["full", "stage1-only", "stage2-only", "stage2-reunlock", "s1s2-recover"], default="full")
    ap.add_argument("--tasks", default="", help="Optional comma-separated task ids (e.g. T020,T021)")
    ap.add_argument("--no-auto-heal", action="store_true", help="Disable end-of-run 1-pass auto-heal gate")
    ap.add_argument("--job-id", default="")
    ap.add_argument("--log-file", default="")
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
