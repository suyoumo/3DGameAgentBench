"""Archived timing bindings must agree with what was frozen during capture."""
from copy import deepcopy
import json

import pytest

from app.services.evidence_contract import file_sha256
from app.services.scene_harness import InvalidAttempt, Plan
from test_release_readiness import archived_release, _verify_fixture_run


@pytest.mark.parametrize("field", ["input_duration", "action_response"])
@pytest.mark.parametrize("defect", ["removed", "changed"])
def test_formal_reader_rejects_timing_binding_changed_after_capture(tmp_path, field, defect):
    document = archived_release(tmp_path)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    work = tmp_path / run["directory"]
    plan = json.loads((work / "plan.json").read_text())
    scenario = plan["scenarios"][0]
    if field == "input_duration":
        scenario["actions"] = [{"kind": "hold", "key": "j", "ms": 80}]
        frozen = {"action_index": 0, "maximum_ms": 150,
                  "contract_quote": "Release J within 150 ms."}
    else:
        frozen = {"action_index": 0, "input_edge_index": 0, "deadline_ms": 400,
                  "contract_quote": "Respond within 400 ms.",
                  "completion": {"path": "count", "value": 1}}
    scenario["atomic_checks"][0][field] = frozen
    parsed = Plan.model_validate(plan)
    runtime = json.loads((work / "runtime.json").read_text())
    runtime[0]["atomic_checks"] = [
        check.model_dump() for check in parsed.scenarios[0].atomic_checks]
    captured = runtime[0]["atomic_checks"][0]
    assert captured[field] == getattr(parsed.scenarios[0].atomic_checks[0], field).model_dump()
    if defect == "removed":
        captured.pop(field)
    elif field == "input_duration":
        captured[field]["maximum_ms"] = 200
    else:
        captured[field]["completion"]["path"] = "different_completion"

    # Rehash both artifacts: rejection must concern the frozen binding, rather
    # than merely detecting that an archived file no longer matches its manifest.
    for name, data in (("plan.json", parsed.model_dump()), ("runtime.json", runtime)):
        path = work / name
        path.write_text(json.dumps(data))
        run["files"][name] = file_sha256(path)
    with pytest.raises(InvalidAttempt, match="captured atom/case bindings changed"):
        _verify_fixture_run(tmp_path, document)


def test_unbound_historical_archive_keeps_its_shape_and_remains_readable(tmp_path):
    document = archived_release(tmp_path)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    work = tmp_path / run["directory"]
    before = {name: (work / name).read_bytes() for name in ("plan.json", "runtime.json")}
    plan = Plan.model_validate(json.loads(before["plan.json"]))
    checks = [check.model_dump() for scenario in plan.scenarios for check in scenario.atomic_checks]
    assert all("input_duration" not in check and "action_response" not in check for check in checks)
    original = deepcopy(document)
    assert _verify_fixture_run(tmp_path, document)["repeats"] == 2
    assert document == original
    assert before == {name: (work / name).read_bytes() for name in before}
