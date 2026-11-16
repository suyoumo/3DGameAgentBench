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

Semantics (design doc line 188-192, extended per the review fix):
* kinds non-empty and kinds <= CODE_KINDS          -> static atom
  ("code" is a source-shaped satisfier, same side as "source")
* kinds & BEHAVIOR_EVIDENCE_KINDS != {}             -> behavior atom
  (BEHAVIOR = RUNTIME_KINDS + {video, audio}: every runtime modality,
  capturable or not, requires live forensics for a PASS)
* anything else ({geometry}, {geometry, source}, empty, missing evidence,
  legacy "other", unknown kinds)                    -> uncertain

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
    """Extract the frozen evidence kind list from a spec atom contract.

    Legacy unresolved placeholders ("other") are dropped, mirroring
    evidence_routing._kinds(unresolved=True); they route the atom to
    ``uncertain`` via the empty/other path, never to static.
    """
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
        kind = entry.get("kind")
        if kind == LEGACY_PLACEHOLDER_KIND:
            continue
        kinds.append(kind)
    known, _unknown = _normalize(kinds)
    return known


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
    unknown_kinds, atom_class, gate_class. This is the level-1 cascade
    plan seed.
    """
    rows = []
    for criterion, atom_id, atom in iter_spec_atoms(request_json):
        contract = atom.get("contract") or {}
        evidence = contract.get("evidence") or []
        raw_kinds = [entry.get("kind") if isinstance(entry, Mapping) else None
                     for entry in evidence]
        known, unknown = _normalize([k for k in raw_kinds if k != LEGACY_PLACEHOLDER_KIND])
        # Placeholders route to uncertain: never static, never silently dropped.
        has_placeholder = any(k == LEGACY_PLACEHOLDER_KIND for k in raw_kinds if k)
        kinds = [k for k in known]
        atom_class = classify_atom(kinds)
        if has_placeholder and atom_class == STATIC:
            atom_class = UNCERTAIN  # placeholder obligations cannot be code-satisfied
        rows.append({
            "criterion_id": criterion,
            "atom_id": atom_id,
            "evidence_kinds": kinds,
            "unknown_kinds": unknown,
            "legacy_placeholder": has_placeholder,
            "atom_class": atom_class,
            "gate_class": gate_class(atom_class),
        })
    return rows


def classify_spec_artifact(spec_artifact: Mapping) -> list[dict]:
    """Classify a rubric_decomposition spec artifact (specifications/*.json
    and step-specifications/*.json shape: top-level detailed_rubrics)."""
    wrapped = {"rubric_specification": spec_artifact}
    return classify_request(wrapped)


def load_request(path: str | Path) -> Mapping:
    return json.loads(Path(path).read_text(encoding="utf-8"))
