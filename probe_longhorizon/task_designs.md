# Long-Horizon Task Designs (5 tasks)

Design principles (from probe learnings):
- Cross-system dependencies create measurable regression (later milestones MUST modify earlier code)
- State fields partitioned per milestone (anti-leakage by construction)
- Criteria are quantitative (readable from `window.__arena_state`)
- Each milestone prompt describes ONLY its own systems
- Dependency chain: M1 = foundation, last M = reads everything

---

## Task 1: `grappling_platformer`

**Concept**: 3D platformer where the player uses a grappling hook to swing between platforms. Physics-based momentum is core — the grapple modifies velocity, which interacts with platforming, which interacts with collectible placement, which interacts with enemy patrol routes.

**Why good for long-horizon**: Grapple physics directly modifies the movement code from M1. Adding collectibles requires reading grapple state. Enemies must react to swing trajectories. Every milestone touches the physics loop.

### Milestones

| # | ID | Systems | State fields |
|---|---|---|---|
| 1 | m1_movement | Player controller, gravity, jump, ground/wall collision, platform geometry | `player_pos`, `player_vel`, `is_grounded`, `is_wall_sliding`, `speed` |
| 2 | m2_grapple | Grapple aim (raycast), fire, attach to surface, swing physics (pendulum), release with momentum | `grapple_active`, `grapple_target`, `grapple_length`, `swing_angle`, `swing_velocity` |
| 3 | m3_collectibles | Gems placed at grapple-reachable positions, collection on proximity, combo multiplier (chain collections within 2s), score | `gems_total`, `gems_collected`, `combo_count`, `combo_timer`, `score` |
| 4 | m4_enemies | Patrol enemies on platforms, detection cone, chase behavior, player death on contact, enemies vulnerable during swing (momentum kill) | `enemies_alive`, `enemies_killed`, `player_alive`, `detection_active`, `kills_by_swing` |
| 5 | m5_hud_replay | HUD (score, combo, gems, health), timer, ghost replay of best run, level complete condition | `hud_score`, `hud_combo`, `hud_gems`, `hud_timer`, `level_complete`, `ghost_active` |

### Criteria (8)

1. `player_movement_and_gravity` — Player falls with gravity, jumps, lands on platforms. `is_grounded` toggles correctly. Speed > 0 when moving.
2. `grapple_swing_physics` — Grapple attaches to surfaces, player swings in arc, release preserves momentum. `swing_angle` oscillates, `swing_velocity` non-zero during swing.
3. `momentum_preservation` — Releasing grapple at correct angle launches player. `player_vel` magnitude after release > before grapple.
4. `collectible_scoring` — Gems collected on proximity, combo multiplier increases for chains. `combo_count` increments within 2s window.
5. `enemy_patrol_and_detection` — Enemies patrol paths, detect player in cone, chase. `detection_active` toggles.
6. `swing_kill_mechanic` — Player kills enemy by swinging into them at speed > threshold. `kills_by_swing` increments.
7. `level_completion` — Level completes when all gems collected OR timer expires. `level_complete` becomes true.
8. `hud_and_ghost` — HUD displays score/combo/timer. Ghost replays previous best. `ghost_active` true after first completion.

### Cross-system dependencies (regression risk)

- M2 modifies M1's velocity integration (grapple overrides gravity during swing)
- M3 requires M2's position data (gems placed at swing apex positions)
- M4 reads M2's velocity (swing kill requires speed check from grapple system)
- M5 reads ALL state fields

---

## Task 2: `pinball_machine`

**Concept**: 3D pinball table with flippers, bumpers, ramps, and multi-ball modes. Ball physics is the foundation; every other system either applies forces to the ball or reads ball events.

**Why good for long-horizon**: Bumpers apply impulse forces (modifying physics). Ramps route the ball (modifying collision). Multi-ball creates multiple physics objects. Tilt modifies the gravity vector. Every milestone touches the physics loop.

### Milestones

| # | ID | Systems | State fields |
|---|---|---|---|
| 1 | m1_ball_physics | Ball (sphere physics), gravity, table boundaries, flippers (left/right, impulse on press), ball launcher (spring) | `ball_pos`, `ball_vel`, `ball_active`, `flipper_left`, `flipper_right`, `balls_in_play` |
| 2 | m2_bumpers_targets | Pop bumpers (radial impulse on hit), drop targets (fall when hit, reset on bank complete), slingshots (angular impulse), hit scoring | `bumper_hits`, `targets_down`, `targets_total`, `slingshot_hits`, `hit_score` |
| 3 | m3_ramps_lanes | Ramp entry/exit (ball routing), lane combos (light all 3 = bonus), skill shot lane (timed after launch), orbit loops | `ramp_hits`, `lanes_lit`, `lanes_total`, `skill_shot_made`, `orbit_count` |
| 4 | m4_multiball_modes | Lock lanes (3 balls locked → multi-ball), timed modes (score multiplier for 15s), ball save (magnet at drain for 3s) | `balls_locked`, `multiball_active`, `mode_active`, `mode_timer`, `ball_save_active` |
| 5 | m5_scoring_tilt | Score display, tilt system (3 nudges → tilt penalty), ball drain detection, game over (3 balls drained), high score | `total_score`, `tilt_warnings`, `tilted`, `balls_drained`, `game_over`, `high_score` |

### Criteria (8)

1. `ball_physics_and_flippers` — Ball responds to gravity, bounces off walls, flippers apply impulse. `ball_vel` changes on flipper press.
2. `bumper_impulse` — Pop bumpers apply radial force on contact. `bumper_hits` increments, ball velocity changes direction.
3. `target_banks` — Drop targets fall when hit, bank resets when all down. `targets_down` tracks correctly.
4. `ramp_routing` — Ball enters ramp, exits at different position. `ramp_hits` increments, ball position teleports along ramp path.
5. `lane_combos` — Lanes light on pass, all-lit triggers bonus. `lanes_lit` increments, bonus score awarded at completion.
6. `multiball_trigger` — Locking 3 balls starts multi-ball with 3 balls in play. `balls_in_play` = 3, `multiball_active` = true.
7. `tilt_system` — Nudge input increments tilt warning, 3 warnings = tilted (ball physics disabled briefly). `tilt_warnings` tracks.
8. `scoring_and_game_over` — Score accumulates from all sources, game ends after 3 drains. `total_score` > 0, `game_over` after 3rd drain.

### Cross-system dependencies

- M2 applies forces to M1's ball (impulse modifies velocity integration)
- M3 routes ball through M1's collision system (ramp entry = collision override)
- M4 creates additional M1 ball objects (multi-ball = multiple physics bodies)
- M5 tilt modifies M1's gravity vector; scoring reads M2+M3+M4 events

---

## Task 3: `fishing_simulation`

**Concept**: 3D fishing game on a lake. Boat on water with buoyancy, cast/reel mechanics with tension, fish AI with species-specific behavior, and weather that affects everything.

**Why good for long-horizon**: Fish AI reads water depth + weather. Tension system modifies line physics. Weather modifies water physics AND fish behavior. Economy reads catch history. Every system touches the water/physics layer.

### Milestones

| # | ID | Systems | State fields |
|---|---|---|---|
| 1 | m1_water_boat | Water surface (animated waves), boat (buoyancy, steering, speed), cast mechanic (line extends from rod tip), depth measurement | `boat_pos`, `boat_speed`, `water_depth`, `line_cast`, `line_length`, `wave_height` |
| 2 | m2_fish_ai | Fish species (3 types: shallow/medium/deep), swim patterns, bite detection (nibble → hook), fight behavior (pull direction, stamina) | `fish_nearby`, `fish_biting`, `fish_hooked`, `fish_stamina`, `fish_species` |
| 3 | m3_tension_reel | Tension meter (line breaks if maxed), reel speed vs fish pull, drag mechanic (tire fish out), catch success/failure | `tension_level`, `tension_max`, `reel_speed`, `fish_distance`, `line_broken`, `catch_success` |
| 4 | m4_weather_time | Day/night cycle (affects fish activity), weather states (clear/rain/storm), wind (affects boat drift + cast accuracy), water turbulence | `time_of_day`, `weather_state`, `wind_speed`, `wind_direction`, `water_turbulence` |
| 5 | m5_catch_log_score | Catch log (species, weight, count), score (rarity × weight), personal best, session timer, fish escape counter | `catch_count`, `total_weight`, `best_catch`, `score`, `fish_escaped`, `session_time` |

### Criteria (8)

1. `boat_buoyancy_and_steering` — Boat floats on water surface, responds to steering, bobs with waves. `boat_pos.y` tracks wave height.
2. `cast_and_depth` — Line extends on cast, depth measured at bobber position. `line_cast` true, `line_length` > 0, `water_depth` is number.
3. `fish_bite_detection` — Fish approach bobber, bite after delay, `fish_biting` toggles. Hook sets on timely input.
4. `tension_management` — Tension increases when reeling against fish pull, line breaks at max. `tension_level` tracks, `line_broken` at threshold.
5. `fish_fight_behavior` — Hooked fish pulls in patterns, stamina depletes. `fish_stamina` decreases over time, `fish_distance` changes.
6. `weather_effects` — Weather changes affect fish activity and water. `weather_state` cycles, `water_turbulence` changes with weather.
7. `day_night_cycle` — Time progresses, fish activity varies. `time_of_day` advances, different species active at different times.
8. `scoring_and_catch_log` — Catches recorded with weight, score computed. `catch_count` increments, `score` > 0 after catch.

### Cross-system dependencies

- M2 fish AI reads M1's depth + position (fish spawn at correct depths near bobber)
- M3 tension modifies M1's line state (line break = reset cast)
- M4 weather modifies M1's wave height AND M2's fish activity rates
- M5 reads M2+M3 catch events; escape counter from M3 line breaks

---

## Task 4: `billiards_pool`

**Concept**: 3D pool/billiards table with realistic ball physics, cue stick aiming, pocket detection, turn-based 8-ball rules, and AI opponent.

**Why good for long-horizon**: Ball-ball collisions are the foundation. Cue applies force (modifies physics). Pockets remove balls (modifies collision set). Rules engine reads all ball positions. AI must predict physics outcomes. Every system touches the collision loop.

### Milestones

| # | ID | Systems | State fields |
|---|---|---|---|
| 1 | m1_ball_physics | 16 balls (cue + 15), sphere-sphere elastic collision, sphere-cushion bounce, friction/deceleration, table boundaries | `balls_on_table`, `cue_ball_pos`, `all_stopped`, `ball_positions`, `ball_velocities` |
| 2 | m2_cue_aiming | Cue stick visualization, aim direction (mouse), power meter (hold + release), cue ball strike (impulse), spin (top/back/side) | `aim_angle`, `power_level`, `cue_striking`, `spin_x`, `spin_y`, `shot_taken` |
| 3 | m3_pockets_rules | 6 pockets (detection radius), ball pocketed removal, 8-ball rules (solids/stripes assignment, foul detection, win/lose) | `pocketed_balls`, `player_group`, `foul_committed`, `game_won`, `game_lost`, `turn_active` |
| 4 | m4_ai_opponent | AI turn (aims at valid target, selects power, executes shot), difficulty levels (aim accuracy, power control), AI decision time | `ai_thinking`, `ai_aim_angle`, `ai_power`, `ai_difficulty`, `current_player`, `ai_shot_quality` |
| 5 | m5_scoring_display | Score tracking (balls pocketed per player), turn indicator, ball rack display, game state HUD, rematch | `player1_score`, `player2_score`, `turn_number`, `rack_display`, `game_state`, `rematch_available` |

### Criteria (8)

1. `ball_collision_physics` — Balls collide elastically, conserve momentum, decelerate with friction. `all_stopped` becomes true after shot.
2. `cushion_bounce` — Balls bounce off table edges at correct angles. Ball positions stay within table bounds.
3. `cue_power_and_aim` — Cue applies impulse proportional to power in aim direction. `cue_ball_pos` changes after strike.
4. `pocket_detection` — Balls within pocket radius are removed. `pocketed_balls` array updates, `balls_on_table` decrements.
5. `eight_ball_rules` — Solids/stripes assigned on first pocket, fouls detected (wrong ball first, cue pocketed). `player_group` set, `foul_committed` toggles.
6. `ai_opponent_plays` — AI takes turns, aims at valid targets, executes shots. `current_player` alternates, `ai_thinking` toggles.
7. `win_condition` — Game ends when 8-ball pocketed legally (after group cleared). `game_won` or `game_lost` set correctly.
8. `score_and_turn_display` — HUD shows scores, current turn, remaining balls. `player1_score` + `player2_score` = pocketed count.

### Cross-system dependencies

- M2 applies force to M1's cue ball (impulse enters physics integration)
- M3 removes balls from M1's collision set (pocketed balls stop colliding)
- M3 rules read M1's ball positions (foul detection = which ball hit first)
- M4 AI uses M2's aiming system + reads M3's rules (valid targets)
- M5 reads all ball events from M1+M3

---

## Task 5: `rope_bridge_builder`

**Concept**: Player builds a rope bridge across a gap by placing anchor points and rope segments, then a character walks across. Physics simulation tests the bridge under weight. Wind and moving loads stress the structure.

**Why good for long-horizon**: Rope physics is a constraint solver that modifies the anchor system. Weight simulation modifies rope tension. Wind applies force to rope segments. Scoring reads stress data from all segments. Every milestone modifies the physics constraint system.

### Milestones

| # | ID | Systems | State fields |
|---|---|---|---|
| 1 | m1_terrain_anchors | Terrain (two cliffs with gap), anchor points (fixed positions on cliff edges), rope segment placement (click to add segment between anchors), basic rope rendering | `anchor_count`, `segment_count`, `gap_width`, `bridge_length`, `segments_placed` |
| 2 | m2_rope_physics | Verlet integration rope simulation, segment constraints (max stretch), gravity on rope nodes, anchor tension, sag calculation | `rope_tension_max`, `rope_sag`, `node_positions`, `constraint_errors`, `simulation_stable` |
| 3 | m3_walker | Character walks across bridge at constant speed, applies downward force to nearest rope node, falls if rope breaks, walk completion detection | `walker_pos`, `walker_on_bridge`, `walker_fallen`, `walker_progress`, `walker_speed` |
| 4 | m4_stress_hazards | Wind gusts (lateral force on rope nodes), moving load (heavy object crosses), stress visualization (color by tension), segment break threshold | `wind_active`, `wind_force`, `stress_max`, `segments_broken`, `bridge_collapsed`, `load_weight` |
| 5 | m5_scoring_replay | Efficiency score (fewer segments = better), safety score (max stress margin), time bonus, replay of crossing, level progression | `efficiency_score`, `safety_score`, `time_bonus`, `total_score`, `level_complete`, `replay_available` |

### Criteria (8)

1. `anchor_placement` — Anchors placed on cliff edges, segments connect adjacent anchors. `anchor_count` >= 2, `segment_count` >= 1.
2. `rope_physics_simulation` — Rope sags under gravity, constraints resolve, simulation stabilizes. `rope_sag` > 0, `simulation_stable` = true.
3. `walker_crossing` — Character walks across bridge, applies weight to rope nodes. `walker_on_bridge` = true, `walker_progress` increases.
4. `weight_deformation` — Bridge deforms more under walker weight than empty. `rope_sag` increases when walker is on bridge.
5. `segment_break_mechanic` — Segments break when tension exceeds threshold. `segments_broken` increments, `bridge_collapsed` if too many break.
6. `wind_effect` — Wind applies lateral force, rope swings. `wind_active` toggles, `node_positions` shift laterally during wind.
7. `stress_visualization` — Segments colored by tension (green→red). `stress_max` tracks highest tension ratio.
8. `scoring_and_completion` — Score computed from efficiency + safety + time. `total_score` > 0, `level_complete` when walker reaches other side.

### Cross-system dependencies

- M2 physics modifies M1's static segments (static → dynamic simulation)
- M3 walker applies force to M2's rope nodes (external force in constraint solver)
- M4 wind applies force to M2's nodes AND modifies M3's walker stability
- M4 stress reads M2's tension data; segment break modifies M1's topology
- M5 score reads M2's stress + M3's time + M1's segment count

---

## Design validation checklist

| Property | grappling | pinball | fishing | billiards | rope_bridge |
|---|---|---|---|---|---|
| Cross-system deps (M_i modifies M_1) | ✅ grapple→velocity | ✅ bumpers→impulse | ✅ tension→line | ✅ pockets→collision set | ✅ physics→segments |
| State fields partitionable | ✅ 5 disjoint sets | ✅ 5 disjoint sets | ✅ 5 disjoint sets | ✅ 5 disjoint sets | ✅ 5 disjoint sets |
| Quantitative criteria | ✅ 8 numeric/bool | ✅ 8 numeric/bool | ✅ 8 numeric/bool | ✅ 8 numeric/bool | ✅ 8 numeric/bool |
| Not in existing 86 suites | ✅ | ✅ | ✅ | ✅ | ✅ |
| Not in 4 papers | ✅ | ✅ | ✅ | ✅ | ✅ |
| Natural dependency chain | ✅ | ✅ | ✅ | ✅ | ✅ |
| Last milestone reads all | ✅ HUD+ghost | ✅ score+tilt | ✅ catch log | ✅ display | ✅ scoring |
