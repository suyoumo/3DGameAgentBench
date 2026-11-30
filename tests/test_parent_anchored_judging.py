"""The fixed parent-anchored judging clauses (evaluation policy judging_clauses)."""
import asyncio
import json
import shutil

import pytest

from app.services import evaluation_policy
from app.services.atomic_scene import (
    JUDGE_PROMPT as ATOMIC_JUDGE_PROMPT, PARENT_ANCHORED_JUDGING_RULES, SHARED_TRIGGER_SCOPE_RULES,
)
from app.services.scene_harness import Plan, _judge_scene_attempt, digest_files, write_json
from test_atomic_scene import verdict
from test_scene_recovery import captured                                   # noqa: F401  pytest fixture
from test_source_review_view import Recorder, game, no_real_waits, run, source_spec  # noqa: F401  fixtures

HEADER = "PARENT-ANCHORED JUDGING"


def flat(text):
    return " ".join(text.split())


def test_the_clauses_never_relax_the_contract_or_create_a_threshold():
    text = flat(PARENT_ANCHORED_JUDGING_RULES)
    assert text.startswith(HEADER)
    for phrase in ("never change contract.expected", "never move a stated limit",
                   "never turn an observed violation into PASS or UNKNOWN",
                   'do NOT override "snapshots do not prove unobserved intervals"',
                   "never endpoint snapshots alone",
                   "contract.expected is judged exactly as written",
                   "never relax it, reinterpret it or replace it with parent wording",
                   "this clause never creates a threshold", "±10%",
                   "A tolerance stated by the parent text or the contract always applies"):
        assert phrase in text, phrase


def test_a_contract_field_name_is_the_quantity_not_the_only_access_path():
    text = flat(PARENT_ANCHORED_JUDGING_RULES)
    assert "A field name in contract.expected names the quantity, not the access path" in text
    assert "that absence is not by itself insufficient evidence" in text
    assert "does not soften a state requirement into a display requirement" in text


def test_agreement_between_runs_is_read_within_one_sampling_interval():
    text = flat(PARENT_ANCHORED_JUDGING_RULES)
    assert "Agreement between runs" in text
    assert "differ by no more than one sampling interval or one rendered frame" in text
    assert "a difference larger than that is a deviation" in text


def test_regular_samples_do_not_establish_absence_between_samples():
    text = flat(PARENT_ANCHORED_JUDGING_RULES)
    assert "does not exclude a brief violation between samples" in text
    assert 'even if it never says "per frame" or "per step"' in text
    assert "a valid in-scope counterexample can still establish FAIL" in text


def picked(name):
    return evaluation_policy.bindable(evaluation_policy.resolve("T149", requested=name))


POLICIES = {"no-policy": lambda: None, **{name: (lambda name=name: picked(name)) for name in (
    "legacy-v5", "default", "per-parent", "per-parent-reacquire", "shared-trigger-scope", "per-parent-anchored")}}


def judge_prompts(attempt, options, policy, destination):
    """Judge a copy of one captured attempt; return every judgment prompt."""
    work = destination / "attempt"
    shutil.copytree(attempt, work)
    prompts = []

    async def model(inputs, prompt, name, harness_id, timeout):
        assert name == "judgment"
        prompts.append(prompt)
        answer = verdict(options["rubric_specification"])
        answer["scenarios"][0]["checks"][0]["evidence_refs"][0]["event_index"] = 2
        return answer

    async def emit(*args):
        pass

    asyncio.run(_judge_scene_attempt(
        work=work, source=options["source"], plan=Plan.model_validate(json.loads((work / "plan.json").read_text())),
        criteria=options["criteria"], rubric_specification=options["rubric_specification"],
        source_hashes=digest_files(options["source"]), game_hashes=digest_files(work / "game"),
        harness_id="mock", progress_harness="mock", timeout=60, model_call=model, number=1, emit=emit,
        evaluation_policy=policy))
    assert len(prompts) == 2
    return prompts


@pytest.fixture
def judgeable(captured):
    work, options = captured
    (work / "invalid.json").unlink()
    write_json(work / "cleanup.json", {"cleanup_errors": []})
    runtime = json.loads((work / "runtime.json").read_text())
    for row in runtime:
        row["cleanup_errors"] = []
    write_json(work / "runtime.json", runtime)
    return work, options


@pytest.mark.parametrize("name", sorted(POLICIES))
def test_only_the_anchored_policy_appends_the_clauses_to_the_judge_prompt(judgeable, tmp_path, name):
    work, options = judgeable
    plain = judge_prompts(work, options, None, tmp_path / "plain")
    prompts = judge_prompts(work, options, POLICIES[name](), tmp_path / name)
    # The captured attempt adds nothing after the base prompt (no audit, recovery or clock control).
    assert plain == [ATOMIC_JUDGE_PROMPT] * 2
    for prompt in prompts:
        if name == "per-parent-anchored":
            assert prompt == ATOMIC_JUDGE_PROMPT + PARENT_ANCHORED_JUDGING_RULES
            assert prompt.count(HEADER) == 1
        elif name == "shared-trigger-scope":
            assert prompt == ATOMIC_JUDGE_PROMPT + SHARED_TRIGGER_SCOPE_RULES
        else:
            assert prompt == ATOMIC_JUDGE_PROMPT                 # byte for byte the prompt without a policy
        assert (HEADER in prompt) == (name == "per-parent-anchored")


def test_the_clauses_reach_only_the_judge_in_an_evaluation(game, tmp_path):
    spec, plan_dump = source_spec()
    view_only = evaluation_policy.bindable(evaluation_policy.resolve("T062", package={"evaluation_policy": {
        "name": "default", "settings": {"source_review_view": "unset_omitted"}}}))
    runs = {}
    for name, policy in (("anchored", picked("per-parent-anchored")), ("view-only", view_only)):
        model = Recorder(spec, plan_dump)
        directory = tmp_path / name
        directory.mkdir()
        results, _ = run(game, directory, spec, model, policy)
        assert results[0]["scene_status"] == "PASS"
        runs[name] = model.prompts
    anchored, plain = runs["anchored"], runs["view-only"]
    for role in ("build", "review"):
        assert all(HEADER not in prompt for prompt in anchored[role] + plain[role])
    assert len(anchored["judgment"]) == len(plain["judgment"]) == 2
    for with_clauses, without in zip(anchored["judgment"], plain["judgment"]):
        assert with_clauses.count(PARENT_ANCHORED_JUDGING_RULES) == 1 and HEADER not in without
        # Appended to the base judge prompt, before the advisory audit section; nothing else differs.
        assert with_clauses.startswith(ATOMIC_JUDGE_PROMPT + PARENT_ANCHORED_JUDGING_RULES)
        assert with_clauses.replace(PARENT_ANCHORED_JUDGING_RULES, "", 1) == without
