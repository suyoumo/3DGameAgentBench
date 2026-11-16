"""Flip-proof replay helpers: rebuild historical evidence packages and
votes from the frozen outputs, then run them through the new cascade gate.

Precedent inputs (read-only, never modified):
* output-minimax-t115-h01-sourceproof-v51/T115/H01/  (accepted dual FAIL)
* output-minimax-t099-h12-sourceproof-v65/T099/H12/  (accepted dual FAIL)
* output-step-t011-h05-sourceproof-v79/T011/H05/     (rejected code PASS)
"""
from __future__ import annotations

import json
from pathlib import Path

from cascade.classify import classify_atom, evidence_kinds_from_contract
from cascade.code_package import build_code_package, parse_legacy_source_evidence
from cascade.gate import cascade_decide, admit_vote

ROOT = Path(__file__).resolve().parent.parent.parent  # hardbench35-final-20261111

PRECEDENTS = {
    "T115/H01": ROOT / "output-minimax-t115-h01-sourceproof-v51" / "T115" / "H01",
    "T099/H12": ROOT / "output-minimax-t099-h12-sourceproof-v65" / "T099" / "H12",
    "T011/H05": ROOT / "output-step-t011-h05-sourceproof-v79" / "T011" / "H05",
}


def load(parent_dir: Path, name: str):
    return json.loads((parent_dir / name).read_text(encoding="utf-8"))


def spec_atoms_by_id(parent_dir: Path) -> dict:
    request = load(parent_dir, "request.json")
    out = {}
    rubrics = (request["rubric_specification"]["detailed_rubrics"]["rubrics"])
    for rubric in rubrics:
        for atom in rubric.get("atoms", []):
            out[atom["id"]] = atom
    return out


def rebuild_package(parent_dir: Path, *, task: str, criterion_id: str, atom_id: str):
    """Rebuild the level-1 code package from the frozen plan's source evidence."""
    plan = load(parent_dir, "plan.json")
    scenario = plan["scenarios"][0]
    refs = []
    for entry in scenario.get("source_evidence", []):
        refs.extend(parse_legacy_source_evidence(entry))
    atom = spec_atoms_by_id(parent_dir)[atom_id]
    check = scenario["atomic_checks"][0]
    return build_code_package(
        task=task, criterion_id=criterion_id, atom_id=atom_id,
        case_id=check.get("case_id", "case-1"), spec_atom=atom,
        source_root=parent_dir / "source", source_refs=refs,
        tests=scenario.get("tests", ""), forbidden=scenario.get("forbidden"))


def historical_votes(parent_dir: Path, package: dict) -> list[dict]:
    """Extract the r1/r2 judgment votes from the frozen slots/parsed files."""
    votes = []
    for slot in ("0001-r1", "0001-r2"):
        parsed = load(parent_dir, f"judgment-{slot}-a1-parsed.json")
        check = parsed["scenarios"][0]["checks"][0]
        votes.append({
            "vote_id": slot,
            "status": check["status"],
            "failure_basis": check.get("failure_basis"),
            "package_id": package["package_id"],
            "package_sha256": package["package_sha256"],
            "package_level": 1,
        })
    return votes


def simulated_votes(package: dict, status: str, *, basis: str | None = None) -> list[dict]:
    """Simulate a dual vote pair of one status (for the T011/H05 replay)."""
    return [
        {"vote_id": "0001-r1", "status": status, "failure_basis": basis,
         "package_id": package["package_id"],
         "package_sha256": package["package_sha256"], "package_level": 1},
        {"vote_id": "0001-r2", "status": status, "failure_basis": basis,
         "package_id": package["package_id"],
         "package_sha256": package["package_sha256"], "package_level": 1},
    ]


def replay(parent_dir: Path, *, task: str, criterion_id: str, atom_id: str,
           votes: list[dict] | None = None):
    """Full replay: classify -> rebuild package -> gate decide."""
    atom = spec_atoms_by_id(parent_dir)[atom_id]
    kinds = evidence_kinds_from_contract(atom.get("contract"))
    atom_class = classify_atom(kinds)
    package = rebuild_package(parent_dir, task=task, criterion_id=criterion_id,
                              atom_id=atom_id)
    if votes is None:
        votes = historical_votes(parent_dir, package)
    decision = cascade_decide(atom_class, votes, package=package)
    return {
        "atom_id": atom_id,
        "spec_evidence_kinds": kinds,
        "atom_class": atom_class,
        "package_id": package["package_id"],
        "package_sha256": package["package_sha256"],
        "package_quote_bytes": package["quote_bytes"],
        "votes": votes,
        "decision": decision,
    }
