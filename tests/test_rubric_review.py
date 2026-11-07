import copy

import pytest

from app.services.rubric_design.coverage_review import (
    CoverageReview, fingerprint, validate_rubric_review, verify,
)


def specification():
    return {
        "input": {"checkpoint": 2, "task_prompt": "Reset scores. Play a chime.", "rubrics": [
            {"id": "P1", "text": "Reset scores", "weight": 1.0},
            {"id": "P2", "text": "Retain ambiguous detail", "weight": 1.0},
        ]},
        "detailed_rubrics": {"checkpoint": 2, "rubrics": [
            {"criterion_id": "P1", "atoms": [{"id": "A1"}]},
            {"criterion_id": "P2", "atoms": [{"id": "A2"}]},
        ]},
        "evaluation_scope": {"exclude_audio": True, "exclusions": [{
            "checkpoint": 2, "source_quote": "Play a chime.",
            "reason": "Audio is outside this evaluation.", "retained_quotes": [],
        }]},
    }


def review_and_spec():
    spec = specification()
    review = {
        "schema_version": "rubric-review/v1",
        "task_id": "T001",
        "checkpoint": 2,
        "specification_sha256": fingerprint(spec),
        "requirement_count": 3,
        "requirements": [
            {"requirement_id": "R1", "source_id": "prompt", "checkpoint": 2,
             "source_quote": "Reset scores.", "property": "score reset", "disposition": "covered",
             "rubric_ids": ["P1"], "atom_ids": ["A1"], "reason": "Explicitly mapped."},
            {"requirement_id": "R2", "source_id": "prompt", "checkpoint": 2,
             "source_quote": "Retain ambiguous detail", "property": "detail", "disposition": "unresolved",
             "rubric_ids": ["P2"], "atom_ids": ["A2"], "reason": "Trace links only; boundary is unresolved."},
            {"requirement_id": "R3", "source_id": "prompt", "checkpoint": 2,
             "source_quote": "Play a chime.", "property": "audio", "disposition": "out_of_scope",
             "rubric_ids": [], "atom_ids": [], "reason": "Audio is outside this evaluation."},
        ],
        "findings": [],
        "untested_branches": [],
        "source_coverage": [{"source_id": "prompt", "kind": "current_prompt", "checkpoint": 2,
                             "status": "reviewed", "sha256": "a" * 64}],
        "reviewer": "root",
        "reviewed_at": "2026-11-07",
        "review_sha256": "0" * 64,
    }
    parsed = CoverageReview.model_validate(review)
    review["review_sha256"] = fingerprint(parsed.model_dump(mode="json", exclude={"review_sha256"}))
    return review, spec


def test_valid_review_defaults_to_nonformal_and_unresolved_is_not_covered():
    review, spec = review_and_spec()
    assert "formal_ranking" not in review
    result = verify(review, spec)
    assert result.formal_ranking is False
    assert result.requirement_count == len(result.requirements) == 3
    assert [row.requirement_id for row in result.requirements if row.disposition == "covered"] == ["R1"]
    assert result.requirements[1].rubric_ids == ["P2"]


@pytest.mark.parametrize("defect", ["count", "requirement", "source", "rubric", "atom"])
def test_ids_and_requirement_count_are_unambiguous(defect):
    review, spec = review_and_spec()
    if defect == "count":
        review["requirement_count"] += 1
    elif defect == "requirement":
        review["requirements"].append(copy.deepcopy(review["requirements"][0]))
        review["requirement_count"] += 1
    elif defect == "source":
        review["source_coverage"].append(copy.deepcopy(review["source_coverage"][0]))
    else:
        key = "rubric_ids" if defect == "rubric" else "atom_ids"
        row = review["requirements"][0]
        row[key].append(row[key][0])
    with pytest.raises(ValueError):
        validate_rubric_review(review, spec)


@pytest.mark.parametrize("defect", ["no_parent", "no_atom", "unknown_parent", "unknown_atom", "wrong_parent"])
def test_covered_requires_valid_same_specification_mapping(defect):
    review, spec = review_and_spec()
    row = review["requirements"][0]
    if defect == "no_parent":
        row["rubric_ids"] = []
    elif defect == "no_atom":
        row["atom_ids"] = []
    elif defect == "unknown_parent":
        row["rubric_ids"] = ["unknown"]
    elif defect == "unknown_atom":
        row["atom_ids"] = ["unknown"]
    else:
        row["atom_ids"] = ["A2"]
    with pytest.raises(ValueError):
        validate_rubric_review(review, spec)


def test_legacy_specification_without_input_parents_uses_detailed_parent_ids():
    review, spec = review_and_spec()
    spec["input"].pop("rubrics")
    review["specification_sha256"] = fingerprint(spec)
    assert validate_rubric_review(review, spec).requirements[0].atom_ids == ["A1"]


def test_out_of_scope_requires_exact_frozen_exclusion_and_no_mapping():
    review, spec = review_and_spec()
    row = review["requirements"][2]
    row["rubric_ids"] = ["P1"]
    with pytest.raises(ValueError, match="cannot have scored mappings"):
        validate_rubric_review(review, spec)


@pytest.mark.parametrize("defect", ["quote", "reason", "covered", "unresolved"])
def test_scope_exclusion_cannot_be_invented_or_hidden_in_another_disposition(defect):
    review, spec = review_and_spec()
    row = review["requirements"][2]
    if defect == "quote":
        row["source_quote"] = "Different text"
    elif defect == "reason":
        row["reason"] = "Different reason"
    else:
        row.update(disposition=defect, rubric_ids=["P1"], atom_ids=["A1"])
    with pytest.raises(ValueError):
        validate_rubric_review(review, spec)


@pytest.mark.parametrize("kind", ["DUPLICATE", "ADDED_REQUIREMENT", "STRENGTHENED_REQUIREMENT", "WEAKENED_REQUIREMENT"])
def test_supported_finding_kinds(kind):
    review, spec = review_and_spec()
    review["findings"].append({
        "kind": kind, "requirement_ids": [] if kind == "ADDED_REQUIREMENT" else ["R1"],
        "rubric_ids": ["P1"], "atom_ids": ["A1"], "source_quote": "Reset scores.",
        "explanation": "Concrete semantic difference.", "counterexample": "A distinguishing example.",
    })
    assert validate_rubric_review(review, spec).findings[0].kind == kind


@pytest.mark.parametrize("kind", ["STRENGTHENED_REQUIREMENT", "WEAKENED_REQUIREMENT"])
@pytest.mark.parametrize("counterexample", [None, "", "   "])
def test_strength_changes_require_a_substantive_counterexample(kind, counterexample):
    review, spec = review_and_spec()
    review["findings"].append({
        "kind": kind, "requirement_ids": ["R1"], "rubric_ids": ["P1"], "atom_ids": ["A1"],
        "source_quote": "Reset scores.", "explanation": "Changed strength.", "counterexample": counterexample,
    })
    with pytest.raises(ValueError, match="counterexample"):
        validate_rubric_review(review, spec)


@pytest.mark.parametrize("status", ["partial", "missing"])
@pytest.mark.parametrize("reason", [None, "", "   "])
def test_incomplete_sources_need_a_substantive_reason(status, reason):
    review, spec = review_and_spec()
    review["source_coverage"][0].update(status=status, reason=reason)
    with pytest.raises(ValueError, match="reason"):
        validate_rubric_review(review, spec)


@pytest.mark.parametrize("status", ["partial", "missing"])
def test_incomplete_sources_remain_explicitly_reviewable(status):
    review, spec = review_and_spec()
    review["source_coverage"][0].update(status=status, reason="Earlier history was not supplied.", sha256=None)
    assert validate_rubric_review(review, spec).source_coverage[0].status == status


def test_untested_branch_must_follow_its_requirement_mapping():
    review, spec = review_and_spec()
    branch = {"requirement_id": "R1", "atom_id": "A1", "case_id": "C1", "model": None,
              "branch": "Repeat after an earlier reset.", "reason": "Not captured.", "source_id": "prompt"}
    review["untested_branches"].append(branch)
    assert validate_rubric_review(review, spec).untested_branches[0].case_id == "C1"
    branch["atom_id"] = "A2"
    with pytest.raises(ValueError, match="not mapped to its requirement"):
        validate_rubric_review(review, spec)


def test_normalized_fingerprint_and_self_hash_detect_tampering():
    review, spec = review_and_spec()
    assert fingerprint({"b": 1, "a": 2}) == fingerprint({"a": 2, "b": 1})
    review["requirements"][0]["property"] = "changed after review"
    with pytest.raises(ValueError, match="self-hash mismatch"):
        verify(review, spec)


def test_specification_hash_and_checkpoint_bind_review_to_exact_specification():
    review, spec = review_and_spec()
    spec["input"]["task_prompt"] += " New requirement."
    with pytest.raises(ValueError, match="frozen specification hash"):
        validate_rubric_review(review, spec)
    review["specification_sha256"] = fingerprint(spec)
    spec["input"]["checkpoint"] = 3
    review["specification_sha256"] = fingerprint(spec)
    with pytest.raises(ValueError, match="checkpoint differs"):
        validate_rubric_review(review, spec)


def test_strict_models_reject_unknown_fields():
    review, _ = review_and_spec()
    review["unexpected"] = True
    with pytest.raises(ValueError):
        CoverageReview.model_validate(review)


def test_empty_self_hashed_review_cannot_certify_a_nonempty_specification():
    review, spec = review_and_spec()
    review["requirement_count"] = 0
    review["requirements"] = []
    review["source_coverage"] = []
    with pytest.raises(ValueError):
        validate_rubric_review(review, spec)


def test_omitted_specification_atoms_are_not_hidden_by_a_smaller_ledger():
    review, spec = review_and_spec()
    review["requirements"] = [row for row in review["requirements"] if row["requirement_id"] != "R2"]
    review["requirement_count"] = len(review["requirements"])
    with pytest.raises(ValueError, match="omits specification atoms"):
        validate_rubric_review(review, spec)
