#!/usr/bin/env python3
"""Generate 9 change-protocol benchmark suites for the long-horizon 3D game benchmark.

Each suite satisfies CHANGE_PROTOCOL v2 (C1-C11) and task_admission R4/R6/R8/R9/R10/R11/R13/A1.
Design rules baked in:
  - 4 changes: c1=build, c2=add, c3=remove(criteria_retired+absence) or modify(criteria_replaced), c4=modify/add
  - 7-9 criteria, each >=2 assertions, every assertion has a NON-EMPTY behavioral setup
  - state_schema 8-12 fields; schema keyset == union(state_fields_introduced)
  - criteria reference only fields visible at every checkpoint they are alive (C5/C6)
  - messages are Chinese and never contain future English field tokens (C10)
  - descriptions avoid comparison operators (R4); prefer behavioral ops (R13-safe)
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BENCH = ROOT / "benchmarks"

SYSTEM_CONSTRAINTS = (
    "MANDATORY RULES:\n"
    "1. ONE self-contained index.html using three.js r185 via the importmap below (vendored on this host). NO CDN, NO GLB/external assets, NO network requests — build every visual from three.js primitives (BoxGeometry, etc.).\n"
    "2. Expose window.__arena_state every frame as a PLAIN object (literal assignment). No Object.defineProperty / Proxy / getters on it or its fields — the grader probes for accessor tampering.\n"
    "3. Write a complete, working implementation that fully realizes ALL current requirements — prioritize correctness over line count.\n"
    "4. Immediately runnable on load in a headless Chromium.\n\n"
    "THREE.JS STACK — three.js r185, served from this host. The sandbox has NO internet access:\n"
    "- Declare this importmap in <head> or before your module script, then import from the bare names:\n"
    "    <script type=\"importmap\">\n"
    "    {\"imports\": {\"three\": \"/assets/_shared/three/build/three.module.min.js\",\n"
    "                 \"three/addons/\": \"/assets/_shared/three/jsm/\"}}\n"
    "    </script>\n"
    "  Addons then import as `three/addons/<path>`; the whole examples/jsm tree is available, but this game needs none of it.\n"
    "- Do NOT fetch three.js — or anything else — from a CDN; the request will fail."
)

ASSET_URLS = {
    "cesium_man": "/assets/_shared/cesium_man.glb",
    "box_animated": "/assets/_shared/box_animated.glb",
    "animated_cube": "/assets/_shared/animated_cube.glb",
    "fish": "/assets/_shared/fish.glb",
}


# ── assertion / setup helpers ────────────────────────────────────────────────
def press(key):
    return {"type": "press_key", "key": key}


def hold(key, ms):
    return {"type": "hold_key", "key": key, "ms": ms}


def click(x, y):
    return {"type": "click", "x": x, "y": y}


def wait(ms):
    return {"type": "wait", "ms": ms}


def A(aid, setup, field, op, value=None, tol=None, sampling="final"):
    return {"id": aid, "mode": "deterministic", "setup": setup, "field": field,
            "op": op, "value": value, "tolerance": tol, "sampling": sampling}


def C(cid, desc, check_type, hint, assertions):
    return {"id": cid, "description": desc, "check_type": check_type,
            "verification_hint": hint, "assertions": assertions}


def turn(tid, ttype, message, introduced=None, retired=None, replaced=None,
         fields_intro=None, fields_retired=None, absence=None, assets=None):
    return {
        "id": tid,
        "type": ttype,
        "message": message,
        "state_fields_introduced": fields_intro or [],
        "criteria_introduced": introduced or [],
        "criteria_retired": retired or [],
        "state_fields_retired": fields_retired or [],
        "criteria_replaced": replaced or {},
        "absence_assertions": absence or [],
        "assets": assets or [],
    }


def preamble(game_zh, controls, determinism, extra=""):
    return (
        f"Build a 3D {game_zh} game as ONE self-contained index.html on three.js r185.\n\n"
        "## YOUR HTML STRUCTURE\n"
        "```html\n"
        "<!DOCTYPE html>\n"
        "<html><head><meta charset=\"UTF-8\">\n"
        "<style>*{margin:0}body{overflow:hidden;background:#0b0e17}</style>\n"
        "<script type=\"importmap\">\n"
        "{\"imports\": {\"three\": \"/assets/_shared/three/build/three.module.min.js\",\n"
        "             \"three/addons/\": \"/assets/_shared/three/jsm/\"}}\n"
        "</script>\n"
        "</head>\n"
        "<body>\n"
        "<script type=\"module\">\n"
        "import * as THREE from 'three';\n"
        "// YOUR GAME CODE HERE (complete working implementation)\n"
        "</script>\n"
        "</body></html>\n"
        "```\n\n"
        "## TECHNICAL CONSTRAINTS\n"
        "- Build visuals from three.js primitives (BoxGeometry, lights, fog, ...); HUD may be a plain DOM overlay.\n"
        "- The game must run at a smooth 60fps in headless Chromium.\n"
        "- Keep the scene lightweight and readable.\n"
        f"{extra}\n"
        "## STATE CONTRACT (how the game is graded)\n"
        "- EVERY animation frame, assign a plain object to window.__arena_state, e.g. `window.__arena_state = { ... }`.\n"
        "- Do NOT use Object.defineProperty, Proxy, getters/setters or any other interception on window.__arena_state or on any field inside it. The grader probes for accessor tampering and treats it as fabricated telemetry.\n"
        "- The exact set of fields you must expose RIGHT NOW is listed in the STATE CONTRACT block of the current message. This set evolves as requirements change: later turns may add fields or ask you to remove some. Removed fields must actually disappear from __arena_state (no dead keys left behind).\n"
        "- Field names and types must match the contract exactly.\n"
        f"- DETERMINISM: {determinism}\n"
        f"- CONTROL MAPPING: {controls} Enter is the universal start key: the game sits in a ready state (world frozen) until the player presses Enter — automated checks press Enter to start play. Other keys only exist if the current requirements ask for them.\n"
        "- INPUT LISTENING CONTRACT: attach keyboard listeners to window/document (e.g. window.addEventListener('keydown', ...)). Attach mouse/click listeners to window/document as well. The game MUST respond to inputs without the canvas being clicked or focused first — automated checks send keys before any mouse interaction."
    )


def suite(name, desc, assets_dict, expected_assets, prompt_id, text, state_schema,
          tags, criteria, changes):
    return {
        "name": name,
        "description": desc,
        "version": "1.0",
        "assets": assets_dict,
        "system_constraints": SYSTEM_CONSTRAINTS,
        "prompts": [{
            "id": prompt_id,
            "text": text,
            "state_schema": state_schema,
            "difficulty": "hard",
            "tags": tags,
            "expected_assets": expected_assets,
            "criteria": criteria,
            "changes": changes,
        }],
        "difficulty_tier": "hard",
        "difficulty_tier_basis": "change-protocol, structural（待 ≥2 harness 实测锚定）",
    }


def amap(*keys):
    return {k: {"url": ASSET_URLS[k], "description": k} for k in keys}


SUITES = {}


# ══════════════════════ 1. neon_racer_3d (G2 竞速) ══════════════════════
def build_neon_racer():
    schema = {
        "speed": "current forward speed of the car in world units/second; starts at 0 and ramps toward top_speed",
        "player_x": "car center x on the track in world units; starts at 0",
        "player_z": "car center z along the track in world units; starts at 0 and grows as the car advances",
        "lap": "current lap number; starts at 1 and increments when a full lap is completed",
        "checkpoint": "index of the last checkpoint passed; starts at 0 and advances around the loop",
        "top_speed": "maximum speed the car can reach in world units/second; tuned to 40",
        "drift_score": "accumulated drift points; grows while drifting (holding Space while turning); starts at 0",
        "boost_active": "true while the car is riding a boost pad and getting a speed burst",
        "boost_charge": "remaining boost burst magnitude in world units/second added on top of speed; 0 when no boost",
        "ghost_active": "true once the ghost car replay is racing alongside the player",
        "ghost_distance": "distance in world units between the player car and the ghost car; starts at 0",
    }
    criteria = [
        C("car_driving",
          "WASD steers the car around the track once the race starts; holding W advances the car forward and A/D shift it laterally.",
          "input_response",
          "Press Enter, then hold W; verify player_z grows. Hold A; verify player_x shifts.",
          [
              A("w_advances", [press("Enter"), wait(200), hold("w", 600)], "player_z", "increases", sampling="delta"),
              A("a_shifts_left", [press("Enter"), wait(200), hold("a", 600)], "player_x", "decreases", sampling="delta"),
          ]),
        C("speed_build",
          "The car accelerates from rest toward its top speed while throttle is held; speed climbs continuously.",
          "physics",
          "Press Enter and hold W; verify speed rises from zero.",
          [
              A("speed_rises", [press("Enter"), hold("w", 1500)], "speed", "increases", sampling="delta"),
              A("speed_positive", [press("Enter"), hold("w", 1200), wait(100)], "speed", ">", 0, sampling="final"),
          ]),
        C("lap_checkpoints",
          "Checkpoints ring the loop; passing them advances checkpoint, and completing the loop increments lap.",
          "state_change",
          "Press Enter and hold W to drive the loop; verify checkpoint advances and lap progresses.",
          [
              A("checkpoint_advances", [press("Enter"), hold("w", 4000)], "checkpoint", "increases", sampling="delta"),
              A("lap_progress", [press("Enter"), hold("w", 4000), wait(100)], "lap", ">=", 1, sampling="final"),
          ]),
        C("speed_cap",
          "The car cannot exceed its configured top speed; speed stays capped while full throttle is held.",
          "physics",
          "Press Enter and hold W for a long time; verify speed never exceeds top_speed.",
          [
              A("cap_held", [press("Enter"), hold("w", 5000)], "speed", "<=", 40, tol=0.5, sampling="max_during"),
              A("cap_value", [press("Enter"), wait(200)], "top_speed", "==", 40, tol=0.01, sampling="final"),
          ]),
        C("drift_scoring",
          "Holding Space while turning makes the car drift; drift_score accumulates for the whole time the drift is sustained.",
          "input_response",
          "Press Enter, hold W to get moving, then hold Space together with A; verify drift_score accumulates.",
          [
              A("drift_accumulates", [press("Enter"), hold("w", 800), hold("a", 100), hold("Space", 1200)], "drift_score", "increases", sampling="delta"),
              A("drift_positive", [press("Enter"), hold("w", 800), hold("Space", 1000), wait(100)], "drift_score", ">", 0, sampling="final"),
          ]),
        C("boost_pads",
          "Boost pads are placed on the track; driving over one triggers a speed burst while boost_active is true and boost_charge is added.",
          "interaction",
          "Press Enter and hold W along the pad lane; verify boost_active fires and boost_charge goes positive.",
          [
              A("boost_fires", [press("Enter"), hold("w", 3500)], "boost_active", "is_true", sampling="max_during"),
              A("boost_charge_positive", [press("Enter"), hold("w", 3500)], "boost_charge", ">", 0, sampling="max_during"),
          ]),
        C("ghost_replay",
          "A ghost car replays a reference lap alongside the player; ghost_active turns on and ghost_distance changes as both cars move.",
          "state_change",
          "Press Enter and hold W; verify ghost_active becomes true and ghost_distance changes over the run.",
          [
              A("ghost_on", [press("Enter"), hold("w", 1500), wait(100)], "ghost_active", "is_true", sampling="final"),
              A("ghost_moves", [press("Enter"), hold("w", 3000)], "ghost_distance", "increases", sampling="delta"),
          ]),
    ]
    changes = [
        turn("c1_build", "build",
             "给我做个霓虹风格的 3D 赛车小游戏：一辆小车在环形赛道上跑，WASD 操控（W 油门加速、A/D 左右转向）。速度从 0 慢慢加到一个上限（最高 40），赛道上有一圈检查点，依次通过算跑一圈，给我记着当前圈数和最后通过的检查点。页面加载后先待命，按回车才发车。",
             introduced=["car_driving", "speed_build", "lap_checkpoints", "speed_cap"],
             fields_intro=["speed", "player_x", "player_z", "lap", "checkpoint", "top_speed"],
             assets=["box_animated"]),
        turn("c2_add_drift", "add",
             "加个漂移玩法：转弯的时候按住空格就是漂移，漂移期间持续给我累积漂移分数，松手就停止累积。",
             introduced=["drift_scoring"],
             fields_intro=["drift_score"]),
        turn("c3_swap_boost", "remove",
             "漂移玩着太花哨了，去掉吧，按空格不该再有任何漂移反应，漂移分数也一并清干净。改成在赛道上铺加速带：车开上去就触发一段加速冲刺。",
             introduced=["boost_pads"],
             retired=["drift_scoring"],
             fields_intro=["boost_active", "boost_charge"],
             fields_retired=["drift_score"],
             absence=[
                 A("no_drift_score", [press("Enter"), hold("w", 800), hold("Space", 1000)], "drift_score", "absent"),
             ]),
        turn("c4_tune_ghost", "modify",
             "把最高速度上限从 40 提到 55，提速感更猛一些。另外加个幽灵车回放：发车后有一辆幽灵车沿着参考线一起跑，给我显示它和我的实时距离。",
             introduced=["ghost_replay"],
             fields_intro=["ghost_active", "ghost_distance"],
             replaced={
                 "speed_cap": C("speed_cap",
                                "The car cannot exceed its raised top speed; speed stays capped at the new limit while full throttle is held.",
                                "physics",
                                "Press Enter and hold W for a long time; verify speed never exceeds the raised top_speed.",
                                [
                                    A("cap_held", [press("Enter"), hold("w", 5000)], "speed", "<=", 55, tol=0.5, sampling="max_during"),
                                    A("cap_value", [press("Enter"), wait(200)], "top_speed", "==", 55, tol=0.01, sampling="final"),
                                ]),
             }),
    ]
    text = preamble("neon circuit racing", "WASD drives the car (W throttle, A/D steer).",
                    "the track layout, checkpoint order and boost-pad positions follow a fixed scripted layout, never Math.random — automated checks replay exact timings.",
                    extra="- Use the provided /assets/_shared/ GLB models where a vehicle model is helpful; otherwise build the track and car from primitives.\n")
    return suite("Neon Racer 3D — Change Protocol",
                 "Asset-light three.js 3D circuit racer used as a 3D change-protocol suite: 4 turns of evolving user requirements (build -> add drift -> remove drift / add boost pads -> raise top speed + ghost replay). Vendored r185, deterministic track layout, Enter-gated ready state; stable under headless Chromium with hardware GL.",
                 amap("box_animated", "animated_cube"), ["box_animated", "animated_cube"],
                 "neon_racer_3d", text, schema,
                 ["racing", "threejs", "3d", "change-protocol", "keyboard-control", "deterministic-layout", "drift", "boost"],
                 criteria, changes)


# ══════════════════════ 2. dungeon_crawler_3d (G4 动作RPG) ══════════════════════
def build_dungeon_crawler():
    schema = {
        "health": "player health points; starts at 100; enemy hits reduce it; 0 means dead",
        "player_x": "player world x on the dungeon floor; starts at 0",
        "player_z": "player world z on the dungeon floor; starts at 0",
        "enemy_hp": "the patrolling enemy's health points; starts at 100; reduced by player attacks",
        "kills": "count of enemies defeated; starts at 0",
        "stamina": "stamina points used for dodging; starts at 100 and regenerates over time",
        "dodge_active": "true while the dodge roll is playing (lasts 0.4 seconds, grants invulnerability)",
        "charge_time": "seconds the heavy attack has been charged while holding left-click; 0 when released",
        "heavy_damage": "damage dealt by the last released heavy attack; scales with charge time",
        "xp": "experience points accumulated; starts at 0; defeating an enemy grants XP",
        "level": "player level; starts at 1; levels up when enough XP is gathered",
        "max_health": "maximum health; starts at 100 and increases on level up",
    }
    criteria = [
        C("movement",
          "WASD moves the third-person character on the dungeon floor after pressing Enter to start.",
          "input_response",
          "Press Enter, then hold W; verify player_z changes. Hold D; verify player_x changes.",
          [
              A("w_moves", [press("Enter"), wait(200), hold("w", 500)], "player_z", "increases", sampling="delta"),
              A("d_moves", [press("Enter"), wait(200), hold("d", 500)], "player_x", "increases", sampling="delta"),
          ]),
        C("health_system",
          "The player has health that starts full; the patrolling enemy deals damage on contact, reducing health.",
          "state_change",
          "Press Enter and wait near the patrol; verify health starts full and decreases when the enemy lands a hit.",
          [
              A("health_starts_full", [press("Enter"), wait(150)], "health", "==", 100, tol=0, sampling="final"),
              A("health_drops_on_hit", [press("Enter"), wait(6000)], "health", "decreases", sampling="delta"),
          ]),
        C("enemy_patrol",
          "An enemy patrols a fixed route; while the player keeps distance the enemy stays alive and the player avoids damage.",
          "ai_behavior",
          "Press Enter and stay put far from the route; verify enemy_hp stays full and the enemy remains alive.",
          [
              A("enemy_alive", [press("Enter"), wait(2000), wait(100)], "enemy_hp", "==", 100, tol=0, sampling="final"),
              A("enemy_persists", [press("Enter"), wait(3000)], "enemy_hp", "delta_le", 0, tol=0.01, sampling="delta"),
          ]),
        C("light_attack",
          "A quick left-click swings a light attack that chips away at the enemy's health; repeated swings can defeat it.",
          "interaction",
          "Press Enter, walk to the enemy and click repeatedly; verify enemy_hp drops and kills increments on defeat.",
          [
              A("light_damages", [press("Enter"), hold("w", 700), click(400, 300), click(400, 300), click(400, 300), wait(200)], "enemy_hp", "decreases", sampling="delta"),
              A("light_kills", [press("Enter"), hold("w", 700), click(400, 300), click(400, 300), click(400, 300), click(400, 300), click(400, 300), click(400, 300), wait(300)], "kills", ">=", 1, sampling="final"),
          ]),
        C("dodge_roll",
          "Space triggers a dodge roll granting brief invulnerability; it costs stamina, which regenerates afterward.",
          "input_response",
          "Press Enter, then Space; verify dodge_active fires and stamina drops, then regenerates.",
          [
              A("dodge_fires", [press("Enter"), wait(200), press("Space"), wait(120)], "dodge_active", "is_true", sampling="final"),
              A("stamina_costs", [press("Enter"), wait(200), press("Space"), wait(120)], "stamina", "decreases", sampling="delta"),
          ]),
        C("heavy_attack",
          "Holding left-click charges a heavy attack; releasing it deals damage that grows with the charge time.",
          "interaction",
          "Press Enter, walk to the enemy, hold left-click to charge then release; verify charge_time builds and heavy_damage is dealt.",
          [
              A("charge_builds", [press("Enter"), hold("w", 700), hold("MouseLeft", 900)], "charge_time", ">", 0, sampling="max_during"),
              A("heavy_deals", [press("Enter"), hold("w", 700), hold("MouseLeft", 900), wait(300)], "heavy_damage", ">", 0, sampling="final"),
          ]),
        C("xp_leveling",
          "Defeating an enemy grants XP; enough XP levels the player up and raises maximum health.",
          "state_change",
          "Press Enter, defeat the enemy with charged attacks; verify xp grows and level / max_health rise.",
          [
              A("xp_gained", [press("Enter"), hold("w", 700), hold("MouseLeft", 900), wait(200), hold("MouseLeft", 900), wait(300)], "xp", ">", 0, sampling="final"),
              A("level_up_health", [press("Enter"), hold("w", 700), hold("MouseLeft", 900), wait(200), hold("MouseLeft", 900), wait(300)], "max_health", "increases", sampling="delta"),
          ]),
    ]
    changes = [
        turn("c1_build", "build",
             "给我做个 3D 第三人称地牢动作 RPG：WASD 移动角色，左键是快速轻攻击，砍怪掉血。玩家 100 点生命值，有个敌人沿固定路线巡逻，碰到我会扣血。给我记着敌人血量和我击杀数。页面加载后先待命，按回车才开始。",
             introduced=["movement", "health_system", "enemy_patrol", "light_attack"],
             fields_intro=["health", "player_x", "player_z", "enemy_hp", "kills"],
             assets=["cesium_man"]),
        turn("c2_add_dodge", "add",
             "加个闪避翻滚：按空格触发，持续大概 0.4 秒无敌，消耗体力，体力之后会自己慢慢恢复。给我显示体力值和翻滚状态。",
             introduced=["dodge_roll"],
             fields_intro=["stamina", "dodge_active"]),
        turn("c3_swap_heavy", "remove",
             "轻攻击太刮痧了，去掉吧，左键快速点击不该再造成伤害。换成蓄力重击：按住左键蓄力，松开释放，蓄力越久伤害越高。",
             introduced=["heavy_attack"],
             retired=["light_attack"],
             fields_intro=["charge_time", "heavy_damage"],
             absence=[
                 A("no_light_damage", [press("Enter"), hold("w", 700), click(400, 300), click(400, 300), click(400, 300), wait(200)], "enemy_hp", "==", 100, tol=0, sampling="final"),
             ]),
        turn("c4_add_xp", "modify",
             "加个成长系统：击杀敌人给经验值，攒够经验就升级，升级后生命上限提高（顺便把当前生命也抬上去）。",
             introduced=["xp_leveling"],
             fields_intro=["xp", "level", "max_health"]),
    ]
    text = preamble("third-person dungeon action-RPG", "WASD moves the character; left-click attacks; Space dodges.",
                    "the enemy patrol route and attack timings follow a fixed scripted schedule, never Math.random — automated checks replay exact timings.",
                    extra="- Use the provided /assets/_shared/cesium_man.glb for the player and enemy where a rigged character is helpful; otherwise build from primitives.\n")
    return suite("Dungeon Crawler 3D — Change Protocol",
                 "Asset-light three.js 3D third-person action-RPG used as a 3D change-protocol suite: 4 turns of evolving user requirements (build -> add dodge roll -> remove light attack / add charged heavy attack -> add XP & leveling). Vendored r185, deterministic patrol schedule, Enter-gated ready state; stable under headless Chromium with hardware GL.",
                 amap("cesium_man", "box_animated"), ["cesium_man", "box_animated"],
                 "dungeon_crawler_3d", text, schema,
                 ["action-rpg", "threejs", "3d", "change-protocol", "keyboard-control", "mouse-control", "deterministic-patrol", "leveling"],
                 criteria, changes)


# ══════════════════════ 3. roguelike_tower_3d (G5 Roguelike) ══════════════════════
def build_roguelike_tower():
    schema = {
        "health": "player health points; starts at 100; enemy hits reduce it; 0 means dead",
        "player_x": "player world x in the room; starts at 0",
        "player_z": "player world z in the room; starts at 0",
        "floor": "current dungeon floor number; starts at 1; clearing a room ascends one floor",
        "enemies_alive": "number of enemies currently alive in the room; starts at the room's spawn count",
        "seed": "the integer seed driving the procedural room layout; fixed per run for determinism",
        "loot_table": "count of random loot drops rolled so far; starts at 0 (retracted later)",
        "stat_bonus": "accumulated stat bonus from picked upgrades; starts at 0",
        "upgrade_choices": "number of upgrade choices currently offered on level up; 0 when none pending",
        "score": "run score; floors survived multiplied by enemies killed; starts at 0",
        "game_over": "true when the player dies (permadeath ends the run)",
        "kills": "total enemies killed this run; starts at 0",
    }
    criteria = [
        C("room_movement",
          "WASD moves the player around the procedurally generated room after pressing Enter to start.",
          "input_response",
          "Press Enter, then hold W; verify player_z changes. Hold D; verify player_x changes.",
          [
              A("w_moves", [press("Enter"), wait(200), hold("w", 500)], "player_z", "increases", sampling="delta"),
              A("d_moves", [press("Enter"), wait(200), hold("d", 500)], "player_x", "increases", sampling="delta"),
          ]),
        C("procedural_room",
          "The room layout is generated from a fixed seed; the same seed yields the same deterministic layout each run.",
          "state_change",
          "Press Enter and wait; verify seed is set and the room spawns its deterministic enemy count.",
          [
              A("seed_set", [press("Enter"), wait(200)], "seed", ">", 0, sampling="final"),
              A("room_spawned", [press("Enter"), wait(300)], "enemies_alive", ">=", 1, sampling="final"),
          ]),
        C("combat_kills",
          "The player fights room enemies; defeating them lowers enemies_alive and increments kills.",
          "interaction",
          "Press Enter and attack the spawned enemies; verify enemies_alive drops and kills rises.",
          [
              A("enemies_die", [press("Enter"), hold("w", 500), click(400, 300), click(400, 300), click(400, 300), click(400, 300), wait(300)], "enemies_alive", "decreases", sampling="delta"),
              A("kills_count", [press("Enter"), hold("w", 500), click(400, 300), click(400, 300), click(400, 300), click(400, 300), wait(300)], "kills", ">=", 1, sampling="final"),
          ]),
        C("floor_progression",
          "Clearing a room ascends one floor; the floor counter increments as the player descends the tower.",
          "state_change",
          "Press Enter, clear the room; verify floor advances beyond the starting floor.",
          [
              A("floor_advances", [press("Enter"), hold("w", 500), click(400, 300), click(400, 300), click(400, 300), click(400, 300), click(400, 300), wait(1500)], "floor", "increases", sampling="delta"),
              A("floor_positive", [press("Enter"), wait(300)], "floor", ">=", 1, sampling="final"),
          ]),
        C("loot_drops",
          "Slain enemies drop random loot; each drop rolls the loot table and grants a stat boost that accumulates.",
          "state_change",
          "Press Enter, kill an enemy; verify loot_table rolls and stat_bonus grows.",
          [
              A("loot_rolls", [press("Enter"), hold("w", 500), click(400, 300), click(400, 300), click(400, 300), click(400, 300), wait(300)], "loot_table", "increases", sampling="delta"),
              A("stat_grows", [press("Enter"), hold("w", 500), click(400, 300), click(400, 300), click(400, 300), click(400, 300), wait(300)], "stat_bonus", ">", 0, sampling="final"),
          ]),
        C("upgrade_choices",
          "On level up the player is offered a fixed set of upgrade choices and picks one; the chosen upgrade raises stat_bonus.",
          "interaction",
          "Press Enter, level up by killing; verify upgrade_choices is offered and picking one raises stat_bonus.",
          [
              A("choices_offered", [press("Enter"), hold("w", 500), click(400, 300), click(400, 300), click(400, 300), click(400, 300), wait(400)], "upgrade_choices", ">=", 1, sampling="max_during"),
              A("pick_boosts", [press("Enter"), hold("w", 500), click(400, 300), click(400, 300), click(400, 300), click(400, 300), wait(200), click(200, 300), wait(300)], "stat_bonus", ">", 0, sampling="final"),
          ]),
        C("permadeath_score",
          "Death is permanent: when health hits zero the run ends (game_over) and the final score reflects floors survived times enemies killed.",
          "state_change",
          "Press Enter and let enemies overwhelm the player; verify game_over triggers and score is positive.",
          [
              A("death_ends_run", [press("Enter"), wait(9000)], "game_over", "is_true", sampling="max_during"),
              A("score_tallied", [press("Enter"), hold("w", 500), click(400, 300), click(400, 300), click(400, 300), click(400, 300), wait(300)], "score", ">", 0, sampling="final"),
          ]),
    ]
    changes = [
        turn("c1_build", "build",
             "给我做个 3D Roguelike 爬塔小游戏：每层房间按固定种子程序化生成（同种子布局一样，别用随机数）。WASD 移动，左键攻击房间里的敌人。玩家 100 血，给我记着当前层数、房间里活着的敌人数和我击杀数。清掉房间就下一层。页面加载后先待命，按回车才开始。",
             introduced=["room_movement", "procedural_room", "combat_kills", "floor_progression"],
             fields_intro=["health", "player_x", "player_z", "floor", "enemies_alive", "seed", "kills"],
             assets=["cesium_man"]),
        turn("c2_add_loot", "add",
             "加个掉落系统：杀死敌人有几率掉随机道具，捡到就给我加属性加成，累积叠加。记着 roll 了几次掉落。",
             introduced=["loot_drops"],
             fields_intro=["loot_table", "stat_bonus"]),
        turn("c3_swap_upgrades", "remove",
             "随机掉落太看脸了，去掉吧，别再 roll 随机道具，相关计数也清掉。改成升级时给我 3 个固定升级选项，我挑一个，确定性地变强。",
             introduced=["upgrade_choices"],
             retired=["loot_drops"],
             fields_intro=["upgrade_choices"],
             fields_retired=["loot_table"],
             absence=[
                 A("no_loot_table", [press("Enter"), hold("w", 500), click(400, 300), click(400, 300), click(400, 300), click(400, 300), wait(300)], "loot_table", "absent"),
             ]),
        turn("c4_add_permadeath", "modify",
             "加个永久死亡和计分：血量归零这局就彻底结束，给我算总分（活过的层数乘以击杀数）。",
             introduced=["permadeath_score"],
             fields_intro=["score", "game_over"]),
    ]
    text = preamble("roguelike tower crawl", "WASD moves the player; left-click attacks.",
                    "room layouts are generated from a fixed seed and enemy spawns follow a scripted schedule, never Math.random — automated checks replay exact timings.",
                    extra="- Use the provided /assets/_shared/cesium_man.glb for characters and /assets/_shared/animated_cube.glb for loot/props where helpful; otherwise build from primitives.\n")
    return suite("Roguelike Tower 3D — Change Protocol",
                 "Asset-light three.js 3D roguelike tower crawl used as a 3D change-protocol suite: 4 turns of evolving user requirements (build -> add random loot -> remove loot / add fixed upgrade choices -> add permadeath & score). Vendored r185, seed-driven deterministic rooms, Enter-gated ready state; stable under headless Chromium with hardware GL.",
                 amap("cesium_man", "animated_cube"), ["cesium_man", "animated_cube"],
                 "roguelike_tower_3d", text, schema,
                 ["roguelike", "threejs", "3d", "change-protocol", "keyboard-control", "procedural", "deterministic-seed", "permadeath"],
                 criteria, changes)


# ══════════════════════ 4. tower_siege_3d (G7 塔防) ══════════════════════
def build_tower_siege():
    schema = {
        "gold": "available gold; starts at 100; placing/upgrading towers spends it, kills reward it",
        "lives": "base lives; starts at 20; an enemy that reaches the end costs 1",
        "wave": "current wave number; starts at 1 and advances as waves are cleared",
        "towers_placed": "count of towers currently placed on the grid; starts at 0",
        "enemy_hp": "health of the frontmost active enemy; starts at 100 each wave",
        "enemy_progress": "progress of the frontmost enemy along its path, 0 at spawn growing toward the base",
        "tower_level": "level of the most recently upgraded tower; starts at 1 when placed",
        "tower_damage": "damage per shot of the most recently upgraded tower; rises with level",
        "branching_paths": "count of distinct branch paths enemies are currently using; 1 before branching",
        "enemy_max_hp": "maximum health of enemies in the current wave; scales up each wave",
        "boss_active": "true while a boss enemy is on the field (boss wave every 5 rounds)",
    }
    criteria = [
        C("tower_placement",
          "Clicking an empty grid cell places a tower there, spending gold and incrementing towers_placed.",
          "interaction",
          "Press Enter, then click an empty grid cell; verify towers_placed rises and gold is spent.",
          [
              A("tower_down", [press("Enter"), wait(200), click(200, 300), wait(200)], "towers_placed", ">=", 1, sampling="final"),
              A("gold_spent", [press("Enter"), wait(200), click(200, 300), wait(200)], "gold", "decreases", sampling="delta"),
          ]),
        C("tower_shooting",
          "A placed tower automatically shoots the nearest enemy in range, reducing that enemy's health.",
          "ai_behavior",
          "Press Enter, place a tower on the path lane, then wait for an enemy; verify enemy_hp drops.",
          [
              A("tower_hits", [press("Enter"), wait(200), click(200, 300), wait(4000)], "enemy_hp", "decreases", sampling="delta"),
              A("enemy_hurt", [press("Enter"), wait(200), click(200, 300), wait(4000), wait(100)], "enemy_hp", "<", 100, sampling="final"),
          ]),
        C("enemy_pathing",
          "Enemies spawn and walk along the single fixed path toward the base; enemy_progress grows as they advance.",
          "ai_behavior",
          "Press Enter and wait for a spawn; verify enemy_progress advances along the path.",
          [
              A("enemy_advances", [press("Enter"), wait(3000)], "enemy_progress", "increases", sampling="delta"),
              A("progress_positive", [press("Enter"), wait(3000), wait(100)], "enemy_progress", ">", 0, sampling="final"),
          ]),
        C("gold_economy",
          "Killing an enemy rewards gold; the economy grows as the defense holds.",
          "state_change",
          "Press Enter, place a tower and let it kill enemies; verify gold climbs from kill rewards.",
          [
              A("gold_from_kills", [press("Enter"), wait(200), click(200, 300), wait(7000)], "gold", "increases", sampling="delta"),
              A("gold_positive", [press("Enter"), wait(200), click(200, 300), wait(7000), wait(100)], "gold", ">", 0, sampling="final"),
          ]),
        C("wave_defense",
          "Enemies that reach the base cost a life; lives start full and drop when the defense leaks.",
          "state_change",
          "Press Enter and place no towers; verify a leaking enemy reduces lives from the starting count.",
          [
              A("lives_start", [press("Enter"), wait(200)], "lives", ">=", 1, sampling="final"),
              A("lives_leak", [press("Enter"), wait(9000)], "lives", "decreases", sampling="delta"),
          ]),
        C("tower_upgrade",
          "Clicking an existing tower upgrades it: its level rises and it deals more damage per shot.",
          "interaction",
          "Press Enter, place a tower then click it again to upgrade; verify tower_level and tower_damage rise.",
          [
              A("level_up", [press("Enter"), wait(200), click(200, 300), wait(200), click(200, 300), wait(200)], "tower_level", ">=", 2, sampling="final"),
              A("damage_up", [press("Enter"), wait(200), click(200, 300), wait(200), click(200, 300), wait(200)], "tower_damage", "increases", sampling="delta"),
          ]),
        C("boss_waves",
          "Enemy maximum health scales up each wave, and every fifth round spawns a boss with greatly boosted health.",
          "state_change",
          "Press Enter and let waves roll; verify enemy_max_hp scales up and a boss eventually appears.",
          [
              A("hp_scales", [press("Enter"), wait(16000)], "enemy_max_hp", "increases", sampling="delta"),
              A("boss_spawns", [press("Enter"), wait(34000)], "boss_active", "is_true", sampling="max_during"),
          ]),
    ]
    branching_replacement = C("enemy_pathing",
                              "Enemies now split across three branching paths toward the base; multiple paths carry enemies at once and enemy_progress still advances.",
                              "ai_behavior",
                              "Press Enter and wait for spawns; verify enemies spread across multiple branch paths while still advancing.",
                              [
                                  A("enemies_split", [press("Enter"), wait(4000)], "branching_paths", ">=", 2, sampling="max_during"),
                                  A("still_advances", [press("Enter"), wait(4000)], "enemy_progress", "increases", sampling="delta"),
                              ])
    changes = [
        turn("c1_build", "build",
             "给我做个 3D 塔防小游戏：一张网格地图，我点击空格子放置防御塔（放塔花金币）。敌人沿唯一一条固定路线走向基地，塔自动攻击射程内最近的敌人。初始 100 金币、20 点基地生命，敌人漏到基地就扣 1 命。击杀给金币。波次从 1 开始。敌人按固定脚本刷新（别用随机数）。页面加载后先待命，按回车才开始。",
             introduced=["tower_placement", "tower_shooting", "enemy_pathing", "gold_economy", "wave_defense"],
             fields_intro=["gold", "lives", "wave", "towers_placed", "enemy_hp", "enemy_progress"],
             assets=["box_animated", "cesium_man"]),
        turn("c2_add_upgrade", "add",
             "加个塔升级：点击已经建好的塔就能升级，等级提高、每发伤害也提高（升级也花金币）。给我记着塔的等级和伤害。",
             introduced=["tower_upgrade"],
             fields_intro=["tower_level", "tower_damage"]),
        turn("c3_branch_paths", "modify",
             "单路线太单调了，改成 3 条分叉路线，敌人会分散到不同岔路一起进攻，给我反映当前有几条路在走敌人。",
             introduced=[],
             fields_intro=["branching_paths"],
             replaced={"enemy_pathing": branching_replacement}),
        turn("c4_boss_scaling", "modify",
             "难度曲线调一下：敌人血量随波次逐步提高，并且每 5 波出一个血量大幅强化的 Boss。",
             introduced=["boss_waves"],
             fields_intro=["enemy_max_hp", "boss_active"]),
    ]
    text = preamble("grid tower-defense siege", "click grid cells to place and upgrade towers; the rest is automatic.",
                    "enemy waves, spawn timings and paths follow a fixed scripted schedule, never Math.random — automated checks replay exact timings.",
                    extra="- Use the provided /assets/_shared/box_animated.glb for towers and /assets/_shared/cesium_man.glb for enemies where helpful; otherwise build from primitives.\n")
    return suite("Tower Siege 3D — Change Protocol",
                 "Asset-light three.js 3D grid tower-defense used as a 3D change-protocol suite: 4 turns of evolving user requirements (build -> add tower upgrade -> single path to 3 branching paths -> HP scaling + boss waves). Vendored r185, deterministic wave schedule, Enter-gated ready state; stable under headless Chromium with hardware GL.",
                 amap("box_animated", "cesium_man"), ["box_animated", "cesium_man"],
                 "tower_siege_3d", text, schema,
                 ["tower-defense", "threejs", "3d", "change-protocol", "mouse-control", "deterministic-waves", "branching-path", "boss"],
                 criteria, changes)


# ══════════════════════ 5. island_survival_3d (G8 生存建造) ══════════════════════
def build_island_survival():
    schema = {
        "player_x": "player world x on the island; starts at 0",
        "player_z": "player world z on the island; starts at 0",
        "wood": "wood gathered; starts at 0; chopping trees adds wood",
        "stone": "stone gathered; starts at 0; mining rocks adds stone",
        "health": "player health; starts at 100; hazards and night enemies reduce it",
        "gather_actions": "count of manual gather (E) actions performed; starts at 0 (retracted later)",
        "has_tool": "true once a tool has been crafted; a tool doubles the gather rate",
        "gather_rate": "resources gained per gather action; starts at 1 and doubles to 2 with a tool",
        "auto_gather": "true while the player stands inside an auto-gather zone earning passive income",
        "hunger": "hunger meter 0-100; starts at 100 and drains over time; eating berries restores it",
        "is_night": "true during the night phase when enemies roam",
        "berries": "berries held; starts at 3; eating one restores hunger",
    }
    criteria = [
        C("movement_island",
          "WASD moves the player around the island after pressing Enter to start.",
          "input_response",
          "Press Enter, then hold W; verify player_z changes. Hold D; verify player_x changes.",
          [
              A("w_moves", [press("Enter"), wait(200), hold("w", 500)], "player_z", "increases", sampling="delta"),
              A("d_moves", [press("Enter"), wait(200), hold("d", 500)], "player_x", "increases", sampling="delta"),
          ]),
        C("manual_gather",
          "Walking up to a tree or rock and pressing E gathers resources; wood and stone rise and gather_actions counts each swing.",
          "interaction",
          "Press Enter, walk to a tree and press E repeatedly; verify wood rises and gather_actions counts the swings. Walk to a rock; verify stone rises.",
          [
              A("chop_wood", [press("Enter"), wait(200), hold("w", 700), press("e"), press("e"), press("e"), wait(200)], "wood", ">=", 1, sampling="final"),
              A("swing_counted", [press("Enter"), wait(200), hold("w", 700), press("e"), press("e"), wait(200)], "gather_actions", "increases", sampling="delta"),
              A("mine_stone", [press("Enter"), wait(200), hold("d", 700), press("e"), press("e"), press("e"), wait(200)], "stone", ">=", 1, sampling="final"),
          ]),
        C("survival_health",
          "The player has health that starts full; wandering into an environmental hazard drains it.",
          "state_change",
          "Press Enter; verify health starts full, then walk into the hazard ahead and verify health drops.",
          [
              A("health_full", [press("Enter"), wait(200)], "health", "==", 100, tol=0, sampling="final"),
              A("hazard_drains", [press("Enter"), hold("w", 2500), wait(500)], "health", "decreases", sampling="delta"),
          ]),
        C("crafting",
          "Pressing C combines gathered resources into a tool; the tool doubles the gather rate while has_tool is true.",
          "interaction",
          "Press Enter, gather some wood, then press C to craft; verify has_tool turns on and gather_rate doubles.",
          [
              A("tool_crafted", [press("Enter"), wait(200), hold("w", 700), press("e"), press("e"), press("e"), press("c"), wait(200)], "has_tool", "is_true", sampling="final"),
              A("rate_doubled", [press("Enter"), wait(200), hold("w", 700), press("e"), press("e"), press("e"), press("c"), wait(200)], "gather_rate", "increases", sampling="delta"),
          ]),
        C("auto_gather_zone",
          "Standing inside the marked auto-gather zone yields passive resource income without pressing anything; auto_gather is true inside it.",
          "interaction",
          "Press Enter, walk into the zone circle and stand; verify auto_gather is true and wood accrues passively.",
          [
              A("zone_active", [press("Enter"), wait(200), hold("w", 600), wait(2000)], "auto_gather", "is_true", sampling="max_during"),
              A("passive_wood", [press("Enter"), wait(200), hold("w", 600), wait(3000)], "wood", "increases", sampling="delta"),
          ]),
        C("hunger_system",
          "Hunger drains continuously over time; eating a berry restores it.",
          "state_change",
          "Press Enter and wait; verify hunger drains, then eat a berry and verify hunger climbs back.",
          [
              A("hunger_drains", [press("Enter"), wait(5000)], "hunger", "decreases", sampling="delta"),
              A("eat_restores", [press("Enter"), wait(4000), press("r"), wait(300)], "hunger", "increases", sampling="delta"),
          ]),
        C("night_enemies",
          "A day/night cycle runs; at night enemies roam and attack, draining the player's health.",
          "state_change",
          "Press Enter and let time pass into night; verify is_night turns on and health drops to enemy attacks.",
          [
              A("night_falls", [press("Enter"), wait(22000)], "is_night", "is_true", sampling="max_during"),
              A("night_damage", [press("Enter"), wait(22000)], "health", "decreases", sampling="delta"),
          ]),
    ]
    changes = [
        turn("c1_build", "build",
             "给我做个 3D 海岛生存建造小游戏：WASD 在岛上移动，走到树或石头旁边按 E 采集（木头/石头），给我记着采集次数和背包里的木头、石头数量。玩家 100 血，走进危险地带会掉血。页面加载后先待命，按回车才开始。",
             introduced=["movement_island", "manual_gather", "survival_health"],
             fields_intro=["player_x", "player_z", "wood", "stone", "health", "gather_actions"],
             assets=["cesium_man", "animated_cube"]),
        turn("c2_add_crafting", "add",
             "加个合成：按 C 用采集到的资源合成一把工具，有了工具采集效率翻倍。给我显示是否已有工具和当前采集效率。",
             introduced=["crafting"],
             fields_intro=["has_tool", "gather_rate"]),
        turn("c3_swap_autogather", "remove",
             "手动采集太肝了，去掉吧，按 E 不该再能手动采集，采集次数计数也清掉。改成自动采集区：站到圈里就自动持续获得资源。",
             introduced=["auto_gather_zone"],
             retired=["manual_gather"],
             fields_intro=["auto_gather"],
             fields_retired=["gather_actions"],
             absence=[
                 A("no_manual_gather", [press("Enter"), wait(200), hold("w", 700), press("e"), press("e"), press("e"), wait(200)], "gather_actions", "absent"),
             ]),
        turn("c4_hunger_night", "modify",
             "加生存压力：一个饥饿值随时间持续下降，吃浆果能恢复（初始 3 颗浆果）；再加昼夜循环，夜里会刷敌人攻击我。",
             introduced=["hunger_system", "night_enemies"],
             fields_intro=["hunger", "is_night", "berries"]),
    ]
    text = preamble("island survival-crafting", "WASD moves; E gathers; C crafts; R eats a berry.",
                    "resource node positions, the hazard zone, the day/night cycle and night enemy spawns follow a fixed scripted schedule, never Math.random — automated checks replay exact timings.",
                    extra="- Use the provided /assets/_shared/cesium_man.glb for the player and /assets/_shared/animated_cube.glb for trees/rocks/props where helpful; otherwise build from primitives.\n")
    return suite("Island Survival 3D — Change Protocol",
                 "Asset-light three.js 3D island survival-crafting used as a 3D change-protocol suite: 4 turns of evolving user requirements (build -> add crafting -> remove manual gather / add auto-gather zone -> add hunger + night enemies). Vendored r185, deterministic day/night schedule, Enter-gated ready state; stable under headless Chromium with hardware GL.",
                 amap("cesium_man", "animated_cube"), ["cesium_man", "animated_cube"],
                 "island_survival_3d", text, schema,
                 ["survival", "threejs", "3d", "change-protocol", "keyboard-control", "crafting", "deterministic-cycle", "day-night"],
                 criteria, changes)


# ══════════════════════ 6. museum_heist_3d (G9 潜行) ══════════════════════
def build_museum_heist():
    schema = {
        "player_x": "player world x in the museum; starts at 0",
        "player_z": "player world z in the museum; starts at 0",
        "crouching": "true while the player is crouched (Ctrl); crouching avoids the vision cone (retracted later)",
        "detection": "detection meter 0-100; rises inside a guard's vision cone, full means spotted",
        "guard_x": "lead guard world x; patrols a fixed route",
        "guard_z": "lead guard world z; patrols a fixed route",
        "spotted": "true once detection fills and the player is spotted",
        "noise_level": "noise emitted by the player; running raises it, standing still lets it settle",
        "guard_alert": "true while a guard is investigating a noise source",
        "disguised": "true while the player wears a picked-up guard uniform; guards then ignore the player",
        "alarm_active": "true once the alarm is triggered after a spotting",
        "escape_timer": "seconds left to escape once the alarm sounds; starts counting down from 30",
    }
    criteria = [
        C("stealth_movement",
          "Ctrl crouches the player for stealth; while crouched the player can still creep around with WASD.",
          "input_response",
          "Press Enter, then Ctrl; verify crouching is true. Crouch-walk with W; verify player_z changes.",
          [
              A("crouch_on", [press("Enter"), wait(200), press("Control"), wait(150)], "crouching", "is_true", sampling="final"),
              A("crouch_creep", [press("Enter"), wait(200), press("Control"), hold("w", 500)], "player_z", "increases", sampling="delta"),
          ]),
        C("detection_meter",
          "The detection meter starts empty and rises while the player stands exposed in a guard's vision cone; filling it means spotted.",
          "state_change",
          "Press Enter; verify detection starts at zero, then walk into the cone and verify detection rises.",
          [
              A("detection_zero", [press("Enter"), wait(200)], "detection", "==", 0, tol=0, sampling="final"),
              A("detection_rises", [press("Enter"), hold("w", 1800), wait(100)], "detection", "increases", sampling="delta"),
          ]),
        C("guard_patrol",
          "The lead guard walks a fixed patrol route back and forth; its position changes over time.",
          "ai_behavior",
          "Press Enter and watch the guard; verify guard_x advances then reverses along the route.",
          [
              A("guard_outbound", [press("Enter"), wait(1500)], "guard_x", "increases", sampling="delta"),
              A("guard_returns", [press("Enter"), wait(1500), wait(1500)], "guard_x", "decreases", sampling="delta"),
          ]),
        C("noise_system",
          "Running makes noise; a loud noise sends the nearest guard to investigate the source.",
          "interaction",
          "Press Enter and hold Shift to run; verify noise_level rises and a guard becomes alerted.",
          [
              A("run_noisy", [press("Enter"), wait(200), hold("Shift", 800)], "noise_level", ">", 0, sampling="max_during"),
              A("guard_investigates", [press("Enter"), wait(200), hold("Shift", 800), wait(2000)], "guard_alert", "is_true", sampling="max_during"),
          ]),
        C("disguise_system",
          "Picking up a guard uniform disguises the player; while disguised the guards ignore the player and detection no longer rises in the cone.",
          "interaction",
          "Press Enter, walk to the uniform and press E; verify disguised is true, then walk in the cone and verify detection stays flat.",
          [
              A("disguise_on", [press("Enter"), wait(200), hold("w", 800), press("e"), wait(200)], "disguised", "is_true", sampling="final"),
              A("ignored", [press("Enter"), wait(200), hold("w", 800), press("e"), hold("w", 1500), wait(100)], "detection", "delta_le", 0, tol=0.5, sampling="delta"),
          ]),
        C("alarm_trigger",
          "Being spotted triggers the alarm; alarm_active turns on and an escape countdown begins.",
          "state_change",
          "Press Enter and get spotted; verify alarm_active fires and escape_timer starts counting.",
          [
              A("alarm_fires", [press("Enter"), hold("w", 2500), wait(100)], "alarm_active", "is_true", sampling="max_during"),
              A("escape_counts", [press("Enter"), hold("w", 2500), wait(800)], "escape_timer", ">", 0, sampling="final"),
          ]),
        C("guard_converge",
          "Once the alarm sounds all guards converge on the player; guard_x and guard_z close in toward the player.",
          "ai_behavior",
          "Press Enter, trigger the alarm, then wait; verify guard_x and guard_z both move toward the player.",
          [
              A("converge_x", [press("Enter"), hold("w", 2500), wait(2500)], "guard_x", "increases", sampling="delta"),
              A("converge_z", [press("Enter"), hold("w", 2500), wait(2500)], "guard_z", "increases", sampling="delta"),
          ]),
    ]
    changes = [
        turn("c1_build", "build",
             "给我做个 3D 博物馆潜行盗窃小游戏：WASD 移动，按 Ctrl 蹲下潜行。有个保安沿固定路线巡逻，带视野锥；我暴露在视野锥里会被一个侦测条累积，攒满就算被发现。给我显示侦测条、保安位置和我是否被发现。保安路线是固定脚本（别用随机数）。页面加载后先待命，按回车才开始。",
             introduced=["stealth_movement", "detection_meter", "guard_patrol"],
             fields_intro=["player_x", "player_z", "crouching", "detection", "guard_x", "guard_z", "spotted"],
             assets=["cesium_man"]),
        turn("c2_add_noise", "add",
             "加个声音系统：我跑动（按住 Shift）会发出声音，声音太大会引来保安到声源处查看。给我显示噪音值和保安是否进入警戒。",
             introduced=["noise_system"],
             fields_intro=["noise_level", "guard_alert"]),
        turn("c3_swap_disguise", "remove",
             "蹲下潜行太憋屈了，去掉吧，按 Ctrl 不该再能蹲下，蹲下状态字段也清掉。换成伪装系统：捡起一套保安制服穿上，保安就不再盘查我、视野锥也不再累积侦测。",
             introduced=["disguise_system"],
             retired=["stealth_movement"],
             fields_intro=["disguised"],
             fields_retired=["crouching"],
             absence=[
                 A("no_crouch", [press("Enter"), wait(200), press("Control"), wait(150)], "crouching", "absent"),
             ]),
        turn("c4_add_alarm", "modify",
             "加警报状态：一旦被发现就触发警报，所有保安向我包抄过来，我必须在 30 秒内逃出去。给我显示警报状态和倒计时。",
             introduced=["alarm_trigger", "guard_converge"],
             fields_intro=["alarm_active", "escape_timer"]),
    ]
    text = preamble("museum stealth heist", "WASD moves; Ctrl crouches; Shift runs; E interacts/picks up.",
                    "guard patrol routes, vision cones and investigation timings follow a fixed scripted schedule, never Math.random — automated checks replay exact timings.",
                    extra="- Use the provided /assets/_shared/cesium_man.glb for the player and guards where helpful; otherwise build from primitives.\n")
    return suite("Museum Heist 3D — Change Protocol",
                 "Asset-light three.js 3D museum stealth heist used as a 3D change-protocol suite: 4 turns of evolving user requirements (build -> add noise system -> remove crouch stealth / add disguise -> add alarm & escape). Vendored r185, deterministic guard schedule, Enter-gated ready state; stable under headless Chromium with hardware GL.",
                 amap("cesium_man"), ["cesium_man"],
                 "museum_heist_3d", text, schema,
                 ["stealth", "threejs", "3d", "change-protocol", "keyboard-control", "deterministic-patrol", "vision-cone", "alarm"],
                 criteria, changes)


# ══════════════════════ 7. space_docking_3d (G10 载具模拟) ══════════════════════
def build_space_docking():
    schema = {
        "ship_x": "ship world x; starts at 0",
        "ship_z": "ship world z; starts far from the station and closes in on approach",
        "distance": "distance from the ship to the docking port in world units; starts large",
        "speed": "ship speed magnitude in world units/second; starts at 0",
        "fuel": "remaining fuel; starts at 100; thrust burns fuel; 0 fails the mission",
        "docked": "true once the ship is correctly aligned and docked with the station",
        "angle_offset": "angular offset in degrees between ship heading and the docking port axis; 0 is perfect alignment",
        "aligned": "true while angle_offset is within the docking tolerance",
        "auto_approach": "true while the auto-approach system (D) is flying the ship toward the station",
        "score": "docking score based on fuel remaining; starts at 0",
        "mission_failed": "true when fuel runs out before docking",
    }
    criteria = [
        C("thrust_control",
          "WASD plus QE give six-degrees-of-freedom thrust; holding a thrust key accelerates the ship and changes its position.",
          "input_response",
          "Press Enter, then hold W; verify speed rises and ship_z changes. Roll with Q; verify the ship responds.",
          [
              A("thrust_speed", [press("Enter"), wait(200), hold("w", 800)], "speed", "increases", sampling="delta"),
              A("thrust_moves", [press("Enter"), wait(200), hold("w", 800)], "ship_z", "increases", sampling="delta"),
          ]),
        C("station_readout",
          "The target station is visible and the HUD reports the distance to it and the current speed; both update as the ship flies.",
          "state_change",
          "Press Enter and thrust toward the station; verify distance shrinks while speed reads positive.",
          [
              A("distance_closes", [press("Enter"), hold("w", 2000)], "distance", "decreases", sampling="delta"),
              A("speed_readout", [press("Enter"), hold("w", 1200), wait(100)], "speed", ">", 0, sampling="final"),
          ]),
        C("docking_align",
          "Docking requires alignment with the port axis; angle_offset reports the offset and aligned turns true once within tolerance.",
          "input_response",
          "Press Enter, steer toward alignment; verify angle_offset shrinks and aligned becomes true.",
          [
              A("offset_reported", [press("Enter"), wait(300)], "angle_offset", ">=", 0, sampling="final"),
              A("aligned_true", [press("Enter"), hold("a", 1500), wait(200)], "aligned", "is_true", sampling="max_during"),
          ]),
        C("auto_approach_sys",
          "Pressing D engages auto-approach: the ship flies itself toward the station while the player only fine-tunes alignment; auto_approach is true while engaged and distance closes on its own.",
          "interaction",
          "Press Enter, then D; verify auto_approach turns on and distance closes without further thrust input.",
          [
              A("auto_on", [press("Enter"), wait(200), press("d"), wait(300)], "auto_approach", "is_true", sampling="final"),
              A("auto_closes", [press("Enter"), wait(200), press("d"), wait(2500)], "distance", "decreases", sampling="delta"),
          ]),
        C("fuel_limit",
          "Thrust burns fuel; running out of fuel before docking fails the mission.",
          "state_change",
          "Press Enter and thrust continuously; verify fuel drains and that sustained thrust can empty it.",
          [
              A("fuel_burns", [press("Enter"), hold("w", 2000)], "fuel", "decreases", sampling="delta"),
              A("fuel_drains_far", [press("Enter"), hold("w", 6000)], "fuel", "<", 100, sampling="final"),
          ]),
        C("dock_score",
          "A clean dock sets docked true and awards a score that grows with the fuel remaining.",
          "state_change",
          "Press Enter, auto-approach and align to dock; verify docked turns true and score is awarded.",
          [
              A("docked", [press("Enter"), wait(200), press("d"), hold("a", 2000), wait(4000)], "docked", "is_true", sampling="max_during"),
              A("score_awarded", [press("Enter"), wait(200), press("d"), hold("a", 2000), wait(4000)], "score", ">", 0, sampling="final"),
          ]),
    ]
    mission_failure = C("mission_failure",
                        "Burning all fuel before docking fails the mission: mission_failed turns true and the ship never docks.",
                        "state_change",
                        "Press Enter and thrust until the tank is dry; verify mission_failed triggers and docked stays false.",
                        [
                            A("fail_on_empty", [press("Enter"), hold("w", 9000)], "mission_failed", "is_true", sampling="max_during"),
                            A("never_docked", [press("Enter"), hold("w", 9000), wait(100)], "docked", "is_false", sampling="final"),
                        ])
    criteria.append(mission_failure)
    auto_replacement = C("thrust_control",
                         "Manual thrust was retracted: WASD/QE no longer drive the ship directly. Pressing D engages the auto-approach system that flies the ship; speed now reflects the automated approach rather than manual thrust.",
                         "input_response",
                         "Press Enter; verify manual thrust no longer changes speed directly, and that engaging D produces automated motion.",
                         [
                             A("manual_dead", [press("Enter"), wait(200), hold("w", 800)], "speed", "delta_le", 0.01, tol=0.05, sampling="delta"),
                             A("auto_moves_ship", [press("Enter"), wait(200), press("d"), wait(2000)], "ship_z", "increases", sampling="delta"),
                         ])
    changes = [
        turn("c1_build", "build",
             "给我做个 3D 太空对接载具模拟：一艘飞船，WASD 平移推进、QE 翻滚，六自由度操控。远处有个空间站作为对接目标，HUD 实时显示到对接口距离和当前速度。初始燃料 100。推进按固定物理脚本（别用随机数）。页面加载后先待命，按回车才开始。",
             introduced=["thrust_control", "station_readout"],
             fields_intro=["ship_x", "ship_z", "distance", "speed", "fuel", "docked"],
             assets=["box_animated", "animated_cube"]),
        turn("c2_add_alignment", "add",
             "加个对接对准指示器：实时显示我的船头朝向和对接口轴线之间的角度偏差，偏差进入容差范围就算对准。",
             introduced=["docking_align"],
             fields_intro=["angle_offset", "aligned"]),
        turn("c3_swap_autoapproach", "modify",
             "手动推进太难稳了，去掉吧，WASD/QE 不该再直接驱动飞船。换成自动接近：按 D 飞船自己飞向空间站，我只负责微调对准。",
             introduced=["auto_approach_sys"],
             fields_intro=["auto_approach"],
             replaced={"thrust_control": auto_replacement}),
        turn("c4_add_fuel_score", "modify",
             "加燃料限制和计分：推进要耗燃料，燃料耗尽还没对接就算任务失败；成功对接按剩余燃料给我打分。",
             introduced=["fuel_limit", "dock_score", "mission_failure"],
             fields_intro=["score", "mission_failed"]),
    ]
    text = preamble("space docking vehicle simulator", "WASD translates, QE rolls; D engages auto-approach (later).",
                    "the ship physics, station position and fuel burn follow a fixed scripted model, never Math.random — automated checks replay exact timings.",
                    extra="- Use the provided /assets/_shared/box_animated.glb for the ship and /assets/_shared/animated_cube.glb for the station where helpful; otherwise build from primitives.\n")
    return suite("Space Docking 3D — Change Protocol",
                 "Asset-light three.js 3D space docking simulator used as a 3D change-protocol suite: 4 turns of evolving user requirements (build -> add docking alignment indicator -> remove manual thrust / add auto-approach -> add fuel limit + score). Vendored r185, deterministic flight model, Enter-gated ready state; stable under headless Chromium with hardware GL.",
                 amap("box_animated", "animated_cube"), ["box_animated", "animated_cube"],
                 "space_docking_3d", text, schema,
                 ["vehicle-sim", "threejs", "3d", "change-protocol", "keyboard-control", "six-dof", "docking", "fuel"],
                 criteria, changes)


# ══════════════════════ 8. deep_reef_3d (G15 场景漫游) ══════════════════════
def build_deep_reef():
    schema = {
        "player_x": "swimmer world x in the reef; starts at 0",
        "player_z": "swimmer world z in the reef; starts at 0",
        "oxygen": "oxygen meter 0-100; starts at 100 and drains while submerged",
        "shells": "count of collectible shells picked up; starts at 0",
        "flashlight_on": "true while the flashlight (F) is on",
        "battery": "flashlight battery 0-100; starts at 100 and drains while the light is on",
        "creatures_revealed": "count of hidden creatures revealed by the flashlight; starts at 0",
        "submarine": "true once the player is piloting the submarine instead of free-swimming",
        "sonar_range": "radius revealed by the last sonar ping in world units; 0 before any ping",
        "sub_heading": "submarine heading in degrees; changes gradually within a limited turn radius",
        "photos": "count of photo-mode snapshots taken; starts at 0",
        "photo_score": "score from rare creatures captured in photos; starts at 0",
    }
    criteria = [
        C("free_swim",
          "WASD plus mouse look lets the player free-swim through the reef in any direction.",
          "input_response",
          "Press Enter, then hold W; verify player_z changes. Hold D; verify player_x changes.",
          [
              A("swim_forward", [press("Enter"), wait(200), hold("w", 600)], "player_z", "increases", sampling="delta"),
              A("swim_strafe", [press("Enter"), wait(200), hold("d", 600)], "player_x", "increases", sampling="delta"),
          ]),
        C("oxygen_meter",
          "Oxygen drains continuously while submerged; the meter falls over time.",
          "state_change",
          "Press Enter and stay submerged; verify oxygen starts full and drains.",
          [
              A("oxygen_full", [press("Enter"), wait(200)], "oxygen", "==", 100, tol=0, sampling="final"),
              A("oxygen_drains", [press("Enter"), wait(4000)], "oxygen", "decreases", sampling="delta"),
          ]),
        C("shell_collect",
          "Collectible shells are scattered around the reef; swimming into one picks it up and shells counts each pickup.",
          "interaction",
          "Press Enter and swim along the shell path; verify shells increases as shells are collected.",
          [
              A("shell_picked", [press("Enter"), hold("w", 3000)], "shells", "increases", sampling="delta"),
              A("shell_count", [press("Enter"), hold("w", 3000), wait(100)], "shells", ">=", 1, sampling="final"),
          ]),
        C("flashlight",
          "F toggles the flashlight; it drains battery while on and reveals hidden creatures in the dark.",
          "input_response",
          "Press Enter, then F; verify flashlight_on turns on, battery drains, and hidden creatures are revealed.",
          [
              A("light_on", [press("Enter"), wait(200), press("f"), wait(200)], "flashlight_on", "is_true", sampling="final"),
              A("battery_drains", [press("Enter"), wait(200), press("f"), wait(2500)], "battery", "decreases", sampling="delta"),
              A("creatures_revealed", [press("Enter"), wait(200), press("f"), hold("w", 2500), wait(200)], "creatures_revealed", ">=", 1, sampling="final"),
          ]),
        C("submarine_pilot",
          "The submarine replaces free-swimming: it has a limited turn radius so heading changes gradually, and a sonar ping reveals the surrounding map.",
          "input_response",
          "Press Enter (now in the submarine); verify submarine is true, steering changes heading gradually, and a sonar ping reveals range.",
          [
              A("in_submarine", [press("Enter"), wait(300)], "submarine", "is_true", sampling="final"),
              A("sonar_pings", [press("Enter"), wait(200), press("q"), wait(300)], "sonar_range", ">", 0, sampling="final"),
              A("heading_turns", [press("Enter"), wait(200), hold("a", 1500)], "sub_heading", "delta_le", 90, tol=1, sampling="delta"),
          ]),
        C("photo_mode",
          "P enters photo mode and takes a snapshot; capturing rare creatures adds to the photo score.",
          "interaction",
          "Press Enter, find a rare creature and press P; verify photos increments and photo_score is awarded.",
          [
              A("snapshot", [press("Enter"), hold("w", 2000), press("p"), wait(200)], "photos", ">=", 1, sampling="final"),
              A("photo_scored", [press("Enter"), hold("w", 2000), press("p"), wait(300)], "photo_score", ">", 0, sampling="final"),
          ]),
    ]
    sonar_mapping = C("sonar_mapping",
                      "Repeated sonar pings keep revealing the surrounding map; sonar_range reports a positive revealed radius after each ping while piloting the submarine.",
                      "input_response",
                      "Press Enter (in the submarine), ping sonar with Q, then steer; verify sonar_range stays positive and the submarine still advances.",
                      [
                          A("ping_reveals", [press("Enter"), wait(200), press("q"), wait(300)], "sonar_range", ">", 0, sampling="final"),
                          A("sub_advances", [press("Enter"), wait(200), press("q"), hold("w", 1500)], "player_z", "increases", sampling="delta"),
                      ])
    criteria.append(sonar_mapping)
    changes = [
        turn("c1_build", "build",
             "给我做个 3D 水下珊瑚礁漫游场景：WASD 加鼠标视角自由游动，一个氧气值随时间持续消耗（初始 100）。海里散落着可收集的贝壳，游过去就捡到，给我记着捡了几个。场景按固定脚本布置（别用随机数）。页面加载后先待命，按回车才开始。",
             introduced=["free_swim", "oxygen_meter", "shell_collect"],
             fields_intro=["player_x", "player_z", "oxygen", "shells"],
             assets=["fish"]),
        turn("c2_add_flashlight", "add",
             "加个手电筒：按 F 开关，开着会持续耗电（初始电量 100），光照能照出黑暗里藏着的生物。给我显示电量和已照出的生物数。",
             introduced=["flashlight"],
             fields_intro=["flashlight_on", "battery", "creatures_revealed"]),
        turn("c3_swap_submarine", "modify",
             "自由游动太飘了，去掉吧，WASD 不该再让我直接游动。换成驾驶一艘潜艇：转向半径有限（船头慢慢转），再按 Q 声呐 ping 一下揭示周围地图。",
             introduced=["submarine_pilot", "sonar_mapping"],
             retired=["free_swim"],
             fields_intro=["submarine", "sonar_range", "sub_heading"]),
        turn("c4_add_photo", "modify",
             "加个拍照模式：按 P 截一张快照，拍到稀有生物给我加分。给我记着拍照次数和摄影得分。",
             introduced=["photo_mode"],
             fields_intro=["photos", "photo_score"]),
    ]
    text = preamble("underwater reef exploration", "WASD swims (later pilots the submarine); mouse looks; F flashlight; Q sonar; P photo.",
                    "the reef layout, shell positions, creature placements and oxygen drain follow a fixed scripted schedule, never Math.random — automated checks replay exact timings.",
                    extra="- Use the provided /assets/_shared/fish.glb for reef creatures where helpful; otherwise build the reef from primitives.\n")
    return suite("Deep Reef 3D — Change Protocol",
                 "Asset-light three.js 3D underwater reef exploration used as a 3D change-protocol suite: 4 turns of evolving user requirements (build -> add flashlight -> remove free-swim / add submarine + sonar -> add photo mode). Vendored r185, deterministic reef layout, Enter-gated ready state; stable under headless Chromium with hardware GL.",
                 amap("fish", "box_animated"), ["fish", "box_animated"],
                 "deep_reef_3d", text, schema,
                 ["exploration", "threejs", "3d", "change-protocol", "keyboard-control", "mouse-control", "underwater", "photo-mode"],
                 criteria, changes)


# ══════════════════════ 9. cafe_tycoon_3d (G16 模拟经营) ══════════════════════
def build_cafe_tycoon():
    schema = {
        "tables": "count of tables placed in the cafe; starts at 0",
        "queue": "number of customers currently waiting in the queue; starts at 0",
        "gold": "gold earned; starts at 0; serving a customer adds the menu price",
        "served": "count of customers served; starts at 0",
        "menu_items": "count of unlocked menu items; starts at 1 (basic coffee)",
        "price_per_customer": "gold earned per served customer; rises as drinks are unlocked",
        "staff": "count of hired staff; starts at 0; staff auto-serve customers",
        "wages": "wage cost paid per staff per cycle; starts at 0 and rises with staff",
        "auto_serve": "true while staff are auto-serving customers without player clicks",
        "patience": "patience of the frontmost waiting customer 0-100; drains while waiting",
        "reputation": "cafe reputation 0-100; starts at 100; angry walkouts lower it",
        "decor_level": "decor upgrade level; starts at 0; upgrading decor raises reputation",
    }
    criteria = [
        C("table_placement",
          "Clicking a floor spot places a table; tables counts each placement.",
          "interaction",
          "Press Enter, then click a floor spot; verify tables increases.",
          [
              A("table_placed", [press("Enter"), wait(200), click(300, 300), wait(200)], "tables", ">=", 1, sampling="final"),
              A("more_tables", [press("Enter"), wait(200), click(300, 300), wait(150), click(500, 300), wait(200)], "tables", ">=", 2, sampling="final"),
          ]),
        C("customer_queue",
          "Customers arrive over time and join the queue; the queue counter grows as they arrive.",
          "state_change",
          "Press Enter and wait; verify customers arrive and the queue grows.",
          [
              A("customers_arrive", [press("Enter"), wait(4000)], "queue", "increases", sampling="delta"),
              A("queue_forms", [press("Enter"), wait(4000), wait(100)], "queue", ">=", 1, sampling="final"),
          ]),
        C("manual_serve",
          "Clicking a waiting customer serves them: gold is earned, served increments, and the queue shrinks.",
          "interaction",
          "Press Enter, let a customer arrive, then click to serve; verify gold and served rise.",
          [
              A("serve_gold", [press("Enter"), wait(3000), click(400, 300), wait(300)], "gold", "increases", sampling="delta"),
              A("serve_count", [press("Enter"), wait(3000), click(400, 300), wait(300)], "served", ">=", 1, sampling="final"),
          ]),
        C("menu_unlock",
          "Clicking the counter unlocks new drinks; menu_items grows and the price earned per customer rises.",
          "interaction",
          "Press Enter, then click the counter to unlock drinks; verify menu_items and price_per_customer rise.",
          [
              A("drink_unlocked", [press("Enter"), wait(200), click(100, 100), wait(300)], "menu_items", ">=", 2, sampling="final"),
              A("price_rises", [press("Enter"), wait(200), click(100, 100), wait(300)], "price_per_customer", "increases", sampling="delta"),
          ]),
        C("auto_serve_staff",
          "Hiring staff (H) auto-serves customers without player clicks; staff count and wage cost rise together.",
          "interaction",
          "Press Enter, hire staff with H; verify staff rises, wages rise, and auto_serve engages.",
          [
              A("staff_hired", [press("Enter"), wait(200), press("h"), wait(300)], "staff", ">=", 1, sampling="final"),
              A("wages_and_auto", [press("Enter"), wait(200), press("h"), wait(300)], "wages", ">", 0, sampling="final"),
              A("auto_engaged", [press("Enter"), wait(200), press("h"), wait(3000)], "auto_serve", "is_true", sampling="max_during"),
          ]),
        C("patience_reputation",
          "Waiting customers lose patience; if patience empties they leave angry and reputation drops.",
          "state_change",
          "Press Enter and let a customer wait unserved; verify patience drains and reputation eventually falls.",
          [
              A("patience_drains", [press("Enter"), wait(4000)], "patience", "decreases", sampling="delta"),
              A("reputation_falls", [press("Enter"), wait(12000)], "reputation", "decreases", sampling="delta"),
          ]),
        C("decor_upgrade",
          "Upgrading the decor (G) raises the decor level and lifts the cafe's reputation.",
          "interaction",
          "Press Enter, then press G to upgrade decor; verify decor_level rises and reputation improves.",
          [
              A("decor_up", [press("Enter"), wait(200), press("g"), wait(300)], "decor_level", ">=", 1, sampling="final"),
              A("reputation_lifts", [press("Enter"), wait(200), press("g"), wait(300)], "reputation", "increases", sampling="delta"),
          ]),
    ]
    auto_replacement = C("manual_serve",
                         "Click-to-serve was retracted: clicking a waiting customer no longer serves them directly. Customers are now served by hired staff, so gold accrues from auto-service rather than player clicks.",
                         "interaction",
                         "Press Enter, hire staff, and let them auto-serve; verify gold accrues without clicking customers and that clicking alone does nothing.",
                         [
                             A("click_serve_dead", [press("Enter"), wait(3000), click(400, 300), wait(300)], "served", "delta_le", 0, tol=0.01, sampling="delta"),
                             A("staff_serve", [press("Enter"), wait(200), press("h"), wait(5000)], "gold", "increases", sampling="delta"),
                         ])
    changes = [
        turn("c1_build", "build",
             "给我做个 3D 咖啡馆模拟经营：点击地面放桌子，顾客会陆续上门排队（给我记着排队人数）。我点击排队的顾客就完成服务、赚金币，记着赚的金币和已服务人数。顾客按固定脚本上门（别用随机数）。页面加载后先待命，按回车才开始。",
             introduced=["table_placement", "customer_queue", "manual_serve"],
             fields_intro=["tables", "queue", "gold", "served"],
             assets=["cesium_man", "box_animated"]),
        turn("c2_add_menu", "add",
             "加个菜单系统：点击柜台解锁新饮品，解锁后每位顾客消费的单价更高。给我记着已解锁的饮品数和每位顾客的单价。",
             introduced=["menu_unlock"],
             fields_intro=["menu_items", "price_per_customer"]),
        turn("c3_swap_autoserve", "modify",
             "手动点顾客太累了，去掉吧，点击顾客不该再能手动服务。改成雇员工自动服务：按 H 雇人，员工自动招待顾客，但要付工资。",
             introduced=["auto_serve_staff"],
             fields_intro=["staff", "wages", "auto_serve"],
             replaced={"manual_serve": auto_replacement}),
        turn("c4_patience_decor", "modify",
             "加顾客耐心值：排队太久耐心耗尽就会愤怒离店，拉低我的口碑（初始口碑 100）。再按 G 升级装修，能提升口碑。给我显示耐心、口碑和装修等级。",
             introduced=["patience_reputation", "decor_upgrade"],
             fields_intro=["patience", "reputation", "decor_level"]),
    ]
    text = preamble("cafe tycoon management", "click to place tables and (early) serve customers; click the counter to unlock drinks; H hires staff; G upgrades decor.",
                    "customer arrivals and patience drain follow a fixed scripted schedule, never Math.random — automated checks replay exact timings.",
                    extra="- Use the provided /assets/_shared/cesium_man.glb for customers/staff and /assets/_shared/box_animated.glb for tables/counter where helpful; otherwise build from primitives.\n")
    return suite("Cafe Tycoon 3D — Change Protocol",
                 "Asset-light three.js 3D cafe management tycoon used as a 3D change-protocol suite: 4 turns of evolving user requirements (build -> add menu items -> remove click-to-serve / add auto-serve staff -> add patience + decor). Vendored r185, deterministic customer schedule, Enter-gated ready state; stable under headless Chromium with hardware GL.",
                 amap("cesium_man", "box_animated"), ["cesium_man", "box_animated"],
                 "cafe_tycoon_3d", text, schema,
                 ["management", "threejs", "3d", "change-protocol", "mouse-control", "keyboard-control", "deterministic-spawn", "tycoon"],
                 criteria, changes)


BUILDERS = [
    ("neon_racer_3d", build_neon_racer),
    ("dungeon_crawler_3d", build_dungeon_crawler),
    ("roguelike_tower_3d", build_roguelike_tower),
    ("tower_siege_3d", build_tower_siege),
    ("island_survival_3d", build_island_survival),
    ("museum_heist_3d", build_museum_heist),
    ("space_docking_3d", build_space_docking),
    ("deep_reef_3d", build_deep_reef),
    ("cafe_tycoon_3d", build_cafe_tycoon),
]


def main():
    for sid, builder in BUILDERS:
        s = builder()
        out = BENCH / sid / "suite.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(s, ensure_ascii=False, indent=2) + "\n")
        print(f"wrote {out}")


if __name__ == "__main__":
    main()
