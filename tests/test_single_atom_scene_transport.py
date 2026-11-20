import asyncio
from copy import deepcopy
import json

import pytest

from app.services.scene_payload import scope_atomic_judgment_material


def material():
    return {
        "request.json": {"entry": "index.html", "rubric_specification": {"original": "all rubrics"}},
        "plan.json": {"insertions": [], "unplannable": [], "scenarios": [
            {"id": "setup", "atomic_checks": [{"atom_id": "p", "case_id": "default"}]},
            {"id": "play", "depends_on": ["setup"], "atomic_checks": [
                {"atom_id": "a", "case_id": "default", "required_phase": "playing"},
                {"atom_id": "b", "case_id": "default"}]}]},
        "runtime.json": [
            {"id": "setup", "events": []},
            {"id": "play", "atomic_checks": [{"atom_id": "a"}, {"atom_id": "b"}],
             "events": [{"state": {"phase": "playing"}, "t_ms": 10}],
             "samples": [{"t_ms": 8, "state": {"phase": "playing"}}],
             "actions": [{"kind": "press", "key": "Enter"}]}],
    }


def test_single_atom_transport_preserves_contracts_prerequisites_and_evidence():
    original = material()
    before = deepcopy(original)
    result = scope_atomic_judgment_material(original, "play", "a", "default")
    assert original == before
    assert result["request.json"] == original["request.json"]
    assert result["runtime.json"] == [original["runtime.json"][1]]
    assert result["plan.json"]["scenarios"][0] == original["plan.json"]["scenarios"][0]
    assert result["plan.json"]["scenarios"][1]["atomic_checks"] == [
        original["plan.json"]["scenarios"][1]["atomic_checks"][0]]
    assert result["plan.json"]["unplannable"] == []
    assert result["judgment_atomic_scope"]["atom_id"] == "a"


@pytest.mark.parametrize("atom,case", [("absent", "default"), ("a", "another")])
def test_single_atom_transport_rejects_invented_scope(atom, case):
    with pytest.raises(ValueError, match="existing atom/case"):
        scope_atomic_judgment_material(material(), "play", atom, case)


@pytest.mark.parametrize("common,routes,notice_start", [
    (["video"], [], "Video PASS"),
    (["image"], [["image"], ["video"]], "Only when evidence_route is in [1]"),
    (["video"], [["image"], ["video"]], "Video PASS"),
    (["image"], [["state"]], None),
])
def test_video_pass_notice_follows_selected_atom_and_structured_evidence_routes(
        common, routes, notice_start):
    original = material()
    atom = {"id": "a", "template": {"temporal_mode": None, "throughout": False}, "contract": {
        "evidence": [{"kind": kind, "requirement": "Text mentions video."} for kind in common],
        "evidence_any_of": [[{"kind": kind} for kind in route] for route in routes]}}
    original["request.json"]["rubric_specification"]["detailed_rubrics"] = {"rubrics": [{"atoms": [
        atom, {"id": "b", "contract": {"evidence": [{"kind": "video"}]}}]}]}
    before = deepcopy(original)
    result = scope_atomic_judgment_material(original, "play", "a", "default")
    scope = result["judgment_atomic_scope"]
    assert original == before
    assert result["request.json"] == original["request.json"]
    assert result["runtime.json"] == [original["runtime.json"][1]]
    assert scope["atom_snapshot"] == atom
    notice = scope.get("video_pass_requirement")
    if notice_start is None:
        assert notice is None
    else:
        assert notice.startswith(notice_start)
        assert all(text in notice for text in (
            "even non-temporal", ">=2", "event_index", "this check's evidence_refs",
            "distinct real times in this scenario", "structural minimum",
            "full contract window", "UNKNOWN", "never invent or auto-add refs"))


def test_api_call_uses_single_atom_projection_without_mutating_archives(tmp_path, monkeypatch):
    from app.services.scene_harness import invoke_json
    import app.services.deepseek_judge as provider

    supplied = material()
    for name in ("request.json", "plan.json", "runtime.json"):
        (tmp_path / name).write_text(json.dumps(supplied[name]))
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>original</html>")
    (tmp_path / "screenshots").mkdir()
    original = {p.name: p.read_bytes() for p in tmp_path.glob("*.json")}
    calls = []

    def fake_call(work, prompt, name, model, timeout, images):
        calls.append((prompt, images))
        return {"valid": True, "scenarios": [{"id": "play", "checks": []}]}

    monkeypatch.setattr(provider, "invoke_deepseek_json", fake_call)
    asyncio.run(invoke_json(tmp_path, "Judge the evidence.", "judgment-atom",
                            "deepseek-api+test", 10, scenario_ids=["play"],
                            atomic_scope=("a", "default")))
    assert len(calls) == 1
    assert '"judgment_atomic_scope":{"scenario_id":"play","atom_id":"a","case_id":"default"' in calls[0][0]
    assert "SINGLE-ATOM CALL" in calls[0][0]
    # validate_single accepts one check, so the scoped notice must not ask for every subclaim.
    assert "every subclaim" not in calls[0][0]
    assert "in judgment_scope, using all attached evidence." in calls[0][0]
    asyncio.run(invoke_json(tmp_path, "Judge the evidence.", "judgment-scene",
                            "deepseek-api+test", 10, scenario_ids=["play"]))
    assert "with every subclaim and all attached evidence" in calls[1][0]
    assert all((tmp_path / name).read_bytes() == content for name, content in original.items())
