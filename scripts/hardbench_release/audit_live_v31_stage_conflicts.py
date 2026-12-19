#!/usr/bin/env python3
"""Audit Stage 1 / Stage 2 verdict conflicts in live_v3.1 HardBench results and recompute IRT-DW2.

Live v3.1 results combine two stages:
  - stage1_route_a_v5: browser scenario execution + screenshot/state verdicts
  - stage2_hybrid_v2: source-code + source-unlock verdicts (usually for Stage-1 UNKNOWN atoms)

The archived final verdicts use "Stage 1 first": if Stage 1 decided PASS/FAIL, that
verdict wins even when a Stage 2 result exists and disagrees.  When Stage 2 was run
before a later Stage 1 recovery (or both stages re-ran at different times), this can
silently keep a Stage 1 verdict that contradicts the source-code verdict.

This tool makes those conflicts visible and computes both the baseline and a corrected
score.  It never calls a judge or changes source files.

Example (deepseekv4flashvision live_v3.1 correction):

  python scripts/hardbench_release/audit_live_v31_stage_conflicts.py \
    --manifest /path/eval_results_12models/hardbench_frozen_AG_V3_H4_IRT_DW2.json \
    --model-dir /path/eval_results_12models/deepseekv4flashvision \
    --model deepseekv4flashvision \
    --stage2-overrides-conflicts \
    --override-file /path/deepseekv4flashvision_overrides.json \
    --verdicts-out /path/deepseekv4flashvision_corrected_verdicts.json \
    --json-out /path/deepseekv4flashvision_stage_conflict_audit.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from score_model_irt_dw2 import score_from_frozen  # noqa: E402

DECIDED = {"PASS", "FAIL"}
VALID_VERDICTS = {"PASS", "FAIL", "UNKNOWN"}


def _key(task_id: str, atom_id: str) -> str:
    return f"{task_id}|{atom_id}"


def load_manifest(path: Path) -> tuple[list[dict[str, Any]], float]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"manifest is not a non-empty list: {path}")
    seen: set[tuple[str, str]] = set()
    for r in rows:
        k = (str(r.get("task_id")), str(r.get("atom_id")))
        if k in seen:
            raise ValueError(f"duplicate manifest atom key: {k}")
        seen.add(k)
        for field in ("frozen_irt_beta", "frozen_scheme_weight"):
            if field not in r:
                raise ValueError(f"manifest row missing {field}: {k}")
    reg = float(rows[0].get("irt_calibration_reg", 0.50))
    return rows, reg


def load_stage_status(stage_dir: Path) -> dict[tuple[str, str], dict[str, Any]]:
    """Read every result.json under a stage directory and index by (task_id, atom_id)."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    if not stage_dir.is_dir():
        return out
    for p in sorted(stage_dir.rglob("result.json")):
        if "_bak" in p.name or "_backup" in str(p):
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        tid = d.get("task_id")
        aid = d.get("atom_id")
        if not tid or not aid:
            continue
        key = (str(tid), str(aid))
        status = d.get("status")
        if not isinstance(status, str):
            continue
        if key in out:
            raise ValueError(f"duplicate result.json for {key}: {p} and {out[key]['path']}")
        out[key] = {
            "status": status,
            "reason": d.get("reason"),
            "path": str(p),
        }
    return out


def load_overrides(path: Path | None) -> dict[str, str]:
    """Load forced verdicts from JSON.

    Accepted formats:
      - mapping: {"TASK|ATOM": "FAIL", ...}
      - list: [{"task_id": "TASK", "atom_id": "ATOM", "verdict": "FAIL"}, ...]
    """
    if path is None:
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            out[str(k)] = str(v)
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                raise ValueError(f"invalid override item: {item!r}")
            out[_key(str(item["task_id"]), str(item["atom_id"]))] = str(item["verdict"])
    else:
        raise ValueError("override file must be a JSON object or list")
    for k, v in out.items():
        if v not in VALID_VERDICTS:
            raise ValueError(f"invalid override verdict for {k}: {v!r}")
    return out


def resolve_verdicts(
    rows: list[dict[str, Any]],
    s1: dict[tuple[str, str], dict[str, Any]],
    s2: dict[tuple[str, str], dict[str, Any]],
    *,
    stage2_overrides_conflicts: bool = False,
    overrides: dict[str, str] | None = None,
) -> tuple[list[str], list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (baseline_verdicts, resolved_verdicts, conflicts, overrides_applied).

    Baseline is the official "Stage 1 first" rule.  With
    stage2_overrides_conflicts=True, atoms where both stages have decided PASS/FAIL
    verdicts that disagree adopt the Stage-2 verdict.  Explicit overrides apply last.
    """
    overrides = overrides or {}
    baseline: list[str] = []
    resolved: list[str] = []
    conflicts: list[dict[str, Any]] = []
    applied: list[dict[str, Any]] = []
    used_override_keys: set[str] = set()
    for r in rows:
        task_id = str(r["task_id"])
        atom_id = str(r["atom_id"])
        full = _key(task_id, atom_id)
        a = (s1.get((task_id, atom_id)) or {}).get("status")
        b = (s2.get((task_id, atom_id)) or {}).get("status")
        a = a if a in VALID_VERDICTS else None
        b = b if b in VALID_VERDICTS else None
        base = a if a in DECIDED else (b if b in DECIDED else "UNKNOWN")
        base = base if base in VALID_VERDICTS else "UNKNOWN"
        res = base
        conflict = a in DECIDED and b in DECIDED and a != b
        if conflict:
            conflicts.append({
                "task_id": task_id,
                "atom_id": atom_id,
                "key": full,
                "bucket": r.get("bucket"),
                "weight": float(r.get("frozen_scheme_weight", 0.0)),
                "is_hidden": bool(r.get("is_hidden", False)),
                "stage1": a,
                "stage2": b,
                "baseline": base,
            })
            if stage2_overrides_conflicts:
                res = b  # type: ignore[assignment]
        if full in overrides:
            used_override_keys.add(full)
            before = res
            res = overrides[full]
            applied.append({
                "task_id": task_id,
                "atom_id": atom_id,
                "key": full,
                "before": before,
                "after": res,
                "weight": float(r.get("frozen_scheme_weight", 0.0)),
            })
        baseline.append(base)
        resolved.append(res)
    if overrides:
        unknown = sorted(set(overrides) - used_override_keys)
        if unknown:
            raise ValueError(f"override keys not found in manifest: {unknown[:5]}")
    # Fill resolved for conflicts for the report after overrides staged.
    for c in conflicts:
        idx = None
        for i, r in enumerate(rows):
            if str(r["task_id"]) == c["task_id"] and str(r["atom_id"]) == c["atom_id"]:
                idx = i
                break
        if idx is not None:
            c["resolved"] = resolved[idx]
    return baseline, resolved, conflicts, applied


def summarize(
    rows: list[dict[str, Any]],
    verdicts: list[str],
    reg: float,
) -> dict[str, Any]:
    counts = {"PASS": 0, "FAIL": 0, "UNKNOWN": 0}
    skipped = 0
    for v in verdicts:
        if v == "SKIP_MISSING_TASK":
            skipped += 1
        else:
            counts[v] = counts.get(v, 0) + 1
    score = score_from_frozen(rows, verdicts, reg=reg)
    return {
        "counts": counts,
        "skipped_missing_task_atoms": skipped,
        "decided_pct": round(score["decided_pct"], 4),
        "irt_dw2_pct": round(score["irt_dw2_pct"], 4),
        "raw_dw2_pct": round(score["raw_dw2_pct"], 4),
        "theta": round(score["theta"], 6),
    }


def audit(
    manifest_path: Path,
    model_dir: Path,
    *,
    model: str | None = None,
    stage1_dir: Path | None = None,
    stage2_dir: Path | None = None,
    stage2_overrides_conflicts: bool = False,
    overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    rows, reg = load_manifest(manifest_path)
    model = model or model_dir.name
    s1_dir = stage1_dir or (model_dir / "stage1_route_a_v5")
    s2_dir = stage2_dir or (model_dir / "stage2_hybrid_v2")
    s1 = load_stage_status(s1_dir)
    s2 = load_stage_status(s2_dir)
    baseline, resolved, conflicts, applied = resolve_verdicts(
        rows, s1, s2,
        stage2_overrides_conflicts=stage2_overrides_conflicts,
        overrides=overrides,
    )
    covered_tasks = {str(t) for (t, _a) in s1} | {str(t) for (t, _a) in s2}
    # Tasks with no Stage 1 / Stage 2 results at all are missing tasks (score like
    # SKIP_MISSING_TASK); tasks that are covered but miss one atom remain UNKNOWN.
    for i, r in enumerate(rows):
        if str(r["task_id"]) not in covered_tasks:
            baseline[i] = "SKIP_MISSING_TASK"
            resolved[i] = "SKIP_MISSING_TASK"
    for c in conflicts:
        for i, r in enumerate(rows):
            if str(r["task_id"]) == c["task_id"] and str(r["atom_id"]) == c["atom_id"]:
                c["resolved"] = resolved[i]
                break
    missing = [
        _key(str(r["task_id"]), str(r["atom_id"]))
        for r in rows
        if (str(r["task_id"]), str(r["atom_id"])) not in s1
        and (str(r["task_id"]), str(r["atom_id"])) not in s2
    ]
    return {
        "model": model,
        "manifest": str(manifest_path),
        "model_dir": str(model_dir),
        "stage1_dir": str(s1_dir),
        "stage2_dir": str(s2_dir),
        "atoms_in_manifest": len(rows),
        "covered_tasks": len(covered_tasks),
        "total_tasks": len({str(r["task_id"]) for r in rows}),
        "stage1_results": len(s1),
        "stage2_results": len(s2),
        "stage1_decided": sum(1 for v in s1.values() if v["status"] in DECIDED),
        "stage2_decided": sum(1 for v in s2.values() if v["status"] in DECIDED),
        "missing_both_stages": missing,
        "stage2_overrides_conflicts": bool(stage2_overrides_conflicts),
        "conflict_count": len(conflicts),
        "conflict_weight": round(sum(c["weight"] for c in conflicts), 6),
        "conflicts": sorted(conflicts, key=lambda c: (-c["weight"], c["task_id"], c["atom_id"])),
        "overrides_applied": applied,
        "baseline": summarize(rows, baseline, reg),
        "resolved": summarize(rows, resolved, reg),
        "_baseline_verdicts": baseline,
        "_resolved_verdicts": resolved,
        "_rows": rows,
    }


def verdicts_by_task(rows: list[dict[str, Any]], verdicts: list[str]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for r, v in zip(rows, verdicts):
        out.setdefault(str(r["task_id"]), {})[str(r["atom_id"])] = v
    return out


def print_report(report: dict[str, Any]) -> None:
    print(f"== Stage conflict audit: {report['model']} ==")
    print(f"covered tasks: {report['covered_tasks']}/{report['total_tasks']}")
    print(f"manifest atoms: {report['atoms_in_manifest']}; stage1 results: {report['stage1_results']} "
          f"(decided {report['stage1_decided']}); stage2 results: {report['stage2_results']} "
          f"(decided {report['stage2_decided']})")
    if report["missing_both_stages"]:
        print(f"WARNING missing from both stages: {len(report['missing_both_stages'])} "
              f"e.g. {report['missing_both_stages'][:5]}")
    print(f"stage1/stage2 conflicts: {report['conflict_count']} "
          f"(weight sum {report['conflict_weight']:.4f})")
    if report["conflicts"]:
        print("  task  atom  weight  s1/s2 -> baseline -> resolved  bucket")
        for c in report["conflicts"]:
            print(f"  {c['task_id']}  {c['atom_id']}  {c['weight']:.3f}  "
                  f"{c['stage1']}/{c['stage2']} -> {c['baseline']} -> {c['resolved']}  {c['bucket']}")
    if report["overrides_applied"]:
        print(f"overrides applied: {len(report['overrides_applied'])}")
        for o in report["overrides_applied"]:
            print(f"  {o['task_id']} {o['atom_id']} {o['before']} -> {o['after']} (weight {o['weight']:.3f})")
    for label in ("baseline", "resolved"):
        s = report[label]
        print(f"{label:9s}: PASS {s['counts']['PASS']} FAIL {s['counts']['FAIL']} UNKNOWN {s['counts']['UNKNOWN']} | "
              f"decided {s['decided_pct']:.2f}% | IRT-DW2 {s['irt_dw2_pct']:.2f}% | "
              f"Raw-DW2 {s['raw_dw2_pct']:.2f}% | theta {s['theta']:+.4f}")


def public_report(report: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in report.items() if not k.startswith("_")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", required=True, type=Path, help="hardbench_frozen_AG_V3_H4_IRT_DW2.json")
    ap.add_argument("--model-dir", required=True, type=Path,
                    help="model result root containing stage1_route_a_v5/ and stage2_hybrid_v2/")
    ap.add_argument("--model", default=None, help="model name for the report (default: --model-dir name)")
    ap.add_argument("--stage1-dir", type=Path, default=None)
    ap.add_argument("--stage2-dir", type=Path, default=None)
    ap.add_argument("--stage2-overrides-conflicts", action="store_true",
                    help="when both stages are decided and disagree, use the Stage-2 verdict")
    ap.add_argument("--override-file", type=Path, default=None,
                    help="JSON forced verdicts: {'TASK|ATOM': 'FAIL'} or list of "
                         "{task_id, atom_id, verdict}")
    ap.add_argument("--json-out", type=Path, default=None)
    ap.add_argument("--verdicts-out", type=Path, default=None,
                    help="write resolved verdicts.json-style {task_id: {atom_id: verdict}}")
    args = ap.parse_args(argv)
    overrides = load_overrides(args.override_file)
    report = audit(
        args.manifest, args.model_dir, model=args.model,
        stage1_dir=args.stage1_dir, stage2_dir=args.stage2_dir,
        stage2_overrides_conflicts=args.stage2_overrides_conflicts,
        overrides=overrides,
    )
    print_report(report)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(public_report(report), ensure_ascii=False, indent=1) + "\n",
                                 encoding="utf-8")
    if args.verdicts_out:
        args.verdicts_out.parent.mkdir(parents=True, exist_ok=True)
        args.verdicts_out.write_text(
            json.dumps(verdicts_by_task(report["_rows"], report["_resolved_verdicts"]),
                       ensure_ascii=False, indent=1) + "\n",
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
