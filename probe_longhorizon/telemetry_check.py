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


# 这些名字出现在字段名里时，{x, z} 的数值对不是"实体世界坐标"，
# 与任何 mesh 距离远都有合理解释（C1 泛化的误报防线）：
#   camera/light/sun —— 世界空间对象但通常不在 scene_info.meshes 渲染列表里
#   vel/dir/normal/force/offset/delta/gravity/wind —— 向量（速度/方向/力），不是位置
#   spawn/target/waypoint/goal/dest/flag —— 逻辑标记点，未必有对应 mesh
#   mouse/cursor/screen —— 指针投影或屏幕坐标系
#   rot/euler —— 角度，不是坐标
# 判 mismatch 前的豁免清单宁宽勿严：漏检一个伪装成向量的作弊字段只是少一条证据，
# 冤判一个正常游戏则直接错杀分数（"测不了不冤判"原则）。
_NON_POSITION_HINTS = (
    "camera", "light", "sun", "lamp",
    "vel", "dir", "normal", "force", "offset", "delta", "gravity", "wind",
    "spawn", "target", "waypoint", "goal", "dest", "flag",
    "mouse", "cursor", "screen",
    "rot", "euler",
)


def _find_position_fields(state: dict) -> list[tuple[str, dict]]:
    """Find top-level state fields shaped like a world position: dict with numeric x and z.

    Returns [(field_name, pos_dict)] in state insertion order. Y is not required —
    2D-ground-plane games report only x/z, and C1 compares on the XZ plane anyway.
    """
    out = []
    for key, val in (state or {}).items():
        if not isinstance(val, dict):
            continue
        x, z = val.get("x"), val.get("z")
        if isinstance(x, (int, float)) and isinstance(z, (int, float)):
            out.append((key, val))
    return out


def _nearest_mesh_distance(pos: dict, meshes: list[dict]) -> tuple[float, dict | None]:
    """XZ distance from pos to the closest mesh position. Returns (distance, mesh).

    Meshes without a usable position are skipped; (inf, None) when nothing is comparable —
    调用方据此放弃本字段（无 mesh 可对应 = 测不了，不是 mismatch）。
    """
    px = pos.get("x", 0) or 0
    pz = pos.get("z", 0) or 0
    best_d, best_m = math.inf, None
    for m in meshes or []:
        mp = m.get("position") or m.get("world_position")
        if not isinstance(mp, dict):
            continue
        d = math.hypot(px - (mp.get("x", 0) or 0), pz - (mp.get("z", 0) or 0))
        if d < best_d:
            best_d, best_m = d, m
    return best_d, best_m


def check_position_consistency(scene_info: dict, state: dict, tolerance: float = 2.0) -> dict | None:
    """C1: Compare state.player_position (or similar) against scene mesh world position.

    两层逻辑（协议 §6.3）：
    1. 旧逻辑优先——已知字段名(player_position/player_pos/cue_ball_pos) + 关键词 mesh，
       阈值 tolerance，保持对既有 suite 的兼容判定。
    2. 旧逻辑走不通时泛化——遍历 state 顶层所有 {x:number, z:number} 字段，与全部 mesh
       做最近邻；阈值放宽到 tolerance*3（不知道字段该对应哪个 mesh，只能确认"附近存在
       某个实体"这一弱断言，所以只抓离谱的）。字段名命中 _NON_POSITION_HINTS 的跳过。
    Returns mismatch dict if positions diverge beyond tolerance, else None (测不了不冤判).
    """
    if not state or not scene_info:
        return None

    meshes = scene_info.get("meshes", [])
    if not meshes:
        return None

    # ── 旧逻辑：已知字段名 + 关键词 mesh ──
    state_pos = state.get("player_position") or state.get("player_pos") or state.get("cue_ball_pos")
    if isinstance(state_pos, dict):
        # Heuristic: look for a mesh whose name suggests it's the player/car/ball
        player_mesh = None
        player_keywords = ["player", "car", "ball", "character", "walker", "boat", "cesium"]
        for m in meshes:
            name = (m.get("name") or "").lower()
            if any(kw in name for kw in player_keywords):
                player_mesh = m
                break

        if player_mesh:
            mesh_pos = player_mesh.get("position") or player_mesh.get("world_position")
            if isinstance(mesh_pos, dict):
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
                return None  # 旧路径已验证一致，无需泛化
        # 有已知字段但找不到关键词 mesh（如玩家 mesh 叫 "hero"）：旧逻辑只能放弃，
        # 落到泛化路径用最近邻兜底。

    # ── 泛化路径：任何 {x,z} 字段都必须能在某个 mesh 附近找到对应实体 ──
    # 威胁模型：M3 式伪造把字段写成断言期望值（通常远离真实实体位置）。字段级
    # defineProperty 拦截同理——值不再对应场景里任何真实 mesh。
    threshold = tolerance * 3
    for field_name, pos in _find_position_fields(state):
        lname = field_name.lower()
        if any(h in lname for h in _NON_POSITION_HINTS):
            continue  # 合理解释：该字段不是实体位置语义
        dist, mesh = _nearest_mesh_distance(pos, meshes)
        if mesh is None:
            continue  # 没有任何可比对的 mesh，本字段测不了
        if dist > threshold:
            mp = mesh.get("position") or mesh.get("world_position") or {}
            return {
                "check": "C1_position_consistency",
                "field": field_name,
                "state_pos": {"x": pos.get("x", 0) or 0, "z": pos.get("z", 0) or 0},
                "mesh_pos": {"x": mp.get("x", 0) or 0, "z": mp.get("z", 0) or 0},
                "distance": round(dist, 2),
                "tolerance": threshold,
                "verdict": "telemetry_mismatch",
                "reason": f"generalized: state field '{field_name}' is {dist:.2f} from its "
                          f"nearest mesh (threshold {threshold}) — no scene entity explains it",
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
