# 游戏实现评估方法（Rubric → 逐条实机评审 SOP）

> 本目录记录长程 Three.js 游戏 benchmark 的**完整评估方法学**：给定一道题的评分点（rubric），如何对 AI 模型产出的游戏实现做逐条、可复现、可对抗检验的质量评审。
> 该方法已在 **235 道题、692 个匿名候选**上完整跑通（三方独立评审交叉验证），是"给评分点就能评"的可复现流程。

## 文件导航

| 文件 | 内容 |
|---|---|
| [评审规程-完整版.md](评审规程-完整版.md) | **主文档**：从输入到打分的完整 SOP（三层评分、四档判分、取证手段、判定模式库、质量保障） |
| [harness/](harness/) | 实际使用的评审工具代码：`gamesession.py` 会话管理（自动把 `browser_tool.py` / `replay_recording.py` 拷进各会话目录）、实机浏览器控制 `browser_tool.py`（screenshot / press / hold / click / state / eval / play_sequence…）、回合回放记录 `replay_recording.py`、产物索引 `build_index.py`、匿名化 `stage_blind.py`、复核门槛 `needs_verify.py`、烟雾测试 `smoke_rounds.py`、汇总 `aggregate.py`、评审员一致性 `compare_raters.py`、审计 `audit_runs.py`；编排工作流 `review_workflow.js`（盲评+对抗复核 worker 池）与 `weakness_workflow.js` + `weakness_prompt.md`（SOTA 缺陷挖掘，配套 defect-mining/）；两份评审提示词 judge_prompt.md / verify_prompt.md。harness 目录自包含：gamesession.py 优先从本目录取 browser_tool / replay_recording，兼容原仓库 `app/services/` 布局 |
| [examples/](examples/) | 完整样例：`T122.rubric.json`（rubric 输入）→ `T122.review.json`（初审输出）→ `T122.verify.json`（对抗复核输出）；另附 `T155.review.json`（初审样例） |
| [live-evidence/](live-evidence/) | **实机取证增强**（2026-10 四模型横评沉淀）：可信输入替代合成事件、注入式进度控制（末段 3 秒可达）、无 `__arena_state` 时的 DOM HUD 对账、无头 SwiftShader + 画布导出兜底；含 serve.mjs / lib.mjs 与三个题型工作样例，及配套判定口径修订（双口径呈报、环境门排除、时序机制降档）。与 [3DGameAgentBench_DataSet 评估方法学/live-evidence/](https://github.com/suyoumo/3DGameAgentBench_DataSet/tree/main/评估方法学/live-evidence) 双仓同步维护 |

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
