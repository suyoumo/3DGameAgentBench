# threejs-arena

## 造题与跑题教程

造题器的安装、网页图文操作、单题与批量 CLI 命令见 **[Arena Authoring README](authoring_module/README.md)**。当前造题流程只填写每轮需求、执行 Harness 构建和试玩 Checkpoint，已移除 Draft 评分点填写；下文的评测与标注说明属于独立的评测流程。

## 这个项目在评什么

现在各种"AI 写代码"的工具（模型 + CLI 的组合，比如 Qwen CLI、Codex、Kimi CLI）号称能写游戏。但绝大多数评测只给 AI **一份一次性的需求文档**，看它一把能写成什么样。

真实用户不是这样干活的。真实用户会说：

> 第 1 轮："给我做个 3D 打地鼠游戏。"
> 第 2 轮："加个连击系统，再加三条命。"
> 第 3 轮："命中分从 10 改成 25。"
> 第 4 轮："加个按 Enter 才开始，再加 30 秒倒计时。"

**这个项目评的就是：AI 跟着一个不断改主意的用户，在同一份代码上连续改 N 轮之后，代码还好吗？** 新需求做对了吗？旧功能改坏了吗？让删的东西删干净了吗？

每轮改完，系统自动打开浏览器运行 AI 的代码，用预先设计好的**评分点**自动判分（比如"点击地鼠后分数应该 +25"、"倒计时到 0 游戏应该结束"），最后汇总出每个"模型 + CLI"组合的轨迹分和终态分，上排行榜。

所以仓库里最重要的资产不是代码，是**题目**——一道题 = 一串用户需求（4–8 轮）+ 一组评分点 + 每轮一份标准答案。题出得好，评测才有意义。

## 你可以怎么参与

最需要的参与方式是**造题**，门槛比你想的低：

**你只需要做两件事：想一个好玩的游戏创意 + 设计每一轮的需求和评分点。** 剩下的脏活（写每轮的标准答案、修格式、跑准入验证）都有 AI 代工和自动化工具兜底。

完整旅程五步，人和 AI 各干各的：

```
① 一条命令生成骨架  →  ② 【你】设计游戏 + 评分点  →  ③ 【AI】写标准答案 golden
→  ④ 【AI】准入链自动验证修复  →  ⑤ 【你】实跑审计 + 签字，发布
```

- ② 是创造力的部分：什么样的玩法、第几轮加什么改什么删什么、每个功能怎么自动判分——**评分点必须人写**，因为只有人能判断"这个检查测的是不是真玩法"（历史上 LLM 自动生成的评分点把 102 道旧题全搞废了，那是我们的坟场）。
- ③④ 是机械活：你造好题后对 AI 说一句"把这道题推到准入链全绿"，它会按仓库里的 skill（`.agents/skills/arena-task-admission/`）自动写完标准答案、修好格式、跑通所有验证门，写烂了门会打回来，安全。
- ⑤ 是质量闸门：真实模型实跑一遍，你审一遍判分记录有没有"冤判"（AI 做对了却被判错），签字发布。

**从这份文档开始读：`probe_longhorizon/TASK_ONBOARDING.md`（造题指南·人话版）。** 它假设你完全没接触过这个项目，看完你就知道每一步该干什么。喜欢网页版的话同样内容在 `docs/task-authoring-guide.html`。

## 先把系统跑起来看看

```bash
uv sync                                        # 装依赖（或 pip install -e .）
.venv/bin/playwright install chromium          # 装浏览器（自动判分要用）
uv run arena                                   # 起服务
```

打开 <http://localhost:8400>：

- **发起评估**：选一道题 + 选一个 AI 组合，看它被"用户"连续折腾几轮后拿多少分，过程有实时截图；
- **实验（longhorizon）**：看历史实验的逐轮详情——每一轮 AI 写的游戏都可以直接在浏览器里点开玩，直观感受它第 4 轮比第 1 轮退步了多少；
- **排行榜**：各"模型 + CLI"组合的对比；
- **判据评审**：看每道题的评分点长什么样。
- **构建题目**：由本仓库的 `authoring_module` 插件提供；Arena 会自动启动 sidecar，页面通过 iframe 接入。

跑真实评估需要对应 AI 的 CLI 已安装（qwen / opencode / qodercli / kimi / codex / dsh 等，定义在 `app/config.py::HARNESS_PRESETS`），judge 模型走 `ARENA_CLIPROXY_BASE_URL` 指定的 OpenAI 兼容代理（默认 `http://127.0.0.1:8317/v1`）。服务端口默认 8400，用 `ARENA_SERVER_PORT` 改。

造题器的 UI、CLI、Harness 注册表、数据库、Preview、ACP 和进程运行时都在 `authoring_module/` 内维护，可独立安装运行。根目录的 `runtime_module/` 仅供宿主内部复用，不是造题模块的依赖。默认 sidecar 为 `http://127.0.0.1:8500`，可用 `ARENA_AUTHORING_PLUGIN_URL` 指向外部实例；完整接口见 [`authoring_module/docs/integration.md`](authoring_module/docs/integration.md)。

只启动造题器时，Windows 可双击 `authoring_module/启动造题器.bat`；macOS/Linux 可运行
`sh ./authoring_module/启动造题器.sh`。造题数据库和 Sandbox 保存在造题模块目录内。

## 造题的常用命令

```bash
# 生成题目骨架（目录、suite.json 模板都给你准备好）
.venv/bin/python probe_longhorizon/new_suite.py --suite my_game_3d

# 你在 benchmarks/my_game_3d/suite.json 里设计轮次需求和评分点
# 然后把准入改造交给 AI（见上面"怎么参与"），或手动跑一键准入链：
.venv/bin/python probe_longhorizon/admit_chain.py --suite my_game_3d
# 依次过四道门：格式 lint → 标准答案回放 → 稳定性 → 变异门（故意改坏代码看评分点抓不抓得住）
# 全绿后等门 5 人审签字，就发布了
```

## 题库说明

`benchmarks/` 里每个目录是一道题，但分新老两代体系，**先看 `benchmarks/README.md`（题库注册表）再动手**：

- **change 协议新题**是现行标准，新题一律按这套造，准入链全绿才算合格；
- **legacy 旧题 102 道**已退役为种子库，评分点质量不达标，**别拿它们当模板**；
- 已 admitted 的题一律不要动。

## 其他

```bash
.venv/bin/python -m pytest tests/ -q    # 跑单测
```

| 想知道 | 看哪份 |
|---|---|
| 怎么造一道题（人话，含评分点设计偏好） | `probe_longhorizon/TASK_ONBOARDING.md` / `docs/task-authoring-guide.html` |
| AI 准入改造 runbook（三级授权、golden 硬规则） | `probe_longhorizon/AUTO_ADMIT_PROMPT.md` |
| 准入规则条文（R 规则） | `probe_longhorizon/TASK_STANDARD.md` |
| change 协议格式契约（C 规则） | `probe_longhorizon/CHANGE_PROTOCOL.md` |
| 评估方法论 | `docs/evaluation-method.html` |
| 题库注册表（每道题归属与状态） | `benchmarks/README.md` |
