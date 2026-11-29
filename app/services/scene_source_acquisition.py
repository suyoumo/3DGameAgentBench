"""Source acquisition inside the existing scene pipeline, without runtime evidence.

The harness must opt in through acquisition_mode="source", validate frozen case
coverage, and independently review the unchanged contract. These helpers neither
classify natural language nor replace the existing original-source proof validator.
"""
from __future__ import annotations

from copy import deepcopy

from app.services.rubric_semantics import evidence_semantics_gap
from scripts.evidence_routing import evidence_selection


SOURCE_ACQUISITION_RULES = """
EXPLICIT SOURCE ACQUISITION:
This mode requires a frozen atomic rubric_specification and does not support
atomic-plugin starts. It is unavailable for non-atomic scene evaluation.
For static implementation facts whose complete frozen evidence route requires only
source/code, use acquisition_mode="source". Keep atomic_checks and source_evidence;
set actions=[], boot_js="true", ready_js="true", prepare_js="null", observe_js="null",
sample_interval_ms=0, frame_state_paths=[], and leave sample_observe_js and
adaptive_policy null. Do not set missing_reason or native timing/phase bindings.
Each atomic_checks entry keeps the schema default trigger_phase="action", and the scenario
keeps the schema default missing_reason="": in this mode those defaults are the required
no-binding and no-hint values (the host rejects any other) and are not native timing or phase
bindings or missing-feature hints, so they are never a defect of a source scenario.
No browser, navigation, preparation, observations, screenshots, video or error
collection runs for this mode. The host records capture_status="source_only" with
empty events/actions; this is not evidence that a game loaded or ran without errors.
Do not add runtime counts or readiness predicates merely to accompany a source
audit. A malformed runtime field must be removed in a newly reviewed candidate;
the host never silently ignores or strips it from an existing plan.
Audit every bound case's full conditions, trigger and expected obligation. A static
claim_type label cannot override text requiring actual behavior. Every common
evidence requirement and one complete alternative remain mandatory. Mixed/runtime
cases need their native acquisition owner; source mode cannot replace rendered
appearance, actual timing, sound, behavior, native prerequisites or delivery tests.
Static timing algorithms may use the existing explicit-static source rule.
Judgment still cites hash-verified original source through the ordinary evidence_refs
and evidence_route fields; source_evidence prose and an empty runtime row prove no
result. Preserve full coverage, independent review and ordinary PASS/FAIL/UNKNOWN
validation. This mode is distinct from the narrow source_proven_missing FAIL route.
"""


def validate_source_shape(scenario):
    if scenario.acquisition_mode != "source":
        raise ValueError("source acquisition requires an explicit source mode")
    if (scenario.actions or scenario.adaptive_policy is not None or scenario.missing_reason
            or scenario.sample_interval_ms or scenario.frame_state_paths
            or scenario.sample_observe_js is not None):
        raise ValueError("source acquisition cannot contain native actions, sampling, policy or missing hints")
    if (scenario.boot_js != "true" or scenario.ready_js != "true"
            or scenario.prepare_js != "null" or scenario.observe_js != "null"):
        raise ValueError("source acquisition requires true readiness and null preparation/observation")
    if not scenario.atomic_checks:
        raise ValueError("source acquisition requires frozen atomic checks")
    for check in scenario.atomic_checks:
        if (check.trigger_phase != "action" or any(getattr(check, field) is not None for field in (
                "navigation_deadline_ms", "observe_before_action", "required_phase",
                "input_duration", "action_response"))):
            raise ValueError("source acquisition cannot satisfy native timing or phase bindings")


def validate_source_scenario(scenario, cases):
    """Use atomic_cases' existing (atom_id, case_id) index and evidence router.

    Called in frozen coverage validation before independent review and again
    before making a source-only capture row. Semantic correctness still requires
    reading the full contract in the ordinary independent plan review.
    """
    validate_source_shape(scenario)
    for check in scenario.atomic_checks:
        key = (check.atom_id, check.case_id)
        case = cases.get(key)
        if case is None or case["criterion_id"] != (check.criterion_id or scenario.criterion_id):
            raise ValueError(f"{scenario.id}/{key}: source acquisition needs an exact frozen case binding")
        atom = case["atom"]
        try:
            selection = evidence_selection(atom, preferred_route="static_source")
        except ValueError as error:
            raise ValueError(f"{scenario.id}/{key}: no complete source-only evidence route: {error}") from error
        gap = evidence_semantics_gap(atom, selection["selected_evidence"])
        if gap:
            raise ValueError(f"{scenario.id}/{key}: {gap}")


def _source_record(scenario):
    validate_source_shape(scenario)
    return {
        "id": scenario.id, "criterion_id": scenario.criterion_id,
        "goal": scenario.goal, "tests": scenario.tests,
        "forbidden": deepcopy(scenario.forbidden), "dimension": scenario.dimension,
        "depends_on": deepcopy(scenario.depends_on),
        "atomic_checks": [check.model_dump() for check in scenario.atomic_checks],
        "acquisition_mode": "source", "capture_status": "source_only",
        "browser_executed": False,
        "events": [], "actions": [], "errors": [], "error_events": [],
    }


def source_runtime_record(scenario, cases):
    """Make only an honest no-runtime row; original-source proof remains separate."""
    validate_source_scenario(scenario, cases)
    return _source_record(scenario)


def validate_source_runtime_record(scenario, row):
    """Validate identity and absence of runtime claims after frozen coverage checks."""
    if not isinstance(row, dict) or row.get("browser_executed") is not False or row != _source_record(scenario):
        raise ValueError(f"{scenario.id}: source acquisition record changed or claims runtime evidence")
