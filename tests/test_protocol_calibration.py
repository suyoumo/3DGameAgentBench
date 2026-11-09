"""Offline regressions for calibration freezing and reporting, without judge calls."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

import scripts.protocol_calibration as calibration
from app.services.evidence_contract import canonical_hash
from app.services.scene_harness import digest_files
from app.services.judge_repeat_metrics import summarize_repeats
from scripts.plan_evaluation import plan_specification


CODE = "c" * 64


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    return path


def artifact(path, base):
    return {"path": str(path.relative_to(base)), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


@pytest.fixture
def factory(tmp_path, monkeypatch):
    monkeypatch.setattr(calibration, "evaluator_fingerprint", lambda: ({}, CODE))

    def make(case_id="case1", *, task="T001", family=None, split="development", channel="static", expected="PASS", repeats=2):
        folder = tmp_path / case_id
        source = folder / "source"
        source.mkdir(parents=True)
        (source / "index.html").write_text(f"const caseName = '{case_id}'; const X = 1;")
        atom = {"id": f"{task}.cp1.C1.a1", "dimension": "LOGIC", "source_refs": [{"quote": "fixture"}],
                "contract": {"expected": "源码定义常量 X=1" if channel == "static" else "显示红色标题",
                             "input_or_trigger": "观察页面", "conditions": ["页面已加载"],
                             "evidence": [{"kind": {"static": "source", "visual": "image", "runtime": "state"}[channel]}]}}
        spec = {"detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "original_text": "fixture", "atoms": [atom]}]}}
        spec_path = write(folder / "spec.json", spec)
        spec_sha = hashlib.sha256(spec_path.read_bytes()).hexdigest()
        write(folder / "plan.json", plan_specification(spec, spec_sha))
        config = {"task": task, "checkpoint": 1, "model": "opus5.5", "judge_model": "offline-fixture",
                  "specification": "spec.json", "plan": "plan.json", "source": "source", "output": "out",
                  "repeats": repeats, "workers": 1, "max_attempts": 1}
        if channel != "static":
            captures = folder / "captures"
            (captures / "screenshots").mkdir(parents=True)
            (captures / "screenshots/after.jpg").write_bytes(b"offline-image")
            write(captures / "evidence.json", {"snapshots": [{"label": "after", "path": "after.jpg", "state": {"count": 1}}],
                                               "source_file_hashes": digest_files(source)})
            config.update(evidence_dir="captures", capture=False)
        config_path = write(folder / "config.json", config)
        review_path = folder / "review.md"
        review_path.write_text(f"Independent offline review of {case_id}; expected {expected}.")
        case = {"id": case_id, "task": task, "task_family": family or task, "atom_id": atom["id"],
                "split": split, "channel": channel, "expected": expected, "reference_author": "label-author",
                "config": artifact(config_path, tmp_path), "specification": artifact(spec_path, tmp_path),
                "input_identity": calibration.freeze_input_identity(calibration._read_config(config_path), channel)}
        case["reference_review"] = {"status": "agreed", "reviewer": "independent-reviewer",
                                    "evidence": artifact(review_path, tmp_path),
                                    "reference_sha256": calibration.reference_sha256(case)}
        return case
    return make


def manifest(tmp_path, cases, repeats=2):
    value = {"schema": "protocol-calibration/v1", "judge_model": "offline-fixture",
             "repeats": repeats, "evaluator_code_sha256": CODE, "cases": cases}
    value["manifest_sha256"] = canonical_hash(value)
    return write(tmp_path / "manifest.json", value)


def refreeze(case, tmp_path):
    config_path = tmp_path / case["config"]["path"]
    case["config"] = artifact(config_path, tmp_path)
    case["specification"] = artifact(tmp_path / case["specification"]["path"], tmp_path)
    case["input_identity"] = calibration.freeze_input_identity(calibration._read_config(config_path), case["channel"])
    case["reference_review"]["reference_sha256"] = calibration.reference_sha256(case)


def result_for(case, tmp_path, rows):
    config = calibration._read_config(tmp_path / case["config"]["path"])
    _, identity, _ = calibration._snapshot(config, case["channel"], CODE)
    result = {"run_identity": identity, "run_identity_sha256": identity["identity_sha256"],
              "judge_model": "offline-fixture", "judge_models_used": ["offline-fixture"],
              "source_sha256": case["input_identity"]["source_sha256"], "provenance_status": "verified",
              "judged_atom_ids": [case["atom_id"]],
              "atoms": [{"atom_id": case["atom_id"], "repeat_observations": rows,
                         **summarize_repeats(rows, config["repeats"])}]}
    for field in ("evaluator_code_sha256", "specification_sha256", "evaluation_plan_sha256", "evidence_sha256", "action_plan_sha256"):
        result[field] = identity[field]
    write(Path(config["output"]) / "result.json", {})
    return result


def observed(verdict="PASS", completed=True):
    return {"verdict": verdict, "judgment_completed": completed, "accepted_attempt": 1 if completed else None,
            "first_attempt": {"valid": True, "verdict": verdict} if completed else None}


def test_relative_config_paths_are_bound_to_the_config_directory(factory, tmp_path, monkeypatch):
    case = factory()
    path = manifest(tmp_path, [case])
    monkeypatch.chdir(tmp_path.parent)
    assert calibration.load_manifest(path)["cases"][0]["id"] == "case1"


@pytest.mark.parametrize("defect", ["self_review", "label_rewritten", "review_file_changed", "review_not_file"])
def test_reference_review_is_independent_hashed_and_bound_to_the_label(factory, tmp_path, defect):
    case = factory()
    if defect == "self_review": case["reference_review"]["reviewer"] = "label-author"
    if defect == "label_rewritten": case["expected"] = "FAIL"
    if defect == "review_file_changed": (tmp_path / case["reference_review"]["evidence"]["path"]).write_text("different review")
    if defect == "review_not_file": case["reference_review"]["evidence"] = "trust me"
    with pytest.raises(ValueError, match="independent|reference"):
        calibration.load_manifest(manifest(tmp_path, [case]))


@pytest.mark.parametrize("field", ["source", "specification", "config", "plan", "image"])
def test_frozen_artifact_mutation_is_rejected(factory, tmp_path, field):
    case = factory(channel="visual")
    path = manifest(tmp_path, [case])
    target = {"source": "source/index.html", "specification": "spec.json", "config": "config.json",
              "plan": "plan.json", "image": "captures/screenshots/after.jpg"}[field]
    with (tmp_path / "case1" / target).open("a") as handle: handle.write(" ")
    with pytest.raises(ValueError): calibration.load_manifest(path)


def test_action_plan_is_frozen_as_an_input(factory, tmp_path):
    case = factory(channel="visual")
    folder = tmp_path / "case1"
    config = json.loads((folder / "config.json").read_text())
    action = {"spec_sha256": case["specification"]["sha256"], "actions": [], "atom_coverage": []}
    write(folder / "actions.json", action)
    config["action_plan"] = "actions.json"
    write(folder / "config.json", config)
    refreeze(case, tmp_path)
    path = manifest(tmp_path, [case])
    with (folder / "actions.json").open("a") as handle: handle.write(" ")
    with pytest.raises(ValueError, match="action_plan_sha256"):
        calibration.load_manifest(path)


@pytest.mark.parametrize("defect", ["no_source", "capture_enabled", "labels_in_config", "extra_scored_atom"])
def test_preflight_rejects_unverified_or_unreviewed_work(factory, tmp_path, defect):
    case = factory(channel="visual")
    folder = tmp_path / "case1"
    config = json.loads((folder / "config.json").read_text())
    if defect == "no_source": config.pop("source")
    if defect == "capture_enabled": config["capture"] = True
    if defect == "labels_in_config": config["expected"] = "PASS"
    if defect == "extra_scored_atom":
        spec = json.loads((folder / "spec.json").read_text())
        extra = deepcopy(spec["detailed_rubrics"]["rubrics"][0]["atoms"][0])
        extra["id"] += "other"
        spec["detailed_rubrics"]["rubrics"][0]["atoms"].append(extra)
        write(folder / "spec.json", spec)
        write(folder / "plan.json", plan_specification(spec, hashlib.sha256((folder / "spec.json").read_bytes()).hexdigest()))
    write(folder / "config.json", config)
    with pytest.raises(ValueError):
        refreeze(case, tmp_path)
        calibration.load_manifest(manifest(tmp_path, [case]))


@pytest.mark.parametrize("leak", ["task", "family", "source"])
def test_holdout_separation_includes_families_and_duplicate_products(factory, tmp_path, leak):
    first = factory("development", task="T001", family="family1")
    second = factory("heldout", task="T001" if leak == "task" else "T002",
                     family="family1" if leak == "family" else "family2", split="heldout")
    if leak == "source":
        (tmp_path / "heldout/source/index.html").write_bytes((tmp_path / "development/source/index.html").read_bytes())
        refreeze(second, tmp_path)
    with pytest.raises(ValueError, match="leaks across"):
        calibration.load_manifest(manifest(tmp_path, [first, second]))


def test_nested_output_directories_are_not_independent_cases(factory, tmp_path):
    first, second = factory("one"), factory("two")
    path = tmp_path / "two/config.json"
    config = json.loads(path.read_text()); config["output"] = "../one/out/nested"
    write(path, config); refreeze(second, tmp_path)
    with pytest.raises(ValueError, match="nest output"):
        calibration.load_manifest(manifest(tmp_path, [first, second]))


@pytest.mark.parametrize("count", [True, 1, 0, 2.5])
def test_invalid_manifest_repeat_budget_is_rejected(factory, tmp_path, count):
    with pytest.raises(ValueError, match="repeats"):
        calibration.load_manifest(manifest(tmp_path, [factory()], repeats=count))


def test_provider_policy_change_cannot_start_an_already_reviewed_run(factory, tmp_path, monkeypatch):
    case = factory()
    path = manifest(tmp_path, [case])
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "changed-after-review")
    with pytest.raises(ValueError, match="run_identity_sha256"):
        calibration.run(path)


def test_two_retained_repeats_cannot_satisfy_a_three_repeat_manifest(factory, tmp_path, monkeypatch):
    case = factory(repeats=3)
    path = manifest(tmp_path, [case], repeats=3)
    frozen = calibration.load_manifest(path)
    result = result_for(case, tmp_path, [observed(), observed(), observed()])
    result["run_identity"]["effective_config"]["repeats"] = 2
    result["run_identity"]["identity_sha256"] = canonical_hash({k: v for k, v in result["run_identity"].items() if k != "identity_sha256"})
    result["atoms"][0].update(summarize_repeats([observed(), observed()], 2))
    result["atoms"][0]["repeat_observations"] = [observed(), observed()]
    monkeypatch.setattr(calibration, "read_channel", lambda _: deepcopy(result))
    calibration._receipt(path, frozen, create=True)
    with pytest.raises(ValueError, match="configuration/run identity"):
        calibration.report(path)


@pytest.mark.parametrize("rows,observed_value,successful,stable", [
    ([observed("UNKNOWN", False), observed("UNKNOWN", False)], "UNJUDGED", 0, 0),
    ([observed(), observed("UNKNOWN", False)], "PARTIAL", 1, 0),
    ([observed(), observed("FAIL")], "FLIP", 2, 0),
    ([observed("UNKNOWN"), observed("UNKNOWN")], "UNKNOWN", 2, 1),
])
def test_denominators_distinguish_host_preflight_partial_flip_and_real_unknown(factory, tmp_path, monkeypatch,
                                                                            rows, observed_value, successful, stable):
    case = factory(expected="UNKNOWN")
    path = manifest(tmp_path, [case]); frozen = calibration.load_manifest(path)
    result = result_for(case, tmp_path, rows)
    monkeypatch.setattr(calibration, "read_channel", lambda _: deepcopy(result))
    calibration._receipt(path, frozen, create=True)
    report = calibration.report(path)
    group = report["groups"]["development/static"]
    assert report["cases"][0]["observed"] == observed_value
    assert report["cases"][0]["production_verdict"] == "UNKNOWN"
    assert group["expected_judgments"] == 2
    assert group["successful_judgments"] == successful
    assert group["missing_judgments"] == 2 - successful
    assert group["stable_atom_count"] == stable
    assert group["reference_matches"] == (1 if observed_value == "UNKNOWN" else 0)
    assert report["accuracy_claim_supported"] is False


def test_result_metadata_cannot_overwrite_reference_label_or_split(factory, tmp_path, monkeypatch):
    case = factory(expected="FAIL")
    path = manifest(tmp_path, [case]); frozen = calibration.load_manifest(path)
    result = result_for(case, tmp_path, [observed(), observed()])
    result["atoms"][0].update(expected="PASS", split="heldout", task="different")
    monkeypatch.setattr(calibration, "read_channel", lambda _: deepcopy(result))
    calibration._receipt(path, frozen, create=True)
    report = calibration.report(path)
    assert report["cases"][0]["expected"] == "FAIL"
    assert report["cases"][0]["split"] == "development"
    assert report["groups"]["development/static"]["false_pass"] == 1
    assert report["groups"]["development/static"]["reference_matches"] == 0


def test_pending_cases_remain_in_planned_denominators(factory, tmp_path):
    value = calibration.report(manifest(tmp_path, [factory(expected="UNKNOWN")]))
    group = value["groups"]["development/static"]
    assert group["expected_judgments"] == group["missing_judgments"] == 2
    assert group["reference_match_rate_fully_judged"] is None
    assert group["reference_matches"] == 0


def test_results_cannot_predate_the_manifest_run_receipt(factory, tmp_path):
    case = factory(); path = manifest(tmp_path, [case])
    result_for(case, tmp_path, [observed(), observed()])
    with pytest.raises(ValueError, match="predate"):
        calibration.run(path)
    with pytest.raises(ValueError, match="pre-execution"):
        calibration.report(path)


def test_frozen_run_executes_development_before_holdout(factory, tmp_path, monkeypatch):
    held = factory("held", task="T002", split="heldout")
    dev = factory("dev", task="T001")
    path = manifest(tmp_path, [held, dev]); calls = []
    monkeypatch.setitem(calibration.JUDGES, "static", lambda config: calls.append(config["task"]))
    calibration.run(path)
    assert calls == ["T001", "T002"]
    assert path.with_name(path.name + ".run.json").exists()


@pytest.mark.parametrize("mutation", ["manifest", "config", "code"])
def test_mutation_during_a_run_stops_before_the_next_case(factory, tmp_path, monkeypatch, mutation):
    cases = [factory("first", task="T001"), factory("second", task="T002", split="heldout")]
    path = manifest(tmp_path, cases); calls = []
    def judge(config):
        calls.append(config["task"])
        if mutation == "manifest":
            changed = json.loads(path.read_text()); changed["judge_model"] = "another"
            changed["manifest_sha256"] = canonical_hash({k: v for k, v in changed.items() if k != "manifest_sha256"})
            write(path, changed)
        elif mutation == "config":
            with (tmp_path / "second/config.json").open("a") as handle: handle.write(" ")
        else:
            monkeypatch.setattr(calibration, "evaluator_fingerprint", lambda: ({}, "d" * 64))
    monkeypatch.setitem(calibration.JUDGES, "static", judge)
    with pytest.raises(ValueError): calibration.run(path)
    assert calls == ["T001"]


def test_public_freeze_accepts_a_config_file(factory, tmp_path):
    case = factory()
    assert calibration.freeze_input_identity(tmp_path / case["config"]["path"], "static") == case["input_identity"]


@pytest.mark.parametrize("chunk_size", [True, 0, 2, "1"])
def test_calibration_rejects_non_single_atom_policy(factory, tmp_path, chunk_size):
    case = factory()
    config_path = tmp_path / case["config"]["path"]
    config = json.loads(config_path.read_text())
    config["chunk_size"] = chunk_size
    write(config_path, config)
    with pytest.raises(ValueError, match="single-atom"):
        calibration.freeze_input_identity(config_path, "static")


def test_retained_result_cannot_add_judged_atoms(factory, tmp_path, monkeypatch):
    case = factory()
    path = manifest(tmp_path, [case]); frozen = calibration.load_manifest(path)
    result = result_for(case, tmp_path, [observed(), observed()])
    result["judged_atom_ids"].append("unexpected")
    monkeypatch.setattr(calibration, "read_channel", lambda _: deepcopy(result))
    calibration._receipt(path, frozen, create=True)
    with pytest.raises(ValueError, match="judged atoms"):
        calibration.report(path)


@pytest.mark.parametrize("channel", ["static", "visual", "runtime"])
def test_frozen_identity_matches_real_channel_entrypoints_without_remote_calls(factory, tmp_path, monkeypatch, channel):
    import app.services.evaluation_identity as identities
    import scripts.static_evidence_judge as static
    import scripts.native_visual_judge as visual
    import scripts.runtime_evidence_judge as runtime
    for module in (identities, static, visual, runtime):
        monkeypatch.setattr(module, "evaluator_fingerprint", lambda: ({}, CODE))
    case = factory(channel=channel)
    path = manifest(tmp_path, [case])
    judge = {"static": static.evaluate_round, "visual": visual.evaluate_visual,
             "runtime": runtime.evaluate_runtime}[channel]
    def offline_failure(*args, **kwargs):
        raise RuntimeError("offline fixture; no remote call")
    monkeypatch.setitem(calibration.JUDGES, channel, lambda config: judge(config, model_call=offline_failure))
    value = calibration.run(path)
    group = value["groups"][f"development/{channel}"]
    assert group["expected_judgments"] == group["missing_judgments"] == 2
    assert value["cases"][0]["observed"] == "UNJUDGED"
