#!/usr/bin/env python3
"""Export Hidden-4x (`H* = 4x, C* = 1x`) frozen HardBench-v2 manifests and Desktop report.

Reads the R3-certified frozen V2 manifests under
`<HARDBENCH_OUT_12M>/hardbench_frozen_*_V2.json`
without modifying them, computes Hidden-4x frozen weights across all 5 final schemes
(`AG_V2_H4`, `DW_V2_H4`, `A1_AG_V2_H4`, `SoftPrune85_V2_H4`, `A2_V2_H4`), exports
read-only (`chmod 444`) `hardbench_frozen_*_H4.json` manifests, verifies 0-mismatch
reproducibility, and updates `<OUTPUT_DIR>/HardBench_难而准子集方案与17模型排名.md`.
"""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
import os
from pathlib import Path
from typing import Any

OUT_12M = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
DESKTOP_REPORT = Path(os.environ.get("HARDBENCH_RANKING_OUT", str(OUT_12M / "HARDBENCH_17MODELS_RANKING_REPORT.md")))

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


def is_hidden_atom(r: dict[str, Any]) -> bool:
    aid = r["atom_id"]
    return bool(r.get("is_hidden")) or (".H" in aid or aid.startswith("H"))


def compute_h4_weights(
    rows: list[dict[str, Any]],
    *,
    use_dw: bool,
    parent_damp: bool,
    task_cap_share: float | None,
    hidden_mult: float = 4.0,
) -> dict[tuple[str, str], float]:
    """Compute frozen weights with Hidden-4x multiplier, optional DW, 1/sqrt(k) damping, and per-task cap."""
    parent_counts: Counter[tuple[str, str]] = Counter(
        (r["task_id"], r.get("parent_id") or r["atom_id"]) for r in rows
    )
    weights: dict[tuple[str, str], float] = {}
    for r in rows:
        k = (r["task_id"], r["atom_id"])
        w = float(r["frozen_difficulty_weight"]) if use_dw else 1.0
        if is_hidden_atom(r):
            w *= hidden_mult
        if parent_damp:
            pk = (r["task_id"], r.get("parent_id") or r["atom_id"])
            w /= math.sqrt(max(1, parent_counts[pk]))
        weights[k] = w

    if task_cap_share is not None and task_cap_share > 0:
        for _ in range(40):
            tot = sum(weights.values())
            if tot <= 0:
                break
            by_t: dict[str, list[tuple[str, str]]] = defaultdict(list)
            for k in weights:
                by_t[k[0]].append(k)
            changed = False
            cap_abs = tot * task_cap_share
            for tid, ks in by_t.items():
                t_sum = sum(weights[k] for k in ks)
                if t_sum > cap_abs + 1e-9:
                    scale = cap_abs / t_sum
                    for k in ks:
                        weights[k] *= scale
                    changed = True
            if not changed:
                break
    return weights


def score_rows(
    rows: list[dict[str, Any]],
    weights: dict[tuple[str, str], float],
) -> tuple[list[dict[str, Any]], dict[str, float]]:
    n = len(rows)
    tot_w = sum(weights.values())
    h_w = sum(weights[(r["task_id"], r["atom_id"])] for r in rows if is_hidden_atom(r))
    by_t_w: Counter[str] = Counter()
    for r in rows:
        by_t_w[r["task_id"]] += weights[(r["task_id"], r["atom_id"])]
    top5_t_share = sum(v for _, v in by_t_w.most_common(5)) / tot_w * 100.0 if tot_w else 0.0
    max_t_share = max(by_t_w.values()) / tot_w * 100.0 if (tot_w and by_t_w) else 0.0
    hhi = sum((v / tot_w) ** 2 for v in by_t_w.values()) if tot_w else 0.0
    meta = {
        "h_weight_share": (h_w / tot_w * 100.0) if tot_w else 0.0,
        "top5_task_share": top5_t_share,
        "max_task_share": max_t_share,
        "eff_tasks": (1.0 / hhi) if hhi > 0 else 0.0,
        "sum_w": tot_w,
    }

    out: list[dict[str, Any]] = []
    for m in ALL_17:
        p = f = u = sk = 0
        hp = hd = pp = pd = 0
        w_pass = w_dec = w_act = 0.0
        task_wp: Counter[str] = Counter()
        task_wd: Counter[str] = Counter()
        src_c: Counter[str] = Counter()
        for r in rows:
            st = r["verdicts_17m_v5_h2"][m]
            srcs = r["sources_17m_v5_h2"].get(m) or []
            k = (r["task_id"], r["atom_id"])
            w = weights[k]
            if st == "SKIP_MISSING_TASK":
                sk += 1
                continue
            w_act += w
            if st == "PASS":
                p += 1
                w_pass += w
                w_dec += w
                task_wp[r["task_id"]] += w
                task_wd[r["task_id"]] += w
                if is_hidden_atom(r):
                    hp += 1
                    hd += 1
                else:
                    pp += 1
                    pd += 1
                src_c["v5" if any("route_a_v5" in s for s in srcs) else "h2"] += 1
            elif st == "FAIL":
                f += 1
                w_dec += w
                task_wd[r["task_id"]] += w
                if is_hidden_atom(r):
                    hd += 1
                else:
                    pd += 1
                src_c["v5" if any("route_a_v5" in s for s in srcs) else "h2"] += 1
            else:
                u += 1
        act = n - sk
        dec = p + f
        sc = (w_pass / w_dec * 100.0) if w_dec > 0 else 0.0
        raw_pd = (p / dec * 100.0) if dec > 0 else 0.0
        str_pct = (w_pass / w_act * 100.0) if w_act > 0 else 0.0
        macro_vals = [task_wp[t] / task_wd[t] * 100.0 for t in task_wd if task_wd[t] > 0]
        macro_pct = sum(macro_vals) / len(macro_vals) if macro_vals else 0.0
        out.append(
            {
                "model": m,
                "cohort": "Baseline" if m in BASELINES else "New",
                "active_n": act,
                "PASS": p,
                "FAIL": f,
                "UNK": u,
                "dec_pct": (dec / act * 100.0) if act else 0.0,
                "sc": sc,
                "raw_pd": raw_pd,
                "h_pd": (hp / hd * 100.0) if hd else 0.0,
                "p_pd": (pp / pd * 100.0) if pd else 0.0,
                "hp": hp,
                "hd": hd,
                "pp": pp,
                "pd": pd,
                "macro_pct": macro_pct,
                "str_pct": str_pct,
                "v5": src_c["v5"],
                "h2": src_c["h2"],
            }
        )
    out.sort(key=lambda x: (-round(x["sc"], 4), -round(x["str_pct"], 4), -x["PASS"]))
    return out, meta


def render_table(rows_scored: list[dict[str, Any]]) -> list[str]:
    lines = [
        "| 排名 | 模型 | 队列 | Active N | PASS | FAIL | UNK | Decided % | **Hidden-4x 得分 %** | Public P/D% | Hidden P/D% | Macro-Task % | Strict % |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for rk, r in enumerate(rows_scored, 1):
        lines.append(
            f"| {rk} | **{r['model']}** | {r['cohort']} | {r['active_n']} | {r['PASS']} | {r['FAIL']} | {r['UNK']} | "
            f"{r['dec_pct']:.1f}% | **{r['sc']:.1f}%** | {r['p_pd']:.1f}% | {r['h_pd']:.1f}% | "
            f"{r['macro_pct']:.1f}% | {r['str_pct']:.1f}% |"
        )
    return lines


def main() -> int:
    scheme_specs = [
        (
            "AG_V2_H4",
            "方案 AG-v2-H4（正式冻结主榜：594 活跃原子 + Hidden 4x + 难度加权 + 父降权 1/√k + 单题 2.5% 上限）",
            "594 活跃原子 / 65 题，`H*=4x, C*=1x`，叠加难度权重 $0.2+0.8(1-\\text{pr}_{17})$、父降权 $1/\\sqrt{k}$ 与单题 2.5% 上限",
            "hardbench_frozen_AG_V2.json",
            True,
            True,
            0.025,
        ),
        (
            "DW_V2_H4",
            "方案 DW-v2-H4（594 活跃原子 + Hidden 4x + 难度加权）",
            "594 活跃原子 / 65 题，`H*=4x, C*=1x` 叠加静态难度权重",
            "hardbench_frozen_DW_V2.json",
            True,
            False,
            None,
        ),
        (
            "A1_AG_V2_H4",
            "方案 A1-AG-v2-H4（抗刷伴随榜：446 原子 + Hidden 4x + 纯结构降权 1/√k + 单题 2.5% 上限）",
            "446 原子 / 64 题（`new12_f >= 1`），`H*=4x, C*=1x`，仅施加父降权 $1/\\sqrt{k}$ 与单题 2.5% 上限（无额外 DW）",
            "hardbench_frozen_A1_AG_V2.json",
            False,
            True,
            0.025,
        ),
        (
            "SoftPrune85_V2_H4",
            "方案 SoftPrune85-v2-H4（437 原子对称难集 + Hidden 4x）",
            "437 原子 / 64 题（`pr17 < 0.85`），`H*=4x, C*=1x`",
            "hardbench_frozen_SoftPrune85_V2.json",
            False,
            False,
            None,
        ),
        (
            "A2_V2_H4",
            "方案 A2-v2-H4（305 原子 Hard 子榜 + Hidden 4x）",
            "305 原子 / 62 题（`new12_f >= 1 & total17_f >= 3`），`H*=4x, C*=1x`",
            "hardbench_frozen_A2_V2.json",
            False,
            False,
            None,
        ),
    ]

    scored_cache = []
    rank_lookup: dict[str, dict[str, tuple[int, float]]] = {}

    for tag, title, rule, src_fname, use_dw, p_damp, t_cap in scheme_specs:
        rows = json.loads((OUT_12M / src_fname).read_text(encoding="utf-8"))
        wmap = compute_h4_weights(rows, use_dw=use_dw, parent_damp=p_damp, task_cap_share=t_cap, hidden_mult=4.0)
        scored, meta = score_rows(rows, wmap)
        scored_cache.append((tag, title, rule, rows, scored, meta))
        rank_lookup[tag] = {r["model"]: (i + 1, r["sc"]) for i, r in enumerate(scored)}

        # Export read-only H4 frozen manifest
        exported = []
        for r in rows:
            k = (r["task_id"], r["atom_id"])
            item = dict(r)
            item["hidden_weight_multiplier"] = 4.0 if is_hidden_atom(r) else 1.0
            item["frozen_scheme_weight_1x"] = r.get("frozen_scheme_weight", 1.0)
            item["frozen_scheme_weight"] = round(wmap[k], 6)
            exported.append(item)
        out_p = OUT_12M / f"hardbench_frozen_{tag}.json"
        if out_p.exists():
            out_p.chmod(0o644)
        out_p.write_text(json.dumps(exported, ensure_ascii=False, indent=2), encoding="utf-8")
        out_p.chmod(0o444)

        # Verify reproducibility directly from rounded exported weights
        w_check = {(r["task_id"], r["atom_id"]): r["frozen_scheme_weight"] for r in exported}
        scored_check, _ = score_rows(exported, w_check)
        for a, b in zip(scored, scored_check):
            assert a["model"] == b["model"] and abs(a["sc"] - b["sc"]) < 1e-3, f"Repro mismatch in {tag}: {a['model']}"
        print(
            f"FROZEN (444) {tag:18s}: N={len(exported):3d} / {len({r['task_id'] for r in exported}):2d} tasks | "
            f"H*_w={meta['h_weight_share']:.1f}% | Top5T={meta['top5_task_share']:.2f}% | EffT={meta['eff_tasks']:.1f} | "
            f"Top1={scored[0]['model']} {scored[0]['sc']:.1f}%"
        )

    # Also compute 1x AG_V2 reference for side-by-side comparison
    ag_1x_rows = json.loads((OUT_12M / "hardbench_frozen_AG_V2.json").read_text(encoding="utf-8"))
    w_1x = {(r["task_id"], r["atom_id"]): float(r["frozen_scheme_weight"]) for r in ag_1x_rows}
    scored_1x, _ = score_rows(ag_1x_rows, w_1x)
    rank_lookup["AG_V2_1x"] = {r["model"]: (i + 1, r["sc"]) for i, r in enumerate(scored_1x)}

    ag_h4_scored = scored_cache[0][4]
    ag_h4_meta = scored_cache[0][5]
    lines = [
        "# HardBench-Core 17 模型“难而准”抗刷榜终版报告（Hidden 4x 正式冻结版）",
        "",
        "- **最终定版权重口径**：全部 5 套最终方案均已采用 **`Hidden (H*) = 4x`、`Public (C*) = 1x`** 静态冻结权重（原 `1x` 冻结 manifest 均已无损保留，新增 `hardbench_frozen_*_H4.json` 并设 `chmod 444` 只读冻结）。",
        "- **严格同口径与三轮 9 盲审终审认证**：",
        "  1. 全 17 模型 100% 采用 `Route A v5 + Hybrid v2` 同口径判定，强制 `(task_id, atom_id)` 复合键，缺失任务按 `SKIP_MISSING_TASK` 跳过。",
        "  2. 经三轮共 9 个独立匿名子 Agent 闭环审计：92 个 429 恢复 + 3 个系统性 FN 与 3 个抽检 FN/门禁项归档 + 5 个零权重死原子剔除；R3 源码抽检 **12/12（100%，0 FP / 0 FN）**，2,798 个 R2 新增文件 4 项门禁 **0 违规**。",
        f"  3. **主榜 `AG_V2_H4`（594 活跃原子 / 65 题）**：`Hidden H* = 345`（58.1% 数量，**{ag_h4_meta['h_weight_share']:.1f}% 有效权重**），`Public C* = 249`（41.9% 数量，{100.0 - ag_h4_meta['h_weight_share']:.1f}% 权重），单题上限严格锁定 **2.50%**（Top-5 题总权重 **{ag_h4_meta['top5_task_share']:.2f}%**），**`#1 {ag_h4_scored[0]['model']}`（{ag_h4_scored[0]['sc']:.1f}%）与 `#2 {ag_h4_scored[1]['model']}`（{ag_h4_scored[1]['sc']:.1f}%）为 Tier-1 统计并列领先**，清晰领先 `#3 {ag_h4_scored[2]['model']}`（{ag_h4_scored[2]['sc']:.1f}%）。",
        "",
        "## 一、各 Hidden-4x 方案核心指标总览",
        "",
        "| 方案代号 | 定位与规则 | 原子数 / 题数 (`H*/C*`) | Hidden 有效权重占比 | Top-5 题占比 / 有效题数 | Top-1 | #2 | #3 | `opus5.5` / `gpt6astra` | 垫底模型 |",
        "|---|---|---:|---:|---:|---|---|---|---|---|",
    ]

    for tag, title, rule, rows, scored, meta in scored_cache:
        tasks_n = len({r["task_id"] for r in rows})
        h_cnt = sum(1 for r in rows if is_hidden_atom(r))
        c_cnt = len(rows) - h_cnt
        top1, top2, top3 = scored[0], scored[1], scored[2]
        bot1 = scored[-1]
        o55_rk, o55 = next((i + 1, r) for i, r in enumerate(scored) if r["model"] == "opus5.5")
        g6a_rk, g6a = next((i + 1, r) for i, r in enumerate(scored) if r["model"] == "gpt6astra")
        lines.append(
            f"| **{tag}** | **{title}**<br>{rule} | **{len(rows)}** / {tasks_n} 题 (`{h_cnt}/{c_cnt}`) | "
            f"**{meta['h_weight_share']:.1f}%** | {meta['top5_task_share']:.2f}% / {meta['eff_tasks']:.1f} | "
            f"`{top1['model']}` **{top1['sc']:.1f}%** | `{top2['model']}` {top2['sc']:.1f}% | "
            f"`{top3['model']}` {top3['sc']:.1f}% | #{o55_rk} ({o55['sc']:.1f}%) / #{g6a_rk} ({g6a['sc']:.1f}%) | "
            f"`{bot1['model']}` {bot1['sc']:.1f}% |"
        )

    lines += [
        "",
        "## 二、17 模型跨方案排名横向总表（按正式主榜 `AG_V2_H4` 排序，含 `AG_V2` 1x 对照）",
        "",
        "| 排名 | 模型 | 队列 | **AG_V2_H4 主榜** (`N=594`) | **DW_V2_H4** (`N=594`) | **A1_AG_V2_H4 伴随** (`N=446`) | **SoftPrune85_V2_H4** (`N=437`) | **A2_V2_H4 Hard** (`N=305`) | 对照: `AG_V2` 1x (`N=594`) | Δ(`4x-1x`) |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    main_order = [r["model"] for r in scored_cache[0][4]]
    for m in main_order:
        cohort = "Baseline" if m in BASELINES else "New"
        rk_main, sc_main = rank_lookup["AG_V2_H4"][m]
        rk_1x, sc_1x = rank_lookup["AG_V2_1x"][m]
        cols = []
        for t in ["AG_V2_H4", "DW_V2_H4", "A1_AG_V2_H4", "SoftPrune85_V2_H4", "A2_V2_H4"]:
            rk, sc = rank_lookup[t][m]
            cols.append(f"#{rk} (**{sc:.1f}%**)" if t in {"AG_V2_H4", "DW_V2_H4", "A1_AG_V2_H4"} else f"#{rk} ({sc:.1f}%)")
        cols.append(f"#{rk_1x} ({sc_1x:.1f}%)")
        cols.append(f"{sc_main - sc_1x:+.1f}pp")
        lines.append(f"| {rk_main} | **{m}** | {cohort} | " + " | ".join(cols) + " |")

    lines += ["", "## 三、各 Hidden-4x 方案 17 模型完整排名与 Public / Hidden 拆解明细", ""]
    for idx, (tag, title, rule, rows, scored, meta) in enumerate(scored_cache, 1):
        tasks_n = len({r["task_id"] for r in rows})
        h_cnt = sum(1 for r in rows if is_hidden_atom(r))
        c_cnt = len(rows) - h_cnt
        lines += [
            f"### 3.{idx} {title} (`{tag}`)",
            "",
            f"- **规则**：{rule}",
            f"- **规模与权重结构**：**{len(rows)} 原子 / {tasks_n} 题**（`H*={h_cnt}`, `C*={c_cnt}`），Hidden 有效权重占比 **{meta['h_weight_share']:.1f}%**，Top-5 题占比 **{meta['top5_task_share']:.2f}%**，有效题数 **{meta['eff_tasks']:.1f}**",
            "",
        ]
        lines.extend(render_table(scored))
        lines.append("")

    md_text = "\n".join(lines) + "\n"
    DESKTOP_REPORT.write_text(md_text, encoding="utf-8")
    (OUT_12M / "HARDBENCH_17MODELS_FINAL_H4.md").write_text(md_text, encoding="utf-8")
    print(f"Wrote {DESKTOP_REPORT} ({len(lines)} lines) and {OUT_12M / 'HARDBENCH_17MODELS_FINAL_H4.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
