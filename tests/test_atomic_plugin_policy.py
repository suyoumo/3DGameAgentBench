import copy
import hashlib
import json

import pytest

from app.services.atomic_plugin import (
    AtomicCaseStartPolicy, validate_atomic_binding, validate_case_policies,
)
from app.services.progress_contract import ProgressPlan
from app.services.progress_plugin import fingerprint, package_controls
from app.services.scene_harness import digest_files
from app.services.start_mapping import atom_items, case_items, make_binding
from test_atomic_scene import specification


@pytest.fixture
def bound(tmp_path):
    source = tmp_path / "game"
    source.mkdir()
    (source / "index.html").write_text("<script>window.game={phase:0,hp:10};/*bridge*/</script>")
    history = tmp_path / "original-history.json"
    history.write_text('{"attempts":[]}')
    ref = {"path": str(history), "sha256": hashlib.sha256(history.read_bytes()).hexdigest()}
    spec = specification(cases=["phase already reached", "enter phase natively"])
    control = {"id": "phase5", "goal": "phase5", "changes": ["game.phase"],
               "source_evidence": ["index.html game.phase"],
               "prepare_js": "game.phase=5", "smoke_actions": [{"kind": "press", "key": "d"}]}
    plan = ProgressPlan.model_validate({"summary": "progress only", "native_boot_js": "!!game",
                                       "passive_observe_js": "({...game})", "controls": [control]})
    package = package_controls(source, "index.html", plan, ["phase5"])
    return source, spec, package, ref


def binding(source, spec, package, starts):
    items = case_items(spec)
    status = {"id": "reviewed-job", "request": {"source_sha256": digest_files(source), "entry": "index.html"}}
    raw = make_binding(status, package, "attempt-1" if package else None, items,
                       harness="mapping-model", prompt_sha256="0" * 64,
                       assignments=[{"item_id": item["id"], "start": start,
                                     "reason": "operator policy still controls this mapping"}
                                    for item, start in zip(items, starts, strict=True)])
    return {"binding": raw, "package": package}


def policies(spec, ref, **overrides):
    return [{"atom_id": item["atom_id"], "case_id": item["case_id"],
             "allowed_controls": ["phase5"], "protected_changes": ["game.hp"],
             "prior_epoch_upper": 2, "native_epoch_upper": 1, "history_refs": [ref],
             **overrides} for item in case_items(spec)]


def scene(*case_ids):
    return {"atomic_checks": [{"atom_id": "C1.a1", "case_id": case} for case in case_ids]}


def validate(bound, starts=("phase5", "phase5"), **overrides):
    source, spec, package, ref = bound
    return validate_atomic_binding(binding(source, spec, package, starts), spec, source, "index.html",
                                   policies(spec, ref, **overrides))


def test_case_mapping_keeps_original_contract_and_atom_interface(bound):
    _, spec, _, _ = bound
    original = copy.deepcopy(spec)
    atoms = atom_items(spec)
    cases = case_items(spec)
    assert len(atoms) == 1 and atoms[0]["id"] == "C1.a1" and atoms[0]["kind"] == "atom"
    assert [item["id"] for item in cases] == ["C1.a1/case-1", "C1.a1/case-2"]
    assert cases[0]["case_text"] != cases[1]["case_text"]
    contract = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]
    assert json.loads(cases[0]["text"].split("Full frozen contract: ", 1)[1]) == contract
    assert spec == original


def test_same_atom_cases_can_require_different_starts_and_shared_scene_rejects(bound):
    source, spec, package, ref = bound
    rules = policies(spec, ref)
    rules[1]["requires_native_transition"] = True
    context = validate_atomic_binding(binding(source, spec, package, ["phase5", None]), spec,
                                      source, "index.html", rules)
    assert context.start_for_scenario(scene("case-1")) == "phase5"
    assert context.start_for_scenario(scene("case-2")) is None
    with pytest.raises(ValueError, match="incompatible case starts"):
        context.start_for_scenario(scene("case-1", "case-2"))


def test_mapping_model_cannot_grant_control_permission(bound):
    with pytest.raises(ValueError, match="not allowed by the host"):
        validate(bound, allowed_controls=[])
    with pytest.raises(ValueError, match="unvalidated control"):
        validate(bound, allowed_controls=["phase5", "invented"])


def test_native_transition_requires_fresh_start_even_if_mapping_claims_safe(bound):
    with pytest.raises(ValueError, match="native transition"):
        validate(bound, requires_native_transition=True)


@pytest.mark.parametrize("protected", ["game", "game.phase", "game.phase.value", 'game["phase"]',
                                      "window.game.phase", "globalThis.game.phase", "self.game.phase", "window"])
def test_protected_state_rejects_exact_and_parent_child_path_writes(bound, protected):
    with pytest.raises(ValueError, match="protected state"):
        validate(bound, protected_changes=[protected])


def test_structural_path_comparison_does_not_confuse_similar_names(bound):
    assert validate(bound, protected_changes=["game.phaseCount"]).start_for_scenario(scene("case-1")) == "phase5"
    with pytest.raises(ValueError, match="explicit state paths"):
        validate(bound, protected_changes=["all damage-related state"])


@pytest.mark.parametrize("overrides,error", [
    ({"prior_epoch_upper": None}, "explicit prior"),
    ({"native_epoch_upper": None}, "explicit prior"),
    ({"native_epoch_upper": 0}, "navigation, preparation and handoff"),
    ({"prior_epoch_upper": 5}, "exceeds five"),
    ({"prior_epoch_upper": 0, "history_refs": []}, "original history hash refs"),
])
def test_jump_budget_cannot_guess_history_or_exclude_preparation(bound, overrides, error):
    with pytest.raises(ValueError, match=error):
        validate(bound, **overrides)


def test_original_history_bytes_are_verified(bound):
    _, _, _, ref = bound
    bad = {**ref, "sha256": "0" * 64}
    with pytest.raises(ValueError, match="original history hash mismatch"):
        validate(bound, history_refs=[bad])


def test_history_changed_after_binding_is_refused_at_scene_admission(bound):
    context = validate(bound)
    history = bound[3]["path"]
    from pathlib import Path
    Path(history).write_text('{"attempts":["new attempt"]}')
    with pytest.raises(ValueError, match="original history hash mismatch"):
        context.validate_scenarios([scene("case-1")])
    with pytest.raises(ValueError, match="original history hash mismatch"):
        context.budget_for_scenario(scene("case-1"))


def test_budget_counts_every_scene_assignment_without_refunding_old_epochs(bound):
    context = validate(bound, prior_epoch_upper=3)
    context.validate_scenarios([scene("case-1"), scene("case-1", "case-2")])
    with pytest.raises(ValueError, match="across assigned scenes"):
        context.validate_scenarios([scene("case-1"), scene("case-1"), scene("case-1")])
    budget = context.budget_for_scenario(scene("case-1"))[0]
    assert budget["prior_epoch_upper"] == 3 and budget["native_epoch_upper"] == 1
    assert budget["source_sha256"] == context.metadata["source_sha256"]
    assert budget["contract_sha256"] == case_items(bound[1])[0]["contract_sha256"]


def test_fresh_binding_accepts_unknown_budget_without_synthesizing_zero(bound):
    source, spec, _, _ = bound
    rules = [AtomicCaseStartPolicy(atom_id=item["atom_id"], case_id=item["case_id"])
             for item in case_items(spec)]
    context = validate_atomic_binding(binding(source, spec, None, [None, None]), spec, source, "index.html", rules)
    assert context.start_for_scenario(scene("case-1", "case-2")) is None
    assert context.budget_for_scenario(scene("case-1"))[0]["prior_epoch_upper"] is None
    assert context.package is None


@pytest.mark.parametrize("defect", ["missing", "duplicate", "unknown"])
def test_operator_policies_must_cover_exact_frozen_case_identity(bound, defect):
    _, spec, _, ref = bound
    rules = policies(spec, ref)
    if defect == "missing":
        rules.pop()
    elif defect == "duplicate":
        rules[1] = copy.deepcopy(rules[0])
    else:
        rules[1]["case_id"] = "invented"
    with pytest.raises(ValueError, match="case policy|frozen cases"):
        validate_case_policies(spec, rules)


def test_policy_rejects_model_extra_permissions_and_boolean_epoch_counts():
    with pytest.raises(ValueError):
        AtomicCaseStartPolicy(atom_id="a", case_id="default", allow_tested_state=True)
    with pytest.raises(ValueError):
        AtomicCaseStartPolicy(atom_id="a", case_id="default", prior_epoch_upper=False)


@pytest.mark.parametrize("defect", ["source", "contract", "binding", "package", "entry", "unvalidated"])
def test_binding_integrity_source_contract_package_and_entry_are_enforced(bound, defect):
    source, spec, package, ref = bound
    envelope = binding(source, spec, package, ["phase5", "phase5"])
    if defect == "source":
        (source / "index.html").write_text("changed")
    elif defect == "contract":
        spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["conditions"].append("new precondition")
    elif defect == "binding":
        envelope["binding"]["assignments"][0]["reason"] = "tampered"
    elif defect == "package":
        envelope["package"]["plan"]["controls"][0]["prepare_js"] = "game.hp=0"
    elif defect == "entry":
        envelope["package"]["entry"] = "other.html"
        envelope["package"]["plugin_id"] = fingerprint({k: v for k, v in envelope["package"].items() if k != "plugin_id"})
    else:
        envelope["package"]["validated_controls"] = []
        envelope["package"]["plugin_id"] = fingerprint({k: v for k, v in envelope["package"].items() if k != "plugin_id"})
    with pytest.raises(ValueError):
        validate_atomic_binding(envelope, spec, source, "index.html", policies(spec, ref))


def test_package_entry_must_match_even_with_consistent_valid_hashes(bound):
    source, spec, package, ref = bound
    (source / "other.html").write_text("<html>other entry</html>")
    package = package_controls(source, "other.html", ProgressPlan.model_validate(package["plan"]), ["phase5"])
    envelope = binding(source, spec, package, ["phase5", "phase5"])
    envelope["binding"]["entry"] = "index.html"
    envelope["binding"]["binding_id"] = fingerprint({k: v for k, v in envelope["binding"].items() if k != "binding_id"})
    with pytest.raises(ValueError, match="Plugin entry differs"):
        validate_atomic_binding(envelope, spec, source, "index.html", policies(spec, ref))


def test_returned_snapshots_do_not_mutate_frozen_permissions_or_plugin(bound):
    context = validate(bound)
    context.policies[("C1.a1", "case-1")].allowed_controls.clear()
    context.package["plan"]["controls"][0]["changes"].append("game.hp")
    context.metadata["budget_scope"].clear()
    assert context.start_for_scenario(scene("case-1")) == "phase5"
    assert context.policies[("C1.a1", "case-1")].allowed_controls == ["phase5"]
    assert context.package["plan"]["controls"][0]["changes"] == ["game.phase"]
    assert context.budget_for_scenario(scene("case-1"))[0]["atom_id"] == "C1.a1"
    with pytest.raises(TypeError):
        context.case_starts[("C1.a1", "case-1")] = None


def test_empty_unknown_or_duplicate_scenario_scope_is_refused(bound):
    context = validate(bound)
    for scoped in (scene(), scene("invented"), scene("case-1", "case-1")):
        with pytest.raises(ValueError):
            context.start_for_scenario(scoped)
