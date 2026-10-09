# 按每轮原始评分表评测已有游戏

协议：`rubric_cp_v1`。每个 CP 使用自己原有的 prompt 和评分表；此前轮次仅作为理解上下文，不自动追加为本轮评分项。

网页单 CP 操作见[拆分评分点：操作说明](rubric-option-quickstart.md)。

## 数据与流程

已有 `Task Prompts` 下的逐轮文件直接复用。`scripts/prepare_rubric_cp_inputs.py` 从原评分表提取标题和判据，排除人工得分和备注；不会生成或重写题目。标题与判据冲突时两者都保留。现有三条游戏轨迹共 20 个 CP、128 条父评分点；猫咖的生成模型未记录，清单不猜测其身份。

每个 CP 先由 `codex+gpt-6-astra` 拆分和独立调用复核，再保存完整 `detailed_rubrics.json`。随后对游戏产物生成场景、审查、执行、判定。所有模型调用都使用 Astra，共享调用层的 reasoning effort 为 `medium`；浏览器负责执行原生输入。

规格随任务持久化，原始父项 ID、文本、权重必须对应。每个原子及其 case 都要映射到测试场景；同一场景可同时检查同一父项的多个原子，各自判定。跨模型比较应使用相同的 `rubric_specification_file`，避免为每个模型重新拆分评分标准。

LOGIC 使用契约指定的真实运行状态、事件、几何或画面测量，不能用源码常量替代；VISUAL 必须使用真实渲染图片。时序要求按契约绑定时钟、观察区间和采样；原生事件日志和连续快照分别说明。`record_video=true` 时保存录像；judge 实际接收状态与图片序列，不能宣称读取了未传入的原始视频。

执行器记录按键下发、观察与截图的主机时间边界，以及导航和截图的页面时钟。导航触发的 response_delay 上界可用期限内完成的原始截图证明，绑定的期限必须来自冻结规格并经复核；这不证明精确首次出现时间，也不适用于准备后的画面、动作触发、轨迹或 throughout。单步或步骤之间发生超过执行器容限的长暂停时，该次取证无效，不计游戏失败。

格式、引用、覆盖和证据模态校验不证明 LLM 语义判断准确。原题歧义和不可得证据可产生 UNKNOWN；错误适配器、伪造引用或缺证据的 PASS/FAIL 必须重试，不能自动转换成可发布的 UNKNOWN。

## 结果与计分

- case → 原子 → 父 rubric：有 FAIL 则 FAIL；否则有 UNKNOWN 则 UNKNOWN；全部 PASS 才 PASS。
- 未解决的原文片段保留为 UNKNOWN 诊断，不丢弃。分类角色未知本身不代表功能未知。
- 每 CP 按父 rubric 原权重计算；未给权重默认 1。显式权重必须为有限正数。
- UNKNOWN 不进已判定分母；同时报告项目覆盖率和权重覆盖率。全 UNKNOWN 的 CP 无分数。
- 题目总分为所有 CP 分数的等权平均，另报最终 CP 分数。任一 CP 缺失、失败或无分时，完整题目总分为空。
- 模型或执行器错误属于评测异常，不产生游戏 FAIL。首次失败任务有终态，重评失败仍保留此前有效结果和证据，并单独记录失败尝试。

旧 change 协议报告继续使用原算法。新协议通过 `scoring_protocol` 显式区分。

## 运行

准备全量清单（只读原题和游戏文件，不调用模型；输出目录必须不存在）：

```powershell
.venv/Scripts/python.exe -X utf8 scripts/prepare_rubric_cp_inputs.py --output data/rubric-cp-inputs/my-run
```

本次已准备 `data/rubric-cp-inputs/three-games-20261004/{dirge,gun,cafe}.json`，分别为 7、6、7 个 CP。

先做离线预检：

```powershell
.venv/Scripts/python.exe -X utf8 scripts/run_folder_trajectory.py data/rubric-cp-inputs/three-games-20261004/dirge.json --preflight-only
```

启动更新后的 Arena 服务，让 CLI 和服务使用同一个 `ARENA_DATA_DIR`。新的数据库字段由服务启动时自动添加。正式执行会先检查服务的 OpenAPI 是否支持固定规格，再调用模型：

```powershell
.venv/Scripts/python.exe -X utf8 scripts/run_folder_trajectory.py data/rubric-cp-inputs/three-games-20261004/dirge.json --id dirge-astra-cp-v1 --api http://127.0.0.1:8430
```

枪战、猫咖使用各自清单和不同 report ID。上述正式执行命令会启动模型调用；本次准备和离线预检没有执行它。

中断后以同一清单、ID、服务地址加 `--resume`。成功保存的拆分不重做，已创建任务不重新 POST，已有终态任务会刷新以获取重评结果。输入、游戏或计分代码变化时拒绝恢复；提交状态不确定时保留 task ID 的核对要求。游戏源文件变化会使报告失效，不再给完整题目分数。

清单格式示例：

```json
{
  "scoring_protocol": "rubric_cp_v1",
  "title": "游戏名称 / 模型轨迹",
  "root": "C:/games/example",
  "rounds": [
    {
      "checkpoint": 1,
      "entry": "cp1/index.html",
      "prompt_file": "C:/tasks/example/round1_prompt.md",
      "criteria": [{"id": "cp1.r1", "description": "原始评分点", "weight": 1}]
    }
  ]
}
```

`criteria_file` 可替代内联 criteria；`rubric_specification_file` 可指定已保存的 Astra 规格。checkpoint 必须从 1 连续。外部规格的原文、历史和 CP 必须与本次输入一致。`checkpoint_concurrency` 接受 1–4，默认 2；内存有限时设为 1。GET 查询最多重试三次，耗尽后仍保存已提交的 task ID，恢复时复用它。
