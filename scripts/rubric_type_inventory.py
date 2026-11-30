"""Inventory the final-round rubric types across the archive, to drive evaluator work.

    python scripts/rubric_type_inventory.py <6组58题归档> --output <dir>

Each atom is classified by the evidence its contract needs, its declared dimension and its
temporal/numeric shape. The counts answer "which evaluator capabilities matter", not "what did
the model score".
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

TEMPORAL_HINT = ("持续", "始终", "全程", "中途", "整个", "每帧", "不停", "不断", "连续",
                 "throughout", "during", "remains", "keeps", "over time")
NUMERIC_HINT = re.compile(r"\d+(?:\.\d+)?\s*(?:ms|毫秒|秒|s\b|像素|px|%|度|度每秒|米|m\b)")

EVIDENCE_LABEL = {
    "state": "state", "event": "event", "geometry": "geometry", "image": "image",
    "video": "video", "audio": "audio", "source": "source", "code": "source",
    "hud": "image", "console": "event", "runtime": "state",
}


def kind_of(evidence: list[str]) -> str:
    kinds = sorted({EVIDENCE_LABEL.get(str(e).lower(), str(e).lower()) for e in evidence or []})
    return "+".join(kinds) or "unspecified"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--removed", nargs="*", default=["T068", "T088"])
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    rows, per_task = [], {}
    for task_file in sorted(args.archive.glob("第*组_*题/T*/*.json")):
        key = task_file.stem
        if key in (args.removed or []):
            continue
        doc = json.loads(task_file.read_text())
        rounds = doc.get("rounds") or []
        if not rounds:
            continue
        final = rounds[-1]
        parents = [p for p in (final.get("parents") or []) + (final.get("hidden_parents") or [])]
        per_task[key] = {"group": doc.get("group"), "title": doc.get("title"),
                         "parents": len(parents),
                         "atoms": sum(len(p.get("atoms") or []) for p in parents)}
        for parent in parents:
            for atom in parent.get("atoms") or []:
                rows.append({
                    "task": key, "parent": parent.get("parent_id"),
                    "atom": atom.get("atom_id"),
                    "kind": kind_of(atom.get("evidence")),
                    "dimension": atom.get("dimension"),
                    "temporal": atom.get("temporal_mode"),
                    "throughout": bool(atom.get("throughout")) or any(
                        hint in (atom.get("expect") or "") + (atom.get("check") or "")
                        for hint in TEMPORAL_HINT),
                    "numeric": atom.get("numeric_mode") or bool(NUMERIC_HINT.search(
                        (atom.get("expect") or "") + (atom.get("tolerance") or ""))),
                })

    kinds = Counter(r["kind"] for r in rows)
    dims = Counter(r["dimension"] for r in rows)
    temporal = sum(1 for r in rows if r["temporal"] or r["throughout"])
    numeric = sum(1 for r in rows if r["numeric"])
    combos = Counter((r["kind"], r["dimension"] or "-") for r in rows)

    examples = defaultdict(list)
    for row in rows:
        if len(examples[row["kind"]]) < 3:
            examples[row["kind"]].append(f"{row['atom']} ({row['task']}/{row['parent']})")

    summary = {
        "tasks": len(per_task), "parents": sum(t["parents"] for t in per_task.values()),
        "atoms": len(rows),
        "evidence_kinds": dict(kinds.most_common()),
        "dimensions": dict(dims.most_common()),
        "temporal_or_throughout": temporal, "numeric": numeric,
        "kind_x_dimension": {f"{k}/{d}": c for (k, d), c in combos.most_common()},
        "examples": {k: v for k, v in examples.items()},
        "per_task": per_task,
    }
    (args.output / "rubric_types.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))

    lines = ["# 末轮评分点类型盘点", "",
             f"- 题数（去掉 removed）：**{summary['tasks']}**，父项 **{summary['parents']}**，原子 **{summary['atoms']}**",
             f"- 需要时序/持续覆盖的原子：**{temporal}**（{temporal / len(rows):.0%}）",
             f"- 带数值容差的原子：**{numeric}**（{numeric / len(rows):.0%}）", "",
             "## 按证据类型（决定用哪个评估器）", "",
             "| 证据类型 | 原子数 | 占比 | 例子 |", "|---|---:|---:|---|"]
    for kind, count in kinds.most_common():
        lines.append(f"| {kind} | {count} | {count / len(rows):.0%} | " +
                     "; ".join(examples[kind][:2]) + " |")
    lines += ["", "## 按 dimension", "", "| dimension | 原子数 | 占比 |", "|---|---:|---:|"]
    for dim, count in dims.most_common():
        lines.append(f"| {dim or '-'} | {count} | {count / len(rows):.0%} |")
    lines += ["", "## 类型组合（证据 × dimension）", "",
              "| 组合 | 原子数 |", "|---|---:|"]
    for combo, count in combos.most_common(20):
        lines.append(f"| {combo[0]} / {combo[1]} | {count} |")
    lines += ["", "## 每题规模", "", "| 题 | 组 | 父项 | 原子 |", "|---|---|---:|---:|"]
    for key, info in sorted(per_task.items()):
        lines.append(f"| {key} | {info['group']} | {info['parents']} | {info['atoms']} |")
    (args.output / "rubric_types.md").write_text("\n".join(lines) + "\n")
    print(json.dumps({"tasks": summary["tasks"], "atoms": len(rows),
                      "kinds": dict(kinds), "output": str(args.output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
