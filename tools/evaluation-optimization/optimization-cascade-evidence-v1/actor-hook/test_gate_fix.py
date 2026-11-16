"""Gate-fix tests for the derived cascade actor (recentEvents-chain pattern).

Runs the REAL production path: Plan.model_validate -> aggregate_atomic on
the derived actor-cascade-v1, with fixtures mirroring tests/test_atomic_scene.py
of the frozen actor, extended with the sourceproof (code-only) scenario
shape of T115/T099 and the behavior-atom PASS that T011/H05 v79 represents.

Semantics proven:
1. behavior atom + code-only package + PASS  -> InvalidAttempt
   "invalid_scene_attempt ... escalate ... level-2" (the cascade gate).
2. behavior atom + code-only package + FAIL(source_proven_missing)
   -> aggregation ACCEPTS the check (T115/T099 precedent preserved).
3. static atom ({source}) + code-only package + PASS -> aggregation ACCEPTS
   (static contract atoms finalize at level 1).
4. behavior atom + ordinary runtime scenario (actions) + PASS -> the cascade
   gate is silent (zero regression on the runtime flow).
5. The FROZEN actor, on the same fixture as (1), rejects with the plain
   evidence-gap message and no escalation instruction -- the derived actor
   changes the semantics from "retry this vote" to "escalate the package"
   (subprocess isolation; both module trees cannot share one process).
"""
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ACTOR = HERE / "actor-cascade-v1"
ROOT = HERE.parent.parent          # hardbench35-final-20261111
BASE_ACTOR = ROOT / "actor-evidence-v61"
VENV_PY = BASE_ACTOR / ".venv" / "bin" / "python"

sys.path[:0] = [str(ACTOR), str(ACTOR / "runtime_module"), str(ACTOR / "authoring_module")]
sys.dont_write_bytecode = True

from app.services.atomic_scene import (  # noqa: E402
    _cascade_l1_code_package_pass_gap, aggregate_atomic, atomic_cases)
from app.services.scene_harness import InvalidAttempt, Plan  # noqa: E402


def specification(evidence_kinds):
    """Minimal frozen-spec artifact with ONE atom of the given evidence kinds."""
    atom = {
        "id": "C1.a1", "requirement_id": "C1.q1", "dimension": "LOGIC", "category": "MECHANICS",
        "template": {"property": "cleanup", "observable": "focus cleanup", "numeric_mode": "absolute",
                     "temporal_mode": None, "throughout": False},
        "role": None, "role_reason": "No earlier checkpoint supplied.",
        "source_refs": [{"kind": "rubric", "checkpoint": 1, "criterion_id": "C1",
                         "quote": "releases stale charge input", "purpose": "requirement",
                         "supports": "focus cleanup"}],
        "shared_execution_id": "shot", "open_questions": [],
        "contract": {"target": {"description": "focus cleanup", "identity_rule": "the named handler"},
                     "conditions": ["weapon ready"], "input_or_trigger": "blur",
                     "expected": "stale charge released",
                     "evidence": [{"kind": kind, "requirement": f"obligation {kind}"}
                                  for kind in evidence_kinds],
                     "observation": {"start": "blur", "end": "release", "clock": None,
                                     "sampling": None},
                     "tolerance": {"value": "0", "basis": "exact"}, "cases": []}}
    parent = {"criterion_id": "C1", "original_text": "Focus loss releases stale charge input.",
              "weight": 3,
              "requirements": [{"id": "C1.q1", "source_quote": "releases stale charge input",
                                "observable": "focus cleanup"}],
              "atoms": [atom], "unresolved": []}
    return {"module": "rubric_decomposition", "version": "2.0.0", "status": "SPECIFICATION_ONLY",
            "harness": "codex+gpt-6-astra", "attempt": 1, "prompt_sha256": "0" * 64,
            "review_prompt_sha256": "1" * 64,
            "semantic_review": {"rubrics": [{"criterion_id": "C1", "issues": []}]},
            "input": {"checkpoint": 1, "task_prompt": "Blur releases charge", "history": [],
                      "rubrics": [{"id": "C1", "text": "Focus loss releases stale charge input.",
                                   "weight": 3}]},
            "detailed_rubrics": {"checkpoint": 1, "rubrics": [parent]}}


def criteria(spec):
    return [{"id": row["id"], "description": row["text"], "weight": row["weight"]}
            for row in spec["input"]["rubrics"]]


def code_only_candidate(spec):
    """The sourceproof scenario shape: no actions, no adaptive, missing_reason."""
    return {"summary": "level-1 code-only sourceproof", "scenarios": [
        {"id": "shot", "criterion_id": "C1", "goal": "audit the source",
         "tests": "inspect every handler",
         "forbidden": ["assign the result under test"],
         "source_evidence": ["index.html:1"],
         "actions": [], "missing_reason": "source-only level-1 acquisition",
         "atomic_checks": [{"atom_id": row["atom_id"], "case_id": row["case_id"]}
                           for row in atomic_cases(spec)]}]}


def runtime_candidate(spec):
    """Ordinary runtime scenario (actions present) for the zero-regression case."""
    return copy.deepcopy(code_only_candidate(spec)) | {
        "scenarios": None}  # placeholder replaced below


def runtime_plan(spec):
    raw = code_only_candidate(spec)
    scenario = raw["scenarios"][0]
    scenario.pop("missing_reason")
    scenario["actions"] = [{"kind": "press", "key": "Space"}]
    return raw


def records():
    return [{"id": "shot", "criterion_id": "C1", "errors": [], "events": []}]


def source_line_ref(work, quote_lines=1):
    """A verified source reference against the fixture work directory."""
    import hashlib
    body = ("function releaseOnBlur() { inputQueue.length = 0; spaceHeld = false; }\n"
            "window.addEventListener('blur', releaseOnBlur);\n")
    source_dir = work / "source"
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir / "index.html").write_text(body, encoding="utf-8")
    (work / "request.json").write_text(json.dumps({"entry": "index.html"}), encoding="utf-8")
    digest = hashlib.sha256((source_dir / "index.html").read_bytes()).hexdigest()
    return {"kind": "source", "path": "index.html", "sha256": digest,
            "line_start": 1, "line_end": quote_lines}


def spm_check(work, status, spec, *, strip_fail_fields=False):
    row = atomic_cases(spec)[0]
    check = {"atom_id": row["atom_id"], "case_id": row["case_id"], "status": status,
             "reasoning": "complete original-path analysis", "unknown_reason": None,
             "evidence_refs": [source_line_ref(work, quote_lines=2)]}
    if status == "FAIL":
        check["failure_basis"] = "source_proven_missing"
        check["missing_feature_evidence"] = {
            "scope": "necessary_behavior_absent",
            "target_identity": "the window blur handler of the frozen game",
            "missing_behavior": "a path that cancels the pending queued input",
            "checked_source_paths": ["index.html"],
            "complete_path_analysis": "all handlers inspected; no alternative path"}
    elif status == "PASS" and strip_fail_fields:
        pass
    return check


def verdict_for(check):
    return {"valid": True, "issues": [], "scenarios": [{"id": "shot", "checks": [check]}]}


BEHAVIOR_SPEC = specification(["source", "state"])
STATIC_SPEC = specification(["source"])


# ---------------- 1. the cascade gate on the real aggregation path ----------------

def test_behavior_code_pass_rejected_with_escalation(tmp_path):
    spec = copy.deepcopy(BEHAVIOR_SPEC)
    plan = Plan.model_validate(code_only_candidate(spec))
    check = spm_check(tmp_path, "PASS", spec, strip_fail_fields=True)
    with pytest.raises(InvalidAttempt) as caught:
        aggregate_atomic(plan, verdict_for(check), criteria(spec), spec, records(),
                         tmp_path)
    message = str(caught.value)
    assert "invalid_scene_attempt" in message
    assert "cannot PASS a behavior contract atom" in message
    assert "escalate" in message and "level-2" in message


# ---------------- 2. T115/T099 precedent preserved: spm FAIL accepted ----------------

def test_behavior_code_spm_fail_accepted(tmp_path):
    spec = copy.deepcopy(BEHAVIOR_SPEC)
    plan = Plan.model_validate(code_only_candidate(spec))
    check = spm_check(tmp_path, "FAIL", spec)
    results = aggregate_atomic(plan, verdict_for(check), criteria(spec), spec,
                               records(), tmp_path)
    assert results[0]["diagnostics"][0]["status"] == "FAIL"
    assert results[0]["diagnostics"][0]["failure_basis"] == "source_proven_missing"
    assert results[0]["scene_status"] == "FAIL"


# ---------------- 3. static atom code PASS accepted (level-1 final route) ----------------

def test_static_code_pass_accepted(tmp_path):
    spec = copy.deepcopy(STATIC_SPEC)
    plan = Plan.model_validate(code_only_candidate(spec))
    check = spm_check(tmp_path, "PASS", spec, strip_fail_fields=True)
    results = aggregate_atomic(plan, verdict_for(check), criteria(spec), spec,
                               records(), tmp_path)
    assert results[0]["diagnostics"][0]["status"] == "PASS"
    assert results[0]["scene_status"] == "PASS"


# ---------------- 4. runtime scenarios untouched (zero-regression shape) ----------------

def test_runtime_behavior_pass_has_no_cascade_error(tmp_path):
    spec = copy.deepcopy(BEHAVIOR_SPEC)
    raw = runtime_plan(spec)
    plan = Plan.model_validate(raw)
    scenario_records = [{"id": "shot", "criterion_id": "C1", "errors": [], "events": [
        {"stage": "prepared", "t_ms": 0, "state": {"spaceHeld": True},
         "screenshot": "screenshots/before.png"},
        {"stage": "action", "t_ms": 100, "state": {"spaceHeld": False},
         "screenshot": "screenshots/after.png"}]}]
    check = {"atom_id": "C1.a1", "case_id": "default", "status": "PASS",
             "reasoning": "native blur releases the stale charge",
             "unknown_reason": None,
             "evidence_refs": [{"kind": "state", "event_index": 0},
                               {"kind": "state", "event_index": 1}]}
    # The cascade gate must be silent here; whether the deeper evidence gap
    # accepts this minimal fixture is the frozen actor's own business. We
    # assert only that any rejection does NOT carry the cascade marker.
    try:
        aggregate_atomic(plan, verdict_for(check), criteria(spec), spec,
                         scenario_records, tmp_path)
        cascade_silent = True
    except InvalidAttempt as error:
        cascade_silent = "invalid_scene_attempt: level-1 code-only package" not in str(error)
    assert cascade_silent


# ---------------- 5. direct gate function on real historical atoms ----------------

def _real_atom(parent_dir, atom_id):
    request = json.loads((ROOT / parent_dir / "request.json").read_text())
    for rubric in request["rubric_specification"]["detailed_rubrics"]["rubrics"]:
        for atom in rubric.get("atoms", []):
            if atom["id"] == atom_id:
                return atom
    raise KeyError(atom_id)


def test_gate_function_real_t115_t099_fail_is_silent():
    atom = _real_atom("output-minimax-t115-h01-sourceproof-v51/T115/H01",
                      "T115.cp10.H01.a01")
    scenario = type("S", (), {"actions": [], "adaptive_policy": None})()
    check = {"status": "FAIL", "failure_basis": "source_proven_missing"}
    assert _cascade_l1_code_package_pass_gap(scenario, atom, check) is None
    check = {"status": "UNKNOWN"}
    assert _cascade_l1_code_package_pass_gap(scenario, atom, check) is None


def test_gate_function_real_t011_pass_is_rejected():
    atom = _real_atom("output-step-t011-h05-sourceproof-v79/T011/H05",
                      "T011.cp6.H05.a01")
    scenario = type("S", (), {"actions": [], "adaptive_policy": None})()
    gap = _cascade_l1_code_package_pass_gap(scenario, atom, {"status": "PASS"})
    assert gap is not None and gap.startswith("invalid_scene_attempt")
    assert "state" in gap or "image" in gap


def test_gate_function_runtime_scenario_pass_is_silent():
    atom = _real_atom("output-step-t011-h05-sourceproof-v79/T011/H05",
                      "T011.cp6.H05.a01")
    scenario = type("S", (), {"actions": [{"kind": "press"}], "adaptive_policy": None})()
    assert _cascade_l1_code_package_pass_gap(scenario, atom, {"status": "PASS"}) is None
    adaptive = type("S", (), {"actions": [], "adaptive_policy": object()})()
    assert _cascade_l1_code_package_pass_gap(adaptive, atom, {"status": "PASS"}) is None


def test_gate_function_static_atom_pass_is_silent():
    atom = {"contract": {"evidence": [{"kind": "source", "requirement": "r"}]}}
    scenario = type("S", (), {"actions": [], "adaptive_policy": None})()
    assert _cascade_l1_code_package_pass_gap(scenario, atom, {"status": "PASS"}) is None


# ---------------- 6. frozen-vs-derived semantics (subprocess isolation) ----------------

SUBPROCESS_PROBE = r"""
import json, sys
from pathlib import Path
actor = Path(sys.argv[1])
sys.path[:0] = [str(actor), str(actor / "runtime_module"), str(actor / "authoring_module")]
sys.dont_write_bytecode = True
from app.services.atomic_scene import aggregate_atomic, atomic_cases
from app.services.scene_harness import Plan, InvalidAttempt
import importlib

spec = json.loads(sys.argv[2])
plan_raw = json.loads(sys.argv[3])
check = json.loads(sys.argv[4])
records = json.loads(sys.argv[5])
work = Path(sys.argv[6])
plan = Plan.model_validate(plan_raw)
criteria = [{"id": r["id"], "description": r["text"], "weight": r["weight"]}
            for r in spec["input"]["rubrics"]]
try:
    aggregate_atomic(plan, {"valid": True, "issues": [],
                            "scenarios": [{"id": "shot", "checks": [check]}]},
                     criteria, spec, records, work)
    print(json.dumps({"outcome": "ACCEPTED"}))
except InvalidAttempt as error:
    print(json.dumps({"outcome": "REJECTED", "message": str(error)}))
"""


def _probe(actor_path, spec, plan_raw, check, work):
    result = subprocess.run(
        [str(VENV_PY), "-I", "-c", SUBPROCESS_PROBE,
         str(actor_path), json.dumps(spec), json.dumps(plan_raw),
         json.dumps(check), json.dumps(records()), str(work)],
        capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_frozen_vs_derived_pass_rejection_semantics(tmp_path):
    """The frozen actor rejects the behavior code-PASS with the plain
    evidence-gap message (retry semantics, no escalation instruction);
    the derived actor rejects it with the cascade marker and the explicit
    escalate-to-level-2 instruction."""
    spec = copy.deepcopy(BEHAVIOR_SPEC)
    plan_raw = code_only_candidate(spec)
    check = spm_check(tmp_path, "PASS", spec, strip_fail_fields=True)

    frozen = _probe(BASE_ACTOR, spec, plan_raw, check, tmp_path)
    derived = _probe(ACTOR, spec, plan_raw, check, tmp_path)

    assert frozen["outcome"] == "REJECTED"
    assert "invalid_scene_attempt: level-1 code-only package" not in frozen["message"]
    assert "escalate" not in frozen["message"]
    assert derived["outcome"] == "REJECTED"
    assert derived["message"] != frozen["message"]
    assert "invalid_scene_attempt: level-1 code-only package" in derived["message"]
    assert "escalate" in derived["message"]


def test_frozen_and_derived_agree_on_spm_fail(tmp_path):
    """Zero flip on the accepted route: both actors ACCEPT the spm FAIL."""
    spec = copy.deepcopy(BEHAVIOR_SPEC)
    plan_raw = code_only_candidate(spec)
    check = spm_check(tmp_path, "FAIL", spec)
    frozen = _probe(BASE_ACTOR, spec, plan_raw, check, tmp_path)
    derived = _probe(ACTOR, spec, plan_raw, check, tmp_path)
    assert frozen["outcome"] == "ACCEPTED"
    assert derived["outcome"] == "ACCEPTED"


# ---------------- 7. wiring / additivity ----------------

def test_derived_source_wiring_and_additivity():
    base = (BASE_ACTOR / "app/services/atomic_scene.py").read_text()
    derived = (ACTOR / "app/services/atomic_scene.py").read_text()
    hook = ("cascade_gap = _cascade_l1_code_package_pass_gap(scenario, atom, raw_check)")
    assert derived.count(hook) == 1
    assert derived.count("def _cascade_l1_code_package_pass_gap") == 1
    # The hook precedes validate_atomic_evidence at the same site.
    site = derived[derived.index(hook):derived.index("validate_atomic_evidence(atom, raw_check",
                                                     derived.index(hook))]
    assert "InvalidAttempt" in site
    # Additivity: every base line survives in order.
    walker = iter(derived.splitlines())
    for line in base.splitlines():
        for candidate in walker:
            if candidate == line:
                break
        else:
            pytest.fail(f"base line lost in derived actor: {line!r}")
