"""Per-parent scene evaluation: scheduling, resume, budgets, failures and the Arena routing."""
import asyncio
import copy
import json
import os
from pathlib import Path
import runpy
import sys
import textwrap
import time

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base
from app.models import EvalTask, JudgeResult, ModelRun
from app.services import evaluation_policy, scene_by_parent, scene_evaluation, scene_harness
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


def specification(parents=PARENTS):
    """test_atomic_scene's one-parent specification, advisory-authored, with cloned parents C2, C3."""
    spec = fixtures["specification"]()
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


def model_for(view):
    """Build, review and judge one parent view exactly as test_atomic_scene's single scene."""
    cid = view["detailed_rubrics"]["rubrics"][0]["criterion_id"]

    async def model(work, prompt, name, *args, **kwargs):
        if name == "build":
            raw = fixtures["candidate"](view)
            raw["scenarios"][0]["criterion_id"] = cid
            return raw
        if name == "review":
            return {"checked_scenario_ids": ["shot"], "bridge_safety": "inert",
                    "bridge_reason": "source inspected", "issues": []}
        return fixtures["verdict"](view)
    return model


@pytest.fixture
def scenes(monkeypatch):
    """The real evaluate_scenes of each parent view, with a fake model and a fake browser."""
    async def evaluate_scenes(**kwargs):
        return await ORIGINAL_EVALUATE_SCENES(**kwargs, model_call=model_for(kwargs["rubric_specification"]))

    async def execute_plan(source, entry, plan, work, record_video, **kwargs):
        runtime = fixtures["records"]()
        runtime[0]["criterion_id"] = plan.scenarios[0].criterion_id
        return runtime

    monkeypatch.setattr(scene_harness, "evaluate_scenes", evaluate_scenes)
    monkeypatch.setattr(scene_harness, "execute_plan", execute_plan)


class Workers:
    """run_parent fake: the worker's own `evaluate` in-process, or a fabricated outcome per parent."""

    def __init__(self, outcomes=None, delays=None, before=None):
        self.outcomes, self.delays, self.before = outcomes or {}, delays or {}, before
        self.calls, self.timeouts, self.cancelled, self.returned, self.requests = [], [], [], {}, []
        self.active = self.peak = 0

    async def __call__(self, request, folder, timeout):
        cid = request["parent_id"]
        self.calls.append(cid)
        self.requests.append(request)
        self.timeouts.append(timeout)
        assert folder == Path(request["destination"]) and folder.is_dir()
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            if self.before is not None:
                self.before(request)
            await asyncio.sleep(self.delays.get(cid, 0))
            if cid in self.outcomes:
                outcome = copy.deepcopy(self.outcomes[cid])
            else:
                # One process per parent installs the gate once; in-process it would nest.
                outcome = await worker.evaluate({**request, "browser_gate": None})
            self.returned[cid] = outcome
            return outcome
        except asyncio.CancelledError:
            self.cancelled.append(cid)
            raise
        finally:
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
    with open(os.path.join(os.path.dirname(request), "pids.json"), "w") as f:
        json.dump([os.getpid(), child.pid], f)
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
