import json
from pathlib import Path

import pytest

from scripts.static_evidence_judge import aggregate_results, evaluate_round, validate_judgment


def spec():
    return {"detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "original_text": "one", "weight": 1, "unresolved": [],
         "atoms": [{"id": "a1", "contract": {"evidence": [{"kind": "code"}]}}, {"id": "a2", "contract": {"evidence": [{"kind": "code"}]}}]},
        {"criterion_id": "C2", "original_text": "two", "weight": 3, "unresolved": ["ambiguous"],
         "atoms": [{"id": "b1", "contract": {"evidence": [{"kind": "code"}]}}]},
    ]}}


def test_aggregate_keeps_unknown_out_of_measured_and_reports_stability():
    repeats = [
        {"a1": {"verdict": "PASS"}, "a2": {"verdict": "UNKNOWN"}, "b1": {"verdict": "UNKNOWN"}},
        {"a1": {"verdict": "PASS"}, "a2": {"verdict": "FAIL"}, "b1": {"verdict": "UNKNOWN"}},
    ]
    result = aggregate_results(spec(), repeats)
    assert result["score_on_measured_parents"] is None
    assert result["weighted_coverage"] == 0
    assert result["counts"] == {"UNKNOWN": 2}
    assert result["all_state_agreement"] is False


@pytest.mark.parametrize("unresolved", [[], ["ambiguous original requirement"]])
def test_completed_unknown_scores_zero_only_with_a_resolved_specification(unresolved):
    document = spec()
    document["detailed_rubrics"]["rubrics"] = document["detailed_rubrics"]["rubrics"][:1]
    document["detailed_rubrics"]["rubrics"][0]["unresolved"] = unresolved
    row = {"verdict": "UNKNOWN", "judgment_completed": True}
    result = aggregate_results(document, [{"a1": row, "a2": row}] * 2)
    assert result["score"] == (None if unresolved else 0)
    assert result["score_available"] is (not unresolved)
    assert result["score_exact"] is False
    assert result["grading_policy"] == "pass_only_unknown_zero"
    assert result["counts"] == {"UNKNOWN": 1}


def test_failed_parent_does_not_hide_missing_or_flipped_siblings():
    document = spec()
    document["detailed_rubrics"]["rubrics"] = document["detailed_rubrics"]["rubrics"][:1]
    completed = lambda value: {"verdict": value, "judgment_completed": True}
    repeats = [{"a1": completed("FAIL"), "a2": completed("UNKNOWN")},
               {"a1": completed("FAIL")}]
    result = aggregate_results(document, repeats)
    parent = result["parents"][0]
    assert parent["status"] == "FAIL" and result["score_on_measured_parents"] == 0
    assert parent["judgments_completed"] is False
    assert parent["missing_atom_ids"] == ["a2"]
    assert parent["expected_judgments"] == 4 and parent["completed_judgments"] == 3
    assert result["parent_decision_coverage"] == 1
    assert result["weighted_judgment_completion"] == 0
    repeats[1]["a2"] = completed("PASS")
    parent = aggregate_results(document, repeats)["parents"][0]
    assert parent["judgments_completed"] is True
    assert parent["unstable_atom_ids"] == ["a2"]
    assert parent["unknown_atom_ids"] == ["a2"]
    assert parent["all_atoms_decisive"] is False


def test_first_child_fail_still_judges_every_sibling_and_repeat(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("const value = 42;")
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps(spec()))
    calls = []

    def model(work, prompt, *args):
        atom_id = json.loads(prompt.split("\n\n", 1)[1])["atoms"][0]["id"]
        calls.append(atom_id)
        return {"verdicts": [{"atom_id": atom_id, "verdict": "FAIL" if atom_id == "a1" else "PASS",
                              "evidence_kind": "code_static", "source_quote": "const value = 42;"}]}

    result = evaluate_round({"task": "T1", "checkpoint": 1, "model": "opus",
        "source": str(source), "specification": str(specification), "output": str(tmp_path / "out"),
        "repeats": 2, "workers": 1}, model_call=model)
    assert calls == ["a1", "a2", "b1", "a1", "a2", "b1"]
    assert result["parents"][0]["status"] == "FAIL"
    assert result["parents"][0]["judgments_completed"] is True
    assert result["parents"][0]["completed_judgments"] == 4


def test_validate_rejects_missing_atoms_and_unverified_quotes():
    expected = [{"id": "a1", "contract": {"evidence": [{"kind": "code"}]}}]
    with pytest.raises(ValueError, match="exactly once"):
        validate_judgment(expected, {"verdicts": []}, {"index.html": "const x = 1;"})
    with pytest.raises(ValueError, match="source quote differs"):
        validate_judgment(expected, {"verdicts": [{"atom_id": "a1", "verdict": "PASS",
            "evidence_kind": "code_static", "source_quote": "const y = 2;"}]}, {"index.html": "const x = 1;"})


def test_static_permission_comes_from_contract_not_dimension():
    atom = {"id": "visual", "dimension": "VISUAL", "contract": {"evidence": [{"kind": "code"}]}}
    response = {"verdicts": [{"atom_id": "visual", "verdict": "PASS",
                              "evidence_kind": "code_static", "source_quote": "const x = 1;"}]}
    assert validate_judgment([atom], response, {"index.html": "const x = 1;"})["visual"]["verdict"] == "PASS"
    atom["contract"]["evidence"] = [{"kind": "image"}]
    with pytest.raises(ValueError, match="authorized code evidence"):
        validate_judgment([atom], response, {"index.html": "const x = 1;"})


def test_visual_atoms_are_unknown_without_model_calls(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("const value = 42;", encoding="utf-8")
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps({"detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "original_text": "visual", "weight": 1, "unresolved": [],
         "atoms": [{"id": "v1", "dimension": "VISUAL", "contract": {"evidence": [{"kind": "image"}]}}]}]}}))

    def forbidden(*args, **kwargs):
        raise AssertionError("no model call for a visual-only source round")

    result = evaluate_round({"task": "T001", "checkpoint": 1, "model": "opus5.5",
        "specification": str(specification), "source": str(source),
        "output": str(tmp_path / "out"), "repeats": 2, "workers": 1},
        model_call=forbidden)
    assert result["counts"] == {"UNKNOWN": 1}
    assert result["atoms"][0]["verdicts"] == ["UNKNOWN", "UNKNOWN"]


def test_round_reuses_cached_identical_calls(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("const value = 42;", encoding="utf-8")
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps(spec()))
    calls = []

    def model(work, prompt, name, model, timeout, images):
        calls.append(work)
        (work / "judgment-process.json").write_text('{"status":"completed"}')
        rows = [
            {"atom_id": "a1", "verdict": "PASS", "evidence_kind": "code_static", "source_quote": "const value = 42;"},
            {"atom_id": "a2", "verdict": "UNKNOWN", "evidence_kind": "runtime_only"},
            {"atom_id": "b1", "verdict": "UNKNOWN", "evidence_kind": "runtime_only"},
        ]
        requested = {a["id"] for a in json.loads(prompt.split("\n\n", 1)[1])["atoms"]}
        return {"verdicts": [row for row in rows if row["atom_id"] in requested]}

    config = {"task": "T001", "checkpoint": 1, "model": "opus5.5",
              "specification": str(specification), "source": str(source),
              "output": str(tmp_path / "out"), "repeats": 2, "workers": 1}
    first = evaluate_round(config, model_call=model)
    second = evaluate_round(config, model_call=model)
    assert len(calls) == 6
    assert first["formal_ranking"] is False
    assert first["admission_status"] == "diagnostic"
    assert first["new_game_execution"] is False
    assert first["all_state_agreement"] is True
    assert second["all_state_agreement"] is True


def test_invalid_quote_is_repaired_before_caching(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("const value = 42;", encoding="utf-8")
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps({"detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "original_text": "one", "weight": 1, "unresolved": [],
         "atoms": [{"id": "a1", "contract": {"evidence": [{"kind": "code"}]}}]}]}}))
    calls = []

    def model(work, prompt, name, model, timeout, images):
        calls.append(name)
        quote = "const other = 1;" if name == "judgment" else "const value = 42;"
        (work / "judgment-process.json").write_text('{"status":"completed"}')
        return {"verdicts": [{"atom_id": "a1", "verdict": "PASS",
                              "evidence_kind": "code_static", "source_quote": quote}]}

    config = {"task": "T001", "checkpoint": 1, "model": "opus5.5",
              "specification": str(specification), "source": str(source),
              "output": str(tmp_path / "out"), "repeats": 2, "workers": 1}
    result = evaluate_round(config, model_call=model)
    assert calls == ["judgment", "judgment-repair-02"] * 2
    assert result["counts"] == {"PASS": 1}
    assert (tmp_path / "out/repeat-01/chunk-000/response-01.json").exists()
    assert (tmp_path / "out/repeat-01/chunk-000/judgment.json").exists()


def test_static_plan_skips_runtime_atoms_that_do_not_need_code(tmp_path):
    import hashlib
    from scripts.plan_evaluation import plan_specification
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("const value = 42;", encoding="utf-8")
    document = {"detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "original_text": "mixed", "weight": 1,
        "unresolved": [], "atoms": [
            {"id": "T001.cp1.C1.a01", "dimension": "LOGIC", "source_refs": [{"quote": "文件"}],
             "template": {}, "contract": {"expected": "交付为单文件 index.html", "input_or_trigger": "检查文件",
             "conditions": ["交付"], "evidence": [{"kind": "code"}], "observation": {}}},
            {"id": "T001.cp1.C1.a02", "dimension": "LOGIC", "source_refs": [{"quote": "移动"}],
             "template": {}, "contract": {"expected": "按 W 后玩家位置改变", "input_or_trigger": "按 W",
             "conditions": ["存活"], "evidence": [{"kind": "state"}, {"kind": "image"}], "observation": {}}},
        ]}]}}
    specification = tmp_path / "spec.json"
    raw = json.dumps(document).encode()
    specification.write_bytes(raw)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan_specification(document, hashlib.sha256(raw).hexdigest())))
    calls = []

    def model(work, prompt, name, model, timeout, images):
        calls.append(work)
        (work / "judgment-process.json").write_text('{"status":"completed","model":"deepseek-flash"}')
        return {"verdicts": [{"atom_id": "T001.cp1.C1.a01", "verdict": "PASS",
                              "evidence_kind": "code_static", "source_quote": "const value = 42;"}]}

    result = evaluate_round({"task": "T001", "checkpoint": 1, "model": "opus5.5",
        "specification": str(specification), "plan": str(plan_path), "source": str(source),
        "output": str(tmp_path / "out"), "repeats": 2, "workers": 1}, model_call=model)
    assert len(calls) == 2
    atoms = {row["atom_id"]: row for row in result["atoms"]}
    assert atoms["T001.cp1.C1.a01"]["verdicts"] == ["PASS", "PASS"]
    assert atoms["T001.cp1.C1.a02"]["verdicts"] == ["UNKNOWN", "UNKNOWN"]
    assert result["judged_atom_count"] == 1


def test_malformed_verdict_rows_are_validation_errors():
    with pytest.raises(ValueError, match="every verdict must be an object"):
        validate_judgment([{"id": "a1", "dimension": "LOGIC"}], {"verdicts": ["a1"]}, {})


@pytest.mark.parametrize("changed", ["spec", "source", "prompt", "model", "config", "provider", "code"])
def test_changed_identity_is_rejected_before_overwriting_old_records(tmp_path, monkeypatch, changed):
    import scripts.static_evidence_judge as module
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("const value = 42;")
    document = spec()
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps(document))
    config = {"task": "T1", "checkpoint": 1, "model": "opus", "source": str(source),
              "specification": str(specification), "output": str(tmp_path / "out"), "workers": 1}
    calls = []

    def model(work, prompt, *args):
        calls.append(prompt)
        atom_id = json.loads(prompt.split("\n\n", 1)[1])["atoms"][0]["id"]
        return {"verdicts": [{"atom_id": atom_id, "verdict": "PASS", "evidence_kind": "code_static",
                              "source_quote": "const value = 42;"}]}

    evaluate_round(config, model_call=model)
    before = {p: p.read_bytes() for p in (tmp_path / "out").rglob("*") if p.is_file()}
    if changed == "spec":
        document["detailed_rubrics"]["rubrics"][0]["original_text"] = "new requirement"
        specification.write_text(json.dumps(document))
    elif changed == "source":
        (source / "index.html").write_text("const value = 42; // changed but old quote remains")
    elif changed == "prompt":
        monkeypatch.setattr(module, "PROMPT", module.PROMPT + "new policy")
    elif changed == "model":
        config["judge_model"] = "other-judge"
    elif changed == "config":
        config["max_attempts"] = 2
    elif changed == "provider":
        monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "1000")
    else:
        monkeypatch.setattr(module, "evaluator_fingerprint", lambda: ({}, "changed-code"))
    with pytest.raises(ValueError, match="identity changed"):
        evaluate_round(config, model_call=model)
    assert len(calls) == 6
    assert all(p.read_bytes() == data for p, data in before.items())


def test_legacy_results_require_a_new_output_directory(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("const value = 42;")
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps(spec()))
    output = tmp_path / "out"
    output.mkdir()
    (output / "manifest.json").write_text('{"old":true}')
    with pytest.raises(ValueError, match="legacy cache"):
        evaluate_round({"task": "T1", "checkpoint": 1, "model": "opus", "source": str(source),
                        "specification": str(specification), "output": str(output)})
    assert (output / "manifest.json").read_text() == '{"old":true}'


def test_quota_failure_is_unknown_without_pointless_retries(tmp_path):
    from app.services.scoring import JudgeUnmeasurable
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("const value = 42;")
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps(spec()))
    calls = []
    def model(*args):
        calls.append(1)
        raise JudgeUnmeasurable("quota", "insufficient balance")
    output = tmp_path / "out"
    result = evaluate_round({"task": "T1", "checkpoint": 1, "model": "opus", "source": str(source),
                            "specification": str(specification), "output": str(output)}, model_call=model)
    assert len(calls) == 6  # three independent atoms, two repeats, no retry
    assert result["counts"] == {"UNKNOWN": 2}
    failures = [json.loads(p.read_text()) for p in output.rglob("judgment-failure.json")]
    assert len(failures) == 6
    assert all(row["kind"] == "quota" and row["attempts"] == 1 for row in failures)


@pytest.mark.parametrize("repeats", [0, 1, True])
def test_independent_double_judgment_cannot_be_disabled(repeats):
    with pytest.raises(ValueError, match="repeats"):
        evaluate_round({"repeats": repeats})


@pytest.mark.parametrize("judge_model,disable_thinking,effort,expected", [
    ("step-5-preview", "", "low", "low"),
    ("deepseek-flash", "", "low", "disabled"),
    ("step-5-preview", "1", "low", "disabled"),
    ("step-5-preview", "", "", "not_applicable"),
])
def test_static_manifest_reasoning_matches_frozen_identity_and_sent_request(
        tmp_path, monkeypatch, judge_model, disable_thinking, effort, expected):
    from app.services import deepseek_judge

    monkeypatch.setenv("JUDGE_API_KEY", "test-no-network")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://judge.invalid/v1")
    monkeypatch.setenv("JUDGE_USE_CURL", "1")
    monkeypatch.setenv("JUDGE_DISABLE_THINKING", disable_thinking)
    if effort:
        monkeypatch.setenv("JUDGE_REASONING_EFFORT", effort)
    else:
        monkeypatch.delenv("JUDGE_REASONING_EFFORT", raising=False)
    requests = []

    def transport(url, body, api_key, timeout):
        payload = json.loads(body)
        requests.append(payload)
        judgment = {"verdicts": [{"atom_id": "a1", "verdict": "PASS", "evidence_kind": "code_static",
                                  "source_quote": "const value = 42;"}]}
        return json.dumps({"model": payload["model"], "usage": {
            "completion_tokens_details": {"reasoning_tokens": 0}}, "choices": [{
            "finish_reason": "stop", "message": {"content": json.dumps(judgment)}}]}).encode()

    monkeypatch.setattr(deepseek_judge, "_curl_response", transport)
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("const value = 42;")
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps({"detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "original_text": "source requirement", "atoms": [
            {"id": "a1", "contract": {"evidence": [{"kind": "code"}]}}]}]}}))
    output = tmp_path / "out"
    result = evaluate_round({"task": "T001", "checkpoint": 1, "model": "opus5.5",
        "specification": str(specification), "source": str(source), "output": str(output),
        "judge_model": judge_model, "repeats": 2, "workers": 1})
    manifest = json.loads((output / "manifest.json").read_text())
    assert result["reasoning_effort"] == manifest["reasoning_effort"] == expected
    assert "thinking" not in manifest
    assert manifest["run_identity"]["provider"]["reasoning_effort"] == effort
    assert manifest["run_identity"]["provider"]["disable_thinking"] == disable_thinking
    assert len(requests) == 2
    for request in requests:
        assert request["model"] == judge_model
        if expected == "disabled":
            assert request["thinking"] == {"type": "disabled"}
            assert "reasoning_effort" not in request
        elif expected == "not_applicable":
            assert "thinking" not in request and "reasoning_effort" not in request
        else:
            assert request["reasoning_effort"] == expected
            assert "thinking" not in request
    processes = [json.loads(path.read_text()) for path in output.rglob("judgment-process.json")]
    assert len(processes) == 2
    assert all(process["reasoning_effort"] == expected for process in processes)
    assert all(process["usage"]["completion_tokens_details"]["reasoning_tokens"] == 0 for process in processes)
