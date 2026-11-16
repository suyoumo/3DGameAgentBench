# optimization-prompt-evidence-v1 — P1-A 判票Prompt证据类强制清单（actor修正链）

五步先例链（diagnostic-t009-recentevents-v91-jason 模式）的 P1-A 交付目录。
冻结基座 `actor-evidence-v61`（fingerprint `77717bed…`）未被修改；本目录只包含
隔离派生 actor `actor-pe-v1`、离线证明与审阅材料。零API、零凭据、零launch。

## 解决的问题（模型侧引用方差 = 纯浪费重掷）

判票门禁（`atomic_scene._evidence_gap`）一直强制“逐证据类至少一条引用”与
“event类必须是原生游戏事件记录”两条规则，但判票prompt只在全局总则里给了一句
"All selected evidence requirements remain mandatory"，从未逐atom列出合同证据类。
同证据同judge的掷票因此摆动：

| 历史槽 | 合同类 | PASS票实引 | 门禁拒绝（原始收据 pinned 于 `inputs/gate-receipts.json`） |
|---|---|---|---|
| T151 v76 0001-r2 | image+state+event+source | event+image+source | `Missing contract evidence kinds: state` |
| T151 v76 0003-r2 | 同上 | 全类，但event引的是idx2/3（driver press回执） | `Native game event evidence requires an actual native game event record; driver input/action records … use UNKNOWN.` |
| T009 v93 0008-r1 | state+event | 仅event×7 | `Missing contract evidence kinds: state` |
| T009 v94 0008-r1 | state+event | 仅event×7（重掷换措辞） | `Missing contract evidence kinds: state` |

## 修正内容（最小变更，单生产文件单hunk纯增量）

构造点：判票request的prompt组装链 = `run_full_task_evaluation.judge_checkpoint` →
`scene_harness.invoke_json(atomic_scope=…)` → **`scene_payload._judgment_check_snapshot`**
（每atom的判票指令块）。在 `evidence_requirement_notice` 之后追加派生字段：

```json
"mandatory_evidence_kinds": {
  "common": ["event", "image", "source", "state"],
  "alternatives": null,
  "notice": "…PASS（及ordinary FAIL）必须在evidence_refs里逐类至少引用一条，
             且每条必须符合该类模态（event=原生游戏事件/host记录，
             driver input/action回执不算，除非合同本身绑定driver input；
             code类由source引用形态满足）…缺类或错模态=invalid_scene_attempt
             纯浪费重掷；未采集到则UNKNOWN，绝不投不完整PASS。"
}
```

判票schema、门禁、校验器、路由、判票总则全部不动（`test_prompt_fix.py`
证明 gate 文件与基座逐字节一致）。

## 结果

- **翻转证明（零API）**：4个历史失败槽重放——基座prompt无任何逐atom清单（负侧）；
  新prompt经快照函数与生产 `invoke_json(prepare_only=True)` 双路径显式列出全部合同类，
  且历史漏引的 `state` 与 driver-input 冒充警示逐字在场；新旧prompt差异=仅新增该键
  （prefix逐字节相等，其余material键全等；重放产物在 `replay/`）。
- **零回归**：regression-atomic **352/352**（与v91冻结基线计数一致）；
  regression-certification **137/137**；prompt-fix **29/29**。
- **身份**：`actor-pe-v1` evaluator fingerprint
  `db4d19d01e9be25e6a782c7e8ba22397b11179a3f01ed93694c283f50f8b889c`
  （基座 `77717bed…`；changed source
  `4f3da60190d8a8c780e9a0cbd56c5cad824ec1a102b72e61a5c9f59ef8c29e8f`）。
  全部actor文件已置只读。

## 复现（冻结actor自带venv，只读使用）

```bash
PY=../actor-evidence-v61/.venv/bin/python
$PY -B derive_actor.py            # 步骤2：71 pin校验 + 699文件复制（scene_payload.py可写）
# 步骤3：对 actor-pe-v1/app/services/scene_payload.py 应用 prompt-fix.patch 的单hunk
$PY -B snapshot_inputs.py         # inputs/ 快照（publish-once）
$PY -B snapshot_gate_receipts.py  # 四份门禁拒绝收据
$PY -B run_offline_tests.py prompt-fix               # 29/29（含prepare_only双actor重放）
$PY -B run_offline_tests.py regression-atomic        # 352/352
$PY -B run_offline_tests.py regression-certification # 137/137
$PY -B run_offline_tests.py report                   # finalize：指纹+审阅报告发布
```

端到端重放单跑示例（产物即 `replay/` 六份）：

```bash
$PY -B replay_prepare_only.py ../actor-evidence-v61 <历史work目录> \
    terminal_reset_reload T009.cp5.C5#8.a10 case-1 replay/base-t009v93-0008r1.json
```

## 状态与边界

- 状态：`OFFLINE_PROMPT_FIX_VERIFIED_PENDING_MAIN_INDEPENDENT_REVIEW`
  （见 `prompt-fix-review.json`）；`ready=false`，无任何launch/allowance/退款授权。
- 下一步：MAIN 按本目录 `independent-review-spec.json` 安排 carson 独立审
  （核心检查：变更仅判票prompt文本构造；不动判票schema/门禁/校验器），
  审后由 MAIN 决定是否接受该actor。
- 只读输入：`actor-evidence-v61`、`output-*`、`preparation-*`、
  `step-specifications/*`（finalize 时已按 sha 复核未动）。
