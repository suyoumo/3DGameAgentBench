# v1.11：明确排除音频与复用旧工件

本版支持在父子联合生成时冻结“不评音频”的范围，并保留适用的旧规格、证据和评分。生成、拆分、审查、场景构建和判分默认使用 `codex+gpt-6-astra`；显式模型参数优先。已有工件保留实际模型及原始哈希；新模型、新范围使用新的输出目录。

## 1. 模型条件

public/hidden 联合生成、旧表拆分及审查、原生校准、`rubric_cp_v1` 和固定证据重复实验的 CLI 默认使用 Astra。文件夹 rubric 入口保留显式传入的模型，生成、进度控制和判分分别按冻结的参数执行。普通归档任务及全局 `HARNESS_PRESETS` 不受影响。

用 `--harness` 可以显式选择并记录本轮条件。历史稿可作为修订来源，但新稿须保存 `revised_from`；旧判分不能改标签后混入其他模型条件的成绩。被评游戏来自哪个模型，与拆分/判分模型是两回事。

## 2. 冻结音频排除清单

先逐条检查真实 prompt 及必要历史，选取最小音频原文片段，保存 JSON 列表。不要用关键词过滤整句或整父项。以下是 T119/CP01 的一个示例，其他题必须使用各自实际原文：

```json
[
  {
    "checkpoint": 1,
    "source_quote": "Synthesize audio with WebAudio — wind whistle, line hum, splash.",
    "reason": "当前不评音频；保留玩法、HUD与确定性要求。",
    "retained_quotes": [
      "HUD: speed, line-length difference, kite bearing.",
      "Fully deterministic: no randomness, fixed `1/60` s step, identical key sequences replay frame-identically."
    ]
  }
]
```

`checkpoint` 与原文绑定；`retained_quotes` 指定相邻混合要求中仍须覆盖的非音频片段。没有音频要求的轮次可以使用空列表。每轮清单可包含截至本轮的历史片段；hidden 使用完整清单，并检查各轮 public 的对应前缀范围一致。

```bash
python scripts/author_atomic_rubrics.py \
  --task-id T119 --input CP01.json --output public-no-audio \
  --exclude-audio --scope-exclusions audio-exclusions.json \
  --harness codex+gpt-6-astra --max-attempts 2
```

启用后，`evaluation_scope` 进入生成与审查上下文、规格来源、工件和哈希。当前轮排除片段须逐条进入 `out_of_scope` 覆盖台账，不绑定评分父项；纯音频旧父项须留原文及排除理由，混合父项保留非音频部分后修订。排除项不作为 UNKNOWN、游戏 FAIL 或有效评分分母。

校验器拒绝未获冻结清单授权的排除、范围丢失、音频通道父项、排除原文回流评分要求，以及遗漏指定保留片段。结构校验不能自动证明所有自然语言语义正确，仍需要 advisory 审查和真实校准。例如 clicker 的声音可以排除，但满弓事件、释放窗口和 HUD 状态仍要评；去掉蒸汽的嘶声也不取消预警时长和敌人避让。

当前支持仍含至少一个有效父项的规格。整轮仅有音频时，现有非空规格协议会拒绝，不能伪造一个普通评分项。旧的 `design_rubrics.py` / 导出后再拆分入口不支持携带此范围，会显式拒绝；使用上述 direct 入口及 hidden 联合生成入口。

## 3. 修订旧稿后再评分

已经完成且仍适用的旧稿、证据和评分直接复用，保留原作者与判分模型；不要只因默认模型改变而重跑。存在真实音频义务或已经确认的父子语义问题时，才把旧稿作为修订输入，在新目录生成并审查：

```bash
python scripts/author_atomic_rubrics.py \
  --task-id T119 --input CP01.json --output revised-no-audio \
  --revise-from old-public/authoring.json \
  --revision-reason '排除音频，保留相邻玩法；核查旧审查中指出的具体父子语义问题。' \
  --exclude-audio --scope-exclusions audio-exclusions.json \
  --harness codex+gpt-6-astra --max-attempts 2

python scripts/calibrate_authored_rubrics.py \
  --specification revised-no-audio/detailed_rubrics.json \
  --source game --entry index.html --output calibration-no-audio \
  --harness codex+gpt-6-astra
```

`--revision-reason` 仅与 `--revise-from` 一起使用，实际进入模型上下文和修订沿革。它不是新题面，不授权增加题目义务。审查意见是待核查的问题，不能因为有意见就盲目改标准。

同一输出不能在恢复时切换模型、范围、请求或评估器。旧稿首次迁移到排除音频范围会记录范围变更；已经冻结的范围不能在原修订链中静默更换。所有被评候选须使用相同的新规格和评分条件，不能直接混算范围变更前后的分数。

对实际没有音频义务、且对应历史范围前缀为空的旧 public，可以保留原规格字节与哈希，并在运行注册表中保存调用方的范围适用证明。该证明绑定原请求、规格、authoring 工件及空范围文件的哈希，并记录对原 prompt/history、父项、原子和未决项的审查依据。没有 `audio` 通道本身不能证明语义上没有音频要求。证明不意味着其余语义问题或未测项已经解决。

若标准本身不变，只需修正取证路线，可在新目录补评指定父项并带入此前的失败诊断：

```bash
python scripts/calibrate_authored_rubrics.py \
  --specification public/detailed_rubrics.json \
  --source game --entry index.html --output calibration-followup \
  --parent-ids T089-CP01-P13 --feedback-from calibration-original \
  --harness codex+gpt-6-astra
```

`--feedback-from` 读取旧目录的 `calibration-input.json`、`result.json` 和 `trials.json`，要求同一源目录、入口、完整源文件哈希及同一规格，核对旧报告与试验记录的一致性。新工件保存这三个文件的 SHA256、旧评估器代码与模型来源；新版本评估器可以使用这些诊断修正路线。仅本次所选父项的缺口或失败原因进入构建反馈，旧判决不作为新证据。新场景仍须审查、实际执行并独立判分，未测项和完整父项分母继续保留。

这不是规格修订或旧分数合并入口。规格变了须重新校准；旧记录不完整、来源或报告绑定不一致时，在调用模型前拒绝。未传此参数的调用保持原行为。

## 4. hidden 与重复判分

hidden 联合生成也接收 `--exclude-audio --scope-exclusions <完整清单>`；`--public-specifications` 必须提供同一范围的各轮 public。音频排除不改变候选发现范围，五候选与显式三候选探索的原有规则继续适用。

若其中有上述未改写的旧 public，可通过 `--legacy-public-scope-certificates <JSON列表>` 提供 `legacy_public_empty_audio_scope_v1` 证书。每项绑定 `checkpoint`、`specification_sha256`、空 `evaluation_scope` 和明确无音频义务的 `review`；证书进入新 hidden 的上下文、工件及哈希。只接受完整历史前缀也为空的情况，不能以此跳过真实音频范围修订。

```bash
python scripts/repeat_atomic_judgment.py \
  --attempt completed-evidence-attempt --output repeat-experiment \
  --harness codex+gpt-6-astra --repeats 3
```

重复工具先按原捕获条件核验已冻结证据，再按指定模型独立判分，记录 `source_judge_harness`、`judge_harness` 与 `condition_matches_capture`。底层 API 省略 `harness_id` 时仍保留原样复现行为；新 CLI 默认 Astra。改用其他模型重判，只能诊断该判分模型在固定证据上的一致性，不能证明该模型的取证链路已经稳定。

未决、调用错误及 UNKNOWN 不算有效 PASS/FAIL 一致。三次重复是试点，不证明准确性或 95% 一致率；五模型全轮成绩仍需同规格校准、实际评分与更充分的重复实验。

## 5. 原子判定、父项汇总与传输改进

实际评估对象是原子子项及其 case。父项保留原文和权重，由程序汇总，不另作一次模型判分：

- 任一原子 FAIL，父项即为 FAIL，即使另有 UNKNOWN 或适配器阻断；各子项原始状态和未测缺口仍完整保留。
- 没有 FAIL 时，全部原子及其 case 完整 PASS，且没有未决要求，父项才是 PASS。
- 没有 FAIL 但存在 UNKNOWN、未测或阻断时，父项保留 UNKNOWN、EVALUATION_BLOCKED 或 SPEC_UNAVAILABLE 等实际状态。不能把这些状态中的 `passed=false` 一律解释为游戏失败。

从 golden20 分支提取的四项通用改进已接入原有链路：

1. VISUAL 原子允许通过 `evidence_any_of` 声明视觉取证替代路径。公共 evidence 没有图像/录像时，每条替代路径都必须含 image/video；实际判分仍核对真正提供的渲染证据。
2. 模型响应可包含严格的单一 JSON 代码围栏，或不超过500字符、4行的纯文字前言后接唯一完整 JSON。多个 JSON、尾随文字、结构化前言仍拒绝；保留原始响应和解析回执，不修补审查意见或评分内容。
3. 图像判分按完整 scenario 分批，每次最多48图，不丢图、不拆散同一场景的证据。单场景超过48图会明确报容量错误，需要调整场景采集设计；不能删证据后判成功或计为游戏 FAIL。
4. 额外识别官方 r160 `three.min.js`、r185 `three.core.js` 和 `three.module.js` 的已核验 SHA256，只省略字节完全相同的库正文。未知或修改后的源码继续完整传输，运行快照不改动。

这批改进沿用现有完整规格、原生评分、恢复和来源校验。旧结果保留实际模型和代码版本；长期运行继续使用其冻结 checkout，更新代码时使用新的运行目录。
