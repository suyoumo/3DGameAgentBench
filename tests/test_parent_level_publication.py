"""Unit test: parent-level publication with stubbed model calls (no model cost).

Scenario: 3 parents; attempt 1 rejects p3 semantically and breaks p2's schema;
attempt 2 publishes p2. Expect a partial artifact with p1+p2 published and
p3 SEMANTIC_REJECTED, plus full-mount validation of the partial spec.
"""

import pytest

from app.services.rubric_decomposition import decompose_rubrics
from app.services.rubric_specification import validate_rubric_specification

CP = 1
PROMPT = "Build a small game. "
RUBRICS = [
    {"id": "p1", "text": "待命后开始：打开页面保持待命，按 Enter 后开始计时。", "weight": 1},
    {"id": "p2", "text": "前进加速：按住 W 速度从 0 逐渐增加，最高稳定在 30。", "weight": 1},
    {"id": "p3", "text": "转向：按 A/D 真实方向随车头改变，沿弯道可驾驶。", "weight": 1},
]
REQUEST = {"checkpoint": CP, "task_prompt": PROMPT, "rubrics": RUBRICS, "history": []}


def atom_for(parent_id, text, observable):
    quote = text[:6]
    return {
        "id": f"{parent_id}.a1", "requirement_id": f"{parent_id}.q1",
        "dimension": "LOGIC", "category": "MECHANICS",
        "template": {"property": "状态", "observable": observable, "numeric_mode": None,
                     "temporal_mode": None, "throughout": False},
        "role": "NEW", "role_reason": "本轮新增",
        "source_refs": [{"kind": "rubric", "checkpoint": CP, "criterion_id": parent_id,
                         "quote": quote, "purpose": "requirement", "supports": "该原子"}],
        "shared_execution_id": None,
        "contract": {"target": {"description": "游戏", "identity_rule": "全局单例"},
                     "conditions": ["页面已加载"], "input_or_trigger": "原生按键",
                     "expected": "行为符合原文", "evidence": [{"kind": "state", "requirement": "读取状态"}],
                     "observation": {"start": "加载后", "end": "按键后", "clock": None, "sampling": None},
                     "tolerance": {"value": None, "basis": "原文无容差"}, "cases": []},
        "open_questions": [],
    }


def row_for(parent):
    return {"criterion_id": parent["id"], "original_text": parent["text"], "weight": parent["weight"],
            "requirements": [{"id": f"{parent['id']}.q1", "source_quote": parent["text"][:6],
                              "observable": f"{parent['id']} 的被测属性"}],
            "atoms": [atom_for(parent["id"], parent["text"], f"{parent['id']} 的被测属性")],
            "unresolved": []}


def candidate(ids, break_p2=False):
    rows = [row_for(next(r for r in RUBRICS if r["id"] == i)) for i in ids]
    if break_p2 and "p2" in ids:
        rows[ids.index("p2")]["atoms"] = []       # schema-invalid: no atoms, no unresolved
        rows[ids.index("p2")]["unresolved"] = []
    return {"checkpoint": CP, "rubrics": rows}


def review(issues_map):
    by_id = {r["id"]: r for r in RUBRICS}
    return {"rubrics": [
        {"criterion_id": cid,
         "issues": ([{"kind": "WEAKENED_REQUIREMENT", "atom_ids": [],
                      "source_quote": by_id[cid]["text"][:6],
                      "explanation": "测试用拒绝", "counterexample": "反例"}] if n else [])}
        for cid, n in issues_map.items()]}


async def test_parent_level_publication(tmp_path):
    calls = []

    async def stub_model_call(work, prompt, name, harness_id, timeout, data_only=True):
        calls.append(name)
        if name in ("decomposition", "revision"):
            return candidate(["p1", "p2", "p3"], break_p2=len(calls) == 1)
        if len(calls) == 2:
            return review({"p1": 0, "p3": 1})
        return review({"p1": 0, "p2": 0, "p3": 1})

    artifact = await decompose_rubrics(REQUEST, tmp_path / "spec", harness_id="stub+harness",
                                       timeout=30, max_attempts=2, model_call=stub_model_call)
    published = [r["criterion_id"] for r in artifact["detailed_rubrics"]["rubrics"]]
    assert artifact["publication"] == "partial", artifact["publication"]
    assert published == ["p1", "p2"], published
    status = {p["criterion_id"]: p["status"] for p in artifact["parent_status"]}
    assert status == {"p1": "PUBLISHED", "p2": "PUBLISHED", "p3": "SEMANTIC_REJECTED"}, status
    criteria = [{"id": r["id"], "description": r["text"], "weight": r["weight"]} for r in RUBRICS]
    validate_rubric_specification(artifact, criteria, prompt=PROMPT)
    with pytest.raises(ValueError, match="original parent rubrics"):
        validate_rubric_specification(artifact, criteria[:1] + [criteria[2]], prompt=PROMPT)
