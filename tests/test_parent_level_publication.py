#!/usr/bin/env python3
"""Unit test: parent-level publication with stubbed model calls (no model cost).

Scenario: 3 parents; attempt 1 rejects p3 semantically and breaks p2's schema;
attempt 2 publishes p2. Expect a partial artifact with p1+p2 published and
p3 SEMANTIC_REJECTED, plus full-mount validation of the partial spec.
"""
import asyncio
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_decomposition import decompose_rubrics
from app.services.rubric_specification import validate_rubric_specification, specification_hash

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


CALLS = {"n": 0}


async def stub_model_call(work, prompt, name, harness_id, timeout, data_only=True):
    CALLS["n"] += 1
    out = work / f"{name}.json"
    if name in ("decomposition", "revision"):
        if CALLS["n"] == 1:
            out.write_text(json.dumps(candidate(["p1", "p2", "p3"], break_p2=True),
                                      ensure_ascii=False), encoding="utf-8")
        else:
            out.write_text(json.dumps(candidate(["p1", "p2", "p3"]), ensure_ascii=False),
                           encoding="utf-8")
        return json.loads(out.read_text(encoding="utf-8"))
    # review
    if CALLS["n"] == 2:
        return review({"p1": 0, "p3": 1})          # p2 缺行（本身 schema 失败）
    return review({"p1": 0, "p2": 0, "p3": 1})     # p3 仍拒


async def main():
    tmp = Path(tempfile.mkdtemp()) / "spec"
    artifact = await decompose_rubrics(REQUEST, tmp, harness_id="stub+harness",
                                       timeout=30, max_attempts=2, model_call=stub_model_call)
    published = [r["criterion_id"] for r in artifact["detailed_rubrics"]["rubrics"]]
    assert artifact["publication"] == "partial", artifact["publication"]
    assert published == ["p1", "p2"], published
    status = {p["criterion_id"]: p["status"] for p in artifact["parent_status"]}
    assert status == {"p1": "PUBLISHED", "p2": "PUBLISHED", "p3": "SEMANTIC_REJECTED"}, status
    # 全链挂载校验：criteria 超集（含 p3）应通过，p3 记 SPEC_UNAVAILABLE 由评测层负责
    criteria = [{"id": r["id"], "description": r["text"], "weight": r["weight"]} for r in RUBRICS]
    validate_rubric_specification(artifact, criteria, prompt=PROMPT)
    # 缺 p2 的 criteria 应被拒绝
    try:
        validate_rubric_specification(artifact, criteria[:1] + [criteria[2]], prompt=PROMPT)
        raise AssertionError("missing published parent must be rejected")
    except ValueError as e:
        assert "original parent rubrics" in str(e), e
    print("✅ 父项级发布单测通过：partial 规格发布 p1+p2，p3=SEMANTIC_REJECTED；超集 criteria 挂载通过")
    print("   parent_status:", json.dumps(artifact["parent_status"], ensure_ascii=False))
    print("   spec hash:", specification_hash(artifact)[:16], "| attempts:", CALLS["n"], "次模型调用")
    shutil.rmtree(tmp.parent, ignore_errors=True)


def test_parent_level_publication():
    CALLS["n"] = 0
    asyncio.run(main())


if __name__ == "__main__":
    asyncio.run(main())
