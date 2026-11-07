"""Route evidence conjunctions and alternatives without using semantic labels as capabilities."""
from __future__ import annotations

RUNTIME_KINDS = {"state", "image", "hud", "console", "event"}
UNSUPPORTED_RUNTIME_KINDS = {"geometry", "video", "audio"}
CODE_KINDS = {"code", "source"}
KNOWN_KINDS = RUNTIME_KINDS | UNSUPPORTED_RUNTIME_KINDS | CODE_KINDS


def _kinds(entries):
    if not isinstance(entries, list):
        raise ValueError("evidence must be a list")
    kinds = set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("kind"), str) or entry["kind"] not in KNOWN_KINDS:
            raise ValueError("unknown or missing evidence kind")
        kinds.add(entry["kind"])
    return kinds


def common_evidence(atom):
    return _kinds((atom.get("contract") or {}).get("evidence", []))


def alternative_evidence(atom):
    alternatives = (atom.get("contract") or {}).get("evidence_any_of", [])
    if not isinstance(alternatives, list):
        raise ValueError("evidence_any_of must be a list")
    routes = [_kinds(route) for route in alternatives]
    if any(not route for route in routes):
        raise ValueError("empty evidence alternative")
    return routes


def evidence_selection(atom, preferred_route=None):
    """Select one complete supported OR branch; common evidence is always ANDed in."""
    common, alternatives = common_evidence(atom), alternative_evidence(atom)
    choices = [common | branch for branch in alternatives] if alternatives else [common]
    supported = []
    for required in choices:
        if not required or required & UNSUPPORTED_RUNTIME_KINDS:
            continue
        observed = required - CODE_KINDS
        route = ("static_source" if not observed else "native_visual"
                 if observed == {"image"} else "runtime_state")
        supported.append((route, required))
    if preferred_route == "runtime_unsupported":
        return {"route": preferred_route, "selected_evidence": [], "static_code_required": False}
    if preferred_route is not None:
        supported = [choice for choice in supported if choice[0] == preferred_route]
        if not supported:
            raise ValueError("planned route cannot satisfy the complete evidence contract")
    if not supported:
        return {"route": "runtime_unsupported", "selected_evidence": [], "static_code_required": False}
    # Deterministic, low-cost selection among genuinely interchangeable evidence branches.
    order = {"static_source": 0, "native_visual": 1, "runtime_state": 2}
    route, required = min(supported, key=lambda choice: (order[choice[0]], len(choice[1])))
    return {"route": route, "selected_evidence": sorted(required),
            "static_code_required": bool(required & CODE_KINDS)}


def atom_route(atom):
    return evidence_selection(atom)["route"]


def needs_static_code(atom):
    return evidence_selection(atom)["static_code_required"]


def route_counts(spec):
    from collections import Counter
    return dict(Counter(atom_route(atom)
                        for parent in spec["detailed_rubrics"]["rubrics"]
                        for atom in parent["atoms"]))
