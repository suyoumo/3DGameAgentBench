import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from app.config import settings
from app.services.progress_plugin import fingerprint
from app.services.scene_harness import digest_files
from test_rubric_decomposition import request_data, response_data, review_data

source = Path(__file__).resolve().parents[1] / "scripts/run_acceptance.py"
spec = importlib.util.spec_from_file_location("acceptance_driver", source)
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)

PROMPT = "本轮新增：左键发射1颗子弹。"


def specification():
    return {"module": "rubric_decomposition", "version": "2.0.0", "status": "SPECIFICATION_ONLY",
            "harness": "codex+gpt-6-astra", "attempt": 1, "prompt_sha256": "a" * 64,
            "review_prompt_sha256": "b" * 64, "input": request_data(),
            "detailed_rubrics": response_data(), "semantic_review": review_data()}


def game(tmp_path):
    root = tmp_path / "game"
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(
        '<html><body><canvas></canvas><script>window.game={phase:0}</script></body></html>', encoding="utf-8")
    return root


def files(tmp_path, *, manifest=None, rubrics=None, rubric_spec=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    files = {"rubrics.json": rubrics or {"task_prompt": PROMPT,
                                         "rubrics": [{"id": "r1", "text": PROMPT, "weight": 3}]}}
    if rubric_spec is not None:
        files["spec.json"] = rubric_spec
    for name, value in files.items():
        (tmp_path / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    body = {"root": "game", "entry": "index.html", "rubrics_file": "rubrics.json"}
    (tmp_path / "manifest.json").write_text(json.dumps({**body, **(manifest or {})}, ensure_ascii=False),
                                            encoding="utf-8")
    return tmp_path / "manifest.json"


def prepared(tmp_path, *, manifest=None, rubrics=None, rubric_spec=None):
    game(tmp_path)
    return driver.prepare(files(tmp_path, manifest=manifest, rubrics=rubrics, rubric_spec=rubric_spec))


# ---------------------------------------------------------------- manifest validation

def test_unknown_manifest_field_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="Unknown manifest keys"):
        prepared(tmp_path, manifest={"judge_harnes": "codex+gpt-6-astra"})


@pytest.mark.parametrize("key", driver.RETIRED_KEYS)
def test_retired_fields_are_refused_by_name(tmp_path, key):
    with pytest.raises(ValueError, match=f"Retired manifest keys .*{key}"):
        prepared(tmp_path, manifest={key: "anything"})


def test_specification_must_match_the_parent_criteria_it_froze(tmp_path):
    spec_body = specification()
    other = copy.deepcopy(spec_body["input"]["rubrics"][0])
    other["weight"] = 1
    with pytest.raises(ValueError):
        prepared(tmp_path, manifest={"variants": ["atomic"], "rubric_specification_file": "spec.json"},
                 rubrics={"task_prompt": PROMPT, "rubrics": [other]}, rubric_spec=spec_body)
    with pytest.raises(ValueError):
        prepared(tmp_path, manifest={"variants": ["atomic"], "rubric_specification_file": "spec.json"},
                 rubrics={"task_prompt": "另一条提示", "rubrics": spec_body["input"]["rubrics"]},
                 rubric_spec=spec_body)


def test_specification_is_required_by_atomic_and_refused_without_it(tmp_path):
    with pytest.raises(ValueError, match="rubric_specification_file is required"):
        prepared(tmp_path, manifest={"variants": ["atomic"]})
    with pytest.raises(ValueError, match="only used by the atomic variant"):
        prepared(tmp_path, manifest={"variants": ["legacy"], "rubric_specification_file": "spec.json"},
                 rubrics={"task_prompt": PROMPT, "rubrics": specification()["input"]["rubrics"]},
                 rubric_spec=specification())


def test_atomic_plugin_requires_explicit_frozen_inputs_and_never_substitutes(tmp_path):
    with pytest.raises(ValueError) as error:
        prepared(tmp_path, manifest={"variants": ["atomic_plugin"]})
    assert "rubric_specification_file is required" in str(error.value)
    assert driver.VARIANTS["atomic_plugin"]["scoring_mode"] == "scene_harness"
    assert driver.DEFAULTS["variants"] == ["legacy", "atomic", "checkpoint_fresh", "checkpoint_bound"]


def test_manifest_records_the_honest_matrix(tmp_path):
    data = prepared(tmp_path, manifest={"variants": ["legacy", "checkpoint_fresh"]})
    assert data["variant_modes"] == {"legacy": "legacy", "checkpoint_fresh": "checkpoint_judge"}
    assert data["unsupported_combinations"] == []


# ---------------------------------------------------------------- payloads

def test_retired_fields_are_never_sent(tmp_path):
    data = prepared(tmp_path, manifest={"variants": ["legacy", "checkpoint_fresh"]})
    for variant in data["variants"]:
        payload = driver.submission_payload(data, variant, "t")
        assert not set(payload) & set(driver.RETIRED_KEYS)
        assert payload["scoring_mode"] == data["variant_modes"][variant]
        assert payload["scene_harness"] is (variant == "atomic")
    # checkpoint_judge needs the progress harness; legacy must not receive one.
    assert driver.submission_payload(data, "legacy", "t").get("progress_harness") is None
    assert driver.submission_payload(data, "checkpoint_fresh", "t")["progress_harness"] == data["progress_harness"]
    # Only the atomic payload carries the frozen specification, and only bound carries a binding.
    atomic = prepared(tmp_path / "atomic", manifest={"variants": ["atomic"],
                                                     "rubric_specification_file": "spec.json"},
                      rubrics={"task_prompt": PROMPT, "rubrics": specification()["input"]["rubrics"]},
                      rubric_spec=specification())
    assert driver.submission_payload(atomic, "atomic", "t")["rubric_specification"] == atomic["rubric_specification"]
    assert "checkpoint_bindings" not in driver.submission_payload(atomic, "atomic", "t")


def test_plan_rows_are_repeat_major_and_serial(tmp_path):
    data = prepared(tmp_path, manifest={"variants": ["legacy", "checkpoint_fresh"], "repeats": 2})
    rows = driver.plan_rows(data, "acc")
    assert [(row["order"], row["repeat"], row["variant"]) for row in rows] == [
        (1, 1, "legacy"), (2, 1, "checkpoint_fresh"), (3, 2, "legacy"), (4, 2, "checkpoint_fresh")]


# ---------------------------------------------------------------- checkpoint binding

def plugin_job(tmp_path, root, monkeypatch, *, entry="index.html", source=None, state="validated"):
    """A frozen plugin build exactly as progress_build leaves it on disk."""
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    job_id = "0f0f0f0f-1111-2222-3333-444444444444"
    work = settings.data_dir / "progress-plugins" / job_id
    attempt = work / "attempt-1"
    attempt.mkdir(parents=True)
    plan = {"summary": "fixture", "controls": []}
    package = {"format": "arena-progress-plugin/v2", "entry": entry,
               "source_sha256": source if source is not None else digest_files(root),
               "plan": plan, "validated_scenarios": []}
    package["plugin_id"] = fingerprint({key: value for key, value in package.items() if key != "plugin_id"})
    (work / "status.json").write_text(json.dumps({
        "id": job_id, "state": state, "attempts": [{"id": "attempt-1"}],
        "request": {"entry": entry, "source_sha256": source if source is not None else digest_files(root)}}),
        encoding="utf-8")
    (attempt / "plugin.json").write_text(json.dumps(package), encoding="utf-8")
    (attempt / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (attempt / "review.json").write_text(json.dumps({"approved": True}), encoding="utf-8")
    (attempt / "approval.json").write_text(json.dumps(
        {"plan_sha256": fingerprint(plan), "plugin_id": package["plugin_id"]}), encoding="utf-8")
    return job_id, package


def test_binding_identity_is_frozen_from_the_plugin_source(tmp_path, monkeypatch):
    root = game(tmp_path)
    job_id, package = plugin_job(tmp_path, root, monkeypatch)
    data = driver.prepare(files(tmp_path, manifest={
        "variants": ["checkpoint_fresh", "checkpoint_bound"],
        "checkpoint_binding": {"job_id": job_id, "attempt_id": "attempt-1"}}))
    identity = data["checkpoint_binding_identity"]
    assert identity["job_id"] == job_id and identity["attempt_id"] == "attempt-1"
    assert identity["plugin_id"] == package["plugin_id"]
    assert identity["entry"] == "index.html"
    assert identity["source_sha256"] == hashlib.sha256(json.dumps(
        digest_files(root), sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert driver.submission_payload(data, "checkpoint_bound", "t")["checkpoint_bindings"] == {
        "index.html": {"job_id": job_id, "attempt_id": "attempt-1"}}


def test_binding_from_a_different_game_or_entry_is_refused(tmp_path, monkeypatch):
    root = game(tmp_path)
    job_id, _ = plugin_job(tmp_path / "other", root, monkeypatch,
                           source={**digest_files(root), "index.html": "0" * 64})
    with pytest.raises(ValueError, match="source does not match"):
        driver.prepare(files(tmp_path, manifest={
            "variants": ["checkpoint_bound"],
            "checkpoint_binding": {"job_id": job_id, "attempt_id": "attempt-1"}}))
    job_id, _ = plugin_job(tmp_path / "entry", root, monkeypatch, entry="other.html")
    with pytest.raises(ValueError, match="entry"):
        driver.prepare(files(tmp_path, manifest={
            "variants": ["checkpoint_bound"],
            "checkpoint_binding": {"job_id": job_id, "attempt_id": "attempt-1"}}))


def test_binding_is_only_valid_for_the_bound_variant(tmp_path):
    with pytest.raises(ValueError, match="only used by the checkpoint_bound variant"):
        prepared(tmp_path, manifest={"variants": ["checkpoint_fresh"],
                                     "checkpoint_binding": {"job_id": "a", "attempt_id": "attempt-1"}})
    with pytest.raises(ValueError, match="requires checkpoint_binding"):
        prepared(tmp_path, manifest={"variants": ["checkpoint_bound"]})
    with pytest.raises(ValueError, match="requires only"):
        prepared(tmp_path, manifest={"variants": ["checkpoint_bound"],
                                     "checkpoint_binding": {"job_id": "a", "attempt_id": "attempt-1",
                                                            "source_sha256": "x"}})


def atomic_plugin_input(tmp_path, monkeypatch, *, policies=None, variants=None):
    root = game(tmp_path)
    job_id, _ = plugin_job(tmp_path, root, monkeypatch)
    policy = {"atom_id": "r1.a1", "case_id": "default", "requires_native_transition": True}
    (tmp_path / "policies.json").write_text(json.dumps(policies if policies is not None else [policy]))
    path = files(tmp_path, manifest={"variants": variants or ["atomic_plugin"],
                                  "rubric_specification_file": "spec.json",
                                  "atomic_case_policies_file": "policies.json",
                                  "checkpoint_binding": {"job_id": job_id, "attempt_id": "attempt-1"}},
                 rubrics={"task_prompt": PROMPT, "rubrics": specification()["input"]["rubrics"]},
                 rubric_spec=specification())
    return path


def test_atomic_plugin_payload_uses_the_api_binding_and_keeps_other_variants_separate(tmp_path, monkeypatch):
    data = driver.prepare(atomic_plugin_input(tmp_path, monkeypatch,
                                             variants=["atomic", "atomic_plugin", "checkpoint_bound"]))
    payload = driver.submission_payload(data, "atomic_plugin", "test")
    assert payload["scoring_mode"] == "scene_harness" and payload["scene_harness"] is True
    assert payload["rubric_specification"] == data["rubric_specification"]
    assert payload["checkpoint_bindings"]["index.html"] == {
        **data["checkpoint_binding"], "case_policies": data["atomic_case_policies"]}
    assert not set(payload) & set(driver.RETIRED_KEYS)
    assert "checkpoint_bindings" not in driver.submission_payload(data, "atomic", "test")
    assert "case_policies" not in driver.submission_payload(data, "checkpoint_bound", "test")[
        "checkpoint_bindings"]["index.html"]
    assert driver.recorded(data)["atomic_case_policies_sha256"] == driver.specification_hash(
        data["atomic_case_policies"])


@pytest.mark.parametrize("policies", [[], [{"atom_id": "other", "case_id": "default"}],
                                      [{"atom_id": "r1.a1", "case_id": "default"}] * 2])
def test_atomic_plugin_requires_exact_full_case_policies(tmp_path, monkeypatch, policies):
    with pytest.raises(ValueError, match="frozen cases|duplicate atomic case"):
        driver.prepare(atomic_plugin_input(tmp_path, monkeypatch, policies=policies))


def test_atomic_plugin_refuses_missing_and_unused_policy_files(tmp_path, monkeypatch):
    path = atomic_plugin_input(tmp_path, monkeypatch)
    raw = json.loads(path.read_text())
    raw.pop("atomic_case_policies_file")
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="atomic_case_policies_file is required"):
        driver.prepare(path)
    raw["atomic_case_policies_file"] = "policies.json"
    raw["variants"] = ["atomic"]
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="only used by atomic_plugin"):
        driver.prepare(path)


def test_policy_and_original_history_bytes_are_resume_fingerprints(tmp_path, monkeypatch):
    history = tmp_path / "original-history.json"
    history.write_text('{"native_pages": 2}')
    policy = {"atom_id": "r1.a1", "case_id": "default", "requires_native_transition": True,
              "history_refs": [{"path": history.name, "sha256": driver.digest(history)}]}
    path = atomic_plugin_input(tmp_path, monkeypatch, policies=[policy])
    data = driver.prepare(path)
    assert data["input_hashes"][str(history)] == driver.digest(history)
    assert data["input_hashes"][str(tmp_path / "policies.json")] == driver.digest(tmp_path / "policies.json")
    assert data["atomic_case_policies"][0]["history_refs"][0]["path"] == str(history)
    previous = driver.recorded(data)
    driver.check_resume(previous, driver.prepare(path))
    history.write_text('{"native_pages": 3}')
    with pytest.raises(ValueError, match="original history hash mismatch"):
        driver.prepare(path)
    policy["history_refs"][0]["sha256"] = driver.digest(history)
    (tmp_path / "policies.json").write_text(json.dumps([policy]))
    with pytest.raises(ValueError, match="Resume fingerprint mismatch"):
        driver.check_resume(previous, driver.prepare(path))


def test_atomic_plugin_caps_and_completed_http_identity(tmp_path, monkeypatch):
    data = driver.prepare(atomic_plugin_input(tmp_path, monkeypatch))
    with pytest.raises(RuntimeError, match="CheckpointBinding.case_policies"):
        driver.check_capabilities(probe(openapi()), ["atomic_plugin"])
    document = openapi()
    document["components"]["schemas"]["CheckpointBinding"] = {"properties": {"case_policies": {}}}
    driver.check_capabilities(probe(document), ["atomic_plugin"])
    metrics = {"scoring_mode": "scene_harness", "checkpoint_binding": {
        **data["checkpoint_binding"], "case_policies": data["atomic_case_policies"]},
        "scene_evidence": {"rubric_specification_sha256": data["rubric_specification_sha256"],
                           "atomic_plugin": {"binding_id": "bound", "plugin_job": data["checkpoint_binding"]["job_id"],
                                             "plugin_attempt": "attempt-1",
                                             "plugin_id": data["checkpoint_binding_identity"]["plugin_id"],
                                             "source_sha256": data["checkpoint_binding_identity"]["plugin_source_sha256"],
                                             "policies_sha256": data["atomic_case_policies_sha256"],
                                             "specification_sha256": data["rubric_specification_sha256"]}}}
    terminal = task("completed", metrics=metrics, spec_hash=data["rubric_specification_sha256"])
    calls, client = journal(lambda request: httpx.Response(200, json=terminal))
    row = driver.plan_rows(data, "atomic-bound")[0]
    (tmp_path / "tasks").mkdir()
    driver.run_one(client, data, row, [row], tmp_path, sleep=lambda _: None)
    assert [call for call in calls if call[0] == "POST"] == [("POST", "/api/folder-eval")]
    assert row["binding_applied"] and row["checkpoint_binding_id"] == "bound"
    metrics["scene_evidence"]["atomic_plugin"]["policies_sha256"] = "wrong"
    assert "policy hash" in driver.check_task(data, row, terminal)


# ---------------------------------------------------------------- capability probe

def openapi(**overrides):
    document = {"components": {"schemas": {name: {"properties": {field: {} for field in fields}}
                                           for name, fields in driver.CAPABILITIES.items()}},
                "paths": {driver.RESUME_PATH: {"post": {}}}}
    for name, fields in overrides.items():
        cluster, field = name.split(".")
        document["components"]["schemas"][cluster]["properties"].pop(field, None)
    return document


def probe(document):
    return httpx.Client(base_url="http://arena", transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=document)))


def test_capability_probe_accepts_the_current_api():
    driver.check_capabilities(probe(openapi()))


@pytest.mark.parametrize("field", ["RunMetrics.scoring_mode", "FolderEvalRequest.checkpoint_bindings",
                                   "EvalTaskResponse.rubric_specification_sha256"])
def test_capability_probe_refuses_an_api_without_the_modern_fields(field):
    with pytest.raises(RuntimeError, match="lacks modern acceptance support"):
        driver.check_capabilities(probe(openapi(**{field: None})))


def test_capability_probe_refuses_an_api_without_checkpoint_resume():
    document = openapi()
    document["paths"] = {}
    with pytest.raises(RuntimeError, match="resume-checkpoint-evaluation"):
        driver.check_capabilities(probe(document))


# ---------------------------------------------------------------- polling and resume

def task(status, *, run_status="completed", metrics=None, spec_hash=None, task_id="t1"):
    return {"id": task_id, "status": status, "rubric_specification_sha256": spec_hash,
            "runs": [{"id": "run1", "status": run_status, "score": 1.0, "error": None,
                      "metrics": metrics if metrics is not None else {}}]}


def journal(handler):
    calls = []

    def dispatch(request):
        calls.append((request.method, request.url.path))
        return handler(request)
    return calls, httpx.Client(base_url="http://arena", transport=httpx.MockTransport(dispatch))


def checkpoint_data(tmp_path):
    return prepared(tmp_path, manifest={"variants": ["checkpoint_fresh"]})


def test_terminal_task_is_never_posted_again(tmp_path):
    data = checkpoint_data(tmp_path)
    row = {**driver.plan_rows(data, "acc")[0], "task_id": "t1", "task_status": "completed"}
    calls, client = journal(lambda request: httpx.Response(200, json=task("completed")))
    driver.run_one(client, data, row, [row], tmp_path, sleep=lambda _: None)
    assert not [call for call in calls if call[0] == "POST"]


def test_uncertain_post_requires_a_human_and_is_never_resent(tmp_path):
    data = checkpoint_data(tmp_path)
    row = {**driver.plan_rows(data, "acc")[0], "submitting": True}
    calls, client = journal(lambda request: httpx.Response(200, json=task("completed")))
    with pytest.raises(driver.BatchStop, match="Uncertain prior POST"):
        driver.run_one(client, data, row, [row], tmp_path, sleep=lambda _: None)
    assert calls == []


def test_checkpoint_interruption_is_continued_with_the_published_identity(tmp_path):
    data = checkpoint_data(tmp_path)
    row = {**driver.plan_rows(data, "acc")[0], "task_id": "t1"}
    resumed = []

    def handler(request):
        if request.method == "POST":
            resumed.append((request.url.path, json.loads(request.content)))
            return httpx.Response(200, json={"ok": True})
        if not resumed:
            return httpx.Response(200, json=task("unmeasurable", run_status="unmeasurable", metrics={
                "scoring_mode": "checkpoint_judge",
                "evaluation_attempt": {"status": "interrupted", "reason": "infrastructure",
                                       "directory": "/tmp/attempt-2", "attempt": 2}}))
        return httpx.Response(200, json=task("completed", metrics={
            "scoring_mode": "checkpoint_judge",
            "checkpoint_evidence": {"start_binding": {"binding_id": "b", "plugin_job": "j", "plugin_attempt": "attempt-1"},
                                    "groups": [{"start": "menu"}]}}))

    (tmp_path / "tasks").mkdir()
    calls, client = journal(handler)
    driver.run_one(client, data, row, [row], tmp_path, sleep=lambda _: None)
    assert resumed == [("/api/eval/t1/resume-checkpoint-evaluation",
                        {"run_id": "run1", "continue_from": "/tmp/attempt-2"})]
    assert row["task_status"] == "completed" and row["checkpoint_resume"] == {
        "directory": "/tmp/attempt-2", "attempt": 2}
    assert row["checkpoint_binding_id"] == "b"


def test_an_already_resumed_interruption_stops_instead_of_looping(tmp_path):
    data = checkpoint_data(tmp_path)
    identity = {"directory": "/tmp/attempt-2", "attempt": 2}
    row = {**driver.plan_rows(data, "acc")[0], "task_id": "t1", "checkpoint_resume": identity}
    calls, client = journal(lambda request: httpx.Response(200, json=task(
        "unmeasurable", run_status="unmeasurable", metrics={
            "scoring_mode": "checkpoint_judge",
            "evaluation_attempt": {"status": "interrupted", "reason": "infrastructure", **identity}})))
    with pytest.raises(driver.BatchStop, match="already resumed"):
        driver.run_one(client, data, row, [row], tmp_path, sleep=lambda _: None)
    assert not [call for call in calls if call[0] == "POST"]


def test_a_scoring_mode_mismatch_stops_the_run(tmp_path):
    data = checkpoint_data(tmp_path)
    row = {**driver.plan_rows(data, "acc")[0], "task_id": "t1"}
    calls, client = journal(lambda request: httpx.Response(200, json=task(
        "completed", metrics={"scoring_mode": "legacy"})))
    with pytest.raises(ValueError, match="differs from the planned"):
        driver.run_one(client, data, row, [row], tmp_path, sleep=lambda _: None)


# ---------------------------------------------------------------- stops and resume

@pytest.mark.parametrize("error", ["quota: 402 额度不足", "auth: 401 invalid key", "cancelled: by user"])
def test_quota_auth_and_cancel_end_the_batch_after_persisting_the_run(tmp_path, error):
    data = checkpoint_data(tmp_path)
    row = {**driver.plan_rows(data, "acc")[0], "task_id": "t1", "submitting": False}
    (tmp_path / "tasks").mkdir()
    calls, client = journal(lambda request: httpx.Response(200, json={
        **task("completed", metrics={"scoring_mode": "checkpoint_judge"}), "runs": [
            {"id": "run1", "status": "completed", "score": None, "error": error,
             "metrics": {"scoring_mode": "checkpoint_judge"}}]}))
    with pytest.raises(driver.BatchStop, match="no further runs submitted"):
        driver.run_one(client, data, row, [row], tmp_path, sleep=lambda _: None)
    assert row["error"] == error
    assert driver.load_rows(tmp_path / "runs.jsonl")[0]["error"] == error
    assert (tmp_path / "tasks" / "t1.json").is_file()


def test_an_interrupted_reason_also_stops_the_batch():
    assert driver.stop_reason({"metrics": {"evaluation_attempt": {
        "status": "interrupted", "reason": "quota"}}}) == "quota"
    assert driver.stop_reason({"error": "infrastructure: browser died"}) is None


def test_resume_fingerprint_rejects_a_changed_manifest(tmp_path):
    data = checkpoint_data(tmp_path)
    previous = driver.recorded(data)
    driver.check_resume(previous, data)  # unchanged: allowed
    changed = copy.deepcopy(previous)
    changed["source_hashes"] = {"index.html": "0" * 64}
    with pytest.raises(ValueError, match="source_hashes"):
        driver.check_resume(changed, data)


def test_resume_ignores_only_the_api_host(tmp_path):
    data = checkpoint_data(tmp_path)
    previous = driver.recorded(data)
    previous["api"] = "http://elsewhere:1"
    driver.check_resume(previous, data)


def test_manifest_json_keeps_hashes_but_not_the_spec_body(tmp_path):
    data = prepared(tmp_path, manifest={"variants": ["atomic"], "rubric_specification_file": "spec.json"},
                    rubrics={"task_prompt": PROMPT, "rubrics": specification()["input"]["rubrics"]},
                    rubric_spec=specification())
    stored = driver.recorded(data)
    assert "rubric_specification" not in stored
    assert stored["rubric_specification_sha256"] == data["rubric_specification_sha256"]


def test_main_never_submits_without_yes(tmp_path, monkeypatch, capsys):
    manifest = files(tmp_path, manifest={"variants": ["legacy"]})
    game(tmp_path)
    document = openapi()
    real_client = httpx.Client
    monkeypatch.setattr(driver.httpx, "Client", lambda *a, **k: real_client(
        base_url="http://arena", transport=httpx.MockTransport(lambda request: httpx.Response(200, json=document))))
    output = tmp_path / "out"
    assert driver.main([str(manifest), "--id", "acc", "--dry-run", "--output", str(output)]) == 0
    assert not (output / "runs.jsonl").exists()
    if output.exists():
        for item in output.rglob("*"):
            item.unlink()
        output.rmdir()
    assert driver.main([str(manifest), "--id", "acc", "--output", str(output)]) == 1
    assert "Re-run with --yes" in capsys.readouterr().err
    assert not output.exists() or not (output / "runs.jsonl").exists()
