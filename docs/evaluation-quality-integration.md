# 评估质量整合

整合分支：`codex/evidence-quality-integration`。基线为 main `d47b29b3ddfe502788f366f991fd5a1ac2d210fa`。

## 来源与取舍

| 来源 | 吸收 | 未迁入 |
|---|---|---|
| `eval/evidence-driven-quality-harness` (`31da7071`) | 三通道诊断、逐原子计划、语义覆盖审核、动作计划、provider 身份、源码去重、缺口统计 | 实验图片/结果目录、机器专属配置、旧凭证 fallback |
| `eval/step5-validation-method` (`2f509eb1`) | 原始重复判词保留、参考一致性与错误类别分析、来源红旗、定向采集及正负对照的验证方法 | 多数票提升、覆盖全部 repeats 的末次补丁、“总体一致率即准确性认证” |
| main / PR #89 | 冻结规范、原生 scene 执行、正式原子证据契约、中央计分准入 | 不把旧诊断记录自动升级为正式分数 |

按能力迁移，未合并两条实验分支的整个 Git 树。方法分支的校准思想进入统一的 `validate_evaluation.py` 和代表场景实验，而不是再保留一套互不兼容的评分入口。

## 修复后的约束

每个输出目录先冻结规格、源码、实际截图与状态文件、动作计划、judge 模型、提示词、provider 配置和评估代码身份。身份变化要求新目录，旧缓存不能被新元数据覆盖。保存的判词与 prompt 也在合并时复核。旧诊断只可作参考，不能静默跨模型复用。

证据按共同要求的 AND 与备选路线的 OR 计算。VISUAL/LOGIC 是语义标签；共同要求包含音频、视频或当前不支持的几何时不硬判。所有通道默认单原子、至少两个独立调用；原始翻转保留，最终 UNKNOWN。调用失败与缺评不会计入成功完成或证据覆盖。

完成率、证据覆盖、原始重复稳定率、确定性条件稳定率分别报告。参考标签只用于混淆矩阵、FAIL 召回等诊断，不颁发准确性认证。UNKNOWN 不填零；难度与质量准出分开。

准出必须读取真实文件，核对规范、语义审核、源码、执行计划、原始判词、截图引用和正负对照。手填全绿摘要仅作诊断。局部 pilot 不代表完整题目 READY；诊断三通道的结果仍为 `formal_ranking=false`。

## 小规模实验

先生成独立取证目录：

```sh
.venv/bin/python scripts/run_representative_quality_pilot.py \
  --products /path/to/opus5.5/131 \
  --evidence /path/to/reproducibility-full \
  --output /path/to/new-pilot \
  --judge-model deepseek-flash
```

脚本保留完整原规格与被选/未选原子清单，候选源文件不改。负对照使用独立源码副本和可审阅补丁。T003 检查启动/计时，T016 检查发球及漏击分支，T108 检查出生、四向移动、界面语言和随机源。执行器使用真实键盘输入、页面截图和只读状态；不写游戏状态。

先用一个小请求验证实际模型名和图像能力，再运行判分：

```sh
JUDGE_USE_CURL=1 .venv/bin/python scripts/judge_quality_pilot.py /path/to/new-pilot
```

通道和场景串行调度，每个通道最多两个并发请求。请求有硬超时；鉴权、余额或模型身份失败不反复重试；输出截断不接受为判词。凭据仅从环境变量读取。源码/规格/证据或评估器改动后使用新目录，不改旧缓存来续跑。

使用 Step-5 时，把三个通道配置的 `judge_model` 都设为 `step-5-preview`，被评产物的 `model` 保持原值；另开输出目录。客户端读取 `JUDGE_API_KEY`，不读取 `STEP_API_KEY`。凭据预先注入环境，不写入配置或版本库，然后执行：

```sh
JUDGE_BASE_URL=https://api.stepfun.com/step_plan/v1 \
JUDGE_TRANSPORT=stepfun-openai-chat \
JUDGE_REASONING_EFFORT=low \
JUDGE_MAX_OUTPUT_TOKENS=4096 \
JUDGE_DISABLE_THINKING=0 \
JUDGE_USE_CURL=1 \
.venv/bin/python scripts/judge_quality_pilot.py /path/to/new-step5-pilot
```

这里使用 OpenAI 兼容的 Chat Completions 接口，不能填 Anthropic Messages 地址。真实响应模型必须与配置一致；`reasoning_effort` 记录请求条件，响应中 `reasoning_tokens=0` 不能反推请求关闭了推理。

这些 legacy 规格仍处于诊断状态。正式准出另外要求规范通过主链的结构及语义审核，并提供正式原子证据契约；不能仅改一个 `status` 字段冒充准出。

## 回归验证

2026-11-08 在 Python 3.12 环境执行 `.venv/bin/python -m pytest tests -q --asyncio-mode=auto`：**1953 passed，31 subtests passed**。另外复查了原始响应与正式缓存隔离、非法响应 UNKNOWN 后续跑、静态报告的真实推理配置，以及 main 原有 GLM bridge 和 StepFun API 的模型身份兼容。

原始模型文本使用 `*-raw-response.txt`，只有宿主校验后的结果写入正式判词缓存。修复调用按尝试编号分别留档；运行时与视觉 prompt 显式提供合法引用标签，避免截图文件名与标签混淆造成反复调用。

测试覆盖工程门槛，不代表真实 judge 已达到总体准确率。小规模实验的全部原始判词、分支修订和对照证据应与实验报告一同审阅。
