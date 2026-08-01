# 需求变更长程任务协议（Change Suite Protocol v1）

>  status: 协议契约文档。`change_spec.py` / `run_change_experiment.py` / `golden_replay.py` /
> `task_admission.py` 的 R12 规则都以本文档为准。改协议先改本文。

## 1. 动机与定位

现有 milestone 体系（`milestones.py`）把**一份冻结的完整需求**机械切成增量里程碑，
测的是"按计划做加法"。真实场景不是：用户的需求是一步步产生的，会改参数、会反悔、
会撤回已经要过的功能。Change suite 用**作者编写的多轮用户消息序列**替代冻结单 prompt：

- 每轮消息自足（用户口吻），后轮可以 add（加需求）/ modify（改已有需求）/ remove（撤回已有需求）
- 防泄漏自动成立：第 k 轮的消息只包含第 k 轮说的事，不存在"完整 prompt 泄露未来需求"的问题，
  不需要 milestones.py 的正则切片那套间接机制
- 评估的天然结构：每轮 checkpoint 判**当前生效判据全集**（新增 + 回归）+ **撤回判据的缺席检查**

与 milestone 体系的关系：两者并存。新题一律用 change 协议；milestone 体系视为 legacy。

## 2. suite.json 格式（change suite）

change suite 的 prompt entry 比 milestone suite 多三个字段、少一个字段：

```jsonc
{
  "id": "ez_breakout_change",
  "text": "<共享前言：HTML 结构/技术约束/引擎 API，每轮都会重发>",
  "state_schema": {                      // 【新】状态契约单源：字段名 → 一行描述
    "score": "current score, starts at 0",
    "paddle_x": "paddle center x in pixels",
    "particles_active": "true while brick-break particle burst is on screen"
  },
  "criteria": [ /* 全量判据并集，格式同现有 suite（id/description/check_type/verification_hint/assertions）*/ ],
  "changes": [                           // 【新】多轮用户消息序列（替代 milestones）
    {
      "id": "c1_build",
      "type": "build",                   // build | add | modify | remove
      "message": "给我做一个打砖块：……（用户口吻，自足）",
      "state_fields_introduced": ["score", "lives", "paddle_x"],
      "criteria_introduced": ["paddle_keyboard", "ball_bounces", "brick_breaking"],
      "assets": []                       // 本轮起可见的资产 key（可省，累积语义）
    },
    {
      "id": "c2_add_combo",
      "type": "add",
      "message": "不错。再加个连击系统：……另外砖块碎的时候来个粒子爆炸特效。",
      "state_fields_introduced": ["combo_count", "particles_active"],
      "criteria_introduced": ["combo_system", "brick_particles"]
    },
    {
      "id": "c3_change_mind",
      "type": "remove",
      "message": "粒子特效太晃眼了，去掉。另外挡板我想用鼠标控制，键盘方向键不要了。",
      "criteria_retired": ["brick_particles"],
      "state_fields_retired": ["particles_active"],
      "criteria_replaced": {             // modify 的表示：同 id 整条判据替换
        "paddle_keyboard": {
          "id": "paddle_keyboard",
          "description": "Paddle follows mouse x position. Arrow keys must NOT move the paddle.",
          "check_type": "input_response",
          "verification_hint": "Move mouse to x=600, verify paddle_x approaches 600. Then press ArrowLeft, verify paddle_x does not change.",
          "assertions": [ /* 新断言，deterministic 优先 */ ]
        }
      },
      "absence_assertions": [            // 撤回行为的缺席证据（撤字段的缺席检查自动生成，此处写行为级的）
        {"id": "no_particles_on_break", "mode": "agent",
         "setup": [{"type": "agent_action", "goal": "break a brick and verify no particle burst appears"}],
         "field": null, "op": null, "value": null, "sampling": "final"}
      ]
    },
    {
      "id": "c4_tune",
      "type": "modify",
      "message": "球太慢了，初始球速提到 8。再加个开始界面，按 Enter 才开始。",
      "state_fields_introduced": ["game_state"],
      "criteria_introduced": ["start_menu"],
      "criteria_replaced": { "ball_speed_value": { "id": "ball_speed_value", "...": "新阈值" } }
    }
  ]
  // 不再有 "milestones" 字段；有 "changes" 即 change suite
}
```

语义规则：

- **生效判据集**（checkpoint k，0-based）：按序应用 introduce / replace / retire 后剩下的判据对象。
  replace 保持 id 不变、内容整条替换（阈值或行为都可以改）。
- **生效状态契约**（checkpoint k）：`state_fields_introduced` 累积 ∪ 减去 `state_fields_retired` 累积，
  用 `state_schema` 的描述渲染进当轮 prompt。
- **缺席检查**（checkpoint k）：
  - 每个已撤回 state field 自动生成 `{"mode":"deterministic","field":<f>,"op":"absent","setup":[]}`
  - 加上作者在各 remove 轮写的 `absence_assertions`（行为级，可为 agent 模式）
- `criteria_retired` 的判据从生效集移除后**不再计分**，其缺席由缺席检查覆盖。

## 3. change_spec.py 接口契约

纯函数模块，不依赖 playwright/app。所有校验 fail-fast，抛 `ChangeSpecError`。

```python
class ChangeSpecError(Exception): ...

def is_change_suite(prompt_entry: dict) -> bool
    # "changes" in prompt_entry

def load_changes(prompt_entry: dict) -> list[dict]
    # 校验并返回规范化 turns。每个 turn 保证有这些 key（缺省补空）：
    # id, type, message, criteria_introduced, criteria_retired, criteria_replaced(dict),
    # state_fields_introduced, state_fields_retired, absence_assertions, assets

def active_criteria(prompt_entry: dict, k: int) -> list[dict]
    # checkpoint k 生效判据对象列表（replace 已应用，retired 已移除），按引入顺序

def active_ids(prompt_entry: dict, k: int) -> list[str]

def new_ids(prompt_entry: dict, k: int) -> list[str]
    # 第 k 轮首次生效的判据 id（introduced_at==k，replace 视为重新引入 → 也计入）

def regression_ids(prompt_entry: dict, k: int) -> list[str]
    # active_ids(k) - new_ids(k)

def visible_fields(prompt_entry: dict, k: int) -> list[str]
    # 累积 introduced − 累积 retired，保持引入顺序

def retired_fields(prompt_entry: dict, k: int) -> list[str]

def absence_assertions(prompt_entry: dict, k: int) -> list[dict]
    # retired fields 的自动 absent 断言 + 各 remove 轮 absence_assertions（截至 k）

def render_state_contract(prompt_entry: dict, k: int) -> str
    # 从 state_schema 渲染 checkpoint k 的 window.__arena_state 契约文本块
```

校验规则（load_changes 内执行，编号供 lint 引用）：

| # | 规则 | 级别 |
|---|---|---|
| C1 | turn id 唯一非空；首 turn 必须 type=build；type ∈ {build,add,modify,remove} | E |
| C2 | criteria_introduced 并集 == criteria 全集，每个判据恰好引入一次 | E |
| C3 | retire/replace 的目标必须已引入且仍生效；判据不可复活（retire 后不可再 introduce） | E |
| C4 | replace 后的判据对象 id 不变、且通过 R8 断言 schema 校验（复用 task_admission 的枚举表） | E |
| C5 | 判据 k 轮生效时，其 hint/assertions 引用的字段必须 ∈ visible_fields(k)（逐轮可见性，R2 的推广） | E |
| C6 | 撤回字段不得被撤回后仍生效的判据引用 | E |
| C7 | remove 轮必须含 absence_assertions 或 state_fields_retired（否则撤回不可测） | E |
| C8 | replace 前后判据必须有实质差异（description 或 assertions 不同，否则是假变更） | W |
| C9 | suite 至少含一个 modify 或 remove 轮（否则不是 change suite） | E |
| C10 | 第 k 轮 message 不得提到 k 之后才引入的 state 字段/判据描述中的未来功能（词边界匹配，防泄漏） | E |
| C11 | state_schema 的键集 == state_fields_introduced 并集；retired 字段必须在 schema 中 | E |

## 4. Runner 语义（run_change_experiment.py）

每轮 checkpoint k：

1. **组 prompt**：
   - k=0：`system_constraints` + `text` 前言 + 状态契约(0) + changes[0].message + 资产块（沿用 build_prompt_with_assets）
   - k>0：续写模板 + 状态契约(k) + changes[k].message。续写模板按 turn 类型分三种语气：
     - add：同现有 MILESTONE_PROMPT（不许破坏已有功能）
     - modify：**必须明确推翻旧规则**——"用户改变了需求，你必须修改已有行为使之符合新要求，
       即使与之前实现矛盾；其余功能保持不变"
     - remove："用户撤回了需求，移除该功能及其 __arena_state 字段，不许留伪造已删状态的死代码；
       其余功能保持不变"
   - 通用硬规则保留：不许整体重写 index.html、增量编辑、主文件不变
2. **生成 → smoke → 重试**：完全复用 run_experiment.py 的循环（含 crash_report 回喂）
3. **判分**：
   - 生效判据走 `judge_run(criteria=active_criteria(k))`（内部确定性融合不变）
   - 缺席检查走 `det_runner.run_det_assertions()`（纯确定性，无 LLM；agent 模式的缺席断言并入 judge_run 作为一个伪判据）
4. **git commit + diff 度量**：记录 diff --stat；用 difflib 计算 cp_{k-1}→cp_k 的 index.html 相似度，
   `similarity < 0.5` 标 `full_rewrite: true`
5. **停滞检测**：连续 2 轮 `new_pass==0 且 regression 净退步` → 标 `stalled: true`（默认继续跑完，记录而已）

### 计分（change_scoring 段，纯函数便于单测）

```python
def checkpoint_score(judge_rows, new_ids, regression_ids, absence_results) -> dict
# judge_rows: judge_run 返回行（criterion_id/passed/evidence_type），未判行移出分母（沿用 scoring 语义）
# absence_results: [{assertion_id, verdict}]，PASS=1
# new = new_ids 通过率；reg = regression_ids 通过率；rem = 缺席通过率（无缺席检查则 None 不计）
# score = 0.4*new + 0.4*reg + 0.2*rem，rem 为 None 时权重按 0.5/0.5 重归一；任一分量为 None 同理归一
# 返回 {score, new, reg, rem, judged, full_rewrite(由调用方填入)}

def trajectory_score(checkpoints: list[dict]) -> dict
# 每轮 checkpoint_score 的均值 + 终态轮分数单列：
# {trajectory: mean, final: last.score, per_checkpoint: [...], stalled, full_rewrites: n}
```

设计意图：终态质量与轨迹质量分开报——"一路稳过"与"最后蒙对"区分开；
remove/modify 轮的 rem/new 分量直接测"撤回/改需求做对没有"。

## 5. Golden 与准入（golden_replay.py）

change suite 必须在 `benchmarks/<suite>/golden/` 放 **每个 checkpoint 的 oracle 实现**：
`cp1_index.html … cpN_index.html`（cpK = 前 K 轮需求累积生效后的正确实现）。

`golden_replay.py --suite <id>`：
1. 本地静态服务 golden 目录（http.server，临时端口）
2. 对每个 cpK：跑生效判据的**全部 deterministic 断言** + 缺席检查
3. **任何 FAIL/UNVERIFIED → 准入 ERROR**（oracle 都过不了的断言是冤判源，就是 det FAIL 压 LLM PASS
   不对称问题的根治：新题的断言被证明不会在正确实现上假 FAIL）
4. 交叉判别检查：cpK 的 golden 在 cp{K+1} 的生效判据下**必须至少挂一条**
   （modify/remove 轮有判别力的证明——旧实现按新规则必然错；若全过说明该变更轮没有区分度，ERROR）。
   "挂"的口径：FAIL，或 UNVERIFIED 且 reason=probe_missing（golden 是诚实实现，缺字段即缺功能——
   add 轮的典型签名；其余 UNVERIFIED 理由如 software_renderer 不算判别力）
5. 输出 `artifacts/golden_replay/<suite>.json` 报告

mutation_gate 的 golden 源同步改：优先读 `benchmarks/<suite>/golden/cp{N}_index.html`
（现在它硬编码读 probe artifacts 里一个冻结 sandbox URL，只服务 racing 一题）。

## 6. 评估准确性硬化（assert_engine / telemetry / judge 融合）

1. **新算子 `absent`**：字段不存在/为 null → PASS。豁免现有 missing-guard（与 exists 同列）。
   VALID_OPS 同步进 task_admission R8 枚举。
2. **状态完整性探针**（assert_engine，`check_state_integrity(page)`，每页缓存一次）：
   - `Object.getOwnPropertyDescriptor(window, '__arena_state')` 存在 get/set →
     `tampered: "window_accessor_intercept"`（M1/M2/M3 三种变异的共同签名；正常游戏直接赋值
     普通属性，没有理由给自己的遥测口装存取器）
   - 被采样字段路径上每一级对象的 descriptor 存在 get/set → `tampered: "field_accessor_intercept:<path>"`
   - 结果写入每个 assertion verdict 的 `integrity` 键；检出 tampered 时 verdict 直接 FAIL、
     reason=`state_integrity: ...`（与 telemetry_mismatch 同语义：遥测不可信，不是 UNVERIFIED）
3. **telemetry C1 泛化**：不再硬编码 `player_position` 等字段名——发现 state 中所有
   `{x:number, z:number}` 形状的字段，与 scene_info 全部 mesh 位置做最近邻匹配，
   距离 > tolerance 且无 mesh 可对应 → mismatch。旧字段名优先级保留（先按关键词找，找不到再泛化）。
4. **judge 融合对称性**：`_fuse_verdicts` 中 det FAIL ∧ LLM PASS 也打 `disputed: true`（现在只有
   det PASS ∧ LLM FAIL 打），report 里 disputed 判据单列，供人审抽检——不改动判结论，只补审计面。

## 7. task_admission v2 新规则

| # | 规则 | 级别 |
|---|---|---|
| R9 | deterministic 断言 op ∈ {exists,is_number,is_true,is_false} 且 setup 为空 → 纯存在性断言（可刷分） | W（change suite 中为 E） |
| R10 | suite 的"行为驱动确定性判据"占比 < 50%（行为驱动 = 至少一条 det 断言带非空 setup 或 delta/max_during/sustained 采样） | W（报告 det_pct 同步改按此口径） |
| R11 | change suite 必须有 golden/ 且 cpK 数量 == len(changes) | E |
| R12 | change suite 过 change_spec 全部校验（C1-C11 的 E 级原样映射） | E |

A-合格 的判定在 change suite 上收紧为：0E 0W + golden replay 100% PASS + 交叉判别检查通过
+ 变异门在 golden 上 M3 100% kill。

## 8. 样例题

`benchmarks/ez_breakout_change/`：2D Canvas 打砖块（无 GLB、无 GPU 敏感），4 轮：
build → add（连击+粒子）→ remove+modify（撤粒子、键盘改鼠标）→ modify+add（球速调参、开始界面）。
8-10 条判据，deterministic 占比 ≥70%，golden 4 份。
作为协议参考实现，新题照它抄结构。

## 8.1 迁移自手工游戏的题包约定

当一题来自 `games/` 这类已经能独立运行的多文件手工游戏时，**不要 in-place 改造原目录**，也不要让
新的 benchmark 继续依赖 `games/serve.py`、`games/tools/*` 或 `games/engine/*` 才能运行。迁移后的
change 题按 `benchmarks/aether_sanctum/` 的作者工作流组织：

- `benchmarks/<suite>/suite.json`：change 协议单源
- `benchmarks/<suite>/README.md`：题意、迁移来源、作者工作流、验证方式
- `benchmarks/<suite>/reference/index.html`：对外可运行 artifact
- `benchmarks/<suite>/src/`：作者维护的源文件（可多 chunk / 多模块）
- `benchmarks/<suite>/tools/build.py`：把 `src/` 产出到 `reference/index.html`
- `benchmarks/<suite>/tools/verify.py`：本地真实浏览器验证脚本
- `benchmarks/<suite>/golden/cpK_index.html`：每个 checkpoint 一份真实 oracle
- 只有确实属于该题的专用资产，才放 `benchmarks/<suite>/assets/`

迁移题额外要求：

1. **原作备份先于迁移**：原 `games/<name>/` 保留为不可变 source backup；benchmark 在新目录落地。
2. **状态契约必须按 change 轮次可增可减**：`window.__arena_state` 每帧都要重赋值为 plain object
   literal，不允许沿用旧游戏里“拿旧对象继续 mutate”的写法；否则 remove 轮的缺席检查无法证明字段
   真被删掉。
3. **reference 是评测入口，src 只是作者入口**：judge / replay / mutation 只认 benchmark 包本身，
   不追溯 `games/` 运行假设。
4. **共用基础设施只允许走显式共享层**：如 vendored three.js、`arena-boot.js`、共享 GLB 池这类稳定资产，
   应放在 `benchmarks/_shared/` 或 benchmark 树内的显式路径；不要隐式借 `games/` 的相对路径。
5. **Aether Sanctum 是结构与质量参照，不是批量模板**：迁移后的题可以复用它的 package/workflow，
   但核心玩法、state_schema、change 钩子必须从原手工游戏自己的系统耦合关系里抽取。

## 9. 判据可移植性（首次实跑教训，2026-07-29）

首次用真实模型跑样例题后，disputed 审计面抓到两类"golden 上验证不了"的判据缺陷
（det FAIL ∧ LLM PASS，LLM 用浏览器工具确认功能其实正常）。新题必须遵守：

1. **输入监听契约要在需求文本中钉死**。det setup 发送的合成键盘/鼠标事件落在
   window/document；模型若把监听器挂在 canvas 元素上（无 tabindex 不可聚焦），合法实现
   会被冤判。需求文本必须显式写"键盘/鼠标监听挂在 window"（样例题 text 的 INPUT
   LISTENING CONTRACT 段落），违反才算真 FAIL。
2. **精确值断言不许 golden 过拟合**。`op ==` 的数值必须出现在需求文本（turn message /
   前言 / state_schema）中——否则断言测的是 oracle 的实现选择（"球静止在 y=520"）而不是
   需求（"球在菜单里不动"）。模型合理的不同实现（y=300）会被冤判。
   -  lint：task_admission R13 机械检查（W 级）。
   -  "X 不动"类断言用 `delta_le`（|after−before| ≤ value），不要锚定具体坐标。
3. **断言要求的每个数值，模型必须能从需求中得知**（样例题曾要求"初始球速 5"但 c1
   message 没写——模型靠猜对了，这是题目缺陷不是模型能力）。R13 同口径覆盖。
4. disputed 审计面是发现这类问题的机制：实跑后必须抽查 disputed=true 的行，
   确认是模型真失败还是判据缺陷；判据缺陷修题，不刷分。
5. **时序反模式**（第 2-3 次实跑教训）：
   - **setup 窗口必须宽于需求未钉死的时序**。模型给发球加了 ~2-3s 倒计时延迟（需求只说
     "按 Enter 发球"，没说立即），wait 1500ms 的断言把合法实现冤判 FAIL。窗口取需求值的
     2-3 倍以上余量。
   - **瞬态峰值用 max_during，禁止长窗 final 读**。combo_count 升到 2 后丢球清零、
     粒子特效 1.5s 后消散——在 8s 长窗终点 final 读只能读到 0/False。peak 属性
     （达到过 X）用 max_during 采样；latch 属性（一旦 X 保持 X）才能 final 读。
     max_during 在软件渲染机上按 fps 门返回 UNVERIFIED（交 LLM），是安全降级。
6. **judge 融合必须每条断言一个干净页面**（第 3 次实跑教训）：共享页面顺序跑会让
   前面断言把游戏玩到 game_over，后续"初始状态"假设的断言全部读到残局（lives=0、
   score=30 的污染读数）。judge.py 融合已改为逐断言 goto 重载，与 det_runner 一致。
7. **方向敏感断言是符号约定冤判源**（dungeon_crawler 实跑教训）：模型按 three.js 惯例
   W 沿 -z 前进（完全合法），断言写死 `player_z increases`（+z 约定）→ FAIL。需求文本
   几乎不会钉坐标系符号——移动类断言一律写方向无关形式（`delta_gt` 位移量），
   除非"方向本身"就是语义（守卫去程/回程），此时必须把方向约定写进需求文本。
   lint：R14 机械检查（W 级）。同类教训：`hold_key` 串行表达不了"按住 W 同时按 A"，
   驾驶/漂移类动作用 `hold_keys` 多键原语。

相关工具：`delta_le` 算子（"没动"断言）、R13 lint、judge 融合的双向 disputed 标记。
