#!/usr/bin/env python3
"""Generate frozen `entries_lock.json` binding HardBench-Core v3.1 atoms, model entries, frozen evidence, and evaluator SHA256.

Ensures cross-judge comparisons evaluate the exact same 65 tasks / 580 atoms,
exact same model `index.html` files (`source_sha256`), exact same frozen Stage 1
`evidence_pack.json` + screenshots (`evidence_sha256`), and exact same evaluator code (`evaluator_sha256`).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

REPO_ROOT = Path(os.environ.get("HARDBENCH_REPO_ROOT", str(Path(__file__).resolve().parents[2])))
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "runtime_module"))
sys.path.insert(0, str(REPO_ROOT / "authoring_module"))

from app.services.lean_assertion.cartographer import (  # noqa: E402
    LOADED_EVALUATOR_SHA256,
    _file_sha256,
    _safe,
)
from app.services.lean_assertion.run_discovery import discover_model_entries  # noqa: E402

BASELINES = {"opus5.5", "gpt6astra", "gpt5.6", "opus5", "kimik3"}


def get_stage1_evidence_roots(model_name: str, out_12m: Path, base_5m: Path) -> list[str]:
    if model_name in BASELINES:
        cands = [
            base_5m / "route_a_v5_align",
            base_5m / "route_a_v5_r2",
            base_5m / "route_a_v5_r3",
            base_5m / "route_a_v5_r3b",
            base_5m / "route_a_v5_unlock",
            base_5m / "route_a_v5_opt_r2",
            base_5m / "route_a_v5_p1_backfill",
        ]
        return [str(p) for p in cands if p.is_dir()]
    p = out_12m / model_name / "stage1_route_a_v5"
    return [str(p)] if p.is_dir() else []


def compute_evidence_fingerprint(evidence_packs: list[dict[str, Any]]) -> str:
    """Deterministic SHA256 over sorted frozen Stage 1 evidence packs and their screenshots."""
    canonical = [
        {
            "scenario_id": p["scenario_id"],
            "evidence_pack_sha256": p["evidence_pack_sha256"],
            "shots": p.get("shots") or [],
        }
        for p in sorted(evidence_packs, key=lambda x: x["scenario_id"])
    ]
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def collect_stage1_evidence_manifest(
    evidence_roots: list[str], model_name: str, tid: str
) -> tuple[str, list[dict[str, Any]]]:
    """Discover frozen Stage 1 evidence_pack.json files and compute cryptographic evidence_sha256."""
    found: dict[str, dict[str, Any]] = {}
    for r_str in evidence_roots:
        r = Path(r_str)
        for cand in (r / model_name / tid / "scenarios", r / _safe(model_name) / _safe(tid) / "scenarios"):
            if not cand.is_dir():
                continue
            for ep in sorted(cand.glob("*/evidence_pack.json")):
                try:
                    pk = json.loads(ep.read_text(encoding="utf-8"))
                except Exception:
                    continue
                sid = str(pk.get("scenario_id") or ep.parent.name)
                if sid in found:
                    continue
                shots_dir = ep.parent / "shots"
                shot_entries: list[dict[str, str]] = []
                if shots_dir.is_dir():
                    for sp in sorted(shots_dir.iterdir()):
                        if sp.is_file() and sp.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                            shot_entries.append({"file": sp.name, "sha256": _file_sha256(sp)})
                found[sid] = {
                    "scenario_id": sid,
                    "evidence_pack_path": str(ep),
                    "evidence_pack_sha256": _file_sha256(ep),
                    "shots_dir": str(shots_dir),
                    "shot_count": len(shot_entries),
                    "shots": shot_entries,
                }
    packs = [found[k] for k in sorted(found)]
    return compute_evidence_fingerprint(packs), packs


def load_manual_overrides(path: str) -> dict[str, dict[str, str]]:
    """Load optional JSON mapping {model_name: {task_id: entry_html_path}}."""
    if not path:
        return {}
    return json.loads(Path(path).read_text(encoding="utf-8"))


def build_lock(
    *,
    manifest_path: Path,
    runs_dir: Path,
    out_12m: Path,
    base_5m: Path,
    lock_out: Path,
    manual_overrides: dict[str, dict[str, str]] | None = None,
    models_filter: set[str] | None = None,
) -> dict[str, Any]:
    rows = json.loads(manifest_path.read_text(encoding="utf-8"))
    by_tid: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_tid.setdefault(r["task_id"], []).append(r)

    tasks_lock: dict[str, Any] = {}
    for tid in sorted(by_tid):
        aids = sorted(r["atom_id"] for r in by_tid[tid])
        atoms_sha = hashlib.sha256(json.dumps(aids, ensure_ascii=False).encode("utf-8")).hexdigest()
        tasks_lock[tid] = {
            "atom_count": len(aids),
            "atoms_sha256": atoms_sha,
            "atom_ids": aids,
        }

    official_tids = set(tasks_lock)
    model_names = sorted(
        p.name
        for p in runs_dir.iterdir()
        if p.is_dir() and not p.name.startswith(".") and (models_filter is None or p.name in models_filter)
    )
    overrides = manual_overrides or {}

    models_lock: dict[str, Any] = {}
    for m in model_names:
        entries = discover_model_entries(runs_dir, model_name=m)
        for tid, override_path in overrides.get(m, {}).items():
            if not Path(override_path).is_file():
                raise FileNotFoundError(f"Missing overridden entry for {m}/{tid}: {override_path}")
            entries[tid] = str(Path(override_path))
        s1_roots = get_stage1_evidence_roots(m, out_12m, base_5m)
        official_entries: dict[str, dict[str, Any]] = {}
        for tid in sorted(set(entries) & official_tids):
            hp = Path(entries[tid])
            source_sha = _file_sha256(hp)
            ev_sha, ev_packs = collect_stage1_evidence_manifest(s1_roots, m, tid)
            # Never bind new HTML to frozen browser evidence from a different entry.
            summaries = {Path(p["evidence_pack_path"]).parents[2] / "summary.json" for p in ev_packs}
            from app.services.lean_assertion.run_discovery import verify_scenario_sources
            for summary in sorted(summaries):
                verify_scenario_sources(summary.parent, source_sha)
            official_entries[tid] = {
                "entry_html": str(hp),
                "source_sha256": source_sha,
                "evidence_sha256": ev_sha,
                "evidence_scenario_count": len(ev_packs),
                "evidence_shot_count": sum(p["shot_count"] for p in ev_packs),
                "evidence_packs": ev_packs,
            }
        missing = sorted(official_tids - set(official_entries))
        models_lock[m] = {
            "covered_tasks": len(official_entries),
            "missing_tasks": missing,
            "stage1_evidence_roots": s1_roots,
            "entries": official_entries,
        }

    lock = {
        "schema_version": "hardbench_entries_lock_v2",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "manifest_path": str(manifest_path),
        "manifest_sha256": _file_sha256(manifest_path),
        "evaluator_repo_root": str(REPO_ROOT),
        "evaluator_sha256": LOADED_EVALUATOR_SHA256,
        "total_tasks": len(tasks_lock),
        "total_atoms": len(rows),
        "tasks": tasks_lock,
        "models": models_lock,
    }
    lock_out.parent.mkdir(parents=True, exist_ok=True)
    lock_out.write_text(json.dumps(lock, ensure_ascii=False, indent=2), encoding="utf-8")
    return lock


def main() -> int:
    default_out_12m = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
    default_base_5m = Path(os.environ.get("HARDBENCH_BASE_5M", "./eval_results_5models"))
    default_runs = Path(os.environ.get("HARDBENCH_RUNS_DIR", "./runs_models"))

    ap = argparse.ArgumentParser(description="Build frozen entries_lock.json for cross-judge HardBench evaluation")
    ap.add_argument("--manifest", default=str(default_out_12m / "hardbench_frozen_AG_V3_H4_IRT_DW2.json"))
    ap.add_argument("--runs-dir", default=str(default_runs))
    ap.add_argument("--out-12m", default=str(default_out_12m))
    ap.add_argument("--base-5m", default=str(default_base_5m))
    ap.add_argument("--output", default=str(default_out_12m / "entries_lock.json"))
    ap.add_argument("--overrides-json", default="", help="Optional JSON file mapping {model: {task_id: index.html}}")
    ap.add_argument("--models", default="", help="Optional comma-separated model filter")
    args = ap.parse_args()

    models_filter = {m.strip() for m in args.models.split(",") if m.strip()} or None
    lock = build_lock(
        manifest_path=Path(args.manifest),
        runs_dir=Path(args.runs_dir),
        out_12m=Path(args.out_12m),
        base_5m=Path(args.base_5m),
        lock_out=Path(args.output),
        manual_overrides=load_manual_overrides(args.overrides_json),
        models_filter=models_filter,
    )
    print(f"Wrote {args.output}")
    print(f"  schema_version  : {lock['schema_version']}")
    print(f"  evaluator_sha256: {lock['evaluator_sha256']}")
    print(f"  manifest_sha256 : {lock['manifest_sha256']}")
    print(f"  models locked   : {len(lock['models'])}")
    for m, info in lock["models"].items():
        tot_sc = sum(e.get("evidence_scenario_count", 0) for e in info["entries"].values())
        tot_sh = sum(e.get("evidence_shot_count", 0) for e in info["entries"].values())
        print(
            f"    {m:22s}: {info['covered_tasks']:2d}/{lock['total_tasks']} tasks "
            f"| s1_roots={len(info['stage1_evidence_roots'])} | sc={tot_sc:3d} shots={tot_sh:4d}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
