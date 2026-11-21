import copy

import pytest

from app.services.evidence_contract import canonical_hash
from scripts.merge_evidence_scores import merge_round
from scripts.plan_evaluation import plan_specification


def spec(kinds=("image",), dimension="VISUAL"):
    return {"detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "original_text": "x", "weight": 1,
        "unresolved": [], "atoms": [{"id": "T001.cp1.C1.a1", "dimension": dimension,
        "contract": {"expected": "已交付", "input_or_trigger": "查看", "evidence": [{"kind": k} for k in kinds]}}]}]}}


def channel(document, name, verdicts=("PASS", "PASS"), *, plan=None, judge="judge", completed=True):
    spec_sha = canonical_hash(document)
    plan = plan or plan_specification(document, spec_sha)
    identity = {"schema": "evaluation-run-identity/v1", "effective_config": {
        "task": "T001", "checkpoint": 1, "model": "opus5.5", "judge_model": judge, "repeats": len(verdicts)},
        "specification_sha256": spec_sha, "evaluation_plan_sha256": canonical_hash(plan),
        "source_file_hashes": {"index.html": "s" * 64}, "evaluator_code_sha256": "c" * 64,
        "evidence_sha256": None if name == "static" else "e" * 64, "action_plan_sha256": None}
    identity["identity_sha256"] = canonical_hash(identity)
    return {"task": "T001", "checkpoint": 1, "model": "opus5.5", "judge_model": judge,
        "specification_sha256": spec_sha, "evaluation_plan_sha256": canonical_hash(plan),
        "source_file_hashes": identity["source_file_hashes"], "source_sha256": canonical_hash(identity["source_file_hashes"]),
        "evaluator_code_sha256": "c" * 64, "evidence_sha256": identity["evidence_sha256"],
        "run_identity": identity, "run_identity_sha256": identity["identity_sha256"],
        "atoms": [{"atom_id": "T001.cp1.C1.a1", "verdicts": list(verdicts), "judgments_completed": completed,
                   "all_state_agreement": True, "reasoning": "evidence"}]}


def test_visual_and_source_conjunction_cannot_drop_source():
    document = spec(("code", "image"))
    result = merge_round(document, channel(document, "static", ("UNKNOWN", "UNKNOWN")), channel(document, "visual"))
    assert result["counts"] == {"UNKNOWN": 1}
    assert result["merged_atoms"][0]["static_code_required"] is True
    assert set(result["merged_atoms"][0]["raw_verdicts_by_channel"]) == {"static", "visual"}


@pytest.mark.parametrize("name,kinds", [("visual", ("image",)), ("runtime", ("state",))])
def test_merge_cli_accepts_a_single_required_channel(tmp_path, monkeypatch, name, kinds):
    import json
    import sys
    from scripts import merge_evidence_scores as cli

    document = spec(kinds, "LOGIC")
    specification = tmp_path / "specification.json"
    specification.write_text(json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    result_path, output = tmp_path / f"{name}.json", tmp_path / "merged.json"
    archived = channel(document, name)
    reads = []

    def read(path):
        reads.append(path)
        assert path == result_path
        return archived

    monkeypatch.setattr(cli, "read_channel", read)
    monkeypatch.setattr(sys, "argv", ["merge", "--specification", str(specification),
                                     f"--{name}", str(result_path), "--output", str(output)])
    cli.main()
    merged = json.loads(output.read_text())
    assert reads == [result_path]
    assert merged["counts"] == {"PASS": 1}
    assert merged["completed_atoms"] == 1
    assert merged["merged_atoms"][0]["raw_verdicts_by_channel"] == {name: ["PASS", "PASS"]}


@pytest.mark.parametrize("values", [("PASS", "FAIL"), ("PASS", "UNKNOWN"), ("FAIL", "UNKNOWN")])
def test_flips_remain_visible_and_never_become_stable_unknown(values):
    document = spec()
    result = merge_round(document, channel(document, "static"), channel(document, "visual", values))
    row = result["merged_atoms"][0]
    assert result["counts"] == {"UNKNOWN": 1}
    assert row["raw_verdicts_by_channel"]["visual"] == list(values)
    assert row["all_state_agreement"] is False
    assert result["all_state_agreement"] is False
    assert result["stability"] == 0


def test_missing_and_failed_judgments_do_not_inflate_stability():
    document = spec()
    missing = merge_round(document, channel(document, "static"), None)
    assert missing["stability"] is None and missing["unjudged_atoms"] == 1
    failed = merge_round(document, channel(document, "static"), channel(document, "visual", ("UNKNOWN", "UNKNOWN"), completed=False))
    assert failed["completed_atoms"] == 0 and failed["stability"] is None


def test_unsupported_atoms_are_isolated():
    document = spec(("audio", "image"))
    result = merge_round(document, channel(document, "static"), None)
    assert result["unsupported_atoms"] == 1 and result["unjudged_atoms"] == 0
    assert result["counts"] == {"UNKNOWN": 1} and result["stability"] is None


def test_runtime_counterexample_can_fail_after_consistent_repeats():
    document = spec(("state",), "LOGIC")
    result = merge_round(document, channel(document, "static"), None, channel(document, "runtime", ("FAIL", "FAIL")))
    assert result["counts"] == {"FAIL": 1}


@pytest.mark.parametrize("field", ["task", "checkpoint", "model", "specification_sha256", "source_sha256", "evidence_sha256", "judge_model", "evaluation_plan_sha256", "evaluator_code_sha256"])
def test_tampered_channel_identity_is_rejected(field):
    document = spec()
    visual = channel(document, "visual")
    visual[field] = "other"
    with pytest.raises(ValueError, match="mismatch"):
        merge_round(document, channel(document, "static"), visual)


def test_valid_but_different_source_identity_is_rejected():
    document = spec()
    visual = channel(document, "visual")
    visual["run_identity"]["source_file_hashes"] = {"index.html": "other"}
    visual["run_identity"]["identity_sha256"] = canonical_hash({k: v for k, v in visual["run_identity"].items() if k != "identity_sha256"})
    visual.update(source_file_hashes=visual["run_identity"]["source_file_hashes"], source_sha256=canonical_hash(visual["run_identity"]["source_file_hashes"]), run_identity_sha256=visual["run_identity"]["identity_sha256"])
    with pytest.raises(ValueError, match="cross-channel source"):
        merge_round(document, channel(document, "static"), visual)


def test_cross_judge_merge_requires_explicit_channel_policy():
    document = spec()
    with pytest.raises(ValueError, match="explicit judge_models_by_channel"):
        merge_round(document, channel(document, "static", judge="deepseek"), channel(document, "visual", judge="step"))
    plan = plan_specification(document, canonical_hash(document))
    plan["judge_models_by_channel"] = {"static": "deepseek", "visual": "step"}
    result = merge_round(document, channel(document, "static", plan=plan, judge="deepseek"),
                         channel(document, "visual", plan=plan, judge="step"), plan=plan)
    assert result["judge_models_by_channel"] == plan["judge_models_by_channel"]


def test_missing_immutable_identity_is_rejected():
    with pytest.raises(ValueError, match="immutable run_identity"):
        merge_round(spec(), {"atoms": []}, None)


def test_rejudging_native_evidence_does_not_claim_new_game_execution():
    document = spec()
    visual = channel(document, "visual")
    visual.update(new_game_execution=False, evidence_new_game_execution=True)
    result = merge_round(document, channel(document, "static"), visual)
    assert result["new_game_execution"] is False
    assert result["evidence_new_game_execution"] is True


def test_required_channel_flip_is_not_hidden_by_another_channel_failure():
    document = spec(("code", "image"))
    result = merge_round(document, channel(document, "static", ("FAIL", "FAIL")),
                         channel(document, "visual", ("PASS", "FAIL")))
    assert result["counts"] == {"UNKNOWN": 1}
    assert result["stability"] == result["final_stability"] == 0
    assert result["atoms"][0]["combined_repeat_verdicts"] == ["FAIL", "FAIL"]


def saved_channel(tmp_path, monkeypatch, *, receipt=True, repair=False, response_id=None,
                  provider=None, failed_repeats=(), single_atom=False):
    import hashlib
    import json
    import os
    from app.services.deepseek_judge import invoke_deepseek_json
    from app.services.judge_provenance import bind_accepted, record_host_validation

    for key in os.environ:
        if key.startswith("JUDGE_") or key.startswith("DEEPSEEK_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("JUDGE_API_KEY", "offline-test-key")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://judge.invalid")
    result = channel(spec(("code",), "LOGIC"), "static")
    identity = result["run_identity"]
    identity["provider"] = provider or {"max_output_tokens": 8192}
    template = "Frozen diagnostic test instructions.\n\n"
    identity["prompt_sha256"] = hashlib.sha256(template.encode()).hexdigest()
    identity["identity_sha256"] = canonical_hash({k: v for k, v in identity.items() if k != "identity_sha256"})
    result["run_identity_sha256"] = identity["identity_sha256"]
    atom_id = result["atoms"][0]["atom_id"]
    row = {"atom_id": atom_id, "verdict": "PASS", "evidence_kind": "static_code",
           "source_quote": "x", "reasoning": "observed"}
    normalized = {atom_id: row | {"judgment_completed": True}}
    calls = []

    class Response:
        def __init__(self, answer):
            self.raw = json.dumps(answer).encode()
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self):
            return self.raw

    def call(request, timeout):
        calls.append(request)
        return Response({"id": response_id or f"offline-{len(calls)}", "model": "judge",
                         "choices": [{"finish_reason": "stop", "message": {
                             "content": json.dumps({"verdicts": [row]})}}], "usage": {"total_tokens": 12}})

    monkeypatch.setattr("urllib.request.urlopen", call)
    for repeat in (1, 2):
        work = tmp_path / f"repeat-{repeat:02d}" / "chunk-000"
        work.mkdir(parents=True)
        payload = {"atom": {"id": atom_id}} if single_atom else {"atoms": [{"id": atom_id}]}
        prompt = template + json.dumps(payload)
        (work / "prompt.txt").write_text(prompt)
        document = {"verdicts": [row], "run_identity_sha256": identity["identity_sha256"],
                    "input_prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(), "accepted_attempt": 1}
        if receipt:
            response = invoke_deepseek_json(work, prompt, "judgment", "judge", 10, [])
            name = "judgment"
            if repeat in failed_repeats:
                record_host_validation(work, response, False, error="invalid exact quote")
                result["atoms"][0]["verdicts"][repeat - 1] = "UNKNOWN"
                (work / "judgment-failure.json").write_text(json.dumps({"error": "invalid exact quote"}))
                continue
            if repair and repeat == 1:
                record_host_validation(work, response, False, error="invalid exact quote")
                prompt += "\nPrevious response failed host validation: invalid exact quote"
                name = "judgment-repair-02"
                document["accepted_attempt"] = 2
                response = invoke_deepseek_json(work, prompt, name, "judge", 10, [])
            record_host_validation(work, response, True, normalized)
            document = bind_accepted(work, name, response, document)
        (work / "judgment.json").write_text(json.dumps(document))
    (tmp_path / "run-identity.json").write_text(json.dumps(identity))
    path = tmp_path / "result.json"
    path.write_text(json.dumps(result))
    return path


def test_legacy_caches_remain_visible_but_do_not_certify_two_observations(tmp_path, monkeypatch):
    from scripts.merge_evidence_scores import read_channel
    result = read_channel(saved_channel(tmp_path, monkeypatch, receipt=False))
    assert result["atoms"][0]["verdicts"] == ["PASS", "PASS"]
    assert result["atoms"][0]["judgments_completed"] is False
    assert result["provenance_status"] == "legacy_unverified"
    assert result["successful_judgments"] == 0
    assert result["stability"] is None


def test_provider_bound_repair_preserves_first_attempt_failure(tmp_path, monkeypatch):
    from scripts.merge_evidence_scores import read_channel
    result = read_channel(saved_channel(tmp_path, monkeypatch, repair=True))
    assert result["provenance_status"] == "verified"
    assert result["successful_judgments"] == 2
    assert result["final_stability"] == 1
    assert result["first_attempt_validity_rate"] == .5
    assert result["first_attempt_pair_completion_rate"] == 0
    assert result["first_attempt_stability"] is None
    assert result["repair_assisted_repeats"] == 1


def test_copied_invocation_cannot_count_as_an_independent_repeat(tmp_path, monkeypatch):
    import shutil
    from scripts.merge_evidence_scores import read_channel
    path = saved_channel(tmp_path, monkeypatch)
    shutil.rmtree(tmp_path / "repeat-02")
    shutil.copytree(tmp_path / "repeat-01", tmp_path / "repeat-02")
    with pytest.raises(ValueError, match="cannot certify different repeats"):
        read_channel(path)


def test_one_provider_response_cannot_count_as_two_independent_repeats(tmp_path, monkeypatch):
    from scripts.merge_evidence_scores import read_channel
    path = saved_channel(tmp_path, monkeypatch, response_id="reused-provider-id")
    with pytest.raises(ValueError, match="cannot certify different repeats"):
        read_channel(path)


@pytest.mark.parametrize("file", ["response-wire.bin", "process.json", "host-validation.json"])
def test_missing_provider_chain_cannot_certify_an_accepted_cache(tmp_path, monkeypatch, file):
    import json
    from scripts.merge_evidence_scores import read_channel
    path = saved_channel(tmp_path, monkeypatch)
    work = tmp_path / "repeat-01" / "chunk-000"
    cache = json.loads((work / "judgment.json").read_bytes())
    (work / cache["judge_provenance"]["invocation"] / file).unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        read_channel(path)


def test_real_invocation_must_match_frozen_provider_budget(tmp_path, monkeypatch):
    from scripts.merge_evidence_scores import read_channel
    path = saved_channel(tmp_path, monkeypatch, provider={"max_output_tokens": 99})
    with pytest.raises(ValueError, match="max_output_tokens mismatch"):
        read_channel(path)


@pytest.mark.parametrize("single_atom", [False, True])
def test_entirely_failed_slots_retain_recorded_first_responses(tmp_path, monkeypatch, single_atom):
    from scripts.merge_evidence_scores import read_channel
    result = read_channel(saved_channel(tmp_path, monkeypatch, failed_repeats=(1, 2), single_atom=single_atom))
    assert result["successful_judgments"] == 0
    assert result["missing_judgments"] == 2
    assert result["final_stability"] is None
    assert result["first_attempt_recorded_judgments"] == 2
    assert result["first_attempt_valid_judgments"] == 0
    assert result["first_attempt_validity_rate"] == 0
    assert result["first_attempt_pair_completion_rate"] == 0


def test_failed_slot_does_not_hide_first_validity_of_its_successful_partner(tmp_path, monkeypatch):
    from scripts.merge_evidence_scores import read_channel
    result = read_channel(saved_channel(tmp_path, monkeypatch, failed_repeats=(2,)))
    assert result["successful_judgments"] == 1
    assert result["first_attempt_recorded_judgments"] == 2
    assert result["first_attempt_validity_rate"] == .5
    assert result["first_attempt_stability"] is None
    assert result["stability"] is None


def test_failed_static_slot_cannot_have_two_work_directories(tmp_path, monkeypatch):
    import shutil
    from scripts.merge_evidence_scores import read_channel
    path = saved_channel(tmp_path, monkeypatch, failed_repeats=(2,))
    shutil.copytree(tmp_path / "repeat-02/chunk-000", tmp_path / "repeat-02/chunk-001")
    with pytest.raises(ValueError, match="more than one work directory"):
        read_channel(path)


def test_failed_slot_cannot_relabel_prompt_atoms_without_changing_invocation(tmp_path, monkeypatch):
    from scripts.merge_evidence_scores import read_channel
    path = saved_channel(tmp_path, monkeypatch, failed_repeats=(2,))
    prompt = tmp_path / "repeat-02/chunk-000/prompt.txt"
    prompt.write_text(prompt.read_text().replace("T001.cp1.C1.a1", "forged"))
    with pytest.raises(ValueError, match="first invocation prompt identity mismatch"):
        read_channel(path)


def test_static_reader_scope_uses_declared_judged_atom_ids(tmp_path, monkeypatch):
    import json
    from scripts.merge_evidence_scores import read_channel
    path = saved_channel(tmp_path, monkeypatch)
    document = json.loads(path.read_bytes())
    document["judged_atom_ids"] = [document["atoms"][0]["atom_id"]]
    document["atoms"].append({"atom_id": "visual-placeholder", "verdicts": ["UNKNOWN", "UNKNOWN"]})
    path.write_text(json.dumps(document))
    result = read_channel(path)
    assert len(result["atoms"]) == 2
    assert result["atom_count"] == 1
    assert result["expected_judgments"] == result["successful_judgments"] == 2
    assert result["first_attempt_validity_rate"] == 1
