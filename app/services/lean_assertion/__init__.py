"""Lean assertion pass: judge once per atom group, then execute the assertions with no LLM.

Why this exists
---------------
Most rubric atoms only need "put the game in a state, read the exported state, compare". The
general pipeline builds a scene plan with an LLM, audits it with another LLM, pays a judgment
call, and repeats — which is where the cost and the UNKNOWNs come from. This pass keeps the same
frozen atoms and the same contract, but replaces the *method* for the subset that the atom itself
declares as state-observable:

    plan (one LLM call per atom group)  ->  execute (zero LLM, deterministic stepped clock)

Measured on the group-4 artifacts: 794 atoms, 228 planned feasible, 119 decisive (52.2% of the
feasible set) with zero LLM calls during execution. See 评估器优化方案.md in the evaluation folder.

What it deliberately does NOT do
--------------------------------
It never touches game state directly: a plan may only send keyboard events and read
``window.__arena_state`` (or run a read-only trace over stepped frames). Anything needing
screenshots, scene geometry, audio, source reading, or many trials is reported as
``feasible: false`` with a reason, so the caller can route it to the right evaluator instead of
producing an UNKNOWN.
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVAL_EXPR_JS = (HERE / "eval_expr.js").read_text(encoding="utf-8")
STEPPED_CLOCK_JS = (HERE / "stepped_clock.js").read_text(encoding="utf-8")

# Reasons a plan can be infeasible; each maps to a different evaluator.
INFEASIBLE_ROUTES = {
    "needs_visual": "route to the screenshot/VLM pass",
    "needs_geometry": "route to the scene-graph geometry probe",
    "needs_source": "route to the static source pass",
    "needs_many_trials": "route to the repeated-trial statistics pass",
    "state_field_missing": "the game does not export the needed field; record the gap",
    "precondition_unreachable": "needs a deeper arrival (closed-loop controller) or a longer script",
    "needs_fixture": "the atom requires state injection the harness does not authorize",
    "unclear": "the atom text does not pin down a checkable outcome",
}

VERDICT_DECISIVE = ("PASS", "FAIL")


def plan_prompt(*, task_prompt: str, schema_snapshots: dict, atoms: list[dict]) -> str:
    """The single LLM instruction for turning atoms into keyboard scripts plus state assertions.

    Kept as one exported function so the caller can reuse its own task prompt and the artifact's
    real state snapshots; the code book is deliberately explicit about what is forbidden.
    """
    lines = [
        "You write state assertions for a browser game evaluation. You may ONLY send keyboard events",
        "and read window.__arena_state. You may not modify state, call game functions, read the DOM,",
        "take screenshots, or read source code. If an atom needs any of those, mark it infeasible.",
        "",
        "The game clock is stepped by the host one frame at a time (1/60 s), so input timing is exact.",
        "",
        "MANDATORY: the very first step must start the game from its ready screen",
        '  ({"press": "Enter", "hold_frames": 2} for most games; check the task prompt for the key).',
        "A precondition that names a running/battle/playing phase can never hold otherwise -- measured",
        "on T012: plans that skipped Enter left every atom at precondition-unmet.",
        "If a precondition requires a deeper state (a score, a level, an enemy phase), say so in",
        '  "infeasible_reason": "precondition_unreachable: ..." instead of promising a state the',
        "  scripted steps cannot reach.",
        "Available steps:",
        '  {"press": "<Key>", "hold_frames": 2}   press, step N frames, release',
        '  {"hold": ["<Key>", ...], "hold_frames": 30}   hold several keys, step, release',
        '  {"wait": 60}   step 60 frames with no input',
        '  {"trace": 120, "every": 2, "assert_trace_js": "frames => ..."}   step 120 frames, sampling',
        "    every 2 frames; frames is [{t, S}] where S is the exported state at that frame.",
        "",
        "Keys use KeyboardEvent.code spellings (Enter, Space, KeyW, ArrowUp, ShiftLeft, Digit1...).",
        "Read the task prompt to learn this game's actual bindings; do not guess.",
        "",
        "precondition_js and assert_js are JS expressions over S (= window.__arena_state). They must",
        "return true or false and must be falsifiable: a game that lacks the feature returns false,",
        "it must not throw. Reference only fields that appear in the snapshots below, using their",
        "observed types.",
        "",
        "Reply with JSON only:",
        '{"plans": [{"atom_id": "...", "feasible": true, "steps": [...],',
        '            "precondition_js": "...", "assert_js": "...", "record": ["field.path"],',
        '            "note": "one sentence"},',
        '           {"atom_id": "...", "feasible": false, "infeasible_reason": "needs_visual: ..."}]}',
        "Exactly one entry per input atom. feasible=false must start its reason with one of: "
        + ", ".join(sorted(INFEASIBLE_ROUTES)) + ".",
        "",
        "=== TASK PROMPT ===",
        task_prompt,
        "",
        "=== REAL EXPORTED-STATE SNAPSHOTS (this artifact) ===",
    ]
    for name, snapshot in schema_snapshots.items():
        lines.append(f"{name}: " + json.dumps(snapshot, ensure_ascii=False)[:6000])
    lines += ["", "=== ATOMS ==="]
    for index, atom in enumerate(atoms, 1):
        lines.append(json.dumps({
            "i": index, "atom_id": atom.get("atom_id"), "track": atom.get("track"),
            "parent_id": atom.get("parent_id"), "parent_name": atom.get("parent_name"),
            "parent_text": (atom.get("parent_text") or "")[:600], "check": atom.get("check"),
            "when": atom.get("when"), "do": atom.get("do"), "expect": atom.get("expect"),
            "tolerance": (atom.get("tolerance") or "")[:300],
        }, ensure_ascii=False))
    return "\n".join(lines)


def infeasible_route(reason: str) -> str:
    """Map an infeasible reason prefix to the evaluator that should own the atom."""
    head = (reason or "").split(":", 1)[0].strip()
    return INFEASIBLE_ROUTES.get(head, "unclassified")


def classify_result(verdict: str, *, feasible: bool, precondition_met: bool) -> dict:
    """Turn a raw execution outcome into (covered?, decisive?, reason for the report)."""
    if not feasible:
        return {"covered": False, "decisive": False, "reason": "not_plannable_for_state_route"}
    if verdict in VERDICT_DECISIVE:
        return {"covered": True, "decisive": True, "reason": "state_assertion"}
    if verdict == "PRECONDITION_UNMET":
        return {"covered": False, "decisive": False, "reason": "precondition_not_reached"}
    if verdict == "ASSERT_ERROR":
        return {"covered": False, "decisive": False, "reason": "assertion_error"}
    if verdict == "RUNTIME_ERROR":
        return {"covered": False, "decisive": False, "reason": "runtime_error"}
    if verdict == "PLAN_DISAGREEMENT":
        # Two independent plans read the same run differently: the atom is not decidable this way.
        return {"covered": False, "decisive": False, "reason": "plan_disagreement"}
    return {"covered": True, "decisive": False, "reason": verdict.lower()}


__all__ = ["EVAL_EXPR_JS", "STEPPED_CLOCK_JS", "INFEASIBLE_ROUTES", "plan_prompt", "infeasible_route",
           "classify_result"]
