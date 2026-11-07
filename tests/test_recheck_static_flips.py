import hashlib
import json
import io
import os
from unittest.mock import patch
from uuid import uuid4
from pathlib import Path

import pytest

from app.services.deepseek_judge import invoke_deepseek_json
from scripts.merge_evidence_scores import read_channel
from scripts.plan_evaluation import plan_specification
from scripts.recheck_static_flips import recheck_flips
from scripts.static_evidence_judge import PROMPT, evaluate_round


@pytest.fixture(autouse=True)
def offline_provider_environment(monkeypatch):
    for key in os.environ:
        if key.startswith("JUDGE_") or key.startswith("DEEPSEEK_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("JUDGE_API_KEY", "offline-test-key")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://judge.invalid")


def atom(atom_id, dimension="LOGIC", kinds=("code",)):
    return {"id": atom_id, "dimension": dimension,
            "contract": {"expected": "source implementation", "input_or_trigger": "inspect implementation",
                         "evidence": [{"kind": kind} for kind in kinds]}}


def make_round(tmp_path, atoms=None, states=None, fail_repeat=None, with_plan=False):
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("const value = 42;", encoding="utf-8")
    atoms = atoms or [atom("a1")]
    specification = tmp_path / "spec.json"
    spec = {"detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "original_text": "source parent", "weight": 1, "atoms": atoms}]}}
    specification.write_text(json.dumps(spec), encoding="utf-8")
    output = tmp_path / "out"
    config = {"task": "T001", "checkpoint": 1, "model": "game-model",
              "specification": str(specification), "source": str(source),
              "output": str(output), "judge_model": "judge-v1", "timeout": 17, "workers": 1}
    if with_plan:
        plan_path = tmp_path / "plan.json"
        plan_path.write_text(json.dumps(plan_specification(spec, hashlib.sha256(specification.read_bytes()).hexdigest())))
        config["plan"] = str(plan_path)
    states = states or {}

    def baseline(work, prompt, name, judge_model, timeout, images):
        repeat = int(work.parent.name.removeprefix("repeat-"))
        if repeat == fail_repeat:
            raise RuntimeError("simulated incomplete repeat")
        requested = json.loads(prompt[len(PROMPT):])["atoms"]
        answer = {"verdicts": [{"atom_id": row["id"],
                              "verdict": states.get(row["id"], ["PASS", "UNKNOWN"])[repeat - 1],
                              "evidence_kind": "code_static", "source_quote": "const value = 42;",
                              "reasoning": "baseline"} for row in requested]}
        provider = {"id": uuid4().hex, "model": judge_model, "usage": {"total_tokens": 12},
                    "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]}
        with patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(provider).encode())):
            return invoke_deepseek_json(work, prompt, name, judge_model, timeout, images)

    evaluate_round(config, model_call=baseline)
    return config, specification, source, output


def good_model(calls):
    def model(work, prompt, name, judge_model, timeout, images):
        calls.append((work, prompt, name, judge_model, timeout, images))
        requested = json.loads(prompt[len(PROMPT):])["atoms"]
        return {"verdicts": [{"atom_id": row["id"], "verdict": "PASS",
                              "evidence_kind": "code_static", "source_quote": "const value = 42;",
                              "reasoning": "present"} for row in requested]}
    return model


def test_rechecks_completed_code_flips_without_semantic_dimension_selection(tmp_path):
    atoms = [atom("flip"), atom("stable"), atom("visual-code", "VISUAL"),
             atom("runtime", kinds=("state",))]
    config, _, _, output = make_round(tmp_path, atoms, {"stable": ["PASS", "PASS"]})
    previous_bytes = (output / "result.json").read_bytes()
    previous_channel = read_channel(output / "result.json")
    calls = []
    report = recheck_flips(config, model_call=good_model(calls))
    assert [row["atom_id"] for row in report["atoms"]] == ["flip", "visual-code"]
    assert len(calls) == 2
    for work, prompt, name, judge_model, timeout, images in calls:
        assert (name, judge_model, timeout, images) == ("recheck", "judge-v1", 17, [])
        payload = json.loads(prompt[len(PROMPT):])
        assert len(payload["atoms"]) == 1
        assert payload["source_files"] == {"index.html": "const value = 42;"}
        assert work.parent == output / "flip-recheck"
    assert report["formal_ranking"] is False
    assert report["changes_original_verdicts"] is False
    assert report["previous_result_sha256"] == hashlib.sha256(previous_bytes).hexdigest()
    assert (output / "result.json").read_bytes() == previous_bytes
    assert read_channel(output / "result.json") == previous_channel
    assert not list((output / "flip-recheck").rglob("judgment.json"))
    recheck_flips(config, model_call=good_model(calls))
    assert len(calls) == 2


@pytest.mark.parametrize("changed", ["specification", "source", "judge_model", "plan", "provider"])
def test_current_identity_drift_is_rejected_before_any_write_or_call(tmp_path, monkeypatch, changed):
    config, specification, source, output = make_round(tmp_path, with_plan=True)
    before = {str(p.relative_to(output)): p.read_bytes() for p in output.rglob("*") if p.is_file()}
    if changed == "specification":
        document = json.loads(specification.read_text())
        document["detailed_rubrics"]["rubrics"][0]["original_text"] = "changed parent"
        specification.write_text(json.dumps(document))
    elif changed == "source":
        (source / "index.html").write_text("const value = 43;")
    elif changed == "judge_model":
        config["judge_model"] = "judge-v2"
    elif changed == "plan":
        plan_path = Path(config["plan"])
        plan_path.write_text(plan_path.read_text() + "\n")
    else:
        monkeypatch.setenv("JUDGE_BASE_URL", "https://changed.invalid")
    calls = []
    with pytest.raises(ValueError, match="identity|different specification"):
        recheck_flips(config, model_call=good_model(calls))
    assert calls == []
    assert not (output / "flip-recheck").exists()
    assert {str(p.relative_to(output)): p.read_bytes() for p in output.rglob("*") if p.is_file()} == before


def test_legacy_previous_result_is_rejected_before_writes(tmp_path):
    config, _, _, output = make_round(tmp_path)
    (output / "run-identity.json").unlink()
    with pytest.raises(ValueError, match="immutable run identity"):
        recheck_flips(config, model_call=good_model([]))
    assert not (output / "flip-recheck").exists()


def test_summary_flag_cannot_invent_a_flip(tmp_path):
    config, _, _, output = make_round(tmp_path, states={"a1": ["PASS", "PASS"]})
    result_path = output / "result.json"
    result = json.loads(result_path.read_text())
    result["atoms"][0]["all_state_agreement"] = False
    result_path.write_text(json.dumps(result))
    calls = []
    assert recheck_flips(config, model_call=good_model(calls))["atoms"] == []
    assert calls == []


@pytest.mark.parametrize("incomplete", ["failed", "missing", "runtime"])
def test_missing_actual_completed_repeats_cannot_become_flips(tmp_path, incomplete):
    atoms = [atom("a1", kinds=("state",))] if incomplete == "runtime" else None
    config, _, _, output = make_round(tmp_path, atoms, fail_repeat=2 if incomplete == "failed" else None)
    if incomplete == "missing":
        for path in (output / "repeat-02").rglob("judgment.json"):
            path.unlink()
    elif incomplete == "runtime":
        result_path = output / "result.json"
        result = json.loads(result_path.read_text())
        result["atoms"][0].update(verdicts=["PASS", "FAIL"], all_state_agreement=False,
                                  completed_repeats=2, judgments_completed=True)
        result_path.write_text(json.dumps(result))
    calls = []
    assert recheck_flips(config, model_call=good_model(calls))["atoms"] == []
    assert calls == []


def test_changed_previous_result_cannot_reuse_recheck_output(tmp_path):
    config, _, _, output = make_round(tmp_path)
    calls = []
    recheck_flips(config, model_call=good_model(calls))
    prompts = {p: p.read_bytes() for p in (output / "flip-recheck").rglob("prompt.txt")}
    result_path = output / "result.json"
    result_path.write_text(result_path.read_text() + "\n")
    with pytest.raises(ValueError, match="identity changed"):
        recheck_flips(config, model_call=good_model(calls))
    assert len(calls) == 1
    assert all(p.read_bytes() == raw for p, raw in prompts.items())


def test_tampered_diagnostic_cache_is_not_silently_rejudged(tmp_path):
    config, _, _, output = make_round(tmp_path)
    calls = []
    recheck_flips(config, model_call=good_model(calls))
    cache_path = next((output / "flip-recheck").rglob("recheck-cache.json"))
    cache = json.loads(cache_path.read_text())
    cache["run_identity_sha256"] = "wrong-run"
    cache_path.write_text(json.dumps(cache))
    with pytest.raises(ValueError, match="identity mismatch"):
        recheck_flips(config, model_call=good_model(calls))
    assert len(calls) == 1


def test_model_and_validation_failures_remain_diagnostic_unknown(tmp_path):
    config, _, _, output = make_round(tmp_path, [atom("a1"), atom("a2")])
    calls = []

    def model(work, prompt, name, judge_model, timeout, images):
        calls.append(work)
        if len(calls) == 1:
            raise RuntimeError("simulated transport failure")
        return {"verdicts": [{"atom_id": "a2", "verdict": "PASS", "evidence_kind": "code_static",
                              "source_quote": "not in source"}]}

    report = recheck_flips(config, model_call=model)
    assert [row["recheck"]["verdict"] for row in report["atoms"]] == ["UNKNOWN", "UNKNOWN"]
    assert all(row["recheck"]["judgment_completed"] is False for row in report["atoms"])
    assert "simulated transport failure" in report["atoms"][0]["recheck"]["error"]
    assert "source quote differs" in report["atoms"][1]["recheck"]["error"]
    assert not list((output / "flip-recheck").rglob("recheck-cache.json"))


@pytest.mark.parametrize("changed", ["source", "result", "judgment"])
def test_mid_run_drift_blocks_report_publication(tmp_path, changed):
    config, _, source, output = make_round(tmp_path)
    calls = []
    success = good_model(calls)

    def model(*args):
        response = success(*args)
        if changed == "source":
            (source / "index.html").write_text("const value = 43;")
        elif changed == "result":
            path = output / "result.json"
            path.write_text(path.read_text() + "\n")
        else:
            path = next((output / "repeat-02").rglob("judgment.json"))
            path.unlink()
        return response

    with pytest.raises(ValueError, match="changed"):
        recheck_flips(config, model_call=model)
    assert not (output / "flip-recheck.json").exists()
