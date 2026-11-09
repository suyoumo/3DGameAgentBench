"""Exercise real client file writes with an offline transport, including failed resume."""
import json

import pytest

from diagnostic_test_support import observation

from app.services.deepseek_judge import invoke_deepseek_json
from app.services.evidence_contract import canonical_hash, judge_identity
from app.services.scene_harness import digest_files
from scripts.acceptance_report import contract_integrity
from scripts.merge_evidence_scores import read_channel
from scripts.native_visual_judge import evaluate_visual
from scripts.runtime_evidence_judge import evaluate_runtime
from scripts.static_evidence_judge import evaluate_round


def mock_transport(monkeypatch, answer):
    monkeypatch.setenv("JUDGE_API_KEY", "offline-dummy")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://offline.invalid")
    monkeypatch.setenv("JUDGE_USE_CURL", "1")
    calls = []

    def respond(url, body, api_key, timeout):
        calls.append(json.loads(body))
        return json.dumps({"model": "deepseek-flash", "choices": [
            {"finish_reason": "stop", "message": {"content": answer()}}]}).encode()

    monkeypatch.setattr("app.services.deepseek_judge._curl_response", respond)
    monkeypatch.setattr("scripts.runtime_evidence_judge.time.sleep", lambda _: None)
    return calls


@pytest.mark.parametrize("answer", ['{"ok":true}', 'not JSON'])
def test_raw_client_never_overwrites_accepted_cache(tmp_path, monkeypatch, answer):
    mock_transport(monkeypatch, lambda: answer)
    cache = tmp_path / "judgment.json"
    accepted = '{"run_identity_sha256":"already-accepted"}\n'
    cache.write_text(accepted)
    if answer == 'not JSON':
        with pytest.raises(ValueError):
            invoke_deepseek_json(tmp_path, "fixture", "judgment", "deepseek-flash", 1, [])
    else:
        assert invoke_deepseek_json(tmp_path, "fixture", "judgment", "deepseek-flash", 1, []) == {"ok": True}
    assert cache.read_text() == accepted
    assert (tmp_path / "judgment-raw-response.txt").read_text() == answer


@pytest.mark.parametrize("channel", ["static", "visual", "runtime"])
@pytest.mark.parametrize("failure", ["invalid_json", "invalid_evidence"])
def test_failed_client_response_merges_unknown_and_can_resume(tmp_path, monkeypatch, channel, failure):
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("<script>const value = 42;</script>")
    evidence_dir = tmp_path / "evidence"
    (evidence_dir / "screenshots").mkdir(parents=True)
    (evidence_dir / "screenshots/start.png").write_bytes(b"offline-image-fixture")
    evidence = {"snapshots": [{"label": "start", "path": "start.png", "state": {"phase": "serve"}}],
                "source_file_hashes": digest_files(source.resolve()), "inputs": [], "evidence_sha256": "fixture"}
    (evidence_dir / "evidence.json").write_text(json.dumps(evidence))
    kind = {"static": "code", "visual": "image", "runtime": "state"}[channel]
    atom = {"id": "fixture.a01", "dimension": "LOGIC", "contract": {
        "expected": "fixture", "conditions": [], "input_or_trigger": "观察当前画面或状态",
        "evidence": [{"kind": kind}]}}
    spec = {"detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "original_text": "fixture", "weight": 1,
                                             "unresolved": [], "atoms": [atom]}]}}
    specification = tmp_path / "specification.json"
    specification.write_text(json.dumps(spec))
    config = {"task": "fixture", "checkpoint": 1, "model": "fixture", "judge_model": "deepseek-flash",
              "source": str(source), "specification": str(specification), "evidence_dir": str(evidence_dir),
              "output": str(tmp_path / "out"), "repeats": 2, "workers": 2, "timeout": 1, "capture": False}
    good = False

    def answer():
        if not good and failure == "invalid_json":
            return "not JSON"
        if channel == "static":
            return json.dumps({"verdicts": [{"atom_id": "fixture.a01", "verdict": "PASS",
                "evidence_kind": "code_static", "source_quote": "const value = 42;" if good else "not in source",
                "reasoning": "offline fixture"}]})
        return json.dumps(observation(label="start" if good else "absent", reasoning="offline fixture"))

    calls = mock_transport(monkeypatch, answer)
    evaluate = {"static": evaluate_round, "visual": evaluate_visual, "runtime": evaluate_runtime}[channel]
    evaluate(config, model_call=invoke_deepseek_json)
    failed = read_channel(tmp_path / "out/result.json")["atoms"][0]
    assert failed["verdicts"] == ["UNKNOWN", "UNKNOWN"]
    assert failed["completed_repeats"] == 0 and failed["judgments_completed"] is False
    assert len(calls) == 6
    assert not list((tmp_path / "out").rglob("judgment.json"))
    assert list((tmp_path / "out").rglob("judgment-raw-response.txt"))

    good = True
    evaluate(config, model_call=invoke_deepseek_json)
    resumed = read_channel(tmp_path / "out/result.json")["atoms"][0]
    assert resumed["verdicts"] == ["PASS", "PASS"]
    assert resumed["completed_repeats"] == 2 and resumed["judgments_completed"] is True
    assert len(calls) == 8
    evaluate(config, model_call=invoke_deepseek_json)
    assert len(calls) == 8


@pytest.mark.parametrize("actual_model", [None, "glm-5.3", "different-model"])
def test_legacy_external_bridge_resolves_model_without_hiding_drift(tmp_path, actual_model):
    (tmp_path / "judgment-request.json").write_text('{"model":"gpt-requested"}')
    process = {"transport": "zcode-agent-glm-5.3", "status": "completed"}
    if actual_model:
        process["actual_model"] = actual_model
    (tmp_path / "judgment-process.json").write_text(json.dumps(process))
    identity = judge_identity(tmp_path, "codex+gpt-requested")
    assert identity["judge_model"] == (actual_model or "glm-5.3")
    assert identity["judge_transport"] == "zcode-agent-glm-5.3"


@pytest.mark.parametrize("actual_model,accepted", [("glm-5.3", True), ("zcode-agent-glm-5.3", True),
                                                    ("gpt-requested", False)])
def test_external_model_acceptance_keeps_legacy_records_and_rejects_drift(actual_model, accepted):
    manifest = {"evidence_contract_version": "evidence-contract/1", "judge_harness": "codex+gpt-requested",
                "reasoning_effort": "unspecified", "rubric_specification_sha256": "s" * 64,
                "source_hashes": {"index.html": "a" * 64}}
    evidence = {"evidence_contract_version": "evidence-contract/1", "protocol_version": "rubric_cp_v1",
                "judge_model": actual_model, "judge_harness": manifest["judge_harness"],
                "judge_transport": "zcode-agent-glm-5.3", "reasoning_effort": "unspecified",
                "execution_status": "completed", "admission_status": "accepted", "spec_sha256": "s" * 64,
                "source_fingerprint_sha256": canonical_hash(manifest["source_hashes"]),
                "plan_sha256": "p" * 64, "runtime_sha256": "r" * 64, "evaluator_code_sha256": "e" * 64}
    problems = contract_integrity(manifest, {}, {"scene_evidence": evidence})
    if accepted:
        assert problems == []
    else:
        assert any("differs from external judge model" in problem for problem in problems)
