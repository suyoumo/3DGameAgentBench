"""Pick shards so that every evidence kind reaches a target number of judged parents.

    python scripts/plan_type_sample.py <archive> <spec-root> --target 10 --per-kind 10 --output list.txt

Judged parents are counted from completed reports. For each kind below target, the easiest
pending shards whose parent carries that kind are appended, so a scarce provider budget goes to
the types that are still missing.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from scripts.type_outcome_matrix import archive_atoms  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("spec_root", type=Path)
    parser.add_argument("--target", type=int, default=10)
    parser.add_argument("--per-kind", type=int, default=10, help="candidates to add per missing kind")
    parser.add_argument("--kinds", nargs="*",
                        help="restrict to these evidence kinds (default: the ten largest in the corpus)")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    index = archive_atoms(args.archive, {"T068", "T088"})

    judged = Counter()
    done_shards = set()
    for report in args.spec_root.glob("*/*/parent_shards/*/report*/*.json"):
        try:
            doc = json.loads(report.read_text())
        except ValueError:
            continue
        row = (doc.get("rounds") or [{}])[-1]
        if row.get("task_status") != "completed":
            continue
        done_shards.add(report.parents[1].resolve())
        task = report.parents[4].name
        verdicts = set()
        for entry in (row.get("run") or {}).get("judge_results") or []:
            for line in (entry.get("judge_reasoning") or "").splitlines():
                head = line.split(" [")[0].strip()
                if head and " [" in line:
                    verdicts.add(head.split("/")[0])
        for atom in verdicts:
            judged[index.get((task, atom), {}).get("kind", "unknown")] += 1

    candidates = defaultdict(list)
    for spec in args.spec_root.glob("*/*/parent_shards/*/prepared/trajectory.json"):
        shard = spec.parent.parent
        if shard.resolve() in done_shards:
            continue
        task = spec.parents[4].name
        try:
            cand = next(spec.parent.glob("cp*.candidate.json"))
            rows = json.loads(cand.read_text())["detailed_rubrics"]["rubrics"]
            atoms = [a["id"] for row in rows for a in row.get("atoms") or []]
        except Exception:
            continue
        kinds = {index.get((task, a), {}).get("kind", "unknown") for a in atoms} or {"unknown"}
        for kind in kinds:
            candidates[kind].append((len(atoms), str(shard.resolve())))

    corpus = Counter(meta["kind"] for meta in index.values())
    key_kinds = set(args.kinds or [k for k, _ in corpus.most_common(10)])
    chosen, report = [], {}
    for kind, items in sorted(candidates.items()):
        if kind not in key_kinds:
            continue
        missing = args.target - judged[kind]
        report[kind] = {"judged": judged[kind], "missing": max(missing, 0)}
        if missing <= 0:
            continue
        for _, path in sorted(items)[: args.per_kind]:
            if path not in chosen:
                chosen.append(path)
    args.output.write_text("\n".join(chosen) + "\n")
    print(json.dumps({"judged": dict(judged), "picked": len(chosen), "plan": report},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
