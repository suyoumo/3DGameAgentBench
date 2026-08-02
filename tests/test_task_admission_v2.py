"""test_task_admission_v2.py — change suite 准入路径（CHANGE_PROTOCOL v2）的单测。

合成 change suite dict 直测 audit_suite：不起浏览器、不读真实 benchmarks/
（R11 的 golden 目录用 tmp_path + monkeypatch BENCH 构造）。

change_spec 由同事并行开发：在时跑真实 R12 校验；不在时 R12 走 ImportError 保护
（I 级、不崩）。标注 skipif 的用例等 change_spec 就绪后自动启用。
"""
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "probe_longhorizon"))

import task_admission as ta  # noqa: E402

SUITE_ID = "zz_change_probe"
SPEC_MISSING = ta.change_spec is None


# ── 合成 suite 工厂 ──────────────────────────────────────────────────────────

def _det(aid, field, op, value=None, sampling="delta", setup=None):
    return {"id": aid, "mode": "deterministic", "field": field, "op": op,
            "value": value, "sampling": sampling, "setup": setup or []}


def _behavior_crit(cid, field):
    """行为驱动判据：det 断言带非空 setup + delta 采样（R9/R10 干净）。"""
    return {"id": cid,
            "description": f"{cid} behaves correctly",
            "check_type": "state_change",
            "verification_hint": f"Do an action and verify {field} changes",
            "assertions": [_det(f"{cid}_a", field, "increases", sampling="delta",
                                setup=[{"type": "agent_action", "goal": f"trigger {cid}"}])]}


def _static_crit(cid, field):
    """非行为驱动 det 判据：setup 空 + final 采样 + 非存在性 op（不触发 R9，只拉低 R10 占比）。"""
    return {"id": cid,
            "description": f"{cid} value is sane",
            "check_type": "state_change",
            "verification_hint": f"Verify {field} stays sane",
            "assertions": [_det(f"{cid}_a", field, ">", value=0, sampling="final")]}


def _existential_crit(cid, field):
    """纯存在性判据：op=exists 且 setup 空（R9 目标）。"""
    return {"id": cid,
            "description": f"{cid} is exposed",
            "check_type": "state_change",
            "verification_hint": f"Verify {field} is present",
            "assertions": [_det(f"{cid}_a", field, "exists", sampling="final")]}


def make_valid_entry():
    """满足 C1-C11 的合法 change suite（3 轮：build → add → remove，4 判据全行为驱动）。"""
    return {
        "id": SUITE_ID,
        "text": "做一个 HTML 游戏，状态暴露在 window.__arena_state。",
        "state_schema": {
            "score": "current score, starts at 0",
            "paddle_x": "paddle center x in pixels",
            "combo_count": "consecutive brick breaks",
            "particles_active": "true while brick-break particle burst is on screen",
        },
        "criteria": [
            _behavior_crit("paddle_moves", "paddle_x"),
            _behavior_crit("score_up", "score"),
            _behavior_crit("combo_build", "combo_count"),
            _behavior_crit("particles_on", "particles_active"),
        ],
        "changes": [
            {"id": "c1_build", "type": "build",
             "message": "给我做一个打砖块：挡板键盘控制，球弹砖块得分。",
             "state_fields_introduced": ["score", "paddle_x"],
             "criteria_introduced": ["paddle_moves", "score_up"]},
            {"id": "c2_add_combo", "type": "add",
             "message": "不错。再加个连击系统，砖块碎的时候来个粒子爆炸特效。",
             "state_fields_introduced": ["combo_count", "particles_active"],
             "criteria_introduced": ["combo_build", "particles_on"]},
            {"id": "c3_remove_fx", "type": "remove",
             "message": "粒子特效太晃眼了，去掉。",
             "criteria_retired": ["particles_on"],
             "state_fields_retired": ["particles_active"],
             "absence_assertions": [
                 {"id": "no_particles_on_break", "mode": "agent",
                  "setup": [{"type": "agent_action",
                             "goal": "break a brick and verify no particle burst appears"}],
                  "field": None, "op": None, "value": None, "sampling": "final"}]},
        ],
    }


def make_suite(entry):
    return {"id": SUITE_ID, "prompts": [entry],
            # R15：change 题必须带合法 taxonomy 块（TASK_TAXONOMY v1.1 §0-7）
            "taxonomy": {"category": "G6", "change_profile": "L4", "input_mode": "K",
                         "difficulty_target": "hard", "role": "task", "counted_in_116": True}}


@pytest.fixture
def bench(tmp_path, monkeypatch):
    """把 task_admission.BENCH 指到 tmp_path，R11 只看我造的金目录。"""
    b = tmp_path / "benchmarks"
    monkeypatch.setattr(ta, "BENCH", b)
    return b


def write_golden(bench, n, skip=(), placeholder=False):
    g = bench / SUITE_ID / "golden"
    g.mkdir(parents=True, exist_ok=True)
    for k in range(1, n + 1):
        if k not in skip:
            if placeholder:
                body = "<html><body>placeholder</body></html>"
            else:
                # 满足 R11 非占位要求：>2KB 且引用 __arena_state
                body = ("<html><script>window.__arena_state={};</script>"
                        + "<!-- oracle -->" * 200 + "</html>")
            (g / f"cp{k}_index.html").write_text(body)


def _fake_change_spec(monkeypatch, error=None):
    """假 change_spec：按协议 3 节接口，load_changes 可抛带规则编号的 ChangeSpecError。"""
    class FakeChangeSpecError(Exception):
        pass

    def load_changes(entry):
        if error:
            raise FakeChangeSpecError(error)
        return entry.get("changes") or []

    fake = types.SimpleNamespace(is_change_suite=lambda e: "changes" in e,
                                 load_changes=load_changes,
                                 ChangeSpecError=FakeChangeSpecError)
    monkeypatch.setattr(ta, "change_spec", fake)
    return fake


# ── 分流 ────────────────────────────────────────────────────────────────────

def test_change_entry_takes_change_path(bench, monkeypatch):
    monkeypatch.setattr(ta, "change_spec", None)  # 无 change_spec 时按 "changes" in entry 分流
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(make_valid_entry()))
    assert r["kind"] == "change"
    assert r["milestones"] == 3  # change 题此处报告 len(changes)


def test_milestone_entry_not_diverted():
    entry = {"text": "legacy 题", "milestones": [], "criteria": []}
    r = ta.audit_suite("zz_ms_probe", {"prompts": [entry]})
    assert r["kind"] == "milestone"


# ── 合法 suite ───────────────────────────────────────────────────────────────

def test_valid_change_suite_clean(bench):
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(make_valid_entry()))
    errs = [i for i in r["issues"] if i.sev == "E"]
    assert errs == [], f"合法 change suite 不应有 E: {errs}"
    assert r["errors"] == 0 and r["warns"] == 0
    assert r["kind"] == "change"
    assert r["tier"] == "A-待golden验证"
    assert r["det_pct"] == 100  # R10 口径：4/4 行为驱动
    if ta.change_spec is not None:
        assert r["s1"] is True  # R12 真过
    else:
        assert any(i.rule == "R12" and i.sev == "I" for i in r["issues"])


# ── R9 ───────────────────────────────────────────────────────────────────────

def test_r9_existential_assertion_is_error(bench):
    entry = make_valid_entry()
    entry["criteria"].append(_existential_crit("lives_exist", "score"))
    entry["changes"][1]["criteria_introduced"].append("lives_exist")
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(entry))
    r9 = [i for i in r["issues"] if i.rule == "R9" and i.sev == "E"]
    assert any("纯存在性断言无行为驱动，可刷分：lives_exist/lives_exist_a" in i.msg for i in r9)
    assert r["tier"] == "C-需修"


def test_r9_not_fired_when_setup_present(bench):
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(make_valid_entry()))
    assert not [i for i in r["issues"] if i.rule == "R9"]


# ── R10 ──────────────────────────────────────────────────────────────────────

def test_r10_low_behavior_ratio_warns(bench):
    entry = make_valid_entry()
    entry["criteria"] = [_behavior_crit("paddle_moves", "paddle_x"),
                         _static_crit("score_up", "score"),
                         _static_crit("combo_build", "combo_count"),
                         _static_crit("particles_on", "particles_active")]
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(entry))
    r10 = [i for i in r["issues"] if i.rule == "R10"]
    assert len(r10) == 1 and r10[0].sev == "W"
    assert r["det_pct"] == 25  # R10 新口径：1/4 行为驱动
    assert "det_pct_legacy" in r  # legacy 子句口径仍报告
    assert r["tier"] == "B-需人审"


def test_r10_not_fired_at_full_ratio(bench):
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(make_valid_entry()))
    assert not [i for i in r["issues"] if i.rule == "R10"]


# ── R11 ──────────────────────────────────────────────────────────────────────

def test_r11_missing_golden_dir(bench):
    (bench / SUITE_ID).mkdir(parents=True)  # suite 目录在但无 golden/
    r = ta.audit_suite(SUITE_ID, make_suite(make_valid_entry()))
    r11 = [i for i in r["issues"] if i.rule == "R11" and i.sev == "E"]
    assert any("golden/ 目录缺失" in i.msg for i in r11)
    assert r["tier"] == "C-需修"


def test_r11_missing_checkpoint_file(bench):
    write_golden(bench, 3, skip={3})  # 缺 cp3
    r = ta.audit_suite(SUITE_ID, make_suite(make_valid_entry()))
    r11 = [i for i in r["issues"] if i.rule == "R11" and i.sev == "E"]
    assert any("cp3_index.html" in i.msg for i in r11)


def test_r11_golden_complete_no_error(bench):
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(make_valid_entry()))
    assert not [i for i in r["issues"] if i.rule == "R11"]


# ── R12 ──────────────────────────────────────────────────────────────────────

def test_r12_import_error_protection(bench, monkeypatch):
    monkeypatch.setattr(ta, "change_spec", None)  # 模拟 change_spec.py 暂缺
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(make_valid_entry()))
    r12 = [i for i in r["issues"] if i.rule == "R12"]
    assert len(r12) == 1 and r12[0].sev == "I"
    assert r["errors"] == 0  # I 级不压档、不崩


def test_r12_spec_violation_mapped_to_error(bench, monkeypatch):
    _fake_change_spec(monkeypatch, "C9: suite 至少含一个 modify 或 remove 轮")
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(make_valid_entry()))
    r12 = [i for i in r["issues"] if i.rule == "R12" and i.sev == "E"]
    assert any("C9" in i.msg for i in r12)
    assert r["s1"] is False
    assert r["tier"] == "C-需修"


# ── R15 ──────────────────────────────────────────────────────────────────────

def test_r15_missing_taxonomy_errors(bench):
    write_golden(bench, 3)
    suite = make_suite(make_valid_entry())
    del suite["taxonomy"]
    r = ta.audit_suite(SUITE_ID, suite)
    r15 = [i for i in r["issues"] if i.rule == "R15" and i.sev == "E"]
    assert any("缺 taxonomy" in i.msg for i in r15)
    assert r["tier"] == "C-需修"


def test_r15_invalid_enum_errors(bench):
    write_golden(bench, 3)
    suite = make_suite(make_valid_entry())
    suite["taxonomy"]["input_mode"] = "XX"
    r = ta.audit_suite(SUITE_ID, suite)
    r15 = [i for i in r["issues"] if i.rule == "R15" and i.sev == "E"]
    assert any("input_mode 非法" in i.msg for i in r15)


def test_r15_clean_when_taxonomy_valid(bench):
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(make_valid_entry()))
    assert not [i for i in r["issues"] if i.rule == "R15"]


def test_r12_multi_line_error_split(bench, monkeypatch):
    _fake_change_spec(monkeypatch, "C1: turn id 重复\nC2: criteria_introduced 并集 != criteria 全集")
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(make_valid_entry()))
    r12e = [i for i in r["issues"] if i.rule == "R12" and i.sev == "E"]
    assert len(r12e) == 2


# ── R8 覆盖 criteria_replaced ────────────────────────────────────────────────

def test_r8_covers_criteria_replaced(bench, monkeypatch):
    _fake_change_spec(monkeypatch)  # 放行结构校验，隔离本文件的 R8（真 change_spec 会走 C4→R12）
    entry = make_valid_entry()
    entry["changes"].append({
        "id": "c4_tune", "type": "modify",
        "message": "挡板我想用鼠标控制，键盘方向键不要了。",
        "criteria_replaced": {"paddle_moves": {
            "id": "paddle_moves",
            "description": "Paddle follows mouse x position.",
            "check_type": "input_response",
            "verification_hint": "Move mouse and verify paddle_x follows",
            "assertions": [{"id": "paddle_mouse", "mode": "deterministic",
                            "field": "paddle_x", "op": "not_an_op", "value": None,
                            "sampling": "delta",
                            "setup": [{"type": "agent_action", "goal": "move mouse"}]}]}}})
    write_golden(bench, 4)
    r = ta.audit_suite(SUITE_ID, make_suite(entry))
    r8 = [i for i in r["issues"] if i.rule == "R8" and i.sev == "E"]
    assert any("paddle_moves/paddle_mouse" in i.msg and "not_an_op" in i.msg for i in r8)


# ── 真实 change_spec（同事并行开发，就绪后自动启用）──────────────────────────

@pytest.mark.skipif(SPEC_MISSING, reason="change_spec 尚未就绪（同事并行开发中）")
def test_r12_real_spec_accepts_valid_suite(bench):
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(make_valid_entry()))
    assert r["s1"] is True
    assert not [i for i in r["issues"] if i.rule == "R12" and i.sev == "E"]


@pytest.mark.skipif(SPEC_MISSING, reason="change_spec 尚未就绪（同事并行开发中）")
def test_r12_real_spec_rejects_invalid_suite(bench):
    entry = make_valid_entry()
    entry["changes"] = entry["changes"][:2]  # 只剩 build+add → C9（无 modify/remove 轮）
    write_golden(bench, 2)
    r = ta.audit_suite(SUITE_ID, make_suite(entry))
    assert any(i.rule == "R12" and i.sev == "E" for i in r["issues"])


# ─────────────────────────── R13: 反 golden 过拟合精确值 ───────────────────────────

def _exact_crit(cid, field, value, setup=None):
    """op== 精确值断言判据（R13 的目标形态）。"""
    return {"id": cid,
            "description": f"{cid} exact value",
            "check_type": "state_change",
            "verification_hint": f"Verify {field} equals the contracted value",
            "assertions": [_det(f"{cid}_exact", field, "==", value=value,
                                sampling="final", setup=setup or [{"type": "wait", "ms": 300}])]}


def test_r13_golden_overfit_value_warns(bench):
    """== 520 在需求文本中找不到 → W（疑似 golden 过拟合）。"""
    entry = make_valid_entry()
    entry["criteria"][0] = _exact_crit("paddle_moves", "paddle_x", 520)
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(entry))
    assert any(i.rule == "R13" and i.sev == "W" and "520" in i.msg for i in r["issues"])


def test_r13_not_fired_when_value_in_message(bench):
    """数值写进了引入轮 message → 不触发。"""
    entry = make_valid_entry()
    entry["changes"][0]["message"] += " 初始挡板在 x=400。"
    entry["criteria"][0] = _exact_crit("paddle_moves", "paddle_x", 400)
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(entry))
    assert not any(i.rule == "R13" for i in r["issues"])


def test_r13_setup_coordinate_exempt(bench):
    """== 600 来自断言自己的 click 坐标（测试自带参数）→ 豁免。"""
    entry = make_valid_entry()
    entry["criteria"][0] = _exact_crit("paddle_moves", "paddle_x", 600,
                                       setup=[{"type": "click", "x": 600, "y": 450},
                                              {"type": "wait", "ms": 300}])
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(entry))
    assert not any(i.rule == "R13" for i in r["issues"])


def test_r13_covers_criteria_replaced(bench):
    """替换判据的精确值也查（需求来源 = 替换轮 message）。"""
    entry = make_valid_entry()
    entry["changes"][2]["type"] = "remove"
    entry["changes"][2]["criteria_replaced"] = {
        "paddle_moves": _exact_crit("paddle_moves", "paddle_x", 777)}
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(entry))
    assert any(i.rule == "R13" and "777" in i.msg for i in r["issues"])


def test_r11_placeholder_golden_is_error(bench):
    """占位桩 golden（<2KB 且无 __arena_state）→ E。"""
    entry = make_valid_entry()
    write_golden(bench, 3, placeholder=True)
    r = ta.audit_suite(SUITE_ID, make_suite(entry))
    assert any(i.rule == "R11" and "占位" in i.msg for i in r["issues"])


def test_r14_direction_assertion_warns(bench):
    """移动键 + increases/decreases + 位置字段 → W（符号约定冤判风险）。"""
    entry = make_valid_entry()
    entry["criteria"][0] = {"id": "paddle_moves", "description": "move",
                            "check_type": "input_response",
                            "verification_hint": "hold a key, paddle_x increases",
                            "assertions": [_det("w_moves", "paddle_x", "increases",
                                                setup=[{"type": "hold_key", "key": "d", "ms": 500}])]}
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(entry))
    assert any(i.rule == "R14" and i.sev == "W" for i in r["issues"])


def test_r14_not_fired_for_delta_gt(bench):
    """方向无关的 delta_gt 位移断言 → 不触发。"""
    entry = make_valid_entry()
    entry["criteria"][0] = {"id": "paddle_moves", "description": "move",
                            "check_type": "input_response",
                            "verification_hint": "hold a key, paddle moves",
                            "assertions": [_det("w_moves", "paddle_x", "delta_gt", value=0.5,
                                                setup=[{"type": "hold_key", "key": "d", "ms": 500}])]}
    write_golden(bench, 3)
    r = ta.audit_suite(SUITE_ID, make_suite(entry))
    assert not any(i.rule == "R14" for i in r["issues"])


# ── 产物路径隔离（回归：单题跑冲掉全量审计）────────────────────────────────────

def test_full_run_writes_canonical_artifacts():
    """无 --suite → 写正典路径，兄弟产物无后缀（findings.json / review.html）。"""
    out, suffix = ta.resolve_outputs(None, None)
    assert out == ta.REPORT
    assert suffix == ""
    assert (out.parent / f"findings{suffix}.json").name == "findings.json"


def test_single_suite_never_touches_full_artifacts():
    """--suite 必须写 per-suite 产物。

    回归 2026-08-02：`--suite X` 曾无条件写全量三件套，把 66 题的审计结论
    静默冲成 1 题；suite_admission.lint_gate 交叉引用同一份 findings.json，
    所以其余 65 题当场变成"未审计"。当天连中两次（los_santos_drive、
    tower_siege_3d），两次都靠 git HEAD 捞回来。
    """
    out, suffix = ta.resolve_outputs("tower_siege_3d", None)
    assert out != ta.REPORT, "单题跑写到了全量报告路径"
    assert out.name == "AUDIT_TABLE.tower_siege_3d.md"
    assert suffix == ".tower_siege_3d"
    # 兄弟产物同样带后缀，否则 findings.json / review.html 仍会被覆盖
    assert (out.parent / f"findings{suffix}.json").name == "findings.tower_siege_3d.json"
    assert (out.parent / f"review{suffix}.html").name == "review.tower_siege_3d.html"


def test_explicit_md_wins_and_keeps_siblings_unsuffixed(tmp_path):
    """显式 --md 照办（含与 --suite 并用），后缀留空以免在自定义目录下再加一层。"""
    p = tmp_path / "custom.md"
    assert ta.resolve_outputs(None, str(p)) == (p, "")
    assert ta.resolve_outputs("tower_siege_3d", str(p)) == (p, "")


def test_scope_key_distinguishes_partial_audit():
    """payload 带 scope：读者能区分"没审"和"只审了一题"。"""
    import inspect
    src = inspect.getsource(ta.main)
    assert '"scope": args.suite or "all"' in src
