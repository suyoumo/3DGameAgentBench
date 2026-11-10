# 视觉／非视觉分类：历史正则问题与已实现修复

审查与修复日期：2026-11-10。下文历史审计的代码基线为 `f9b8c802`；当前修复位于 `codex/evaluation-practical-fixes` 工作分支。

**分类修复已实现：语义由现有 LLM 作者和独立复核处理，route 只按冻结证据选择。**
`dimension` 仍由 LLM 生成；`AtomicRubric` 增加可选六类 `claim_type`，
新生成提示要求显式声明，review 检查完整语义。没有新增一次分类模型调用。
旧字段缺失不猜测、不默认静态，也不回填旧规格或历史分数。

小型生产拆分验证已完成：8次 Step-5 调用、16个新原子，均有显式分类。
对照验证了文字、声音和静态源码的区别，但也发现作者仍会写出过强的证据合同，
独立 review 没有全部发现。因此不宣称总体准确率已改善。动作 regex helper 本轮未修，
不能把本次分类修复称为“删除了所有 regex”。

## 当前实现与兼容边界

| 部位 | 本轮已实现行为 | 保留的边界 |
|---|---|---|
| 原子生成与独立复核 | 作者理解完整要求后声明 dimension／claim_type；拆分、修订、direct author/review、hidden author/audit 均覆盖相同规则 | 六类为 static_fact、runtime_behavior、visual_appearance、quantitative_runtime、exact_geometry、audio_behavior；复核不是形式证明 |
| 通道计划 | `classify_claim` 保留兼容名称，只读显式声明；route 来自共同证据与选定替代分支，不再按自然语言命中改成 unsupported | 显式语义与证据不相容时记录缺口；声明不能替代证据或放宽契约 |
| 旧格式导入 | 只保留合法且明确的 dimension／claim_type；缺 dimension 为 null，缺 claim_type 不补写 | 不能把缺声明解释为 LOGIC、static_fact 或语义通过 |
| 旧规格序列化 | claim_type 为 None 时省略，保持旧原子的序列化形状 | 不静默迁移冻结规格、缓存或历史判词 |
| 正式原子校验与既有 judge | 显式语义、时序元数据及完整合同共同约束源码证明；judge 继续审查 source-only 的实际含义 | 源码不能独自证明真实运动、画面、声音或运行时序；缺旧标签本身不阻断全部旧题 |
| 单图传输投影 | 只读取明确的 throughout／temporal_mode，不再从文字猜时序 | 旧时序字段不完整时保留完整材料；不凭缺失字段删除证据 |
| AND／OR 与证据验收 | 保留共同 AND、明确选定的完整 OR 分支、真实图像、输入窗口、源码引文与哈希校验 | 混合 image＋state 仍须图像；路由支持不代表已经取得充分证据 |

计划中的 `declared_evidence` 是旧原子缺声明时的兼容占位，
并标记 `claim_type_source=unspecified`；它不是第七种作者分类或静态批准。
对于只声明 source 而实际要求运行事实的旧条目，仍由现有语义 review／judge
指出证据或规格不匹配、保留 UNKNOWN，不能将缺字段当作已证明可用。
明确声明的音频、几何等实际不可用证据通道仍保留能力缺口。

## 修复后的实际验证

机器摘要：[llm-routing-validation-20261110.json](llm-routing-validation-20261110.json)。
PR89 原始实现、引入提交与本轮保留范围见 [定点比较](pr89-routing-comparison-20261110.md)。

**离线重放。** 固定 `f9b8c802` 与当前代码逐项比较既有六题24原子，只有
T001-02 从 `runtime_unsupported` 恢复为 `runtime_state`，同时恢复原合同的源码伴随义务。
24/24原子哈希不变，证据集合、选定分支和 dimension 不变；13项风险标签不再由词面补猜。
另外8个对照覆盖中英文 UI 引用、坐标／位置同义表达及真正 audio/geometry 缺口。
T108-04 在 `f9b8c802` 已经恢复 runtime_state，不能算成本轮修复。

**真实 LLM 作者与独立复核。** 使用生产 `decompose_rubrics`，
取归档 T001 重开父项、T016 近台／退台父项原文，另加3个明确标注的合成对照。
未虚构缺失题面或历史，也没有运行游戏。最大并发2；请求与返回模型均为 `step-5-preview`，
temperature=0，max_tokens=65536；top_p/top_k 未发送，记录为 not_sent。

| 输入 | 新原子数 | 分类与路线结果 | 结论边界 |
|---|---:|---|---|
| T001 重开父项 | 7 | 玩家等对象按运行事实分类；粒子按渲染事实；镜头声明 geometry 后被列能力缺口 | 保留七类对象、三种触发与一秒期限；初始状态分量仍缺上下文 |
| T016 近台／退台父项 | 6 | 可见轨迹与快慢未被“位置”等词面自动变成几何；分区字段走实际 state | 一项被作者写成 video-only；可见差异对照仍有遗漏 |
| “音频关闭”屏幕文字 | 1 | visual_appearance → image → native_visual | 没有变成声音要求 |
| 原生按空格后实际提示音 | 1 | audio_behavior → audio → runtime_unsupported | 如实保留当前声音取证缺口 |
| 源码定义 stepGame 函数 | 1 | static_fact → source → static_source | review 发现“定义/声明”弱化，定向修订；已通过的另两项保留 |

共8次调用，129,189 tokens（输入44,088、输出85,101）；并发累计调用825.51秒，
请求跨度466.17秒。原始请求、响应及用量哈希校验无问题。
这不是8次游戏判分，也没有测量分类重复一致率或全库准确率。
`publication=full` 表示该拆分流程已发布父项，不表示游戏整题准出或所有语义都正确。

**仍然存在的问题，不改标签掩盖。** 独立只读审查确认：
T016 的速度项只允许 video，未保留可能充分的带时间戳图像序列；
“行为差异肉眼可辨”因缺量化阈值而放进 unresolved，未充分保留近台／退台对照。
T001 的镜头复位仅声明 geometry，尚无依据排除原生镜头状态的充分证明。
另有轨迹 throughout 与粒子全时窗采样可能加强原标准的疑点。
这些来自 LLM 写出的契约，不再是宿主 regex 覆写。没有为了本轮报告改写这些原答、
替它们补造证据或反复跑到成功，也没有把 `issues=[]` 当作绝对真值。

新增回归还覆盖 OR 分支切换后的汇总、风险与 readiness 同步，
以及 `source_proven_missing` 与准出校验的一致性。
有效的完整源码缺失证明保留无需运行观察分支的窄例外；
普通观察判词仍须明确选择 OR，不能用该例外规避真实运行证据。
旧字段的序列化及规格哈希保持兼容，新 evaluator 指纹与旧判分结果隔离。
最终根目录测试 `python -m pytest -q tests`：**3,541 passed，31 subtests passed**，
无失败；2条依赖弃用警告。测试日志及代码哈希已写入机器摘要。

本机完整实验、调用复核页及独立审查：
`/Users/yuanhang.xiao/Downloads/评估协议优化/llm-semantic-routing-validation-20261110/`。
离线快照与可重放脚本：
`/Users/yuanhang.xiao/Downloads/评估协议优化/action-planning-review-20261110/llm-routing-after.py`。

## 历史实现：哪些地方使用了正则（f9b8c802）

以下表格、反例及复现输出均描述修复前的 `f9b8c802`，不是当前代码行为。
当时基础路由按证据选择，但另一层自然语言正则分类能覆盖路线；
正式场景的源码证据检查也调用了该分类器，影响不只是标签。

| 位置 | 已确认的行为 | 影响边界 |
|---|---|---|
| `scripts/plan_evaluation.py:classify_claim` | 从 `expected + template.observable` 匹配视觉、运行、音频、几何、数字等词 | 没有理解完整条件、触发、引用文本及否定关系 |
| `scripts/plan_evaluation.py:atom_plan` | 将音频／几何命中及部分 code-only 语义冲突改为 `runtime_unsupported` | 会改变计划可执行性及 `static_code_required`；`verified_plan_rows` 保留该结果 |
| `scripts/import_legacy_decomposition.py:import_atom` | 正则返回视觉则写 `VISUAL`，其余写 `LOGIC` | 旧输入的标签也被重新猜测；证据枚举仍原样保留 |
| `app/services/atomic_scene.py:_evidence_gap` | 源码单通道分支调用 `classify_claim` 判断是否实际需要运行证据 | 正式场景也受影响，但不是所有混合证据项都走这一分支 |
| `app/services/release_artifacts.py` | strict/practical 读取器重新校验路线，并拒收 unsupported 的 PASS/FAIL | 可能取证和 judge 已完成，最后在准出读取时拒收；不是自动修改判词 |
| `scripts/evidence_routing.py:evidence_selection` | 按声明的共同 AND 证据及选定 OR 分支选择通道 | 这一层没有使用视觉关键词分类，应该保留 |

在该历史基线上，新拆分的 `dimension` 由模型输出，并非由正则生成；但
`scripts/author_atomic_rubrics.py` 导出后仍调用 `plan_specification`，
所以新规格也可能被后续正则改路由。时序等风险正则还会进入诊断覆盖校验，
不能把它们全部称为不影响评分的提示。

整题 runner 对 Plan 中的 case 执行双判，只有明确声明 geometry/video/audio
等缺失通道的 unplannable 项可以不执行。诊断工具则按 route 直接筛选送评原子。
准出读取器在 `release_artifacts.py:296` 检查二元判词的路线必须受支持，
其 strict/practical 入口分别在同文件约 496、843 行重算并校验路线。
这是当时核对的代码路径；该次审计没有构造完整发布档案重跑准出，也没有声称已有真实发布事故。

`image + state` 被路由到 `runtime_state` 时仍需要图片，不表示截图被丢弃。
视觉与非视觉也不应被强制做成互斥二分类：同一事实可能需要运行状态和图像联合证明。

## 历史反例（f9b8c802）

### 真实归档：一个同义词改变可评估性

来源：[已有原子样本](../../tests/fixtures/real_rubric_routing_audit_20261108.json)，
`sample_id=T001-02`，原子 `T001.cp6.C6#6.a01`。

预期原文：`按 R 后 1 秒内，玩家回到新加载时的出生位置；未复位不符合。`
证据始终是 `code + image + state`。

| 输入 | 分类 | 计划路由 | 需要源码配合 |
|---|---|---|---|
| 原始 observable：`玩家重开后坐标` | `exact_geometry` | `runtime_unsupported` | false |
| 仅在内存中换为：`玩家重开后位置` | `quantitative_runtime` | `runtime_state` | true |

两次基础 `evidence_selection` 都返回 `runtime_state`；两次
`verified_plan_rows` 都保留上表中的不同结果。没有改原文件、权重、证据或标准。
这证明词面可以决定隔离，不证明该原子已有充分实际证据，也不等于已经给出正确判词。
它是混合证据项，不能由此推断正式场景的源码单通道检查也会拒绝它。

最小复现（仅在独立的 `f9b8c802` 代码环境中得到下列历史输出；当前实现不再因这两个同义表达改变 route）：

```python
import json
from copy import deepcopy
from pathlib import Path
from scripts.plan_evaluation import atom_plan

rows = json.loads(Path(
    "tests/fixtures/real_rubric_routing_audit_20261108.json"
).read_text())["cases"]
row = next(item for item in rows if item["sample_id"] == "T001-02")
atom = deepcopy(row["atom"])
print(atom_plan(row["parent"], atom)["route"])  # runtime_unsupported
atom["template"]["observable"] = "玩家重开后位置"
print(atom_plan(row["parent"], atom)["route"])  # runtime_state
```

### 合成探针：误拦截和漏检查同时存在

以下是检查程序机制的构造输入，**不是新增真实跑题或误判率样本**。

| 预期内容 | 声明证据 | f9b8c802 历史结果 |
|---|---|---|
| `界面显示“音频关闭”字样` | image | 误分为音频，路由不支持；旧导入标签为 LOGIC |
| `界面显示“已关闭”字样` | image | 视觉路由；旧导入标签为 VISUAL |
| `摇杆向左时主角朝西迈步` | source | 分类为 declared_evidence，保留源码路由；源码单通道语义保护未报缺口 |
| `按 A 后玩家向左移动` | source | 检出运行行为，改为不支持；正式源码保护也拒绝 |

源码保护检查使用了测试引用，只验证 `_evidence_gap` 的分支行为。
没有执行完整引文验收或模型判分，不能将“未报缺口”说成实际出现了错误 PASS。

## 修复前审计范围与旧测试的局限

只复用了已有六题、24 原子的归档 fixture，逐项比较基础路线和最终计划。
其中一个原子发生正则覆写，即上面的 T001；这不是总体分类错误率。
该次审计没有新增模型调用、浏览器取证或单题打磨；此处不包含后续正在进行的生产拆分样本验证。

修复前的 `test_real_rubric_routing_regressions.py` 保留各原子的旧路线作为回归基线，
也保留了 T001 的不支持路线。此类测试能防止无意变更，
但“与旧输出一致”不能证明分类正确。本轮修复以同义表达、引用文本及真实证据能力为检查目标，
不再增加关键词来满足旧输出。修复后回放及在线结果见前文，旧 fixture 未改。

本机逐项输出、完整输入和源码哈希：
`/Users/yuanhang.xiao/Downloads/评估协议优化/action-planning-review-20261110/regex-routing-review.json`。

## 修复保留的职责分工

1. **语义在拆分／审查阶段处理一次。** 根据完整原题、预期事实和条件明确
   是静态实现事实、实际渲染事实还是运行行为，保存声明、review 发现和规格身份。
   沿用已有 author/reviewer 工作，不在每次评分前新增一次分类模型调用。
2. **通道只由冻结的证据要求与实际采集能力决定。**
   保留共同证据和合法替代分支。本轮已移除词面分类对 route 的改写，
   不再据此跳过项目或补写视觉／逻辑标签。
3. **源码防护保留。** 由既有语义审查和明确的结构化约束承担这一检查；
   旧 source-only 合同中的歧义局部处理，不把全部历史规格一律作废。
   真正缺音频、精确测量或实际图像证据的项目仍保留缺口。

验收范围包括：同义词不改通道；提到音频的 UI 文本仍走图像；
真实声音义务仍要求声音；运行行为不能仅靠源码；
混合证据不丢图像；新旧规格及缓存身份可追溯。
这些机制已通过上述定点验证；这不意味着旧结果已经重新评分，或所有新合同都正确。

## 与动作规划问题的关系

`plan_visual_actions.py` 也是有限的正则 helper，存在否定句误执行、
全局 12 动作截断及复杂触发误当被动等已复现问题，不能充当通用自然语言规划器。
正式 `scene_harness.evaluate_scenes` 已有模型生成结构化 Plan、独立审查和原生执行；
整题 CLI 消费冻结的 Plan。两条链需要在文档中明确区分。
本轮未修改动作 helper 及其诊断输入编译；不能把“正式规划不用该 helper”
误写成“所有 regex 已移除”或“通用动作规划问题已解决”。

## 浏览器操作、录像和回放的当前边界

这次分类修复没有删除浏览器执行与录制能力。依据当前生产入口：

| 能力 | 当前状态 |
|---|---|
| LLM 规划后执行 Playwright 动作 | 正式 `evaluate_scenes` 保留 build → review → 冻结 Plan → 执行 → 独立判分 |
| 每个场景录视频 | `execute_plan` / `evaluate_scenes` 支持 `record_video=True`；保存 `videos/` 并关联 runtime；API 默认开启 |
| 整题批次入口 | 分类修复时仍显式关闭录像；2026-11-10 后续修复已使新采集默认开启，可用 `policy.record_video: false` 关闭。旧无录像采集继续复用，不补录、不重判 |
| 查看原录像／重新执行动作 | `scene_evidence` 提供场景视频链接；整题本地记录页面也可查看视频、动作和截图。网页回放验证游戏与 Plan 身份，在临时目录重新执行固定动作，不调用 LLM 或改变原分数 |
| judge 直接看完整视频 | 当前不支持。原始录像不传给 build/review/judge，也没有自动解码成带身份和时序绑定的判分帧；judge 看到的是实际附带的截图与状态 |
| agent 边看边决定动作 | legacy `judge_run` / `browser_tool` 路径仍保留；新原子评分主链采用冻结场景执行，没有自动继承开放式 CUA 互动 |

因此，video-only 契约现在仍是实际能力缺口，不能仅移除 unsupported 标签就给它判分。
整题录像与本地复核入口已经补齐，见[录像与自主取证](visual-acquisition-and-replay.md)。
将真实录像接入模型仍需保留原片、时间与派生帧的对应，不能把稀疏帧误当完整过程；
自主浏览器采证也尚未接入原子主链。这些能力不会被伪装成已完成，也不是新增准出门槛。
