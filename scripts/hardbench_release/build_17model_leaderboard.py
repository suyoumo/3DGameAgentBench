#!/usr/bin/env python3
"""Build consolidated 17-model (5 frozen baseline + 12 new models) HardBench-Core leaderboard.

Outputs under `<HARDBENCH_OUT_12M>/`:
  - `HARDBENCH_17MODELS_LEADERBOARD.md`
  - `hardbench_17models_summary.json`
  - `hardbench_17models_matrix.json`

Fairness invariants:
  - Missing tasks (`glm53flash`: T013,T065,T082,U009; `kimik3.1pro`: U007,U030) are explicitly
    tracked as `SKIP_MISSING_TASK` (excluded from `active_n` and `Pass / Decided %`, never coerced to FAIL).
  - Provides an apples-to-apples `v5 + hybrid_v2` view (masking Stage 3 legacy verdicts on the
    5 baseline models) alongside the full frozen-cascade view and mutually-decided pairwise H2H
    against the 5 baseline models (with exact two-sided McNemar p-values).
"""
from __future__ import annotations

import json
import math
from collections import Counter
import os
from pathlib import Path
from typing import Any

FROZEN_MANIFEST = Path(
    os.environ.get("HARDBENCH_FROZEN_362", "./eval_results_5models/final_report_5models/hardbench_core_auto_v1_frozen_r3.json")
)
OUT_12M = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
RUNS_12M = Path(os.environ.get("HARDBENCH_RUNS_12M", "./runs_12models"))

BASELINES = ["opus5.5", "gpt6astra", "gpt5.6", "opus5", "kimik3"]
NEW_12 = [
    "deepseekv41flash1017",
    "deepseekv4pro",
    "glm53",
    "glm53flash",
    "gpt62astra-codex",
    "gpt62sol",
    "hy4",
    "kimik3.1pro",
    "minimaxm31flash",
    "qwen3.8-max-0902",
    "qwen4max",
    "step5",
]
ALL_17 = BASELINES + NEW_12

V5_AND_H2_SOURCES = {
    "route_a_v5",
    "route_a_v5_opt_r3",
    "route_a_v5_opt_r2",
    "route_a_v5_opt_r1",
    "route_a_v5_closing",
    "route_a_v5_p1_backfill",
    "route_a_v5_align",
    "route_a_v5_r3b",
    "route_a_v5_r3",
    "route_a_v5_r2",
    "route_a_v5_unlock",
    "hybrid_v2",
    "unlock_hybrid_v2_final",
    "unlock_hybrid_v2",
}


def _mcnemar_exact_p(w: int, l: int) -> float:
    n = w + l
    if n == 0:
        return 1.0
    k = min(w, l)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / (2 ** n)
    return min(1.0, 2.0 * tail)


def _fmt_p(p: float) -> str:
    return "p<0.0001" if p < 0.0001 else f"p={p:.4f}"


def _is_v5_or_h2(srcs: list[str] | None) -> bool:
    return bool(srcs) and any(s in V5_AND_H2_SOURCES for s in srcs)


def _missing_tasks_for_new_models(manifest_tasks: set[str]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for m in NEW_12:
        mdir = RUNS_12M / m
        present = {p.name for p in mdir.iterdir() if p.is_dir()} if mdir.is_dir() else set()
        out[m] = manifest_tasks - present
    return out


def _score_models(
    rows: list[dict[str, Any]],
    models: list[str],
    *,
    v5_h2_only: bool = False,
    sort_by: str = "pass_of_decided_pct",
) -> list[dict[str, Any]]:
    n_total = len(rows)
    res: list[dict[str, Any]] = []
    for m in models:
        p = f = u = skip_m = conf = 0
        src_c: Counter[str] = Counter()
        for r in rows:
            st = r["verdicts"][m]
            srcs = r["sources"].get(m) or []
            if st == "SKIP_MISSING_TASK":
                skip_m += 1
                continue
            if v5_h2_only and st in {"PASS", "FAIL"} and not _is_v5_or_h2(srcs):
                st = "UNKNOWN"
            if st == "PASS":
                p += 1
                src_c["v5" if any("route_a_v5" in s for s in srcs) else ("hybrid_v2" if any("hybrid_v2" in s for s in srcs) else "legacy")] += 1
            elif st == "FAIL":
                f += 1
                src_c["v5" if any("route_a_v5" in s for s in srcs) else ("hybrid_v2" if any("hybrid_v2" in s for s in srcs) else "legacy")] += 1
            elif st == "CONFLICT":
                conf += 1
            else:
                u += 1
        active_n = n_total - skip_m
        dec = p + f
        res.append(
            {
                "model": m,
                "group": "baseline_5" if m in BASELINES else "new_12",
                "active_n": active_n,
                "skipped_missing": skip_m,
                "PASS": p,
                "FAIL": f,
                "UNKNOWN": u,
                "CONFLICT": conf,
                "decided_pct_active": round(dec / active_n * 100, 1) if active_n else 0.0,
                "pass_of_decided_pct": round(p / dec * 100, 1) if dec else 0.0,
                "strict_pass_active_pct": round(p / active_n * 100, 1) if active_n else 0.0,
                "strict_pass_all_pct": round(p / n_total * 100, 1) if n_total else 0.0,
                "v5_decided": src_c["v5"],
                "hybrid_v2_decided": src_c["hybrid_v2"],
                "legacy_decided": src_c["legacy"],
            }
        )
    res.sort(key=lambda x: (-x[sort_by], -x["strict_pass_active_pct"], -x["PASS"]))
    return res


def _h2h_vs_baselines(
    rows: list[dict[str, Any]],
    model: str,
    *,
    v5_h2_only: bool = True,
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for b in BASELINES:
        mut = wm = wb = 0
        for r in rows:
            vm = r["verdicts"][model]
            vb = r["verdicts"][b]
            if v5_h2_only:
                if vm in {"PASS", "FAIL"} and not _is_v5_or_h2(r["sources"].get(model)):
                    vm = "UNKNOWN"
                if vb in {"PASS", "FAIL"} and not _is_v5_or_h2(r["sources"].get(b)):
                    vb = "UNKNOWN"
            if vm in {"PASS", "FAIL"} and vb in {"PASS", "FAIL"}:
                mut += 1
                if vm == "PASS" and vb == "FAIL":
                    wm += 1
                elif vb == "PASS" and vm == "FAIL":
                    wb += 1
        out[b] = {
            "mut": mut,
            "wins": wm,
            "losses": wb,
            "delta_pp": round((wm - wb) / mut * 100, 1) if mut else 0.0,
            "p": _mcnemar_exact_p(wm, wb),
        }
    return out


def main() -> int:
    manifest = json.loads(FROZEN_MANIFEST.read_text(encoding="utf-8"))
    manifest_tasks = {r["task_id"] for r in manifest}
    missing_by_model = _missing_tasks_for_new_models(manifest_tasks)

    # Load all 12 new models' scored rows
    new_rows_by_model: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    for m in NEW_12:
        rp = OUT_12M / m / "final_scores" / f"hardbench_rows_{m}.json"
        if not rp.is_file():
            raise SystemExit(f"Missing scored rows for {m}: {rp}")
        rows_m = json.loads(rp.read_text(encoding="utf-8"))
        new_rows_by_model[m] = {(r["task_id"], r["atom_id"]): r for r in rows_m}

    # Build unified 17-model matrix
    matrix: list[dict[str, Any]] = []
    for row in manifest:
        tid = row["task_id"]
        aid = row["atom_id"]
        verdicts = dict(row["verdicts"])
        sources = {m: list(row["sources"].get(m) or []) for m in BASELINES}
        for m in NEW_12:
            if tid in missing_by_model[m]:
                verdicts[m] = "SKIP_MISSING_TASK"
                sources[m] = []
            else:
                mrow = new_rows_by_model[m][(tid, aid)]
                verdicts[m] = mrow["verdicts"][m]
                sources[m] = list(mrow["sources"].get(m) or [])
        matrix.append(
            {
                "bench_tier": row["bench_tier"],
                "subtier": row.get("subtier", ""),
                "task_id": tid,
                "atom_id": aid,
                "parent_id": row.get("parent_id", ""),
                "bucket": row.get("bucket", ""),
                "is_hidden": bool(row.get("is_hidden", False)),
                "verdicts": verdicts,
                "sources": sources,
            }
        )

    t1 = [r for r in matrix if r["bench_tier"] == "T1_disc_5of5"]
    t12 = [r for r in matrix if r["bench_tier"] in {"T1_disc_5of5", "T2_disc_4of5"}]
    t123 = matrix

    summary = {
        "manifest": str(FROZEN_MANIFEST),
        "total_atoms": len(t123),
        "total_tasks": len(manifest_tasks),
        "tier_counts": {"T1": len(t1), "T1+T2": len(t12), "T1+T2+T3": len(t123)},
        "missing_tasks_skipped": {m: sorted(ts) for m, ts in missing_by_model.items() if ts},
        "apples_to_apples_v5_h2": {
            "T1": _score_models(t1, ALL_17, v5_h2_only=True, sort_by="pass_of_decided_pct"),
            "T1+T2": _score_models(t12, ALL_17, v5_h2_only=True, sort_by="pass_of_decided_pct"),
            "T1+T2+T3": _score_models(t123, ALL_17, v5_h2_only=True, sort_by="pass_of_decided_pct"),
        },
        "new_12_only": {
            "T1": _score_models(t1, NEW_12, v5_h2_only=True, sort_by="pass_of_decided_pct"),
            "T1+T2+T3": _score_models(t123, NEW_12, v5_h2_only=True, sort_by="pass_of_decided_pct"),
        },
        "full_cascade_all_17": {
            "T1": _score_models(t1, ALL_17, v5_h2_only=False, sort_by="pass_of_decided_pct"),
            "T1+T2+T3": _score_models(t123, ALL_17, v5_h2_only=False, sort_by="pass_of_decided_pct"),
        },
        "h2h_new12_vs_baselines_v5_h2_T123": {
            m: _h2h_vs_baselines(t123, m, v5_h2_only=True) for m in NEW_12
        },
        "h2h_new12_vs_baselines_v5_h2_T1": {
            m: _h2h_vs_baselines(t1, m, v5_h2_only=True) for m in NEW_12
        },
    }

    (OUT_12M / "hardbench_17models_matrix.json").write_text(
        json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (OUT_12M / "hardbench_17models_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    lines = [
        "# HardBench-Core 17-Model Unified Leaderboard (5 Frozen Baselines + 12 New Models)",
        "",
        f"- **Frozen Pure-Hard Core Manifest**: `{FROZEN_MANIFEST.name}` (**{len(t123)}** atoms across **{len(manifest_tasks)}** tasks; `T1={len(t1)}`, `T2={len(t12)-len(t1)}`, `T3={len(t123)-len(t12)}`; zero all-5-PASS, zero Feishu, zero conflict).",
        "- **Evaluation Protocol**: All 12 new models evaluated 100% automatically on `Route A v5.2 -> Hybrid v2` (`--skip-stage3`).",
        "- **Missing-Task Handling**: Skipped cleanly (`SKIP_MISSING_TASK`, excluded from `Active N` and `Pass / Decided %`, never penalized as `FAIL`):",
        f"  - `glm53flash`: skipped 4 missing tasks (`{', '.join(sorted(missing_by_model['glm53flash']))}`)",
        f"  - `kimik3.1pro`: skipped 2 missing tasks (`{', '.join(sorted(missing_by_model['kimik3.1pro']))}`)",
        "- **Apples-to-Apples Parity**: Section 1 masks Stage 3 (`legacy`) verdicts on the 5 baseline models so all 17 models are compared strictly on the identical **`Route A v5 + Hybrid v2`** cascade.",
        "",
        "## 1. Apples-to-Apples 17-Model Leaderboard (`Route A v5 + Hybrid v2` Only — Identical Evaluator Stack)",
        "",
        f"### 1A. Gold T1 Core (`N = {len(t1)}`, 53 Tasks) — Ranked by `Pass / Decided %`",
        "",
        "| Rank | Model | Cohort | Active N | PASS | FAIL | UNK | Decided % (Active) | **Pass / Decided %** | Strict Pass % (Active) | v5 / H2 |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for rk, r in enumerate(summary["apples_to_apples_v5_h2"]["T1"], 1):
        tag = "Baseline" if r["group"] == "baseline_5" else "New"
        lines.append(
            f"| {rk} | **{r['model']}** | {tag} | {r['active_n']} | {r['PASS']} | {r['FAIL']} | {r['UNKNOWN']} | "
            f"{r['decided_pct_active']:.1f}% | **{r['pass_of_decided_pct']:.1f}%** | {r['strict_pass_active_pct']:.1f}% | "
            f"{r['v5_decided']}/{r['hybrid_v2_decided']} |"
        )

    lines += [
        "",
        f"### 1B. Full Pure-Hard Core `T1+T2+T3` (`N = {len(t123)}`, 61 Tasks) — Ranked by `Pass / Decided %`",
        "",
        "| Rank | Model | Cohort | Active N | PASS | FAIL | UNK | Decided % (Active) | **Pass / Decided %** | Strict Pass % (Active) | v5 / H2 |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for rk, r in enumerate(summary["apples_to_apples_v5_h2"]["T1+T2+T3"], 1):
        tag = "Baseline" if r["group"] == "baseline_5" else "New"
        lines.append(
            f"| {rk} | **{r['model']}** | {tag} | {r['active_n']} | {r['PASS']} | {r['FAIL']} | {r['UNKNOWN']} | "
            f"{r['decided_pct_active']:.1f}% | **{r['pass_of_decided_pct']:.1f}%** | {r['strict_pass_active_pct']:.1f}% | "
            f"{r['v5_decided']}/{r['hybrid_v2_decided']} |"
        )

    lines += [
        "",
        "## 2. Pairwise Mutually-Decided H2H: 12 New Models vs 5 Baselines (`Route A v5 + Hybrid v2` Only, `T1+T2+T3`)",
        "",
        "| New Model | vs `opus5.5` (N, W-L, Δpp, p) | vs `gpt6astra` (N, W-L, Δpp, p) | vs `gpt5.6` (N, W-L, Δpp, p) | vs `opus5` (N, W-L, Δpp, p) | vs `kimik3` (N, W-L, Δpp, p) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    # Order new 12 by T1+T2+T3 Pass / Decided %
    new12_order = [r["model"] for r in summary["new_12_only"]["T1+T2+T3"]]
    for m in new12_order:
        h = summary["h2h_new12_vs_baselines_v5_h2_T123"][m]
        cols = [
            f"{h[b]['mut']}, {h[b]['wins']}-{h[b]['losses']} (`{h[b]['delta_pp']:+.1f}pp`, {_fmt_p(h[b]['p'])})"
            for b in BASELINES
        ]
        lines.append(f"| **{m}** | " + " | ".join(cols) + " |")

    lines += [
        "",
        "## 3. Reference: 17-Model Full Cascade (5 Baselines Include Stage 3 Legacy; 12 New Models `v5.2 + H2` Only)",
        "",
        f"### 3A. Gold T1 (`N = {len(t1)}`) — Full Cascade",
        "",
        "| Rank | Model | Cohort | Active N | PASS | FAIL | UNK | Decided % (Active) | **Pass / Decided %** | Strict Pass % (Active) | v5 / H2 / Leg |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for rk, r in enumerate(summary["full_cascade_all_17"]["T1"], 1):
        tag = "Baseline" if r["group"] == "baseline_5" else "New"
        lines.append(
            f"| {rk} | **{r['model']}** | {tag} | {r['active_n']} | {r['PASS']} | {r['FAIL']} | {r['UNKNOWN']} | "
            f"{r['decided_pct_active']:.1f}% | **{r['pass_of_decided_pct']:.1f}%** | {r['strict_pass_active_pct']:.1f}% | "
            f"{r['v5_decided']}/{r['hybrid_v2_decided']}/{r['legacy_decided']} |"
        )

    rep_path = OUT_12M / "HARDBENCH_17MODELS_LEADERBOARD.md"
    rep_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {rep_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
