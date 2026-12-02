"""test_admission_verdict.py — canonical admission 机制的单测（无浏览器）。

覆盖四块：
1. admission_schema.reduce_suite_status 的状态归约（全绿/缺门/过期/挂门）
2. admission_schema.gate_freshness_status 的 sha 新鲜度判定
3. human_review.py 的 template→check→sign 往返与 pass 前置校验
4. task_admission R17：remove 轮双份缺席证据（W 级）
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "probe_longhorizon"))
sys.path.insert(0, str(ROOT))

import admission_schema as asch  # noqa: E402
import human_review as hr  # noqa: E402
import task_admission as ta  # noqa: E402

P = asch.GATE_PASS
F = asch.GATE_FAIL
W = asch.GATE_WARN
M = asch.GATE_MISSING
S = asch.GATE_STALE


def gates(**kw):
    """五个必需 gate 的字典，缺省全 pass，按需覆盖。"""
    base = {name: {"status": P} for name in asch.LONGHORIZON_REQUIRED_GATES}
    for k, v in kw.items():
        base[k] = {"status": v}
    return base


# ── 1. reduce_suite_status ───────────────────────────────────────────────────

def test_all_pass_is_admitted():
    r = asch.reduce_suite_status(gates())
    assert r["status"] == asch.SUITE_ADMITTED_LONGHORIZON
    assert r["longhorizon_ready"] and r["generic_eval_ready"]


def test_missing_human_review_is_pending():
    r = asch.reduce_suite_status(gates(human_review=M))
    assert r["status"] == asch.SUITE_ADMISSION_PENDING
    assert "human_review" in r["pending_gates"]


def test_warn_gate_is_pending_not_blocked():
    r = asch.reduce_suite_status(gates(lint=W))
    assert r["status"] == asch.SUITE_ADMISSION_PENDING
    assert "lint" in r["pending_gates"]


def test_stale_gate_wins_over_missing():
    r = asch.reduce_suite_status(gates(mutation=S, flake=M))
    assert r["status"] == asch.SUITE_STALE
    assert r["stale_gates"] == ["mutation"]


def test_fail_gate_blocks():
    r = asch.reduce_suite_status(gates(flake=F))
    assert r["status"] == asch.SUITE_ADMISSION_BLOCKED
    assert r["blocking_gates"] == ["flake"]


def test_lint_fail_kills_generic_eval_too():
    r = asch.reduce_suite_status(gates(lint=F))
    assert r["status"] == asch.SUITE_ADMISSION_BLOCKED
    assert not r["generic_eval_ready"]


# ── 2. gate_freshness_status ─────────────────────────────────────────────────

def test_freshness_missing_none():
    assert asch.gate_freshness_status(None, "abc") == M


def test_freshness_sha_match():
    assert asch.gate_freshness_status({"suite_sha1": "abc"}, "abc") == P


def test_freshness_sha_mismatch_is_stale():
    assert asch.gate_freshness_status({"suite_sha1": "old"}, "new") == S


def test_freshness_no_sha_is_stale():
    # PR #218 / audit §5.7: missing suite_sha1 must fail-closed as STALE, never fresh.
    assert asch.gate_freshness_status({"overall": "PASS"}, "abc") == S


# ── 3. human_review CLI 往返 ─────────────────────────────────────────────────

@pytest.fixture
def review_env(tmp_path, monkeypatch):
    """隔离产物目录 + 假 suite sha，避免依赖真实 benchmarks/。"""
    monkeypatch.setattr(hr, "suite_sha1", lambda sid: "sha0001")
    fake_suite = tmp_path / "suite.json"
    fake_suite.write_text("{}")
    monkeypatch.setattr(hr, "suite_json_path", lambda sid: fake_suite)
    return tmp_path


def test_template_then_sign_pass_roundtrip(review_env):
    out = review_env / "admission"
    hr.create_template("zz_suite", out_dir=out)
    review = hr.load_review("zz_suite", out_dir=out)
    assert review["suite_decision"] == "pending"
    assert set(review["checklist"]) == set(hr.CHECKLIST_ITEMS)

    # 没答完不能签 pass
    with pytest.raises(RuntimeError, match="未答完"):
        hr.sign("zz_suite", "alice", "pass", out_dir=out)

    for item in hr.CHECKLIST_ITEMS:
        hr.set_checklist_answer("zz_suite", item, "yes", out_dir=out)
    signed = hr.sign("zz_suite", "alice", "pass", note="looks solid", out_dir=out)
    assert signed["suite_decision"] == "pass"
    assert signed["reviewer"] == "alice"
    assert signed["suite_sha1"] == "sha0001"
    assert signed["reviewed_at"]


def test_sign_pass_blocked_by_no_answer(review_env):
    out = review_env / "admission"
    hr.create_template("zz_suite", out_dir=out)
    for item in hr.CHECKLIST_ITEMS:
        hr.set_checklist_answer("zz_suite", item, "yes", out_dir=out)
    hr.set_checklist_answer("zz_suite", "remove_has_dual_absence", "no",
                            note="c3 缺行为缺席", out_dir=out)
    with pytest.raises(RuntimeError, match="'no'"):
        hr.sign("zz_suite", "alice", "pass", out_dir=out)
    # fail 永远可签
    signed = hr.sign("zz_suite", "alice", "fail", note="回炉", out_dir=out)
    assert signed["suite_decision"] == "fail"


def test_signed_review_is_frozen(review_env):
    out = review_env / "admission"
    hr.create_template("zz_suite", out_dir=out)
    hr.sign("zz_suite", "bob", "fail", out_dir=out)
    with pytest.raises(RuntimeError, match="已签字"):
        hr.set_checklist_answer("zz_suite", "tests_real_gameplay_loop", "yes", out_dir=out)


def test_import_decisions(review_env):
    out = review_env / "admission"
    hr.create_template("zz_suite", out_dir=out)
    df = review_env / "review_decisions.json"
    df.write_text(json.dumps({"exported": "2026-08-02", "decisions": [
        {"id": "x1", "suite": "zz_suite", "rule": "R14", "verdict": "accept", "note": ""},
        {"id": "x2", "suite": "other_suite", "rule": "R13", "verdict": "reject", "note": ""},
    ]}))
    review = hr.import_decisions("zz_suite", df, out_dir=out)
    assert len(review["finding_decisions"]) == 1
    assert review["finding_decisions"][0]["id"] == "x1"


# ── 4. task_admission R17 ────────────────────────────────────────────────────

def _det(aid, field, setup=None):
    return {"id": aid, "mode": "deterministic", "field": field, "op": "increases",
            "value": None, "sampling": "delta",
            "setup": setup or [{"type": "press_key", "key": "Enter"}]}


def _crit(cid, field):
    return {"id": cid, "description": f"{cid} works", "check_type": "state_change",
            "verification_hint": f"verify {field} changes",
            "assertions": [_det(f"{cid}_a", field)]}


def _entry(remove_turn):
    return {
        "text": "做一个游戏，状态暴露在 window.__arena_state。",
        "state_schema": {"score": "score", "fx_on": "fx flag"},
        "criteria": [_crit("scoring", "score"), _crit("fx", "fx_on")],
        "changes": [
            {"id": "c1", "type": "build", "message": "做核心玩法，score 计分。",
             "state_fields_introduced": ["score"], "criteria_introduced": ["scoring"]},
            {"id": "c2", "type": "add", "message": "加特效。",
             "state_fields_introduced": ["fx_on"], "criteria_introduced": ["fx"]},
            remove_turn,
        ],
    }


def _suite(entry, role="task"):
    return {"id": "zz_r17", "prompts": [entry],
            "taxonomy": {"category": "G6", "change_profile": "L4", "input_mode": "K",
                         "difficulty_target": "hard", "role": role, "counted_in_116": True}}


def _r17_issues(suite):
    result = ta.audit_change_suite("zz_r17", suite)
    return [i for i in result["issues"] if i.rule == "R17"]


BEHAVIOR_ABSENCE = [{"id": "no_fx", "mode": "agent",
                     "setup": [{"type": "agent_action", "goal": "trigger and verify no fx"}],
                     "field": None, "op": None, "value": None, "sampling": "final"}]


def test_r17_fires_on_field_only_remove():
    turn = {"id": "c3", "type": "remove", "message": "特效不要了。",
            "criteria_retired": ["fx"], "state_fields_retired": ["fx_on"],
            "absence_assertions": []}
    issues = _r17_issues(_suite(_entry(turn)))
    assert len(issues) == 1
    assert "无行为级" in issues[0].msg


def test_r17_silent_on_behavior_only_remove():
    # 2026-08-02 放宽（用户拍板）：无字段可撤的 remove 轮，行为级缺席断言即完整证据，
    # 不再发 W（原"只有行为断言无撤回字段"一支对无状态字段机制属结构性误报）。
    turn = {"id": "c3", "type": "remove", "message": "特效不要了。",
            "criteria_retired": ["fx"], "state_fields_retired": [],
            "absence_assertions": BEHAVIOR_ABSENCE}
    assert _r17_issues(_suite(_entry(turn))) == []


def test_r17_silent_with_dual_evidence():
    turn = {"id": "c3", "type": "remove", "message": "特效不要了。",
            "criteria_retired": ["fx"], "state_fields_retired": ["fx_on"],
            "absence_assertions": BEHAVIOR_ABSENCE}
    assert _r17_issues(_suite(_entry(turn))) == []


def test_r17_exempt_for_exemplar():
    turn = {"id": "c3", "type": "remove", "message": "特效不要了。",
            "criteria_retired": ["fx"], "state_fields_retired": ["fx_on"],
            "absence_assertions": []}
    assert _r17_issues(_suite(_entry(turn), role="exemplar")) == []
