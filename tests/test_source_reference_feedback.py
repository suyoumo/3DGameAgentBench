"""A repair must locate the bad original reference without rewriting evidence."""
from copy import deepcopy

import pytest

from app.services.atomic_scene import aggregate_atomic
from app.services.scene_harness import InvalidAttempt
from test_atomic_scene import criteria, missing_feature_case


@pytest.mark.parametrize("defect,category", [
    ("quote", "quote is not an exact contiguous excerpt"),
    ("hash", "sha256 differs"),
    ("path", "path was not supplied"),
    ("shape", "requires original snapshot, path, hash and exact quote"),
    ("empty", "empty or invalid fields"),
])
def test_bad_source_reference_reports_its_location_and_actual_defect(tmp_path, defect, category):
    spec, plan, judgment, runtime = missing_feature_case(tmp_path)
    check = judgment["scenarios"][0]["checks"][0]
    bad = deepcopy(check["evidence_refs"][0])
    check["evidence_refs"].append(bad)
    if defect == "quote":
        bad["quote"] += " invented closing brace }"
    elif defect == "hash":
        bad["sha256"] = "0" * 64
    elif defect == "path":
        bad["path"] = "../outside.html"
    elif defect == "shape":
        bad["line"] = 1
    else:
        bad["quote"] = ""
    before = deepcopy(judgment)
    with pytest.raises(InvalidAttempt) as caught:
        aggregate_atomic(plan, judgment, criteria(spec), spec, runtime, tmp_path)
    message = str(caught.value)
    assert f"shot/{check['atom_id']}/{check['case_id']}" in message
    assert "evidence_refs[1]" in message
    assert category in message
    if defect in {"quote", "hash", "path"}:
        assert bad["path"] in message
    assert judgment == before


def test_valid_source_reference_preserves_the_original_judgment(tmp_path):
    spec, plan, judgment, runtime = missing_feature_case(tmp_path)
    before = deepcopy(judgment)
    result = aggregate_atomic(plan, judgment, criteria(spec), spec, runtime, tmp_path)
    assert result[0]["diagnostics"][0]["status"] == "FAIL"
    assert judgment == before
