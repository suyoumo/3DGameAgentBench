"""change_spec.py 的单元测试：合成 4 轮 change suite（8 判据 / 7 状态字段）。

基线 fixture 结构照协议 §8 样例题：build → add → remove+replace → modify+add。
覆盖：C1-C7/C9-C11 每条 E 级规则的最小变异触发、C8 的 W 级告警、
以及 4 个 checkpoint 上全部查询函数的精确期望值。
"""
import copy

import pytest

from probe_longhorizon import change_spec as cs


# ─────────────────────────── 基线 fixture ───────────────────────────

def make_suite() -> dict:
    """一个能通过 C1-C11 全部校验的合法 change suite（每次调用返回全新 dict）。"""
    return {
        "id": "synthetic_breakout_change",
        "text": "<共享前言：HTML 结构/技术约束/引擎 API，每轮重发>",
        "state_schema": {
            "score": "current score, starts at 0",
            "lives": "remaining lives, starts at 3",
            "paddle_x": "paddle center x in pixels",
            "ball_speed": "current ball speed",
            "combo_count": "current combo streak",
            "particles_active": "true while brick-break particle burst is on screen",
            "game_state": "'menu' | 'playing' | 'over'",
        },
        "criteria": [
            {"id": "paddle_keyboard",
             "description": "Paddle moves left/right with ArrowLeft/ArrowRight keys.",
             "check_type": "input_response",
             "verification_hint": "Press ArrowLeft, verify paddle_x decreases.",
             "assertions": [
                 {"id": "pk_left", "mode": "deterministic",
                  "setup": [{"type": "key", "key": "ArrowLeft", "duration_ms": 300}],
                  "field": "paddle_x", "op": "decreases", "sampling": "delta"}]},
            {"id": "ball_bounces",
             "description": "Ball moves continuously and bounces off walls, paddle and bricks.",
             "check_type": "physics",
             "verification_hint": "Verify the ball keeps moving at ball_speed.",
             "assertions": [
                 {"id": "bb_speed", "mode": "deterministic", "setup": [],
                  "field": "ball_speed", "op": "is_number", "sampling": "final"}]},
            {"id": "brick_breaking",
             "description": "Bricks break on ball contact and the score goes up.",
             "check_type": "state_change",
             "verification_hint": "Break a brick, verify score increases.",
             "assertions": [
                 {"id": "brk_score", "mode": "deterministic",
                  "setup": [{"type": "agent_action", "goal": "break one brick"}],
                  "field": "score", "op": "increases", "sampling": "delta"}]},
            {"id": "ball_speed_value",
             "description": "Ball initial speed is 5.",
             "check_type": "state_change",
             "verification_hint": "At game start, verify ball_speed equals 5.",
             "assertions": [
                 {"id": "bsv_init", "mode": "deterministic", "setup": [],
                  "field": "ball_speed", "op": "==", "value": 5, "sampling": "final"}]},
            {"id": "lives_system",
             "description": "Player starts with 3 lives; a missed ball costs one life.",
             "check_type": "state_change",
             "verification_hint": "Verify lives starts at 3 and decreases on a miss.",
             "assertions": [
                 {"id": "lv_start", "mode": "deterministic", "setup": [],
                  "field": "lives", "op": "==", "value": 3, "sampling": "final"}]},
            {"id": "combo_system",
             "description": "Consecutive brick breaks without missing build up a combo.",
             "check_type": "state_change",
             "verification_hint": "Break two bricks in a row, verify combo_count increases.",
             "assertions": [
                 {"id": "cs_grow", "mode": "deterministic",
                  "setup": [{"type": "agent_action", "goal": "break two bricks without missing"}],
                  "field": "combo_count", "op": "increases", "sampling": "delta"}]},
            {"id": "brick_particles",
             "description": "A particle burst plays when a brick breaks.",
             "check_type": "visual",
             "verification_hint": "Break a brick, verify particles_active becomes true.",
             "assertions": [
                 {"id": "bp_on", "mode": "deterministic",
                  "setup": [{"type": "agent_action", "goal": "break one brick"}],
                  "field": "particles_active", "op": "is_true", "sampling": "max_during"}]},
            {"id": "start_menu",
             "description": "Game opens on a start menu; pressing Enter starts play.",
             "check_type": "input_response",
             "verification_hint": "Verify game_state is 'menu' at load, press Enter, verify it becomes 'playing'.",
             "assertions": [
                 {"id": "sm_enter", "mode": "deterministic",
                  "setup": [{"type": "key", "key": "Enter"}],
                  "field": "game_state", "op": "==", "value": "playing", "sampling": "final"}]},
        ],
        "changes": [
            {"id": "c1_build", "type": "build",
             "message": "给我做一个打砖块：挡板用键盘方向键左右移动，球持续弹跳，"
                        "砖块被球打碎后加分，初始球速 5，玩家有 3 条命。",
             "state_fields_introduced": ["score", "lives", "paddle_x", "ball_speed"],
             "criteria_introduced": ["paddle_keyboard", "ball_bounces", "brick_breaking",
                                     "ball_speed_value", "lives_system"]},
            {"id": "c2_add_combo", "type": "add",
             "message": "不错。再加个连击系统：连续碎砖不失误就连击数上涨；"
                        "另外砖块碎的时候来个粒子爆炸特效。",
             "state_fields_introduced": ["combo_count", "particles_active"],
             "criteria_introduced": ["combo_system", "brick_particles"]},
            {"id": "c3_change_mind", "type": "remove",
             "message": "粒子特效太晃眼了，去掉。另外挡板我想用鼠标控制，键盘方向键不要了。",
             "state_fields_retired": ["particles_active"],
             "criteria_retired": ["brick_particles"],
             "criteria_replaced": {
                 "paddle_keyboard": {
                     "id": "paddle_keyboard",
                     "description": "Paddle follows the mouse x position. "
                                    "Arrow keys must NOT move the paddle.",
                     "check_type": "input_response",
                     "verification_hint": "Move the mouse to x=600, verify paddle_x approaches 600; "
                                          "then press ArrowLeft and verify paddle_x does not change.",
                     "assertions": [
                         {"id": "pk_mouse", "mode": "deterministic",
                          "setup": [{"type": "mouse_move", "x": 600}],
                          "field": "paddle_x", "op": "==", "value": 600, "sampling": "final"}]}},
             "absence_assertions": [
                 {"id": "no_particles_on_break", "mode": "agent",
                  "setup": [{"type": "agent_action",
                             "goal": "break a brick and verify no particle burst appears"}],
                  "field": None, "op": None, "value": None, "sampling": "final"}]},
            {"id": "c4_tune", "type": "modify",
             "message": "球太慢了，初始球速提到 8。再加个开始界面，按 Enter 才开始。",
             "state_fields_introduced": ["game_state"],
             "criteria_introduced": ["start_menu"],
             "criteria_replaced": {
                 "ball_speed_value": {
                     "id": "ball_speed_value",
                     "description": "Ball initial speed is 8.",
                     "check_type": "state_change",
                     "verification_hint": "At game start, verify ball_speed equals 8.",
                     "assertions": [
                         {"id": "bsv_init", "mode": "deterministic", "setup": [],
                          "field": "ball_speed", "op": "==", "value": 8, "sampling": "final"}]}}},
        ],
    }


# 4 个 checkpoint 的精确期望值（协议 §2 语义：按序应用 introduce/replace/retire）
T0 = ["paddle_keyboard", "ball_bounces", "brick_breaking", "ball_speed_value", "lives_system"]
ACTIVE_IDS = {
    0: T0,
    1: T0 + ["combo_system", "brick_particles"],
    2: T0 + ["combo_system"],
    3: T0 + ["combo_system", "start_menu"],
}
NEW_IDS = {
    0: T0,
    1: ["combo_system", "brick_particles"],
    2: ["paddle_keyboard"],                      # replace 视为重新引入
    3: ["start_menu", "ball_speed_value"],       # introduced + replaced
}
REGRESSION_IDS = {
    0: [],
    1: T0,
    2: ["ball_bounces", "brick_breaking", "ball_speed_value", "lives_system", "combo_system"],
    3: ["paddle_keyboard", "ball_bounces", "brick_breaking", "lives_system", "combo_system"],
}
VISIBLE_FIELDS = {
    0: ["score", "lives", "paddle_x", "ball_speed"],
    1: ["score", "lives", "paddle_x", "ball_speed", "combo_count", "particles_active"],
    2: ["score", "lives", "paddle_x", "ball_speed", "combo_count"],
    3: ["score", "lives", "paddle_x", "ball_speed", "combo_count", "game_state"],
}
RETIRED_FIELDS = {0: [], 1: [], 2: ["particles_active"], 3: ["particles_active"]}
AUTO_ABSENT_PARTICLES = {"id": "absent__particles_active", "mode": "deterministic",
                         "field": "particles_active", "op": "absent", "setup": []}


def assert_violation(suite: dict, rule: str) -> None:
    """断言 load_changes 抛 ChangeSpecError 且消息带规则编号。"""
    with pytest.raises(cs.ChangeSpecError) as exc:
        cs.load_changes(suite)
    assert rule in str(exc.value), f"期望消息含 {rule}，实际：{exc.value}"


# ─────────────────────────── 合法基线 ───────────────────────────

def test_is_change_suite():
    assert cs.is_change_suite(make_suite()) is True
    assert cs.is_change_suite({"id": "x", "milestones": []}) is False
    assert cs.is_change_suite({}) is False


def test_valid_suite_passes_all_checks():
    turns = cs.load_changes(make_suite())
    assert [t["id"] for t in turns] == ["c1_build", "c2_add_combo", "c3_change_mind", "c4_tune"]
    assert cs.collect_warnings(make_suite()) == []


def test_load_changes_normalizes_defaults():
    """缺省 key 补空：协议 §3 点名的 10 个 key 每个 turn 都得有。"""
    turns = cs.load_changes(make_suite())
    for t in turns:
        for key in ("id", "type", "message", "criteria_introduced", "criteria_retired",
                    "criteria_replaced", "state_fields_introduced", "state_fields_retired",
                    "absence_assertions", "assets"):
            assert key in t, f"turn {t['id']} 缺规范化 key {key}"
    t0 = turns[0]
    assert t0["criteria_retired"] == []
    assert t0["criteria_replaced"] == {}
    assert t0["state_fields_retired"] == []
    assert t0["absence_assertions"] == []
    assert t0["assets"] == []
    assert turns[2]["criteria_retired"] == ["brick_particles"]
    assert set(turns[2]["criteria_replaced"]) == {"paddle_keyboard"}


def test_load_changes_rejects_non_change_suite():
    with pytest.raises(cs.ChangeSpecError):
        cs.load_changes({"id": "x", "milestones": []})


# ─────────────────────── E 级规则逐条触发 ───────────────────────
# 每个变异都是在合法基线上做的最小破坏；注释说明为什么先触发的是目标规则。

def _c1_dup_turn_id(s):
    s["changes"][1]["id"] = "c1_build"


def _c1_first_turn_not_build(s):
    s["changes"][0]["type"] = "add"


def _c1_bad_turn_type(s):
    s["changes"][1]["type"] = "tweak"


def _c2_criterion_never_introduced(s):
    s["changes"][0]["criteria_introduced"].remove("lives_system")


def _c2_introduce_unknown_criterion(s):
    s["changes"][1]["criteria_introduced"].append("mystery_crit")


def _c3_retire_unknown_criterion(s):
    # brick_particles 随之不再被 retire（仍生效），但 C3 在 C5/C6 之前检查，先报撤回目标不存在
    s["changes"][2]["criteria_retired"] = ["never_crit"]


def _c3_replace_already_retired(s):
    # brick_particles 在 c3 已撤回，c4 再 replace → 目标不生效；C2/C11 均不受影响
    s["changes"][3]["criteria_replaced"] = {
        "brick_particles": {"id": "brick_particles", "description": "Revive particles.",
                            "check_type": "visual", "verification_hint": "", "assertions": []}}


def _c3_retire_field_before_introduced(s):
    # combo_count 在 schema 里（C11 过），但 c1 时还没引入 → C3 的字段时序检查
    s["changes"][0]["state_fields_retired"] = ["combo_count"]


def _c4_replace_changes_id(s):
    s["changes"][2]["criteria_replaced"]["paddle_keyboard"]["id"] = "paddle_mouse"


def _c4_replace_bad_assertion_op(s):
    s["changes"][2]["criteria_replaced"]["paddle_keyboard"]["assertions"][0]["op"] = "teleports"


def _c7_remove_turn_without_evidence(s):
    # 只剩 criteria_retired/criteria_replaced：撤回既无字段缺席也无行为缺席 → 不可测
    del s["changes"][2]["state_fields_retired"]
    del s["changes"][2]["absence_assertions"]


def _c5_hint_references_future_field(s):
    # brick_breaking 第 0 轮生效，hint 却引用第 1 轮才引入的 combo_count
    crit = next(c for c in s["criteria"] if c["id"] == "brick_breaking")
    crit["verification_hint"] = "Break a brick, verify score increases and combo_count grows."


def _c6_retired_field_still_read(s):
    # 撤回 particles_active 但不撤回 brick_particles → 生效判据引用已撤回字段
    s["changes"][2]["criteria_retired"] = []


def _c9_no_modify_or_remove(s):
    s["changes"][2]["type"] = "add"
    s["changes"][3]["type"] = "add"


def _c10_message_leaks_future_field(s):
    s["changes"][0]["message"] += " 另外先说好，后面我还想要 combo_count 连击。"


def _c11_schema_key_missing(s):
    del s["state_schema"]["game_state"]


@pytest.mark.parametrize("mutate, rule", [
    (_c1_dup_turn_id, "C1"),
    (_c1_first_turn_not_build, "C1"),
    (_c1_bad_turn_type, "C1"),
    (_c2_criterion_never_introduced, "C2"),
    (_c2_introduce_unknown_criterion, "C2"),
    (_c3_retire_unknown_criterion, "C3"),
    (_c3_replace_already_retired, "C3"),
    (_c3_retire_field_before_introduced, "C3"),
    (_c4_replace_changes_id, "C4"),
    (_c4_replace_bad_assertion_op, "C4"),
    (_c7_remove_turn_without_evidence, "C7"),
    (_c5_hint_references_future_field, "C5"),
    (_c6_retired_field_still_read, "C6"),
    (_c9_no_modify_or_remove, "C9"),
    (_c10_message_leaks_future_field, "C10"),
    (_c11_schema_key_missing, "C11"),
], ids=[m.__name__ for m in [
    _c1_dup_turn_id, _c1_first_turn_not_build, _c1_bad_turn_type,
    _c2_criterion_never_introduced, _c2_introduce_unknown_criterion,
    _c3_retire_unknown_criterion, _c3_replace_already_retired, _c3_retire_field_before_introduced,
    _c4_replace_changes_id, _c4_replace_bad_assertion_op,
    _c7_remove_turn_without_evidence,
    _c5_hint_references_future_field, _c6_retired_field_still_read,
    _c9_no_modify_or_remove, _c10_message_leaks_future_field, _c11_schema_key_missing,
]])
def test_e_rule_violation_raises(mutate, rule):
    suite = make_suite()
    mutate(suite)
    assert_violation(suite, rule)


# ─────────────────────── C8（W 级）与 C10 豁免 ───────────────────────

def test_c8_fake_replace_warns_but_does_not_raise():
    """replace 前后 description/assertions 完全相同 → C8 警告，load_changes 不抛。"""
    suite = make_suite()
    original = next(c for c in suite["criteria"] if c["id"] == "ball_speed_value")
    suite["changes"][3]["criteria_replaced"]["ball_speed_value"] = copy.deepcopy(original)
    turns = cs.load_changes(suite)          # W 级不阻塞加载
    assert len(turns) == 4
    warnings = cs.collect_warnings(suite)
    assert len(warnings) == 1
    assert "C8" in warnings[0]
    assert "ball_speed_value" in warnings[0]


def test_c10_short_field_names_exempt():
    """≤3 字符的字段名不参与防泄漏词匹配（避免 x/y 这类短名误报）。"""
    suite = make_suite()
    suite["state_schema"]["vx"] = "horizontal velocity"
    suite["changes"][1]["state_fields_introduced"].append("vx")
    suite["changes"][0]["message"] += " 初始 vx 方向随机。"
    cs.load_changes(suite)  # 不应抛 ChangeSpecError


# ─────────────────── 4 个 checkpoint 的精确期望值 ───────────────────

@pytest.mark.parametrize("k", range(4))
def test_active_ids(k):
    assert cs.active_ids(make_suite(), k) == ACTIVE_IDS[k]


@pytest.mark.parametrize("k", range(4))
def test_new_ids(k):
    assert cs.new_ids(make_suite(), k) == NEW_IDS[k]


@pytest.mark.parametrize("k", range(4))
def test_regression_ids(k):
    assert cs.regression_ids(make_suite(), k) == REGRESSION_IDS[k]


@pytest.mark.parametrize("k", range(4))
def test_visible_fields(k):
    assert cs.visible_fields(make_suite(), k) == VISIBLE_FIELDS[k]


@pytest.mark.parametrize("k", range(4))
def test_retired_fields(k):
    assert cs.retired_fields(make_suite(), k) == RETIRED_FIELDS[k]


def test_absence_assertions_per_checkpoint():
    suite = make_suite()
    assert cs.absence_assertions(suite, 0) == []
    assert cs.absence_assertions(suite, 1) == []
    for k in (2, 3):
        absence = cs.absence_assertions(suite, k)
        assert absence[0] == AUTO_ABSENT_PARTICLES       # 撤回字段的自动缺席断言
        assert absence[1]["id"] == "no_particles_on_break"  # remove 轮作者写的行为级缺席
        assert len(absence) == 2


def test_replace_applied_in_active_criteria():
    """replace 生效后 active_criteria 返回替换后对象；replace 前返回原对象。"""
    suite = make_suite()
    pk_after = next(c for c in cs.active_criteria(suite, 2) if c["id"] == "paddle_keyboard")
    assert "mouse" in pk_after["description"]
    assert pk_after["assertions"][0]["id"] == "pk_mouse"
    pk_before = next(c for c in cs.active_criteria(suite, 1) if c["id"] == "paddle_keyboard")
    assert pk_before["assertions"][0]["id"] == "pk_left"
    bsv_final = next(c for c in cs.active_criteria(suite, 3) if c["id"] == "ball_speed_value")
    assert bsv_final["assertions"][0]["value"] == 8


def test_render_state_contract_excludes_retired_fields():
    suite = make_suite()
    text = cs.render_state_contract(suite, 3)
    assert text.startswith("window.__arena_state = {")
    assert text.endswith("\n};")
    assert "particles_active" not in text           # 已撤回字段不得出现在契约里
    assert "score, // current score, starts at 0" in text
    assert "game_state, // 'menu' | 'playing' | 'over'" in text
    # 每个可见字段一行，共 6 行正文
    assert len(text.splitlines()) == 2 + len(VISIBLE_FIELDS[3])


def test_checkpoint_index_out_of_range():
    suite = make_suite()
    with pytest.raises(cs.ChangeSpecError):
        cs.active_ids(suite, 4)
    with pytest.raises(cs.ChangeSpecError):
        cs.active_ids(suite, -1)
