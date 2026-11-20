import copy

import pytest

from app.services.rubric_specification import effective_weight, specification_hash, validate_rubric_specification
from test_rubric_decomposition import request_data, response_data, review_data


def specification():
    return {"module": "rubric_decomposition", "version": "2.0.0", "status": "SPECIFICATION_ONLY",
            "harness": "codex+gpt-6-astra", "attempt": 1, "prompt_sha256": "a" * 64,
            "review_prompt_sha256": "b" * 64, "input": request_data(),
            "detailed_rubrics": response_data(), "semantic_review": review_data()}


def parent_criteria(spec):
    return [{"id": r["id"], "description": r["text"], "weight": r["weight"] or 1}
            for r in spec["input"]["rubrics"]]


def test_frozen_spec_preserves_input_and_detaches_from_caller():
    spec = specification()
    saved = validate_rubric_specification(spec, parent_criteria(spec), prompt=spec["input"]["task_prompt"])
    assert saved == spec
    original_hash = specification_hash(saved)
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["expected"] = "changed"
    assert specification_hash(saved) == original_hash
    assert specification_hash(spec) != original_hash


def test_frozen_audio_specification_preserves_source_label_and_contract():
    spec = specification()
    text = "左键开火时播放实际枪声。"
    spec["input"]["task_prompt"] = "本轮新增：" + text
    spec["input"]["rubrics"][0]["text"] = text
    row = spec["detailed_rubrics"]["rubrics"][0]
    row["original_text"] = text
    row["requirements"][0].update(source_quote=text, observable="实际枪声输出")
    atom = row["atoms"][0]
    atom["dimension"] = "AUDIO"
    atom["template"].update(property="枪声", observable="实际枪声输出", numeric_mode=None)
    atom["source_refs"][0].update(quote=text, supports="开火时实际输出枪声")
    atom["contract"].update(
        target={"description": "本次开火的声音输出", "identity_rule": "与本次原生开火输入及声源绑定。"},
        expected="本次原生开火实际输出可听枪声。",
        evidence=[{"kind": "audio", "requirement": "实际输出原音频；截图、节点和音量变量不能替代听音。"},
                  {"kind": "event", "requirement": "与音频片段绑定的原生开火输入和声源。"}],
        observation={"start": "原生开火输入", "end": "本次声音输出结束", "clock": None, "sampling": None},
        tolerance={"value": None, "basis": "原文要求实际声音输出。"})
    frozen = validate_rubric_specification(spec, parent_criteria(spec), prompt=spec["input"]["task_prompt"])
    assert frozen == spec
    assert frozen["detailed_rubrics"]["rubrics"][0]["atoms"][0]["dimension"] == "AUDIO"


@pytest.mark.parametrize("field,value", [("description", "different criterion"), ("weight", 1), ("id", "other")])
def test_rejects_specification_from_different_scoring_input(field, value):
    spec = specification()
    criteria = parent_criteria(spec)
    criteria[0][field] = value
    with pytest.raises(ValueError):
        validate_rubric_specification(spec, criteria)
    with pytest.raises(ValueError, match="prompt"):
        validate_rubric_specification(spec, prompt="another checkpoint")


def test_null_weight_uses_existing_default_without_rewriting_original():
    spec = specification()
    spec["input"]["rubrics"][0]["weight"] = None
    spec["detailed_rubrics"]["rubrics"][0]["weight"] = None
    saved = validate_rubric_specification(spec, parent_criteria(spec))
    assert saved["input"]["rubrics"][0]["weight"] is None


@pytest.mark.parametrize("weight", [True, False])
def test_effective_weight_rejects_booleans(weight):
    with pytest.raises(ValueError, match="boolean"):
        effective_weight(weight)


@pytest.mark.parametrize("location", ["criteria", "input", "detailed_rubrics"])
def test_scored_weights_cannot_coerce_true_to_the_numeric_default(location):
    spec = specification()
    spec["input"]["rubrics"][0]["weight"] = 1
    spec["detailed_rubrics"]["rubrics"][0]["weight"] = 1
    criteria = parent_criteria(spec)
    row = criteria[0] if location == "criteria" else spec[location]["rubrics"][0]
    row["weight"] = True
    with pytest.raises(ValueError, match="boolean"):
        validate_rubric_specification(spec, criteria)


def test_unresolved_original_is_retained_but_review_rejection_is_not_admitted():
    spec = specification()
    row = spec["detailed_rubrics"]["rubrics"][0]
    row["requirements"], row["atoms"] = [], []
    row["unresolved"] = [{"source_quote": row["original_text"], "reason": "Source conflict"}]
    assert validate_rubric_specification(spec)["detailed_rubrics"]["rubrics"][0]["unresolved"]
    rejected = copy.deepcopy(spec)
    rejected["semantic_review"]["rubrics"][0]["issues"] = [{
        "kind": "OMITTED_REQUIREMENT", "atom_ids": [], "source_quote": row["original_text"],
        "explanation": "Requirement omitted", "counterexample": "The requested shot is not checked"}]
    with pytest.raises(ValueError, match="rejections"):
        validate_rubric_specification(rejected)


@pytest.mark.parametrize("change", ["omit_unpublished", "extra", "unpublished_text", "unpublished_weight"])
def test_partial_specification_keeps_exact_original_denominator(change):
    spec = specification()
    spec["input"]["rubrics"].append({"id": "r2", "text": "尚未发布的父项。", "weight": 5})
    criteria = parent_criteria(spec)
    if change == "omit_unpublished":
        criteria.pop()
    elif change == "extra":
        criteria.append({"id": "r3", "description": "额外父项。", "weight": 1})
    elif change == "unpublished_text":
        criteria[-1]["description"] = "改写父项。"
    else:
        criteria[-1]["weight"] = 1
    with pytest.raises(ValueError):
        validate_rubric_specification(spec, criteria)


def test_partial_specification_accepts_all_original_parents_without_requiring_all_published():
    spec = specification()
    spec["input"]["rubrics"].append({"id": "r2", "text": "尚未发布的父项。", "weight": 5})
    assert validate_rubric_specification(spec, parent_criteria(spec)) == spec


@pytest.mark.parametrize("change", ["checkpoint", "duplicate_review", "duplicate_breakdown"])
def test_partial_specification_rejects_changed_checkpoint_and_duplicate_parents(change):
    spec = specification()
    spec["input"]["rubrics"].append({"id": "r2", "text": "尚未发布的父项。", "weight": 5})
    if change == "checkpoint":
        spec["detailed_rubrics"]["checkpoint"] += 1
    elif change == "duplicate_review":
        spec["semantic_review"]["rubrics"].append(copy.deepcopy(spec["semantic_review"]["rubrics"][0]))
    else:
        row = spec["detailed_rubrics"]["rubrics"][0]
        row["requirements"], row["atoms"] = [], []
        row["unresolved"] = [{"source_quote": row["original_text"], "reason": "Source conflict"}]
        spec["detailed_rubrics"]["rubrics"].append(copy.deepcopy(row))
    with pytest.raises(ValueError):
        validate_rubric_specification(spec, parent_criteria(spec))


def reference_specification():
    spec = specification()
    spec["input"]["reference_rubrics"] = [
        {"id": "shared", "text": "Shared definition retained without scoring.", "weight": 7}]
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["source_refs"].append({
        "kind": "rubric", "checkpoint": 2, "criterion_id": "shared",
        "quote": "Shared definition", "purpose": "definition", "supports": "Shared source context"})
    return spec


def test_reference_context_preserves_source_weight_and_complete_scored_denominator():
    spec = reference_specification()
    spec["input"]["rubrics"].append({"id": "unpublished", "text": "Unpublished scored parent.", "weight": 5})
    criteria = parent_criteria(spec)
    assert validate_rubric_specification(spec, criteria) == spec
    assert sum(row["weight"] for row in criteria) == 8
    with pytest.raises(ValueError, match="exactly the original parent"):
        validate_rubric_specification(spec, criteria[:-1])
    with pytest.raises(ValueError, match="exactly the original parent"):
        validate_rubric_specification(spec, [
            *criteria, {"id": "shared", "description": "Shared definition retained without scoring.", "weight": 7}])


@pytest.mark.parametrize("change,error", [
    ("unknown_reference", "source quote not found"),
    ("changed_quote", "source quote not found"),
    ("requirement", "only the current parent"),
    ("duplicate_id", "rubric IDs must be unique"),
    ("scored_id", "rubric IDs must be unique"),
    ("published_reference", "unsupplied rubric"),
])
def test_reference_context_cannot_change_source_or_scoring_authority(change, error):
    spec = reference_specification()
    ref = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["source_refs"][-1]
    if change == "unknown_reference":
        ref["criterion_id"] = "absent"
    elif change == "changed_quote":
        ref["quote"] = "Invented definition"
    elif change == "requirement":
        ref["purpose"] = "requirement"
    elif change == "duplicate_id":
        spec["input"]["reference_rubrics"] *= 2
    elif change == "scored_id":
        spec["input"]["reference_rubrics"][0]["id"] = "r1"
    else:
        spec["detailed_rubrics"]["rubrics"].append({
            "criterion_id": "shared", "original_text": spec["input"]["reference_rubrics"][0]["text"],
            "weight": 7, "requirements": [], "atoms": [],
            "unresolved": [{"source_quote": "Shared definition", "reason": "Must not become scored"}]})
    with pytest.raises(ValueError, match=error):
        validate_rubric_specification(spec)


def test_reference_context_round_trip_does_not_change_legacy_request_shape():
    from app.services.rubric_decomposition.schema import DecompositionRequest

    legacy = request_data()
    legacy["history"] = [{"checkpoint": 1, "task_prompt": "Prior context", "rubrics": []}]
    assert DecompositionRequest.model_validate(legacy).model_dump(mode="json") == legacy
    request = reference_specification()["input"]
    assert DecompositionRequest.model_validate(request).model_dump(mode="json") == request
