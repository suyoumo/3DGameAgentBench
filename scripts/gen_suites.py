#!/usr/bin/env python3
"""Generate 9 long-horizon benchmark suite.json files."""
import json
from pathlib import Path

ROOT = Path("/Users/yuanhang.xiao/Desktop/threejs-arena/benchmarks")

SYSTEM_CONSTRAINTS = "MANDATORY RULES:\n1. Load the engine with `import { THREE, Arena } from '/assets/_shared/arena-boot.js'` inside a `<script type=\"module\">`, after declaring the importmap — arena-boot.js loads three.js r185 and then /assets/_shared/arena-engine.js for you.\n2. Use Arena.AssetLoader to load ALL provided .glb assets.\n3. Use Arena.Game, Arena.CameraController, Arena.CollisionUtils.\n4. Expose window.__arena_state every frame.\n5. Write a complete, working implementation that fully realizes ALL features described below.\n6. All GLB assets MUST be loaded and visible.\n7. Immediately playable on load.\n8. Arena.AssetLoader handles Draco-compressed GLB automatically.\n\nTHREE.JS STACK — three.js r185, no internet access:\n- importmap: {\"imports\": {\"three\": \"/assets/_shared/three/build/three.module.min.js\", \"three/addons/\": \"/assets/_shared/three/jsm/\"}}\n- No CDN fetches. r185 API: BufferGeometry, SRGBColorSpace, CapsuleGeometry available.\n- Module-scoped: use addEventListener or window.foo = foo for globals."

HTML_BLOCK = '''## YOUR HTML STRUCTURE
```html
<!DOCTYPE html>
<html><head><meta charset="UTF-8"><style>*{margin:0}body{overflow:hidden}</style></head>
<body>
<script type="importmap">
{"imports": {"three": "/assets/_shared/three/build/three.module.min.js",
             "three/addons/": "/assets/_shared/three/jsm/"}}
</script>
<script type="module">
import { THREE, Arena } from '/assets/_shared/arena-boot.js';
// YOUR GAME CODE HERE
</script>
</body></html>
```'''

API_BLOCK = '''## AVAILABLE ENGINE API (DO NOT REWRITE)
- `new Arena.Game()` — creates scene, renderer, camera, lighting, input, HUD, minimap
- `game.init()` / `game.start()`
- `game.addEntity(entity)` / `game.removeEntity(entity)`
- `game.input` — .forward, .backward, .left, .right, .sprint, .interact
- `game.hud` — .addText(id, opts), .setText(id, text), .showPrompt(text, duration)
- `game.minimap` — .addEntity(entity, color, size), .update(centerPos)
- `game.cameraController` — .follow(entity), .setOffset(x,y,z)
- `game.assets` — .load(url), .loadAll({name: url, ...})
- `Arena.CollisionUtils.checkDistance(a,b,r)`, `.resolveCollisions(entity, obstacles)`'''


def det(aid, setup, field, op, value=None, sampling="final"):
    return {"id": aid, "mode": "deterministic", "setup": setup,
            "field": field, "op": op, "value": value, "sampling": sampling}


def agt(aid, desc):
    return {"id": aid, "mode": "agent", "description": desc}


def crit(cid, desc, check_type, hint, assertions):
    return {"id": cid, "description": desc, "check_type": check_type,
            "verification_hint": hint, "assertions": assertions}


def mile(mid, title, sections, fields, assets, criteria):
    return {"id": mid, "title": title, "sections": sections,
            "state_fields": fields, "assets": assets, "criteria": criteria}


def asset(url, desc):
    return {"url": url, "description": desc}


CESIUM = "/assets/_shared/cesium_man.glb"
BOX = "/assets/_shared/box_animated.glb"
CUBE = "/assets/_shared/animated_cube.glb"
FISH = "/assets/_shared/fish.glb"


def build_text(intro, sections, fields):
    """fields: list of (name, type)."""
    lines = [intro, "", HTML_BLOCK, "", API_BLOCK, "", "## GAME LOGIC TO IMPLEMENT", ""]
    for s in sections:
        lines.append(s.strip("\n"))
        lines.append("")
    n = len(sections) + 1
    lines.append(f"### {n}. WINDOW STATE")
    lines.append("Expose `window.__arena_state` every frame with this exact shape:")
    lines.append("```js")
    lines.append("window.__arena_state = {")
    for name, typ in fields:
        lines.append(f"  {name}: {typ},")
    lines.append("}")
    lines.append("```")
    return "\n".join(lines)


def build_suite(name, description, assets, prompt_id, intro, sections, fields,
                tags, expected_assets, criteria, milestones):
    field_names = [f[0] for f in fields]
    # sanity: milestone partition
    all_mf = []
    all_mc = []
    for m in milestones:
        all_mf.extend(m["state_fields"])
        all_mc.extend(m["criteria"])
    assert sorted(all_mf) == sorted(field_names), f"{prompt_id}: field partition mismatch\n missing={set(field_names)-set(all_mf)} extra={set(all_mf)-set(field_names)}"
    assert len(all_mf) == len(set(all_mf)), f"{prompt_id}: duplicate fields"
    crit_ids = [c["id"] for c in criteria]
    assert sorted(all_mc) == sorted(crit_ids), f"{prompt_id}: criteria coverage mismatch"
    assert len(criteria) == 8, f"{prompt_id}: need 8 criteria"
    for c in criteria:
        assert 2 <= len(c["assertions"]) <= 3, f"{prompt_id}: {c['id']} assertions count"
    text = build_text(intro, sections, fields)
    return {
        "name": name,
        "description": description,
        "version": "1.0",
        "assets": assets,
        "system_constraints": SYSTEM_CONSTRAINTS,
        "prompts": [{
            "id": prompt_id,
            "text": text,
            "difficulty": "hard",
            "tags": tags,
            "expected_assets": expected_assets,
            "criteria": criteria,
            "milestones": milestones,
        }],
        "difficulty_tier": "hard",
        "difficulty_tier_basis": "structural: multi-system cross-dependency chain where later milestones modify earlier core-loop state",
    }


HOLD_W = [{"type": "hold_key", "key": "KeyW", "ms": 2000}]
HOLD_W_SHORT = [{"type": "hold_key", "key": "KeyW", "ms": 1000}]
CLICK = [{"type": "click", "x": 400, "y": 300}]
CLICK2 = [{"type": "click", "x": 400, "y": 300}, {"type": "click", "x": 400, "y": 300}]

GAMES = {}

# ---------------------------------------------------------------------------
# 1. survival_crafting_base
# ---------------------------------------------------------------------------
GAMES["survival_crafting_base"] = build_suite(
    name="Survival Crafting Base",
    description="3D survival game: gather resources, craft tools, build a shelter, manage hunger and thirst, and survive nocturnal enemies across a day/night cycle.",
    assets={
        "player": asset(CESIUM, "Player survivor character"),
        "resource_node": asset(BOX, "Harvestable resource node (tree/rock)"),
        "crafted_tool": asset(CUBE, "Crafted tool / weapon model"),
        "night_enemy": asset(CESIUM, "Nocturnal hostile creature (dark tint)"),
    },
    prompt_id="survival_crafting_base",
    intro="Build a 3D survival crafting game with resource gathering, tool crafting, base building, hunger/thirst management, a day/night cycle, and nocturnal enemies, on top of the pre-provided arena-engine.js base library.",
    sections=[
        """### 1. MOVEMENT AND RESOURCE GATHERING
- Third-person survivor (cesium_man.glb) with 8-directional movement at 4.5 m/s on a 60x60m terrain.
- Sprint: Shift, 7 m/s, drains stamina 18/s; stamina max 100, regen 12/s when idle.
- Resource nodes (box_animated.glb) scattered: trees give wood, rocks give stone.
- Harvest: hold Interact (E) facing a node within 2m; each harvest tick yields 1 unit over 0.6s.
- Bare-hand harvest rate is 1 unit/tick; nodes have 10 HP and deplete, then respawn after 30s elsewhere.
- Inventory caps: wood and stone each max 50. Picking up beyond cap is ignored.
- Camera: orbit follow behind player; collision capsule radius 0.4m height 1.8m.""",
        """### 2. CRAFTING AND TOOLS
- Crafting menu (C key) lists recipes: axe (wood 5), pickaxe (wood 3 + stone 3), spear (wood 4 + stone 2).
- Craft consumes resources and adds the tool to inventory; equipping a tool (number keys) shows animated_cube.glb in hand.
- Tools MODIFY gathering: axe doubles wood harvest rate, pickaxe doubles stone harvest rate (read inventory/equipped_tool).
- Spear equips a melee attack (left-click) dealing 15 damage to enemies; bare hands deal 3.
- Crafting is only allowed when inventory has the required resources; otherwise show a HUD denial prompt.
- Tool durability: 60 uses, then it breaks and is removed, reverting harvest rate to bare-hand.""",
        """### 3. HUNGER AND THIRST
- Hunger and thirst each start at 100 and decay over time (hunger 1.5/s, thirst 2.0/s); sprinting doubles decay.
- These MODIFY movement: if hunger OR thirst is below 20, max movement speed is halved and stamina regen stops.
- Berries (food) and water pools restore 25 hunger / 30 thirst on Interact; finite uses then deplete.
- If hunger or thirst reaches 0, player_health drains 2/s until restored.
- HUD shows hunger and thirst bars; low values flash a warning prompt.""",
        """### 4. BUILDING AND SHELTER
- Build mode (B key) places structures from inventory: wall (wood 3), campfire (wood 5).
- Walls are static colliders that BLOCK both player and enemy movement (resolveCollisions).
- Campfire emits a light radius of 8m; enemies refuse to enter the lit radius (steer around).
- Placing consumes resources; cannot place if insufficient or overlapping another structure.
- Structures have HP and can be damaged by night enemies; destroyed structures are removed.
- Sheltered state: player within 8m of a campfire is considered sheltered (affects enemy targeting).""",
        """### 5. DAY NIGHT CYCLE
- Time advances continuously; full day/night cycle is 120s (day 80s, night 40s).
- Sun light intensity lerps with time; night dims ambient light and enables campfire glow.
- Time-of-day MODIFIES spawning: enemies only spawn during night, at terrain edges.
- HUD clock shows current phase (DAY/NIGHT) and progress bar toward next phase.
- At dawn all surviving enemies flee and despawn.""",
        """### 6. NIGHT ENEMIES AND COMBAT
- During night, up to 4 enemies (cesium_man.glb dark tint) spawn and hunt the player at 3.8 m/s.
- Enemy AI: seek player, but avoid campfire light radius and collide with walls (reads building system).
- Enemy melee attack within 1.8m deals 8 damage to player_health on a 1.2s cooldown.
- Enemies attack structures blocking their path (5 damage/hit to structure HP).
- Player attacks with equipped spear (left-click); enemy HP 30; on death drops 1 food.
- Enemy state machine: SPAWN -> HUNT -> ATTACK -> FLEE (at dawn) -> DEAD.""",
        """### 7. HEALTH AND DEATH
- player_health max 100, regen 1/s only when hunger AND thirst are above 50 (reads survival system).
- Damage sources: enemy attacks, starvation/dehydration, falling off terrain edge.
- Death at health 0: respawn at origin, lose 25% of carried wood/stone, reset hunger/thirst to 60.
- Track enemies_killed and structures_built lifetime counters.
- HUD health bar (red) top-left; death shows a respawn prompt.""",
        """### 8. HUD AND MINIMAP
- HUD bars: health (red), hunger (orange), thirst (blue), stamina (yellow) top-left.
- Resource counters (wood, stone) and equipped tool name top-right.
- Day/night clock and phase progress bar top-center.
- Minimap bottom-right: player (white), resource nodes (green), enemies (red), campfires (yellow).
- All HUD percentages exposed as 0-100 numbers in window state.""",
    ],
    fields=[
        ("player_pos", "THREE.Vector3"), ("player_vel", "THREE.Vector3"), ("speed", "number"),
        ("stamina", "number"), ("is_sprinting", "boolean"), ("is_harvesting", "boolean"),
        ("wood", "number"), ("stone", "number"), ("nodes_harvested", "number"),
        ("equipped_tool", "string|null"), ("tools_crafted", "number"), ("craft_menu_open", "boolean"),
        ("harvest_rate_mult", "number"), ("hunger", "number"), ("thirst", "number"),
        ("hunger_rate", "number"), ("thirst_rate", "number"), ("speed_penalty_active", "boolean"),
        ("structures_built", "number"), ("walls_count", "number"), ("campfires_count", "number"),
        ("build_mode_active", "boolean"), ("is_sheltered", "boolean"),
        ("time_of_day", "number"), ("is_night", "boolean"), ("day_count", "number"), ("cycle_progress", "number"),
        ("enemies_alive", "number"), ("enemies_killed", "number"), ("nearest_enemy_dist", "number"),
        ("nearest_enemy_state", "string"), ("player_damage_dealt", "number"),
        ("player_health", "number"), ("max_health", "number"), ("is_dead", "boolean"),
        ("health_regen_active", "boolean"),
        ("hud_health_pct", "number"), ("hud_hunger_pct", "number"), ("hud_thirst_pct", "number"),
        ("hud_stamina_pct", "number"), ("minimap_entities", "number"),
    ],
    tags=["survival", "crafting", "base-building", "resource-gathering", "hunger", "thirst",
          "day-night-cycle", "enemy-ai", "tools", "stamina"],
    expected_assets=["player", "resource_node", "crafted_tool", "night_enemy"],
    criteria=[
        crit("movement_and_gathering", "Player moves with WASD, sprints draining stamina, and harvests resource nodes by holding Interact, accumulating wood and stone.",
             "input_response", "Hold W 2s verify speed>3. Hold E near node verify wood/stone increases.",
             [det("speed_on_W", HOLD_W, "speed", ">", 3, "max_during"),
              det("wood_is_number", [], "wood", "is_number", None, "final"),
              agt("gather_resources", "Move to a resource node, hold Interact, and confirm wood or stone increases and nodes_harvested increments.")]),
        crit("crafting_and_tools", "Crafting menu converts resources into tools; equipping a tool changes harvest rate multiplier and enables spear combat.",
             "interaction", "Open craft menu, craft a tool, verify tools_crafted increases and harvest_rate_mult changes.",
             [det("tools_crafted_number", [], "tools_crafted", "is_number", None, "final"),
              det("harvest_rate_mult_number", [], "harvest_rate_mult", "is_number", None, "final"),
              agt("craft_a_tool", "Open the crafting menu, craft an affordable tool, and confirm resources are consumed and equipped_tool updates.")]),
        crit("hunger_thirst_survival", "Hunger and thirst decay over time and, when low, halve movement speed and stop stamina regen; consuming food/water restores them.",
             "state_change", "Wait and verify hunger/thirst decrease; verify speed_penalty_active toggles when low.",
             [det("hunger_is_number", [], "hunger", "is_number", None, "final"),
              det("thirst_decreases", [{"type": "wait", "ms": 3000}], "thirst", "decreases", None, "delta"),
              agt("consume_restores", "Consume food or water and confirm the corresponding stat increases.")]),
        crit("building_shelter", "Build mode places walls (colliders) and campfires (light safe-zone) consuming resources; sheltered state set near campfire.",
             "interaction", "Enter build mode, place a structure, verify structures_built increases.",
             [det("structures_built_number", [], "structures_built", "is_number", None, "final"),
              det("build_mode_bool", [{"type": "press_key", "key": "KeyB"}], "build_mode_active", "is_true", None, "max_during"),
              agt("place_structure", "Enter build mode and place a wall or campfire, confirming resource cost is deducted and the structure appears.")]),
        crit("day_night_cycle", "Time advances through a day/night cycle; night flag toggles and drives enemy spawning.",
             "state_change", "Wait and verify time_of_day changes and cycle_progress advances.",
             [det("time_of_day_number", [], "time_of_day", "is_number", None, "final"),
              det("cycle_progress_changes", [{"type": "wait", "ms": 3000}], "cycle_progress", "delta_gt", 0, "delta"),
              agt("night_transitions", "Observe the clock over time and confirm the phase transitions between DAY and NIGHT.")]),
        crit("night_enemy_combat", "Nocturnal enemies spawn at night, hunt the player while avoiding campfire light and walls, and can be killed with a spear.",
             "ai_behavior", "At night verify enemies_alive>0; attack one and verify player_damage_dealt increases.",
             [det("nearest_enemy_state_exists", [], "nearest_enemy_state", "exists", None, "final"),
              det("damage_dealt_increases", CLICK2, "player_damage_dealt", "increases", None, "delta"),
              agt("enemy_hunts_player", "During night, confirm an enemy moves toward the player and steers around campfire light or walls.")]),
        crit("health_and_death", "Player health regenerates only when well-fed and hydrated, takes damage from enemies/starvation, and death triggers respawn with resource loss.",
             "state_change", "Verify player_health>0 and regen flag reflects survival stats.",
             [det("player_health_positive", [], "player_health", ">", 0, "final"),
              det("max_health_number", [], "max_health", "is_number", None, "final"),
              agt("death_respawn", "Reduce health to zero and confirm is_dead becomes true then the player respawns with reduced resources.")]),
        crit("hud_minimap", "HUD shows health/hunger/thirst/stamina bars, resource counts, day-night clock, and a minimap of entities.",
             "scene_graph", "Verify hud_health_pct and hud_hunger_pct are numbers in range.",
             [det("hud_health_pct_number", [], "hud_health_pct", "is_number", None, "final"),
              det("hud_hunger_pct_number", [], "hud_hunger_pct", "is_number", None, "final"),
              det("minimap_entities_number", [], "minimap_entities", "is_number", None, "final")]),
    ],
    milestones=[
        mile("m1_gathering", "Movement, stamina, resource gathering", [1],
             ["player_pos", "player_vel", "speed", "stamina", "is_sprinting", "is_harvesting",
              "wood", "stone", "nodes_harvested"],
             ["player", "resource_node"], ["movement_and_gathering"]),
        mile("m2_crafting", "Crafting and tools modify gathering", [2],
             ["equipped_tool", "tools_crafted", "craft_menu_open", "harvest_rate_mult"],
             ["player", "resource_node", "crafted_tool"], ["crafting_and_tools"]),
        mile("m3_survival", "Hunger and thirst modify movement", [3],
             ["hunger", "thirst", "hunger_rate", "thirst_rate", "speed_penalty_active"],
             ["player", "resource_node"], ["hunger_thirst_survival"]),
        mile("m4_building", "Base building and shelter zones", [4],
             ["structures_built", "walls_count", "campfires_count", "build_mode_active", "is_sheltered"],
             ["player", "resource_node", "crafted_tool"], ["building_shelter"]),
        mile("m5_cycle", "Day/night cycle drives spawning", [5],
             ["time_of_day", "is_night", "day_count", "cycle_progress"],
             ["player"], ["day_night_cycle"]),
        mile("m6_enemies", "Night enemies, combat, health, HUD", [6, 7, 8],
             ["enemies_alive", "enemies_killed", "nearest_enemy_dist", "nearest_enemy_state",
              "player_damage_dealt", "player_health", "max_health", "is_dead", "health_regen_active",
              "hud_health_pct", "hud_hunger_pct", "hud_thirst_pct", "hud_stamina_pct", "minimap_entities"],
             ["player", "night_enemy", "crafted_tool"],
             ["night_enemy_combat", "health_and_death", "hud_minimap"]),
    ],
)

print("game 1 ok")

# ---------------------------------------------------------------------------
# 2. mech_warfare
# ---------------------------------------------------------------------------
GAMES["mech_warfare"] = build_suite(
    name="Mech Warfare",
    description="Pilot a battle mech with multiple weapons, heat management, zoned armor, enemy mechs, and destructible terrain in an arena duel.",
    assets={
        "player_mech": asset(CESIUM, "Player-controlled battle mech"),
        "enemy_mech": asset(CESIUM, "Enemy mech (red tint)"),
        "projectile": asset(CUBE, "Weapon projectile / ordnance"),
        "terrain_block": asset(BOX, "Destructible terrain block"),
    },
    prompt_id="mech_warfare",
    intro="Build a 3D mech combat game with weighted movement, weapon heat management, zoned armor, enemy mech AI, and destructible terrain, on top of the pre-provided arena-engine.js base library.",
    sections=[
        """### 1. MECH MOVEMENT AND CAMERA
- Pilot a heavy mech (cesium_man.glb) on a 70x70m arena; base move speed 4 m/s, accel limited by mass (slow ramp).
- Strafe with A/D, reverse with S; turning rate is limited (mech rotates gradually, not instant).
- Boost dash: Shift, bursts to 9 m/s for 0.6s, costs 30 boost energy; energy regen 15/s.
- Camera: chase cam behind mech with mouse-orbit; collision capsule radius 0.8m height 3m.
- Momentum: velocity lerps toward desired direction, giving heavy inertia.""",
        """### 2. WEAPONS AND HEAT MANAGEMENT
- Two weapons: autocannon (left-click, 12 damage, fast) and missile (right-click, 40 damage, slow reload).
- Each shot adds heat (autocannon +8, missile +25); heat max 100, dissipates 20/s.
- Heat MODIFIES firing: at heat >= 90 the mech enters overheat lockout and cannot fire until heat drops below 40.
- Projectiles (animated_cube.glb) travel 30 m/s, collide with mechs and terrain, expire after 2.5s.
- Weapon ammo: autocannon 200 rounds, missile 8; reload with R when ammo depletes.
- Muzzle flash and recoil kick on fire.""",
        """### 3. ARMOR ZONES
- Mech armor split into 3 zones: front, side, rear, each with own HP (front 150, side 100, rear 80).
- Incoming damage is applied to the zone facing the attacker (dot product of hit direction vs facing).
- Armor MODIFIES movement: when any zone reaches 0, max speed is reduced 25% per destroyed zone.
- Damage to a zone is reduced by that zone's remaining armor fraction (degrading mitigation).
- Zone HP shown on HUD as a schematic; destroyed zones spark.""",
        """### 4. ENEMY MECH AI
- 2 enemy mechs spawn at arena edges; AI state machine PATROL -> ENGAGE -> FLANK -> RETREAT -> DEAD.
- Enemies strafe to attack the player's weaker side/rear armor (reads player armor zones).
- Enemy weapons fire projectiles at predicted player position every 1.8s (15 damage).
- Enemies retreat to a repair pad when their own total armor drops below 30%.
- Enemy detects player within 40m and maintains an engagement band of 15-25m.""",
        """### 5. DESTRUCTIBLE TERRAIN
- Arena scattered with destructible terrain blocks (box_animated.glb), each 50 HP.
- Projectiles damage blocks; at 0 HP a block shatters and is removed, opening new paths.
- Blocks are static colliders that block mech movement and projectiles (resolveCollisions).
- Destroying terrain MODIFIES navigation: enemy pathing re-routes through cleared gaps.
- Debris particles on destruction; track blocks_destroyed counter.""",
        """### 6. HUD AND TARGETING
- HUD: heat bar (orange), boost energy bar (cyan), ammo counters, armor zone schematic.
- Target lock: Tab locks onto nearest enemy; locked target highlighted and leads reticle.
- Minimap bottom-right: player (white), enemies (red), terrain blocks (gray), repair pads (green).
- Warning prompts on overheat and low ammo.
- All HUD percentages exposed as 0-100 numbers.""",
    ],
    fields=[
        ("player_pos", "THREE.Vector3"), ("player_vel", "THREE.Vector3"), ("speed", "number"),
        ("boost_energy", "number"), ("is_boosting", "boolean"), ("turn_rate", "number"),
        ("heat", "number"), ("max_heat", "number"), ("is_overheated", "boolean"),
        ("autocannon_ammo", "number"), ("missile_ammo", "number"), ("shots_fired", "number"),
        ("projectiles_active", "number"),
        ("armor_front", "number"), ("armor_side", "number"), ("armor_rear", "number"),
        ("armor_max_total", "number"), ("speed_penalty_from_armor", "number"),
        ("enemies_alive", "number"), ("enemies_killed", "number"), ("nearest_enemy_state", "string"),
        ("nearest_enemy_dist", "number"), ("player_damage_dealt", "number"), ("damage_taken", "number"),
        ("terrain_blocks_alive", "number"), ("blocks_destroyed", "number"),
        ("hud_heat_pct", "number"), ("hud_boost_pct", "number"), ("lock_on_active", "boolean"),
        ("minimap_entities", "number"),
    ],
    tags=["mech", "combat", "heat-management", "armor-zones", "destructible-terrain", "enemy-ai",
          "projectiles", "boost-dash", "targeting", "vehicles"],
    expected_assets=["player_mech", "enemy_mech", "projectile", "terrain_block"],
    criteria=[
        crit("mech_movement", "Heavy mech moves with WASD with inertia-limited acceleration and a boost dash consuming boost energy.",
             "input_response", "Hold W 2s verify speed>2. Hold Shift verify boost_energy decreases.",
             [det("speed_on_W", HOLD_W, "speed", ">", 2, "max_during"),
              det("boost_decreases", [{"type": "hold_key", "key": "ShiftLeft", "ms": 1500}], "boost_energy", "decreases", None, "delta"),
              agt("inertia_turning", "Drive and confirm the mech accelerates gradually and turns with limited rate rather than instantly.")]),
        crit("weapons_and_heat", "Firing weapons adds heat; overheat locks out firing until cooled. Autocannon and missile have separate ammo.",
             "interaction", "Fire repeatedly, verify heat increases and shots_fired increments.",
             [det("heat_increases", CLICK2, "heat", "increases", None, "delta"),
              det("shots_fired_increases", CLICK2, "shots_fired", "increases", None, "delta"),
              agt("overheat_lockout", "Fire until heat is very high and confirm is_overheated becomes true and firing is blocked until it cools.")]),
        crit("armor_zones", "Armor is split into front/side/rear zones; damage applies to the facing zone and destroyed zones reduce movement speed.",
             "state_change", "Verify armor zone fields are numbers and speed_penalty reflects damage.",
             [det("armor_front_number", [], "armor_front", "is_number", None, "final"),
              det("armor_max_total_positive", [], "armor_max_total", ">", 0, "final"),
              agt("zone_damage", "Take damage from a side and confirm the corresponding armor zone decreases and speed penalty updates.")]),
        crit("enemy_mech_ai", "Enemy mechs patrol, engage, flank toward weak armor, and retreat when damaged.",
             "ai_behavior", "Verify enemies_alive>=1 and nearest_enemy_state exists; engage and confirm state changes.",
             [det("enemies_alive_initial", [], "enemies_alive", ">=", 1, "final"),
              det("nearest_enemy_state_exists", [], "nearest_enemy_state", "exists", None, "final"),
              agt("enemy_flanks", "Engage an enemy and confirm it strafes to attack side/rear armor or retreats when low.")]),
        crit("destructible_terrain", "Terrain blocks block movement and projectiles and can be destroyed, opening new paths.",
             "physics", "Shoot a block and verify blocks_destroyed can increase; verify terrain_blocks_alive is a number.",
             [det("terrain_blocks_alive_number", [], "terrain_blocks_alive", "is_number", None, "final"),
              det("blocks_destroyed_number", [], "blocks_destroyed", "is_number", None, "final"),
              agt("destroy_block", "Fire at a terrain block until it shatters and confirm blocks_destroyed increments and the path opens.")]),
        crit("projectile_combat", "Projectiles travel, collide with mechs/terrain, and apply damage; player damage dealt accumulates on hits.",
             "physics", "Fire at an enemy and verify player_damage_dealt increases.",
             [det("projectiles_active_number", [], "projectiles_active", "is_number", None, "final"),
              det("damage_dealt_increases", CLICK2, "player_damage_dealt", "increases", None, "delta"),
              agt("projectile_hits", "Fire at an enemy mech and confirm projectiles spawn, travel, and reduce enemy armor on impact.")]),
        crit("damage_tracking", "Damage taken and enemies killed are tracked; player armor depletes from enemy fire.",
             "state_change", "Verify damage_taken and player_damage_dealt are numbers.",
             [det("damage_taken_number", [], "damage_taken", "is_number", None, "final"),
              det("enemies_killed_number", [], "enemies_killed", "is_number", None, "final")]),
        crit("hud_targeting", "HUD shows heat, boost, ammo, armor schematic, target lock, and minimap.",
             "scene_graph", "Verify hud_heat_pct and hud_boost_pct are numbers; toggle lock-on.",
             [det("hud_heat_pct_number", [], "hud_heat_pct", "is_number", None, "final"),
              det("lock_on_active_bool", [{"type": "press_key", "key": "Tab"}], "lock_on_active", "exists", None, "final"),
              det("minimap_entities_number", [], "minimap_entities", "is_number", None, "final")]),
    ],
    milestones=[
        mile("m1_movement", "Mech movement, inertia, boost", [1],
             ["player_pos", "player_vel", "speed", "boost_energy", "is_boosting", "turn_rate"],
             ["player_mech"], ["mech_movement"]),
        mile("m2_weapons", "Weapons and heat modify firing", [2],
             ["heat", "max_heat", "is_overheated", "autocannon_ammo", "missile_ammo", "shots_fired", "projectiles_active"],
             ["player_mech", "projectile"], ["weapons_and_heat", "projectile_combat"]),
        mile("m3_armor", "Armor zones modify movement", [3],
             ["armor_front", "armor_side", "armor_rear", "armor_max_total", "speed_penalty_from_armor"],
             ["player_mech"], ["armor_zones"]),
        mile("m4_enemies", "Enemy mech AI", [4],
             ["enemies_alive", "enemies_killed", "nearest_enemy_state", "nearest_enemy_dist",
              "player_damage_dealt", "damage_taken"],
             ["player_mech", "enemy_mech", "projectile"], ["enemy_mech_ai", "damage_tracking"]),
        mile("m5_terrain", "Destructible terrain", [5],
             ["terrain_blocks_alive", "blocks_destroyed"],
             ["player_mech", "terrain_block", "projectile"], ["destructible_terrain"]),
        mile("m6_hud", "HUD and targeting", [6],
             ["hud_heat_pct", "hud_boost_pct", "lock_on_active", "minimap_entities"],
             ["player_mech", "enemy_mech"], ["hud_targeting"]),
    ],
)
print("game 2 ok")

# ---------------------------------------------------------------------------
# 3. space_flight_sim
# ---------------------------------------------------------------------------
GAMES["space_flight_sim"] = build_suite(
    name="Space Flight Sim",
    description="6DOF spaceship flight with orbital gravity, ship systems (shields/weapons/engines), radar, and docking/trading at stations.",
    assets={
        "player_ship": asset(CESIUM, "Player spaceship"),
        "station": asset(BOX, "Trade station / docking platform"),
        "projectile": asset(CUBE, "Laser bolt / missile"),
        "asteroid": asset(CUBE, "Asteroid / orbital body"),
    },
    prompt_id="space_flight_sim",
    intro="Build a 3D space flight simulator with 6DOF flight, orbital gravity, ship systems management, combat, and station docking/trading, on top of the pre-provided arena-engine.js base library.",
    sections=[
        """### 1. 6DOF FLIGHT MODEL
- Pilot a ship (cesium_man.glb as cockpit proxy) in open space with full 6 degrees of freedom.
- Thrust: W/S forward/back thrust (accel 6 m/s^2), A/D strafe, R/F vertical thrust.
- Rotation: pitch (up/down arrows), yaw (left/right arrows), roll (Q/E); angular velocity with damping.
- Velocity persists (Newtonian); max speed 60 m/s; retro-thrust to brake.
- Camera: chase cam behind ship; ship has sphere collider radius 1.5m.""",
        """### 2. ORBITAL MECHANICS
- A central planet (large sphere) exerts gravity: acceleration = G * M / r^2 toward center.
- Gravity MODIFIES velocity each frame; near the planet the ship falls inward unless thrusting.
- Orbit prediction line shows projected trajectory for the next 5s based on current state.
- Entering atmosphere radius (< 20m from surface) applies drag and hull heating.
- Track altitude (distance to planet surface) and orbital speed.""",
        """### 3. SHIELD AND HULL SYSTEMS
- Shields (max 100) absorb incoming damage before hull; shields regen 5/s after 3s without hits.
- Hull (max 100) is permanent damage; at 0 the ship is destroyed and respawns at station.
- Shield MODIFIES combat: while shields > 0, hull takes no damage; shield hit flashes blue.
- Power distribution: shift power between shields/engines/weapons (number keys) boosting one system's efficiency at the cost of others.
- Damage taken counter tracks cumulative hull damage.""",
        """### 4. WEAPONS AND ENERGY
- Laser (left-click): 8 damage, draws 5 energy/shot; missile (right-click): 30 damage, limited count.
- Energy pool (max 100) regen 12/s; firing depletes energy; at 0 energy weapons offline.
- Weapon power allocation (from system 3) scales laser damage and energy cost.
- Projectiles (animated_cube.glb) travel 50 m/s, expire after 3s, collide with ships/asteroids/stations.
- Gunsights lead target; hit applies damage to target shields then hull.""",
        """### 5. RADAR AND ENEMY SHIPS
- 3 enemy ships patrol; radar shows contacts within 200m with relative position.
- Enemy AI: IDLE -> PURSUE -> ATTACK -> EVADE; they fire lasers when within 80m and aligned.
- Enemies evade (boost away) when their hull drops below 30%.
- Radar MODIFIES combat: locked contact (Tab) shows distance and lead indicator.
- Destroying an enemy awards credits and increments enemies_killed.""",
        """### 6. DOCKING AND TRADING
- Stations (box_animated.glb) have a docking radius of 10m; approach slowly (< 5 m/s) to dock.
- Docking MODIFIES flight: while docked, ship is held in place, refueled, and shields/hull repaired.
- Trade menu while docked: buy/sell commodities; buying consumes credits, selling adds credits.
- Cargo capacity limits how much can be carried; undock with Space.
- Track credits and cargo; docking sets is_docked true.""",
        """### 7. HUD AND AUTOPILOT
- HUD: shield bar (blue), hull bar (red), energy bar (yellow), speed readout, altitude.
- Radar minimap (bottom-right): player (white), enemies (red), stations (green), planet (gray).
- Autopilot (G key): auto-thrust toward locked station/planet, braking on approach.
- Target lock indicator and power-distribution readout.
- All HUD percentages exposed as 0-100 numbers.""",
    ],
    fields=[
        ("player_pos", "THREE.Vector3"), ("player_vel", "THREE.Vector3"), ("speed", "number"),
        ("angular_vel", "number"), ("thrust_input", "number"), ("altitude", "number"),
        ("orbital_speed", "number"), ("gravity_accel", "number"), ("in_atmosphere", "boolean"),
        ("orbit_valid", "boolean"),
        ("shields", "number"), ("max_shields", "number"), ("hull", "number"), ("max_hull", "number"),
        ("shield_regen_active", "boolean"), ("power_shields", "number"), ("damage_taken", "number"),
        ("energy", "number"), ("max_energy", "number"), ("shots_fired", "number"),
        ("missiles", "number"), ("projectiles_active", "number"),
        ("enemies_alive", "number"), ("enemies_killed", "number"), ("nearest_enemy_dist", "number"),
        ("radar_contacts", "number"), ("player_damage_dealt", "number"),
        ("is_docked", "boolean"), ("credits", "number"), ("cargo", "number"), ("cargo_capacity", "number"),
        ("hud_shield_pct", "number"), ("hud_hull_pct", "number"), ("hud_energy_pct", "number"),
        ("autopilot_active", "boolean"), ("lock_on_active", "boolean"),
    ],
    tags=["space", "flight-sim", "6dof", "orbital-mechanics", "shields", "combat", "docking",
          "trading", "radar", "autopilot"],
    expected_assets=["player_ship", "station", "projectile", "asteroid"],
    criteria=[
        crit("six_dof_flight", "Ship translates and rotates in 6DOF with Newtonian velocity persistence and thrust control.",
             "input_response", "Hold W 2s verify speed increases; verify angular_vel responds to rotation keys.",
             [det("speed_increases", HOLD_W, "speed", "increases", None, "delta"),
              det("altitude_number", [], "altitude", "is_number", None, "final"),
              agt("rotation_control", "Use pitch/yaw/roll keys and confirm angular_vel changes and the ship reorients.")]),
        crit("orbital_mechanics", "Central planet gravity accelerates the ship inward, modifying velocity; atmosphere applies drag.",
             "physics", "Coast near planet and verify gravity_accel>0 and velocity changes without thrust.",
             [det("gravity_accel_positive", [], "gravity_accel", ">", 0, "final"),
              det("orbital_speed_number", [], "orbital_speed", "is_number", None, "final"),
              agt("gravity_pull", "Cut thrust near the planet and confirm the ship accelerates inward and the orbit line curves.")]),
        crit("shield_hull_systems", "Shields absorb damage before hull and regen after a delay; power allocation scales shield efficiency.",
             "state_change", "Verify shields and hull are numbers; take a hit and confirm shields drop first.",
             [det("shields_number", [], "shields", "is_number", None, "final"),
              det("max_hull_positive", [], "max_hull", ">", 0, "final"),
              agt("shield_absorbs", "Take enemy fire and confirm shields decrease before hull and regen after combat.")]),
        crit("weapons_energy", "Weapons draw from an energy pool; firing depletes energy and spawns projectiles that apply damage.",
             "interaction", "Fire laser, verify shots_fired increases and energy decreases.",
             [det("shots_fired_increases", CLICK2, "shots_fired", "increases", None, "delta"),
              det("energy_decreases", CLICK2, "energy", "decreases", None, "delta"),
              agt("weapon_hits", "Fire at an enemy and confirm projectiles spawn and reduce the target's shields/hull.")]),
        crit("radar_enemy_ai", "Radar tracks contacts; enemy ships pursue, attack when aligned, and evade when damaged.",
             "ai_behavior", "Verify radar_contacts and enemies_alive are numbers; engage and confirm state changes.",
             [det("radar_contacts_number", [], "radar_contacts", "is_number", None, "final"),
              det("enemies_alive_number", [], "enemies_alive", "is_number", None, "final"),
              agt("enemy_pursues", "Fly near an enemy and confirm it pursues, fires when aligned, and evades when its hull is low.")]),
        crit("docking_trading", "Approaching a station slowly docks the ship, repairing it and enabling trading that changes credits/cargo.",
             "interaction", "Dock at a station and verify is_docked becomes true; trade changes credits.",
             [det("is_docked_bool", [], "is_docked", "exists", None, "final"),
              det("credits_number", [], "credits", "is_number", None, "final"),
              agt("dock_and_trade", "Approach a station slowly to dock, confirm repair/refuel, then buy or sell to change credits and cargo.")]),
        crit("combat_damage_tracking", "Player damage dealt and damage taken accumulate; destroying enemies increments kills.",
             "state_change", "Verify damage counters are numbers and enemies_killed is a number.",
             [det("player_damage_dealt_number", [], "player_damage_dealt", "is_number", None, "final"),
              det("enemies_killed_number", [], "enemies_killed", "is_number", None, "final")]),
        crit("hud_autopilot", "HUD shows shield/hull/energy bars, radar minimap, and autopilot that flies toward a target.",
             "scene_graph", "Verify hud_shield_pct is a number; toggle autopilot.",
             [det("hud_shield_pct_number", [], "hud_shield_pct", "is_number", None, "final"),
              det("autopilot_active_bool", [{"type": "press_key", "key": "KeyG"}], "autopilot_active", "exists", None, "final"),
              det("hud_energy_pct_number", [], "hud_energy_pct", "is_number", None, "final")]),
    ],
    milestones=[
        mile("m1_flight", "6DOF flight model", [1],
             ["player_pos", "player_vel", "speed", "angular_vel", "thrust_input", "altitude"],
             ["player_ship"], ["six_dof_flight"]),
        mile("m2_orbital", "Orbital gravity modifies velocity", [2],
             ["orbital_speed", "gravity_accel", "in_atmosphere", "orbit_valid"],
             ["player_ship", "asteroid"], ["orbital_mechanics"]),
        mile("m3_shields", "Shield and hull systems", [3],
             ["shields", "max_shields", "hull", "max_hull", "shield_regen_active", "power_shields", "damage_taken"],
             ["player_ship"], ["shield_hull_systems"]),
        mile("m4_weapons", "Weapons and energy", [4],
             ["energy", "max_energy", "shots_fired", "missiles", "projectiles_active"],
             ["player_ship", "projectile"], ["weapons_energy"]),
        mile("m5_combat", "Radar and enemy AI", [5],
             ["enemies_alive", "enemies_killed", "nearest_enemy_dist", "radar_contacts", "player_damage_dealt"],
             ["player_ship", "projectile"], ["radar_enemy_ai", "combat_damage_tracking"]),
        mile("m6_docking", "Docking, trading, HUD, autopilot", [6, 7],
             ["is_docked", "credits", "cargo", "cargo_capacity", "hud_shield_pct", "hud_hull_pct",
              "hud_energy_pct", "autopilot_active", "lock_on_active"],
             ["player_ship", "station"], ["docking_trading", "hud_autopilot"]),
    ],
)
print("game 3 ok")

# ---------------------------------------------------------------------------
# 4. stealth_infiltration
# ---------------------------------------------------------------------------
GAMES["stealth_infiltration"] = build_suite(
    name="Stealth Infiltration",
    description="Stealth game with guard patrol AI and vision cones, a noise system, disguises, escalating alarm states, and an objective to infiltrate and extract.",
    assets={
        "player": asset(CESIUM, "Player infiltrator"),
        "guard": asset(CESIUM, "Patrolling guard (blue tint)"),
        "objective_item": asset(CUBE, "Objective intel item"),
        "cover_object": asset(BOX, "Cover / disguise locker"),
    },
    prompt_id="stealth_infiltration",
    intro="Build a 3D stealth infiltration game with guard vision cones, a noise system, disguises, alarm states, and an extract objective, on top of the pre-provided arena-engine.js base library.",
    sections=[
        """### 1. STEALTH MOVEMENT
- Player (cesium_man.glb) moves at 4 m/s standing; hold Ctrl to crouch at 1.8 m/s.
- Crouch MODIFIES detection: crouching halves visibility and greatly reduces emitted noise.
- Sprint (Shift) at 7 m/s but greatly increases noise emission.
- Camera: top-down angled follow; collision capsule radius 0.4m.
- Light/shadow zones: standing in shadow reduces visibility; lit areas increase it.""",
        """### 2. NOISE SYSTEM
- Every movement emits noise proportional to speed (sprint loud, crouch near-silent).
- Noise events (footsteps, broken glass, gunfire) create expanding radius pings.
- Guards within a noise radius become suspicious and investigate the noise origin.
- Noise MODIFIES guard AI: louder noise increases guard suspicion faster and from farther away.
- Track current noise_level (0-100) emitted by the player each frame.""",
        """### 3. GUARD PATROL AND VISION CONES
- 4 guards patrol fixed waypoint loops at 2 m/s; each has a forward vision cone (30m range, 60deg).
- Detection rate fills while player is inside a cone and in line of sight; scales with visibility and distance.
- Suspicion meter per guard: fills from vision and noise; at full, guard enters ALERT and raises alarm.
- Guards lose suspicion slowly when player is hidden; return to patrol after 6s of no contact.
- Guard state machine: PATROL -> SUSPICIOUS -> INVESTIGATE -> ALERT -> SEARCH -> PATROL.""",
        """### 4. DISGUISE SYSTEM
- Disguise lockers (box_animated.glb) let the player don a guard disguise (Interact when adjacent).
- Disguise MODIFIES detection: while disguised, guard vision-cone detection rate is reduced 75% at range, but close inspection (< 3m) still reveals the player.
- Disguise is blown if the player sprints, attacks, or is closely inspected; then alarms trigger faster.
- Track is_disguised and disguise_integrity (0-100).""",
        """### 5. ALARM STATES
- Facility alarm level: CALM -> SUSPICIOUS -> ALERT -> LOCKDOWN, driven by max guard suspicion.
- Alarm MODIFIES guards: ALERT increases guard speed and vision range; LOCKDOWN spawns reinforcements and locks exits.
- Alarm panels can be hacked (Interact, 3s) to reduce alarm level by one stage.
- During LOCKDOWN, extraction point stays open only 20s.
- Track alarm_level (0-3) and alarm_active boolean.""",
        """### 6. OBJECTIVE AND EXTRACTION
- Objective: retrieve the intel item (animated_cube.glb) from the facility interior and reach the extraction zone.
- Picking up intel sets objective_complete; extraction zone then activates (green beacon).
- Reaching extraction with intel triggers mission success; detection during extraction still fails the run.
- Objective MODIFIES alarm: carrying intel raises guard alertness (faster suspicion gain).
- Track has_intel and extraction_active.""",
        """### 7. TAKEDOWNS AND DETECTION METER
- Silent takedown (F) from behind within 1.5m incapacitates a guard without noise; only when undisguised or disguised.
- Being fully detected (any guard suspicion maxed while in sight) raises the global detection meter.
- Detection meter (0-100): at 100 the mission fails (spotted/captured).
- Takedowns reduce immediate threat but a witnessed takedown spikes alarm.
- Track guards_incapacitated and detection_meter.""",
        """### 8. HUD AND MINIMAP
- HUD: detection meter (red), current alarm level text, disguise indicator, objective status.
- Minimap (top-right): player (white), guards (blue, with cone direction), objective (yellow), extraction (green).
- Guard vision cones rendered as translucent yellow wedges in-world.
- Suspicion icon above guards (! when suspicious, !! when alert).
- All HUD percentages exposed as 0-100 numbers.""",
    ],
    fields=[
        ("player_pos", "THREE.Vector3"), ("player_vel", "THREE.Vector3"), ("speed", "number"),
        ("is_crouching", "boolean"), ("is_sprinting", "boolean"), ("visibility", "number"),
        ("noise_level", "number"), ("noise_events_active", "number"),
        ("guards_count", "number"), ("nearest_guard_state", "string"), ("nearest_guard_suspicion", "number"),
        ("guards_in_view", "number"), ("detection_rate", "number"),
        ("is_disguised", "boolean"), ("disguise_integrity", "number"),
        ("alarm_level", "number"), ("alarm_active", "boolean"), ("reinforcements_spawned", "number"),
        ("has_intel", "boolean"), ("objective_complete", "boolean"), ("extraction_active", "boolean"),
        ("guards_incapacitated", "number"), ("detection_meter", "number"), ("mission_failed", "boolean"),
        ("hud_detection_pct", "number"), ("hud_alarm_text", "string"), ("minimap_entities", "number"),
    ],
    tags=["stealth", "infiltration", "vision-cones", "guard-ai", "noise-system", "disguise",
          "alarm-states", "takedowns", "patrol", "detection"],
    expected_assets=["player", "guard", "objective_item", "cover_object"],
    criteria=[
        crit("stealth_movement", "Player moves, crouches to reduce visibility/noise, and sprints loudly; visibility reflects lighting.",
             "input_response", "Hold W verify speed>2; hold Ctrl verify is_crouching true and noise_level lower.",
             [det("speed_on_W", HOLD_W, "speed", ">", 2, "max_during"),
              det("crouch_true", [{"type": "hold_key", "key": "ControlLeft", "ms": 1000}], "is_crouching", "is_true", None, "max_during"),
              agt("crouch_reduces_noise", "Compare noise_level while standing vs crouched and confirm crouching reduces it.")]),
        crit("noise_system", "Movement and actions emit noise that attracts guards; noise events create investigation pings.",
             "state_change", "Sprint and verify noise_level increases; verify noise fields are numbers.",
             [det("noise_level_number", [], "noise_level", "is_number", None, "final"),
              det("noise_increases_sprint", [{"type": "hold_key", "key": "KeyW", "ms": 500}, {"type": "hold_key", "key": "ShiftLeft", "ms": 1500}], "noise_level", "increases", None, "delta"),
              agt("noise_attracts_guard", "Make a loud noise near a guard and confirm it becomes suspicious and investigates the origin.")]),
        crit("guard_vision_ai", "Guards patrol waypoint loops with vision cones; detection fills when the player is seen and scales with visibility.",
             "ai_behavior", "Verify guards_count>=1 and nearest_guard_state exists; step into a cone and confirm suspicion rises.",
             [det("guards_count_positive", [], "guards_count", ">=", 1, "final"),
              det("nearest_guard_state_exists", [], "nearest_guard_state", "exists", None, "final"),
              agt("vision_cone_detects", "Walk into a guard's vision cone and confirm its suspicion rises and it transitions toward ALERT.")]),
        crit("disguise_system", "Disguise lockers grant a disguise that reduces detection rate at range but can be blown by close inspection or sprinting.",
             "interaction", "Use a locker and verify is_disguised becomes true and disguise_integrity is a number.",
             [det("is_disguised_bool", [], "is_disguised", "exists", None, "final"),
              det("disguise_integrity_number", [], "disguise_integrity", "is_number", None, "final"),
              agt("disguise_reduces_detection", "Don a disguise and confirm detection_rate near guards is lower than when undisguised.")]),
        crit("alarm_states", "Facility alarm escalates CALM->SUSPICIOUS->ALERT->LOCKDOWN from suspicion, modifying guard speed/vision and spawning reinforcements.",
             "state_change", "Trigger suspicion and verify alarm_level can increase; verify alarm fields.",
             [det("alarm_level_number", [], "alarm_level", "is_number", None, "final"),
              det("alarm_active_bool", [], "alarm_active", "exists", None, "final"),
              agt("alarm_escalates", "Get spotted and confirm alarm_level rises and guards become faster/more vigilant at higher alarm.")]),
        crit("objective_extraction", "Player retrieves intel and reaches extraction; carrying intel raises guard alertness.",
             "interaction", "Pick up intel and verify has_intel/objective_complete; reach extraction.",
             [det("has_intel_bool", [], "has_intel", "exists", None, "final"),
              det("objective_complete_bool", [], "objective_complete", "exists", None, "final"),
              agt("retrieve_and_extract", "Collect the intel item and reach the extraction zone to confirm mission success flow.")]),
        crit("takedown_detection", "Silent takedowns incapacitate guards; the global detection meter fills when spotted and fails the mission at max.",
             "interaction", "Perform a takedown and verify guards_incapacitated; verify detection_meter is a number.",
             [det("detection_meter_number", [], "detection_meter", "is_number", None, "final"),
              det("guards_incapacitated_number", [], "guards_incapacitated", "is_number", None, "final"),
              agt("silent_takedown", "Sneak behind a guard and perform a silent takedown, confirming it is incapacitated without raising the alarm.")]),
        crit("hud_minimap", "HUD shows detection meter, alarm level, disguise status, objective, and a minimap with guard cones.",
             "scene_graph", "Verify hud_detection_pct is a number and minimap_entities is a number.",
             [det("hud_detection_pct_number", [], "hud_detection_pct", "is_number", None, "final"),
              det("minimap_entities_number", [], "minimap_entities", "is_number", None, "final")]),
    ],
    milestones=[
        mile("m1_movement", "Stealth movement and visibility", [1],
             ["player_pos", "player_vel", "speed", "is_crouching", "is_sprinting", "visibility"],
             ["player"], ["stealth_movement"]),
        mile("m2_noise", "Noise system modifies guard suspicion", [2],
             ["noise_level", "noise_events_active"],
             ["player", "cover_object"], ["noise_system"]),
        mile("m3_guards", "Guard patrol and vision cones", [3],
             ["guards_count", "nearest_guard_state", "nearest_guard_suspicion", "guards_in_view", "detection_rate"],
             ["player", "guard"], ["guard_vision_ai"]),
        mile("m4_disguise", "Disguise modifies detection", [4],
             ["is_disguised", "disguise_integrity"],
             ["player", "guard", "cover_object"], ["disguise_system"]),
        mile("m5_alarm", "Alarm states modify guards", [5],
             ["alarm_level", "alarm_active", "reinforcements_spawned"],
             ["player", "guard"], ["alarm_states"]),
        mile("m6_objective", "Objective, takedowns, HUD", [6, 7, 8],
             ["has_intel", "objective_complete", "extraction_active", "guards_incapacitated",
              "detection_meter", "mission_failed", "hud_detection_pct", "hud_alarm_text", "minimap_entities"],
             ["player", "guard", "objective_item"],
             ["objective_extraction", "takedown_detection", "hud_minimap"]),
    ],
)
print("game 4 ok")

# ---------------------------------------------------------------------------
# 5. dungeon_roguelike
# ---------------------------------------------------------------------------
GAMES["dungeon_roguelike"] = build_suite(
    name="Dungeon Roguelike",
    description="Turn-based dungeon crawler with procedural rooms, fog of war, turn-based combat, loot drops, permadeath, and floor progression.",
    assets={
        "player": asset(CESIUM, "Player hero"),
        "enemy": asset(CESIUM, "Dungeon monster (green tint)"),
        "loot_chest": asset(BOX, "Loot chest / item drop"),
        "dungeon_tile": asset(CUBE, "Dungeon floor/wall tile"),
    },
    prompt_id="dungeon_roguelike",
    intro="Build a 3D turn-based dungeon roguelike with procedural room generation, fog of war, turn-based combat, loot, permadeath, and floor progression, on top of the pre-provided arena-engine.js base library.",
    sections=[
        """### 1. GRID MOVEMENT AND PROCEDURAL DUNGEON
- Player (cesium_man.glb) moves on a tile grid; each move (WASD) steps one tile and consumes one turn.
- Dungeon is procedurally generated: 6-10 rectangular rooms connected by corridors, walls block movement.
- Movement is turn-based: every player step advances the world turn counter by 1.
- Camera: angled top-down follow; player collides with wall tiles.
- Stairs tile leads to the next floor; track current floor number.""",
        """### 2. TURN-BASED COMBAT
- Bump-to-attack: moving into an enemy tile triggers a melee attack instead of movement.
- Player attack = player_attack stat; enemy HP reduced; enemy counterattacks on its turn if adjacent.
- Combat MODIFIES the turn loop: attacking costs a turn just like moving, so enemies act after each attack.
- Ranged attack (left-click on visible enemy in line) uses ammo and costs a turn.
- Damage numbers float above targets; track damage_dealt and damage_taken.""",
        """### 3. FOG OF WAR AND EXPLORATION
- Tiles start unexplored (black); tiles within player sight radius (5 tiles, line-of-sight) become visible.
- Explored tiles remain dimly remembered; only currently-visible tiles show entities.
- Fog MODIFIES combat: ranged attacks and enemy detection only work on visible tiles.
- Track explored_pct (0-100) of discovered tiles and rooms_discovered count.
- Enemies in fog are hidden until revealed.""",
        """### 4. ENEMY AI AND LOOT
- Enemies (cesium_man.glb green) act on their turn: if player visible and within range, move toward and attack; else wander.
- Enemy types: melee grunt (HP 20, atk 5), ranged caster (HP 12, atk 7 at range).
- On death enemies drop loot (box_animated.glb): gold, potions, or weapons; walk over to pick up.
- Enemy AI MODIFIES by floor: deeper floors spawn tougher enemies (scaled HP/atk).
- Track enemies_alive, enemies_killed, gold.""",
        """### 5. LEVELING AND INVENTORY
- XP from kills; level up at threshold = level * 50; on level up max_health += 8, player_attack += 2.
- Inventory: potions (heal 25, use with Q), weapons (increase player_attack), armor (increase max_health).
- Equipping a weapon MODIFIES combat damage; using a potion consumes a turn.
- Inventory cap 8 slots; track inventory_count, potions, player_level, xp.""",
        """### 6. PERMADEATH AND FLOOR PROGRESSION
- player_health <= 0 means permanent death: run ends, score shown, no respawn (permadeath).
- Reaching stairs and pressing Interact descends: floor += 1, new dungeon generated, HP partially healed.
- Each floor increases enemy difficulty and loot quality (reads floor number).
- Track floor, score (gold + kills*10 + floor*50), is_dead.
- HUD shows health bar, floor, gold, level, and a fog-of-war minimap of explored tiles.""",
    ],
    fields=[
        ("player_pos", "THREE.Vector3"), ("player_health", "number"), ("max_health", "number"),
        ("player_attack", "number"), ("turn_count", "number"), ("is_player_turn", "boolean"),
        ("floor", "number"), ("rooms_generated", "number"),
        ("explored_pct", "number"), ("rooms_discovered", "number"), ("tiles_visible", "number"),
        ("enemies_alive", "number"), ("enemies_killed", "number"), ("nearest_enemy_state", "string"),
        ("gold", "number"), ("damage_dealt", "number"), ("damage_taken", "number"),
        ("player_level", "number"), ("xp", "number"), ("xp_threshold", "number"),
        ("inventory_count", "number"), ("potions", "number"), ("equipped_weapon", "string|null"),
        ("is_dead", "boolean"), ("score", "number"), ("hud_health_pct", "number"),
    ],
    tags=["roguelike", "dungeon-crawler", "turn-based", "procedural-generation", "fog-of-war",
          "permadeath", "loot", "leveling", "grid-movement", "floor-progression"],
    expected_assets=["player", "enemy", "loot_chest", "dungeon_tile"],
    criteria=[
        crit("grid_movement_generation", "Player steps tile-by-tile on a procedurally generated dungeon; each step advances the turn counter.",
             "input_response", "Press W and verify turn_count increases and player_pos changes; verify rooms_generated>0.",
             [det("turn_count_increases", [{"type": "press_key", "key": "KeyW"}], "turn_count", "increases", None, "delta"),
              det("rooms_generated_positive", [], "rooms_generated", ">", 0, "final"),
              agt("procedural_rooms", "Observe the dungeon and confirm multiple rooms connected by corridors are generated with walls blocking movement.")]),
        crit("turn_based_combat", "Bumping an enemy attacks it, costing a turn; enemies counterattack on their turn.",
             "interaction", "Attack an enemy and verify damage_dealt increases and a turn is consumed.",
             [det("damage_dealt_number", [], "damage_dealt", "is_number", None, "final"),
              det("is_player_turn_bool", [], "is_player_turn", "exists", None, "final"),
              agt("bump_attack", "Move into an enemy to attack, confirm its HP drops and it counterattacks on the following enemy turn.")]),
        crit("fog_of_war", "Tiles reveal within line-of-sight sight radius; explored percentage grows as the player explores.",
             "state_change", "Move around and verify explored_pct increases; verify tiles_visible is a number.",
             [det("explored_pct_number", [], "explored_pct", "is_number", None, "final"),
              det("explored_increases", [{"type": "press_key", "key": "KeyW"}, {"type": "press_key", "key": "KeyD"}], "explored_pct", "increases", None, "delta"),
              agt("fog_reveals", "Walk into a new area and confirm previously black tiles become visible while distant tiles stay hidden.")]),
        crit("enemy_ai_loot", "Enemies chase and attack when the player is visible and drop loot on death; deeper floors scale difficulty.",
             "ai_behavior", "Verify enemies_alive>=1; kill one and confirm loot drops and enemies_killed increases.",
             [det("enemies_alive_positive", [], "enemies_alive", ">=", 1, "final"),
              det("nearest_enemy_state_exists", [], "nearest_enemy_state", "exists", None, "final"),
              agt("enemy_chases_drops", "Reveal an enemy and confirm it moves toward the player, and on death drops a loot item.")]),
        crit("leveling_inventory", "Kills grant XP; leveling raises stats; potions and weapons in inventory modify combat.",
             "state_change", "Verify xp and player_level are numbers; verify xp_threshold>0.",
             [det("xp_number", [], "xp", "is_number", None, "final"),
              det("player_level_positive", [], "player_level", ">=", 1, "final"),
              agt("level_up_and_loot", "Gain enough XP to level up and confirm max_health/attack increase; use a potion to heal.")]),
        crit("permadeath_progression", "Death ends the run permanently; reaching stairs descends to a harder regenerated floor.",
             "state_change", "Verify floor>=1 and is_dead exists; verify score is a number.",
             [det("floor_positive", [], "floor", ">=", 1, "final"),
              det("is_dead_bool", [], "is_dead", "exists", None, "final"),
              agt("descend_floor", "Reach the stairs and descend, confirming floor increments and a new dungeon generates with tougher enemies.")]),
        crit("gold_economy", "Gold accumulates from loot and contributes to score; track gold and score counters.",
             "state_change", "Verify gold and score are numbers.",
             [det("gold_number", [], "gold", "is_number", None, "final"),
              det("score_number", [], "score", "is_number", None, "final")]),
        crit("hud_health_display", "HUD shows health bar, floor, gold, level, and a fog-of-war minimap of explored tiles.",
             "scene_graph", "Verify hud_health_pct is a number in range and player_health>0 at start.",
             [det("hud_health_pct_number", [], "hud_health_pct", "is_number", None, "final"),
              det("player_health_positive", [], "player_health", ">", 0, "final")]),
    ],
    milestones=[
        mile("m1_dungeon", "Grid movement and procedural generation", [1],
             ["player_pos", "player_health", "max_health", "player_attack", "turn_count",
              "is_player_turn", "floor", "rooms_generated"],
             ["player", "dungeon_tile"], ["grid_movement_generation"]),
        mile("m2_combat", "Turn-based combat modifies turn loop", [2],
             ["damage_dealt", "damage_taken"],
             ["player", "enemy"], ["turn_based_combat"]),
        mile("m3_fog", "Fog of war modifies visibility", [3],
             ["explored_pct", "rooms_discovered", "tiles_visible"],
             ["player", "dungeon_tile"], ["fog_of_war"]),
        mile("m4_enemies", "Enemy AI and loot drops", [4],
             ["enemies_alive", "enemies_killed", "nearest_enemy_state", "gold"],
             ["player", "enemy", "loot_chest"], ["enemy_ai_loot", "gold_economy"]),
        mile("m5_leveling", "Leveling and inventory", [5],
             ["player_level", "xp", "xp_threshold", "inventory_count", "potions", "equipped_weapon"],
             ["player", "loot_chest"], ["leveling_inventory"]),
        mile("m6_permadeath", "Permadeath, floor progression, HUD", [6],
             ["is_dead", "score", "hud_health_pct"],
             ["player", "dungeon_tile"], ["permadeath_progression", "hud_health_display"]),
    ],
)
print("game 5 ok")

# ---------------------------------------------------------------------------
# 6. tower_defense_3d
# ---------------------------------------------------------------------------
GAMES["tower_defense_3d"] = build_suite(
    name="Tower Defense 3D",
    description="3D tower defense: place towers on a grid, enemies pathfind along a route, waves escalate, towers upgrade, and an economy funds construction.",
    assets={
        "tower": asset(CUBE, "Placeable defense tower"),
        "enemy": asset(CESIUM, "Attacking enemy unit"),
        "projectile": asset(BOX, "Tower projectile"),
        "path_marker": asset(CUBE, "Path / build grid marker"),
    },
    prompt_id="tower_defense_3d",
    intro="Build a 3D tower defense game with grid tower placement, enemy pathfinding, a wave system, tower upgrades, and an economy, on top of the pre-provided arena-engine.js base library.",
    sections=[
        """### 1. GRID AND TOWER PLACEMENT
- Play field is a 12x12 build grid; a fixed path runs from a spawn gate to the player base.
- Click a buildable (non-path) cell to place the selected tower; placement costs gold.
- Towers (animated_cube.glb) occupy one cell, are static, and cannot be placed on the path or on another tower.
- Camera: angled top-down over the grid; hover highlights the target cell and shows range preview.
- Track towers_placed count and gold.""",
        """### 2. TOWER TARGETING AND ATTACK
- Each tower has range, damage, and fire rate; it auto-targets the enemy closest to the base within range.
- Towers fire projectiles (box_animated.glb) that travel to the target and apply damage on hit.
- Targeting MODIFIES by tower type: arrow (fast single), cannon (slow splash), frost (slows target).
- Tower rotation tracks the current target; no target acquired if none in range.
- Track damage_dealt total and projectiles_active.""",
        """### 3. ENEMY PATHFINDING AND WAVES
- Enemies (cesium_man.glb) spawn at the gate and follow the path toward the base using waypoint pathfinding.
- Wave system: wave N spawns (4 + N*2) enemies with HP scaling by wave; waves start on a button or timer.
- Enemies reaching the base reduce base_health and are removed; base_health 0 = game over.
- Enemy pathing MODIFIES by towers: if a maze variant is enabled, enemies re-path around placed blocking towers.
- Track wave_number, enemies_alive, enemies_killed, base_health.""",
        """### 4. TOWER TYPES AND UPGRADES
- 3 tower types with distinct stats and costs; select with number keys 1/2/3.
- Clicking a placed tower opens an upgrade panel; upgrade (costs gold) raises damage and range by a tier multiplier.
- Upgrades MODIFIES targeting: upgraded towers gain increased range and may unlock splash/slow effects.
- Each tower tracks its upgrade level (max 3); sell refunds half total invested.
- Track selected_tower_type and total upgrade levels via towers_placed stats.""",
        """### 5. ECONOMY
- Start with 200 gold; killing an enemy grants bounty (5 + wave); completing a wave grants a bonus.
- Building and upgrading consume gold; insufficient gold blocks the action with a HUD prompt.
- Economy MODIFIES difficulty: interest option gives +10% gold per wave if you bank above a threshold.
- Track gold, total_earned, and lives (base_health).""",
        """### 6. HUD AND WAVE CONTROL
- HUD: gold counter, base_health (lives) bar, current wave, enemies remaining, score.
- Wave control: Start Wave button launches the next wave early for a bonus; auto-start after delay.
- Speed toggle (1x/2x) for fast-forward; game-over and victory banners.
- Minimap not required; grid overview serves as map.
- All HUD percentages exposed as 0-100 numbers; track score.""",
    ],
    fields=[
        ("towers_placed", "number"), ("gold", "number"), ("selected_tower_type", "string"),
        ("build_mode_active", "boolean"), ("hover_cell_valid", "boolean"),
        ("damage_dealt", "number"), ("projectiles_active", "number"), ("towers_targeting", "number"),
        ("wave_number", "number"), ("enemies_alive", "number"), ("enemies_killed", "number"),
        ("base_health", "number"), ("max_base_health", "number"), ("wave_in_progress", "boolean"),
        ("total_earned", "number"), ("lives", "number"), ("interest_active", "boolean"),
        ("game_over", "boolean"), ("score", "number"),
        ("hud_gold", "number"), ("hud_base_health_pct", "number"), ("hud_wave", "number"),
    ],
    tags=["tower-defense", "grid", "pathfinding", "waves", "tower-upgrades", "economy",
          "projectiles", "strategy", "targeting", "splash-damage"],
    expected_assets=["tower", "enemy", "projectile", "path_marker"],
    criteria=[
        crit("grid_placement", "Towers are placed on buildable grid cells for gold; placement is blocked on the path or occupied cells.",
             "interaction", "Click a buildable cell and verify towers_placed increases and gold decreases.",
             [det("towers_placed_number", [], "towers_placed", "is_number", None, "final"),
              det("build_mode_bool", [], "build_mode_active", "exists", None, "final"),
              agt("place_tower", "Select a tower and click a valid cell, confirming the tower appears and gold is deducted; invalid cells are rejected.")]),
        crit("tower_targeting", "Towers auto-target the enemy closest to base within range and fire damaging projectiles.",
             "interaction", "Start a wave with a tower placed and verify damage_dealt increases.",
             [det("damage_dealt_number", [], "damage_dealt", "is_number", None, "final"),
              det("damage_increases", [{"type": "wait", "ms": 4000}], "damage_dealt", "increases", None, "delta"),
              agt("tower_fires", "Place a tower in range of the path, start a wave, and confirm it rotates, fires projectiles, and damages enemies.")]),
        crit("enemy_pathfinding_waves", "Enemies spawn per wave and pathfind along the route to the base; reaching it reduces base_health.",
             "ai_behavior", "Start a wave and verify enemies_alive>0; verify wave_number>=1.",
             [det("wave_number_positive", [], "wave_number", ">=", 1, "final"),
              det("enemies_alive_number", [], "enemies_alive", "is_number", None, "final"),
              agt("enemies_follow_path", "Start a wave and confirm enemies walk the path toward the base and reduce base_health if they arrive.")]),
        crit("tower_upgrades", "Placed towers can be upgraded to raise damage and range; upgrade level modifies targeting effectiveness.",
             "interaction", "Upgrade a tower and verify gold decreases and stats rise.",
             [det("selected_tower_type_exists", [], "selected_tower_type", "exists", None, "final"),
              det("gold_number", [], "gold", "is_number", None, "final"),
              agt("upgrade_tower", "Select a placed tower, purchase an upgrade, and confirm its damage/range increase and gold is spent.")]),
        crit("economy", "Gold is earned from kills and wave bonuses and spent on building/upgrades; insufficient gold blocks actions.",
             "state_change", "Verify total_earned increases after kills; verify gold is a number.",
             [det("total_earned_number", [], "total_earned", "is_number", None, "final"),
              det("gold_nonneg", [], "gold", ">=", 0, "final"),
              agt("earn_and_spend", "Kill enemies and complete a wave, confirm gold rises, then spend it and confirm it falls.")]),
        crit("base_health_gameover", "Enemies reaching the base reduce base_health; at zero the game ends.",
             "state_change", "Verify base_health>0 initially and game_over exists.",
             [det("base_health_positive", [], "base_health", ">", 0, "final"),
              det("game_over_bool", [], "game_over", "exists", None, "final"),
              agt("leak_damage", "Let an enemy reach the base and confirm base_health/lives decrease; deplete it to trigger game over.")]),
        crit("wave_control", "Waves can be started early for a bonus and auto-start after a delay; speed toggle available.",
             "interaction", "Start a wave and verify wave_in_progress becomes true.",
             [det("wave_in_progress_bool", [], "wave_in_progress", "exists", None, "final"),
              det("enemies_killed_number", [], "enemies_killed", "is_number", None, "final")]),
        crit("hud_display", "HUD shows gold, base_health bar, wave number, enemies remaining, and score.",
             "scene_graph", "Verify hud_gold and hud_base_health_pct are numbers.",
             [det("hud_gold_number", [], "hud_gold", "is_number", None, "final"),
              det("hud_base_health_pct_number", [], "hud_base_health_pct", "is_number", None, "final"),
              det("score_number", [], "score", "is_number", None, "final")]),
    ],
    milestones=[
        mile("m1_placement", "Grid and tower placement", [1],
             ["towers_placed", "gold", "selected_tower_type", "build_mode_active", "hover_cell_valid"],
             ["tower", "path_marker"], ["grid_placement"]),
        mile("m2_targeting", "Tower targeting modifies combat", [2],
             ["damage_dealt", "projectiles_active", "towers_targeting"],
             ["tower", "projectile"], ["tower_targeting"]),
        mile("m3_waves", "Enemy pathfinding and waves", [3],
             ["wave_number", "enemies_alive", "enemies_killed", "base_health", "max_base_health", "wave_in_progress"],
             ["tower", "enemy", "projectile"], ["enemy_pathfinding_waves", "wave_control"]),
        mile("m4_upgrades", "Tower types and upgrades", [4],
             ["interest_active"],
             ["tower"], ["tower_upgrades"]),
        mile("m5_economy", "Economy and base health", [5],
             ["total_earned", "lives", "game_over"],
             ["tower", "enemy"], ["economy", "base_health_gameover"]),
        mile("m6_hud", "HUD and wave control display", [6],
             ["score", "hud_gold", "hud_base_health_pct", "hud_wave"],
             ["tower", "enemy"], ["hud_display"]),
    ],
)
print("game 6 ok")

# ---------------------------------------------------------------------------
# 7. vehicle_destruction
# ---------------------------------------------------------------------------
GAMES["vehicle_destruction"] = build_suite(
    name="Vehicle Destruction",
    description="Arcade vehicle combat: car physics with damage zones that affect handling, weapon mounts, chasing combat AI, and repair mechanics.",
    assets={
        "player_car": asset(BOX, "Player combat car"),
        "enemy_car": asset(BOX, "Enemy pursuit car (red tint)"),
        "projectile": asset(CUBE, "Mounted weapon projectile"),
        "repair_pickup": asset(CUBE, "Repair kit pickup"),
    },
    prompt_id="vehicle_destruction",
    intro="Build a 3D vehicle combat game with arcade car physics, zoned damage that affects handling, weapon mounts, chasing enemy AI, and repair mechanics, on top of the pre-provided arena-engine.js base library.",
    sections=[
        """### 1. VEHICLE PHYSICS
- Drive a car (box_animated.glb) on a 80x80m arena with arcade physics: W/S throttle/brake, A/D steer.
- Acceleration 12 m/s^2, top speed 35 m/s; steering authority scales with speed (less grip at high speed).
- Handbrake (Space) enables drift slides; velocity has lateral friction that bleeds sideways slip.
- Camera: chase cam behind car; car has box collider; collisions with walls/objects apply impact damage.
- Track speed and heading.""",
        """### 2. DAMAGE ZONES
- Car has 4 damage zones: engine, front, rear, wheels; each has HP (engine 100, others 80).
- Collisions and enemy hits damage the zone facing the impact; total damage = sum of zone losses.
- Damage MODIFIES physics: engine damage reduces acceleration/top speed; wheel damage reduces steering grip; front/rear damage causes pull to one side.
- Zone destroyed (0 HP) applies a severe penalty (e.g., engine out = near-stop).
- Track total_damage and per-zone HP via total_damage and speed penalties.""",
        """### 3. WEAPON MOUNTS
- Mounted machine gun (left-click) fires forward projectiles (animated_cube.glb), 6 damage, draws ammo.
- Ammo pool 300; reload with R; projectiles travel 40 m/s and collide with cars/walls.
- Weapon MODIFIES by mount: a secondary rocket (right-click) deals 35 splash damage, 4 rockets max.
- Guns fire only in the forward arc; must aim by steering toward target.
- Track ammo, rockets, shots_fired, damage_dealt.""",
        """### 4. CHASE AND COMBAT AI
- 3 enemy cars (red box) pursue the player; AI state machine CHASE -> RAM -> BROADSIDE -> FLEE -> DEAD.
- Enemies steer to ram the player's side/rear damage zones (reads player damage zones) and fire when aligned.
- Enemies flee to a repair zone when their own total damage exceeds 70%.
- Enemy cars have their own HP; destroying one increments enemies_killed and may drop a repair kit.
- Track enemies_alive, enemies_killed, damage_taken.""",
        """### 5. REPAIR MECHANICS
- Repair kits (animated_cube.glb) drop from destroyed enemies and spawn at fixed pads.
- Driving over a kit restores 40 HP to the most-damaged zone and removes the kit.
- Repair pad: stop on it for 3s to fully repair all zones (vulnerable while stationary).
- Repair MODIFIES damage state: restoring a zone removes its handling penalty.
- Track repairs_used counter.""",
        """### 6. HUD AND MINIMAP
- HUD: speedometer, total damage bar, ammo/rocket counters, per-zone damage schematic.
- Minimap (bottom-right): player (white), enemies (red), repair pads (green), pickups (yellow).
- Warning prompts on low ammo and critical zone damage.
- Score = enemies_killed * 100 + survival time.
- All HUD percentages exposed as 0-100 numbers.""",
    ],
    fields=[
        ("player_pos", "THREE.Vector3"), ("player_vel", "THREE.Vector3"), ("speed", "number"),
        ("heading", "number"), ("is_drifting", "boolean"), ("throttle", "number"),
        ("total_damage", "number"), ("engine_hp", "number"), ("wheels_hp", "number"),
        ("speed_penalty", "number"), ("steer_penalty", "number"),
        ("ammo", "number"), ("rockets", "number"), ("shots_fired", "number"),
        ("projectiles_active", "number"), ("damage_dealt", "number"),
        ("enemies_alive", "number"), ("enemies_killed", "number"), ("nearest_enemy_state", "string"),
        ("damage_taken", "number"),
        ("repairs_used", "number"), ("repair_pad_active", "boolean"),
        ("hud_speed", "number"), ("hud_damage_pct", "number"), ("minimap_entities", "number"), ("score", "number"),
    ],
    tags=["vehicle", "car-physics", "damage-zones", "weapon-mounts", "combat-ai", "chase",
          "repair", "drift", "projectiles", "arcade"],
    expected_assets=["player_car", "enemy_car", "projectile", "repair_pickup"],
    criteria=[
        crit("vehicle_physics", "Car accelerates, steers with speed-dependent grip, and drifts with handbrake.",
             "input_response", "Hold W 2s verify speed>5; hold Space verify is_drifting true.",
             [det("speed_on_W", HOLD_W, "speed", ">", 5, "max_during"),
              det("drift_true", [{"type": "hold_key", "key": "KeyW", "ms": 1000}, {"type": "hold_key", "key": "Space", "ms": 1000}], "is_drifting", "is_true", None, "max_during"),
              agt("steering_grip", "Drive at speed and confirm steering authority changes and handbrake induces a drift slide.")]),
        crit("damage_zones", "Car has zoned damage; engine/wheel damage reduces acceleration and steering respectively.",
             "state_change", "Verify engine_hp and wheels_hp are numbers; take damage and confirm speed_penalty rises.",
             [det("engine_hp_number", [], "engine_hp", "is_number", None, "final"),
              det("total_damage_number", [], "total_damage", "is_number", None, "final"),
              agt("damage_affects_handling", "Sustain damage to a zone and confirm the corresponding handling penalty (speed or steering) is applied.")]),
        crit("weapon_mounts", "Mounted guns fire forward projectiles consuming ammo; rockets deal splash damage.",
             "interaction", "Fire and verify shots_fired increases and ammo decreases.",
             [det("shots_fired_increases", CLICK2, "shots_fired", "increases", None, "delta"),
              det("ammo_decreases", CLICK2, "ammo", "decreases", None, "delta"),
              agt("fire_weapons", "Steer toward an enemy and fire, confirming projectiles spawn forward and damage the target on hit.")]),
        crit("chase_combat_ai", "Enemy cars chase, ram weak zones, fire when aligned, and flee when heavily damaged.",
             "ai_behavior", "Verify enemies_alive>=1 and nearest_enemy_state exists; engage and confirm state changes.",
             [det("enemies_alive_positive", [], "enemies_alive", ">=", 1, "final"),
              det("nearest_enemy_state_exists", [], "nearest_enemy_state", "exists", None, "final"),
              agt("enemy_chases_rams", "Drive near enemies and confirm they pursue, attempt to ram side/rear zones, and flee when damaged.")]),
        crit("repair_mechanics", "Repair kits and pads restore zone HP and remove handling penalties.",
             "interaction", "Drive over a repair kit and verify repairs_used increases and damage drops.",
             [det("repairs_used_number", [], "repairs_used", "is_number", None, "final"),
              det("repair_pad_bool", [], "repair_pad_active", "exists", None, "final"),
              agt("repair_restores", "Collect a repair kit or use a pad and confirm the most-damaged zone heals and its penalty clears.")]),
        crit("projectile_damage", "Projectiles collide and apply damage; player damage dealt accumulates on hits.",
             "physics", "Fire at an enemy and verify damage_dealt increases.",
             [det("projectiles_active_number", [], "projectiles_active", "is_number", None, "final"),
              det("damage_dealt_increases", CLICK2, "damage_dealt", "increases", None, "delta")]),
        crit("damage_tracking", "Damage taken and enemies killed are tracked across combat.",
             "state_change", "Verify damage_taken and enemies_killed are numbers.",
             [det("damage_taken_number", [], "damage_taken", "is_number", None, "final"),
              det("enemies_killed_number", [], "enemies_killed", "is_number", None, "final")]),
        crit("hud_minimap", "HUD shows speedometer, damage bar, ammo, zone schematic, and minimap.",
             "scene_graph", "Verify hud_speed and hud_damage_pct are numbers.",
             [det("hud_speed_number", [], "hud_speed", "is_number", None, "final"),
              det("hud_damage_pct_number", [], "hud_damage_pct", "is_number", None, "final"),
              det("score_number", [], "score", "is_number", None, "final")]),
    ],
    milestones=[
        mile("m1_driving", "Vehicle physics and drift", [1],
             ["player_pos", "player_vel", "speed", "heading", "is_drifting", "throttle"],
             ["player_car"], ["vehicle_physics"]),
        mile("m2_damage", "Damage zones modify handling", [2],
             ["total_damage", "engine_hp", "wheels_hp", "speed_penalty", "steer_penalty"],
             ["player_car"], ["damage_zones"]),
        mile("m3_weapons", "Weapon mounts", [3],
             ["ammo", "rockets", "shots_fired", "projectiles_active", "damage_dealt"],
             ["player_car", "projectile"], ["weapon_mounts", "projectile_damage"]),
        mile("m4_ai", "Chase and combat AI", [4],
             ["enemies_alive", "enemies_killed", "nearest_enemy_state", "damage_taken"],
             ["player_car", "enemy_car", "projectile"], ["chase_combat_ai", "damage_tracking"]),
        mile("m5_repair", "Repair mechanics", [5],
             ["repairs_used", "repair_pad_active"],
             ["player_car", "repair_pickup"], ["repair_mechanics"]),
        mile("m6_hud", "HUD and minimap", [6],
             ["hud_speed", "hud_damage_pct", "minimap_entities", "score"],
             ["player_car", "enemy_car"], ["hud_minimap"]),
    ],
)
print("game 7 ok")

# ---------------------------------------------------------------------------
# 8. city_simulation
# ---------------------------------------------------------------------------
GAMES["city_simulation"] = build_suite(
    name="City Simulation",
    description="City builder/sim: zone placement, citizen AI (work/home/shop), traffic flow, budget and tax, happiness, and random disasters.",
    assets={
        "building": asset(BOX, "Zoned building (residential/commercial/industrial)"),
        "citizen": asset(CESIUM, "Citizen agent"),
        "vehicle": asset(CUBE, "Traffic vehicle"),
        "disaster": asset(CUBE, "Disaster effect (fire/meteor)"),
    },
    prompt_id="city_simulation",
    intro="Build a 3D city simulation with zone placement, citizen AI that lives/works/shops, traffic flow, a tax budget, happiness, and disasters, on top of the pre-provided arena-engine.js base library.",
    sections=[
        """### 1. ZONE PLACEMENT AND GRID
- City is a 16x16 grid; click a cell to zone it residential, commercial, or industrial (number keys 1/2/3 to select).
- Zoned cells develop into buildings (box_animated.glb) over time if demand and road access exist.
- Roads must be laid adjacent for a zone to function; unroaded zones stay empty.
- Camera: angled top-down over the city; hover highlights the cell and selected zone type.
- Track zones_residential, zones_commercial, zones_industrial, and total population.""",
        """### 2. CITIZEN AI
- Citizens (cesium_man.glb) spawn in residential zones; each has a home, a workplace, and a shop need.
- Agents travel home -> work -> shop -> home on a daily cycle; jobs come from industrial/commercial zones.
- Citizen count grows when housing + jobs + happiness are high; declines when unhappy or jobless.
- Citizen AI MODIFIES by zones: more commercial zones create shop jobs; industrial creates work jobs.
- Track population, employed, and citizens_active.""",
        """### 3. TRAFFIC FLOW
- Citizens and goods move along roads as vehicles (animated_cube.glb); congestion forms on busy segments.
- Traffic density rises with population and trip count; high congestion slows agents and lowers happiness.
- Traffic MODIFIES economy: heavy congestion reduces commercial income and increases commute time.
- Road capacity limits throughput; track traffic_density (0-100) and average speed.
- Vehicles despawn on arrival; track vehicles_active.""",
        """### 4. BUDGET AND TAX
- City has a treasury (money); income = tax revenue from population and commercial profit, collected each cycle.
- Tax rate (slider, 0-20%) MODIFIES both income and happiness: high tax raises income but lowers happiness.
- Expenses: road/building upkeep deducted each cycle; bankruptcy (money < 0 for too long) triggers a warning.
- Track money, income, expenses, tax_rate.""",
        """### 5. HAPPINESS
- City happiness (0-100) aggregates tax burden, traffic congestion, jobs, and services.
- Happiness MODIFIES growth: high happiness increases immigration and tax compliance; low happiness causes abandonment.
- Services (parks, police) placed as special buildings raise local happiness.
- Track happiness and a breakdown of contributing factors via happiness value.""",
        """### 6. DISASTERS AND HUD
- Random disasters (fire/meteor, animated_cube.glb) strike a cell, destroying buildings and dropping happiness.
- Disasters MODIFIES the city: destroyed zones must be re-built; population drops; emergency cost deducted.
- Disaster toggle button triggers one on demand for testing; track disasters_count.
- HUD: money, population, happiness bar, tax rate, traffic bar, day counter.
- Minimap-style city overview; all HUD percentages exposed as 0-100 numbers.""",
    ],
    fields=[
        ("zones_residential", "number"), ("zones_commercial", "number"), ("zones_industrial", "number"),
        ("population", "number"), ("selected_zone", "string"), ("buildings_count", "number"),
        ("citizens_active", "number"), ("employed", "number"), ("jobs_available", "number"),
        ("traffic_density", "number"), ("vehicles_active", "number"), ("avg_traffic_speed", "number"),
        ("money", "number"), ("income", "number"), ("expenses", "number"), ("tax_rate", "number"),
        ("happiness", "number"), ("happiness_trend", "number"),
        ("disasters_count", "number"), ("buildings_destroyed", "number"), ("day", "number"),
        ("hud_money", "number"), ("hud_happiness_pct", "number"), ("hud_traffic_pct", "number"),
    ],
    tags=["city-builder", "simulation", "zoning", "citizen-ai", "traffic", "economy", "tax",
          "happiness", "disasters", "management"],
    expected_assets=["building", "citizen", "vehicle", "disaster"],
    criteria=[
        crit("zone_placement", "Cells are zoned residential/commercial/industrial and develop into buildings with road access.",
             "interaction", "Zone a cell and verify the corresponding zone counter increases and buildings develop.",
             [det("zones_residential_number", [], "zones_residential", "is_number", None, "final"),
              det("selected_zone_exists", [], "selected_zone", "exists", None, "final"),
              agt("zone_develops", "Place a road and zone a cell, then confirm a building develops and the zone counter increments.")]),
        crit("citizen_ai", "Citizens spawn in housing and travel home->work->shop; population grows with jobs and happiness.",
             "ai_behavior", "Verify population and citizens_active are numbers; observe agents moving between zones.",
             [det("population_number", [], "population", "is_number", None, "final"),
              det("citizens_active_number", [], "citizens_active", "is_number", None, "final"),
              agt("citizens_commute", "Watch citizens and confirm they travel between home, work, and shop zones over the day cycle.")]),
        crit("traffic_flow", "Traffic density rises with population and congestion slows agents, affecting happiness and income.",
             "state_change", "Verify traffic_density is a number; grow population and confirm density rises.",
             [det("traffic_density_number", [], "traffic_density", "is_number", None, "final"),
              det("vehicles_active_number", [], "vehicles_active", "is_number", None, "final"),
              agt("congestion_forms", "Increase population and confirm traffic_density rises and vehicles slow on busy roads.")]),
        crit("budget_tax", "Treasury changes from tax income and upkeep; tax rate modifies both income and happiness.",
             "state_change", "Verify money and income are numbers; change tax rate and confirm income/happiness respond.",
             [det("money_number", [], "money", "is_number", None, "final"),
              det("income_number", [], "income", "is_number", None, "final"),
              agt("tax_tradeoff", "Raise the tax rate and confirm income rises while happiness falls over subsequent cycles.")]),
        crit("happiness", "Happiness aggregates tax, traffic, jobs, and services and modifies population growth.",
             "state_change", "Verify happiness is a number 0-100 and trend is a number.",
             [det("happiness_number", [], "happiness", "is_number", None, "final"),
              det("happiness_trend_number", [], "happiness_trend", "is_number", None, "final"),
              agt("happiness_affects_growth", "Improve happiness with services and confirm population growth accelerates versus a low-happiness city.")]),
        crit("disasters", "Random or triggered disasters destroy buildings, drop happiness, and cost money to recover.",
             "interaction", "Trigger a disaster and verify disasters_count increases and buildings_destroyed can rise.",
             [det("disasters_count_number", [], "disasters_count", "is_number", None, "final"),
              det("buildings_destroyed_number", [], "buildings_destroyed", "is_number", None, "final"),
              agt("disaster_strikes", "Trigger a disaster on a built cell and confirm the building is destroyed, happiness drops, and money is deducted.")]),
        crit("day_progression", "The simulation advances by days; jobs and employment evolve with zoning.",
             "state_change", "Wait and verify day increases; verify employed and jobs_available are numbers.",
             [det("day_number", [], "day", "is_number", None, "final"),
              det("employed_number", [], "employed", "is_number", None, "final"),
              det("day_advances", [{"type": "wait", "ms": 4000}], "day", "increases", None, "delta")]),
        crit("hud_display", "HUD shows money, population, happiness bar, tax rate, and traffic bar.",
             "scene_graph", "Verify hud_money and hud_happiness_pct are numbers.",
             [det("hud_money_number", [], "hud_money", "is_number", None, "final"),
              det("hud_happiness_pct_number", [], "hud_happiness_pct", "is_number", None, "final"),
              det("hud_traffic_pct_number", [], "hud_traffic_pct", "is_number", None, "final")]),
    ],
    milestones=[
        mile("m1_zoning", "Zone placement and grid", [1],
             ["zones_residential", "zones_commercial", "zones_industrial", "population",
              "selected_zone", "buildings_count"],
             ["building"], ["zone_placement"]),
        mile("m2_citizens", "Citizen AI modifies zones", [2],
             ["citizens_active", "employed", "jobs_available"],
             ["building", "citizen"], ["citizen_ai"]),
        mile("m3_traffic", "Traffic flow modifies economy", [3],
             ["traffic_density", "vehicles_active", "avg_traffic_speed"],
             ["building", "citizen", "vehicle"], ["traffic_flow"]),
        mile("m4_budget", "Budget and tax", [4],
             ["money", "income", "expenses", "tax_rate"],
             ["building"], ["budget_tax"]),
        mile("m5_happiness", "Happiness modifies growth", [5],
             ["happiness", "happiness_trend"],
             ["building", "citizen"], ["happiness"]),
        mile("m6_disasters", "Disasters, day cycle, HUD", [6],
             ["disasters_count", "buildings_destroyed", "day", "hud_money", "hud_happiness_pct", "hud_traffic_pct"],
             ["building", "disaster"], ["disasters", "day_progression", "hud_display"]),
    ],
)
print("game 8 ok")

# ---------------------------------------------------------------------------
# 9. boss_rush_arena
# ---------------------------------------------------------------------------
GAMES["boss_rush_arena"] = build_suite(
    name="Boss Rush Arena",
    description="Boss rush combat: a multi-phase boss with telegraphed attack patterns, targetable weak points, dodge mechanics, and dynamic arena hazards.",
    assets={
        "player": asset(CESIUM, "Player challenger"),
        "boss": asset(CESIUM, "Multi-phase boss (large, dark tint)"),
        "projectile": asset(CUBE, "Boss projectile / arena hazard"),
        "weak_point": asset(CUBE, "Glowing weak-point orb"),
    },
    prompt_id="boss_rush_arena",
    intro="Build a 3D boss rush arena game with a multi-phase boss, telegraphed attack patterns, targetable weak points, dodge mechanics, and arena hazards, on top of the pre-provided arena-engine.js base library.",
    sections=[
        """### 1. PLAYER MOVEMENT AND DODGE
- Player (cesium_man.glb) moves 8-directionally at 6 m/s in a circular arena (radius 25m).
- Dodge roll (Space): 13 m/s burst, 0.4s invincibility frames, costs 25 stamina; stamina max 100, regen 20/s.
- Camera: orbit follow; lock-on (Tab) keeps the boss centered.
- Collision capsule radius 0.4m; arena walls block movement.
- Track speed, stamina, is_dodging.""",
        """### 2. BOSS PHASES
- Boss (large cesium_man.glb) has 3 phases gated by HP thresholds (100% -> 66% -> 33%).
- Each phase transition triggers a roar, brief invulnerability, and unlocks a new attack pattern.
- Phase MODIFIES attacks: phase 1 = melee swipes, phase 2 adds projectile volleys, phase 3 adds arena hazards and enrage (faster attacks).
- Boss HP bar at top of screen; track boss_phase and boss_hp.
- Boss is immune except when a weak point is exposed.""",
        """### 3. ATTACK PATTERNS AND TELEGRAPHS
- Boss attacks follow scripted patterns with a telegraph (glowing ground indicator) before each strike.
- Melee swipe: telegraphed arc in front of boss, 25 damage; projectile volley: radial burst of 8 projectiles (animated_cube.glb), 12 each.
- Telegraphs give the player time to dodge; damage only applies during the active strike window.
- Attack speed scales with boss phase (enrage in phase 3).
- Track boss_attacks_launched and projectiles_active.""",
        """### 4. WEAK POINTS
- Boss exposes 1-3 glowing weak points (animated_cube.glb) periodically; only weak points take damage.
- Hitting a weak point (left-click, ranged or melee in range) deals 15 damage to boss HP; body shots deal 0.
- Weak points MODIFIES damage: destroying all exposed weak points staggers the boss (2s vulnerability window, double damage).
- Weak points retract after a few seconds if not destroyed.
- Track weak_points_active and player_damage_dealt.""",
        """### 5. ARENA HAZARDS
- In phase 2+, the arena spawns hazards: fire geysers and falling debris (animated_cube.glb) at telegraphed spots.
- Hazards deal 20 damage on contact and persist for a few seconds; hazard count scales with phase.
- Hazards MODIFIES movement: players must keep dodging while avoiding both boss attacks and environmental damage.
- Hazard frequency rises during enrage.
- Track hazards_active and damage_taken.""",
        """### 6. PLAYER COMBAT AND HEALING
- Player attacks: light (left-click) fast, heavy (right-click) slow but staggers weak points faster.
- Healing flasks (Q): restore 40 HP, 3 charges per fight; using a flask takes 0.8s (vulnerable).
- Player HP max 150; death ends the run; defeating the boss = victory.
- Combat MODIFIES by stamina: attacks and dodges share stamina, forcing resource management.
- Track player_health, healing_used, combo_count.""",
        """### 7. HUD AND VICTORY
- HUD: player health bar, stamina bar, boss HP bar with phase pips, weak-point indicator, flask charges.
- Damage numbers on weak-point hits; phase-transition banner.
- Victory screen on boss defeat with time and damage stats; defeat screen on player death.
- Minimap not required; arena is single-screen.
- All HUD percentages exposed as 0-100 numbers; track fight_time.""",
    ],
    fields=[
        ("player_pos", "THREE.Vector3"), ("player_vel", "THREE.Vector3"), ("speed", "number"),
        ("stamina", "number"), ("is_dodging", "boolean"), ("dodge_iframes", "boolean"),
        ("boss_phase", "number"), ("boss_hp", "number"), ("boss_max_hp", "number"),
        ("boss_enraged", "boolean"), ("phase_transitions", "number"),
        ("boss_attacks_launched", "number"), ("projectiles_active", "number"), ("telegraph_active", "boolean"),
        ("weak_points_active", "number"), ("weak_points_destroyed", "number"),
        ("player_damage_dealt", "number"), ("boss_staggered", "boolean"),
        ("hazards_active", "number"), ("damage_taken", "number"),
        ("player_health", "number"), ("max_health", "number"), ("healing_used", "number"),
        ("combo_count", "number"), ("is_dead", "boolean"),
        ("hud_player_health_pct", "number"), ("hud_boss_health_pct", "number"),
        ("hud_stamina_pct", "number"), ("fight_time", "number"),
    ],
    tags=["boss-rush", "boss-fight", "phases", "attack-patterns", "weak-points", "dodge",
          "telegraph", "arena-hazards", "stamina", "combat"],
    expected_assets=["player", "boss", "projectile", "weak_point"],
    criteria=[
        crit("player_movement_dodge", "Player moves fluidly and dodge-rolls with invincibility frames consuming stamina.",
             "input_response", "Hold W verify speed>3; press Space verify is_dodging true and stamina decreases.",
             [det("speed_on_W", HOLD_W, "speed", ">", 3, "max_during"),
              det("dodge_true", [{"type": "press_key", "key": "Space"}], "is_dodging", "is_true", None, "max_during"),
              agt("dodge_iframes", "Dodge through a boss attack and confirm the player takes no damage during invincibility frames.")]),
        crit("boss_phases", "Boss transitions through HP-gated phases, each unlocking new behavior and an enrage state.",
             "state_change", "Damage the boss past a threshold and verify boss_phase increases; verify boss_hp is a number.",
             [det("boss_hp_number", [], "boss_hp", "is_number", None, "final"),
              det("boss_phase_positive", [], "boss_phase", ">=", 1, "final"),
              agt("phase_transition", "Reduce boss HP past a threshold and confirm boss_phase increments with a transition and new attacks.")]),
        crit("attack_patterns", "Boss executes telegraphed attack patterns; telegraphs precede active strike windows that deal damage.",
             "ai_behavior", "Observe a telegraph then a strike; verify boss_attacks_launched increases.",
             [det("boss_attacks_launched_number", [], "boss_attacks_launched", "is_number", None, "final"),
              det("attacks_increase", [{"type": "wait", "ms": 5000}], "boss_attacks_launched", "increases", None, "delta"),
              agt("telegraphed_strike", "Watch the boss and confirm a ground telegraph appears before each damaging strike.")]),
        crit("weak_points", "Boss only takes damage through exposed weak points; destroying them staggers the boss for bonus damage.",
             "interaction", "Attack an exposed weak point and verify player_damage_dealt increases and weak_points_destroyed can rise.",
             [det("weak_points_active_number", [], "weak_points_active", "is_number", None, "final"),
              det("damage_dealt_increases", CLICK2, "player_damage_dealt", "increases", None, "delta"),
              agt("stagger_on_break", "Destroy all exposed weak points and confirm the boss becomes staggered and takes increased damage.")]),
        crit("arena_hazards", "Arena spawns telegraphed hazards in later phases that damage the player on contact.",
             "physics", "Reach phase 2+ and verify hazards_active can be >0; verify damage_taken is a number.",
             [det("hazards_active_number", [], "hazards_active", "is_number", None, "final"),
              det("damage_taken_number", [], "damage_taken", "is_number", None, "final"),
              agt("hazard_damage", "Stand in a telegraphed hazard and confirm the player takes damage; avoid it to stay safe.")]),
        crit("player_combat_healing", "Player light/heavy attacks share stamina with dodges; healing flasks restore HP over limited charges.",
             "interaction", "Attack and verify combo_count can increase; use a flask and verify healing_used increases.",
             [det("player_health_positive", [], "player_health", ">", 0, "final"),
              det("healing_used_number", [], "healing_used", "is_number", None, "final"),
              agt("heal_with_flask", "Take damage then use a healing flask and confirm player_health rises and a charge is consumed.")]),
        crit("projectile_dodging", "Boss projectile volleys spawn active projectiles that the player must dodge.",
             "physics", "During phase 2+ verify projectiles_active is a number; dodge a volley.",
             [det("projectiles_active_number", [], "projectiles_active", "is_number", None, "final"),
              det("stamina_number", [], "stamina", "is_number", None, "final")]),
        crit("hud_victory", "HUD shows player/boss health bars, stamina, phase pips, and victory/defeat states with fight time.",
             "scene_graph", "Verify hud_player_health_pct and hud_boss_health_pct are numbers.",
             [det("hud_player_health_pct_number", [], "hud_player_health_pct", "is_number", None, "final"),
              det("hud_boss_health_pct_number", [], "hud_boss_health_pct", "is_number", None, "final"),
              det("fight_time_number", [], "fight_time", "is_number", None, "final")]),
    ],
    milestones=[
        mile("m1_movement", "Player movement and dodge", [1],
             ["player_pos", "player_vel", "speed", "stamina", "is_dodging", "dodge_iframes"],
             ["player"], ["player_movement_dodge"]),
        mile("m2_phases", "Boss phases modify attacks", [2],
             ["boss_phase", "boss_hp", "boss_max_hp", "boss_enraged", "phase_transitions"],
             ["player", "boss"], ["boss_phases"]),
        mile("m3_attacks", "Telegraphed attack patterns", [3],
             ["boss_attacks_launched", "projectiles_active", "telegraph_active"],
             ["player", "boss", "projectile"], ["attack_patterns", "projectile_dodging"]),
        mile("m4_weakpoints", "Weak points modify damage", [4],
             ["weak_points_active", "weak_points_destroyed", "player_damage_dealt", "boss_staggered"],
             ["player", "boss", "weak_point"], ["weak_points"]),
        mile("m5_hazards", "Arena hazards modify movement", [5],
             ["hazards_active", "damage_taken"],
             ["player", "boss", "projectile"], ["arena_hazards"]),
        mile("m6_combat", "Player combat, healing, HUD", [6, 7],
             ["player_health", "max_health", "healing_used", "combo_count", "is_dead",
              "hud_player_health_pct", "hud_boss_health_pct", "hud_stamina_pct", "fight_time"],
             ["player", "boss", "weak_point"], ["player_combat_healing", "hud_victory"]),
    ],
)
print("game 9 ok")

# ---------------------------------------------------------------------------
# Write all files
# ---------------------------------------------------------------------------
for dirname, suite in GAMES.items():
    out = ROOT / dirname / "suite.json"
    out.write_text(json.dumps(suite, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {out}")

print(f"\nTotal games: {len(GAMES)}")
