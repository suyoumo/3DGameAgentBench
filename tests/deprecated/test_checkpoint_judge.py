import asyncio
import copy
import json

import pytest

from app.services.deprecated import checkpoint_judge
from app.services.deprecated.checkpoint_judge import (
    CHECKPOINT_FORMAT, EVALUATOR, GROUP_FORMAT, REQUEST_FORMAT, RESULT_FORMAT, EvaluationInterrupted,
    aggregate, build_groups, evaluate_checkpoint_judge, item_criteria, item_verdict, parent_status,
)
from app.services.checkpoint_start import StartFailed
from app.services.scene_checkpoint import ContinuationRefused
from app.services.scene_harness import digest_files
from app.services.scene_start import START_FIELDS, evaluation_items
from app.services.scoring import JudgeUnmeasurable, score_run


PROMPT = "Play the game"
HARNESS = "codex+gpt-5.6-sol"
RUBRICS = [
    {"id": "r1", "description": "Shooting works", "weight": 3},
    {"id": "r2", "description": "Boss health is shown", "weight": 1},
    {"id": "r3", "description": "Score is visible", "weight": 2},
]
CRITERIA = RUBRICS[:2]


def agent_row(cid, passed, **extra):
    return {
        "criterion_id": cid, "passed": passed, "confidence": 0.9,
        "failure_category": "none" if passed else "unknown", "evidence_type": "agent_judgment",
        "judge_reasoning": "observed in game", **extra,
    }


def filler_row(cid):
    return {
        "criterion_id": cid, "passed": False, "confidence": 0.0,
        "failure_category": None, "evidence_type": "not_evaluated", "judge_reasoning": None,
    }


def judged(*rows):
    return {"status": "judged", "rows": list(rows),
            "provenance": {"judge_model": "judge-m", "judge_prompt_hash": "prompt-h"}}


def rubric_groups(criteria=RUBRICS, starts=None):
    items = evaluation_items(criteria, PROMPT, None)
    return build_groups(items, starts, item_criteria(items, criteria))


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_build_groups_by_start_and_fresh_load_without_binding():
    items = evaluation_items(RUBRICS, PROMPT, None)
    texts = item_criteria(items, RUBRICS)
    starts = {"r1": "wave", "r2": None, "r3": "wave"}

    assert build_groups(items, starts, texts) == [
        {"key": "g1", "start": "wave", "items": ["r1", "r3"], "criteria": [texts["r1"], texts["r3"]]},
        {"key": "g2", "start": None, "items": ["r2"], "criteria": [texts["r2"]]},
    ]
    assert build_groups(items, None, texts) == [
        {"key": "g1", "start": None, "items": ["r1", "r2", "r3"],
         "criteria": [texts["r1"], texts["r2"], texts["r3"]]},
    ]


def test_item_criteria_are_independent_ordinary_copies():
    items = evaluation_items(RUBRICS, PROMPT, None)
    texts = item_criteria(items, RUBRICS)
    assert texts == {criterion["id"]: criterion for criterion in RUBRICS}
    assert all(texts[criterion["id"]] is not criterion for criterion in RUBRICS)
    with pytest.raises(ValueError, match="ordinary criteria only"):
        item_criteria(items, RUBRICS, {})


def test_verdict_priority_and_unknown_mapping():
    assert item_verdict(agent_row("r1", True))[0] == "PASS"
    assert item_verdict(agent_row("r1", False, confidence=0.1))[0] == "FAIL"
    assert item_verdict(filler_row("r1")) == ("UNKNOWN", "native_reach", "not_evaluated")
    assert item_verdict(None)[0] == "UNKNOWN"
    assert parent_status([{"status": "PASS"}, {"status": "UNKNOWN"}, {"status": "FAIL"}]) == "FAIL"
    assert parent_status([{"status": "PASS"}, {"status": "UNKNOWN"}]) == "UNKNOWN"


def test_aggregate_ordinary_parents_and_weighted_score():
    groups = rubric_groups(starts={"r1": "wave", "r2": None, "r3": None})
    outcomes = {
        "g1": judged(agent_row("r1", True)),
        "g2": judged(agent_row("r2", False), filler_row("r3")),
    }

    results = aggregate(groups, outcomes, RUBRICS)

    assert [(r["criterion_id"], r["scene_status"], r["evidence_type"]) for r in results] == [
        ("r1", "PASS", "checkpoint_judge"),
        ("r2", "FAIL", "checkpoint_judge"),
        ("r3", "UNKNOWN", "undiscover"),
    ]
    assert [r["start"] for r in results] == ["wave", None, None]
    assert all(set(r) >= {"criterion_id", "passed", "evidence_type", "judge_reasoning",
                          "failure_category", "scene_status", "diagnostics"} for r in results)
    assert results[2]["diagnostics"][0]["unknown_cause"] == "native_reach"
    assert results[0]["diagnostics"][0]["judge_model"] == "judge-m"
    outcome, stored = score_run(RUBRICS, results)
    assert outcome.score == 0.75 and outcome.judged == 2 and outcome.not_evaluated == ["r3"]
    assert stored == results


def test_aggregate_requires_complete_unique_coverage_and_outcomes():
    groups = rubric_groups()
    outcome = {"g1": judged(*(agent_row(c["id"], True) for c in RUBRICS))}
    with pytest.raises(ValueError, match="exactly once"):
        aggregate([{**groups[0], "items": ["r1", "r2"]}], outcome, RUBRICS)
    with pytest.raises(ValueError, match="exactly once"):
        aggregate([{**groups[0], "items": ["r1", "r1", "r2", "r3"]}], outcome, RUBRICS)
    with pytest.raises(ValueError, match="group g2 has no outcome"):
        aggregate(rubric_groups(starts={"r1": "wave", "r2": None, "r3": None}),
                  {"g1": judged(agent_row("r1", True))}, RUBRICS)
    with pytest.raises(ValueError, match="ordinary criteria only"):
        aggregate(groups, outcome, RUBRICS, {})


def test_jump_failure_is_unknown_plugin_not_game_fail():
    groups = rubric_groups(CRITERIA, {"r1": "boss", "r2": "boss"})
    outcomes = {"g1": {"status": "jump_failed", "failures": [
        {"stage": "arrival", "error": "not ready"}, {"stage": "resume", "error": "no button"},
    ]}}

    results = aggregate(groups, outcomes, CRITERIA)

    for result in results:
        assert result["scene_status"] == "UNKNOWN" and result["passed"] is False
        assert result["evidence_type"] == "undiscover"
        diagnostic = result["diagnostics"][0]
        assert diagnostic["unknown_cause"] == "plugin"
        assert diagnostic["unknown_reason"] == "plugin_jump_failed: resume: no button"
    outcome, _ = score_run(CRITERIA, results)
    assert outcome.score is None and outcome.judged == 0


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "index.html").write_text("<html><body>game</body></html>", encoding="utf-8")
    return root


@pytest.fixture
def bound(monkeypatch):
    plugin_calls = []

    def check(binding, items, *, source, entry):
        return {item["id"]: binding["binding"]["starts"].get(item["id"]) for item in items}

    def install(source, package):
        plugin_calls.append(copy.deepcopy(package))
        return {"index.html": (source / "index.html").read_bytes() + b"\n<!-- saved plugin -->"}

    monkeypatch.setattr(checkpoint_judge, "check_start_binding", check)
    monkeypatch.setattr(checkpoint_judge, "install_plugin", install)

    def make(starts):
        binding = {key: f"frozen-{key}" for key in START_FIELDS}
        binding.update(binding_id="binding-1", starts=starts)
        return {"binding": binding, "package": {"plugin_id": "plugin-1", "files": {}}}

    make.plugin_calls = plugin_calls
    return make


def fake_hooks(monkeypatch, failures=()):
    hooks = []

    def factory(package, control_id, record):
        async def hook(info):
            hooks.append({"control": control_id, "package": copy.deepcopy(package), "judge_dir": info["judge_dir"]})
            record["arrival"] = {"ready": True}
            index = len(hooks) - 1
            if index < len(failures) and failures[index] is not None:
                raise failures[index]
        return hook

    def resume_factory(package, control_id, record):
        async def hook(info):
            record["resume"] = {"status": "resumed", "running": True}
        return hook

    monkeypatch.setattr(checkpoint_judge, "jump_hook", factory)
    monkeypatch.setattr(checkpoint_judge, "resume_check_hook", resume_factory)
    return hooks


def fake_judge(calls, script=None):
    script = script or {}

    async def judge(**kwargs):
        model_id = kwargs["model_id"]
        judge_dir = kwargs["screenshot_dir"].parent / f"judge_{model_id}"
        calls.append({**kwargs, "dir_existed": judge_dir.is_dir()})
        if "before_agent" in kwargs:
            await kwargs["before_agent"]({"judge_dir": judge_dir, "html_url": kwargs["html_url"]})
        error = script.get(model_id, script.get(model_id.split("-")[0]))
        if error is not None:
            raise error
        kwargs["provenance"].update(judge_model="judge-m", judge_prompt_hash="prompt-h")
        if "after_agent" in kwargs:
            await kwargs["after_agent"]({"judge_dir": judge_dir, "html_url": kwargs["html_url"]})
        return [agent_row(criterion["id"], True) for criterion in kwargs["criteria"]]

    return judge


def evaluate(tmp_path, source, judge, start_binding=None, **kwargs):
    options = {"entry": "index.html", "criteria": CRITERIA, "prompt": PROMPT, "harness_id": HARNESS, **kwargs}
    return asyncio.run(evaluate_checkpoint_judge(
        source=source, destination=tmp_path / "attempts", start_binding=start_binding, judge=judge, **options,
    ))


def attempt(tmp_path):
    [work] = (tmp_path / "attempts").glob("attempt-*")
    return work


def interrupted(tmp_path, source, bound, monkeypatch):
    start_binding = bound({"r1": "boss", "r2": None})
    hooks = fake_hooks(monkeypatch)
    calls = []
    with pytest.raises(EvaluationInterrupted) as raised:
        evaluate(tmp_path, source, fake_judge(calls, {"g2-1": JudgeUnmeasurable("quota", "limit")}), start_binding)
    assert raised.value.reason == "quota"
    return attempt(tmp_path), start_binding, calls, hooks


def test_group_commit_and_continue_only_runs_missing_group(tmp_path, source, bound, monkeypatch):
    work, start_binding, first, hooks = interrupted(tmp_path, source, bound, monkeypatch)
    assert [call["model_id"] for call in first] == ["g1-1", "g2-1"]
    committed = (work / "groups" / "g1.json").read_bytes()
    assert len(bound.plugin_calls) == 1

    calls = []
    results, evidence = evaluate(tmp_path, source, fake_judge(calls), continue_from=work)

    assert [call["model_id"] for call in calls] == ["g2-2"]
    assert len(hooks) == 1 and len(bound.plugin_calls) == 1
    assert (work / "groups" / "g1.json").read_bytes() == committed
    assert list(work.parent.glob("attempt-*")) == [work]
    request = read(work / "request.json")
    assert request["format"] == REQUEST_FORMAT and request["evaluator"] == EVALUATOR
    assert request["start_binding"] == {key: start_binding["binding"][key] for key in START_FIELDS}
    checkpoint = read(work / "checkpoint.json")
    assert checkpoint["format"] == CHECKPOINT_FORMAT
    assert checkpoint["source_sha256"] == digest_files(source)
    assert checkpoint["plugin_game_sha256"] == digest_files(work / "game-plugin")
    assert checkpoint["code_sha256"] == checkpoint_judge.code_hashes()
    for key in ("g1", "g2"):
        group = read(work / "groups" / f"{key}.json")
        assert group["format"] == GROUP_FORMAT and group["status"] == "judged"
    assert read(work / "result.json")["format"] == RESULT_FORMAT
    assert evidence["evaluator"] == "checkpoint_judge" and evidence["directory"] == work.name
    assert [r["evidence_type"] for r in results] == ["checkpoint_judge", "checkpoint_judge"]


def test_tampered_group_is_set_aside_and_rerun_on_continue(tmp_path, source, bound, monkeypatch):
    work, _, _, _ = interrupted(tmp_path, source, bound, monkeypatch)
    path = work / "groups" / "g1.json"
    stale = read(path)
    stale["rows"][0]["passed"] = False
    path.write_text(json.dumps(stale), encoding="utf-8")
    calls = []

    results, _ = evaluate(tmp_path, source, fake_judge(calls), continue_from=work)

    assert [call["model_id"] for call in calls] == ["g1-2", "g2-2"]
    assert read(work / "groups" / "stale-1-g1.json") == stale
    assert read(path)["judge_dir"] == "judge_g1-2"
    assert [r["scene_status"] for r in results] == ["PASS", "PASS"]


def test_no_binding_is_one_fresh_load_group(tmp_path, source):
    calls = []
    results, evidence = evaluate(tmp_path, source, fake_judge(calls))

    [call] = calls
    assert call["model_id"] == "g1-1" and call["criteria"] == CRITERIA
    assert call["sandbox_html_path"] == source.resolve() / "index.html"
    assert "before_agent" not in call
    work = attempt(tmp_path)
    assert not (work / "game-plugin").exists()
    assert read(work / "request.json")["item_starts"] is None
    assert evidence["start_binding"] is None
    assert [r["scene_status"] for r in results] == ["PASS", "PASS"]


def test_plugin_start_disables_fresh_page_fusion(tmp_path, source, bound, monkeypatch):
    fake_hooks(monkeypatch)
    calls = []

    _, evidence = evaluate(tmp_path, source, fake_judge(calls), bound({"r1": "boss", "r2": None}))

    assert [(call["model_id"], call["enable_deterministic_fusion"]) for call in calls] == [
        ("g1-1", False), ("g2-1", True),
    ]
    assert [(call["model_id"], call["evidence_scope"]) for call in calls] == [
        ("g1-1", "fresh_load_baseline_before_checkpoint:boss"), ("g2-1", "fresh_load"),
    ]
    work = attempt(tmp_path)
    assert [read(work / "groups" / f"{key}.json")["deterministic_fusion"] for key in ("g1", "g2")] == [
        False, True,
    ]
    assert [group["deterministic_fusion"] for group in evidence["groups"]] == [False, True]
    result = read(work / "result.json")
    assert [group["deterministic_fusion"] for group in result["groups"]] == [False, True]


def test_jump_retries_once_then_commits_unknown_plugin(tmp_path, source, bound, monkeypatch):
    failure = StartFailed("arrival", "not ready", {"ready": False})
    hooks = fake_hooks(monkeypatch, [failure, failure])
    calls = []

    results, evidence = evaluate(tmp_path, source, fake_judge(calls), bound({"r1": "boss", "r2": None}))

    assert [call["model_id"] for call in calls] == ["g1-1", "g1-2", "g2-1"]
    assert len(hooks) == 2
    group = read(attempt(tmp_path) / "groups" / "g1.json")
    assert group["status"] == "jump_failed" and len(group["failures"]) == 2
    assert results[0]["scene_status"] == "UNKNOWN"
    assert results[0]["diagnostics"][0]["unknown_cause"] == "plugin"
    assert results[1]["scene_status"] == "PASS"
    assert evidence["groups"][0]["failure"] == {"stage": "arrival", "error": "not ready"}


def test_infra_failure_interrupts_without_becoming_a_verdict(tmp_path, source):
    calls = []
    with pytest.raises(EvaluationInterrupted) as raised:
        evaluate(tmp_path, source, fake_judge(calls, {"g1": JudgeUnmeasurable("quota", "limit")}))

    work = attempt(tmp_path)
    assert raised.value.reason == "quota"
    assert (work / "checkpoint.json").is_file() and (work / "interrupted.json").is_file()
    assert not (work / "result.json").exists() and not (work / "groups" / "g1.json").exists()


def test_rubric_specification_is_rejected_before_attempt_creation(tmp_path, source):
    calls = []
    with pytest.raises(ValueError, match="ordinary criteria only"):
        evaluate(tmp_path, source, fake_judge(calls), rubric_specification={"detailed_rubrics": {}})
    assert calls == [] and not (tmp_path / "attempts").exists()


@pytest.mark.parametrize("case", [
    "request", "binding", "plugin", "entry", "criteria", "prompt", "source", "plugin_copy",
    "harness", "record_video", "code",
])
def test_continuation_refuses_changed_frozen_inputs(tmp_path, source, bound, monkeypatch, case):
    work, _, first, _ = interrupted(tmp_path, source, bound, monkeypatch)
    options = {}
    if case in {"request", "binding", "plugin"}:
        name = {"request": "request.json", "binding": "start-binding.json", "plugin": "plugin.json"}[case]
        path = work / name
        path.write_text(json.dumps({**read(path), "edited": True}), encoding="utf-8")
    elif case == "entry":
        options["entry"] = "other.html"
    elif case == "criteria":
        options["criteria"] = [CRITERIA[0], {**CRITERIA[1], "description": "changed"}]
    elif case == "prompt":
        options["prompt"] = PROMPT + " changed"
    elif case in {"source", "plugin_copy"}:
        page = (source if case == "source" else work / "game-plugin") / "index.html"
        page.write_bytes(page.read_bytes() + b"changed")
    elif case == "harness":
        options["harness_id"] = "codex+gpt-5.6-terra"
    elif case == "record_video":
        options["record_video"] = False
    elif case == "code":
        monkeypatch.setattr(checkpoint_judge, "code_hashes", lambda: {"changed": "hash"})

    calls = []
    with pytest.raises(ContinuationRefused, match="rejudge"):
        evaluate(tmp_path, source, fake_judge(calls), continue_from=work, **options)

    assert calls == [] and len(first) == 2
    assert not (work / "groups" / "g2.json").exists()


def test_continuation_rejects_a_new_start_binding(tmp_path, source, bound, monkeypatch):
    work, start_binding, _, _ = interrupted(tmp_path, source, bound, monkeypatch)
    with pytest.raises(ValueError, match="saved start binding"):
        evaluate(tmp_path, source, fake_judge([]), start_binding=start_binding, continue_from=work)


def test_code_hashes_cover_checkpoint_and_ordinary_item_dependencies():
    assert {
        "app/services/scene_checkpoint.py",
        "app/services/rubric_decomposition/schema.py",
        "app/services/rubric_specification.py",
    } <= checkpoint_judge.code_hashes().keys()


def committed_group(tmp_path, status):
    work = tmp_path / "committed"
    (work / "judge_g1-1").mkdir(parents=True)
    [group] = rubric_groups(CRITERIA)
    failures = [{"try": 1, "stage": "arrival", "error": "retry"}]
    if status == "jump_failed":
        failures.append({"try": 2, "stage": "resume", "error": "failed"})
    record = checkpoint_judge.save_group(
        work, group, HARNESS, status=status, judge_dir="judge_g1-1", failures=failures,
        rows=[agent_row(c["id"], True) for c in CRITERIA] if status == "judged" else None,
        provenance={"judge_model": "judge-m", "judge_prompt_hash": "prompt-h"} if status == "judged" else None,
        jump={"arrival": {"ready": status == "judged"}},
    )
    path = work / "groups" / "g1.json"
    assert len(record["content_sha256"]) == 64
    assert checkpoint_judge.load_group(work, group, HARNESS) == record
    return work, group, path, record


def assert_group_stale(work, group, path, tampered):
    path.write_text(json.dumps(tampered), encoding="utf-8")
    assert checkpoint_judge.load_group(work, group, HARNESS) is None
    assert not path.exists()
    assert read(work / "groups" / "stale-1-g1.json") == tampered


@pytest.mark.parametrize("field", ["rows", "provenance", "failures", "jump"])
def test_judged_group_content_tampering_is_stale(tmp_path, field):
    work, group, path, record = committed_group(tmp_path, "judged")
    tampered = copy.deepcopy(record)
    if field == "rows":
        tampered["rows"][0]["passed"] = False
    elif field == "provenance":
        tampered["provenance"]["judge_model"] = "other-model"
    elif field == "failures":
        tampered["failures"][0]["error"] = "changed"
    else:
        tampered["jump"]["arrival"]["ready"] = False
    assert_group_stale(work, group, path, tampered)


@pytest.mark.parametrize("field", ["failures", "jump"])
def test_jump_failed_group_content_tampering_is_stale(tmp_path, field):
    work, group, path, record = committed_group(tmp_path, "jump_failed")
    tampered = copy.deepcopy(record)
    if field == "failures":
        tampered["failures"][-1]["error"] = "changed"
    else:
        tampered["jump"]["arrival"]["ready"] = True
    assert_group_stale(work, group, path, tampered)


@pytest.mark.parametrize("tamper", ["missing", "mismatched"])
def test_group_fusion_identity_is_stale_even_with_a_valid_fingerprint(tmp_path, tamper):
    work, group, path, record = committed_group(tmp_path, "judged")
    tampered = copy.deepcopy(record)
    if tamper == "missing":
        tampered.pop("deterministic_fusion", None)
    else:
        tampered["deterministic_fusion"] = False
    tampered["content_sha256"] = checkpoint_judge._group_content_sha256(tampered)
    assert_group_stale(work, group, path, tampered)


def test_duplicate_criterion_rows_are_stale_even_with_a_valid_fingerprint(tmp_path):
    work, group, path, record = committed_group(tmp_path, "judged")
    duplicate = copy.deepcopy(record["rows"][0])
    checkpoint_judge.save_group(
        work, group, HARNESS, status="judged", judge_dir=record["judge_dir"],
        failures=record["failures"], rows=[record["rows"][0], duplicate],
        provenance=record["provenance"], jump=record["jump"],
    )

    assert checkpoint_judge.load_group(work, group, HARNESS) is None

    stale = read(work / "groups" / "stale-1-g1.json")
    assert [row["criterion_id"] for row in stale["rows"]] == ["r1", "r1"]
    assert stale["content_sha256"] == checkpoint_judge._group_content_sha256(stale)
    assert not path.exists()


def test_invalid_group_format_is_stale_even_with_a_valid_fingerprint(tmp_path):
    work, group, path, record = committed_group(tmp_path, "judged")
    tampered = {**record, "format": "checkpoint-group/0"}
    tampered["content_sha256"] = checkpoint_judge._group_content_sha256(tampered)
    assert_group_stale(work, group, path, tampered)
