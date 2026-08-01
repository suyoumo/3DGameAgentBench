#!/usr/bin/env python3
"""assign_taxonomy.py — 把 TASK_TAXONOMY.md v1.1 §0-7 的 taxonomy 元数据块写入 suite.json。

归属单源原则：类别/变更剖面/操作模式/难度目标只以 suite.json 的 taxonomy 块为准，
文档映射只作注释。本脚本是该块的**唯一写入入口**（映射表内联在本文件中，改归属先改这里）。

用法：
    .venv/bin/python scripts/assign_taxonomy.py            # dry-run（默认）：打印将写入的内容
    .venv/bin/python scripts/assign_taxonomy.py --apply    # 落盘（幂等，可重跑）

taxonomy 块 schema：
    category:         G1..G16 | null（exemplar/legacy 可为 null）
    change_profile:   L1..L4 | null（change 协议题必填）
    input_mode:       PK | MK | K | M | null
    difficulty_target: easy | medium | hard | expert | null
    role:             task | protocol_sample | exemplar | seed | retrofit | deprecated
    counted_in_116:   bool（116 题口径只计 role=task 的 3D change 题）
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BENCH = ROOT / "benchmarks"
sys.path.insert(0, str(ROOT))

# 校验口径与 taxonomy_lint（R15 执行端）共享，读写两端不可能漂移
from probe_longhorizon.taxonomy_lint import validate_block  # noqa: E402

# ── 归属映射表（唯一真源；依据：TASK_TAXONOMY v1.1 §2 库存矩阵 + §8-4 归类裁决）──────
# 剖面判定：turns 含 remove → L4（需求反复）；build+add+多 modify 无 remove → L2（参数调优）。
# 操作模式判定：完成报告操作列 + suite 文本实测（PK=pointer lock，17 题实测为 0）。
TAXONOMY: dict[str, dict] = {
    # ── 17 道 change 协议题 ──
    "target_range_3d":    {"category": "G1",  "change_profile": "L4", "input_mode": "M",  "difficulty_target": "hard",   "role": "task"},
    "fps_arena_3d":       {"category": "G1",  "change_profile": "L4", "input_mode": "MK", "difficulty_target": "hard",   "role": "task"},
    "neon_racer_3d":      {"category": "G2",  "change_profile": "L4", "input_mode": "K",  "difficulty_target": "hard",   "role": "task"},
    "ez_breakout_change": {"category": "G3",  "change_profile": "L4", "input_mode": "MK", "difficulty_target": "medium", "role": "protocol_sample", "counted_in_116": False},
    "dungeon_crawler_3d": {"category": "G4",  "change_profile": "L4", "input_mode": "MK", "difficulty_target": "hard",   "role": "task"},
    "roguelike_tower_3d": {"category": "G5",  "change_profile": "L4", "input_mode": "K",  "difficulty_target": "hard",   "role": "task"},
    "lane_dodger_3d":     {"category": "G6",  "change_profile": "L4", "input_mode": "K",  "difficulty_target": "hard",   "role": "task"},
    "tower_siege_3d":     {"category": "G7",  "change_profile": "L2", "input_mode": "M",  "difficulty_target": "hard",   "role": "task"},
    "island_survival_3d": {"category": "G8",  "change_profile": "L4", "input_mode": "K",  "difficulty_target": "hard",   "role": "task"},
    "museum_heist_3d":    {"category": "G9",  "change_profile": "L4", "input_mode": "K",  "difficulty_target": "hard",   "role": "task"},
    "space_docking_3d":   {"category": "G10", "change_profile": "L2", "input_mode": "K",  "difficulty_target": "hard",   "role": "task"},
    "duel_arena_3d":      {"category": "G11", "change_profile": "L4", "input_mode": "K",  "difficulty_target": "hard",   "role": "task"},
    "puzzle_chamber_3d":  {"category": "G12", "change_profile": "L4", "input_mode": "K",  "difficulty_target": "hard",   "role": "task"},
    "haunted_hall_3d":    {"category": "G13", "change_profile": "L4", "input_mode": "K",  "difficulty_target": "hard",   "role": "task"},
    "rhythm_runner_3d":   {"category": "G14", "change_profile": "L4", "input_mode": "K",  "difficulty_target": "hard",   "role": "task"},
    "deep_reef_3d":       {"category": "G15", "change_profile": "L2", "input_mode": "MK", "difficulty_target": "hard",   "role": "task"},
    "cafe_tycoon_3d":     {"category": "G16", "change_profile": "L2", "input_mode": "M",  "difficulty_target": "hard",   "role": "task"},
    # ── EXEMPLAR 标杆（不计入 116，只作契约标杆/上限参照）──
    "aether_sanctum":     {"category": "G4",  "change_profile": None, "input_mode": None, "difficulty_target": None,     "role": "exemplar", "counted_in_116": False},
    "apex_circuit":       {"category": "G2",  "change_profile": None, "input_mode": None, "difficulty_target": None,     "role": "exemplar", "counted_in_116": False},
    "los_santos_drive":   {"category": "G2",  "change_profile": None, "input_mode": None, "difficulty_target": None,     "role": "exemplar", "counted_in_116": False},
    "operation_nightfall": {"category": "G1", "change_profile": None, "input_mode": None, "difficulty_target": None,     "role": "exemplar", "counted_in_116": False},
}


def build_block(spec: dict) -> dict:
    return {
        "category": spec.get("category"),
        "change_profile": spec.get("change_profile"),
        "input_mode": spec.get("input_mode"),
        "difficulty_target": spec.get("difficulty_target"),
        "role": spec["role"],
        "counted_in_116": spec.get("counted_in_116", True),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="落盘（默认 dry-run）")
    args = ap.parse_args()

    n_changed = 0
    for suite_id in sorted(TAXONOMY):
        sj = BENCH / suite_id / "suite.json"
        if not sj.exists():
            print(f"SKIP {suite_id}: suite.json 不存在")
            continue
        block = build_block(TAXONOMY[suite_id])
        errs = validate_block(block)
        if errs:
            print(f"FATAL {suite_id}: 映射表自身非法: {errs}")
            return 1
        suite = json.loads(sj.read_text())
        if suite.get("taxonomy") == block:
            print(f"=    {suite_id}: 已是目标值，幂等跳过")
            continue
        print(f"{'WRITE' if args.apply else 'WOULD'} {suite_id}: {json.dumps(block, ensure_ascii=False)}")
        if args.apply:
            # 保留原键序，taxonomy 插到 difficulty_tier_basis 之后（不存在则追加到末尾）
            out = {}
            inserted = False
            for k, v in suite.items():
                out[k] = v
                if k == "difficulty_tier_basis":
                    out["taxonomy"] = block
                    inserted = True
            if not inserted:
                out["taxonomy"] = block
            sj.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
            # 回读校验：除 taxonomy 外其余内容必须与原对象完全一致
            after = json.loads(sj.read_text())
            before_wo = {k: v for k, v in suite.items() if k != "taxonomy"}
            after_wo = {k: v for k, v in after.items() if k != "taxonomy"}
            assert after_wo == before_wo, f"{suite_id}: 写盘改变了 taxonomy 以外的内容！"
            assert after["taxonomy"] == block
        n_changed += 1

    print(f"\n{len(TAXONOMY)} 题处理完毕，{n_changed} 题{'已写入' if args.apply else '待写入（dry-run，加 --apply 落盘）'}。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
