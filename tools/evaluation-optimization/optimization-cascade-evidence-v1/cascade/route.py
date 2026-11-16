"""Escalation router (P3-5 design item 4; C2-fix of the anonymous system
review v2: dual independent lineages, no cross-package import).

Marks a parent for the level-2 package. Level 2 is the CURRENT live
forensics flow -- the P0-A baseline launcher process, unchanged; this
module never touches it, it only produces the handoff record.

Identity semantics (review finding C2): a code package and a live package
are DIFFERENT PLANS, so under the P0-A identity XOR they are two
independent complete acquisition lineages BY CONSTRUCTION:

* level-1 code package: its own frozen batch (T115-style full driver run
  bound to its own frozen-parent/manifest);
* level-2 live package: a FRESH complete lineage -- its own review, its
  own capture, its own frozen batch. NO level-1 artifact is imported into
  it (a fresh batch forbids every import; a frozen-continuation batch
  requires byte-identical plans, which a plan change can never satisfy).

Iron rule 1 (same-package dual judgment) is therefore preserved exactly
because each package judges internally; the two lineages are linked only
at the RECORD level by this escalation record (audit + final-report
level attribution), never by driver identity machinery.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Mapping, Sequence

from cascade.gate import ESCALATE_L2, CascadeDecision

ROUTE_SCHEMA_VERSION = 2
LEVEL_2_FLOW = "P0-A baseline launcher live-forensics flow (unchanged)"

LINEAGE_POLICY = {
    "level_1_lineage": "independent complete acquisition lineage (own frozen batch, "
                       "own review, own sourceproof plan)",
    "level_2_lineage": "independent fresh lineage: own review, own capture, own "
                       "frozen batch (plan differs from level 1 by construction)",
    "cross_package_import": "forbidden -- P0-A identity XOR: a fresh batch admits no "
                            "imports and a frozen-continuation batch requires a "
                            "byte-identical plan, which a level-2 plan can never be",
    "record_linkage": "this escalation record links the lineages for audit and "
                      "final-report level attribution ONLY; the driver identity "
                      "machinery is never used across packages",
    "iron_rule_1": "enforced per package by the cascade gate (same package_sha256 "
                   "on both votes of every dual judgment); never across packages",
}


@dataclass(frozen=True)
class EscalationRecord:
    """Level-2 handoff record for one escalated package/parent."""
    schema_version: int
    action: str                     # always "escalate_level_2"
    task: str
    criterion_id: str
    atom_id: str
    case_id: str
    parent_id: str
    level_1_package_id: str
    level_1_package_sha256: str
    escalation_reason: str
    reason_codes: tuple[str, ...]
    frozen_level_1_votes: tuple[Mapping, ...]
    level_2_flow: str
    lineage_policy: Mapping

    def to_json_dict(self) -> dict:
        record = asdict(self)
        record["frozen_level_1_votes"] = list(self.frozen_level_1_votes)
        record["reason_codes"] = list(self.reason_codes)
        record["lineage_policy"] = dict(self.lineage_policy)
        return record


def route_escalation(decision: CascadeDecision, *,
                     task: str,
                     parent_id: str,
                     votes: Sequence[Mapping] | None = None,
                     case_id: str = "case-1") -> EscalationRecord:
    """Build the level-2 escalation record from a cascade decision.

    ``votes`` default to the decision's own admissions (snapshot form);
    pass the raw votes to freeze their full original shape instead.
    """
    if not decision.escalate:
        raise ValueError(
            f"route_escalation only routes escalate decisions, got {decision.outcome}")
    if decision.outcome != ESCALATE_L2:
        raise ValueError(f"unexpected outcome for escalation: {decision.outcome}")

    frozen = []
    source_votes = votes if votes is not None else [
        {"vote_id": a.vote_id, "status": a.status,
         "failure_basis": a.failure_basis, "admitted": a.admitted,
         "reason_code": a.reason_code}
        for a in decision.votes]
    for vote in source_votes:
        entry = dict(vote)
        entry.pop("package_sha256", None)  # already frozen at record level
        entry.pop("package_id", None)
        frozen.append(entry)

    codes = sorted({a.reason_code for a in decision.votes if a.reason_code}) or ["mixed_or_unknown"]
    return EscalationRecord(
        schema_version=ROUTE_SCHEMA_VERSION,
        action="escalate_level_2",
        task=task,
        criterion_id=_criterion_of(decision),
        atom_id=_atom_of(decision),
        case_id=case_id,
        parent_id=parent_id,
        level_1_package_id=decision.package_id,
        level_1_package_sha256=decision.package_sha256,
        escalation_reason=decision.reason,
        reason_codes=tuple(codes),
        frozen_level_1_votes=tuple(frozen),
        level_2_flow=LEVEL_2_FLOW,
        lineage_policy=LINEAGE_POLICY,
    )


def _criterion_of(decision: CascadeDecision) -> str:
    # package_id shape: <task>.<criterion>.<atom>.<case>.codepkg-l1
    parts = decision.package_id.split(".")
    return parts[1] if len(parts) >= 5 else ""


def _atom_of(decision: CascadeDecision) -> str:
    parts = decision.package_id.split(".")
    return parts[2] if len(parts) >= 5 else ""


def write_escalation_record(record: EscalationRecord, path: str | Path) -> Path:
    """Persist one escalation record (incremental-disk discipline)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(record.to_json_dict(), ensure_ascii=False, indent=1),
                      encoding="utf-8")
    return target
