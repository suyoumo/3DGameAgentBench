# P1-A 判票Prompt证据类强制清单 — 修正设计文档（optimization-prompt-evidence-v1）

- 任务代号: prompt-fix（优化文档 P1-A）
- 工作根目录: `/Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111`
- 基座冻结actor: `actor-evidence-v61`（fingerprint `77717bed…`，71个evaluator文件pin已复核零漂移）
- 先例: `diagnostic-t009-recentevents-v91-jason/`（五步模式：设计→隔离派生→最小变更→翻转证明+零回归→独立审规格）
- 预算约束: 零API、零凭据、不修改冻结actor本体（只派生）、小步增量写盘

## 1. 背景实证（同证据同judge摆动 = 纯浪费的重掷）

| 历史槽 | atom | 合同证据类（spec派生） | 历史PASS票实际引用 | 门禁拒绝原因（invalid_scene_attempt） |
|---|---|---|---|---|
| T151 v76 `0001-r2`（output-minimax-t151-c5-1-v76） | `T151.cp5.C5#1.srcv2.score_sum` | image+state+event+source | event×4, image×4, source×1 | 缺 `state` 类（`Missing contract evidence kinds: state`） |
| T151 v76 `0003-r2` | `T151.cp5.C5#1.srcv2.grade_mapping` | image+state+event+source | event(idx2,3=driver press)/state/image/source | `event` 类模态不符：event_index 2/3 是 `stage=action` 的 driver `press` 回执，不是原生游戏事件记录（`Native game event evidence requires an actual native game event record; driver input/action records … do not satisfy this modality`） |
| T009 v93 `0008-r1`（output-minimax-t009-c5-8-v93, acquisition-attempts/002） | `T009.cp5.C5#8.a10` | state+event | event×7（无其它类） | 缺 `state` 类 |
| T009 v94 `0008-r1`（output-minimax-t009-c5-8-v94, acquisition-attempts/002） | 同上 | state+event | event×7（无其它类） | 缺 `state` 类（同一judge同一证据，重掷仅换措辞） |

门禁（`app/services/atomic_scene.py::_evidence_gap`）在两个位置已经强制这两条规则：
- 逐类必引：`if required - {"video"} - kinds: return "Missing contract evidence kinds: …"`（对PASS与ordinary FAIL同样生效）；
- event模态：`native_events`/`driver_inputs` 判定——除非合同显式绑定driver input，否则 `stage=action` 的driver回执不满足 `event` 类。

即：判票判准从未放松，失败发生在**判票prompt没有把这两条既有门禁规则逐atom显式列成清单**，judge每次掷票靠全局总则（"All selected evidence requirements remain mandatory"，见 `_LEGACY_EVIDENCE_CAPABILITIES`）自行推断，产生同证据同judge的引用方差；重掷即过 = 纯浪费。

## 2. 冻结actor判票prompt构造点定位（judgment request 的 prompt 组装链）

判票调用链（单atom槽位路径，历史槽均为该路径）：

1. `scripts/run_full_task_evaluation.py::judge_checkpoint`
   - `judge_prompt = JUDGE_PROMPT`（自 `app/services/atomic_scene.py` 导入的全局判票总则），
   - 每个 `(atom_id, case_id, repeat)` 槽位调用 `invoke_json(work, prompt, name, harness, timeout, scenario_ids=[scenario.id], atomic_scope=key)`（`atomic_scope=(atom_id, case_id)`）。
2. `app/services/scene_harness.py::invoke_json`（判票request的prompt组装函数）
   - `atomic_scope is not None` 分支（约894–899行）：
     `material = scope_atomic_judgment_material(material, scenario_ids[0], *atomic_scope)`，
     并追加 `"SINGLE-ATOM CALL: …"` 指令文本；
   - 最终 `prompt += json.dumps(material…)`，落盘为 `judgment-<slot>-request.json`。
3. `app/services/scene_payload.py::scope_atomic_judgment_material` → **`_judgment_check_snapshot(specification, atom_id, case_id)`**
   - 这是**每atom的判票指令块**：产出 `judgment_atomic_scope` 内的 `atom_snapshot`、`evidence_requirements`（合同逐字证据要求）、`evidence_requirement_notice`（common/alternative总则）、`source_evidence_requirement`、`video_pass_requirement`、`case_text`。
   - 同一函数也服务 `scope_check_judgment_material`（multi-check分组判票路径），两处共享。

**结论：构造点 = `app/services/scene_payload.py::_judgment_check_snapshot`。** 在该函数内追加一个派生字段，单atom与分组判票的每atom指令块同时获得清单；判票总则 `JUDGE_PROMPT`、判票输出schema、`_evidence_gap` 门禁、`validate_atomic_evidence` 校验器全部不动。

## 3. 最小变更设计

在 `_judgment_check_snapshot` 现有 `evidence_requirements`/`evidence_requirement_notice` 之后追加一个键（仅prompt物料构造，纯文本+派生清单）：

```
result["mandatory_evidence_kinds"] = {
    "notice": <见下文措辞>,
    "common": sorted(common kind 集合),
    "alternatives": [sorted(route kind 集合) for route in routes] 或 None,
}
```

派生规则（与 `scripts/evidence_routing.py::selected_obligations` 的冻结语义一致，不新增判定）：
- `common` = `contract.evidence` 各entry的 `kind` 去重排序；
- `alternatives` = `contract.evidence_any_of` 各route的kind去重排序列表；无alternative时为 `None`；
- `code`/`source` 合并口径：物料按合同原文kind列出（`source`），与门禁 `{'source' if kind in CODE_KINDS else kind}` 的合并一致（spec中两类从不并存出现）。

notice措辞（英文，随既有prompt语言；逐句对应既有门禁，不新增要求）：

> Mandatory evidence-kind checklist for THIS atom, derived from its frozen contract above; it adds no requirement. `common` kinds are always mandatory. When `alternatives` exist, the `evidence_route` you report selects exactly one alternative line, and `common` + that line's kinds are all mandatory together. A PASS verdict (and an ordinary observed-counterexample FAIL) must cite, inside THIS check's evidence_refs, at least one reference of EVERY mandatory kind, and each cited reference must genuinely carry that kind's modality: `state`/`geometry` = actual observe_js observation data; `event` = an actual native game event record (or a documented host record such as navigation/pageerror_collection/console_error_collection) — a driver input/action record does NOT satisfy `event` unless this frozen contract itself binds driver input; `image` = events[].screenshot; `video` = the judged timestamped frame sequence; `source` = the strict original-source reference shape. A missing kind or a wrong-modality reference fails host validation with invalid_scene_attempt and is pure retry waste. If genuine evidence of a mandatory kind was not captured, return UNKNOWN with the gap — never an incomplete PASS.

该清单字段是对既有门禁语言的prompt侧显式化：
- "at least one reference of EVERY mandatory kind" ↔ 门禁 `required - {"video"} - kinds` 检查；
- "wrong-modality … driver input/action record does NOT satisfy `event`" ↔ 门禁 `native_events`/`driver_inputs` 模态检查；
- "return UNKNOWN with the gap" ↔ 既有prompt总则"runtime evidence cannot resolve a valid contract → UNKNOWN"。

不改变的东西（审规格核心声明）：
- 判票输出schema（`Return JSON {"valid":…}` 结构）不动；
- `_evidence_gap`/`validate_atomic_evidence`/`counterexample_gap`/`evidence_semantics_gap` 等门禁与校验器一行不动；
- `JUDGE_PROMPT`/`EVIDENCE_CAPABILITIES` 等全局判票总则不动；
- `evidence_routing.py` 的路由/义务解析不动；
- 不动 producer/driver/游戏/spec/政策，不新增launch清单。

## 4. 验证设计（零API）

1. **翻转证明（历史失败槽重放映射）**：对四个历史失败槽各取其spec+atom，分别用基座actor与新actor的 `_judgment_check_snapshot` 离线重建判票物料（纯函数，无网络），断言：
   - 基座物料不含任何逐atom kind清单（负侧）；
   - 新物料显式列出该atom全部合同kind，且历史漏引的类（T151 0001-r2、T009 v93 0008-r1、T009 v94 0008-r1 的 `state`；T151 0003-r2 的event模态警示）逐字出现在清单中；
   - 将历史parsed `evidence_refs` 逐条映射到清单：机器可判 `missing_kinds` / `modality_violation`，与新prompt清单对judge的显式约束一一对应（旧prompt下judge只能靠总则推断——这正是历史方差源）；
   - 用生产包装 `invoke_json(prepare_only=True)` 走历史槽的request/plan/runtime（只读重放，产物存 `replay/`），证明端到端request prompt文本包含清单且其余不变（diff只增不删）。
2. **零回归**：actor全量atomic判票测试套（v91基线的12文件/352用例）在新actor上复跑，计数与结果一致（352/352）。
3. **基线计数声明**：352/352 atomic + 派生认证集137/137 + 新增prompt-fix测试29/29全绿。

## 5. 交付物清单（本目录）

| 文件 | 作用 |
|---|---|
| `design.md` | 本设计文档（步骤1） |
| `derive_actor.py` / `base-copy.json` | 隔离actor派生+复制指纹（步骤2，v91模式） |
| `actor-pe-v1/` | 派生actor（唯一可写文件 `app/services/scene_payload.py`，finalize后全员只读） |
| `prompt-fix.patch` | 最小变更diff（步骤3，单hunk纯增量） |
| `test_prompt_fix.py` | 翻转证明+门禁收据匹配+纯派生+additive-only的离线测试（步骤4a，29用例） |
| `replay_prepare_only.py` / `replay/*.json` | 生产包装prepare_only重放器与6份新旧prompt产物（3槽×2actor） |
| `run_offline_tests.py` | 分组离线测试runner（prompt-fix / regression-atomic / regression-certification / report） |
| `prompt-fix-*` / `regression-atomic-*` / `regression-certification-*` | 测试结果与junit XML（29/352/137全绿） |
| `independent-review-spec.json` | carson独立审规格（步骤5，交MAIN安排） |
| `finalize_identity.py` / `actor-fingerprint.json` / `prompt-fix-review.json` | 身份发布与审阅报告 |
| `snapshot_inputs.py` / `snapshot_gate_receipts.py` / `inputs/` | 历史失败槽只读快照（spec/slot/parsed/runtime节选/四份门禁拒绝收据+manifest） |
| `README.md` | 总览与复现命令 |
