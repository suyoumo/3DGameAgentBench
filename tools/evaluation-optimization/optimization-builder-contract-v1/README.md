# optimization-builder-contract-v1 — P3-1 Builder prompt 合同 v2 + 预筛级联

优化文档 P3 第一批两件（原 #3 预筛级联并入本目录）：

1. **Builder 合同 v2**：把六条夜间教训写成 builder 系统指令的合同条款，
   注入冻结 actor 的 builder prompt 根构造点，让新批次候选"生而合规"；
2. **预筛级联**：P0-B 预筛器（`optimization-candidate-prescreener-v1/`，
   本目录不修改它）成为 **builder 输出 → 首次独立 review 调用之间**的门：
   预筛 PASS 才进 review；FAIL 不发送 review、带行级反馈回 builder。

零 API、零凭据、零 launch。冻结基座 `actor-evidence-v61`
（fingerprint `77717bed…`）未被修改；本目录只含隔离派生 actor
`actor-bc-v1`、级联适配器与离线证明。状态：
`OFFLINE_BUILDER_CONTRACT_VERIFIED_PENDING_MAIN_INDEPENDENT_REVIEW`
（`builder-contract-review.json`），`ready=false`。

## 构造点与注入机制（一句话版）

- **根构造点** = `app/services/scene_harness.py:379` 的 `BUILD_PROMPT` 常量。
  两条冻结组装链都从它出发：正式 launcher 路径
  `scripts/run_artifact_validation.py:951`（`BUILD_PROMPT + BUILD_RULES`，
  build-1 → candidate.json → review-1）与 scene 内嵌路径
  `scene_harness.evaluate_scenes`（:2474/:2491）。只改这一个常量，两链同时继承。
- **注入** = 单文件单 hunk 纯增量：`builder-contract.patch` 把
  `builder_contract_v2.txt`（63 行，ASCII）追加到 `BUILD_PROMPT` 字符串末段。
  六条条款各带机器可校验标记（`Clause n (…)`），逐条对应 P0-B C1-C6 与
  九例历史拒因（对照表：`builder_contract_v2.md`）。
- **派生纪律** = recentEvents 五步链（v91 / P1-A 先例）：
  设计（`design.md`）→ 隔离派生（`derive_actor.py`，71 pin 校验 + 699 文件
  code-only allowlist 复制，`base-copy.json`）→ 最小变更（`make_patch.py`
  唯一锚点插入，`patch-application.json`）→ 翻转证明+零回归
  （`test_builder_contract.py` + regression 套件）→ 独立审规格
  （`independent-review-spec.json`，交 MAIN 安排 carson）。

## 预筛级联（prescreen_gate.py）

launcher 正式路径的候选 work 目录（`output-<run>/T0XX/CN#N`，含
candidate.json/plan.json/source/）与 P0-B `CandidateCtx` 布局天然一致——
零拷贝、零改写、零冻结 actor 变更。门只拦**首次独立 review 调用**
（`name == "review-1"`）：

| 预筛裁决 | 门决策 |
|---|---|
| PASS / NOTE | 放行 review-1 |
| WARN | 放行但记录 `needs_human_adjudication=true`（匿名审核 #3 条件；`warn_mode=block` 或 `--strict-event-hooks` 升级为阻断） |
| FAIL | **不发送 review-1**；行级反馈（check/rule/severity/summary/evidence）经冻结 driver 既有 `previous_candidate + repair_feedback` 通道回 builder |

注入方式与 P0-A 基线的 `guarded_runner` 同型（monkeypatch `invoke_json`）：

```python
from prescreen_gate import wrap_invoke_with_gate
with patch.object(driver, "invoke_json",
                  wrap_invoke_with_gate(driver.invoke_json,
                                        state_dir=gate_state_dir)):
    ...  # P0-A launch 继续照常
```

门报告只落 launcher 状态目录（`gate--*.json`），**绝不注入** review prompt、
绝不写候选 work 目录。独立 CLI（人工/回溯用）：

```bash
python3 -I prescreen_gate.py "output-<run>/T0XX/CN#N" [--strict-event-hooks] \
    [--warn-mode pass|block] [--json out.json]
# 退出码 0=放行 1=阻断 2=门自身错误
```

## 回溯验证（9 例历史首审被拒 → 投影数字）

`retro_validate.py`（产物 `reports/retro-projection.json`）——同一问题：
**若合同+预筛在 build 时就存在，多少例会被拦截在 review 之前？**

| 层 | 结果 | 性质 |
|---|---|---|
| 预筛门（默认策略） | **6/9（66.7%）在 review 调用前被阻断** | 确定性（真实门代码重放） |
| 预筛门（strict / WARN 阻断策略） | 7/9（77.8%；仅增 h02-v88 事件克隆分歧例） | 确定性 |
| Builder 合同条款层 | 剩余 2 例的缺陷类均有条款覆盖（duo-v87/H12：C4 全+C3 半；T010 v90/C6#1：C3 半） | **非确定性**——合同覆盖≠已证明防再生，需 live build 才能测量 |
| 误报 | 过审对照 3 例 0 阻断（1 例 WARN 转人工裁决） | 确定性 |

逐例：duo-v85/H09=BLOCK(C4+C6)；h02-v87=BLOCK(C1)；t012-h12-v90=BLOCK(C3+C5)；
next3-v92/H12=BLOCK(C2+C3)；t027-v93=BLOCK(C1+C2+C5)；t017-v95=BLOCK(C3)；
h02-v88=WARN（strict 下 BLOCK）；duo-v87/H12、glm-next3-v90/C6#1=放行（条款层覆盖）。
每阻断一例省 1 次 review 调用 + 一轮 30-60 分钟修复准备（Q1 成本模型）。
对 Q1 ~70% 首审拒绝率基数，级联后残余拒率投影 ~16%（strict 下 ~8%）。

## 验证结果

| 套件 | 结果 |
|---|---|
| builder-contract（翻转证明+纯增量+生产 stage_identity 重放+派生保真） | **27/27** |
| regression-atomic（冻结基线 12 文件） | **352/352**（与基线计数一致） |
| regression-certification（含 test_scene_harness.py，即被改文件的套件） | **137/137** |
| prescreen-gate（门接线+prompt 不注入+work 目录不写+CLI） | **11/11** |
| retro（回溯投影） | 6/9 默认、7/9 strict、0/3 误报 |

翻转证明要点：九例历史拒因的缺陷类词汇在基座 build prompt 中零命中
（builder 从未被具体告知校验动作），在新 prompt 中逐条命中；
生产重放用冻结 driver 自己的 `stage_identity()` 对历史 work 目录
（output-glm-next3-v90/T010/C6#1）双 actor 各算一次——身份差异恰为
`prompt` 与 `evaluator_code_sha256` 两字段，重放 driver sha 等于该例
frozen-parent 钉住的 `e821b5b3…`。

## 身份与边界

- `actor-bc-v1` evaluator fingerprint
  `4b80b4c23966e7c2493cda2622600432f23fb140715996e95c66647c2304579d`
  （基座 `77717bed…`；changed source `2684a2e4…` = `app/services/scene_harness.py`）。
  全部 actor 文件已置只读（0444）。
- **build stage 身份变化（声明而非隐藏）**：BUILD_PROMPT sha 改变 →
  actor-bc-v1 只用于**新批次从零 build**；不得与旧候选的 build/review
  续接回执混用（`compatible_stage` 会正确拒绝，不放宽）。
- 与 P1-A（actor-pe-v1，改 scene_payload.py）正交：bc-v1 基座仍是 v61，
  未叠加 pe-v1；两派生合并需另行走链。
- 门是 launcher 层组件：冻结 actor 不调用外部脚本；prescreener 原样
  只读 import；级联不改变任何评分/门禁/校验语义。

## 复现（冻结 actor 自带 venv，只读使用）

```bash
PY=../actor-evidence-v61/.venv/bin/python
$PY -B derive_actor.py            # 步骤2：71 pin 校验 + 699 文件复制
$PY -B make_patch.py              # 步骤3：生成并应用单 hunk 补丁（publish-once）
$PY -B snapshot_inputs.py         # inputs/ 快照（publish-once）
$PY -B run_offline_tests.py builder-contract         # 27/27
$PY -B run_offline_tests.py regression-atomic        # 352/352
$PY -B run_offline_tests.py regression-certification # 137/137
$PY -B run_offline_tests.py prescreen-gate           # 11/11
$PY -B run_offline_tests.py retro                    # 回溯投影 -> reports/
$PY -B run_offline_tests.py report   # finalize：指纹+审阅报告发布
```

审计注：`base-copy.json` 的 699 文件清单沿用 v81/P1-A 的 allowlist 语义，
包含冻结基座嵌套 `__pycache__` 内的 238 个 `.pyc`（基座原有字节，非本工作
生成）；清单中 `app/services/scene_harness.py` 记录的是基座 sha，其派生后
sha（即唯一变更）发布在 `actor-fingerprint.json` 的 `changed_source_sha256`。

## 与 P0-A / P3-2 / 全链衔接（优化文档"集成建议"的位置）

优化文档的组装顺序：
`intake门禁(P3-2) → builder合同(P3-1) → P0-B预筛 → P0-A模板实例化launcher → P1-B限流 → P1-A判票 → P2-C核验`。
本目录落在第 2、3 两步：

1. **上游 P3-2 intake 门禁**（并行在建：`optimization-intake-gate-v1/`，
   逐 atom 对照 spec evidence kinds vs 源码可读导出通道）在 build **之前**
   判"该 atom 可采/不可采/需协议补救"。本目录的 Clause 4 与它同口径
   （event 类必须有可读原生导出）但职责不同：intake 在题面/源码层，
   合同在 builder 行为层——intake 拦"结构性不可行"，合同+预筛拦
   "生成缺陷"。两件都是第一批准出层重构的组成部分。
2. **下游 P0-A 基线 launcher**（`optimization-launcher-baseline-v1/`）：
   `prescreen_gate.wrap_invoke_with_gate` 即为其 `guarded_runner.invoke`
   seam 的直接组合件（见上文代码）；P1-B 限流继续挂在 send gate。
   新批次 launcher 实例化时应同时：actor 用 bc-v1（待独立审通过后）、
   invoke 包装链 = P0-A guard → prescreen gate → 原始 invoke_json。
3. **P0-B 预筛器**：本目录不改它一行；级联需要的两个升级（跑在 build
   输出上、WARN 策略化）都在适配器层完成。其学习环（P3 缺口 4：
   review 拒绝 → 新规则候选）将来产出新规则后，门无需改动即受益。
4. **级联取证 P3-5**（并行在建：`optimization-cascade-evidence-v1/`）
   改变第 4-6 步结构（代码包先行），与本目录正交：合同/预筛作用于
   build→review 段，取证级联作用于 review→capture→judge 段。

## 文件

- `design.md` — 设计文档（步骤 1）
- `builder_contract_v2.txt` / `builder_contract_v2.md` — 合同注入文本 / 条款↔教训↔先例↔P0-B 对照
- `derive_actor.py` / `base-copy.json` — 隔离派生（步骤 2）
- `builder-contract.patch` / `make_patch.py` / `patch-application.json` — 单 hunk 纯增量变更（步骤 3）
- `actor-bc-v1/` — 派生 actor（finalize 后全只读）
- `test_builder_contract.py` — 翻转证明+纯增量+生产重放（步骤 4a）
- `prescreen_gate.py` / `test_prescreen_gate.py` — 预筛级联适配器与测试
- `retro_validate.py` / `reports/retro-projection.json` — 9 例回溯验证与投影
- `snapshot_inputs.py` / `inputs/` — 历史拒因与重放根只读快照（publish-once）
- `run_offline_tests.py` — 分组离线 runner
- `finalize_identity.py` / `actor-fingerprint.json` / `builder-contract-review.json` — 身份与审阅报告发布
- `independent-review-spec.json` — carson 独立审规格（步骤 5，交 MAIN）
