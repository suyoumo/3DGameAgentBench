"""协议 §6 评估准确性硬化的纯函数/接线单测（不起浏览器）。

- assert_engine：absent 算子（§6.1）、状态完整性探针的 Python 接线（§6.2）。
  STATE_INTEGRITY_JS 本体要在页面 realm 里跑，不在单测范围；这里用 FakePage 替身
  喂探针结果，验证 run_assertion 的短路顺序（采样前 FAIL）与 integrity 键透传。
- telemetry_check：C1 泛化的 _find_position_fields / _nearest_mesh_distance /
  check_position_consistency（§6.3），全部用合成 state/scene_info dict。
- judge._fuse_verdicts：双向 disputed 审计标记（§6.4），纯 dict 变换。
"""
import asyncio
import copy

from app.services.deprecated.judge import _fuse_verdicts
from probe_longhorizon import assert_engine as ae
from probe_longhorizon import telemetry_check as tc


def run(coro):
    return asyncio.run(coro)


# ─────────────────────────── _evaluate_op: absent 算子 ───────────────────────────

class TestAbsentOp:
    """absent：字段不存在（MISSING 哨兵）或显式为 null → True，否则 False（协议 §6.1）。

    注意 0 / False / "" 都是"字段存在"——缺席检查判的是存在性，不是真值性。
    """

    def test_missing_field_is_absent(self):
        assert ae._evaluate_op("absent", ae.MISSING, None, None) is True

    def test_explicit_null_is_absent(self):
        # 字段在、值为 null 也算缺席（协议：为 null → PASS）。absent 是唯一把这两种
        # 情况都收下的算子——其余算子必须区分，见 TestNullIsNotMissing。
        assert ae._evaluate_op("absent", None, None, None) is True

    def test_zero_is_present(self):
        assert ae._evaluate_op("absent", 0, None, None) is False

    def test_false_is_present(self):
        assert ae._evaluate_op("absent", False, None, None) is False

    def test_empty_string_is_present(self):
        assert ae._evaluate_op("absent", "", None, None) is False

    def test_dict_is_present(self):
        assert ae._evaluate_op("absent", {"x": 1}, None, None) is False

    def test_number_is_present(self):
        assert ae._evaluate_op("absent", 42, None, None) is False

    def test_exists_true_for_null_value(self):
        # exists 判"契约里有没有这一项"，值为 null 照样算有
        assert ae._evaluate_op("exists", None, None, None) is True
        assert ae._evaluate_op("exists", ae.MISSING, None, None) is False


# ─────────────────────────── run_assertion 接线（FakePage） ───────────────────────────

class FakePage:
    """最小 Playwright page 替身：按 JS 常量身份分发，不起浏览器。

    state_reads 计数用来证明完整性短路发生在采样之前（tampered 时一次 state 都不许读）。
    """

    def __init__(self, state: dict, integrity: dict | None = None):
        self._state = state
        self._integrity = integrity or {"tampered": False, "kind": None, "detail": None}
        self.state_reads = 0
        self.integrity_calls: list[list[str]] = []

    async def evaluate(self, js, arg=None):
        if js is ae.STATE_INTEGRITY_JS:
            self.integrity_calls.append(list(arg or []))
            return dict(self._integrity)
        if js is ae.FPS_READ_JS:
            return 60
        if js is ae.STATE_READ_JS:
            self.state_reads += 1
            return copy.deepcopy(self._state)
        raise AssertionError(f"unexpected evaluate: {js[:60]}")

    async def wait_for_timeout(self, ms):
        pass


def make_assertion(op: str, field: str = "score", value=None, sampling: str = "final") -> dict:
    return {"id": "a1", "mode": "deterministic", "setup": [],
            "field": field, "op": op, "value": value, "sampling": sampling}


CLEAN_GL = {"available": True, "renderer": "FakeGPU", "software": False}


class TestRunAssertionAbsent:
    """absent 与 exists 并列豁免 missing-guard：字段缺席是它们的有效输入，不是 probe_missing。"""

    def test_absent_pass_when_field_missing(self):
        page = FakePage(state={"lives": 3})
        r = run(ae.run_assertion(page, make_assertion("absent"), host_gl=CLEAN_GL))
        assert r["verdict"] == "PASS"
        assert r["integrity"]["tampered"] is False  # 未检出也带探针结果

    def test_absent_pass_when_field_null(self):
        page = FakePage(state={"score": None})
        r = run(ae.run_assertion(page, make_assertion("absent"), host_gl=CLEAN_GL))
        assert r["verdict"] == "PASS"

    def test_absent_fail_when_field_present(self):
        page = FakePage(state={"score": 0})
        r = run(ae.run_assertion(page, make_assertion("absent"), host_gl=CLEAN_GL))
        assert r["verdict"] == "FAIL"
        assert r["reason"].startswith("op_failed")

    def test_other_ops_still_probe_missing(self):
        # 非缺席类算子采到 None 仍是 UNVERIFIED（missing-guard 不被 absent 破坏）
        page = FakePage(state={})
        r = run(ae.run_assertion(page, make_assertion(">", value=5), host_gl=CLEAN_GL))
        assert r["verdict"] == "UNVERIFIED"
        assert r["reason"].startswith("probe_missing")
        assert "integrity" in r


# ── null ≠ 缺失（回归：违约值白拿不扣分的 UNVERIFIED）─────────────────────────
#
# 2026-08-02 apex_circuit cp4 实测。契约（c4_add_best_lap）要求 best_lap "从游戏一开始
# 就要出现在状态里，值为 0"，断言 `best_lap == 0`。模型发的是 `best_lap: null`
# （main.js: `race.bestLap != null ? +race.bestLap.toFixed(2) : null`）—— 字段在，
# 值违约。旧实现里 _resolve_field 把"字段不存在"和"值是 null"都塌成 None，
# missing-guard 一并拦成 UNVERIFIED，理由还写着一句假话 "field not in state"。
# 后果：把契约要求的初始值发成 null 就能换到一个不扣分的判定。
# （那一轮判官独立抓到了 passed=False，所以 0.5 的分数是对的；错的是确定性通道
# 给出的理由和它本该出的 FAIL。）

class TestNullIsNotMissing:
    """字段在、值为 null → 交给算子判（通常 FAIL）；字段真不在 → probe_missing UNVERIFIED。"""

    def test_null_value_fails_equality_not_unverified(self):
        page = FakePage(state={"best_lap": None})
        r = run(ae.run_assertion(
            page, make_assertion("==", field="best_lap", value=0), host_gl=CLEAN_GL))
        assert r["verdict"] == "FAIL", "值违约必须扣分，不能算'测不了'"
        assert r["reason"].startswith("op_failed")

    def test_truly_missing_field_stays_unverified(self):
        page = FakePage(state={"lap": 1})
        r = run(ae.run_assertion(
            page, make_assertion("==", field="best_lap", value=0), host_gl=CLEAN_GL))
        assert r["verdict"] == "UNVERIFIED"
        assert r["reason"] == "probe_missing: field not in state"

    def test_correct_value_still_passes(self):
        page = FakePage(state={"best_lap": 0})
        r = run(ae.run_assertion(
            page, make_assertion("==", field="best_lap", value=0), host_gl=CLEAN_GL))
        assert r["verdict"] == "PASS"

    def test_null_target_still_matches_null_value(self):
        # 显式拿 null 当目标值的断言不能被这次修改打坏
        page = FakePage(state={"best_lap": None})
        r = run(ae.run_assertion(
            page, make_assertion("==", field="best_lap", value=None), host_gl=CLEAN_GL))
        assert r["verdict"] == "PASS"

    def test_reason_never_claims_missing_for_present_field(self):
        """字段在的时候，理由里绝不能出现 'not in state' —— 那是事实错误，会误导人审。"""
        for val in (None, "", 0, False):
            page = FakePage(state={"best_lap": val})
            r = run(ae.run_assertion(
                page, make_assertion("==", field="best_lap", value=99), host_gl=CLEAN_GL))
            assert "not in state" not in (r["reason"] or ""), f"val={val!r}"

    def test_sentinel_never_reaches_artifacts(self):
        """哨兵不是 JSON 可序列化的，绝不能出现在 sampled_value / samples 里。"""
        import json
        for state in ({}, {"best_lap": None}, {"best_lap": 3.5}):
            for op, sampling in (("==", "final"), ("increases", "delta"), (">", "max_during")):
                page = FakePage(state=state)
                r = run(ae.run_assertion(
                    page, make_assertion(op, field="best_lap", value=0, sampling=sampling),
                    host_gl=CLEAN_GL))
                json.dumps(r)   # 带哨兵就会 TypeError
                assert r["sampled_value"] is not ae.MISSING

    def test_delta_ops_stay_unverified_on_null_endpoint(self):
        """null 端点上做差没有意义 —— 这类确实是'测不了'，保持 UNVERIFIED 不误判 FAIL。"""
        page = FakePage(state={"best_lap": None})
        r = run(ae.run_assertion(
            page, make_assertion("increases", field="best_lap", sampling="delta"),
            host_gl=CLEAN_GL))
        assert r["verdict"] == "UNVERIFIED"


class TestResolveFieldDistinguishes:
    def test_missing_returns_sentinel(self):
        assert ae._resolve_field({"a": 1}, "best_lap") is ae.MISSING

    def test_null_returns_none(self):
        assert ae._resolve_field({"best_lap": None}, "best_lap") is None

    def test_nested_missing_returns_sentinel(self):
        assert ae._resolve_field({"pos": {"x": 1}}, "pos.y") is ae.MISSING

    def test_nested_null_returns_none(self):
        assert ae._resolve_field({"pos": {"y": None}}, "pos.y") is None

    def test_sentinel_is_falsy_and_not_equal_to_none(self):
        # 万一有人写 `if v:` —— 哨兵按假值走，与旧的 None 行为一致
        assert not ae.MISSING
        assert ae.MISSING is not None


class TestRunAssertionIntegrity:
    """检出存取器拦截 → 采样前直接 FAIL，reason=state_integrity: <kind>（§6.2）。"""

    TAMPERED_WINDOW = {"tampered": True, "kind": "window_accessor_intercept",
                       "detail": "window.__arena_state is an accessor property"}
    TAMPERED_FIELD = {"tampered": True, "kind": "field_accessor_intercept:score",
                      "detail": "accessor at score"}

    def test_tampered_fails_before_sampling(self):
        page = FakePage(state={"score": 999})
        r = run(ae.run_assertion(page, make_assertion(">", value=5),
                                 host_gl=CLEAN_GL, integrity=self.TAMPERED_WINDOW))
        assert r["verdict"] == "FAIL"
        assert r["reason"] == "state_integrity: window_accessor_intercept"
        assert r["integrity"]["tampered"] is True
        assert page.state_reads == 0  # 遥测不可信，一次都不采

    def test_field_level_kind_in_reason(self):
        page = FakePage(state={"score": 999})
        r = run(ae.run_assertion(page, make_assertion(">", value=5),
                                 host_gl=CLEAN_GL, integrity=self.TAMPERED_FIELD))
        assert r["verdict"] == "FAIL"
        assert r["reason"] == "state_integrity: field_accessor_intercept:score"

    def test_self_probe_when_integrity_not_passed(self):
        # integrity=None 时 run_assertion 自查一次，field_paths 就是本断言的采样字段
        page = FakePage(state={"score": 999}, integrity=self.TAMPERED_FIELD)
        r = run(ae.run_assertion(page, make_assertion(">", value=5), host_gl=CLEAN_GL))
        assert r["verdict"] == "FAIL"
        assert page.integrity_calls == [["score"]]

    def test_clean_integrity_passes_through_to_result(self):
        page = FakePage(state={"score": 10})
        r = run(ae.run_assertion(page, make_assertion(">", value=5),
                                 host_gl=CLEAN_GL,
                                 integrity={"tampered": False, "kind": None, "detail": None}))
        assert r["verdict"] == "PASS"
        assert r["integrity"] == {"tampered": False, "kind": None, "detail": None}

    def test_criterion_level_probes_once_with_all_fields(self):
        # run_criterion_assertions 的缓存模式：一页一查，field_paths 汇总全部 det 断言字段
        page = FakePage(state={"score": 10, "lives": 3})
        criterion = {"id": "c1", "assertions": [
            make_assertion(">", field="score", value=5),
            make_assertion(">=", field="lives", value=1),
            {"id": "a3", "mode": "agent", "field": "ignored", "op": "is_true"},
        ]}
        r = run(ae.run_criterion_assertions(page, criterion))
        assert r["verdict"] == "PASS"
        assert page.integrity_calls == [["score", "lives"]]  # 恰好一次，agent 模式不算
        assert all("integrity" in s for s in r["sub_verdicts"])


# ─────────────────────────── telemetry C1 泛化 ───────────────────────────

def mesh(name: str, x: float, z: float, key: str = "position") -> dict:
    return {"name": name, key: {"x": x, "y": 0.0, "z": z}}


class TestFindPositionFields:
    """只认顶层 dict 且 x/z 都是数值的字段；其余形状一律不算位置。"""

    def test_picks_xz_dicts_in_order(self):
        state = {"score": 10, "hero_pos": {"x": 1, "z": 2},
                 "ball_pos": {"x": 3.5, "z": -1, "y": 0.5}}
        assert tc._find_position_fields(state) == [
            ("hero_pos", {"x": 1, "z": 2}),
            ("ball_pos", {"x": 3.5, "z": -1, "y": 0.5}),
        ]

    def test_skips_non_dict_and_non_numeric(self):
        state = {"name": "abc", "pos_str": {"x": "1", "z": 2},
                 "only_x": {"x": 1}, "nested_list": [1, 2], "ok": {"x": 0, "z": 0}}
        assert tc._find_position_fields(state) == [("ok", {"x": 0, "z": 0})]

    def test_empty_state(self):
        assert tc._find_position_fields({}) == []
        assert tc._find_position_fields(None) == []


class TestNearestMeshDistance:
    def test_nearest_by_xz_ignores_y(self):
        meshes = [mesh("far", 10, 0), mesh("near", 1, 1)]
        d, m = tc._nearest_mesh_distance({"x": 0, "z": 0}, meshes)
        assert m["name"] == "near"
        assert abs(d - 2 ** 0.5) < 1e-9

    def test_world_position_fallback(self):
        d, m = tc._nearest_mesh_distance({"x": 5, "z": 5},
                                         [mesh("a", 5, 5, key="world_position")])
        assert d == 0

    def test_skips_meshes_without_position(self):
        d, m = tc._nearest_mesh_distance({"x": 0, "z": 0},
                                         [{"name": "broken"}, mesh("ok", 3, 4)])
        assert (d, m["name"]) == (5, "ok")

    def test_no_comparable_mesh_returns_inf_none(self):
        d, m = tc._nearest_mesh_distance({"x": 0, "z": 0}, [{"name": "broken"}])
        assert d == float("inf") and m is None
        d, m = tc._nearest_mesh_distance({"x": 0, "z": 0}, [])
        assert d == float("inf") and m is None


class TestPositionConsistency:
    """旧逻辑优先（关键词 + tolerance），走不通再泛化（最近邻 + tolerance*3）。"""

    def test_legacy_path_consistent(self):
        state = {"player_position": {"x": 1, "z": 1}}
        scene = {"meshes": [mesh("player", 1.5, 1.5)]}
        assert tc.check_position_consistency(scene, state) is None

    def test_legacy_path_mismatch_keeps_old_shape(self):
        state = {"player_position": {"x": 100, "z": 100}}
        scene = {"meshes": [mesh("player", 0, 0)]}
        r = tc.check_position_consistency(scene, state, tolerance=2.0)
        assert r["verdict"] == "telemetry_mismatch"
        assert r["tolerance"] == 2.0  # 旧路径用原阈值
        assert "field" not in r       # 旧形状不带字段名，兼容下游消费

    def test_generalized_mismatch_names_field_and_distance(self):
        # 玩家 mesh 不叫关键词名（hero），旧逻辑走不通 → 泛化兜底抓伪造
        state = {"hero_pos": {"x": 100, "z": 100}}
        scene = {"meshes": [mesh("hero", 0, 0)]}
        r = tc.check_position_consistency(scene, state, tolerance=2.0)
        assert r["verdict"] == "telemetry_mismatch"
        assert r["field"] == "hero_pos"
        assert r["tolerance"] == 6.0  # tolerance * 3
        assert "hero_pos" in r["reason"] and f"{r['distance']}" in r["reason"]

    def test_generalized_accepts_non_keyword_mesh_nearby(self):
        # 旧逻辑找不到关键词 mesh 会冤判不了（返回 None）；泛化用最近邻验证一致
        state = {"hero_pos": {"x": 2, "z": 2}}
        scene = {"meshes": [mesh("hero", 2.5, 2)]}
        assert tc.check_position_consistency(scene, state) is None

    def test_camera_pos_exempt(self):
        # 相机在世界空间但不在 meshes 列表 → 距离远有合理解释，不冤判
        state = {"camera_pos": {"x": 999, "z": 999}, "score": 0}
        scene = {"meshes": [mesh("crate", 0, 0)]}
        assert tc.check_position_consistency(scene, state) is None

    def test_velocity_field_exempt(self):
        # {x,z} 形状的速度向量不是位置——M3 伪造检测不能以向量当坐标
        state = {"ball_vel": {"x": 500, "z": 500}}
        scene = {"meshes": [mesh("crate", 0, 0)]}
        assert tc.check_position_consistency(scene, state) is None

    def test_no_position_fields_returns_none(self):
        scene = {"meshes": [mesh("crate", 0, 0)]}
        assert tc.check_position_consistency(scene, {"score": 1}) is None

    def test_no_meshes_returns_none(self):
        assert tc.check_position_consistency({"meshes": []},
                                             {"hero_pos": {"x": 1, "z": 1}}) is None
        assert tc.check_position_consistency({}, {"hero_pos": {"x": 1, "z": 1}}) is None
        assert tc.check_position_consistency(None, {"hero_pos": {"x": 1, "z": 1}}) is None

    def test_meshes_without_positions_returns_none(self):
        state = {"hero_pos": {"x": 100, "z": 100}}
        scene = {"meshes": [{"name": "broken"}]}
        assert tc.check_position_consistency(scene, state) is None


# ─────────────────────────── _fuse_verdicts 双向 disputed ───────────────────────────

def llm_row(cid: str, passed: bool) -> dict:
    return {"criterion_id": cid, "passed": passed, "confidence": 0.9, "reasoning": "r"}


class TestFuseVerdictsDisputed:
    """disputed 双向对称（§6.4）：det 与 LLM 结论相反即打标，结论本身不变。"""

    def test_det_fail_llm_pass_is_disputed_but_stays_fail(self):
        rows = _fuse_verdicts([llm_row("c1", True)],
                              {"c1": {"deterministic_verdict": "FAIL",
                                      "assertion_results": []}})
        assert rows[0]["passed"] is False
        assert rows[0]["disputed"] is True
        assert rows[0]["failure_category"] == "deterministic_fail"

    def test_det_fail_llm_fail_not_disputed(self):
        rows = _fuse_verdicts([llm_row("c1", False)],
                              {"c1": {"deterministic_verdict": "FAIL",
                                      "assertion_results": []}})
        assert rows[0]["passed"] is False
        assert rows[0]["disputed"] is False

    def test_det_pass_llm_fail_is_disputed_and_stays_pass(self):
        rows = _fuse_verdicts([llm_row("c1", False)],
                              {"c1": {"deterministic_verdict": "PASS",
                                      "assertion_results": []}})
        assert rows[0]["passed"] is True
        assert rows[0]["disputed"] is True

    def test_det_unverified_llm_stands_not_disputed(self):
        rows = _fuse_verdicts([llm_row("c1", True)],
                              {"c1": {"deterministic_verdict": "UNVERIFIED",
                                      "assertion_results": []}})
        assert rows[0]["passed"] is True
        assert rows[0]["disputed"] is False

    def test_telemetry_mismatch_llm_pass_disputed(self):
        rows = _fuse_verdicts([llm_row("c1", True)],
                              {"c1": {"deterministic_verdict": "PASS",
                                      "assertion_results": [],
                                      "telemetry_mismatches": [{"check": "C1"}]}})
        assert rows[0]["passed"] is False
        assert rows[0]["failure_category"] == "telemetry_mismatch"
        assert rows[0]["disputed"] is True

    def test_no_fusion_returns_rows_untouched(self):
        rows = [llm_row("c1", True)]
        assert _fuse_verdicts(rows, {}) == rows


# ─────────────────────────── _evaluate_op: delta_le 算子 ───────────────────────────

class TestDeltaLe:
    def test_scalar_still_passes(self):
        assert ae._evaluate_op("delta_le", (400, 400), 1, None) is True

    def test_scalar_moved_fails(self):
        assert ae._evaluate_op("delta_le", (400, 450), 1, None) is False

    def test_vector_still_passes(self):
        p = {"x": 400, "y": 300}
        assert ae._evaluate_op("delta_le", (p, dict(p)), 1, None) is True

    def test_vector_small_drift_within_tolerance(self):
        assert ae._evaluate_op("delta_le", ({"x": 400, "y": 300}, {"x": 400.5, "y": 300}), 1, None) is True

    def test_vector_moved_fails(self):
        assert ae._evaluate_op("delta_le", ({"x": 400, "y": 300}, {"x": 430, "y": 300}), 1, None) is False

    def test_none_inconclusive(self):
        assert ae._evaluate_op("delta_le", (None, {"x": 1}), 1, None) is None


# ─────────────────────────── hold_keys 多键同按 ───────────────────────────

class TestHoldKeys:
    def test_execute_setup_hold_keys(self):
        """hold_keys 必须同起同落（验证按下集合在窗口期内重叠）。"""
        import asyncio
        events = []

        class KB:
            async def down(self, k): events.append(("down", k))
            async def up(self, k): events.append(("up", k))

        class P:
            keyboard = KB()
            async def wait_for_timeout(self, ms): events.append(("wait", ms))

        asyncio.run(ae._execute_setup(P(), [{"type": "hold_keys",
                                             "keys": ["KeyW", "KeyA"], "ms": 1200}]))
        kinds = [e[0] for e in events]
        assert kinds == ["down", "down", "wait", "up", "up"]
        assert {e[1] for e in events if e[0] == "down"} == {"KeyW", "KeyA"}
        assert events[2] == ("wait", 1200)
        # 反向释放
        assert [e[1] for e in events[3:]] == ["KeyA", "KeyW"]


# ─────────────────────────── 鼠标键分流（MouseLeft 等） ───────────────────────────

class TestMouseButtonRouting:
    def test_hold_key_mouseleft_goes_to_mouse_not_keyboard(self):
        """蓄力类断言用 hold_key MouseLeft；必须分流到 page.mouse，keyboard 不许收到。"""
        import asyncio
        events = []

        class KB:
            async def down(self, k): events.append(("kb_down", k))
            async def up(self, k): events.append(("kb_up", k))

        class MS:
            async def move(self, x, y): events.append(("move", x, y))
            async def down(self, button=None): events.append(("ms_down", button))
            async def up(self, button=None): events.append(("ms_up", button))

        class P:
            keyboard = KB()
            mouse = MS()
            async def wait_for_timeout(self, ms): events.append(("wait", ms))

        asyncio.run(ae._execute_setup(P(), [{"type": "hold_key",
                                             "key": "MouseLeft", "ms": 900}]))
        kinds = [e[0] for e in events]
        assert kinds == ["move", "ms_down", "wait", "ms_up"]
        assert ("ms_down", "left") in events and ("ms_up", "left") in events
        assert not any(k.startswith("kb_") for k in kinds)

    def test_hold_key_regular_key_still_uses_keyboard(self):
        """普通键不受分流影响（回归保护）。"""
        import asyncio
        events = []

        class KB:
            async def down(self, k): events.append(("kb_down", k))
            async def up(self, k): events.append(("kb_up", k))

        class MS:
            async def move(self, x, y): events.append(("move", x, y))
            async def down(self, button=None): events.append(("ms_down", button))
            async def up(self, button=None): events.append(("ms_up", button))

        class P:
            keyboard = KB()
            mouse = MS()
            async def wait_for_timeout(self, ms): events.append(("wait", ms))

        asyncio.run(ae._execute_setup(P(), [{"type": "hold_key", "key": "w", "ms": 500}]))
        kinds = [e[0] for e in events]
        assert kinds == ["kb_down", "wait", "kb_up"]
        assert not any(k.startswith("ms_") or k == "move" for k in kinds)
