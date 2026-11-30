"""The audit's view of source-acquisition scenes (evaluation policy source_review_view).

Regression source (T149 H11): plan.json serialises the schema defaults of a source scene
("trigger_phase": "action", "missing_reason": ""), the audit read them as phase bindings and
withheld the scene in every round, although the builder could not remove them.
"""
import asyncio
import copy
import hashlib
import json

import pytest

from app.services import evaluation_policy, model_call_retry
from app.services import scene_harness as harness
from app.services.atomic_scene import atomic_cases
from app.services.scene_harness import InvalidAttempt, Plan, evaluate_scenes
from app.services.scene_source_acquisition import (
    SOURCE_REVIEW_VIEW_RULES, UNSET_SOURCE_CHECK_FIELDS, UNSET_SOURCE_SCENE_FIELDS, source_review_view,
)
from test_atomic_scene import candidate, criteria, specification
from test_scene_advisory import two_scene_spec
from test_scene_source_acquisition import capture_fixture

SOURCE_IDS = ("source-before", "source-after")
GAME = "<html><body>let count = 0;</body></html>"
# The unset check fields model_dump writes; input_duration and action_response are left out when unset.
SERIALISED_CHECK_FIELDS = ["trigger_phase", "navigation_deadline_ms", "observe_before_action", "required_phase"]


def mixed_dump(tmp_path):
    """A real Plan with two source scenes around one fixed scene, as plan.json stores it."""
    plan, _ = capture_fixture(tmp_path / "capture", mixed=True)
    return plan.model_dump(mode="json")


def scenes(dump):
    return {scene["id"]: scene for scene in dump["scenarios"]}


# --- source_review_view ---------------------------------------------------------------------

def test_the_serialised_source_scene_carries_the_unset_defaults(tmp_path):
    # The premise of the view: model_dump writes every unset field of a source scene.
    dump = mixed_dump(tmp_path)
    for scene in (scenes(dump)[sid] for sid in SOURCE_IDS):
        assert {name: scene[name] for name in UNSET_SOURCE_SCENE_FIELDS} == UNSET_SOURCE_SCENE_FIELDS
        for check in scene["atomic_checks"]:
            assert {name: check[name] for name in SERIALISED_CHECK_FIELDS} == {
                name: UNSET_SOURCE_CHECK_FIELDS[name] for name in SERIALISED_CHECK_FIELDS}
            assert not {"input_duration", "action_response"} & set(check)
        assert scene["atomic_checks"][0]["trigger_phase"] == "action" and scene["missing_reason"] == ""


def test_source_scenes_are_shown_without_their_unset_fields(tmp_path):
    dump = mixed_dump(tmp_path)
    before = copy.deepcopy(dump)
    view, omitted = source_review_view(dump)
    assert dump == before                                  # the plan itself is not changed
    for sid in SOURCE_IDS:
        scene = scenes(view)[sid]
        for name in ("missing_reason", "sample_observe_js", "adaptive_policy", *UNSET_SOURCE_SCENE_FIELDS):
            assert name not in scene
        for check in scene["atomic_checks"]:
            for name in ("trigger_phase", "navigation_deadline_ms", "observe_before_action", "required_phase",
                         *UNSET_SOURCE_CHECK_FIELDS):
                assert name not in check
    assert omitted == [
        {"scenario_id": sid, "scenario_fields": list(UNSET_SOURCE_SCENE_FIELDS),
         "checks": [{"atom_id": check["atom_id"], "case_id": check["case_id"],
                     "fields": SERIALISED_CHECK_FIELDS}
                    for check in scenes(before)[sid]["atomic_checks"]]}
        for sid in SOURCE_IDS]
    assert [entry["checks"][0]["atom_id"] for entry in omitted] == ["C1.a1", "C1.a3"]
    # The view is a deep copy: changing it does not reach the plan.
    scenes(view)["source-before"]["atomic_checks"][0]["atom_id"] = "changed"
    scenes(view)["native"]["atomic_checks"][0]["trigger_phase"] = "navigation"
    assert dump == before


def test_every_other_field_of_a_source_scene_is_shown_unchanged(tmp_path):
    dump = mixed_dump(tmp_path)
    view, _ = source_review_view(dump)
    assert {key: value for key, value in view.items() if key != "scenarios"} == {
        key: value for key, value in dump.items() if key != "scenarios"}
    assert [scene["id"] for scene in view["scenarios"]] == [scene["id"] for scene in dump["scenarios"]]
    for sid in SOURCE_IDS:
        original, shown = scenes(dump)[sid], scenes(view)[sid]
        assert {key: value for key, value in shown.items() if key != "atomic_checks"} == {
            key: value for key, value in original.items()
            if key not in UNSET_SOURCE_SCENE_FIELDS and key != "atomic_checks"}
        assert set(original) - set(shown) == set(UNSET_SOURCE_SCENE_FIELDS)
        assert len(shown["atomic_checks"]) == len(original["atomic_checks"])
        for full, check in zip(original["atomic_checks"], shown["atomic_checks"]):
            assert check == {key: value for key, value in full.items() if key not in UNSET_SOURCE_CHECK_FIELDS}


def test_fixed_and_adaptive_scenes_are_shown_as_serialised(tmp_path):
    dump = mixed_dump(tmp_path)
    view, _ = source_review_view(dump)
    assert scenes(view)["native"] == scenes(dump)["native"]
    assert "trigger_phase" in scenes(view)["native"]["atomic_checks"][0]
    # A plan without source scenes is shown as it is.
    _, fixed = two_scene_spec()
    fixed_dump = fixed.model_dump(mode="json")
    assert source_review_view(fixed_dump) == (fixed_dump, [])
    raw = copy.deepcopy(dump)
    raw["scenarios"] = [scenes(raw)["native"]]
    raw["scenarios"][0].update(acquisition_mode="adaptive", actions=[],
                               adaptive_policy={"harness_id": "deepseek-api+adaptive-test"})
    adaptive = Plan.model_validate(raw).model_dump(mode="json")
    assert adaptive["scenarios"][0]["missing_reason"] == ""
    assert source_review_view(adaptive) == (adaptive, [])


def test_a_view_of_a_view_omits_nothing_more(tmp_path):
    view, _ = source_review_view(mixed_dump(tmp_path))
    assert source_review_view(view) == (view, [])


@pytest.mark.parametrize("owner, name, value", [
    ("scene", "missing_reason", "This feature may be absent"),
    ("scene", "sample_observe_js", "window.__arena_state"),
    ("scene", "adaptive_policy", {"harness_id": "deepseek-api+adaptive-test"}),
    ("check", "trigger_phase", "navigation"),
    ("check", "navigation_deadline_ms", 200),
    ("check", "observe_before_action", 0),
    ("check", "required_phase", "ready"),
    ("check", "input_duration", {"action_index": 0}),
    ("check", "action_response", {"action_index": 0}),
])
def test_a_real_value_in_an_unset_field_is_an_error_never_stripped(tmp_path, owner, name, value):
    dump = mixed_dump(tmp_path)
    scene = scenes(dump)["source-after"]
    (scene if owner == "scene" else scene["atomic_checks"][0])[name] = value
    before = copy.deepcopy(dump)
    with pytest.raises(ValueError, match=f"source-after: source acquisition {owner} carries {name}"):
        source_review_view(dump)
    assert dump == before


# --- the audit reads the view: evaluate_scenes with a fake model ------------------------------

@pytest.fixture(autouse=True)
def no_real_waits(monkeypatch):
    async def sleep(seconds):
        pass
    monkeypatch.setattr(model_call_retry, "_sleep", sleep)


@pytest.fixture
def game(tmp_path):
    source = tmp_path / "game"
    source.mkdir()
    (source / "index.html").write_text(GAME)
    return source


def source_spec():
    """One advisory static_fact atom observed in one source scene."""
    spec = specification()
    review = spec.pop("semantic_review")
    spec.update(assurance_mode="advisory_audit", semantic_audit=review,
                joint_audit={"checked_original_ids": ["C1"], "checked_parent_ids": ["C1"],
                             "issues": [], "semantic_audit": review})
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["claim_type"] = "static_fact"
    atom["contract"].update(evidence=[{"kind": "source", "requirement": "Original declaration"}],
                            expected="The original source declares a zero initial count",
                            conditions=[], input_or_trigger="Inspect original source")
    atom["contract"]["observation"].update(start="source", end="source")
    raw = candidate(spec)
    raw["scenarios"][0].update(id="read-source", acquisition_mode="source", actions=[],
                               boot_js="true", ready_js="true", prepare_js="null", observe_js="null")
    return spec, Plan.model_validate(raw).model_dump()


def serialised_defaults_review(plan):
    """An audit that treats a serialised default of a source scene as a binding."""
    ids = [scene["id"] for scene in plan["scenarios"]]
    flagged = [scene["id"] for scene in plan["scenarios"] if scene.get("acquisition_mode") == "source"
               and ("missing_reason" in scene or any("trigger_phase" in c for c in scene["atomic_checks"]))]
    return {"checked_scenario_ids": ids, "bridge_safety": "inert", "bridge_reason": "source inspected",
            "issues": [{"kind": "adapter", "scenario_ids": [sid],
                        "reason": f"{sid} binds trigger_phase action to a source scene"} for sid in flagged]}


def source_verdict(work, spec):
    plan = json.loads((work / "plan.json").read_text())
    ref = {"kind": "source", "path": "index.html", "sha256": hashlib.sha256(GAME.encode()).hexdigest(),
           "quote": "let count = 0;"}
    return {"valid": True, "issues": [], "scenarios": [
        {"id": scene["id"], "checks": [
            {"atom_id": check["atom_id"], "case_id": check["case_id"], "status": "PASS",
             "reasoning": "The original source declares count as zero.", "unknown_reason": None,
             "evidence_refs": [ref]} for check in scene["atomic_checks"]]}
        for scene in plan["scenarios"]]}


class Recorder:
    def __init__(self, spec, plan_dump, review=None):
        self.spec, self.plan_dump = spec, plan_dump
        self.review = review or (lambda work: serialised_defaults_review(json.loads((work / "plan.json").read_text())))
        self.calls, self.prompts, self.audited, self.views = [], {}, [], []

    async def __call__(self, work, prompt, name, harness_id, timeout):
        self.calls.append(name)
        self.prompts.setdefault(name, []).append(prompt)
        if name == "build":
            return copy.deepcopy(self.plan_dump)
        if name == "review":
            self.audited.append(json.loads((work / "plan.json").read_text()))
            view = work / "review-plan-view.json"
            self.views.append(json.loads(view.read_text()) if view.is_file() else None)
            return self.review(work)
        return source_verdict(work, self.spec)


def run(game, tmp_path, spec, model, policy):
    return asyncio.run(evaluate_scenes(
        source=game, entry="index.html", criteria=criteria(spec), prompt=spec["input"]["task_prompt"],
        destination=tmp_path / "attempts", rubric_specification=spec, model_call=model, harness_id="mock",
        max_attempts=8, **({"evaluation_policy": policy} if policy is not None else {})))


def picked(name):
    return evaluation_policy.bindable(evaluation_policy.resolve("T149", requested=name))


def view_only():
    """The default policy with only the audit view changed."""
    return evaluation_policy.bindable(evaluation_policy.resolve("T062", package={"evaluation_policy": {
        "name": "default", "settings": {"source_review_view": "unset_omitted"}}}))


VIEWED = {"per-parent-anchored": lambda: picked("per-parent-anchored"), "default+view": view_only}
SERIALISED = {"no-policy": lambda: None, "default": lambda: picked("default"),
              "per-parent": lambda: picked("per-parent")}


def snapshot_plan_after_audit(monkeypatch, seen):
    """plan.json as it is right after the audit returned (review-scope.json is the next write)."""
    write_json = harness.write_json

    def recording(path, value):
        if path.name == "review-scope.json":
            seen.append(json.loads((path.parent / "plan.json").read_text()))
        return write_json(path, value)
    monkeypatch.setattr(harness, "write_json", recording)


@pytest.mark.parametrize("policy", sorted(VIEWED))
def test_the_view_keeps_a_source_scene_from_being_withheld_for_its_defaults(game, tmp_path, monkeypatch, policy):
    spec, plan_dump = source_spec()
    model = Recorder(spec, plan_dump)
    after_audit = []
    snapshot_plan_after_audit(monkeypatch, after_audit)
    results, proof = run(game, tmp_path, spec, model, VIEWED[policy]())
    work = tmp_path / "attempts" / proof["directory"]
    assert json.loads((work / "blocked-adapter.json").read_text())["cases"] == []
    assert model.calls.count("build") == 1 and model.calls.count("review") == 1
    assert results[0]["scene_status"] == "PASS"
    # The audit read the view, with the record of what it omitted already on disk.
    shown = model.audited[0]["scenarios"][0]
    assert "missing_reason" not in shown and all("trigger_phase" not in c for c in shown["atomic_checks"])
    assert model.views[0]["omitted"] == [{
        "scenario_id": "read-source", "scenario_fields": list(UNSET_SOURCE_SCENE_FIELDS),
        "checks": [{"atom_id": "C1.a1", "case_id": c["case_id"], "fields": SERIALISED_CHECK_FIELDS}
                   for c in plan_dump["scenarios"][0]["atomic_checks"]]}]
    # Right after the audit, and in the published attempt, plan.json is the complete plan.
    full = json.loads((work / "candidate-plan.json").read_text())
    assert after_audit == [full]
    assert json.loads((work / "plan.json").read_text()) == full
    assert all(c["trigger_phase"] == "action" for c in full["scenarios"][0]["atomic_checks"])
    assert json.loads((work / "review-plan-view.json").read_text()) == model.views[0]
    assert model.prompts["review"][0].count(SOURCE_REVIEW_VIEW_RULES) == 1
    assert "SOURCE SCENE VIEW" in model.prompts["review"][0]
    assert all("SOURCE SCENE VIEW" not in text for text in model.prompts["build"] + model.prompts["judgment"])


@pytest.mark.parametrize("policy", sorted(SERIALISED))
def test_without_the_view_the_same_audit_withholds_the_source_scene(game, tmp_path, monkeypatch, policy):
    spec, plan_dump = source_spec()
    model = Recorder(spec, plan_dump)
    after_audit = []
    snapshot_plan_after_audit(monkeypatch, after_audit)
    results, proof = run(game, tmp_path, spec, model, SERIALISED[policy]())
    work = tmp_path / "attempts" / proof["directory"]
    blocked = json.loads((work / "blocked-adapter.json").read_text())["cases"]
    assert [(case["atom_id"], case["case_id"]) for case in blocked] == [
        (row["atom_id"], row["case_id"]) for row in atomic_cases(spec)]
    assert results[0]["scene_status"] == "EVALUATION_BLOCKED"
    assert model.calls.count("review") == 2 and "judgment" not in model.calls
    assert all("trigger_phase" in c for plan in model.audited for s in plan["scenarios"] for c in s["atomic_checks"])
    assert model.views == [None, None]
    assert not list((tmp_path / "attempts").glob("*/review-plan-view.json"))
    assert all("SOURCE SCENE VIEW" not in text for text in model.prompts["review"])


@pytest.mark.parametrize("failure", ["crash", "malformed"])
def test_plan_json_is_restored_when_the_audit_call_fails(game, tmp_path, failure):
    spec, plan_dump = source_spec()

    def review(work):
        if failure == "crash":
            raise RuntimeError("audit process crashed")
        return {"not": "an audit"}

    model = Recorder(spec, plan_dump, review=review)
    with pytest.raises(InvalidAttempt, match="invalid attempts"):
        run(game, tmp_path, spec, model, picked("per-parent-anchored"))
    attempts = sorted((tmp_path / "attempts").glob("attempt-*"))
    assert len(attempts) == 2 and model.calls.count("build") == 2
    assert all(view["omitted"] for view in model.views)
    for work in attempts:
        assert (work / "invalid.json").is_file() and (work / "review-plan-view.json").is_file()
        restored = json.loads((work / "plan.json").read_text())
        assert restored == Plan.model_validate(plan_dump).model_dump(mode="json")
        assert all(c["trigger_phase"] == "action" for c in restored["scenarios"][0]["atomic_checks"])
        assert restored["scenarios"][0]["missing_reason"] == ""


# --- evidence recovery binds the plan the audit actually read --------------------------------

def audited_attempt(game, tmp_path, policy, review):
    """A completed source-scene attempt whose review-request.json holds the plan.json the audit read."""
    from app.services.scene_harness import source_bundle
    spec, plan_dump = source_spec()

    async def model(work, prompt, name, harness_id, timeout):
        if name == "build":
            return copy.deepcopy(plan_dump)
        if name == "review":
            sources, omitted = source_bundle(work / "source", "index.html")
            material = {"request.json": json.loads((work / "request.json").read_text()),
                        "plan.json": json.loads((work / "plan.json").read_text()),
                        "source_files": sources, "omitted_source_files": omitted}
            harness.write_json(work / "review-request.json",
                               {"prompt": prompt + "\n" + json.dumps(material, ensure_ascii=False)})
            return review(json.loads((work / "plan.json").read_text()))
        return source_verdict(work, spec)

    results, proof = run(game, tmp_path, spec, model, policy)
    assert results[0]["scene_status"] == "PASS"
    work = tmp_path / "attempts" / proof["directory"]
    options = {"source": game, "entry": "index.html", "criteria": criteria(spec),
               "prompt": spec["input"]["task_prompt"], "rubric_specification": spec,
               "harness_id": "mock", "progress_harness": "mock", "record_video": True}
    return work, options


def reviewed_material(work):
    prompt = json.loads((work / "review-request.json").read_text())["prompt"]
    return prompt[:prompt.index('{"request.json":')], json.loads(prompt[prompt.index('{"request.json":'):])


def embed(work, plan):
    head, material = reviewed_material(work)
    harness.write_json(work / "review-request.json",
                       {"prompt": head + json.dumps({**material, "plan.json": plan}, ensure_ascii=False)})


def no_findings(plan):
    return {"checked_scenario_ids": [scene["id"] for scene in plan["scenarios"]], "bridge_safety": "inert",
            "bridge_reason": "source inspected", "issues": []}


@pytest.mark.parametrize("policy", sorted(VIEWED))
def test_recovery_admits_an_attempt_whose_audit_read_the_view(game, tmp_path, policy):
    from app.services.scene_recovery import validate_completed_capture
    work, options = audited_attempt(game, tmp_path, VIEWED[policy](), serialised_defaults_review)
    full = json.loads((work / "plan.json").read_text())
    shown = reviewed_material(work)[1]["plan.json"]
    # The audit really read the view, and plan.json is the complete plan.
    assert shown == source_review_view(full)[0] != full
    plan, proof = validate_completed_capture(work, **options)
    assert [s.id for s in plan.scenarios] == ["read-source"] and proof["source_attempt"] == str(work)


@pytest.mark.parametrize("change", ["complete_plan", "goal", "source_evidence", "check_removed"])
def test_recovery_under_the_view_refuses_any_other_reviewed_plan(game, tmp_path, change):
    from app.services.scene_recovery import validate_completed_capture
    work, options = audited_attempt(game, tmp_path, picked("per-parent-anchored"), serialised_defaults_review)
    full = json.loads((work / "plan.json").read_text())
    view = reviewed_material(work)[1]["plan.json"]
    if change == "complete_plan":
        embed(work, full)                         # not what the policy shows the audit
    else:
        scene = view["scenarios"][0]
        if change == "goal":
            scene["goal"] = "a different goal"
        elif change == "source_evidence":
            scene["source_evidence"] = ["index.html:99"]
        else:
            scene["atomic_checks"][0]["trigger_phase"] = "action"   # a field the view omits, put back
        embed(work, view)
    with pytest.raises(InvalidAttempt, match="differs from material actually reviewed"):
        validate_completed_capture(work, **options)


@pytest.mark.parametrize("policy", sorted(SERIALISED))
def test_recovery_without_the_view_still_binds_the_complete_plan(game, tmp_path, policy):
    from app.services.scene_recovery import validate_completed_capture
    work, options = audited_attempt(game, tmp_path, SERIALISED[policy](), no_findings)
    full = json.loads((work / "plan.json").read_text())
    assert reviewed_material(work)[1]["plan.json"] == full
    validate_completed_capture(work, **options)
    embed(work, source_review_view(full)[0])
    with pytest.raises(InvalidAttempt, match="differs from material actually reviewed"):
        validate_completed_capture(work, **options)
