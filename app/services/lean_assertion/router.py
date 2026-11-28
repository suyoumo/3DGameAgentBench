"""Route each atom to the evaluator that can actually decide it.

The planner already tells us, per atom, why the state route cannot be used
("needs_visual: HUD text", "needs_geometry: ...", "precondition_unreachable: ..."). That reason is
a routing signal, not a dead end: this module turns it into the channel that should own the atom.

Measured motivation: on F1/F2, 79% of atoms were not plannable for the state route, but the
reasons were concrete and channel-specific. Sending them all back to the general pipeline is what
makes an evaluation expensive and inconclusive; routing them by reason is what makes each channel
do the work it is good at.
"""
from __future__ import annotations

# reason prefix -> (channel, what that channel must provide)
ROUTES = {
    "needs_visual": ("F3_visual", "a screenshot taken at the moment the atom names"),
    "needs_geometry": ("geometry", "a scene-graph measurement, or exported numbers that stand in for it"),
    "needs_source": ("F6_static", "the source text plus a literal search"),
    "needs_many_trials": ("F5_statistical", "N scripted runs under the stepped clock"),
    "state_field_missing": ("artifact_gap", "the product must export this field; not an evaluator problem"),
    "precondition_unreachable": ("arrival", "a controller that drives the game into the required state"),
    "needs_fixture": ("artifact_gap", "the atom requires state injection the harness does not authorize"),
    "unclear": ("rubric_gap", "the atom text does not pin down a checkable outcome"),
}

# Which channels are actually implemented today, so a route can be marked actionable or not.
AVAILABLE = {"F3_visual", "F6_static", "F5_statistical", "geometry", "arrival"}


def route_for(plan: dict) -> dict:
    """Return the channel that should own an atom the state route declined."""
    if plan.get("feasible"):
        return {"channel": "F1_state_assertion", "available": True, "reason": "planned feasible"}
    reason = plan.get("infeasible_reason") or "unclear: not planned"
    head = reason.split(":", 1)[0].strip()
    channel, need = ROUTES.get(head, ("unclassified", reason[:120]))
    return {"channel": channel, "available": channel in AVAILABLE,
            "reason": reason, "channel_needs": need}


def route_summary(plans: list) -> dict:
    """Aggregate routing over a batch: how many atoms each channel should take."""
    from collections import Counter
    counts = Counter()
    for plan in plans:
        counts[route_for(plan)["channel"]] += 1
    return dict(counts.most_common())


__all__ = ["ROUTES", "AVAILABLE", "route_for", "route_summary"]
