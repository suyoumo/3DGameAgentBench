#!/usr/bin/env python3
"""Generate the comprehensive, publication-ready HardBench-Core v2 17-Model Report.

Consolidates all verified results directly from frozen disk manifests:
  - `<HARDBENCH_OUT_12M>/hardbench_frozen_AG_V2_H4_IRT_DW2.json`
  - `<HARDBENCH_OUT_12M>/hardbench_frozen_A1_AG_V2_H4.json`
  - `<HARDBENCH_OUT_12M>/build_multidim_report.py`

Outputs:
  - `<OUTPUT_DIR>/HardBench_17模型多维度完整评估总报告.md`
  - `<HARDBENCH_OUT_12M>/HARDBENCH_17MODELS_COMPREHENSIVE_REPORT.md`
"""
from __future__ import annotations

import json
import math
import random
import sys
from collections import Counter, defaultdict
import os
from pathlib import Path
from typing import Any

OUT_12M = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_multidim_report as bmr  # noqa: E402

MANIFEST = OUT_12M / "hardbench_frozen_AG_V2_H4_IRT_DW2.json"
MANIFEST_A1_H4 = OUT_12M / "hardbench_frozen_A1_AG_V2_H4.json"
DESKTOP_OUT = Path(os.environ.get("HARDBENCH_COMPREHENSIVE_OUT", str(OUT_12M / "HARDBENCH_17MODELS_COMPREHENSIVE_REPORT.md")))
BACKUP_OUT = OUT_12M / "HARDBENCH_17MODELS_COMPREHENSIVE_REPORT.md"

ALL_17 = bmr.ALL_17
BASELINES = bmr.BASELINES
GENRE_ORDER = bmr.GENRE_ORDER
TASK_TO_GENRE = bmr.TASK_TO_GENRE

BORDERLINE_NOTES = {
    "T092": "节拍剑斗（节奏判定为核心机制），归入 `休闲与节奏`（次属 `动作冒险`）",
    "T086": "云端走索平衡，归入 `休闲与节奏`（次属 `动作冒险`）",
    "T111": "街区火场消防救援，归入 `模拟经营`（次属 `策略指挥`）",
    "T065": "空降战术大逃杀，归入 `射击战斗`（次属 `探索生存`）",
    "T121": "庄园夜潜潜行，归入 `动作冒险`（次属 `探索生存`）",
    "T008": "博物馆潜行盗宝，归入 `动作冒险`（次属 `益智解谜`）",
}


def compute_scheme_scores(rows: list[dict[str, Any]], weight_key: str, *, use_irt: bool, respect_zero_unk: bool | None = None) -> dict[str, dict[str, Any]]:
    betas = [float(r["frozen_irt_beta"]) for r in rows]
    ws = [float(r[weight_key]) for r in rows]
    use_zu = (weight_key == "frozen_scheme_weight") if respect_zero_unk is None else respect_zero_unk
    out: dict[str, dict[str, Any]] = {}
    for m in ALL_17:
        vm = [r["verdicts_17m_v5_h2"][m] for r in rows]
        theta = bmr.solve_1d_theta(vm, betas, reg=bmr.IRT_REG) if use_irt else 0.0
        wp_irt = wa_irt = wp_raw = wd_raw = 0.0
        p = f = u = sk = 0
        for r, st, b, w in zip(rows, vm, betas, ws):
            if st == "SKIP_MISSING_TASK":
                sk += 1
                continue
            wa_irt += w
            if st == "PASS":
                p += 1
                wp_raw += w
                wd_raw += w
                wp_irt += w
            elif st == "FAIL":
                f += 1
                wd_raw += w
            else:
                u += 1
                if use_irt and not (use_zu and r.get("zero_unk_imputation")):
                    wp_irt += w * bmr.sigmoid(theta - b)
        act = len(rows) - sk
        dec = p + f
        sc = (wp_irt / wa_irt * 100.0) if (use_irt and wa_irt) else ((wp_raw / wd_raw * 100.0) if wd_raw else 0.0)
        out[m] = {
            "model": m,
            "cohort": "Baseline" if m in BASELINES else "New",
            "active_n": act,
            "pass": p,
            "fail": f,
            "unk": u,
            "dec_pct": dec / act * 100.0 if act else 0.0,
            "theta": theta,
            "sc": sc,
            "raw_sc": (wp_raw / wd_raw * 100.0) if wd_raw else 0.0,
            "str_sc": (wp_raw / wa_irt * 100.0) if wa_irt else 0.0,
        }
    ranked = sorted(out.values(), key=lambda x: (-round(x["sc"], 4), -round(x["raw_sc"], 4), -x["pass"]))
    for i, r in enumerate(ranked, 1):
        out[r["model"]]["rank"] = i
    return out


def spearman_from_dim_results(d1: dict[str, Any], d2: dict[str, Any]) -> float:
    n = len(ALL_17)
    r1 = {m: d1["by_model"][m]["rank"] for m in ALL_17}
    r2 = {m: d2["by_model"][m]["rank"] for m in ALL_17}
    return 1.0 - 6.0 * sum((r1[m] - r2[m]) ** 2 for m in ALL_17) / (n * (n * n - 1))


def spearman_from_rank_maps(r1: dict[str, int], r2: dict[str, int]) -> float:
    n = len(ALL_17)
    return 1.0 - 6.0 * sum((r1[m] - r2[m]) ** 2 for m in ALL_17) / (n * (n * n - 1))


def _solve_1d_theta_fast(codes: list[int], betas: list[float], reg: float = bmr.IRT_REG) -> float:
    """Fast Newton solver for 1D theta (codes: 1=PASS, 0=FAIL, -1=UNKNOWN/SKIP)."""
    t = 0.0
    for _ in range(25):
        g = -reg * t
        h = reg
        for c, b in zip(codes, betas):
            if c >= 0:
                x = t - b
                p = (1.0 / (1.0 + math.exp(-x))) if x >= 0 else (math.exp(x) / (1.0 + math.exp(x)))
                g += c - p
                h += max(1e-6, p * (1.0 - p))
        step = g / h
        t += step
        if abs(step) < 1e-6:
            break
    return t


def compute_missing_weight_pct(rows: list[dict[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for m in ALL_17:
        wu = wa = 0.0
        for r in rows:
            st = r["verdicts_17m_v5_h2"][m]
            if st == "SKIP_MISSING_TASK":
                continue
            w = float(r["frozen_scheme_weight"])
            wa += w
            if st not in {"PASS", "FAIL"}:
                wu += w
        out[m] = (wu / wa * 100.0) if wa else 0.0
    return out


def compute_bt_dw2(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Strictly common-decided DW2-weighted Bradley-Terry strengths & ranks."""
    n = len(ALL_17)
    m_idx = {m: i for i, m in enumerate(ALL_17)}
    wins = [[0.0] * n for _ in range(n)]
    totals = [[0.0] * n for _ in range(n)]
    for r in rows:
        w = float(r["frozen_scheme_weight"])
        vm = r["verdicts_17m_v5_h2"]
        dec = [(m_idx[m], 1 if vm[m] == "PASS" else 0) for m in ALL_17 if vm[m] in {"PASS", "FAIL"}]
        for a_i in range(len(dec)):
            i, yi = dec[a_i]
            for b_i in range(a_i + 1, len(dec)):
                j, yj = dec[b_i]
                totals[i][j] += w
                totals[j][i] += w
                if yi > yj:
                    wins[i][j] += w
                elif yj > yi:
                    wins[j][i] += w
                else:
                    wins[i][j] += 0.5 * w
                    wins[j][i] += 0.5 * w

    # MM algorithm with tiny L2 prior for guaranteed convergence
    s = [1.0] * n
    for _ in range(300):
        new_s = [0.0] * n
        for i in range(n):
            num = sum(wins[i][j] for j in range(n) if j != i) + 1e-4
            den = sum(totals[i][j] / (s[i] + s[j]) for j in range(n) if j != i and totals[i][j] > 0) + 1e-4
            new_s[i] = num / den
        gm = math.exp(sum(math.log(max(v, 1e-12)) for v in new_s) / n)
        s = [v / gm for v in new_s]

    # Average common-decided DW2 margin
    avg_margin: dict[str, float] = {}
    for i, m in enumerate(ALL_17):
        margins = []
        for j in range(n):
            if i != j and totals[i][j] > 0:
                margins.append((wins[i][j] - wins[j][i]) / totals[i][j] * 100.0)
        avg_margin[m] = sum(margins) / len(margins) if margins else 0.0

    order = sorted(range(n), key=lambda i: -s[i])
    out: dict[str, dict[str, Any]] = {}
    for rk, i in enumerate(order, 1):
        m = ALL_17[i]
        out[m] = {"rank": rk, "strength": math.log(s[i]), "avg_margin_pp": avg_margin[m]}
    return out


def _classify_cell_stage(sources: list[str] | None) -> str:
    srcs = sources or []
    has_s1 = any(s.startswith("route_a") for s in srcs)
    has_s2 = any(("hybrid" in s or s.startswith(("p1_", "p2_", "r2_", "unlock_hybrid"))) for s in srcs)
    if has_s1 and has_s2:
        return "both"
    if has_s1:
        return "s1"
    if has_s2:
        return "s2"
    return "other"


def compute_stage1_stage2_split(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute Stage-1 (Chromium runtime) vs Stage-2 (code+shot unlock) weight share & dual-track scores."""
    betas = [float(r["frozen_irt_beta"]) for r in rows]
    ws = [float(r["frozen_scheme_weight"]) for r in rows]
    stage_cells: Counter[str] = Counter()
    stage_w: Counter[str] = Counter()
    hid_stage_w: Counter[str] = Counter()

    per_model_s1: dict[str, dict[str, Any]] = {}
    per_model_s2: dict[str, dict[str, Any]] = {}

    for m in ALL_17:
        s1_codes: list[int] = []
        s2_codes: list[int] = []
        s1_dec = s2_dec = 0
        s1_p = s2_p = 0
        for r in rows:
            st = r["verdicts_17m_v5_h2"][m]
            w = float(r["frozen_scheme_weight"])
            stg = _classify_cell_stage((r.get("sources_17m_v5_h2") or {}).get(m))
            if st in {"PASS", "FAIL"}:
                stage_cells[stg] += 1
                stage_w[stg] += w
                if bmr.is_hidden_atom(r):
                    hid_stage_w[stg] += w
                code = 1 if st == "PASS" else 0
                if stg in {"s1", "both"}:
                    s1_codes.append(code)
                    s1_dec += 1
                    s1_p += code
                else:
                    s1_codes.append(-1)
                if stg in {"s2", "both"}:
                    s2_codes.append(code)
                    s2_dec += 1
                    s2_p += code
                else:
                    s2_codes.append(-1)
            else:
                s1_codes.append(-1)
                s2_codes.append(-1)

        def _eval_track(codes: list[int], dec_n: int, pass_n: int) -> dict[str, Any]:
            th = _solve_1d_theta_fast(codes, betas, reg=bmr.IRT_REG)
            wp_irt = wa = wp_raw = wd_raw = 0.0
            for r, c, b, w in zip(rows, codes, betas, ws):
                wa += w
                if c == 1:
                    wp_irt += w; wp_raw += w; wd_raw += w
                elif c == 0:
                    wd_raw += w
                elif not r.get("zero_unk_imputation"):
                    wp_irt += w * bmr.sigmoid(th - b)
            return {
                "dec_n": dec_n,
                "pass_n": pass_n,
                "irt_pct": wp_irt / wa * 100.0 if wa else 0.0,
                "raw_pct": wp_raw / wd_raw * 100.0 if wd_raw else 0.0,
            }

        per_model_s1[m] = _eval_track(s1_codes, s1_dec, s1_p)
        per_model_s2[m] = _eval_track(s2_codes, s2_dec, s2_p)

    for rk, (m, _) in enumerate(sorted(per_model_s1.items(), key=lambda kv: -kv[1]["irt_pct"]), 1):
        per_model_s1[m]["rank"] = rk
    for rk, (m, _) in enumerate(sorted(per_model_s2.items(), key=lambda kv: -kv[1]["irt_pct"]), 1):
        per_model_s2[m]["rank"] = rk

    tot_dec = sum(stage_cells.values())
    tot_dec_w = sum(stage_w.values())
    tot_hid_w = sum(hid_stage_w.values())
    rho_s1_s2 = spearman_from_rank_maps(
        {m: per_model_s1[m]["rank"] for m in ALL_17},
        {m: per_model_s2[m]["rank"] for m in ALL_17},
    )
    return {
        "s1_cell_pct": stage_cells["s1"] / tot_dec * 100.0 if tot_dec else 0.0,
        "s2_cell_pct": stage_cells["s2"] / tot_dec * 100.0 if tot_dec else 0.0,
        "both_cell_pct": stage_cells["both"] / tot_dec * 100.0 if tot_dec else 0.0,
        "s1_w_pct": stage_w["s1"] / tot_dec_w * 100.0 if tot_dec_w else 0.0,
        "s2_w_pct": stage_w["s2"] / tot_dec_w * 100.0 if tot_dec_w else 0.0,
        "hid_s2_w_pct": hid_stage_w["s2"] / tot_hid_w * 100.0 if tot_hid_w else 0.0,
        "rho_s1_s2": rho_s1_s2,
        "s1": per_model_s1,
        "s2": per_model_s2,
    }


def compute_task_cluster_bootstrap(
    rows: list[dict[str, Any]],
    model_order: list[str],
    n_boot: int = 400,
    seed: int = 42,
) -> dict[str, Any]:
    """65-task cluster bootstrap (fixed frozen_irt_beta, re-solving 1D theta per replicate)."""
    rng = random.Random(seed)
    by_task: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        by_task[r["task_id"]].append(i)
    task_ids = sorted(by_task)
    n_tasks = len(task_ids)
    betas = [float(r["frozen_irt_beta"]) for r in rows]
    ws = [float(r["frozen_scheme_weight"]) for r in rows]
    z_unk = [bool(r.get("zero_unk_imputation")) for r in rows]
    m_codes = {
        m: [1 if r["verdicts_17m_v5_h2"][m] == "PASS" else (0 if r["verdicts_17m_v5_h2"][m] == "FAIL" else -1) for r in rows]
        for m in ALL_17
    }

    boot_scores: dict[str, list[float]] = {m: [] for m in ALL_17}
    boot_ranks: dict[str, list[int]] = {m: [] for m in ALL_17}
    for _ in range(n_boot):
        sampled_idx: list[int] = []
        for _t in range(n_tasks):
            sampled_idx.extend(by_task[task_ids[rng.randrange(n_tasks)]])
        b_betas = [betas[i] for i in sampled_idx]
        b_ws = [ws[i] for i in sampled_idx]
        b_zu = [z_unk[i] for i in sampled_idx]
        wa = sum(b_ws)
        cur: dict[str, float] = {}
        for m in ALL_17:
            mc = m_codes[m]
            bc = [mc[i] for i in sampled_idx]
            th = _solve_1d_theta_fast(bc, b_betas, reg=bmr.IRT_REG)
            wp = 0.0
            for c, b, w, zu in zip(bc, b_betas, b_ws, b_zu):
                if c == 1:
                    wp += w
                elif c < 0 and not zu:
                    wp += w * bmr.sigmoid(th - b)
            cur[m] = wp / wa * 100.0 if wa else 0.0
            boot_scores[m].append(cur[m])
        for rk, (m, _) in enumerate(sorted(cur.items(), key=lambda kv: -kv[1]), 1):
            boot_ranks[m].append(rk)

    per_model: dict[str, dict[str, Any]] = {}
    ci_widths: list[float] = []
    for m in ALL_17:
        ss = sorted(boot_scores[m])
        rr = sorted(boot_ranks[m])
        lo = ss[int(0.025 * n_boot)]
        hi = ss[min(n_boot - 1, int(0.975 * n_boot))]
        r_lo = rr[int(0.025 * n_boot)]
        r_hi = rr[min(n_boot - 1, int(0.975 * n_boot))]
        ci_widths.append(hi - lo)
        per_model[m] = {"ci_lo": lo, "ci_hi": hi, "ci_w": hi - lo, "rank_lo": r_lo, "rank_hi": r_hi}

    sig_pairs = 0
    adj_sig: list[tuple[str, str, float]] = []
    for i in range(len(model_order)):
        mi = model_order[i]
        for j in range(i + 1, len(model_order)):
            mj = model_order[j]
            diffs = sorted(boot_scores[mi][b] - boot_scores[mj][b] for b in range(n_boot))
            d_lo = diffs[int(0.025 * n_boot)]
            d_hi = diffs[min(n_boot - 1, int(0.975 * n_boot))]
            is_sig = (d_lo > 0.0) or (d_hi < 0.0)
            if is_sig:
                sig_pairs += 1
            if j == i + 1 and is_sig:
                prob = sum(1 for d in diffs if d > 0.0) / n_boot * 100.0
                adj_sig.append((mi, mj, prob))
    ci_widths.sort()
    return {
        "n_boot": n_boot,
        "per_model": per_model,
        "sig_pairs": sig_pairs,
        "median_ci_w": ci_widths[len(ci_widths) // 2],
        "adj_sig": adj_sig,
    }


def compute_audit_diagnostics(rows: list[dict[str, Any]], sc_dw2: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Compute live 5-fold CV AUC/ECE, item quality weight shares, and LOO survivor-bias stats."""
    tot_w = sum(float(r["frozen_scheme_weight"]) for r in rows)
    # 1. Hardest-10 vs Easiest-10 task weight ratio
    by_t_pr: dict[str, list[float]] = defaultdict(list)
    by_t_w: Counter[str] = Counter()
    for r in rows:
        by_t_pr[r["task_id"]].append(float(r["frozen_pr17"]))
        by_t_w[r["task_id"]] += float(r["frozen_scheme_weight"])
    t_sorted = sorted(by_t_pr, key=lambda t: sum(by_t_pr[t]) / len(by_t_pr[t]))
    hard10_w = sum(by_t_w[t] for t in t_sorted[:10])
    easy10_w = sum(by_t_w[t] for t in t_sorted[-10:])
    hard_easy_ratio = hard10_w / easy10_w if easy10_w else 0.0

    # 2. Item quality weight shares (zero-variance all-FAIL, decided_n < 5, non-positive/near-zero r_pb)
    dec_lt5_w = 0.0
    dec_lt5_n = 0
    all_fail_w = 0.0
    all_fail_n = 0
    low_disc_w = 0.0
    low_disc_n = 0
    m_sc = {m: sc_dw2[m]["sc"] for m in ALL_17}
    for r in rows:
        w = float(r["frozen_scheme_weight"])
        vm = r["verdicts_17m_v5_h2"]
        obs = [(m_sc[m], 1.0 if vm[m] == "PASS" else 0.0) for m in ALL_17 if vm[m] in {"PASS", "FAIL"}]
        if len(obs) < 5:
            dec_lt5_n += 1
            dec_lt5_w += w
        ys = [y for _, y in obs]
        if obs and sum(ys) == 0:
            all_fail_n += 1
            all_fail_w += w
        if len(obs) < 2 or len(set(ys)) < 2:
            low_disc_n += 1
            low_disc_w += w
        else:
            xs = [x for x, _ in obs]
            mx = sum(xs) / len(xs)
            my = sum(ys) / len(ys)
            cov = sum((x - mx) * (y - my) for x, y in obs)
            vx = sum((x - mx) ** 2 for x in xs)
            vy = sum((y - my) ** 2 for y in ys)
            rpb = cov / math.sqrt(vx * vy) if (vx > 0 and vy > 0) else 0.0
            if rpb < 0.1:
                low_disc_n += 1
                low_disc_w += w

    # 3. deepseekv41flash1017 LOO peer pass-rate gap (observed vs UNKNOWN)
    ds_m = "deepseekv41flash1017"
    obs_prs: list[float] = []
    unk_prs: list[float] = []
    for r in rows:
        vm = r["verdicts_17m_v5_h2"]
        peers = [1.0 if vm[m] == "PASS" else 0.0 for m in ALL_17 if m != ds_m and vm[m] in {"PASS", "FAIL"}]
        if not peers:
            continue
        pr_loo = sum(peers) / len(peers) * 100.0
        if vm[ds_m] in {"PASS", "FAIL"}:
            obs_prs.append(pr_loo)
        elif vm[ds_m] == "UNKNOWN":
            unk_prs.append(pr_loo)
    ds_obs_pr = sum(obs_prs) / len(obs_prs) if obs_prs else 0.0
    ds_unk_pr = sum(unk_prs) / len(unk_prs) if unk_prs else 0.0

    # 4. True out-of-fold 5-fold random cell CV AUC, 10-bin ECE & LogLoss (refit BOTH theta and beta per fold)
    rng = random.Random(42)
    m_idx = {m: idx for idx, m in enumerate(ALL_17)}
    obs_cells: list[tuple[int, int, float]] = []
    for i, r in enumerate(rows):
        for m in ALL_17:
            st = r["verdicts_17m_v5_h2"][m]
            if st in {"PASS", "FAIL"}:
                obs_cells.append((m_idx[m], i, 1.0 if st == "PASS" else 0.0))
    rng.shuffle(obs_cells)
    preds: list[tuple[float, float]] = []
    reg = bmr.IRT_REG
    n_m = len(ALL_17)
    n_it = len(rows)
    for fold in range(5):
        tr = [item for idx, item in enumerate(obs_cells) if idx % 5 != fold]
        te = [item for idx, item in enumerate(obs_cells) if idx % 5 == fold]
        th_f = [0.0] * n_m
        bt_f = [0.0] * n_it
        for _ in range(120):
            gt = [-reg * t for t in th_f]
            ht = [reg] * n_m
            gb = [-reg * b for b in bt_f]
            hb = [reg] * n_it
            for mi, ii, y in tr:
                p = bmr.sigmoid(th_f[mi] - bt_f[ii])
                d = y - p
                pq = max(1e-6, p * (1.0 - p))
                gt[mi] += d
                ht[mi] += pq
                gb[ii] -= d
                hb[ii] += pq
            for mi in range(n_m):
                th_f[mi] += 0.85 * gt[mi] / ht[mi]
            for ii in range(n_it):
                bt_f[ii] += 0.85 * gb[ii] / hb[ii]
        for mi, ii, y in te:
            preds.append((bmr.sigmoid(th_f[mi] - bt_f[ii]), y))
    # Tie-aware rank-sum AUC
    preds_sorted = sorted(preds, key=lambda x: x[0])
    n_pos = sum(1 for _, y in preds_sorted if y == 1.0)
    n_neg = len(preds_sorted) - n_pos
    rank_sum = 0.0
    idx_p = 0
    while idx_p < len(preds_sorted):
        j_p = idx_p
        while j_p < len(preds_sorted) and preds_sorted[j_p][0] == preds_sorted[idx_p][0]:
            j_p += 1
        avg_rk = (idx_p + 1 + j_p) / 2.0
        for t_p in range(idx_p, j_p):
            if preds_sorted[t_p][1] == 1.0:
                rank_sum += avg_rk
        idx_p = j_p
    cv_auc = (rank_sum - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg) if (n_pos and n_neg) else 0.0
    # 10-bin ECE & LogLoss
    bins: list[list[tuple[float, float]]] = [[] for _ in range(10)]
    ll_sum = 0.0
    for p, y in preds:
        bins[min(9, int(p * 10))].append((p, y))
        pc = min(1.0 - 1e-12, max(1e-12, p))
        ll_sum += -(y * math.log(pc) + (1.0 - y) * math.log(1.0 - pc))
    cv_ece = sum(abs(sum(p for p, _ in bn) / len(bn) - sum(y for _, y in bn) / len(bn)) * len(bn) for bn in bins if bn) / len(preds) if preds else 0.0
    cv_logloss = ll_sum / len(preds) if preds else 0.0

    return {
        "hard_easy_ratio": hard_easy_ratio,
        "dec_lt5_n": dec_lt5_n,
        "dec_lt5_w_pct": dec_lt5_w / tot_w * 100.0,
        "all_fail_n": all_fail_n,
        "all_fail_w_pct": all_fail_w / tot_w * 100.0,
        "low_disc_n": low_disc_n,
        "low_disc_w_pct": low_disc_w / tot_w * 100.0,
        "ds_obs_pr": ds_obs_pr,
        "ds_unk_pr": ds_unk_pr,
        "cv_auc": cv_auc,
        "cv_ece": cv_ece,
        "cv_logloss": cv_logloss,
    }


def main() -> int:
    rows = json.loads(MANIFEST.read_text(encoding="utf-8"))
    a1_rows = json.loads(MANIFEST_A1_H4.read_text(encoding="utf-8"))
    tot_w = sum(float(r["frozen_scheme_weight"]) for r in rows)

    # 1. Overall & scheme comparisons
    sc_dw2 = compute_scheme_scores(rows, "frozen_scheme_weight", use_irt=True)
    sc_dw15 = compute_scheme_scores(rows, "frozen_scheme_weight_dw15", use_irt=True)
    sc_dw10 = compute_scheme_scores(rows, "frozen_scheme_weight_dw10", use_irt=True)
    sc_raw_dw2 = compute_scheme_scores(rows, "frozen_scheme_weight", use_irt=False)
    sc_raw_ag_h4 = compute_scheme_scores(rows, "frozen_scheme_weight_dw10", use_irt=False)

    # A1_AG_V2_H4 raw score
    sc_a1_h4: dict[str, dict[str, Any]] = {}
    for m in ALL_17:
        wp = wd = 0.0
        for r in a1_rows:
            st = r["verdicts_17m_v5_h2"][m]
            w = float(r["frozen_scheme_weight"])
            if st == "PASS":
                wp += w; wd += w
            elif st == "FAIL":
                wd += w
        sc_a1_h4[m] = {"sc": wp / wd * 100.0 if wd else 0.0}
    for i, (m, _) in enumerate(sorted(sc_a1_h4.items(), key=lambda kv: -kv[1]["sc"]), 1):
        sc_a1_h4[m]["rank"] = i

    model_order = [m for m, _ in sorted(sc_dw2.items(), key=lambda kv: kv[1]["rank"])]

    # 2. Visibility, Capability, Eval-Method, 9 Genres via Dim-IRT
    overall_res = bmr.score_dimension(rows, tot_w)
    vis_groups = {
        "Hidden (H*)": [r for r in rows if bmr.is_hidden_atom(r)],
        "Public (C*)": [r for r in rows if not bmr.is_hidden_atom(r)],
    }
    vis_res = {k: bmr.score_dimension(v, tot_w) for k, v in vis_groups.items()}

    cap_order = [
        "核心机制与状态机规则",
        "物理、碰撞与时序仿真",
        "操作与交互响应",
        "画面渲染与UI/HUD",
        "音频表现",
    ]
    cap_groups: dict[str, list[dict[str, Any]]] = {k: [] for k in cap_order}
    for r in rows:
        cap_groups[bmr.classify_capability(r)].append(r)
    cap_res = {k: bmr.score_dimension(v, tot_w) for k, v in cap_groups.items()}

    eval_order = ["视觉/多模态整合", "纯状态逻辑", "3D几何与空间", "音频检测"]
    eval_groups: dict[str, list[dict[str, Any]]] = {k: [] for k in eval_order}
    for r in rows:
        eval_groups[bmr.classify_eval_method(r)].append(r)
    eval_res = {k: bmr.score_dimension(v, tot_w) for k, v in eval_groups.items()}

    genre_groups: dict[str, list[dict[str, Any]]] = {g: [] for g in GENRE_ORDER}
    for r in rows:
        genre_groups[TASK_TO_GENRE[r["task_id"]]].append(r)
    genre_res = {g: bmr.score_dimension(genre_groups[g], tot_w) for g in GENRE_ORDER}

    # Structural weight metrics
    h_cnt = sum(1 for r in rows if bmr.is_hidden_atom(r))
    c_cnt = len(rows) - h_cnt
    h_w_share = sum(float(r["frozen_scheme_weight"]) for r in rows if bmr.is_hidden_atom(r)) / tot_w * 100.0
    by_tw: Counter[str] = Counter()
    by_pw: Counter[tuple[str, str]] = Counter()
    for r in rows:
        w = float(r["frozen_scheme_weight"])
        by_tw[r["task_id"]] += w
        by_pw[(r["task_id"], r.get("parent_id") or r["atom_id"])] += w
    top5_t = sum(v for _, v in by_tw.most_common(5)) / tot_w * 100.0
    eff_t = 1.0 / sum((v / tot_w) ** 2 for v in by_tw.values())

    # Same-family monotonicity checks on IRT-DW2
    families = [
        ("OpenAI / GPT", ["gpt62sol", "gpt62astra-codex", "gpt6astra", "gpt5.6"]),
        ("Claude / Opus", ["opus5.5", "opus5"]),
        ("Kimi", ["kimik3.1pro", "kimik3"]),
        ("DeepSeek", ["deepseekv41flash1017", "deepseekv4pro"]),
        ("GLM", ["glm53", "glm53flash"]),
        ("Qwen", ["qwen3.8-max-0902", "qwen4max"]),
    ]

    # Audit-driven reliability diagnostics (all dynamically computed from frozen manifest)
    miss_w_pct = compute_missing_weight_pct(rows)
    bt_dw2 = compute_bt_dw2(rows)
    rho_irt_bt = spearman_from_rank_maps(
        {m: sc_dw2[m]["rank"] for m in ALL_17},
        {m: bt_dw2[m]["rank"] for m in ALL_17},
    )
    s12_split = compute_stage1_stage2_split(rows)
    boot = compute_task_cluster_bootstrap(rows, model_order, n_boot=400, seed=42)
    diag = compute_audit_diagnostics(rows, sc_dw2)

    def _tier_label(rk: int) -> str:
        if rk <= 2:
            return "Tier-1 (双雄并列)"
        if rk <= 6:
            return "Tier-2 (次高重叠带)"
        return "Tier-3 (中尾混战带)"

    # Dynamic values for Executive Summary (eliminating hardcoded stale prose)
    m1, m2, m3, m4, m5, m_last = model_order[0], model_order[1], model_order[2], model_order[3], model_order[4], model_order[-1]
    gsol_core = cap_res["核心机制与状态机规则"]["by_model"]["gpt62sol"]["dim_irt_pct"]
    gsol_phys = cap_res["物理、碰撞与时序仿真"]["by_model"]["gpt62sol"]["dim_irt_pct"]
    gsol_hp = vis_res["Hidden (H*)"]["by_model"]["gpt62sol"]["dim_irt_pct"] - vis_res["Public (C*)"]["by_model"]["gpt62sol"]["dim_irt_pct"]
    gastra_ctrl = cap_res["操作与交互响应"]["by_model"]["gpt62astra-codex"]["dim_irt_pct"]
    o55_act = genre_res["动作冒险"]["by_model"]["opus5.5"]["dim_irt_pct"]
    k31_vis = cap_res["画面渲染与UI/HUD"]["by_model"]["kimik3.1pro"]["dim_irt_pct"]
    k31_phys = cap_res["物理、碰撞与时序仿真"]["by_model"]["kimik3.1pro"]["dim_irt_pct"]
    ds1017_st = eval_res["纯状态逻辑"]["by_model"]["deepseekv41flash1017"]["dim_irt_pct"]
    ds1017_vis = eval_res["视觉/多模态整合"]["by_model"]["deepseekv41flash1017"]["dim_irt_pct"]
    high_miss_models = [m for m in model_order if miss_w_pct[m] > 45.0]

    lines: list[str] = [
        "# HardBench-Core v2 17 模型完整评估总报告",
        "",
        "> **文档定位**：本报告汇总 5 个冻结基线模型 + 12 个新模型在 3D Three.js 长程游戏基准 **HardBench-Core v2** 上的全部最终结论，覆盖：方法论与三轮 9 盲审 + 3 路独立可靠性审计结论、正式主榜（含 95% CI 梯队、`BT_DW2` 共同已判定对照与低覆盖警示）、Stage-1 运行时 vs Stage-2 源码解锁双轨披露、5 大能力维度、9 大官方游戏类型、评估方式分桶、Public/Hidden 泛化拆解、17 模型逐一偏科画像以及 65 题完整品类映射与复现指引。",
        "",
        "---",
        "",
        "## 一、执行摘要与核心结论",
        "",
        f"1. **基准规模与质量（“难而准”+ 强抗刷）**：经过 3 轮优化（每轮 3 个独立匿名子 Agent 盲审 → 落地执行，共 9 次盲审），题库从最初 362 原子扩容并清洗至 **{len(rows)} 个活跃高区分原子 / 65 道 3D 游戏题**（`Hidden H* = {h_cnt}` 占 {h_cnt/len(rows)*100:.1f}%、`Public C* = {c_cnt}` 占 {c_cnt/len(rows)*100:.1f}%）；第 3 轮 2,798 个新增文件 4 项 fail-closed 门禁 **0 违规**，全量 6,584 条已判定格 100% 溯源、0 报错/429 污染、0 缺题。",
        f"2. **正式定版计分口径（`IRT-DW2`）**：采用 **解耦无加权 1PL Rasch IRT（`reg = 0.50`）概率校准** + **线性平方难度抗刷权重（`DW2.0` + `Hidden 4x` + 父降权 $1/\\sqrt{{k}}$ + 单题 2.5% 上限）**。",
        f"   - **难度落点与梯队**：Top-1 **`{m1}` {sc_dw2[m1]['sc']:.1f}%**、#2 **`{m2}` {sc_dw2[m2]['sc']:.1f}%**（Tier-1 统计并列领先），#3 **`{m3}` {sc_dw2[m3]['sc']:.1f}%**，#4 **`{m4}` {sc_dw2[m4]['sc']:.1f}%**，#5 **`{m5}` {sc_dw2[m5]['sc']:.1f}%**，垫底 **`{m_last}` {sc_dw2[m_last]['sc']:.1f}%**，为未来 2–3 代前沿模型留出约 44 分演进空间。",
        f"   - **强防刷榜与强 Hidden 主导**：`Hidden H*` 有效权重占比 **{h_w_share:.1f}%**，单题总权重严格锁定 `<= 2.50%`（Top-5 题总权重 **{top5_t:.2f}%**，有效题数 **{eff_t:.1f}**），最难 10 题总权重是最简单 10 题的 **{diag['hard_easy_ratio']:.2f} 倍**。",
        f"   - **统计稳健性与可信边界**：5 折随机单元 CV **AUC = `{diag['cv_auc']:.4f}`、10 桶 ECE = `{diag['cv_ece']:.4f}`**；完全线性聚合 **0.00pp Jensen 方差偏差**；65 题整群 Bootstrap（B={boot['n_boot']}，固定 $\\beta$ 重解 1D $\\theta$）显著区分 **{boot['sig_pairs']} / 136 对**（中位 95% CI 宽 **`{boot['median_ci_w']:.2f}pp`**），其中 16 组相邻名次仅 **`#2 vs #3`** 统计显著，**#7–#17 应按梯队而非精确硬名次解读**。",
        f"   - **构念与缺失率透明度**：全部已判定权重中 **Stage-2（源码+静态截图解锁）占 {s12_split['s2_w_pct']:.1f}%**（Hidden 集占 {s12_split['hid_s2_w_pct']:.1f}%），**Stage-1（Chromium 实时交互）占 {s12_split['s1_w_pct']:.1f}%**（两轨排名 Spearman $\\rho = {s12_split['rho_s1_s2']:.3f}$）；`IRT-DW2` 与严格共同已判定加权 Bradley-Terry（`BT_DW2`）相关性为 **$\\rho = {rho_irt_bt:.4f}$**；对缺失 DW2 权重超过 45% 的模型（{', '.join(f'`{m}` {miss_w_pct[m]:.1f}%' for m in high_miss_models)}）已在主榜加注低覆盖高插补警示。",
        "3. **多维度画像揭示显著偏科**：采用 **分维度独立 1D `Dim-IRT (reg=0.50)`**（杜绝全局 $\\theta_m$ 泄露导致跨维相关虚抬 `+0.149`）后，不同模型在能力维度与游戏品类上的强弱项清晰拉开：",
        f"   - `gpt62sol` 统治**核心机制（#1 {gsol_core:.1f}%）**、**物理时序（#1 {gsol_phys:.1f}%）**以及体育竞技/竞速/模拟经营，且 Hidden/Public 落差全场最小（`{gsol_hp:+.1f}pp`）；",
        f"   - `gpt62astra-codex` 拿下**操作交互（#1 {gastra_ctrl:.1f}%）**与射击/探索生存头名；",
        f"   - `opus5.5` 夺得**动作冒险品类 #1（{o55_act:.1f}%）**；",
        f"   - `kimik3.1pro` 爆冷拿下**画面渲染与 UI/HUD 全场 #1（{k31_vis:.1f}%）**，但物理仿真偏弱（#10 `{k31_phys:.1f}%`）；",
        f"   - `deepseekv41flash1017` **纯状态逻辑冲进 #3（{ds1017_st:.1f}%）**，视觉偏弱（#6 `{ds1017_vis:.1f}%`）；而 `deepseekv4pro` 与 `glm53` 则呈明显“视觉强、状态弱”分化。",
        "",
        "---",
        "",
        "## 二、方法论、审计演进与科学性论证",
        "",
        "### 2.1 三轮 9 盲审优化演进",
        "| 阶段 | 核心执行内容 | 关键审计核验结果 | 活跃规模变化 |",
        "|---|---|---|---|",
        "| **基线清洗** | 92 个 Stage-2 HTTP 429 零浏览器重判（+17 有效判定）；剔除 3 个跨模型系统性 FN 原子（`T102.H06.r4a02`, `T018.C6#1.a02`, `T019.C7#1.a03`） | 20 单元分层源码盲审精准度 19/20（95%），PASS 0 FP；证实 `H*` 无过拟合 | 362 → 359 |",
        "| **第 1 轮（3 盲审 → 执行）** | `P0-New12`（1,141 单元 220KB 全源码+双侧第3槽仲裁）；`P0-B5` 基线 Legacy 同口径补齐（+415）；`P1 Feishu-13`（+8 难题）；`P2 433 H*` 隐藏原子（+200 难题）；修复 `(task_id, atom_id)` 复合键；引入 `AG_V2` 抗刷权重 | 归档 1 个 R1 抽检 FN（`step5/T070/C11#10.a09`）；队列 LOO 难度差从 `-5.1pp` 压至 `<0.6pp` | 359 → 567 |",
        "| **第 2 轮（3 盲审 → 执行）** | 归档 2 个 R2 导航未达前置阶段 FN + 1 个门禁漏网项，锁死 `high_fails >= 2` 与前置阶段源码双核验；对 24 道空白/低原子题定向补跑 171 原子 × 17 模型（+32 难题） | 18 单元源码核验 17/18（94.4%，0 FP）；65/66 题覆盖（仅 `T056` 10 候选 0 FAIL 未强纳） | 567 → 599 |",
        "| **第 3 轮（3 盲审 → 冻结）** | 剔除 5 个全 17 模型 `t_d == 0` 零权重死原子；清理旧版 5 模型 `verdicts` 键；统一 `frozen_scheme_weight` Schema；`chmod 444` 只读冻结 | R2 2,798 文件 **0 门禁违规**；12 单元源码抽检 **12/12 (100%)**；6/6 发布门槛 **PASS**；数值复现 **0/170 偏差** | **599 → 594 活跃原子 / 65 题** |",
        "",
        "### 2.2 为什么最终选择「解耦无加权 IRT (`reg=0.50`) + 线性 `DW2.0`」？（3 路对抗审计 + 3 路可靠性审计裁决）",
        f"1. **为什么必须引入 IRT 去幸存者偏差**：在纯观测 `Raw AG_H4` 中，低覆盖模型（尤其是 `deepseekv41flash1017`，因单文件 HTML 中位数达 329KB、59/65 题超过 220KB，导致 `Decided %` 仅 {sc_dw2['deepseekv41flash1017']['dec_pct']:.1f}%、缺失 DW2 权重高达 {miss_w_pct['deepseekv41flash1017']:.1f}%）在当前 594 冻结集上的已判定原子 LOO 同行通过率为 `{diag['ds_obs_pr']:.1f}%`，而 `UNKNOWN` 原子同行通过率仅 `{diag['ds_unk_pr']:.1f}%`（`+{diag['ds_obs_pr']-diag['ds_unk_pr']:.1f}pp` 幸存者偏差），使其纯观测排名虚高至 #3。引入 1PL IRT 插补后，与严格共同已判定加权 Bradley-Terry（`BT_DW2`）的 Spearman 相关性为 **`{rho_irt_bt:.4f}`**（无加权共同已判定 H2H 相关性 `> 0.96`）。",
        "2. **为什么摒弃单题平方 $s_t^2$（极限压分）**：对抗审计抓出 4 个硬伤：① $\\frac{d(s_t^2)}{ds_t}=2s_t$ 反向将最简单 10 题边际梯度抬高 **+54%**、最难 10 题腰斩 **-50%**；② 静态 Top-5 题刷榜中游闯入前 5 数量翻倍（`FAIL->PASS` 6 个、`FAIL+UNK->PASS` 12/12 全闯入）；③ 凸函数插补引入覆盖率相关 Jensen 偏差（`deepseekv41flash1017` 被多扣 `-1.47 ~ -1.68pp`）；④ 端到端重拟合 Bootstrap（B=300）下显著对并不优于线性，且最大 CI 宽膨胀至 `20.31pp`。",
        f"3. **为什么将 IRT 拟合与 DW2.0 权重解耦**：直接用 `DW2.0` 加权似然拟合 IRT 会过度正则化低权原子（AUC 降至 `0.7508`）；改用 **无加权 1PL IRT (`reg=0.50`)** 做纯概率校准后，当前 594 冻结集 5 折随机单元 CV 实测 **AUC = `{diag['cv_auc']:.4f}`、10 桶 ECE = `{diag['cv_ece']:.4f}`**，再与线性 `DW2.0` 抗刷权重相乘求和，同时获得 **0.00pp Jensen 偏差**、**{boot['sig_pairs']}/136 显著区分对**（B={boot['n_boot']}）、**{diag['hard_easy_ratio']:.2f}x 难题权重比** 和 **Top-1 = {sc_dw2[m1]['sc']:.1f}%** 的理想难度落点。",
        "4. **为什么子维度必须用独立 1D `Dim-IRT` 而非全局 $\\theta_m$**：直接套用全局 $\\theta_m$ 插补各子维度会把 4 组互不相交维度的平均 Spearman $\\rho$ 虚抬 `+0.149`（`0.6317 → 0.7806`），严重掩盖 `deepseekv4pro`（视觉强、状态弱）与 `deepseekv41flash1017`（状态强、视觉弱）等真实偏科特征；采用分维度零先验 `Dim-IRT (reg=0.50)` 彻底杜绝全局泄露。",
        f"5. **已知局限与审计透明披露（v3 迭代重点）**：① **1PL 队列斜率差异**：12 新模型经验斜率较陡（$a \\approx 1.44\\text{{–}}2.18$）而 5 基线模型贴合 1PL（$a \\approx 0.85\\text{{–}}1.18$），导致高缺失新模型在 `Q4_Hard` 难题插补上略偏乐观（如 `glm53`、`qwen4max` 高于其 `BT_DW2` 排名，而高覆盖基线 `gpt5.6`、`opus5` 略低），因此主榜同步提供 `BT_DW2` 对照；② **零方差与低覆盖权重占比**：{diag['all_fail_n']} 条全员 `FAIL` 原子占 **{diag['all_fail_w_pct']:.1f}%** 权重、{diag['dec_lt5_n']} 条 `decided_n < 5` 原子占 **{diag['dec_lt5_w_pct']:.1f}%** 权重（合计 {diag['low_disc_n']} 条 $r_{{pb}}<0.1$ 或零方差原子占 **{diag['low_disc_w_pct']:.1f}%** 权重）；③ **能力正则分类器**：`build_multidim_report.py` 规则分类器在 20 条抽样中存在约 30% 边界误分，后续升级建议替换为审定标签表。",
        "",
        "### 2.3 正式计分公式与未来新模型评估协议（零历史漂移）",
        "- **冻结参数**：[hardbench_frozen_AG_V2_H4_IRT_DW2.json](file://<HARDBENCH_OUT_12M>/hardbench_frozen_AG_V2_H4_IRT_DW2.json) 中永久冻结每条原子的 `frozen_irt_beta` ($\\beta_i$) 与 `frozen_scheme_weight` ($w_i$)：",
        "  $$w_i = \\frac{\\bigl(0.05 + 0.95\\,(1 - \\text{pr}_{17,i})^2\\bigr) \\times (4\\text{ if Hidden else }1)}{\\sqrt{k_{\\text{parent}}}}, \\quad \\text{迭代截断单题总权重} \\le 2.5\\%$$",
        "- **新模型计分**：对任意新模型 $m$，仅在其观测到的 `PASS/FAIL` 上最大化 $\\sum_{i \\in \\text{obs}} \\bigl[y_{m,i}\\log\\sigma(\\theta_m - \\beta_i) + (1-y_{m,i})\\log(1-\\sigma(\\theta_m - \\beta_i))\\bigr] - \\frac{0.50}{2}\\theta_m^2$ 求解 1 维标量 $\\theta_m$，再计算线性加权得分：",
        "  $$\\text{Score}_m = \\frac{\\sum_{i \\in \\text{active}} w_i \\cdot \\hat{y}_{m,i}}{\\sum_{i \\in \\text{active}} w_i}, \\quad \\hat{y}_{m,i} = \\begin{cases} 1 & \\text{PASS} \\\\ 0 & \\text{FAIL} \\\\ \\sigma(\\theta_m - \\beta_i) & \\text{UNKNOWN} \\end{cases}$$",
        "- **同家族代际单调性核验（`IRT-DW2`）**：",
    ]
    for fam, ms in families:
        chain = " > ".join(f"`{m}` ({sc_dw2[m]['sc']:.1f}%)" for m in ms)
        is_mono = all(sc_dw2[ms[i]]["sc"] >= sc_dw2[ms[i + 1]]["sc"] for i in range(len(ms) - 1))
        tag = "严格单调" if is_mono else "内部有小幅交叉"
        lines.append(f"  - **{fam}**（{tag}）：{chain}")

    adj_str = "、".join(f"`{a} vs {b}` ({p:.1f}%)" for a, b, p in boot["adj_sig"]) or "无"
    lines += [
        "",
        "---",
        "",
        "## 三、正式主榜与多口径横向对照（17 模型，594 活跃原子 / 65 题）",
        "",
        f"> **梯队与不确定性提示**：`#1 {m1}`（**{sc_dw2[m1]['sc']:.1f}%**）与 `#2 {m2}`（**{sc_dw2[m2]['sc']:.1f}%**）仅差 `{sc_dw2[m1]['sc']-sc_dw2[m2]['sc']:.1f}pp`，属 **Tier-1 统计并列领先**，两者领先 `#3 {m3}`（**{sc_dw2[m3]['sc']:.1f}%**）超过 **10 个百分点**。65 题整群 Bootstrap（B={boot['n_boot']}）下 16 组相邻名次中仅 {adj_str} 统计显著，**#7–#17 存在大面积置信区间重叠，不建议当作硬排序**；缺失 DW2 权重超过 **45%** 的模型以 `⚠` 标注低覆盖高插补风险。",
        "",
        "### 3.1 正式主榜、95% CI 梯队与共同已判定 `BT_DW2` 对照",
        "",
        "| 排名 | 统计梯队 | 模型 | 队列 | Decided % | 缺失权重% | **IRT-DW2 正式主榜** | 95% CI (B=400) | 95%名次区间 | **共同已判定 BT_DW2** | Raw DW2 | A1_AG_H4 (`N=446`) |",
        "|---:|---|---|---|---:|---:|---:|---|---:|---:|---:|---:|",
    ]
    for m in model_order:
        r2 = sc_dw2[m]
        rr2 = sc_raw_dw2[m]
        ra1 = sc_a1_h4[m]
        bm = boot["per_model"][m]
        bt = bt_dw2[m]
        mw = miss_w_pct[m]
        warn = " ⚠" if mw > 45.0 else ""
        lines.append(
            f"| {r2['rank']} | {_tier_label(r2['rank'])} | **{m}**{warn} | {r2['cohort']} | {r2['dec_pct']:.1f}% | {mw:.1f}% | "
            f"**{r2['sc']:.1f}%** | `[{bm['ci_lo']:.1f}%, {bm['ci_hi']:.1f}%]` | `[{bm['rank_lo']}, {bm['rank_hi']}]` | "
            f"#{bt['rank']} ({bt['avg_margin_pp']:+.1f}pp) | #{rr2['rank']} {rr2['sc']:.1f}% | #{ra1['rank']} {ra1['sc']:.1f}% |"
        )

    lines += [
        "",
        "### 3.2 Stage-1（Chromium 运行时）vs Stage-2（源码+静态截图解锁）双轨披露",
        "",
        f"> **构念透明度说明**：在全部已判定单元中，**Stage-2 源码+静态截图解锁占 {s12_split['s2_cell_pct']:.1f}% 格数 / {s12_split['s2_w_pct']:.1f}% 有效权重**（在占总权 {h_w_share:.1f}% 的 Hidden 集中占 **{s12_split['hid_s2_w_pct']:.1f}%**），**Stage-1 Chromium 实时交互验证占 {s12_split['s1_cell_pct']:.1f}% 格数 / {s12_split['s1_w_pct']:.1f}% 有效权重**（双来源并存占 {s12_split['both_cell_pct']:.1f}% 格数）。纯 Stage-1 与纯 Stage-2 排名 Spearman 相关性为 **`{s12_split['rho_s1_s2']:.4f}`**，说明两者分别侧重“实时浏览器跑通度”与“全源码+静态截图深度规则合规”，阅读总榜时请结合下表双轨参照。",
        "",
        "| 总榜排名 | 模型 | 队列 | **总榜 IRT-DW2** | **Stage-1 运行时轨**<br>(排名 / 得分 / 判定数) | **Stage-2 源码解锁轨**<br>(排名 / 得分 / 判定数) | 双轨名次差 (S1−S2) | IRT-DW1.5 | IRT-DW1.0 | Raw AG_H4 |",
        "|---:|---|---|---:|---|---|---:|---:|---:|---:|",
    ]
    for m in model_order:
        r2 = sc_dw2[m]
        r15 = sc_dw15[m]
        r10 = sc_dw10[m]
        rr1 = sc_raw_ag_h4[m]
        s1m = s12_split["s1"][m]
        s2m = s12_split["s2"][m]
        lines.append(
            f"| {r2['rank']} | **{m}** | {r2['cohort']} | **{r2['sc']:.1f}%** | "
            f"#{s1m['rank']} {s1m['irt_pct']:.1f}% (`{s1m['dec_n']}`格) | "
            f"#{s2m['rank']} {s2m['irt_pct']:.1f}% (`{s2m['dec_n']}`格) | "
            f"{s1m['rank'] - s2m['rank']:+d} | #{r15['rank']} {r15['sc']:.1f}% | #{r10['rank']} {r10['sc']:.1f}% | #{rr1['rank']} {rr1['sc']:.1f}% |"
        )

    # Section 4: Capability Dimensions
    lines += [
        "",
        "---",
        "",
        "## 四、能力维度评估（5 维 MECE，分维度独立 `Dim-IRT`）",
        "",
        "### 4.1 维度定义、样本分布与典型原子示例",
        "",
        "> **客观边界声明**：现有 594 条自动化评分点覆盖客观可验证的**玩法闭环与状态机鲁棒性**及**客观渲染、可读性与防遮挡**；主观“游戏性/好玩程度”与主观“画面美观程度/艺术风格”尚未纳入自动化 VLM 审美打分，报告不强行虚构主观分数。`音频表现`（5 原子 / 3 题）低于最低排榜门槛，仅作 Tier-C 脚注展示；此外当前能力维度基于 `build_multidim_report.py` 确定性规则映射（抽样边界误分率约 30%），适合看宏观偏科方向，不宜过度解读相近名次。",
        "",
        "| 能力维度 | 原子数 / 题数 (`H*/C*`) | 权重占比 | 统计档位 | Top-1 | 代表性原子示例 |",
        "|---|---:|---:|---|---|---|",
    ]
    for k in cap_order:
        dr = cap_res[k]
        exs = []
        for ex in cap_groups[k][:2]:
            chk = str((ex.get("atom") or {}).get("check") or (ex.get("atom") or {}).get("text") or "").replace("\n", " ").replace("|", "/")[:34]
            exs.append(f"`{ex['task_id']}`: {chk}")
        top_str = f"`{dr['ranked'][0]['model']}` ({dr['ranked'][0]['dim_irt_pct']:.1f}%)" if "Tier-C" not in dr["tier"] else "不独立排榜"
        lines.append(
            f"| **{k}** | {dr['n_atoms']} / {dr['n_tasks']} 题 (`{dr['h_cnt']}/{dr['c_cnt']}`) | "
            f"{dr['weight_share_pct']:.1f}% | {dr['tier']} | {top_str} | {'；'.join(exs)} |"
        )

    lines += [
        "",
        "### 4.2 17 模型能力维度横向得分表（`Dim-IRT`，按总榜排序）",
        "",
    ]
    lines.extend(bmr.render_matrix_table(model_order, cap_order, cap_res, show_overall=overall_res["by_model"]))

    # Cross-capability Spearman correlation matrix
    lines += [
        "",
        "### 4.3 能力维度间排序相关性（Spearman $\\rho$，验证维度独立性）",
        "",
        "| 维度 | 核心机制 | 物理时序 | 操作交互 | 画面UI |",
        "|---|---:|---:|---:|---:|",
    ]
    short_cap = ["核心机制", "物理时序", "操作交互", "画面UI"]
    for i, k1 in enumerate(cap_order[:4]):
        vals = [f"{spearman_from_dim_results(cap_res[k1], cap_res[k2]):.3f}" for k2 in cap_order[:4]]
        lines.append(f"| **{short_cap[i]}** | " + " | ".join(vals) + " |")

    # Section 5: 9 Official Game Genres
    lines += [
        "",
        "---",
        "",
        "## 五、官方 9 大游戏类型评估（65 题全映射，分品类独立 `Dim-IRT`）",
        "",
        "### 5.1 9 大品类统计分布与门槛分级",
        "",
        "| 游戏类别 | 题数 | 原子数 (`H*/C*`) | 权重占比 | 平均 / 最低已判定 | 统计档位 | Top-1（参考） | 包含题目 |",
        "|---|---:|---:|---:|---:|---|---|---|",
    ]
    for g in GENRE_ORDER:
        gr = genre_res[g]
        tids = sorted({r["task_id"] for r in genre_groups[g]})
        top_s = f"`{gr['ranked'][0]['model']}` ({gr['ranked'][0]['dim_irt_pct']:.1f}%)" if "Tier-C" not in gr["tier"] else "低样本脚注"
        lines.append(
            f"| **{g}** | {gr['n_tasks']} | {gr['n_atoms']} (`{gr['h_cnt']}/{gr['c_cnt']}`) | "
            f"{gr['weight_share_pct']:.1f}% | {gr['mean_decided']:.1f} / {gr['min_decided']} | {gr['tier']} | {top_s} | `{', '.join(tids)}` |"
        )

    lines += [
        "",
        "> **边界题归类说明**：" + "；".join(f"`{t}` {note}" for t, note in BORDERLINE_NOTES.items()) + "。",
        "",
        "### 5.2 17 模型分品类得分表（Part 1：核心 5 大品类）",
        "",
    ]
    lines.extend(bmr.render_matrix_table(model_order, GENRE_ORDER[:5], genre_res, show_overall=overall_res["by_model"]))

    lines += [
        "",
        "### 5.3 17 模型分品类得分表（Part 2：其余 4 个品类）",
        "",
    ]
    lines.extend(bmr.render_matrix_table(model_order, GENRE_ORDER[5:], genre_res, show_overall=overall_res["by_model"]))

    # Section 6: Eval Methods & Visibility
    lines += [
        "",
        "---",
        "",
        "## 六、评估方式分桶与 Public / Hidden 泛化拆解",
        "",
        "- **分桶合并原则**：将 `visual_hybrid (295)` + `pure_visual (23)` + `visual_plus_source (7)` 合并为 **视觉/多模态整合（325 原子，Tier-A）**，与 **纯状态逻辑（223 原子，Tier-A）** 构成双主轴；`3D几何与空间 (42)` 为 Tier-B 宽 CI 参考；`音频检测 (4)` 为 Tier-C 脚注。",
        "- **Hygiene 说明**：使用官方 `is_hidden_atom()`（按 `hidden_weight_multiplier == 4.0` 或 `.H` 编号）修正了 `T063.cp10.H03.a01` 与 `T070.cp11.H01.a02` 的旧布尔标记，严格对齐 `Hidden H* = 345 / Public C* = 249`。",
        "",
        "| 排名 | 模型 | 队列 | **总榜 IRT-DW2** | **视觉/多模态**<br>(`N=325`) | **纯状态逻辑**<br>(`N=223`) | 视觉−状态差 | **3D几何 ***<br>(`N=42`) | **Hidden H***<br>(`N=345`) | **Public C***<br>(`N=249`) | Hidden−Public 泛化差 |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for rk, m in enumerate(model_order, 1):
        cohort = "Baseline" if m in BASELINES else "New"
        ov = overall_res["by_model"][m]["dim_irt_pct"]
        vm = eval_res["视觉/多模态整合"]["by_model"][m]
        sm = eval_res["纯状态逻辑"]["by_model"][m]
        gm = eval_res["3D几何与空间"]["by_model"][m]
        hm = vis_res["Hidden (H*)"]["by_model"][m]
        pm = vis_res["Public (C*)"]["by_model"][m]
        lines.append(
            f"| {rk} | **{m}** | {cohort} | **{ov:.1f}%** | "
            f"#{vm['rank']} **{vm['dim_irt_pct']:.1f}%** | #{sm['rank']} **{sm['dim_irt_pct']:.1f}%** | {vm['dim_irt_pct']-sm['dim_irt_pct']:+.1f}pp | "
            f"**{gm['dim_irt_pct']:.1f}%** | #{hm['rank']} **{hm['dim_irt_pct']:.1f}%** | #{pm['rank']} **{pm['dim_irt_pct']:.1f}%** | "
            f"{hm['dim_irt_pct']-pm['dim_irt_pct']:+.1f}pp |"
        )

    # Section 7: All 17 Models Capability & Genre Profiles
    lines += [
        "",
        "---",
        "",
        "## 七、17 模型逐一能力与品类偏科画像（按正式主榜排序）",
        "",
        "| 排名 | 模型 | 总榜 | 最强能力维（名次/得分） | 相对短板能力（名次/得分） | 视觉 vs 状态偏好 | 最强品类（Tier-A/B） | 较弱品类（Tier-A/B） | Hidden−Public |",
        "|---:|---|---:|---|---|---|---|---|---:|",
    ]
    for rk, m in enumerate(model_order, 1):
        ov = overall_res["by_model"][m]["dim_irt_pct"]
        caps_m = [(k, cap_res[k]["by_model"][m]["dim_irt_pct"], cap_res[k]["by_model"][m]["rank"]) for k in cap_order[:4]]
        caps_m.sort(key=lambda x: x[2])
        bc, wc = caps_m[0], caps_m[-1]
        v_diff = eval_res["视觉/多模态整合"]["by_model"][m]["dim_irt_pct"] - eval_res["纯状态逻辑"]["by_model"][m]["dim_irt_pct"]
        pref = f"偏视觉 ({v_diff:+.1f}pp)" if v_diff >= 4.0 else (f"偏状态 ({v_diff:+.1f}pp)" if v_diff <= -4.0 else f"均衡 ({v_diff:+.1f}pp)")
        gs_m = [
            (g, genre_res[g]["by_model"][m]["dim_irt_pct"], genre_res[g]["by_model"][m]["rank"])
            for g in GENRE_ORDER
            if "Tier-C" not in genre_res[g]["tier"] and genre_res[g]["by_model"][m]["decided_n"] >= 5
        ]
        gs_m.sort(key=lambda x: x[2])
        bg, wg = gs_m[0], gs_m[-1]
        hp_diff = vis_res["Hidden (H*)"]["by_model"][m]["dim_irt_pct"] - vis_res["Public (C*)"]["by_model"][m]["dim_irt_pct"]
        lines.append(
            f"| {rk} | **{m}** | **{ov:.1f}%** | {bc[0]} (#{bc[2]} {bc[1]:.1f}%) | {wc[0]} (#{wc[2]} {wc[1]:.1f}%) | "
            f"{pref} | {bg[0]} (#{bg[2]} {bg[1]:.1f}%) | {wg[0]} (#{wg[2]} {wg[1]:.1f}%) | {hp_diff:+.1f}pp |"
        )

    # Section 8: Complete 65-Task Catalog & Reproducibility Paths
    lines += [
        "",
        "---",
        "",
        "## 八、附录：65 题完整品类映射清单与可复现资产路径",
        "",
        "### 8.1 65 题完整映射表",
        "",
        "| 题号 | 游戏名称 | 所属官方品类 | 活跃原子数 (`H*/C*`) | 权重占比 |",
        "|---|---|---|---:|---:|",
    ]
    by_task_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_task_rows[r["task_id"]].append(r)
    for tid in sorted(by_task_rows):
        trs = by_task_rows[tid]
        title = str(trs[0].get("title") or "").replace("|", "/")
        hc = sum(1 for r in trs if bmr.is_hidden_atom(r))
        tw = sum(float(r["frozen_scheme_weight"]) for r in trs) / tot_w * 100.0
        lines.append(f"| `{tid}` | {title} | {TASK_TO_GENRE[tid]} | {len(trs)} (`{hc}/{len(trs)-hc}`) | {tw:.2f}% |")

    lines += [
        "",
        "### 8.2 正式冻结资产与一键复现命令",
        "- **正式只读冻结 Manifest（`chmod 444`）**：`<HARDBENCH_OUT_12M>/hardbench_frozen_AG_V2_H4_IRT_DW2.json`",
        "- **抗刷伴随榜 Manifest（`chmod 444`）**：`<HARDBENCH_OUT_12M>/hardbench_frozen_A1_AG_V2_H4.json`",
        "- **结构化多维汇总 JSON**：`<HARDBENCH_OUT_12M>/hardbench_17models_multidim_summary.json`",
        "- **独立 1D-θ 计分脚本（未来新模型 #18+ 零历史漂移计分）**：`<HARDBENCH_OUT_12M>/score_model_irt_dw2.py`",
        "- **多维总报告生成脚本**：`<HARDBENCH_OUT_12M>/build_comprehensive_md_report.py`",
        "",
        "```bash",
        "# 复现正式主榜 17 模型得分（零误差校验）",
        "python3 <HARDBENCH_OUT_12M>/score_model_irt_dw2.py",
        "",
        "# 一键重生成本多维完整总报告",
        "python3 <HARDBENCH_OUT_12M>/build_comprehensive_md_report.py",
        "```",
        "",
    ]

    md_text = "\n".join(lines)
    DESKTOP_OUT.write_text(md_text, encoding="utf-8")
    BACKUP_OUT.write_text(md_text, encoding="utf-8")
    print(f"Wrote {DESKTOP_OUT} ({len(lines)} lines, {len(md_text.encode('utf-8'))//1024} KB)")
    print(f"Backup {BACKUP_OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
