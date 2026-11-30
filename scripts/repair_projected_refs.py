"""Repair final-only shards whose definition quotes the projection could not locate.

    python scripts/repair_projected_refs.py <spec-root> [--apply]

`prepare_final_only_shards` used to re-point every `source_refs.checkpoint` at the single projected
checkpoint, including definitions quoted from an earlier prompt. Those shards die in validation with
"source quote not found in the referenced input" before any judge call, and no provider can fix it.
This prunes exactly those definitions, keeps every quote that still resolves, and never touches a
requirement quote. Every pruned ref is written to `refs_pruned.json` next to its candidate.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_decomposition.schema import DecompositionRequest  # noqa: E402
from app.services.trajectory_eval import compile_rounds  # noqa: E402
from scripts.prepare_final_only_shards import prune_unresolvable_refs  # noqa: E402


def candidates(root: Path):
    for trajectory in sorted(root.glob("*/*/parent_shards/**/trajectory.json")):
        try:
            manifest = json.loads(trajectory.read_text())
        except (OSError, ValueError):
            continue
        if manifest.get("evaluation_scope") != "final_checkpoint":
            continue
        name = ((manifest.get("rounds") or [{}])[-1] or {}).get("rubric_candidate_file")
        candidate = trajectory.parent / name if name else None
        if candidate is not None and candidate.is_file():
            yield trajectory, manifest, candidate


def repair(manifest: dict, candidate: dict) -> list[dict]:
    compiled = compile_rounds(manifest)[-1]
    request = DecompositionRequest.model_validate(compiled["decomposition_request"])
    contexts = {h.checkpoint: h for h in [*request.history, request]}
    dropped = []
    for row in candidate["detailed_rubrics"]["rubrics"]:
        for atom in row.get("atoms") or []:
            kept, lost = prune_unresolvable_refs(atom, contexts)
            if lost:
                atom["source_refs"] = kept
                dropped += [{**ref, "atom_id": atom.get("id")} for ref in lost]
    return dropped


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("spec_root", type=Path)
    parser.add_argument("--apply", action="store_true", help="write the pruned candidates")
    args = parser.parse_args()

    scanned = changed = total = 0
    for trajectory, manifest, path in candidates(args.spec_root):
        scanned += 1
        try:
            candidate = json.loads(path.read_text())
            dropped = repair(manifest, candidate)
        except (OSError, ValueError) as error:
            print(json.dumps({"skipped": str(path), "reason": str(error)}, ensure_ascii=False))
            continue
        if not dropped:
            continue
        changed += 1
        total += len(dropped)
        print(json.dumps({"candidate": str(path), "dropped_definition_refs": len(dropped)},
                         ensure_ascii=False))
        if args.apply:
            path.write_text(json.dumps(candidate, ensure_ascii=False, indent=2))
            (path.parent / "refs_pruned.json").write_text(json.dumps(
                {"schema": "hardbench-projected-refs-pruned/v1",
                 "dropped_definition_refs": len(dropped), "dropped": dropped},
                ensure_ascii=False, indent=2))
    print(json.dumps({"scanned": scanned, "changed": changed, "dropped": total,
                      "applied": bool(args.apply)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
