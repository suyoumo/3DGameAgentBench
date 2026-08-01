"""taxonomy_lint.py — taxonomy 元数据 lint + 全库配比报告（TASK_TAXONOMY v1.1 §0-7/§8）。

归属单源原则：类别/变更剖面/操作模式/难度目标只以 suite.json 顶层的 `taxonomy` 块为准。
本模块是该校验的**共享实现**：
  - `scripts/assign_taxonomy.py`（写入端）复用 validate_block 保证读写同口径；
  - `task_admission.py` 的 R15 规则复用 validate_suite 把元数据纳入准入门；
  - 本文件 CLI 做全量扫描 + 116 题配比对表。

用法：
    .venv/bin/python probe_longhorizon/taxonomy_lint.py              # 全量扫描 + 配比报告
    .venv/bin/python probe_longhorizon/taxonomy_lint.py --suite <id> # 单题

退出码：任何 E 级违规 → 1；配比偏离只报告不报错（排产参考，不是准入问题）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BENCH = ROOT / "benchmarks"

CATEGORIES = {f"G{i}" for i in range(1, 17)}
PROFILES = {"L1", "L2", "L3", "L4"}
INPUT_MODES = {"PK", "MK", "K", "M"}
DIFFICULTIES = {"easy", "medium", "hard", "expert"}
ROLES = {"task", "protocol_sample", "exemplar", "seed", "retrofit", "deprecated",
         # 过渡 role（2026-08-01 游戏标杆迁移为 change 题的进行中状态，由并行造题会话写入）：
         # 已迁移成 change 格式但尚未验收，counted_in_116 必须为 false
         "migrated-change-suite"}

# TASK_TAXONOMY v1.1 §2 各类目目标题数（合计 116）
CATEGORY_TARGETS = {"G1": 12, "G2": 10, "G3": 10, "G4": 12, "G5": 8, "G6": 8, "G7": 8,
                    "G8": 6, "G9": 5, "G10": 6, "G11": 5, "G12": 6, "G13": 4, "G14": 4,
                    "G15": 6, "G16": 6}
# §1 操作模式 / §3 变更剖面 / §4 难度 的目标配比
PROFILE_TARGETS = {"L1": 0.25, "L2": 0.20, "L3": 0.30, "L4": 0.25}
INPUT_TARGETS = {"PK": 0.30, "MK": 0.30, "K": 0.25, "M": 0.15}
DIFFICULTY_TARGETS = {"hard": 70, "medium": 34, "easy": 12}


def validate_block(t: dict) -> list[str]:
    """校验一个 taxonomy 块本身；返回违规消息列表（空 = 合法）。"""
    errs = []
    if not isinstance(t, dict):
        return ["taxonomy 必须是对象"]
    if t.get("role") not in ROLES:
        errs.append(f"role 缺失或非法: {t.get('role')!r}（合法值 {sorted(ROLES)}）")
    if t.get("category") is not None and t["category"] not in CATEGORIES:
        errs.append(f"category 非法: {t['category']!r}")
    if t.get("change_profile") is not None and t["change_profile"] not in PROFILES:
        errs.append(f"change_profile 非法: {t['change_profile']!r}")
    if t.get("input_mode") is not None and t["input_mode"] not in INPUT_MODES:
        errs.append(f"input_mode 非法: {t['input_mode']!r}")
    if t.get("difficulty_target") is not None and t["difficulty_target"] not in DIFFICULTIES:
        errs.append(f"difficulty_target 非法: {t['difficulty_target']!r}")
    if not isinstance(t.get("counted_in_116", True), bool):
        errs.append("counted_in_116 必须是 bool")
    if t.get("role") in ("task", "protocol_sample"):
        for f in ("category", "change_profile", "input_mode", "difficulty_target"):
            if t.get(f) is None:
                errs.append(f"role={t['role']} 的题 {f} 必填")
    if t.get("counted_in_116", True) and t.get("role") not in ("task",):
        errs.append(f"counted_in_116=true 仅允许 role=task（当前 {t.get('role')}）")
    return errs


def is_change_entry(entry: dict) -> bool:
    return isinstance(entry.get("changes"), list)


def suite_role(suite: dict) -> str:
    """无 taxonomy 块时的默认 role：change 题按 task 对待（缺块会在 validate_suite 报 E）。"""
    t = suite.get("taxonomy")
    if isinstance(t, dict) and t.get("role") in ROLES:
        return t["role"]
    entry = (suite.get("prompts") or [{}])[0]
    return "task" if is_change_entry(entry) else "seed"


def validate_suite(suite_id: str, suite: dict) -> list[str]:
    """suite 级 taxonomy 校验（R15 口径）。

    缺块报错只管 change 体系题（R15 的适用范围）；legacy 题在分级处置落地前默认
    role=seed 免查。exemplar 标杆只查块合法性，免必填项。
    """
    t = suite.get("taxonomy")
    if t is None:
        entry = (suite.get("prompts") or [{}])[0]
        if is_change_entry(entry):
            return ["缺 taxonomy 元数据块（TASK_TAXONOMY v1.1 §0-7：归属以 suite.json 为单源；"
                    "用 scripts/assign_taxonomy.py 写入）"]
        return []
    errs = validate_block(t)
    if t.get("role") == "exemplar":
        # exemplar 免必填（不是题，不参与 116 口径与准入）
        errs = [e for e in errs if "必填" not in e]
    return errs


def _iter_suite_dirs():
    """benchmarks/ 顶层 + _legacy_unstructured/（2026-08-01 起停放无结构 legacy）。"""
    parked = BENCH / "_legacy_unstructured"
    for d in sorted(BENCH.iterdir()):
        if d.is_dir() and d != parked:
            yield d
    if parked.is_dir():
        for d in sorted(parked.iterdir()):
            if d.is_dir():
                yield d


def collect_fleet() -> dict:
    """全库扫描：{suites: {id: {role, kind, counted, taxonomy, errors}}, ...}。"""
    fleet = {}
    for d in _iter_suite_dirs():
        sj = d / "suite.json"
        if not sj.exists():
            continue
        suite = json.loads(sj.read_text())
        entry = (suite.get("prompts") or [{}])[0]
        kind = "change" if is_change_entry(entry) else (
            "milestone" if isinstance(entry.get("milestones"), list) else "one-shot")
        role = suite_role(suite)
        t = suite.get("taxonomy") or {}
        counted = kind == "change" and role == "task" and t.get("counted_in_116", True)
        fleet[d.name] = {"role": role, "kind": kind, "counted": counted,
                         "taxonomy": t, "errors": validate_suite(d.name, suite)}
    return fleet


def fleet_report(fleet: dict) -> dict:
    """配比统计：counted 题按 category/profile/input/difficulty 分布 vs 目标。"""
    counted = {s: f for s, f in fleet.items() if f["counted"]}
    by = {"category": {}, "change_profile": {}, "input_mode": {}, "difficulty_target": {}}
    for f in counted.values():
        t = f["taxonomy"]
        for key in by:
            v = t.get(key)
            if v is not None:
                by[key][v] = by[key].get(v, 0) + 1
    excluded = {s: f["role"] for s, f in fleet.items() if not f["counted"]}
    return {"n_counted": len(counted), "by": by, "excluded": excluded,
            "category_gaps": {g: CATEGORY_TARGETS[g] - by["category"].get(g, 0)
                              for g in sorted(CATEGORY_TARGETS)}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite")
    args = ap.parse_args()

    fleet = collect_fleet()
    if args.suite:
        fleet = {args.suite: fleet[args.suite]} if args.suite in fleet else {}
        if not fleet:
            print(f"suite 不存在: {args.suite}")
            return 1

    n_e = 0
    for s, f in fleet.items():
        for e in f["errors"]:
            n_e += 1
            print(f"[E-taxonomy] {s}: {e}")

    rep = fleet_report(fleet)
    by = rep["by"]
    print(f"\n=== 116 口径 counted 题: {rep['n_counted']} ===")
    print("类别分布（counted/目标/缺口）:")
    for g in sorted(CATEGORY_TARGETS):
        n = by["category"].get(g, 0)
        print(f"  {g:4s} {n:3d} / {CATEGORY_TARGETS[g]:3d} / 缺口 {CATEGORY_TARGETS[g] - n}")
    n = rep["n_counted"] or 1
    print(f"剖面: " + "  ".join(f"{k}={by['change_profile'].get(k, 0)}(目标~{int(v*100)}%)"
                               for k, v in PROFILE_TARGETS.items()))
    print(f"操作: " + "  ".join(f"{k}={by['input_mode'].get(k, 0)}(目标~{int(v*100)}%)"
                               for k, v in INPUT_TARGETS.items()))
    print(f"难度: " + "  ".join(f"{k}={by['difficulty_target'].get(k, 0)}(目标{v})"
                                for k, v in DIFFICULTY_TARGETS.items()))
    from collections import Counter
    roles = Counter(rep["excluded"].values())
    print(f"不计入: {dict(roles)}")
    return 1 if n_e else 0


if __name__ == "__main__":
    sys.exit(main())
