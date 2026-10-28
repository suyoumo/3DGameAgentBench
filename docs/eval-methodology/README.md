# 游戏实现评估方法（Rubric → 逐条实机评审 SOP）

> 本目录记录长程 Three.js 游戏 benchmark 的**完整评估方法学**：给定一道题的评分点（rubric），如何对 AI 模型产出的游戏实现做逐条、可复现、可对抗检验的质量评审。
> 该方法已在 **235 道题、692 个匿名候选**上完整跑通（三方独立评审交叉验证），是"给评分点就能评"的可复现流程。

## 文件导航

| 文件 | 内容 |
|---|---|
| [评审规程-完整版.md](评审规程-完整版.md) | **主文档**：从输入到打分的完整 SOP（三层评分、四档判分、取证手段、判定模式库、质量保障） |
| [SOTA harness](../../scripts/sota_eval/README.md) | 唯一可执行实现位于 `scripts/sota_eval/`：包含产物索引、rubric 提取、匿名化、烟雾测试、实机评审会话、复核、审计、汇总和缺陷挖掘。数据源与输出路径均可通过 CLI 或环境变量配置。`harness/` 只保留迁移说明，不再复制实现代码。 |
| [examples/](examples/) | 完整样例：`T122.rubric.json`（rubric 输入）→ `T122.review.json`（初审输出）→ `T122.verify.json`（对抗复核输出）；另附 `T155.review.json`（初审样例） |
| [live-evidence/](live-evidence/) | **实机取证增强**（2026-10 四模型横评沉淀）：可信输入替代合成事件、注入式进度控制（末段 3 秒可达）、无 `__arena_state` 时的 DOM HUD 对账、无头 SwiftShader + 画布导出兜底；含 serve.mjs / lib.mjs 与三个题型工作样例，及配套判定口径修订（双口径呈报、环境门排除、时序机制降档）。与 [3DGameAgentBench_DataSet 评估方法学/live-evidence/](https://github.com/suyoumo/3DGameAgentBench_DataSet/tree/main/评估方法学/live-evidence) 双仓同步维护 |
| [mining-gate/](mining-gate/) | **挖掘评分点验收验证器**：`audit` 体检评分点有效性（找出末轮覆盖率不足、分数不可信的题）、`stage1` 结构预检（would_fail 引文会拿到真实文件里核对）、`stage2` 统计验收（末轮计数判定：opus5.5 与 opus5 中至少 2 个 ≤0.65）。纯标准库，50 个 unittest。规则见 [rubric-mined-acceptance-pipeline-zh.md](../rubric-mined-acceptance-pipeline-zh.md) 与 [mining-acceptance-rule-zh.md](../mining-acceptance-rule-zh.md) |

## 一页速览

```
输入：rubric（逐轮评分点 + 末轮全集 R/N 项） + 供题文档 + 各轮 prompt + 匿名候选产物（index.html）
        │
        ▼
① 认领/匿名检查 → ② A 项原子需求先行（只读 prompt，先写盘）→ ③ 逐候选：
     boot 体检 → R 项（0.5）→ N 项残留 → 末轮点 → A 项（0.3）→ G 项（0.2）
     取证 = 代码检视(grep 常数/分支/接线) + 无头浏览器实机(按键/截图/__arena_state 对账) + 控制台监控
        │
        ▼
④ 同尺横向对照 → ⑤ 复核门槛（needs_verify：SOTA/区分度近阈值才触发）
        → ⑥ 对抗复核（第二评审专门"推翻"）→ ⑦ 汇总（细粒度分 = 0.5R+0.3A+0.2G）
```

**核心立场**：评分点给的是"什么算对"，本方法解决"怎么证明对/不对"——每一条判定必须落到四种证据之一：
代码位置（常数/分支/接线）、实机操作序列、`__arena_state` 数值、截图；"看起来实现了"不算证据。
