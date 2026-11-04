# 代码／状态优先的功能 judge

原候选 Source 只读，检查和报告写到单独 work。内置 U008 CP6 Opus5.5 和 T155 适配器；其它游戏需要增加适配器，不能套用其对象字段。

> 本工具是可选的离线代码／状态证据辅助流程，不是 `scene_harness` 的替代路线，也不复活已废弃的 `checkpoint_judge`。结果固定为 `formal_ranking=false`，不能进入正式排名或与正式评分混算。正式评分边界见[当前拆分与评估流程](../../docs/rubric-current-split-evaluation-zh.md#6-单一正式评分与历史兼容)。

流程：输入及 Source 哈希核对 → 原代码函数检查 + 实际状态核对 → 同 Source 的已审查证据 → 父项汇总 → 未决项小包 → HTML 报告。

命令（从仓库根执行）：

    python scripts/functional_judge/run.py preflight --config /path/config.json
    python scripts/functional_judge/run.py run --config /path/config.json

run 不调用模型、不启动浏览器。首次执行本地 Python／Node 检查，之后完整缓存复用。代码、评分点、口径、证据或 checker 改变后使用新 work；不同候选不能复用旧判断。

缺少原生证据时单独采集：

    python scripts/functional_judge/run.py capture --config /path/fresh-config.json --execute

没有 --execute 仅检查输入。采集使用原控件和原 Source 已有的位置 API；位置只作准备，不证明运输或测试成功。失败不自动重试，采集器错误不记为游戏 FAIL。输出在 work/native/native-state.json，不自动把旧分数授给新证据。采集后须审查新证据并准备新的评分配置与空 work，不能把采集目录直接当作已评分 work 复用。

配置使用 functional-judge/v1，包含 adapter、source、entry、work，以及 inputs 下的 source_manifest/spec/policy/review/native_input SHA 引用。路径相对 config。limits 可设置 local_check_timeout_seconds（默认30）和 max_atom_packet_chars（默认12000）。具体实际配置随评测产物交付。

Source 文件清单复用仓库 folder_eval.web_files，与原 Arena Source 身份一致。review 必须绑定 Source、完整 spec、policy，并给出各父项依据、证据引用及必要检查；不能拿固定 PASS 标签评另一份代码。嵌套图片、录像和原记录也核对 SHA。

输出：

- checks.json：本地代码／状态检查；函数级受控输入与原生操作分开记录。
- results.json：全部父项、权重、依据和得分区间；UNKNOWN 不当失败或零分。每条父项附 `evidence-contract/1`，记录实际协议、证据方式、judge/effort、规格/Source/运行/评估代码 SHA、证据引用、观察/执行/准入状态。当前协议为 `functional-judge/v1`，所有判定固定 `admission_status=diagnostic`，即使 PASS 也不自动获得正式准入。
- review-packets.json：未决原子的完整合同及必要引用；题面未定义的口径标记 send_to_model=false。
- report.html：结果表。
- manifest.json、checks.receipt.json：输入输出身份与断点复用。

相同输入不重复采集、调用模型或执行已完成的本地检查。调用和 token 指标仅表示本次 pipeline，不能当成历史整项消耗。当前不连接默认评测 API。

    python -m unittest discover -s scripts/functional_judge -p 'test_run.py' -v

测试覆盖缓存、断点、输入／Source／图片变更、结果损坏、异源 review、判断矛盾、可配置适配器、并发锁和错误归因。U008 实测配置与数据是评测产物，不向本代码目录提交候选源码、密钥或大视频。

迁移另一题：添加该题代码／原对象读取适配器，提供同结构的 manifest/spec/policy/review，保留通用哈希、缓存、汇总和报告阶段。通用 runner 已做 U008 回归和 T155 局部迁移验证；未声称任意题可免适配运行。

## 可配置适配器（跨题入口）

内置标识支持 `u008-opus-cp6` 和 `t155-state-evidence`。新题可用 SHA 固定的描述文件，执行器不再修改：

    "adapter": {"path": "my-adapter.json", "sha256": "描述文件SHA"}

描述文件内容：

    {
      "schema": "functional-judge-adapter/v1",
      "id": "my-task-v1",
      "checker": {"path": "my_checks.py", "sha256": "检查器SHA"},
      "capture": {"path": "plan_capture.py", "sha256": "采集器SHA"}
    }

检查器可为 Python 或 JavaScript，参数为 `SOURCE NATIVE_INPUT_JSON`，stdout 返回 `{"checks":[{"name":"...","status":"PASS|FAIL|UNKNOWN"}]}`。检查器不能位于被评测Source内；采集器可省略，省略时capture会明确拒绝而不会套用U008流程。

通用 `adapters/plan_capture.py` 复用仓库原生Plan执行器。config的inputs提供SHA固定的 `capture_plan`、`capture_review`；计划中的观察表达式、动作、字段对应由题目适配，源码仍只读。通用采集禁止插入代码/prepare_js写结果，已有状态/位置插件的合法准备应放在经审查的题目collector内。采集与评分不混为一次自动PASS。

输入引用支持 `json_pointer`，可直接读取存档JSON的子结构，无须复制整份原记录。自动检查规则可设review parent `status=CHECKS`，并声明全部 `covered_atoms` 与 `required_checks`；缺必要检查或未覆盖全部已发布原子，不能给整父项PASS。完整spec未发布的父项保留在分母，生成明确的未决说明。

同一work有进程锁，重复后台任务不会重复执行或覆盖。结果变化要使用新work，已有U008已发布结果不改。

跨题实测：T155已有记录和新原生采集均经过同一runner；实际操帆/转向已记录，但穿风两侧换舷和动量损失未测完，因此T155仍是局部迁移验证，不是整题得分。U008回归结论不变。
