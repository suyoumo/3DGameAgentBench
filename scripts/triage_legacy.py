#!/usr/bin/env python3
"""triage_legacy.py — 102 个 legacy 题的 seed / retrofit / deprecated 分级处置。

默认 dry-run：打印逐题表 + 汇总，并（重新）生成 benchmarks/LEGACY_TRIAGE.md。
--apply：把 taxonomy 块写入每个 legacy suite.json（幂等，写前 validate_block、写后读回校验）。

用法：
    .venv/bin/python scripts/triage_legacy.py            # dry-run
    .venv/bin/python scripts/triage_legacy.py --apply    # 执行写入
    .venv/bin/python scripts/triage_legacy.py --db data/arena.db

判据分类口径（2026-08-01 实测 102 题断言分布后定稿）：
  - existential：op ∈ {exists, is_number, is_string} 且无 setup（纯状态字段探针）。
  - behavioral：其余全部——含 setup 步骤的断言、值比较算子（>, <, >=, ==, !=,
    increases, decreases, delta_gt, is_true, is_false, matches_regex），以及
    op=None 的 agent 判断言（实测 62 条：7 条带 setup、55 条无 setup，均为
    mode="agent" 的行为检查，归入 behavioral）。
  - 另实测 711 条 criterion 完全没有 assertions 键（纯 LLM/agent 判据），只计入
    n_criteria，不进 existential/behavioral 拆分。

DB 信号（只读）：eval_tasks.suite_id = 题目录名，model_runs.task_id 关联；
n_runs 为全部状态 run 数，avg/max/perfect 仅统计 status='completed' 且 score 非空。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "probe_longhorizon"))

import taxonomy_lint  # noqa: E402

BENCH = ROOT / "benchmarks"
REPORT = BENCH / "LEGACY_TRIAGE.md"

# --- 21 个 change 体系题（已有 taxonomy 块或属 exemplar，永不触碰） ---
CHANGE_FAMILY = {
    "lane_dodger_3d", "ez_breakout_change", "target_range_3d", "neon_racer_3d",
    "tower_siege_3d", "cafe_tycoon_3d", "dungeon_crawler_3d", "fps_arena_3d",
    "duel_arena_3d", "puzzle_chamber_3d", "rhythm_runner_3d", "haunted_hall_3d",
    "museum_heist_3d", "island_survival_3d", "space_docking_3d", "deep_reef_3d",
    "roguelike_tower_3d",
    "aether_sanctum", "apex_circuit", "los_santos_drive", "operation_nightfall",
}

# --- deprecated：分类与理由由上游固定 ---
D1_2D = ["ez_bouncing_balls", "ez_breakout", "ez_color_lab", "ez_memory_match",
         "ez_particle_fountain", "ez_snake", "ez_solar_orbits", "ez_tictactoe",
         "md_blackjack", "md_flappy_bird", "md_fruit_slice", "md_maze_runner",
         "md_platformer", "md_space_invaders", "md_tower_defense", "md_whack_mole"]
D1_REASON = "2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库"

# D2 原名单 11 题；chemistry_lab / clock_assembly 经 safety valve 判为游戏，翻转为 seed（见 FLIPS）。
D2_NOT_GAME = ["audio_synthesizer", "circuit_design", "code_editor",
               "data_viz_dashboard", "drag_drop_ui", "generative_art",
               "neural_network", "network_monitor", "particle_fireworks"]
D2_REASON = "非游戏（工具/可视化/玩具），超出游戏 bench 范围"

D3_DUP = {"dungeon_crawler": "change 版 dungeon_crawler_3d 已存在，旧版退役"}

# D2 safety valve 翻转：读 description + criteria 后判定“明显是游戏（有胜负/计分）”。
FLIPS = {
    "chemistry_lab": "D2 safety-valve 翻转→seed：有 game over（安全点扣完 3 点）与计分"
                     "（每次合成评星 + 总评），是带胜负的实验挑战游戏",
    "clock_assembly": "D2 safety-valve 翻转→seed：有显式 win_condition 判据（表走 10 秒不卡即胜）"
                      "+ 评级 + 备件有限的损伤惩罚，是装配解谜游戏",
}
# D2 中保留 deprecated 的临界题（透明披露，供上游复核）
D2_BORDERLINE_KEPT = {
    "circuit_design": "有 8 关谜题 progression + 每关 pass/fail（truth table 全过），"
                      "偏解谜游戏，但无 lose/score；暂保留 deprecated，上游可复核",
    "neural_network": "3 数据集难度进阶 + 里程碑反馈，但本质是教育可视化沙盒，无胜负计分",
}

# --- retrofit：13 题，按 TASK_TAXONOMY §6 作为 change 题重做素材 ---
RETROFIT = {
    "racing_time_trial": "G2 种子（注意：其历史 1.00 满分不可信——自动驾驶假遥测，官方不予承认）",
    "stealth_infiltration": "G9 种子",
    "stealth_mission": "G9 种子",
    "burj_khalifa": "G15 升级素材", "colosseum": "G15 升级素材",
    "forbidden_city": "G15 升级素材", "great_wall": "G15 升级素材",
    "notre_dame": "G15 升级素材", "parthenon": "G15 升级素材",
    "pyramids_giza": "G15 升级素材", "sagrada_familia": "G15 升级素材",
    "sydney_opera": "G15 升级素材", "taj_mahal": "G15 升级素材",
}

# --- REVIEW：归为 seed，但标注未来 retrofit 候选 + 映射的 G 类目（TASK_TAXONOMY v1.1 §2） ---
REVIEW = {
    "solar_system": ("G15", "教育漫游，近 D2 边界；可作场景漫游种子"),
    "telescope_observatory": ("G15", "观测漫游，近 D2 边界；场景漫游种子"),
    "volcano_geology": ("G15", "地质教育场景，近 D2 边界；场景漫游种子"),
    "visual_novel": ("G15", "叙事互动体验；非典型游戏但有分支/结局"),
    "terrain_sculpting": ("G16", "地形沙盒玩具，近 D2 边界"),
    "traffic_sim": ("G16", "交通模拟经营"),
    "ecosystem_sim": ("G16", "生态模拟沙盒"),
    "physics_sandbox": ("G16", "§G16 种子明确含物理沙盒"),
    "surgery_simulator": ("G16", "操作模拟，近 D2 工具边界"),
    "robot_arm_challenge": ("G10", "机械臂操作≈G10 种子“港口吊运”吊臂物理"),
    "roller_coaster": ("G16", "过山车建造经营（RCT 原型）"),
    "gta5_city": ("G15", "开放城市漫游（或 G4 开阔原野，视任务系统占比）"),
    "tower_defense": ("G7", "塔防；与 tower_defense_3d 题材重复，取其一"),
    "tower_defense_3d": ("G7", "塔防；与 tower_defense 题材重复，取其一"),
    "parkour_runner": ("G6", "跑酷；G6 已有 A 档 lane_dodger_3d，作差异化种子"),
    "fps_shooter": ("G1", "射击；与 fps_arena_3d 题材重复，取其一"),
    "survival_craft": ("G8", "生存建造；与 survival_crafting_base 题材重复"),
    "survival_crafting_base": ("G8", "生存建造；与 survival_craft 题材重复"),
    "space_flight_sim": ("G10", "太空飞行模拟；与 space_docking_3d 题材相邻"),
    "underwater_explorer": ("G15", "海底漫游；与 deep_reef_3d 题材重复，取其一"),
    "zombie_survival": ("G8", "丧尸生存（战斗占比高时亦可归 G1）"),
}

EXISTENTIAL_OPS = {"exists", "is_number", "is_string"}
GLB_RE = re.compile(r"\.glb|\.gltf", re.IGNORECASE)


PARKED = BENCH / "_legacy_unstructured"  # 2026-08-01：无结构 legacy（无 milestones/changes）移放于此


def _iter_suite_dirs():
    """benchmarks/ 顶层 + _legacy_unstructured/ 下的所有题目录。"""
    for d in sorted(BENCH.iterdir()):
        if d.is_dir() and d != PARKED:
            yield d
    if PARKED.is_dir():
        for d in sorted(PARKED.iterdir()):
            if d.is_dir():
                yield d


def _suite_dir(suite_id: str):
    """legacy 题目录：在 benchmarks/ 或 benchmarks/_legacy_unstructured/。"""
    top = BENCH / suite_id
    return top if top.is_dir() else PARKED / suite_id


def discover_legacy() -> tuple[list[str], list[str]]:
    """返回 (legacy 题 id 列表, 无 suite.json 被跳过的目录名列表)。"""
    legacy, skipped = [], []
    for d in _iter_suite_dirs():
        if d.name in CHANGE_FAMILY:
            continue
        if not (d / "suite.json").exists():
            skipped.append(d.name)
            continue
        legacy.append(d.name)
    return legacy, skipped


def classify(suite_id: str) -> tuple[str, str]:
    """返回 (role, reason)。"""
    if suite_id in D1_2D:
        return "deprecated", f"D1: {D1_REASON}"
    if suite_id in D2_NOT_GAME:
        return "deprecated", f"D2: {D2_REASON}"
    if suite_id in D3_DUP:
        return "deprecated", f"D3: {D3_DUP[suite_id]}"
    if suite_id in RETROFIT:
        return "retrofit", RETROFIT[suite_id]
    if suite_id in FLIPS:
        return "seed", FLIPS[suite_id]
    if suite_id in REVIEW:
        g, note = REVIEW[suite_id]
        return "seed", f"REVIEW（未来 retrofit 候选 → {g}）：{note}"
    return "seed", "默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准）"


def suite_metrics(suite_id: str) -> dict:
    raw = (_suite_dir(suite_id) / "suite.json").read_text(encoding="utf-8")
    suite = json.loads(raw)
    n_criteria = n_assert = n_exist = n_behav = n_assets = 0
    for p in suite.get("prompts", []):
        n_assets += len(p.get("expected_assets") or [])
        for c in p.get("criteria", []):
            n_criteria += 1
            for a in c.get("assertions") or []:
                n_assert += 1
                if a.get("op") in EXISTENTIAL_OPS and not a.get("setup"):
                    n_exist += 1
                else:
                    # 值比较 / 带 setup / op=None 的 agent 判行为断言
                    n_behav += 1
    return {
        "n_criteria": n_criteria, "n_assert": n_assert,
        "n_exist": n_exist, "n_behav": n_behav,
        "n_assets": n_assets, "has_glb": bool(GLB_RE.search(raw)),
        "tier": suite.get("difficulty_tier"),
    }


def db_signals(db_path: str) -> dict:
    """只读查询：{suite_id: {n_runs, n_completed, avg, max, n_perfect}}。"""
    uri = f"file:{Path(db_path).resolve()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    rows = con.execute(
        """
        SELECT t.suite_id,
               COUNT(r.id),
               SUM(CASE WHEN r.status = 'completed' AND r.score IS NOT NULL
                        THEN 1 ELSE 0 END),
               AVG(CASE WHEN r.status = 'completed' AND r.score IS NOT NULL
                        THEN r.score END),
               MAX(CASE WHEN r.status = 'completed' AND r.score IS NOT NULL
                        THEN r.score END),
               SUM(CASE WHEN r.status = 'completed' AND r.score >= 0.999
                        THEN 1 ELSE 0 END)
        FROM model_runs r JOIN eval_tasks t ON r.task_id = t.id
        GROUP BY t.suite_id
        """
    ).fetchall()
    con.close()
    out = {}
    for sid, n_runs, n_comp, avg, mx, n_perf in rows:
        out[sid] = {"n_runs": n_runs, "n_completed": n_comp or 0,
                    "avg": avg, "max": mx, "n_perfect": n_perf or 0}
    return out


def fmt_score(x) -> str:
    return "-" if x is None else f"{x:.3f}"


def collect_rows(db_path: str) -> tuple[list[dict], list[str]]:
    legacy, skipped = discover_legacy()
    sig = db_signals(db_path)
    rows = []
    for sid in legacy:
        role, reason = classify(sid)
        m = suite_metrics(sid)
        d = sig.get(sid, {"n_runs": 0, "n_completed": 0, "avg": None, "max": None,
                          "n_perfect": 0})
        rows.append({"suite": sid, "role": role, "reason": reason, **m, **d})
    return rows, skipped


def print_table(rows: list[dict]) -> None:
    hdr = (f"{'suite':26s} {'role':10s} {'crit':>4s} {'asrt':>4s} {'exist':>5s} "
           f"{'behav':>5s} {'asset':>5s} {'glb':3s} {'tier':7s} {'runs':>4s} "
           f"{'comp':>4s} {'avg':>6s} {'max':>6s} {'perf':>4s}  reason")
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        print(f"{r['suite']:26s} {r['role']:10s} {r['n_criteria']:4d} {r['n_assert']:4d} "
              f"{r['n_exist']:5d} {r['n_behav']:5d} {r['n_assets']:5d} "
              f"{'Y' if r['has_glb'] else '-':3s} {str(r['tier']):7s} {r['n_runs']:4d} "
              f"{r['n_completed']:4d} {fmt_score(r['avg']):>6s} {fmt_score(r['max']):>6s} "
              f"{r['n_perfect']:4d}  {r['reason'][:80]}")


def write_report(rows: list[dict], skipped: list[str], mode: str, db_path: str) -> None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    roles = {}
    for r in rows:
        roles[r["role"]] = roles.get(r["role"], 0) + 1
    perfect = [r for r in rows if r["n_perfect"] > 0]
    lines = [
        "# Legacy 102 题分级处置表（seed / retrofit / deprecated）",
        "",
        f"> 生成时间：{now}｜模式：{mode}｜DB：{db_path}",
        f"> 生成命令：`.venv/bin/python scripts/triage_legacy.py{' --apply' if mode == 'apply' else ''}`",
        "> 本文件为生成物，任何模式下都可安全重新生成；分类规则由上游固定，见 "
        "`scripts/triage_legacy.py` 头部与常量。",
        "",
        f"## 汇总：seed {roles.get('seed', 0)} ｜ retrofit {roles.get('retrofit', 0)} ｜ "
        f"deprecated {roles.get('deprecated', 0)}（共 {len(rows)}）",
        "",
        "判据口径：existential = op ∈ {exists, is_number, is_string} 且无 setup；behavioral = "
        "带 setup、值比较算子、或 op=None 的 agent 判行为断言。711 条 criterion 无 assertions "
        "键（纯 agent 判），只计入 crit 列。glb 列 = suite.json 全文引用 .glb/.gltf。"
        "DB 列：runs=全部状态 run 数，comp/avg/max/perf 仅统计 completed 且有分。",
        "",
        "## 逐题表",
        "",
        "| suite | role | crit | asrt | exist | behav | assets | glb | tier | runs | comp | avg | max | perf | reason |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['suite']} | {r['role']} | {r['n_criteria']} | {r['n_assert']} | "
            f"{r['n_exist']} | {r['n_behav']} | {r['n_assets']} | "
            f"{'Y' if r['has_glb'] else '-'} | {r['tier']} | {r['n_runs']} | "
            f"{r['n_completed']} | {fmt_score(r['avg'])} | {fmt_score(r['max'])} | "
            f"{r['n_perfect']} | {r['reason']} |")
    lines += [
        "",
        "## 角色理由",
        "",
        f"### deprecated — D1 2D 家族（{len(D1_2D)}）",
        "",
        f"理由：{D1_REASON}。",
        "",
        "、".join(D1_2D),
        "",
        f"### deprecated — D2 非游戏（{len(D2_NOT_GAME)}，原名单 11 题翻转 2 题后）",
        "",
        f"理由：{D2_REASON}。",
        "",
        "、".join(D2_NOT_GAME),
        "",
        "### deprecated — D3 重复（1）",
        "",
        f"- dungeon_crawler：{D3_DUP['dungeon_crawler']}",
        "",
        f"### retrofit（{len(RETROFIT)}）— 按 TASK_TAXONOMY §6 作为 change 题重做素材",
        "",
    ]
    for s, note in RETROFIT.items():
        lines.append(f"- **{s}**：{note}")
    lines += [
        "",
        "### seed（其余全部）",
        "",
        "默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准，不直接迁移，判据质量不达 v2 标准）。",
        "",
        "## D2 safety valve：翻转与临界披露",
        "",
        "规则：D2 名单逐题读 description/criteria，明显是游戏（有胜负/计分）者翻转为 seed。",
        "",
    ]
    for s, note in FLIPS.items():
        lines.append(f"- **翻转 {s} → seed**：{note}")
    for s, note in D2_BORDERLINE_KEPT.items():
        lines.append(f"- 保留 deprecated 的临界题 **{s}**：{note}")
    lines += [
        "",
        f"## REVIEW：seed 中的未来 retrofit 候选（{len(REVIEW)}）",
        "",
        "| suite | 映射类目 | 备注 |",
        "|---|---|---|",
    ]
    for s, (g, note) in REVIEW.items():
        lines.append(f"| {s} | {g} | {note} |")
    lines += [
        "",
        "## DB 信号观察",
        "",
        f"- 满分（score ≥ 0.999）completed run 题数：{len(perfect)}——"
        + ("、".join(f"{r['suite']}({r['n_perfect']})" for r in perfect) if perfect else "无"),
        "- racing_time_trial 的历史 1.00 满分官方不可信（自动驾驶假遥测），见 retrofit 行。",
        f"- 无 suite.json 被跳过的目录：{('、'.join(skipped)) if skipped else '无'}。",
        "",
    ]
    REPORT.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n报告 → {REPORT.relative_to(ROOT)}")


def taxonomy_block(role: str) -> dict:
    return {"category": None, "change_profile": None, "input_mode": None,
            "difficulty_target": None, "role": role, "counted_in_116": False}


def insert_taxonomy_text(raw: str, block: dict) -> str:
    """把 taxonomy 块文本级插入 suite.json 末尾，不重排既有内容（保留原缩进/换行风格）。"""
    had_newline = raw.endswith("\n")
    body = raw.rstrip()
    if not body.endswith("}"):
        raise ValueError("suite.json 结尾不是 }，无法文本插入")
    body = body[:-1].rstrip()  # 去掉根对象闭括号，剩最后一个属性
    inner = json.dumps({"taxonomy": block}, indent=2,
                       ensure_ascii=False).splitlines()[1:-1]
    new = body + ",\n" + "\n".join(inner) + "\n}"
    return new + ("\n" if had_newline else "")


def apply_blocks(rows: list[dict]) -> None:
    n_written = n_skipped = 0
    for r in rows:
        path = _suite_dir(r["suite"]) / "suite.json"
        raw = path.read_text(encoding="utf-8")
        suite = json.loads(raw)
        block = taxonomy_block(r["role"])
        errs = taxonomy_lint.validate_block(block)
        if errs:
            raise SystemExit(f"validate_block 拒绝 {r['suite']} 的块: {errs}")
        existing = suite.get("taxonomy")
        if existing == block:
            n_skipped += 1  # 幂等：已写过的不再动
            continue
        if existing is not None:
            raise SystemExit(f"{r['suite']} 已有不一致的 taxonomy 块，拒绝覆盖: {existing}")
        new_text = insert_taxonomy_text(raw, block)
        path.write_text(new_text, encoding="utf-8")
        # 读回校验：块合法、块内容一致、既有内容未变
        back = json.loads(path.read_text(encoding="utf-8"))
        errs = taxonomy_lint.validate_block(back.get("taxonomy", {}))
        if back.get("taxonomy") != block or errs:
            raise SystemExit(f"读回校验失败 {r['suite']}: {errs or '块内容不一致'}")
        back.pop("taxonomy")
        if back != suite:
            raise SystemExit(f"读回校验失败 {r['suite']}: 既有内容被改动")
        n_written += 1
    print(f"--apply：写入 {n_written}，幂等跳过 {n_skipped}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="写入 taxonomy 块（默认 dry-run）")
    ap.add_argument("--db", default=str(ROOT / "data" / "arena.db"))
    args = ap.parse_args()

    rows, skipped = collect_rows(args.db)
    if skipped:
        print(f"注意：跳过无 suite.json 的目录: {skipped}")
    print_table(rows)
    roles = {}
    for r in rows:
        roles[r["role"]] = roles.get(r["role"], 0) + 1
    print(f"\n汇总（共 {len(rows)}）：" +
          "  ".join(f"{k}={v}" for k, v in sorted(roles.items())))
    write_report(rows, skipped, "apply" if args.apply else "dry-run", args.db)
    if args.apply:
        apply_blocks(rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
