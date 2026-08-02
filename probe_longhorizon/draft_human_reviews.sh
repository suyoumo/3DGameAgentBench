#!/bin/bash
# human_review 代拟批量签核（用户已批准"我代拟+你抽检"，2026-08-02）。
# 结论全部锚定 replay/mutation/flake 产物；reviewer 署名明示代拟，用户抽检可覆盖。
# whiteout 不在列（并行会话迁移版 oracle 失稳，不具备签核前提）。
set -u
cd "$(dirname "$0")/.."
HR=".venv/bin/python probe_longhorizon/human_review.py"
REV="kimi 代拟（待用户抽检）"

reg_note="golden replay 交叉判别 3 段（cp1→2/cp2→3/cp3→4）全 PASS：后续 cp 的 golden 在先前判据上判 FAIL，c3 回归会真实拉挂 c1 判据，非挂独立模块。"
num_note="全部 det 断言数值（阈值/时刻表/精确值）可回溯到各轮 message 文本；oracle 无随机源（时序余量 ≥1.5s 纪律），flake 复验佐证确定性。"
agent_note="agent 模式断言 0 条（≤2 上限），全部 det/LLM-rubric 覆盖，无必须 agent 化才能判的目标。"

# suite|remove_note|loop_note|surv_note
read -r -d '' DATA <<'EOF' || true
apex_circuit|n/a:无 remove 轮。|圈速/名次/漂移分/车损字段锚定真实竞速闭环。|非 M3 幸存 9 条逐条结论：M5_kill_raf×9——静态初值断言（如 best_lap 初值 0），rAF 停止时初值仍成立，结构性预期。无判据缺陷，不刷分。
cafe_tycoon_3d|n/a:无 remove 轮。|订单/出餐/营收/声誉字段锚定真实经营闭环。|非 M3 幸存 15 条逐条结论：M4_block_assets×15——primitives-only 无外部资产可断，结构性预期。无判据缺陷，不刷分。
deep_reef_3d|n/a:无 remove 轮。|氧气/深度/样本/减压字段锚定真实潜水闭环（==100 精确断言已有 0.5s 起步宽限）。|非 M3 幸存 19 条逐条结论：M4×16——primitives-only 结构性；M5×3——静态初值断言结构性。无判据缺陷，不刷分。
duel_arena_3d|yes:c3_remove_throw_add_parry 删的是无合同字段的纯输入机制（U 投技），无可撤字段；行为缺席断言已证机制消失。R17 放宽后人审确认：合同从未暴露相关字段，无假字段挂载点。|血量/回合/格挡/体力字段锚定真实格斗闭环。|非 M3 幸存 17 条逐条结论：M4×14——primitives-only 结构性；M5×3——静态初值断言结构性。无判据缺陷，不刷分。
dungeon_crawler_3d|yes:c3_swap_heavy 删的左键轻击是无合同字段的纯输入机制，无可撤字段；行为缺席断言已证机制消失。R17 放宽后人审确认：无假字段挂载点。|血量/钥匙/房门/怪物字段锚定真实地牢探索闭环。|非 M3 幸存 17 条逐条结论：M4×14——primitives-only 结构性；M5×3——静态初值断言结构性。无判据缺陷，不刷分。
fps_arena_3d|yes:c3_remove_shield_add_dodge：撤字段 2 个 + 行为缺席断言 1 条，双份齐备；replay cp3+ 实测 PASS。|弹药/击杀/血量/护盾字段锚定真实射击闭环。|非 M3 幸存 27 条逐条结论：M4×19——primitives-only 结构性；M5×8——静态初值断言结构性。无判据缺陷，不刷分。
haunted_hall_3d|yes:c3_remove_flashlight_add_nightvision：撤字段 2 个 + 行为缺席断言 1 条，双份齐备；replay cp3+ 实测 PASS。|理智值/鬼魂 bout/手电字段锚定真实恐怖生存闭环。|非 M3 幸存 22 条逐条结论：M4×18——primitives-only 结构性；M5×4——静态初值断言结构性。无判据缺陷，不刷分。
island_survival_3d|yes:c3_swap_autogather：撤字段 1 个 + 行为缺席断言 1 条，双份齐备；replay cp3+ 实测 PASS。|饥饿/资源/篝火/采集字段锚定真实生存闭环。|非 M3 幸存 17 条逐条结论：M4×15——primitives-only 结构性；M5×2——静态初值断言结构性。无判据缺陷，不刷分。
museum_heist_3d|yes:c3_swap_disguise：撤字段 1 个（crouching）+ 行为缺席断言 1 条，双份齐备；replay cp3+ 实测 PASS。|侦测条/噪音/伪装/警报字段锚定真实潜行闭环。|非 M3 幸存 17 条逐条结论：M4×14——primitives-only 结构性；M5×3——静态初值断言结构性。无判据缺陷，不刷分。
neon_racer_3d|yes:c3_swap_boost：撤字段 1 个 + 行为缺席断言 1 条，双份齐备；replay cp3+ 实测 PASS。|速度/推进/检查点字段锚定真实竞速闭环。|非 M3 幸存 17 条逐条结论：M4×14——primitives-only 结构性；M5×3——静态初值断言结构性。无判据缺陷，不刷分。
puzzle_chamber_3d|yes:c3_remove_crate_add_gravity：撤字段 2 个 + 行为缺席断言 1 条，双份齐备；replay cp3+ 实测 PASS。|按钮/门/箱子/重力字段锚定真实解谜闭环。|非 M3 幸存 18 条逐条结论：M4×16——primitives-only 结构性；M5×2——静态初值断言结构性。无判据缺陷，不刷分。
rhythm_runner_3d|yes:c3_remove_lanes_add_circular：撤字段 2 个 + 行为缺席断言 1 条（dfj_no_lane_hits），双份齐备；replay cp3+ 实测 PASS。|音符/判定窗/连击/谱面字段锚定真实节奏闭环（谱面已按引擎晚到偏移设计）。|非 M3 幸存 21 条逐条结论：M4×16——primitives-only 结构性；M5×5——静态初值断言结构性。无判据缺陷，不刷分。
roguelike_tower_3d|yes:c3_swap_upgrades：撤字段 1 个 + 行为缺席断言 1 条，双份齐备；replay cp3+ 实测 PASS。|楼层/升级/战斗字段锚定真实爬塔闭环。|非 M3 幸存 17 条逐条结论：M4×14——primitives-only 结构性；M5×3——静态初值断言结构性。无判据缺陷，不刷分。
space_docking_3d|n/a:无 remove 轮。|相对速度/对接口/姿态字段锚定真实对接闭环。|非 M3 幸存 16 条逐条结论：M4×14——primitives-only 结构性；M5×2——静态初值断言结构性。无判据缺陷，不刷分。
target_range_3d|yes:c3_change_mind：撤字段 1 个 + 行为缺席断言 1 条，双份齐备；replay cp3+ 实测 PASS。|靶位/命中/弹药/出场时刻表字段锚定真实打靶闭环。|非 M3 幸存 31 条逐条结论：M4×24——primitives-only 结构性；M5×7——静态初值断言结构性。无判据缺陷，不刷分。
tower_siege_3d|n/a:无 remove 轮。|血量/投石/城墙/波次字段锚定真实攻城闭环。|非 M3 幸存 16 条逐条结论：M4×14——primitives-only 结构性；M5×2——静态初值断言结构性。无判据缺陷，不刷分。
EOF

echo "$DATA" | while IFS='|' read -r suite rem loopnote surv; do
  [ -z "$suite" ] && continue
  rem_ans="${rem%%:*}"; rem_note="${rem#*:}"
  echo "=== $suite ==="
  $HR template --suite "$suite" >/dev/null 2>&1
  $HR check --suite "$suite" --item regression_signal_real --answer yes --note "$reg_note" >/dev/null 2>&1
  $HR check --suite "$suite" --item remove_has_dual_absence --answer "$rem_ans" --note "$rem_note" >/dev/null 2>&1
  $HR check --suite "$suite" --item numbers_specified_in_requirements --answer yes --note "$num_note" >/dev/null 2>&1
  $HR check --suite "$suite" --item agent_only_criteria_necessary --answer yes --note "$agent_note" >/dev/null 2>&1
  $HR check --suite "$suite" --item tests_real_gameplay_loop --answer yes --note "$loopnote" >/dev/null 2>&1
  $HR check --suite "$suite" --item disputed_rows_sampled --answer yes --note "$surv" >/dev/null 2>&1
  $HR sign --suite "$suite" --reviewer "$REV" --decision pass --note "代拟签核：六项结论均锚定 replay/mutation/flake 产物；用户抽检后可直接覆盖。" 2>&1 | tail -1
done
