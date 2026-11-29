"""Evaluation-method policies: what one is, how a task gets one and how it reaches the Arena run."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app.services import evaluation_policy
from app.services import trajectory_evaluator as identity
from scripts import hardbench_results as hb, run_folder_trajectory as runner

from test_folder_eval import built, client, frozen_payload      # noqa: F401  pytest fixtures and helper
from test_hardbench_results import example, source_fixture       # noqa: F401  pytest fixtures

TERRA_XHIGH = "codex+gpt-6.1-terra@xhigh"


# --- the policy table ----------------------------------------------------------------------

def test_the_table_names_the_policies_and_the_default_changes_the_legacy_behaviour():
    resolved, rules = evaluation_policy._table()
    assert {"default", "legacy-v5", "shared-trigger-scope"} <= set(resolved)
    assert resolved["legacy-v5"] == evaluation_policy.LEGACY
    default = resolved["default"]
    # Two rounds by default; a third targeted repair is opt-in per task or per run.
    assert (default["advisory_model_rounds"], default["withhold_scope"], default["freeze_clock"]) == (2, "atom", "preparation")
    # The task-number policy is the default plus one setting.
    shared = resolved["shared-trigger-scope"]
    assert shared.pop("shared_trigger_scope") is True and shared == {k: v for k, v in default.items() if k != "shared_trigger_scope"}
    # Every task number of every rule is unique and resolves to that rule's policy.
    numbers = [task for rule in rules for task in rule["tasks"]]
    assert len(numbers) == len(set(numbers)) and "T009" in numbers
    assert all(evaluation_policy.resolve(task)["name"] == rule["policy"] for rule in rules for task in rule["tasks"])
    # Only the two tasks whose evidence shows one repair is not enough pay for a third round.
    assert evaluation_policy.resolve("T009")["settings"]["advisory_model_rounds"] == 3
    assert evaluation_policy.resolve("T016")["settings"]["advisory_model_rounds"] == 3
    assert evaluation_policy.resolve("T010")["settings"]["advisory_model_rounds"] == 2


def test_the_native_prefix_is_off_unless_a_task_rule_turns_it_on():
    """P11: only the tasks whose frozen triggers need native input before the injected precondition."""
    assert evaluation_policy.LEGACY["native_prefix"] is False and "native_prefix" in evaluation_policy.FLAGS
    resolved, _ = evaluation_policy._table()
    assert all(settings["native_prefix"] is False for settings in resolved.values())
    assert evaluation_policy.resolve()["settings"]["native_prefix"] is False
    on = {"T011", "T016", "T020"}
    for task in ("T003", "T009", "T010", "T011", "T016", "T017", "T020", "T021", "T025", "T062", "T063", "T091"):
        assert evaluation_policy.resolve(task)["settings"]["native_prefix"] is (task in on), task
    # A command-line policy name still wins over the rule, and with it the flag.
    assert evaluation_policy.resolve("T016", requested="default")["settings"]["native_prefix"] is False


def test_each_group1_task_rule_sets_exactly_its_own_switches():
    """Group 1 (2026-11-27): each task's deviations from its base policy, one rule per task."""
    resolved, _ = evaluation_policy._table()
    shared, default = resolved["shared-trigger-scope"], resolved["default"]
    decisions = {"freeze_clock": "decisions", "adaptive_held_keys": True}
    expected = {
        "T003": {**shared, **decisions},
        "T021": {**shared, **decisions},
        "T017": {**shared, **decisions, "segmented_cases": True},
        "T010": {**shared, **decisions, "segmented_cases": True, "adaptive_long_wait": True},
        "T011": {**shared, **decisions, "native_prefix": True, "segmented_cases": True, "adaptive_long_wait": True},
        "T020": {**shared, **decisions, "native_prefix": True, "segmented_cases": True},
        "T016": {**shared, **decisions, "advisory_model_rounds": 3, "native_prefix": True, "segmented_cases": True},
        "T009": {**shared, "advisory_model_rounds": 3, "adaptive_held_keys": True},
        "T062": {**default, **decisions, "adaptive_long_wait": True},
        "T025": shared,
        "T063": default,
    }
    group1 = {"T003", "T009", "T010", "T011", "T016", "T017", "T020", "T021", "T025", "T062"}
    for task, settings in expected.items():
        policy = evaluation_policy.resolve(task)
        # 2026-11-28: every group-1 task also turns on the actor key guard; other tasks keep it off.
        assert policy["settings"] == {**settings, "actor_key_guard": task in group1}, task
        assert policy["name"] == ("default" if task in {"T062", "T063"} else "shared-trigger-scope"), task
    # The new switches are off everywhere else, and off in every named policy.
    assert all(not s["segmented_cases"] and not s["adaptive_long_wait"] and not s["adaptive_held_keys"]
               and not s["actor_key_guard"] for s in resolved.values())
    assert evaluation_policy.LEGACY["segmented_cases"] is False and evaluation_policy.LEGACY["adaptive_long_wait"] is False
    assert evaluation_policy.LEGACY["adaptive_held_keys"] is False


def test_long_adaptive_waits_need_the_decisions_clock():
    settings = {**evaluation_policy.LEGACY, "adaptive_long_wait": True}
    for clock in ("never", "preparation"):
        with pytest.raises(ValueError, match="adaptive_long_wait requires freeze_clock decisions"):
            evaluation_policy._check_settings({**settings, "freeze_clock": clock})
    assert evaluation_policy._check_settings({**settings, "freeze_clock": "decisions"})["adaptive_long_wait"] is True


def test_the_repair_budget_is_two_rounds_unless_a_task_names_a_larger_one():
    assert evaluation_policy.resolve("T062")["settings"]["advisory_model_rounds"] == 2
    assert evaluation_policy.resolve()["settings"]["advisory_model_rounds"] == 2
    legacy = evaluation_policy.resolve("T009", requested="legacy-v5")
    assert legacy["settings"]["advisory_model_rounds"] == 2          # the name wins over the rule


def test_a_run_can_change_only_the_repair_budget():
    base = evaluation_policy.resolve("T062")
    spent = evaluation_policy.resolve("T062", rounds=3)
    assert spent["name"] == base["name"] and spent["source"] == base["source"]
    assert {key for key in base["settings"]
            if base["settings"][key] != spent["settings"][key]} == {"advisory_model_rounds"}
    assert spent["settings"]["advisory_model_rounds"] == 3
    # An explicit per-run budget wins over a task rule too.
    assert evaluation_policy.resolve("T009", rounds=2)["settings"]["advisory_model_rounds"] == 2
    for bad in (0, 6, 2.5, True, "3"):
        with pytest.raises(ValueError, match="advisory_model_rounds"):
            evaluation_policy.policy_settings(evaluation_policy.resolve("T062", rounds=bad))


def test_a_marker_can_override_one_setting_and_nothing_unknown():
    marker = {"name": "default", "settings": {"advisory_model_rounds": 3}}
    policy = evaluation_policy.resolve("T062", package={"evaluation_policy": marker})
    assert (policy["name"], policy["source"], policy["settings"]["advisory_model_rounds"]) == (
        "default", "package", 3)
    assert policy["settings"]["withhold_scope"] == "atom"            # the rest of the base policy is kept
    for broken in ({"name": "default", "settings": {"speed": 3}},
                   {"name": "default", "settings": {"advisory_model_rounds": 9}},
                   {"settings": {"advisory_model_rounds": 3}},
                   {"name": "ghost"}, {"name": 3}):
        with pytest.raises(ValueError):
            evaluation_policy.resolve("T062", package={"evaluation_policy": broken})


def test_a_task_gets_the_policy_of_its_rule_a_package_marker_or_the_command_line():
    default = evaluation_policy.resolve("T063")
    assert (default["name"], default["source"]) == ("default", "default")
    assert evaluation_policy.resolve() == default and evaluation_policy.resolve(None, package={}) == default
    by_rule = evaluation_policy.resolve("T009")
    assert (by_rule["name"], by_rule["source"]) == ("shared-trigger-scope", "task_rule")
    package = {"evaluation_policy": "legacy-v5", "tasks": {"T009": {}, "T063": {"evaluation_policy": "shared-trigger-scope"}}}
    # A task's own marker beats the package marker, which beats the task-number rule.
    assert (evaluation_policy.resolve("T063", package=package)["name"], evaluation_policy.resolve("T063", package=package)["source"]) == (
        "shared-trigger-scope", "package")
    over_rule = evaluation_policy.resolve("T009", package=package)
    assert (over_rule["name"], over_rule["source"]) == ("legacy-v5", "package")
    # The command line beats everything, so any task can be run under any policy.
    chosen = evaluation_policy.resolve("T009", package=package, requested="default")
    assert (chosen["name"], chosen["source"], chosen["settings"]) == ("default", "command_line", default["settings"])


@pytest.mark.parametrize("requested", ["no-such-policy", "", 3, "Default"])
def test_an_unknown_policy_name_is_rejected(requested):
    with pytest.raises(ValueError, match="policy"):
        evaluation_policy.resolve("T009", requested=requested)
    with pytest.raises(ValueError, match="policy"):
        evaluation_policy.resolve("T009", package={"evaluation_policy": requested})
    with pytest.raises(ValueError, match="policy"):
        evaluation_policy.resolve("T009", package={"tasks": {"T009": {"evaluation_policy": requested}}})


def test_only_a_complete_well_known_policy_can_be_bound_to_a_run():
    picked = evaluation_policy.resolve("T009")
    good = evaluation_policy.bindable(picked)
    assert set(good) == {"schema", "name", "settings"} and good["settings"] == picked["settings"]
    assert evaluation_policy.validate_policy(good) == good
    assert evaluation_policy.validate_policy(json.loads(json.dumps(good))) == good
    # Where a policy was picked from is provenance: it is neither bound nor sent.
    with pytest.raises(ValueError, match="exactly schema, name and settings"):
        evaluation_policy.validate_policy(picked)
    for stray in ({**picked, "source": "guess"}, "default", None, {}):
        with pytest.raises(ValueError, match="source"):
            evaluation_policy.bindable(stray)
    settings = good["settings"]
    broken = [
        {**good, "settings": {**settings, "advisory_model_rounds": value}} for value in (0, 6, 2.5, True, "3")]
    broken += [{**good, "settings": {**settings, "withhold_scope": value}} for value in ("case", "SCENARIO", None)]
    broken += [{**good, "settings": {**settings, "freeze_clock": value}} for value in ("always", 1)]
    broken += [{**good, "settings": {**settings, "shared_trigger_scope": value}} for value in ("yes", 1)]
    broken += [{**good, "settings": {**settings, "native_prefix": value}} for value in ("yes", 1, None)]
    broken += [{**good, "settings": {k: v for k, v in settings.items() if k != "native_prefix"}}]
    broken += [{**good, "settings": {**settings, "surprise": 1}},
               {**good, "settings": {k: v for k, v in settings.items() if k != "freeze_clock"}},
               {**good, "settings": {}}, {**good, "settings": None},
               {**good, "source": "default"},
               {**good, "schema": "hardbench-evaluation-policy/v2"}, {**good, "name": " "},
               {**good, "extra": 1},
               {k: v for k, v in good.items() if k != "settings"}, "default"]
    for policy in broken:
        with pytest.raises(ValueError):
            evaluation_policy.validate_policy(policy)
        with pytest.raises(ValueError):
            evaluation_policy.policy_settings(policy)


def test_a_run_without_a_policy_keeps_the_behaviour_that_preceded_policies():
    assert evaluation_policy.policy_settings(None) == evaluation_policy.LEGACY
    legacy = evaluation_policy.bindable(evaluation_policy.resolve("T009", requested="legacy-v5"))
    assert evaluation_policy.policy_settings(legacy) == evaluation_policy.LEGACY
    assert evaluation_policy.policy_settings(None) != evaluation_policy.policy_settings(
        evaluation_policy.bindable(evaluation_policy.resolve("T009")))


def broken_tables():
    good = json.loads(evaluation_policy.TABLE.read_text(encoding="utf-8"))
    policies, default = good["policies"], good["policies"]["default"]
    cycle = {"description": "x", "extends": "b", "settings": {}}
    return {
        "cycle": {**good, "policies": {**policies, "a": cycle, "b": {**cycle, "extends": "a"}}},
        "unknown_policy_in_rule": {**good, "task_rules": [{"policy": "ghost", "tasks": ["T001"]}]},
        "task_in_two_rules": {**good, "task_rules": [*good["task_rules"], {"policy": "default", "tasks": ["T009"]}]},
        "repeated_task_in_a_rule": {**good, "task_rules": [{"policy": "default", "tasks": ["T001", "T001"]}]},
        "rule_without_tasks": {**good, "task_rules": [{"policy": "default", "tasks": []}]},
        "incomplete_default": {**good, "policies": {**policies, "default": {"description": "d", "settings": {"advisory_model_rounds": 9}}}},
        "out_of_range": {**good, "policies": {**policies, "default": {"description": "d", "settings": {**default["settings"], "advisory_model_rounds": 9}}}},
        "unknown_setting": {**good, "policies": {**policies, "default": {"description": "d", "settings": {**default["settings"], "speed": 2}}}},
        "unknown_base": {**good, "policies": {**policies, "x": {"description": "d", "extends": "ghost", "settings": {}}}},
        "no_default": {**good, "policies": {k: v for k, v in policies.items() if k != "default"}},
        "other_schema": {**good, "schema": "something-else"},
        "not_an_object": ["default"],
    }


@pytest.mark.parametrize("name", sorted(broken_tables()))
def test_a_broken_policy_table_is_refused_instead_of_guessed(tmp_path, monkeypatch, name):
    table = tmp_path / f"{name}.json"
    table.write_text(json.dumps(broken_tables()[name], ensure_ascii=False))
    monkeypatch.setattr(evaluation_policy, "TABLE", table)
    with pytest.raises(ValueError, match=name):
        evaluation_policy.resolve("T009")


# --- the entry script binds the policy into the run identity ---------------------------------

def test_the_policy_is_part_of_the_run_identity_and_travels_with_the_run(example):
    pack, result, workspace = example
    default = hb.bind(pack, result, None, workspace)
    legacy = hb.bind(pack, result, None, workspace, policy="legacy-v5")
    assert default[0] != legacy[0] and default[1] != legacy[1]
    # Naming the default is the same evaluation method as naming nothing.
    assert hb.bind(pack, result, None, workspace, policy="default") == default
    for (work, run_id), name, origin in ((default, "default", "default"), (legacy, "legacy-v5", "command_line")):
        saved = hb.read(work / "result-binding.json")
        bound = saved["identity"]
        policy = bound["evaluation_policy"]
        assert (policy["name"], policy["schema"], set(policy)) == (
            name, evaluation_policy.SCHEMA, {"schema", "name", "settings"})
        assert run_id == f"hb5-T001-{hb.object_sha256(bound)[:20]}"
        # Where the policy came from is kept beside the identity, never inside it.
        assert saved["evaluation_policy_source"] == origin
        assert hb.read(work / "bindings.json")["evaluation_policy_source"] == origin
        data = runner.prepare(work / "inputs/trajectory.json")
        assert data["evaluation_policy"] == policy and data["evaluation_policy_source"] == origin
        item = {**data["rounds"][0], "rubric_specification": {}}
        payload = runner.submission_payload(SimpleNamespace(id=run_id), data, item)
        assert payload["evaluation_policy"] == policy and "evaluation_policy_source" not in payload
        # The same inputs bind the same run again; the policy cannot be swapped on an existing work directory.
        assert hb.bind(pack, result, None, workspace, policy=name) == (work, run_id)
        other = evaluation_policy.bindable(
            evaluation_policy.resolve("T001", requested="default" if name == "legacy-v5" else "legacy-v5"))
        with pytest.raises(ValueError, match="Resume fingerprint mismatch: evaluation_policy"):
            runner.check_resume({**data, "evaluation_policy": other}, data)


def test_a_package_marker_selects_the_policy_for_every_task_in_the_package(example):
    pack, result, workspace = example
    index = hb.read(pack / "package.json")
    index["evaluation_policy"] = "legacy-v5"
    index["tasks"]["T001"]["evaluation_policy"] = "shared-trigger-scope"
    (pack / "package.json").write_text(json.dumps(index, ensure_ascii=False))
    marked = hb.bind(pack, result, None, workspace)
    saved = hb.read(marked[0] / "result-binding.json")
    assert (saved["identity"]["evaluation_policy"]["name"], saved["evaluation_policy_source"]) == (
        "shared-trigger-scope", "package")
    index["tasks"]["T001"].pop("evaluation_policy")
    (pack / "package.json").write_text(json.dumps(index, ensure_ascii=False))
    # The package hash is part of the identity too, so this is another run of the same task.
    package_level = hb.bind(pack, result, None, workspace)
    saved = hb.read(package_level[0] / "result-binding.json")
    assert (saved["identity"]["evaluation_policy"]["name"], saved["evaluation_policy_source"]) == (
        "legacy-v5", "package") and package_level[0] != marked[0]
    requested = hb.bind(pack, result, None, workspace, policy="default")
    saved = hb.read(requested[0] / "result-binding.json")
    assert (saved["identity"]["evaluation_policy"]["name"], saved["evaluation_policy_source"]) == (
        "default", "command_line")


def test_build_records_the_package_marker_and_refuses_an_unknown_policy(example):
    pack, result, workspace = example
    group, assignments = workspace.parent / "group", workspace.parent / "assignments"
    marked = hb.build(group, assignments, workspace.parent / "marked", policy="legacy-v5")
    assert hb.read(marked / "package.json")["evaluation_policy"] == "legacy-v5"
    assert "evaluation_policy" not in hb.read(pack / "package.json")
    with pytest.raises(ValueError, match="Unknown evaluation policy"):
        hb.build(group, assignments, workspace.parent / "ghost", policy="ghost")
    assert not (workspace.parent / "ghost").exists()


def test_the_cli_rounds_option_reaches_the_bound_run(example, monkeypatch):
    pack, result, workspace = example
    three = hb.bind(pack, result, None, workspace, rounds=3)
    identity = hb.read(three[0] / "result-binding.json")["identity"]
    assert identity["evaluation_policy"]["settings"]["advisory_model_rounds"] == 3
    assert hb.bind(pack, result, None, workspace) != three          # a different budget is a different run
    data = runner.prepare(three[0] / "inputs/trajectory.json")
    payload = runner.submission_payload(SimpleNamespace(id=three[1]), data,
                                        {**data["rounds"][0], "rubric_specification": {}})
    assert payload["evaluation_policy"]["settings"]["advisory_model_rounds"] == 3
    # The option is a run input, so it cannot be changed on resume.
    with pytest.raises(ValueError, match="evaluation_policy"):
        runner.check_resume({**data, "evaluation_policy": evaluation_policy.bindable(
            evaluation_policy.resolve("T001", rounds=2))}, data)
    monkeypatch.setattr(hb.sys, "argv", ["hardbench_results.py", "run", str(result), "--package", str(pack),
                                         "--output-dir", str(workspace), "--evaluation-rounds", "3"])
    assert hb.main() == 1


def test_the_cli_name_reaches_the_bound_run(example, monkeypatch):
    pack, result, workspace = example
    legacy = hb.bind(pack, result, None, workspace, policy="legacy-v5")
    (legacy[0] / f"{legacy[1]}.json").write_text("{}")
    commands = []
    monkeypatch.setattr(hb.subprocess, "run",
                        lambda command, **_: commands.append(command) or SimpleNamespace(returncode=1))
    monkeypatch.setattr(hb.sys, "argv", ["hardbench_results.py", "run", str(result), "--package", str(pack),
                                         "--output-dir", str(workspace), "--evaluation-policy", "legacy-v5"])
    assert hb.main() == 1
    assert commands[0][commands[0].index("--id") + 1] == legacy[1]


# --- the runner checks what it sends and what the Arena reports -----------------------------

def test_runner_refuses_to_send_an_invalid_policy(example):
    pack, result, workspace = example
    work, _ = hb.bind(pack, result, None, workspace)
    spec = work / "inputs/trajectory.json"
    document = json.loads(spec.read_text(encoding="utf-8"))
    policy, origin = document.pop("evaluation_policy"), document.pop("evaluation_policy_source")
    spec.write_text(json.dumps(document))
    # A manifest without a policy is still valid and sends none.
    plain = runner.prepare(spec)
    item = {**plain["rounds"][0], "rubric_specification": {}}
    payload = runner.submission_payload(SimpleNamespace(id="r"), plain, item)
    assert "evaluation_policy" not in payload and "evaluation_policy_source" not in payload
    # A source without its policy, or a policy with its source inside, is refused.
    spec.write_text(json.dumps({**document, "evaluation_policy_source": origin}))
    with pytest.raises(ValueError, match="evaluation_policy_source"):
        runner.prepare(spec)
    spec.write_text(json.dumps({**document, "evaluation_policy": policy, "evaluation_policy_source": "guess"}))
    with pytest.raises(ValueError, match="evaluation_policy_source"):
        runner.prepare(spec)
    for broken in ({**policy, "settings": {}}, {**policy, "name": ""}, {**policy, "source": origin}, "default"):
        spec.write_text(json.dumps({**document, "evaluation_policy": broken}))
        with pytest.raises(ValueError, match="[Ee]valuation policy"):
            runner.prepare(spec)


def test_an_arena_without_policy_support_is_refused_before_any_task_is_sent():
    loaded = identity.LOADED_EVALUATOR_SHA256
    data = {"scoring_protocol": "rubric_cp_v1", "evaluator_sha256": loaded,
            "judge_harness": TERRA_XHIGH, "progress_harness": TERRA_XHIGH,
            "evaluation_policy": evaluation_policy.bindable(evaluation_policy.resolve("T009"))}
    document = {"paths": {"/api/folder-eval/bound": {"post": {}}}, "components": {"schemas": {
        "FolderEvalRequest": {"properties": {"rubric_specification": {}, "evaluator_sha256": {}}},
        "EvalTaskResponse": {"properties": {"rubric_specification_sha256": {}}}}}}

    def handler(request):
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json=document)
        return httpx.Response(200, json={"evaluator_sha256": loaded})

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://arena") as client:
            return await runner.check_server_capabilities(client, data, allow_arena_version_difference=True)

    # An older Arena would drop the field and evaluate under its own behaviour.
    with pytest.raises(RuntimeError, match="evaluation_policy"):
        asyncio.run(check())
    document["components"]["schemas"]["FolderEvalRequest"]["properties"]["evaluation_policy"] = {}
    assert asyncio.run(check()) == loaded


def picked(task="T009", **options):
    return evaluation_policy.bindable(evaluation_policy.resolve(task, **options))


def test_arena_binds_the_policy_to_the_run_and_hands_it_to_the_scene_runner(client, built, monkeypatch):
    api, _, _ = client
    loaded = identity.LOADED_EVALUATOR_SHA256
    policy = picked()
    body = {**frozen_payload(built), "scoring_mode": "scene_harness", "evaluator_sha256": loaded,
            "evaluation_policy": policy}
    for role in ("judge_harness", "progress_harness"):
        body.pop(role)
    seen = []

    async def evaluate(**kwargs):
        seen.append(kwargs.get("evaluation_policy"))
        return [{"criterion_id": "r1", "passed": True, "evidence_type": "scene_harness",
                 "scene_status": "PASS", "diagnostics": [{"id": "r1.a1", "status": "PASS"}],
                 "judgments_completed": True, "judge_reasoning": "Observed"}], {"directory": "test"}

    monkeypatch.setattr("app.services.scene_evaluation.evaluate_scenes", evaluate)
    created = api.post("/api/folder-eval/bound", json=body)
    assert created.status_code == 200, created.text
    task = api.get(f"/api/eval/{created.json()['id']}").json()
    assert task["status"] == "completed" and seen == [policy]
    # The run carries what it was bound to, and the publication receipt repeats it.
    assert task["runs"][0]["metrics"]["evaluation_policy"] == policy
    assert task["runs"][0]["metrics"]["scoring"]["evaluation_policy"] == policy
    data = {"scoring_protocol": "rubric_cp_v1", "evaluator_sha256": loaded, "evaluation_policy": policy,
            "judge_harness": TERRA_XHIGH, "progress_harness": TERRA_XHIGH}
    runner.check_api_task(data, task)
    for tampered in (picked("T062"), None):
        changed = json.loads(json.dumps(task))
        changed["runs"][0]["metrics"]["evaluation_policy"] = tampered
        with pytest.raises(ValueError, match="evaluation policy"):
            runner.check_api_task(data, changed)


def test_a_bound_run_without_a_policy_reaches_the_scene_runner_as_before(client, built, monkeypatch):
    api, _, _ = client
    body = {**frozen_payload(built), "scoring_mode": "scene_harness", "evaluator_sha256": identity.LOADED_EVALUATOR_SHA256}
    for role in ("judge_harness", "progress_harness"):
        body.pop(role)
    seen = []

    async def evaluate(**kwargs):
        seen.append(kwargs)
        return [{"criterion_id": "r1", "passed": True, "evidence_type": "scene_harness",
                 "scene_status": "PASS", "diagnostics": [{"id": "r1.a1", "status": "PASS"}],
                 "judgments_completed": True, "judge_reasoning": "Observed"}], {"directory": "test"}

    monkeypatch.setattr("app.services.scene_evaluation.evaluate_scenes", evaluate)
    created = api.post("/api/folder-eval/bound", json=body)
    assert created.status_code == 200, created.text
    task = api.get(f"/api/eval/{created.json()['id']}").json()
    assert "evaluation_policy" not in seen[0]                       # the executor sees no policy at all
    # The response model always prints the field; a run without a policy carries none and publishes none.
    assert task["runs"][0]["metrics"]["evaluation_policy"] is None
    assert "evaluation_policy" not in task["runs"][0]["metrics"]["scoring"]


@pytest.mark.parametrize("policy", [
    {**picked(), "settings": {}},
    picked() | {"settings": evaluation_policy.LEGACY | {"advisory_model_rounds": 99}},
    picked() | {"name": " "},
    picked() | {"extra": 1},
    evaluation_policy.resolve("T009"),       # with its provenance inside
    "shared-trigger-scope",
])
def test_arena_refuses_an_invalid_policy_before_creating_a_task(client, built, policy):
    api, _, _ = client
    body = {**frozen_payload(built), "scoring_mode": "scene_harness",
            "evaluator_sha256": identity.LOADED_EVALUATOR_SHA256, "evaluation_policy": policy}
    response = api.post("/api/folder-eval/bound", json=body)
    # A wrong shape is refused by the request schema (422), a wrong policy by the route (400).
    assert response.status_code in (400, 422), response.text
    assert api.get("/api/eval").json() == []


def test_arena_refuses_a_policy_without_a_frozen_specification(client, built):
    api, _, _ = client
    body = {**frozen_payload(built), "scoring_mode": "scene_harness", "evaluation_policy": picked()}
    for field in ("rubric_specification", "evaluator_sha256"):
        body.pop(field, None)
    response = api.post("/api/folder-eval", json=body)
    assert response.status_code == 400 and "frozen scene specification" in response.text
    assert api.get("/api/eval").json() == []
