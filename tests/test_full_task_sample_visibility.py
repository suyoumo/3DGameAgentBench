import json
from io import BytesIO

import pytest

from app.services.deepseek_judge import invoke_deepseek_json
from app.services.scene_harness import MODEL_DATA_NOTE
from scripts import run_full_task_evaluation as driver
from test_full_task_batch_validation import context
from test_full_task_grouped_judgments import grouped_checkpoint, judge, wire


def samples_prompt(kept, prefix="Judge."):
    omitted = [[a + 1, b - 1] for a, b in zip([-1, *kept], [*kept, 4]) if b > a + 1]
    material = {"request.json": {}, "runtime.json": [{"id": "shot", "samples": {"table": 0}}],
                "runtime_observation_blocks": {"reference_key": "table", "tables": [{
                    "row_count": 4, "blocks": [{"rows": [{"row_index": i} for i in kept]}]}]}}
    if omitted:
        material["judgment_sample_thinning"] = {
            "schema": "deterministic-sample-thinning/v1", "scenario_id": "shot", "original_sample_count": 4,
            "supplied_sample_count": len(kept), "omitted_sample_ranges": omitted}
    return prefix + MODEL_DATA_NOTE + json.dumps(material)


def fixture(tmp_path, *, single=True):
    work, _, _, _, runtime, raw, members = context(tmp_path)
    runtime[0]["samples"] = [{"stage": "sample", "action_index": 0, "t_ms": i, "state": {"count": i}}
                             for i in range(4)]
    checks = raw["scenarios"][0]["checks"]
    checks[0]["evidence_refs"].append({"kind": "state", "sample_index": 1})
    if single:
        del checks[1:]
    return work, raw, members


def archive(work, monkeypatch, raw, prompt, name):
    monkeypatch.setenv("JUDGE_API_KEY", "offline-fixture")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://offline.invalid/v1")
    wire = {"model": "gpt-test", "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(raw)}}]}
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: BytesIO(json.dumps(wire).encode()))
    driver.write(work / f"{name}-request.json", {"model": "gpt-test", "prompt": prompt})
    return invoke_deepseek_json(work, prompt, name, "gpt-test", 1, [])


def test_repair_and_cache_bind_each_calls_actual_prompt(tmp_path, monkeypatch):
    work, raw, members = fixture(tmp_path)
    first = samples_prompt([0, 2, 3])
    response = archive(work, monkeypatch, raw, first, "first")
    with pytest.raises(driver.InvalidAttempt, match="not supplied") as rejected:
        driver.validate_single(response, *members[0], work)
    driver.record_host_validation(work, response, valid=False, error=str(rejected.value))
    assert driver.retained_judgment(work, "first")[0] is None

    repair = samples_prompt([0, 1, 3], driver.judgment_retry_prompt(rejected.value))
    repaired = archive(work, monkeypatch, raw, repair, "repair")
    accepted = driver.validate_single(repaired, *members[0], work)
    driver.record_host_validation(work, repaired, valid=True, normalized=accepted)
    cached, validation = driver.retained_judgment(work, "repair")
    assert driver.validate_single(cached, *members[0], work) == validation["normalized"] == accepted
    # Sample 2 is present on disk and was visible to the first call, but not to this repair.
    cached["scenarios"][0]["checks"][0]["evidence_refs"][-1]["sample_index"] = 2
    with pytest.raises(driver.InvalidAttempt, match="not supplied"):
        driver.validate_single(cached, *members[0], work)


def test_batch_rejects_only_the_check_using_an_omitted_sample(tmp_path, monkeypatch):
    work, raw, members = fixture(tmp_path, single=False)
    response = archive(work, monkeypatch, raw, samples_prompt([0, 2, 3]), "batch")
    report = driver.validate_batch(response, members, work)
    assert not report["valid"] and report["missing"] == [["shot", "C1.a1", "default"]]
    assert [row["atom_id"] for row in report["accepted"]] == ["C1.a2"]
    assert "not supplied" in report["errors"][0]["error"]
    driver.record_host_validation(work, response, valid=False, normalized=report, error="partial")
    cached, validation = driver.retained_judgment(work, "batch", allow_partial=True)
    assert driver.validate_batch(cached, members, work) == validation["normalized"] == report


@pytest.mark.parametrize("contract", ["throughout", "navigation_deadline_ms", "video_route"])
def test_sparse_prompt_cannot_authorize_a_non_point_contract(tmp_path, monkeypatch, contract):
    work, raw, members = fixture(tmp_path, single=False)
    scene, binding, atom, runtime = members[0]
    if contract == "throughout":
        atom["template"]["throughout"] = True
    elif contract == "navigation_deadline_ms":
        binding = binding.model_copy(update={contract: 500})
        scene = scene.model_copy(update={"atomic_checks": [binding, members[1][1]]})
        members[0] = scene, binding, atom, runtime
    else:
        atom["contract"]["evidence_any_of"] = [[{"kind": "video", "requirement": "full interval"}]]
    checks = raw["scenarios"][0]["checks"]
    checks[0].update(status="UNKNOWN", unknown_reason="no interval proof", evidence_refs=[])
    prompt = samples_prompt([0, 1, 3])
    response = archive(work, monkeypatch, raw, prompt, "batch")
    report = driver.validate_batch(response, members, work)
    assert not report["valid"] and report["missing"] == [["shot", "C1.a1", "default"]]
    assert "requires complete samples" in report["errors"][0]["error"]
    assert [row["atom_id"] for row in report["accepted"]] == ["C1.a2"]
    del checks[1:]
    with pytest.raises(driver.InvalidAttempt, match="requires complete samples"):
        driver.validate_single(archive(work, monkeypatch, raw, prompt, "single"), *members[0], work)
    full = archive(work, monkeypatch, raw, samples_prompt(range(4)), "full")
    assert driver.validate_single(full, *members[0], work)["status"] == "UNKNOWN"


@pytest.mark.parametrize("grouped", [False, True])
def test_formal_dispatch_retains_host_rejection_before_repair(tmp_path, monkeypatch, grouped):
    from app.services import scene_harness

    work, spec, frozen = grouped_checkpoint(tmp_path, count=1)
    if not grouped:
        del frozen["manifest"]["policy"]["judgment_grouping"]
    runtime = driver.read(work / "runtime.json")
    runtime[0]["samples"] = [{"stage": "sample", "action_index": 0, "t_ms": i, "state": {"count": i}}
                             for i in range(4)]
    driver.write(work / "runtime.json", runtime)
    # Force an in-budget sparse payload without a megabyte-scale capture fixture.
    def encoded(material, prefix, **kwargs):
        packed = {**material, **json.loads(samples_prompt([0, 2, 3]).split(MODEL_DATA_NOTE)[1])}
        packed["request.json"] = material["request.json"]
        return json.dumps(packed), scene_harness.sample_visibility(packed)

    monkeypatch.setattr(scene_harness, "_encode_judgment", encoded)

    actual_invoke = driver.invoke_json
    async def checked_dispatch(*args, **kwargs):
        if kwargs.get("prepare_only"):
            assert "defer_sample_validation" not in kwargs
        else:
            assert kwargs["defer_sample_validation"] is True
        return await actual_invoke(*args, **kwargs)

    monkeypatch.setattr(driver, "invoke_json", checked_dispatch)

    def outcome(name, scope):
        if name.endswith("r1-a1"):
            return lambda raw: raw["scenarios"][0]["checks"][0]["evidence_refs"].append(
                {"kind": "state", "sample_index": 1})

    calls, _ = wire(monkeypatch, work, spec, outcome)
    slots = judge(work, frozen)
    assert [s["accepted_attempt"] for s in slots] == [2, 1]
    assert len(calls) == 3
    first = driver.read(work / f"{calls[0]['name']}-process.json")
    rejected = driver.read(work / first["invocation"] / "host-validation.json")
    assert rejected["valid"] is False
    reason = rejected["normalized"]["errors"][0]["error"] if grouped else rejected["error"]
    assert "not supplied" in reason
    assert judge(work, frozen) == slots and len(calls) == 3


@pytest.mark.parametrize("defect", ["outside", "missing_prompt", "hash", "symlink", "original_count"])
def test_invalid_invocation_never_falls_back_to_full_runtime(tmp_path, monkeypatch, defect):
    work, raw, members = fixture(tmp_path)
    response = archive(work, monkeypatch, raw, samples_prompt([0, 1, 3]), "bound")
    path = work / response.invocation_path
    if defect == "outside":
        response.invocation_path = str(path.rename(tmp_path / "foreign"))
    elif defect == "missing_prompt":
        (path / "prompt.txt").unlink()
    elif defect == "hash":
        (path / "prompt.txt").write_text("legacy text without omissions")
    elif defect == "symlink":
        moved = (path / "prompt.txt").rename(tmp_path / "elsewhere")
        (path / "prompt.txt").symlink_to(moved)
    else:
        members[0][3]["samples"].pop()
    with pytest.raises(driver.InvalidAttempt):
        driver.validate_single(response, *members[0], work)
    report = driver.validate_batch(response, members[:1], work)
    assert not report["valid"] and not report["accepted"]


@pytest.mark.parametrize("prompt", [None, "legacy fixture", samples_prompt([0, 1, 2, 3])])
def test_unprojected_fixtures_keep_existing_evidence_validation(tmp_path, monkeypatch, prompt):
    work, raw, members = fixture(tmp_path)
    response = archive(work, monkeypatch, raw, prompt, "full") if prompt else raw
    assert driver.validate_single(response, *members[0], work) == raw["scenarios"][0]["checks"][0]
