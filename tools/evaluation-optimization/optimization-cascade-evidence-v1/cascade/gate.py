"""Cascade gate (P3-5 design items 3-4): vote admission + cascade decision.

Two iron rules (design doc line 189):
1. Dual judgment happens inside ONE evidence package -- never pair votes
   across packages or modalities (``invalid_cross_package_pair``).
2. The cascade operates at the evidence-package level -- escalation marks
   the parent/package, not a loose atom vote (see route.py).

Level-1 admission (the host-gate defense line, design doc line 191):
* behavior-class atom + level-1 code package + PASS  -> REJECT as
  ``invalid_scene_attempt`` and mark escalate. Precedent: T011/H05 v79
  (code written != happens in play).
* behavior-class atom + level-1 code package + FAIL/UNKNOWN -> ADMIT
  (T115/H01, T099/H12 precedents: code packages proving absence are fine).
* static-class atom + level-1 code package -> ADMIT any status.

Cascade decision on the two admitted votes of one package:
* dual FAIL with failure_basis=source_proven_missing on BOTH votes ->
  FINAL_FAIL_L1 (T115/T099 precedent, holds for behavior atoms too).
* static + dual PASS -> FINAL_PASS_L1.
* dual UNKNOWN -> ESCALATE_L2.
* anything mixed (PASS+FAIL, PASS+UNKNOWN, FAIL+UNKNOWN, a level-1 FAIL
  without the source_proven_missing basis, an admitted-vote shortfall
  after rejections) -> ESCALATE_L2.

Every terminal decision carries ``evidence_package_level`` so the final
report can state which level produced it (cost declaration, design doc
line 194).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Sequence

from cascade.classify import STATIC, gate_class
from cascade.code_package import package_is_code_only

FINAL_PASS_L1 = "FINAL_PASS_L1"
FINAL_FAIL_L1 = "FINAL_FAIL_L1"
ESCALATE_L2 = "ESCALATE_L2"

SOURCE_PROVEN_MISSING = "source_proven_missing"
INVALID_SCENE_ATTEMPT = "invalid_scene_attempt"
INVALID_CROSS_PACKAGE_PAIR = "invalid_cross_package_pair"

VALID_STATUSES = frozenset({"PASS", "FAIL", "UNKNOWN"})


@dataclass(frozen=True)
class VoteAdmission:
    """Result of admitting one vote through the host gate."""
    vote_id: str
    atom_gate_class: str
    package_level: int
    status: str
    admitted: bool
    failure_basis: str | None = None
    reason_code: str | None = None
    escalate: bool = False
    detail: str = ""


@dataclass(frozen=True)
class CascadeDecision:
    """Package-level cascade outcome for one atom-case."""
    package_id: str
    package_sha256: str
    atom_gate_class: str
    outcome: str
    votes: tuple[VoteAdmission, ...] = ()
    reason: str = ""
    evidence_package_level: int | None = None
    escalate: bool = False
    invalid_pair: bool = field(default=False)


def _vote_fields(vote: Mapping) -> tuple[str, int, str, str | None, str, str]:
    vote_id = vote.get("vote_id") or vote.get("slot")
    if not isinstance(vote_id, str) or not vote_id:
        raise ValueError("vote requires a vote_id or slot identifier")
    status = vote.get("status")
    if status not in VALID_STATUSES:
        raise ValueError(f"vote {vote_id}: status must be one of {sorted(VALID_STATUSES)}")
    package_level = vote.get("package_level", 1)
    if package_level not in (1, 2):
        raise ValueError(f"vote {vote_id}: package_level must be 1 or 2")
    failure_basis = vote.get("failure_basis")
    if failure_basis is not None and failure_basis != SOURCE_PROVEN_MISSING:
        raise ValueError(
            f"vote {vote_id}: unsupported failure_basis {failure_basis!r} "
            "(frozen actor only recognizes source_proven_missing, atomic_scene.py:1198)")
    package_sha = vote.get("package_sha256")
    if not isinstance(package_sha, str) or len(package_sha) != 64:
        raise ValueError(f"vote {vote_id}: package_sha256 (64-hex) is required")
    package_id = vote.get("package_id")
    if not isinstance(package_id, str) or not package_id:
        raise ValueError(f"vote {vote_id}: package_id is required")
    return vote_id, package_level, status, failure_basis, package_sha, package_id


def admit_vote(atom_class: str, vote: Mapping,
               *, package: Mapping | None = None) -> VoteAdmission:
    """Host-gate admission for a single dual-judgment vote.

    ``atom_class`` is the classifier output (static/behavior/uncertain).
    ``package`` (optional) is the evidence package the vote claims to
    judge; when present and code-only it must match the vote's own
    package identity, and its level/modality drive the gate.
    """
    side = gate_class(atom_class)
    vote_id, level, status, basis, package_sha, package_id = _vote_fields(vote)

    if package is not None:
        if package.get("package_id") != package_id or \
                package.get("package_sha256") != package_sha:
            return VoteAdmission(
                vote_id=vote_id, atom_gate_class=side, package_level=level,
                status=status, admitted=False,
                reason_code=INVALID_CROSS_PACKAGE_PAIR, escalate=True,
                detail="vote cites a different evidence package than the one under judgment")

    code_only = package_is_code_only(package) if package is not None else level == 1
    if code_only and side == "behavior" and status == "PASS":
        return VoteAdmission(
            vote_id=vote_id, atom_gate_class=side, package_level=1, status=status,
            admitted=False, reason_code=INVALID_SCENE_ATTEMPT, escalate=True,
            detail=("level-1 code-only package cannot PASS a behavior contract atom "
                    "(code presence is not runtime proof; T011/H05 v79 precedent); "
                    "rejected and the parent escalates to the level-2 live package"))
    return VoteAdmission(
        vote_id=vote_id, atom_gate_class=side, package_level=level, status=status,
        admitted=True, failure_basis=basis, reason_code=None, escalate=False, detail="")


def _final_fail_ok(admissions: Sequence[VoteAdmission],
                   votes: Sequence[Mapping]) -> bool:
    """Dual FAIL, both via the narrow source_proven_missing route."""
    if len(admissions) != 2 or any(a.status != "FAIL" for a in admissions):
        return False
    for vote in votes:
        if vote.get("failure_basis") != SOURCE_PROVEN_MISSING:
            return False
    return True


def cascade_decide(atom_class: str, votes: Sequence[Mapping],
                   *, package: Mapping | None = None) -> CascadeDecision:
    """Decide the package-level cascade outcome from the dual votes.

    ``votes`` must hold exactly the dual judgment (r1, r2) of ONE
    evidence package. Iron rule 1 is enforced first: both votes must
    cite one identical package_id + package_sha256.
    """
    side = gate_class(atom_class)
    if len(votes) != 2:
        raise ValueError("cascade_decide expects exactly the dual judgment (2 votes)")

    parsed = [_vote_fields(v) for v in votes]
    (id_a, _, _, _, sha_a, pid_a), (id_b, _, _, _, sha_b, pid_b) = parsed
    package_id, package_sha = pid_a, sha_a
    if (pid_a, sha_a) != (pid_b, sha_b):
        return CascadeDecision(
            package_id=pid_a, package_sha256=sha_a, atom_gate_class=side,
            outcome=ESCALATE_L2,
            votes=tuple(admit_vote(atom_class, v, package=package) for v in votes),
            reason=(f"iron rule 1 violated: {id_a} and {id_b} cite different evidence "
                    f"packages ({pid_a} vs {pid_b}); cross-package pairing is invalid"),
            escalate=True, invalid_pair=True)

    admissions = tuple(admit_vote(atom_class, v, package=package) for v in votes)
    admitted = [a for a in admissions if a.admitted]
    rejected = [a for a in admissions if not a.admitted]

    if rejected:
        # Any rejected vote (behavior code PASS, cross-package claim) escalates
        # the whole package; admitted votes are frozen as level-1 artifacts.
        codes = sorted({a.reason_code for a in rejected if a.reason_code})
        return CascadeDecision(
            package_id=package_id, package_sha256=package_sha, atom_gate_class=side,
            outcome=ESCALATE_L2, votes=admissions,
            reason=f"rejected votes ({', '.join(codes)}); package escalates to level 2",
            escalate=True)

    statuses = [a.status for a in admitted]
    if statuses == ["FAIL", "FAIL"] and _final_fail_ok(admitted, votes):
        return CascadeDecision(
            package_id=package_id, package_sha256=package_sha, atom_gate_class=side,
            outcome=FINAL_FAIL_L1, votes=admissions,
            reason=("dual FAIL via failure_basis=source_proven_missing on the same "
                    "code package (T115/H01, T099/H12 precedent); terminal at level 1"),
            evidence_package_level=1, escalate=False)
    if statuses == ["FAIL", "FAIL"]:
        # A level-1 FAIL without the narrow absence route cannot be trusted:
        # the code package carries no runtime observation for an ordinary FAIL.
        return CascadeDecision(
            package_id=package_id, package_sha256=package_sha, atom_gate_class=side,
            outcome=ESCALATE_L2, votes=admissions,
            reason=("dual FAIL but not both via source_proven_missing; a code package "
                    "cannot ground an ordinary observed counterexample"),
            escalate=True)
    if statuses == ["PASS", "PASS"]:
        if side == "static":
            return CascadeDecision(
                package_id=package_id, package_sha256=package_sha, atom_gate_class=side,
                outcome=FINAL_PASS_L1, votes=admissions,
                reason=("static contract atom (spec evidence kinds == {source}); dual "
                        "PASS on the code package is terminal at level 1"),
                evidence_package_level=1, escalate=False)
        # Unreachable for code packages (admission rejects behavior PASS first),
        # but kept as the hard backstop for any non-code level-1 shape.
        return CascadeDecision(
            package_id=package_id, package_sha256=package_sha, atom_gate_class=side,
            outcome=ESCALATE_L2, votes=admissions,
            reason=("dual PASS on a behavior-class atom at level 1 is never final"),
            escalate=True)
    if statuses == ["UNKNOWN", "UNKNOWN"]:
        return CascadeDecision(
            package_id=package_id, package_sha256=package_sha, atom_gate_class=side,
            outcome=ESCALATE_L2, votes=admissions,
            reason="dual UNKNOWN; the code package could not decide -- escalate",
            escalate=True)
    # Mixed outcomes (PASS+FAIL, PASS+UNKNOWN, FAIL+UNKNOWN) and any
    # ordering thereof.
    return CascadeDecision(
        package_id=package_id, package_sha256=package_sha, atom_gate_class=side,
        outcome=ESCALATE_L2, votes=admissions,
        reason=f"mixed dual outcome {sorted(statuses)}; escalate to level 2",
        escalate=True)
