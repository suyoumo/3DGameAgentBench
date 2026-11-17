"""P3-5 cascade forensics core (optimization-cascade-evidence-v1).

Zero API, zero credentials, stdlib only. Decision core for the evidence
cascade designed in HardBench37 audit doc section P3 item 5
(2026-11-16). See DESIGN-NOTES.md in this directory for the decision log.
"""
from cascade.classify import (
    BEHAVIOR_EVIDENCE_KINDS,
    CODE_KINDS,
    KNOWN_KINDS,
    RUNTIME_KINDS,
    STATIC_EVIDENCE_KINDS,
    SUPPORTED_EVIDENCE_KINDS,
    UNSUPPORTED_RUNTIME_KINDS,
    AtomClass,
    alternative_kinds_from_contract,
    classify_atom,
    classify_request,
    classify_spec_artifact,
    classify_spec_atom,
    evidence_kinds_from_contract,
    gate_class,
    iter_spec_atoms,
)
from cascade.code_package import (
    CodePackageError,
    build_code_package,
    canonical_json,
    package_is_code_only,
    parse_legacy_source_evidence,
    verify_code_package,
)
from cascade.gate import (
    ESCALATE_L2,
    FINAL_FAIL_L1,
    FINAL_PASS_L1,
    CascadeDecision,
    VoteAdmission,
    admit_vote,
    cascade_decide,
)
from cascade.route import EscalationRecord, route_escalation

__all__ = [
    "BEHAVIOR_EVIDENCE_KINDS", "STATIC_EVIDENCE_KINDS", "SUPPORTED_EVIDENCE_KINDS",
    "CODE_KINDS", "KNOWN_KINDS", "RUNTIME_KINDS", "UNSUPPORTED_RUNTIME_KINDS",
    "AtomClass", "classify_atom", "classify_spec_atom", "classify_request",
    "classify_spec_artifact", "evidence_kinds_from_contract",
    "alternative_kinds_from_contract", "gate_class",
    "iter_spec_atoms",
    "CodePackageError", "build_code_package", "canonical_json",
    "package_is_code_only", "parse_legacy_source_evidence", "verify_code_package",
    "ESCALATE_L2", "FINAL_FAIL_L1", "FINAL_PASS_L1",
    "CascadeDecision", "VoteAdmission", "admit_vote", "cascade_decide",
    "EscalationRecord", "route_escalation",
]
