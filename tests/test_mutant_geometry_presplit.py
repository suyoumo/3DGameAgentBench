"""Unit tests for Code4Scene-inspired physical safety checks, pre-build atom presplit,
and GameLogicBench-inspired mutant calibration helpers.
"""
from __future__ import annotations

import json
from pathlib import Path

from app.services.lean_assertion import physical_safety, presplit
from scripts import calibrate_mutant_recall as mutant


def test_physical_safety_detects_floating_and_supported_objects():
    measurement = {
        "objects": [
            {"name": "ground", "path": "scene/ground", "position": [0, -0.5, 0], "size": [20, 1, 20], "visible": True},
            {"name": "crate_ok", "path": "scene/crate_ok", "position": [0, 0.5, 0], "size": [1, 1, 1], "visible": True},
            {"name": "ball_stacked", "path": "scene/ball_stacked", "position": [0, 1.25, 0], "size": [0.5, 0.5, 0.5], "visible": True},
            {"name": "lamp_floating", "path": "scene/lamp_floating", "position": [4, 2.0, 0], "size": [0.5, 0.5, 0.5], "visible": True},
        ]
    }
    ok = physical_safety.check_floating(measurement, target_substrings=["crate_ok", "ball_stacked"])
    assert ok["status"] == "PASS"
    assert ok["floating_count"] == 0

    bad = physical_safety.check_floating(measurement, target_substrings=["lamp_floating"])
    assert bad["status"] == "FAIL"
    assert bad["floating_count"] == 1
    assert bad["floating"][0]["name"] == "lamp_floating"
    assert bad["floating"][0]["gap"] > 1.5


def test_physical_safety_detects_solid_interpenetration():
    measurement = {
        "objects": [
            {"name": "player", "path": "scene/player", "position": [0, 1, 0], "size": [1, 2, 1], "visible": True},
            {"name": "wall_hit", "path": "scene/wall_hit", "position": [0.6, 1, 0], "size": [1, 2, 1], "visible": True},
            {"name": "wall_far", "path": "scene/wall_far", "position": [5.0, 1, 0], "size": [1, 2, 1], "visible": True},
        ]
    }
    hit = physical_safety.check_interpenetration(
        measurement, group_a_substrings=["player"], group_b_substrings=["wall_hit"])
    assert hit["status"] == "FAIL"
    assert hit["intersection_count"] == 1
    assert hit["intersections"][0]["min_penetration"] > 0.3

    clear = physical_safety.check_interpenetration(
        measurement, group_a_substrings=["player"], group_b_substrings=["wall_far"])
    assert clear["status"] == "PASS"


def test_physical_safety_returns_unknown_when_scene_unavailable():
    res = physical_safety.physical_safety_report({"error": "no THREE.Scene reachable", "objects": []})
    assert res["status"] == "UNKNOWN"
    assert res["floating"]["unknown_reason"] == "geometry_unavailable"


def test_presplit_partitions_source_visual_geometry_and_general_atoms():
    spec = {
        "detailed_rubrics": {
            "rubrics": [{
                "criterion_id": "C1",
                "atoms": [
                    {"id": "a_src", "contract": {"evidence": [{"kind": "source"}]}},
                    {"id": "a_img", "contract": {"evidence": [{"kind": "image"}]}},
                    {"id": "a_geo", "contract": {"evidence": [{"kind": "geometry"}, {"kind": "image"}]}},
                    {"id": "a_mix", "contract": {"evidence": [{"kind": "state"}, {"kind": "image"}]}},
                ],
            }]
        }
    }
    summary = presplit.presplit_summary(spec)
    assert summary["counts"] == {"source_only": 1, "pure_visual": 1, "geometry": 1, "general_scene": 1}
    assert summary["source_only_atoms"] == ["a_src"]
    assert summary["pure_visual_atoms"] == ["a_img"]
    assert summary["geometry_atoms"] == ["a_geo"]


def test_mutant_html_and_calibration_summary(tmp_path):
    src = tmp_path / "game"
    src.mkdir()
    (src / "index.html").write_text("<html><head><title>G</title></head><body><canvas></canvas></body></html>")
    mutated = mutant.materialize_mutant(src, "index.html", "blank_canvas", tmp_path / "mut")
    text = mutated.read_text()
    assert "__mutant_blank" in text and "display: none" in text

    summary = mutant.summarize_calibration([
        {"mutant_status": "FAIL"},
        {"mutant_status": "FAIL"},
        {"mutant_status": "UNKNOWN"},
        {"mutant_status": "PASS"},
    ])
    assert summary["caught_fail"] == 2
    assert summary["false_pass"] == 1
    assert summary["abstained_unknown"] == 1
    assert summary["fail_recall_overall"] == 0.5
    assert summary["fail_recall_among_decided"] == round(2 / 3, 4)
    assert summary["false_pass_rate"] == 0.25
