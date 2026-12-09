#!/usr/bin/env python3
"""Build Multi-Dimensional 17-Model HardBench-Core v2 Report & JSON Breakdown.

Uses the official frozen manifest:
  `<HARDBENCH_OUT_12M>/hardbench_frozen_AG_V2_H4_IRT_DW2.json`
  (594 active atoms across 65 tasks, frozen `frozen_irt_beta` & `frozen_scheme_weight`).

Implements the statistically certified **Per-Dimension 1D `Dim-IRT` (`reg = 0.50`, prior = `0.0`)**
estimator (eliminating global-theta leakage while preserving frozen-beta difficulty debiasing)
plus `Raw DW2` companion diagnostics and three-tier sample-size gating:
  - Tier A (Full Standalone): N_atoms >= 60, N_tasks >= 10, min_Dec >= 30
  - Tier B (Moderate-N / Wide CI): 30 <= N_atoms < 60 or 5 <= N_tasks < 10 or 15 <= min_Dec < 30
  - Tier C (Low-N Indicative — Do Not Rank): N_atoms < 30 or N_tasks < 5 or min_Dec < 15

Produces four orthogonal analytical views:
  1. Official Overall Leaderboard (`IRT-DW2`, N=594) + Visibility Split (`Hidden H*` vs `Public C*`)
  2. Capability Dimensions (5 MECE axes: Core Mechanics, Physics/Collision/Timing, Controls/Input,
     Visuals/3D/UI-HUD, and Audio [Low-N footnote])
  3. Evaluation-Method Buckets (`Visual/Multimodal` merged, `State-Only`, `Geometry/Spatial`, `Audio` footnote)
  4. Official 9-Genre Game Breakdown (`动作冒险`, `体育竞技`, `竞速驾驶`, `射击战斗`, `策略指挥`,
     `模拟经营`, `益智解谜`, `探索生存`, `休闲与节奏`)

Outputs:
  - `<OUTPUT_DIR>/HardBench_17模型多维度评估报告.md`
  - `<HARDBENCH_OUT_12M>/HARDBENCH_17MODELS_MULTIDIM_REPORT.md`
  - `<HARDBENCH_OUT_12M>/hardbench_17models_multidim_summary.json`
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
import os
from pathlib import Path
from typing import Any

OUT_12M = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
MANIFEST = OUT_12M / "hardbench_frozen_AG_V2_H4_IRT_DW2.json"
DESKTOP_MD = Path(os.environ.get("HARDBENCH_MULTIDIM_OUT", str(OUT_12M / "HARDBENCH_17MODELS_MULTIDIM_REPORT.md")))
BACKUP_MD = OUT_12M / "HARDBENCH_17MODELS_MULTIDIM_REPORT.md"
SUMMARY_JSON = OUT_12M / "hardbench_17models_multidim_summary.json"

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
IRT_REG = 0.50

# Official 9-genre mapping for all 65 tasks in AG_V2_H4_IRT_DW2
TASK_TO_GENRE: dict[str, str] = {
    # 1. 动作冒险 (Action-Adventure)
    "T003": "动作冒险",  # 早餐桌冲刺 (3D platformer dash)
    "T008": "动作冒险",  # Museum Heist 3D (stealth heist)
    "T013": "动作冒险",  # Emberwing Hunt (3rd-person ARPG boss)
    "T014": "动作冒险",  # Jade Blade (武侠群战)
    "T019": "动作冒险",  # Stormcaller Spire (ARPG)
    "T051": "动作冒险",  # Rimefall Oath (双架势 ARPG)
    "T059": "动作冒险",  # Belt City Brawl (横版/3D格斗清版)
    "T089": "动作冒险",  # Vertical Limit (极限攀爬/动作)
    "T093": "动作冒险",  # Chainbound Twins (双子锁链动作)
    "T097": "动作冒险",  # Inkbound Realm (动作冒险)
    "T099": "动作冒险",  # Polarity Blade (极刃骑士)
    "T108": "动作冒险",  # COLOSSUS ASCENT (巨像攀越)
    "T121": "动作冒险",  # MOONLIT MANOR (庄园夜潜)
    "T149": "动作冒险",  # Rope Bridge Escape 3D (绳索桥逃生)
    # 2. 体育竞技 (Sports)
    "T009": "体育竞技",  # Stadium Football 3D
    "T010": "体育竞技",  # Powder Line (3D 单板滑雪)
    "T011": "体育竞技",  # Shuttle Ace (羽毛球单打)
    "T016": "体育竞技",  # Paddle Masters (乒乓球单打)
    "T020": "体育竞技",  # Baseline Open (网球单打)
    "T021": "体育竞技",  # Center Court Volleyball (3v3 排球)
    "T062": "体育竞技",  # CANVAS KINGS (拳台之王)
    "T073": "体育竞技",  # Ironbell Ring (铁铃拳馆)
    "T098": "体育竞技",  # LONGBOW MARKS (长弓射箭竞技)
    "T102": "体育竞技",  # BOARDWALK SHUFFLE (沙狐球)
    "T110": "体育竞技",  # EIGHTBALL HUSTLE (中式八球)
    "T115": "体育竞技",  # HORSESHOE HAVEN (庭院马蹄铁)
    # 3. 竞速驾驶 (Racing & Driving)
    "T017": "竞速驾驶",  # Chrome Fury (暴力摩托)
    "T063": "竞速驾驶",  # Drift Circuit (霓环赛道)
    "T100": "竞速驾驶",  # STEPPE STRIDER (荒原捷足竞速)
    "U007": "竞速驾驶",  # Alpine Flight Simulator 3D (飞行驾驶)
    "U019": "竞速驾驶",  # Rally Evolve 3D (拉力赛)
    "U032": "竞速驾驶",  # Neon Sprint (霓虹冲刺竞速)
    # 4. 射击战斗 (Shooting & Combat)
    "T012": "射击战斗",  # Broadside (风帆海战炮击)
    "T018": "射击战斗",  # Steel Thunder (坦克 3D 大战)
    "T065": "射击战斗",  # Dropzone Protocol (战术大逃杀射击)
    "T069": "射击战斗",  # Ghostline Duel (废墟对狙)
    "T075": "射击战斗",  # Longshot Ridge (狙击渗透)
    "T082": "射击战斗",  # Ruinfall Protocol (关卡制射击)
    "T161": "射击战斗",  # CROWNWake — BLACK SAIL (海战炮击)
    "U030": "射击战斗",  # drop_circuit_fps_3d (FPS)
    # 5. 策略指挥 (Strategy & Command)
    "T026": "策略指挥",  # Starline Dispatch (星轨夜航调度)
    "T066": "策略指挥",  # Emberhold Defense (昼夜守篝火塔防)
    "T122": "策略指挥",  # OVERWATCH VECTOR (预警机大队指挥)
    "T151": "策略指挥",  # Scout Network 3D (图搜索+通信调度)
    "T154": "策略指挥",  # Traffic Command 3D (交通指挥调度)
    "U009": "策略指挥",  # 警戒 (RTS 基地/部队指挥)
    # 6. 模拟经营 (Simulation & Management)
    "T025": "模拟经营",  # Skylark Angler (云海垂钓飞艇)
    "T067": "模拟经营",  # Fogwharf Fishing (雾埠夜钓)
    "T070": "模拟经营",  # Griffon Post (狮鹫驿站邮路)
    "T105": "模拟经营",  # BRIGHTMANE REVUE (马戏大帐篷驯兽演出)
    "T111": "模拟经营",  # EMBERWATCH (消防救援模拟)
    "T165": "模拟经营",  # PAPERFOLD COURIER (折纸信差投递)
    "U037": "模拟经营",  # 咖啡厅经营
    # 7. 益智解谜 (Puzzle)
    "T023": "益智解谜",  # Chrono Echo Vault (时间残影解谜)
    "T027": "益智解谜",  # Terra Golem (塑地魔像地形解谜)
    "T035": "益智解谜",  # Ironspan Crossing (铁骨桥匠建桥解谜)
    "T113": "益智解谜",  # FROZEN TESTIMONY (冻结时刻的宅邸推理/解谜)
    # 8. 探索生存 (Exploration & Survival)
    "T072": "探索生存",  # Hush Corridor (医院恐怖追逐逃生)
    "T090": "探索生存",  # Whisper Manor (低语庄园烛光恐怖探索)
    "T091": "探索生存",  # AEGEAN ODYSSEY (爱琴奥德赛航海探索)
    "T124": "探索生存",  # PEARLBACK TIDES (潮汐群岛探索)
    "T145": "探索生存",  # Expedition Survival 3D (远征生存)
    "U017": "探索生存",  # island_survival_3d (海岛生存建造)
    # 9. 休闲与节奏 (Casual & Rhythm)
    "T086": "休闲与节奏",  # Tightrope Gala (云端走索平衡休闲)
    "T092": "休闲与节奏",  # Cadence Blade (节律之刃·节拍剑斗)
}

GENRE_ORDER = [
    "动作冒险",
    "体育竞技",
    "射击战斗",
    "探索生存",
    "策略指挥",
    "竞速驾驶",
    "模拟经营",
    "益智解谜",
    "休闲与节奏",
]

# Deterministic MECE Capability Classifier (v3 tightened: match `check` only, no parent_name/expect leakage)
PAT_AUDIO = re.compile(
    r"(音频|音效|声效|配乐|背景音|静音|音量|声音按钮|声音切换|节拍音|无线电提示音|WebAudio|AudioContext|\baudio\b|\bsound\b|\bsfx\b|\bmute\b|\bbgm\b)",
    re.I,
)
PAT_UI_PRIORITY = re.compile(
    r"(说明.*可见|完整可见|完整读到|可读|裁切|遮挡|重叠|穿帮|动画|转身动作|特效|粒子|光照|阴影|镜头|视角|HUD|文案|清除.*文案)",
    re.I,
)
PAT_CTRL = re.compile(
    r"(按键|键位|键盘|鼠标|指针|焦点|失焦|长按|连按|重复触发|同时按|松开|输入|瞄准|操控|快捷键|暂停键|热键|聚焦|点击|拖拽|滚轮|手柄|\bblur\b|\bfocus\b|\bkeydown\b|\bkeyup\b|\bpointer\b|pointerlock|e\.repeat|\bTab\b|\bEnter\b|\bSpace\b|\bEsc\b|\bEscape\b|Shift|WASD|ArrowLeft|ArrowRight|ArrowUp|ArrowDown|Key[A-Z])",
    re.I,
)
PAT_PHYS = re.compile(
    r"(固定步长|帧率|长帧|慢帧|掉帧|确定性|时间步|累计器|速度|加速度|重力|物理|碰撞|穿模|穿透|边界|越界|坐标|高度|距离|半径|弹道|抛物线|轨迹|风力|张力|断裂|浮力|摩擦|漂移|回弹|击退|夹角|3D|三维|地形|台阶|楼梯|墙体|障碍|斜坡|固定时间|气流|竖直|携升|跌落|accumulator|fixed.?step|determinis|\bdt\b|\bfps\b|\brAF\b|collider|hitbox|raycast|clamp|clipping|gravity|velocity)",
    re.I,
)
PAT_VIS = re.compile(
    r"(HUD|UI|画面|视觉|渲染|外观|颜色|着色|材质|贴图|光照|阴影|粒子|特效|动画|镜头|视角|摄像机|相机|遮挡|重叠|穿帮|截断|裁切|排版|布局|界面|弹窗|提示文字|横幅|指示器|准星|血条|进度条|记分牌|计分板|图标|文案|说明.*可见|完整可见|完整读到|可读|滚动查看|canvas|mesh|material|overlay|banner|toast|tooltip|camera|sky|fog|light|shadow|glow|particle)",
    re.I,
)


def is_hidden_atom(r: dict[str, Any]) -> bool:
    aid = r["atom_id"]
    return (
        float(r.get("hidden_weight_multiplier", 1.0)) > 1.5
        or bool(r.get("is_hidden"))
        or ".H" in aid
        or aid.startswith("H")
    )


def classify_capability(r: dict[str, Any]) -> str:
    bkt = r.get("bucket", "")
    a = r.get("atom") or {}
    chk = str(a.get("check") or a.get("text") or "")

    if bkt == "audio" or PAT_AUDIO.search(chk):
        return "音频表现"
    if bkt == "pure_visual":
        return "画面渲染与UI/HUD"
    if bkt == "geometry":
        return "物理、碰撞与时序仿真"
    if PAT_UI_PRIORITY.search(chk):
        return "画面渲染与UI/HUD"
    if PAT_CTRL.search(chk):
        return "操作与交互响应"
    if PAT_PHYS.search(chk):
        return "物理、碰撞与时序仿真"
    if bkt == "visual_plus_source" or PAT_VIS.search(chk):
        return "画面渲染与UI/HUD"
    return "核心机制与状态机规则"


def classify_eval_method(r: dict[str, Any]) -> str:
    bkt = r.get("bucket", "")
    if bkt in {"visual_hybrid", "pure_visual", "visual_plus_source"}:
        return "视觉/多模态整合"
    if bkt == "state_only":
        return "纯状态逻辑"
    if bkt == "geometry":
        return "3D几何与空间"
    return "音频检测"


def sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def solve_1d_theta(verdicts: list[str], betas: list[float], reg: float = IRT_REG) -> float:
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


def score_dimension(sub_rows: list[dict[str, Any]], total_bench_weight: float) -> dict[str, Any]:
    """Compute Per-Dimension 1D Dim-IRT (reg=0.50 -> 0) and Raw DW2 across all 17 models."""
    n_atoms = len(sub_rows)
    n_tasks = len({r["task_id"] for r in sub_rows})
    dim_w = sum(float(r["frozen_scheme_weight"]) for r in sub_rows)
    w_share = (dim_w / total_bench_weight * 100.0) if total_bench_weight else 0.0
    h_cnt = sum(1 for r in sub_rows if is_hidden_atom(r))

    betas = [float(r["frozen_irt_beta"]) for r in sub_rows]
    ws = [float(r["frozen_scheme_weight"]) for r in sub_rows]

    per_model: dict[str, dict[str, Any]] = {}
    dec_counts = []
    for m in ALL_17:
        vm = [r["verdicts_17m_v5_h2"][m] for r in sub_rows]
        p_cnt = sum(1 for st in vm if st == "PASS")
        f_cnt = sum(1 for st in vm if st == "FAIL")
        sk_cnt = sum(1 for st in vm if st == "SKIP_MISSING_TASK")
        dec = p_cnt + f_cnt
        act = n_atoms - sk_cnt
        dec_counts.append(dec)

        theta_d = solve_1d_theta(vm, betas, reg=IRT_REG)
        wp_irt = wa_irt = wp_raw = wd_raw = 0.0
        for r, st, b, w in zip(sub_rows, vm, betas, ws):
            if st == "SKIP_MISSING_TASK":
                continue
            wa_irt += w
            if st == "PASS":
                wp_raw += w
                wd_raw += w
                wp_irt += w
            elif st == "FAIL":
                wd_raw += w
            else:
                if not r.get("zero_unk_imputation"):
                    wp_irt += w * sigmoid(theta_d - b)

        per_model[m] = {
            "model": m,
            "cohort": "Baseline" if m in BASELINES else "New",
            "active_n": act,
            "decided_n": dec,
            "pass_n": p_cnt,
            "fail_n": f_cnt,
            "dec_pct": (dec / act * 100.0) if act else 0.0,
            "theta_d": theta_d,
            "dim_irt_pct": (wp_irt / wa_irt * 100.0) if wa_irt else None,
            "raw_dw2_pct": (wp_raw / wd_raw * 100.0) if wd_raw else None,
        }

    min_dec = min(dec_counts) if dec_counts else 0
    mean_dec = sum(dec_counts) / len(dec_counts) if dec_counts else 0.0

    # Three-tier statistical power gating
    if n_atoms >= 60 and n_tasks >= 10 and min_dec >= 30:
        tier = "Tier-A (独立成榜)"
    elif n_atoms >= 30 and n_tasks >= 5 and min_dec >= 15:
        tier = "Tier-B (宽CI参考)"
    else:
        tier = "Tier-C (低样本脚注)"

    ranked = sorted(
        per_model.values(),
        key=lambda x: (-(x["dim_irt_pct"] if x["dim_irt_pct"] is not None else -1.0), -x["pass_n"]),
    )
    ranks = {r["model"]: i + 1 for i, r in enumerate(ranked)}
    for m, d in per_model.items():
        d["rank"] = ranks[m]

    return {
        "n_atoms": n_atoms,
        "n_tasks": n_tasks,
        "h_cnt": h_cnt,
        "c_cnt": n_atoms - h_cnt,
        "weight_share_pct": round(w_share, 2),
        "mean_decided": round(mean_dec, 1),
        "min_decided": min_dec,
        "tier": tier,
        "ranked": ranked,
        "by_model": per_model,
    }


def render_matrix_table(
    model_order: list[str],
    dim_keys: list[str],
    dim_results: dict[str, dict[str, Any]],
    *,
    show_overall: dict[str, dict[str, Any]] | None = None,
    mask_dec_lt: int = 5,
) -> list[str]:
    hdr_cols = ["排名", "模型", "队列"]
    if show_overall is not None:
        hdr_cols.append("**总榜 IRT-DW2**")
    for k in dim_keys:
        dr = dim_results[k]
        tag = "" if "Tier-A" in dr["tier"] else (" *" if "Tier-B" in dr["tier"] else " †")
        hdr_cols.append(f"**{k}{tag}**<br>(`N={dr['n_atoms']}/{dr['n_tasks']}题`)")
    lines = [
        "| " + " | ".join(hdr_cols) + " |",
        "|---:|---|---|" + ("---:|" * (len(hdr_cols) - 3)),
    ]
    for idx, m in enumerate(model_order, 1):
        cohort = "Baseline" if m in BASELINES else "New"
        row_cols = [str(idx), f"**{m}**", cohort]
        if show_overall is not None:
            ov = show_overall[m]
            row_cols.append(f"**{ov['dim_irt_pct']:.1f}%**")
        for k in dim_keys:
            dr = dim_results[k]
            md = dr["by_model"][m]
            if md["decided_n"] < mask_dec_lt:
                row_cols.append(f"N/A ({md['pass_n']}/{md['decided_n']})")
            elif "Tier-C" in dr["tier"]:
                row_cols.append(f"{md['dim_irt_pct']:.1f}% ({md['pass_n']}/{md['decided_n']})")
            else:
                rk_str = f"#{md['rank']} " if "Tier-A" in dr["tier"] else ""
                row_cols.append(f"{rk_str}**{md['dim_irt_pct']:.1f}%**")
        lines.append("| " + " | ".join(row_cols) + " |")
    return lines


def main() -> int:
    rows = json.loads(MANIFEST.read_text(encoding="utf-8"))
    # Verify 100% of 65 tasks are mapped to the 9 official genres
    all_tids = sorted({r["task_id"] for r in rows})
    unmapped = [t for t in all_tids if t not in TASK_TO_GENRE]
    assert not unmapped, f"Unmapped tasks: {unmapped}"
    assert set(TASK_TO_GENRE.values()) == set(GENRE_ORDER), "Genre mismatch"

    tot_w = sum(float(r["frozen_scheme_weight"]) for r in rows)

    # 1. Overall + Visibility Split
    overall_res = score_dimension(rows, tot_w)
    model_order = [r["model"] for r in overall_res["ranked"]]
    vis_groups = {
        "Hidden (H*)": [r for r in rows if is_hidden_atom(r)],
        "Public (C*)": [r for r in rows if not is_hidden_atom(r)],
    }
    vis_res = {k: score_dimension(v, tot_w) for k, v in vis_groups.items()}

    # 2. Capability Dimensions (5 MECE axes)
    cap_order = [
        "核心机制与状态机规则",
        "物理、碰撞与时序仿真",
        "操作与交互响应",
        "画面渲染与UI/HUD",
        "音频表现",
    ]
    cap_groups: dict[str, list[dict[str, Any]]] = {k: [] for k in cap_order}
    for r in rows:
        cap_groups[classify_capability(r)].append(r)
    cap_res = {k: score_dimension(v, tot_w) for k, v in cap_groups.items()}

    # 3. Evaluation-Method Buckets
    eval_order = ["视觉/多模态整合", "纯状态逻辑", "3D几何与空间", "音频检测"]
    eval_groups: dict[str, list[dict[str, Any]]] = {k: [] for k in eval_order}
    for r in rows:
        eval_groups[classify_eval_method(r)].append(r)
    eval_res = {k: score_dimension(v, tot_w) for k, v in eval_groups.items()}

    # 4. 9 Official Game Genres
    genre_groups: dict[str, list[dict[str, Any]]] = {g: [] for g in GENRE_ORDER}
    for r in rows:
        genre_groups[TASK_TO_GENRE[r["task_id"]]].append(r)
    genre_res = {g: score_dimension(genre_groups[g], tot_w) for g in GENRE_ORDER}

    # Export machine-readable summary JSON
    summary_payload = {
        "manifest": str(MANIFEST),
        "estimator": "Per-Dimension 1D Dim-IRT (reg=0.50 -> 0) with frozen_irt_beta & frozen_scheme_weight",
        "overall": {k: v for k, v in overall_res.items() if k != "by_model"},
        "visibility": {k: {kk: vv for kk, vv in d.items() if kk != "by_model"} for k, d in vis_res.items()},
        "capabilities": {k: {kk: vv for kk, vv in d.items() if kk != "by_model"} for k, d in cap_res.items()},
        "eval_methods": {k: {kk: vv for kk, vv in d.items() if kk != "by_model"} for k, d in eval_res.items()},
        "genres": {k: {kk: vv for kk, vv in d.items() if kk != "by_model"} for k, d in genre_res.items()},
        "task_to_genre": TASK_TO_GENRE,
    }
    SUMMARY_JSON.write_text(json.dumps(summary_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Build Markdown report
    lines = [
        "# HardBench-Core v2 17 模型多维度评估报告（能力维度 × 9 大游戏类型 × 评估方式 × 可见性）",
        "",
        "- **数据底座**：正式冻结版 [hardbench_frozen_AG_V2_H4_IRT_DW2.json](file://<HARDBENCH_OUT_12M>/hardbench_frozen_AG_V2_H4_IRT_DW2.json)（**594 活跃原子 / 65 题**，17 模型严格 `Route A v5 + Hybrid v2` 同口径，`Hidden = 4x`、`DW2.0` + $1/\\sqrt{k}$ + 单题 2.5% 上限）。",
        "- **子维度计分方法（防全局泄露）**：全部子维度均采用 **分维度独立 1D `Dim-IRT`（`reg = 0.50`, 零先验, 复用冻结 $\\beta_i$ 与冻结权重）**——经独立统计审计证实，直接套用全局 $\\theta_m$ 会把跨维度排序相关性虚抬 `+0.149` 并掩盖模型偏科特征，而 `Dim-IRT` 既消除 `UNKNOWN` 幸存者偏差，又完整保留每个模型在不同维度与品类上的真实强弱项。",
        "- **三档样本量展示规范**：",
        "  - 无星标 **`Tier-A（独立成榜）`**：`N >= 60` 原子、`>= 10` 题且最低已判定 `>= 30`（中位 CI `<20pp`，可独立排 1–17 名）。",
        "  - `*` **`Tier-B（宽 CI 参考）`**：`30 <= N < 60` 或 `5–9` 题（展示得分参考，不建议过度解读相邻 1–3 名小差距）。",
        "  - `†` **`Tier-C（低样本脚注，不独立排榜）`**：`N < 30` 或 `< 5` 题，括号内同步附 `PASS/Dec`，单模型 `Dec < 5` 标为 `N/A`。",
        "",
        "## 一、能力维度评估体系（5 维 MECE 划分）",
        "",
        "### 1.1 维度设计与“游戏性/画面美观度/音频”客观边界说明",
        f"- **核心机制与状态机规则**（{cap_res['核心机制与状态机规则']['n_atoms']} 原子 / {cap_res['核心机制与状态机规则']['n_tasks']} 题，权重 {cap_res['核心机制与状态机规则']['weight_share_pct']:.1f}%）：计分、胜负结算、状态重置、AI/刷怪逻辑、道具/技能规则与旧体系残留清理——涵盖**客观可测的玩法闭环与鲁棒性**。",
        f"- **物理、碰撞与时序仿真**（{cap_res['物理、碰撞与时序仿真']['n_atoms']} 原子 / {cap_res['物理、碰撞与时序仿真']['n_tasks']} 题，权重 {cap_res['物理、碰撞与时序仿真']['weight_share_pct']:.1f}%）：固定步长/慢帧累计器、重放确定性、3D 碰撞/穿模/地形几何与弹道轨迹。",
        f"- **操作与交互响应**（{cap_res['操作与交互响应']['n_atoms']} 原子 / {cap_res['操作与交互响应']['n_tasks']} 题，权重 {cap_res['操作与交互响应']['weight_share_pct']:.1f}%）：键位绑定、同向多键/长按防重复、失焦清键、鼠标/指针捕获与焦点响应。",
        f"- **画面渲染与 UI/HUD**（{cap_res['画面渲染与UI/HUD']['n_atoms']} 原子 / {cap_res['画面渲染与UI/HUD']['n_tasks']} 题，权重 {cap_res['画面渲染与UI/HUD']['weight_share_pct']:.1f}%）：HUD 文本与数值呈现、界面防遮挡重叠、材质/粒子/镜头可视反馈。*(注：当前自动化评分点主要覆盖**客观渲染、可读性与防遮挡**；主观“画面美观程度”与主观“游戏性/好玩程度”尚未纳入自动化 VLM 审美打分，需明确区分。)*",
        f"- **音频表现 †**（{cap_res['音频表现']['n_atoms']} 原子 / {cap_res['音频表现']['n_tasks']} 题，权重 {cap_res['音频表现']['weight_share_pct']:.1f}%，`Tier-C` 低样本）：WebAudio 合成覆盖与静音切换，样本量过小仅作脚注展示，不独立排榜。",
        "",
        "### 1.2 17 模型能力维度横向得分表（`Dim-IRT`，按总榜排序）",
        "",
    ]
    lines.extend(render_matrix_table(model_order, cap_order, cap_res, show_overall=overall_res["by_model"]))

    lines += [
        "",
        "## 二、9 大官方游戏类型分类与分品类得分（65 题全映射）",
        "",
        "### 2.1 65 题 → 9 大游戏类型分布总览",
        "",
        "| 游戏类别 | 题数 | 原子数 (`H*/C*`) | 权重占比 | 平均 / 最低已判定 | 统计档位 | 包含题目 ID |",
        "|---|---:|---:|---:|---:|---|---|",
    ]
    for g in GENRE_ORDER:
        gr = genre_res[g]
        tids = sorted({r["task_id"] for r in genre_groups[g]})
        lines.append(
            f"| **{g}** | {gr['n_tasks']} | {gr['n_atoms']} (`{gr['h_cnt']}/{gr['c_cnt']}`) | "
            f"{gr['weight_share_pct']:.1f}% | {gr['mean_decided']:.1f} / {gr['min_decided']} | {gr['tier']} | `{', '.join(tids)}` |"
        )

    lines += [
        "",
        "### 2.2 17 模型分游戏类别得分表（Part 1：核心 5 大高样本品类，按总榜排序）",
        "",
    ]
    lines.extend(render_matrix_table(model_order, GENRE_ORDER[:5], genre_res, show_overall=overall_res["by_model"]))

    lines += [
        "",
        "### 2.3 17 模型分游戏类别得分表（Part 2：其余 4 个中/低样本品类，按总榜排序）",
        "",
    ]
    lines.extend(render_matrix_table(model_order, GENRE_ORDER[5:], genre_res, show_overall=overall_res["by_model"]))

    lines += [
        "",
        "## 三、评估方式分桶与 Public / Hidden 可见性拆解",
        "",
        "- 按统计审校建议，将 `visual_hybrid (295)` + `pure_visual (23)` + `visual_plus_source (7)` 合并为 **视觉/多模态整合（325 原子）**，与 **纯状态逻辑（223 原子）** 构成两个 Tier-A 独立榜；`3D几何与空间 (42)` 标为 Tier-B 宽 CI 参考；`音频检测 (4)` 仅作 Tier-C 脚注。",
        "",
        "### 3.1 17 模型评估方式分桶 & 可见性拆解表（`Dim-IRT`）",
        "",
    ]
    comb_eval_vis = {**eval_res, **vis_res}
    lines.extend(
        render_matrix_table(
            model_order,
            ["视觉/多模态整合", "纯状态逻辑", "3D几何与空间", "Hidden (H*)", "Public (C*)", "音频检测"],
            comb_eval_vis,
            show_overall=overall_res["by_model"],
        )
    )

    # Highlight notable model capability & genre profiles
    lines += [
        "",
        "## 四、关键模型偏科画像与核心洞察",
        "",
    ]
    # Compute top strengths for key models
    for m in ["gpt62sol", "gpt62astra-codex", "opus5.5", "deepseekv41flash1017", "gpt6astra", "kimik3.1pro", "glm53", "deepseekv4pro"]:
        caps_m = [(k, cap_res[k]["by_model"][m]["dim_irt_pct"], cap_res[k]["by_model"][m]["rank"]) for k in cap_order[:4]]
        caps_m.sort(key=lambda x: x[2])
        best_c, worst_c = caps_m[0], caps_m[-1]
        genres_m = [
            (g, genre_res[g]["by_model"][m]["dim_irt_pct"], genre_res[g]["by_model"][m]["rank"])
            for g in GENRE_ORDER
            if "Tier-C" not in genre_res[g]["tier"] and genre_res[g]["by_model"][m]["decided_n"] >= 5
        ]
        genres_m.sort(key=lambda x: x[2])
        best_g, worst_g = genres_m[0], genres_m[-1]
        h_sc = vis_res["Hidden (H*)"]["by_model"][m]["dim_irt_pct"]
        p_sc = vis_res["Public (C*)"]["by_model"][m]["dim_irt_pct"]
        lines.append(
            f"- **`{m}`**（总榜 #{overall_res['by_model'][m]['rank']} `{overall_res['by_model'][m]['dim_irt_pct']:.1f}%`）："
            f"最强能力 **{best_c[0]}**（#{best_c[2]} `{best_c[1]:.1f}%`），相对短板 **{worst_c[0]}**（#{worst_c[2]} `{worst_c[1]:.1f}%`）；"
            f"最强品类 **{best_g[0]}**（#{best_g[2]} `{best_g[1]:.1f}%`），较弱品类 **{worst_g[0]}**（#{worst_g[2]} `{worst_g[1]:.1f}%`）；"
            f"Hidden/Public 差 `{h_sc - p_sc:+.1f}pp`（`{h_sc:.1f}%` vs `{p_sc:.1f}%`）。"
        )
    lines.append("")

    md_text = "\n".join(lines)
    DESKTOP_MD.write_text(md_text, encoding="utf-8")
    BACKUP_MD.write_text(md_text, encoding="utf-8")

    print("=== Capability Dimensions ===")
    for k in cap_order:
        d = cap_res[k]
        print(f"  {k:16s}: N={d['n_atoms']:3d}/{d['n_tasks']:2d}t | w={d['weight_share_pct']:4.1f}% | {d['tier']} | Top1={d['ranked'][0]['model']}({d['ranked'][0]['dim_irt_pct']:.1f}%)")
    print("\n=== 9 Official Genres ===")
    for g in GENRE_ORDER:
        d = genre_res[g]
        print(f"  {g:10s}: N={d['n_atoms']:3d}/{d['n_tasks']:2d}t | w={d['weight_share_pct']:4.1f}% | {d['tier']} | Top1={d['ranked'][0]['model']}({d['ranked'][0]['dim_irt_pct']:.1f}%)")
    print(f"\nWrote {DESKTOP_MD} ({len(lines)} lines) and {SUMMARY_JSON}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
