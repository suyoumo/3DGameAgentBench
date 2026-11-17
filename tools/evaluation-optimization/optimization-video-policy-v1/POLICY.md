# HardBench37 选择性视频录制策略（optimization-video-policy-v1）

日期：2026-11-16。裁决：用户 2026-11-16 17:00 —— v3 审核 B3（record_video 默认
全关）**被否决**（审计回放价值 > 墙钟节省），改为选择性策略：

| 被评模型（manifest tasks[].model） | 默认 record_video | 理由 |
|---|---|---|
| `gpt6astra` / `opus5.5` / `opus5`（饱和判定三基准模型） | **true（开）** | 饱和判定基准的审计回放通道 —— 全语料最高审计价值 |
| 其余全部模型 | **false（关）** | 判票必要性为零（契约证实），省 capture 墙钟与磁盘；可 CLI/profile 显式开 |

覆盖优先级（高→低）：**CLI（--record-video / --no-record-video）> profile 显式
声明（顶层 record_video / policy.record_video）> 模型名默认**。基准模型显式关视频
属于审计通道降级，需 `--allow-benchmark-video-off` 显式确认并被记录为
`audit_downgrade`（防一次无声误操作关掉最高审计价值通道）。

## 一、为什么三基准模型的视频是最高审计价值

三基准模型 = `saturated-atom-scope.json` / `saturated-parent-T095.json`
（schema `hardbench-three-model-saturated-parent-scope/v1`）的
`required_models = ["opus5.5", "opus5", "gpt6astra"]` —— 饱和判定
（pre-frozen common hard subset，35 任务 / 1780 剩余原子 / 3560 目标槽）的
判据来源：一个父项进入冻结难子集当且仅当三模型判票语义饱和。因此：

- 三模型的运行就是「难子集边界」的**判定材料本身**。任何对边界判定的争议
  （判票融合、状态取证、事件链）最终回放都指向这三模型的执行过程；
- 整段视频（whole-scenario video）是唯一能回放**完整时间线**的模态：截图是
  采样（每动作一帧 + 采集缺口），state/event 是 observe_js 离散观测，只有视频
  能回答"两次观测之间到底发生了什么"这类审计问题；
- 关掉它们的视频 = 把最高审计价值的回放通道二值丢弃 —— 这正是 B3 被否决的
  原因。选择性策略把墙钟节省留给非基准模型，把回放通道留给基准模型。

## 二、为什么关视频不影响评分（判票模态不受影响）

1. **冻结契约证实**：`actor-evidence-v61/app/services/scene_harness.py:861` ——
   "When recording is enabled, whole-scenario video is archived for replay.
   **Raw video is NOT attached, decoded or viewable by build, review or judge
   models.** Only attached screenshots provide rendered evidence; do not
   prescribe watching raw video as a repair."
   raw video 永不进入 build/review/judge 任何一环。
2. **v3 审核语料核算**（`diagnostic-anonymous-code-review-v3/summary.md` B3，
   第一性校验）：整段录像对全部 **3598 原子判票必要性 = 0**；连 video kind
   （71/3598 实例）消费的也是 "judged frame sequence" = **截图序列**，
   不是录像文件。
3. **判票必需模态原样保留**：关视频只关 capture 侧整段视频编码落盘；判票吃
   的四类通道 —— **state**（observe_js 观测）、**event**（原生事件/native
   history）、**image**（截图序列）、**source**（源引用）—— 全部不受影响
   （P0-A launcher 的 channel_report 判票前通道门也不含 video 通道）。
4. **评分等价性**：视频存在与否不改变任何 judge 输入字节，故对任意判票、
   融合、聚合的评分结果零影响（合同证实 + 上述契约）；视频的角色是
   **审计回放证据**，不是评分输入。

## 三、集成契约（P0-A launcher）

生效值由 `video_policy` 模块解析，launcher profile 不再硬编码：

- **字段**：profile 顶层可选 `record_video`（bool）与 `policy.record_video`
  （bool）；同时出现必须相等。示例：
  `profiles/t092-v97-example-with-record-video.json`（真实 T092 v94/v97 冻结
  材料批，被评模型 opus5.5 → 基准模型 → 开）。
- **模型名解析**：冻结 manifest `tasks[*].model`（全批必须同一）权威；manifest
  无该字段时允许 profile 顶层 `model` 兜底；两者同时出现且不同 → 拒绝（防策略
  逃逸）。
- **一致性闸**：`policy.record_video` 属于冻结批字节（P0-A validate_material 的
  manifest policy == profile policy 逐字相等检查覆盖它）；生效决策（含 CLI 覆盖）
  与之矛盾 → 响亮 Stopped，要求重钉 manifest 而不是运行时绕开。
- **采集边界强制**（`launcher_integration.video_capture_enforcement`，包在 P0-A
  guarded_runner 内层，与 launcher 自身 patch.object 同机制同层）：
  - 生效 ON：`driver.execute_plan` 的 `record_video` 入参必须为 True（冻结
    driver 现世代 `run_artifact_validation.py:1140` 恒传 True），否则响亮拒绝；
    行为零改动。
  - 生效 OFF：对冻结 driver 三个视频面一致改写 —— `execute_plan(record_video=
    False)`、`validate_captured_runtime(record_video=False)`、`capture_receipt`
    回执旗标改写为 False。**回执永不谎报**：receipt 声明的永远等于实际采集的。
    判票必需模态（state/event/image/source）不在改写面内，原样通过。
- **审计落盘**：decision record（schema `hardbench37-video-policy/v1`，含用户
  裁决、scene_harness.py:861 契约、饱和 scope、v3 B3 核算四个证据锚点）进入
  `--check` 摘要与 main-acceptance 期望（`video_policy` 块）—— MAIN 审批即
  绑定视频决策，含 `audit_downgrade` / `audit_upgrade` 标记。
- **已知边界（如实申报，进入 check 摘要）**：
  1. 冻结 `run_artifact_validation.py:845` reuse_capture 只复用
     record_video=True 回执 → 本 driver 世代的 OFF 采集不可被 capture-reuse
     （终结态；复用 OFF 采集需未来 driver 世代支持）。
  2. 冻结 `run_artifact_validation.py:915` 写入 request.json 的
     record_video:true 字面值不改写（它是 capture-reuse 全字典等式的一部分）；
     每候选权威真相是 capture-completed.json 回执（已如实改写）。

### 原生采纳（未来 P0-A 修订时的三行 diff）

```python
import launcher_integration                     # optimization-video-policy-v1/
launcher_integration.install(launch_template)   # load_profile/check_summary/
                                                # expected_acceptance/guarded_runner
                                                # 获得 record_video 支持
# CLI 入口换成：
return launcher_integration.run_cli(launch_template, argv)  # 增析
                                                # --record-video/--no-record-video/
                                                # --allow-benchmark-video-off
```

本 v1 交付按 adaptive-throttle-v1 先例**不改 P0-A 已交付文件字节**（其
`launcher_template_sha256` 已被 acceptance 钉扎，原地修改使既有 acceptance 全部
过期）；原生采纳留给下一次 P0-A 修订，行为与安装版逐字节等价。

## 四、CLI 用法

```bash
# 策略解析（manifest 作者 / 运维）
python3 video_policy.py --model opus5.5                  # → record_video: true
python3 video_policy.py --model glm-4.7                  # → record_video: false
python3 video_policy.py --model glm-4.7 --record-video   # → true（CLI 覆盖，audit_upgrade）
python3 video_policy.py --model gpt6astra --no-record-video                  # → 拒绝（exit 2）
python3 video_policy.py --model gpt6astra --no-record-video \
                          --allow-benchmark-video-off                         # → false（audit_downgrade）

# launcher（带策略 CLI 覆盖；其余参数原样）
python3 launcher_integration.py --profile <profile.json> --check
python3 launcher_integration.py --profile <profile.json> --check --record-video
```

## 五、证据锚点清单（全部只读冻结工件）

| 锚点 | 证明 |
|---|---|
| `actor-evidence-v61/app/services/scene_harness.py:861` | raw video 永不被 build/review/judge 消费（判票零依赖） |
| `saturated-atom-scope.json` / `saturated-parent-T095.json` | 三基准模型清单 = required_models（审计回放通道归属） |
| `diagnostic-anonymous-code-review-v3/summary.md` B3 | 整段录像对 3598 原子判票必要性=0；全关方案被否决的裁决记录 |
| `actor-evidence-v61/scripts/run_artifact_validation.py:768/845/915/1094/1140/1158` | 冻结 launcher-driver 世代视频面恒 True（集成改写面的依据） |
| `actor-evidence-v61/scripts/run_full_task_evaluation.py:8/1330-1332/1431/1450-1456/1463-1464` | manifest `policy.record_video` 既有 opt-out 机制（B3「既有policy字段」所指；fresh/builder 路径原生支持） |
