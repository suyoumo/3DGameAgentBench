"""Evaluation-method policies: what one is, how a task gets one and how it reaches the Arena run."""
import asyncio
import copy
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



def full(settings):
    """A resolved policy's settings with the post-hoc defaults filled in.

    `resolve()` deliberately omits a setting whose value equals the behaviour that preceded it,
    so a policy that does not use #168's switches keeps the run id it had before they existed.
    These tests are about the effective value, so they read it the way the harness does.
    """
    return {**{name: value for name, value in evaluation_policy.ADDED.items()
               if name not in settings}, **settings}


def test_the_native_prefix_is_off_unless_a_task_rule_turns_it_on():
    """P11: only the tasks whose frozen triggers need native input before the injected precondition."""
    assert evaluation_policy.LEGACY["native_prefix"] is False and "native_prefix" in evaluation_policy.FLAGS
    resolved, _ = evaluation_policy._table()
    assert all(settings["native_prefix"] is False for settings in resolved.values())
    assert full(evaluation_policy.resolve()["settings"])["native_prefix"] is False
    on = {"T011", "T016", "T020"}
    for task in ("T003", "T009", "T010", "T011", "T016", "T017", "T020", "T021", "T025", "T062", "T063", "T091"):
        assert full(evaluation_policy.resolve(task)["settings"])["native_prefix"] is (task in on), task
    # A command-line policy name still wins over the rule, and with it the flag.
    assert full(evaluation_policy.resolve("T016", requested="default")["settings"])["native_prefix"] is False


def test_each_group1_task_rule_sets_exactly_its_own_switches():
    """Group 1 (2026-11-27): each task's deviations from its base policy, one rule per task."""
    resolved, _ = evaluation_policy._table()
    shared = full(resolved["shared-trigger-scope"])
    default = full(resolved["default"])
    decisions = {"clock_during_decisions": "stopped", "adaptive_held_keys": True}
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
        assert full(policy["settings"]) == {**settings, "actor_key_guard": task in group1}, task
        assert policy["name"] == ("default" if task in {"T062", "T063"} else "shared-trigger-scope"), task
    # The new switches are off everywhere else, and off in every named policy.
    assert all(not full(s)["segmented_cases"] and not full(s)["adaptive_long_wait"]
               and not full(s)["adaptive_held_keys"] and not full(s)["actor_key_guard"]
               for s in resolved.values())
    assert evaluation_policy.LEGACY["segmented_cases"] is False and evaluation_policy.LEGACY["adaptive_long_wait"] is False
    assert evaluation_policy.LEGACY["adaptive_held_keys"] is False


def test_long_adaptive_waits_need_the_decisions_clock():
    settings = {**evaluation_policy.LEGACY, "adaptive_long_wait": True}
    for clock in ("never", "preparation"):
        with pytest.raises(ValueError, match="adaptive_long_wait requires clock_during_decisions stopped"):
            evaluation_policy._check_settings({**settings, "freeze_clock": clock})
    assert evaluation_policy._check_settings({**settings, "clock_during_decisions": "stopped"})["adaptive_long_wait"] is True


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
    # main allows a setting to be OMITTED when it equals the behaviour that preceded it (ADDED),
    # so a policy that does not use #168's switches keeps the run id it had before they existed.
    # Only a setting that was never optional must be present.
    broken += [{**good, "settings": {**settings, "surprise": 1}},
               {**good, "settings": {k: v for k, v in settings.items() if k != "freeze_clock"}},
               {**good, "settings": {k: v for k, v in settings.items() if k != "advisory_model_rounds"}},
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
    assert evaluation_policy.policy_settings(None)["evidence_unit"] == "round"


# --- settings added after policies were first bound ------------------------------------------

OLD_KEYS = ("advisory_model_rounds", "withhold_scope", "freeze_clock", "shared_trigger_scope")


def test_the_two_clock_policies_are_independent_and_default_to_letting_time_run():
    resolved, _ = evaluation_policy._table()
    # Decision latency is charged to the game only when a policy says so.
    assert evaluation_policy.LEGACY["clock_during_decisions"] == "runs"
    assert evaluation_policy.ADDED["clock_during_decisions"] == "runs"
    assert resolved["default"]["clock_during_decisions"] == "runs"
    assert resolved["per-parent-anchored"]["clock_during_decisions"] == "runs"
    timed = evaluation_policy.resolve("T149", requested="per-parent-anchored-timed")
    assert timed["settings"]["clock_during_decisions"] == "stopped"
    # It changes that one setting and nothing else about the policy it names.
    anchored = evaluation_policy.policy_settings(
        evaluation_policy.bindable(evaluation_policy.resolve("T149", requested="per-parent-anchored")))
    stopped = evaluation_policy.policy_settings(evaluation_policy.bindable(timed))
    assert {key for key in anchored if anchored[key] != stopped[key]} == {"clock_during_decisions"}
    # A run bound before the setting existed keeps its identity: it names neither.
    for name in ("default", "legacy-v5", "shared-trigger-scope"):
        bound = picked(requested=name)
        assert "clock_during_decisions" not in bound["settings"]
        assert evaluation_policy.policy_settings(bound)["clock_during_decisions"] == "runs"
    for bad in ("always", 1, None):
        with pytest.raises(ValueError, match="clock_during_decisions"):
            evaluation_policy.policy_settings(
                {**picked(requested="default"), "settings": {
                    **picked(requested="default")["settings"], "clock_during_decisions": bad}})


def test_a_policy_bound_before_evidence_unit_existed_still_validates_as_round():
    for name in ("default", "legacy-v5", "shared-trigger-scope"):
        bound = picked(requested=name)
        saved = {**bound, "settings": {key: bound["settings"][key] for key in OLD_KEYS}}
        # A policy that keeps the earlier behaviour is bound exactly as before the setting existed.
        assert evaluation_policy.validate_policy(json.loads(json.dumps(saved))) == saved == bound
        assert evaluation_policy.policy_settings(saved)["evidence_unit"] == "round"
        assert saved["settings"].keys() == set(OLD_KEYS)               # the caller's copy is not changed


# Bound policies as main@096a31e resolved them for a task without a rule (T062), before evidence_unit
# existed; the hash is judge_provenance.object_sha256 of the bindable policy, the run-ID input.
ON_MAIN = {
    ("default", None): ({"advisory_model_rounds": 2, "withhold_scope": "atom", "freeze_clock": "preparation",
                         "shared_trigger_scope": False},
                        "808d7227b68c95e957b8ee4ad2a62270c3b1e99b82461d9c025aa47416b4dc91"),
    ("default", 3): ({"advisory_model_rounds": 3, "withhold_scope": "atom", "freeze_clock": "preparation",
                      "shared_trigger_scope": False},
                     "080127ef033836589ccb68711dea9a79820d234ba4ce3f9189dfad12119aeaa3"),
    ("legacy-v5", None): ({"advisory_model_rounds": 2, "withhold_scope": "scenario", "freeze_clock": "never",
                           "shared_trigger_scope": False},
                          "c36a887b1768234acb484880d053fc94f1824e62537ea63fae63b776d0ed45bd"),
    ("legacy-v5", 3): ({"advisory_model_rounds": 3, "withhold_scope": "scenario", "freeze_clock": "never",
                        "shared_trigger_scope": False},
                       "1dbbaa0bb0eea8134698a9154816a031208f3529410bf6715c09bb4bededb88e"),
    ("shared-trigger-scope", None): ({"advisory_model_rounds": 2, "withhold_scope": "atom",
                                      "freeze_clock": "preparation", "shared_trigger_scope": True},
                                     "ac5ba059a6a0b31258d4dcc08fec41b3f4904b01f5a5d9adfc3bc8ca5cac3840"),
    ("shared-trigger-scope", 3): ({"advisory_model_rounds": 3, "withhold_scope": "atom",
                                   "freeze_clock": "preparation", "shared_trigger_scope": True},
                                  "677b8bc42ae2581ef87f61250d6d7bbc2e0e7fff0f20b22c984076daebc61e39"),
}


@pytest.mark.parametrize("name, rounds", sorted(ON_MAIN, key=str))
def test_policies_that_keep_the_earlier_behaviour_keep_their_identity(name, rounds):
    from app.services.judge_provenance import object_sha256
    settings, digest = ON_MAIN[name, rounds]
    resolved = evaluation_policy.resolve("T062", requested=name, rounds=rounds)
    assert list(resolved["settings"]) == list(OLD_KEYS) and resolved["settings"] == settings
    bound = evaluation_policy.bindable(resolved)
    assert bound == {"schema": evaluation_policy.SCHEMA, "name": name, "settings": settings}
    assert object_sha256(bound) == digest
    assert evaluation_policy.validate_policy(bound) == bound
    # Every setting added since then reads back as the behaviour that preceded it.
    assert evaluation_policy.policy_settings(bound) == {**settings, **evaluation_policy.ADDED}


def test_a_bound_hardbench_run_carries_the_policy_it_carried_before(example):
    from app.services.judge_provenance import object_sha256
    pack, result, workspace = example
    for name, rounds in (("default", None), ("legacy-v5", 3)):
        work, _ = hb.bind(pack, result, None, workspace, policy=name, rounds=rounds)
        bound = hb.read(work / "result-binding.json")["identity"]["evaluation_policy"]
        assert bound["settings"] == ON_MAIN[name, rounds][0]
        assert object_sha256(bound) == ON_MAIN[name, rounds][1]
    work, _ = hb.bind(pack, result, None, workspace, policy="per-parent")
    assert hb.read(work / "result-binding.json")["identity"]["evaluation_policy"]["settings"]["evidence_unit"] == "parent"


def test_task_rules_keep_their_identity_too():
    from app.services.judge_provenance import object_sha256
    # T009 and T010 keep their base policy's OLD keys and change only through #168's switches,
    # so the identity they carried before those switches existed is no longer the identity they
    # carry now -- by design. The old baseline is asserted in
    # test_policies_that_keep_the_earlier_behaviour_keep_their_identity, which uses T062: a task
    # that no rule touches.
    t009 = picked("T009")
    assert t009["name"] == "shared-trigger-scope"
    assert t009["settings"]["advisory_model_rounds"] == 3      # from its task rule
    assert t009["settings"]["adaptive_held_keys"] is True      # #168
    assert set(t009["settings"]) <= set(full(t009["settings"]))
    assert {key: full(t009["settings"])[key] for key in OLD_KEYS} == {
        **ON_MAIN["shared-trigger-scope", 3][0]}
    # The switches this task departs with: #168's held keys and #169's key guard.
    assert full(t009["settings"])["adaptive_held_keys"] is True
    assert full(t009["settings"])["actor_key_guard"] is True
    t010 = evaluation_policy.resolve("T010")["settings"]
    assert {key: t010[key] for key in OLD_KEYS} == {
        **ON_MAIN["shared-trigger-scope", None][0], "advisory_model_rounds": 2}
    assert t010["clock_during_decisions"] == "stopped" and t010["segmented_cases"] is True
    assert t010["adaptive_long_wait"] is True and t010["adaptive_held_keys"] is True


def test_only_a_departing_added_setting_is_bound():
    per_parent = evaluation_policy.resolve("T149", requested="per-parent")
    assert list(per_parent["settings"]) == [*OLD_KEYS, "evidence_unit"]
    assert per_parent["settings"]["evidence_unit"] == "parent"
    # A stored policy that names the earlier behaviour explicitly is the same policy as one that does not.
    for name in ("default", "legacy-v5", "shared-trigger-scope"):
        bound = picked("T062", requested=name)
        explicit = {**bound, "settings": {**bound["settings"], "evidence_unit": "round"}}
        assert evaluation_policy.validate_policy(explicit) == bound
        assert evaluation_policy.policy_settings(explicit) == evaluation_policy.policy_settings(bound)
    # A marker may name the earlier behaviour too; the run is the default run.
    marker = {"name": "default", "settings": {"evidence_unit": "round"}}
    assert evaluation_policy.resolve("T062", package={"evaluation_policy": marker})["settings"] == (
        ON_MAIN["default", None][0])


@pytest.mark.parametrize("policy", [
    lambda: picked("T062"), lambda: picked("T009"), lambda: picked("T062", requested="legacy-v5"),
    lambda: picked("T149", requested="per-parent"), lambda: picked("T149", requested="per-parent", rounds=4),
    lambda: picked("T149", requested="per-parent-reacquire"),
    lambda: picked("T149", requested="per-parent-anchored"),
    lambda: {**picked("T062"), "settings": {**picked("T062")["settings"], "evidence_unit": "round"}},
])
def test_validation_is_idempotent(policy):
    once = evaluation_policy.validate_policy(policy())
    assert evaluation_policy.validate_policy(once) == once
    assert evaluation_policy.validate_policy(json.loads(json.dumps(once))) == once
    assert set(evaluation_policy.policy_settings(once)) == set(evaluation_policy.LEGACY)


def test_the_per_parent_policy_is_the_default_with_parent_evidence():
    resolved, _ = evaluation_policy._table()
    per_parent = evaluation_policy.resolve("T149", requested="per-parent")
    assert (per_parent["name"], per_parent["source"]) == ("per-parent", "command_line")
    assert resolved["per-parent"] == {**resolved["default"], "evidence_unit": "parent"}
    assert (resolved["default"]["evidence_unit"], resolved["default"]["reacquisition"]) == ("round", "never")
    # Bound, it names only the added setting it departs from.
    assert per_parent["settings"] == {key: value for key, value in resolved["per-parent"].items()
                                      if key not in evaluation_policy.ADDED or key == "evidence_unit"}
    bound = evaluation_policy.bindable(per_parent)
    assert evaluation_policy.policy_settings(bound) == resolved["per-parent"]
    assert evaluation_policy.policy_settings(bound)["reacquisition"] == "never"
    # The per-run repair budget still applies on top of it.
    assert evaluation_policy.resolve("T149", requested="per-parent", rounds=3)["settings"] == {
        **per_parent["settings"], "advisory_model_rounds": 3}


# --- re-acquisition of undecided parents ------------------------------------------------------------

# The per-parent policy as commit 8e39252 bound it, before reacquisition existed.
PER_PARENT_AT_8E39252 = {
    None: ({"advisory_model_rounds": 2, "withhold_scope": "atom", "freeze_clock": "preparation",
            "shared_trigger_scope": False, "evidence_unit": "parent"},
           "f6e754b1e9d0b8d7ae8fd6da3da3e23a226c74aa170e6e1f09ffb50dceb5553d"),
    3: ({"advisory_model_rounds": 3, "withhold_scope": "atom", "freeze_clock": "preparation",
         "shared_trigger_scope": False, "evidence_unit": "parent"},
        "571bac21aee2c54c1ee7c610d50e0c1954971c9b421a196afd2a08cb571fbf7c"),
}


@pytest.mark.parametrize("rounds", [None, 3])
def test_the_per_parent_policy_keeps_the_identity_it_was_first_bound_with(rounds):
    from app.services.judge_provenance import object_sha256
    settings, digest = PER_PARENT_AT_8E39252[rounds]
    bound = picked("T149", requested="per-parent", rounds=rounds)
    assert bound == {"schema": evaluation_policy.SCHEMA, "name": "per-parent", "settings": settings}
    assert list(bound["settings"]) == [*OLD_KEYS, "evidence_unit"]
    assert object_sha256(bound) == digest
    assert evaluation_policy.policy_settings(bound)["reacquisition"] == "never"
    explicit = {**bound, "settings": {**bound["settings"], "reacquisition": "never"}}
    assert evaluation_policy.validate_policy(explicit) == bound


def test_the_reacquiring_policy_is_per_parent_with_undecided_reacquisition():
    from app.services.judge_provenance import object_sha256
    resolved, _ = evaluation_policy._table()
    assert resolved["per-parent-reacquire"] == {**resolved["per-parent"], "reacquisition": "undecided"}
    policy = evaluation_policy.resolve("T149", requested="per-parent-reacquire")
    assert (policy["name"], policy["source"]) == ("per-parent-reacquire", "command_line")
    assert list(policy["settings"]) == [*OLD_KEYS, "evidence_unit", "reacquisition"]
    assert policy["settings"] == {**PER_PARENT_AT_8E39252[None][0], "reacquisition": "undecided"}
    bound = evaluation_policy.bindable(policy)
    assert object_sha256(bound) == "0f9d2d6a5d95c545668d0c0ba49ee170fbad27c4b119e2443eeba889d3bfe4a4"
    assert evaluation_policy.validate_policy(bound) == bound
    assert evaluation_policy.policy_settings(bound) == resolved["per-parent-reacquire"]
    # A per-run repair budget composes with it.
    assert evaluation_policy.resolve("T149", requested="per-parent-reacquire", rounds=4)["settings"] == {
        **policy["settings"], "advisory_model_rounds": 4}


def test_the_evaluation_rounds_override_composes_with_reacquisition_in_a_bound_run(example):
    pack, result, workspace = example
    work, _ = hb.bind(pack, result, None, workspace, policy="per-parent-reacquire", rounds=4)
    bound = hb.read(work / "result-binding.json")["identity"]["evaluation_policy"]
    assert bound["name"] == "per-parent-reacquire"
    assert bound["settings"] == {**PER_PARENT_AT_8E39252[None][0], "advisory_model_rounds": 4,
                                 "reacquisition": "undecided"}


@pytest.mark.parametrize("settings", [
    {"reacquisition": "undecided"},                                    # evidence_unit round by omission
    {"reacquisition": "undecided", "evidence_unit": "round"},
])
def test_reacquisition_without_per_parent_evidence_is_rejected_everywhere(settings, monkeypatch, tmp_path):
    base = picked("T062")
    with pytest.raises(ValueError, match="reacquisition requires evidence_unit parent"):
        evaluation_policy.validate_policy({**base, "settings": {**base["settings"], **settings}})
    reacquiring = picked("T149", requested="per-parent-reacquire")
    stored = {**reacquiring["settings"], **settings}
    if "evidence_unit" not in settings:
        del stored["evidence_unit"]
    with pytest.raises(ValueError, match="reacquisition requires evidence_unit parent"):
        evaluation_policy.validate_policy({**reacquiring, "settings": stored})
    # In a package marker, on top of the default or as an override of the reacquiring policy.
    for marker in ({"name": "default", "settings": settings},
                   {"name": "per-parent-reacquire", "settings": {"evidence_unit": "round"}}):
        with pytest.raises(ValueError, match="reacquisition requires evidence_unit parent"):
            evaluation_policy.resolve("T062", package={"evaluation_policy": marker})
    # In the policy table itself and in a task rule of it.
    table = json.loads(evaluation_policy.TABLE.read_text(encoding="utf-8"))
    bad_policy = copy.deepcopy(table)
    bad_policy["policies"]["broken"] = {"description": "x", "extends": "default", "settings": settings}
    bad_rule = copy.deepcopy(table)
    bad_rule["task_rules"].append({"policy": "default", "tasks": ["T999"], "settings": settings})
    for broken in (bad_policy, bad_rule):
        path = tmp_path / f"{len(broken['task_rules'])}.json"
        path.write_text(json.dumps(broken), encoding="utf-8")
        monkeypatch.setattr(evaluation_policy, "TABLE", path)
        with pytest.raises(ValueError, match="reacquisition requires evidence_unit parent"):
            evaluation_policy._table()


@pytest.mark.parametrize("value", ["Undecided", "always", "", None, 1, True, ["undecided"]])
def test_an_invalid_reacquisition_is_rejected(value):
    good = picked("T149", requested="per-parent-reacquire")
    with pytest.raises(ValueError, match="reacquisition"):
        evaluation_policy.validate_policy({**good, "settings": {**good["settings"], "reacquisition": value}})
    with pytest.raises(ValueError, match="reacquisition"):
        evaluation_policy.resolve("T062", package={"evaluation_policy": {
            "name": "per-parent", "settings": {"reacquisition": value}}})


@pytest.mark.parametrize("value", ["parents", "Round", "", None, 1, True, ["parent"]])
def test_an_invalid_evidence_unit_is_rejected(value):
    good = picked(requested="per-parent")
    with pytest.raises(ValueError, match="evidence_unit"):
        evaluation_policy.validate_policy({**good, "settings": {**good["settings"], "evidence_unit": value}})
    with pytest.raises(ValueError, match="evidence_unit"):
        evaluation_policy.resolve("T062", package={"evaluation_policy": {
            "name": "default", "settings": {"evidence_unit": value}}})


# --- the audit's view of source scenes and the fixed judging clauses ---------------------------------

NEW_KEYS = ("source_review_view", "judging_clauses")


def test_the_anchored_policy_is_per_parent_with_the_source_view_and_the_judging_clauses():
    resolved, _ = evaluation_policy._table()
    assert resolved["per-parent-anchored"] == {**resolved["per-parent"], "source_review_view": "unset_omitted",
                                               "judging_clauses": "parent_anchored"}
    assert resolved["per-parent-anchored"]["reacquisition"] == "never"
    policy = evaluation_policy.resolve("T149", requested="per-parent-anchored")
    assert (policy["name"], policy["source"]) == ("per-parent-anchored", "command_line")
    assert list(policy["settings"]) == [*OLD_KEYS, "evidence_unit", *NEW_KEYS]
    assert policy["settings"] == {**PER_PARENT_AT_8E39252[None][0], "source_review_view": "unset_omitted",
                                  "judging_clauses": "parent_anchored"}
    bound = evaluation_policy.bindable(policy)
    assert "reacquisition" not in bound["settings"]
    assert {key: bound["settings"][key] for key in NEW_KEYS} == {
        "source_review_view": "unset_omitted", "judging_clauses": "parent_anchored"}
    assert evaluation_policy.validate_policy(bound) == bound
    assert evaluation_policy.validate_policy(json.loads(json.dumps(bound))) == bound
    assert evaluation_policy.policy_settings(bound) == resolved["per-parent-anchored"]


@pytest.mark.parametrize("name", ["default", "legacy-v5", "per-parent", "per-parent-reacquire",
                                  "shared-trigger-scope"])
@pytest.mark.parametrize("rounds", [None, 3])
def test_policies_without_the_new_settings_do_not_bind_them(name, rounds):
    bound = picked("T062", requested=name, rounds=rounds)
    assert not set(NEW_KEYS) & set(bound["settings"])
    settings = evaluation_policy.policy_settings(bound)
    assert (settings["source_review_view"], settings["judging_clauses"]) == ("serialized", "frozen")
    # Naming the earlier behaviour explicitly is the same bound policy.
    explicit = {**bound, "settings": {**bound["settings"], "source_review_view": "serialized",
                                      "judging_clauses": "frozen"}}
    assert evaluation_policy.validate_policy(explicit) == bound


def test_a_run_without_a_policy_keeps_the_serialized_view_and_the_frozen_clauses():
    settings = evaluation_policy.policy_settings(None)
    assert (settings["source_review_view"], settings["judging_clauses"]) == ("serialized", "frozen")


@pytest.mark.parametrize("name, value", [
    *(("source_review_view", value) for value in ("omitted", "Unset_Omitted", "", None, 1, True, ["unset_omitted"])),
    *(("judging_clauses", value) for value in ("anchored", "Parent_Anchored", "", None, 1, True, ["frozen"])),
])
def test_an_invalid_source_review_view_or_judging_clauses_is_rejected(name, value):
    good = picked("T149", requested="per-parent-anchored")
    with pytest.raises(ValueError, match=name):
        evaluation_policy.validate_policy({**good, "settings": {**good["settings"], name: value}})
    with pytest.raises(ValueError, match=name):
        evaluation_policy.resolve("T062", package={"evaluation_policy": {
            "name": "per-parent", "settings": {name: value}}})


@pytest.mark.parametrize("missing", OLD_KEYS)
def test_a_policy_missing_one_of_the_original_settings_is_still_rejected(missing):
    good = picked()
    for settings in ({key: value for key, value in good["settings"].items() if key != missing},
                     {key: good["settings"][key] for key in OLD_KEYS if key != missing}):
        with pytest.raises(ValueError, match="exactly"):
            evaluation_policy.validate_policy({**good, "settings": settings})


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
    commands = []
    monkeypatch.setattr(hb.subprocess, "run",
                        lambda command, **_: commands.append(command) or SimpleNamespace(returncode=1))
    monkeypatch.setattr(hb.sys, "argv", ["hardbench_results.py", "run", str(result), "--package", str(pack),
                                         "--output-dir", str(workspace), "--evaluation-rounds", "3"])
    assert hb.main() == 1
    # The budget reached the run the CLI bound, not merely a run: the id carries it.
    assert commands[0][commands[0].index("--id") + 1] == three[1]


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
