"""Per-parent scene evaluation: scheduling, resume, budgets, failures and the Arena routing."""
import asyncio
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import runpy
import sys
import textwrap
import time

import subprocess

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base
from app.models import EvalTask, JudgeResult, ModelRun
from app.services import deepseek_judge, evaluation_policy, scene_by_parent, scene_evaluation, scene_harness
from app.services import scene_parent_worker as worker
from app.services import trajectory_evaluator as identity
from app.services.atomic_scene import atomic_cases
from app.services.evidence_contract import PROTOCOL_VERSION, enforce_score_admission, validate_evidence_contract
from app.services.rubric_specification import validate_rubric_specification
from app.services.scene_harness import InvalidAttempt
from app.services.scoring import JudgeUnmeasurable, score_run

fixtures = runpy.run_path(str(Path(__file__).with_name("test_atomic_scene.py")))
PARENTS = ("C1", "C2", "C3")
ORIGINAL_EVALUATE_SCENES = scene_harness.evaluate_scenes


def specification(parents=PARENTS, cases=None):
    """test_atomic_scene's one-parent specification, advisory-authored, with cloned parents C2, C3."""
    spec = fixtures["specification"](cases=cases)
    review = spec.pop("semantic_review")
    spec.update(assurance_mode="advisory_audit", semantic_audit=review,
                joint_audit={"checked_original_ids": ["C1"], "checked_parent_ids": ["C1"],
                             "issues": [], "semantic_audit": review})
    parent = spec["detailed_rubrics"]["rubrics"][0]
    for cid in parents[1:]:
        other = copy.deepcopy(parent)
        other.update(criterion_id=cid, weight=1)
        for key in ("requirements", "atoms"):
            for row in other[key]:
                row["id"] = row["id"].replace("C1.", f"{cid}.", 1)
                if "requirement_id" in row:
                    row["requirement_id"] = row["requirement_id"].replace("C1.", f"{cid}.", 1)
                for ref in row.get("source_refs", []):
                    ref["criterion_id"] = cid
        spec["detailed_rubrics"]["rubrics"].append(other)
        spec["input"]["rubrics"].append({"id": cid, "text": parent["original_text"], "weight": 1})
        spec["semantic_audit"]["rubrics"].append({"criterion_id": cid, "issues": []})
        for key in ("checked_original_ids", "checked_parent_ids"):
            spec["joint_audit"][key].append(cid)
    validate_rubric_specification(spec)
    return spec


def policy(name="per-parent", **options):
    return evaluation_policy.bindable(evaluation_policy.resolve("T149", requested=name, **options))


def judge_reasoning(cid, evaluation, repeat, status):
    return f"{cid} {evaluation} evaluation, judge {repeat}: {status.lower()} because of the sampled count"


def verdict_for(view, status, evaluation, repeat):
    """test_atomic_scene's verdict of one parent view, with every check given `status`."""
    cid = view["detailed_rubrics"]["rubrics"][0]["criterion_id"]
    raw = fixtures["verdict"](view)
    checks = raw["scenarios"][0]["checks"]
    for index, (check, own) in enumerate(zip(checks, [status] * len(checks) if isinstance(status, str) else status,
                                             strict=True)):
        check["reasoning"] = judge_reasoning(cid, evaluation, repeat, own)
        if own == "UNKNOWN":
            check.update(status="UNKNOWN", unknown_reason="insufficient_evidence")
        elif own == "FAIL":
            check.update(status="FAIL", failure_evidence=fixtures["failure_evidence"](view, index))
    return raw


def model_for(view, verdicts="PASS", evaluation="first"):
    """Build, review and judge one parent view exactly as test_atomic_scene's single scene.

    `verdicts` is every judge's status, or one status per independent judgment.
    """
    cid = view["detailed_rubrics"]["rubrics"][0]["criterion_id"]
    judgments = []

    async def model(work, prompt, name, *args, **kwargs):
        if name == "build":
            raw = fixtures["candidate"](view)
            raw["scenarios"][0]["criterion_id"] = cid
            return raw
        if name == "review":
            return {"checked_scenario_ids": ["shot"], "bridge_safety": "inert",
                    "bridge_reason": "source inspected", "issues": []}
        judgments.append(name)
        statuses = [verdicts] * 2 if isinstance(verdicts, str) else verdicts
        return verdict_for(view, statuses[len(judgments) - 1], evaluation, len(judgments))
    return model


def evaluation_of(destination):
    return "second" if Path(destination).name == scene_by_parent.REACQUIRE else "first"


@pytest.fixture
def scenes(monkeypatch):
    """The real evaluate_scenes of each parent view, with a fake model and a fake browser.

    Returns {(parent id, "first" | "second"): judge statuses}; unnamed evaluations PASS.
    """
    verdicts = {}

    async def evaluate_scenes(**kwargs):
        view = kwargs["rubric_specification"]
        cid, evaluation = view["detailed_rubrics"]["rubrics"][0]["criterion_id"], evaluation_of(kwargs["destination"])
        return await ORIGINAL_EVALUATE_SCENES(
            **kwargs, model_call=model_for(view, verdicts.get((cid, evaluation), "PASS"), evaluation))

    async def execute_plan(source, entry, plan, work, record_video, **kwargs):
        runtime = fixtures["records"]()
        runtime[0]["criterion_id"] = plan.scenarios[0].criterion_id
        return runtime

    monkeypatch.setattr(scene_harness, "evaluate_scenes", evaluate_scenes)
    monkeypatch.setattr(scene_harness, "execute_plan", execute_plan)
    return verdicts


class Workers:
    """run_parent fake: the worker's own `evaluate` in-process, or a fabricated outcome per parent.

    `outcomes` and `delays` are keyed by parent id (its first evaluation) or by (parent id,
    "second"). A second evaluation is recorded in `calls` as "<id>:second" and in `returned`
    under (id, "second").
    """

    def __init__(self, outcomes=None, delays=None, before=None):
        self.outcomes, self.delays, self.before = outcomes or {}, delays or {}, before
        self.calls, self.timeouts, self.cancelled, self.returned, self.requests = [], [], [], {}, []
        self.events = []
        self.active = self.peak = 0

    async def __call__(self, request, folder, timeout):
        cid = request["parent_id"]
        evaluation = evaluation_of(request["destination"])
        key = cid if evaluation == "first" else (cid, "second")
        self.calls.append(cid if evaluation == "first" else f"{cid}:second")
        self.requests.append(request)
        self.timeouts.append(timeout)
        assert folder == Path(request["destination"]) and folder.is_dir()
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.events.append(("start", key))
        try:
            if self.before is not None:
                self.before(request)
            await asyncio.sleep(self.delays.get(key, 0))
            if key in self.outcomes:
                outcome = copy.deepcopy(self.outcomes[key])
            else:
                # One process per parent installs the gate once; in-process it would nest.
                outcome = await worker.evaluate({**request, "browser_gate": None})
            self.returned[key] = outcome
            return outcome
        except asyncio.CancelledError:
            self.cancelled.append(cid)
            raise
        finally:
            self.events.append(("end", key))
            self.active -= 1


@pytest.fixture
def game(tmp_path):
    source = tmp_path / "game"
    source.mkdir()
    (source / "index.html").write_text("<html>game</html>")
    return source


def evaluate(game, destination, run_parent, spec=None, **options):
    spec = spec or specification()
    options.setdefault("evaluation_policy", policy())
    return asyncio.run(scene_by_parent.evaluate_scenes_by_parent(
        source=game, entry="index.html", criteria=fixtures["criteria"](spec), prompt=spec["input"]["task_prompt"],
        destination=destination, harness_id="mock", record_video=False, rubric_specification=spec,
        run_parent=run_parent, **options))


FAILED = {"status": "failed", "kind": "ValueError", "infrastructure": False, "error": "ValueError: plan broke"}


def assert_unevaluated(row, cid):
    assert row["criterion_id"] == cid and row["passed"] is False
    assert row["scene_status"] not in {"PASS", "FAIL"}
    assert row["diagnostics"] and all(
        (d["status"], d["cause"], d["judgment_completed"]) == ("BLOCKED_ADAPTER", "evaluator_error", False)
        for d in row["diagnostics"])


# --- results -----------------------------------------------------------------------------------

def test_every_row_is_the_row_its_parent_s_evaluation_returned(game, tmp_path, scenes):
    workers = Workers()
    spec = specification()
    results, evidence = evaluate(game, tmp_path / "attempts", workers, spec)
    assert [row["criterion_id"] for row in results] == list(PARENTS)
    assert all(results[i] is workers.returned[cid]["result"] for i, cid in enumerate(PARENTS))
    assert all(row["scene_status"] == "PASS" for row in results)
    assert evidence["directory"] == "parents" and evidence["evidence_unit"] == "parent"
    assert [(p["criterion_id"], p["directory"], p["status"], p["reused"]) for p in evidence["parents"]] == [
        (cid, f"parents/{n:03d}", "completed", False) for n, cid in enumerate(PARENTS, 1)]
    saved = json.loads((tmp_path / "attempts/parents/result.json").read_text())
    assert saved["results"] == results
    outcome, _ = score_run(fixtures["criteria"](spec), results, rubric_specification=spec)
    assert outcome.score == 1 and outcome.evaluation_completed is True and outcome.not_evaluated == []


def test_one_failed_parent_is_published_as_not_executed_and_the_others_are_kept(game, tmp_path, scenes):
    workers = Workers({"C2": FAILED})
    spec = specification()
    results, evidence = evaluate(game, tmp_path / "attempts", workers, spec)
    assert [row["criterion_id"] for row in results] == list(PARENTS)
    assert results[0] is workers.returned["C1"]["result"] and results[2] is workers.returned["C3"]["result"]
    assert_unevaluated(results[1], "C2")
    assert "plan broke" in results[1]["diagnostics"][0]["reasoning"]
    assert [p["status"] for p in evidence["parents"]] == ["completed", "failed", "completed"]
    assert evidence["parents"][1]["error"] == FAILED["error"]
    assert evidence["execution_status"] == "partial" and evidence["admission_status"] == "diagnostic"
    # Before per-parent evidence, this one failure withheld the whole round.
    outcome, rows = score_run(fixtures["criteria"](spec), results, rubric_specification=spec)
    assert len(rows) == 3
    assert outcome.evaluation_completed is False and outcome.score is None
    assert outcome.measured_score == 1
    # C1 weighs 3, C2 and C3 weigh 1: C2 unmeasured bounds the score between 4/5 and 1.
    assert (outcome.score_lower, outcome.score_upper) == (pytest.approx(0.8), pytest.approx(1.0))
    assert outcome.missing_case_ids == [d["id"] for d in results[1]["diagnostics"]]
    assert not (tmp_path / "attempts/parents/002/parent-outcome.json").exists()


def test_an_evaluation_in_which_no_parent_produced_a_result_publishes_nothing(game, tmp_path):
    workers = Workers(dict.fromkeys(PARENTS, FAILED))
    with pytest.raises(InvalidAttempt, match="no parent could be evaluated; first cause: ValueError: plan broke"):
        evaluate(game, tmp_path / "attempts", workers)
    assert sorted(workers.calls) == sorted(PARENTS)
    parents = tmp_path / "attempts/parents"
    assert not (parents / "result.json").exists()
    assert not list(parents.glob("*/parent-outcome.json"))


def test_one_completed_parent_is_enough_to_publish(game, tmp_path, scenes):
    spec = specification()
    results, evidence = evaluate(game, tmp_path / "attempts", Workers({"C2": FAILED, "C3": FAILED}), spec)
    assert results[0]["scene_status"] == "PASS"
    assert_unevaluated(results[1], "C2")
    assert_unevaluated(results[2], "C3")
    assert [p["status"] for p in evidence["parents"]] == ["completed", "failed", "failed"]
    assert json.loads((tmp_path / "attempts/parents/result.json").read_text())["results"] == results


def test_parents_skipped_by_the_wall_budget_alone_publish_nothing(game, tmp_path):
    workers = Workers()
    with pytest.raises(InvalidAttempt, match="no parent could be evaluated; first cause: not started"):
        evaluate(game, tmp_path / "attempts", workers, wall_budget=0)
    assert workers.calls == []
    assert not (tmp_path / "attempts/parents/result.json").exists()


def without_cases(spec, *cids):
    """Parents whose every requirement is unresolved: nothing to plan, only diagnostics to publish."""
    for parent in spec["detailed_rubrics"]["rubrics"]:
        if parent["criterion_id"] in cids:
            parent.update(atoms=[], requirements=[], unresolved=[
                {"source_quote": "displays it", "reason": f"{parent['criterion_id']}.a1: Missing visual definition."}])
    validate_rubric_specification(spec)
    assert not [case for case in atomic_cases(spec) if case["criterion_id"] in cids]
    return spec


def test_an_evaluation_of_parents_without_cases_publishes_their_diagnostics(game, tmp_path):
    spec = without_cases(specification(), *PARENTS)
    workers = Workers()
    results, evidence = evaluate(game, tmp_path / "attempts", workers, spec)
    assert workers.calls == []
    assert [p["status"] for p in evidence["parents"]] == ["no_cases"] * 3
    assert all(row["scene_status"] == "UNKNOWN" for row in results)
    assert (tmp_path / "attempts/parents/result.json").is_file()


def test_parents_without_cases_do_not_count_as_evaluated(game, tmp_path, scenes):
    spec = without_cases(specification(), "C2")
    with pytest.raises(InvalidAttempt, match="no parent could be evaluated"):
        evaluate(game, tmp_path / "attempts", Workers({"C1": FAILED, "C3": FAILED}), spec)
    results, evidence = evaluate(game, tmp_path / "again", Workers({"C3": FAILED}), spec)
    assert [p["status"] for p in evidence["parents"]] == ["completed", "no_cases", "failed"]
    assert results[0]["scene_status"] == "PASS"


# --- unevaluated rows carry the same evidence contract as an empty plan's rows -----------------------

def test_rows_of_failed_skipped_and_caseless_parents_carry_valid_contracts(game, tmp_path, scenes):
    spec = without_cases(specification(("C1", "C2", "C3", "C4")), "C3")
    now = [0.0]

    def before(request):
        now[0] += 1000

    workers = Workers({"C2": FAILED}, before=before)
    results, evidence = evaluate(game, tmp_path / "attempts", workers, spec, concurrency=1,
                                 wall_budget=3200, clock=lambda: now[0])
    assert [p["status"] for p in evidence["parents"]] == ["completed", "failed", "no_cases", "skipped"]
    expected = {"C2": "blocked_adapter", "C3": "not_executed", "C4": "blocked_adapter"}
    for row in results[1:]:
        assert row["diagnostics"]
        for diagnostic in row["diagnostics"]:
            contract = diagnostic["evidence_contract"]
            validate_evidence_contract(contract, expected_protocol=PROTOCOL_VERSION)
            assert contract["execution_status"] == expected[row["criterion_id"]]
            assert contract["observed_verdict"] not in {"PASS", "FAIL"}
            assert contract["admission_status"] != "accepted"
            assert contract["judge_harness"] == "mock"
    for number in ("002", "003", "004"):
        work = tmp_path / "attempts/parents" / number / "unevaluated"
        assert json.loads((work / "plan.json").read_text()) == {"scenarios": [], "unplannable": []}
        assert json.loads((work / "runtime.json").read_text()) == []
    enforce_score_admission(results)
    outcome, rows = score_run(fixtures["criteria"](spec), results, rubric_specification=spec)
    assert len(rows) == 4 and outcome.evaluation_completed is False and outcome.measured_score == 1


def test_a_caseless_parent_s_row_is_the_row_hardbench_expects_for_a_known_gap(game, tmp_path, scenes):
    spec = without_cases(specification(), "C2")
    results, _ = evaluate(game, tmp_path / "attempts", Workers(), spec)
    row = results[1]
    [issue] = spec["detailed_rubrics"]["rubrics"][1]["unresolved"]
    # The fields scripts/hardbench_results._known_evidence_gaps checks on a parent without planned cases.
    assert (row["required_case_count"], row["completed_case_count"]) == (0, 0)
    assert not row["missing_case_ids"] and not row["unknown_case_ids"]
    assert row["judgments_completed"] is False and row["unresolved_requirement_count"] == 1
    [part] = row["diagnostics"]
    assert part["id"] == "C2/unresolved-1"
    assert {key: part[key] for key in ("criterion_id", "atom_id", "case_id", "scenario_id", "status",
                                       "unknown_reason", "evidence_refs", "source_quote", "reasoning")} == {
        "criterion_id": "C2", "atom_id": None, "case_id": None, "scenario_id": None, "status": "UNKNOWN",
        "unknown_reason": "unresolved_specification", "evidence_refs": [],
        "source_quote": issue["source_quote"], "reasoning": issue["reason"]}
    assert part["judgment_completed"] is False and not part.get("cause")
    assert part["evidence_contract"]["execution_status"] == "not_executed"
    assert (row["scene_status"], row["evidence_type"], row["passed"]) == ("UNKNOWN", "undiscover", False)


def test_an_infrastructure_failure_stops_every_parent_and_publishes_nothing(game, tmp_path, scenes):
    auth = {"status": "failed", "infrastructure": True, "kind": "auth", "error": "JudgeUnmeasurable: auth: 401"}
    workers = Workers({"C2": auth, "C3": {"status": "completed"}}, delays={"C2": 1.5, "C3": 30})
    with pytest.raises(JudgeUnmeasurable) as stopped:
        evaluate(game, tmp_path / "attempts", workers)
    assert stopped.value.kind == "auth"
    assert workers.cancelled == ["C3"]
    parents = tmp_path / "attempts/parents"
    assert not (parents / "result.json").exists()
    # The parent that completed first is reused by the next run.
    assert json.loads((parents / "001/parent-outcome.json").read_text())["status"] == "completed"
    assert not (parents / "002/parent-outcome.json").exists() and not (parents / "003/parent-outcome.json").exists()


# --- resume --------------------------------------------------------------------------------------

def test_a_rerun_reuses_completed_parents_until_the_identity_changes(game, tmp_path, scenes):
    destination = tmp_path / "attempts"
    first = Workers({"C2": FAILED})
    evaluate(game, destination, first)
    assert first.calls == list(PARENTS)
    second = Workers()
    results, evidence = evaluate(game, destination, second)
    assert second.calls == ["C2"]
    assert [p["reused"] for p in evidence["parents"]] == [True, False, True]
    assert results[0] == first.returned["C1"]["result"] and results[1] == second.returned["C2"]["result"]
    assert all(row["scene_status"] == "PASS" for row in results)
    # The same evaluation again runs nothing.
    again = Workers()
    evaluate(game, destination, again)
    assert again.calls == []
    # Another repair budget is another evaluation.
    rounds = Workers()
    evaluate(game, destination, rounds, evaluation_policy=policy(rounds=3))
    assert sorted(rounds.calls) == sorted(PARENTS)
    # So is one changed byte of the game.
    (game / "index.html").write_text("<html>game!</html>")
    changed = Workers()
    _, evidence = evaluate(game, destination, changed, evaluation_policy=policy(rounds=3))
    assert sorted(changed.calls) == sorted(PARENTS)
    assert [p["reused"] for p in evidence["parents"]] == [False] * 3


# --- scheduling ------------------------------------------------------------------------------------

@pytest.mark.parametrize("concurrency", [1, 2])
def test_at_most_concurrency_parents_run_at_once(game, tmp_path, scenes, concurrency):
    workers = Workers(delays=dict.fromkeys(PARENTS, 0.1))
    evaluate(game, tmp_path / "attempts", workers, concurrency=concurrency)
    assert sorted(workers.calls) == sorted(PARENTS)
    assert workers.peak == concurrency


def test_parents_not_started_within_the_wall_budget_are_skipped(game, tmp_path, scenes):
    now = [0.0]
    workers = Workers(before=lambda request: now.__setitem__(0, now[0] + 1000))
    budget = 3000
    results, evidence = evaluate(game, tmp_path / "attempts", workers, concurrency=1,
                                 wall_budget=budget, clock=lambda: now[0])
    assert workers.calls == ["C1", "C2"]
    assert workers.timeouts == [scene_by_parent.PARENT_TIMEOUT_SECONDS, 2000]
    assert [p["status"] for p in evidence["parents"]] == ["completed", "completed", "skipped"]
    assert "wall budget" in evidence["parents"][2]["error"]
    assert_unevaluated(results[2], "C3")


def test_no_parent_timeout_exceeds_the_remaining_budget(game, tmp_path, scenes):
    now = [100.0]
    starts = []
    workers = Workers(before=lambda request: (starts.append(now[0]), now.__setitem__(0, now[0] + 700)))
    budget = 4000
    evaluate(game, tmp_path / "attempts", workers, concurrency=1, wall_budget=budget, clock=lambda: now[0])
    deadline = 100.0 + budget
    for start, timeout in zip(starts, workers.timeouts, strict=True):
        assert timeout <= min(scene_by_parent.PARENT_TIMEOUT_SECONDS, deadline - start)
    assert workers.timeouts == [scene_by_parent.PARENT_TIMEOUT_SECONDS, scene_by_parent.PARENT_TIMEOUT_SECONDS, 2600]


def test_parent_directories_are_stable_and_belong_to_one_specification(game, tmp_path, scenes):
    destination = tmp_path / "attempts"
    evaluate(game, destination, Workers())
    index = json.loads((destination / "parents/index.json").read_text())
    assert index == {"001": "C1", "002": "C2", "003": "C3"}
    for number in index:
        assert (destination / "parents" / number / "parent-outcome.json").is_file()
    workers = Workers()
    with pytest.raises(InvalidAttempt, match="different specification"):
        evaluate(game, destination, workers, specification(("C1", "C2")))
    assert workers.calls == []
    assert json.loads((destination / "parents/index.json").read_text()) == index


@pytest.mark.parametrize("options", [
    {"evaluation_policy": None},
    {"evaluation_policy": policy("default")},
    {"evaluation_policy": policy("legacy-v5")},
    {"rubric_specification": None},
    {"recovery_from": Path("earlier-attempts")},
    {"atomic_start_binding": {"job_id": "j", "attempt_id": "a"}},
    {"atomic_start_policies": []},
], ids=["no_policy", "default", "legacy", "no_specification", "recovery", "start_binding", "start_policies"])
def test_per_parent_evaluation_refuses_what_it_does_not_support(game, tmp_path, options):
    workers = Workers()
    spec = specification()
    arguments = {"evaluation_policy": policy(), "rubric_specification": spec, **options}
    with pytest.raises(InvalidAttempt):
        asyncio.run(scene_by_parent.evaluate_scenes_by_parent(
            source=game, entry="index.html", criteria=fixtures["criteria"](spec), prompt=spec["input"]["task_prompt"],
            destination=tmp_path / "attempts", harness_id="mock", run_parent=workers, **arguments))
    assert workers.calls == []


def test_an_independently_reviewed_specification_is_refused_before_any_parent_directory(game, tmp_path):
    spec = fixtures["specification"]()
    assert validate_rubric_specification(spec).get("assurance_mode") != "advisory_audit"
    workers = Workers()
    with pytest.raises(InvalidAttempt, match="advisory-audit"):
        evaluate(game, tmp_path / "attempts", workers, spec)
    assert workers.calls == []
    assert not (tmp_path / "attempts/parents").exists()


@pytest.mark.parametrize("timeout, effective", [(600, 600), (900, 900), (3600, 900), (7200, 900)])
def test_each_model_call_is_limited_to_the_call_timeout(game, tmp_path, scenes, timeout, effective):
    assert scene_by_parent.CALL_TIMEOUT_SECONDS == 900
    workers = Workers()
    evaluate(game, tmp_path / "attempts", workers, timeout=timeout)
    assert [request["timeout"] for request in workers.requests] == [effective] * 3


def test_only_the_effective_call_timeout_is_part_of_the_reuse_identity(game, tmp_path, scenes):
    destination = tmp_path / "attempts"
    evaluate(game, destination, Workers(), timeout=3600)
    capped = Workers()
    evaluate(game, destination, capped, timeout=7200)           # both are capped at the call timeout
    assert capped.calls == []
    shorter = Workers()
    evaluate(game, destination, shorter, timeout=600)
    assert sorted(shorter.calls) == sorted(PARENTS)


def test_the_browser_gate_is_the_callers_or_one_per_evaluation(game, tmp_path, scenes):
    if not scene_by_parent.BROWSER_GATE:
        pytest.skip("no cross-process browser gate on this platform")
    default = Workers()
    evaluate(game, tmp_path / "attempts", default)
    assert {request["browser_gate"] for request in default.requests} == {
        str((tmp_path / "attempts").resolve() / "parents/.browser.lock")}
    shared = tmp_path / "host/.scene-browser.lock"
    given = Workers()
    evaluate(game, tmp_path / "other", given, browser_gate=shared)
    assert {request["browser_gate"] for request in given.requests} == {str(shared)}


@pytest.mark.parametrize("name", ["default", "shared-trigger-scope", "legacy-v5"])
def test_the_round_evaluator_reads_its_settings_from_a_four_key_policy(game, tmp_path, scenes, name):
    bound = policy(name)
    assert "evidence_unit" not in bound["settings"]
    spec = specification(("C1",))
    results, evidence = asyncio.run(scene_harness.evaluate_scenes(
        source=game, entry="index.html", criteria=fixtures["criteria"](spec), prompt=spec["input"]["task_prompt"],
        destination=tmp_path / "attempts", harness_id="mock", record_video=False, rubric_specification=spec,
        evaluation_policy=bound))
    assert [row["scene_status"] for row in results] == ["PASS"]
    assert evidence["evaluation_policy"] == bound


def test_a_failing_progress_callback_does_not_fail_the_evaluation(game, tmp_path, scenes):
    steps = []

    async def on_step(info):
        steps.append(info)
        raise RuntimeError("the progress stream is closed")

    results, _ = evaluate(game, tmp_path / "attempts", Workers(), on_step=on_step)
    assert all(row["scene_status"] == "PASS" for row in results)
    assert {step["action"] for step in steps} == {"scene_parent"}
    assert any("started" in step["detail"] for step in steps)


def test_a_game_changed_during_evaluation_publishes_nothing(game, tmp_path, scenes):
    def tamper(request):
        if request["parent_id"] == "C2":
            (game / "index.html").write_text("<html>changed</html>")
    with pytest.raises(InvalidAttempt, match="original game changed"):
        evaluate(game, tmp_path / "attempts", Workers({"C2": FAILED}, before=tamper))
    assert not (tmp_path / "attempts/parents/result.json").exists()


# --- re-acquisition of undecided parents ------------------------------------------------------------

REACQUIRING = "per-parent-reacquire"


def reacquire(game, destination, run_parent, spec=None, **options):
    return evaluate(game, destination, run_parent, spec, evaluation_policy=policy(REACQUIRING), **options)


def unknown_finding(cid, case="default", repeats=(1, 2)):
    return {"parent_id": cid, "atom_id": f"{cid}.a1", "case_id": case, "status": "UNKNOWN",
            "route": "evidence_or_contract_diagnosis", "unknown_reasons": ["insufficient_evidence"],
            "reasons": [judge_reasoning(cid, "first", repeat, "UNKNOWN") for repeat in repeats],
            "criterion_invalid_inferred": False}


def feedback(*findings):
    return [{"source": "first_evidence_collection", "policy": scene_by_parent.REACQUISITION_NOTE,
             "findings": list(findings)}]


def entry(evidence, cid):
    return next(part for part in evidence["parents"] if part["criterion_id"] == cid)


def reacquisition_record(**values):
    """C2's re-acquisition record after a first evaluation that left its one case UNKNOWN."""
    return {"directory": "parents/002/reacquire", "adopted": False, "status": None, "error": None,
            "reused": False, "decided": None, "undecided_cases": ["C2.a1/default"],
            "first_case_statuses": {"C2.a1/default": "UNKNOWN"}, "second_case_statuses": None,
            "conflicting_cases": [], "first_directory": None, **values}


@pytest.mark.parametrize("outcome", ["adopted", "not_adopted", "failed", "skipped"])
def test_the_reacquisition_record_has_one_key_set_in_every_state(game, tmp_path, scenes, outcome):
    scenes[("C2", "first")] = "UNKNOWN"
    if outcome == "not_adopted":
        scenes[("C2", "second")] = "UNKNOWN"
    options, now = {}, [0.0]
    if outcome == "skipped":
        options = {"concurrency": 1, "wall_budget": 4000, "clock": lambda: now[0]}
    workers = Workers({("C2", "second"): FAILED} if outcome == "failed" else None,
                      before=lambda request: now.__setitem__(0, now[0] + 1000))
    _, evidence = reacquire(game, tmp_path / "attempts", workers, **options)
    record = entry(evidence, "C2")["reacquisition"]
    assert record["status"] == {"adopted": "completed", "not_adopted": "completed"}.get(outcome, outcome)
    assert record["adopted"] is (outcome == "adopted")
    assert set(record) == set(reacquisition_record())


def test_only_a_judged_undecided_parent_is_evaluated_a_second_time(game, tmp_path, scenes):
    spec = without_cases(specification(("C1", "C2", "C3", "C4", "C5")), "C5")
    scenes[("C2", "first")] = "FAIL"
    scenes[("C3", "first")] = "UNKNOWN"
    workers = Workers({"C4": FAILED})
    destination = tmp_path / "attempts"
    results, evidence = reacquire(game, destination, workers, spec)
    assert sorted(workers.calls[:4]) == ["C1", "C2", "C3", "C4"] and workers.calls[4:] == ["C3:second"]
    first, second = (next(r for r in workers.requests if r["parent_id"] == "C3" and evaluation_of(r["destination"]) == e)
                     for e in ("first", "second"))
    assert second["destination"] == str(destination.resolve() / "parents/003/reacquire")
    assert first["destination"] == str(destination.resolve() / "parents/003")
    assert "initial_repair_feedback" not in first
    assert second["initial_repair_feedback"] == feedback(unknown_finding("C3"))
    # Everything else is the first evaluation's request: view, policy, timeout, gate, identities.
    assert ({key: value for key, value in second.items() if key not in {"destination", "initial_repair_feedback"}}
            == {key: value for key, value in first.items() if key != "destination"})
    assert [row["scene_status"] for row in results] == ["PASS", "FAIL", "PASS", "EVALUATION_BLOCKED", "UNKNOWN"]
    for cid in ("C1", "C2", "C4", "C5"):
        assert "reacquisition" not in entry(evidence, cid)
        assert not (destination / "parents" / f"00{cid[1]}" / "reacquire").exists()
    assert entry(evidence, "C3")["reacquisition"]["adopted"] is True


def test_a_failed_parent_with_an_undecided_case_is_not_reacquired(game, tmp_path, scenes):
    spec = specification(cases=["standing", "moving"])
    scenes[("C2", "first")] = [["FAIL", "UNKNOWN"]] * 2
    workers = Workers()
    results, evidence = reacquire(game, tmp_path / "attempts", workers, spec)
    assert results[1]["scene_status"] == "FAIL"
    assert scene_by_parent.undecided_findings(results[1])
    assert sorted(workers.calls) == sorted(PARENTS)
    assert "reacquisition" not in entry(evidence, "C2")


def test_a_parent_undecided_only_by_unresolved_requirements_is_not_reacquired(game, tmp_path, scenes):
    spec = specification()
    spec["detailed_rubrics"]["rubrics"][1]["unresolved"] = [
        {"source_quote": "displays it", "reason": "C2.a2: Missing visual definition."}]
    validate_rubric_specification(spec)
    workers = Workers()
    results, evidence = reacquire(game, tmp_path / "attempts", workers, spec)
    assert results[1]["scene_status"] == "UNKNOWN"
    assert sorted(workers.calls) == sorted(PARENTS)
    assert "reacquisition" not in entry(evidence, "C2")


def test_a_second_evaluation_that_decides_is_published_as_it_came(game, tmp_path, scenes):
    scenes[("C2", "first")] = "UNKNOWN"
    workers = Workers()
    destination = tmp_path / "attempts"
    spec = specification()
    results, evidence = reacquire(game, destination, workers, spec)
    second = workers.returned[("C2", "second")]
    assert results[1] is second["result"] and results[1]["scene_status"] == "PASS"
    assert results[0] is workers.returned["C1"]["result"] and results[2] is workers.returned["C3"]["result"]
    published = entry(evidence, "C2")
    assert published["directory"] == "parents/002/reacquire"
    assert published["attempt_directory"] == f"parents/002/reacquire/{second['evidence']['directory']}"
    assert published["attempt_directory"].startswith("parents/002/reacquire/attempt-")
    assert published["status"] == "completed" and published["reused"] is False
    assert published["plan_sha256"] == second["evidence"]["plan_sha256"]
    assert published["reacquisition"] == reacquisition_record(
        adopted=True, first_directory="parents/002", second_case_statuses={"C2.a1/default": "PASS"},
        status="completed", decided=True)
    # Merged judge records come from the published evaluation of each parent only.
    slots = [slot for slot in evidence["repeat_slots"] if slot["criterion_id"] == "C2"]
    assert slots == [{**slot, "criterion_id": "C2", "directory": published["attempt_directory"]}
                     for slot in second["evidence"]["repeat_slots"]]
    assert evidence["judgment_attempts"] == sum(
        outcome["evidence"]["judgment_attempts"]
        for outcome in (workers.returned["C1"], second, workers.returned["C3"]))
    cases = [case for case in evidence["repeat_summary"]["cases"] if case["criterion_id"] == "C2"]
    assert cases == second["evidence"]["repeat_summary"]["cases"]
    # Both evaluations are kept where they ran.
    parents = destination / "parents"
    assert json.loads((parents / "002/parent-outcome.json").read_text())["result"] == workers.returned["C2"]["result"]
    assert json.loads((parents / "002/reacquire/parent-outcome.json").read_text())["result"] == second["result"]
    assert json.loads((parents / "result.json").read_text())["results"] == results
    enforce_score_admission(results)
    outcome, _ = score_run(fixtures["criteria"](spec), results, rubric_specification=spec)
    assert outcome.score == 1 and outcome.evaluation_completed is True


def test_a_second_evaluation_that_does_not_decide_changes_nothing_that_is_published(
        game, tmp_path, scenes, monkeypatch):
    scenes[("C2", "first")] = scenes[("C2", "second")] = "UNKNOWN"
    merged = []
    original_merge = scene_by_parent.merge_evidence

    def recording_merge(specification, parts, **kwargs):
        merged.append((specification, copy.deepcopy(parts), kwargs))
        return original_merge(specification, parts, **kwargs)

    monkeypatch.setattr(scene_by_parent, "merge_evidence", recording_merge)
    workers = Workers()
    spec = specification()
    results, evidence = reacquire(game, tmp_path / "attempts", workers, spec)
    assert results[1] is workers.returned["C2"]["result"]
    published = entry(evidence, "C2")
    assert (published["directory"], published["attempt_directory"]) == (
        "parents/002", "parents/002/" + workers.returned["C2"]["evidence"]["directory"])
    assert published["reacquisition"] == reacquisition_record(
        second_case_statuses={"C2.a1/default": "UNKNOWN"}, status="completed", decided=False)
    # The evidence is exactly the evidence of the same parts without the re-acquisition record.
    [(merged_spec, parts, kwargs)] = merged
    without = original_merge(merged_spec, [{key: value for key, value in part.items() if key != "reacquisition"}
                                           for part in parts], **kwargs)
    assert {key: value for key, value in evidence.items() if key not in {"parents", "evaluation_record"}} == {
        key: value for key, value in without.items() if key not in {"parents", "evaluation_record"}}
    assert [{key: value for key, value in part.items() if key != "reacquisition"} for part in evidence["parents"]] == (
        without["parents"])
    # ... and what a per-parent run of the same judges publishes.
    plain_workers = Workers()
    plain, plain_evidence = evaluate(game, tmp_path / "plain", plain_workers, spec)
    assert sorted(plain_workers.calls) == sorted(PARENTS)
    assert [(row["criterion_id"], row["scene_status"], [(d["id"], d["status"], d["reasoning"]) for d in row["diagnostics"]])
            for row in results] == [
        (row["criterion_id"], row["scene_status"], [(d["id"], d["status"], d["reasoning"]) for d in row["diagnostics"]])
        for row in plain]
    assert set(evidence) == set(plain_evidence)
    assert [set(part) - {"reacquisition"} for part in evidence["parents"]] == [set(part) for part in plain_evidence["parents"]]
    enforce_score_admission(results)
    outcome, _ = score_run(fixtures["criteria"](spec), results, rubric_specification=spec)
    plain_outcome, _ = score_run(fixtures["criteria"](spec), plain, rubric_specification=spec)
    assert outcome.as_metrics() == plain_outcome.as_metrics()
    assert outcome.score < 1 and outcome.judged == 2


def test_a_failed_second_evaluation_keeps_the_first(game, tmp_path, scenes):
    scenes[("C2", "first")] = "UNKNOWN"
    workers = Workers({("C2", "second"): FAILED})
    results, evidence = reacquire(game, tmp_path / "attempts", workers)
    assert results[1] is workers.returned["C2"]["result"] and results[1]["scene_status"] == "UNKNOWN"
    published = entry(evidence, "C2")
    assert published["directory"] == "parents/002" and published["status"] == "completed"
    assert published["reacquisition"] == reacquisition_record(status="failed", error=FAILED["error"])
    assert not (tmp_path / "attempts/parents/002/reacquire/parent-outcome.json").exists()


def test_an_infrastructure_failure_of_a_second_evaluation_publishes_nothing(game, tmp_path, scenes):
    scenes[("C2", "first")] = "UNKNOWN"
    auth = {"status": "failed", "infrastructure": True, "kind": "auth", "error": "JudgeUnmeasurable: auth: 401"}
    destination = tmp_path / "attempts"
    with pytest.raises(JudgeUnmeasurable) as stopped:
        reacquire(game, destination, Workers({("C2", "second"): auth}))
    assert stopped.value.kind == "auth"
    assert not (destination / "parents/result.json").exists()
    for number in ("001", "002", "003"):
        assert json.loads((destination / "parents" / number / "parent-outcome.json").read_text())["status"] == "completed"
    # Every first evaluation is reused; only the lost second evaluation runs again.
    again = Workers()
    _, evidence = reacquire(game, destination, again)
    assert again.calls == ["C2:second"]
    assert [part["reused"] for part in evidence["parents"]] == [True, False, True]
    assert entry(evidence, "C2")["reacquisition"]["adopted"] is True


def test_no_second_evaluation_starts_before_every_first_one_finished(game, tmp_path, scenes):
    for cid in ("C1", "C3"):
        scenes[(cid, "first")] = "UNKNOWN"
    workers = Workers(delays={"C1": 0, "C2": 0.6, "C3": 0.2})
    reacquire(game, tmp_path / "attempts", workers, concurrency=3)
    seconds = [index for index, (event, key) in enumerate(workers.events) if event == "start" and isinstance(key, tuple)]
    first_ends = [index for index, (event, key) in enumerate(workers.events) if event == "end" and isinstance(key, str)]
    assert len(seconds) == 2 and len(first_ends) == 3
    assert max(first_ends) < min(seconds)
    assert workers.peak == 3


@pytest.mark.parametrize("concurrency", [1, 2])
def test_the_concurrency_limit_holds_across_both_evaluations(game, tmp_path, scenes, concurrency):
    spec = specification(("C1", "C2", "C3", "C4"))
    for cid in ("C1", "C2", "C3", "C4"):
        scenes[(cid, "first")] = "UNKNOWN"
    workers = Workers(delays={key: 0.05 for cid in ("C1", "C2", "C3", "C4") for key in (cid, (cid, "second"))})
    reacquire(game, tmp_path / "attempts", workers, spec, concurrency=concurrency)
    assert len(workers.calls) == 8
    assert workers.peak == concurrency


def test_second_evaluations_out_of_budget_are_skipped_and_keep_the_first_result(game, tmp_path, scenes):
    scenes[("C2", "first")] = "UNKNOWN"
    now = [0.0]
    workers = Workers(before=lambda request: now.__setitem__(0, now[0] + 1000))
    results, evidence = reacquire(game, tmp_path / "attempts", workers, concurrency=1,
                                  wall_budget=4000, clock=lambda: now[0])
    assert workers.calls == list(PARENTS)
    assert results[1] is workers.returned["C2"]["result"]
    assert [d["status"] for d in results[1]["diagnostics"]] == ["UNKNOWN"]   # judged, not unevaluated
    assert [part["status"] for part in evidence["parents"]] == ["completed"] * 3
    assert entry(evidence, "C2")["reacquisition"] == reacquisition_record(
        status="skipped", error="wall budget exhausted")


def test_a_parent_skipped_in_its_first_evaluation_is_not_reacquired(game, tmp_path, scenes):
    scenes[("C1", "first")] = "UNKNOWN"
    now = [0.0]
    workers = Workers(before=lambda request: now.__setitem__(0, now[0] + 1000))
    results, evidence = reacquire(game, tmp_path / "attempts", workers, concurrency=1,
                                  wall_budget=3000, clock=lambda: now[0])
    assert workers.calls == ["C1", "C2"]
    assert [part["status"] for part in evidence["parents"]] == ["completed", "completed", "skipped"]
    assert "reacquisition" not in entry(evidence, "C3")
    assert entry(evidence, "C1")["reacquisition"]["status"] == "skipped"
    assert_unevaluated(results[2], "C3")


def test_a_rerun_reuses_both_evaluations_until_the_feedback_changes(game, tmp_path, scenes):
    scenes[("C2", "first")] = "UNKNOWN"
    destination = tmp_path / "attempts"
    reacquire(game, destination, Workers())
    again = Workers()
    results, evidence = reacquire(game, destination, again)
    assert again.calls == []
    assert [part["reused"] for part in evidence["parents"]] == [True, True, True]
    assert entry(evidence, "C2")["reacquisition"]["reused"] is True
    assert entry(evidence, "C2")["directory"] == "parents/002/reacquire"
    # The first evaluation runs again and finds the same gaps: the second is still reused.
    (destination / "parents/002/parent-outcome.json").unlink()
    same = Workers()
    reacquire(game, destination, same)
    assert same.calls == ["C2"]
    # Now only one judge stays UNKNOWN (3-way split under majority arbitration): different findings, so a new second evaluation.
    (destination / "parents/002/parent-outcome.json").unlink()
    scenes[("C2", "first")] = ["UNKNOWN", "PASS", "FAIL"]
    changed = Workers()
    _, evidence = reacquire(game, destination, changed)
    assert changed.calls == ["C2", "C2:second"]
    assert changed.requests[1]["initial_repair_feedback"] == feedback(unknown_finding("C2", repeats=(1,)))
    assert entry(evidence, "C2")["reacquisition"]["reused"] is False


def test_a_case_that_passed_first_and_failed_second_is_flagged_and_the_deciding_row_published(
        game, tmp_path, scenes):
    spec = specification(cases=["standing", "moving"])
    cases = [f"{row['atom_id']}/{row['case_id']}" for row in atomic_cases(spec) if row["criterion_id"] == "C2"]
    assert len(cases) == 2
    scenes[("C2", "first")] = [["PASS", "UNKNOWN"]] * 2
    scenes[("C2", "second")] = [["FAIL", "PASS"]] * 2
    workers = Workers()
    results, evidence = reacquire(game, tmp_path / "attempts", workers, spec)
    assert results[1] is workers.returned[("C2", "second")]["result"] and results[1]["scene_status"] == "FAIL"
    record = entry(evidence, "C2")["reacquisition"]
    assert record["undecided_cases"] == [cases[1]]
    assert record["first_case_statuses"] == {cases[0]: "PASS", cases[1]: "UNKNOWN"}
    assert record["second_case_statuses"] == {cases[0]: "FAIL", cases[1]: "PASS"}
    assert record["conflicting_cases"] == [cases[0]] and record["adopted"] is True
    # Told only about the open case: the passed case is not named in the feedback.
    request = workers.requests[-1]
    assert cases[0].split("/")[1] not in json.dumps(request["initial_repair_feedback"])
    enforce_score_admission(results)
    outcome, _ = score_run(fixtures["criteria"](spec), results, rubric_specification=spec)
    assert outcome.evaluation_completed is True and outcome.score < 1


def test_the_merge_passes_a_reacquisition_record_through_as_a_copy(game, tmp_path, scenes, monkeypatch):
    merged = []
    original_merge = scene_by_parent.merge_evidence
    monkeypatch.setattr(scene_by_parent, "merge_evidence",
                        lambda spec, parts, **kwargs: merged.append((spec, parts, kwargs)) or original_merge(
                            spec, parts, **kwargs))
    evaluate(game, tmp_path / "attempts", Workers({"C3": FAILED}))
    [(spec, parts, kwargs)] = merged
    assert all("reacquisition" not in part for part in parts)
    record = {"directory": "parents/001/reacquire", "adopted": False, "nested": {"cases": ["C1.a1/default"]}}
    failed = {"directory": "parents/003/reacquire", "adopted": False, "status": "failed", "error": "x"}
    given = [{**parts[0], "reacquisition": record}, {**parts[1], "reacquisition": None},
             {**parts[2], "reacquisition": failed}]
    snapshot = copy.deepcopy(given)
    evidence = original_merge(spec, given, **kwargs)
    assert given == snapshot
    first, second, third = evidence["parents"]
    assert first["reacquisition"] == record and first["reacquisition"] is not record
    assert first["reacquisition"]["nested"] is not record["nested"]
    assert "reacquisition" not in second
    assert third["status"] == "failed" and third["reacquisition"] == failed
    record["nested"]["cases"].append("changed")
    assert first["reacquisition"]["nested"]["cases"] == ["C1.a1/default"]
    assert {key: value for key, value in evidence.items() if key != "parents"} == {
        key: value for key, value in original_merge(spec, parts, **kwargs).items() if key != "parents"}


# A 1x1 PNG: invoke_json attaches the screenshots a scenario's events name.
PIXEL = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
                      "0000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


AUDIT_OK = {"checked_scenario_ids": ["shot"], "bridge_safety": "inert", "bridge_reason": "source inspected",
            "issues": []}
REJECTION = "shot clicks the pause menu, not the weapon: bind the click to the weapon button"
AUDIT_REJECTS = {**AUDIT_OK, "issues": [{"kind": "adapter", "scenario_ids": ["shot"], "reason": REJECTION}]}


def fake_model(monkeypatch, module, view, evaluation, calls, statuses="PASS", audits=(), tamper=None):
    """A model_call through `module`'s real invoke_json, whose provider answers as test_atomic_scene.

    Every call records its stage and the prompt the provider received; a judgment call also
    records the bytes of every file in its working directory, the files a CLI judge could open.
    `audits` are the successive audit answers (then AUDIT_OK); `tamper(inputs)` runs once, inside
    the first judgment call.
    """
    cid = view["detailed_rubrics"]["rubrics"][0]["criterion_id"]
    judged, audited, pending = [], [], [tamper]

    def provider(work, prompt, name, model, timeout, images, **_):
        call = {"evaluation": evaluation, "parent_id": cid, "stage": name, "prompt": prompt}
        if name.startswith("judgment"):
            call["files"] = {path.relative_to(work).as_posix(): path.read_bytes()
                             for path in sorted(Path(work).rglob("*")) if path.is_file()}
            if pending[0] is not None:
                pending.pop()(Path(work))
                pending.append(None)
        calls.append(call)
        if name == "build":
            raw = fixtures["candidate"](view)
            raw["scenarios"][0]["criterion_id"] = cid
            return raw
        if name == "review":
            audited.append(name)
            return copy.deepcopy(audits[len(audited) - 1] if len(audited) <= len(audits) else AUDIT_OK)
        judged.append(name)
        per_judgment = [statuses] * 2 if isinstance(statuses, str) else statuses
        return verdict_for(view, per_judgment[(len(judged) - 1) % len(per_judgment)], evaluation, len(judged))

    async def model_call(work, prompt, name, harness_id, timeout, *args, **options):
        monkeypatch.setattr(deepseek_judge, "invoke_deepseek_json", provider)
        return await module.invoke_json(work, prompt, name, "deepseek-api+test", timeout, *args, **options)
    return model_call


def fake_capture(monkeypatch, module):
    async def execute_plan(source, entry, plan, work, record_video, **kwargs):
        runtime = fixtures["records"]()
        runtime[0]["criterion_id"] = plan.scenarios[0].criterion_id
        (Path(work) / "screenshots").mkdir(exist_ok=True)
        for event in runtime[0]["events"]:
            (Path(work) / event["screenshot"]).write_bytes(PIXEL)
        return runtime

    monkeypatch.setattr(module, "execute_plan", execute_plan)


@pytest.fixture
def transport(monkeypatch):
    """The real evaluate_scenes and the real invoke_json of each parent, with a fake provider.

    Returns (verdicts, audits, calls): judge statuses and audit answers keyed by (parent id,
    "first" | "second"), and every recorded call (see fake_model). Run with concurrency 1.
    """
    verdicts, audits, calls = {}, {}, []

    async def evaluate_scenes(**kwargs):
        view = kwargs["rubric_specification"]
        key = (view["detailed_rubrics"]["rubrics"][0]["criterion_id"], evaluation_of(kwargs["destination"]))
        return await ORIGINAL_EVALUATE_SCENES(**kwargs, model_call=fake_model(
            monkeypatch, scene_harness, view, key[1], calls, verdicts.get(key, "PASS"), audits.get(key, ())))

    fake_capture(monkeypatch, scene_harness)
    monkeypatch.setattr(scene_harness, "evaluate_scenes", evaluate_scenes)
    return verdicts, audits, calls


def judge_calls(calls):
    return [call for call in calls if call["stage"].startswith("judgment")]


def evaluation_root(destination, call):
    """Where the evaluation that made `call` ran: a round, or one of a parent's two evaluations."""
    destination = Path(destination)
    if not (destination / "parents").is_dir():
        return destination
    folder = destination / "parents" / f"{int(call['parent_id'][1:]):03d}"
    return folder / scene_by_parent.REACQUIRE if call["evaluation"] == "second" else folder


def judged_work(destination, call):
    """The attempt directory whose judgment archive bound exactly the files this judge was given.

    Files invoke_json itself writes into the judge's directory (judgment*-request.json) come
    after the binding and are not part of it.
    """
    given = {name: hashlib.sha256(data).hexdigest() for name, data in call["files"].items()
             if not name.startswith("judgment")}
    root = evaluation_root(destination, call)
    works = {path.parents[2] for path in root.glob("attempt-*/judgment-attempts/*/input-bindings.json")
             if json.loads(path.read_text()) == given}
    assert len(works) == 1, works
    return works.pop()


def work_files(work, names):
    return {name: hashlib.sha256((work / name).read_bytes()).hexdigest() for name in names}


# Every file of the judge directory comes from its attempt directory, under the same name.
JUDGE_INPUT_DIRECTORIES = ("source", "game", "screenshots")
JUDGE_INPUT_FILES = ("request.json", "plan.json", "runtime.json", "review.json", "interventions.json",
                     "review-request.json", "cleanup.json", "actor-binding.json", "recovery.json",
                     "blocked-adapter.json", "schema.json", "discovery.json")
JUDGE_BLIND_MARKERS = ("first_evidence_collection", "repair_feedback", "previous_candidate", "targeted_repair")
REQUEST_KEPT = ("rubric_specification", "atomic_cases", "entry", "criteria", "task_prompt")


def expected_judge_files(work, *, filtered):
    names = [path.relative_to(work).as_posix() for directory in JUDGE_INPUT_DIRECTORIES
             for path in sorted((work / directory).rglob("*")) if path.is_file()]
    names += [name for name in JUDGE_INPUT_FILES if (work / name).is_file()
              and not (filtered and name == "review-request.json")]
    return set(names)


def assert_blind_judges(destination, calls, markers):
    """Under re-acquisition no judge can open anything of the build history or the feedback."""
    judgments = judge_calls(calls)
    assert judgments
    for call in judgments:
        work = judged_work(destination, call)
        files = {name: data for name, data in call["files"].items() if not name.startswith("judgment")}
        assert set(files) == expected_judge_files(work, filtered=True)
        assert "review-request.json" not in call["files"]
        for name, data in call["files"].items():
            for marker in markers:
                assert marker.encode() not in data, (call["evaluation"], call["parent_id"], name, marker)
        given, full = json.loads(files["request.json"]), json.loads((work / "request.json").read_text())
        assert given == {key: value for key, value in full.items()
                         if key not in scene_harness.JUDGE_EXCLUDED_REQUEST_KEYS}
        assert set(full) - set(given) == set(full) & scene_harness.JUDGE_EXCLUDED_REQUEST_KEYS
        assert "repair_feedback" in full and all(key in given for key in REQUEST_KEPT)
        # Everything else is the attempt's own file, byte for byte.
        assert {name: hashlib.sha256(data).hexdigest() for name, data in files.items() if name != "request.json"} == (
            work_files(work, set(files) - {"request.json"}))
        assert hashlib.sha256(files["request.json"]).hexdigest() != work_files(work, ["request.json"])["request.json"]


def assert_unfiltered_judges(destination, calls):
    """Every judge is given its attempt's own files, byte for byte, review-request.json included."""
    judgments = judge_calls(calls)
    assert judgments
    for call in judgments:
        work = judged_work(destination, call)
        files = {name: data for name, data in call["files"].items() if not name.startswith("judgment")}
        assert set(files) == expected_judge_files(work, filtered=False)
        assert {"request.json", "review-request.json"} <= set(files)
        assert {name: hashlib.sha256(data).hexdigest() for name, data in files.items()} == work_files(work, files)
        assert "repair_feedback" in json.loads(files["request.json"])


def feedback_markers(cid):
    """Text only the re-acquisition feedback of `cid` carries."""
    return [judge_reasoning(cid, "first", 1, "UNKNOWN"), judge_reasoning(cid, "first", 2, "UNKNOWN"),
            "first_evidence_collection", scene_by_parent.REACQUISITION_NOTE[:80]]


def reacquired_through_the_transport(game, tmp_path, transport, second_audits=()):
    verdicts, audits, calls = transport
    verdicts[("C2", "first")] = "UNKNOWN"
    audits[("C2", "second")] = second_audits
    workers = Workers()
    destination = tmp_path / "attempts"
    results, evidence = reacquire(game, destination, workers, concurrency=1)
    assert entry(evidence, "C2")["reacquisition"]["adopted"] is True and results[1]["scene_status"] == "PASS"
    second = [call for call in calls if call["evaluation"] == "second"]
    assert {call["parent_id"] for call in second} == {"C2"}
    first = [call for call in calls if call["evaluation"] == "first"]
    assert [call["stage"] for call in first if call["parent_id"] == "C2"] == ["build", "review", "judgment", "judgment"]
    assert [call["stage"] for call in second] == ["build", "review"] * (1 + len(second_audits)) + ["judgment"] * 2
    return destination, entry(evidence, "C2"), second, first


def test_the_second_build_is_told_what_evidence_was_missing(game, tmp_path, transport):
    destination, published, second, first = reacquired_through_the_transport(game, tmp_path, transport)
    request = json.loads((destination / published["attempt_directory"] / "request.json").read_text())
    expected = feedback(unknown_finding("C2"))
    assert request["repair_feedback"][:1] == expected
    [build] = [call for call in second if call["stage"] == "build"]
    for marker in feedback_markers("C2"):
        assert marker in build["prompt"]
    # Nothing of the kind reached any stage of a first evaluation.
    for call in first:
        assert not any(marker in call["prompt"] for marker in feedback_markers("C2")), call["stage"]


def test_which_stages_of_the_second_evaluation_receive_the_feedback(game, tmp_path, transport):
    _, _, second, _ = reacquired_through_the_transport(game, tmp_path, transport)
    seen = {call["stage"] for call in second if all(marker in call["prompt"] for marker in feedback_markers("C2"))}
    stages = {call["stage"] for call in second}
    assert {"build", "review"} <= stages and any(stage.startswith("judgment") for stage in stages)
    # The builder and the auditor of its plan are given the findings; no judge is.
    assert seen == {"build", "review"}


def test_no_judge_of_the_second_evaluation_is_prompted_with_the_feedback(game, tmp_path, transport):
    _, _, second, _ = reacquired_through_the_transport(game, tmp_path, transport)
    judgments = [call for call in second if call["stage"].startswith("judgment")]
    assert len(judgments) == 2
    for call in judgments:
        for marker in feedback_markers("C2") + ["repair_feedback", "initial_repair_feedback"]:
            assert marker not in call["prompt"]


def test_no_file_any_judge_of_a_reacquiring_run_can_open_holds_feedback_or_build_history(
        game, tmp_path, transport):
    destination, published, second, first = reacquired_through_the_transport(game, tmp_path, transport)
    # Both evaluations of every parent: the first ones have an empty repair_feedback, still withheld.
    assert len(judge_calls(first)) == 6 and len(judge_calls(second)) == 2
    assert_blind_judges(destination, first + second, feedback_markers("C2") + list(JUDGE_BLIND_MARKERS))
    work = destination / published["attempt_directory"]
    assert json.loads((work / "request.json").read_text())["repair_feedback"] == feedback(unknown_finding("C2"))


def test_an_in_run_repair_of_the_second_evaluation_stays_out_of_its_judges_directory(game, tmp_path, transport):
    destination, published, second, _ = reacquired_through_the_transport(
        game, tmp_path, transport, second_audits=(AUDIT_REJECTS,))
    work = destination / published["attempt_directory"]
    request = json.loads((work / "request.json").read_text())
    # The judged attempt is the targeted repair: its own request carries the whole build history.
    assert request["repair_feedback"][:1] == feedback(unknown_finding("C2"))
    [rejected] = request["repair_feedback"][1:]
    assert rejected["review"] == AUDIT_REJECTS and REJECTION in json.dumps(rejected)
    assert request["previous_candidate"]["scenarios"][0]["id"] == "shot"
    assert request["targeted_repair"]["flagged_scenario_ids"] == ["shot"]
    [build] = [call for call in second if call["stage"] == "build"][1:]
    assert REJECTION in build["prompt"]
    assert_blind_judges(destination, second,
                        feedback_markers("C2") + list(JUDGE_BLIND_MARKERS) + [REJECTION])


def round_level(game, destination, module, monkeypatch, calls, tamper=None, **options):
    """One round-level evaluate_scenes of a one-parent specification through `module`."""
    spec = specification(("C1",))
    fake_capture(monkeypatch, module)
    evaluate_scenes = module.evaluate_scenes if module is not scene_harness else ORIGINAL_EVALUATE_SCENES
    return asyncio.run(evaluate_scenes(
        source=game, entry="index.html", criteria=fixtures["criteria"](spec), prompt=spec["input"]["task_prompt"],
        destination=destination, harness_id="mock", record_video=False, rubric_specification=spec,
        model_call=fake_model(monkeypatch, module, spec, "first", calls, tamper=tamper), **options))


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def test_the_judgment_archive_binds_the_filtered_request_and_the_work_request_is_untouched(
        game, tmp_path, monkeypatch):
    calls, destination = [], tmp_path / "attempts"
    _, evidence = round_level(game, destination, scene_harness, monkeypatch, calls,
                              evaluation_policy=policy(REACQUIRING))
    work = destination / evidence["directory"]
    judgments = judge_calls(calls)
    assert len(judgments) == 2 and {judged_work(destination, call) for call in judgments} == {work}
    [given] = {call["files"]["request.json"] for call in judgments}
    bindings = [json.loads(path.read_text()) for path in sorted(work.glob("judgment-attempts/*/input-bindings.json"))]
    assert len(bindings) == 2
    for bound in bindings:
        assert bound["request.json"] == sha256(given) != sha256((work / "request.json").read_bytes())
        assert "review-request.json" not in bound
    # The attempt's own request keeps its full history; the archive and result hashes are of the files on disk.
    assert json.loads((work / "request.json").read_text()) == {**json.loads(given), "repair_feedback": []}
    result = json.loads((work / "result.json").read_text())
    assert result["judgment_archive_sha256"] == evidence["judgment_archive_sha256"]
    assert result["judgment_archive_sha256"] == {
        path.relative_to(work).as_posix(): sha256(path.read_bytes())
        for path in sorted((work / "judgment-attempts").rglob("*")) if path.is_file()}
    for slot in result["repeat_slots"]:
        assert slot["artifact_sha256"] == {
            path.relative_to(work / slot["archive"]).as_posix(): sha256(path.read_bytes())
            for path in sorted((work / slot["archive"]).rglob("*")) if path.is_file()}


@pytest.mark.parametrize("change", ["modify", "delete"])
def test_a_judge_that_changes_its_filtered_request_invalidates_the_attempt(game, tmp_path, monkeypatch, change):
    def tamper(inputs):
        path = inputs / "request.json"
        if change == "delete":
            path.unlink()
        else:
            path.write_text(path.read_text() + " ")

    calls, destination = [], tmp_path / "attempts"
    _, evidence = round_level(game, destination, scene_harness, monkeypatch, calls, tamper=tamper,
                              evaluation_policy=policy(REACQUIRING))
    [invalid] = destination.glob("*/invalid.json")
    assert json.loads(invalid.read_text())["error"] == (
        "invalid_scene_attempt: frozen judgment input changed during invocation")
    assert not (invalid.parent / "result.json").exists()
    # The work request was never touched; the attempt that published is a new one.
    assert "repair_feedback" in json.loads((invalid.parent / "request.json").read_text())
    assert evidence["directory"] != invalid.parent.name


ROUND_POLICIES = {"no policy": None, "default": "default", "legacy-v5": "legacy-v5",
                  "shared-trigger-scope": "shared-trigger-scope"}


@pytest.mark.parametrize("name", list(ROUND_POLICIES))
def test_round_level_judges_get_their_attempts_files_unchanged(game, tmp_path, monkeypatch, name):
    calls = []
    options = {} if ROUND_POLICIES[name] is None else {"evaluation_policy": policy(ROUND_POLICIES[name])}
    round_level(game, tmp_path / "attempts", scene_harness, monkeypatch, calls, **options)
    assert len(judge_calls(calls)) == 2
    assert_unfiltered_judges(tmp_path / "attempts", calls)


def test_per_parent_judges_get_their_attempts_files_unchanged(game, tmp_path, transport):
    verdicts, _, calls = transport
    verdicts[("C2", "first")] = "UNKNOWN"
    evaluate(game, tmp_path / "attempts", Workers(), concurrency=1)
    assert len(judge_calls(calls)) == 6
    assert_unfiltered_judges(tmp_path / "attempts", calls)


def harness_at(commit, tmp_path, monkeypatch):
    try:
        text = subprocess.run(["git", "show", f"{commit}:app/services/scene_harness.py"], cwd=Path(__file__).parents[1],
                              capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip(f"commit {commit} is not available")
    path = tmp_path / f"scene_harness_{commit}.py"
    path.write_text(text)
    name = f"scene_harness_at_{commit}"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    # pydantic resolves the Plan models' annotations through sys.modules.
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


def judge_directories(calls):
    return [{name: hashlib.sha256(data).hexdigest() for name, data in call["files"].items()} for call in judge_calls(calls)]


@pytest.mark.parametrize("name", ["no policy", "default", "per-parent"])
def test_judge_directories_without_reacquisition_match_attempt_files_and_repeat_slots(
        game, tmp_path, monkeypatch, name):
    options = {"evaluation_policy": policy(name)} if name != "no policy" else {}
    calls = []
    destination = tmp_path / "attempts"
    _, evidence = round_level(game, destination, scene_harness, monkeypatch, calls, **options)
    assert len(judge_calls(calls)) == 2
    dirs = judge_directories(calls)
    # Both independent judge slots see byte-identical directories without reacquisition.
    assert dirs[0] == dirs[1]
    assert "review-request.json" in dirs[0]
    assert "request.json" in dirs[0]
    work = destination / evidence["directory"]
    for rel, digest in dirs[0].items():
        disk = work / rel
        if disk.is_file():
            assert sha256(disk.read_bytes()) == digest


def test_the_reacquiring_judge_directory_filters_only_request_and_drops_review_request(
        game, tmp_path, monkeypatch):
    base_calls, reacq_calls = [], []
    round_level(game, tmp_path / "base" / "attempts", scene_harness, monkeypatch, base_calls,
                evaluation_policy=policy("per-parent"))
    round_level(game, tmp_path / "reacq" / "attempts", scene_harness, monkeypatch, reacq_calls,
                evaluation_policy=policy(REACQUIRING))
    for before, after in zip(judge_directories(base_calls), judge_directories(reacq_calls), strict=True):
        assert set(before) - set(after) == {"review-request.json"} and set(after) <= set(before)
        # Only request.json (filtered) and judgment-request.json (policy metadata) may differ;
        # all captured evidence, source, plan, runtime, schema, and screenshots stay byte-identical.
        assert {name for name in after if after[name] != before[name]} <= {"request.json", "judgment-request.json"}
        assert "request.json" in {name for name in after if after[name] != before[name]}


def test_the_per_parent_policy_runs_no_second_evaluation(game, tmp_path, scenes):
    scenes[("C2", "first")] = "UNKNOWN"
    workers = Workers()
    destination = tmp_path / "attempts"
    results, evidence = evaluate(game, destination, workers)
    assert sorted(workers.calls) == sorted(PARENTS)
    assert all("initial_repair_feedback" not in request for request in workers.requests)
    assert results[1] is workers.returned["C2"]["result"] and results[1]["scene_status"] == "UNKNOWN"
    assert all("reacquisition" not in part for part in evidence["parents"])
    assert not list((destination / "parents").glob("*/reacquire"))


# --- run_worker: the real process boundary ----------------------------------------------------------

@pytest.fixture
def launched(monkeypatch):
    """run_worker with the worker module replaced by an inline script receiving the same paths."""
    scripts = []
    original = scene_by_parent.start_model_process

    async def start(*args, **kwargs):
        assert args[1:3] == ("-m", "app.services.scene_parent_worker")
        return await original(sys.executable, "-c", scripts[-1], *args[3:], **kwargs)

    monkeypatch.setattr(scene_by_parent, "start_model_process", start)
    return scripts


PIDS = textwrap.dedent("""
    import json, os, signal, subprocess, sys, time
    request, outcome = sys.argv[1:3]
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    pids_path = os.path.join(os.path.dirname(request), "pids.json")
    tmp_path = pids_path + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump([os.getpid(), child.pid], f)
    os.replace(tmp_path, pids_path)
""")


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A killed grandchild may linger as a zombie until init reaps it.
    try:
        return os.waitpid(pid, os.WNOHANG) == (0, 0)
    except ChildProcessError:
        return True


def assert_gone(folder):
    pids = json.loads((folder / "pids.json").read_text())
    deadline = time.monotonic() + 5
    while any(alive(pid) for pid in pids) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not any(alive(pid) for pid in pids)


def test_run_worker_returns_the_outcome_the_worker_wrote(tmp_path, launched):
    launched.append(textwrap.dedent("""
        import json, sys
        request, outcome = sys.argv[1:3]
        assert json.load(open(request))["parent_id"] == "C1"
        json.dump({"status": "completed", "result": {"criterion_id": "C1"}, "evidence": {}}, open(outcome, "w"))
    """))
    outcome = asyncio.run(scene_by_parent.run_worker({"parent_id": "C1"}, tmp_path, 60))
    assert outcome == {"status": "completed", "result": {"criterion_id": "C1"}, "evidence": {}}
    assert (tmp_path / scene_by_parent.LOG_NAME).is_file()


def test_run_worker_reports_a_worker_that_left_no_outcome(tmp_path, launched):
    # An outcome left by an earlier run of this parent is never mistaken for this run's.
    (tmp_path / scene_by_parent.OUTCOME_NAME).write_text(json.dumps({"status": "completed"}))
    launched.append("import sys; print('crashed'); sys.exit(3)")
    outcome = asyncio.run(scene_by_parent.run_worker({"parent_id": "C1"}, tmp_path, 60))
    assert (outcome["status"], outcome["kind"], outcome["infrastructure"]) == ("failed", "worker_lost", False)
    assert "exited 3" in outcome["error"]
    assert "crashed" in (tmp_path / scene_by_parent.LOG_NAME).read_text()


@pytest.mark.parametrize("ignore_term", [False, True])
def test_run_worker_stops_a_worker_that_exceeds_its_timeout(tmp_path, launched, monkeypatch, ignore_term):
    monkeypatch.setattr(scene_by_parent, "STOP_GRACE_SECONDS", 0.5)
    launched.append(PIDS + ("signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" if ignore_term else "")
                    + "time.sleep(60)\n")
    started = time.monotonic()
    outcome = asyncio.run(scene_by_parent.run_worker({"parent_id": "C1"}, tmp_path, 1))
    assert (outcome["status"], outcome["kind"], outcome["infrastructure"]) == ("failed", "parent_timeout", False)
    assert time.monotonic() - started < 15
    assert_gone(tmp_path)


def test_cancelling_run_worker_kills_the_worker(tmp_path, launched):
    launched.append(PIDS + "time.sleep(60)\n")

    async def cancel():
        task = asyncio.create_task(scene_by_parent.run_worker({"parent_id": "C1"}, tmp_path, 60))
        while not (tmp_path / "pids.json").exists():
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(cancel())
    assert_gone(tmp_path)


# --- the Arena picks the evaluator from the bound policy -----------------------------------------------

MAIN_KEYWORDS = {"source", "entry", "criteria", "prompt", "destination", "harness_id", "timeout",
                 "progress_harness", "rubric_specification", "atomic_start_binding", "atomic_start_policies",
                 "record_video", "on_step"}


async def judge_one_run(tmp_path, monkeypatch, metrics, by_parent=None, prior=(), seen=None):
    """run_scene_judging for one run; `seen` receives the stored rows and run after it returns."""
    spec = specification()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with sessions() as db:
        db.add(EvalTask(id="task", prompt=spec["input"]["task_prompt"], judge_model="gpt-test",
                        judge_harness="codex+gpt-test", status="pending",
                        criteria_json=fixtures["criteria"](spec), rubric_specification_json=spec))
        db.add(ModelRun(id="run", task_id="task", model="fixture", display_name="fixture", status="completed",
                        score=0.75 if prior else None, generated_html_path="index.html",
                        metrics_json={"scoring_mode": "scene_harness", **metrics}))
        for row in prior:
            db.add(JudgeResult(run_id="run", **row))
        await db.commit()
    game = tmp_path / "sandbox/task/run"
    game.mkdir(parents=True)
    (game / "index.html").write_text("fixture")
    calls = []

    def recorder(name):
        async def evaluate(**kwargs):
            calls.append((name, kwargs))
            criteria = kwargs["criteria"]
            return scene_by_parent.unevaluated_rows(kwargs["rubric_specification"], criteria, "stub"), {
                "directory": "stub", "attempt": 1}
        return evaluate

    events = []

    async def emit(task_id, event):
        events.append(event)

    monkeypatch.setattr(settings, "sandbox_dir", tmp_path / "sandbox")
    monkeypatch.setattr(scene_evaluation, "evaluate_scenes", recorder("round"))
    monkeypatch.setattr(scene_evaluation, "evaluate_scenes_by_parent", by_parent or recorder("parent"))
    await scene_evaluation.run_scene_judging("task", sessions, emit)
    if seen is not None:
        async with sessions() as db:
            stored = (await db.execute(select(JudgeResult).order_by(JudgeResult.criterion_id))).scalars().all()
            seen["rows"] = [(r.criterion_id, r.passed, r.evidence_type, r.judge_reasoning) for r in stored]
            run = await db.get(ModelRun, "run")
            seen.update(run=(run.status, run.score), metrics=run.metrics_json, events=events,
                        task=(await db.get(EvalTask, "task")).status)
    await engine.dispose()
    return calls


def test_a_run_bound_to_per_parent_evidence_is_evaluated_per_parent(tmp_path, monkeypatch):
    bound = policy()
    calls = asyncio.run(judge_one_run(tmp_path, monkeypatch, {
        "evaluation_policy": bound, "evaluator_sha256": identity.LOADED_EVALUATOR_SHA256}))
    [(name, kwargs)] = calls
    assert name == "parent"
    assert set(kwargs) == MAIN_KEYWORDS | {"evaluation_policy", "evaluator_sha256", "judge_api_sha256",
                                           "browser_gate"}
    assert kwargs["evaluator_sha256"] == identity.LOADED_EVALUATOR_SHA256
    assert kwargs["judge_api_sha256"] is None                     # not a direct Terra judge
    assert kwargs["evaluation_policy"] == bound
    assert kwargs["destination"] == tmp_path / "sandbox/task/judge_run/scene-attempts"
    # One gate for the host's sandbox, shared by every task's per-parent evaluation.
    assert kwargs["browser_gate"] == tmp_path / "sandbox/.scene-browser.lock"


EARLIER = [{"criterion_id": cid, "passed": True, "evidence_type": "scene_harness",
            "judge_reasoning": f"earlier verdict for {cid}"} for cid in PARENTS]
EARLIER_EVIDENCE = {"directory": "earlier", "attempt": 1}


def per_parent_run(workers):
    async def evaluate_scenes_by_parent(**kwargs):
        return await scene_by_parent.evaluate_scenes_by_parent(**kwargs, run_parent=workers)
    return evaluate_scenes_by_parent


def test_a_run_in_which_no_parent_was_evaluated_keeps_its_published_result(tmp_path, monkeypatch):
    seen = {}
    workers = Workers(dict.fromkeys(PARENTS, FAILED))
    asyncio.run(judge_one_run(tmp_path, monkeypatch, {
        "evaluation_policy": policy(), "evaluator_sha256": identity.LOADED_EVALUATOR_SHA256,
        "scene_evidence": EARLIER_EVIDENCE}, by_parent=per_parent_run(workers), prior=EARLIER, seen=seen))
    assert sorted(workers.calls) == sorted(PARENTS)
    assert seen["rows"] == [(r["criterion_id"], True, "scene_harness", r["judge_reasoning"]) for r in EARLIER]
    assert seen["run"] == ("completed", 0.75)
    assert seen["metrics"]["scene_evidence"] == EARLIER_EVIDENCE and "scoring" not in seen["metrics"]
    attempt = seen["metrics"]["evaluation_attempt"]
    assert attempt["status"] == "failed" and "no parent could be evaluated" in attempt["error"]
    assert [event["phase"] for event in seen["events"] if event["phase"] != "judge_step"] == ["scene_retry_required"]
    assert not (tmp_path / "sandbox/task/judge_run/scene-attempts/parents/result.json").exists()


def test_a_run_with_one_evaluated_parent_replaces_its_published_result(tmp_path, monkeypatch, scenes):
    seen = {}
    workers = Workers({"C2": FAILED, "C3": FAILED})
    asyncio.run(judge_one_run(tmp_path, monkeypatch, {
        "evaluation_policy": policy(), "evaluator_sha256": identity.LOADED_EVALUATOR_SHA256,
        "scene_evidence": EARLIER_EVIDENCE}, by_parent=per_parent_run(workers), prior=EARLIER, seen=seen))
    assert [(cid, passed) for cid, passed, *_ in seen["rows"]] == [("C1", True), ("C2", False), ("C3", False)]
    assert not any(reasoning.startswith("earlier") for *_, reasoning in seen["rows"])
    assert seen["run"] == ("unmeasurable", None)
    assert seen["metrics"]["scene_evidence"]["evidence_unit"] == "parent"
    assert seen["metrics"]["evaluation_attempt"]["status"] == "incomplete"


@pytest.mark.parametrize("bound", [
    None,
    "four-key",
    "default",
    "legacy-v5",
])
def test_every_other_run_reaches_the_round_evaluator_exactly_as_before(tmp_path, monkeypatch, bound):
    if bound == "four-key":
        current = policy("default")
        bound = {**current, "settings": {key: value for key, value in current["settings"].items()
                                         if key != "evidence_unit"}}
    elif bound is not None:
        bound = policy(bound)
    calls = asyncio.run(judge_one_run(tmp_path, monkeypatch, {} if bound is None else {"evaluation_policy": bound}))
    [(name, kwargs)] = calls
    assert name == "round"
    assert set(kwargs) == MAIN_KEYWORDS | ({"evaluation_policy"} if bound is not None else set())
    if bound is not None:
        assert kwargs["evaluation_policy"] == bound                # passed on as stored, not re-normalized
