# Legacy 102 题分级处置表（seed / retrofit / deprecated）

> 生成时间：2026-08-01 08:07 UTC｜模式：apply｜DB：/Users/yuanhang.xiao/Desktop/threejs-arena/data/arena.db
> 生成命令：`.venv/bin/python scripts/triage_legacy.py --apply`
> 本文件为生成物，任何模式下都可安全重新生成；分类规则由上游固定，见 `scripts/triage_legacy.py` 头部与常量。

## 汇总：seed 63 ｜ retrofit 13 ｜ deprecated 26（共 102）

判据口径：existential = op ∈ {exists, is_number, is_string} 且无 setup；behavioral = 带 setup、值比较算子、或 op=None 的 agent 判行为断言。711 条 criterion 无 assertions 键（纯 agent 判），只计入 crit 列。glb 列 = suite.json 全文引用 .glb/.gltf。DB 列：runs=全部状态 run 数，comp/avg/max/perf 仅统计 completed 且有分。

## 逐题表

| suite | role | crit | asrt | exist | behav | assets | glb | tier | runs | comp | avg | max | perf | reason |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| action_rpg_combat | seed | 8 | 19 | 10 | 9 | 4 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| audio_synthesizer | deprecated | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.750 | 0.750 | 0 | D2: 非游戏（工具/可视化/玩具），超出游戏 bench 范围 |
| billiards_pool | seed | 8 | 20 | 12 | 8 | 4 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| boss_rush | seed | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 1.000 | 1.000 | 1 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| boss_rush_arena | seed | 8 | 23 | 11 | 12 | 4 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| burj_khalifa | retrofit | 8 | 0 | 0 | 0 | 4 | Y | hard | 4 | 1 | 0.000 | 0.000 | 0 | G15 升级素材 |
| city_builder | seed | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.750 | 0.750 | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| city_simulation | seed | 8 | 24 | 17 | 7 | 4 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| code_editor | deprecated | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.000 | 0.000 | 0 | D2: 非游戏（工具/可视化/玩具），超出游戏 bench 范围 |
| colosseum | retrofit | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 1.000 | 1.000 | 1 | G15 升级素材 |
| data_viz_dashboard | deprecated | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 1.000 | 1.000 | 1 | D2: 非游戏（工具/可视化/玩具），超出游戏 bench 范围 |
| drag_drop_ui | deprecated | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 1.000 | 1.000 | 1 | D2: 非游戏（工具/可视化/玩具），超出游戏 bench 范围 |
| dungeon_crawler | deprecated | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.625 | 0.625 | 0 | D3: change 版 dungeon_crawler_3d 已存在，旧版退役 |
| dungeon_roguelike | seed | 8 | 22 | 9 | 13 | 4 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| fishing_simulation | seed | 8 | 20 | 12 | 8 | 4 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| flight_simulator | seed | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 1.000 | 1.000 | 1 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| forbidden_city | retrofit | 8 | 0 | 0 | 0 | 4 | Y | hard | 2 | 2 | 0.000 | 0.000 | 0 | G15 升级素材 |
| generative_art | deprecated | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.875 | 0.875 | 0 | D2: 非游戏（工具/可视化/玩具），超出游戏 bench 范围 |
| grappling_platformer | seed | 8 | 19 | 1 | 18 | 4 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| gravity_puzzle | seed | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.125 | 0.125 | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| great_wall | retrofit | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 1.000 | 1.000 | 1 | G15 升级素材 |
| gta5_city | seed | 8 | 0 | 0 | 0 | 5 | Y | hard | 3 | 1 | 0.000 | 0.000 | 0 | REVIEW（未来 retrofit 候选 → G15）：开放城市漫游（或 G4 开阔原野，视任务系统占比） |
| mech_combat | seed | 8 | 0 | 0 | 0 | 4 | Y | hard | 2 | 1 | 0.000 | 0.000 | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| mech_warfare | seed | 8 | 23 | 9 | 14 | 4 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| network_monitor | deprecated | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.000 | 0.000 | 0 | D2: 非游戏（工具/可视化/玩具），超出游戏 bench 范围 |
| notre_dame | retrofit | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.750 | 0.750 | 0 | G15 升级素材 |
| parthenon | retrofit | 8 | 0 | 0 | 0 | 4 | Y | hard | 4 | 1 | 0.000 | 0.000 | 0 | G15 升级素材 |
| particle_fireworks | deprecated | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 1.000 | 1.000 | 1 | D2: 非游戏（工具/可视化/玩具），超出游戏 bench 范围 |
| physics_sandbox | seed | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.875 | 0.875 | 0 | REVIEW（未来 retrofit 候选 → G16）：§G16 种子明确含物理沙盒 |
| pinball_machine | seed | 8 | 19 | 8 | 11 | 4 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| pyramids_giza | retrofit | 8 | 0 | 0 | 0 | 4 | Y | hard | 4 | 1 | 0.000 | 0.000 | 0 | G15 升级素材 |
| racing_time_trial | retrofit | 8 | 16 | 2 | 14 | 4 | Y | hard | 1 | 1 | 1.000 | 1.000 | 1 | G2 种子（注意：其历史 1.00 满分不可信——自动驾驶假遥测，官方不予承认） |
| rope_bridge_builder | seed | 8 | 21 | 15 | 6 | 4 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| sagrada_familia | retrofit | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.000 | 0.000 | 0 | G15 升级素材 |
| solar_system | seed | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.875 | 0.875 | 0 | REVIEW（未来 retrofit 候选 → G15）：教育漫游，近 D2 边界；可作场景漫游种子 |
| space_flight_sim | seed | 8 | 23 | 11 | 12 | 4 | Y | hard | 0 | 0 | - | - | 0 | REVIEW（未来 retrofit 候选 → G10）：太空飞行模拟；与 space_docking_3d 题材相邻 |
| stealth_infiltration | retrofit | 8 | 23 | 12 | 11 | 4 | Y | hard | 0 | 0 | - | - | 0 | G9 种子 |
| stealth_mission | retrofit | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.000 | 0.000 | 0 | G9 种子 |
| survival_crafting_base | seed | 8 | 24 | 11 | 13 | 4 | Y | hard | 0 | 0 | - | - | 0 | REVIEW（未来 retrofit 候选 → G8）：生存建造；与 survival_craft 题材重复 |
| sydney_opera | retrofit | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 1.000 | 1.000 | 1 | G15 升级素材 |
| taj_mahal | retrofit | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 1.000 | 1.000 | 1 | G15 升级素材 |
| tower_defense_3d | seed | 8 | 23 | 13 | 10 | 4 | Y | hard | 0 | 0 | - | - | 0 | REVIEW（未来 retrofit 候选 → G7）：塔防；与 tower_defense 题材重复，取其一 |
| underwater_explorer | seed | 8 | 0 | 0 | 0 | 4 | Y | hard | 4 | 1 | 0.000 | 0.000 | 0 | REVIEW（未来 retrofit 候选 → G15）：海底漫游；与 deep_reef_3d 题材重复，取其一 |
| vehicle_destruction | seed | 8 | 22 | 11 | 11 | 4 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| visual_novel | seed | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.000 | 0.000 | 0 | REVIEW（未来 retrofit 候选 → G15）：叙事互动体验；非典型游戏但有分支/结局 |
| zombie_survival | seed | 8 | 0 | 0 | 0 | 4 | Y | hard | 3 | 2 | 0.500 | 1.000 | 1 | REVIEW（未来 retrofit 候选 → G8）：丧尸生存（战斗占比高时亦可归 G1） |
| angry_birds_physics | seed | 11 | 0 | 0 | 0 | 4 | Y | expert | 2 | 1 | 0.364 | 0.364 | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| battle_royale | seed | 9 | 0 | 0 | 0 | 4 | Y | expert | 2 | 1 | 0.778 | 0.778 | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| beat_em_up | seed | 8 | 0 | 0 | 0 | 2 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| bullet_hell | seed | 8 | 0 | 0 | 0 | 1 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| card_roguelike | seed | 11 | 0 | 0 | 0 | 4 | Y | expert | 1 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| chemistry_lab | seed | 8 | 0 | 0 | 0 | 4 | Y | hard | 1 | 0 | - | - | 0 | D2 safety-valve 翻转→seed：有 game over（安全点扣完 3 点）与计分（每次合成评星 + 总评），是带胜负的实验挑战游戏 |
| chess_ai | seed | 10 | 0 | 0 | 0 | 4 | Y | expert | 3 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| circuit_design | deprecated | 8 | 0 | 0 | 0 | 4 | Y | hard | 5 | 2 | 0.875 | 1.000 | 1 | D2: 非游戏（工具/可视化/玩具），超出游戏 bench 范围 |
| clock_assembly | seed | 10 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.900 | 0.900 | 0 | D2 safety-valve 翻转→seed：有显式 win_condition 判据（表走 10 秒不卡即胜）+ 评级 + 备件有限的损伤惩罚，是装配解谜游戏 |
| cloth_fashion | seed | 9 | 0 | 0 | 0 | 4 | Y | hard | 1 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| cooking_sim | seed | 9 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.667 | 0.667 | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| dance_choreography | seed | 9 | 0 | 0 | 0 | 4 | Y | hard | 4 | 1 | 1.000 | 1.000 | 1 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| disaster_rescue | seed | 9 | 0 | 0 | 0 | 4 | Y | hard | 3 | 1 | 0.667 | 0.667 | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| ecosystem_sim | seed | 9 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.889 | 0.889 | 0 | REVIEW（未来 retrofit 候选 → G16）：生态模拟沙盒 |
| ez_bouncing_balls | deprecated | 6 | 0 | 0 | 0 | 0 | - | easy | 2 | 2 | 1.000 | 1.000 | 2 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| ez_breakout | deprecated | 6 | 0 | 0 | 0 | 0 | - | easy | 1 | 1 | 1.000 | 1.000 | 1 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| ez_color_lab | deprecated | 5 | 0 | 0 | 0 | 0 | - | easy | 1 | 1 | 1.000 | 1.000 | 1 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| ez_memory_match | deprecated | 6 | 0 | 0 | 0 | 0 | - | easy | 1 | 1 | 1.000 | 1.000 | 1 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| ez_particle_fountain | deprecated | 6 | 0 | 0 | 0 | 0 | - | easy | 1 | 1 | 1.000 | 1.000 | 1 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| ez_snake | deprecated | 6 | 0 | 0 | 0 | 0 | - | easy | 1 | 1 | 1.000 | 1.000 | 1 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| ez_solar_orbits | deprecated | 5 | 0 | 0 | 0 | 0 | - | easy | 1 | 1 | 1.000 | 1.000 | 1 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| ez_tictactoe | deprecated | 6 | 0 | 0 | 0 | 0 | - | easy | 1 | 0 | - | - | 0 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| factory_automation | seed | 9 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.000 | 0.000 | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| fighting_game | seed | 12 | 0 | 0 | 0 | 4 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| fps_shooter | seed | 8 | 0 | 0 | 0 | 2 | Y | hard | 0 | 0 | - | - | 0 | REVIEW（未来 retrofit 候选 → G1）：射击；与 fps_arena_3d 题材重复，取其一 |
| ice_fire_man | seed | 8 | 0 | 0 | 0 | 2 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| md_blackjack | deprecated | 6 | 0 | 0 | 0 | 0 | - | medium | 1 | 1 | 1.000 | 1.000 | 1 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| md_flappy_bird | deprecated | 7 | 0 | 0 | 0 | 0 | - | medium | 2 | 2 | 1.000 | 1.000 | 2 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| md_fruit_slice | deprecated | 6 | 0 | 0 | 0 | 0 | - | medium | 0 | 0 | - | - | 0 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| md_maze_runner | deprecated | 6 | 0 | 0 | 0 | 0 | - | medium | 0 | 0 | - | - | 0 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| md_platformer | deprecated | 7 | 0 | 0 | 0 | 0 | - | medium | 2 | 1 | 1.000 | 1.000 | 1 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| md_space_invaders | deprecated | 7 | 0 | 0 | 0 | 0 | - | medium | 2 | 1 | 1.000 | 1.000 | 1 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| md_tower_defense | deprecated | 7 | 0 | 0 | 0 | 0 | - | medium | 0 | 0 | - | - | 0 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| md_whack_mole | deprecated | 6 | 0 | 0 | 0 | 0 | - | medium | 1 | 1 | 0.000 | 0.000 | 0 | D1: 2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库 |
| mech_arena_brawler | seed | 11 | 0 | 0 | 0 | 2 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| metroidvania | seed | 9 | 0 | 0 | 0 | 4 | Y | expert | 3 | 2 | 0.611 | 1.000 | 1 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| neural_network | deprecated | 9 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.889 | 0.889 | 0 | D2: 非游戏（工具/可视化/玩具），超出游戏 bench 范围 |
| open_world_rpg | seed | 12 | 0 | 0 | 0 | 4 | Y | expert | 1 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| parkour_runner | seed | 8 | 0 | 0 | 0 | 1 | Y | hard | 0 | 0 | - | - | 0 | REVIEW（未来 retrofit 候选 → G6）：跑酷；G6 已有 A 档 lane_dodger_3d，作差异化种子 |
| pokemon_battle | seed | 12 | 0 | 0 | 0 | 4 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| rhythm_action | seed | 9 | 0 | 0 | 0 | 4 | Y | expert | 1 | 1 | 0.889 | 0.889 | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| rhythm_game | seed | 9 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 1.000 | 1.000 | 1 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| robot_arm_challenge | seed | 10 | 0 | 0 | 0 | 4 | Y | hard | 1 | 0 | - | - | 0 | REVIEW（未来 retrofit 候选 → G10）：机械臂操作≈G10 种子“港口吊运”吊臂物理 |
| roguelike_dungeon | seed | 10 | 0 | 0 | 0 | 4 | Y | expert | 1 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| roller_coaster | seed | 10 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 1.000 | 1.000 | 1 | REVIEW（未来 retrofit 候选 → G16）：过山车建造经营（RCT 原型） |
| rts_strategy | seed | 10 | 0 | 0 | 0 | 4 | Y | expert | 1 | 1 | 1.000 | 1.000 | 1 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| space_shooter | seed | 8 | 0 | 0 | 0 | 2 | Y | hard | 0 | 0 | - | - | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| space_station | seed | 9 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.778 | 0.778 | 0 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| storm_god | seed | 9 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 1.000 | 1.000 | 1 | 默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准） |
| surgery_simulator | seed | 9 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 0.778 | 0.778 | 0 | REVIEW（未来 retrofit 候选 → G16）：操作模拟，近 D2 工具边界 |
| survival_craft | seed | 11 | 0 | 0 | 0 | 4 | Y | expert | 1 | 1 | 1.000 | 1.000 | 1 | REVIEW（未来 retrofit 候选 → G8）：生存建造；与 survival_crafting_base 题材重复 |
| telescope_observatory | seed | 9 | 0 | 0 | 0 | 4 | Y | hard | 3 | 1 | 0.000 | 0.000 | 0 | REVIEW（未来 retrofit 候选 → G15）：观测漫游，近 D2 边界；场景漫游种子 |
| terrain_sculpting | seed | 8 | 0 | 0 | 0 | 4 | Y | hard | 4 | 2 | 1.000 | 1.000 | 2 | REVIEW（未来 retrofit 候选 → G16）：地形沙盒玩具，近 D2 边界 |
| tower_defense | seed | 8 | 0 | 0 | 0 | 2 | Y | hard | 0 | 0 | - | - | 0 | REVIEW（未来 retrofit 候选 → G7）：塔防；与 tower_defense_3d 题材重复，取其一 |
| traffic_sim | seed | 8 | 0 | 0 | 0 | 4 | Y | hard | 4 | 1 | 0.625 | 0.625 | 0 | REVIEW（未来 retrofit 候选 → G16）：交通模拟经营 |
| volcano_geology | seed | 10 | 0 | 0 | 0 | 4 | Y | hard | 1 | 1 | 1.000 | 1.000 | 1 | REVIEW（未来 retrofit 候选 → G15）：地质教育场景，近 D2 边界；场景漫游种子 |

## 角色理由

### deprecated — D1 2D 家族（16）

理由：2D 题；协议教学价值已由 ez_breakout_change 承担，不计入 3D 题库。

ez_bouncing_balls、ez_breakout、ez_color_lab、ez_memory_match、ez_particle_fountain、ez_snake、ez_solar_orbits、ez_tictactoe、md_blackjack、md_flappy_bird、md_fruit_slice、md_maze_runner、md_platformer、md_space_invaders、md_tower_defense、md_whack_mole

### deprecated — D2 非游戏（9，原名单 11 题翻转 2 题后）

理由：非游戏（工具/可视化/玩具），超出游戏 bench 范围。

audio_synthesizer、circuit_design、code_editor、data_viz_dashboard、drag_drop_ui、generative_art、neural_network、network_monitor、particle_fireworks

### deprecated — D3 重复（1）

- dungeon_crawler：change 版 dungeon_crawler_3d 已存在，旧版退役

### retrofit（13）— 按 TASK_TAXONOMY §6 作为 change 题重做素材

- **racing_time_trial**：G2 种子（注意：其历史 1.00 满分不可信——自动驾驶假遥测，官方不予承认）
- **stealth_infiltration**：G9 种子
- **stealth_mission**：G9 种子
- **burj_khalifa**：G15 升级素材
- **colosseum**：G15 升级素材
- **forbidden_city**：G15 升级素材
- **great_wall**：G15 升级素材
- **notre_dame**：G15 升级素材
- **parthenon**：G15 升级素材
- **pyramids_giza**：G15 升级素材
- **sagrada_familia**：G15 升级素材
- **sydney_opera**：G15 升级素材
- **taj_mahal**：G15 升级素材

### seed（其余全部）

默认种子库（TASK_TAXONOMY §6：102 旧题作种子库与难度基准，不直接迁移，判据质量不达 v2 标准）。

## D2 safety valve：翻转与临界披露

规则：D2 名单逐题读 description/criteria，明显是游戏（有胜负/计分）者翻转为 seed。

- **翻转 chemistry_lab → seed**：D2 safety-valve 翻转→seed：有 game over（安全点扣完 3 点）与计分（每次合成评星 + 总评），是带胜负的实验挑战游戏
- **翻转 clock_assembly → seed**：D2 safety-valve 翻转→seed：有显式 win_condition 判据（表走 10 秒不卡即胜）+ 评级 + 备件有限的损伤惩罚，是装配解谜游戏
- 保留 deprecated 的临界题 **circuit_design**：有 8 关谜题 progression + 每关 pass/fail（truth table 全过），偏解谜游戏，但无 lose/score；暂保留 deprecated，上游可复核
- 保留 deprecated 的临界题 **neural_network**：3 数据集难度进阶 + 里程碑反馈，但本质是教育可视化沙盒，无胜负计分

## REVIEW：seed 中的未来 retrofit 候选（21）

| suite | 映射类目 | 备注 |
|---|---|---|
| solar_system | G15 | 教育漫游，近 D2 边界；可作场景漫游种子 |
| telescope_observatory | G15 | 观测漫游，近 D2 边界；场景漫游种子 |
| volcano_geology | G15 | 地质教育场景，近 D2 边界；场景漫游种子 |
| visual_novel | G15 | 叙事互动体验；非典型游戏但有分支/结局 |
| terrain_sculpting | G16 | 地形沙盒玩具，近 D2 边界 |
| traffic_sim | G16 | 交通模拟经营 |
| ecosystem_sim | G16 | 生态模拟沙盒 |
| physics_sandbox | G16 | §G16 种子明确含物理沙盒 |
| surgery_simulator | G16 | 操作模拟，近 D2 工具边界 |
| robot_arm_challenge | G10 | 机械臂操作≈G10 种子“港口吊运”吊臂物理 |
| roller_coaster | G16 | 过山车建造经营（RCT 原型） |
| gta5_city | G15 | 开放城市漫游（或 G4 开阔原野，视任务系统占比） |
| tower_defense | G7 | 塔防；与 tower_defense_3d 题材重复，取其一 |
| tower_defense_3d | G7 | 塔防；与 tower_defense 题材重复，取其一 |
| parkour_runner | G6 | 跑酷；G6 已有 A 档 lane_dodger_3d，作差异化种子 |
| fps_shooter | G1 | 射击；与 fps_arena_3d 题材重复，取其一 |
| survival_craft | G8 | 生存建造；与 survival_crafting_base 题材重复 |
| survival_crafting_base | G8 | 生存建造；与 survival_craft 题材重复 |
| space_flight_sim | G10 | 太空飞行模拟；与 space_docking_3d 题材相邻 |
| underwater_explorer | G15 | 海底漫游；与 deep_reef_3d 题材重复，取其一 |
| zombie_survival | G8 | 丧尸生存（战斗占比高时亦可归 G1） |

## DB 信号观察

- 满分（score ≥ 0.999）completed run 题数：32——boss_rush(1)、colosseum(1)、data_viz_dashboard(1)、drag_drop_ui(1)、flight_simulator(1)、great_wall(1)、particle_fireworks(1)、racing_time_trial(1)、sydney_opera(1)、taj_mahal(1)、zombie_survival(1)、circuit_design(1)、dance_choreography(1)、ez_bouncing_balls(2)、ez_breakout(1)、ez_color_lab(1)、ez_memory_match(1)、ez_particle_fountain(1)、ez_snake(1)、ez_solar_orbits(1)、md_blackjack(1)、md_flappy_bird(2)、md_platformer(1)、md_space_invaders(1)、metroidvania(1)、rhythm_game(1)、roller_coaster(1)、rts_strategy(1)、storm_god(1)、survival_craft(1)、terrain_sculpting(2)、volcano_geology(1)
- racing_time_trial 的历史 1.00 满分官方不可信（自动驾驶假遥测），见 retrofit 行。
- 无 suite.json 被跳过的目录：_shared。
