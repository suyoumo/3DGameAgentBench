"""Cascade atom classifier (P3-5 design item 1; C1 fix 2026-11-16).

Labels are derived from the frozen spec evidence kinds -- zero new
annotation cost. The kind universe is THE FROZEN CONTRACT UNIVERSE of
scripts/evidence_routing.py in actor-evidence-v61 (NOT the runtime
evidence-reference universe of evidence_contract.py:203 -- that was the
C1 defect the anonymous system review caught):

    RUNTIME_KINDS            = {state, image, hud, console, event}
    UNSUPPORTED_RUNTIME_KINDS = {geometry, video, audio}
    CODE_KINDS               = {code, source}
    KNOWN_KINDS              = the union above (+ legacy "other" placeholder)

tests/test_kind_universe.py pins these constants against the frozen actor
file byte-for-byte, so drift is loud.

Semantics (design doc line 188-192, extended per the review fixes):
* kinds non-empty and kinds <= CODE_KINDS          -> static atom
  ("code" is a source-shaped satisfier, same side as "source")
* kinds & BEHAVIOR_EVIDENCE_KINDS != {}             -> behavior atom
  (BEHAVIOR = RUNTIME_KINDS + {video, audio}: every runtime modality,
  capturable or not, requires live forensics for a PASS)
* anything else ({geometry}, {geometry, source}, empty, missing evidence,
  legacy "other", unknown kinds)                    -> uncertain

Alternative routes (``contract.evidence_any_of``, review v3 finding C-X1 --
semantics aligned with optimization-intake-gate-v1/intake_check.py
``evaluate_atom``): the classification input is the CONSERVATIVE UNION of the
common evidence kinds and every alternative branch's kinds, because the plan
layer may select any branch:
* any branch (or the common obligations) contains a runtime modality ->
  BEHAVIOR (the behavior side must own the atom whichever route is chosen);
* common + every branch are all static kinds                       -> STATIC;
* unknown kinds anywhere, or placeholder-only obligations           -> UNCERTAIN.
A ``source``-common + ``[[image], [code]]`` atom therefore classifies
BEHAVIOR on the cascade side even though a code-only branch exists -- a
level-1 code PASS can never be final for it, mirroring the intake gate's
per-branch evaluation.

Uncertain atoms are handled naturally by the cascade: they take the code
package first, and because the gate cannot trust a code PASS for them,
``gate_class`` maps them onto the behavior (PASS-blocking) side. The FAIL /
UNKNOWN routes stay open exactly as for behavior atoms. Unknown kinds are
recorded on the classification row (``unknown_kinds``) -- visible, not
silent, but never an abort (C1 lesson: a classifier must classify the
corpus it reads, 74 specs / 3598 atoms / zero exceptions).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Iterator, Mapping, Sequence

# --- Frozen contract-universe constants (scripts/evidence_routing.py) ---
RUNTIME_KINDS = frozenset({"state", "image", "hud", "console", "event"})
UNSUPPORTED_RUNTIME_KINDS = frozenset({"geometry", "video", "audio"})
CODE_KINDS = frozenset({"code", "source"})
KNOWN_KINDS = frozenset(RUNTIME_KINDS | UNSUPPORTED_RUNTIME_KINDS | CODE_KINDS)
LEGACY_PLACEHOLDER_KIND = "other"  # unresolved placeholder, evidence_routing.py:16-22

# --- Cascade classification sets ---
STATIC_EVIDENCE_KINDS = frozenset(CODE_KINDS)                      # {source, code}
BEHAVIOR_EVIDENCE_KINDS = frozenset(RUNTIME_KINDS | {"video", "audio"})
SUPPORTED_EVIDENCE_KINDS = frozenset(KNOWN_KINDS | {LEGACY_PLACEHOLDER_KIND})

AtomClass = str  # "static" | "behavior" | "uncertain"

STATIC: AtomClass = "static"
BEHAVIOR: AtomClass = "behavior"
UNCERTAIN: AtomClass = "uncertain"


def _normalize(kinds: Iterable[str]) -> tuple[list[str], list[str]]:
    """Return (known kinds, unknown kinds) -- deduped, order-preserving."""
    known, unknown = [], []
    for kind in kinds:
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError(f"evidence kind must be a non-empty string, got {kind!r}")
        kind = kind.strip()
        bucket = known if kind in KNOWN_KINDS or kind == LEGACY_PLACEHOLDER_KIND else unknown
        if kind not in bucket:
            bucket.append(kind)
    return known, unknown


def evidence_kinds_from_contract(contract: Mapping | None) -> list[str]:
    """Extract the classification kind list from a spec atom contract.

    Returns the CONSERVATIVE UNION of the common evidence kinds
    (``contract.evidence``) and every alternative branch's kinds
    (``contract.evidence_any_of``) -- the intake-gate-aligned semantics for
    alternative routes (review v3 C-X1). Legacy unresolved placeholders
    ("other") are dropped, mirroring evidence_routing._kinds(unresolved=True);
    they route the atom to ``uncertain`` via the placeholder path, never to
    static.
    """
    if contract is None:
        return []
    kinds = [k for k in _common_kinds_from_contract(contract)
             if k != LEGACY_PLACEHOLDER_KIND]
    for route in alternative_kinds_from_contract(contract):
        kinds.extend(kind for kind in route if kind != LEGACY_PLACEHOLDER_KIND)
    known, _unknown = _normalize(kinds)
    return known


def _common_kinds_from_contract(contract: Mapping | None) -> list[str]:
    """RAW kind list of the common (AND) obligations (placeholders kept,
    so callers can route placeholder obligations to ``uncertain``)."""
    if contract is None:
        return []
    evidence = contract.get("evidence")
    if evidence is None:
        return []
    if not isinstance(evidence, list):
        raise ValueError("contract.evidence must be a list when present")
    kinds = []
    for entry in evidence:
        if not isinstance(entry, Mapping):
            raise ValueError("contract.evidence entries must be objects")
        kinds.append(entry.get("kind"))
    return kinds


def alternative_kinds_from_contract(contract: Mapping | None) -> list[list[str]]:
    """Per-branch raw kind lists of ``contract.evidence_any_of``.

    Mirrors the frozen router (evidence_routing.alternative_evidence): the
    field must be a non-empty list of non-empty branch lists of objects; a
    malformed shape raises ValueError instead of silently ignoring the
    alternative routes. Placeholder kinds ("other") are kept in the raw
    lists so callers can route placeholder-only branches to ``uncertain``.
    """
    if contract is None:
        return []
    alternatives = contract.get("evidence_any_of")
    if alternatives is None:
        return []
    if not isinstance(alternatives, list) or not alternatives:
        raise ValueError("contract.evidence_any_of must be a non-empty list when present")
    routes: list[list[str]] = []
    for route in alternatives:
        if not isinstance(route, list):
            raise ValueError("contract.evidence_any_of branches must be lists")
        kinds = []
        for entry in route:
            if not isinstance(entry, Mapping):
                raise ValueError("contract.evidence_any_of entries must be objects")
            kinds.append(entry.get("kind"))
        if not kinds:
            raise ValueError("empty evidence alternative branch")
        routes.append(kinds)
    return routes


def classify_atom(evidence_kinds: Sequence[str] | None) -> AtomClass:
    """Classify one atom from its frozen spec evidence kinds."""
    known, unknown = _normalize(evidence_kinds or [])
    kinds = frozenset(known)
    if kinds & BEHAVIOR_EVIDENCE_KINDS:
        return BEHAVIOR
    if unknown:
        # An obligation outside KNOWN_KINDS is unspecified for this
        # classifier; the atom can never finalize on a code PASS.
        return UNCERTAIN
    if kinds and kinds <= STATIC_EVIDENCE_KINDS:
        return STATIC
    return UNCERTAIN


def classify_spec_atom(spec_atom: Mapping) -> AtomClass:
    """Classify a spec atom dict (``contract.evidence[].kind`` path)."""
    return classify_atom(evidence_kinds_from_contract(spec_atom.get("contract")))


def gate_class(atom_class: AtomClass) -> str:
    """Map an atom class onto the two gate sides.

    ``static`` keeps the level-1 code-package PASS route; ``behavior`` and
    ``uncertain`` share the PASS-blocking side (a code PASS can never be
    final for them -- conservative by design, design doc line 192).
    """
    if atom_class == STATIC:
        return "static"
    if atom_class in (BEHAVIOR, UNCERTAIN):
        return "behavior"
    raise ValueError(f"unknown atom class {atom_class!r}")


def iter_spec_atoms(request_json: Mapping) -> Iterator[tuple[str, str, Mapping]]:
    """Yield (criterion_id, atom_id, atom) from a frozen request.json.

    Path: rubric_specification.detailed_rubrics.rubrics[].atoms[]
    (verified against T115/T099/T011 frozen outputs, 2026-11-16).
    """
    rubrics = (((request_json or {}).get("rubric_specification") or {})
               .get("detailed_rubrics") or {}).get("rubrics")
    if not isinstance(rubrics, list):
        raise ValueError("request.json lacks rubric_specification.detailed_rubrics.rubrics[]")
    for rubric in rubrics:
        if not isinstance(rubric, Mapping):
            raise ValueError("rubric entries must be objects")
        criterion = rubric.get("criterion_id")
        for atom in rubric.get("atoms") or []:
            if not isinstance(atom, Mapping):
                raise ValueError("atom entries must be objects")
            yield criterion, atom.get("id"), atom


def classify_request(request_json: Mapping) -> list[dict]:
    """Classify every atom of a frozen request.json.

    Returns one row per atom: criterion_id, atom_id, evidence_kinds,
    unknown_kinds, atom_class, gate_class (plus evidence_any_of_branches
    when the contract carries alternative routes). This is the level-1
    cascade plan seed.

    Alternative routes (C-X1): branch kinds merge into the classification
    input (conservative union -- see evidence_kinds_from_contract), so any
    runtime-modality branch puts the atom on the behavior side regardless of
    which route the plan layer later selects.
    """
    rows = []
    for criterion, atom_id, atom in iter_spec_atoms(request_json):
        contract = atom.get("contract") or {}
        raw_kinds = list(_common_kinds_from_contract(contract))
        branches = alternative_kinds_from_contract(contract)
        for route in branches:
            raw_kinds.extend(route)
        known, unknown = _normalize([k for k in raw_kinds if k != LEGACY_PLACEHOLDER_KIND])
        # Placeholders route to uncertain: never static, never silently dropped.
        has_placeholder = any(k == LEGACY_PLACEHOLDER_KIND for k in raw_kinds if k)
        kinds = [k for k in known]
        # Unknown kinds join the classify_atom input (its own contract: any
        # unknown obligation routes to uncertain unless a behavior kind
        # dominates) -- previously the row path dropped them, silently
        # classifying {source, <unknown>} as static.
        atom_class = classify_atom(kinds + unknown)
        if has_placeholder and atom_class == STATIC:
            atom_class = UNCERTAIN  # placeholder obligations cannot be code-satisfied
        row = {
            "criterion_id": criterion,
            "atom_id": atom_id,
            "evidence_kinds": kinds,
            "unknown_kinds": unknown,
            "legacy_placeholder": has_placeholder,
            "atom_class": atom_class,
            "gate_class": gate_class(atom_class),
        }
        if branches:
            row["evidence_any_of_branches"] = len(branches)
        rows.append(row)
    return rows


def classify_spec_artifact(spec_artifact: Mapping) -> list[dict]:
    """Classify a rubric_decomposition spec artifact (specifications/*.json
    and step-specifications/*.json shape: top-level detailed_rubrics)."""
    wrapped = {"rubric_specification": spec_artifact}
    return classify_request(wrapped)


def load_request(path: str | Path) -> Mapping:
    return json.loads(Path(path).read_text(encoding="utf-8"))
