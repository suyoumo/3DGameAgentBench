"""Exercise the image-only judge prompt without a browser or provider."""
import asyncio
import json

import pytest

from app.services.scene_harness import InvalidAttempt, invoke_json
from app.services.scene_payload import scope_atomic_judgment_material
from test_judgment_input_projection import read_material
from test_pre_input_window import observations
from test_scene_payload import expand


def material():
    binding, runtime = observations()
    binding.required_phase = "ready"
    runtime.update(id="ready", atomic_checks=[binding.model_dump()], errors=[], console_errors=[])
    runtime["events"][0]["stage"] = "original"
    for index, event in enumerate(runtime["events"]):
        event.update(screenshot=f"screenshots/{index}.png")
        event["state"].update(title="IMPLEMENTATION_TITLE", controls="IMPLEMENTATION_CONTROLS")
    runtime["samples"] = [{"stage": "sample", "action_index": 0, "t_ms": 25.25,
                           "state": {"phase": "ready", "title": "IMPLEMENTATION_TITLE"}}]
    atom = {
        "id": "a", "dimension": "VISUAL",
        "template": {"observable": "The Ready controls are visible.", "throughout": False, "temporal_mode": None},
        "source_refs": [{"kind": "task_prompt", "quote": "Show all controls."}],
        "contract": {"expected": "Show all controls.",
                     "observation": {"clock": "Host clock only locates the screenshot."},
                     "evidence": [{"kind": "image", "requirement": "The rendered controls"}]},
    }
    specification = {
        "input": {"task_prompt": "W/S move; A/D sidestep; J/K strike. Show all controls.",
                  "history": [{"checkpoint": 1, "text": "Keep the title and every movement instruction."}]},
        "detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "weight": 3,
            "original_text": "Ready shows the title and all controls.",
            "requirements": [{"id": "q1", "source_quote": "Show all controls."}],
            "atoms": [atom, {"id": "sibling", "contract": {"expected": "Keep the title."}}]}]},
    }
    return {
        "request.json": {
            "entry": "index.html", "rubric_specification": specification,
            "task_prompt": "W/S move; A/D sidestep; J/K strike. Show all controls.",
            "history": [{"checkpoint": 0, "text": "Previous exact context"}],
            "requirement_context": {"controls": ["W/S", "A/D", "J/K"], "scope": "all listed controls"},
        },
        "plan.json": {"insertions": [], "scenarios": [{
            "id": "ready", "depends_on": [], "prepare_js": "null",
            "atomic_checks": [binding.model_dump()],
            "actions": [row["action"] for row in runtime["actions"]]}]},
        "runtime.json": [runtime], "interventions.json": [],
        "source_files": {"index.html": "1|IMPLEMENTATION_TITLE"},
        "source_line_references": {"line_counts": {"index.html": 1}},
        "source_projections": {"notice": "implementation body projection"},
        "source_file_sha256": {"index.html": "a" * 64},
        "source_inventory": {"files": {"index.html": {
            "source_text_supplied": True, "sha256": "a" * 64, "bytes": 25}}},
        "screenshot_files": ["screenshots/0.png", "screenshots/2.png"],
        "screenshot_aliases": {"screenshots/1.png": "screenshots/0.png"},
        "screenshot_alias_notice": "Original image paths and ordering are retained.",
    }


def write_scene(work, original):
    (work / "source").mkdir()
    (work / "source/index.html").write_text("<html>IMPLEMENTATION_TITLE</html>")
    (work / "screenshots").mkdir()
    for index, frame in enumerate([b"first-frame", b"first-frame", b"after-input-frame"]):
        (work / f"screenshots/{index}.png").write_bytes(frame)
    for filename in ("request.json", "plan.json", "runtime.json", "interventions.json"):
        (work / filename).write_text(json.dumps(original[filename]))


def call(work, *, prepare_only=True, grouped=False):
    scope = {"check_scope": [("ready", "a", "default")]} if grouped else {"atomic_scope": ("a", "default")}
    return asyncio.run(invoke_json(
        work, "Judge only the frozen check.", "judgment-0001-r1-a1", "deepseek-api+offline", 60,
        scenario_ids=["ready"], prepare_only=prepare_only, **scope))


@pytest.mark.parametrize("grouped", [False, True])
@pytest.mark.parametrize("noisy", [False, True])
def test_image_only_judgment_keeps_state_source_and_screenshots(tmp_path, grouped, noisy):
    original = material()
    if noisy:
        original["runtime.json"][0]["errors"] = ["original page error"]
        original["plan.json"]["scenarios"][0]["prepare_js"] = "window.reset()"
    write_scene(tmp_path, original)
    prepared = call(tmp_path, grouped=grouped)
    actual = read_material(prepared["prompt"])
    assert prepared["within_character_budget"]
    assert [p.read_bytes() for p in prepared["images"]] == [b"first-frame", b"after-input-frame"]
    assert actual["screenshot_aliases"] == original["screenshot_aliases"]
    import copy
    from app.config import settings as arena_settings
    expected_request = copy.deepcopy(original["request.json"])
    if getattr(arena_settings, "drop_judgment_history", False):
        expected_request["rubric_specification"]["input"]["history"] = []
    assert actual["request.json"] == expected_request and actual["plan.json"] == original["plan.json"]
    if noisy:
        assert "evidence_projection" not in actual
        assert "IMPLEMENTATION_TITLE" in actual["source_files"]["index.html"]
        assert actual["source_inventory"]["files"]["index.html"]["source_text_supplied"]
        assert "source_line_references" in actual and "source_projections" in actual
    else:
        assert actual["evidence_projection"]["schema"] == "batch-native-evidence-source-transport/v1"
        assert "source_files" not in actual
        assert actual["source_inventory"]["files"]["index.html"]["source_text_supplied"] is False
    scope = actual["judgment_check_scope"]["checks"][0] if grouped else actual["judgment_atomic_scope"]
    notice = scope["image_state_context_notice"]
    assert all(text in notice for text in ("real trigger", "preconditions", "target identity",
                                          "cited original screenshots", "UNKNOWN"))
    rows = expand(actual)
    for index, event in enumerate(rows[0]["events"]):
        assert event.pop(actual["runtime_event_indices"]["label_key"]) == index
    assert rows == original["runtime.json"] == json.loads((tmp_path / "runtime.json").read_bytes())


@pytest.mark.parametrize("field,changes", [
    ("contract", {"evidence": [{"kind": "image"}, {"kind": "state"}]}),
    ("contract", {"evidence": [{"kind": "image", "temporal_role": "context"}]}),
    ("contract", {"evidence_any_of": [[{"kind": "image"}]]}),
    ("template", {"throughout": True}), ("template", {"temporal_mode": "duration"}),
    ("template", {}),
])
def test_context_notice_requires_a_frozen_non_temporal_image_contract(field, changes):
    original = material()
    atom = original["request.json"]["rubric_specification"]["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    if changes:
        atom[field].update(changes)
    else:
        atom[field].pop("temporal_mode")
    scope = scope_atomic_judgment_material(original, "ready", "a", "default")["judgment_atomic_scope"]
    assert "image_state_context_notice" not in scope


def test_oversized_image_atom_keeps_every_sample_and_refuses_dispatch(tmp_path):
    original = material()
    samples = [{"t_ms": i, "action_index": 0, "state": {"detail": f"{i:04d}" * 250}}
               for i in range(1000)]
    original["runtime.json"][0]["samples"] = samples
    write_scene(tmp_path, original)
    prepared = call(tmp_path)
    assert not prepared["within_character_budget"]
    assert expand(read_material(prepared["prompt"]))[0]["samples"] == samples
    with pytest.raises(InvalidAttempt, match="character budget"):
        call(tmp_path, prepare_only=False)
