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
