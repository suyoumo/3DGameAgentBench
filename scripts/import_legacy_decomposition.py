"""Convert existing decomposition JSON rounds into frozen-spec-shaped diagnostic inputs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import get_args

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_semantics import ClaimType
from scripts.evidence_routing import unresolved_reason


def import_atom(atom):
    expected = atom.get("expect") or atom.get("text") or atom.get("check") or ""
    evidence = [{"kind": kind} for kind in atom.get("evidence", [])]
    dimension = atom.get("dimension")
    if dimension not in {"LOGIC", "VISUAL"}:
        dimension = None
    source_quote = atom.get("source_quote") or ""
    imported = {"id": atom["atom_id"], "dimension": dimension, "category": None,
            "template": {"observable": atom.get("check") or atom.get("text") or ""},
            "contract": {"expected": expected, "conditions": [atom.get("when") or ""],
                         "input_or_trigger": atom.get("do") or "", "evidence": evidence,
                         "observation": {"sampling": "Use the atom do/when/check fields and actual evidence."},
                         "tolerance": {"basis": atom.get("tolerance") or "题面未规定额外容差"}},
            "source_refs": [{"kind": "dataset_atom", "quote": source_quote}] if source_quote else []}
    claim_type = atom.get("claim_type")
    if claim_type in get_args(ClaimType):
        imported["claim_type"] = claim_type
    reason = unresolved_reason(imported)
    if reason:
        imported["contract"].update(unresolved_reason=reason, legacy_evidence=evidence,
                                    evidence=[entry for entry in evidence if entry["kind"] != "other"])
    return imported


def import_round(decomposition, checkpoint):
    round_row = next(row for row in decomposition["rounds"] if row["round"] == checkpoint)
    rubrics = []
    for group in ("parents", "hidden_parents"):
        for parent in round_row.get(group, []):
            rubrics.append({"criterion_id": parent["parent_id"],
                            "original_text": parent.get("parent_text") or parent.get("parent_name") or "",
                            "weight": parent.get("weight", 1), "unresolved": parent.get("unresolved", []),
                            "origin": parent.get("origin", "original"),
                            "atoms": [import_atom(atom) for atom in parent.get("atoms", [])]})
    return {"module": "legacy-decomposition", "version": "legacy-decomposition-import/v1",
            "status": "diagnostic", "input": {"task": decomposition["task_key"], "checkpoint": checkpoint},
            "detailed_rubrics": {"rubrics": rubrics}}


def import_task(decomposition):
    return [import_round(decomposition, row["round"]) for row in decomposition["rounds"]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--decomposition", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    decomposition = json.loads(args.decomposition.read_text(encoding="utf-8-sig"))
    for spec in import_task(decomposition):
        checkpoint = spec["input"]["checkpoint"]
        output = args.output_root / f"{decomposition['task_key']}-cp{checkpoint:02d}.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"task": decomposition["task_key"], "rounds": len(decomposition["rounds"])},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
