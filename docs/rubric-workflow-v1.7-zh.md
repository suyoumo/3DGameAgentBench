# v1.7：hidden 联合生成与批量实测

本版接续 [v1.6](rubric-workflow-v1.6-zh.md)，保持“题面与旧表 → 父子联合生成 → 独立审查与有界修订 → 实机校准”。新增最终轮 hidden 联合生成，以及少量父项共享取证。开放发现与 UNKNOWN 仍需诊断，审查不要求批准票。

## 1. 逐轮 public

每轮使用 `scripts/author_atomic_rubrics.py`，输入完整当轮 prompt、必要历史及原父项。生成新父项、原子、原表审计和题面覆盖台账，public 不读取候选产物。生成成功不表示已实际可评。

十题正式输入为86轮、723个原父项。先让十题首轮都经过实测，再扩展后续轮次；同轮五模型使用同一冻结规格。长任务用冻结工作树，分别记录输入、生成器及评估器哈希；改代码后另开版本，不混算旧分。

已有审查稿可以直接接续修订，避免重新开始生成：

```bash
python scripts/author_atomic_rubrics.py \
  --task-id T001 --input /path/to/CP01.json \
  --revise-from /path/to/prior/authoring.json \
  --calibration-reports /path/to/native/result.json \
  --output /path/to/revision --max-attempts 2
```

`--calibration-reports` 可省略，仅凭已有真实审查发现修订。宿主核验旧工件哈希、真实题面、能力、父子规格和实际审查对应关系；实测报告必须绑定同一旧规格，且运行时源码、评估器未改变。模型先修原稿，随后实际独立审查，不再先重复审查旧稿。实测反馈用于区分标准错误和评估器缺口，不能据UNKNOWN删要求或放宽阈值。

接触实测反馈的版本如实标记 `public_artifact_blind=false`，这个标记会沿后续修订传递；其要求依据仍是题面，五模型须统一重评同一修订版本。不能把它宣称为未接触结果的公共标准。`--reuse-draft` 仅复用未接触实测的生成稿；含实测来源的草稿应通过 `--revise-from` 保留完整出处。

## 2. 最终轮 hidden

```bash
python scripts/author_hidden_atomic_rubrics.py \
  --input /path/to/design-request.json \
  --public-specifications /path/to/cp01/detailed_rubrics.json /path/to/cp02/detailed_rubrics.json \
  --output /path/to/new-hidden \
  --harness codex+gpt-6-astra --max-attempts 2
```

输入为 `DesignRequest`：连续完整 rounds、实际 prompt、原表、能力列表和可选匿名材料。提供产物时须覆盖 A01..A05 五候选，轮次发现范围相同。public 规格须恰好覆盖每轮一份，题面逐字匹配；hidden 只读这些表并记录哈希。

材料可以包含源码、实际观察记录和 PNG/JPEG 图片。文本 `sha256` 对应实际提供的 UTF-8 内容，图片哈希对应原图片字节。JPEG 会真实转成 PNG 供模型查看，保留两种哈希。`prepare_rubric_design.py` 仍接收 PNG；源码片段现在记录片段哈希，完整文件哈希保存在 scope。旧片段输入若用完整文件哈希，应重新准备。

生成与审查看到相同匿名材料。产物只启发发现：hidden 还须说明常识依据、题面语境、合法替代、与 public 区别及最终轮适用性。明确题面要求归 public，不能重复计分；不以某模型失败为新增要求的理由。初始截图不代表玩过游戏，源码推测不冒充行为实测。

输出 `authoring.json` 和独立的 `detailed_rubrics.json`，可直接交给原生校准 CLI。hidden 仅在最终轮评分，与 public 分账，五候选共用同一表。允许零条 hidden，此时输出 `AUDITED_EMPTY_HIDDEN`，没有占位规格或伪造分数。旧 `design_rubrics.py` 保留供复现，新入口不经过旧批准门。

## 3. 共享取证

```bash
python scripts/calibrate_authored_rubrics.py \
  --specification /path/to/detailed_rubrics.json \
  --source /path/to/game --entry index.html \
  --output /path/to/new-calibration \
  --group-size 3 --max-attempts 2
```

默认 `--group-size 1` 逐父项隔离。2–4表示少量连续父项共用一次场景构建与取证；契约、逐原子结果和完整父项分母不变。组执行失败记录 `group_failures`，再逐父项尝试。组内真实 FAIL 或 UNKNOWN 不触发重抽判分。每个父项的 `trial.json` 记录是否共享取证。

分组减少重复开销，不保证每项得分。适配器错误、证据不足、规格缺陷、游戏真实违例分别保留；父项已有 FAIL 也不表示所有子项都测完。

## 4. 已有实测与限制

- T001/GPT6/CP01 旧先导草稿：角色外观父项真实 FAIL；四方向 case PASS，速度 UNKNOWN。普通速度被过度强化的问题已进入新版生成提示，仍需新版实测验证。
- T119/GPT6/CP01 交付父项：源码归属、Three.js 脚本、真实 file:// 启动和三维呈现四原子均 PASS。只选测此父项，完整父项覆盖为1/15。
- hidden 新入口与分组执行仍需批跑校准。实现及单元测试通过不等于十题或五模型评分完成。
- T068 尚未用新规格重评；音频、原始视频直接判读和 advisory 保存证据恢复仍未实现。有效要求因缺通道未测时，应补评估器，不能删要求或记通过。
