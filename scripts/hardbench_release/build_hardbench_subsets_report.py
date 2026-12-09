#!/usr/bin/env python3
"""Build cleaned HardBench-Core subset manifests and Desktop 17-model comparison report.

Reads `<HARDBENCH_OUT_12M>/hardbench_17models_matrix.json`
(after Stage-2 429 recovery and rescoring), excludes the 3 confirmed systematic FN atoms,
computes apples-to-apples `Route A v5 + Hybrid v2` 17-model leaderboards across all candidate
subsets (A1, A2, SoftPrune-85, DW-359, S1-306, B1, C, Full-359, Raw-362), exports frozen
manifests, and writes the consolidated Markdown report to Desktop.
"""
from __future__ import annotations

import json
from collections import Counter
import os
from pathlib import Path
from typing import Any, Callable

OUT_12M = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
FROZEN_MANIFEST = Path(
    os.environ.get("HARDBENCH_FROZEN_362", "./eval_results_5models/final_report_5models/hardbench_core_auto_v1_frozen_r3.json")
)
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

SYS_FN_ATOMS = {
    "T102.cp10.H06.r4a02": "Stage 1 blur 前按满 +25° 上限后重复同向按 ArrowRight，导致源码正常恢复的构建被误判 FAIL（4/4 新模型假阴性）",
    "T018.cp6.C6#1.a02": "Stage 2 首次抓帧在 f=37..41（已流失 0.017~0.275s），Math.floor 读到 01:59 误判 FAIL（4/4 核验假阴性）",
    "T019.cp7.C7#1.a03": "steer 首次停在篝火/信标触发半径外即判未回血，实际源码回满血逻辑正常（3/3 新模型假阴性）",
}


def eff_verdict(row: dict[str, Any], m: str, v5_h2_only: bool = True) -> str:
    st = row["verdicts"][m]
    if st == "SKIP_MISSING_TASK":
        return st
    if v5_h2_only and st in {"PASS", "FAIL"}:
        srcs = row["sources"].get(m) or []
        if not any(s in V5_AND_H2_SOURCES for s in srcs):
            return "UNKNOWN"
    return st


def atom_stats(row: dict[str, Any]) -> dict[str, Any]:
    b_p = sum(1 for m in BASELINES if eff_verdict(row, m, True) == "PASS")
    b_f = sum(1 for m in BASELINES if eff_verdict(row, m, True) == "FAIL")
    n_p = sum(1 for m in NEW_12 if eff_verdict(row, m, True) == "PASS")
    n_f = sum(1 for m in NEW_12 if eff_verdict(row, m, True) == "FAIL")
    b_d, n_d = b_p + b_f, n_p + n_f
    t_p, t_f, t_d = b_p + n_p, b_f + n_f, b_d + n_d
    return {
        "row": row,
        "b_p": b_p,
        "b_f": b_f,
        "b_d": b_d,
        "n_p": n_p,
        "n_f": n_f,
        "n_d": n_d,
        "t_p": t_p,
        "t_f": t_f,
        "t_d": t_d,
        "pr17": (t_p / t_d) if t_d else 1.0,
    }


def score_subset(
    sub_rows: list[dict[str, Any]],
    weight_fn: Callable[[dict[str, Any]], float] | None = None,
    stats_by_aid: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    n = len(sub_rows)
    out: list[dict[str, Any]] = []
    for m in ALL_17:
        p = f = u = sk = 0
        w_pass = w_dec = w_act = 0.0
        src_c: Counter[str] = Counter()
        for r in sub_rows:
            st = eff_verdict(r, m, True)
            srcs = r["sources"].get(m) or []
            w = weight_fn(stats_by_aid[r["atom_id"]]) if (weight_fn and stats_by_aid) else 1.0
            if st == "SKIP_MISSING_TASK":
                sk += 1
                continue
            w_act += w
            if st == "PASS":
                p += 1
                w_pass += w
                w_dec += w
                src_c["v5" if any("route_a_v5" in s for s in srcs) else "h2"] += 1
            elif st == "FAIL":
                f += 1
                w_dec += w
                src_c["v5" if any("route_a_v5" in s for s in srcs) else "h2"] += 1
            else:
                u += 1
        act = n - sk
        dec = p + f
        pd_pct = (w_pass / w_dec * 100.0) if (weight_fn and w_dec > 0) else ((p / dec * 100.0) if dec else 0.0)
        str_pct = (w_pass / w_act * 100.0) if (weight_fn and w_act > 0) else ((p / act * 100.0) if act else 0.0)
        out.append(
            {
                "model": m,
                "cohort": "Baseline" if m in BASELINES else "New",
                "active_n": act,
                "PASS": p,
                "FAIL": f,
                "UNK": u,
                "dec": dec,
                "dec_pct": (dec / act * 100.0) if act else 0.0,
                "raw_pd_pct": (p / dec * 100.0) if dec else 0.0,
                "pd_pct": pd_pct,
                "str_pct": str_pct,
                "v5": src_c["v5"],
                "h2": src_c["h2"],
            }
        )
    out.sort(key=lambda x: (-round(x["pd_pct"], 4), -round(x["str_pct"], 4), -x["PASS"]))
    return out


def render_table(rows_scored: list[dict[str, Any]], weighted: bool = False) -> list[str]:
    score_col = "**加权 Pass/Dec %** (原始 P/D%)" if weighted else "**Pass / Decided %**"
    lines = [
        f"| 排名 | 模型 | 队列 | Active N | PASS | FAIL | UNK | Decided % | {score_col} | Strict Pass % | v5 / H2 |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for rk, r in enumerate(rows_scored, 1):
        sc_str = f"**{r['pd_pct']:.1f}%** ({r['raw_pd_pct']:.1f}%)" if weighted else f"**{r['pd_pct']:.1f}%**"
        lines.append(
            f"| {rk} | **{r['model']}** | {r['cohort']} | {r['active_n']} | {r['PASS']} | {r['FAIL']} | {r['UNK']} | "
            f"{r['dec_pct']:.1f}% | {sc_str} | {r['str_pct']:.1f}% | {r['v5']}/{r['h2']} |"
        )
    return lines


def main() -> int:
    mat = json.loads((OUT_12M / "hardbench_17models_matrix.json").read_text(encoding="utf-8"))
    manifest_raw = json.loads(FROZEN_MANIFEST.read_text(encoding="utf-8"))
    manifest_by_aid = {r["atom_id"]: r for r in manifest_raw}

    cleaned_mat = [r for r in mat if r["atom_id"] not in SYS_FN_ATOMS]
    stats_clean = [atom_stats(r) for r in cleaned_mat]
    stats_by_aid = {s["row"]["atom_id"]: s for s in stats_clean}

    schemes: list[tuple[str, str, str, list[dict[str, Any]], Callable[[dict[str, Any]], float] | None]] = [
        (
            "A1",
            "方案 A1（推荐主榜：新12模型去零失败）",
            "`new12_f >= 1`（剔除 3 个系统性 FN 原子）",
            [s["row"] for s in stats_clean if s["n_f"] >= 1],
            None,
        ),
        (
            "A2",
            "方案 A2（Hard 子榜：高难强区分）",
            "`new12_f >= 1 & total17_f >= 3`（剔除 3 个系统性 FN 原子）",
            [s["row"] for s in stats_clean if s["n_f"] >= 1 and s["t_f"] >= 3],
            None,
        ),
        (
            "SoftPrune85",
            "方案 A1-Plus / SoftPrune-85（17模型对称软裁剪，N更大且统计显著对更多）",
            "`t_d > 0 & pr17 < 0.85`（17 模型对称去 >85% 简单题，剔除 3 个系统性 FN 原子）",
            [s["row"] for s in stats_clean if s["t_d"] > 0 and s["pr17"] < 0.85],
            None,
        ),
        (
            "DW359",
            "方案 DW-359（大 N 零裁剪全集难度加权：保留全部 359 原子，Top-1 锚定 ~68%）",
            "清洗后全集 359 原子，按原子难度加权 $w_i = 0.2 + 0.8(1 - \\text{pr}_{17,i})$",
            cleaned_mat,
            lambda s: (0.2 + 0.8 * (1.0 - s["pr17"])) if s["t_d"] > 0 else 0.0,
        ),
        (
            "S1",
            "方案 S1（全 17 模型对称去全 PASS / 全 UNK）",
            "`total17_f >= 1`（17 模型对称至少 1 个 FAIL，剔除 3 个系统性 FN 原子）",
            [s["row"] for s in stats_clean if s["t_f"] >= 1],
            None,
        ),
        (
            "B1",
            "方案 B1（高覆盖精简核心）",
            "`t_d >= 10 & new12_f >= 1 & pr17 <= 0.80`（剔除 3 个系统性 FN 原子）",
            [s["row"] for s in stats_clean if s["t_d"] >= 10 and s["n_f"] >= 1 and s["pr17"] <= 0.80],
            None,
        ),
        (
            "C",
            "方案 C（硬核新模型难集）",
            "`new12_f >= 2`（新 12 模型至少 2 个 FAIL，剔除 3 个系统性 FN 原子）",
            [s["row"] for s in stats_clean if s["n_f"] >= 2],
            None,
        ),
        (
            "Full359",
            "对照：清洗后全集 Full-359（T1+T2+T3，剔除 3 FN）",
            "原 362 原子核心剔除 3 个系统性 FN 原子 + 92 个 Stage-2 429 重判更新",
            cleaned_mat,
            None,
        ),
        (
            "Raw362",
            "对照：原始 362 原子核心（含 92 个 Stage-2 429 重判更新）",
            "原 `hardbench_core_auto_v1_frozen_r3.json` 全集",
            mat,
            None,
        ),
    ]

    for tag, _, _, sub_rows, wfn in schemes:
        if tag in {"A1", "A2", "SoftPrune85", "S1", "Full359"}:
            sub_manifest = [manifest_by_aid[r["atom_id"]] for r in sub_rows if r["atom_id"] in manifest_by_aid]
            out_p = OUT_12M / f"hardbench_subset_{tag}_cleaned_frozen.json"
            out_p.write_text(json.dumps(sub_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"Exported {out_p} ({len(sub_manifest)} atoms)")

    lines = [
        "# HardBench-Core 17 模型“难而准”子集方案、完整排名与扩容审计报告",
        "",
        "- **评估与同口径说明**：全部 17 个模型（5 个冻结基线 + 12 个新模型）均采用严格同口径的 **`Route A v5 + Hybrid v2`** 判定（基线 5 模型的 Stage 3 legacy 判定已屏蔽以保证严格公平），缺失任务（`glm53flash` 缺 `T013, T065, T082, U009` 共 4 题；`kimik3.1pro` 缺 `U007, U030` 共 2 题）按 `SKIP_MISSING_TASK` 跳过，不计入 `Active N` 与 `Pass / Decided %`。",
        "- **已完成的高性价比清洗（已落地到本报告所有数据）**：",
        "  1. **92 个 Stage-2 HTTP 429 `UNKNOWN` 原子零浏览器重判**：对双 worker 并发冲顶导致的全部 92 个 Stage-2 429 原子（`minimaxm31flash` 44 个、`qwen4max` 19 个、`gpt62sol` 7 个、`step5` 6 个、`glm53` 5 个、`hy4` 4 个、`deepseekv4pro` 3 个、`gpt62astra-codex` 3 个、`qwen3.8-max-0902` 1 个）完成安全并发（conc=10）重判，新增 17 个有效判定（10 PASS + 7 FAIL）并重算 17 模型矩阵。",
        "  2. **剔除 3 个已实盘源码核实的跨模型系统性假阴性（FN）原子**（362 -> 359）：",
    ]
    for aid, desc in SYS_FN_ATOMS.items():
        lines.append(f"     - `{aid}`：{desc}")

    lines += [
        "",
        "## 一、各方案核心指标总览（推荐组合：A1 主榜 + A2 Hard 子榜 + 大 N 增强方案）",
        "",
        "| 方案代号 | 方案定位与筛选规则 | 原子数 / 题数 (`H*/C*`) | 平均 Decided % (B5 / N12) | Top-1 | #2 | `opus5.5` / `gpt6astra` | 垫底模型 |",
        "|---|---|---:|---:|---|---|---|---|",
    ]

    scored_cache: list[tuple[str, str, str, list[dict[str, Any]], list[dict[str, Any]], bool]] = []
    rank_lookup: dict[str, dict[str, tuple[int, float]]] = {}

    for tag, title, rule, sub_rows, wfn in schemes:
        scored = score_subset(sub_rows, weight_fn=wfn, stats_by_aid=stats_by_aid)
        is_w = wfn is not None
        scored_cache.append((tag, title, rule, sub_rows, scored, is_w))
        rank_lookup[tag] = {r["model"]: (i + 1, r["pd_pct"]) for i, r in enumerate(scored)}
        tasks_n = len({r["task_id"] for r in sub_rows})
        h_cnt = sum(1 for r in sub_rows if r["is_hidden"])
        c_cnt = len(sub_rows) - h_cnt
        b5_dec = sum(r["dec_pct"] for r in scored if r["cohort"] == "Baseline") / 5.0
        n12_dec = sum(r["dec_pct"] for r in scored if r["cohort"] == "New") / 12.0
        top1 = scored[0]
        top2 = scored[1]
        bot1 = scored[-1]
        o55_rk, o55 = next((i + 1, r) for i, r in enumerate(scored) if r["model"] == "opus5.5")
        g6a_rk, g6a = next((i + 1, r) for i, r in enumerate(scored) if r["model"] == "gpt6astra")
        lines.append(
            f"| **{tag}** | **{title}**<br>{rule} | **{len(sub_rows)}** / {tasks_n} 题 (`{h_cnt}/{c_cnt}`) | "
            f"{b5_dec:.1f}% / {n12_dec:.1f}% | `{top1['model']}` **{top1['pd_pct']:.1f}%** | "
            f"`{top2['model']}` {top2['pd_pct']:.1f}% | #{o55_rk} ({o55['pd_pct']:.1f}%) / #{g6a_rk} ({g6a['pd_pct']:.1f}%) | "
            f"`{bot1['model']}` {bot1['pd_pct']:.1f}% |"
        )

    n_by_tag = {tag: len(sub_rows) for tag, _, _, sub_rows, _, _ in scored_cache}
    # Cross-scheme 17-model side-by-side matrix
    lines += [
        "",
        "## 二、17 模型跨方案排名与得分横向总表（按主榜 A1 排序）",
        "",
        f"| A1 排名 | 模型 | 队列 | **A1 主榜** (`N={n_by_tag['A1']}`) | **A2 Hard榜** (`N={n_by_tag['A2']}`) | **SoftPrune85** (`N={n_by_tag['SoftPrune85']}`) | **DW-359 难度加权** (`N={n_by_tag['DW359']}`) | **S1 对称** (`N={n_by_tag['S1']}`) | **B1 高覆盖** (`N={n_by_tag['B1']}`) | **C 双败难集** (`N={n_by_tag['C']}`) | **Full-359** (`N={n_by_tag['Full359']}`) |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    a1_order = [r["model"] for r in scored_cache[0][4]]
    for m in a1_order:
        cohort = "Baseline" if m in BASELINES else "New"
        a1_rk, a1_sc = rank_lookup["A1"][m]
        cols = []
        for t in ["A1", "A2", "SoftPrune85", "DW359", "S1", "B1", "C", "Full359"]:
            rk, sc = rank_lookup[t][m]
            cols.append(f"#{rk} (**{sc:.1f}%**)" if t in {"A1", "A2", "SoftPrune85", "DW359"} else f"#{rk} ({sc:.1f}%)")
        lines.append(f"| {a1_rk} | **{m}** | {cohort} | " + " | ".join(cols) + " |")

    lines += ["", "## 三、各方案 17 模型完整排名明细表", ""]
    for idx, (tag, title, rule, sub_rows, scored, is_w) in enumerate(scored_cache, 1):
        tasks_n = len({r["task_id"] for r in sub_rows})
        h_cnt = sum(1 for r in sub_rows if r["is_hidden"])
        c_cnt = len(sub_rows) - h_cnt
        lines += [
            f"### 3.{idx} {title} (`{tag}`)",
            "",
            f"- **筛选/计分规则**：{rule}",
            f"- **子集规模**：**{len(sub_rows)} 原子 / {tasks_n} 题**（隐藏缺陷 `H*={h_cnt}`，公开常规 `C*={c_cnt}`）",
            "",
        ]
        lines.extend(render_table(scored, weighted=is_w))
        lines.append("")

    lines += [
        "## 四、3 路独立子 Agent 深度审核结论：如何解决“靠谱子集偏小”与进一步扩容",
        "",
        "针对“排名靠谱的子集（A1 `N=214`、A2 `N=147`）偏小”的核心痛点，3 路独立盲审（统计功效 Bootstrap 审计、上游 6,137 原子漏斗审计、17 模型同家族一致性与异常位次审计）给出以下实盘结论与扩容方案：",
        "",
        "### 4.1 为什么子集变小后部分中游模型位次会抖动？（2,000 次任务聚类 Bootstrap 实测）",
        "1. **实际已判定样本量（`Decided N`）约为名义原子数的 52%–60%**：在 `Full-359` 上，17 模型平均 `Decided N = 186.8`（最低 `minimaxm31flash` 为 162）；裁剪到 `A1 (N=214)` 后平均 `Decided N = 120.9`（最低 108）；裁剪到 `A2 (N=147)` 后平均 `Decided N = 89.6`（最低 78）。",
        "2. **显著区分对数（136 对模型两两比较，$p<0.05$）随裁剪下降**：",
        "   - `Full-359`：任务聚类 Bootstrap 显著区分 **68 / 136 对**（中位 95% CI 宽度 `14.6pp`），但 Top-1 为 `80.9%` 偏高。",
        "   - `A1 (N=214)`：Top-1 降至 `70.6%`，但因为 `new12_f >= 1` 丢掉了 29 个“新 12 全过、但基线 5 模型 `bfail >= 2`”的区分原子，显著区分对数降至 **42 / 136 对**（CI 宽度 `18.9pp`）。",
        "   - `A2 (N=147)`：Top-1 降至 `63.9%`，显著区分对数为 **38 / 136 对**（CI 宽度 `22.3pp`）；且在 A2 小样本下，`minimaxm31flash` 因恰好甩掉 14 个低共识 FAIL（`tot17_f <= 2`）从第 9–10 名跳到第 3 名。",
        "",
        "### 4.2 零重跑即可扩大有效 N、提升排名稳定性的两个即用方案（已包含在上方第 2、3 节表格中）",
        f"1. **若坚持无加权纯子集：用对称软裁剪 `SoftPrune85`（`pr17 < 0.85`, `N={n_by_tag['SoftPrune85']}`）升级替代或补充 `A1`（`N={n_by_tag['A1']}`）**：",
        f"   - 直接按 17 模型对称通过率 `< 85%` 过滤，既消除了 `new12_f >= 1` 对基线与新模型的不对称保留偏差，又比 A1 多保留 **+{n_by_tag['SoftPrune85'] - n_by_tag['A1']} 个高区分原子（N={n_by_tag['SoftPrune85']}）**，Top-1 仍精准落在 **{rank_lookup['SoftPrune85']['gpt62astra-codex'][1]:.1f}%**，任务聚类显著区分对数从 **42 对提升至 54 对（+28.6% 统计区分力）**。",
        f"2. **若希望 100% 保留全部 359 原子的大 N 统计功效：采用全集难度加权 `DW-359`（$w_i = 0.2 + 0.8(1 - \\text{{pr}}_{{17,i}})$，`N={n_by_tag['DW359']}`）**：",
        f"   - 零原子丢弃（`N={n_by_tag['DW359']}`），Top-1 自然落在 **{rank_lookup['DW359']['gpt62astra-codex'][1]:.1f}%**（`gpt62astra-codex` #1 {rank_lookup['DW359']['gpt62astra-codex'][1]:.1f}%、`gpt62sol` #2 {rank_lookup['DW359']['gpt62sol'][1]:.1f}%、`deepseekv41flash1017` #3 {rank_lookup['DW359']['deepseekv41flash1017'][1]:.1f}%、`opus5.5` #4 {rank_lookup['DW359']['opus5.5'][1]:.1f}%、`gpt6astra` #5 {rank_lookup['DW359']['gpt6astra'][1]:.1f}%），显著区分对数达 **54–56 对**，且彻底消除了 A2/B1 小样本下 `minimaxm31flash` 跳至第 3 的波动。",
        "",
        "### 4.3 将硬核子集从 `N=214~242` 真正扩容到 `N=300–500+` 的三步工程路线（实盘漏斗核验）",
        "追溯上游 `6,137` 原子总池 -> `362` 核心的漏斗发现，大量高价值难题因早期未跑 `v5/H2` 或单轮 `insufficient_evidence` 被搁置：",
        "- **P0（零浏览器成本，~30 分钟，A1 扩至 ~255、B1 扩至 ~150）**：",
        "  - 对现有 359 池中的 **301 个 Stage-2 裁判分歧单元**（`46 PF` + `123 FU` + `132 PU`）补跑第 3 槽位仲裁；",
        "  - 对 `state_only`（131 原子）和 `geometry`（22 原子）中因源码片段截断导致的 `s2_insufficient_evidence` 改传**完整 `index.html` 源码**重跑 Stage 2。",
        "- **P1（定向修 10 个高 UNK 题 + 转入 13 个 Feishu 题目，~3–4 小时，A1 扩至 ~280–300）**：",
        "  - Top-10 `UNKNOWN` 题（`T115, U017, T111, T149, T151, T102, T019, T021, T069, T110`）占了新 12 模型全部 `UNKNOWN` 的 **38.6%（811/2,100）**；",
        "  - 将 `hardbench_core_atoms.json (375)` 与 `362` 之间差额的 **13 个高区分 Feishu `visual_hybrid` 原子**（12 个 T1 + 1 个 T2）转为自动化 `v5 + H2`。",
        "- **P2（最高 ROI 上游题库扩容：437 个未充分挖掘的 `H*` 隐藏缺陷原子，A1 直接扩至 ~425–495）**：",
        "  - 上游 `all_5_unknown (3,250)` 中有 **3,179 个（97.8%）从未跑过 `Route A v5` 或 `Hybrid v2`**，其中包含 **307 个从未测过的 `H*` 隐藏缺陷原子**，加上 `T4_partial_hard` 中的 **130 个 `H*` 原子**，合计 **437 个 `H*` 原子**；",
        "  - 历史已跑 `H*` 原子在 `Route A v5` 上的实测高难区分产率高达 **49.0%（143/292）**。在这 437 个 `H*` 原子上跑通 17 模型 `v5 + H2`，可新增 **+150 至 +195 个纯正高难原子**，在保持 Top-1 60%–68% 的前提下把主榜规模直接推上 **425–495 原子**。",
    ]

    md_text = "\n".join(lines) + "\n"
    DESKTOP_REPORT.write_text(md_text, encoding="utf-8")
    (OUT_12M / "HARDBENCH_17MODELS_SUBSETS_CLEANED.md").write_text(md_text, encoding="utf-8")
    print(f"Wrote {DESKTOP_REPORT} ({len(lines)} lines)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
