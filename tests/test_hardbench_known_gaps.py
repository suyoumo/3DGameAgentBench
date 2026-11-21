import asyncio
from types import SimpleNamespace

import pytest

from app.schemas import JudgeResultSchema, RunMetrics
from app.services.atomic_scene import atomic_cases
from app.services.rubric_specification import specification_hash
from app.services.scene_harness import evaluate_scenes
from app.services.scoring import score_run
from app.services.trajectory_eval import summarize
from scripts import hardbench_results as hb, run_folder_trajectory as runner
from scripts.prepare_hardbench_v5 import review_candidate
from test_atomic_scene import failure_evidence
from test_hardbench_results import example, source_fixture  # noqa: F401


@pytest.fixture
def recorded(example, monkeypatch):
    pack, result, output = example
    source = pack / "T001/T001.json"
    doc = hb.read(source)
    parent, = doc["rounds"][1]["parents"]
    atom, = parent["atoms"]
    gap = {**atom, "atom_id": atom["atom_id"] + ".gap", "notes": "proposed method: source-only"}
    parent["atoms"].append(gap)
    hidden = "C2#hidden"
    hidden_gap = {**gap, "parent_id": hidden, "atom_id": gap["atom_id"] + ".hidden"}
    doc["rounds"][1]["hidden_parents"].append({**parent, "parent_id": hidden, "atoms": [hidden_gap]})
    hb.atomic_write_json(source, doc)
    index = hb.read(pack / "package.json")
    index["tasks"]["T001"]["hashes"]["T001.json"] = hb.sha(source)
    hb.atomic_write_json(pack / "package.json", index)

    async def capture(root, entry, plan, work, *args, **kwargs):
        (work / "screenshots").mkdir()
        (work / "screenshots/frame.png").touch()
        return [{"id": "scene", "errors": [], "events": [
            {"stage": "action", "t_ms": 50, "screenshot": "screenshots/frame.png"}]}]

    monkeypatch.setattr("app.services.scene_harness.execute_plan", capture)

    def make(*, final_only=False):
        work, run_id = hb.bind(pack, result, None, output, final_round_only=final_only)
        report = runner.prepare(work / "inputs/trajectory.json")
        for item in report["rounds"]:
            cp = item["checkpoint"]

            async def review(*args, **kwargs):
                return {"rubrics": [{"criterion_id": c["id"], "issues": []} for c in item["criteria"]]}

            spec = asyncio.run(review_candidate(
                item["rubric_candidate"], item["decomposition_request"], item["criteria"],
                work / f"review-{cp}", harness=report["decomposition_harness"], timeout=20, model_call=review))

            async def build_and_judge(work, prompt, name, *args):
                checks = [{k: case[k] for k in ("atom_id", "case_id")} for case in atomic_cases(spec)]
                if name == "build":
                    return {"summary": "Check the scene", "scenarios": [
                        {"id": "scene", "criterion_id": item["criteria"][0]["id"], "goal": "See the player",
                         "tests": "Open the scene", "source_evidence": ["index.html:1"], "forbidden": ["Modify the game"],
                         "actions": [{"kind": "wait", "ms": 50}], "atomic_checks": checks}]}
                if name == "review":
                    return {"checked_scenario_ids": ["scene"], "bridge_safety": "inert",
                            "bridge_reason": "No edits", "issues": []}
                assert name == "judgment"
                check, = checks
                check.update(status="FAIL" if cp == 2 else "PASS", reasoning="Observed the rendered game.",
                             evidence_refs=[{"kind": "image", "event_index": 0}])
                if cp == 2:
                    check["failure_evidence"] = failure_evidence(spec)
                return {"valid": True, "issues": [], "scenarios": [{"id": "scene", "checks": checks}]}

            spec_sha = specification_hash(spec)
            root, entry = runner.checkpoint_source(report, item)
            rows, evidence = asyncio.run(evaluate_scenes(
                source=root, entry=entry, criteria=item["criteria"], prompt=item["prompt"],
                destination=work / f"attempts-{cp}", rubric_specification=spec,
                harness_id=report["judge_harness"], model_call=build_and_judge))
            outcome, rows = score_run(item["criteria"], rows, rubric_specification=spec)
            status = "completed" if outcome.evaluation_completed else "unmeasurable"
            judge_results = [JudgeResultSchema(
                criterion_id=row["criterion_id"], passed=row["passed"], evidence_type=row["evidence_type"],
                status=row["scene_status"].lower(), fusion={key: row[key] for key in (
                    "scene_status", "diagnostics", "required_case_count", "completed_case_count",
                    "missing_case_ids", "judgments_completed", "unknown_case_ids", "unresolved_requirement_count")}
            ).model_dump() for row in rows]
            item.update(task_id=f"task-{cp}", task_status=status, submitting=False,
                        rubric_specification=spec, rubric_specification_sha256=spec_sha,
                        run={"id": f"run-{cp}", "status": status, "score": outcome.score,
                             "error": None if outcome.evaluation_completed else "incomplete_scene_judgments",
                             "metrics": RunMetrics(scene_evidence=evidence, evaluation_attempt={
                                 "status": "completed" if outcome.evaluation_completed else "incomplete",
                             }).model_dump(), "judge_results": judge_results})
        report.update(source_unchanged=True, summary=summarize(
            report["rounds"], final_checkpoint=report["final_checkpoint"], scope=report.get("evaluation_scope")))
        args = ["evaluate", "run", str(result), "--package", str(pack), "--output-dir", str(output)]
        if final_only:
            args.append("--final-round-only")
        monkeypatch.setattr(hb.sys, "argv", args)
        path = work / f"{run_id}.json"

        def child(command, **kwargs):
            hb.atomic_write_json(path, report)
            return SimpleNamespace(returncode=0)

        monkeypatch.setattr(hb.subprocess, "run", child)
        return report, path, [gap["atom_id"], hidden_gap["atom_id"]]

    return make


@pytest.mark.parametrize("final_only", [False, True])
def test_records_known_gaps_without_changing_scores(recorded, final_only, capsys):
    report, path, ids = recorded(final_only=final_only)
    assert report["summary"]["complete"] is False
    assert report["summary"]["final"] is None and report["summary"]["trajectory"] is None
    assert report["summary"]["final_scores"]["combined"]["measured_score"] == 0
    assert hb.main() == 0
    assert "known import-time evidence gaps" in capsys.readouterr().err
    saved = hb.read(path)
    assert saved["summary"].pop("execution_status") == "completed_with_known_gaps"
    assert saved["summary"].pop("known_gap_atom_ids_by_checkpoint") == {"2": ids}
    assert saved == report


@pytest.mark.parametrize("defect", [
    "missing_case", "repeat_missing", "runtime_unknown", "unexpected_gap", "missing_row",
    "missing_checkpoint", "failed_attempt", "source_changed", "wrong_source_receipt", "wrong_spec_receipt",
    "wrong_contract_receipt", "invalid_provenance",
])
def test_other_incompleteness_still_blocks(recorded, defect):
    report, path, _ = recorded()
    run = report["rounds"][-1]["run"]
    metrics = run["metrics"]
    fusion = run["judge_results"][0]["fusion"]
    case, gap = fusion["diagnostics"]
    if defect == "missing_case":
        fusion["diagnostics"].remove(case)
    elif defect == "repeat_missing":
        case["repeat_summary"]["judgments_completed"] = False
    elif defect == "runtime_unknown":
        case.update(status="UNKNOWN", unknown_reason="insufficient_evidence")
    elif defect == "unexpected_gap":
        gap["reasoning"] = "Not the frozen import gap"
    elif defect == "missing_row":
        run["judge_results"].pop()
    elif defect == "missing_checkpoint":
        report["rounds"].pop(0)
    elif defect == "failed_attempt":
        metrics["evaluation_attempt"].update(status="failed", error="browser failure")
    elif defect == "source_changed":
        report["source_unchanged"] = False
    elif defect == "wrong_source_receipt":
        metrics["scene_evidence"]["source_fingerprint_sha256"] = "0" * 64
    elif defect == "wrong_spec_receipt":
        metrics["scene_evidence"]["rubric_specification_sha256"] = "0" * 64
    elif defect == "wrong_contract_receipt":
        metrics["scene_evidence"]["spec_sha256"] = "0" * 64
    elif defect == "invalid_provenance":
        report["summary"].update(provenance_valid=False, integrity_error="evaluator_mismatch")
    assert hb.main() == 3
    assert hb.read(path) == report
