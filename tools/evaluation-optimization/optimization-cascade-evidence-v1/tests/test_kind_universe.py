"""Pin the classifier kind universe against the frozen actor contract.

Parses actor-evidence-v61/scripts/evidence_routing.py and asserts the
sets in cascade/classify.py equal the frozen constants byte-for-byte
(C1 fix: the universe is evidence_routing.KNOWN_KINDS, not the runtime
evidence-reference universe).
"""
import re
from pathlib import Path

from cascade.classify import (
    BEHAVIOR_EVIDENCE_KINDS, CODE_KINDS, KNOWN_KINDS, RUNTIME_KINDS,
    STATIC_EVIDENCE_KINDS, UNSUPPORTED_RUNTIME_KINDS,
)
from flip_replay import ROOT

ROUTING = ROOT / "actor-evidence-v61" / "scripts" / "evidence_routing.py"


def _frozen_sets():
    text = ROUTING.read_text(encoding="utf-8")
    parsed = {}

    def grab(name):
        if name in parsed:
            return parsed[name]
        match = re.search(rf'^{name}\s*=\s*(.+)$', text, re.M)
        assert match, f"{name} not found in frozen evidence_routing.py"
        expression = match.group(1).strip()
        literal = re.findall(r'"([a-z_]+)"', expression)
        if literal:
            parsed[name] = frozenset(literal)
        else:
            # Expression form, e.g. KNOWN_KINDS = RUNTIME_KINDS | ... | CODE_KINDS
            names = [part.strip() for part in expression.split("|")]
            union = set()
            for part in names:
                assert re.fullmatch(r"[A-Z_]+", part), f"unparsed {name} = {expression!r}"
                union |= grab(part)
            parsed[name] = frozenset(union)
        return parsed[name]

    return {name: grab(name) for name in (
        "RUNTIME_KINDS", "UNSUPPORTED_RUNTIME_KINDS", "CODE_KINDS", "KNOWN_KINDS")}


def test_frozen_constants_exist_and_match():
    frozen = _frozen_sets()
    assert frozen["RUNTIME_KINDS"] == RUNTIME_KINDS
    assert frozen["UNSUPPORTED_RUNTIME_KINDS"] == UNSUPPORTED_RUNTIME_KINDS
    assert frozen["CODE_KINDS"] == CODE_KINDS
    assert frozen["KNOWN_KINDS"] == KNOWN_KINDS


def test_cascade_side_sets_derive_from_frozen():
    frozen = _frozen_sets()
    assert STATIC_EVIDENCE_KINDS == frozen["CODE_KINDS"]
    # Every runtime modality -- capturable or unsupported -- demands live
    # forensics for a PASS; geometry stays uncertain (source-recomputable,
    # never code-final).
    assert BEHAVIOR_EVIDENCE_KINDS == frozen["RUNTIME_KINDS"] | {"video", "audio"}
    assert "geometry" not in BEHAVIOR_EVIDENCE_KINDS
