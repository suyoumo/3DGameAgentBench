"""Split a parent's shared trigger procedure per atom in an exported HardBench v5 package.

Decision 3 (2026-11-23): in the v5 export, when every atom of a parent carries the same `do`,
each atom also inherits the parent's whole observation list, so an independent reviewer can withhold
a trial for observations that belong to a sibling atom's check. This script rewrites only such
`do` fields: the shared trigger stays, the atom's own judgement scope is named, and the remaining
observations are declared shared with the parent's other atoms (never an incompleteness ground for
this atom). `check`, `expect`, `when`, weights, parents, cases and evidence stay byte-identical.

It rewrites the task JSON, refreshes the package's task hashes and the blind-projection source
hash, and writes a revision log beside them. Running it twice changes nothing.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

SCHEMA = "hardbench-shared-trigger-split/v1"
MARKER = "；本原子只观察并判定："
GENERIC_SUFFIXES = ("单独记录本原子的观测结果。", "单独检查本原子的观测项。", "单独记录本原子观测结果。")
OBSERVATION_VERBS = ("观察", "记录", "采样", "截图", "检查", "对照", "测量")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def split_do(do):
    """(shared trigger, observation text) of one frozen `do`."""
    text = do.strip()
    for suffix in GENERIC_SUFFIXES:
        if text.endswith(suffix):
            text = text[: -len(suffix)].rstrip("；;。 ")
    positions = [text.find(verb) for verb in OBSERVATION_VERBS if text.find(verb) > 0]
    cut = min(positions) if positions else -1
    if cut > 0:
        return text[:cut].rstrip("，,；;。 "), text[cut:].lstrip("，,；; ")
    return text.rstrip("；;。 "), ""


def rewrite_atom(atom, trigger, observations):
    check = atom["check"].strip()
    expect = (atom.get("expect") or "").strip()
    parts = [trigger] if trigger else []
    parts.append(f"本原子只观察并判定：{check}")
    if expect and expect != check:
        parts.append(f"期望：{expect}")
    if observations:
        parts.append("父项共用观察项（供同父项其他原子，本原子不因其遗漏而判试验不全）：" + observations)
    return "；".join(part.strip("；;。 ") for part in parts if part.strip()) + "。"


def shared_do_parents(round_row):
    """Parents whose atoms all carry the same nonempty `do`, and are not yet revised."""
    found = []
    for track in ("parents", "hidden_parents"):
        for parent in round_row.get(track) or []:
            atoms = [a for a in parent.get("atoms") or [] if isinstance(a, dict)]
            if len(atoms) < 2 or not all(isinstance(a.get("do"), str) and a["do"].strip() for a in atoms):
                continue
            if len({a["do"] for a in atoms}) != 1:
                continue
            if any(MARKER in a["do"] for a in atoms):
                continue
            found.append((track, parent, atoms))
    return found


def revise_task(path, *, apply):
    document = json.loads(path.read_text(encoding="utf-8"))
    changes = []
    for row in document.get("rounds") or []:
        for track, parent, atoms in shared_do_parents(row):
            trigger, observations = split_do(atoms[0]["do"])
            for atom in atoms:
                original = atom["do"]
                rewritten = rewrite_atom(atom, trigger, observations)
                if rewritten == original:
                    continue
                changes.append({"round": row.get("round"), "track": track, "parent_id": parent.get("parent_id"),
                                "atom_id": atom.get("atom_id"), "check": atom.get("check"),
                                "trigger": trigger, "shared_observations": observations,
                                "original_do": original, "revised_do": rewritten})
                if apply:
                    atom["do"] = rewritten
                    notes = atom.get("notes") or ""
                    note = f"[{SCHEMA}: 共享触发流程按原子拆分，观察责任仅属本原子；原文见修订日志]"
                    atom["notes"] = f"{notes} {note}".strip() if note not in notes else notes
    if apply and changes:
        document.setdefault("spec_revision", {})
        previous = document["spec_revision"].get("atoms") or []
        document["spec_revision"] = {
            "schema": SCHEMA, "applied_at": "2026-11-23",
            "rule": "Parent-shared `do` is split: shared trigger kept, each atom judged on its own check, "
                    "remaining observations declared shared with sibling atoms.",
            "atom_ids": sorted({*previous, *(change["atom_id"] for change in changes)})}
        path.write_text(json.dumps(document, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return document, changes


def revise_package(package, *, apply):
    package = package.resolve()
    index_path = package / "package.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    sidecar_path = package / "blind-projections.json"
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8")) if sidecar_path.is_file() else None
    log, touched = [], set()
    for key, task in sorted(index.get("tasks", {}).items()):
        path = package / key / f"{key}.json"
        if not path.is_file():
            raise ValueError(f"{key}: missing task export {path}")
        document, changes = revise_task(path, apply=apply)
        if not changes:
            continue
        touched.add(key)
        log.extend({**change, "task": key} for change in changes)
        if apply:
            task["hashes"][f"{key}.json"] = sha(path)
            if sidecar is not None and key in sidecar.get("tasks", {}):
                sidecar["tasks"][key]["source_sha256"] = sha(path)
    if apply and log:
        index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        if sidecar is not None:
            sidecar_path.write_text(json.dumps(sidecar, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            index["projection_sha256"] = sha(sidecar_path)
            index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return log, touched


def write_log(package, log, touched):
    package = package.resolve()
    path = package / f"SPEC_REVISION_共享触发拆分_20261123.json"
    path.write_text(json.dumps({"schema": SCHEMA, "applied_at": "2026-11-23", "package": package.name,
                                "tasks": sorted(touched), "atom_count": len(log), "changes": log},
                               ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    lines = [f"# 规格修订：共享触发流程按原子拆分（{package.name}）", "",
             f"- 日期：2026-11-23；改动原子 **{len(log)}** 个，涉及题目 {len(touched)} 道：{'、'.join(sorted(touched))}",
             "- 规则：父项内所有原子 `do` 完全相同时，保留共享触发，写明本原子只判自己的 `check`，"
             "其余观察项声明为父项共用（本原子不因其遗漏判试验不全）。"
             "`check`/`expect`/`when`/权重/父项/用例/证据一字未改。",
             "- 性质：只改供评估器冻结使用的规格文本；解题模型看不到评分点。原文逐条保留在 JSON 日志里。", "",
             "| 题 | 轮 | 父项 | 原子 | 原 do |", "|---|---:|---|---|---|"]
    for change in log:
        original = change["original_do"].replace("|", "\\|")
        lines.append(f"| {change['task']} | {change['round']} | {change['parent_id']} | {change['atom_id']} | {original} |")
    (package / "SPEC_REVISION_共享触发拆分_20261123.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--package", required=True, type=Path, action="append",
                        help="Group directory of the evaluator package; repeat for several groups")
    parser.add_argument("--apply", action="store_true", help="Write the revision (default: report only)")
    args = parser.parse_args()
    total = 0
    for package in args.package:
        log, touched = revise_package(package, apply=args.apply)
        if args.apply and log:
            write_log(package, log, touched)
        print(json.dumps({"package": package.name, "tasks": sorted(touched), "atoms": len(log),
                          "applied": args.apply}, ensure_ascii=False), flush=True)
        total += len(log)
    print(f"{'revised' if args.apply else 'would revise'} {total} atoms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
