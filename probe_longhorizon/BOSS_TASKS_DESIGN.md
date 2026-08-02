# BOSS 题设计（9–12 轮）— 三案 retrofit 方案

> 2026-08-02 凌晨初稿。方向用户已批（赛车/潜行/地标 retrofit）。
> 本文只是设计，落地排产见 §5；任何一案开工前都要先过本文末尾的"开工检查单"。

## 0. 硬约束（taxonomy v1.2 §3/§4 + 造题指南 §checklist）

- 9–12 轮 changes + golden + **det 判据 ≥70%**；L3/L4 剖面 + **≥4 系统交织**。
- 每 3–4 轮一个小节主题（系统簇）；**撤回/修改轮全程间隔分布，不许堆在末尾**。
- **难度预算**（难度 ≈ 轮数 × 单轮触及系统数 × 变更狠度）按 1.5 倍狠度加权审阅；
  trajectory 目标 0.15–0.7（boss 下限放宽），**0 分与满分同判失败**。
- 准入走完整五门：lint（含 R17 remove 轮"撤回字段 + 行为缺席"双份证据）、
  golden replay（含交叉判别）、mutation（M3 100%）、flake（3 轮 0 抖动）、human_review。
- 时序纪律：setup 每步 ~0.1s 累积开销，时序断言余量 ≥1.5s；==精确值断言要有起步宽限。

## 1. 赛车 boss：apex_circuit（4 → 11 轮）

**现状**（并行会话迁移版，4 轮，replay PASS，mutation 待重跑）：
c1 赛道/7 对手/五灯起跑/计时/名次/血量；c2 漂移经济（live/bank/combo/active）；
c3 modify 起跑与漂移；c4 best_lap。已有 6 个系统，交织度高，最适合扩展。

**扩展弧 c5–c11（三簇，撤回轮在簇 3 开头不堆尾）**：

| 轮 | type | 内容 | 触及系统 |
|---|---|---|---|
| c5 | add | 轮胎磨损：抓地力随里程衰减，过弯极速随之下滑；暴露 tire_wear/grip_factor | 车物理×计时 |
| c6 | add | 进站：P 键进站 3s 换新胎，进站区线框判定，pit_stops 计数 | 磨损×赛道 |
| c7 | modify | 安全车：任一对手撞毁触发，全场限速排队 2 圈，差距压缩；safety_car 状态机 | 对手×名次×c1 规则 |
| c8 | **remove** | **撤漂移计分**（drift_live/bank/combo 字段撤回 + 行为断言：高速转向按住 Space 不再涨分）→ 换干净圈奖励（无碰撞完圈 +bonus） | 漂移经济→干净圈 |
| c9 | add | 雨战：全场摩擦系数降 15%，雨胎进站价值反转；weather 字段 | 轮胎×进站×物理 |
| c10 | modify | 起跑狠化：五灯灭灯加 0.5–1.5s 固定延迟表，抢跑罚时 5s；jump_start_penalty | 起跑×计时 |
| c11 | add | 锦标赛：三回合积分制（名次→积分映射表写进需求文本），总冠军判定；series_points/champion | 名次×结算 |

- 难度预算：11 轮 × 均 ~2.3 系统 × 狠度（2 remove/modify 狠轮 1.5x）≈ 标准 4 轮题的 3 倍，
  1.5x 审阅下建议**砍掉 c10**（起跑已改过两次，边际难度低）→ 10 轮落回预算内。
- 预期 trajectory 0.2–0.5。R17 友好：c8 撤的全是合同字段，双份缺席证据可直接写。
- 前置：等并行会话迁移版五门跑完（本次重验链已含 apex）。

## 2. 潜行 boss：museum_heist_3d（4 → 10 轮）

**现状**（P0 手写版，replay+M3 双绿；老实验数据 0.10——已偏难，扩展要盯预算上限）：
c1 巡逻保安/视野锥/侦测条；c2 噪音引警；c3 remove 蹲伏→伪装制服；c4 警报+30s 逃脱倒计时。

**扩展弧 c5–c10（三簇）**：

| 轮 | type | 内容 | 触及系统 |
|---|---|---|---|
| c5 | add | 摄像头：固定视角与视野锥并联累积侦测；E 键黑入瘫痪 10s；camera_alert/hacked_until | 侦测×交互 |
| c6 | add | 激光网格：穿越即触发警报，慢走（不按 Shift）可通过；laser_grid_active | 噪音×警报 |
| c7 | **remove** | **伪装被识破**：撤伪装系统（字段撤回+行为缺席：穿制服不再免盘查）→ 换 EMP 道具（一次性瘫痪全部摄像头 15s） | 伪装→EMP |
| c8 | modify | 警报升级：包抄改为分区封锁，逃脱门随时间逐个关闭；exits_open 列表 | 警报×逃脱 |
| c9 | add | 战利品：三件展品（价值/重量表写进需求），重量拖慢移速，可取舍；carrying/loot_value | 移动×经济 |
| c10 | add | 撤离结算：按带出展品价值评分，被抓获清零；score/escaped | 战利品×终局 |

- 难度预算：老数据 0.10 已贴近下限。c9 重量取舍+c8 封锁叠加后可能跌破 0.15，
  **建议 c9/c10 合并为一轮**（9 轮收官）或给逃脱窗口 +10s 对冲。
- R17 风险：已排除——c3 引入伪装时暴露了合同字段 `disguised`，c7 remove 可照
  lane/rhythm 范式写双份缺席证据（撤 `disguised` + 行为断言：穿制服后侦测条照常累积）。

## 3. 地标 boss：burj_khalifa（0 → 9 轮，全新设计）

**现状**：retrofit 场景题（塔体/电梯/观景台/天气/剖面/施工/无人机/喷泉 8 条体验判据），
无游戏闭环、无 changes。boss 化=改造成**垂直城市运营+探索**游戏。9 轮四簇：

| 轮 | type | 内容 | 触及系统 |
|---|---|---|---|
| c1 | build | 塔体+大堂+两部电梯：A/D 选层、E 召唤，电梯状态机 idle/moving/arrived；暴露 current_floor/elevator_states | 电梯×塔体 |
| c2 | add | 游客流量：观景台容量上限、排队长度、满意度评分；visitor_count/queue_len/satisfaction | 游客×观景台 |
| c3 | add | 天气：大风预警→观景台强制关闭、游客疏散；weather_phase/deck_open | 天气×游客 |
| c4 | modify | 电梯危机：一部故障检修 60s，单梯运力挤兑，满意度惩罚加倍 | 电梯×游客 |
| c5 | add | 喷泉秀编排：定时演出，按需求文本给的 4 喷嘴序列表触发，错序扣分；fountain_step/show_score | 喷泉×时序 |
| c6 | add | 擦窗无人机：电量管理+充电桩位置+外立面清洁度指标；drone_battery/facade_clean | 无人机×资源 |
| c7 | **remove** | **疫情闭馆**：撤游客系统（visitor/queue/satisfaction 字段+行为缺席：观景台不再进人）→ 换巡检模式：无人机对 12 个设备点打卡；inspection_done 计数 | 游客→巡检 |
| c8 | add | 夜间施工：塔吊吊运建材到指定楼层平台，吊运轨迹碰塔体即失败；crane_load/delivered | 施工×物理 |
| c9 | add | 总结算：清洁度+巡检完成率+吊运成功数加权出运营评分；operation_score | 全系统收束 |

- 系统全状态机，det 友好（预期 det ≥80%）。预期 trajectory 0.3–0.6。
- **引擎岔路（开工前必须先定）**：burj 现用 `/assets/_shared/arena-boot.js`，
  而 17 道手写题全是 vendored three r185 单文件。沿用 arena-boot 则判据/回放引擎
  要验证对该栈的支持；迁出则失去现成场景。**建议沿用**，先跑一道 5 轮 pilot 验证。
- 地标题判据数最多（9 轮 × ~6 判据 ≈ 50+），注意判据数不是难度，别靠堆判据凑数。

## 4. operation_nightfall（潜行射击）：本版不设计

并行会话在制品（src 有未提交改动，migration 进行中）。现 4 轮
（战斗/补给经济/缩圈/决赛圈狠化）结构完整。若将来 boss 化，扩展方向：空投事件、
载具、段位积分、remove 轮（撤小地图/撤治疗读条）。**等其收官再议，不重复设计。**

## 5. 排产建议与开工检查单

顺序：**③ burj（全新、无领地冲突、det 友好）→ ① apex（等并行会话五门收官）→
② museum（预算最险，最后做）**。

每案开工前：
- [ ] 用户拍板该案（尤其 burj 的引擎岔路、museum 的 9 vs 10 轮）
- [ ] 逐轮 suite.json（message 里每个数值都可从需求文本得知——判据不许发明数字）
- [ ] golden 逐 cp 手写（4 份 oracle 文件/cp），每步时序余量 ≥1.5s
- [ ] task_admission 0E0W → replay（含交叉判别）→ mutation M3 100% →
      flake 3 轮 → human_review 签核 → 冒烟锚定（boss 题 gen-timeout 3600s 默认
      可能不够，冒烟前先评估调到 5400–7200s）
