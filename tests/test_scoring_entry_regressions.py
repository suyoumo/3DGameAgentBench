"""Exercise production publication and release with offline retained judge responses."""
import asyncio
import copy
import json

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base
from app.models import EvalTask, ModelRun
from app.routers.leaderboard_router import get_leaderboard
from app.services import scene_evaluation
from app.services.atomic_scene import aggregate_atomic
from app.services.evidence_contract import attach_evidence_contracts, canonical_hash, file_sha256
from app.services.rubric_specification import validate_rubric_specification
from app.services.scene_harness import Plan
from scripts.release_readiness import evaluate
from test_atomic_scene import (
    candidate, criteria, failure_evidence, missing_feature_case, records, specification, verdict,
)
from test_release_practical import candidate_run, document, save_result, votes
from test_release_readiness import (
    _archive_provider_reply, _fixture_batches, _refresh_run_manifest, _replace_fixture_batches,
)
from test_scene_recovery import captured  # noqa: F401


def write(path, value):
    path.write_text(json.dumps(value))


async def publish(tmp_path, monkeypatch, spec, rows, *, legacy_score=False, evidence=None):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with sessions() as db:
        db.add(EvalTask(id="task", prompt="offline fixture", judge_model="gpt-test",
                       judge_harness="codex+gpt-test", status="pending",
                       criteria_json=criteria(spec), rubric_specification_json=spec))
        db.add(ModelRun(id="run", task_id="task", model="fixture", display_name="fixture",
                        status="completed", generated_html_path="index.html",
                        metrics_json={"scoring_mode": "scene_harness"}))
        await db.commit()
    game = tmp_path / "sandbox/task/run"
    game.mkdir(parents=True)
    (game / "index.html").write_text("offline fixture")

    async def fixed_result(**kwargs):
        return copy.deepcopy(rows), evidence or {"directory": str(tmp_path), "attempt": "offline"}

    async def emit(*args):
        return None

    monkeypatch.setattr(settings, "sandbox_dir", tmp_path / "sandbox")
    monkeypatch.setattr(scene_evaluation, "evaluate_scenes", fixed_result)
    await scene_evaluation.run_scene_judging("task", sessions, emit)
    async with sessions() as db:
        run = await db.get(ModelRun, "run")
        task = await db.get(EvalTask, "task")
        if legacy_score:
            run.metrics_json = {**run.metrics_json, "scoring": {"score": run.score, "coverage": 1}}
            await db.commit()
        board = await get_leaderboard(board="all", db=db)
        result = (run.status, task.status, run.score, run.metrics_json, board)
    await engine.dispose()
    return result


@pytest.mark.parametrize("case", ["missing_sibling", "valid_unknown", "fail_and_unknown", "complete_pass"])
def test_native_aggregation_publication_distinguishes_completion_from_decisiveness(tmp_path, monkeypatch, case):
    spec = specification(visual=True)
    plan, raw, runtime = candidate(spec), verdict(spec), records()
    checks = raw["scenarios"][0]["checks"]
    if case in {"missing_sibling", "fail_and_unknown"}:
        checks[0].update(status="FAIL", failure_evidence=failure_evidence(spec))
        runtime[0]["events"][1]["state"]["count"] = 0
    if case == "missing_sibling":
        plan["scenarios"][0]["atomic_checks"].pop()
        plan["unplannable"] = [{"atom_id": "C1.a2", "case_id": "default",
                              "reason": "Supported screenshot route not reached yet."}]
        checks.pop()
    elif case in {"valid_unknown", "fail_and_unknown"}:
        for check in checks[0 if case == "valid_unknown" else 1:]:
            check.update(status="UNKNOWN", unknown_reason="insufficient_evidence", evidence_refs=[])
    rows = aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)
    run_status, task_status, score, metrics, board = asyncio.run(publish(tmp_path, monkeypatch, spec, rows))
    summary = board["harnesses"][0]
    if case == "missing_sibling":
        assert run_status == task_status == "unmeasurable"
        assert score is None and summary["avg_score"] is None
        assert metrics["evaluation_attempt"]["status"] == "incomplete"
        assert metrics["scoring"]["missing_case_ids"] == ["C1.a2/default"]
        assert metrics["scoring"]["score_lower"] == metrics["scoring"]["score_upper"] == 0
        assert metrics["scoring"]["coverage"] == 1  # Parent zero is already settled.
        assert metrics["scoring"]["judgment_coverage"] == 0.5  # One supported sibling still needs judging.
    elif case == "valid_unknown":
        assert run_status == task_status == "completed"
        assert score == 0 and summary["avg_score"] is None
        assert metrics["scoring"]["grading_policy"] == "pass_only_unknown_zero"
        assert metrics["scoring"]["evaluation_completed"] is True
        assert metrics["scoring"]["score_lower"] == 0 and metrics["scoring"]["score_upper"] == 1
    else:
        assert run_status == task_status == "completed"
        assert score == (1 if case == "complete_pass" else 0)
        assert summary["avg_score"] is None and summary["repeat_unverified_count"] == 1
        assert metrics["scoring"]["evaluation_completed"] is True


def test_old_measured_only_scene_score_is_visible_but_not_ranked(tmp_path, monkeypatch):
    spec = specification(visual=True)
    rows = aggregate_atomic(Plan.model_validate(candidate(spec)), verdict(spec), criteria(spec), spec, records())
    run_status, _, score, _, board = asyncio.run(publish(tmp_path, monkeypatch, spec, rows, legacy_score=True))
    assert run_status == "completed" and score == 1
    assert board["harnesses"][0]["avg_score"] is None
    assert board["harnesses"][0]["unjudged_count"] == 1


@pytest.mark.parametrize("status", ["PASS", "FAIL"])
def test_unresolved_original_siblings_do_not_disappear_from_completion(tmp_path, monkeypatch, status):
    from app.services.trajectory_eval import _judgments_completed
    spec = specification(unresolved=True)
    raw = verdict(spec)
    check = raw["scenarios"][0]["checks"][0]
    check["status"] = status
    if status == "FAIL":
        check["failure_evidence"] = failure_evidence(spec)
    rows = aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records())
    run_status, task_status, score, metrics, board = asyncio.run(publish(tmp_path, monkeypatch, spec, rows))
    assert run_status == task_status == "unmeasurable"
    assert score is None and board["harnesses"][0]["avg_score"] is None
    assert metrics["scoring"]["evaluation_completed"] is False
    # The selected atom was judged; the original unresolved sibling was not.
    assert rows[0]["completed_case_count"] == rows[0]["required_case_count"] == 1
    assert rows[0]["unresolved_requirement_count"] == 1
    assert metrics["scoring"]["score_lower"] == 0
    assert metrics["scoring"]["score_upper"] == (0 if status == "FAIL" else 1)
    # Old/imported optimistic completion flags cannot conceal the same gap.
    optimistic = {**rows[0], "judgments_completed": True}
    assert _judgments_completed(optimistic, status) is False
    assert _judgments_completed({"fusion": optimistic}, status) is False


def test_actual_scene_assessment_is_published_as_diagnostic_without_repeat_certification(captured, tmp_path, monkeypatch):
    from app.services.scene_harness import evaluate_scenes
    old, options = captured
    calls = []

    async def model(work, prompt, name, *args):
        calls.append(name)
        raw = verdict(options["rubric_specification"])
        raw["scenarios"][0]["checks"][0]["evidence_refs"][0]["event_index"] = 2
        return raw

    rows, evidence = asyncio.run(evaluate_scenes(
        **options, destination=tmp_path / "new-attempts", recovery_from=old, model_call=model))
    assert calls == ["judgment", "judgment"]
    saved = json.loads((tmp_path / "new-attempts" / evidence["directory"] / "result.json").read_text())
    assert saved["independent_judgments"] == 2 and saved["repeatability_verified"] is True
    status, task_status, score, metrics, board = asyncio.run(publish(
        tmp_path, monkeypatch, options["rubric_specification"], rows, evidence=evidence))
    assert status == task_status == "completed" and score == 1
    assert metrics["scoring"]["score_lower"] == metrics["scoring"]["score_upper"] == 1
    for record in (metrics["scoring"], metrics["scene_evidence"]):
        assert record["independent_judgments"] == 2
        assert record["repeatability_verified"] is True and record["formal_ranking"] is False
    assert board["harnesses"][0]["avg_score"] is None
    assert board["harnesses"][0]["diagnostic_count"] == 1


@pytest.mark.parametrize("dependency", ["scenario", "case"])
def test_formal_dependency_keeps_raw_pass_but_excludes_its_weight(tmp_path, dependency):
    data = document(tmp_path, visual=True)
    votes(tmp_path, data, {"C1.a1": ["FAIL"] * 2, "C1.a2": ["PASS"] * 2})
    spec = json.loads((tmp_path / "spec.json").read_text())
    first = spec["detailed_rubrics"]["rubrics"][0]
    second = copy.deepcopy(first)
    second.update(criterion_id="C2", original_text="displays it", weight=1,
                  atoms=first["atoms"][1:], requirements=first["requirements"][1:])
    second["atoms"][0]["source_refs"] = [{
        "kind": "rubric", "checkpoint": 1, "criterion_id": "C2", "quote": "displays it",
        "purpose": "requirement", "supports": "projectile visibility"}]
    first.update(atoms=first["atoms"][:1], requirements=first["requirements"][:1], weight=1)
    spec["detailed_rubrics"]["rubrics"].append(second)
    spec["input"]["rubrics"][0]["weight"] = 1
    spec["input"]["rubrics"].append({"id": "C2", "text": "displays it", "weight": 1})
    audit = spec.pop("semantic_review")
    audit["rubrics"].append({"criterion_id": "C2", "issues": []})
    spec.update(assurance_mode="advisory_audit", semantic_audit=audit,
                joint_audit={"checked_original_ids": ["C1", "C2"], "checked_parent_ids": ["C1", "C2"],
                             "issues": [], "semantic_audit": audit})
    validate_rubric_specification(spec)
    write(tmp_path / "spec.json", spec)
    data["artifacts"]["checkpoints"][0]["specification"]["sha256"] = file_sha256(tmp_path / "spec.json")
    run = candidate_run(data)
    work = tmp_path / run["directory"]
    plan = json.loads((work / "plan.json").read_text())
    first_scene = plan["scenarios"][0]
    dependent = copy.deepcopy(first_scene)
    dependent.update(id="display", criterion_id="C2", atomic_checks=first_scene["atomic_checks"][1:])
    if dependency == "scenario":
        dependent["depends_on"] = ["shot"]
    else:
        dependent["atomic_checks"][0]["prerequisites"] = [{"atom_id": "C1.a1", "case_id": "default"}]
    first_scene["atomic_checks"] = first_scene["atomic_checks"][:1]
    plan["scenarios"].append(dependent)
    runtime = json.loads((work / "runtime.json").read_text())
    runtime.append({**copy.deepcopy(runtime[0]), "id": "display", "criterion_id": "C2"})
    write(work / "plan.json", plan)
    write(work / "runtime.json", runtime)
    batches = _fixture_batches(tmp_path, run)
    for raw in batches:
        left, right = raw["scenarios"][0]["checks"]
        raw["scenarios"] = [{"id": "shot", "checks": [left]}, {"id": "display", "checks": [right]}]
    _replace_fixture_batches(tmp_path, run, batches)
    parsed = Plan.model_validate(plan)
    parsed.check_coverage(criteria(spec), spec)
    rows = aggregate_atomic(parsed, batches[0], criteria(spec), spec, runtime, work)
    for parent in rows:
        for diagnostic in parent["diagnostics"]:
            diagnostic["repeat_judgments"] = [
                {**repeat, "judgment_completed": True, "accepted_attempt": 1} for repeat in run["repeats"]]
    source = json.loads((work / "result.json").read_text())["source_sha256"]
    metadata = attach_evidence_contracts(
        rows, work=work, harness_id="codex+gpt-test", spec_sha256=canonical_hash(spec),
        source_hashes=source, plan_path=work / "plan.json", runtime_path=work / "runtime.json")
    save_result(tmp_path, run, {"results": rows, "source_sha256": source, **metadata})
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    # Enhanced Plan B: 50% decisive weight coverage (< 80% floor) stays diagnostic-only
    # while still exposing the conservative lower-bound score and exact bounds.
    assert report["candidate_score"] == 0
    assert report["candidate_weight_coverage"] == 0.5
    assert report["formal_ranking"] is False
    assert report["formal_ranking_reason"] == "below_formal_coverage_threshold"
    assert (report["candidate_score_lower"], report["candidate_score_upper"]) == (0, 0.5)
    checkpoint = report["verified_checkpoints"][0]
    assert checkpoint["candidate"]["statuses"]["C1.a2"] == "PASS"
    assert checkpoint["scoring_statuses"]["C1.a2"] == "UNKNOWN"
    assert checkpoint["score_exclusions"][0]["reason"]["kind"] == "unmet_prerequisite"


@pytest.mark.parametrize("defect", [None, "appearance", "pass", "missing_basis"])
@pytest.mark.parametrize("alternatives", [False, True])
def test_formal_release_shares_the_narrow_native_absence_proof(tmp_path, defect, alternatives):
    work = tmp_path / "candidate"
    work.mkdir()
    spec, plan, raw, runtime = missing_feature_case(work)
    if alternatives:
        contract = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]
        contract["evidence_any_of"] = [[{"kind": "image", "requirement": "Native projectile appearance"}]]
    rows = aggregate_atomic(plan, raw, criteria(spec), spec, runtime, work)
    write(tmp_path / "spec.json", spec)
    write(work / "plan.json", plan.model_dump(mode="json"))
    write(work / "runtime.json", runtime)
    check = raw["scenarios"][0]["checks"][0]
    if defect == "appearance":
        check["missing_feature_evidence"]["scope"] = "appearance_quality"
    elif defect == "pass":
        check["status"] = "PASS"
    elif defect == "missing_basis":
        check.pop("failure_basis")
    run = {"id": "candidate", "model": "opus5.5", "directory": "candidate",
           "repeats": [_archive_provider_reply(work, f"repeat-{n}", raw) for n in (1, 2)]}
    for diagnostic in rows[0]["diagnostics"]:
        diagnostic["repeat_judgments"] = [
            {**repeat, "judgment_completed": True, "accepted_attempt": 1} for repeat in run["repeats"]]
    source = {"index.html": file_sha256(work / "source/index.html")}
    metadata = attach_evidence_contracts(
        rows, work=work, harness_id="codex+gpt-test", spec_sha256=canonical_hash(spec),
        source_hashes=source, plan_path=work / "plan.json", runtime_path=work / "runtime.json")
    write(work / "result.json", {"results": rows, "source_sha256": source, **metadata})
    _refresh_run_manifest(work, run)
    data = {"task": "T001", "final_checkpoint": 1, "scope": {"kind": "task"}, "artifacts": {"checkpoints": [
        {"checkpoint": 1, "specification": {"path": "spec.json", "sha256": file_sha256(tmp_path / "spec.json")},
         "candidate": run}]}}
    report = evaluate(data, base_dir=tmp_path)
    if defect:
        assert report["status"] == "REVIEW_REQUIRED" and report["formal_ranking"] is False
    else:
        assert report["status"] == "READY", report["failed_reasons"]
        assert report["candidate_score"] == 0 and report["formal_ranking"] is True
