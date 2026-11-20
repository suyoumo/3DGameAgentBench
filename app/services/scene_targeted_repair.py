"""Targeted advisory adapter repair: keep audited scenes, repair only the flagged ones.

The advisory scene flow audits a plan and, when the audit names adapter defects, asks the
builder for a repair (rubric-workflow-v1.6: "adapter 发现……定向修复"). The original loop rebuilt
and re-audited the WHOLE plan. A repair could therefore rewrite scenes that had already passed
the audit, and the next (last) audit could withhold them as BLOCKED_ADAPTER. In T025 every
repaired group lost an accepted scene this way.

Here a repair is targeted:

- Scenes whose audit named no adapter defect are carried forward verbatim, together with the
  insertions present when they were audited (the frozen insertions, always kept first).
- The builder returns a PATCH in the normal plan schema: only replacements for the flagged
  scenes, new insertions and unplannable declarations for flagged cases. The host merges it.
- The next audit covers only the repaired scenes plus every insertion (bridge safety).
- When repairs run out, flagged scenes are withheld exactly as before and carried scenes run.

All functions here are pure: they take and return JSON-shaped dicts and never touch disk.
"""
from __future__ import annotations

import copy
import json
import re

TARGETED_BUILD_RULES = """
TARGETED REPAIR (request.targeted_repair is present): an independent audit already accepted the
carried_forward scenarios together with the first frozen_insertion_count insertions of
request.previous_candidate. Repair ONLY request.targeted_repair.flagged_scenario_ids, using
repair_feedback. Return a PATCH in the same schema:
- insertions: ONLY new insertions. The host keeps every frozen insertion verbatim and first. Never
  repeat, edit, redefine, overwrite, wrap or mutate anything a frozen insertion defines; put new
  or corrected adapter code under new, unique names. For example, keep window.__evalHarness as it
  is and add window.__evalRepair1 holding only the corrected helpers, then point the repaired
  scenario at it. (If you do replace a frozen definition anyway, every accepted scenario that uses
  it loses its acceptance and is audited again.)
- scenarios: ONLY corrected scenarios replacing the flagged ones. A flagged scenario may be split
  into several with new unique ids. Never return or change a carried_forward scenario; a repaired
  scenario may name one in depends_on.
- unplannable: only flagged_cases that genuinely have no safe feasible native route.
Every flagged case must be covered exactly once, by your scenarios or by unplannable. Do not
cover any other case.
"""

TARGETED_REVIEW_RULES = """
TARGETED RE-AUDIT (request.targeted_repair is present): plan.json holds the repaired scenarios,
any accepted scenario that uses a definition the repair changed, every insertion, and the
unplannable declarations for flagged cases. The other carried_forward scenarios were already
audited together with the frozen insertions; they are out of scope, so do not list them in
checked_scenario_ids or issues. Audit
every scenario in plan.json as usual. Audit the NEW insertions (after the frozen ones) for bridge
safety, and check that they do not redefine, overwrite, wrap or mutate anything defined by a
frozen insertion or by the game. Report any such interference as an adapter issue with empty
scenario_ids.
"""


def case_key(row):
    return row["atom_id"], row["case_id"]


def scenario_cases(scenario):
    return [{"atom_id": c["atom_id"], "case_id": c["case_id"],
             "criterion_id": c.get("criterion_id") or scenario["criterion_id"]}
            for c in scenario.get("atomic_checks") or []]


def audit_partition(plan, audit, scope_ids):
    """Split the in-scope scenes of an audited plan into (clean, flagged) and report global issues.

    A global issue is an unsafe/uncertain bridge or an adapter finding with no scenario scope.
    """
    global_issue = audit["bridge_safety"] != "inert" or any(
        issue["kind"] == "adapter" and not issue["scenario_ids"] for issue in audit["issues"])
    flagged = {sid for issue in audit["issues"] if issue["kind"] == "adapter"
               for sid in issue["scenario_ids"]}
    scope = [s["id"] for s in plan["scenarios"] if s["id"] in scope_ids]
    return ([sid for sid in scope if sid not in flagged],
            [sid for sid in scope if sid in flagged], global_issue)


def _non_adapter_findings(audit, keep_ids):
    """Measurement/specification findings that stay attached to accepted scenes (or are global)."""
    kept = []
    for issue in audit["issues"]:
        if issue["kind"] == "adapter":
            continue
        ids = [sid for sid in issue["scenario_ids"] if sid in keep_ids]
        if issue["scenario_ids"] and not ids:
            continue
        kept.append({**copy.deepcopy(issue), "scenario_ids": ids})
    return kept


def combine_audit(findings, plan, audit):
    """One audit covering every scene of `plan`: carried findings plus the latest scoped audit."""
    ids = [s["id"] for s in plan["scenarios"]]
    present = set(ids)
    issues = []
    for issue in list(findings) + list(audit["issues"]):
        sids = [sid for sid in issue["scenario_ids"] if sid in present]
        if issue["scenario_ids"] and not sids:
            continue
        issues.append({**copy.deepcopy(issue), "scenario_ids": sids})
    return {"checked_scenario_ids": ids, "bridge_safety": audit["bridge_safety"],
            "bridge_reason": audit["bridge_reason"], "issues": issues}


def _state(plan, audit, carried_ids, flagged_ids, findings):
    by_id = {s["id"]: s for s in plan["scenarios"]}
    return {
        "carried": [copy.deepcopy(by_id[sid]) for sid in (s["id"] for s in plan["scenarios"])
                    if sid in carried_ids],
        "flagged": [copy.deepcopy(by_id[sid]) for sid in flagged_ids],
        # Insertions are frozen only to protect accepted scenes; with none, the patch may replace them.
        "frozen_insertions": copy.deepcopy(plan.get("insertions") or []) if carried_ids else [],
        "unplannable": copy.deepcopy(plan.get("unplannable") or []),
        "findings": findings,
        # The last audited plan and its complete audit: the fallback if a later repair fails.
        "plan": copy.deepcopy(plan),
        "audit": copy.deepcopy(audit),
    }


def start_state(plan, audit):
    """State after auditing a complete plan whose adapter findings are all scene-scoped."""
    clean, flagged, global_issue = audit_partition(plan, audit, {s["id"] for s in plan["scenarios"]})
    if global_issue:
        raise ValueError("a global adapter finding cannot start a targeted repair")
    return _state(plan, audit, set(clean), flagged, _non_adapter_findings(audit, set(clean)))


def advance_state(state, merged, scoped_audit, scope_ids):
    """State after auditing a merged plan: accepted repaired scenes join the carried ones."""
    clean, flagged, global_issue = audit_partition(merged, scoped_audit, scope_ids)
    if global_issue:
        raise ValueError("a global adapter finding cannot advance a targeted repair")
    still_carried = {s["id"] for s in state["carried"]} - set(scope_ids)
    old = _non_adapter_findings({"issues": state["findings"]}, still_carried)
    findings = old + _non_adapter_findings(scoped_audit, set(clean))
    return _state(merged, combine_audit(old, merged, scoped_audit),
                  still_carried | set(clean), flagged, findings)


def capture_failure_state(plan, audit, scenario_id, reason):
    """State after the scene `scenario_id` of an accepted plan failed host acquisition."""
    ids = [s["id"] for s in plan["scenarios"]]
    if scenario_id not in ids:
        raise ValueError("capture failure names an unknown scenario")
    audit = withhold(audit, scenario_id, reason)
    carried = {sid for sid in ids if sid != scenario_id}
    clean, _, global_issue = audit_partition(plan, audit, carried)
    if global_issue or set(clean) != carried:
        raise ValueError("only a plan whose other scenes were all accepted can repair one capture")
    return _state(plan, audit, carried, [scenario_id], _non_adapter_findings(audit, carried))


def withhold(audit, scenario_id, reason):
    """Audit copy that withholds one scene as an evaluator error (host-observed, not audited)."""
    audit = copy.deepcopy(audit)
    audit["issues"].append({"kind": "adapter", "scenario_ids": [scenario_id],
                            "reason": "Host acquisition failure, recorded by the host (not an "
                                      "audit finding and not a game verdict): " + reason})
    return audit


def targeted_request(state):
    """The request.targeted_repair block for a patch build and its scoped re-audit."""
    return {
        "flagged_scenario_ids": [s["id"] for s in state["flagged"]],
        "flagged_cases": [case for s in state["flagged"] for case in scenario_cases(s)],
        "carried_forward_scenario_ids": [s["id"] for s in state["carried"]],
        "carried_forward_scenarios": copy.deepcopy(state["carried"]),
        "frozen_insertion_count": len(state["frozen_insertions"]),
    }


_NAME = r"[A-Za-z_$][\w$]*"
_GLOBAL_DEFINITION = re.compile(r"\b(?:window|globalThis|self)\s*\.\s*(" + _NAME + r")\s*=(?!=)")


def global_definitions(code):
    """Names an insertion assigns on the global object (window/globalThis/self.NAME = ...)."""
    return set(_GLOBAL_DEFINITION.findall(code or ""))


def _word(name):
    return r"(?<![\w$])" + re.escape(name) + r"(?![\w$])"


def mutated_globals(code, names):
    """Of `names`, those the code redefines or mutates (NAME.x = ..., Object.assign(NAME, ...))."""
    code = code or ""
    touched = set()
    for name in names:
        word = _word(name)
        prefix = r"(?:\b(?:window|globalThis|self)\s*\.\s*)?"
        if (re.search(r"\b(?:window|globalThis|self)\s*\.\s*" + re.escape(name) + r"\s*=(?!=)", code)
                or re.search(prefix + word + r"\s*(?:\.\s*[\w$]+|\[[^\]]*\])+\s*=(?!=)", code)
                or re.search(r"\bObject\s*\.\s*(?:assign|defineProperty|defineProperties|setPrototypeOf)"
                             r"\s*\(\s*" + prefix + word, code)):
            touched.add(name)
    return touched


def scene_uses(scene, names):
    text = json.dumps(scene, ensure_ascii=False)
    return {name for name in names if re.search(_word(name), text)}


def _dependency_order(scenarios):
    """Stable order in which every dependency on a present scene comes first."""
    present = {s["id"] for s in scenarios}
    done, ordered, pending = set(), [], list(scenarios)
    while pending:
        for index, scenario in enumerate(pending):
            if all(dep in done or dep not in present for dep in scenario.get("depends_on") or []):
                ordered.append(scenario)
                done.add(scenario["id"])
                del pending[index]
                break
        else:  # A cycle: keep the remainder; coverage validation reports it.
            ordered.extend(pending)
            break
    return ordered


def merge_patch(state, patch):
    """Merge a builder patch into the carried plan.

    Returns (merged_plan, review_scope_ids, record). The scope is the repaired scenes plus any
    accepted scene that uses a global definition the patch replaced or mutated. Carried scenes are
    restored verbatim even if the builder returned (or changed) them, and frozen insertions are
    kept unless the patch supersedes them; the record lists every such decision.
    """
    carried = {s["id"]: s for s in state["carried"]}
    flagged_keys = {case_key(c) for s in state["flagged"] for c in scenario_cases(s)}
    frozen = state["frozen_insertions"]
    returned = patch.get("scenarios") or []
    repaired = [copy.deepcopy(s) for s in returned if s["id"] not in carried]
    builder_copies = [{"scenario_id": s["id"], "identical": s == carried[s["id"]]}
                      for s in returned if s["id"] in carried]
    new_insertions = [copy.deepcopy(i) for i in patch.get("insertions") or [] if i not in frozen]
    # A builder that rewrites a frozen definition instead of adding new names (as observed: it
    # re-emitted the whole window.__evalHarness bridge) would silently change the code accepted
    # scenes run. Detect it, drop the superseded frozen insertions, and re-audit every accepted
    # scene that uses a changed definition.
    defined = {index: global_definitions(i["code"]) for index, i in enumerate(frozen)}
    all_frozen_names = set().union(*defined.values()) if defined else set()
    redefined, mutated = set(), set()
    for insertion in new_insertions:
        redefined |= global_definitions(insertion["code"]) & all_frozen_names
        mutated |= mutated_globals(insertion["code"], all_frozen_names)
    superseded = sorted(index for index, names in defined.items() if names & redefined)
    affected = redefined | mutated | set().union(*(defined[index] for index in superseded)) if superseded \
        else redefined | mutated
    kept_frozen = [copy.deepcopy(i) for index, i in enumerate(frozen) if index not in superseded]
    rescoped = [sid for sid, scene in carried.items() if scene_uses(scene, affected)]
    carried = {sid: scene for sid, scene in carried.items() if sid not in rescoped}
    rescoped_scenes = {sid: copy.deepcopy(s) for s in state["carried"] if (sid := s["id"]) in rescoped}
    kept_unplannable = [u for u in state["unplannable"] if case_key(u) not in flagged_keys]
    patch_unplannable = patch.get("unplannable") or []
    added = [copy.deepcopy(u) for u in patch_unplannable if case_key(u) in flagged_keys]
    ignored_unplannable = [copy.deepcopy(u) for u in patch_unplannable if case_key(u) not in flagged_keys]
    repaired_by_id = {s["id"]: s for s in repaired}
    ordered, placed = [], set()
    for sid in (s["id"] for s in state["plan"]["scenarios"]):
        scene = carried.get(sid) or rescoped_scenes.get(sid) or repaired_by_id.get(sid)
        if scene is not None and sid not in placed:
            ordered.append(copy.deepcopy(scene))
            placed.add(sid)
    ordered.extend(s for s in repaired if s["id"] not in placed)
    merged = {
        "version": state["plan"].get("version", 1),
        "summary": patch.get("summary") or state["plan"].get("summary") or "",
        "insertions": kept_frozen + new_insertions,
        "scenarios": _dependency_order(ordered),
        "unplannable": copy.deepcopy(kept_unplannable) + added,
    }
    record = {
        "schema": "scene-targeted-repair-merge/v1",
        "flagged_scenario_ids": [s["id"] for s in state["flagged"]],
        "carried_scenario_ids": list(carried),
        "repaired_scenario_ids": [s["id"] for s in repaired],
        "frozen_insertion_count": len(frozen),
        "new_insertion_count": len(new_insertions),
        "superseded_frozen_insertions": superseded,
        "changed_global_definitions": sorted(affected),
        "rescoped_accepted_scenario_ids": rescoped,
        "builder_copies_of_carried_scenarios": builder_copies,
        "ignored_unplannable_outside_flagged_cases": ignored_unplannable,
    }
    return merged, [s["id"] for s in repaired] + rescoped, record


def scope_plan(merged, scope_ids, flagged_keys):
    """The part of a merged plan the scoped re-audit sees: repaired scenes and their declarations."""
    return {**copy.deepcopy(merged),
            "scenarios": [copy.deepcopy(s) for s in merged["scenarios"] if s["id"] in scope_ids],
            "unplannable": [copy.deepcopy(u) for u in merged.get("unplannable") or []
                            if case_key(u) in flagged_keys]}


def scope_audit(raw, carried_ids):
    """Remove carried scenes from a scoped audit; any other unknown id is left for validation.

    Returns (audit, out_of_scope_issues). An issue naming only carried scenes is dropped and
    returned; the carried scenes keep the audit that accepted them.
    """
    if not isinstance(raw, dict):
        return raw, []
    raw = copy.deepcopy(raw)
    if isinstance(raw.get("checked_scenario_ids"), list):
        raw["checked_scenario_ids"] = [sid for sid in raw["checked_scenario_ids"] if sid not in carried_ids]
    issues, dropped = [], []
    for issue in raw.get("issues") or []:
        ids = issue.get("scenario_ids") if isinstance(issue, dict) else None
        if isinstance(ids, list) and ids:
            kept = [sid for sid in ids if sid not in carried_ids]
            if not kept:
                dropped.append(issue)
                continue
            issue = {**issue, "scenario_ids": kept}
        issues.append(issue)
    if "issues" in raw:
        raw["issues"] = issues
    return raw, dropped


def capture_failure_scenario(error, scenario_ids):
    """The scene a host acquisition failure names ("<scenario id>: ..."), if any."""
    text = str(getattr(error, "detail", None) or error)
    head = text.split(":", 1)[0].strip()
    return head if head in set(scenario_ids) else None
