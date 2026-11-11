import hashlib
import json
import io
import os
from unittest.mock import patch
from uuid import uuid4
from pathlib import Path
import shutil

import pytest

from app.services.deepseek_judge import invoke_deepseek_json
from app.services.scene_harness import digest_files
from diagnostic_test_support import observation
from scripts import judge_quality_pilot as pilot
from scripts.native_visual_judge import evaluate_visual
from scripts.plan_evaluation import plan_specification
from scripts.runtime_evidence_judge import evaluate_runtime
from scripts.static_evidence_judge import evaluate_round, write_json
from test_release_readiness import ready_input


def forbidden(*args, **kwargs):
    raise AssertionError("offline pilot mode invoked a judge/capture")


@pytest.fixture
def archive(tmp_path, monkeypatch):
    for key in os.environ:
        if key.startswith("JUDGE_") or key.startswith("DEEPSEEK_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("JUDGE_API_KEY", "offline-test-key")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://judge.invalid")

    def provider_call(work, prompt, name, model, timeout, images, answer):
        response = {"id": uuid4().hex, "model": model, "usage": {"total_tokens": 12},
                    "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]}
        with patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(response).encode())):
            return invoke_deepseek_json(work, prompt, name, model, timeout, images)

    def make(*, kinds=("code", "image", "state"), image_verdicts=("PASS", "PASS"),
             original_rubrics=None, empty_parent_ids=(), scope=None):
        root = tmp_path / "pilot"
        task, variant = root / "T001", root / "T001/candidate"
        variant.mkdir(parents=True)
        source = tmp_path / "source"
        source.mkdir()
        (source / "index.html").write_text("<script>const fixed = 1;</script>")
        evidence_dir = tmp_path / "capture"
        (evidence_dir / "screenshots").mkdir(parents=True)
        (evidence_dir / "screenshots/title.jpg").write_bytes(b"image fixture")
        write_json(evidence_dir / "evidence.json", {"snapshots": [
            {"label": "title", "path": "title.jpg", "state": {"ready": True}}],
            "source_file_hashes": digest_files(source), "evidence_sha256": "fixture"})
        spec = {"detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "original_text": "frozen pilot", "weight": 1,
            "atoms": [{"id": f"T001.cp1.C1.{kind}", "dimension": "LOGIC", "contract": {
                "expected": "ready", "input_or_trigger": "观察当前画面或状态", "evidence": [{"kind": kind}]}}
                for kind in kinds]}]}}
        if original_rubrics is not None:
            spec["input"] = {"rubrics": original_rubrics}
        spec["detailed_rubrics"]["rubrics"].extend(
            {"criterion_id": pid, "original_text": "unsplit parent", "weight": 1, "atoms": []}
            for pid in empty_parent_ids)
        if scope is not None:
            spec["scope"] = scope
        write_json(task / "specification.json", spec)
        plan = plan_specification(spec, hashlib.sha256((task / "specification.json").read_bytes()).hexdigest())
        write_json(task / "evaluation-plan.json", plan)

        def static(work, prompt, name, model, timeout, images):
            answer = {"verdicts": [{"atom_id": "T001.cp1.C1.code", "verdict": "PASS", "evidence_kind": "code_static",
                                    "source_quote": "const fixed = 1;", "reasoning": "exact source"}]}
            return provider_call(work, prompt, name, model, timeout, images, answer)

        def observed(work, prompt, name, model, timeout, images):
            repeat = next(int(p.removeprefix("repeat-")) for p in work.parts if p.startswith("repeat-"))
            verdict = image_verdicts[repeat - 1] if "visual" in work.parts else "PASS"
            answer = observation(verdict, label="title", reasoning="captured observation")
            if verdict == "FAIL":
                answer["failure_evidence"] = {
                    "basis": "observed_counterexample", "contract_quote": "ready",
                    "observed_violation": "The visible state contradicts ready.",
                    "preconditions": "The required passive observation is available.",
                    "why_not_pending": "This tests a present state, not an eventual transition."}
            return provider_call(work, prompt, name, model, timeout, images, answer)

        for name, invoke, model in (("static", evaluate_round, static), ("visual", evaluate_visual, observed),
                                     ("runtime", evaluate_runtime, observed)):
            config = {"task": "T001", "checkpoint": 1, "model": "opus5.5", "judge_model": "local-test",
                      "source": str(source), "specification": str(task / "specification.json"),
                      "plan": str(task / "evaluation-plan.json"), "output": str(variant / name),
                      "workers": 1, "repeats": 2}
            if name != "static":
                config.update(evidence_dir=str(evidence_dir), capture=False)
            write_json(variant / f"{name}-config.json", config)
            invoke(config, model_call=model)
        write_json(root / "judgment-summary.json", {"elapsed_seconds": 123, "original": True})
        write_json(variant / "merged.json", {"old_summary": "must not be read as truth or overwritten"})
        return root, variant, evidence_dir
    return make


def disable_judging(monkeypatch):
    for name in ("evaluate_round", "evaluate_visual", "evaluate_runtime"):
        monkeypatch.setattr(pilot, name, forbidden)


@pytest.mark.parametrize("missing", ["static", "visual", "runtime"])
def test_preflight_finds_missing_config_without_remote_calls(archive, monkeypatch, missing):
    root, variant, _ = archive()
    (variant / f"{missing}-config.json").unlink()
    disable_judging(monkeypatch)
    result = pilot.preflight(root)
    assert result["ok"] is False
    assert len(result["rows"]) == 1
    assert result["rows"][0]["channels"][missing]["status"] == "INVALID"
    assert "No such file" in result["rows"][0]["channels"][missing]["reason"]
    assert not (root / "quality-status.json").exists()


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("workers", 3, "workers"), ("repeats", 1, "repeats"),
    ("judge_model", "changed-judge", "effective configuration"),
    ("checkpoint", 2, "checkpoint"),
])
def test_preflight_rejects_unsafe_or_changed_config(archive, field, value, reason):
    root, variant, _ = archive()
    path = variant / "visual-config.json"
    config = json.loads(path.read_text())
    write_json(path, {**config, field: value})
    result = pilot.preflight(root)
    assert not result["ok"]
    assert reason in result["rows"][0]["channels"]["visual"]["reason"]


def test_stale_screenshot_is_rejected_using_actual_bytes(archive, monkeypatch):
    root, _, evidence = archive()
    (evidence / "screenshots/title.jpg").write_bytes(b"new pixels without new identity")
    disable_judging(monkeypatch)
    result = pilot.preflight(root)
    assert not result["ok"]
    assert "evidence_sha256 differs" in result["rows"][0]["channels"]["visual"]["reason"]
    report = pilot.quality_report(root)["rows"][0]
    assert report["completed_atoms"] == 1
    assert report["missing_atoms"] == 2
    assert report["verdict_counts"] == {"PASS": 1, "FAIL": 0, "UNKNOWN": 2}


def test_plan_bound_to_other_spec_fails_before_any_run(archive, monkeypatch):
    root, variant, _ = archive()
    path = variant.parent / "evaluation-plan.json"
    plan = json.loads(path.read_text())
    write_json(path, {**plan, "spec_sha256": "wrong"})
    disable_judging(monkeypatch)
    with pytest.raises(ValueError, match="plan specification hash"):
        pilot.run(root)


def test_stable_unknown_remains_unknown_not_failure(archive):
    root, _, _ = archive(image_verdicts=("UNKNOWN", "UNKNOWN"))
    row = pilot.quality_report(root)["rows"][0]
    assert row["completed_atoms"] == 3
    assert row["verdict_counts"] == {"PASS": 2, "FAIL": 0, "UNKNOWN": 1}
    assert row["evidence_coverage"] == pytest.approx(2 / 3)
    assert row["raw_stability"]["rate"] == 1
    assert row["raw_stability"]["definitive_atoms"] == 2
    assert row["formal_ranking"] is False
    assert row["status"] == row["execution_status"] == "DIAGNOSTIC_COMPLETE"
    assert row["processing_completed"] is row["judgment_completed"] is True
    assert row["usable_signal"] is True
    visual = row["channels"]["visual"]
    assert visual["first_attempt_recorded_judgments"] == 2
    assert visual["first_attempt_validity_rate"] == 1
    assert visual["first_attempt_fully_judged_atoms"] == 1
    assert visual["first_attempt_stability"] == visual["final_stability"] == 1
    assert visual["repair_assisted_repeats"] == 0
    assert "首次有效率 100.0%" in (root / "quality-status.md").read_text()


def test_optional_resource_scan_failure_does_not_change_quality_conclusion(archive, monkeypatch):
    root, _, _ = archive()
    before = pilot.quality_report(root)
    def broken(*args, **kwargs):
        raise OSError("receipt scan unavailable")
    monkeypatch.setattr("app.services.evaluation_record.summarize_evaluation", broken)
    after = pilot.quality_report(root)
    assert after["status"] == before["status"]
    assert after["rows"][0]["verdict_counts"] == before["rows"][0]["verdict_counts"]
    assert after["rows"][0]["channels"]["static"]["resources"]["record_issues"]
    assert "调用统计暂不可用" in (root / "quality-status.md").read_text()


def test_flips_use_raw_repeats_and_missing_judgments_do_not_count(archive):
    root, variant, _ = archive(image_verdicts=("PASS", "FAIL"))
    row = pilot.quality_report(root)["rows"][0]
    assert row["raw_stability"]["rate"] == pytest.approx(2 / 3)
    assert row["verdict_counts"]["UNKNOWN"] == 1
    assert row["channels"]["visual"]["flips"][0]["verdicts"] == ["PASS", "FAIL"]
    next(p for p in (variant / "visual").rglob("judgment.json") if p.parent.name == "repeat-02").unlink()
    row = pilot.quality_report(root)["rows"][0]
    assert row["completed_atoms"] == 2 and row["missing_atoms"] == 1
    assert row["raw_stability"]["rate"] == 1
    assert row["channels"]["visual"]["missing_judgments"] == 1


def test_all_green_diagnostic_does_not_trust_ready_summary(archive):
    root, variant, _ = archive()
    document = ready_input()
    document.update(status="READY", quality_ready=True, formal_ranking=True)
    write_json(variant.parent / "release-input.json", document)
    report = pilot.quality_report(root)
    row = report["rows"][0]
    assert row["status"] == "DIAGNOSTIC_COMPLETE"
    assert row["evidence_coverage"] == 1 and row["raw_stability"]["rate"] == 1
    assert row["formal_ranking"] is report["formal_ranking"] is False
    release = report["release_checks"][0]
    assert release["status"] == "REVIEW_REQUIRED" and release["formal_ranking"] is False
    assert any("artifacts:" in reason for reason in release["failed_reasons"])
    assert "summary_diagnostic_reasons" not in release
    assert report["status"] == "DIAGNOSTIC_COMPLETE"


def test_visual_runtime_only_pilot_is_not_skipped_when_static_result_missing(archive):
    root, variant, _ = archive(kinds=("image", "state"))
    shutil.rmtree(variant / "static")
    report = pilot.quality_report(root)
    assert len(report["rows"]) == 1
    row = report["rows"][0]
    assert row["completed_atoms"] == 2 and row["atom_count"] == 2
    assert row["channels"]["static"]["result_status"] == "NOT_REQUIRED"
    assert row["channels"]["static"]["expected_judgments"] == 0
    assert row["status"] == "DIAGNOSTIC_COMPLETE"


def test_modes_are_offline_and_preserve_every_archived_file(archive, monkeypatch, capsys):
    root, _, _ = archive()
    original = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}
    disable_judging(monkeypatch)
    assert pilot.main([str(root), "--preflight-only"]) == 0
    assert set(p for p in root.rglob("*") if p.is_file()) == set(original)
    assert pilot.main([str(root), "--report-only"]) == 0
    assert {p.name for p in root.iterdir() if p.name.startswith("quality-status")} == {"quality-status.json", "quality-status.md"}
    for path, (content, mtime) in original.items():
        assert path.read_bytes() == content
        assert path.stat().st_mtime_ns == mtime
    capsys.readouterr()


def test_original_run_return_shape_and_default_report(archive, monkeypatch):
    root, variant, _ = archive()
    old_summary = (root / "judgment-summary.json").read_bytes()
    old_merged = (variant / "merged.json").read_bytes()
    for name, invoke in (("evaluate_round", evaluate_round), ("evaluate_visual", evaluate_visual),
                          ("evaluate_runtime", evaluate_runtime)):
        monkeypatch.setattr(pilot, name, lambda config, call=invoke: call(config, model_call=forbidden))
    rows = pilot.run(root)  # Every judgment comes from the existing, verified cache.
    assert isinstance(rows, list) and len(rows) == 1
    assert rows[0]["task"] == "T001" and "elapsed_seconds" in rows[0]
    assert (root / "quality-status.json").is_file()
    assert (root / "judgment-summary.json").read_bytes() == old_summary
    assert (variant / "merged.json").read_bytes() == old_merged
    assert not root.with_name(root.name + "-resume-archives").exists()


@pytest.mark.parametrize("location", ["root", "task", "variant"])
def test_open_independent_conflict_quarantines_score_without_erasing_completed_execution(archive, location):
    root, variant, _ = archive()
    directory = {"root": root, "task": variant.parent, "variant": variant}[location]
    write_json(directory / "conflict-review.json", {
        "task": "T001", "variant": "candidate", "atom_id": "T001.cp1.C1.code",
        "original_step_verdicts": ["PASS", "PASS"], "review_status": "OPEN_EVIDENCE_GAP",
        "review_verdict": "UNKNOWN", "open_issue": "unverified clock-dependent sampling"})
    report = pilot.quality_report(root)
    row = report["rows"][0]
    assert row["execution_status"] == "DIAGNOSTIC_COMPLETE"
    assert row["verdict_counts"] == {"PASS": 3, "FAIL": 0, "UNKNOWN": 0}
    assert row["raw_stability"]["rate"] == 1
    assert row["independent_review_status"] == "OPEN"
    assert row["status"] == report["status"] == "DIAGNOSTIC_COMPLETE"
    assert row["processing_completed"] is row["judgment_completed"] is True
    assert row["score_exclusions"][0]["atom_id"] == "T001.cp1.C1.code"
    assert row["scoring_verdict_counts"] == {"PASS": 2, "FAIL": 0, "UNKNOWN": 1}
    assert row["scoring"]["score_lower"] == 0 and row["scoring"]["score_upper"] == 1
    assert row["conflict_reviews"][0]["atom_id"] == "T001.cp1.C1.code"
    assert any("unverified clock" in action for action in row["next_actions"])
    assert "OPEN_EVIDENCE_GAP" in (root / "quality-status.md").read_text()


def test_preflight_counts_planned_slots_and_unsupported_without_endpoint_check(archive):
    root, _, _ = archive(kinds=("code", "audio"))
    report = pilot.preflight(root)
    assert report["ok"] is True and report["remote_calls"] == 0
    assert report["endpoint_checked"] is False
    row = report["rows"][0]
    assert row["planned_atoms"] == 2 and row["unsupported_atoms"] == 1
    assert row["channels"]["static"]["expected_judgments"] == 2
    assert row["channels"]["visual"]["expected_judgments"] == 0
    assert row["channels"]["runtime"]["expected_judgments"] == 0


def test_preflight_reports_missing_actual_screenshot(archive):
    root, _, evidence = archive()
    (evidence / "screenshots/title.jpg").unlink()
    report = pilot.preflight(root)
    assert not report["ok"]
    assert "title.jpg" in report["rows"][0]["channels"]["visual"]["reason"]


def test_runtime_config_requires_explicit_evidence_dir_before_judging(archive):
    root, variant, _ = archive()
    path = variant / "runtime-config.json"
    config = json.loads(path.read_text())
    del config["evidence_dir"]
    write_json(path, config)
    report = pilot.preflight(root)
    assert not report["ok"]
    assert "missing config field: evidence_dir" in report["rows"][0]["channels"]["runtime"]["reason"]


def test_interrupted_default_run_still_writes_read_only_status(archive, monkeypatch):
    root, _, _ = archive()
    monkeypatch.setattr(pilot, "evaluate_round", forbidden)
    with pytest.raises(AssertionError, match="offline pilot"):
        pilot.run(root)
    assert (root / "quality-status.json").is_file()


def test_resume_archives_failed_process_bytes_before_they_are_overwritten(archive, monkeypatch):
    root, variant, _ = archive()
    cache = next((variant / "static").rglob("judgment.json"))
    accepted_cache = cache.read_bytes()
    cache.unlink()
    process = cache.parent / "judgment-process.json"
    failed_bytes = b'{"status":"failed","error":"host rejected the response"}\n'
    process.write_bytes(failed_bytes)
    raw = cache.parent / "raw-response.txt"
    raw.write_bytes(b"original truncated response\x00\xff")
    archived_root = root.with_name(root.name + "-resume-archives")
    pilot.preflight(root)
    pilot.quality_report(root)
    assert not archived_root.exists()  # Read-only modes never trigger archival.

    def resume(config):
        manifests = list(archived_root.glob("*/manifest.json"))
        assert len(manifests) == 1  # The complete copy exists before invoking the judge.
        process.write_bytes(b'{"status":"completed","model":"local-test"}')
        raw.write_bytes(b"new response would have destroyed the original")
        cache.write_bytes(accepted_cache)
        return json.loads((variant / "static/result.json").read_text())

    monkeypatch.setattr(pilot, "evaluate_round", resume)
    monkeypatch.setattr(pilot, "evaluate_visual", lambda config: json.loads((variant / "visual/result.json").read_text()))
    monkeypatch.setattr(pilot, "evaluate_runtime", lambda config: json.loads((variant / "runtime/result.json").read_text()))
    pilot.run(root)
    manifests = list(archived_root.glob("*/manifest.json"))
    assert len(manifests) == 1
    manifest = json.loads(manifests[0].read_text())
    destination = Path(manifest["archive_directory"])
    copied_process = destination / process.relative_to(variant / "static")
    copied_raw = destination / raw.relative_to(variant / "static")
    assert copied_process.read_bytes() == failed_bytes
    assert copied_raw.read_bytes() == b"original truncated response\x00\xff"
    assert copied_process.stat().st_ino != process.stat().st_ino
    assert manifest["copy_verified"] is True
    assert manifest["original_run_identity"] == json.loads((variant / "static/run-identity.json").read_text())
    for relative, digest in manifest["file_sha256"].items():
        assert hashlib.sha256((destination / relative).read_bytes()).hexdigest() == digest
    report = json.loads((root / "quality-status.json").read_text())
    assert report["rows"][0]["resume_archives"][0]["archive_directory"] == str(destination)
    assert str(destination) in (root / "quality-status.md").read_text()


def test_archive_copy_failure_prevents_judge_invocation(archive, monkeypatch):
    root, variant, _ = archive()
    next((variant / "static").rglob("judgment.json")).unlink()
    calls = []

    def no_space(*args, **kwargs):
        raise OSError("resume copy failed: disk full")

    monkeypatch.setattr(pilot.shutil, "copytree", no_space)
    for name in ("evaluate_round", "evaluate_visual", "evaluate_runtime"):
        monkeypatch.setattr(pilot, name, lambda config: calls.append(config))
    with pytest.raises(OSError, match="resume copy failed"):
        pilot.run(root)
    assert calls == []


@pytest.mark.parametrize(("kind", "required"), [("code", "static"), ("image", "visual"), ("state", "runtime")])
def test_single_channel_needs_no_unused_configuration_result_or_capture(archive, monkeypatch, kind, required):
    root, variant, evidence = archive(kinds=(kind,))
    for name in pilot.CHANNELS:
        if name != required:
            (variant / f"{name}-config.json").unlink()
            shutil.rmtree(variant / name)
    if required == "static":
        shutil.rmtree(evidence)
    assert pilot.preflight(root)["ok"] is True
    invokes = {"static": evaluate_round, "visual": evaluate_visual, "runtime": evaluate_runtime}
    for name, attr in (("static", "evaluate_round"), ("visual", "evaluate_visual"), ("runtime", "evaluate_runtime")):
        monkeypatch.setattr(pilot, attr, (
            lambda config, invoke=invokes[name]: invoke(config, model_call=forbidden)) if name == required else forbidden)
    rows = pilot.run(root)
    assert len(rows) == 1  # A runtime-config is not required to discover this variant.
    report = pilot.quality_report(root)
    row = report["rows"][0]
    assert row["status"] == "DIAGNOSTIC_COMPLETE"
    assert row["processing_completed"] is row["judgment_completed"] is True
    assert row["completed_atoms"] == 1 and row["missing_atoms"] == 0
    for name in set(pilot.CHANNELS) - {required}:
        assert row["channels"][name]["status"] == row["channels"][name]["result_status"] == "NOT_REQUIRED"
        assert row["channels"][name]["expected_judgments"] == 0
        assert not (variant / name).exists()


@pytest.mark.parametrize("verdicts", [("UNKNOWN", "UNKNOWN"), ("PASS", "FAIL")])
def test_complete_without_usable_signal_is_inconclusive(archive, verdicts):
    root, _, _ = archive(kinds=("image",), image_verdicts=verdicts)
    report = pilot.quality_report(root)
    row = report["rows"][0]
    assert row["processing_completed"] is row["judgment_completed"] is True
    assert row["execution_status"] == "DIAGNOSTIC_COMPLETE"
    assert row["status"] == report["status"] == "INCONCLUSIVE"
    assert row["usable_signal"] is False
    assert row["missing_atoms"] == 0
    assert row["scoring"]["score_lower"] == 0 and row["scoring"]["score_upper"] == 1
    assert row["raw_stability"]["rate"] == (1 if verdicts[0] == verdicts[1] else 0)


@pytest.mark.parametrize("mixed", [True, False])
def test_unsupported_diagnostic_is_handled_without_judge_repeats_or_unused_channels(archive, monkeypatch, mixed):
    root, variant, _ = archive(kinds=("code", "audio") if mixed else ("audio",))
    required = {"static"} if mixed else set()
    for name in set(pilot.CHANNELS) - required:
        (variant / f"{name}-config.json").unlink()
        shutil.rmtree(variant / name)
    disable_judging(monkeypatch)
    if mixed:
        monkeypatch.setattr(pilot, "evaluate_round", lambda config: evaluate_round(config, model_call=forbidden))
    assert pilot.preflight(root)["ok"] is True
    assert len(pilot.run(root)) == 1
    report = pilot.quality_report(root)
    row = report["rows"][0]
    assert row["processing_completed"] is True and row["judgment_completed"] is False
    assert row["status"] == ("DIAGNOSTIC_COMPLETE" if mixed else "INCONCLUSIVE")
    assert row["usable_signal"] is mixed and row["missing_atoms"] == 0
    assert row["capability_unavailable_atoms"] == 1
    atom = next(a for a in row["atoms"] if a["atom_id"].endswith(".audio"))
    assert atom["processing_completed"] is True and atom["judgments_completed"] is False
    assert atom["disposition"]["kind"] == "capability_unavailable"
    assert atom["disposition"]["specification_sha256"] == pilot._sha(variant.parent / "specification.json")
    assert atom["raw_verdicts_by_channel"] == {} and atom["expected_judgments"] == 0
    assert atom["stable"] is None
    assert row["raw_stability"]["completed_atoms"] == int(mixed)
    assert row["scoring"]["score_lower"] == 0 and row["scoring"]["score_upper"] == 1


def test_unused_corrupt_configuration_and_result_do_not_invalidate_required_judgments(archive):
    root, variant, _ = archive(kinds=("code",))
    (variant / "visual-config.json").write_text("{broken")
    (variant / "runtime/result.json").write_text("{broken")
    assert pilot.preflight(root)["ok"] is True
    report = pilot.quality_report(root)
    assert report["rows"][0]["errors"] == []
    assert report["status"] == "DIAGNOSTIC_COMPLETE"


@pytest.mark.parametrize("packet", ["{broken", '["bad record"]', '{"conflicts": "bad collection"}',
                                  '{"atom_id": "T001.cp1.C1.code", "review_verdict": []}'])
def test_optional_quality_packet_errors_are_notes_not_execution_errors(archive, packet):
    root, variant, _ = archive()
    (variant / "conflict-review.json").write_text(packet)
    report = pilot.quality_report(root)
    row = report["rows"][0]
    assert row["errors"] == []
    assert row["status"] == row["execution_status"] == "DIAGNOSTIC_COMPLETE"
    assert row["quality_notes"][0]["status"] == "invalid"
    assert row["completed_atoms"] == 3 and row["verdict_counts"]["PASS"] == 3


def test_legacy_items_review_preserves_valid_conflicts_and_quarantines_only_relevant_scores(archive):
    root, variant, _ = archive()
    write_json(variant / "conflict-review.json", {"items": [
        "malformed optional sibling",
        {"task": "T001", "atom_id": "T001.cp1.C1.code", "review_verdict": "FAIL",
         "status": "OPEN_CONFLICT_BLOCK_RELEASE", "reason": "Source evidence contradicts the accepted judgment."},
        {"task": "T001", "atom_id": "T001.cp1.C1.image", "review_verdict": "FAIL",
         "review_status": "RESOLVED", "reason": "Confirmed incorrect PASS."},
    ]})
    report = pilot.quality_report(root)
    row = report["rows"][0]
    assert row["verdict_counts"] == {"PASS": 3, "FAIL": 0, "UNKNOWN": 0}
    assert row["scoring_verdict_counts"] == {"PASS": 1, "FAIL": 0, "UNKNOWN": 2}
    assert row["judgment_completed"] is True and row["usable_signal"] is True
    assert len(row["score_exclusions"]) == 2 and row["quality_notes"][0]["status"] == "invalid"
    assert row["scoring"]["score"] is None
    assert row["scoring"]["score_available"] is False


def test_open_conflict_on_valid_unknown_cannot_be_scored_as_zero(archive):
    root, variant, _ = archive(image_verdicts=("UNKNOWN", "UNKNOWN"))
    write_json(variant / "conflict-review.json", {"items": [
        {"task": "T001", "atom_id": "T001.cp1.C1.image", "review_verdict": "UNKNOWN",
         "status": "OPEN_CONFLICT_BLOCK_RELEASE", "reason": "The evidence scope is disputed."},
    ]})
    row = pilot.quality_report(root)["rows"][0]
    assert row["judgment_completed"] is True
    assert row["verdict_counts"] == row["scoring_verdict_counts"] == {
        "PASS": 2, "FAIL": 0, "UNKNOWN": 1}
    assert row["score_exclusions"][0]["original_verdict"] == "UNKNOWN"
    assert row["scoring"]["score"] is None
    assert row["scoring"]["score_available"] is False
    assert row["scoring"]["score_lower"] == 0 and row["scoring"]["score_upper"] == 1


def test_parent_fail_does_not_hide_completed_siblings_or_capability_disposition(archive):
    root, _, _ = archive(kinds=("code", "image", "state", "audio"), image_verdicts=("FAIL", "FAIL"))
    row = pilot.quality_report(root)["rows"][0]
    assert row["completed_atoms"] == 3 and row["atom_count"] == 4
    assert row["missing_atoms"] == 0 and row["capability_unavailable_atoms"] == 1
    assert row["processing_completed"] is True and row["judgment_completed"] is False
    for name in pilot.CHANNELS:
        assert row["channels"][name]["completed_judgments"] == 2
    assert row["scoring"]["score"] == 0
    parent = row["scoring"]["parents"][0]
    assert parent["processing_completed"] is True and parent["judgments_completed"] is False


def test_missing_required_reply_remains_incomplete_even_after_parent_fail(archive):
    root, variant, _ = archive(image_verdicts=("FAIL", "FAIL"))
    next(p for p in (variant / "runtime").rglob("judgment.json") if p.parent.name == "repeat-02").unlink()
    row = pilot.quality_report(root)["rows"][0]
    assert row["processing_completed"] is row["judgment_completed"] is False
    assert row["missing_atoms"] == 1 and row["execution_status"] == "INCOMPLETE"
    assert row["scoring"]["parents"][0]["verdict"] == "FAIL"
    assert row["scoring"]["score_lower"] == row["scoring"]["score_upper"] == 0
    assert row["scoring"]["score_exact"] is False
    assert row["scoring"]["score"] is None


def test_original_parent_denominator_does_not_disappear_when_decomposition_is_missing(archive):
    root, _, _ = archive(original_rubrics=[{"id": "C1", "weight": 1}, {"id": "C2", "weight": 3}])
    row = pilot.quality_report(root)["rows"][0]
    assert row["processing_completed"] is False
    assert row["missing_decomposition_parent_ids"] == ["C2"]
    score = row["scoring"]
    assert score["score_scope"] == "original_parent_rubrics"
    assert score["score_lower"] == 0.25 and score["score_upper"] == 1
    assert score["score"] is None and score["score_scope_complete"] is False
    assert score["parents"][1]["missing_decomposition"] is True


def test_empty_parent_keeps_scope_incomplete_without_blocking_supported_siblings(archive, monkeypatch):
    root, _, _ = archive(kinds=("code",), empty_parent_ids=("C2",))
    monkeypatch.setattr(pilot, "evaluate_round", lambda config: evaluate_round(config, model_call=forbidden))
    monkeypatch.setattr(pilot, "evaluate_visual", forbidden)
    monkeypatch.setattr(pilot, "evaluate_runtime", forbidden)
    assert pilot.preflight(root)["ok"] is True
    assert len(pilot.run(root)) == 1
    row = pilot.quality_report(root)["rows"][0]
    assert row["completed_atoms"] == 1 and row["missing_atoms"] == 0
    assert row["missing_decomposition_parent_ids"] == ["C2"]
    assert row["processing_completed"] is row["judgment_completed"] is False
    assert row["execution_status"] == "INCOMPLETE"
    assert row["scoring"]["score_scope_complete"] is False


def test_explicit_atom_subset_does_not_authorize_parent_score(archive):
    scope = {"kind": "diagnostic_atom_subset", "selected_atom_ids": ["T001.cp1.C1.code"],
             "complete_parent": False, "complete_checkpoint": False, "complete_task": False,
             "parent_score_authorized": False, "formal_ranking": False}
    root, _, _ = archive(kinds=("code",), scope=scope)
    row = pilot.quality_report(root)["rows"][0]
    assert row["processing_completed"] is True and row["usable_signal"] is True
    assert row["scope"] == row["scoring"]["scope"] == scope
    assert row["scoring"]["parent_score_authorized"] is False
    assert row["scoring"]["score"] is None and row["scoring"]["score_exact"] is False
    assert row["scoring"]["score_lower"] is row["scoring"]["score_upper"] is None


@pytest.mark.parametrize("kind", ["audio", "code"])
def test_invalid_contract_is_not_waived_as_a_capability_disposition(archive, monkeypatch, kind):
    root, variant, _ = archive(kinds=(kind,))
    spec_path = variant.parent / "specification.json"
    spec = json.loads(spec_path.read_text())
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["contract"]["expected"] = "" if kind == "audio" else "按下空格后玩家移动"
    write_json(spec_path, spec)
    write_json(variant.parent / "evaluation-plan.json", plan_specification(spec, pilot._sha(spec_path)))
    disable_judging(monkeypatch)
    assert pilot.preflight(root)["ok"] is False
    with pytest.raises(ValueError, match="preflight failed"):
        pilot.run(root)
    row = pilot.quality_report(root)["rows"][0]
    assert row["processing_completed"] is row["judgment_completed"] is False
    assert row["capability_unavailable_atoms"] == 0 and row["missing_atoms"] == 1
    assert row["execution_status"] == "INCOMPLETE" and row["errors"]


def test_report_cli_distinguishes_inconclusive_completion_from_missing_calls(archive, capsys):
    root, variant, _ = archive(kinds=("image",), image_verdicts=("UNKNOWN", "UNKNOWN"))
    assert pilot.main([str(root), "--report-only"]) == 0
    next((variant / "visual").rglob("judgment.json")).unlink()
    assert pilot.main([str(root), "--report-only"]) == 1
    capsys.readouterr()
