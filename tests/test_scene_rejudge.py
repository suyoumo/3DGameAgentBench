"""A new judgment of one published attempt's frozen evidence under changed policy settings."""
import asyncio
import hashlib
import json

import pytest

from app.services import evaluation_policy
from app.services.atomic_scene import JUDGE_PROMPT as ATOMIC_JUDGE_PROMPT, PARENT_ANCHORED_JUDGING_RULES, atomic_cases
from app.services.rubric_specification import specification_hash
from app.services.scene_harness import InvalidAttempt, digest_files, write_json
from app.services.scene_recovery import _file_hashes
from app.services.scene_rejudge import _change, admit, compare, judging_policy, rejudge
from test_atomic_scene import verdict
from test_scene_recovery import captured                                   # noqa: F401  pytest fixture

ANCHORED = {"judging_clauses": "parent_anchored"}
OLD = "must not reach the new judgment"


def picked(name, **options):
    return evaluation_policy.bindable(evaluation_policy.resolve("T149", requested=name, **options))


@pytest.fixture
def published(captured):
    """A completed attempt bound to the per-parent policy, with an earlier judgment of UNKNOWN."""
    work, options = captured
    spec = options["rubric_specification"]
    (work / "invalid.json").unlink()
    write_json(work / "cleanup.json", {"cleanup_errors": []})
    runtime = json.loads((work / "runtime.json").read_text())
    for row in runtime:
        row["cleanup_errors"] = []
    write_json(work / "runtime.json", runtime)
    request = json.loads((work / "request.json").read_text())
    request["evaluation_policy"] = picked("per-parent")
    write_json(work / "request.json", request)
    # What the earlier judgment wrote; none of it may reach the new judgment.
    write_json(work / "judgment.json", {"old_answer": OLD})
    (work / "judgment-attempts/001").mkdir(parents=True)
    write_json(work / "judgment-attempts/001/verdict.json", {"old_answer": OLD})
    write_json(work / "repeat-slots.json", {"old_answer": OLD})
    rows = [{"criterion_id": "C1", "atom_id": row["atom_id"], "case_id": row["case_id"], "status": "UNKNOWN",
             "reasoning": "old reasoning", "unknown_reason": "insufficient_evidence"} for row in atomic_cases(spec)]
    write_json(work / "result.json", {
        "results": [{"criterion_id": "C1", "scene_status": "UNKNOWN", "passed": False, "diagnostics": rows}],
        "attempt": 1, "source_sha256": digest_files(work / "source"), "game_sha256": digest_files(work / "game"),
        "rubric_specification_sha256": specification_hash(spec),
        "plan_sha256": hashlib.sha256((work / "plan.json").read_bytes()).hexdigest(),
        "evaluation_policy": request["evaluation_policy"], "base_judge_prompt_sha256": "old"})
    return work, options


def answer_model(options, calls, output=None):
    async def model(work, prompt, name, harness_id, timeout):
        calls.append({"work": work, "prompt": prompt, "name": name})
        for directory in (work, *(() if output is None else (output / "attempt",))):
            assert not (directory / "judgment.json").exists()
            assert not (directory / "result.json").exists()
            assert not (directory / "judgment-attempts/001/verdict.json").exists()
            # repeat-slots.json is written again by the new judgment after its first slot.
            assert not any(OLD in path.read_text(errors="replace")
                           for path in directory.rglob("*") if path.is_file())
        answer = verdict(options["rubric_specification"])
        answer["scenarios"][0]["checks"][0]["evidence_refs"][0]["event_index"] = 2
        return answer
    return model


async def forbidden(*args):
    pytest.fail("no model call may judge an attempt that was not admitted")


# --- judging_policy -------------------------------------------------------------------------

def test_the_judging_policy_changes_only_the_named_setting():
    captured_policy = picked("per-parent", rounds=3)
    policy = judging_policy({"evaluation_policy": captured_policy}, ANCHORED)
    assert policy["name"] == "per-parent+judging_clauses=parent_anchored"
    assert policy["schema"] == captured_policy["schema"]
    assert evaluation_policy.validate_policy(policy) == policy
    before, after = (evaluation_policy.policy_settings(p) for p in (captured_policy, policy))
    assert after == {**before, "judging_clauses": "parent_anchored"}
    assert after["advisory_model_rounds"] == 3 and after["evidence_unit"] == "parent"


def test_only_the_settings_that_differ_are_named():
    request = {"evaluation_policy": picked("per-parent")}
    both = judging_policy(request, {"source_review_view": "unset_omitted", **ANCHORED})
    assert both["name"] == "per-parent+judging_clauses=parent_anchored,source_review_view=unset_omitted"
    same_and_new = judging_policy(request, {"evidence_unit": "parent", **ANCHORED})
    assert same_and_new == judging_policy(request, ANCHORED)


@pytest.mark.parametrize("request_, overrides, message", [
    ({}, ANCHORED, "bound to an evaluation policy"),
    ({"evaluation_policy": None}, ANCHORED, "bound to an evaluation policy"),
    ({"evaluation_policy": "per-parent"}, {}, "at least one setting"),
    ({"evaluation_policy": "per-parent"}, ["judging_clauses"], "at least one setting"),
    ({"evaluation_policy": "per-parent"}, {"speed": 2}, "unknown evaluation policy settings"),
    ({"evaluation_policy": "per-parent"}, {"judging_clauses": "frozen"}, "nothing would differ"),
    ({"evaluation_policy": "per-parent-anchored"}, ANCHORED, "nothing would differ"),
    ({"evaluation_policy": "per-parent"}, {"judging_clauses": "loose"}, "judging_clauses"),
])
def test_a_judging_policy_that_would_not_differ_or_is_unknown_is_refused(request_, overrides, message):
    request = dict(request_)
    if isinstance(request.get("evaluation_policy"), str):
        request["evaluation_policy"] = picked(request["evaluation_policy"])
    with pytest.raises(ValueError, match=message):
        judging_policy(request, overrides)


# --- compare -------------------------------------------------------------------------------

def parent(statuses, criterion="C1"):
    return {"criterion_id": criterion, "scene_status": "MIXED", "passed": False, "diagnostics": [
        {"criterion_id": criterion, "atom_id": atom, "case_id": "default", "status": status,
         "reasoning": f"{atom} {status}", "unknown_reason": None if status in ("PASS", "FAIL") else "insufficient_evidence"}
        for atom, status in statuses.items()]}


@pytest.mark.parametrize("before, after, change", [
    ("PASS", "PASS", "same"), ("UNKNOWN", "UNKNOWN", "same"),
    ("UNKNOWN", "PASS", "newly_decided"), ("BLOCKED_ADAPTER", "FAIL", "newly_decided"),
    ("PASS", "UNKNOWN", "no_longer_decided"), ("FAIL", "BLOCKED_ADAPTER", "no_longer_decided"),
    ("PASS", "FAIL", "flipped"), ("FAIL", "PASS", "flipped"),
    ("UNKNOWN", "BLOCKED_ADAPTER", "other"), ("BLOCKED_ADAPTER", "UNKNOWN", "other"),
])
def test_each_status_change_has_one_name(before, after, change):
    assert _change(before, after) == change


def test_compare_reports_every_atom_case_and_names_the_flips():
    before = parent({"C1.a1": "PASS", "C1.a2": "UNKNOWN", "C1.a3": "PASS", "C1.a4": "PASS",
                     "C1.a5": "UNKNOWN", "C1.a6": "FAIL"})
    after = parent({"C1.a1": "PASS", "C1.a2": "PASS", "C1.a3": "UNKNOWN", "C1.a4": "FAIL",
                    "C1.a5": "BLOCKED_ADAPTER", "C1.a6": "PASS"})
    plain = {"criterion_id": "C2", "scene_status": "UNRESOLVED", "passed": False, "diagnostics": []}
    report = compare([before, plain], [after, plain])
    assert [(c["atom_id"], c["before"], c["after"], c["change"]) for c in report["cases"]] == [
        ("C1.a1", "PASS", "PASS", "same"), ("C1.a2", "UNKNOWN", "PASS", "newly_decided"),
        ("C1.a3", "PASS", "UNKNOWN", "no_longer_decided"), ("C1.a4", "PASS", "FAIL", "flipped"),
        ("C1.a5", "UNKNOWN", "BLOCKED_ADAPTER", "other"), ("C1.a6", "FAIL", "PASS", "flipped")]
    assert report["change_counts"] == {"same": 1, "newly_decided": 1, "no_longer_decided": 1,
                                       "flipped": 2, "other": 1}
    assert report["flipped"] == ["C1.a4", "C1.a6"]
    assert report["parents"] == {"C1": {"before": {"scene_status": "MIXED", "passed": False},
                                        "after": {"scene_status": "MIXED", "passed": False}}}
    case = report["cases"][1]
    assert (case["before_reasoning"], case["after_reasoning"]) == ("C1.a2 UNKNOWN", "C1.a2 PASS")
    assert (case["before_unknown_reason"], case["after_unknown_reason"]) == ("insufficient_evidence", None)


@pytest.mark.parametrize("before, after", [
    ([parent({"C1.a1": "PASS"})], [parent({"C1.a1": "PASS", "C1.a2": "PASS"})]),
    ([parent({"C1.a1": "PASS", "C1.a2": "PASS"})], [parent({"C1.a1": "PASS"})]),
    ([parent({"C1.a1": "PASS"})], [parent({"C1.a1": "PASS"}, criterion="C2")]),
])
def test_a_judgment_of_other_atom_cases_is_refused(before, after):
    with pytest.raises(InvalidAttempt, match="different atom cases"):
        compare(before, after)


@pytest.mark.parametrize("side", ["before", "after"])
def test_a_repeated_atom_case_is_refused(side):
    once, twice = [parent({"C1.a1": "PASS"})], [parent({"C1.a1": "PASS"}), parent({"C1.a1": "FAIL"})]
    with pytest.raises(InvalidAttempt, match="duplicate atom case"):
        compare(*((twice, once) if side == "before" else (once, twice)))


# --- admit ---------------------------------------------------------------------------------

def test_a_bound_published_attempt_is_admitted_read_only(published):
    work, _ = published
    before = _file_hashes(work)
    admitted, request, prior, plan = admit(work)
    assert admitted == work.resolve() and request["evaluation_policy"] == picked("per-parent")
    assert prior["results"][0]["diagnostics"] and [s.id for s in plan.scenarios] == ["shot"]
    assert _file_hashes(work) == before


def damage(work, defect):
    result = json.loads((work / "result.json").read_text())
    if defect == "no_result":
        (work / "result.json").unlink()
    elif defect == "invalid":
        write_json(work / "invalid.json", {"error": "discarded"})
    elif defect == "no_policy":
        request = json.loads((work / "request.json").read_text())
        request.pop("evaluation_policy")
        write_json(work / "request.json", request)
    elif defect == "plan_changed_on_disk":
        (work / "plan.json").write_bytes((work / "plan.json").read_bytes() + b"\n")
    elif defect == "request_policy_changed":
        request = json.loads((work / "request.json").read_text())
        request["evaluation_policy"] = picked("per-parent-anchored")
        write_json(work / "request.json", request)
    elif defect == "no_diagnostics":
        result["results"][0]["diagnostics"] = []
        write_json(work / "result.json", result)
    else:
        result[defect] = picked("per-parent-anchored") if defect == "evaluation_policy" else "0" * 64
        write_json(work / "result.json", result)


@pytest.mark.parametrize("defect, message", [
    ("no_result", "completed, published attempt"),
    ("invalid", "completed, published attempt"),
    ("no_policy", "evaluation policy"),
    ("plan_sha256", "does not bind"), ("source_sha256", "does not bind"), ("game_sha256", "does not bind"),
    ("rubric_specification_sha256", "does not bind"), ("evaluation_policy", "does not bind"),
    ("plan_changed_on_disk", "does not bind"), ("request_policy_changed", "does not bind"),
    ("no_diagnostics", "judged no atom"),
])
def test_an_attempt_whose_result_does_not_bind_its_files_is_refused(published, tmp_path, defect, message):
    work, _ = published
    damage(work, defect)
    with pytest.raises(InvalidAttempt, match=message):
        admit(work)
    with pytest.raises(InvalidAttempt, match=message):
        asyncio.run(rejudge(work, tmp_path / "rejudged", overrides=ANCHORED, model_call=forbidden))
    assert not (tmp_path / "rejudged").exists()


# --- rejudge -------------------------------------------------------------------------------

def test_a_new_judgment_reads_the_frozen_evidence_and_leaves_the_attempt_unchanged(published, tmp_path):
    work, options = published
    before = _file_hashes(work)
    calls, output = [], tmp_path / "rejudged"
    report = asyncio.run(rejudge(work, output, overrides=ANCHORED, timeout=60,
                                 model_call=answer_model(options, calls, output)))
    assert _file_hashes(work) == before
    assert len(calls) == 2 and len({str(call["work"]) for call in calls}) == 2
    for call in calls:
        assert call["name"] == "judgment"
        assert call["prompt"] == ATOMIC_JUDGE_PROMPT + PARENT_ANCHORED_JUDGING_RULES
        assert call["prompt"].count("PARENT-ANCHORED JUDGING") == 1
    assert {path.name for path in output.iterdir()} == {"experiment.json", "comparison.json", "attempt"}
    # The copy holds the evidence, and the new judgment's own files, never the earlier judgment's.
    copy = output / "attempt"
    assert (copy / "plan.json").read_bytes() == (work / "plan.json").read_bytes()
    assert (copy / "screenshots/2.png").read_bytes() == (work / "screenshots/2.png").read_bytes()
    assert not (copy / "judgment-attempts/001/verdict.json").exists()
    assert not any(OLD in path.read_text(errors="replace") for path in copy.rglob("*") if path.is_file())
    policy = judging_policy(json.loads((work / "request.json").read_text()), ANCHORED)
    new_result = json.loads((copy / "result.json").read_text())
    assert new_result["evaluation_policy"] == policy
    experiment = json.loads((output / "experiment.json").read_text())
    assert experiment["source_file_sha256"] == before
    assert experiment["judging_evaluation_policy"] == policy and experiment["overrides"] == ANCHORED
    assert experiment["source_evaluation_policy"] == picked("per-parent")
    assert experiment["published_result_used_as_ground_truth"] is False and experiment["score_use"] == "none"
    assert json.loads((output / "comparison.json").read_text()) == json.loads(json.dumps(report))
    assert report["judging_evaluation_policy"]["name"] == "per-parent+judging_clauses=parent_anchored"
    assert report["base_judge_prompt_sha256"] == {
        "before": "old",
        "after": hashlib.sha256((ATOMIC_JUDGE_PROMPT + PARENT_ANCHORED_JUDGING_RULES).encode()).hexdigest()}
    cases = atomic_cases(options["rubric_specification"])
    assert [(c["atom_id"], c["before"], c["after"], c["change"]) for c in report["cases"]] == [
        (row["atom_id"], "UNKNOWN", "PASS", "newly_decided") for row in cases]
    assert report["change_counts"] == {"newly_decided": len(cases)} and report["flipped"] == []


def test_only_top_level_judgment_files_are_left_out_of_the_copy(published, tmp_path):
    work, options = published
    # An adaptive capture keeps its own invocations and logs below the top level; they are evidence.
    nested = {"acquisition/look/0001/invocations/call-1/prompt.txt": b"actor prompt",
              "acquisition/look/0001/judgment-like.json": b"{}", "acquisition/look/actor.log": b"actor log"}
    top = {"invocations/judge-1/prompt.txt": b"old judge prompt", "videos/shot.webm": b"video",
           "run.log": b"old log", "judgment-2.json": b"{}"}
    for name, content in {**nested, **top}.items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_bytes(content)
    output = tmp_path / "rejudged"
    asyncio.run(rejudge(work, output, overrides=ANCHORED, model_call=answer_model(options, [])))
    copy = output / "attempt"
    for name, content in nested.items():
        assert (copy / name).read_bytes() == content
    for name in ("invocations", "videos", "run.log", "judgment-2.json"):
        assert not (copy / name).exists()


@pytest.mark.parametrize("where", ["inside", "is_the_attempt", "contains_the_attempt"])
def test_the_new_judgment_is_never_written_into_the_original_attempt(published, where):
    work, _ = published
    before = _file_hashes(work)
    destination = {"inside": work / "rejudged", "is_the_attempt": work, "contains_the_attempt": work.parent}[where]
    with pytest.raises(ValueError, match="outside the original attempt"):
        asyncio.run(rejudge(work, destination, overrides=ANCHORED, model_call=forbidden))
    assert _file_hashes(work) == before and not (work / "rejudged").exists()


def test_an_existing_output_directory_is_refused(published, tmp_path):
    work, _ = published
    output = tmp_path / "rejudged"
    output.mkdir()
    (output / "earlier.json").write_text("{}")
    with pytest.raises(FileExistsError):
        asyncio.run(rejudge(work, output, overrides=ANCHORED, model_call=forbidden))
    assert [path.name for path in output.iterdir()] == ["earlier.json"]


def test_a_new_judgment_under_the_captured_settings_is_refused(published, tmp_path):
    work, _ = published
    with pytest.raises(ValueError, match="nothing would differ"):
        asyncio.run(rejudge(work, tmp_path / "rejudged", overrides={"judging_clauses": "frozen"},
                            model_call=forbidden))
    assert not (tmp_path / "rejudged").exists()


# --- the script ----------------------------------------------------------------------------

def test_the_script_parses_repeated_settings(tmp_path, monkeypatch, capsys):
    from scripts import rejudge_parent_evidence as script
    seen = {}

    async def fake(attempt, output, *, overrides, timeout):
        seen.update(attempt=attempt, output=output, overrides=overrides, timeout=timeout)
        return {"change_counts": {"same": 1}, "flipped": [], "parents": {}}

    monkeypatch.setattr(script, "rejudge", fake)
    monkeypatch.setattr("sys.argv", ["rejudge_parent_evidence.py", "--attempt", str(tmp_path / "a"),
                                     "--output", str(tmp_path / "o"), "--set", "judging_clauses=parent_anchored",
                                     "--set", "advisory_model_rounds=3", "--timeout", "60"])
    script.main()
    assert seen == {"attempt": tmp_path / "a", "output": tmp_path / "o", "timeout": 60,
                    "overrides": {"judging_clauses": "parent_anchored", "advisory_model_rounds": 3}}
    assert json.loads(capsys.readouterr().out) == {"change_counts": {"same": 1}, "flipped": [], "parents": {}}


@pytest.mark.parametrize("settings", [["judging_clauses"], ["=parent_anchored"],
                                      ["judging_clauses=parent_anchored", "judging_clauses=frozen"]])
def test_the_script_refuses_a_setting_without_one_name_and_value(tmp_path, monkeypatch, settings):
    from scripts import rejudge_parent_evidence as script

    async def fake(*args, **kwargs):
        pytest.fail("no new judgment may start")

    monkeypatch.setattr(script, "rejudge", fake)
    argv = ["rejudge_parent_evidence.py", "--attempt", str(tmp_path / "a"), "--output", str(tmp_path / "o")]
    for item in settings:
        argv += ["--set", item]
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit):
        script.main()
