"""Recover UNKNOWN atom cases through the lean channels, then re-aggregate the parent.

Why this exists
---------------
The general pipeline leaves an atom UNKNOWN with a reason that names a channel:
``unplannable_adapter_route`` (the builder could not write a native-input route),
``insufficient_evidence`` (the sampled window was too sparse), ``state_field_missing``, and so on.
Until now those reasons were published and the atom stayed UNKNOWN -- the seven channels in this
package were built and measured but nothing in the production flow called them.

This module is the single place that connects them:

    UNKNOWN atom case -> router.route_for() -> the channel that owns it -> decisive case or a
    better-named gap -> atomic_scene.parent_row() re-aggregates the parent by the same rules

What it deliberately does NOT do
--------------------------------
It never turns an UNKNOWN into a PASS without evidence: only a channel that actually executed
and returned PASS/FAIL replaces a case. A channel that is unavailable, or that cannot reach the
required game state, leaves the original diagnostic exactly as it was and records why.
"""
from __future__ import annotations

from copy import deepcopy

# Reasons whose atom the state-assertion channel may be able to decide after all: the builder
# declined the route, but a scripted plan under the stepped clock may still reach it.
STATE_ROUTE_REASONS = frozenset({"unplannable_adapter_route", "unplannable_capacity",
                                 "insufficient_evidence", "state_field_missing"})


def candidates(results, *, reasons=STATE_ROUTE_REASONS):
    """Atom cases in ``results`` that a lean channel could still decide.

    Returns ``[(criterion_id, atom_id, case_id, diagnostic, route)]``. Only cases the host
    actually failed to judge are considered; a decisive case is never re-run.
    """
    from app.services.lean_assertion.router import NOT_A_CHANNEL_GAP, route_for

    out, seen = [], set()
    for row in results:
        for part in row.get("diagnostics") or []:
            atom_id, case_id = part.get("atom_id"), part.get("case_id")
            if atom_id is None or part.get("status") != "UNKNOWN":
                continue
            if (atom_id, case_id) in seen:
                continue
            reason = part.get("unknown_reason") or ""
            if reason in NOT_A_CHANNEL_GAP:
                continue  # a judging outcome; a channel has nothing to add
            route = route_for({"feasible": False, "infeasible_reason": reason})
            if not route["available"]:
                continue
            # The state channel is what this pass runs; a reason that routes anywhere else is
            # reported in the summary instead of being run through the wrong channel.
            if route["channel"] != "F1_state_assertion":
                continue
            if reasons is not None and reason not in reasons:
                continue
            seen.add((atom_id, case_id))
            out.append((row["criterion_id"], atom_id, case_id, part, route))
    return out


def atoms_for(specification, wanted):
    """The frozen atom dicts (parent_id included) for the atom ids in ``wanted``."""
    by_id = {}
    for parent in specification["detailed_rubrics"]["rubrics"]:
        for atom in parent.get("atoms") or []:
            by_id[atom["id"]] = {**atom, "atom_id": atom["id"],
                                 "parent_id": parent["criterion_id"]}
    unique = list(dict.fromkeys(wanted))
    missing = [atom_id for atom_id in unique if atom_id not in by_id]
    if missing:
        raise ValueError("atom ids are not in the frozen specification: " + ", ".join(sorted(set(missing))[:5]))
    return [by_id[atom_id] for atom_id in unique]


def merge(results, decided, *, criteria):
    """Replace the diagnostics of atoms the lean pass decided, then re-aggregate their parents.

    ``decided`` maps ``atom_id`` to the lean diagnostic. Two rules keep this from masking a
    result the pipeline already produced:

    * only PASS/FAIL replace anything -- an UNKNOWN from a channel is a named gap, not progress
      over the gap the pipeline already named, so the original diagnostic stands;
    * only an atom whose EVERY case was UNKNOWN is replaced. If one of an atom's cases was
      already judged, a second channel must not overwrite that case set: a FAIL there would
      disappear. Those atoms are reported as ``not_replaced`` instead.
    """
    from app.services.atomic_scene import parent_row

    by_criterion = {row["id"]: row for row in criteria}
    wanted = {atom_id for atom_id, part in decided.items()
              if part.get("status") in {"PASS", "FAIL"}}
    if not wanted:
        return results, {}
    out, notes, refused = [], {}, set()
    for row in results:
        criterion_id = row["criterion_id"]
        parts = row.get("diagnostics") or []
        if not any(part.get("atom_id") in wanted for part in parts):
            out.append(row)
            continue
        atom_statuses = {}
        for part in parts:
            atom_statuses.setdefault(part.get("atom_id"), set()).add(part.get("status"))
        replaceable = {atom_id for atom_id in wanted
                       if atom_id in atom_statuses and atom_statuses[atom_id] == {"UNKNOWN"}}
        refused |= {atom_id for atom_id in wanted if atom_id in atom_statuses} - replaceable
        if not replaceable:
            out.append(row)
            continue
        merged = []
        for part in parts:
            atom_id = part.get("atom_id")
            if atom_id in replaceable:
                # Each replaced atom contributes exactly one lean case, once. The frozen
                # dimension/category/role come from the specification's diagnostic, not from the
                # channel: a channel that names its own metadata could relabel the atom.
                if not any(m.get("atom_id") == atom_id for m in merged if isinstance(m, dict)):
                    meta = {key: part.get(key) for key in ("dimension", "category", "role", "case_text")}
                    merged.append({**meta, **decided[atom_id], "criterion_id": criterion_id})
                    notes.setdefault(criterion_id, []).append(atom_id)
            else:
                merged.append(part)
        out.append(parent_row(by_criterion[criterion_id], merged))
    if refused:
        notes["not_replaced"] = sorted(refused)
    return out, notes


def recovery_summary(before, after, decided):
    """What the pass changed, in the terms the coverage report uses.

    ``routed`` is the part that matters for the next round: atoms the channel itself declined,
    carrying the channel that owns them and the reason, so a gap is never just "UNKNOWN" again.
    """
    from app.services.lean_assertion.router import route_for

    def decided_parents(rows):
        return sum(1 for row in rows if row.get("scene_status") in {"PASS", "FAIL"})

    routed = {}
    for atom_id, part in decided.items():
        if part.get("status") in {"PASS", "FAIL"}:
            continue
        reason = (part.get("unknown_reason") or part.get("not_planned_reason") or "unclear")
        route = route_for({"feasible": False, "infeasible_reason": reason})
        if route["channel"] in {"F1_state_assertion", "unclassified"}:
            continue  # it already had its turn, or nothing owns it
        routed.setdefault(route["channel"], []).append(atom_id)
    return {
        "attempted": len(decided),
        "decisive": sum(1 for part in decided.values() if part.get("status") in {"PASS", "FAIL"}),
        "unavailable": sum(1 for part in decided.values() if part.get("status") not in {"PASS", "FAIL"}),
        "parents_decided_before": decided_parents(before),
        "parents_decided_after": decided_parents(after),
        "by_status": {status: sum(1 for part in decided.values() if part.get("status") == status)
                      for status in ("PASS", "FAIL", "UNKNOWN", "NOT_PLANNED")},
        "routed": {channel: sorted(atom_ids) for channel, atom_ids in sorted(routed.items())},
    }


async def recover(*, results, specification, criteria, source, entry, task_prompt, model_call,
                  harness_id, timeout=600, batch_size=14, reasons=STATE_ROUTE_REASONS):
    """Run the state-assertion channel over the recoverable UNKNOWN cases, then re-aggregate.

    Returns ``(results, summary)``. Callers should publish the leaned results only when the
    summary says something was actually decided; otherwise the input is returned unchanged.
    """
    from app.services.lean_assertion.state_pass import evaluate_lean_atoms

    todo = candidates(results, reasons=reasons)
    if not todo:
        return results, recovery_summary(results, results, {})
    atoms = atoms_for(specification, [atom_id for _, atom_id, _, _, _ in todo])
    try:
        outcome = await evaluate_lean_atoms(
            source=source, entry=entry, atoms=atoms, task_prompt=task_prompt,
            model_call=model_call, harness_id=harness_id, timeout=timeout, batch_size=batch_size)
    except Exception as error:  # noqa: BLE001 - a broken recovery must not void a valid judgment
        return results, {**recovery_summary(results, results, {}),
                         "error": f"{type(error).__name__}: {error}"[:2000]}
    decided = {row.get("atom_id"): row for row in outcome.get("diagnostics") or []
               if row.get("atom_id")}
    merged, _ = merge(results, decided, criteria=criteria)
    summary = recovery_summary(results, merged, decided)
    summary["channel_stats"] = outcome.get("stats") or {}
    return merged, summary


__all__ = ["STATE_ROUTE_REASONS", "candidates", "atoms_for", "merge", "recover", "recovery_summary"]
