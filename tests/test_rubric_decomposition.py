import asyncio
import copy
import json
from pathlib import Path

import pytest

from app.services.rubric_decomposition import (
    DecompositionRequest, DetailedRubrics, InvalidDecomposition, decompose_rubrics,
)


def request_data():
    return {"checkpoint": 2, "task_prompt": "本轮新增：左键发射1颗子弹。",
            "rubrics": [{"id": "r1", "text": "左键发射1颗子弹。", "weight": 3}],
            "history": []}


def response_data():
    return {"checkpoint": 2, "rubrics": [{
        "criterion_id": "r1", "original_text": "左键发射1颗子弹。", "weight": 3,
        "requirements": [{"id": "r1.q1", "source_quote": "发射1颗子弹", "observable": "主子弹生成数量"}],
        "unresolved": [], "atoms": [{
            "id": "r1.a1", "requirement_id": "r1.q1", "dimension": "LOGIC", "category": "MECHANICS",
            "template": {"property": "生成数量", "observable": "主子弹生成数量", "numeric_mode": "absolute", "temporal_mode": None, "throughout": False},
            "role": "NEW", "role_reason": "题目明确本轮新增。",
            "source_refs": [
                {"kind": "rubric", "checkpoint": 2, "criterion_id": "r1", "quote": "左键发射1颗子弹", "purpose": "requirement", "supports": "主子弹生成数量为1"},
                {"kind": "task_prompt", "checkpoint": 2, "criterion_id": None, "quote": "本轮新增", "purpose": "role_context", "supports": "NEW角色"}],
            "shared_execution_id": "shot", "open_questions": ["响应观察期限未提供。"],
            "contract": {
                "target": {"description": "本次左键发射的主子弹", "identity_rule": "按此次输入的生成事件关联主子弹对象。"},
                "conditions": ["玩家存活、武器就绪、弹药足够"], "input_or_trigger": "通过原生入口点击左键一次",
                "expected": "本次生成主子弹数量为1。",
                "evidence": [{"kind": "event", "requirement": "输入与对应的子弹生成事件"}],
                "observation": {"start": "左键输入送达", "end": "本次生成事件结束；无事件的时限待绑定", "clock": None, "sampling": None},
                "tolerance": {"value": "0颗", "basis": "原文指定精确数量1"}, "cases": []},
        }]}]}


def review_data():
    return {"rubrics": [{"criterion_id": "r1", "issues": []}]}


def test_llm_output_preserved_and_only_request_data_supplied(tmp_path):
    raw = response_data()
    calls = []

    async def model(work, prompt, name, harness, timeout, *, data_only):
        assert data_only and harness == "custom-model"
        assert not (work / "source").exists()
        payload = json.loads((work / "request.json").read_text(encoding="utf-8"))
        calls.append(name)
        if name == "review":
            assert set(payload) == {"original_request", "candidate"}
            assert payload["original_request"] == request_data()
            assert payload["candidate"] == raw
            return review_data()
        assert set(payload) == {"checkpoint", "task_prompt", "rubrics", "history", "validation_feedback"}
        assert payload["rubrics"][0]["text"] == request_data()["rubrics"][0]["text"]
        return copy.deepcopy(raw)

    artifact = asyncio.run(decompose_rubrics(request_data(), tmp_path / "out", model_call=model, harness_id="custom-model"))
    assert artifact["detailed_rubrics"] == raw
    assert artifact["status"] == "SPECIFICATION_ONLY"
    assert calls == ["decomposition", "review"]
    assert artifact["semantic_review"] == review_data()
    assert artifact["version"] == "2.0.0"
    assert json.loads((tmp_path / "out/detailed_rubrics.json").read_text(encoding="utf-8")) == artifact
    with pytest.raises(FileExistsError):
        asyncio.run(decompose_rubrics(request_data(), tmp_path / "out", model_call=model))
    assert calls == ["decomposition", "review"]


@pytest.mark.parametrize("failure", ["api", "schema", "weight", "parent", "source", "judgment", "script"])
def test_invalid_attempt_is_regenerated_not_fixed_or_published(tmp_path, failure):
    calls = []

    async def model(work, *args, **kwargs):
        if work.name == "review":
            return review_data()
        calls.append(work.name)
        assert not (tmp_path / "out/detailed_rubrics.json").exists()
        response = response_data()
        if len(calls) == 1:
            if failure == "api":
                raise RuntimeError("temporary model failure")
            if failure == "schema":
                return {"wrong": True}
            row = response["rubrics"][0]
            if failure == "weight":
                row["weight"] = 1
            elif failure == "parent":
                row["criterion_id"] = "invented"
            elif failure == "source":
                row["atoms"][0]["source_refs"][0]["quote"] = "发射20颗子弹"
            elif failure == "judgment":
                row["atoms"][0]["verdict"] = "true"
            elif failure == "script":
                row["atoms"][0]["contract"]["prepare_js"] = "hp=100"
        else:
            payload = json.loads((work / "request.json").read_text(encoding="utf-8"))
            assert payload["validation_feedback"]
        return response

    artifact = asyncio.run(decompose_rubrics(request_data(), tmp_path / "out", model_call=model))
    assert artifact["attempt"] == 2 and artifact["detailed_rubrics"] == response_data()
    assert (tmp_path / "out/attempt-01/invalid.json").exists()
    assert calls == ["attempt-01", "attempt-02"]


def test_exhausted_attempts_produce_no_specification(tmp_path):
    async def model(*args, **kwargs):
        return {"error": "not a decomposition"}

    with pytest.raises(InvalidDecomposition, match="no specification published"):
        asyncio.run(decompose_rubrics(request_data(), tmp_path / "out", model_call=model))
    assert len(list((tmp_path / "out").glob("*/invalid.json"))) == 2
    assert not (tmp_path / "out/detailed_rubrics.json").exists()


def test_incomplete_source_is_preserved_without_inventing_an_atom(tmp_path):
    request = request_data()
    request["rubrics"].append({"id": "r2", "text": "效果应当更协调", "weight": None})
    result = response_data()
    result["rubrics"].append({"criterion_id": "r2", "original_text": "效果应当更协调", "weight": None,
                              "requirements": [], "atoms": [], "unresolved": [{"source_quote": "更协调", "reason": "未提供判断锚点"}]})
    validated = DetailedRubrics.model_validate(result).validate_against(DecompositionRequest.model_validate(request))
    assert validated.rubrics[1].atoms == [] and validated.rubrics[1].weight is None


def test_visual_evidence_and_unknown_role_cannot_be_silently_omitted():
    response = response_data()
    atom = response["rubrics"][0]["atoms"][0]
    atom["dimension"] = "VISUAL"
    with pytest.raises(ValueError, match="rendered"):
        DetailedRubrics.model_validate(response)
    atom["contract"]["evidence"] = [{"kind": "video", "requirement": "实际渲染过程"}]
    atom["role"] = None
    atom["open_questions"] = []
    with pytest.raises(ValueError, match="unknown role"):
        DetailedRubrics.model_validate(response)


def test_exact_coverage_duplicate_ids_and_historical_references():
    request = request_data()
    request["history"] = [{"checkpoint": 1, "task_prompt": "左键发射1颗子弹。", "rubrics": []}]
    parsed = DecompositionRequest.model_validate(request)
    result = response_data()
    atom = result["rubrics"][0]["atoms"][0]
    atom["source_refs"].append({"kind": "task_prompt", "checkpoint": 1, "criterion_id": None, "quote": "1颗子弹", "purpose": "definition", "supports": "数量定义"})
    DetailedRubrics.model_validate(result).validate_against(parsed)
    atom["source_refs"][-1]["checkpoint"] = 9
    with pytest.raises(ValueError, match="unsupplied checkpoint"):
        DetailedRubrics.model_validate(result).validate_against(parsed)
    atom["source_refs"].pop()
    duplicate = copy.deepcopy(atom)
    duplicate["requirement_id"] = "r1.q2"
    result["rubrics"][0]["requirements"].append({"id": "r1.q2", "source_quote": "发射1颗子弹", "observable": "主子弹生成数量"})
    result["rubrics"][0]["atoms"].append(duplicate)
    with pytest.raises(ValueError, match="duplicate atom"):
        DetailedRubrics.model_validate(result).validate_against(parsed)
    result["rubrics"].append(copy.deepcopy(result["rubrics"][0]))
    with pytest.raises(ValueError, match="exactly once"):
        DetailedRubrics.model_validate(result).validate_against(parsed)


@pytest.mark.parametrize("change", ["duplicate_rubric", "duplicate_cp", "future_cp", "game_source"])
def test_request_rejects_ambiguous_identity_and_game_input(change):
    request = request_data()
    if change == "duplicate_rubric":
        request["rubrics"] *= 2
    elif change == "duplicate_cp":
        request["history"] = [{"checkpoint": 1}, {"checkpoint": 1}]
    elif change == "future_cp":
        request["history"] = [{"checkpoint": 3}]
    else:
        request["game_source"] = "index.html"
    with pytest.raises(ValueError):
        DecompositionRequest.model_validate(request)


def test_shared_transport_data_only_excludes_game_and_runtime(tmp_path, monkeypatch):
    from app.services.scene_harness import invoke_json, write_json

    write_json(tmp_path / "request.json", request_data())
    write_json(tmp_path / "schema.json", DetailedRubrics.model_json_schema())
    write_json(tmp_path / "plan.json", {"must_not_send": True})
    write_json(tmp_path / "runtime.json", {"must_not_send": True})

    def no_source(*args):
        pytest.fail("text decomposition must not inspect game source")

    async def launch(*args, **kwargs):
        assert "--sandbox" in args and "read-only" in args and "--ephemeral" in args
        assert "--image" not in args
        output = Path(args[args.index("--output-last-message") + 1])

        class Process:
            returncode = 0
            pid = 4242

            async def communicate(self, data):
                material = json.loads('{"request.json":' + data.decode().split('{"request.json":', 1)[1])
                assert set(material) == {"request.json", "schema.json"}
                write_json(output, response_data())
                return b"", b""

        return Process()

    monkeypatch.setattr("app.services.scene_harness.source_bundle", no_source)
    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    actual = asyncio.run(invoke_json(tmp_path, "Decompose.", "decomposition", "codex+gpt-5.6-sol", 10, data_only=True))
    assert actual == response_data()


@pytest.mark.parametrize("kind", ["MERGED_PROPERTIES", "ADDED_REQUIREMENT", "OMITTED_REQUIREMENT",
                                 "WEAKENED_REQUIREMENT", "STRENGTHENED_REQUIREMENT"])
def test_semantic_rejection_returns_original_candidate_to_llm(tmp_path, kind):
    calls = []
    first = response_data()
    first["rubrics"][0]["atoms"][0]["contract"]["expected"] = "发射1颗或2颗子弹。"

    async def model(work, prompt, name, *args, **kwargs):
        calls.append(name)
        payload = json.loads((work / "request.json").read_text(encoding="utf-8"))
        attempt = work.parent.name if name == "review" else work.name
        if name == "review":
            assert payload["original_request"] == request_data()
            if attempt == "attempt-01":
                assert payload["candidate"] == first
                return {"rubrics": [{"criterion_id": "r1", "issues": [{
                    "kind": kind, "atom_ids": ["r1.a1"], "source_quote": "发射1颗子弹",
                    "explanation": "fixture rejection", "counterexample": "2颗通过候选但不满足原文"}]}]}
            return review_data()
        if attempt == "attempt-01":
            return copy.deepcopy(first)
        assert not (tmp_path / "out/detailed_rubrics.json").exists()
        # 修订环：被拒候选 + 复核意见进入定向修订（原 validation_feedback 通道已由
        # REVISE_PROMPT 显式使用，见 probe 分支论证）。
        assert payload["original_request"] == request_data()
        assert payload["candidate"] == first
        assert payload["review_issues"][0]["issues"][0]["kind"] == kind
        return response_data()

    artifact = asyncio.run(decompose_rubrics(request_data(), tmp_path / "out", model_call=model))
    assert artifact["attempt"] == 2 and artifact["publication"] == "full"
    assert artifact["detailed_rubrics"] == response_data()
    assert calls == ["decomposition", "review", "revision", "review"]
    saved = json.loads((tmp_path / "out/attempt-01/response.json").read_text(encoding="utf-8"))
    assert saved == first


@pytest.mark.parametrize("failure", ["api", "schema", "coverage", "quote", "unknown_atom", "rejected"])
def test_invalid_or_rejected_review_never_publishes(tmp_path, failure):
    async def model(work, prompt, name, *args, **kwargs):
        if name == "decomposition":
            return response_data()
        if failure == "api":
            raise RuntimeError("review model unavailable")
        if failure == "schema":
            return {"approved": True}
        if failure == "coverage":
            return {"rubrics": []}
        return {"rubrics": [{"criterion_id": "r1", "issues": [{
            "kind": "WEAKENED_REQUIREMENT", "atom_ids": ["unknown" if failure == "unknown_atom" else "r1.a1"],
            "source_quote": "invented quote" if failure == "quote" else "发射1颗子弹",
            "explanation": "fixture", "counterexample": "fixture"}]}]}

    with pytest.raises(InvalidDecomposition):
        asyncio.run(decompose_rubrics(request_data(), tmp_path / "out", model_call=model))
    assert not (tmp_path / "out/detailed_rubrics.json").exists()
    assert len(list((tmp_path / "out").glob("attempt-*/invalid.json"))) == 2


@pytest.mark.parametrize("change", ["ledger_quote", "missing_mapping", "duplicate_requirement",
                                  "observable", "context_requirement", "no_parent_requirement"])
def test_ledger_and_source_purpose_integrity(change):
    result = response_data()
    row = result["rubrics"][0]
    atom = row["atoms"][0]
    if change == "ledger_quote":
        row["requirements"][0]["source_quote"] = "invented"
    elif change == "missing_mapping":
        atom["requirement_id"] = "unknown"
    elif change == "duplicate_requirement":
        row["requirements"] *= 2
    elif change == "observable":
        atom["template"]["observable"] = "another property"
    elif change == "context_requirement":
        atom["source_refs"][1]["purpose"] = "requirement"
    else:
        atom["source_refs"][0]["purpose"] = "definition"
    with pytest.raises(ValueError):
        DetailedRubrics.model_validate(result).validate_against(DecompositionRequest.model_validate(request_data()))
