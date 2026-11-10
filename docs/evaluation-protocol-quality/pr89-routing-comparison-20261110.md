# PR89 与当前评估路由的定点比较

审计日期：2026-11-10。比较对象固定为真实 PR89 merge
`d47b29b3ddfe502788f366f991fd5a1ac2d210fa` 与修复前 HEAD
`f9b8c8021f1854c3a6d6070556a7cde2f83b549b`。本报告只读 Git 对象并执行离线纯函数复现；
没有运行模型、浏览器或评分，也没有修改题目、旧报告、冻结规范及实现文件。
验收目标是区分 LLM 拆分、诊断证据路由、formal 场景计划与准出读取中的分类责任，并给出可复现的引入提交。
主体记录修复前的固定比较；随后完成的修复与验证见文末及链接报告。

结论：PR89 的拆分分类来自 LLM 输出的结构化 `dimension`，没有这里讨论的
`classify_claim()` 词面分类器。当前分支后来添加了 regex 分类，并让它承担了旧导入维度赋值、
诊断路由否决和 formal source-only 证据否决三种职责。准出 reader 又重算这些路由，
因此影响不止于诊断提示。应移除这些语义决策职责，同时保留证据 AND/OR 完整性、
原生取证、独立判定及归档身份校验；不能整体回退 PR89 后的改进。

**基线身份与时间。**

通过 `gh pr view 89 --json mergedAt,mergeCommit` 核对的 GitHub `mergedAt` 为 `2026-11-04T17:50:48Z`。
真实 merge 的 Git commit 时间是 `2026-11-05T01:50:47+08:00`
（UTC 为 2026-11-04 17:50:47）；这是两个不同来源的时间字段。

真实 merge 不是当前分支 `codex/evaluation-practical-fixes` 的祖先：
`git merge-base --is-ancestor d47b29b3 f9b8c802` 返回 1。
当前历史中同标题的 merge 是 `0cfa7089e153be432ddb0ae9525d1c3514fd0cb1`，
它与真实 merge 的整个 tree 都是
`961328d1edb31500938586a413c50e538a3dbbac`。
因此两者代码内容相同，可以比较真实 PR89 内容，并沿当前分支的 `0cfa7089` 后续提交追溯引入点；
不能把不同 commit ID 写成同一个祖先。这里未推断历史重写原因。

**各条链路的职责差异。**

下表行号均指相应固定提交的 Git blob，不指可能正在修改的工作树。

| 环节 | PR89：`d47b29b3` | 修复前：`f9b8c802` | 判断 |
| --- | --- | --- | --- |
| LLM 原子拆分 | `rubric_decomposition/schema.py:109–131` 将 `dimension` 定义为 `LOGIC/VISUAL`，验证视觉项具有 image/video；service 调用模型、验证并保存输出 | `rubric_decomposition/service.py`、`prompt.py`、`rubric_design/direct_authoring.py` 与 PR89 字节相同；schema 新增 audio、image temporal role 等 | LLM 拆分本身没有被替换成 regex。不要重写这条已存在的语义生产链 |
| 新拆分的 CLI 后处理 | `scripts/author_atomic_rubrics.py:49–53` 报告 authoring/specification | `scripts/author_atomic_rubrics.py:51–57` 额外调用 `plan_specification()` 生成 `evaluation-plan.json` | 新 LLM 规范也进入了 regex 可否决的诊断 planner |
| 旧拆分转换 | 不存在 `scripts/import_legacy_decomposition.py` | `:14–26` 保留 expect/when/do/evidence，但 `:19` 用 `classify_claim()` 决定 VISUAL，否则 LOGIC | 这里确实由 regex 生成维度；分类不明也被写成 LOGIC |
| 结构化证据选择 | 没有独立的 `scripts/evidence_routing.py`；formal 已有 common/alternative evidence 处理 | `evidence_routing.py:58–106` 冻结合法 OR 分支，保留全部 common AND，按所需通道选路线 | 这一层本身不按视觉/非视觉文字分类；应保留 |
| 诊断规划 | 不存在 `scripts/plan_evaluation.py` | `:70–95` 按 expected/observable 的 regex 分类；`:137–151` 可改 route 为 unsupported；`:176` 相应关闭 static_code_required | 这不是仅风险提醒；selected_evidence 可保持原样但能力结论被覆盖 |
| formal 场景生成 | `scene_harness.py:1890–1911` 调用 build 模型生成 `Plan`，校验覆盖，再独立 review | `scene_harness.py:2263–2284` 仍是同一类 LLM build/review 流程，增加更严格身份及证据校验 | `atom-evaluation-plan/v1` 不是 formal `Plan`；不能声称正式场景动作由 regex 分类器生成 |
| formal source-only guard | `atomic_scene.py:599–603` 拒绝非 LOGIC、throughout 或 temporal_mode；“explicitly static”也写在 prompt | `atomic_scene.py:867–873` 用时序字段加 `classify_claim()` 判断 source-only 是否允许 | 当前正式证据验收直接依赖词面分类；旧 guard 也不足以证明任意 LOGIC 项都是静态事实，不能原样回退 |
| formal rendered evidence | `atomic_scene.py:614–639` 部分规则直接按 dimension 决定图像及 temporal basis | 当前按被选中的 evidence obligations、image proof/context 等约束真实证据 | 从标签转向证据契约是应保留的改进 |
| 准出 reader | 不存在 `app/services/release_artifacts.py`；已有 formal evidence contract，并非当时毫无准入 | strict `:495–499`、practical `:842–846` 均调用 `verified_plan_rows()`；`:295–302` 拒绝 unsupported 的二元结果 | reader 会重算分类路由，可能否决已经完成的正式取证；修复必须覆盖这里 |

`evidence_routing.py:17–20` 的 regex 只识别显式 legacy unresolved ID 加 `other` 占位，
不是视觉/非视觉分类。`scene_harness.py` 中内嵌资产、模块 import 的 regex 也不是该问题，
不应作为本次修复对象。

**引入及扩展提交。**

时间为 Git 提交记录中的 `+09:00`，不是 GitHub PR 合并时间。

| 当前分支提交 | 时间 | 相关改变 |
| --- | --- | --- |
| `62eb548848fa3f4468200dc8872024710d8acd24` | 2026-11-08 01:32:03 | 首次增加 `plan_evaluation.py`、`evidence_routing.py`、旧导入器和 release reader。`classify_claim()`、geometry/audio/code-only 路由否决，以及导入器 regex 维度赋值已经存在；新增 author CLI 后处理把新规范接入 planner |
| `7c7064d0c143f4393dd0d820775f83cac038eca8` | 2026-11-08 03:52:25 | `atomic_scene.py` 首次 import `classify_claim`，替换 source-only guard 的 dimension 判断；同次提交改进明确 OR 分支、common AND、unsupported 元数据保留及正式通道校验。两类职责要拆开处理 |
| `810c2d07c020a808a967313f8ba2e7954a035663` | 2026-11-08 16:10:14 | 缩小“刻印”等 geometry 匹配并加入 `TEMPORAL_OBLIGATION` 风险识别；属于已有分类器的补丁，未移除语义否决权 |
| `990f33bc0bd6c9a051db08a1928ac5d8cd718091` | 2026-11-08 18:25:31 | evidence routing 保留 image 的 proof/context 角色及分支要求；这是结构化证据改进 |
| `285eb8465d37d11c3aba18e07632d011c8fc09ec` | 2026-11-08 23:36:22 | 继续扩充 geometry 排除范围和 temporal regex；增加空父项检查。空范围防护应保留，词面例外不应继续承担路由权威 |
| `da6020b8e0a639b67565c28a032f8bd2cd022d5e` | 2026-11-09 12:47:51 | 用 temporal regex 代替 observation.clock 的分类判断，并在 `scene_payload.project_single_image_material()` 中借它决定是否进行单图输入投影 |

最后一项是独立的传输边界：`scene_payload.py:90–96` 的 regex 命中会保留完整材料、
阻止单图投影，不直接生成 VISUAL/LOGIC 或改 route。若目标是“regex 只作提示”，这个调用也需
由结构化时序事实替代或显式列为尚未迁移的保守传输规则，不能遗漏后声称语义 regex 已全部退场。

**真实归档原子的最小复现。**

样本是当前提交中既有真实归档 fixture 的 `T001-02`，
原子 ID `T001.cp6.C6#6.a01`，不是为本报告新写的“原始题”：

- 归档规范：`group7/group7-opus55/specs/T001-cp06.json`。
- 归档文件 SHA256：`8852fe68ec3b016d767a4c43db624c3f2f130d63dfd6c2adce7f4678ec1e8ee2`。
- fixture：`tests/fixtures/real_rubric_routing_audit_20261108.json`，
  SHA256 `0739b7b7a17e0b974e64d8c22abe20865f0319b45bdc1bdb0cde736820a330d2`。
- expected：`按 R 后 1 秒内，玩家回到新加载时的出生位置；未复位不符合。`
- observable：`玩家重开后坐标`；evidence：`state + image + code`。
- condition 已要求玩家离开出生点且记录首次加载的出生位置；本例没有以源码代替运行取证。

以下结果直接加载 `f9b8c802` 的代码 blob 执行，不受工作树后续修复影响。
“位置”行只是在内存中替换 observable 的同义词，不是修改原始标准或增加新的真实样本。

| 输入 | evidence_selection 基础路线 | claim_type | verified route | selected_evidence | static_code_required | ready_for_evaluation |
| --- | --- | --- | --- | --- | --- | --- |
| 原始“玩家重开后坐标” | runtime_state | exact_geometry | runtime_unsupported | code,image,state | false | false |
| 内存对照“玩家重开后位置” | runtime_state | quantitative_runtime | runtime_state | code,image,state | true | true |

原始 evidence 没有 geometry 通道要求；分类器仅凭 observable 的“坐标”给它增加了
geometry 能力缺口。这证明同义词触发了硬路由分歧，不证明游戏通过、测量已充分，
也不把诊断 route 的结果等同于 formal scene 的实际 verdict。
在准出 reader 中，前者的非 UNKNOWN 结果会被 `:296` 拒绝；
由于 selected_evidence 没有 unsupported kind，它也不会自动进入 `:249–251` 的
“不可用通道免执行 disposition”。报告未伪造完整归档包去重跑 reader。

可在仓库根目录离线运行：

```bash
PYTHONDONTWRITEBYTECODE=1 python - <<'PY'
from copy import deepcopy
from pathlib import Path
import json, subprocess, sys, types

rev = "f9b8c8021f1854c3a6d6070556a7cde2f83b549b"
def blob(path):
    return subprocess.check_output(["git", "show", f"{rev}:{path}"])

pkg = types.ModuleType("scripts")
pkg.__path__ = []
sys.modules["scripts"] = pkg
for name in ("evidence_routing", "plan_evaluation"):
    path = f"scripts/{name}.py"
    module = types.ModuleType(f"scripts.{name}")
    module.__file__ = str(Path.cwd() / path)
    sys.modules[module.__name__] = module
    exec(compile(blob(path), f"{rev}:{path}", "exec"), module.__dict__)

rows = json.loads(blob(
    "tests/fixtures/real_rubric_routing_audit_20261108.json"))["cases"]
row = next(r for r in rows if r["sample_id"] == "T001-02")
router = sys.modules["scripts.evidence_routing"]
planner = sys.modules["scripts.plan_evaluation"]
for observable in ("玩家重开后坐标", "玩家重开后位置"):
    atom = deepcopy(row["atom"])
    atom["template"]["observable"] = observable
    spec = {"detailed_rubrics": {"rubrics": [
        {**row["parent"], "atoms": [atom]}]}}
    plan = planner.plan_specification(spec, "offline-repro")
    verified = planner.verified_plan_rows(spec, plan)[atom["id"]]
    print(json.dumps({
        "observable": observable,
        "base_route": router.evidence_selection(atom)["route"],
        **{k: verified[k] for k in (
            "claim_type", "route", "selected_evidence", "static_code_required")},
        "ready_for_evaluation": plan["ready_for_evaluation"],
    }, ensure_ascii=False))
PY
```

**迁移边界：保留改进，撤销词面决策权。**

1. 保留 LLM 输出并经审核冻结的 dimension、原始引文、conditions、trigger、expected。
   新规范继续用既有语义生产与审查链。旧规范有明确维度就保留来源；缺失或含混时显式待审，
   不因 regex 未命中就默认 LOGIC，也不把 legacy diagnostic 文件冒充生产规范。
2. route、selected_evidence、分支身份和 static_code_required 由结构化证据契约与真实能力
   决定。保留 common AND、完整 OR、未知 kind 校验、显式 unsupported 通道和空父项防护。
   移除 regex 对 dimension、route、selected_evidence、static_code_required、
   readiness 和准出能力判定的直接写入/否决权。关键词可以输出建议，但建议不能再经
   downstream risk gate 悄然恢复硬否决权。
3. source-only 防护必须迁移，不能删除。用审核冻结的结构化“静态声明/运行事实/渲染事实”
   或等价证据授权字段区分静态源码检查与运行证明，并保留 throughout/temporal_mode 校验。
   未声明新字段的旧 source-only 项仍由既有语义 review/judge 检查：实际语义与证据不符才
   保留 UNKNOWN，不因缺字段就把旧规格整体阻断。不能把“只有 source”循环论证成
   “允许仅靠 source”。直接恢复 PR89 的 `dimension == LOGIC` 条件同样不足。
4. formal build/review 继续产生完整原生动作、前提、阶段、时间窗与 atom/case 绑定；
   无法建立的 acquisition 进入明确 unplannable/UNKNOWN。保留新增的 native phase、
   pre-input window、实际输入时长/响应时限、真实 source hash/line 校验、禁止注入结果、
   独立重复、兄弟用例作用域和证据身份校验。这些并不依赖自然语言 regex 分类。
5. reader 与 planner 共用上述结构化规则；继续重算证据义务、防止调用方篡改路由或省略
   common evidence。更换规则后用版本化迁移区分旧 evaluation-plan，不能因 frozen spec
   未变就信任旧 regex route，也不能悄悄覆盖旧运行结果。重验保留原始 verdict 与来源。
6. `scene_payload` 的单图投影保留归档不变、投影可追溯及 source 不替代 image 的边界；
   时序适用性改读结构化标记。数据解析、资产识别及显式占位符识别用的 regex 不属于
   视觉分类职责，无需一并删除。

建议的定点验收是：真实 T001 同义词对照不再改变硬路由；显式 geometry/audio/video
通道缺失仍隔离；common/OR 及 proof/context 不丢失；真正静态 source-only 可核验，
运行/渲染 source-only 仍不能通过；旧缺失语义授权明确待审；strict/practical reader
与 formal guard 使用同一结构化授权。上述是迁移验收目标，不是本报告已完成的修复测试。

**离线历史核验命令。**

```bash
git show -s --format='%H %P %T %cI %s' d47b29b3
git show -s --format='%H %P %T %cI %s' 0cfa7089
git merge-base --is-ancestor d47b29b3 f9b8c802
git diff d47b29b3 0cfa7089 -- \
  app/services/atomic_scene.py app/services/scene_harness.py \
  app/services/rubric_decomposition app/services/rubric_design/direct_authoring.py
git log --reverse --format='%H %cI %s' -S 'def classify_claim' \
  f9b8c802 -- scripts/plan_evaluation.py
git log --reverse --format='%H %cI %s' \
  -S 'from scripts.plan_evaluation import classify_claim' f9b8c802 -- \
  app/services/atomic_scene.py scripts/import_legacy_decomposition.py
git show 62eb5488:scripts/plan_evaluation.py
git show 7c7064d0 -- app/services/atomic_scene.py scripts/evidence_routing.py
git show f9b8c802:app/services/release_artifacts.py
```

审计范围限于上述直接链路及一条既有归档回归样本；没有全库准确率、误分类比例、
游戏得分或生产准出已通过的结论。

**随后实施的修复。**

本次没有回退 PR89 后的评估工程。原有 LLM 拆分／独立 review 增加 `claim_type` 声明，
旧原子缺失时不回填；程序读取冻结证据选择 route，不再从自然语言猜维度、能力或时序风险。
源码引用、共同 AND、完整 OR、输入与图像验证、重复判分及归档身份仍保留。
单图投影改读显式时序字段；选定 OR 分支后的行、汇总及 readiness 同时重算。
特殊 `source_proven_missing` FAIL 也检查明确语义与证据合同是否冲突，
使执行入口与准出读取器一致；有效的源码缺失证明仍保留。

修复后逐项重放既有六题24个原子，相对 `f9b8c802` 只有 T001-02 改 route：
`runtime_unsupported` → `runtime_state`，并恢复原合同已有的源码伴随义务。
T108-04 在该基线就已经是 `runtime_state`，不计为本次修复。
所有原子哈希、证据集合与分支保持原样；13项风险标签有变化，因为不再从文字补猜。
这些是路由机制验证，不是24个新增在线准确率样本。

完整结果与兼容限制见 [分类修复报告](regex-routing-audit-20261110.md)。
动作规划诊断 helper 的 regex 与12动作限制不在本次修改范围，不能据此宣布其已经修好。
