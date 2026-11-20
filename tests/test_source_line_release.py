"""Source line references retain raw identity through aggregation and release."""
from copy import deepcopy
import json

import pytest
from pydantic import ValidationError

from app.services.action_timing import ActionResponse, action_response_gap
from app.services.atomic_scene import _runtime_refs, aggregate_atomic
from app.services.evidence_contract import (
    attach_evidence_contracts,
    canonical_hash,
    file_sha256,
    validate_evidence_contract,
)
from app.services.release_artifacts import ArtifactError
from app.services.scene_harness import InvalidAttempt, Plan
from test_action_response_binding import SOURCE, fixture as response_fixture
from test_release_readiness import (
    _fixture_batches,
    _refresh_run_manifest,
    _replace_fixture_batches,
    _verify_fixture_run,
    archived_release,
)


def _save(path, value):
    path.write_text(json.dumps(value))


def _line_archive(tmp_path):
    """Adapt the existing two-provider formal fixture to source+runtime evidence."""
    document = archived_release(tmp_path)
    bundle = document["artifacts"]["checkpoints"][0]
    run = bundle["candidate"]
    work = tmp_path / run["directory"]
    spec_path = tmp_path / bundle["specification"]["path"]
    spec = json.loads(spec_path.read_text())
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["contract"]["evidence"].append({
        "kind": "source", "requirement": "Bind the observed count to the original publication.",
    })
    _save(spec_path, spec)
    bundle["specification"]["sha256"] = file_sha256(spec_path)
    (work / "source/index.html").write_text(
        "// Native count publication.\nwindow.__arena_state={count:1};\n// End of original file.\n")
    _save(work / "request.json", {"entry": "index.html"})
    source_hashes = {"index.html": file_sha256(work / "source/index.html")}
    source_ref = {
        "kind": "source", "path": "index.html", "sha256": source_hashes["index.html"],
        "line_start": 1, "line_end": 2,
    }
    batches = _fixture_batches(tmp_path, run)
    for raw in batches:
        raw["scenarios"][0]["checks"][0]["evidence_refs"].append(deepcopy(source_ref))
    before = deepcopy(batches)
    plan = Plan.model_validate_json((work / "plan.json").read_text())
    runtime = json.loads((work / "runtime.json").read_text())
    criteria = [{"id": parent["id"], "description": parent["text"], "weight": parent["weight"]}
                for parent in spec["input"]["rubrics"]]
    rows = aggregate_atomic(plan, batches[0], criteria, spec, runtime, work)
    assert batches == before
    _replace_fixture_batches(tmp_path, run, batches)
    # Every batch judges every case; the contract identity comes from these accepted calls.
    for diagnostic in rows[0]["diagnostics"]:
        diagnostic["repeat_judgments"] = [
            {**repeat, "judgment_completed": True, "accepted_attempt": 1} for repeat in run["repeats"]]
    metadata = attach_evidence_contracts(
        rows, work=work, harness_id="codex+gpt-test", spec_sha256=canonical_hash(spec),
        source_hashes=source_hashes, plan_path=work / "plan.json", runtime_path=work / "runtime.json")
    _save(work / "result.json", {"results": rows, "source_sha256": source_hashes, **metadata})
    _refresh_run_manifest(work, run)
    return document, run, work, source_ref


def test_line_reference_survives_aggregate_contract_and_formal_reader_without_rewriting_raw(tmp_path):
    document, run, work, source_ref = _line_archive(tmp_path)
    archived_before = {name: (work / name).read_bytes() for name in run["files"]}
    document_before = deepcopy(document)
    result = json.loads((work / "result.json").read_text())
    diagnostic = result["results"][0]["diagnostics"][0]
    expected = {"scenario_id": "shot", **source_ref}
    assert diagnostic["evidence_refs"][-1] == expected
    assert diagnostic["evidence_contract"]["evidence_refs"][-1] == expected
    validate_evidence_contract(diagnostic["evidence_contract"])
    original_replies = _fixture_batches(tmp_path, run)
    assert all(raw["scenarios"][0]["checks"][0]["evidence_refs"][-1] == source_ref
               for raw in original_replies)
    resolved = _runtime_refs([source_ref], {}, work)
    assert resolved[0][0] == source_ref
    assert resolved[0][1]["source_quote"] == (
        "// Native count publication.\nwindow.__arena_state={count:1};\n")
    assert _verify_fixture_run(tmp_path, document)["repeats"] == 2
    assert document == document_before
    assert archived_before == {name: (work / name).read_bytes() for name in archived_before}


@pytest.mark.parametrize("defect", ["bool_start", "zero_start", "reversed", "missing_end", "mixed_quote"])
def test_contract_validation_rejects_invalid_or_ambiguous_line_reference(tmp_path, defect):
    _, _, work, _ = _line_archive(tmp_path)
    contract = json.loads((work / "result.json").read_text())["results"][0]["diagnostics"][0]["evidence_contract"]
    ref = contract["evidence_refs"][-1]
    if defect == "bool_start":
        ref["line_start"] = True
    elif defect == "zero_start":
        ref["line_start"] = 0
    elif defect == "reversed":
        ref.update(line_start=2, line_end=1)
    elif defect == "missing_end":
        ref.pop("line_end")
    else:
        ref["quote"] = "window.__arena_state={count:1};"
    with pytest.raises(ValueError):
        validate_evidence_contract(contract)


def test_formal_reader_rejects_changed_source_bytes_against_original_manifest(tmp_path):
    document, _, work, _ = _line_archive(tmp_path)
    assert _verify_fixture_run(tmp_path, document)["repeats"] == 2
    with (work / "source/index.html").open("a") as source:
        source.write("// changed after archive\n")
    with pytest.raises(ArtifactError, match="hash|SHA256"):
        _verify_fixture_run(tmp_path, document)


def test_formal_reader_rejects_wrong_source_hash_even_with_rehashed_provider_and_result(tmp_path):
    document, run, work, _ = _line_archive(tmp_path)
    batches = _fixture_batches(tmp_path, run)
    for raw in batches:
        raw["scenarios"][0]["checks"][0]["evidence_refs"][-1]["sha256"] = "0" * 64
    _replace_fixture_batches(tmp_path, run, batches)
    result = json.loads((work / "result.json").read_text())
    diagnostic = result["results"][0]["diagnostics"][0]
    diagnostic["evidence_refs"][-1]["sha256"] = "0" * 64
    diagnostic["evidence_contract"]["evidence_refs"][-1]["sha256"] = "0" * 64
    _save(work / "result.json", result)
    _refresh_run_manifest(work, run)
    with pytest.raises(InvalidAttempt, match="sha256 differs"):
        _verify_fixture_run(tmp_path, document)


def test_formal_reader_requires_hash_bound_source_lookup_request(tmp_path):
    document, run, _, _ = _line_archive(tmp_path)
    run["files"].pop("request.json")
    with pytest.raises(ArtifactError, match="source lookup request not hash-bound"):
        _verify_fixture_run(tmp_path, document)


def test_rehashed_diagnostic_cannot_change_line_range_from_preserved_provider_reply(tmp_path):
    document, run, work, _ = _line_archive(tmp_path)
    result = json.loads((work / "result.json").read_text())
    diagnostic = result["results"][0]["diagnostics"][0]
    for refs in (diagnostic["evidence_refs"], diagnostic["evidence_contract"]["evidence_refs"]):
        refs[-1].update(line_start=3, line_end=3)
    _save(work / "result.json", result)
    _refresh_run_manifest(work, run)
    with pytest.raises(ArtifactError, match="published references differ from original judgment"):
        _verify_fixture_run(tmp_path, document)


def test_rehashed_provider_line_range_outside_file_is_rejected_before_publication(tmp_path):
    document, run, work, _ = _line_archive(tmp_path)
    batches = _fixture_batches(tmp_path, run)
    for raw in batches:
        raw["scenarios"][0]["checks"][0]["evidence_refs"][-1]["line_end"] = 4
    _replace_fixture_batches(tmp_path, run, batches)
    with pytest.raises(InvalidAttempt, match="line|range"):
        _verify_fixture_run(tmp_path, document)


def test_resolved_line_text_does_not_replace_pending_snapshot_frozen_quote(tmp_path):
    binding, atom, refs, runtime = response_fixture(
        later=((550, 552, "pending", 2), (700, 702, "pending", 3)), pending=True)
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text(SOURCE["quote"])
    _save(tmp_path / "request.json", {"entry": "index.html"})
    exact_ref = {**SOURCE, "sha256": file_sha256(tmp_path / "source/index.html")}
    binding_data = binding.model_dump()
    binding_data["pending_snapshot"]["monotonicity_source_refs"] = [deepcopy(exact_ref)]
    binding_data["pending_snapshot"]["snapshot_source_refs"] = [deepcopy(exact_ref)]
    binding = ActionResponse.model_validate(binding_data)
    refs[-1] = _runtime_refs([exact_ref], runtime, tmp_path)[0]
    assert action_response_gap(binding, atom, refs, runtime, "FAIL") is None
    line_ref = {key: value for key, value in exact_ref.items() if key != "quote"}
    line_ref.update(line_start=1, line_end=1)
    refs[-1] = _runtime_refs([line_ref], runtime, tmp_path)[0]
    assert refs[-1][1]["source_quote"] == exact_ref["quote"]
    assert "every frozen exact source" in action_response_gap(binding, atom, refs, runtime, "FAIL")


@pytest.mark.parametrize("field", ["monotonicity_source_refs", "snapshot_source_refs"])
def test_pending_snapshot_schema_does_not_accept_line_references_in_frozen_quote_fields(field):
    binding, _, _, _ = response_fixture(
        later=((550, 552, "pending", 2), (700, 702, "pending", 3)), pending=True)
    data = binding.model_dump()
    ref = data["pending_snapshot"][field][0]
    ref.pop("quote")
    ref.update(line_start=1, line_end=1)
    with pytest.raises(ValidationError):
        ActionResponse.model_validate(data)
