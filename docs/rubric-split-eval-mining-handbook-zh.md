# 评分点拆分 → 实机评测 → 弱项挖掘闭环手册

> 面向第一次接手这套评测的人：拿到一批已有的评分点，怎样把它拆成可执行、可复核的原子规格；拆完怎样真正跑评测；评测之后怎样从模型表现里挖出新的弱项，再把新弱项变成下一轮可拆分的评分点。
>
> 本文是操作手册，不替代各环节的详细文档。文中路径以 threejs-arena 仓库根目录为基准；数据和结果目录以实际配置为准。仓库里同时存在多套叫“评分点/原子”的东西，第 1 节先把它们分清，避免把不同层的东西混在一起。
>
> 事实基准：`main` 分支 `60a8cbb`（2026-10-18 拉取）与 `eval/sota-difficulty-review` 分支 `51f4385`。分支专属资产会在文中单独标注。

## 0. 两条最快路径

**路径 1：已有评分点，直接拆分并评测**

```text
4.1 组装请求 → 4.2 拆分 → 4.4 校验 + lint → 4.5 人工抽查
→ 5.1 写 manifest → 5.2 预检 → 5.3 起服务 → 5.4 正式跑 → 5.6 读分数和覆盖率
```

**路径 2：先挖新弱项，再拆分评测**

```text
6.2 确保有评审证据 → 6.3 弱项挖掘 → 6.4 看报告
→ 6.6 人工复核并追加父项 → 6.7 验证 would_fail
→ 回到路径 1（只拆新增/变更父项）
```

如果只记一句话：**新评分点先写成父项自然语言，再走拆分；不要手写原子。**

---

## 1. 先分清两套流水线

这套评测有两条互补的流水线，输入、产物和“原子”的含义都不同。

| | A. 拆分 + 实机评测（`rubric_cp_v1`） | B. SOTA 末轮评审 + 弱项挖掘 |
|---|---|---|
| 目的 | 把人工评分点拆成原子规格，按规格实机判定 PASS/FAIL/UNKNOWN | 让匿名评审实机评模型产物，从证据里找现有评分点没覆盖的弱项 |
| 输入 | 每轮原始 prompt + 父评分点 + 游戏产物 | 模型产物 + 已有 rubric + 匿名候选 |
| 核心动作 | 拆分 → 独立语义复核 → 冻结规格 → 场景绑定 → 浏览器执行 → 逐原子判定 | 初审 → 对抗复核 → 汇总 → 分析员挖掘弱项 |
| 产物 | `detailed_rubrics.json` 冻结规格；逐父项 PASS/FAIL/UNKNOWN + 分数 + 覆盖率 | `reviews/<KEY>.json`、`weakness/<KEY>.json`、`summary.json`、`pipeline_backlog.json` |
| 代码入口 | `scripts/decompose_rubrics.py`、`scripts/run_folder_trajectory.py` | `scripts/sota_eval/` |
| 详细文档 | `output/pdf/rubric-decomposition-runbook-zh.md`、`output/pdf/rubric-eval-run-guide-zh.md` | `scripts/sota_eval/README.md`、`scripts/sota_eval/judge_prompt.md`、`weakness_prompt.md` |

两条线的关系：

```
父评分点（人工写）
   │
   ├─ A：拆分 ──→ 冻结规格 ──→ 实机评测 ──→ 父项 PASS/FAIL/UNKNOWN + 证据 + 覆盖率
   │                                                   │
   │                                                   ▼
   └─ B：匿名评审 ──→ 初审/复核/汇总 ──→ 弱项挖掘 ──→ 新评分点（父项，自然语言）
                                                          │
                                                          └─ 回到 A：拆分 → 评测 → 验证 would_fail
```

**最重要的纪律：B 挖出来的新评分点必须是“父评分点”，不能直接写成原子项。** 原子项只能由 A 的拆分管线从父项文本生成，并经过独立语义复核和冻结。原因见第 6.5 节。

### 1.1 两个“原子”不是一回事

| 名称 | 出现在 | 是什么 | 能不能直接写进评分表 |
|---|---|---|---|
| 拆分原子（decomposition atom） | `detailed_rubrics.json` 的 `atoms[]` | 从父评分点文本拆出的判定契约，含 `template`、`contract`、`source_refs`、`cases` | 不能手写；只能由拆分管线生成并复核 |
| 评审 A 项（atomic_items） | `reviews/<KEY>.json` 的 `atomic_items` / 候选的 `atomic` | 评审 agent 在评测时从 prompt 派生的细粒度检查清单，用于提高评审分辨率 | 不进入冻结规格，不是评分表条目 |
| 父评分点（parent rubric） | 原评分表、`rubrics/<KEY>.json`、`OUTPUT_DATA/sota_eval/rubrics/` | 人写的评分点，通常一句话描述“什么算对” | 可以追加；B 的新点只能加到这一层 |

把评审 A 项或拆分原子直接塞回评分表，会绕过语义复核、来源锚定和冻结哈希，导致不同模型/不同批次不可比。这是本手册要反复强调的红线。

---

## 2. 术语、编号与产物位置

### 2.1 关键术语

- **父评分点 / parent rubric**：原始评分表里的一条，例如 `{"id":"cp3.r1","description":"评分点：……\n判定标准：……","weight":1}`。
- **拆分请求 / decomposition request**：`{checkpoint, task_prompt, rubrics, history}`，是拆分管线的输入。
- **冻结规格 / frozen specification**：拆分产物 `detailed_rubrics.json`。它包含 `input`、`detailed_rubrics`、`semantic_review`、`prompt_sha256`、`review_prompt_sha256`、`module`、`version`、`status: SPECIFICATION_ONLY`，以及 `parent_status`、`publication`、`harness`、`attempt` 等元数据。缺关键块无法通过校验。
- **父项状态**：评测后父项只有三类有效结果——`PASS`、`FAIL`、`UNKNOWN`。聚合规则是：有 FAIL 即 FAIL；否则有 UNKNOWN 即 UNKNOWN；全部 PASS 才 PASS。
- **覆盖率 / coverage**：已判定项占全部项的比例。分数高但覆盖率低，只说明“已判定的部分全过”，不代表整轮通过。
- **`would_fail`**：某条新评分点预计会让哪些候选失败。它是“这条点是否真的有区分度”的取证清单，不是装饰字段。
- **`headroom`**：某道题对顶级模型还剩多少难度空间，取值 `high|medium|low`。

### 2.2 建议的目录约定

```text
threejs-arena/                         # 代码仓库
  scripts/
    decompose_rubrics.py               # 单 CP 拆分
    run_folder_trajectory.py           # 批量实机评测
    static_measurability_lint.py       # 拆分规格静态体检
    sota_eval/                         # 末轮评审 + 弱项挖掘
  docs/
    rubric-cp-evaluation.md            # rubric_cp_v1 协议细则
    rubric-pipeline-overview-zh.md     # 现有总览（导航）
  OUTPUT_DATA/sota_eval/               # B 的默认输出（可用环境变量改）
    rubrics/<KEY>.json
    reviews/<KEY>.json
    reviews/<KEY>.verify.json
    weakness/<KEY>.json
    summary.json
    pipeline_backlog.json

<data-root>/                           # 题库/分工包（不在代码仓库内）
  prompts/round-NN.md
  评分表_增强版.json
  评审轨迹/*.json

<arena-data>/                          # Arena 服务与报告的数据目录
  trajectories/<report-id>.json
```

B 的路径都可以通过 `SOTA_EVAL_*` 环境变量重定向，详见 `scripts/sota_eval/README.md`。A 的游戏清单（manifest）可以放在任意位置，但清单里引用的路径建议用绝对路径。

---

## 3. 开跑前的准备

### 3.1 代码与依赖

A 的拆分管线和 `rubric_cp_v1` 实机评测要求使用包含 `app/services/rubric_decomposition/`、`atomic_scene.py`、`rubric_specification.py` 的代码。当前在 `main` 上；如果你在旧工作分支上，先确认这些文件存在，或切到 `main`。

```bash
cd /path/to/threejs-arena
git checkout main
git pull

uv sync
uv run playwright install chromium
```

如果不用 `uv`，把下面的 `uv run python` 换成 `.venv/bin/python`，把 `uv run arena` 换成 `.venv/bin/arena` 或等价的启动方式。关键是**所有命令使用同一个 Python 环境**。

### 3.2 模型与浏览器

- 拆分、语义复核、场景生成、判定默认走 `codex+gpt-6-astra`，需要本机 `codex` CLI 已安装并登录。
- 走 compass 网关时，CLI 和服务都需要设置：

```bash
export ARENA_CODEX_BASE_URL=http://compass.llm.shopee.io/compass-api/v1
```

- 实机评测使用 Playwright Chromium。第一次跑前安装浏览器；批量跑时注意内存，`checkpoint_concurrency` 建议先设为 1 或 2。
- 评测产物可能包含截图/录像，单个 CP 可能到几百 MB，预留磁盘。

### 3.3 先确认你要做哪件事

| 你现在有什么 | 要做什么 | 从哪节开始 |
|---|---|---|
| 只有父评分点，想跑评测 | 先拆分成冻结规格，再实机评测 | 第 4 节 → 第 5 节 |
| 已有冻结规格，只想跑评测 | 直接准备 manifest 并实机评测 | 第 5 节 |
| 已有模型评审结果，想找新弱项 | 跑弱项挖掘，得到父项新点 | 第 6 节 |
| 已有新父项，想把它变成可评测的点 | 追加进评分表，再走拆分和评测 | 第 6.6–6.8 节 |

---

## 4. 已有评分点 → 评分点拆分

### 4.1 组装拆分请求

一个 checkpoint（CP）一份请求 JSON。最小格式：

```json
{
  "checkpoint": 3,
  "task_prompt": "该 CP 的原始用户需求全文",
  "rubrics": [
    {
      "id": "cp3.r1",
      "text": "评分点：……\n判定标准：……",
      "weight": 1
    }
  ],
  "history": [
    {
      "checkpoint": 1,
      "task_prompt": "第 1 轮原始需求",
      "rubrics": [
        {"id": "cp1.r1", "text": "……", "weight": 1}
      ]
    }
  ]
}
```

硬性规则：

1. `rubrics` 的 `id` 和 `text` 必须与后续评测清单里的 criteria 完全一致（文本只容忍首尾空白，不容忍改写、缩写或重新标点）；`weight` 必须数值相等。清单里的 `text` 对应 `criteria[].description`。`weight` 省略时按 1 处理；评测清单里必须是正的有限数。
2. `id` 在同一 CP 内唯一。
3. `history` 里的 `checkpoint` 必须都早于当前 CP，且互不相同。历史只用于理解需求和判断 `NEW/FIX/KEEP`，不会自动追加为本轮评分项。
4. 要拆 KEEP 项（旧功能回归检查），必须把旧评分点显式放进本轮 `rubrics`。管线不会自动带上历史。
5. 不要放历史人工得分、评审备注、模型名或任何“已知答案”。
6. `task_prompt` 必须是原始需求，不是改写后的摘要。复合状态词（“冻结”“完整重置”）的组成定义写在这里，拆分管线会按定义展开。

如果评分表来自 `评分表_增强版.json`，父项到请求文本的常用拼法是：

```python
text = f"评分点：{point['name']}\n判定标准：{point['criterion']}"
```

这个拼法要和后续 manifest 的 `criteria[].description` 用同一个函数生成，否则冻结校验会对不上。

### 4.2 执行拆分

单 CP、只生成规格、不跑游戏：

```bash
uv run python scripts/decompose_rubrics.py \
  --input /abs/path/cp3-request.json \
  --output /abs/path/rubric-specs/<task>-cp3 \
  --harness codex+gpt-6-astra \
  --timeout 1500 \
  --max-attempts 5
```

参数说明：

- `--input`：4.1 的请求 JSON。
- `--output`：**新目录**；已存在会拒绝，产物永不覆盖。这是冻结纪律的一部分。
- `--harness`：与评测管线一致时用 `codex+gpt-6-astra`。`decompose_rubrics.py` 自己的默认值不一定是 Astra，正式跑分请显式传。
- `--timeout`：每次模型调用的超时秒数。
- `--max-attempts`：生成 + 复核算一次 attempt，失败/被拒会重试；耗尽时发布已通过的父项，全部失败才不发布规格。

成功时脚本打印：

```json
{"file": ".../detailed_rubrics.json", "rubrics": 8, "atoms": 31, "unresolved": 0}
```

### 4.3 看懂拆分产物

输出目录至少包含：

```text
<output>/
  input.json                 # 冻结的输入
  detailed_rubrics.json      # 核心规格（完整 artifact）
  parent_status.json         # 每个父项的终态（PUBLISHED / 各类失败原因）
  prompt.txt
  review_prompt.txt
  revise_prompt.txt
  schema.json
  attempt-01/                # 第 1 次生成 + 复核
    request.json
    response.json
    review/request.json
    review/response.json
  attempt-02/ ...
```

`detailed_rubrics.json` 的完整结构和关键字段（省略号表示实际值）：

```json
{
  "module": "rubric_decomposition",
  "version": "2.0.0",
  "status": "SPECIFICATION_ONLY",
  "harness": "codex+gpt-6-astra",
  "attempt": 2,
  "publication": "full|partial",
  "parent_status": [
    {"criterion_id": "cp3.r1", "status": "PUBLISHED", "attempt": 1}
  ],
  "prompt_sha256": "...",
  "review_prompt_sha256": "...",
  "semantic_review": {
    "rubrics": [
      {"criterion_id": "cp3.r1", "issues": []}
    ]
  },
  "input": {"checkpoint": 3, "task_prompt": "...", "rubrics": [], "history": []},
  "detailed_rubrics": {
    "checkpoint": 3,
    "rubrics": [
      {
        "criterion_id": "cp3.r1",
        "original_text": "……父项原文逐字保留……",
        "weight": 1.0,
        "requirements": [
          {
            "id": "cp3.r1-R1",
            "source_quote": "父项原文中的一段逐字引用",
            "observable": "这条要求要观察的具体属性"
          }
        ],
        "atoms": [
          {
            "id": "cp3.r1-A1",
            "requirement_id": "cp3.r1-R1",
            "dimension": "LOGIC",
            "category": "MECHANICS",
            "template": {
              "property": "具体性质，例如伤害规则",
              "observable": "与 requirement.observable 完全一致",
              "numeric_mode": "absolute|delta|ratio|null",
              "temporal_mode": "duration|response_delay|interval|sequence|null",
              "throughout": false
            },
            "role": "NEW",
            "role_reason": "为什么是本轮新增/修复/保留",
            "source_refs": [
              {
                "kind": "rubric",
                "checkpoint": 3,
                "criterion_id": "cp3.r1",
                "quote": "逐字引用父项原文",
                "purpose": "requirement",
                "supports": "这段引用授权检查哪个属性"
              }
            ],
            "shared_execution_id": null,
            "contract": {
              "target": {
                "description": "被测对象",
                "identity_rule": "如何在运行中识别并跟踪该对象"
              },
              "conditions": ["触发/前置条件"],
              "input_or_trigger": "原生输入或触发方式",
              "expected": "怎么算对",
              "evidence": [
                {"kind": "state|event|geometry|image|video", "requirement": "需要什么证据"}
              ],
              "observation": {
                "start": "观察起点",
                "end": "观察终点",
                "clock": "使用哪个时钟；无则 null",
                "sampling": "采样方式；无则 null"
              },
              "tolerance": {
                "value": "容差字符串；原文未定义则 null",
                "basis": "容差来源，或说明为什么未定义/不适用"
              },
              "cases": ["同一规则下的不同对象/方向/姿态"]
            },
            "open_questions": []
          }
        ],
        "unresolved": [
          {"source_quote": "无法忠实拆分的原文片段", "reason": "为什么未解析"}
        ]
      }
    ]
  }
}
```

要点：

- `original_text`、`criterion_id`、`weight` 是冻结锚点。评测清单里的 criteria 必须与它们逐字一致。
- `requirements[].source_quote` 必须是父项 `original_text` 的子串；`requirements[].observable` 必须与对应原子的 `template.observable` 完全一致。
- `atoms[]` 通过 `requirement_id` 与 `requirements[]` 一一对应，不能多也不能少。
- 每个原子的 `source_refs` 必须包含一条 `purpose="requirement"`、指向当前父项的引用；只有当前父项能授权检查该属性。
- `unresolved[]` 是原文里无法忠实拆分的要求，不是游戏失败；它会成为评测时的诊断项，通常落为 UNKNOWN。不要为了“看起来干净”删掉它。
- `open_questions[]` 是原子级待明确项（例如容差没定、角色未知）。能由原文确定的就补，原文真没有就保留，不要猜。
- `parent_status` 在 artifact 顶层，不在 `detailed_rubrics` 里。它支持父项级发布：一个父项失败不会遮蔽同批其他父项。`publication: "partial"` 的规格可以挂载，但要在报告中保留覆盖率说明。

修订轮只需输出 `pending_parent_ids` 中尚未发布的父项；完整原始请求保留为上下文。已经发布的父项不会被后续候选覆盖，重复的父项或复核记录会被拒绝。

需要跨进程继续补齐 partial 规格时，向一个新的输出目录运行：

```bash
python scripts/decompose_rubrics.py --input request.json --output specs/cp4-continued \
  --harness codex+gpt-6-astra --timeout 1500 --max-attempts 3 \
  --resume-specification specs/cp4/detailed_rubrics.json
```

继续拆分要求完整 input 与 harness 相同，只生成、复核尚未发布的父项，并原封保留此前通过的父项及复核记录。新产物用 `resumed_from_sha256`、父项的 `inherited_from_sha256` 和归档的 `resume-specification.json` 记录继承关系。它是一个新规格版本；不要替换正在评分任务挂载的旧规格，五模型比较须统一切换版本。

### 4.4 冻结前校验与静态体检

**校验规格**：挂到评测任务时，`validate_rubric_specification` 会检查：

- `module == "rubric_decomposition"`，版本和 `status == "SPECIFICATION_ONLY"` 匹配；
- 有 `prompt_sha256`、`review_prompt_sha256`，且格式正确；
- `semantic_review` 没有未解决的拒绝项；
- `input` 与本次 checkpoint/history 完全一致；
- criteria 必须精确覆盖冻结 `input` 里的全部父项（partial 规格也要保留未发布的父项，评测时记为 `SPEC_UNAVAILABLE`）；每个父项的 id、文本、权重一致；
- `task_prompt` 与冻结输入一致。

**静态可判性体检**（零成本，不调模型、不开浏览器）：

```bash
python3 scripts/static_measurability_lint.py \
  /abs/path/rubric-specs/<task>-cp3/detailed_rubrics.json \
  --json-out /abs/path/rubric-specs/<task>-cp3/lint.json
```

它按执行器的证据能力标出高风险原子：

| 规则 | 严重度 | 含义 |
|---|---|---|
| `VIDEO_REQUIRES_FRAMES` | MED | 原始 video 不传给 judge；需要足够的带时间戳截图序列，采集覆盖不足时 UNKNOWN |
| `TEMPORAL_NO_CLOCK` | HIGH | duration/interval/response_delay 没有可绑定的时钟 |
| `THROUGHOUT_NO_STREAM` | HIGH | `throughout=true` 却没有采样或事件流，首尾快照证明不了区间内部 |
| `SEQUENCE_NO_ALIGNMENT` | MED | sequence 没有采样/事件，顺序建立不了 |
| `RESPONSE_DELAY_UNPROVABLE` | MED | response_delay 只对页面加载可证，动作触发型不可推断 |
| `NO_EVIDENCE_PLAN` | LOW | evidence 没有具体获取计划 |

处理原则：HIGH 发现不阻断冻结，但必须写进规格元数据/报告；能改原文契约的改原文后重新拆分，不能改的接受已知 UNKNOWN 并保留原因。不要用“补一张截图”之类的假证据掩盖不可判。

### 4.5 人工抽查（10 分钟，不可省）

现有文档明确写了“复核通过不等于语义正确”。冻结前至少做三件事：

1. **覆盖**：`requirements[]` 是否覆盖原文的全部要求？该拆没拆的会藏在 `unresolved[]`，逐条看 reason 是否成立。
2. **忠实**：挑 `expected` 最复杂的 2–3 个原子做反例测试：
   - 有没有候选能通过这个 `expected`、但原文要求其实不满足？（弱化）
   - 有没有候选满足原文、却被这个 `expected` 判失败？（加严）
3. **绑定**：`open_questions` 和 `tolerance.value=null` 的项，确认是否该由作者定数值；原文没有就不猜，留给评测阶段 UNKNOWN。

### 4.6 冻结纪律

- 规格一旦生成，**不要手改**。任何字段改动都会导致哈希/校验不过或 resume 指纹不匹配。
- 要改口径 = 重新生成规格 + 新目录 + 新报告 ID。
- 跨模型比较必须使用**同一道题、同一份冻结规格**，并核对 `rubric_specification_sha256`。不要给每个模型重新拆分。
- 首轮正式跑完后，把生成的规格固定为清单里的 `rubric_specification_file`，后续模型/复跑直接复用。

### 4.7 批量准备清单

三条内置游戏（地下挽歌 / 未来感枪战 / 猫咖）可以直接生成清单：

```bash
uv run python scripts/prepare_rubric_cp_inputs.py \
  --tasks-root /abs/path/3dgamebench_tasks \
  --output /abs/path/rubric-cp-inputs/my-run
```

产物是 `dirge.json`、`gun.json`、`cafe.json` 和 `summary.json`。其他题目需要按第 5.1 节手写清单，或新写一个 `prepare_rubric_cp_inputs.py` 的路由规则。注意该脚本只做只读提取，不调模型；输出目录必须不存在。

---

## 5. 拆分之后 → 执行实机评测

### 5.1 评测清单（manifest）

`rubric_cp_v1` 的清单示例：

```json
{
  "scoring_protocol": "rubric_cp_v1",
  "title": "游戏名称 / 模型轨迹",
  "root": "/abs/path/to/game-root",
  "checkpoint_concurrency": 2,
  "task_timeout": 21600,
  "rounds": [
    {
      "checkpoint": 1,
      "entry": "cp1/index.html",
      "prompt_file": "/abs/path/prompts/round-01.md",
      "criteria": [
        {
          "id": "cp1.r1",
          "description": "评分点：……\n判定标准：……",
          "weight": 1
        }
      ],
      "rubric_specification_file": "/abs/path/rubric-specs/<task>-cp1/detailed_rubrics.json",
      "history": []
    }
  ]
}
```

字段说明：

| 字段 | 说明 |
|---|---|
| `scoring_protocol` | 必须显式为 `rubric_cp_v1`；旧 change 协议走另一套算法 |
| `root` | 游戏产物根目录 |
| `checkpoint` | 从 1 连续编号 |
| `entry` | 相对 `root` 的入口 HTML，必须存在 |
| `prompt_file` | 该 CP 原始需求文件；也可用 `prompt` 内联 |
| `criteria` | 父评分点；也可用 `criteria_file` |
| `rubric_specification_file` | 已冻结的完整 `detailed_rubrics.json`；不填则运行时现拆 |
| `history` | 之前轮次的 prompt/criteria，仅作上下文；不自动追加评分项 |
| `checkpoint_concurrency` | 1–4，默认 2；内存紧张设 1 |
| `task_timeout` | 单任务轮询超时秒数，默认 21600 |
| `judge_harness` / `progress_harness` / `decomposition_harness` | `rubric_cp_v1` 要求三者都等于 `codex+gpt-6-astra`；不填会自动补默认值，显式传其他值会直接报错 |

注意：

- `rubric_specification_file` 指向的是**整份 artifact**，不是只取 `detailed_rubrics` 子对象。缺 `input` / `semantic_review` / 哈希的文件不能挂。
- 清单里的 `criteria` 文本/权重、`prompt`、`history` 必须与冻结规格的 `input` 对应一致（`description` ↔ `text` 逐字对应）；运行器会做逐字校验。
- `criteria` 的 `description` 会映射为拆分请求里的 `text`。两处必须同源生成。
- 如果同一个 CP 先现拆后复用，首轮生成的规格可以直接作为后续的 `rubric_specification_file`；不要每个模型重拆。

### 5.2 离线预检（不调模型）

```bash
uv run python scripts/run_folder_trajectory.py \
  /abs/path/rubric-cp-inputs/my-run/dirge.json \
  --preflight-only
```

预检会校验入口文件、源码指纹、清单结构、criteria 与规格是否匹配，并打印每轮评分点数、录像开关、并发数。有报错先修清单，不要带病进入正式执行。

### 5.3 启动 Arena 服务

```bash
export ARENA_DATA_DIR=/abs/path/arena-data
uv run arena
# 默认 http://127.0.0.1:8400
```

要点：

- CLI 和服务必须使用同一个 `ARENA_DATA_DIR`，否则断点/报告对不上。
- 服务必须用包含冻结规格支持的代码启动。旧服务会报“评测服务尚不支持冻结评分规格”，重启到新代码即可。
- 跑批前 runner 会探测服务 OpenAPI；不支持会直接失败，不会静默降级。

### 5.4 正式执行

```bash
uv run python scripts/run_folder_trajectory.py \
  /abs/path/rubric-cp-inputs/my-run/dirge.json \
  --id dirge-astra-cp-v1 \
  --api http://127.0.0.1:8400
```

- `--id`：报告 ID，字母数字加 `-_`；一个游戏一个 ID。
- `--api`：必须与服务端口一致。runner 的默认端口可能不是 8400，务必显式传。
- 每个 CP 的执行链：拆分（若无冻结规格）→ 独立复核 → 冻结 → 场景绑定 → 浏览器执行 → 逐原子判定 → 父项聚合。
- 拆分/复核失败时任务停止，不会自动降级成普通评分。
- `checkpoint_concurrency` 控制并发；内存紧张先设 1。

### 5.5 中断续跑

```bash
uv run python scripts/run_folder_trajectory.py \
  /abs/path/rubric-cp-inputs/my-run/dirge.json \
  --id dirge-astra-cp-v1 \
  --api http://127.0.0.1:8400 \
  --resume
```

恢复规则（故意严格，防止口径漂移）：

- 已保存的拆分不重做；已创建的任务不重新 POST；已有终态的任务只刷新结果。
- 清单、prompt、criteria、history、游戏源码或计分代码变化时拒绝恢复。
- 游戏源文件在评测期间被改动会使报告作废，不再给完整题目总分。
- 提交状态不确定（例如轮询超时）时，报告保留 task ID，`--resume` 会复用它。
- 评测代码确有变更且尚无已发布结果时，才考虑 `--accept-evaluation-code-change`；已有发布结果后不允许。

### 5.6 结果在哪、怎么读

批量报告：

```text
$ARENA_DATA_DIR/trajectories/<report-id>.json
```

关键字段：

| 字段 | 含义 |
|---|---|
| `score` | 已判定项的加权通过率（通过权重 / 已判定权重） |
| `coverage` | 项目覆盖率（已判定项 / 全部项） |
| `weighted_coverage` | 权重覆盖率 |
| `counts.passed/failed/unknown/evaluated/total` | 各状态计数 |
| `spec_coverage` | 已冻结规格覆盖的权重比例；无规格的项记为 `spec_unavailable` |
| `judged_coverage` | 在有规格的项里，实际判定的比例 |
| `end_to_end_coverage` | 端到端覆盖率（约等于 `spec_coverage × judged_coverage`） |
| `counts.spec_unavailable` | 因没有冻结规格而无法判定的项数 |
| `counts.adapter_withheld` | 已有冻结规格、因宿主扣留适配器而未判定的父项数。这些父项的权重计入已覆盖规格权重 |
| `rubrics[].status` | 每个父项的 `pass`/`fail`/`unknown`，其中 `unknown` 的 `cause` 可标 `spec_unavailable` 或 `adapter_withheld` |
| `trajectory` | 所有 CP 都有分时才有的轨迹分（CP 等权平均） |
| `final` | 最后一个 CP 的分数 |
| `complete` / `finished` | 报告是否完整结束 |
| `missing_checkpoints` | 缺失/无分的 CP |

判读规则：

1. 先看 `coverage`，再看 `score`。`score=100%`、`coverage=14.3%` 只说明“已判定的部分全过”，不能当成整轮通过。
2. `UNKNOWN` 不进已判定分母；它不是 FAIL，也不是 PASS。只有 FAIL 是明确的“要求未通过”。
3. 全 UNKNOWN 的 CP 没有分数；总分只有在所有 CP 都有分时才计算。
4. 模型/执行器故障属于评测异常，不产生游戏 FAIL；重评失败保留此前有效结果和证据。
5. 覆盖率异常低时，先查：`unresolved` 片段、证据模态不可得（例如要求连续录像但 judge 只收截图）、执行器长暂停导致取证无效。

网页查看证据：任务结果页展开父评分点，可看原子项、case、截图/录像和判定理由。批量报告里的 `rubrics[].status` 只给汇总；具体证据回到任务页看。

### 5.7 网页单 CP 快速路径

只想改一两轮或先体验流程时：

1. `New Eval → 评测已有游戏`。
2. 填游戏根目录 → 扫描文件夹 → 勾选当前 CP 入口。
3. 评分标准粘贴该 CP 原评分表（每行一条或 criteria JSON；不要带历史人工得分）。
4. 勾选 **拆分评分点后评测**，粘贴该 CP 原始 prompt，填 CP 编号。
5. 点 **仅评测所选产物**。该模式固定 GPT-6 Astra medium，自动拆分、复核、准备场景和判分；失败即停，不降级。
6. 结果页看 PASS/FAIL/UNKNOWN 和证据。换下一个 CP 时换入口、prompt、评分表、编号，**不同 CP 分开提交**。

取消勾选就回到普通目录评测流程，两者互不影响。

### 5.8 常见错误速查

| 现象 | 处理 |
|---|---|
| “评测服务尚不支持冻结评分规格” | 服务是旧代码，切到 `main` 重启 |
| “Report exists; use --resume or a new ID” | 同 ID 已有报告，加 `--resume` 或换新 ID |
| Resume fingerprint mismatch | 清单/prompt/criteria/游戏源码/计分代码变了；恢复原输入，或确认无已发布结果后用 `--accept-evaluation-code-change` |
| “Game sources changed during evaluation” | 游戏文件被改动，报告作废；还原源码或换新 ID 重跑 |
| 任务停在“评测中”很久 | 正常（浏览器执行 + 多阶段模型调用）；默认 6h 轮询超时后可 `--resume` |
| 分数高但覆盖率低 | 符合协议语义；先解决 UNKNOWN 来源再下结论 |
| criteria 文本与冻结规格不一致 | 用同一函数重新生成 `criteria[].description`，不要手改一边 |

---

## 6. 挖掘模型做得不好的点 → 新评分点

这一节对应 B 流水线。目标不是“再评一遍分”，而是从已有评审证据里找出**现有评分点没覆盖、且顶级模型也会踩**的实质缺陷，写成可追加的父评分点，再回到 A 去拆分和验证。

### 6.1 弱项从哪来

按发现成本从低到高：

| 来源 | 具体动作 | 产出 |
|---|---|---|
| ① 评审必填的 `uncovered_defects` | 每个候选评审时记“rubric 没覆盖但我看到的严重问题” | 自然语言缺陷列表 |
| ② 对抗复核翻案项 | 复核把 PASS 改 FAIL（或反之）的条目，根因即缺陷 | 高置信缺陷 |
| ③ 独立复评分歧项 | 第三方盲评与终审不一致，逐条仲裁 | 口径缺陷或真缺陷 |
| ④ 系统性模式扫描 | 按模式库批量 grep + state 探针：帧步进、未播种随机、接线未调用、HUD 与 state 不一致、对象无界累积、软锁 | 机器级证据缺陷 |
| ⑤ 跨候选交叉 | 所有候选都错 = rubric 盲区；只有弱候选错 = 区分点 | 价值最高的两类 |

归档时按九类处理：机制级、终值/残留、工程级、边界、接线、语义捷径、自包含、可玩性、口径缺陷。机制级、终值/残留、边界、接线类优先转评分点；纯外观/文案且不影响玩法的 low 级问题不要转。

### 6.2 先确保有评审证据

弱项挖掘读取的是 B 的评审产物：

```text
OUTPUT_DATA/sota_eval/reviews/<KEY>.json          # 初审
OUTPUT_DATA/sota_eval/reviews/<KEY>.verify.json   # 对抗复核（可选但强烈建议）
OUTPUT_DATA/sota_eval/rubrics/<KEY>.json          # 评分点与 prompt 文件
OUTPUT_DATA/sota_eval/stage/<KEY>/<LETTER>/       # 匿名候选产物
```

如果还没有，先跑 B 的末轮评审。典型顺序（路径通过环境变量配置）：

```bash
export SOTA_EVAL_RESULTS_ROOT=/path/to/model-results
export SOTA_EVAL_SPEC_187_ROOT=/path/to/187-task-specs
export SOTA_EVAL_USER_A_ROOT=/path/to/user-tasks-2-38
export SOTA_EVAL_USER_B_ROOT=/path/to/user-tasks-39-53

./.venv/bin/python scripts/sota_eval/build_index.py
./.venv/bin/python scripts/sota_eval/extract_rubrics.py
./.venv/bin/python scripts/sota_eval/stage_blind.py --round final
./.venv/bin/python scripts/sota_eval/smoke_rounds.py --workers 4
./.venv/bin/python scripts/sota_eval/audit_runs.py
```

然后通过仓库所用的 agent workflow host 运行 `scripts/sota_eval/review_workflow.js`，传入：

- `repoRoot`：仓库根目录；
- `keys`：要评的题号列表；
- `workers`：并发数，默认 10；
- `mode: "fine"`：仅当题目已有 R 层结果、只补 A/G 细粒度层时使用。

工作流内部会执行“初审 → 对抗复核 → `aggregate.py` 刷新报告”，并支持断点续评。跑完后再跑一次：

```bash
./.venv/bin/python scripts/sota_eval/aggregate.py
```

汇总产物：

- `summary.json`：逐题逐模型分数、SOTA、区分度、档位、建议；
- `pipeline_backlog.json`：细粒度补评、抽检复核、**弱项挖掘待办**；
- `progress_log.jsonl`、`remaining_keys.json`：断点与进度。

两个实现细节：

- `aggregate.py` 里的 `STRONG` 目前硬编码为 `["gpt6", "opus5"]`。如果你的候选模型名不同，SOTA 会显示为空，分档也不可靠；需要按实际模型集调整 `STRONG`（报告里的 `ORDER` 同理）。这是环境适配，不是评分口径。
- 复核不是每题都跑。`needs_verify.py <KEY>` 只在 SOTA/区分度靠近阈值、强候选有 ≥3 条 UNVERIFIABLE，或命中固定 ~1/6 抽检时才输出 `VERIFY`；否则输出 `SKIP`。`review_workflow.js` 会自动调用这个门，手工跑复核时也应先跑。

### 6.3 执行弱项挖掘

通过 workflow host 运行：

```text
scripts/sota_eval/weakness_workflow.js
```

参数：

```json
{
  "repoRoot": "/abs/path/threejs-arena",
  "items": [
    {"key": "T058", "strong": ["B", "A"]}
  ],
  "workers": 4
}
```

- `strong`：本题最强候选的匿名字母，第一个是最强的。通常来自 `summary.json` 中各模型的 `score` 排序。
- 工作流按题并发，每题一个分析 agent；已存在 `weakness/<KEY>.json` 的题会直接跳过。
- 分析 agent **不开浏览器**，只读评审文件、复核文件、rubric 和候选代码；不读 `_private/`、`summary.json`、`run_audit.*`、桌面报告和原始结果目录，也不猜候选是哪个模型。

也可以手工按 `scripts/sota_eval/weakness_prompt.md` 执行。该规程要求：

1. 收集最强候选的全部负面证据：各层非 PASS（含 PARTIAL）、`uncovered_defects`、`suggested_new_points` 中 `would_fail` 含它的、`summary` 和复核 notes。
2. 同一根因只算一条；每条必须有评审证据或亲自读代码核实过的证据；禁止臆造，拿不准不列。
3. 定严重度：
   - `high`：核心玩法不成立/不可通关、软锁或崩溃、prompt 明确要求的主要机制缺失或行为错误、跨轮集成断裂；
   - `medium`：明确需求偏差，如关键数值/条令错误、边界分支缺失、参数残留旧值、确定性破坏、帧率相关速度异常、相机/碰撞妨碍游玩、重开不完全复位；
   - `low`：外观、文案、次要 HUD 瑕疵，不影响玩法。
4. 标注原评分点覆盖情况：`none` / `partial` / `yes`。只有 `none`/`partial` 值得写新点；`yes` 已被扣分的不重复。
5. 把 `medium`/`high` 写成新评分点：`{"name", "criterion", "would_fail"}`。
   - `criterion` = 操作 + 可观察通过条件，具体到可复核；数值/条件优先逐字取自 prompt 或证据。
   - `would_fail` 必须覆盖本题**所有**会失败的候选，不能只写最强候选。
6. 给 `headroom` 和一句理由。

勤写盘：先看 `weakness/<KEY>.draft.json`，有就续做；收集证据、定严重度、写完新点各存一次草稿；完成后写正式文件并跑 `aggregate.py`。

### 6.4 弱项报告的结构

`OUTPUT_DATA/sota_eval/weakness/<KEY>.json`：

```json
{
  "key": "T058",
  "strong": ["B", "A"],
  "weaknesses": [
    {
      "candidate": "B",
      "severity": "high|medium|low",
      "category": "玩法|条令|数值|集成|稳定性|相机碰撞|视觉|工程",
      "desc": "缺陷描述",
      "evidence": "引用的评审条目 id/证据或代码位置",
      "covered_by_rubric": "none|partial|yes"
    }
  ],
  "new_points": [
    {
      "name": "简短名称",
      "criterion": "怎么算对（具体、可复核）",
      "would_fail": ["B", "C"]
    }
  ],
  "headroom": "high|medium|low",
  "headroom_reason": "一句话理由"
}
```

注意 `new_points` 只有 `name`、`criterion`、`would_fail` 三个字段。**这里不写 `atoms`、`contract`、`template`、`cases`、`source_refs`。** 这些是拆分管线的产物，不是挖掘阶段的产物。

### 6.5 硬规则：新评分点必须是父项，不能直接是原子项

这是整套闭环最容易做错的一步。

**正确做法：**

```text
缺陷（自然语言）
  → 父评分点（name + criterion + would_fail）
  → 追加进评分表
  → 拆分管线生成原子规格
  → 独立语义复核
  → 冻结规格
  → 实机评测验证 PASS/FAIL/UNKNOWN
```

**错误做法：**

```text
缺陷 → 手写 atom / contract / cases → 直接塞进评测清单或冻结规格
```

为什么不能直接写原子：

1. **来源锚定会断**：拆分原子的 `source_refs` 必须逐字引用父项原文。手写原子没有父项，无法证明它来自需求，而不是分析员臆造。
2. **语义复核会缺位**：拆分管线的独立复核专门抓合并属性、增项、漏项、弱化、加严。手写原子绕过了这道门。
3. **契约不完整**：原子要同时有 target、conditions、input_or_trigger、expected、evidence、observation、tolerance、cases。手写很容易缺证据模态或容差。
4. **冻结与可比性会失效**：规格哈希基于完整 artifact。手改/拼接的规格无法通过 `validate_rubric_specification`，也无法和已有报告对齐。
5. **评测口径会漂移**：原子是判定层，父项是需求层。把判定层直接当需求层，会让“这条点为什么存在”无法追溯，后续也没法按父项聚合和加权。

如果你已经有一份原子形态的内容，正确转换方式是：把它**改写成父项自然语言**——对象 + 预期行为 + 数值/边界/条件 + 可观察证据——再放进 `rubrics` 去拆分。不要在父项里写 `contract` JSON。

### 6.6 人工复核与追加进评分表

挖掘产物是草案，不能直接入库。作者复核至少做四件事：

1. **证据**：每条 `weaknesses[].evidence` 是否能回到评审条目或代码位置；拿不准的删掉。
2. **去重**：同一根因是否被拆成多条；合并成一条父项。
3. **覆盖**：`covered_by_rubric` 是否判断正确；已被原评分点扣过的不重复加。
4. **可判**：`criterion` 是否写清了操作、观察点和通过条件；不要写“实现良好”“体验流畅”这类无法取证的话。

追加规则（评审轨道）：

- 新点编号从 `N01` 起，跳过原表已占用的 R/N 编号；也可以续接表内最大 N 号。
- **原 `should_have` / `should_not_have` / `scoring_rule` 一律不动**，只追加。
- 原表是“增强表”时，在顶层写 `augmented` 记账：

```json
{
  "rounds": [
    {
      "round": 6,
      "points": [
        {
          "id": "N03",
          "name": "终局 Boss 与胜利时序",
          "criterion": "清完第 5 波后生成三阶段终局 Boss；胜利结算只应发生在 Boss 被击败后",
          "visual": false
        }
      ]
    }
  ],
  "augmented": {
    "source": "评审轨迹缺陷挖掘 2026-10",
    "added_ids": ["N03"],
    "n_added_points": 1,
    "would_fail_by_point": {"N03": ["Step5-Preview"]},
    "headroom": "medium",
    "weight_suggestion": "每条新增点默认 w=3；硬口径 w=8"
  },
  "issues": [
    "缺陷挖掘草案：新增 N 点来自评审轨迹证据，待供题作者复核后转正。"
  ]
}
```

- 权重建议：默认 `w=3`（一条新点约等于三条原评分条目）；需要更强难度时用 `w=8`。最终权重由作者按题目定位决定，不要用权重掩盖不可判的 criterion。
- 自动化落表：`scripts/mine_new_points.py` 能把挖掘结果直接写成增强表的 N 点（并生成 `评分点新增_草案_<日期>.md`）。注意它不读取 `weakness/<KEY>.json`，而是重新读取题目目录下的 `评审轨迹/*.json` 做一次独立挖掘。该脚本当前在 `probe/rubric-revision-loop` 分支，尚未合并到 `main`；使用前先确认分支。`main` 上的标准路径是手工追加，或按 `weakness_workflow.js` 的产物自己写一个小注入脚本。

### 6.7 验证 `would_fail`（不带候选清单不入库）

一条新评分点如果没有“哪些候选会挂”的证据，就不是区分点，只是猜测。验证方式二选一：

1. **重新评测**：把新点加入父项，走第 4–5 节的拆分和实机评测，观察 `would_fail` 中的候选是否确实 FAIL、未列出的候选是否 PASS。
2. **实机取证**：用 `docs/eval-methodology/live-evidence/` 的工具链对候选产物做注入式复现；例如末段机制用注入配方在几秒内到达，记录 PASS/FAIL 和证据。没有 `__arena_state` 的题改用 HUD 文本对账。

验证结果要回写 `augmented.would_fail_by_point`。如果某条点列出的候选实际不失败，处理顺序是：

- 先检查 criterion 是否写得太虚/太严；
- 再检查评测证据是否不足（UNKNOWN 不等于不失败）；
- 仍不成立就删掉这条点，不要用权重或人工解释硬保。

### 6.8 回到拆分与评测

新点入表后，不要重新拆整张表（除非父项文本也改了）。按变更范围处理：

| 变更 | 拆分处理 | 报告处理 |
|---|---|---|
| 只追加新父项 | 为新父项生成新的拆分请求/规格；未变父项复用旧规格 | 新报告 ID；报告里注明规格版本 |
| 修改了某个父项文本/权重 | 该父项必须重新拆分；其他父项可复用 | 新报告 ID；旧报告保留 |
| 删除父项 | 从新清单移除；旧规格/旧报告保留作历史 | 新报告 ID |
| 只改 prompt/需求 | 该 CP 必须重新拆分；旧规格不能复用 | 新报告 ID |

跨模型比较时，所有模型必须使用**同一份新规格**。不要给每个模型分别生成规格，否则分数不可比。

### 6.9 何时停止挖掘

- 连续多轮挖掘都只产出 low 级外观问题；
- 新点的 `would_fail` 无法覆盖任何强模型；
- 新点虽然能抓住弱模型，但 SOTA 全部通过（这可能是梯度点，但不解决“题太简单”）；
- 新点的取证成本过高，导致大量 UNKNOWN（先修契约/证据模态，不要硬加）。

把 `headroom` 和 `would_fail` 如实写进报告，不要为了“看起来难”而堆点。

---

## 7. 闭环、版本与红线

### 7.1 闭环

```text
① 父评分点（人工）
   ↓
② 拆分（生成 → 复核 → 修订 → 父项级发布）
   ↓
③ 冻结规格（哈希、prompt 哈希、语义复核）
   ↓
④ 实机评测（场景绑定 → 原生输入 → 逐原子判定 → 父项聚合）
   ↓
⑤ 评审证据（PASS/FAIL/UNKNOWN + uncovered_defects + 复核翻案 + 分歧）
   ↓
⑥ 弱项挖掘（根因合并、严重度、覆盖判断、would_fail）
   ↓
⑦ 新父评分点（人工复核后追加，N##）
   ↓
   回到 ②（只拆新增/变更父项）
```

### 7.2 版本与可比性

| 对象 | 版本标识 | 规则 |
|---|---|---|
| 冻结规格 | `rubric_specification_sha256` | 同一比较批次必须相同；改任何字段 = 新规格 |
| 评测报告 | `--id` | 一个游戏一个 ID；续跑复用同 ID |
| 评分表 | `augmented` 块 | 记录来源、added_ids、would_fail、headroom、权重建议 |
| 评审结果 | `reviews/<KEY>.json` + `.verify.json` | 复核改判覆盖初审；不得手工改分 |
| 弱点报告 | `weakness/<KEY>.json` | 草案/正式分开；草稿可断点续写 |

### 7.3 红线

1. **不手写原子项**：新评分点只能加到父项层，原子由拆分管线生成。
2. **不改冻结规格**：要改就重新生成 + 新哈希 + 新报告 ID。
3. **不无证据加点评分**：每条新点必须有评审证据或代码核实证据。
4. **不无 `would_fail` 入库**：没有候选清单就无法证明区分度。
5. **不把 UNKNOWN 当 FAIL**：UNKNOWN 不进分母，但要报告覆盖率；大量 UNKNOWN 先修证据模态。
6. **不重复加已被覆盖的点**：`covered_by_rubric=yes` 的不再写。
7. **不改原表**：只追加，保留历史分数可对账。
8. **不跨规格比较**：同一道题、同一份冻结规格、同一 judge harness 才可比。
9. **不把评审 A 项/拆分原子混用**：两者用途不同，见 1.1。
10. **不把 low 级外观问题硬转评分点**：除非题目定位就是视觉质量，否则优先机制、边界、集成、稳定性。

### 7.4 每次迭代的检查清单

- [ ] 父项文本、id、weight 与评测清单逐字一致
- [ ] `history` 只作上下文，未自动追加评分项
- [ ] 拆分管线使用 `codex+gpt-6-astra`，与评测管线一致
- [ ] `semantic_review` 无未解决拒绝项
- [ ] 静态 lint 的 HIGH 项已处理或记录为已知 UNKNOWN
- [ ] 人工抽查覆盖/忠实/绑定三项已完成
- [ ] 规格已冻结，未被手改
- [ ] manifest 预检通过
- [ ] 服务与 CLI 使用同一个 `ARENA_DATA_DIR`
- [ ] 报告同时看 `score` 和 `coverage`
- [ ] 新点来自 `none`/`partial` 覆盖的 medium/high 缺陷
- [ ] 新点是父项自然语言，不是原子/契约 JSON
- [ ] `would_fail` 覆盖全部预计失败候选，并已取证
- [ ] 原表未被改写，`augmented` 记账完整
- [ ] 跨模型比较使用同一份规格哈希

---

## 8. 命令速查

```bash
# 0) 环境
cd /path/to/threejs-arena
git checkout main && git pull
uv sync
uv run playwright install chromium
export ARENA_CODEX_BASE_URL=http://compass.llm.shopee.io/compass-api/v1

# 1) 单 CP 拆分
uv run python scripts/decompose_rubrics.py \
  --input /abs/cp3-request.json \
  --output /abs/rubric-specs/task-cp3 \
  --harness codex+gpt-6-astra \
  --timeout 1500 --max-attempts 5

# 2) 静态可判性体检
python3 scripts/static_measurability_lint.py \
  /abs/rubric-specs/task-cp3/detailed_rubrics.json \
  --json-out /abs/rubric-specs/task-cp3/lint.json

# 3) 准备三条内置游戏的清单（可选）
uv run python scripts/prepare_rubric_cp_inputs.py \
  --tasks-root /abs/3dgamebench_tasks \
  --output /abs/rubric-cp-inputs/my-run

# 4) 实机评测
uv run python scripts/run_folder_trajectory.py \
  /abs/rubric-cp-inputs/my-run/dirge.json --preflight-only

export ARENA_DATA_DIR=/abs/arena-data
uv run arena

uv run python scripts/run_folder_trajectory.py \
  /abs/rubric-cp-inputs/my-run/dirge.json \
  --id dirge-astra-cp-v1 --api http://127.0.0.1:8400

# 5) 断点续跑
uv run python scripts/run_folder_trajectory.py \
  /abs/rubric-cp-inputs/my-run/dirge.json \
  --id dirge-astra-cp-v1 --api http://127.0.0.1:8400 --resume

# 6) SOTA 评审（B）
export SOTA_EVAL_RESULTS_ROOT=/path/to/model-results
export SOTA_EVAL_SPEC_187_ROOT=/path/to/187-task-specs
export SOTA_EVAL_USER_A_ROOT=/path/to/user-tasks-2-38
export SOTA_EVAL_USER_B_ROOT=/path/to/user-tasks-39-53

./.venv/bin/python scripts/sota_eval/build_index.py
./.venv/bin/python scripts/sota_eval/extract_rubrics.py
./.venv/bin/python scripts/sota_eval/stage_blind.py --round final
./.venv/bin/python scripts/sota_eval/smoke_rounds.py --workers 4
./.venv/bin/python scripts/sota_eval/audit_runs.py
# 通过 workflow host 运行 scripts/sota_eval/review_workflow.js
./.venv/bin/python scripts/sota_eval/aggregate.py

# 7) 弱项挖掘（B）
# 通过 workflow host 运行 scripts/sota_eval/weakness_workflow.js
# args: {repoRoot, items:[{key,strong}], workers}
./.venv/bin/python scripts/sota_eval/aggregate.py

# 8) 查看待办
cat OUTPUT_DATA/sota_eval/pipeline_backlog.json
```

---

## 9. 文档地图与分支状态

| 文档 | 内容 | 所在分支（截至 2026-10-18） |
|---|---|---|
| 本文 | 端到端操作手册 | 新增分支 `docs/rubric-workflow-handbook` |
| `docs/rubric-pipeline-overview-zh.md` | 现有总览与导航 | `main` |
| `output/pdf/rubric-decomposition-runbook-zh.md` | 拆分：输入、三种方式、冻结校验、质量口径 | `main` |
| `output/pdf/rubric-eval-run-guide-zh.md` | 跑分：环境、服务、清单、预检、断点、结果判读 | `main` |
| `output/pdf/rubric-probe-and-lint-zh.md` | 可判性探针与静态 lint | `main` |
| `docs/rubric-cp-evaluation.md` | `rubric_cp_v1` 协议细则 | `main` |
| `docs/rubric-option-quickstart.md` | 网页单 CP 快速路径 | `main` |
| `scripts/sota_eval/README.md` | SOTA 评审可执行实现与路径配置 | `main` |
| `scripts/sota_eval/judge_prompt.md` | 初审规程 | `main` |
| `scripts/sota_eval/verify_prompt.md` | 对抗复核规程 | `main` |
| `scripts/sota_eval/weakness_prompt.md` | 弱项挖掘规程 | `main` |
| `docs/eval-methodology/defect-mining/README.md` | 缺陷挖掘方法学（五来源/九分类/计权） | `main` |
| `docs/eval-methodology/defect-mining/挖掘与注入实操手册.md` | 挖 → 写原文 → 拆分 → 抽查 → would_fail → 注入 | `docs/defect-mining-handbook` |
| `output/pdf/rubric-mining-runbook-zh.md` | 挖掘流水线：SOP 机器化、格式对齐 | `probe/rubric-revision-loop` |
| `scripts/mine_new_points.py` | 从评审证据生成 N 点并写入增强表 | `probe/rubric-revision-loop` |

说明：`main` 上的 `docs/rubric-pipeline-overview-zh.md` 引用了挖掘 runbook 和 `mine_new_points.py`，但这两个资产目前只在 `probe/rubric-revision-loop` 分支；`挖掘与注入实操手册.md` 在 `docs/defect-mining-handbook` 分支。本文按“当前可执行”的口径区分了主线路径和分支专属路径，避免读者照着 `main` 找不存在的文件。

---

## 10. 一个最小闭环示例

假设某题评审发现：第 5 波清完后直接弹胜利，终局 Boss 没实现，`bossActive` 是死字段。

1. **挖**：写入 `weakness/<KEY>.json`，严重度 `high`，`covered_by_rubric: none`，`would_fail: ["Step5-Preview"]`，`headroom: medium`。
2. **写父项**：在增强表第 6 轮追加：

   ```json
   {
     "id": "N03",
     "name": "终局 Boss 与胜利时序",
     "criterion": "清完第 5 波后生成三阶段终局 Boss（可破坏部位、硬直暴露核心、按距离选招）；胜利结算只应发生在 Boss 被击败后",
     "visual": false
   }
   ```

   注意：这里只写父项自然语言，不写 `atoms`/`contract`。

3. **拆**：用第 4.1 节拼请求：

   ```json
   {
     "checkpoint": 6,
     "task_prompt": "第 6 轮用户需求原文",
     "rubrics": [
       {"id": "N03", "text": "评分点：终局 Boss 与胜利时序\n判定标准：清完第 5 波后生成三阶段终局 Boss……", "weight": 3}
     ],
     "history": []
   }
   ```

   跑 `decompose_rubrics.py`，得到约 5 个原子（Boss 生成、部位可破坏、按距离选招、胜利时序、Boss 渲染在场）。

4. **抽查**：重点看“胜利时序”的 `expected` 是否真的是“Boss 血量归零事件先于 victory 事件”，而不是被弱化成“第 5 波后游戏结束”。
5. **评测**：把 N03 加入 manifest 的 criteria，挂新冻结规格，跑 `run_folder_trajectory.py`。
6. **验证**：确认 `Step5-Preview` 在 N03 上 FAIL，其他候选 PASS；把结果回写 `augmented.would_fail_by_point`。
7. **下一轮**：如果还想加难，重复第 6 节；如果发现 N03 大量 UNKNOWN，先修它的证据契约（例如把“按距离选招”改成可用 state/截图判定的形式），再重新拆分。

---

## 11. 一句话总结

**父评分点进来，父评分点出去；拆分负责把父项变成可执行原子，评测负责用证据判原子，挖掘负责把评测暴露的盲区变成新的父项。** 任何一步都不要跳过父项层，也不要把原子层的东西直接塞回评分表。
