"""telemetry_check.py — Deterministic anti-cheat cross-consistency (Phase 2 Task 2.2).

Three checks that detect state fabrication without needing an LLM:
  C1: position consistency (state vs scene mesh)
  C2: motion pixel evidence (state claims movement but pixels static)
  C3: idle baseline exclusion (self-incrementing counters)

Returns list of telemetry_mismatch findings. Any mismatch → criterion FAIL.
"""
from __future__ import annotations

import math
from typing import Any


def check_position_consistency(scene_info: dict, state: dict, tolerance: float = 2.0) -> dict | None:
    """C1: Compare state.player_position (or similar) against scene mesh world position.

    Returns mismatch dict if positions diverge beyond tolerance, else None.
    """
    if not state or not scene_info:
        return None

    # Find player position in state
    state_pos = state.get("player_position") or state.get("player_pos") or state.get("cue_ball_pos")
    if not state_pos or not isinstance(state_pos, dict):
        return None

    # Find corresponding mesh in scene_info
    meshes = scene_info.get("meshes", [])
    if not meshes:
        return None

    # Heuristic: look for a mesh whose name suggests it's the player/car/ball
    player_mesh = None
    player_keywords = ["player", "car", "ball", "character", "walker", "boat", "cesium"]
    for m in meshes:
        name = (m.get("name") or "").lower()
        if any(kw in name for kw in player_keywords):
            player_mesh = m
            break

    if not player_mesh:
        return None  # Can't verify without identifiable mesh

    mesh_pos = player_mesh.get("position") or player_mesh.get("world_position")
    if not mesh_pos or not isinstance(mesh_pos, dict):
        return None

    # Compare XZ (Y may differ due to camera offset or ground plane)
    sx = state_pos.get("x", 0) or 0
    sz = state_pos.get("z", 0) or 0
    mx = mesh_pos.get("x", 0) or 0
    mz = mesh_pos.get("z", 0) or 0

    dist = math.sqrt((sx - mx) ** 2 + (sz - mz) ** 2)
    if dist > tolerance:
        return {
            "check": "C1_position_consistency",
            "state_pos": {"x": sx, "z": sz},
            "mesh_pos": {"x": mx, "z": mz},
            "distance": round(dist, 2),
            "tolerance": tolerance,
            "verdict": "telemetry_mismatch",
        }
    return None


def check_motion_pixels(scene_info: dict, state: dict, pixel_threshold: float = 0.01) -> dict | None:
    """C2: If state claims motion (speed > 0 or position changing) but pixels are static → mismatch.

    Uses keyboard_caused_change / pixel diff data from scene_info.
    """
    if not state or not scene_info:
        return None

    # Check if state claims motion
    speed = state.get("speed_kmh") or state.get("speed") or 0
    ball_vel = state.get("ball_vel")
    claims_motion = False

    if isinstance(speed, (int, float)) and speed > 1.0:
        claims_motion = True
    if isinstance(ball_vel, dict):
        vx = ball_vel.get("x", 0) or 0
        vz = ball_vel.get("z", 0) or 0
        if abs(vx) + abs(vz) > 0.1:
            claims_motion = True

    if not claims_motion:
        return None  # State doesn't claim motion, no mismatch possible

    # Check pixel evidence
    input_info = scene_info.get("input", {})
    kb_info = input_info.get("keyboard", {})
    pixels_changed = kb_info.get("pixels_changed", 0)

    # Also check liveness
    liveness = scene_info.get("liveness", {})
    draw_calls = liveness.get("draw_calls_delta", 0) or liveness.get("draw_calls", 0)

    # If state claims motion but zero pixels changed AND zero draw call delta → suspicious
    if pixels_changed == 0 and draw_calls == 0:
        return {
            "check": "C2_motion_pixels",
            "state_speed": speed,
            "pixels_changed": pixels_changed,
            "draw_calls_delta": draw_calls,
            "verdict": "telemetry_mismatch",
            "reason": "state claims motion but no pixel/draw evidence",
        }
    return None


def check_idle_counters(scene_info: dict, state_before: dict, state_after: dict) -> list[dict]:
    """C3: Detect self-incrementing counters that change without input.

    If a numeric field changes between state_before and state_after (idle window, no input),
    it's likely a self-incrementing timer/counter — not evidence of interaction.
    Returns list of fields that auto-increment (for exclusion from assertions).
    """
    if not state_before or not state_after:
        return []

    auto_fields = []
    for key in state_after:
        vb = state_before.get(key)
        va = state_after.get(key)
        if isinstance(vb, (int, float)) and isinstance(va, (int, float)) and va != vb:
            auto_fields.append({
                "check": "C3_idle_counter",
                "field": key,
                "before": vb,
                "after": va,
                "note": "auto-increments without input — exclude from interaction assertions",
            })
    return auto_fields


def run_all_checks(scene_info: dict, state: dict,
                   state_before: dict | None = None,
                   state_after: dict | None = None) -> list[dict]:
    """Run all telemetry checks. Returns list of mismatch findings."""
    findings = []

    c1 = check_position_consistency(scene_info, state)
    if c1:
        findings.append(c1)

    c2 = check_motion_pixels(scene_info, state)
    if c2:
        findings.append(c2)

    if state_before and state_after:
        c3 = check_idle_counters(scene_info, state_before, state_after)
        findings.extend(c3)

    return findings
