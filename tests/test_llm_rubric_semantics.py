"""Structured semantic metadata and evidence routing; no model execution."""
import asyncio
from copy import deepcopy
import json

import pytest

from app.services.atomic_scene import _evidence_gap
from app.services.rubric_decomposition.schema import AtomicRubric, DetailedRubrics
from app.services.rubric_design.direct_authoring import author_atomic_rubrics
from app.services.rubric_specification import specification_hash, validate_rubric_specification
from scripts.plan_evaluation import plan_specification, verified_plan_rows
from test_direct_rubric_authoring import draft, request, worker
from test_rubric_decomposition import response_data
from test_rubric_specification import specification


def atom(expected="界面显示音频关闭", kinds=("image",), claim_type="visual_appearance"):
    value = {"id": "T001.cp1.C1.a1", "dimension": "LOGIC",
             "template": {"numeric_mode": None, "temporal_mode": None, "throughout": False},
             "source_refs": [{"quote": expected}],
             "contract": {"expected": expected, "conditions": ["页面已加载"],
                          "input_or_trigger": "观察画面",
                          "evidence": [{"kind": kind} for kind in kinds]}}
    if claim_type is not None:
        value["claim_type"] = claim_type
    return value


def spec(value):
    return {"detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "atoms": [value]}]}}


@pytest.mark.parametrize("expected", [
    "界面显示音频关闭", 'The UI label reads "audio off".',
    "所有标签显示坐标 (1, 2)，整个画面内可见", "The title shows every player's position.",
])
def test_wording_cannot_change_rendered_text_route_or_add_risks(expected):
    value = atom(expected)
    before = deepcopy(value)
    document = spec(value)
    plan = plan_specification(document, "s")
    row = plan["atoms"][0]
    assert row["route"] == "native_visual"
    assert row["claim_type"] == "visual_appearance"
    assert row["risks"] == []
    assert row["errors"] == []
    assert plan["ready_for_evaluation"] is True
    verified = verified_plan_rows(document, plan)[value["id"]]
    assert verified["route"] == row["route"]
    assert verified["selected_evidence"] == ["image"]
    assert verified["risks"] == []
    assert value == before


@pytest.mark.parametrize("expected,kinds,route", [
    ("UI显示音频关闭", ("image",), "native_visual"),
    ("玩家坐标改变", ("source", "image", "state"), "runtime_state"),
    ("源码定义坐标常量", ("source",), "static_source"),
])
def test_missing_legacy_classification_is_warning_only_and_is_not_inferred(expected, kinds, route):
    value = atom(expected, kinds, claim_type=None)
    before = deepcopy(value)
    plan = plan_specification(spec(value), "s")
    row = plan["atoms"][0]
    assert row["claim_type"] == "declared_evidence"
    assert row["route"] == route
    assert "claim_type_unspecified" in row["warnings"]
    assert row["errors"] == []
    assert plan["ready_for_evaluation"] is True
    assert value == before


@pytest.mark.parametrize("kind,claim_type", [
    ("audio", "audio_behavior"), ("geometry", "exact_geometry"), ("video", "visual_appearance"),
])
def test_real_unsupported_evidence_is_not_waived_by_claim_metadata(kind, claim_type):
    value = atom("原始合同要求相应证据", (kind,), claim_type)
    plan = plan_specification(spec(value), "s")
    row = plan["atoms"][0]
    assert row["route"] == "runtime_unsupported"
    assert row["selected_evidence"] == [kind]
    assert plan["ready_for_evaluation"] is False


@pytest.mark.parametrize("claim_type", [
    "runtime_behavior", "visual_appearance", "quantitative_runtime", "audio_behavior", "exact_geometry",
])
def test_explicit_nonstatic_claim_cannot_receive_source_only_pass(claim_type):
    value = atom("The reviewed claim requires an actual observation.", ("source",), claim_type)
    plan = plan_specification(spec(value), "s")
    assert plan["atoms"][0]["route"] == "static_source"
    assert "semantic_evidence_mismatch" in plan["atoms"][0]["errors"]
    assert plan["ready_for_evaluation"] is False
    ref = {"kind": "source", "path": "index.html", "sha256": "a" * 64, "quote": "const x = 1;"}
    assert _evidence_gap(value, [(ref, {"stage": "source"})], "PASS") is not None


def test_static_source_count_may_use_numeric_metadata_without_becoming_runtime():
    value = atom("源码定义 3 个入口函数", ("source",), "static_fact")
    value["template"]["numeric_mode"] = "absolute"
    plan = plan_specification(spec(value), "s")
    row = plan["atoms"][0]
    assert row["route"] == "static_source"
    assert row["errors"] == []
    assert row["risks"] == ["quantitative_measurement"]
    assert plan["ready_for_evaluation"] is True
    ref = {"kind": "source", "path": "index.html", "sha256": "a" * 64,
           "quote": "function a(){} function b(){} function c(){}"}
    assert _evidence_gap(value, [(ref, {"stage": "source"})], "PASS") is None


@pytest.mark.parametrize("temporal_mode,throughout", [
    ("interval", False), ("duration", False), ("duration", True), (None, True),
])
@pytest.mark.parametrize("kind", ["source", "code"])
def test_explicit_static_timing_implementation_does_not_require_runtime(
        temporal_mode, throughout, kind):
    value = atom("源码保留每15秒触发、持续3秒的阵风调度实现，不要求实际触发。", (kind,), "static_fact")
    value["template"].update(temporal_mode=temporal_mode, throughout=throughout)
    before = deepcopy(value)
    planned = plan_specification(spec(value), "s")
    assert planned["ready_for_evaluation"] is True
    assert planned["atoms"][0]["route"] == "static_source"
    assert planned["atoms"][0]["errors"] == []
    ref = {"kind": "source", "path": "index.html", "sha256": "a" * 64,
           "quote": "return elapsed >= 15 && ((elapsed - 15) % 15) < 3;"}
    assert _evidence_gap(value, [(ref, {"stage": "source"})], "PASS") is None
    assert _evidence_gap(value, [], "PASS") == "Static source contract requires verified original source references."
    assert value == before


@pytest.mark.parametrize("claim_type", [
    None, "runtime_behavior", "visual_appearance", "quantitative_runtime",
    "exact_geometry", "audio_behavior",
])
@pytest.mark.parametrize("temporal_mode,throughout", [
    ("interval", False), ("duration", True), (None, True),
])
def test_temporal_source_exception_does_not_apply_to_legacy_or_runtime_claims(
        claim_type, temporal_mode, throughout):
    value = atom("原始义务保持不变。", ("source",), claim_type)
    value["template"].update(temporal_mode=temporal_mode, throughout=throughout)
    planned = plan_specification(spec(value), "s")
    assert "semantic_evidence_mismatch" in planned["atoms"][0]["errors"]
    assert planned["ready_for_evaluation"] is False
    ref = {"kind": "source", "path": "index.html", "sha256": "a" * 64, "quote": "const dt = 3;"}
    assert _evidence_gap(value, [(ref, {"stage": "source"})], "PASS") is not None


@pytest.mark.parametrize("runtime_kind", ["state", "image", "audio"])
def test_static_claim_with_mixed_evidence_keeps_runtime_obligations(runtime_kind):
    value = atom("保留原合同声明的全部证据。", ("source", runtime_kind), "static_fact")
    value["template"].update(temporal_mode="duration", throughout=True)
    ref = {"kind": "source", "path": "index.html", "sha256": "a" * 64, "quote": "const duration = 3;"}
    assert _evidence_gap(value, [(ref, {"stage": "source"})], "PASS") is not None


def test_reviewed_alternative_rechecks_semantics_and_preserves_common_source():
    value = atom("Observed state after input", ("source",), "runtime_behavior")
    value["contract"]["evidence_any_of"] = [[{"kind": "source"}], [{"kind": "state"}]]
    document = spec(value)
    plan = plan_specification(document, "s")
    assert "semantic_evidence_mismatch" in plan["atoms"][0]["errors"]
    plan["atoms"][0].update(route="runtime_state", selected_evidence_route=1,
                            selected_evidence=["source", "state"],
                            static_code_required=False, errors=[],
                            reviewed_by="reviewer", override_reason="Use the native state branch")
    verified = verified_plan_rows(document, plan)[value["id"]]
    assert verified["route"] == "runtime_state"
    assert verified["selected_evidence"] == ["source", "state"]
    assert verified["static_code_required"] is True
    assert verified["errors"] == []
    plan["atoms"][0].update(route="static_source", selected_evidence_route=0,
                            selected_evidence=["source"], errors=[])
    assert "semantic_evidence_mismatch" in verified_plan_rows(document, plan)[value["id"]]["errors"]


@pytest.mark.parametrize("claim_type", [
    "static_fact", "runtime_behavior", "visual_appearance", "quantitative_runtime",
    "exact_geometry", "audio_behavior",
])
def test_schema_round_trip_preserves_explicit_classification(claim_type):
    value = deepcopy(response_data()["rubrics"][0]["atoms"][0])
    value["claim_type"] = claim_type
    assert AtomicRubric.model_validate(value).model_dump(mode="json")["claim_type"] == claim_type


@pytest.mark.parametrize("claim_type", ["declared_evidence", "guess_from_text", 1])
def test_schema_rejects_nonsemantic_or_unknown_classification_values(claim_type):
    value = deepcopy(response_data()["rubrics"][0]["atoms"][0])
    value["claim_type"] = claim_type
    with pytest.raises(ValueError):
        AtomicRubric.model_validate(value)


def test_legacy_schema_and_specification_hashes_do_not_gain_a_default_classification():
    old = specification()
    before = deepcopy(old)
    digest = specification_hash(old)
    parsed = DetailedRubrics.model_validate(old["detailed_rubrics"]).model_dump(mode="json")
    assert parsed == old["detailed_rubrics"]
    saved = validate_rubric_specification(old)
    assert saved == before
    assert specification_hash(saved) == digest
    assert "claim_type" not in saved["detailed_rubrics"]["rubrics"][0]["atoms"][0]


def test_authoring_export_retains_classification_in_specification_and_fingerprint(tmp_path):
    candidate = draft()
    for parent in candidate["detailed_rubrics"]["rubrics"]:
        for value in parent["atoms"]:
            value["claim_type"] = "runtime_behavior"
    artifact = asyncio.run(author_atomic_rubrics(
        request(), tmp_path / "run", task_id="T001", model_call=worker(candidate), max_attempts=1))
    saved = json.loads((tmp_path / "run/detailed_rubrics.json").read_text())
    assert saved["detailed_rubrics"] == candidate["detailed_rubrics"]
    assert validate_rubric_specification(saved) == saved
    assert artifact["specification_sha256"] == specification_hash(saved)
    changed = deepcopy(saved)
    changed["detailed_rubrics"]["rubrics"][0]["atoms"][0]["claim_type"] = "quantitative_runtime"
    assert specification_hash(changed) != specification_hash(saved)
