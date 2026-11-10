import asyncio
import json

import pytest

from app.services.evidence_contract import (
    CONTRACT_VERSION,
    attach_evidence_contracts,
    validate_evidence_contract,
)
from app.services.scoring import JudgeUnmeasurable, score_run


def result(status="PASS"):
    diagnostic = {
        "id": "C1.a1/default", "criterion_id": "C1", "atom_id": "C1.a1", "case_id": "default",
        "status": status, "dimension": "LOGIC", "unknown_reason": None,
        "reasoning": "observed", "contract": {"evidence": [{"kind": "state"}]},
        "evidence_refs": [{"kind": "state", "event_index": 1}] if status in {"PASS", "FAIL"} else [],
    }
    if status == "UNKNOWN":
        diagnostic["unknown_reason"] = "insufficient_evidence"
    return {"criterion_id": "C1", "passed": status == "PASS",
            "evidence_type": "scene_harness" if status in {"PASS", "FAIL"} else "undiscover",
            "failure_category": "none" if status == "PASS" else "incomplete",
            "judge_reasoning": "observed", "scene_status": status, "diagnostics": [diagnostic]}


def attach(tmp_path, row=None):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    (work / "plan.json").write_text("{}")
    (work / "runtime.json").write_text("[]")
    (work / "judgment-request.json").write_text(json.dumps({"model": "gpt-test", "prompt": "fixture"}))
    (work / "judgment-process.json").write_text(json.dumps({"reasoning_effort": "xhigh"}))
    rows = [row or result()]
    metadata = attach_evidence_contracts(
        rows, work=work, harness_id="codex+gpt-test", spec_sha256="b" * 64,
        source_hashes={"index.html": "a" * 64}, plan_path=work / "plan.json",
        runtime_path=work / "runtime.json")
    return rows[0]["diagnostics"][0]["evidence_contract"], metadata


def test_native_scene_contract_records_real_identity_and_hashes(tmp_path):
    contract, metadata = attach(tmp_path)
    assert contract["contract_version"] == CONTRACT_VERSION
    assert contract["evaluation_mode"] == "scene"
    assert contract["evidence_method"] == "native_scene"
    assert contract["judge_model"] == "gpt-test"
    assert contract["reasoning_effort"] == "xhigh"
    assert contract["observed_verdict"] == "PASS"
    assert contract["execution_status"] == "completed"
    assert contract["admission_status"] == "accepted"
    assert contract["coverage"] == 1.0
    assert metadata["evaluation_mode_counts"] == {"scene": 1}


@pytest.mark.parametrize("refs,method,mode", [
    ([{"kind": "source", "path": "index.html", "sha256": "a" * 64, "quote": "const x=1"}],
     "static_source", "code"),
    ([{"kind": "source", "path": "index.html", "sha256": "a" * 64, "quote": "const x=1"},
      {"kind": "state", "event_index": 1}], "source_runtime", "source_runtime"),
])
def test_source_and_mixed_evidence_modes(tmp_path, refs, method, mode):
    row = result()
    row["diagnostics"][0]["evidence_refs"] = refs
    row["diagnostics"][0]["contract"]["evidence"] = [{"kind": ref["kind"]} for ref in refs]
    contract, _ = attach(tmp_path, row)
    assert contract["evidence_method"] == method
    assert contract["evaluation_mode"] == mode


def test_blocked_adapter_is_rejected_not_game_failure(tmp_path):
    row = result("BLOCKED_ADAPTER")
    row["scene_status"] = "EVALUATION_BLOCKED"
    row["evidence_type"] = "spec_unavailable"
    contract, metadata = attach(tmp_path, row)
    assert contract["execution_status"] == "blocked_adapter"
    assert contract["admission_status"] == "rejected"
    assert contract["coverage"] == 0
    assert metadata["admission_status"] == "diagnostic"


@pytest.mark.parametrize("dimension,kind", [("VISUAL", "image"), ("AUDIO", "audio")])
def test_code_only_visual_audio_pass_and_offline_codejudge_acceptance_are_rejected(tmp_path, dimension, kind):
    row = result()
    row["diagnostics"][0]["evidence_refs"] = [
        {"kind": "source", "path": "index.html", "sha256": "a" * 64, "quote": "color='red'"}]
    row["diagnostics"][0]["dimension"] = dimension
    row["diagnostics"][0]["contract"]["evidence"] = [{"kind": kind}]
    with pytest.raises(ValueError, match="visual/audio"):
        attach(tmp_path, row)
    contract, _ = attach(tmp_path)
    contract.update(dimension="LOGIC", required_evidence=[], evaluation_mode="code",
                    evidence_method="offline_codejudge", admission_status="diagnostic")
    validate_evidence_contract(contract)
    contract["admission_status"] = "accepted"
    with pytest.raises(ValueError, match="offline codejudge"):
        validate_evidence_contract(contract)


def test_nonaccepted_verdict_cannot_enter_measured_denominator(tmp_path):
    row = result()
    contract, _ = attach(tmp_path, row)
    contract["admission_status"] = "diagnostic"
    with pytest.raises(JudgeUnmeasurable) as error:
        score_run([{"id": "C1", "weight": 1}], [row])
    assert error.value.kind == "evidence_contract"


def test_valid_unknown_is_accepted_but_not_measured(tmp_path):
    row = result("UNKNOWN")
    contract, _ = attach(tmp_path, row)
    assert contract["admission_status"] == "accepted"
    assert contract["execution_status"] == "completed"
    outcome, _ = score_run([{"id": "C1", "weight": 1}], [row])
    assert outcome.score is None
    assert outcome.judged == 0
    assert outcome.declared == 1


def test_unexecuted_case_is_diagnostic_and_not_completed(tmp_path):
    row = result("UNKNOWN")
    row["diagnostics"][0].update(judgment_completed=False, scenario_id=None,
                                 unknown_reason="unplannable_adapter_route")
    contract, metadata = attach(tmp_path, row)
    assert contract["execution_status"] == "not_executed"
    assert contract["admission_status"] == "diagnostic"
    assert metadata["execution_status"] == "partial"
    assert metadata["admission_status"] == "diagnostic"


def test_real_scene_capture_publishes_complete_atomic_contract(tmp_path):
    from test_atomic_scene import candidate, criteria, specification, verdict
    from app.services.scene_harness import evaluate_scenes

    spec = specification()
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text('''<!doctype html><button id="go">go</button><script>
window.__arena_state = {count: 0};
document.getElementById('go').addEventListener('click', () => {
  window.__arena_state.count += 1;
});
</script>''', encoding="utf-8")

    async def model(work, prompt, name, *args, **kwargs):
        if name == "build":
            return candidate(spec)
        if name == "review":
            return {"approved": True, "issues": [], "reasoning": "Native click and state observation"}
        answer = verdict(spec)
        answer["scenarios"][0]["checks"][0]["evidence_refs"] = [{"kind": "state", "event_index": 2}]
        return answer

    rows, metadata = asyncio.run(evaluate_scenes(
        source=source, entry="index.html", criteria=criteria(spec), prompt=spec["input"]["task_prompt"],
        destination=tmp_path / "attempts", harness_id="mock", record_video=False,
        max_attempts=1, rubric_specification=spec, model_call=model))
    contract = rows[0]["diagnostics"][0]["evidence_contract"]
    for field in (
        "evaluation_mode", "protocol_version", "judge_model", "reasoning_effort",
        "spec_sha256", "source_sha256", "plan_sha256", "runtime_sha256", "evidence_refs",
        "observed_verdict", "coverage", "admission_status", "unknown_reason",
        "evaluator_code_sha256", "reviewed_at",
    ):
        assert field in contract
    assert contract["observed_verdict"] == "PASS"
    assert contract["execution_status"] == "completed"
    assert contract["admission_status"] == "accepted"
    assert metadata["evaluation_mode_counts"] == {"scene": 1}
    assert len(metadata["source_fingerprint_sha256"]) == 64
    assert len(metadata["evaluator_code_sha256"]) == 64
    saved = json.loads((tmp_path / "attempts" / metadata["directory"] / "result.json").read_text())
    assert saved["evidence_contract_version"] == CONTRACT_VERSION


def test_unresolvable_evidence_reference_shape_is_rejected(tmp_path):
    contract, _ = attach(tmp_path)
    contract["evidence_refs"] = [{"kind": "state", "event_index": -1}]
    with pytest.raises(ValueError, match="nonnegative"):
        validate_evidence_contract(contract)
    contract["evidence_refs"] = [{"path": "missing.png", "sha256": "not-a-hash"}]
    with pytest.raises(ValueError, match="SHA256"):
        validate_evidence_contract(contract)
