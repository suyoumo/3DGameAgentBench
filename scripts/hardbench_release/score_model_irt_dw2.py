#!/usr/bin/env python3
"""Standalone reproducible scorer for `hardbench_frozen_AG_V2_H4_IRT_DW2.json`.

Scores any model (historical 17 models or any future model #18+) strictly from the
frozen `frozen_irt_beta` and `frozen_scheme_weight` fields by solving a 1D Newton
optimization for `theta_m` with `reg = 0.50` (zero drift on historical models).
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
from typing import Any

DEFAULT_MANIFEST = Path(
    os.environ.get("HARDBENCH_FROZEN_IRT_DW2", "./eval_results_12models/hardbench_frozen_AG_V2_H4_IRT_DW2.json")
)


def sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def solve_1d_theta(verdicts: list[str], betas: list[float], reg: float = 0.50) -> float:
    t = 0.0
    for _ in range(60):
        g = -reg * t
        h = reg
        for st, b in zip(verdicts, betas):
            if st in {"PASS", "FAIL"}:
                y = 1.0 if st == "PASS" else 0.0
                p = sigmoid(t - b)
                g += y - p
                h += max(1e-6, p * (1.0 - p))
        t += g / h
    return t


def score_from_frozen(rows: list[dict[str, Any]], model_verdicts: list[str], reg: float = 0.50) -> dict[str, float]:
    betas = [float(r["frozen_irt_beta"]) for r in rows]
    ws = [float(r["frozen_scheme_weight"]) for r in rows]
    theta = solve_1d_theta(model_verdicts, betas, reg=reg)
    wp_irt = wa_irt = wp_raw = wd_raw = 0.0
    dec = act = 0
    for r, st, b, w in zip(rows, model_verdicts, betas, ws):
        if st == "SKIP_MISSING_TASK":
            continue
        act += 1
        wa_irt += w
        if st == "PASS":
            dec += 1
            wp_raw += w
            wd_raw += w
            wp_irt += w
        elif st == "FAIL":
            dec += 1
            wd_raw += w
        else:
            if not r.get("zero_unk_imputation"):
                wp_irt += w * sigmoid(theta - b)
    return {
        "theta": theta,
        "decided_pct": dec / act * 100.0 if act else 0.0,
        "irt_dw2_pct": wp_irt / wa_irt * 100.0 if wa_irt else 0.0,
        "raw_dw2_pct": wp_raw / wd_raw * 100.0 if wd_raw else 0.0,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    args = ap.parse_args()

    rows = json.loads(args.manifest.read_text(encoding="utf-8"))
    models = sorted(rows[0]["verdicts_17m_v5_h2"].keys())
    reg = float(rows[0].get("irt_calibration_reg", 0.50))

    res = []
    for m in models:
        vm = [r["verdicts_17m_v5_h2"][m] for r in rows]
        s = score_from_frozen(rows, vm, reg=reg)
        res.append((m, s))
    res.sort(key=lambda kv: -kv[1]["irt_dw2_pct"])

    print(f"Verified standalone 1D-theta scoring on {args.manifest.name} (N={len(rows)}, reg={reg}):")
    for rk, (m, s) in enumerate(res, 1):
        print(
            f"  {rk:2d}. {m:22s} | theta={s['theta']:+.3f} | Dec={s['decided_pct']:5.1f}% | "
            f"IRT-DW2={s['irt_dw2_pct']:5.1f}% | Raw-DW2={s['raw_dw2_pct']:5.1f}%"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
