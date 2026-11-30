"""Split a parent shard into atom groups so a large parent becomes measurable.

    python scripts/make_atom_split_shards.py <spec-root> <archive> --kinds event image ... --max-atoms 4

A parent bundles atoms of several evidence kinds; its hardest atom decides whether the whole plan
is feasible. This writes sibling shards under `<shard>/atom_splits/<group>/prepared/` whose frozen
candidate keeps only one kind's atoms (at most --max-atoms), so the plan only has to reach those.
The original parent shard is left untouched and still evaluated.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from scripts.type_outcome_matrix import archive_atoms  # noqa: E402
from scripts.prepare_final_only_shards import prepare  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("spec_root", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--kinds", nargs="+", required=True)
    parser.add_argument("--max-atoms", type=int, default=4)
    parser.add_argument("--limit", type=int, default=40, help="stop after this many split shards")
    args = parser.parse_args()
    index = archive_atoms(args.archive, {"T068", "T088"})

    written = 0
    for candidate in sorted(args.spec_root.glob("*/*/parent_shards/*/prepared/cp*.candidate.json")):
        shard = candidate.parents[1]
        task = candidate.parents[4].name
        try:
            document = json.loads(candidate.read_text())
        except ValueError:
            continue
        groups = defaultdict(list)
        for row in document["detailed_rubrics"]["rubrics"]:
            for atom in row.get("atoms") or []:
                kind = index.get((task, atom["id"]), {}).get("kind", "unknown")
                groups[kind].append(atom["id"])
        for kind in args.kinds:
            ids = groups.get(kind)
            if not ids or len(ids) > args.max_atoms:
                continue
            # Reuse the parent's own trajectory, then narrow the candidate to this kind's atoms.
            staging = shard / "atom_splits" / f"{kind.replace('+', '_')}_staging"
            staging.mkdir(parents=True, exist_ok=True)
            narrowed = json.loads(candidate.read_text())
            for row in narrowed["detailed_rubrics"]["rubrics"]:
                row["atoms"] = [a for a in row.get("atoms") or [] if a["id"] in ids]
                row["requirements"] = [r for r in row.get("requirements") or [] if r.get("id") in ids]
            (staging / candidate.name).write_text(json.dumps(narrowed, ensure_ascii=False, indent=2))
            trajectory = json.loads((shard / "prepared/trajectory.json").read_text())
            (staging / "trajectory.json").write_text(json.dumps(trajectory, ensure_ascii=False, indent=2))
            target = shard / "atom_splits" / kind.replace("+", "_")
            if not target.exists():
                prepare(staging, target)
                written += 1
            if written >= args.limit:
                print(json.dumps({"split_shards": written}))
                return
    print(json.dumps({"split_shards": written}))


if __name__ == "__main__":
    main()
