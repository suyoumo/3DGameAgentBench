"""Formal release binds sample references to each original judge invocation."""
import json

import pytest

from app.services.evidence_contract import canonical_hash, file_sha256
from app.services.release_artifacts import ArtifactError
from app.services.scene_harness import MODEL_DATA_NOTE
from test_release_readiness import (
    _change_fixture_invocation, _fixture_batches, _replace_fixture_batches, _set_fixture_binding,
    _verify_fixture_run, archived_release,
)


def material(omitted, *, count=5, sid="shot"):
    key = "$arena_observation_blocks"
    return {
        "request.json": {},
        "runtime.json": [{"id": sid, "samples": {key: 0}}],
        "runtime_observation_blocks": {
            "encoding": "literal_numeric_rows_with_fixed_fields_v2", "reference_key": key,
            "tables": [{"row_count": count, "blocks": [{
                "rows_inclusive": [0, count - 1], "field_order": [["stage"], ["state", "count"], ["t_ms"]],
                "fixed": {"stage": "sample", "state": {"count": 1}}, "columns": [["t_ms"]],
                "rows": [{"row_index": i, "values": [i * 50]} for i in range(count) if i != omitted],
            }]}],
        },
        "judgment_sample_thinning": {
            "schema": "deterministic-sample-thinning/v1", "scenario_id": sid,
            "original_sample_count": count, "supplied_sample_count": count - 1,
            "omitted_sample_ranges": [[omitted, omitted]],
        },
    }


def prompt(value):
    # Retry feedback can quote a previous marker and material. It is not this repeat's data.
    prefix = "Previous response cited:" + MODEL_DATA_NOTE + '{"request.json":{}}\nRetry.'
    return prefix + MODEL_DATA_NOTE + json.dumps(value, separators=(",", ":"))


@pytest.fixture
def repeats(tmp_path):
    document = archived_release(tmp_path, cases=["standing", "moving"])
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    work = tmp_path / run["directory"]
    runtime_path = work / "runtime.json"
    runtime = json.loads(runtime_path.read_bytes())
    runtime[0]["samples"] = [{"stage": "sample", "state": {"count": 1}, "t_ms": i * 50} for i in range(5)]
    runtime_path.write_text(json.dumps(runtime))
    batches = _fixture_batches(tmp_path, run)
    for index, raw in enumerate(batches, 1):
        raw["scenarios"][0]["checks"][1]["evidence_refs"] = [{"kind": "state", "sample_index": index}]
    result_path = work / "result.json"
    result = json.loads(result_path.read_bytes())
    diagnostics = result["results"][0]["diagnostics"]
    diagnostic = diagnostics[1]
    first_refs = batches[0]["scenarios"][0]["checks"][1]["evidence_refs"]
    diagnostic["evidence_refs"] = diagnostic["evidence_contract"]["evidence_refs"] = first_refs
    result["runtime_sha256"] = file_sha256(runtime_path)
    for item in diagnostics:
        item["evidence_contract"]["runtime_sha256"] = result["runtime_sha256"]
    result_path.write_text(json.dumps(result))
    _replace_fixture_batches(tmp_path, run, batches)
    return document, run


def test_release_checks_each_repeat_against_its_own_visible_rows(tmp_path, repeats):
    document, run = repeats
    assert _verify_fixture_run(tmp_path, document)["repeats"] == 2  # Plain legacy prompts.
    for index, omitted in enumerate((2, 1)):
        _change_fixture_invocation(tmp_path, run, index, prompt=prompt(material(omitted)))
    assert _verify_fixture_run(tmp_path, document)["repeats"] == 2
    # Both references exist in runtime and in the first prompt; the second no longer shows sample 2.
    for index, omitted in enumerate((3, 2)):
        _change_fixture_invocation(tmp_path, run, index, prompt=prompt(material(omitted)))
    with pytest.raises(ArtifactError, match=run["repeats"][1]["process"]):
        _verify_fixture_run(tmp_path, document)


@pytest.mark.parametrize("temporal_source,case", [("atom", "case-1"), ("binding", "case-2")])
def test_release_rejects_sparse_repeat_for_frozen_timing_contract(tmp_path, repeats, temporal_source, case):
    document, run = repeats
    work = tmp_path / run["directory"]
    spec_ref = document["artifacts"]["checkpoints"][0]["specification"]
    spec_path = tmp_path / spec_ref["path"]
    value = material(3)  # Neither check cites the omitted row.
    value["request.json"]["rubric_specification"] = json.loads(spec_path.read_bytes())
    value["plan.json"] = json.loads((work / "plan.json").read_bytes())
    if temporal_source == "binding":
        _set_fixture_binding(tmp_path, run, trigger_phase="navigation", navigation_deadline_ms=200)
    else:
        spec = json.loads(spec_path.read_bytes())
        spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["template"]["temporal_mode"] = "duration"
        spec_path.write_text(json.dumps(spec))
        spec_ref["sha256"] = file_sha256(spec_path)
        result_path = work / "result.json"
        result = json.loads(result_path.read_bytes())
        result["spec_sha256"] = canonical_hash(spec)
        batches = _fixture_batches(tmp_path, run)
        for raw in batches:
            for check in raw["scenarios"][0]["checks"]:
                check["temporal_evidence"] = {"basis": "sampled_state", "reasoning": "Timed native state observations."}
                check["evidence_refs"].append({"kind": "state", "sample_index": 0})
        for diagnostic, check in zip(result["results"][0]["diagnostics"],
                                     batches[0]["scenarios"][0]["checks"], strict=True):
            diagnostic["evidence_contract"]["spec_sha256"] = result["spec_sha256"]
            diagnostic["evidence_refs"] = diagnostic["evidence_contract"]["evidence_refs"] = check["evidence_refs"]
        result_path.write_text(json.dumps(result))
        _replace_fixture_batches(tmp_path, run, batches)
    assert _verify_fixture_run(tmp_path, document)["repeats"] == 2
    # The prompt still describes a point check. Only the frozen spec/plan reveals the timing obligation.
    _change_fixture_invocation(tmp_path, run, 1, prompt=prompt(value))
    with pytest.raises(ArtifactError, match=rf"{run['repeats'][1]['process']}.*{case}.*sparse samples"):
        _verify_fixture_run(tmp_path, document)


@pytest.mark.parametrize("defect", ["false_ranges", "hidden_disclosure", "scenario", "count"])
def test_release_refuses_invalid_second_vote_with_valid_provenance(tmp_path, repeats, defect):
    document, run = repeats
    second = material(1, count=6 if defect == "count" else 5, sid="another" if defect == "scenario" else "shot")
    if defect == "false_ranges":
        # The declaration still claims row 2 was sent, but the table actually sent row 1.
        second["runtime_observation_blocks"]["tables"][0]["blocks"][0]["rows"][1] = {"row_index": 1, "values": [50]}
    elif defect == "hidden_disclosure":
        del second["judgment_sample_thinning"]
    _change_fixture_invocation(tmp_path, run, 1, prompt=prompt(second))
    with pytest.raises(ArtifactError, match=run["repeats"][1]["process"]):
        _verify_fixture_run(tmp_path, document)


def test_release_uses_top_level_material_even_with_attached_images(tmp_path):
    document = archived_release(tmp_path, visual=True)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    value = {"request.json": {}, "source_files": {"example.json": json.dumps(material(1))},
             "screenshot_files": ["screenshots/action.png"]}
    _change_fixture_invocation(tmp_path, run, 1, prompt=prompt(value))
    assert _verify_fixture_run(tmp_path, document)["repeats"] == 2
