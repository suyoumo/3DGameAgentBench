import asyncio
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import subprocess
from threading import Barrier
from types import SimpleNamespace
import urllib.error

import pytest

from app.services.deepseek_judge import invoke_deepseek_json
from app.services.evaluation_identity import build_identity, cache_metadata, cached_response
from app.services.judge_provenance import (atomic_write_json, bind_accepted, object_sha256,
    read_first_invocation, record_host_validation, sha256, verify_accepted, verify_invocation)
from app.services.scoring import JudgeUnmeasurable


@pytest.mark.parametrize("behavior", ["success", "missing_tool", "timeout", "changed_bytes"])
def test_optional_native_compression_preserves_published_bytes(tmp_path, monkeypatch, behavior):
    from app.services import judge_provenance as provenance

    raw = b"complete retained provider bytes\n" * 4096
    path = tmp_path / "request.json"
    monkeypatch.setenv("JUDGE_RECORD_COMPRESSION_TOOL", "/trusted/applesauce")
    monkeypatch.setattr(provenance.sys, "platform", "darwin")
    calls = []

    def compress(command, **kwargs):
        calls.append(command)
        assert command[:3] == ["/trusted/applesauce", "compress", "--verify"]
        assert not path.exists()
        temporary = tmp_path / command[-1]
        assert temporary.read_bytes() == raw
        if behavior == "missing_tool":
            raise FileNotFoundError("tool unavailable")
        if behavior == "timeout":
            raise subprocess.TimeoutExpired(command, 60)
        if behavior == "changed_bytes":
            temporary.write_bytes(b"corrupted")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(provenance.subprocess, "run", compress)
    if behavior == "success":
        provenance.atomic_write_bytes(path, raw)
    else:
        with pytest.warns(RuntimeWarning, match="retained complete"):
            provenance.atomic_write_bytes(path, raw)
    assert len(calls) == 1
    assert path.read_bytes() == raw
    assert not list(tmp_path.glob(".request.json.*"))


@pytest.mark.parametrize("small,platform,configured", [
    (True, "darwin", True), (False, "linux", True), (False, "darwin", False)])
def test_native_compression_is_optional_and_skips_small_records(
        tmp_path, monkeypatch, small, platform, configured):
    from app.services import judge_provenance as provenance

    monkeypatch.setattr(provenance.sys, "platform", platform)
    monkeypatch.delenv("JUDGE_RECORD_COMPRESSION_TOOL", raising=False)
    if configured:
        monkeypatch.setenv("JUDGE_RECORD_COMPRESSION_TOOL", "/trusted/applesauce")
    monkeypatch.setattr(provenance.subprocess, "run",
                        lambda *a, **kw: pytest.fail("No compressor process should start"))
    raw = b"x" * (10 if small else 128 * 1024)
    path = tmp_path / "request.json"
    provenance.atomic_write_bytes(path, raw)
    assert path.read_bytes() == raw


def provider(value, model="deepseek-flash"):
    return json.dumps({"model": model, "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(value)}}],
                       "usage": {"total_tokens": 23}}, ensure_ascii=False).encode()


def call(tmp_path, monkeypatch, value, name="judgment", images=()):
    monkeypatch.setenv("JUDGE_API_KEY", "offline-test-secret")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: io.BytesIO(provider(value)))
    return invoke_deepseek_json(tmp_path, "Original prompt", name, "deepseek-flash", 1, list(images))


def accepted_visual(tmp_path, monkeypatch, value=None, name="judgment"):
    value = value or {"verdict": "PASS", "evidence_snapshots": ["start"], "reasoning": "Seen"}
    response = call(tmp_path, monkeypatch, value, name)
    (tmp_path / "prompt.txt").write_text("Original prompt")
    normalized = dict(response, atom_id="A", evidence_kind="native_visual", judgment_completed=True, coverage=None)
    record_host_validation(tmp_path, response, True, normalized)
    cache = {"result": normalized, "accepted_attempt": 1,
             **cache_metadata({"identity_sha256": "fixture"}, "Original prompt")}
    return bind_accepted(tmp_path, name, response, cache)


def test_acceptance_retains_successful_repair_and_separate_rejected_first_attempt(tmp_path, monkeypatch):
    first = call(tmp_path, monkeypatch, {"verdict": "FAIL", "evidence_snapshots": ["absent"]})
    record_host_validation(tmp_path, first, False, error="unknown screenshot")
    accepted = accepted_visual(tmp_path, monkeypatch, name="judgment-repair-02")
    verified = verify_accepted(tmp_path, accepted)
    initial = read_first_invocation(tmp_path)
    assert initial["parsed"]["verdict"] == "FAIL"
    assert initial["host_validation"]["valid"] is False
    assert verified["parsed"]["verdict"] == "PASS"
    assert verified["process"]["name"] == "judgment-repair-02"
    assert verified["invocation_id"] != initial["invocation_id"]
    assert verified["host_validation"]["valid"] is True


def test_acceptance_cannot_change_verdict_even_if_cache_hashes_are_rewritten(tmp_path, monkeypatch):
    accepted = accepted_visual(tmp_path, monkeypatch)
    accepted["result"]["verdict"] = "FAIL"
    document = {key: value for key, value in accepted.items() if key != "judge_provenance"}
    receipt = accepted["judge_provenance"]
    receipt["accepted_sha256"] = object_sha256(document)
    atomic_write_json(tmp_path / receipt["invocation"] / "accepted.json", document)
    with pytest.raises(ValueError, match="host validation|differs from provider"):
        verify_accepted(tmp_path, accepted)


@pytest.mark.parametrize("replacement", [None, {"observed_violation": "A fabricated failure"}])
def test_failure_evidence_remains_bound_to_provider_when_host_and_cache_hashes_are_rewritten(
        tmp_path, monkeypatch, replacement):
    raw = {"verdict": "FAIL", "evidence_snapshots": ["start"], "reasoning": "Seen",
           "failure_evidence": {"observed_violation": "The flag is blue"}}
    accepted = accepted_visual(tmp_path, monkeypatch, value=raw)
    assert verify_accepted(tmp_path, accepted)["parsed"]["failure_evidence"] == raw["failure_evidence"]
    accepted["result"]["failure_evidence"] = replacement
    document = {key: value for key, value in accepted.items() if key != "judge_provenance"}
    receipt = accepted["judge_provenance"]
    invocation = tmp_path / receipt["invocation"]
    receipt["accepted_sha256"] = object_sha256(document)
    atomic_write_json(invocation / "accepted.json", document)
    validation = json.loads((invocation / "host-validation.json").read_text())
    validation["normalized"] = accepted["result"]
    validation["normalized_sha256"] = object_sha256(accepted["result"])
    atomic_write_json(invocation / "host-validation.json", validation)
    receipt["host_validation_sha256"] = sha256((invocation / "host-validation.json").read_bytes())
    with pytest.raises(ValueError, match="failure_evidence differs from provider"):
        verify_accepted(tmp_path, accepted)


def test_unrecorded_mock_is_explicitly_unverified(tmp_path):
    response = {"verdicts": []}
    result = bind_accepted(tmp_path, "judgment", response, response)
    assert result["judge_provenance"]["status"] == "unverified"
    with pytest.raises(ValueError, match="lacks verified"):
        verify_accepted(tmp_path, result)
    assert not (tmp_path / "invocations").exists()


@pytest.mark.parametrize("tamper", [None, "status", "failure_evidence", "evidence_refs", "normalized"])
def test_flat_atomic_receipt_binds_provider_and_host_result(tmp_path, monkeypatch, tamper):
    raw = {"atom_id": "a1", "case_id": "default", "status": "UNKNOWN", "reasoning": "Incomplete capture",
           "unknown_reason": "insufficient_evidence", "evidence_refs": [{"kind": "state", "event_index": 2}],
           "temporal_evidence": None, "failure_evidence": None}
    response = call(tmp_path, monkeypatch, raw)
    (tmp_path / "prompt.txt").write_text("Original prompt")
    diagnostic = {**raw, "judgment_completed": True,
                  "evidence_refs": [{"scenario_id": "scene", "kind": "state", "event_index": 2}]}
    record_host_validation(tmp_path, response, True, diagnostic)
    document = {"atomic_check": response, "diagnostic": diagnostic,
                "input_prompt_sha256": sha256(b"Original prompt")}
    if tamper == "status":
        document["diagnostic"] = {**diagnostic, "status": "PASS"}
    elif tamper == "failure_evidence":
        document["diagnostic"] = {**diagnostic, "failure_evidence": {"invented": True}}
    elif tamper == "evidence_refs":
        document["diagnostic"] = {**diagnostic, "evidence_refs": []}
    elif tamper == "normalized":
        document["diagnostic"] = {**diagnostic, "judgment_completed": False}
    if tamper:
        with pytest.raises(ValueError, match="differs from provider|differs from host"):
            bind_accepted(tmp_path, "judgment", response, document)
    else:
        receipt = bind_accepted(tmp_path, "judgment", response, document)
        assert verify_accepted(tmp_path, receipt)["parsed"] == raw
        from app.services.judge_repeat_metrics import first_attempt_for_atom
        assert first_attempt_for_atom(tmp_path, "a1") == {"valid": True, "verdict": "UNKNOWN"}
        with pytest.raises(ValueError, match="differs from host"):
            first_attempt_for_atom(tmp_path, "other-atom")


@pytest.mark.parametrize("file", ["request.json", "prompt.txt", "response-wire.bin", "api-response.json",
                                   "raw-response.txt", "parsed.json", "host-validation.json"])
def test_verified_receipt_rejects_missing_chain_files(tmp_path, monkeypatch, file):
    accepted = accepted_visual(tmp_path, monkeypatch)
    (tmp_path / accepted["judge_provenance"]["invocation"] / file).unlink()
    with pytest.raises((ValueError, OSError)):
        verify_accepted(tmp_path, accepted)


def test_two_concurrent_same_name_calls_retain_two_independent_invocations(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "offline-test-secret")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    barrier = Barrier(2)
    def respond(request, timeout):
        prompt = json.loads(request.data)["messages"][1]["content"][0]["text"]
        barrier.wait(timeout=5)
        return io.BytesIO(provider({"prompt": prompt}))
    monkeypatch.setattr("urllib.request.urlopen", respond)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(invoke_deepseek_json, tmp_path, prompt, "judgment", "deepseek-flash", 1, [])
                   for prompt in ("first", "second")]
        results = [future.result() for future in futures]
    assert {result["prompt"] for result in results} == {"first", "second"}
    assert len({result.invocation_path for result in results}) == 2
    assert len(list((tmp_path / "invocations").glob("*/process.json"))) == 2
    for result in results:
        assert verify_invocation(tmp_path / result.invocation_path)["parsed"] == result


def test_reusing_attempt_name_after_resume_does_not_overwrite_previous_calls(tmp_path, monkeypatch):
    responses = [call(tmp_path, monkeypatch, {"index": index}) for index in range(4)]
    assert len(list((tmp_path / "invocations").glob("*/process.json"))) == 4
    assert [verify_invocation(tmp_path / response.invocation_path)["parsed"]["index"]
            for response in responses] == list(range(4))


@pytest.mark.parametrize("status", [200, 401, 429, 503])
def test_complete_non_json_and_http_error_wire_bodies_are_archived(tmp_path, monkeypatch, status):
    monkeypatch.setenv("JUDGE_API_KEY", "offline-test-secret")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.setattr("time.sleep", lambda _: None)
    raw = b"<html>" + b"non-json-error-body" * 1000 + b"</html>"
    def respond(*args, **kwargs):
        if status == 200:
            return io.BytesIO(raw)
        raise urllib.error.HTTPError("https://example.invalid", status, "error", {"Retry-After": "17"}, io.BytesIO(raw))
    monkeypatch.setattr("urllib.request.urlopen", respond)
    with pytest.raises((ValueError, JudgeUnmeasurable)):
        invoke_deepseek_json(tmp_path, "prompt", "judgment", "deepseek-flash", 1, [])
    process = json.loads((tmp_path / "judgment-process.json").read_text())
    invocation = tmp_path / process["invocation"]
    assert process["status"] == "failed"
    assert (invocation / "response-wire.bin").read_bytes() == raw
    assert process["response_sha256"] == sha256(raw)
    if status != 200:
        assert process["response_headers"]["retry-after"] == "17"
    assert read_first_invocation(tmp_path)["parsed"] is None


@pytest.mark.parametrize("hard_timeout", [False, True])
def test_curl_partial_response_and_stderr_survive_failure(tmp_path, monkeypatch, hard_timeout):
    monkeypatch.setenv("JUDGE_API_KEY", "offline-test-secret")
    monkeypatch.setenv("JUDGE_USE_CURL", "1")
    partial, stderr = b'{"unfinished":', b"timeout details" * 1000
    def respond(command, **kwargs):
        Path(command[command.index("--output") + 1]).write_bytes(partial)
        if hard_timeout:
            raise subprocess.TimeoutExpired("curl", 1, output=b"", stderr=stderr)
        return SimpleNamespace(returncode=28, stdout=b"", stderr=stderr)
    monkeypatch.setattr("subprocess.run", respond)
    with pytest.raises(JudgeUnmeasurable):
        invoke_deepseek_json(tmp_path, "prompt", "judgment", "deepseek-flash", 1, [])
    invocation = next((tmp_path / "invocations").iterdir())
    assert (invocation / "response-wire.bin").read_bytes() == partial
    assert (invocation / "transport-stderr.txt").read_bytes() == stderr


@pytest.mark.parametrize("error", [KeyboardInterrupt, asyncio.CancelledError])
def test_cancellation_is_retained_without_claiming_api_failure(tmp_path, monkeypatch, error):
    monkeypatch.setenv("JUDGE_API_KEY", "offline-test-secret")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    def cancel(*args, **kwargs):
        raise error()
    monkeypatch.setattr("urllib.request.urlopen", cancel)
    with pytest.raises(error):
        invoke_deepseek_json(tmp_path, "prompt", "judgment", "deepseek-flash", 1, [])
    initial = read_first_invocation(tmp_path)
    assert initial["process"]["status"] == "cancelled"
    assert "usage" not in initial["process"]
    assert initial["parsed"] is None


def test_duplicate_image_basenames_retain_both_identities(tmp_path, monkeypatch):
    images = []
    for index in (1, 2):
        image = tmp_path / str(index) / "frame.png"
        image.parent.mkdir()
        image.write_bytes(f"image-{index}".encode())
        images.append(image)
    result = call(tmp_path, monkeypatch, {"ok": True}, images=images)
    verified = verify_invocation(tmp_path / result.invocation_path)
    records = verified["process"]["images"]
    assert len(records) == 2
    assert records[0]["sha256"] != records[1]["sha256"]
    assert records[0]["path"] != records[1]["path"]


def test_partial_cache_is_quarantined_and_resume_can_retry(tmp_path):
    cache = tmp_path / "judgment.json"
    raw = b'{"verdicts":'
    cache.write_bytes(raw)
    assert cached_response(cache, {"identity_sha256": "fixture"}, "prompt") is None
    assert not cache.exists()
    assert next(tmp_path.glob("judgment.json.invalid-*")).read_bytes() == raw


def test_complete_cache_with_wrong_identity_is_not_silently_reused(tmp_path):
    cache = tmp_path / "judgment.json"
    atomic_write_json(cache, {"run_identity_sha256": "different", "verdicts": []})
    with pytest.raises(ValueError, match="identity mismatch"):
        cached_response(cache, {"identity_sha256": "fixture"}, "prompt")
    assert cache.exists()


def test_parser_and_validation_helpers_change_evaluator_fingerprint(tmp_path, monkeypatch):
    import app.services.evidence_contract as contract
    from shutil import copyfile
    for name in contract.EVALUATOR_FILES:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copyfile(contract.REPOSITORY / name, target)
    monkeypatch.setattr(contract, "REPOSITORY", tmp_path)
    for name in ("model_json_envelope.py", "judge_provenance.py", "diagnostic_coverage.py",
                 "judge_repeat_metrics.py", "scene_checkpoint.py"):
        old = contract.evaluator_fingerprint()[1]
        path = tmp_path / "app/services" / name
        path.write_text(path.read_text() + "\n# fingerprint probe\n")
        assert contract.evaluator_fingerprint()[1] != old


def test_effective_defaults_and_retry_budget_are_identity_bound():
    identity = build_identity({}, b"{}", "prompt", "code", {})
    config = identity["effective_config"]
    assert config["workers"] == 2 and config["max_attempts"] == 3
    assert config["navigation_scheme"] == "http" and config["initial_wait_ms"] == 400
    changed = build_identity({"max_attempts": 1}, b"{}", "prompt", "code", {})
    assert changed["identity_sha256"] != identity["identity_sha256"]
    with pytest.raises(ValueError, match="max_attempts"):
        build_identity({"max_attempts": 0}, b"{}", "prompt", "code", {})


def test_cancellation_after_response_keeps_wire_and_known_usage(tmp_path, monkeypatch):
    def cancel(_):
        raise KeyboardInterrupt()
    monkeypatch.setattr("app.services.deepseek_judge.parse_model_object", cancel)
    with pytest.raises(KeyboardInterrupt):
        call(tmp_path, monkeypatch, {"verdict": "PASS"})
    first = read_first_invocation(tmp_path)
    assert first["process"]["status"] == "cancelled"
    assert first["process"]["usage"] == {"total_tokens": 23}
    assert (tmp_path / "invocations" / first["invocation_id"] / "response-wire.bin").read_bytes()


def test_atomic_write_failure_preserves_previous_complete_cache(tmp_path, monkeypatch):
    path = tmp_path / "judgment.json"
    atomic_write_json(path, {"complete": "old"})
    original = path.read_bytes()
    def fail(*args, **kwargs):
        raise OSError("interrupted rename")
    monkeypatch.setattr("app.services.judge_provenance.os.replace", fail)
    with pytest.raises(OSError, match="interrupted rename"):
        atomic_write_json(path, {"complete": "new"})
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]
