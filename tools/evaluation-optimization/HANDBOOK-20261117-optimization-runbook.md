# HardBench37 评估系统优化手册：思路 · 操作 · 续接

- 写作时间：2026-11-17 22:00 JST（P6 全部合入 main，PR #116）
- 读者：接手审核/继续优化这套评估系统的任何 agent 或人。本文自包含，读完即可开工，不需要翻历史会话。
- 工作根目录：`/Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111`
- 远端仓库：`https://github.com/suyoumo/3DGameAgentBench`，全部优化件在 `tools/evaluation-optimization/` 下
- 配套文档：设计证据 [HardBench37-评估系统质量审核证据与优化方案-20261116.md]、进度状态 [HardBench37-评估系统优化进度-20261117.md]

---

## 一、这套评估系统是什么（30 秒版）

对 3D 网页游戏 agent 任务（37 题 / 503 个父级评分项）做终局评估。每个父项走：

```
候选生成(builder) → 独立评审(review) → 实机取证(capture) → 双判独立判票×2(judge)
→ 宿主校验(host validation) → 去重审计(verify dedup) → 终态(COMPLETED/…)
```

三条不可破的原则，所有优化都不许碰：

1. **身份链**：frozen batch/manifest/receipts 字节级冻结。续接老批次必须逐字节一致（v89 先例），新起批次必须 fresh（不许导入旧回执）。P0-A 身份 XOR。
2. **双判独立**：每个父项两个独立 judge 调用；行为类原子（state/event/video/audio/hud/console）的代码包 PASS 一律拒绝，必须实机取证。
3. **冻结件不可改**：`actor-evidence-v61`（基座 actor）、`actor-merged-v1` 与 `actor-pe-v1`（指纹已发布的派生 actor）、正典 `goal-progress.json`。对这些的任何修改只能以 patch 交付（见 P6-5 先例）。

关键口径数字：975 双判 pair / 95.90% 一致率；表观失败率 62.7%，归因分解后**真失败仅 22.7%**（63.7% 是管线缺口，P5-D 归因账本）；终态 468/503。

## 二、优化思路总论（为什么是现在这个形状）

优化的驱动力不是拍脑袋，是**八轮匿名审核 + 实测浪费证据**，每轮产出分级发现，再映射成 P0-P7 优化项。完整因果链：

| 证据（实测） | 审核 | 优化项 | 交付 |
|---|---|---|---|
| 首审拒率 70%，克隆 launcher 缺陷率 ~25% 同类复发 | v2/v3 | P0-A hardened 模板、P0-B 静态预筛 | #109：首审拒率 70%→23% |
| 模型侧引用方差浪费判票；429/1302/1308 未建模 | v2 | P1-A prompt 证据类强制清单、P1-B 自适应限流 | #109 |
| 50 题×5 人×5 模型 judge 配置无法横向核验 | 用户指定 | P2-C 六查核验 | #109 |
| 用户指定新批次泛化为验收标准（30-50 新题低成本高质量） | v4b | P3 级联取证/builder 合同/intake 门禁 | #110 |
| 判票 CPU 成为批处理瓶颈 | v4a | B1+B2 批增量 verify + 物料两级缓存 | #111：4.6× |
| build 失败率 76%（90% 即时 DNS、8% 600s 超时） | E 节 | build guard 三层防御（DNS 预检/预算/上限） | #112 |
| actor 四处分叉无法合成、FAIL 无法归因、14 步无编排 | v4b S1/S2、Agent C | P5-A 合并 actor、P5-D 归因账本、P5-B 编排器 | #114/#115 |
| v7 终审 7.5/10：审计 4,108 行硬编码是新批终报**硬阻断** | v7/v8a/v8b | P6 全批（见下） | #116 |

P6 批内容（刚合入，PR #116）：

- **P6-1+P6-6**：`audit_goal_progress_v2.py` 用外部 layer-plan 驱动发现，替代 4,108 行/145 对硬编码批次映射（142 对可纯 `frozen-batch.json` 的 manifest_sha256 内容寻址解析）。新批次零登记自动走 continuation 全量校验，坏批次进 deferred 不断链。收口附录（main-ruling.json，111+3 项）自动加载为 `closure_main_ruling` 字段（含 sha256 校验）。
- **P6-2**：prescreener 的 `SKIPPED_NONVERIFIABLE` 曾被 gate 当 PASS 静默放行（假阴性通道）→ 现 `SKIP_ESCALATED_TO_HUMAN` + needs_human_adjudication，FAIL 仍占主导。
- **P6-3**：DNS 探针 TTL 30s < build 中位间隔 178s，命中率≈0% → TTL=`max(30s, 2×上次成功build时长)` 随窗口状态落盘；缓存作废仅在 `is_dns_failure()`（沿异常链判 DNS 签名）为真时触发。
- **P6-5**：P1-A 对 video/audio 原子给出 host 从不收的 mandatory 引用指令（实测 42：video 31 + audio 11（r10 修正：v8b 口径 71+24 为两份重叠 spec 视图双重计数；对 1618 真实原子实测为 video 31 + audio 11 = 42，r10-fix-efficacy exp4）） → 两类从 common 与每条 alternative 路线排除；video 义务改由 ≥2 张时间戳 image 引用判定（与门禁 atomic_scene.py:1063 对齐）。actor-pe-v1 已冻结，按 patch 交付。
- **附加（v8a 语义冲突）**：`evidence_any_of` 在判分侧是「common AND + 任选一条完整路线」，冻结基座 `action_timing.py` 却用全路线并集授权时序证据——state/event 分属两路线时并集放行但任何单路线不完整。基座字节不动（指纹链不作废），intake gate 新增 `timing_route_split` 形状检查入场拦截，分歧记入 cascade DESIGN-NOTES.md D9。

**设计取向的自我评价**（第七轮匿名终审原话）：整体值得做——最高价值件全部锚定实测浪费且可复现；轻度过度工程存在于 video-policy、预筛 C3 先例过拟合、三套重叠窗口状态机。剩余缺口是**执行**而非设计：一波生产验证、两件准确性护栏。

## 三、优化件全录（16 个 optimization-* 目录）

```
tools/evaluation-optimization/
├── OPTIMIZATION-DESIGN.md / README.md          # 总设计 + 索引
├── optimization-launcher-baseline-v1/          # P0-A 加固 launcher 模板（8 组件+6 缺陷负复现）
├── optimization-candidate-prescreener-v1/      # P0-B 六查静态预筛（C1-C6）
├── optimization-prompt-evidence-v1/            # P1-A 判票 prompt 证据类强制（actor-pe-v1+patch）
├── optimization-adaptive-throttle-v1/          # P1-B 错误分类器+可缩信号量+FIFO
├── optimization-config-verifier-v1/            # P2-C 六查跨 runner judge 配置核验
├── optimization-cascade-evidence-v1/           # P3-5 代码包先行级联（分类/构造/门禁/路由）
├── optimization-builder-contract-v1/           # P3-1 builder prompt 合同+预筛门禁（P6-2 已修）
├── optimization-intake-gate-v1/                # P3-2 任务入场可行性（P6 加 timing_route_split）
├── optimization-verify-dedup-v1/               # B1+B2 批增量 verify+物料缓存（4.6×）
├── optimization-build-guard-v1/                # DNS 预检+预算三档+上限（P6-3 已修 TTL）
├── optimization-v3-fixes-v1/                   # C 节缺陷修复审计链
├── optimization-actor-merge-v1/                # P5-A 合并生产 actor（apply_patches.py 派生）
├── optimization-attribution-ledger-v1/         # P5-D FAIL 归因（game_behavior_absent vs pipeline_gap）
├── optimization-batch-orchestrator-v1/         # P5-B 14 步编排（12 步全自动，断点续跑）
├── optimization-audit-generalize-v1/           # P6-1 审计泛化 v2（兼容性 PASS）
└── optimization-p6-fixes-v1/                   # P6-3/P6-5 patch + 22 项新测试
```

历史审核目录 `diagnostic-anonymous-*`（8 轮）与 `diagnostic-batch-terminal-adjudication-20261116/`（收口裁决）在工作根目录下，不在远端。

## 四、怎么跑（全部命令已在本机验证过）

统一解释器：系统 python3 无 pytest，用冻结基座 venv（只读）：
```
PY=/Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111/actor-evidence-v61/.venv/bin/python
```

### 4.1 离线验证全套（改任何代码后跑）

```bash
cd /Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111

# ① P6 批修复（DNS TTL + video/audio patch，89 项含零回归 + dns self-check）
python3 -I optimization-p6-fixes-v1/run_p6_fixes_tests.py

# ② 审计泛化 v2（14 项；全量数据跑约 90s）
$PY -I -m pytest optimization-audit-generalize-v1/ -q

# ③ 审计 v1/v2 兼容性（对 37 题全量正典比对，VERDICT 应为 PASS）
$PY -I optimization-audit-generalize-v1/run_compat_check.py

# ④ 预筛门禁（20 项，含 P6-2 SKIP 升级回归）
$PY -I -m pytest optimization-builder-contract-v1/test_prescreen_gate.py -q

# ⑤ intake 门禁（30 项，含 timing_route_split 回归）
$PY -I -m pytest optimization-intake-gate-v1/test_intake_check.py -q

# ⑥ P0-B 预筛器本体（16 案例套件）
$PY -I optimization-candidate-prescreener-v1/test_prescreen.py

# ⑦ 编排器（P5-B）
$PY -I -m pytest optimization-batch-orchestrator-v1/test_batch_orchestrator.py -q

# ⑧ build guard 全套（dns_preflight --self-check 含 adaptive ttl 新步）
$PY -I -m pytest optimization-build-guard-v1/ -q
```

### 4.2 审计（新批次/续批终报）

```bash
# v2 在工作根目录下运行（plan 是组件内固定文件，无需参数；零登记批次自动发现）：
$PY -I optimization-audit-generalize-v1/audit_goal_progress_v2.py            # 全量跑
$PY -I optimization-audit-generalize-v1/audit_goal_progress_v2.py --prepare-only  # 只准备不落盘
# 产出 goal-progress.json；新发现未登记目录进 discovered_unregistered_batches 节（防御模式不断链）
# 收口裁决自动并入 closure_main_ruling 字段（main-ruling.json sha256 校验）
```

### 4.3 编排器 14 步（新批次主入口）

```bash
# 全链演练（零 API 零凭据，离线工具真跑，--auto-accept 贯通 09-14）：
python3 -I optimization-batch-orchestrator-v1/batch_orchestrator.py \
    --spec-dir <specs> --game-dir <games> --candidates-dir <cands> \
    --output-dir batch-out --judge-config judge-config.json --dry-run --auto-accept

# 真跑三段式：
# 2a) 前段 01-07（离线/预检）→ 停在 08 AWAITING_MAIN，notifications/ 有签收指引
# 2b) MAIN 审查后写 main-acceptance.json (accepted=true)，然后 --resume --profile <profile.json>
# 2c) 步骤 09 真跑：唯一需 JUDGE_API_KEY 的环节，由 MAIN 注入环境变量
# 断点续跑 / 根因修复后重置：
python3 -I optimization-batch-orchestrator-v1/batch_orchestrator.py --output-dir batch-out --resume
python3 -I ... --output-dir batch-out --resume --force-rerun 03_prescreen
```

退出码：0 受控停止；2 步骤失败暂停（**从不自动重试**）；3 用法/身份错配。

### 4.4 单件 CLI（常用的）

```bash
# 预筛门禁单跑（exit 0/1/2 = 放行/阻断/错误）：
$PY -I optimization-builder-contract-v1/prescreen_gate.py <候选目录 output-*/T0XX/CN#N>

# DNS 预检自检：
$PY -I optimization-build-guard-v1/dns_preflight.py --self-check

# 跨 runner judge 配置核验：
$PY -I optimization-config-verifier-v1/verify_configs.py --help
```

### 4.5 合入 main（git clone 在本机不通，用 Contents API）

```bash
gh api -X POST repos/suyoumo/3DGameAgentBench/git/refs -f ref=refs/heads/<branch> -f sha=<main HEAD>
# 新文件：gh api -X PUT repos/.../contents/tools/evaluation-optimization/<path> -f message=... -f content=<b64> -f branch=<branch>
# 更新已有文件：需先 GET 该文件 blob sha，PUT 时带 sha
# 大文件（>~500KB）：-f content 会超 argv 上限，改写 JSON 临时文件用 --input
gh pr create ... && gh pr merge <n> --repo suyoumo/3DGameAgentBench --merge
```

## 五、怎么继续（续接协议）

### 5.1 下一步最高优先：P6-4 生产验证波（唯一待用户批费用的项）

- **目的**：闭合 v7 终审认定的「零生产暴露」缺口——18+ 件优化至今只有离线演练与回溯验证，没有真 API 全链跑过。
- **范围建议**：10-20 父项（静态原子 ≥5 / 行为原子 ≥5 / 曾 DNS 失败 ≥2 / WARN 前例 ≥2）。
- **预算**：10 父项 ≈ $15-25；20 父项 ≈ $30-50（MiniMax/GLM 各 10 并发，P5-B 编排器实测单价外推）。
- **操作**：按 4.3 三段式跑；判据=14 步全部 COMPLETED、终态入审计 v2 无 deferred 错误、双判一致率不低于历史 95.9% 的置信区间。
- **等待用户批准后才能开跑**（需要真 JUDGE_API_KEY 费用）。

### 5.2 P7 准确性护栏（已识别未启动）

- **judge 漂移检测**：同一冻结材料隔期重判，PASS 率漂移超阈值告警（锚点=已有 975 pair）。
- **PASS 侧审计抽样**：v8b 证明双 PASS 抽样 3/3 正确，制度化成固定比例（建议 5-10%）抽样复核。
- host validation 的 9 条假阳性/8 条假阴性路径（v8b 代码级已定位）——修前必须先做漂移基线，否则无法区分真改善与噪声。

### 5.3 新批次从零 runbook（30-50 新题到来时）

1. 规格入 `--spec-dir`（detailed_rubrics 结构）；游戏源按 `T###/source/index.html` 布局。
2. 跑 4.3 的 2a 前段：intake 门禁会给出逐原子可行性全景（NEEDS_REMEDIATION 的先补通道再入批，参考 channel-catalog）。
3. 审计 v2 零登记直接可用（P6-1 交付）——终报不再需要手工加映射。
4. 时序原子注意 `timing_route_split`（P6 新增）：state+event 必须在 common 或同一条 evidence_any_of 路线。
5. 视频取证全模型默认开启（用户 2026-11-16 裁决：不做选择性视频）。

### 5.4 红线与已知限制（不要踩）

- 冻结件清单见第一节；对它们的修改只能 patch 交付并在 DESIGN-NOTES 记录分歧（D9 先例）。
- 边界条款：`a4-at-limit, no v103 without fresh adjudication`（T017 类问题不允许无新裁决重试）。
- 审计 v2 限制：rubric final review 固定 group 1-4 形状（overlay 领域既有约束）；个别一次性历史取证路径内联在 main()。
- 编排器从不自动重试失败步骤（设计决定：失败必须显式 --force-rerun，防止掩盖根因）。
- 预筛 C3 几何规则存在先例过拟合风险（v7 评为轻度过度工程），泛化前不要扩充新规则。

## 六、给审核 agent 的任务书（本轮审核口径）

如果你是刚接手的审核 agent，按以下顺序工作：

1. **读**：本手册 → 两个配套文档 → `tools/evaluation-optimization/README.md` 与各件 README → 抽 3 个组件的代码精读（建议：audit_goal_progress_v2.py 的发现逻辑、batch_orchestrator.py 的状态机、prescreen_gate.py 全文）。
2. **核**：重跑 4.1 的 ①②③④⑤（约 5 分钟），确认数字与本文一致。
3. **审**（四个维度，每维度给分级发现 High/Med/Low + 证据路径 + 可执行修复建议）：
   - 思路合理性：P0-P6 的因果链是否锚定真浪费；有无过度工程件应降级/移除
   - 准确性：P6-2/P6-5/语义冲突修复是否引入新假阳/假阴路径
   - 效率：P6-3 后 build 链路还有无浪费点；verify-dedup 之外的新瓶颈
   - 记录完整性：审计 v2 的 closure_main_ruling/discovered_unregistered_batches 是否足以支撑终报无人工拼接
4. **续**：从 5.1/5.2 里挑可零费用启动的项（P7 漂移基线可用历史 pair 零 API 做 phần 分），给出实施计划再动手，不要先斩后奏动冻结件。
5. 落盘报告到 `diagnostic-anonymous-p6-postmerge/`，命名与格式沿用前八轮（report.json + findings 分级）。

## 七、文档与目录地图

| 位置 | 内容 |
|---|---|
| 桌面/本手册 | 思路+操作+续接（自包含入口） |
| 桌面/…质量审核证据与优化方案-20261116.md | Q1-Q6 审计发现原文 + P0-P5 方案细节 + judge 配置核验专题 |
| 桌面/…优化进度-20261117.md | 最新状态表（PR/测试/口径数字） |
| 工作根/audit_goal_progress.py | v1 审计（37 题正典，含硬编码——保留作对照，勿删） |
| 工作根/goal-progress.json | 正典进度（**不可触碰**） |
| 工作根/diagnostic-anonymous-*/ | 八轮审核原文（v2/v3/v4a/v4b/v5-qual/v5-rec/v7/v8a/v8b） |
| 工作根/diagnostic-batch-terminal-adjudication-20261116/ | 111+3 项收口裁决（main-ruling.json） |
| 远端 tools/evaluation-optimization/ | 全部优化件（main 分支，PR #109-#116） |


## 八、封版补充（2026-11-18）

### 新组件与开关
- `optimization-eff1-observe-v1/`：双闸排队观测（Tier A 零改动），`python3 -I eff1_observe.py <wave-out> <prep> [--json x]`
- launcher 触发预检 gate：判票前本地触发痕迹检查，无痕迹 case → not_triggered 槽（UNKNOWN-with-reason）不送判，永不停批
- launcher grouped/复判：profile `judgment_grouping: single(默认)|grouped`；启用前置=三门槛实验（G1/G2/G3）全过；budget 需钉 rejudge_calls
- 优化实验波次 profile 保留 `reasoning_effort: medium`（r10-absorb 的 GLM 条件；v106 前的 `high` 原样保留作对照）。该结果不能外推到 HardBench v5 Codex judge，不回填旧记录，也不改通用默认。

### 新题：三条独立的 `xhigh` 路径

| 阶段 | 如何设置 | 验证位置 |
|---|---|---|
| 正式生成（`authoring_module`，Codex ACP） | 选正式 Codex ACP adapter；内建 `acp_thought_level=xhigh`，不靠用户默认 | 生成快照中的 `acp_thought_level`；ACP 在 prompt 前检查 thinking 选项，若当前值不同则发送 `session/set_config_option`，不支持时失败 |
| Prompt-only archive（根目录 runner） | 仅用于新 Codex 批次：通过独立的绝对 `CODEX_HOME` 提供 `config.toml`，顶层设 `model_reasoning_effort = "xhigh"`。沿用环境所需的认证/网关配置，不改共享配置或 preset | 根 runner 的 Codex CLI 继承 `CODEX_HOME`，不发 ACP 或 `-c` effort；先用同一 `CODEX_HOME`、任务列表和新输出根跑 `--preflight-only`，显式 `--session-mode fresh`；其后仅确认提示可信才带 `--allow-unsafe-local-agent` 正式执行。preflight 不会请求模型，开跑后另核对 CLI 日志或网关实发请求；恢复时沿用同一配置，runner 不锁定该外部文件 |
| HardBench v5 目录判分（`rubric_cp_v1`） | 在 bindings JSON 顶层设 `"judge_harness": "codex+gpt-6.1-sol@xhigh"`，也可选 `"codex+gpt-6-astra@xhigh"`。生成 trajectory manifest 后用该文件跑 `scripts/run_folder_trajectory.py`；服务端也须运行识别此选择器的代码 | `judge_harness` 随 manifest、目录评测 API 和保存任务传递。CLI 发 `-c 'model_reasoning_effort="xhigh"'` 并忽略用户配置；判词 `judgment*-process.json` 的 `reasoning_effort` 和 `configured_parameters.reasoning_effort` 都应为 `xhigh` |

新 v5 CLI 可复用 `app.services.scene_harness.HARDBENCH_V5_XHIGH_JUDGE_HARNESS`。新包可显式把 `judge_harness`、`decomposition_harness` 均设为 `codex+gpt-6.1-sol@xhigh`：后者用于候选规格的真实语义审核（`data_only`），核对 `review-process.json` 和冻结规格的 `harness`。`progress_harness` 可独立设 `@xhigh`，只影响真正运行的场景规划、审核、自适应采证和起点映射；没有启用对应步骤时不代表发过请求。另行创建的进度插件构建作业需在该作业自己的 `progress_harness` 显式传入，不会随目录评测配置变更或重建旧插件。

无后缀保持原 `medium` 条件。`@xhigh` 不用于 archive、acceptance 或外部 zcode judge。恢复时 manifest 哈希和三个完整 harness 值均必须一致；切档请开新报告。

### 波次重建纪律（v103-v107 教训）
1. 波次死因三类：review 语义拒（换父项）/ capture 计划-环境失配（换父项+修 plan）/ 传输瞬态（同材料重建+错峰）
2. 一次性 guard 不 resume；新波次重走 01-08（编排器从不自动重试失败步骤）
3. GLM 大流量消费者（实验/波次）错峰：同 key 不并行两路大流量
4. capture 类方差的重 attempt 语义（guard 放宽）为大改 todolist 项，未实施
