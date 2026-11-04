# 冻结原子评分接入进度插件

代码提供显式 `atomic_plugin` 验收配置：使用已验证插件准备允许的前提，再由原游戏
接受原生输入，按冻结 atom/case 评分。插件准备成功不代表评分项通过。
默认验收只使用 `atomic`，不自动启用 `atomic_plugin`；`legacy / checkpoint_fresh / checkpoint_bound` 均已从活跃验收配置移除。

当前插件、起点映射、场景规划和 Judge 使用已注册的 **Codex harness**。
GLM-flash、DeepSeek-flash 的接口与 API 尚未提供，这份接入不声称已支持它们。

## 输入与批量入口

先独立构建、验证插件，确定现有 `job_id / attempt_id`；冻结当前 CP 的完整规格和
父项原文/权重。准备一个覆盖该规格**每个完整 case**的宿主政策文件，不由 Judge 自动补政策。

manifest 示例（相对路径按 manifest 所在目录解析；替换现有插件身份与输入文件即可）：

```json
{
  "root": "game/cp6",
  "entry": "index.html",
  "rubrics_file": "cp6-rubrics.json",
  "rubric_specification_file": "cp6-detailed-rubrics.json",
  "atomic_case_policies_file": "cp6-case-policies.json",
  "checkpoint_binding": {
    "job_id": "已有插件的job-id",
    "attempt_id": "attempt-1"
  },
  "variants": ["atomic_plugin"],
  "judge_harness": "codex+gpt-6-astra",
  "progress_harness": "codex+gpt-5.6-sol",
  "judge_timeout": 3600,
  "record_video": true,
  "repeats": 1
}
```

`rubrics_file` 的结构为 `{"task_prompt":"当前CP原文","rubrics":[{"id":"父ID","text":"父原文","weight":1}]}`。
冻结规格必须对应同一 prompt、父ID与权重。目录/入口和插件的游戏版本须完全一致。
`atomic_plugin` 缺规格、绑定或政策时直接拒绝，不替换为其他评分配置。

```bash
# 离线检查输入与计划；不提交评测任务。
PYTHONPATH=.:runtime_module:authoring_module python scripts/run_acceptance.py cp6-manifest.json --id cp6-plugin

# 仅检查服务器OpenAPI；不会提交任务或调用模型。
PYTHONPATH=.:runtime_module:authoring_module python scripts/run_acceptance.py cp6-manifest.json --id cp6-plugin --dry-run

# 显式提交这一配置；服务器才执行映射、规划/审查、原生取证和评分。
PYTHONPATH=.:runtime_module:authoring_module python scripts/run_acceptance.py cp6-manifest.json --id cp6-plugin --yes

# 读取已发布结果，不重新评分。
PYTHONPATH=.:runtime_module:authoring_module python scripts/acceptance_report.py --id cp6-plugin
```

第一条按现有 CLI 约定打印计划后返回非零，提示使用 `--yes` 或 `--dry-run`。
客户端不自动构建插件、不增加对照配置，也不调用独立模型 API。
如需对照，在 manifest 显式选择 `["atomic", "atomic_plugin"]`；这会提交两个真实评测任务。

HTTP 请求仍是 `POST /api/folder-eval`，组合为 `scoring_mode="scene_harness"`、
`scene_harness=true`、`rubric_specification`。绑定使用 API 的 `CheckpointBinding` 格式：

```json
{
  "checkpoint_bindings": {
    "index.html": {
      "job_id": "已有插件的job-id",
      "attempt_id": "attempt-1",
      "case_policies": []
    }
  }
}
```

上面的空列表仅说明嵌套位置；真实请求必须包含冻结规格全部 case 的政策。
OpenAPI 检查要求 `CheckpointBinding.case_policies`；仅有字段仍不能证明旧服务器已经
支持该评分组合，服务端拒绝时停止并保留错误，不尝试其他配置。

`run_folder_trajectory.py` 在 `scoring_protocol=rubric_cp_v1` 下也接受按 entry 填写的
`checkpoint_bindings`，字段与上述 HTTP 请求一致。每轮必须先冻结规格，并为每个绑定
提供完整 `case_policies`；预检会固定实际 attempt、政策和评估代码哈希。旧 manifest 未显式
写 `scoring_mode` 时仍按原指纹恢复，但提交始终使用 `scene_harness`，不会转到旧 evaluator。

## 宿主政策与原生触发

`atomic_case_policies_file` 是 JSON 列表。以下是一行结构示意，真实文件必须覆盖
每个 `(atom_id, case_id)` 恰好一次；空 `contract.cases` 对应 `case_id="default"`。

```json
[
  {
    "atom_id": "U003.cp7.r9.a3",
    "case_id": "case-1",
    "allowed_controls": [],
    "protected_changes": ["enemy.poise", "enemy.broken", "player.echo"],
    "requires_native_transition": true,
    "prior_epoch_upper": null,
    "native_epoch_upper": null,
    "history_refs": []
  }
]
```

这些保护路径是结构示意，必须替换为该候选源码中的真实状态路径。
`requires_native_transition=true` 的 case 不允许映射到插件跳转；上述未知上界不表示0。
从头加载且上界未知时，代码仍保留原子评分路径并把预算记为 `unknown`，不能据此声称
预算已闭合；正式候选的新采样仍须核准完整历史。适用插件跳转的 case 必须由宿主明确列出允许的已验证 control，
保护所有被测结果，并提供已复审的原始历史引用与完整原生场景上界。

历史引用形如 `{"path":"original-history.json","sha256":"文件实际64位SHA256"}`，
路径相对政策文件目录解析，发送到 API 时规范化为绝对路径。程序逐字校验文件SHA；
政策文件本身与全部引用文件也进入 `input_hashes` 和 resume 指纹。
改政策、历史、规格、游戏源、插件版本或评估代码后不能静默恢复旧输出。

上界包含导航、准备、handoff、resume、reload及原生代际；不能退款、把缺失记录当0，
或把一整场共同刺激拆成“容易原子”规避次数。共享场景必须检查全部受影响 case。
宿主政策与源码/完整场景/历史复审是准入依据；声明的 `changes` 和保护路径只是可核查
边界，**不能证明任意 JavaScript 不会改写其他状态**。插件完整性哈希也不是独立审阅签名。

例如可准备 Boss 局部行为的合法场景；通过伤害触发第二阶段、连续弹反触发 Broken、
处决产生回血/回精，则必须有随后原生输入和真实状态变化证据。
不能将准备时安装的阶段、HP、Broken或收益当作这些迁移的 PASS。
绑定场景的额外 `prepare_js` 被禁止；观察不写玩法，测试动作仍使用宿主原生回放。
原合同要求自然取得任务、军衔或历史过程时，插件不能改变该要求。

## 报告与恢复

报告将 `atomic_plugin` 归入 scene family，保留发布的每个 case diagnostic、证据引用、
原子判定与原始分数。核对规格/政策/插件/来源哈希和绑定身份，不重新评分。
`scene_evidence.atomic_plugin.case_starts` 表示选择；`captured_scenes` 保存实际场景的
`invoked / status / atomic_checks` 等记录。仅有 `binding_id` 不能证明跳转实际调用。
`atomic` 与 `atomic_plugin` 同时完成且绑定检查无异常时才报告原子级插件效果。
历史 manifest 中的 `unsupported_combinations` 按历史记录继续显示，不改写旧事实。

网络观察超时后 `--resume --yes` 复用原任务ID，不重复未知 POST。
`checkpoint_judge` 及其 `resume-checkpoint-evaluation` 已废弃，旧调用返回 410。
scene/atomic_plugin 已完成 capture 的恢复走现有 `scripts/recover_atomic_batch.py`
的正式 admission 文件，或 `evaluate_scenes(..., recovery_from=...)`，先核对全部原始
capture、源码、冻结规格、绑定/政策与历史哈希，再只恢复评分；不自动重跑候选游戏。
批量入口只提交 scene/atomic_plugin，不调用旧 checkpoint 续跑接口。

## 完整父项试点

Golden20 v64 末轮基线为123评分父项、1260真实原子、2926源case，另33来源占位。
只读优先表选20个完整父项（118原子/301源case）；这些数量是候选范围，尚未执行。

1. 先用 **U008 CP6 r15**：完整6原子/7case，Opus已有7case全PASS，检查插件前后的
   启动、左右转向、制动、鸣笛、真实卸货反馈，不只复核一个容易原子。
2. 再用 **U003 CP3 r8**：完整4原子/8case，以已有合法存活敌人，通过原生攻击/连续
   弹反到Broken，核对金色、停止移动/攻击；保留正常追击和近战机会，不改HP/稳势。
3. 随后扩展 **U003 CP7 r9** 的完整23原子/37case；首次演示不代表整父完成。
   r9.a5允许披露局部回响余额夹具，该许可不能用于证明原生弹反触发Broken。

来源歧义、候选缺功能、未执行和测量缺口分别记录。插件不能补写候选缺失机制，
也不能解决规则未定义的问题。现有十题的评分与完整执行仍需后续独立验收。
