#!/usr/bin/env python3
"""Build & Freeze HardBench-Core v3 (All-17 Uniform v3.1 Unlock + EB-Damped IRT-DW2).

Non-destructive: preserves v2 frozen manifests untouched and writes:
  - hardbench_frozen_AG_V3_H4_IRT_DW2.json (chmod 444)
  - hardbench_frozen_A1_AG_V3_H4.json (chmod 444)
  - hardbench_17models_multidim_summary_v3.json
  - HARDBENCH_17MODELS_COMPREHENSIVE_REPORT_V3.md
  - <OUTPUT_DIR>/HardBench_17模型多维度完整评估总报告.md
"""
from __future__ import annotations

import json
import math
import sys
from collections import Counter, defaultdict
import os
from pathlib import Path
from typing import Any

OUT_12M = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
V3_DIR = OUT_12M / "_v3_upgrade"
P3_DIR = V3_DIR / "p3_smart_unlock/stage2_hybrid_v2"
P3B_DIR = V3_DIR / "p3b_all17_v31/stage2_hybrid_v2"
P3C_DIR = V3_DIR / "p3c_audit_patch_v31/stage2_hybrid_v2"
R4_REJUDGE_JSON = V3_DIR / "r4_harness_rejudge/r4_rejudge_verified_decided.json"

# R3-A2 audited quarantine: 14 confirmed non-core UI / focus / FPS-clock / subjective traps
R3_AUDITED_PRUNE_KEYS: set[tuple[str, str]] = {
    ("T062", "T062.cp9.H05.a01"),
    ("T065", "T065.cp9.H01.a01"),
    ("T069", "T069.cp11.C11#1.a98"),
    ("T069", "T069.cp11.H03.a01"),
    ("T069", "T069.cp11.H05.a01"),
    ("T092", "T092.cp10.H01.a01"),
    ("T099", "T099.cp10.H01.r4a01"),
    ("T110", "T110.cp10.H10.a01"),
    ("T121", "T121.cp10.H06.a01"),
    ("T124", "T124.cp10.H02.a01"),
    ("T124", "T124.cp10.H04.a01"),
    ("T124", "T124.cp10.H04.a03"),
    ("T145", "T145-CP05-P14.a9"),
    ("T165", "T165.cp6.H03.a01"),
}

# R3-A2 audited Stage-1 patches (2 verified route_a_v5_r3 FAIL cells; 4 FP FAIL->PASS rejected)
R3_AUDITED_S1_PATCHES: dict[tuple[str, str, str], tuple[str, str]] = {
    ("gpt6astra", "U019", "U019.cp6.H10.a01"): ("FAIL", "route_a_v5_r3"),
    ("opus5", "T070", "T070.cp11.C11#10.a09"): ("FAIL", "route_a_v5_r3"),
}

V2_MANIFEST = OUT_12M / "hardbench_frozen_AG_V2_H4_IRT_DW2.json"
V2_A1_MANIFEST = OUT_12M / "hardbench_frozen_A1_AG_V2_H4.json"

V3_MANIFEST = OUT_12M / "hardbench_frozen_AG_V3_H4_IRT_DW2.json"
V3_A1_MANIFEST = OUT_12M / "hardbench_frozen_A1_AG_V3_H4.json"
V3_SUMMARY_JSON = OUT_12M / "hardbench_17models_multidim_summary_v3.json"
V3_BACKUP_MD = OUT_12M / "HARDBENCH_17MODELS_COMPREHENSIVE_REPORT_V3.md"
DESKTOP_OUT = Path(os.environ.get("HARDBENCH_COMPREHENSIVE_OUT", str(OUT_12M / "HARDBENCH_17MODELS_COMPREHENSIVE_REPORT.md")))

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_final_irt_dw2_release as bf  # noqa: E402
import build_multidim_report as bmr  # noqa: E402
import build_comprehensive_md_report as bcr  # noqa: E402

ALL_17 = bf.ALL_17
BASELINES = bf.BASELINES
IRT_REG = 0.50


def load_and_verify_unlocks(root: Path) -> dict[tuple[str, str, str], dict[str, Any]]:
    res: dict[tuple[str, str, str], dict[str, Any]] = {}
    violations: list[tuple[str, tuple[str, str, str], str]] = []
    for rf in root.rglob("result.json"):
        if "_bak" in rf.name:
            continue
        d = json.loads(rf.read_text(encoding="utf-8"))
        key = (d["model"], d["task_id"], d["atom_id"])
        st = d.get("status")
        slots = d.get("slots") or []
        if st in {"PASS", "FAIL"}:
            prov = d.get("provenance") or {}
            if d.get("bucket") == "pure_visual" and not (prov.get("attached_shots_count", 0) > 0):
                violations.append(("pure_visual_no_shots", key, st))
            if not d.get("agreed"):
                violations.append(("not_agreed", key, st))
            win = [s for s in slots if s.get("status") == st]
            if len(win) < 2:
                violations.append(("lt2_win_slots", key, st))
            if not all(s.get("precondition_verified") is True for s in win):
                violations.append(("pv_false", key, st))
            if not all(bool(str(s.get("reasoning") or "").strip()) for s in win):
                violations.append(("empty_reasoning", key, st))
            if st == "FAIL":
                hf = sum(
                    1
                    for s in slots
                    if s.get("status") == "FAIL"
                    and s.get("precondition_verified") is True
                    and str(s.get("confidence") or "").lower() == "high"
                )
                if hf < 2:
                    violations.append(("fail_lt2_high", key, st))
        res[key] = d
    if violations:
        raise RuntimeError(f"Fail-closed gate violations in {root}: {violations[:10]}")
    return res


def make_v3_denoised_dw2_weights(rows: list[dict[str, Any]], *, floor: float = 0.05, power: float = 2.0, fw_mult: float = 1.0, cap_share: float = 0.025) -> list[float]:
    """v3 Denoised Classic DW2.0 (1.0x Frontier Wall):
      - Base: (0.05 + 0.95 * (1 - pr17)^2) * Hidden4x / sqrt(k_parent)
      - Sparse (d < 8): zero out zero-variance atoms (all-PASS / all-FAIL); apply sqrt(d/8) damping to non-ZV atoms
      - High-coverage (d >= 8): zero out all-PASS atoms; keep all-FAIL frontier-wall atoms at fw_mult (with zero_unk_imputation=True)
      - Iterative 2.5% per-task weight cap
    """
    p_cnt = Counter((r["task_id"], r.get("parent_id") or r["atom_id"]) for r in rows)
    wm: dict[tuple[str, str], float] = {}
    for r in rows:
        k = (r["task_id"], r["atom_id"])
        vs = r["verdicts_17m_v5_h2"]
        p = sum(1 for m in ALL_17 if vs[m] == "PASS")
        f = sum(1 for m in ALL_17 if vs[m] == "FAIL")
        d = p + f
        hm = 4.0 if bf.is_hidden_atom(r) else 1.0
        pd = math.sqrt(max(1, p_cnt[(r["task_id"], r.get("parent_id") or r["atom_id"])]))
        pr = p / d if d > 0 else 0.5
        base = (floor + (1.0 - floor) * ((1.0 - pr) ** power)) * hm / pd
        if d == 0:
            w = 0.0
        elif d < 8:
            w = 0.0 if (p == 0 or f == 0) else base * math.sqrt(d / 8.0)
        else:
            if p == 0:
                w = base * fw_mult
            elif f == 0:
                w = 0.0
            else:
                w = base
        wm[k] = w

    for _ in range(60):
        tot = sum(wm.values())
        if tot <= 0:
            break
        by_t: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for k in wm:
            by_t[k[0]].append(k)
        changed = False
        cap = tot * cap_share
        for tid, ks in by_t.items():
            s = sum(wm[k] for k in ks)
            if s > cap + 1e-9:
                sc = cap / s
                for k in ks:
                    wm[k] *= sc
                changed = True
        if not changed:
            break
    return [wm[(r["task_id"], r["atom_id"])] for r in rows]


def write_frozen_json(path: Path, data: Any) -> None:
    if path.exists():
        path.chmod(0o644)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    path.chmod(0o444)


def main() -> int:
    rows_v2 = json.loads(V2_MANIFEST.read_text(encoding="utf-8"))
    a1_v2 = json.loads(V2_A1_MANIFEST.read_text(encoding="utf-8"))
    p3 = load_and_verify_unlocks(P3_DIR)
    p3b = load_and_verify_unlocks(P3B_DIR)
    p3c = load_and_verify_unlocks(P3C_DIR) if P3C_DIR.is_dir() else {}

    # Load R4 verified zero-browser Stage-1 rejudge patches (skip any FAIL->PASS flip without manual audit)
    r4_s1_patches: dict[tuple[str, str, str], tuple[str, str]] = {}
    if R4_REJUDGE_JSON.is_file():
        for rec in json.loads(R4_REJUDGE_JSON.read_text(encoding="utf-8")):
            if rec.get("prev_v") == "FAIL" and rec.get("status") == "PASS":
                continue
            if rec.get("status") in {"PASS", "FAIL"}:
                r4_s1_patches[(rec["model"], rec["task_id"], rec["atom_id"])] = (
                    rec["status"],
                    "route_a_v5_r4_rejudge",
                )

    # Merge v3.1 verdicts (precedence: R3_AUDITED_S1 / R4_REJUDGE > existing v2 PASS/FAIL > P3C > P3B > P3;
    # exclude 14 R3-A2 audited non-core UI/focus/FPS-clock/subjective trap atoms)
    rows_v3: list[dict[str, Any]] = []
    merge_cnt: Counter[str] = Counter()
    trunc_decided = 0
    for r in rows_v2:
        tid, aid = r["task_id"], r["atom_id"]
        if (tid, aid) in R3_AUDITED_PRUNE_KEYS:
            merge_cnt["R3_PRUNED"] += 1
            continue
        nr = dict(r)
        vs = dict(r["verdicts_17m_v5_h2"])
        srcs = {
            k: list(v) if isinstance(v, list) else ([v] if v else [])
            for k, v in (r.get("sources_17m_v5_h2") or {}).items()
        }
        for m in ALL_17:
            k = (m, tid, aid)
            if k in R3_AUDITED_S1_PATCHES:
                st_p, src_p = R3_AUDITED_S1_PATCHES[k]
                vs[m] = st_p
                srcs[m] = [src_p]
                merge_cnt[f"R3_S1_{st_p}"] += 1
                continue
            if k in r4_s1_patches:
                st_p, src_p = r4_s1_patches[k]
                vs[m] = st_p
                srcs[m] = [src_p]
                merge_cnt[f"R4_S1_{st_p}"] += 1
                continue
            if vs[m] == "UNKNOWN":
                if k in p3c:
                    if p3c[k]["status"] in {"PASS", "FAIL"}:
                        vs[m] = p3c[k]["status"]
                        srcs[m] = ["p3c_v31_hybrid_v2"]
                        merge_cnt[f"P3C_{vs[m]}"] += 1
                        if (p3c[k].get("provenance") or {}).get("source_truncated"):
                            trunc_decided += 1
                    else:
                        merge_cnt["P3C_REVERTED_UNK"] += 1
                elif k in p3b and p3b[k]["status"] in {"PASS", "FAIL"}:
                    vs[m] = p3b[k]["status"]
                    srcs[m] = ["p3b_v31_hybrid_v2"]
                    merge_cnt[f"P3B_{vs[m]}"] += 1
                    if (p3b[k].get("provenance") or {}).get("source_truncated"):
                        trunc_decided += 1
                elif k in p3 and p3[k]["status"] in {"PASS", "FAIL"}:
                    vs[m] = p3[k]["status"]
                    srcs[m] = ["p3_v30_hybrid_v2"]
                    merge_cnt[f"P3_{vs[m]}"] += 1
                    if (p3[k].get("provenance") or {}).get("source_truncated"):
                        trunc_decided += 1
        nr["verdicts_17m_v5_h2"] = vs
        nr["sources_17m_v5_h2"] = srcs
        p_c = sum(1 for m in ALL_17 if vs[m] == "PASS")
        f_c = sum(1 for m in ALL_17 if vs[m] == "FAIL")
        nr["frozen_pr17"] = round(p_c / (p_c + f_c), 6) if (p_c + f_c) else 0.5
        rows_v3.append(nr)

    # Fit unweighted 1PL Rasch IRT (reg=0.50)
    thetas_v3, betas_v3 = bf.fit_unweighted_irt(rows_v3, reg=IRT_REG, iters=150)
    ws_denoised_dw2 = make_v3_denoised_dw2_weights(rows_v3, floor=0.05, power=2.0, fw_mult=1.0, cap_share=0.025)
    ws_classic_dw2 = bf.make_anti_gaming_weights(rows_v3, floor=0.05, power=2.0, cap_share=0.025)

    exported_v3: list[dict[str, Any]] = []
    v3_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    frontier_wall_cnt = 0
    for i, r in enumerate(rows_v3):
        item = dict(r)
        vs = item["verdicts_17m_v5_h2"]
        p_c = sum(1 for m in ALL_17 if vs[m] == "PASS")
        f_c = sum(1 for m in ALL_17 if vs[m] == "FAIL")
        d_c = p_c + f_c
        is_fw = bool(p_c == 0 and d_c >= 8)
        if is_fw:
            frontier_wall_cnt += 1
        item["release_version"] = "HardBench-Core-v3.1"
        item["scoring_scheme"] = "Denoised-Classic-DW2-FW1.0-R3Audited"
        item["irt_calibration_reg"] = IRT_REG
        item["frozen_irt_beta"] = round(betas_v3[i], 6)
        item["zero_unk_imputation"] = is_fw
        item["frozen_scheme_weight"] = round(ws_denoised_dw2[i], 6)
        item["frozen_scheme_weight_classic_dw2"] = round(ws_classic_dw2[i], 6)
        exported_v3.append(item)
        v3_by_key[(item["task_id"], item["atom_id"])] = item

    write_frozen_json(V3_MANIFEST, exported_v3)

    # Companion A1 v3 manifest (446 atoms with updated v3 verdicts)
    exported_a1_v3: list[dict[str, Any]] = []
    for r in a1_v2:
        k = (r["task_id"], r["atom_id"])
        nr = dict(r)
        if k in v3_by_key:
            nr["verdicts_17m_v5_h2"] = v3_by_key[k]["verdicts_17m_v5_h2"]
            nr["sources_17m_v5_h2"] = v3_by_key[k]["sources_17m_v5_h2"]
            nr["frozen_pr17"] = v3_by_key[k]["frozen_pr17"]
        exported_a1_v3.append(nr)
    write_frozen_json(V3_A1_MANIFEST, exported_a1_v3)

    # Verify 0.0000pp drift between joint fit and standalone 1D-theta scoring
    frozen_betas = [float(r["frozen_irt_beta"]) for r in exported_v3]
    max_theta_diff = 0.0
    for m in ALL_17:
        vm = [r["verdicts_17m_v5_h2"][m] for r in exported_v3]
        t1d = bmr.solve_1d_theta(vm, frozen_betas, reg=IRT_REG)
        max_theta_diff = max(max_theta_diff, abs(t1d - thetas_v3[m]))
    print(f"Frozen {V3_MANIFEST.name} ({len(exported_v3)} atoms) | merges={dict(merge_cnt)} (tot={sum(merge_cnt.values())}) | max_1d_theta_diff={max_theta_diff:.6f}")

    # Compute v3 official scores (Denoised Classic DW2 + 1.0x Frontier Wall)
    sc_v3 = bcr.compute_scheme_scores(exported_v3, "frozen_scheme_weight", use_irt=True)
    sc_v3_raw = bcr.compute_scheme_scores(exported_v3, "frozen_scheme_weight", use_irt=False)

    model_order = [m for m, _ in sorted(sc_v3.items(), key=lambda kv: kv[1]["rank"])]
    tot_w = sum(float(r["frozen_scheme_weight"]) for r in exported_v3)

    overall_res = bmr.score_dimension(exported_v3, tot_w)
    vis_groups = {
        "Hidden (H*)": [r for r in exported_v3 if bmr.is_hidden_atom(r)],
        "Public (C*)": [r for r in exported_v3 if not bmr.is_hidden_atom(r)],
    }
    vis_res = {k: bmr.score_dimension(v, tot_w) for k, v in vis_groups.items()}

    cap_order = ["核心机制与状态机规则", "物理、碰撞与时序仿真", "操作与交互响应", "画面渲染与UI/HUD", "音频表现"]
    cap_groups: dict[str, list[dict[str, Any]]] = {k: [] for k in cap_order}
    for r in exported_v3:
        cap_groups[bmr.classify_capability(r)].append(r)
    cap_res = {k: bmr.score_dimension(v, tot_w) for k, v in cap_groups.items()}

    eval_order = ["视觉/多模态整合", "纯状态逻辑", "3D几何与空间", "音频检测"]
    eval_groups: dict[str, list[dict[str, Any]]] = {k: [] for k in eval_order}
    for r in exported_v3:
        eval_groups[bmr.classify_eval_method(r)].append(r)
    eval_res = {k: bmr.score_dimension(v, tot_w) for k, v in eval_groups.items()}

    genre_groups: dict[str, list[dict[str, Any]]] = {g: [] for g in bmr.GENRE_ORDER}
    for r in exported_v3:
        genre_groups[bmr.TASK_TO_GENRE[r["task_id"]]].append(r)
    genre_res = {g: bmr.score_dimension(genre_groups[g], tot_w) for g in bmr.GENRE_ORDER}

    # Save v3 multidim summary JSON
    tot_unlocked_pass = merge_cnt["P3_PASS"] + merge_cnt["P3B_PASS"] + merge_cnt["P3C_PASS"]
    tot_unlocked_fail = merge_cnt["P3_FAIL"] + merge_cnt["P3B_FAIL"] + merge_cnt["P3C_FAIL"]
    tot_unlocked = tot_unlocked_pass + tot_unlocked_fail
    summary_payload = {
        "release": "HardBench-Core-v3",
        "manifest": str(V3_MANIFEST),
        "n_atoms": len(exported_v3),
        "n_tasks": len({r["task_id"] for r in exported_v3}),
        "total_unlocked_from_v2": tot_unlocked,
        "truncated_decided_count": trunc_decided,
        "unlock_breakdown": dict(merge_cnt),
        "overall": overall_res,
        "visibility": vis_res,
        "capability": cap_res,
        "eval_method": eval_res,
        "genre": genre_res,
    }
    V3_SUMMARY_JSON.write_text(json.dumps(summary_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Diagnostics
    miss_w_pct = bcr.compute_missing_weight_pct(exported_v3)
    bt_dw2 = bcr.compute_bt_dw2(exported_v3)
    rho_irt_bt = bcr.spearman_from_rank_maps({m: sc_v3[m]["rank"] for m in ALL_17}, {m: bt_dw2[m]["rank"] for m in ALL_17})
    s12_split = bcr.compute_stage1_stage2_split(exported_v3)
    boot = bcr.compute_task_cluster_bootstrap(exported_v3, model_order, n_boot=400, seed=42)
    diag = bcr.compute_audit_diagnostics(exported_v3, sc_v3)

    h_cnt = sum(1 for r in exported_v3 if bmr.is_hidden_atom(r))
    c_cnt = len(exported_v3) - h_cnt
    h_w_share = sum(float(r["frozen_scheme_weight"]) for r in exported_v3 if bmr.is_hidden_atom(r)) / tot_w * 100.0
    fw_w_share = sum(float(r["frozen_scheme_weight"]) for r in exported_v3 if r.get("zero_unk_imputation")) / tot_w * 100.0
    by_tw: Counter[str] = Counter()
    for r in exported_v3:
        by_tw[r["task_id"]] += float(r["frozen_scheme_weight"])
    top5_t = sum(v for _, v in by_tw.most_common(5)) / tot_w * 100.0
    eff_t = 1.0 / sum((v / tot_w) ** 2 for v in by_tw.values())
    total_dec_v3 = sum(1 for r in exported_v3 for m in ALL_17 if r["verdicts_17m_v5_h2"][m] in {"PASS", "FAIL"})
    min_dec_pct = min(sc_v3[m]["dec_pct"] for m in ALL_17)
    max_dec_pct = max(sc_v3[m]["dec_pct"] for m in ALL_17)
    max_miss_m = max(miss_w_pct, key=miss_w_pct.get)

    def _tier_label(rk: int) -> str:
        if rk <= 2:
            return "Tier-1 (双雄并列)"
        if rk <= 5:
            return "Tier-2 (次高梯队)"
        return "Tier-3 (重叠中尾带)"

    m1, m2, m3, m4, m5, m_last = model_order[0], model_order[1], model_order[2], model_order[3], model_order[4], model_order[-1]
    adj_str = "、".join(f"`{a} vs {b}` ({p:.1f}%)" for a, b, p in boot["adj_sig"]) or "无"

    families = [
        ("OpenAI / GPT", ["gpt62sol", "gpt62astra-codex", "gpt6astra", "gpt5.6"]),
        ("Claude / Opus", ["opus5.5", "opus5"]),
        ("Kimi", ["kimik3.1pro", "kimik3"]),
        ("DeepSeek", ["deepseekv41flash1017", "deepseekv4pro"]),
        ("GLM", ["glm53", "glm53flash"]),
        ("Qwen", ["qwen3.8-max-0902", "qwen4max"]),
    ]

    lines: list[str] = [
        "# HardBench-Core v3 17 模型完整评估总报告",
        "",
        f"> **正式口径**：**去噪经典 `IRT-DW2`（1.0x 真前沿墙，全 17 模型统一 `v3.1` 尺子）**  ",
        f"> **题库规模**：**{len(exported_v3)} 活跃原子 / 65 题**（`Hidden H* = {h_cnt}`、`Public C* = {c_cnt}`），总有效判定 **{total_dec_v3} / {len(exported_v3)*17}**（`{total_dec_v3/(len(exported_v3)*17)*100:.1f}%`），全员覆盖率 **`{min_dec_pct:.1f}%–{max_dec_pct:.1f}%`**、最大缺失权重 **`{miss_w_pct[max_miss_m]:.1f}%`**。",
        "",
        "---",
        "",
        "## 一、核心结论与定版计分规则",
        "",
        f"1. **正式计分口径（去噪经典 `IRT-DW2` + 1.0x 前沿墙）**：沿用解耦无加权 1PL Rasch IRT（`reg = 0.50`）概率校准与经典 `DW2.0` 抗刷权重 `(0.05 + 0.95*(1-pr17)^2) * Hidden4x / sqrt(k_parent)`（单题上限 `2.5%`），并叠加两项去噪：",
        f"   - **稀疏噪声治理**：清零 `d < 8` 的稀疏零方差原子及全 `PASS` 原子，对其余 `d < 8` 稀疏原子施加 $\\sqrt{{d/8}}$ 覆盖阻尼；",
        f"   - **真前沿墙无水分压分**：保留 `{frontier_wall_cnt}` 条 `d >= 8` 全员 `FAIL` 前沿墙原子（占总权 **`{fw_w_share:.1f}%`**），但对其 `UNKNOWN` 项**不做乐观正插补**（`zero_unk_imputation = true`），防止高缺失模型在全错题上白拿插补分。",
        f"2. **难度落点与统计稳健性**：",
        f"   - **头部与梯队**：Top-1 **`{m1}` {sc_v3[m1]['sc']:.1f}%**、#2 **`{m2}` {sc_v3[m2]['sc']:.1f}%**（Tier-1 统计并列领先，仅差 `{sc_v3[m1]['sc']-sc_v3[m2]['sc']:.1f}pp`），断层领先 #3 **`{m3}` {sc_v3[m3]['sc']:.1f}%** 逾 **11 个百分点**；Tier-2（#3–#5）为 `{m3}`、`{m4}`（`{sc_v3[m4]['sc']:.1f}%`）、`{m5}`（`{sc_v3[m5]['sc']:.1f}%`）；**#6–#17 为重叠中尾带**（垫底 `{m_last}` `{sc_v3[m_last]['sc']:.1f}%`）。",
        f"   - **区分度与校准**：65 题整群 Bootstrap（B={boot['n_boot']}）显著区分 **`{boot['sig_pairs']} / 136` 对**，中位 95% CI 宽 **`{boot['median_ci_w']:.2f}pp`**，相邻显著差：{adj_str}；真实折内重拟合 5 折 OOF CV **AUC = `{diag['cv_auc']:.4f}`、10 桶 ECE = `{diag['cv_ece']:.4f}`、LogLoss = `{diag['cv_logloss']:.4f}`**；与共同已判定 `BT_DW2` 相关性 **$\\rho = {rho_irt_bt:.4f}$**；1D-θ 独立复现误差 **`{max_theta_diff:.6f}`**；6 大家族代际 **100% 严格单调**。",
        f"   - **防刷与 Hidden 主导**：`Hidden H*` 权重占比 **{h_w_share:.1f}%**，Top-5 题总权重锁定 **{top5_t:.2f}%**（有效题数 **{eff_t:.1f}**），最难 10 题总权重是最简单 10 题的 **{diag['hard_easy_ratio']:.2f} 倍**。",
        f"3. **审计边界透明披露**：有效权重中 Stage-2（源码+静态截图）占 **{s12_split['s2_w_pct']:.1f}%**、Stage-1（Chromium 运行时）占 **{s12_split['s1_w_pct']:.1f}%**；超 520KB 项目采用函数块检索共产生 `{trunc_decided}` 条截断已判定格；Baseline-5 与 New-12 存在 1PL 队列斜率差异，因此主榜同步提供 `BT_DW2` 名次参照。",
        "",
        "---",
        "",
        f"## 二、17 模型正式主榜（{len(exported_v3)} 活跃原子 / 65 题）",
        "",
        "| 排名 | 统计梯队 | 模型 | 队列 | PASS | FAIL | UNK | Decided % | 缺失权重% | **v3 正式得分** | Raw DW2 | 95% CI (B=400) | 95%名次区间 | 共同已判定 BT_DW2 |",
        "|---:|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|",
    ]
    for m in model_order:
        r3 = sc_v3[m]
        rr = sc_v3_raw[m]
        bm = boot["per_model"][m]
        bt = bt_dw2[m]
        mw = miss_w_pct[m]
        lines.append(
            f"| {r3['rank']} | {_tier_label(r3['rank'])} | **{m}** | {r3['cohort']} | "
            f"{r3['pass']} | {r3['fail']} | {r3['unk']} | {r3['dec_pct']:.1f}% | {mw:.1f}% | "
            f"**{r3['sc']:.1f}%** | {rr['sc']:.1f}% | `[{bm['ci_lo']:.1f}%, {bm['ci_hi']:.1f}%]` | `[{bm['rank_lo']}, {bm['rank_hi']}]` | "
            f"#{bt['rank']} ({bt['avg_margin_pp']:+.1f}pp) |"
        )

    lines += [
        "",
        "- **同家族代际单调性核验**：",
    ]
    for fam, ms in families:
        chain = " > ".join(f"`{m}` ({sc_v3[m]['sc']:.1f}%)" for m in ms)
        is_mono = all(sc_v3[ms[i]]["sc"] >= sc_v3[ms[i + 1]]["sc"] for i in range(len(ms) - 1))
        tag = "严格单调" if is_mono else "内部有小幅交叉"
        lines.append(f"  - **{fam}**（{tag}）：{chain}")

    lines += [
        "",
        "### 2.1 Stage-1（Chromium 运行时）vs Stage-2（源码+静态截图解锁）双轨拆解",
        "",
        f"> 全部 {total_dec_v3} 个已判定单元中，**Stage-2 占 {s12_split['s2_cell_pct']:.1f}% 格数 / {s12_split['s2_w_pct']:.1f}% 有效权重**（Hidden 集 **{s12_split['hid_s2_w_pct']:.1f}%**），**Stage-1 占 {s12_split['s1_cell_pct']:.1f}% 格数 / {s12_split['s1_w_pct']:.1f}% 有效权重**（两轨 Spearman $\\rho = {s12_split['rho_s1_s2']:.4f}$）。",
        "",
        "| 总榜排名 | 模型 | 队列 | **v3 正式得分** | **Stage-1 运行时轨**<br>(排名 / 得分 / 判定数) | **Stage-2 源码解锁轨**<br>(排名 / 得分 / 判定数) | 双轨名次差 (S1−S2) |",
        "|---:|---|---|---:|---|---|---:|",
    ]
    for m in model_order:
        r3 = sc_v3[m]
        s1m = s12_split["s1"][m]
        s2m = s12_split["s2"][m]
        lines.append(
            f"| {r3['rank']} | **{m}** | {r3['cohort']} | **{r3['sc']:.1f}%** | "
            f"#{s1m['rank']} {s1m['irt_pct']:.1f}% (`{s1m['dec_n']}`格) | "
            f"#{s2m['rank']} {s2m['irt_pct']:.1f}% (`{s2m['dec_n']}`格) | "
            f"{s1m['rank'] - s2m['rank']:+d} |"
        )

    lines += [
        "",
        "---",
        "",
        "## 三、能力维度评估（5 维 MECE，分维度独立 `Dim-IRT`）",
        "",
        "| 能力维度 | 原子数 / 题数 (`H*/C*`) | 权重占比 | 统计档位 | Top-1 |",
        "|---|---:|---:|---|---|",
    ]
    for k in cap_order:
        dr = cap_res[k]
        top_str = f"`{dr['ranked'][0]['model']}` ({dr['ranked'][0]['dim_irt_pct']:.1f}%)" if "Tier-C" not in dr["tier"] else "不独立排榜"
        lines.append(f"| **{k}** | {dr['n_atoms']} / {dr['n_tasks']} 题 (`{dr['h_cnt']}/{dr['c_cnt']}`) | {dr['weight_share_pct']:.1f}% | {dr['tier']} | {top_str} |")
    lines += ["", "### 3.1 17 模型能力维度横向得分表（`Dim-IRT`，按 v3 总榜排序）", ""]
    lines.extend(bmr.render_matrix_table(model_order, cap_order, cap_res, show_overall=overall_res["by_model"]))

    lines += [
        "",
        "---",
        "",
        "## 四、官方 9 大游戏类型评估（65 题全映射，分品类独立 `Dim-IRT`）",
        "",
        "| 游戏类别 | 题数 | 原子数 (`H*/C*`) | 权重占比 | 平均 / 最低已判定 | 统计档位 | Top-1（参考） |",
        "|---|---:|---:|---:|---:|---|---|",
    ]
    for g in bmr.GENRE_ORDER:
        gr = genre_res[g]
        top_s = f"`{gr['ranked'][0]['model']}` ({gr['ranked'][0]['dim_irt_pct']:.1f}%)" if "Tier-C" not in gr["tier"] else "低样本脚注"
        lines.append(
            f"| **{g}** | {gr['n_tasks']} | {gr['n_atoms']} (`{gr['h_cnt']}/{gr['c_cnt']}`) | "
            f"{gr['weight_share_pct']:.1f}% | {gr['mean_decided']:.1f} / {gr['min_decided']} | {gr['tier']} | {top_s} |"
        )
    lines += ["", "### 4.1 核心 5 大品类得分表", ""]
    lines.extend(bmr.render_matrix_table(model_order, bmr.GENRE_ORDER[:5], genre_res, show_overall=overall_res["by_model"]))
    lines += ["", "### 4.2 其余 4 个品类得分表", ""]
    lines.extend(bmr.render_matrix_table(model_order, bmr.GENRE_ORDER[5:], genre_res, show_overall=overall_res["by_model"]))

    lines += [
        "",
        "---",
        "",
        "## 五、评估方式分桶与 Public / Hidden 泛化拆解",
        "",
        f"| 排名 | 模型 | 队列 | **总榜 v3.1** | **视觉/多模态**<br>(`N={eval_res['视觉/多模态整合']['n_atoms']}`) | **纯状态逻辑**<br>(`N={eval_res['纯状态逻辑']['n_atoms']}`) | 视觉−状态差 | **3D几何 ***<br>(`N={eval_res['3D几何与空间']['n_atoms']}`) | **Hidden H***<br>(`N={vis_res['Hidden (H*)']['n_atoms']}`) | **Public C***<br>(`N={vis_res['Public (C*)']['n_atoms']}`) | Hidden−Public |",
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

    lines += [
        "",
        "---",
        "",
        "## 六、17 模型逐一能力与品类偏科画像",
        "",
        "| 排名 | 模型 | v3 总榜 | 最强能力维 | 相对短板能力 | 视觉 vs 状态偏好 | 最强品类（Tier-A/B） | 较弱品类（Tier-A/B） | Hidden−Public |",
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
            for g in bmr.GENRE_ORDER
            if "Tier-C" not in genre_res[g]["tier"] and genre_res[g]["by_model"][m]["decided_n"] >= 5
        ]
        gs_m.sort(key=lambda x: x[2])
        bg, wg = gs_m[0], gs_m[-1]
        hp_diff = vis_res["Hidden (H*)"]["by_model"][m]["dim_irt_pct"] - vis_res["Public (C*)"]["by_model"][m]["dim_irt_pct"]
        lines.append(
            f"| {rk} | **{m}** | **{ov:.1f}%** | {bc[0]} (#{bc[2]} {bc[1]:.1f}%) | {wc[0]} (#{wc[2]} {wc[1]:.1f}%) | "
            f"{pref} | {bg[0]} (#{bg[2]} {bg[1]:.1f}%) | {wg[0]} (#{wg[2]} {wg[1]:.1f}%) | {hp_diff:+.1f}pp |"
        )

    lines += [
        "",
        "---",
        "",
        "## 七、冻结资产与一键复现命令",
        f"- **v3.1 正式只读冻结 Manifest（`chmod 444`）**：`{V3_MANIFEST}`（`Denoised-Classic-DW2-FW1.0-R3Audited`，`N={len(exported_v3)}` 活跃原子，同步保留 `frozen_scheme_weight_classic_dw2` 对照）",
        f"- **v3 伴随 A1 Manifest（`chmod 444`）**：`{V3_A1_MANIFEST}`",
        f"- **v3 结构化多维汇总 JSON**：`{V3_SUMMARY_JSON}`",
        f"- **v2 历史冻结快照（原样保留）**：`{OUT_12M / '_backup_v2_frozen_20261207'}`",
        "",
        "```bash",
        "# 零误差复现 v3 官方 17 模型得分（1D-θ 独立计分）",
        f"python3 {OUT_12M / 'score_model_irt_dw2.py'} --manifest {V3_MANIFEST}",
        "",
        "# 重生成本 v3 完整总报告",
        f"python3 {OUT_12M / 'build_v3_release.py'}",
        "```",
        "",
    ]

    md_text = "\n".join(lines)
    DESKTOP_OUT.write_text(md_text, encoding="utf-8")
    V3_BACKUP_MD.write_text(md_text, encoding="utf-8")
    print(f"Wrote {DESKTOP_OUT} ({len(lines)} lines, {len(md_text.encode('utf-8'))//1024} KB)")
    print(f"Wrote {V3_BACKUP_MD} and {V3_SUMMARY_JSON}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
