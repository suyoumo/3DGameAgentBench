"""Assembly is optional and reusable; it never starts gameplay or judging."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.services.start_mapping import case_items, make_binding
from scripts import assemble_atomic_starts as assembly
from test_atomic_plugin_runtime import fixture as plugin_fixture
from test_atomic_scene import specification


@pytest.fixture
def inputs(tmp_path, plugin_fixture, monkeypatch):
    source, _, start, policies = plugin_fixture
    spec = specification(cases=["standing", "moving"])
    items = case_items(spec)
    policy = deepcopy(policies[0])
    policy["case_id"] = items[0]["case_id"]
    policy["history_refs"][0]["path"] = "history.json"
    spec_path, policy_path = tmp_path / "spec.json", tmp_path / "permissions.json"
    assembly.write(spec_path, spec)
    assembly.write(policy_path, [policy])
    package = start["package"]
    monkeypatch.setattr(assembly, "select_plugin",
                        lambda *args: (tmp_path, {}, "attempt-1", package))
    calls = []

    async def mapping(job, selected_items, *, allowed_starts, **kwargs):
        calls.append(allowed_starts)
        old = start["binding"]
        binding = make_binding(
            {"id": job, "request": {"source_sha256": old["source_sha256"], "entry": "index.html"}},
            package, "attempt-1", selected_items, harness="offline-test", prompt_sha256="0" * 64,
            assignments=[{"item_id": item["id"],
                          "start": next(iter(allowed_starts[item["id"]]), None),
                          "reason": "Allowed precondition or fresh native start."}
                         for item in selected_items])
        assembly.write(tmp_path / "binding.json", binding)
        return tmp_path / "binding.json", binding, False

    monkeypatch.setattr(assembly, "map_starts", mapping)
    return SimpleNamespace(source=source, spec=spec, spec_path=spec_path, policy=policy,
                           policy_path=policy_path, output=tmp_path / "atomic-start.json", calls=calls)


def run(inputs, **kwargs):
    return asyncio.run(assembly.assemble(
        source=inputs.source, entry="index.html", specification=inputs.spec_path,
        policies=inputs.policy_path, output=inputs.output, job_id="synthetic-job",
        attempt_id="attempt-1", harness="offline-test", **kwargs))


def test_sparse_permissions_assemble_once_and_keep_other_cases_fresh(inputs):
    before = assembly.digest_files(inputs.source)
    result = run(inputs)
    items = case_items(inputs.spec)
    assert result["status"] == "ASSEMBLED" and result["scoring_started"] is False
    assert inputs.calls == [{items[0]["id"]: ["phase2"], items[1]["id"]: []}]
    saved, context, hashes = assembly.load_atomic_start(
        inputs.output, inputs.spec, inputs.source, "index.html")
    assert list(context.case_starts.values()) == ["phase2", None]
    assert len(saved["atomic_start_policies"]) == 2
    assert str(inputs.policy_path.parent / "history.json") in hashes
    binding_bytes = inputs.output.read_bytes()
    assert run(inputs)["reused"] is True and len(inputs.calls) == 1
    assert inputs.output.read_bytes() == binding_bytes
    assert assembly.digest_files(inputs.source) == before


def test_no_permissions_need_no_plugin_or_model(inputs, monkeypatch):
    assembly.write(inputs.policy_path, [])
    monkeypatch.setattr(assembly, "select_plugin", lambda *args: pytest.fail("No plugin needed"))
    result = run(inputs)
    assert result["status"] == "NO_PLUGIN_NEEDED" and result["atomic_start"] is None
    assert all(row["start"] is None for row in result["case_starts"])
    assert not inputs.output.exists() and not inputs.calls
    assert run(inputs)["reused"] is True


@pytest.mark.parametrize("defect", ["native_transition", "protected", "missing_history", "budget"])
def test_unsuitable_cases_keep_native_acquisition_without_model(inputs, defect):
    if defect == "native_transition":
        inputs.policy["requires_native_transition"] = True
    elif defect == "protected":
        inputs.policy["protected_changes"].append("game.phase")
    elif defect == "missing_history":
        inputs.policy["history_refs"] = []
    else:
        inputs.policy["prior_epoch_upper"] = 5
    assembly.write(inputs.policy_path, [inputs.policy])
    result = run(inputs)
    assert result["status"] == "NO_PLUGIN_NEEDED"
    assert all(row["start"] is None for row in result["case_starts"])
    assert not inputs.output.exists() and not inputs.calls


@pytest.mark.parametrize("changed", ["source", "policy", "history", "binding"])
def test_changed_inputs_or_saved_binding_cannot_be_silently_reused(inputs, changed):
    run(inputs)
    if changed == "source":
        (inputs.source / "index.html").write_text("<html>changed source</html>")
    elif changed == "policy":
        assembly.write(inputs.policy_path, [])
    elif changed == "history":
        (inputs.source.parent / "history.json").write_text('{"previous_captures":1}')
    else:
        saved = assembly.read(inputs.output)
        saved["atomic_start_policies"][0]["protected_changes"] = []
        assembly.write(inputs.output, saved)
    with pytest.raises(ValueError, match="changed|mismatch"):
        run(inputs)
    assert len(inputs.calls) == 1


@pytest.mark.parametrize("defect", ["duplicate", "unknown"])
def test_sparse_permissions_reject_ambiguous_cases_before_mapping(inputs, defect):
    rows = [deepcopy(inputs.policy)]
    if defect == "duplicate":
        rows.append(deepcopy(inputs.policy))
    else:
        rows[0]["case_id"] = "invented-case"
    assembly.write(inputs.policy_path, rows)
    with pytest.raises(ValueError, match="duplicate or unknown"):
        run(inputs)
    assert not inputs.calls
