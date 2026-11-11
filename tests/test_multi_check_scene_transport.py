import asyncio
from copy import deepcopy
import hashlib
import json

import pytest

from app.services.scene_payload import scope_check_judgment_material
from test_single_atom_scene_transport import material


def material_with_contracts(source_kind="source"):
    original = material()
    atoms = [
        {"id": "p", "contract": {"cases": [], "evidence": [
            {"kind": source_kind, "requirement": "Inspect the original initialization."}]}},
        {"id": "a", "contract": {"cases": ["France label", "Sweden label"], "evidence": [
            {"kind": "video", "requirement": "Observe the country labels in rendered frames."}]}},
        {"id": "b", "contract": {"cases": [], "evidence": [
            {"kind": "image", "requirement": "Observe the map."}], "evidence_any_of": [
                [{"kind": source_kind, "requirement": "Inspect the original map implementation."}],
                [{"kind": "video", "requirement": "Observe the rendered map sequence."}],
                [{"kind": "state", "requirement": "Read the native map state."}]]}},
        {"id": "c", "contract": {"cases": [], "evidence": [
            {"kind": "image", "requirement": "Observe the legend; the word video adds no route."}]}},
    ]
    original["request.json"]["rubric_specification"]["detailed_rubrics"] = {
        "rubrics": [{"criterion_id": "map", "atoms": atoms}]}
    original["plan.json"]["scenarios"][1]["atomic_checks"] = [
        {"atom_id": "a", "case_id": "case-1"}, {"atom_id": "a", "case_id": "case-2"},
        {"atom_id": "b", "case_id": "default"}, {"atom_id": "c", "case_id": "default"}]
    return original


@pytest.mark.parametrize("source_kind", ["source", "code"])
def test_each_member_keeps_its_exact_case_and_evidence_requirements(source_kind):
    from app.services.scene_payload import scope_atomic_judgment_material

    original = material_with_contracts(source_kind)
    before = deepcopy(original)
    selected = [("setup", "p", "default"), ("play", "a", "case-1"),
                ("play", "a", "case-2"), ("play", "b", "default"), ("play", "c", "default")]
    result = scope_check_judgment_material(original, selected)
    members = result["judgment_check_scope"]["checks"]
    atoms = {atom["id"]: atom for atom in
             original["request.json"]["rubric_specification"]["detailed_rubrics"]["rubrics"][0]["atoms"]}
    assert original == before
    assert result["runtime.json"] == before["runtime.json"]
    assert result["request.json"] == before["request.json"]
    for key, member in zip(selected, members, strict=True):
        atom = atoms[key[1]]
        assert member["atom_snapshot"] == atom
        assert member["atom_snapshot_sha256"] == hashlib.sha256(json.dumps(
            atom, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        assert member["evidence_requirements"] == {
            name: atom["contract"][name] for name in ("evidence", "evidence_any_of")
            if name in atom["contract"]}
        single = scope_atomic_judgment_material(original, *key)["judgment_atomic_scope"]
        assert all(single[name] == value for name, value in member.items())
        assert not {"status", "evidence_refs", "evidence_route", "selected_evidence_route"} & member.keys()
    assert [member["case_text"] for member in members] == [
        None, "France label", "Sweden label", None, None]
    assert "video_pass_requirement" not in members[0]
    assert "source_evidence_requirement" not in members[0]
    for member in members[1:3]:
        assert member["video_pass_requirement"].startswith("Video PASS")
        assert ">=2" in member["video_pass_requirement"]
        assert "Do not cite source" in member["source_evidence_requirement"]
        assert "source_proven_missing FAIL exception" in member["source_evidence_requirement"]
    assert members[3]["video_pass_requirement"].startswith("Only when evidence_route is in [1]")
    assert "source_evidence_requirement" not in members[3]
    assert "video_pass_requirement" not in members[4]
    assert "Do not cite source" in members[4]["source_evidence_requirement"]


def test_plan_binding_cannot_invent_a_case_outside_its_frozen_atom():
    original = material_with_contracts()
    original["plan.json"]["scenarios"][1]["atomic_checks"].append(
        {"atom_id": "a", "case_id": "case-3"})
    with pytest.raises(ValueError, match="existing atom/case binding"):
        scope_check_judgment_material(original, [("play", "a", "case-3")])


def test_pending_check_scope_preserves_complete_evidence_and_prerequisites():
    original = material()
    original["plan.json"]["scenarios"].append({
        "id": "other", "atomic_checks": [{"atom_id": "z", "case_id": "default"}]})
    original["runtime.json"].append({"id": "other", "events": []})
    before = deepcopy(original)
    selected = [("play", "a", "default"), ("play", "b", "default")]
    result = scope_check_judgment_material(original, selected)
    assert original == before
    assert result["request.json"] == before["request.json"]
    assert result["runtime.json"] == [before["runtime.json"][1]]
    assert result["plan.json"]["scenarios"] == before["plan.json"]["scenarios"][:2]
    assert result["judgment_check_scope"]["checks"] == [
        {"scenario_id": sid, "atom_id": atom, "case_id": case} for sid, atom, case in selected]


def test_retry_scope_requests_only_missing_check_without_cutting_scene_evidence():
    original = material()
    result = scope_check_judgment_material(original, [("play", "b", "default")])
    assert result["plan.json"]["scenarios"][1]["atomic_checks"] == [
        original["plan.json"]["scenarios"][1]["atomic_checks"][1]]
    assert result["runtime.json"] == [original["runtime.json"][1]]
    assert result["request.json"] == original["request.json"]


def test_scope_can_include_checks_from_distinct_scenes_with_their_own_evidence():
    original = material()
    result = scope_check_judgment_material(
        original, [("setup", "p", "default"), ("play", "b", "default")])
    assert result["runtime.json"] == original["runtime.json"]
    assert result["plan.json"]["scenarios"][0] == original["plan.json"]["scenarios"][0]
    assert result["plan.json"]["scenarios"][1]["atomic_checks"] == [
        original["plan.json"]["scenarios"][1]["atomic_checks"][1]]


@pytest.mark.parametrize("scope", [
    [], [("play", "a")], [("play", "a", None)],
    [("play", "a", "default"), ("play", "a", "default")],
    [("absent", "a", "default")], [("play", "a", "absent")],
])
def test_invalid_or_invented_multi_check_scope_is_rejected(scope):
    with pytest.raises(ValueError):
        scope_check_judgment_material(material(), scope)


def test_multi_check_wire_scope_keeps_archives_and_sends_all_selected_checks(tmp_path, monkeypatch):
    from app.services.scene_harness import invoke_json
    import app.services.deepseek_judge as provider

    supplied = material()
    for name in ("request.json", "plan.json", "runtime.json"):
        (tmp_path / name).write_text(json.dumps(supplied[name]))
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>original</html>")
    (tmp_path / "screenshots").mkdir()
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.json")}
    calls = []

    def fake_call(work, prompt, name, model, timeout, images):
        calls.append(prompt)
        return {"valid": True, "scenarios": []}

    monkeypatch.setattr(provider, "invoke_deepseek_json", fake_call)
    asyncio.run(invoke_json(tmp_path, "Judge.", "judgment-parent",
                            "deepseek-api+test", 10, scenario_ids=["play"],
                            check_scope=[("play", "a", "default"), ("play", "b", "default")]))
    assert len(calls) == 1 and "MULTI-CHECK CALL" in calls[0]
    encoded = json.loads(calls[0][calls[0].index('{"request.json":'):])
    assert [c["atom_id"] for c in encoded["judgment_check_scope"]["checks"]] == ["a", "b"]
    assert encoded["runtime.json"][0]["events"][0]["$arena_event_index"] == 0
    assert all((tmp_path / name).read_bytes() == value for name, value in before.items())


def test_retry_wire_keeps_pending_case_snapshot_and_complete_scene_evidence(tmp_path, monkeypatch):
    from app.services.scene_harness import invoke_json
    import app.services.deepseek_judge as provider

    supplied = material_with_contracts()
    for name in ("request.json", "plan.json", "runtime.json"):
        (tmp_path / name).write_text(json.dumps(supplied[name]))
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>original</html>")
    (tmp_path / "screenshots").mkdir()
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.json")}
    calls = []

    def fake_call(work, prompt, name, model, timeout, images):
        calls.append(json.loads(prompt[prompt.index('{"request.json":'):]))
        return {"valid": True, "scenarios": []}

    monkeypatch.setattr(provider, "invoke_deepseek_json", fake_call)
    asyncio.run(invoke_json(tmp_path, "Judge.", "judgment-parent",
                            "deepseek-api+test", 10, scenario_ids=["play"],
                            check_scope=[("play", "a", "case-2")]))
    assert len(calls) == 1
    encoded = calls[0]
    assert len(encoded["judgment_check_scope"]["checks"]) == 1
    member = encoded["judgment_check_scope"]["checks"][0]
    assert (member["scenario_id"], member["atom_id"], member["case_id"]) == ("play", "a", "case-2")
    assert member["case_text"] == "Sweden label"
    assert member["atom_snapshot"]["contract"]["cases"] == ["France label", "Sweden label"]
    assert ">=2" in member["video_pass_requirement"]
    assert "Do not cite source" in member["source_evidence_requirement"]
    assert encoded["plan.json"]["scenarios"][1]["atomic_checks"] == [
        {"atom_id": "a", "case_id": "case-2"}]
    events = [{key: value for key, value in event.items() if key != "$arena_event_index"}
              for event in encoded["runtime.json"][0]["events"]]
    assert events == supplied["runtime.json"][1]["events"]
    assert all((tmp_path / name).read_bytes() == value for name, value in before.items())


@pytest.mark.parametrize("kwargs", [
    {"scenario_ids": ["setup"]},
    {"scenario_ids": ["play"], "atomic_scope": ("a", "default")},
    {"scenario_ids": ["play"], "data_only": True},
])
def test_multi_check_wire_rejects_ambiguous_scope_before_dispatch(tmp_path, kwargs):
    from app.services.scene_harness import invoke_json

    (tmp_path / "request.json").write_text("{}")
    with pytest.raises(ValueError):
        asyncio.run(invoke_json(tmp_path, "Judge.", "judgment-parent", "deepseek-api+test", 10,
                                check_scope=[("play", "a", "default")], **kwargs))


def test_explicit_batch_cannot_silently_split_and_lose_its_pending_check_scope(tmp_path, monkeypatch):
    from app.services.scene_harness import InvalidAttempt, invoke_json
    import app.services.deepseek_judge as provider

    supplied = material()
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>original</html>")
    (tmp_path / "screenshots").mkdir()
    events = []
    for index in range(49):
        path = f"screenshots/frame-{index}.png"
        (tmp_path / path).write_bytes(b"fixture")
        events.append({"screenshot": path, "t_ms": index})
    supplied["runtime.json"][1]["events"] = events
    for name in ("request.json", "plan.json", "runtime.json"):
        (tmp_path / name).write_text(json.dumps(supplied[name]))

    def forbidden(*args, **kwargs):
        pytest.fail("An explicit oversized group must fail before provider dispatch")

    monkeypatch.setattr(provider, "invoke_deepseek_json", forbidden)
    with pytest.raises(InvalidAttempt, match="more than 48"):
        asyncio.run(invoke_json(tmp_path, "Judge.", "judgment", "deepseek-api+test", 10,
                                scenario_ids=["play"], check_scope=[("play", "b", "default")]))
    assert not list(tmp_path.glob("judgment*-request.json"))
