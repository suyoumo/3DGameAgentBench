from scripts.t012_collision_probe import summarize


def sample(t, distance, *, lock=None, enemy_status="afloat", full=True):
    ids = ("player", "enemy", "consort", "sloop")
    ships = [{
        "id": name, "side": "friendly" if name in {"player", "consort"} else "enemy",
        "x": x, "z": 0, "hull": 60, "locked": bool(lock and name in lock),
        "status": enemy_status if name == "enemy" else "afloat",
        "defeated": name == "enemy" and enemy_status != "afloat",
        "sail": "full" if full else "half",
    } for name, x in zip(ids, (0, distance, 40, 80))]
    return {"host": t * 1.5, "state": {
        "sim": t, "phase": "playing", "ships": ships,
        "lock": {"attacker": lock[0], "defender": lock[1]} if lock else None,
    }}


def summary(*samples, errors=()):
    return summarize({"build": "opus", "samples": samples, "errors": errors})


def test_point_counterexample_needs_no_three_approach_coverage():
    report = summary(sample(1, 3.98))
    assert report["status"] == "FAIL"
    assert report["violations"][0]["pair"] == ["enemy", "player"]
    assert report["episodes"] == []


def test_borderline_rounding_is_neither_violation_nor_pass():
    report = summary(sample(1, 3.99), sample(1.2, 4.0))
    assert report["status"] == "UNKNOWN"
    assert len(report["threshold_ambiguous"]) == 2


def test_boarding_is_a_pair_exemption_not_a_global_switch():
    report = summary(sample(1, 3.5, lock=("player", "enemy")))
    assert report["status"] == "UNKNOWN"
    assert report["boarding_below_floor"] == 1

    report = summary(sample(1, 3.5, lock=("player", "sloop")))
    assert report["status"] == "FAIL"
    assert report["boarding_below_floor"] == 0


def test_non_active_ship_and_unknown_lock_do_not_count_as_violations():
    captured = sample(1, 3, enemy_status="captured")
    assert summary(captured)["out_below_floor"] == 1

    missing = sample(1, 3)
    del missing["state"]["lock"]
    assert summary(missing)["reason"] == "capture_incomplete"


def test_three_approaches_are_not_three_samples_or_continuous_proof():
    report = summary(*(sample(.2 * i, d) for i, d in enumerate((17, 14, 12, 11, 18, 13, 17, 14))))
    assert [item["sample"] for item in report["episodes"]] == [1, 5, 7]
    assert report["status"] == "UNKNOWN"
    assert report["reason"] == "samples_do_not_prove_continuous_separation"


def test_near_after_a_gap_is_not_a_bound_approach():
    report = summary(sample(1, 16), sample(2, 13), sample(2.2, 14))
    assert report["episodes"] == []
    assert report["max_game_gap"] == 1


def test_no_full_sail_intersection_is_measured_but_not_a_full_sail_approach():
    report = summary(sample(1, 16), sample(1.2, 13, full=False))
    assert report["episodes"] == []
    assert len(report["encounters"]) == 1
    assert report["minima"][0]["distance"] == 13


def test_regular_subsampling_can_hide_a_real_counterexample():
    dense = [sample(i * .2, d) for i, d in enumerate((8, 6, 3, 5, 8, 10, 12))]
    assert summary(*dense)["status"] == "FAIL"
    reduced = summary(*dense[::3])
    assert reduced["status"] == "UNKNOWN"
    assert reduced["violations"] == []
