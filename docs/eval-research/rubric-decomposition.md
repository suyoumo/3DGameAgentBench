# 人工评分点拆分模块

2026-10-01，模块版本 `2.0.0`。三维分类不变，增加被测属性、来源用途和独立 LLM 语义复核。

模块将人工评分点统一为详细原子评分点。语义拆分、分类、需求角色、测试契约全部由 LLM
生成。程序只调用模型、检查数据格式与来源关联、保存结果。没有句子切分规则、模板路由、
宏展开、程序生成断言或多数票。

```text
本轮题目 + 原始人工评分点 + 可选历史需求
                    ↓
          LLM 列要求清单、拆分、分类、写测试契约
                    ↓
          格式、来源、ID、权重校验
            ├─ 无效：重新调用 LLM
            └─ 有效：另一次 LLM 调用复核原始输入与完整候选
                         ├─ 有语义问题：带原候选及问题重新调用生成 LLM
                         └─ 无发现：保存详细评分点供后续复用
```

## 分类与契约

- 第一维：`LOGIC / VISUAL`，按待验证事实划分。
- 第二维：`WORLD / ENTITY / UI / CAMERA / SPATIAL_RELATION / MECHANICS`，以及具体原子性质。
- 第三维：`NEW / FIX / KEEP`。缺少沿革依据时用 null 并写出待明确项，不能默认 NEW。

六类分别是世界场景组织、玩法对象呈现、界面、镜头、玩法对象的空间交互、机制规则。
完整定义、边界与拆分要求直接写在版本化 [prompt.py](../../app/services/rubric_decomposition/prompt.py)。

`template.property` 是具体性质名，如“生成数量”“外观”“伤害规则”。本轮给出的规范没有封闭
性质词表，因此此字段保留为 LLM 输出的具体描述，不宣称模板名称已经完全标准化。
`template.observable` 明确一个实际被测属性，例如文字内容、可见时长、移动路径、瞄准朝向、
射击事件序列。每个父项先列 `requirements`（ID、父项逐字原文、observable），每个原子通过
`requirement_id` 与要求清单一一对应；程序只校验映射和字段一致，不判断语义粒度。
共享执行或录像不构成合并理由。不同属性不能藏进 cases；同一规则的左右方向、对象实例和
姿态可作为 cases。范围要求不按连词机械切分。
明确给出的关系使用枚举：数值为 `absolute/delta/ratio`；时间为
`duration/response_delay/interval/sequence`。区间持续性质用 `throughout=true`，不另建 INVARIANT
主类。比较对象和对应关系写入契约，不另建 MATCH 主类。

每个原子包含目标及身份关联、conditions、原生 input/trigger、expected、evidence、
观察窗口/时钟/采样、容差和 cases。均为声明式自然语言；此模块不读取游戏代码，不生成执行脚本。
VISUAL 必须声明图像或视频证据。时间与容差未定义时留空并说明，不猜测“立即”等于多少毫秒。

父项原文、ID、CP、权重保留。每个子项引用父项的逐字原文；引用题目和历史时也须定位到来源。
父项不因子项增多而加权，子项没有权重或分数字段。无法忠实拆分的要求放在 `unresolved`，
尚缺角色或绑定参数的子项写 `open_questions`。二者都不是游戏的 missing/false。

引用增加 `purpose` 和 `supports`：requirement 必须来自当前父项，授权检查某个属性；
definition 用于补充已要求的定义，role_context 用于需求沿革。上下文提及不等于父项授权：
“提示持续指定时间”可补成1.5秒，“出现提示”不能额外增加时长评分。
不得弱化或加严满足条件：“清除投射物”不能改成“清除或伤害归零”，也不能要求内存删除等
未规定的实现方式。先固定触发时的目标集合，不在结果发生后重筛目标以逃避检查。

## 使用

独立 Python API：

```python
from pathlib import Path
from app.services.rubric_decomposition import decompose_rubrics

artifact = await decompose_rubrics(
    request, Path("sandbox/my-rubric-decomposition"),
    harness_id="codex+gpt-5.6-sol",
)
```

CLI：

```powershell
.venv/Scripts/python.exe -X utf8 scripts/decompose_rubrics.py --input docs/eval-research/examples/rubric-decomposition.json --output sandbox/rubric-decomposition-example --harness codex+gpt-5.6-sol
```

输入 JSON 的顶层为 `checkpoint`、`task_prompt`、`rubrics`、`history`。
每个人工评分点只需 `id`、不规范的原文 `text` 和可选 `weight`，无需人工分句、分类或写契约。
`history` 是可选的历史 CP 题目与人工评分点。历史只用于本轮要求的理解和角色判断，
不自动扩充本轮评分范围。要拆 KEEP 项，调用方须把它放入本轮 rubrics。
当前接口接收已经识别出的评分点列表；整份供题文档的导入与评分表定位不在此接口内。

模型接口复用 `scene_harness.invoke_json(data_only=True)`，仅传输入和输出 schema，
不创建假游戏、不给源文件或运行证据。当前共享接口支持 Codex preset，默认 `codex+gpt-5.6-sol`。
CLI `--harness` 可单独指定模型。`--timeout` 默认300秒，`--max-attempts` 默认2次。

输出新目录包含输入、拆分与复核 prompt、schema、每次调用记录，以及两层校验通过后的
`detailed_rubrics.json`。每次尝试的 `review/` 保存原始输入、完整候选、复核 schema、模型回复。
最终文件附 `semantic_review` 和两份 prompt 的 SHA256；复核与生成使用同一 harness 的独立调用。
目录已存在时拒绝覆盖，以便后续评测直接复用同一份规格。LLM/API/格式/引用错误会重新调用模型，
不会通过程序修补。语义复核拒绝也会重试，反馈包含具体问题及被拒绝的候选，不自行改结果。
重试耗尽时抛错，只有诊断文件，没有发布的详细评分点，更不会写评测分数。
一次 attempt 包括生成和复核，两次调用分别受 timeout 限制；默认最多2次 attempt。
2.0 schema 增加必填字段，旧结果不会自动迁移或冒充已复核结果。

## 范围和验证边界

本次只实现“固定检查项”。准备 condition 的可执行脚本、进度插件、运行取证、LLM judge、
true/false/missing、父项聚合与 missing 计分留待后续讨论，没有接入前端或正式评测入口。

格式校验能检查 ID、权重、引用、枚举及必要字段，不能证明没有语义漏项/增项。
输出是 `SPECIFICATION_ONLY`，不是“已验证稳定”或“可执行”。独立 LLM 复核检查多属性合并、
增项、漏项、弱化和加严；必须读取原始输入，不能只互相核对生成清单与子项。
复核是另一次调用，不是另一个模型，也不是形式证明。重复稳定性仍需实验验证；
不自动启动旧编译器的准入流程。

旧 `rubric_contract.py`、`rubric_taxonomy.py` 和 `run_rubric_taxonomy.py` 保留为历史实验对照，
新模块不调用它们；旧结果也不作为此模块的验证结论。

### 1.0 结果（保留为对照）

17项新模块测试及74项相关回归检查通过，覆盖模型输出原样保留、ID/引用/权重校验、
无效尝试重新调用、重试耗尽不发布、未知要求保留、VISUAL证据要求和纯文本模型传输。
旧浏览器截图检查在默认GPU配置下失败，关闭GPU后通过；未修改浏览器实现。

随后按用户重跑三款游戏的请求，使用 `codex+gpt-5.6-sol` 完成旧实验同一批18条评分点的真实调用。
9组输入全部产生通过格式及引用校验的结果，合计59个原子；5组发生自动重试，总计14次模型调用。
输出仍出现独立性质合并、从上下文增添要求、弱化要求、前提假定待测能力成立和容差混用。
[本次检查及完整结果](../../sandbox/rubric-decomposition-three-games-20261001/review.md)保留具体位置。
软件检查通过不代表拆分语义正确；本次单次编译也不证明重复稳定性。未运行游戏或更新分数。

### 2.0 检查

34项模块测试通过，包括原始输出保留、要求清单映射、引用用途、独立复核的完整输入、
五类语义问题反馈重试、复核API/格式/引用/覆盖错误，以及重试耗尽不发布结果。
连同 scene harness、scene progress 和 progress discovery 的相关测试共62项通过
（浏览器测试设置 `ARENA_PLAYWRIGHT_GPU=0`）。
这些测试使用模拟模型验证程序控制流，不证明 LLM 能识别每类语义问题。
真实实验使用1.0同一批冻结输入，结果单独保存在
`sandbox/rubric-decomposition-three-games-20261001-v2`，不修改旧版结果。

真实重跑完成：9组中8组通过两层检查并保存，覆盖16/18条父项、63个子项。
地下挽歌CP4在3次尝试后仍被拒绝，没有发布新结果。共18次生成、16次复核调用。
Boss文字/时长、猫咖额外1.5秒、枪战重演合并与清除要求的具体问题在保存结果中得到改善，
但复核也可能从上下文引入新要求，实际库存与HUD显示的区分仍有遗漏。
详见[重跑检查](../../sandbox/rubric-decomposition-three-games-20261001-v2/audit.md)。
因此不能把复核通过等同于语义正确，也不能据此宣称自动拆分已稳定。
