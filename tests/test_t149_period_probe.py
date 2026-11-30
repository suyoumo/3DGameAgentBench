from math import cos, pi

import pytest

from scripts.t149_period_probe import measure_period


def trace(period_ms=4000, duration_ms=16000):
    def stamp(t):
        return {"monotonic_ms": t}

    return {
        "preparation": {"expression": "null", "validated": True},
        "actions": [
            {"action": {"kind": "press", "key": "Enter"}},
            {"action": {"kind": "wait"}, "host_start": stamp(0), "host_end": stamp(duration_ms)},
        ],
        "samples": [{
            "stage": "sample", "action_index": 1, "t_ms": 42,
            "state": {"phase": "playing", "wind": True, "bridgeLoad": 0,
                      "z": 1 - cos(2 * pi * t / period_ms)},
            "capture": {"observation": {"host_start": stamp(t), "host_end": stamp(t + 1)}},
        } for t in range(0, duration_ms, 50)],
    }


@pytest.mark.parametrize(("period", "status"), [(1900, "FAIL"), (3500, "UNKNOWN"), (4000, "PASS"),
                                                 (4500, "UNKNOWN"), (5200, "FAIL")])
def test_period_uses_host_bounds_not_generic_event_time(period, status):
    measured = measure_period(trace(period))
    assert measured["status"] == status
    assert measured["period_bounds_ms"][0] <= period <= measured["period_bounds_ms"][1]


def test_sampled_plateau_is_one_peak_and_not_an_endpoint():
    row = trace()
    for index in (40, 120, 200, 280):
        row["samples"][index + 1]["state"]["z"] = 2
    result = measure_period(row)
    assert result["status"] == "PASS"
    assert result["peak_sample_ranges"] == [[40, 41], [120, 121], [200, 201], [280, 281]]
    row["samples"][0]["state"]["z"] = 0.005
    assert len(measure_period(row)["peak_sample_ranges"]) == 4


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("bridgeLoad", None, "unloaded_bridge_not_established"),
    ("bridgeLoad", 1, "unloaded_bridge_not_established"),
    ("wind", False, "wind_or_playing_window_not_established"),
    ("z", float("nan"), "missing_particle_z"),
])
def test_incomplete_window_stays_unknown(field, value, reason):
    row = trace()
    row["samples"][100]["state"][field] = value
    assert measure_period(row) == {"status": "UNKNOWN", "reason": reason}


def test_started_but_only_two_peaks_stays_unknown():
    result = measure_period(trace(duration_ms=7500))
    assert result == {"status": "UNKNOWN", "reason": "insufficient_peaks", "peak_count": 2}


def test_slow_sampling_and_unstarted_game_are_not_product_failure():
    row = trace()
    del row["samples"][28:35]
    assert measure_period(row)["reason"] == "sampling_gap"
    del row["actions"][0]
    assert measure_period(row)["reason"] == "missing_native_start_or_wait"


def test_small_reversal_does_not_create_extra_cycles():
    row = trace()
    row["samples"][39]["state"]["z"] = 2.01
    row["samples"][40]["state"]["z"] = 1.99
    assert measure_period(row)["reason"] == "ambiguous_peaks"
