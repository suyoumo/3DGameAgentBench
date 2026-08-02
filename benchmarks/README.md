# benchmarks/ 题库目录说明（题体系注册表）

> 本目录下的 suite 分属**两代题体系**，另有迁移手工游戏与标杆特例。看目录时先读本文件。
> 程序判定规则（与 `probe_longhorizon/change_spec.py::is_change_suite` 一致）：
> **suite.json 的 prompt entry 含 `changes` 字段 = change 协议题；否则为 legacy 旧题。**
> 生成时间：2026-08-01（P0 验证收尾期实测定档；状态以 task_admission / golden_replay / mutation_gate 实时结果为准）。

## 一、CHANGE —— change 协议新题（17 道，现行标准，新题一律走这套）

标准：`probe_longhorizon/TASK_STANDARD.md` v2 + `probe_longhorizon/CHANGE_PROTOCOL.md`。
准入链（A-合格）：`task_admission` 0E 0W → `golden_replay` 100% PASS（含交叉判别）→ `mutation_gate` M3 100% kill → `flake_check` 无翻转。

**2026-08-01 现状**：17 道的 golden **全部为手写真 oracle 实现**（每题 cp1..cp4 四份，主代理逐题手写，
占位桩时代已结束）。过程中累计修复 **32 处判据缺陷 + 2 条 hint**（方向敏感→delta_gt、
满值基线 increases→final 阈值、松手后采样 final→max_during、retired 漏补、setup 在后续
checkpoint 键位已死等"不可满足/冤判"类），详见 `HANDOFF-p0-20260801.md` §三台账。

| suite | tier | 验证状态（2026-08-01） |
|---|---|---|
| `lane_dodger_3d` | hard | ✅ replay PASS + M3 100% + flake STABLE(0) |
| `dungeon_crawler_3d` | hard | ✅ replay PASS + M3 100% |
| `neon_racer_3d` | hard | ✅ replay PASS + M3 100% |
| `target_range_3d` | hard | ✅ replay PASS + M3 100%（准入 R13 W×1 待人审） |
| `tower_siege_3d` | hard | ✅ replay PASS + M3 100% |
| `fps_arena_3d` | hard | ✅ replay PASS + M3 100% |
| `duel_arena_3d` | hard | ✅ replay PASS + M3 100% |
| `puzzle_chamber_3d` | hard | ✅ replay PASS + M3 100% |
| `rhythm_runner_3d` | hard | ✅ replay PASS + M3 100% |
| `haunted_hall_3d` | hard | ✅ replay PASS + M3 100% |
| `museum_heist_3d` | hard | ✅ replay PASS + M3 100% |
| `island_survival_3d` | hard | ✅ replay PASS + M3 100% |
| `space_docking_3d` | hard | ✅ replay PASS + M3 100% |
| `deep_reef_3d` | hard | ✅ replay PASS + M3 100% |
| `roguelike_tower_3d` | hard | ✅ replay PASS + M3 100% |
| `cafe_tycoon_3d` | hard | ✅ replay PASS + M3 100% |
| `ez_breakout_change` | medium | replay PASS（protocol_sample，不计 116）；准入 R14 W×2 待人审 |

历史备注：此前 14 道的 golden 是 42B/454B 占位桩（R11 拦为 C-需修），曾以
golden_validated=false 放行跑过真实模型实验——实验数据仅作下限参考，不入榜。

## 二、MIGRATED —— 手工游戏迁移 change 题（4 道，另一会话迁移）

| suite | 来源 | 角色（taxonomy.role） |
|---|---|---|
| `apex_circuit` | `games/apex-circuit/` F1 式计时赛 | `migrated-change-suite`（G2/L3；角色枚举待与 taxonomy 统一）。**2026-08-01 三关全过**：task_admission 0E 0W → golden_replay cp1–cp4 全 PASS + 交叉判别 3/3 → mutation_gate M3 100%（16/16）。按定档规则达 A-合格；入榜前建议补 S5 实跑 + flake_check |
| `los_santos_drive` | `games/losantos/` 开放城市驾驶 | `migrated-change-suite`（G2/L4，5 轮含 modify+remove 双回改）。**2026-08-02 admitted_longhorizon**（suite_admission 五门全过：lint / replay 69 断言+判别 4/4 / flake STABLE / mutation M3 100% / human_review 代拟签核）。**S5 实跑已完成**（qwencli+qwen3.7-plus）：trajectory 0.68 / final 0.84 / STALLED，15 条 FAIL 全审计 0 冤判——难度分层实测成立（同模型 Apex 0.875） |
| `operation_nightfall` | `games/nightfall/` 大逃杀射击 | `migrated-change-suite`（G1/L3）。**2026-08-02 三关全过**：task_admission 0E 0W → golden_replay cp1–cp4 全 PASS（47 条 det 断言）+ 交叉判别 3/3 → mutation_gate M3 100%（14/14）。按定档规则达 A-合格；入榜前建议补 S5 实跑 + flake_check |
| `whiteout_summit` | 雪山主题（G15/L4） | `task` |

这四道是 `games/` 手工高质量游戏的 benchmark 化产物（自包含结构：suite.json + reference/ +
src/ + tools/ + golden/）。是否计入 116 题目标、角色枚举如何归一，**待用户拍板**。
原作目录保留在 `games/` 作不可变备份源。

## 三、EXEMPLAR —— 契约标杆（1 道）

| suite | 说明 |
|---|---|
| `aether_sanctum` | 归墟圣殿。唯一带 oracle 参考实现（`reference/`）+ 构建/验证工具链（`tools/`）+ golden cp8（269KB 真实现）+ README 的 suite。属 legacy milestone 体系（8 里程碑），不计入 change 题 116 目标；角色是"契约标杆 + 上限参照"，不是批量模板。 |

## 四、LEGACY —— 旧题（102 道，退役为种子库，不再按 v2 标准验收）

判据质量不达 TASK_STANDARD v2（存在性断言、LLM 目检占比高、自动标注里程碑无真回归信号）。
分级处置见 `benchmarks/LEGACY_TRIAGE.md`：**seed 63 ｜ retrofit 13 ｜ deprecated 26**。

- **`_legacy_unstructured/`（56 道）**：连判据结构都没有的旧题（711 条判据无 assertions、
  纯 LLM 目检；102 道中仅 16 道有任何确定性断言），已整体迁入此目录隔离。
- **顶层遗留 46 道**：有一定判据结构但质量不达标的 seed/retrofit 素材，留作种子库与难度基准；
  其中设定好的（赛车/潜行/地标漫游）按 change 协议重做后重新入库。
- **deprecated 26 道**（16 道 2D + 9 道非游戏 + 1 道重复）：已从所有排行榜剔除（处置在
  DB 与 LEGACY_TRIAGE，目录未必移动）。
- 3 个空壳目录（orbital_docking_sim / parkour_challenge_3d / submarine_explorer）已删除。

榜单处置：legacy 与 change 题分表，避免不可比分数混排。

## 五、`_shared/` —— 基础设施（不是题）

vendored three.js r185（含完整 jsm addons + Draco）、`arena-boot.js`、`arena-engine.js` 官方基础库、2D 引擎、5 个共享 GLB。所有新题强制使用这套本地栈。

---
*相关文档：题目准入标准 → `probe_longhorizon/TASK_STANDARD.md`；change 协议格式 → `probe_longhorizon/CHANGE_PROTOCOL.md`；类目与 116 题目标 → `probe_longhorizon/TASK_TAXONOMY.md`；legacy 分级 → `LEGACY_TRIAGE.md`；P0 交接 → `../HANDOFF-p0-20260801.md`。*
