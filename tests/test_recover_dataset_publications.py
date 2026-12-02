import asyncio
import io
import json
from unittest.mock import patch

import pytest

import scripts.recover_dataset_publications as recovery
from scripts.recover_dataset_publications import read, recover_publication
from app.services import deepseek_judge
from app.services.rubric_specification import validate_rubric_specification
from app.services.judge_provenance import verify_invocation
from app.services.scene_harness import invoke_json
from app.services.scoring import JudgeUnmeasurable
from test_rubric_decomposition import response_data
from test_rubric_specification import specification


@pytest.fixture(autouse=True)
def offline_provider(monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "offline-test-only")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://offline.invalid/v1")
    monkeypatch.setenv("JUDGE_USE_CURL", "1")

    def forbidden(*args, **kwargs):
        raise AssertionError("Tests must never contact a provider")
    monkeypatch.setattr(deepseek_judge, "_curl_response", forbidden)
    monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen", forbidden)


def recorded(model):
    """Use the production transport/provenance writer with synthetic wire bytes."""
    async def wrapped(work, prompt, name, harness, timeout, *, data_only):
        value, failure = None, None
        try:
            value = await model(work, prompt, name, harness, timeout, data_only=data_only)
        except RuntimeError as error:
            failure = error

        def wire(*args):
            if failure is not None:
                raise deepseek_judge._TransportFailure(str(failure))
            return json.dumps({"model": harness.split("+", 1)[1], "usage": {},
                               "choices": [{"finish_reason": "stop",
                                            "message": {"content": json.dumps(value)}}]}).encode()
        with patch.object(deepseek_judge, "_curl_response", wire):
            return await invoke_json(work, prompt, name, harness, timeout, data_only=data_only)
    return wrapped


def setup_source(tmp_path, missing=4):
    original = specification()
    original["input"]["history"] = [
        {"checkpoint": 1, "task_prompt": "原始完整历史不得删改", "rubrics": []}]
    original["parent_status"] = [{"criterion_id": "r1", "status": "PUBLISHED", "attempt": 7}]
    for number in range(2, missing + 2):
        original["input"]["rubrics"].append({**original["input"]["rubrics"][0], "id": f"r{number}"})
        original["parent_status"].append({
            "criterion_id": f"r{number}", "status": "INFRA_FAILED", "reason": "old transport"})
    source = tmp_path / "frozen" / "source.json"
    source.parent.mkdir()
    source.write_text(json.dumps(original, ensure_ascii=False, indent=2))
    return source, tmp_path / "out", original


def row(cid):
    return json.loads(json.dumps(response_data()["rubrics"][0]).replace("r1", cid))


def clean_review(ids):
    return {"rubrics": [{"criterion_id": cid, "issues": []} for cid in ids]}


def rejection(cid):
    return {"criterion_id": cid, "issues": [{
        "kind": "WEAKENED_REQUIREMENT", "atom_ids": [f"{cid}.a1"],
        "source_quote": "发射1颗子弹", "explanation": "Incorrect count",
        "counterexample": "Zero bullets would satisfy this candidate."}]}


def clean_model(calls):
    async def model(work, prompt, name, harness, timeout, *, data_only):
        material = read(work / "request.json")
        calls.append((name, material))
        assert data_only and harness == "deepseek-api+step-5-preview"
        if name == "review":
            return clean_review([r["criterion_id"] for r in material["candidate"]["rubrics"]])
        return {"checkpoint": 2, "rubrics": [row(cid) for cid in material["pending_parent_ids"]]}
    return recorded(model)


def test_incremental_batches_full_context_exact_old_rows_and_honest_provenance(tmp_path):
    source, output, original = setup_source(tmp_path)
    before = source.read_bytes()
    calls = []
    result = asyncio.run(recover_publication(source, output, model_call=clean_model(calls)))
    assert [name for name, _ in calls] == ["decomposition", "review", "decomposition", "review"]
    generations = [data for name, data in calls if name == "decomposition"]
    assert [g["pending_parent_ids"] for g in generations] == [["r2", "r3", "r4"], ["r5"]]
    for _, material in calls:
        assert material["original_request"] == original["input"]
    assert set(generations[1]["reserved_atom_ids"]) == {"r1.a1", "r2.a1", "r3.a1", "r4.a1"}
    assert all(len(g["rubrics"]) <= 3 for g in generations)
    assert result["harness"] == "mixed/import" and result["publication"] == "full"
    for section in ("detailed_rubrics", "semantic_review"):
        assert result[section]["rubrics"][:1] == original[section]["rubrics"]
    assert result["parent_status"][0] == original["parent_status"][0]
    provenance = result["parent_provenance"]
    assert provenance[0]["source"]["harness"] == original["harness"]
    assert provenance[0]["origin"] == "imported_original_publication"
    assert all(p["origin"] == "independent_recovery" for p in provenance[1:])
    assert all(p["generation"]["harness"] == "deepseek-api+step-5-preview" for p in provenance[1:])
    assert all(p["generation"]["directory"] != p["independent_review"]["directory"] for p in provenance[1:])
    assert before == source.read_bytes() == (output / "original-specification.json").read_bytes()
    validate_rubric_specification(result)


def test_interrupted_review_resume_reuses_generation_and_completed_resume_is_noop(tmp_path):
    source, output, _ = setup_source(tmp_path, missing=1)
    names = []

    async def interrupted(work, prompt, name, *args, **kwargs):
        names.append(name)
        if name == "decomposition":
            return {"checkpoint": 2, "rubrics": [row("r2")]}
        if names.count("review") == 1:
            raise RuntimeError("Temporary review transport failure")
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(recover_publication(source, output, model_call=recorded(interrupted)))
    state = read(output / "state.json")
    assert state["batches"][0]["rounds"][0]["rows"]["r2"] == row("r2")
    resumed = []
    result = asyncio.run(recover_publication(source, output, resume=True, model_call=clean_model(resumed)))
    assert [name for name, _ in resumed] == ["review"]
    assert result["publication"] == "full"
    before = (output / "detailed_rubrics.json").read_bytes()
    resumed.clear()
    again = asyncio.run(recover_publication(source, output, resume=True, model_call=clean_model(resumed)))
    assert again == result and resumed == []
    assert (output / "detailed_rubrics.json").read_bytes() == before


def test_review_failure_never_publishes_or_regenerates_and_budget_survives_resume(tmp_path):
    source, output, original = setup_source(tmp_path, missing=1)
    calls = []

    async def model(work, prompt, name, *args, **kwargs):
        calls.append(name)
        if name == "review":
            raise RuntimeError("Review unavailable")
        return {"checkpoint": 2, "rubrics": [row("r2")]}

    result = asyncio.run(recover_publication(source, output, model_call=recorded(model)))
    assert calls == ["decomposition", "review", "review", "review"]
    assert result["detailed_rubrics"] == original["detailed_rubrics"]
    assert result["parent_status"][1]["candidate_retained"]
    calls.clear()
    asyncio.run(recover_publication(source, output, resume=True, model_call=recorded(model)))
    assert calls == []


def test_semantic_rejection_has_one_revision_only_and_keeps_clean_sibling(tmp_path):
    source, output, _ = setup_source(tmp_path, missing=2)
    calls = []

    async def model(work, prompt, name, *args, **kwargs):
        material = read(work / "request.json")
        calls.append(name)
        if name == "decomposition":
            return {"checkpoint": 2, "rubrics": [row("r2"), row("r3")]}
        if name == "revision":
            assert material["pending_parent_ids"] == ["r3"]
            assert "r2.a1" in material["reserved_atom_ids"]
            assert "r3.a1" not in material["reserved_atom_ids"]
            assert material["review_issues"] == [rejection("r3")]
            return {"checkpoint": 2, "rubrics": [row("r3")]}
        ids = [r["criterion_id"] for r in material["candidate"]["rubrics"]]
        return {"rubrics": [rejection(cid) if cid == "r3" else clean_review([cid])["rubrics"][0] for cid in ids]}

    result = asyncio.run(recover_publication(source, output, model_call=recorded(model)))
    assert calls == ["decomposition", "review", "revision", "review"]
    assert result["publication"] == "partial"
    assert [r["criterion_id"] for r in result["detailed_rubrics"]["rubrics"]] == ["r1", "r2"]
    assert result["parent_status"][2]["status"] == "SEMANTIC_REJECTED"


@pytest.mark.parametrize("bad_review", ["missing", "duplicate", "extra", "bad_quote"])
def test_invalid_reviews_cannot_publish_and_only_review_retries(tmp_path, bad_review):
    source, output, original = setup_source(tmp_path, missing=1)
    calls = []

    async def model(work, prompt, name, *args, **kwargs):
        calls.append(name)
        if name != "review":
            return {"checkpoint": 2, "rubrics": [row("r2")]}
        if bad_review == "missing":
            return {"rubrics": []}
        if bad_review == "duplicate":
            return clean_review(["r2", "r2"])
        if bad_review == "extra":
            return clean_review(["r1", "r2"])
        value = rejection("r2")
        value["issues"][0]["source_quote"] = "not in original"
        return {"rubrics": [value]}

    result = asyncio.run(recover_publication(source, output, model_call=recorded(model)))
    assert calls == ["decomposition", "review", "review", "review"]
    assert result["detailed_rubrics"] == original["detailed_rubrics"]
    assert result["parent_status"][1]["status"] == "REVIEW_INCOMPLETE"


def test_partial_candidate_and_review_retry_only_missing_ids(tmp_path):
    source, output, _ = setup_source(tmp_path, missing=3)
    calls = []

    async def model(work, prompt, name, *args, **kwargs):
        material = read(work / "request.json")
        calls.append((name, material))
        if name == "decomposition":
            ids = material["pending_parent_ids"]
            return {"checkpoint": 2, "rubrics": [row(ids[0])]}
        ids = [r["criterion_id"] for r in material["candidate"]["rubrics"]]
        return clean_review(ids[:1])

    result = asyncio.run(recover_publication(source, output, model_call=recorded(model)))
    assert result["publication"] == "full"
    assert [d["pending_parent_ids"] for n, d in calls if n == "decomposition"] == [
        ["r2", "r3", "r4"], ["r3", "r4"], ["r4"]]
    assert [[r["criterion_id"] for r in d["candidate"]["rubrics"]] for n, d in calls if n == "review"] == [
        ["r2", "r3", "r4"], ["r3", "r4"], ["r4"]]


@pytest.mark.parametrize("drift", ["source", "timeout", "batch_size", "endpoint", "tokens", "output", "provenance"])
def test_resume_rejects_identity_or_saved_output_changes_before_calls(tmp_path, monkeypatch, drift):
    source, output, _ = setup_source(tmp_path, missing=1)
    asyncio.run(recover_publication(source, output, prepare_only=True))
    kwargs = {}
    if drift == "source":
        source.write_text(source.read_text() + "\n")
    elif drift == "timeout":
        kwargs["timeout"] = 181
    elif drift == "batch_size":
        kwargs["batch_size"] = 2
    elif drift == "endpoint":
        monkeypatch.setenv("JUDGE_BASE_URL", "https://different.invalid/v1")
    elif drift == "tokens":
        monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "1234")
    elif drift == "provenance":
        kwargs["source_provenance"] = {"changed": True}
    else:
        (output / "original-request.json").write_text("{}")
    calls = []
    with pytest.raises(ValueError, match="changed"):
        asyncio.run(recover_publication(source, output, resume=True, model_call=clean_model(calls), **kwargs))
    assert calls == []


def test_output_requires_explicit_resume_and_prepare_only_calls_nothing(tmp_path):
    source, output, _ = setup_source(tmp_path, missing=1)
    calls = []
    asyncio.run(recover_publication(source, output, prepare_only=True, model_call=clean_model(calls)))
    assert calls == []
    with pytest.raises(ValueError, match="--resume"):
        asyncio.run(recover_publication(source, output, model_call=clean_model(calls)))
    result = asyncio.run(recover_publication(source, output, resume=True, model_call=clean_model(calls)))
    assert result["publication"] == "full"


def test_api_invocation_receipt_is_retained_in_parent_provenance(tmp_path):
    source, output, _ = setup_source(tmp_path, missing=1)

    async def model(work, prompt, name, *args, **kwargs):
        value = clean_review(["r2"]) if name == "review" else {"checkpoint": 2, "rubrics": [row("r2")]}
        return value

    result = asyncio.run(recover_publication(source, output, model_call=recorded(model)))
    recovered = result["parent_provenance"][1]
    for phase in ("generation", "independent_review"):
        origin = recovered[phase]
        checked = verify_invocation(output / origin["directory"] / origin["invocation"])
        assert checked["process"]["model"] == "step-5-preview"
    assert recovered["generation"]["directory"] != recovered["independent_review"]["directory"]
    assert "status" not in recovered["generation"]


@pytest.mark.parametrize("bad_id", ["r1.a1", "r2.a1", "some_other_checkpoint.a1"])
def test_reserved_and_cross_parent_atom_ids_are_rejected_without_replacing_published_rows(tmp_path, bad_id):
    source, output, _ = setup_source(tmp_path, missing=2)
    calls = []

    async def model(work, prompt, name, *args, **kwargs):
        material = read(work / "request.json")
        calls.append(name)
        if name == "review":
            return clean_review([r["criterion_id"] for r in material["candidate"]["rubrics"]])
        cid = material["pending_parent_ids"][0]
        candidate = row(cid)
        if cid == "r3":
            assert {"r1.a1", "r2.a1"} <= set(material["reserved_atom_ids"])
            candidate["atoms"][0]["id"] = bad_id
        return {"checkpoint": 2, "rubrics": [candidate]}

    result = asyncio.run(recover_publication(source, output, batch_size=1, model_call=recorded(model)))
    assert [r["criterion_id"] for r in result["detailed_rubrics"]["rubrics"]] == ["r1", "r2"]
    assert result["parent_status"][2]["status"] == "SCHEMA_INVALID"
    assert calls == ["decomposition", "review", "decomposition", "decomposition", "decomposition"]


@pytest.mark.parametrize("phase", ["decomposition", "review"])
def test_completed_wire_before_wrapper_response_is_verified_and_reused(tmp_path, phase):
    source, output, _ = setup_source(tmp_path, missing=1)
    calls = []
    model = clean_model(calls)

    async def interrupted(work, prompt, name, *args, **kwargs):
        response = await model(work, prompt, name, *args, **kwargs)
        if name == phase:
            assert not (work / "response.json").exists()
            raise asyncio.CancelledError()
        return response

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(recover_publication(source, output, model_call=interrupted))
    resumed = []
    artifact = asyncio.run(recover_publication(source, output, resume=True, model_call=clean_model(resumed)))
    assert [name for name, _ in resumed] == (["review"] if phase == "decomposition" else [])
    assert artifact["publication"] == "full"
    origin_key = "generation" if phase == "decomposition" else "independent_review"
    origin = artifact["parent_provenance"][1][origin_key]
    assert verify_invocation(output / origin["directory"] / origin["invocation"])["parsed"]


@pytest.mark.parametrize("timing", ["before_replace", "after_replace"])
def test_publish_interruption_rebuilds_from_state_without_model_calls(tmp_path, monkeypatch, timing):
    source, output, _ = setup_source(tmp_path, missing=1)
    original_save = recovery.save
    crashed = False

    def interrupted_save(path, value):
        nonlocal crashed
        trigger = path.name == "detailed_rubrics.json" and value["publication"] == "full" and not crashed
        if trigger and timing == "before_replace":
            crashed = True
            raise asyncio.CancelledError()
        original_save(path, value)
        if trigger:
            crashed = True
            raise asyncio.CancelledError()

    monkeypatch.setattr(recovery, "save", interrupted_save)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(recover_publication(source, output, model_call=clean_model([])))
    monkeypatch.setattr(recovery, "save", original_save)
    calls = []
    result = asyncio.run(recover_publication(source, output, resume=True, model_call=clean_model(calls)))
    assert result["publication"] == "full" and calls == []
    assert read(output / "detailed_rubrics.json") == result


def test_unsent_fatal_stop_preserves_budget_candidates_and_unstarted_batches(tmp_path):
    source, output, _ = setup_source(tmp_path, missing=4)
    calls = []
    model = clean_model(calls)

    async def stopped(work, prompt, name, *args, **kwargs):
        if name == "review":
            raise JudgeUnmeasurable("auth", "Queue stopped before dispatch")
        return await model(work, prompt, name, *args, **kwargs)

    with pytest.raises(RuntimeError, match="paused"):
        asyncio.run(recover_publication(source, output, model_call=stopped))
    state = read(output / "state.json")
    first = state["batches"][0]["rounds"][0]
    assert not state["finished"]
    assert len(first["rows"]) == 3
    assert not any(r["budget_consumed"] for r in first["review"])
    assert state["batches"][1]["rounds"][0]["generation"] == []
    resumed = []
    result = asyncio.run(recover_publication(source, output, resume=True, model_call=clean_model(resumed)))
    assert result["publication"] == "full"
    assert [name for name, _ in resumed] == ["review", "decomposition", "review"]


def test_corrupt_completed_wire_cannot_be_replaced_by_a_new_call(tmp_path):
    source, output, _ = setup_source(tmp_path, missing=1)
    model = clean_model([])

    async def interrupted(work, prompt, name, *args, **kwargs):
        await model(work, prompt, name, *args, **kwargs)
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(recover_publication(source, output, model_call=interrupted))
    wire = next(output.rglob("response-wire.bin"))
    wire.write_bytes(wire.read_bytes() + b" ")
    calls = []
    with pytest.raises(ValueError, match="changed|hash mismatch"):
        asyncio.run(recover_publication(source, output, resume=True, model_call=clean_model(calls)))
    assert calls == []


def test_missing_credential_before_transport_does_not_consume_budget(tmp_path, monkeypatch):
    source, output, _ = setup_source(tmp_path, missing=1)
    monkeypatch.delenv("JUDGE_API_KEY")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="paused"):
        asyncio.run(recover_publication(source, output))
    state = read(output / "state.json")
    attempts = state["batches"][0]["rounds"][0]["generation"]
    assert len(attempts) == 1 and not attempts[0]["budget_consumed"]
    assert attempts[0]["status"] == "NOT_SENT"
    assert not list(output.rglob("process.json")) and not state["finished"]
    monkeypatch.setenv("JUDGE_API_KEY", "offline-test-only")
    calls = []
    result = asyncio.run(recover_publication(source, output, resume=True, model_call=clean_model(calls)))
    assert result["publication"] == "full" and len(calls) == 2
    attempts = read(output / "state.json")["batches"][0]["rounds"][0]["generation"]
    assert len(attempts) == 2 and sum(a["budget_consumed"] for a in attempts) == 1


def test_sent_quota_error_consumes_one_attempt_then_pauses_remaining_batches(tmp_path, monkeypatch):
    source, output, _ = setup_source(tmp_path, missing=4)
    sent = []

    def quota(url, *args):
        sent.append(url)
        raise deepseek_judge.urllib.error.HTTPError(
            url, 402, "Payment required", {}, io.BytesIO(b'{"error":"quota exhausted"}'))

    monkeypatch.setattr(deepseek_judge, "_curl_response", quota)
    with pytest.raises(RuntimeError, match="paused"):
        asyncio.run(recover_publication(source, output))
    state = read(output / "state.json")
    attempts = state["batches"][0]["rounds"][0]["generation"]
    assert len(sent) == 1 and len(attempts) == 1 and attempts[0]["budget_consumed"]
    assert state["batches"][1]["rounds"][0]["generation"] == [] and not state["finished"]
    assert state["parent_status"]["r2"]["status"] == "INFRA_FAILED"
    calls = []
    result = asyncio.run(recover_publication(source, output, resume=True, model_call=clean_model(calls)))
    assert result["publication"] == "full" and len(calls) == 4


def test_finished_state_rebuilds_missing_publication_without_calls(tmp_path):
    source, output, _ = setup_source(tmp_path, missing=1)
    expected = asyncio.run(recover_publication(source, output, model_call=clean_model([])))
    assert read(output / "state.json")["finished"]
    (output / "detailed_rubrics.json").unlink()
    calls = []
    actual = asyncio.run(recover_publication(source, output, resume=True, model_call=clean_model(calls)))
    assert actual == expected and not calls
    assert read(output / "detailed_rubrics.json") == expected


def controlled_wire(calls, respond):
    """Exercise real receipt writing with offline provider envelopes and stop reasons."""
    async def model(work, prompt, name, harness, timeout, *, data_only):
        material = read(work / "request.json")
        budget = deepseek_judge.generation_request_parameters(harness.split("+", 1)[1])["max_tokens"]
        calls.append((name, budget))
        default = (clean_review(material["review_parent_ids"]) if name == "review" else
                   {"checkpoint": 2, "rubrics": [row(cid) for cid in material["pending_parent_ids"]]})

        def wire(*args):
            finish, answer = respond(name, budget, len(calls), default)
            if deepseek_judge.api_protocol() == "anthropic":
                value = {"model": harness.split("+", 1)[1], "usage": {}, "stop_reason": finish,
                         "type": "message", "role": "assistant",
                         "content": [{"type": "text", "text": answer}]}
            else:
                value = {"model": harness.split("+", 1)[1], "usage": {},
                         "choices": [{"finish_reason": finish, "message": {"content": answer}}]}
            return json.dumps(value).encode()

        with patch.object(deepseek_judge, "_curl_response", wire):
            return await invoke_json(work, prompt, name, harness, timeout, data_only=data_only)
    return model


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
@pytest.mark.parametrize("phase", ["decomposition", "review"])
def test_verified_32k_truncation_uses_remaining_attempt_at_64k(tmp_path, monkeypatch, protocol, phase):
    source, output, original = setup_source(tmp_path, missing=1)
    monkeypatch.setenv("JUDGE_API_PROTOCOL", protocol)
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32768")
    calls = []
    stops = ("max_tokens", "end_turn") if protocol == "anthropic" else ("length", "stop")

    def respond(name, budget, number, default):
        return (stops[0], '{"rubrics":[') if name == phase and budget == 32768 else (
            stops[1], json.dumps(default))

    result = asyncio.run(recover_publication(
        source, output, max_transport_attempts=2, model_call=controlled_wire(calls, respond)))
    # step-5-preview has a measured endpoint ceiling of 64,000 tokens (OUTPUT_TOKEN_CEILINGS).
    upgraded = deepseek_judge.output_budget_for("step-5-preview", 65536)
    assert calls == ([("decomposition", 32768), ("decomposition", upgraded), ("review", 32768)]
                     if phase == "decomposition" else
                     [("decomposition", 32768), ("review", 32768), ("review", upgraded)])
    state = read(output / "state.json")
    attempts = state["batches"][0]["rounds"][0]["generation" if phase == "decomposition" else "review"]
    assert state["identity"]["max_output_tokens_ceiling"] == upgraded
    assert sum(a["budget_consumed"] for a in attempts) == 2
    failed = verify_invocation(output / attempts[0]["directory"] / attempts[0]["invocation"],
                               require_completed=False)["process"]
    assert attempts[1]["output_budget_upgrade_from"] == {
        "directory": attempts[0]["directory"], "response_sha256": failed["response_sha256"]}
    accepted = verify_invocation(output / attempts[1]["directory"] / attempts[1]["invocation"])
    assert accepted["process"]["max_output_tokens"] == upgraded
    assert result["publication"] == "full"
    for section in ("detailed_rubrics", "semantic_review"):
        assert result[section]["rubrics"][:1] == original[section]["rubrics"]
    assert deepseek_judge.generation_request_parameters("step-5-preview")["max_tokens"] == 32768


@pytest.mark.parametrize("failure", ["timeout", "malformed_json", "schema_invalid"])
def test_nontruncation_failures_do_not_upgrade_tokens(tmp_path, monkeypatch, failure):
    source, output, _ = setup_source(tmp_path, missing=1)
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32768")
    calls = []

    def respond(name, budget, number, default):
        if number == 1:
            if failure == "timeout":
                raise deepseek_judge._TransportFailure("service: timeout")
            return "stop", "not JSON" if failure == "malformed_json" else '{"checkpoint":2,"rubrics":[]}'
        return "stop", json.dumps(default)

    result = asyncio.run(recover_publication(
        source, output, max_transport_attempts=2, model_call=controlled_wire(calls, respond)))
    assert result["publication"] == "full"
    assert calls == [("decomposition", 32768), ("decomposition", 32768), ("review", 32768)]
    attempts = read(output / "state.json")["batches"][0]["rounds"][0]["generation"]
    assert all(a["output_budget_upgrade_from"] is None for a in attempts)


def test_64k_truncation_stops_without_refilling_attempts_or_finished_resume(tmp_path, monkeypatch):
    source, output, original = setup_source(tmp_path, missing=1)
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32768")
    calls = []
    model = controlled_wire(calls, lambda *_: ("length", '{"rubrics":['))
    upgraded = deepseek_judge.output_budget_for("step-5-preview", 65536)
    result = asyncio.run(recover_publication(source, output, max_transport_attempts=3, model_call=model))
    assert calls == [("decomposition", 32768), ("decomposition", upgraded)]
    assert result["detailed_rubrics"] == original["detailed_rubrics"]
    before = (output / "state.json").read_bytes()
    calls.clear()
    again = asyncio.run(recover_publication(
        source, output, max_transport_attempts=3, model_call=model, resume=True))
    assert again == result and not calls
    assert (output / "state.json").read_bytes() == before


def test_last_lifetime_attempt_truncation_does_not_grant_an_extra_64k_call(tmp_path, monkeypatch):
    source, output, _ = setup_source(tmp_path, missing=1)
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32768")
    calls = []

    def respond(name, budget, number, default):
        if number == 1:
            raise deepseek_judge._TransportFailure("service: timeout")
        return "length", '{"rubrics":['

    model = controlled_wire(calls, respond)
    asyncio.run(recover_publication(source, output, max_transport_attempts=2, model_call=model))
    assert calls == [("decomposition", 32768), ("decomposition", 32768)]
    state = read(output / "state.json")
    assert state["finished"]
    assert sum(a["budget_consumed"] for a in state["batches"][0]["rounds"][0]["generation"]) == 2
    calls.clear()
    asyncio.run(recover_publication(source, output, max_transport_attempts=2, model_call=model, resume=True))
    assert not calls


def test_interrupted_truncation_wire_resumes_at_verified_budget_without_replaying_32k(tmp_path, monkeypatch):
    source, output, _ = setup_source(tmp_path, missing=1)
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32768")
    calls = []
    model = controlled_wire(calls, lambda name, budget, n, default:
                            ("length", '{"rubrics":[') if budget == 32768 and name == "decomposition"
                            else ("stop", json.dumps(default)))

    async def interrupted(*args, **kwargs):
        try:
            return await model(*args, **kwargs)
        except JudgeUnmeasurable as error:
            raise asyncio.CancelledError() from error

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(recover_publication(source, output, model_call=interrupted))
    result = asyncio.run(recover_publication(source, output, model_call=model, resume=True))
    upgraded = deepseek_judge.output_budget_for("step-5-preview", 65536)
    assert result["publication"] == "full"
    assert calls == [("decomposition", 32768), ("decomposition", upgraded), ("review", 32768)]


def test_review_scope_feedback_retains_full_context_and_rejects_other_parents(tmp_path):
    source, output, original = setup_source(tmp_path, missing=1)
    review_calls = []

    async def model(work, prompt, name, *args, **kwargs):
        material = read(work / "request.json")
        assert material["original_request"] == original["input"]
        if name != "review":
            assert "kind=task_prompt 时 criterion_id 必须为 null" in prompt
            return {"checkpoint": 2, "rubrics": [row("r2")]}
        review_calls.append(material)
        assert material["review_parent_ids"] == ["r2"]
        assert "不得输出其他父项" in prompt
        if len(review_calls) == 1:
            return clean_review(["r1", "r2"])
        assert "only this independent call" in material["validation_feedback"]["r2"]["reason"]
        return clean_review(["r2"])

    result = asyncio.run(recover_publication(source, output, model_call=recorded(model)))
    assert len(review_calls) == 2 and result["publication"] == "full"
    assert result["detailed_rubrics"]["rubrics"][0] == original["detailed_rubrics"]["rubrics"][0]
    assert result["semantic_review"]["rubrics"][0] == original["semantic_review"]["rubrics"][0]


def test_output_ceiling_is_frozen_and_cannot_expand_on_resume(tmp_path, monkeypatch):
    source, output, _ = setup_source(tmp_path, missing=1)
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32768")
    asyncio.run(recover_publication(source, output, prepare_only=True, max_output_tokens_ceiling=32768))
    with pytest.raises(ValueError, match="identity"):
        asyncio.run(recover_publication(source, output, resume=True, max_output_tokens_ceiling=65536))
    with pytest.raises(ValueError, match="ceiling"):
        asyncio.run(recover_publication(source, tmp_path / "bad", max_output_tokens_ceiling=131072))


@pytest.mark.parametrize("defect", ["task_prompt_rubric_id", "observable_mismatch", "state_temporal_role"])
def test_schema_guidance_does_not_silently_rewrite_invalid_contracts(tmp_path, defect):
    source, output, original = setup_source(tmp_path, missing=1)

    async def model(work, prompt, name, *args, **kwargs):
        assert name == "decomposition"
        candidate = row("r2")
        atom = candidate["atoms"][0]
        if defect == "task_prompt_rubric_id":
            atom["source_refs"].append({
                "kind": "task_prompt", "checkpoint": 2, "criterion_id": "r2",
                "quote": original["input"]["task_prompt"], "purpose": "definition", "supports": "context"})
        elif defect == "observable_mismatch":
            atom["template"]["observable"] = "different from the requirement ledger"
        else:
            atom["contract"]["evidence"][0].update(kind="state", temporal_role="context")
        return {"checkpoint": 2, "rubrics": [candidate]}

    result = asyncio.run(recover_publication(
        source, output, max_transport_attempts=1, model_call=recorded(model)))
    assert result["parent_status"][1]["status"] == "SCHEMA_INVALID"
    assert result["detailed_rubrics"] == original["detailed_rubrics"]
    assert result["semantic_review"] == original["semantic_review"]
