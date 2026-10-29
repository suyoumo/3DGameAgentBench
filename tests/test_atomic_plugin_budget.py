"""Budget admission counterexamples use original fixture files and no browser/model."""
import copy
import json

import pytest

from app.services.atomic_plugin import validate_atomic_binding
from app.services.atomic_plugin_runtime import PluginEpochLedger
from app.services.scene_harness import InvalidAttempt, Plan, _check_atomic_plugin_plan
from test_atomic_plugin_policy import bound, binding, policies  # noqa: F401


def context(bound, *, starts=(None, None), **limits):
    source, spec, package, ref = bound
    return validate_atomic_binding(binding(source, spec, package, starts), spec, source, "index.html",
                                   policies(spec, ref, **limits))


def scenario(*, actions=(), case_ids=("case-1",)):
    return Plan.model_validate({"summary": "budget admission test", "scenarios": [{
        "id": "trial", "criterion_id": "C1", "goal": "native trial", "tests": "native behavior",
        "forbidden": ["write tested state"], "source_evidence": ["index.html original game"],
        "actions": list(actions), "atomic_checks": [
            {"atom_id": "C1.a1", "case_id": case_id} for case_id in case_ids],
    }]}).scenarios[0]


def test_known_budget_over_the_limit_reports_false_not_unknown(bound):
    """A known upper that is already over five is a definite False, never an unknown None."""
    ctx = context(bound, prior_epoch_upper=2, native_epoch_upper=4)
    assert ctx.budget_for_scenario(scenario())[0]["budget_within_limit"] is False
    with pytest.raises(ValueError, match="across assigned scenes"):
        ctx.validate_scenarios([scenario()])


def test_fresh_known_exhausted_case_cannot_start_navigation(bound):
    ctx = context(bound, prior_epoch_upper=5, native_epoch_upper=1)
    with pytest.raises(ValueError, match="exceeds five"):
        ctx.validate_scenarios([scenario()])


def test_known_fresh_budget_cannot_claim_zero_prior_without_original_history_refs(bound, tmp_path):
    with pytest.raises(ValueError, match="history hash refs"):
        ctx = context(bound, prior_epoch_upper=0, native_epoch_upper=1, history_refs=[])
        ctx.validate_scenarios([scenario()])
    with pytest.raises(ValueError, match="history hash refs"):
        ctx = context(bound, prior_epoch_upper=0, native_epoch_upper=1, history_refs=[])
        PluginEpochLedger(tmp_path / "runs", ctx).reserve(scenario())


@pytest.mark.parametrize("start", [None, "phase5"])
def test_reload_requires_an_upper_covering_initial_load_and_every_reload(bound, start):
    ctx = context(bound, starts=(start, start), prior_epoch_upper=0, native_epoch_upper=1)
    trial = scenario(actions=[{"kind": "reload"}])
    plan = Plan.model_validate({"summary": "reload lower", "scenarios": [trial.model_dump()]})
    with pytest.raises(InvalidAttempt, match="initial navigation.*reload.*at least 2"):
        _check_atomic_plugin_plan(ctx, plan)


def test_multiple_reloads_are_charged_in_the_reviewed_whole_scene_upper(bound, tmp_path):
    ctx = context(bound, prior_epoch_upper=0, native_epoch_upper=3)
    trial = scenario(actions=[{"kind": "reload"}, {"kind": "reload"}])
    ctx.validate_scenarios([trial])
    rows = PluginEpochLedger(tmp_path / "runs", ctx).reserve(trial)
    assert rows[0]["start"] is None
    assert rows[0]["native_navigation_lower"] == rows[0]["native_epoch_upper"] == 3
    assert rows[0]["budget_status"] == "known"
    assert rows[0]["failed_capture_refund"] is False


def test_fresh_known_allocations_survive_failures_and_block_sixth_run(bound, tmp_path):
    ctx = context(bound, prior_epoch_upper=0, native_epoch_upper=1)
    destination = tmp_path / "runs"
    trial = scenario()
    for _ in range(5):
        rows = PluginEpochLedger(destination, ctx).reserve(trial)
        assert rows[0]["start"] is None and rows[0]["budget_status"] == "known"
    ledger = PluginEpochLedger(destination, ctx)
    before = ledger.path.read_bytes()
    with pytest.raises(ValueError, match="exceeds five"):
        ledger.reserve(trial)
    assert ledger.path.read_bytes() == before
    assert len(json.loads(before)["allocations"]) == 5


def test_same_source_fresh_case_cannot_reset_allocations_by_changing_contract(bound, tmp_path):
    source, spec, package, ref = bound
    ctx = context(bound, prior_epoch_upper=0, native_epoch_upper=1)
    trial = scenario()
    ledger = PluginEpochLedger(tmp_path / "runs", ctx)
    for _ in range(5):
        ledger.reserve(trial)
    revised = copy.deepcopy(spec)
    revised["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["conditions"].append("same source")
    new = validate_atomic_binding(binding(source, revised, package, [None, None]), revised, source,
                                  "index.html", policies(revised, ref, prior_epoch_upper=0, native_epoch_upper=1))
    with pytest.raises(ValueError, match="exceeds five"):
        PluginEpochLedger(tmp_path / "runs", new).reserve(trial)


def test_fresh_unknown_allocations_keep_null_uppers_and_do_not_claim_budget_closure(bound, tmp_path):
    ctx = context(bound, prior_epoch_upper=None, native_epoch_upper=None, history_refs=[])
    trial = scenario(actions=[{"kind": "reload"}])
    ctx.validate_scenarios([trial])
    ledger = PluginEpochLedger(tmp_path / "runs", ctx)
    row = ledger.reserve(trial)[0]
    assert row["budget_status"] == "unknown" and row["budget_within_limit"] is None
    assert row["prior_epoch_upper"] is None and row["native_epoch_upper"] is None
    assert row["native_navigation_lower"] == 2
    stored = json.loads(ledger.path.read_text())["allocations"][0]
    assert stored["native_epoch_upper"] is None and "does not establish budget closure" in stored["allocation_basis"]
    known = context(bound, prior_epoch_upper=0, native_epoch_upper=1)
    with pytest.raises(ValueError, match="unresolved earlier epoch uppers"):
        PluginEpochLedger(tmp_path / "runs", known).reserve(scenario())


def test_unknown_prior_keeps_known_captured_upper_when_prior_is_later_bound(bound, tmp_path):
    destination = tmp_path / "runs"
    unknown = context(bound, prior_epoch_upper=None, native_epoch_upper=2)
    first = PluginEpochLedger(destination, unknown).reserve(scenario())[0]
    assert first["budget_status"] == "unknown" and first["native_epoch_upper"] == 2
    known = context(bound, prior_epoch_upper=0, native_epoch_upper=2)
    PluginEpochLedger(destination, known).reserve(scenario())
    with pytest.raises(ValueError, match="exceeds five"):
        PluginEpochLedger(destination, known).reserve(scenario())


def test_unknown_native_upper_still_accumulates_proven_navigation_lower_bound(bound, tmp_path):
    ctx = context(bound, prior_epoch_upper=3, native_epoch_upper=None)
    trial = scenario()
    with pytest.raises(ValueError, match="across assigned scenes"):
        ctx.validate_scenarios([trial, trial, trial])
    destination = tmp_path / "runs"
    for _ in range(2):
        row = PluginEpochLedger(destination, ctx).reserve(trial)[0]
        assert row["native_epoch_upper"] is None
    with pytest.raises(ValueError, match="exceeds five"):
        PluginEpochLedger(destination, ctx).reserve(trial)
    saved = json.loads((destination / "atomic-plugin-epoch-ledger.json").read_text())
    assert len(saved["allocations"]) == 2
    assert all(row["native_epoch_upper"] is None for row in saved["allocations"])


def test_fresh_history_refs_are_revalidated_at_plan_admission_and_reservation(bound, tmp_path):
    ctx = context(bound, prior_epoch_upper=0, native_epoch_upper=1)
    _, _, _, ref = bound
    from pathlib import Path
    Path(ref["path"]).write_text('{"changed_after_binding":true}')
    with pytest.raises(ValueError, match="original history hash mismatch"):
        ctx.validate_scenarios([scenario()])
    with pytest.raises(ValueError, match="original history hash mismatch"):
        PluginEpochLedger(tmp_path / "runs", ctx).reserve(scenario())
    assert not (tmp_path / "runs/atomic-plugin-epoch-ledger.json").exists()


def test_known_shared_and_repeated_case_scenes_use_full_denominator(bound):
    ctx = context(bound, prior_epoch_upper=2, native_epoch_upper=2)
    ctx.validate_scenarios([scenario(case_ids=("case-1", "case-2"))])
    with pytest.raises(ValueError, match="across assigned scenes"):
        ctx.validate_scenarios([scenario(case_ids=("case-1", "case-2")), scenario(case_ids=("case-2",))])


def test_reserve_empty_scope_still_creates_a_valid_source_bound_ledger(bound, tmp_path):
    actual = context(bound, prior_epoch_upper=None, native_epoch_upper=None)

    class EmptyContext:
        metadata = actual.metadata

        def budget_for_scenario(self, scenario):
            return []

    ledger = PluginEpochLedger(tmp_path / "runs", EmptyContext())
    assert ledger.reserve(scenario()) == []
    saved = json.loads(ledger.path.read_text())
    assert saved["source_sha256"] == actual.metadata["source_sha256"]
    assert saved["entry"] == "index.html" and saved["allocations"] == []
