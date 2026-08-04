# 自动准入 runbook（给 coding agent 的任务说明书）

> 用法：人把题的 `suite.json`（含评分点）造好后，把下面这段话连同题目 id 交给任意
> coding agent（Kimi CLI / qwen / codex 等，在仓库根目录跑）：
>
> ```
> 请按 probe_longhorizon/AUTO_ADMIT_PROMPT.md 的流程，把 benchmarks/<题目id>/ 推到
> 准入链全绿。题目设计意图：<一段话——这是个什么游戏、每轮变更想测什么、
> 评分点各自想抓什么行为>
> ```
>
> 本文件就是流程本身。agent 读完再动手。

---

## 你的目标

让 `.venv/bin/python probe_longhorizon/admit_chain.py --suite <题目id>` 跑到
"门 1–4 全绿"，并且 golden 是**真实可玩的 oracle**，不是应付门的占位桩。

## inputs（人已经给你的）

- `benchmarks/<题目id>/suite.json`：多轮需求（changes）+ 评分点（criteria/assertions）
  + 状态契约（state_schema）。**语义（测什么）是人定的；结构（怎么登记）可能不合规，
  合规化改造是你的工作（见下面"三级授权"）。**
- 一段话的设计意图。

## 你要写的

`benchmarks/<题目id>/golden/cpK_index.html`（K = 1..len(changes)）：cpK = 前 K 轮
需求累积生效后的**正确实现**，单文件、可直接在浏览器玩。

Golden 硬规则（违反任何一条，门会打回来，别侥幸）：

1. 技术栈：three.js r185 importmap 指向 `/assets/_shared/three/...`，无 CDN、无随机
   （`Math.random` 禁用——一切时间表/位置/参数钉死，与需求文本一致）。
2. 键盘/鼠标监听一律挂 `window`（suite.json 的 INPUT LISTENING CONTRACT）。
3. `window.__arena_state` **每帧重赋为新的 plain object literal**，字段严格按
   state_schema；撤回（retired）的字段在对应 cp 里**必须不存在**——对象、行为、
   死代码都不许留。
4. 不许对 `__arena_state` 或其任何字段用 defineProperty / Proxy / getter/setter
   （完整性探针抓到直接判 FAIL）。
5. 需求钉死的数值（速度、键位、时间表、坐标）精确兑现。golden 错一分，
   所有模型被冤枉一分。
6. 参照 `benchmarks/lane_dodger_3d/golden/cp1_index.html` 的写法（真实题的最佳范例）。

## 执行循环

```bash
.venv/bin/python probe_longhorizon/admit_chain.py --suite <题目id>
```

挂了会停在某一门并打印诊断。按诊断修，重跑。循环到全绿。诊断的读法：

| 门 | 典型失败 | 修哪里 |
|---|---|---|
| 1 lint | E/W 带规则号 | 多数是 suite.json 结构问题（缺 taxonomy、判据没恰好引入一次、schema 键不齐、turn 接线错）→ **A 级改动，直接修**（见下）；到 `TASK_STANDARD.md`（R 规则）/ `CHANGE_PROTOCOL.md`（C 规则）查规则含义 |
| 2 replay | `probe_missing` | golden 没暴露字段 → 修 golden；需求没要求这字段 → 判据越界，见"判据缺陷" |
| 2 replay | `op_failed` | 先核对 golden 是否符合需求文本；符合则是断言阈值/时序窗问题 → 判据缺陷 |
| 2 replay | `evaluation_inconclusive` | `sampling:"delta"` 配了普通算子 → 判据缺陷，换 `delta_gt/delta_le/increases` |
| 2 replay | 交叉判别全过 | 变更轮没有区分度 → **题的问题，上报人**，不要改断言糊过去 |
| 2 replay | `software_renderer` / `fps_too_low` | 环境降级，重跑，别改题 |
| 3 变异门 | M3 幸存 | 断言可被假遥测骗过 → 判据缺陷（缺行为驱动），见下 |
| 3 变异门 | M4/M5 幸存 | 预期诊断项，不算失败，不用管 |

## 改动 suite.json 的三级授权

**A 级 · 结构合规化（直接改，最终汇报里列清单即可）**——不改变"测什么"，只修"怎么登记"：

- 补 / 修 `taxonomy` 块（R15；`counted_in_116` 保持 false，留给人类过审后翻）；
- 修判据引入接线：没被任何轮引入的判据补进语义上所属的 turn、被引入两次的去重、
  retire/replace 目标对齐（C1–C4）；
- 补 `state_schema` 缺的键、对齐 introduced/retired 字段（C5/C6/C11）；
- 修防泄漏：message 提到未来轮字段/功能时，改写措辞（不改需求含义，C10）；
- remove 轮缺双份缺席证据的，补上撤回字段或行为级 `absence_assertions`（C7）。

**B 级 · 测量语义调整（可以改，最终汇报里显著标注 + 逐条理由）**——
确认是判据本身有问题才改，**默认不许动判据来迁就 golden**：

- 断言要的数值需求文本里没有（模型无从得知）；
- 时序窗卡死了合法实现（需求没钉死的时序，窗口按需求值 2–3 倍放宽）；
- 方向符号写死（`z increases` → 改 `delta_gt`）；
- sampling 与算子不匹配（`delta` 必须配 `delta_gt/delta_le/increases`）；
- 纯存在性断言（`is_number` 且无 setup）升级为行为驱动（加 setup 或换 delta 采样）；
- 后续 checkpoint 新增门槛（如开始界面）导致旧 setup 失效的，replace 该判据补前置动作。

**C 级 · 设计性缺陷（不许改，停手上报）**：

- 变更轮没有区分度（交叉判别全过）——题的问题，回去找人改题；
- 需求自相矛盾、评分点测的是系统评不了的东西（美学/手感/长操作链/pointer lock）；
- 需要发明新测量（加全新评分点、改需求语义）才能合规的。

改完 suite.json 所有门产物自动过期，重跑 `admit_chain.py` 即可（它从门 1 重跑，很便宜）。

## 停止条件

- ✅ `admit_chain.py` 输出"门 1–4 全绿"→ 汇报：各门结果、A 级结构修复清单、
  B 级判据改动（逐条理由）、剩下的人审步骤。门 5（人审签字）不属于你，留给人类。
- ❌ 循环 5 次仍卡同一门，或发现 C 级设计性缺陷 → **停下来上报**，列出证据，
  不要硬凑全绿。

## 纪律

- 浏览器串行：同一时刻只跑一个 replay/mutation（`admit_chain.py` 内部已串行，
  你别再并行起别的门）。
- 不许新建/修改 `<题目id>` 以外的任何已有 suite 目录。
- 验证 golden 可玩：起 `python -m app.main` 后访问
  `http://localhost:8400/assets/<题目id>/golden/cpK_index.html`，或在汇报里附
  每份 golden 的自测结论。
