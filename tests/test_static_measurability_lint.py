import pytest

from scripts.static_measurability_lint import lint_atom, SEVERITY


def test_t068_video_with_frame_alternative_is_acquisition_risk_not_impossibility():
    atom = {"dimension": "VISUAL", "template": {}, "contract": {
        "evidence": [{"kind": "video", "requirement": "实际游戏录像，或带时间戳截图序列"}],
        "observation": {},
    }}
    findings = lint_atom(atom)
    assert findings and all(SEVERITY[rule] == "MED" for rule, _ in findings)
    assert "VIDEO_REQUIRES_FRAMES" in {rule for rule, _ in findings}


def test_missing_clock_is_still_reported_independently_of_video_transport():
    atom = {"dimension": "VISUAL", "template": {"temporal_mode": "duration"},
            "contract": {"evidence": [{"kind": "video", "requirement": "时间序列"}], "observation": {}}}
    rules = {rule for rule, _ in lint_atom(atom)}
    assert rules == {"VIDEO_REQUIRES_FRAMES", "TEMPORAL_NO_CLOCK"}


@pytest.mark.parametrize(("expected", "start"), [
    ("T ∈ [3.5, 4.5] s。", "桥 2 无载、风持续；采样覆盖至少 3 个连续峰值。"),
    ("任意时刻未处于接舷锁定的舰对中心距不小于 4 单位", "正常交战阶段"),
    ("Keep clear at all times", "Player is racing"),
])
def test_explicit_interval_prose_without_metadata_is_flagged(expected, start):
    atom = {"template": {"temporal_mode": None, "throughout": False},
            "contract": {"expected": expected, "observation": {"start": start}}}
    assert [rule for rule, _ in lint_atom(atom)] == ["UNBOUND_TEMPORAL_PROSE"]
    atom["template"]["temporal_mode"] = "interval"
    atom["contract"]["observation"]["clock"] = "game simulation"
    assert not lint_atom(atom)


def test_point_after_an_interval_is_not_flagged_by_duration_words():
    atom = {"template": {}, "contract": {"expected": "After 3 seconds, the count is 1.",
                                          "observation": {"start": "观察风持续时的状态"}}}
    assert not lint_atom(atom)
