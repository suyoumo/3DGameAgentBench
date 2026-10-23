# 评分点流程 v1.5：改造说明与使用指南

本文保留旧批准协议与当时的实测记录。当前推荐的题目驱动父子联合生成、独立审查循环及实机反馈入口见 [v1.6](rubric-workflow-v1.6-zh.md)。

本文汇总截至代码提交 `7875369` 的改造。v1.5 是本轮工作流的文档标记，不是原子规格或评分协议的新版本；实机评分仍使用 `rubric_cp_v1`。

目标是为每道题得到**有父项归属、忠实于标准、能用真实证据判断的原子评分点**，再用同一冻结版本评五个模型。父项直接评分可以作为诊断对照，最终交付仍是父项与原子规格。

评分点优化探索可以先用已有三个候选，无需先取得五模型完整评分包。代码设计工件 1.5.0 新增显式 `three_candidate_exploratory` 模式；默认五候选要求保留。三个候选须有相同 CP 范围的发现证据，修订/新增项使用同一标准校准，报告只覆盖实际声明候选，未测两模型不补分，也不构成正式排名。本文原有 T068 及历史回归计数属于原提交，本次能力见第 4 节。

## 1. 改造思路：三道质量门分别负责什么

```mermaid
flowchart TD
  A[完整逐轮题面与原评分表] --> B[父项质量门：原标准是否合理]
  B -->|最小修订并独立复核| C[保留原表的修订请求]
  B -->|需要重设计| D[题面生成 public，冻结后发现 hidden]
  C --> E[拆分质量门：原子是否忠实于父项]
  D --> E
  E --> F[可评估性质量门：真实游戏取证与校准]
  F -->|证据充分| G[冻结统一规格，五模型评分]
  F -->|问题分层定位| H[原表 / 拆分 / 场景 / 工具 / 基础设施]
  H --> B
  H --> E
  H --> F
```

这是使用流程，尚无一条命令自动完成整个修复闭环。三道门不能互相替代：忠实拆分可能照搬坏父项；正确父项也可能被拆分新增时限、逐帧要求或错误例外。文本复核通过还需要实机校准。

| 问题 | 本版处理 | 仍需确认的边界 |
| --- | --- | --- |
| 不知道原表是否有错 | 新增独立父项审计，逐项 keep/revise/block，记录引文、反例、来源层及最小证据 | 模型仍会误报、漏报；修订须通过独立复核 |
| 修父项时顺手补入其他要求 | 保持 ID、顺序、权重、题面及历史；只允许有题面依据的最小文本修订 | T068 实跑仍出现扩项，复核已拒绝，生成问题尚未解决 |
| 分不清原表错还是拆分错 | 原表审计与旧拆分复核分开调用；拆分复核不看原表审计结论，结束后机械对照 | 诊断交集不是正确性证明；旧拆分诊断目前要求完整规格 |
| 拆分把合理要求变严或变松 | 生成、修订、复核共用父项等价性检查，覆盖条件、时点、证据、观察和 cases | 禁止把端点要求自动改成逐帧；真正全过程要求也不能只看端点 |
| 一条父项拖垮整批 | 通过的父项首过冻结；缺行不再丢弃合法兄弟项，支持同输入的 partial 续跑 | 未发布父项保留分母，不能当作完成全轮 |
| 新评分点由产物缺陷随意决定 | public 仅据题面生成/复核；冻结后再用匿名声明候选发现 hidden，分别独立复核 | 默认五候选，三候选须显式探索；产物提供发现线索，不单独授权扣分规则 |
| 修订成本高、重审同一拒稿 | public 使用绑定原稿哈希的结构化定向修改；分阶段预算，已知原样拒稿不重复抽审批 | 新稿仍须重新独立复核，不复用旧批准 |
| hidden 条件在导出后丢失 | 导出保留 observable、合法例外、最终适用性及与 public 的计分区别 | 仍需语义复核；没有自动跨父项缺陷归并算法 |
| 时序与依赖导致无关 UNKNOWN | 原生条件等待、独立中间采样表达式、真实时间边界、原子用例级先决条件 | 轮询和截图有开销，不保证亚秒窗口必被捕获 |
| 判分中断浪费已完成取证 | 校验完整输入、计划、复核、源码和证据后，在新目录重新判分并保留原件 | 不完整采集不能恢复；尚非完整的逐 case 恢复架构 |

父项审计将问题分成 `parent`（原表）、`prompt`（题面自身未决）和 `measurement`（取证能力）。只有测量缺口的项保留原文为 keep；不能为了让工具跑通，把真实的 0.5 秒要求改成 1.5 秒。

## 2. 先选择入口和模型

- **沿用已有评分表，只查错并最小修订**：走下面的路径 A。
- **需要重新形成逐轮 public 和最终轮 hidden**：走路径 B。可先用路径 A 修原表，再把各轮修订请求作为 B 的输入，保留审计记录；B 会重新设计评分点。
- **只诊断一份旧拆分**：完成 A 的父项审计后使用旧拆分诊断命令，输入仍须匹配原始请求。

所有命令从仓库根目录执行，使用已安装项目依赖的 Python。`/path/to/...` 和示例 ID 都要替换；输出选择新目录，不覆盖旧标准、证据或分数。模型命令会产生远端调用；输入准备、离线报告和 `--preflight-only` 不调用模型。

本轮生成和复核使用 `codex+gpt-6-astra`，实际模型为 `gpt-6-astra`，共享调用层 reasoning effort 为 `medium`。独立复核指**另一次调用**，当前不是不同模型交叉复核。单独的 `decompose_rubrics.py` 仍默认 `codex+gpt-5.6-sol`，所以下面显式传 Astra；`rubric_cp_v1` 批跑要求拆分、场景和 judge 使用 Astra。

若使用既有网关，CLI 与 Arena 服务均须设置相同的 `ARENA_CODEX_BASE_URL`，使用已有认证配置。认证失败先修连接，不归因于评分点设计。

## 3. 路径 A：体检、修订并拆分原表

输入是一轮既有拆分请求，字段为 `checkpoint`、实际 `task_prompt`、`rubrics: [{id, text, weight}]`、`history`。历史包含此前轮次题面及父项；不要混入人工分数、旧判词或模型排名。

```bash
python scripts/audit_parent_rubrics.py \
  --input /path/to/original/CP01.json \
  --output /path/to/new-parent-audit \
  --harness codex+gpt-6-astra --timeout 900 --max-attempts 2
```

先看独立复核及 `parent-audit.md`，再决定下一步：

| 结果 | 下一步 |
| --- | --- |
| 复核拒绝或预算耗尽 | 查看 `attempt-*` 的发现、修订与拒绝意见；没有已审标准可继续评分 |
| 审计通过，但存在 block | 保留完整审计，请作者裁定未决口径；不导出删掉难项的整轮请求 |
| 审计通过，无 block | 导出 `parent-audit.json` 与完整 `corrected-request.json`，可进入拆分能力门 |
| 存在 measurement 缺口 | 默认在拆分前阻断；先补通道或保留未测，不把它统计为坏题 |

```bash
python scripts/decompose_rubrics.py \
  --input /path/to/new-parent-audit/corrected-request.json \
  --parent-audit /path/to/new-parent-audit/parent-audit.json \
  --output /path/to/new-atoms \
  --harness codex+gpt-6-astra --timeout 1500 --max-attempts 3
```

`--parent-audit` 校验审计哈希、完整独立复核和精确修订导出。不能手改文本后继续沿用原批准。它与 `--design` 二选一。`--allow-capability-gaps` 仅用于显式探索，不能让缺失通道变成可测，也不意味着可以正式排名。

若要判断**旧拆分**是否新增了问题，另开输出目录：

```bash
python scripts/audit_rubric_split.py \
  --parent-audit /path/to/new-parent-audit/parent-audit.json \
  --specification /path/to/old/detailed_rubrics.json \
  --output /path/to/new-split-audit \
  --harness codex+gpt-6-astra --timeout 900
```

这里的旧规格必须完整匹配审计中的**原始请求**，不是修订后的请求。`split_issue_on_kept_parent` 用于筛查“父项保留，但原子存在具体差异”，还要核查反例。命令不修旧原子，也不产生游戏分数。完整规则见[父项审计与拆分归因](rubric-parent-audit-zh.md)。

## 4. 路径 B：设计 public / hidden 并拆分

准备完整、连续的 `CP01.json` 至最终轮请求。候选发现文件是一个 JSON 列表，每条包含唯一私有 `label` 和 `files`；每个文件记录 `path`、`checkpoint`、`kind`、`scope`。默认五候选，显式探索模式三个；所有声明候选须有证据且覆盖相同轮次范围，可用源码、原生观察文本及 PNG；格式和限制见[设计流程](rubric-design-public-hidden-zh.md)。

```bash
python scripts/prepare_rubric_design.py \
  --task-id T068 --requests /path/to/requests \
  --candidates /path/to/private-candidates.json --output /path/to/new-input

python scripts/design_rubrics.py \
  --input /path/to/new-input/request.json --output /path/to/new-design \
  --harness codex+gpt-6-astra --timeout 1500 --max-attempts 2

python scripts/report_rubric_design.py \
  --design-dir /path/to/new-design --output /path/to/new-report

python scripts/decompose_rubrics.py \
  --input /path/to/new-design/decomposition-requests/CP01.json \
  --design /path/to/new-design/design.json --output /path/to/new-atoms \
  --harness codex+gpt-6-astra --timeout 1500 --max-attempts 3
```

不传 `--candidates` 可先做纯题面设计。当前实现中，public 生成与复核完全不看产物；产物用于 hidden 发现和校准。public 的规范依据仍须来自 prompt，不能把某模型没做到的任意细节变成标准。

如已有三个候选，输入准备增加明确参数，后续设计、报告和拆分命令保持相同：

```bash
python scripts/prepare_rubric_design.py \
  --task-id U003 --requests /path/to/requests \
  --candidates /path/to/private-three-candidates.json \
  --discovery-mode three_candidate_exploratory --output /path/to/new-input
```

`capture_rubric_discovery.py` 也接受同一 `--discovery-mode`，在启动浏览器前拒绝重复 label、错误数量或重复主入口路径；它只采集相同 viewport/等待条件下的初始页面，`capture-manifest.json` 明示不提供玩法判分。设计和报告的 `discovery_scope` 保存匿名候选 ID、数量、模式、CP 范围及 `formal_ranking_ready=false`。模式不会进入 public 生成或复核；三候选输出不能宣称已验证五模型。

hidden 可以是常识质量，例如正常前进时身体朝向与运动协调，但必须保留合法后退、横移等例外，并说明与 public 的区别。允许零条。每轮都能发现候选，**仅在最终轮评仍然有效的 hidden**，不能据此回推中间轮表现。同批声明候选参与发现的 hidden 标为 `same_cohort_exploratory`。

路径 B 的内置原表体检遇到明确题面冲突会 block；路径 A 则允许在题面依据唯一时做最小修订。这是两个入口的处理边界，不要把 B 的阻断理解为“原表永远不能修”。

主要产物是 `public-approved.json`、`design.json`、覆盖账本和 `decomposition-requests/CPNN.json`。离线报告检查来源、哈希、批准及导出。旧设计仅缺少已审 hidden 字段的导出时，可用 `report_rubric_design.py --reexport` 到新目录机械重导出；这不会重新校准，新请求仍需重新拆分和评分。

缺少 `discovery_mode` 的旧五候选/纯题面工件仍按其旧输入哈希核验，重导出保存原输入与批准并补记范围。复用旧 public 首稿仅允许缺失默认模式字段这一差异，证据、候选或其他输入改动仍拒绝，并需重新独立复核。

## 5. 实机校准，再统一评分

路径 B 可先选少数已复核、无已知能力缺口的真实父项 ID，跑原生校准。以下 ID 是占位符，应替换为 `design.json` 中该轮的实际 ID；hidden 只在最终轮可选。

```bash
python scripts/calibrate_rubric_design.py \
  --design /path/to/new-design/design.json \
  --checkpoint 10 --ids ACTUAL_PUBLIC_ID ACTUAL_HIDDEN_ID \
  --source /path/to/original/game --entry index.html \
  --output /path/to/new-pilot \
  --harness codex+gpt-6-astra --timeout 1500 --max-attempts 3
```

该命令内部重新做所选项的原子生成、独立复核、场景生成/复核、原生执行和判分，**不复用上一节已拆好的原子**。它只接 `--design`；路径 A 的规格按已有实机评分入口挂载。校准结果在 `result.json`，包含子集选择、排除 ID、真实证据及完整设计分母；拆分未全部发布或评分失败时记录 `CALIBRATION_NOT_SCORED`，不判游戏 FAIL。

校准后按[实机评分指南](rubric-cp-evaluation.md)配置 Arena 服务和 `rubric_cp_v1` 清单。每轮 `criteria` 对应当前冻结请求的完整父项，`rubric_specification_file` 挂载对应 `detailed_rubrics.json`。所有参与候选必须挂同一份已校准规格，不要为每个模型重新生成标准。三候选探索报告记录实际校准范围，不代表完成其余两模型或正式五模型评比。

```bash
python scripts/run_folder_trajectory.py /path/to/manifest.json --preflight-only
python scripts/run_folder_trajectory.py /path/to/manifest.json \
  --id REPORT_ID --api http://127.0.0.1:8000
```

中断后用相同清单、ID 和服务地址加 `--resume`；输入、规格、代码或游戏变化时不能当作原运行继续。重新修订标准后，受影响结果需按统一版本重评，旧分数不可直接移植。

## 6. 如何判读 UNKNOWN 和失败

| 现象 | 优先检查 | 正确处理 |
| --- | --- | --- |
| 父项与题面物理量、时点冲突 | 原始引文和审计反例 | 修原表或裁定题意，再重新拆分 |
| 端点要求被拆成逐帧全覆盖 | 原子 expected、evidence、observation、cases | 修拆分，不放宽真实行为要求 |
| 真实全过程、音频或源码要求无合适证据 | 能力声明和 unresolved | 保留缺口与分母，补证据能力后校准 |
| 错过动作窗口、前提没触发 | 场景、原生输入和采样时间 | 修计划或驱动，不能直接判游戏 FAIL |
| 认证、超时、磁盘满、判分容量问题 | 调用/基础设施日志、已完成证据 | 作为评测异常修复或受控恢复 |
| 充分证据显示游戏违反冻结标准 | 精确证据引用及适用条件 | 判 FAIL |

原生 `until_js` 采用最多等待 50ms 再检查的轮询，另有观察开销；不等于可靠的 50ms 采样保证。原始录像可以归档，但当前 judge 接收状态和图像序列，不能宣称已审阅连续视频；源码可辅助构造场景，不是已接通的静态源码判分通道。

原子/case 聚合为父项，原子数量不增加父项权重。UNKNOWN 不进已判定分数分母，因此必须同时报覆盖率；未发布父项另记 `SPEC_UNAVAILABLE`。设计校准报告的 `score_tracks` 将 public/hidden 分账，并给出包含未判项的逻辑分数上下界，不是统计置信区间。当前没有一条批跑命令自动发布完整的 public/hidden 排行榜，`formal_ranking_ready` 仍为 false。

## 7. 已验证到哪里，T068 是否解决

代码提交 `7875369` 的相关回归为 **314 passed、1 条既有 Starlette/httpx 弃用警告**。覆盖父项审计、设计、拆分、规格、取证、判分和恢复；这些测试证明所测协议约束与回归行为，不证明模型语义准确率或十题评分完成。本次文档更新未重新启动远端模型试跑。

真实 T068 记录：

- 原表 CP1 的 10 个父项已送入独立审计，不含产物、旧原子或分数。首次调用因网关配置失败；修正环境后完成两次生成与两次独立复核。
- 两次都被拒绝。生成器修 C1#4 的玩家测速参考系时，第一稿增加方向键/轴向检查，第二稿仍增加独立对手速度检查；复核认为超出本父项最小纠错范围。
- **没有发布通过复核的替代请求，也没有据此运行旧拆分诊断或产生新游戏分数。** 首稿“5 keep / 5 revise”不能等同于五条原父项有错，其中混入了覆盖扩展建议。
- 此前 public/hidden 路径中新设计的 C10-P07 校准生成了 39 原子、96 cases，但三次场景复核均拒绝，结果为 `CALIBRATION_NOT_SCORED`。它不是旧 C10#6 的直接拆分，不能用数量差异作同口径结论。

因此，新版提供了分层归因、最小修订和拦截越界的工具，但**尚未解决 T068 的全链路可评估性，也未完成五模型正式评分**。现有数据不足以把全部问题唯一归为原父项或拆分，更不能把失败次数直接当根因百分比。

下一步应先收紧父项修订范围，把“纠错”与“新增覆盖建议”分开；用已确认冲突项、正常项及已知拆分加强案例校准误报/漏报，再在多种游戏实现上验证原子取证。可信连续证据通道、完整逐 case 校准恢复和正式覆盖率发布门槛仍是后续工作，不是本版已交付能力。
