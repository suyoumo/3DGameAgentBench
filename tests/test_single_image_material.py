"""Narrow visual transport isolation; no model/browser execution or accuracy claim."""
import asyncio
from copy import deepcopy
import hashlib
import json

import pytest

from app.services.atomic_scene import _pre_input_window_gap, _required_phase_gap
from app.services.scene_harness import invoke_json
from app.services.scene_payload import compact_judgment_material, project_single_image_material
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


def digest(value):
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def test_projection_preserves_complete_meaning_and_original_evidence_identity():
    original = material()
    before = deepcopy(original)
    result = project_single_image_material(original)
    assert result is not original and original == before
    assert result["request.json"] == original["request.json"]
    assert result["plan.json"] == original["plan.json"]
    assert result["source_file_sha256"] == original["source_file_sha256"]
    for field in ("screenshot_files", "screenshot_aliases", "screenshot_alias_notice"):
        assert result[field] == original[field]
    for field in ("source_files", "source_line_references", "source_projections"):
        assert field not in result
    inventory = result["source_inventory"]["files"]["index.html"]
    assert inventory == {**original["source_inventory"]["files"]["index.html"], "source_text_supplied": False}
    old, new = original["runtime.json"][0], result["runtime.json"][0]
    for key in old.keys() - {"events", "samples"}:
        assert new[key] == old[key]
    for key in ("events", "samples"):
        for old_observation, new_observation in zip(old[key], new[key], strict=True):
            assert new_observation == {**old_observation, "state": {"phase": old_observation["state"]["phase"]}}
    projection = result.pop("evidence_projection")
    assert projection["input_material_sha256"] == digest(original)
    assert projection["projected_material_sha256"] == digest(result)
    assert projection["schema"] == "single-image-point-transport/v1"
    assert projection["atom_id"] == "a" and projection["case_id"] == "default"
    assert "complete specification" in projection["notice"]
    # A caller modifying this transport must not mutate its archived input object.
    result["request.json"]["history"][0]["text"] = "changed transport"
    assert original == before


@pytest.mark.parametrize("missing", ["no_state", "null_state", "no_phase", "null_phase"])
def test_projection_never_fills_missing_or_null_phase(missing):
    original = material()
    event = original["runtime.json"][0]["events"][0]
    if missing == "no_state":
        event.pop("state")
    elif missing == "null_state":
        event["state"] = None
    elif missing == "no_phase":
        event["state"].pop("phase")
    else:
        event["state"]["phase"] = None
    result = project_single_image_material(original)
    projected = result["runtime.json"][0]["events"][0]
    if missing == "no_state":
        assert "state" not in projected
    else:
        assert projected["state"] == {
            "null_state": None, "no_phase": {}, "null_phase": {"phase": None}}[missing]


def test_phase_is_not_supplied_without_phase_prerequisite_and_dimension_does_not_choose_route():
    original = material()
    original["plan.json"]["scenarios"][0]["atomic_checks"][0]["required_phase"] = None
    original["request.json"]["rubric_specification"]["detailed_rubrics"]["rubrics"][0]["atoms"][0]["dimension"] = "LOGIC"
    result = project_single_image_material(original)
    assert "evidence_projection" in result
    assert all(event["state"] == {} for event in result["runtime.json"][0]["events"])


@pytest.mark.parametrize("event_index", [0, 2])
@pytest.mark.parametrize("include_phase", [False, True])
def test_actual_phase_and_pre_input_guards_have_identical_results(event_index, include_phase):
    original = material()
    projected = project_single_image_material(original)
    from app.services.scene_harness import AtomicCheck
    binding = AtomicCheck.model_validate(original["plan.json"]["scenarios"][0]["atomic_checks"][0])
    refs = [{"kind": "image", "event_index": event_index}]
    if include_phase:
        refs.append({"kind": "state", "event_index": event_index})
    results = []
    for data in (original, projected):
        row = data["runtime.json"][0]
        resolved = [(ref, row["events"][event_index]) for ref in refs]
        results.append((_required_phase_gap(resolved, binding, row),
                        _pre_input_window_gap(resolved, binding, row)))
    assert results[0] == results[1]


SCENE = ("plan.json", "scenarios", 0)
CHECK = SCENE + ("atomic_checks", 0)
ATOM = ("request.json", "rubric_specification", "detailed_rubrics", "rubrics", 0, "atoms", 0)
ROW = ("runtime.json", 0)


@pytest.mark.parametrize("path,value", [
    (("plan.json", "scenarios"), [{}, {}]),
    (SCENE + ("atomic_checks",), [{}, {}]),
    (ROW + ("id",), "another-capture"),
    (SCENE + ("depends_on",), ["setup"]),
    (ROW + ("depends_on",), ["setup"]),
    (CHECK + ("prerequisites",), [{"atom_id": "earlier", "case_id": "default"}]),
    (("plan.json", "insertions"), [{"code": "injected"}]),
    (("interventions.json",), [{"code": "injected"}]),
    (("request.json", "atomic_plugin"), {"active": True}),
    (SCENE + ("prepare_js",), "window.reset()"),
    (SCENE + ("missing_reason",), "Requires source review"),
    (ROW + ("preparation", "expression"), "window.reset()"),
    (ROW + ("preparation", "validated"), False),
    (ROW + ("plugin_preparation",), {"invoked": True}),
    (ROW + ("plugin_epoch_allocations",), [{"atom_id": "a"}]),
    (ROW + ("errors",), ["Game or adapter exception"]),
    (ROW + ("error_events",), [{"message": "Game or adapter exception"}]),
    (ROW + ("console_errors",), [{"text": "Game or adapter console failure"}]),
    (ROW + ("acquisition_failure",), {"state": {"title": "Implementation"}}),
    (ROW + ("events", 0, "read_errors"), {"phase": "not readable"}),
    (ROW + ("events", 0, "state"), ["unsupported state shape"]),
    (ATOM + ("template", "throughout"), True),
    (ATOM + ("template", "temporal_mode"), "duration"),
    (CHECK + ("navigation_deadline_ms",), 500),
    (CHECK + ("input_duration",), {"maximum_ms": 500}),
    (CHECK + ("action_response",), {"maximum_ms": 500}),
    (ATOM + ("contract", "evidence"), [{"kind": "image"}, {"kind": "state"}]),
    (ATOM + ("contract", "evidence"), [{"kind": "video"}]),
    (ATOM + ("contract", "evidence"), []),
    (ATOM + ("contract", "evidence", 0, "temporal_role"), "context"),
    (ATOM + ("contract", "evidence_any_of"), [[{"kind": "image"}]]),
    (CHECK + ("atom_id",), "unknown-atom"),
    (("runtime_value_pool",), {"encoding": "already_encoded"}),
    (("runtime_sample_tables",), {"encoding": "already_encoded"}),
])
def test_other_requests_keep_the_original_complete_material(path, value):
    original = material()
    target = original
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    before = deepcopy(original)
    assert project_single_image_material(original) is original
    assert original == before


@pytest.mark.parametrize("missing", ["throughout", "temporal_mode"])
def test_legacy_missing_temporal_metadata_keeps_full_material(missing):
    original = material()
    atom = original["request.json"]["rubric_specification"]["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["template"].pop(missing)
    assert project_single_image_material(original) is original


def test_words_do_not_override_frozen_temporal_metadata_for_projection():
    original = material()
    atom = original["request.json"]["rubric_specification"]["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["contract"]["expected"] = 'The title reads "The camera follows smoothly."'
    assert project_single_image_material(original)["evidence_projection"]["schema"] == "single-image-point-transport/v1"
    atom["template"]["throughout"] = True
    assert project_single_image_material(original) is original


def test_projection_is_idempotent_and_later_compaction_preserves_projected_observations():
    projected = project_single_image_material(material())
    assert project_single_image_material(projected) is projected
    compact = compact_judgment_material(projected)
    assert expand(compact) == projected["runtime.json"]
    assert compact["evidence_projection"] == projected["evidence_projection"]


@pytest.mark.parametrize("phase", ["judgment", "review", "build"])
def test_real_harness_applies_only_to_judgment_and_keeps_archives_and_attachment_aliases(tmp_path, monkeypatch, phase):
    original = material()
    (tmp_path / "source").mkdir()
    # Above the prompt limit but below the existing source-bundle limit: judgment
    # capacity must be measured against the same projection that will be sent.
    source = ("<!-- implementation-only -->\n" * 36_000 if phase == "judgment" else "<html>implementation</html>")
    (tmp_path / "source/index.html").write_text(source)
    (tmp_path / "screenshots").mkdir()
    images = [b"first-frame", b"first-frame", b"after-input-frame"]
    for index, image in enumerate(images):
        (tmp_path / f"screenshots/{index}.png").write_bytes(image)
    for filename in ("request.json", "plan.json", "runtime.json", "interventions.json"):
        (tmp_path / filename).write_text(json.dumps(original[filename]))
    before = {path.relative_to(tmp_path): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    sent = {}

    def offline_provider(work, prompt, name, model, timeout, attached_images):
        sent.update(material=read_material(prompt), images=[path.read_bytes() for path in attached_images],
                    prompt_length=len(prompt))
        return {"valid": True, "scenarios": []}

    monkeypatch.setattr("app.services.deepseek_judge.invoke_deepseek_json", offline_provider)
    asyncio.run(invoke_json(tmp_path, "Judge only the frozen check.", phase, "deepseek-api+offline", 60))
    actual = sent["material"]
    assert actual["request.json"] == original["request.json"]
    assert actual["plan.json"] == original["plan.json"]
    if phase == "judgment":
        assert "source_files" not in actual and "source_line_references" not in actual
        assert "source_projections" not in actual and "evidence_projection" in actual
        assert actual["source_inventory"]["files"]["index.html"]["source_text_supplied"] is False
        assert sent["prompt_length"] < 950_000
        assert sent["images"] == [images[0], images[2]]
        assert actual["screenshot_aliases"] == {"screenshots/1.png": "screenshots/0.png"}
        assert expand(actual) == project_single_image_material(original)["runtime.json"]
    else:
        assert "source_files" in actual and "evidence_projection" not in actual
        assert actual["runtime.json"] == original["runtime.json"]
    assert all((tmp_path / path).read_bytes() == value for path, value in before.items())
