# 用 Codex 订阅评测一个模型（HardBench 65 题）——操作手册

**写给谁**：第一次接触本仓库、要把某个模型的 65 道题评测一遍的同学，以及在旁边帮忙操作的 AI agent。

**怎么读**：从上到下照做。每一步都写了"要敲的命令"和"做完应该看到什么"。看到的结果和文档写的不一样时，**先停下**，去「常见问题」一节查；查不到就把屏幕输出发给负责人。

> 如果你是帮人操作的 AI agent：开始前先读最后的「给 AI agent 的规则」。

---

## 先了解：这是在做什么（1 分钟）

| 项目 | 说明 |
|---|---|
| 输入 | 某个模型做出来的 65 个网页游戏（每题最后一轮的 `index.html`） |
| 裁判 | Codex CLI 里的 `gpt-6.1-terra`。用你的 **ChatGPT 订阅额度**，**不用 API key** |
| 过程 | 每题先在无头浏览器里真的去玩，按评分点检查（Stage 1）；Stage 1 判不出来的评分点，再让裁判读源码来判（Stage 2） |
| 输出 | 580 个评分点各自的 PASS / FAIL / UNKNOWN，以及官方主分 **IRT-DW2** |
| 时间 | 8 题并行，一个模型大约 40 分钟～1 小时 |
| 额度 | 我们的账号上，一个模型大约用掉 **10%～14% 的 Codex 周额度**（不同套餐不一样，仅供参考） |
| 磁盘 | 每个模型的输出大约 1～3 GB |

整个过程你只需要敲 4 类命令：**check（检查）→ 试跑 1 题 → 正式跑 → 看结果**。脚本会自动跳过已经跑完的题，中途断了重新敲同一条命令就能接着跑。

---

## 哪些必须一样，哪些按自己情况来

我们的目的是让大家的结果能和已有结果（已经跑完的 8 个模型）放在一起比。所以**会影响判分的东西必须一样**，其余的按你自己的情况来。第 4 步的 `check` 会自动核对"必须一样"的那几项，不一样就报 `FAIL`。

**必须一样（check 会核对）**

| 项目 | 固定成什么 | 为什么 |
|---|---|---|
| 评测代码 | 分支 `docs/codex-eval-tutorial`，评测器指纹 `3280854f`，不改任何文件 | 代码决定怎么测、怎么判 |
| Python 环境 | 照第 1 步，按 `requirements-locked.txt` 装（Python 3.12.16，Playwright 1.65.2，**不装 Pillow**） | 包的版本会改变裁判看到的证据。例如装了 Pillow，裁判 prompt 里会多出截图像素差，已有的 8 个模型都没有这一项；Playwright 版本决定 Chromium 版本 |
| 裁判 | Codex 里的 `gpt-6.1-terra`，用 ChatGPT 订阅登录 | 裁判模型决定判分；用 API key 会直接花钱 |
| 评分清单 | `hardbench_frozen_AG_V3_H4_IRT_DW2.json`，sha256 `191a600a…` | 580 个评分点和计分权重 |
| 游戏文件 | 负责人给的包，和登记表 `entries_lock.json` 逐字节一致 | 必须是那个模型最后一轮的产物 |
| 每题的并发设置 | 写死在脚本里，不用管 | 会影响浏览器取证的时序 |

**按你自己的情况来**

| 项目 | 说明 |
|---|---|
| Codex CLI 的版本和安装位置 | 能登录、能跑就行。我们用的是 0.177.1，新版本也可以 |
| 同时跑几题（`--workers`） | 默认 8。机器弱可以调小，只影响快慢 |
| 文件夹放在哪 | 文档里用 `~/codex-eval/`，换别的位置也行，参数文件里改路径就好 |
| Mac 还是 Linux | 都可以（Windows 没测过） |
| 前台跑还是后台跑、要不要 `caffeinate` | 随意。只要电脑别休眠、别断网 |
| 什么时候暂停、继续 | 随时可以，已完成的题不会重跑 |
| 结果怎么交给负责人 | 按负责人说的方式 |

---

## 开始前的清单

逐项确认。每项右边的命令能正常输出，才算准备好了。

| 需要 | 怎么确认 | 应该看到 |
|---|---|---|
| macOS 或 Linux | — | — |
| git，且有本仓库的访问权限 | `git --version` | `git version 2.x` |
| uv（Python 包管理器，会自动下载 Python 3.12.16） | `uv --version` | `uv 0.x`。没有就按 https://docs.astral.sh/uv/ 安装 |
| Node.js 和 npm（装 Codex 用） | `npm --version` | 有版本号 |
| zstd（解压 `.tar.zst` 用） | `zstd --version` | 有版本号。没有：Mac 用 `brew install zstd`，Ubuntu 用 `sudo apt install zstd` |
| 一个能用 Codex 的 ChatGPT 账号 | 第 2 步会验证 | — |
| 负责人发给你的 **元数据包** | 文件名 `12m_01_root_meta_and_scripts.tar.zst` | 在合作者的私有 HF 数据仓库里，向负责人要下载权限或文件 |
| 负责人发给你的 **模型游戏包** | 一个 zip，例如 `<模型名>_准出65题....zip` | — |
| 负责人告诉你的 **模型名** | 例如 `kimik3.1pro` | 必须和第 3 步列表里的名字**一字不差** |
| 磁盘空间 | `df -h ~` | 剩余 10 GB 以上 |

---

## 第 1 步：拿代码、装环境

### 1.1 拿代码

```bash
git clone <本仓库地址> 3DGameAgentBench      # 私有仓库，先找负责人开权限
cd 3DGameAgentBench
# 已经 clone 过的话，进入目录后改成：git fetch origin

git checkout docs/codex-eval-tutorial
git status
```

`git status` **必须**显示：

```
On branch docs/codex-eval-tutorial
nothing to commit, working tree clean
```

如果显示有 `modified:` 的文件，说明代码被改过。请先找负责人，**不要**自己 `git checkout .` 或 `git reset`，那样可能丢掉别人的东西。

### 1.2 装 Python 环境（装在仓库外面）

> **不要用 `uv sync`**。它会按 `uv.lock` 装，装出来的包（多了 Pillow，Playwright 版本也不同）和以前所有结果用的环境不一样，判分会有差别。下面的命令会在 `~/codex-eval/venv` 建一个和以前完全相同的环境。它在仓库外面，`uv sync` 或 `uv run` 也不会改到它。

在仓库根目录 `3DGameAgentBench/` 下执行：

```bash
uv venv --python 3.12.16 "$HOME/codex-eval/venv"
PY="$HOME/codex-eval/venv/bin/python"
uv pip install --python "$PY" -r scripts/hardbench_release/codex_eval/requirements-locked.txt
uv pip install --python "$PY" --no-deps -e . -e runtime_module -e authoring_module
"$HOME/codex-eval/venv/bin/playwright" install chromium
```

**应该看到**：每条命令都没有红色的 `error`；最后一条下载完 Chromium。

- 如果 `uv venv` 说找不到 3.12.16：先 `uv self update` 升级 uv，再试。
- 以后如果有人运行 `uv pip check`，会提示 `threejs-arena requires pillow`。**这是故意的，不要去装 Pillow**。
- 不要往这个环境里再装或升级任何包。第 4 步的 check 会逐个核对包的版本。

---

## 第 2 步：装 Codex CLI 并登录

Codex 的版本不强求，能登录、能跑就行。

```bash
npm install -g @openai/codex
codex --version
```

**应该看到**：`codex-cli 0.x.x` 之类的版本号。

**如果 `npm install -g` 报权限错误（EACCES）**，不要用 `sudo`，改成装到自己的目录：

```bash
npm install --prefix "$HOME/codex-cli" @openai/codex
"$HOME/codex-cli/node_modules/.bin/codex" --version
```

这种情况下，后面所有 `codex` 命令都换成 `"$HOME/codex-cli/node_modules/.bin/codex"`，并且第 4 步的参数文件里要加一行 `--codex-bin`（第 4 步有写）。

**登录（用 ChatGPT 账号，不要用 API key）**：

```bash
codex login
```

浏览器会弹出登录页，用你的 ChatGPT 账号登录。如果是在没有浏览器的远程机器上，改用 `codex login --device-auth`，按屏幕提示在另一台设备上打开链接、输入代码。

```bash
codex login status
```

**应该看到**：`Logged in using ChatGPT`

- 如果显示的是 `Logged in using an API key`：先 `codex logout`，再重新 `codex login`。这次评测**只用订阅额度**，用 API key 会直接花钱，而且 check 会报 FAIL。
- 不要设置 `OPENAI_API_KEY` 环境变量。设置了也没用：脚本会主动把它去掉。
- 你自己的 `~/.codex` 配置（模型、技能等）不会影响评测，评测时会自动忽略。

---

## 第 3 步：准备数据

### 3.1 建文件夹

数据和输出都**放在仓库外面**。文档里统一放到 `~/codex-eval/`（换别的位置也行，第 4 步的参数文件里跟着改）：

```bash
mkdir -p "$HOME/codex-eval/data" "$HOME/codex-eval/runs" "$HOME/codex-eval/out"
```

最后会是这个样子：

```
~/codex-eval/
├── venv/                 # Python 环境（第 1 步）
├── data/                 # 题目评分清单 + 游戏文件登记表（见 3.2）
│   ├── hardbench_frozen_AG_V3_H4_IRT_DW2.json
│   └── entries_lock.json
├── runs/                 # 游戏文件（见 3.3）
│   └── <模型名>/T003/.../index.html
├── out/                  # 评测输出（脚本自动生成）
└── args_<模型名>.sh      # 参数文件（第 4 步）
```

### 3.2 解出评分清单和登记表

把负责人给你的 `12m_01_root_meta_and_scripts.tar.zst` 放到任意位置（下面假设在 `~/Downloads/`），然后：

```bash
cd "$HOME/codex-eval/data"
zstd -dc "$HOME/Downloads/12m_01_root_meta_and_scripts.tar.zst" \
  | tar -xf - hardbench_frozen_AG_V3_H4_IRT_DW2.json entries_lock.json
ls
shasum -a 256 hardbench_frozen_AG_V3_H4_IRT_DW2.json      # Linux 上用 sha256sum
```

**应该看到**：`ls` 列出这两个文件；sha256 是

```
191a600aad7538b8cda25d0e6eaa4694f4ab4541dde5dc1cd8256224f470e0c7
```

> 压缩包里还有一个同名文件在 `_backup_v3_594_20261208/` 目录下，那是旧版本，**不要用**。上面的命令只会解出最外层那个正确的文件。用错了 check 会报 FAIL。

### 3.3 放游戏文件

**(a) 解压到一个新的空文件夹。** 要用 Python 解压，因为 Mac 自带的 `unzip` 会把中文文件名弄成乱码：

```bash
MODEL=kimik3.1pro                                   # ← 换成负责人告诉你的模型名
mkdir "$HOME/codex-eval/unzip_$MODEL"
"$HOME/codex-eval/venv/bin/python" -m zipfile -e "$HOME/Downloads/<游戏包>.zip" "$HOME/codex-eval/unzip_$MODEL"
find "$HOME/codex-eval/unzip_$MODEL" -name index.html | head -3
```

**(b) 看 `find` 打印出来的路径长什么样**，属于下面哪种情况：

**情况 A：路径里有 `builds/.../checkpoints/cpN/game/`**，例如：

```
~/codex-eval/unzip_gpt62sol/gpt62sol_准出67题/T003/builds/001-local-codex-gpt-6-2-sol-max/checkpoints/cp09/game/index.html
```

这种已经是评测器要的格式，只需要把**题号文件夹（T003、T008……）的上一层**挪到 `runs/<模型名>`：

```bash
mv "$HOME/codex-eval/unzip_$MODEL/gpt62sol_准出67题" "$HOME/codex-eval/runs/$MODEL"
ls "$HOME/codex-eval/runs/$MODEL" | head -3           # 应该看到 T003 T008 T009 ...
```

（`gpt62sol_准出67题` 换成你实际看到的那一层文件夹名。如果 `T003` 这些文件夹直接就在 `unzip_<模型名>` 下面，就把 `unzip_<模型名>` 本身挪过去。包里同时有 cp01、cp02……多轮也没关系，评测器会自动取最后一轮。）

**情况 B：每题一个文件夹，`index.html` 直接在里面**，例如：

```
~/codex-eval/unzip_kimik3.1pro/T100_825_100_steppe_strider_3d/index.html
```

用脚本的 `prepare` 命令把它整理成评测器要的格式（只复制，不改原文件）：

```bash
cd <你的 3DGameAgentBench 路径>
"$HOME/codex-eval/venv/bin/python" scripts/hardbench_release/codex_eval/run_codex_eval.py prepare \
  --model "$MODEL" \
  --manifest "$HOME/codex-eval/data/hardbench_frozen_AG_V3_H4_IRT_DW2.json" \
  --runs-root "$HOME/codex-eval/runs" \
  --src "$HOME/codex-eval/unzip_$MODEL"
```

**应该看到**：`copied 65 tasks into .../runs/<模型名>`，并且**没有** `manifest tasks with no folder in --src` 这一行。

- 如果是 `copied 0 tasks`：`--src` 指错了一层。`--src` 应该是**直接装着** `T100_...` 这些文件夹的那个文件夹。
- 如果提示 `refusing: ... already exists`：这个模型已经 prepare 过了，不用再做。

> 包里多出来的题（不在 65 题清单里，例如 T056、T071）会被自动忽略，不用删。

### 3.4 模型名列表

`--model` 必须是下面列表里的名字之一，**一字不差**（大小写、点号都要一样），因为 check 要用它去登记表里核对每个游戏文件：

```
deepseekv41flash1017  deepseekv4pro  gemini3.8  geminineon  glm53  glm53flash  gpt5.6
gpt62astra-codex  gpt62sol  gpt6astra  hy4  kimik3  kimik3.1pro  longcat  mimov2.6
minimaxm31flash  opus5  opus5.5  qwen3.8-max-0902  qwen4max  step5  step5preview
```

---

## 第 4 步：写参数文件，然后检查（不花额度）

把参数写进一个文件，之后每条命令都用它，避免每次手敲出错。下面命令里 `kimik3.1pro` 出现了**两次**（文件名和 `MODEL=` 那一行），**两处都换成你的模型名**；文件夹放在别处的，也在这里改路径：

```bash
cat > "$HOME/codex-eval/args_kimik3.1pro.sh" <<'EOF'
MODEL=kimik3.1pro
PY="$HOME/codex-eval/venv/bin/python"
ARGS=(--model "$MODEL"
      --manifest "$HOME/codex-eval/data/hardbench_frozen_AG_V3_H4_IRT_DW2.json"
      --entries-lock "$HOME/codex-eval/data/entries_lock.json"
      --runs-root "$HOME/codex-eval/runs"
      --out "$HOME/codex-eval/out")
EOF
```

> 第 2 步用的是 `--prefix` 安装方式的话，在 `--out ...` 那一行的右括号前面，再加一行 `--codex-bin "$HOME/codex-cli/node_modules/.bin/codex"`。

**以后每次打开新的终端窗口**，都先执行这两行（进入仓库，载入参数）：

```bash
cd <你的 3DGameAgentBench 路径>
source "$HOME/codex-eval/args_kimik3.1pro.sh"
```

然后运行检查：

```bash
"$PY" scripts/hardbench_release/codex_eval/run_codex_eval.py check "${ARGS[@]}"
```

**应该看到**（数字和路径会不一样，但每行都应该是 `OK`，最后一行是 `CHECK PASSED.`）：

```
Checking model kimik3.1pro (no model calls, zero quota)
  OK    evaluator code 3280854f170a (= 3280854f, comparable with every earlier Codex result)
  OK    codex codex-cli 0.177.1 at /usr/local/bin/codex: Logged in using ChatGPT
  OK    Codex quota: weekly used 4%, resets 12-21 20:55, limit reached=None, paid credits balance=0
  OK    Python 3.12.16 (/Users/you/codex-eval/venv/bin/python)
  OK    Python packages identical to requirements-locked.txt (playwright 1.65.2, no Pillow)
  OK    headless Chromium 159.0.8154.6 starts
  OK    manifest hardbench_frozen_AG_V3_H4_IRT_DW2.json: 580 atoms / 65 tasks, sha256 191a600aad75
  OK    all 65 game files are byte-identical to the entries lock
  OK    65/65 tasks have a game file (e.g. T021: /Users/you/codex-eval/runs/kimik3.1pro/T021/.../index.html)
  OK    output /Users/you/codex-eval/out (200 GB free; one model needs about 3 GB)
CHECK PASSED.
```

- 有 `FAIL`：按「常见问题」逐条修好，**再跑一次 check**，直到 `CHECK PASSED`。
- 有 `WARN`：读一下内容。周额度用到 85% 以上时会出 WARN。额度不够跑完一个模型（约 10%～14%）时，先问负责人。

---

## 第 5 步：试跑 1 题（约 1～2 分钟，几乎不花额度）

先用最小的一题 T051 把整条流程走通：

```bash
"$PY" scripts/hardbench_release/codex_eval/run_codex_eval.py run "${ARGS[@]}" --tasks T051 --workers 1
```

**应该看到**（会先打印一遍 check 的结果，然后）：

```
... kimik3.1pro: 1 tasks, 0 already done, 1 to run with 1 workers
... START T051
... credit guard on: weekly used 4%, credits 0
... [1/1] DONE T051 in 0.7 min  PASS 1 / FAIL 0 / UNKNOWN 0
... kimik3.1pro: 1/1 done, failed [], not run []
# kimik3.1pro -- Codex judge (gpt-6.1-terra) summary
- tasks done: 1/65 (missing: ...)
```

（T051 只有 1 个评分点，所以是 PASS/FAIL/UNKNOWN 加起来等于 1。`missing` 列出其余 64 题是正常的，因为还没跑。不同模型在 T051 上的结果当然可能不一样。）

看到 `DONE` 就说明登录、浏览器、评测器都没问题。如果是 `FAILED`，去「常见问题」查。

---

## 第 6 步：正式跑全部 65 题（约 40 分钟～1 小时）

下面两种写法任选，效果一样，都是在后台跑。

**Mac**（`caffeinate -is` 防止电脑休眠。用笔记本的话**插上电源，不要合上盖子**）：

```bash
nohup caffeinate -is "$PY" scripts/hardbench_release/codex_eval/run_codex_eval.py run "${ARGS[@]}" \
  > "$HOME/codex-eval/out/$MODEL.run.log" 2>&1 &
```

**Linux**：

```bash
nohup "$PY" scripts/hardbench_release/codex_eval/run_codex_eval.py run "${ARGS[@]}" \
  > "$HOME/codex-eval/out/$MODEL.run.log" 2>&1 &
```

命令会马上返回，评测在后台跑。关掉这个终端窗口也不影响它。（想换并行数，在命令里 `"${ARGS[@]}"` 后面加 `--workers 4` 之类即可。）

**看进度**：

```bash
tail -f "$HOME/codex-eval/out/$MODEL.run.log"        # 实时看日志，按 Ctrl-C 只是退出查看，不会停掉评测
"$PY" scripts/hardbench_release/codex_eval/run_codex_eval.py status "${ARGS[@]}"
```

日志里每一行的意思：

| 日志 | 意思 |
|---|---|
| `65 tasks, 1 already done, 64 to run with 8 workers` | 试跑过的 T051 会被跳过 |
| `START T021` | 开始评测这一题 |
| `[12/65] DONE T021 in 7.3 min  PASS 9 / FAIL 3 / UNKNOWN 5` | 第 12 题完成，以及这题的评分点结果 |
| `FAILED T0xx (exit 1); see .../run.log` | 这题跑崩了。不用管，全部跑完后再敲一次同样的命令，它会重跑 |
| `WARNING: 1 judge prompt(s) never got an answer, even after retries` | 这题有判分请求重试几次都失败了（多半是网络问题），相关评分点可能被记成 UNKNOWN。记下题号，交付时告诉负责人。（单次调用失败会自动重试，重试成功就不会出现这行，不用管） |
| `PAUSED by the credit guard` | 额度保护触发了，见「暂停、继续、停止」 |
| `65/65 done, failed [], not run []` + 一段 summary | **全部完成** |

**全部跑完的标志**：日志最后出现 `65/65 done, failed [], not run []`，后面跟着 `IRT-DW2 (official main score): ...`。

如果最后一行是 `Run the same command again to retry ...`，说明有题失败了或者还没跑。**再执行一次上面的 nohup 命令**就行，已经完成的题不会重跑。

---

## 暂停、继续、停止

| 想做什么 | 命令 | 会发生什么 |
|---|---|---|
| **暂停**（推荐的停法） | `touch "$HOME/codex-eval/out/PAUSE"` | 正在跑的题跑完，不再开始新题，然后脚本自己退出 |
| 暂停后**继续** | `rm "$HOME/codex-eval/out/PAUSE"`，然后再执行一次第 6 步的 nohup 命令 | 从没做完的题接着跑 |
| **立刻停止** | `kill $(cat "$HOME/codex-eval/out/$MODEL/runner.pid")` | 几秒内停掉评测、Codex、浏览器所有进程。没跑完的题记为"中断"，下次会重做 |
| 前台运行时停止 | 按 `Ctrl-C` | 同上 |
| 电脑重启、死机、断网了 | 再执行一次第 6 步的 nohup 命令 | 已完成的题跳过，中断的题重做 |

**不要**用 `pkill`、`killall`，也不要按名字去杀 `codex` 或 `chrome` 进程，会误杀别人的程序。**不要**删除 `out/` 里的任何东西。

**额度保护（credit guard）**：运行期间脚本每 3 分钟查一次 Codex 额度。下面两种情况它会自动创建 `PAUSE` 文件，让评测停下来：

1. 账号开始扣**付费 credits**（说明订阅额度用完了，再跑就要花钱）；
2. 达到了使用上限。

日志里会出现 `PAUSED by the credit guard: ...`。这时：

1. 告诉负责人；
2. 等额度重置（重置时间可以用 check 看，`resets` 后面就是）；
3. 删掉 `PAUSE` 文件，再执行一次第 6 步的命令。

---

## 第 7 步：看结果、交付

全部跑完后，结果在 `~/codex-eval/out/<模型名>/`：

| 文件 | 内容 |
|---|---|
| `SUMMARY.md` | 一页总结：完成题数、PASS/FAIL/UNKNOWN 总数、判出率、**IRT-DW2 主分**、每题明细 |
| `summary.json` | 同样的内容，机器可读 |
| `verdicts.json` | 580 个评分点各自的最终结果（按题号分组：有几个评分点编号在不同题里重复，例如 `H01.A1`） |
| `jobs/<题号>/` | 每题的原始记录：`run.log`、截图、每次 Codex 调用的请求和回答、`DONE.json` |
| `_old_attempts/` | 中断或失败后被重跑的旧记录（保留备查，不要删） |

想重新生成总结（比如补跑了几题之后）：

```bash
"$PY" scripts/hardbench_release/codex_eval/run_codex_eval.py summary "${ARGS[@]}"
```

**怎么判断结果正常**：

- `tasks done` 应该是 `65/65`；
- UNKNOWN 大约占三成多（以往的 Codex 评测，判出率大约 60%～70%）。如果 UNKNOWN 超过六成，多半是浏览器或游戏文件有问题，先告诉负责人；
- `tasks with judge prompts that never got an answer` 最好是 `none`。

**交付**：把整个模型文件夹打包，按负责人指定的方式发过去：

```bash
cd "$HOME/codex-eval/out"
zip -r -q "${MODEL}_codex_eval.zip" "$MODEL"
ls -lh "${MODEL}_codex_eval.zip"
```

同时把 `SUMMARY.md` 的前几行贴给负责人。

**下一个模型**：从第 3 步的 3.3 开始，换一个模型名，再做一遍（参数文件另写一个 `args_<新模型名>.sh`）。环境和 `out/` 都可以共用，每个模型有自己的子文件夹。**一次只跑一个模型**，同时跑两个会让额度消耗翻倍。

---

## 常见问题

| 你看到的 | 原因 | 怎么办 |
|---|---|---|
| `FAIL evaluator code xxxx != 3280854f` | 不在 `docs/codex-eval-tutorial` 分支上，或者仓库文件被改过 | `git status` 看分支和改动，回到第 1 步。有改动就找负责人 |
| `FAIL Python packages differ from requirements-locked.txt` | 环境不是按第 1 步装的（例如用了 `uv sync`、多装了 Pillow、升级过包） | 删掉 `~/codex-eval/venv`，按第 1 步的 1.2 重新装 |
| `FAIL Python 3.x ...; the evaluation needs Python 3.12` | 用错了 Python（例如直接用了系统的 `python3`） | 所有命令都用 `"$PY"`，也就是 `~/codex-eval/venv/bin/python` |
| `WARN Python 3.12.x; earlier results used 3.12.16` | 小版本号不同 | 一般不影响。想完全一致就 `uv self update` 后按第 1 步重装 |
| `FAIL Chromium does not start` | 没装浏览器 | `"$HOME/codex-eval/venv/bin/playwright" install chromium` |
| `WARN headless Chromium ... earlier results used 159.0.8154.6` | 浏览器版本不同（通常是 Playwright 版本不对） | 按第 1 步的 1.2 重装环境 |
| `FAIL codex CLI not found` | 没装 Codex，或者装在了 `--prefix` 目录 | 回到第 2 步；用 `--prefix` 安装的话，在参数文件里加 `--codex-bin` |
| `FAIL codex is not logged in` | 没登录或登录过期 | `codex login` |
| `FAIL codex is logged in with an API key` | 用了 API key 登录 | `codex logout`，再 `codex login`，选 ChatGPT |
| `WARN Codex quota: weekly used 9x%` 或 `limit reached=...` | 额度快用完或已用完 | 告诉负责人，等重置后再跑 |
| `FAIL manifest ... has sha256 ..., expected 191a600aad75` | 评分清单拿错了（例如用了 `_backup_...` 里的旧版） | 回到第 3 步的 3.2 重新解压 |
| `FAIL model name '...' is not in entries_lock.json` | 模型名拼错 | 对照第 3 步「3.4 模型名列表」改参数文件第一行（同时要改 `runs/` 下的文件夹名） |
| `FAIL no games found for ... under ...` | 游戏文件没放对位置 | 回到第 3 步的 3.3，确认 `ls ~/codex-eval/runs/<模型名>` 能看到 `T003` 这样的文件夹 |
| `FAIL N tasks have no game: [...]` | 游戏包缺题 | 把缺的题号发给负责人 |
| `FAIL N game files differ from the entries lock` | 游戏文件和登记的不一样（多半是拿错了轮次，或者拿错了包） | 把题号发给负责人，**不要跳过** |
| `WARN N games look like an earlier round` | 某些题好像不是最后一轮 | 同上 |
| `FAIL --out ... is inside --runs-root` | 输出目录放在了游戏目录里面 | 按第 4 步的参数文件写法，`out` 和 `runs` 分开放 |
| `PAUSE file present ... Nothing started` | 上次暂停（或额度保护）留下的 `PAUSE` 文件还在 | 确认可以继续了（额度够），`rm "$HOME/codex-eval/out/PAUSE"` 后再运行 |
| `another run of ... is active` | 已经有一个评测在跑（或者上次没正常退出） | 先用 `status` 看。确认没有在跑的话，删掉 `out/<模型名>/runner.pid` 再试 |
| 某题反复 `FAILED` | 这题的游戏或评测出了问题 | 打开 `out/<模型名>/jobs/<题号>/run.log`，把最后 50 行发给负责人 |

---

## 给 AI agent 的规则

如果你是帮用户操作的 AI agent，请遵守下面几条。前 4 条对应「必须一样」的部分，不能变通；其余的按用户的情况来。

1. **不改评测代码。** 不要修改仓库里的任何文件；除了第 1 步的 `git checkout docs/codex-eval-tutorial`，不要切换分支，不要 `git pull`、`git reset`、`git stash`。
2. **Python 环境只按第 1 步装。** 不要用 `uv sync` / `uv run` 代替，不要往 `~/codex-eval/venv` 里装或升级任何包（包括 Pillow），所有命令都用 `"$PY"`。
3. **每次开始都先跑 `check`。** 有 `FAIL` 就停下来，把输出原样告诉用户，按「常见问题」处理。不要用隐藏参数或改代码来绕过检查。
4. **只用订阅额度。** 不要设置 `OPENAI_API_KEY`，不要执行 `codex login --with-api-key`。不要读取、打印、复制 `~/.codex/` 下的任何文件，也不要碰其他凭证文件。
5. **每条命令前都先载入参数。** 你的每次 shell 调用可能都是新的 shell，所以每条命令前都要写 `cd <仓库路径> && source "$HOME/codex-eval/args_<模型名>.sh" && ...`。
6. **只用文档里的方法停止：** `PAUSE` 文件、`kill $(cat .../runner.pid)`、Ctrl-C。不要用 `pkill`、`killall`，也不要按进程名杀进程。
7. **不删、不挪 `out/` 和 `runs/` 里的东西。** 失败的题重新执行 run 命令即可，脚本会自己处理旧记录。
8. **游戏只让评测器去打开**（无头浏览器）。不要用普通浏览器打开游戏，不要执行游戏包里的任何脚本。解压一律解到新建的空文件夹里。
9. **可以按用户情况调整的**：Codex 版本和安装方式、`--workers`、文件夹位置、前台还是后台跑。拿不准某样东西算不算"必须一样"时，先问用户。
10. **汇报进度时**说清楚 `x/65` 完成了多少，以及有没有 `FAILED` 和 `PAUSE`。跑完后把 `SUMMARY.md` 的前 6 行给用户看。

---

## 速查：第二个模型起只需要这些

```bash
cd <你的 3DGameAgentBench 路径>
MODEL=<模型名>
# 1) 放游戏文件：第 3 步的 3.3（情况 A 挪文件夹，情况 B 用 prepare）
# 2) 写参数文件：复制第 4 步的 cat 命令，两处模型名换掉
source "$HOME/codex-eval/args_$MODEL.sh"
S=scripts/hardbench_release/codex_eval/run_codex_eval.py
"$PY" $S check "${ARGS[@]}"                                   # 必须 CHECK PASSED
nohup caffeinate -is "$PY" $S run "${ARGS[@]}" > "$HOME/codex-eval/out/$MODEL.run.log" 2>&1 &   # Linux 去掉 caffeinate -is
"$PY" $S status "${ARGS[@]}"                                  # 随时看进度
cat "$HOME/codex-eval/out/$MODEL/SUMMARY.md"                  # 跑完后看结果
```

---

## 原理（选读）

- **流程**：每题由 `scripts/hardbench_release/eval_monitor/run_managed_eval_v31.py` 评测，和之前所有 Codex 评测用的是同一个入口、同样的参数和并发设置。本文档用到的 `run_codex_eval.py` 只负责三件事：检查输入、调度 65 题、汇总结果，它本身不参与判分。
- **Stage 1**：先由裁判根据源码规划测试场景，再在无头 Chromium 里用确定性时钟实际操作游戏、截图、导出状态，最后由裁判按每个评分点判 PASS / FAIL / UNKNOWN。
- **Stage 2**：Stage 1 判不出来（UNKNOWN）的评分点，由裁判在一个只读的源码副本里阅读代码，结合 Stage 1 留下的证据再判一次。
- **合并规则**：Stage 1 判出了（PASS/FAIL）就用 Stage 1 的；否则用 Stage 2 判出的结果；两边都判不出就是 UNKNOWN。证据不足时宁可判 UNKNOWN，也不硬判。
- **IRT-DW2 主分**：每个评分点有冻结好的难度 β 和权重。先用已判出的评分点估出模型能力 θ，UNKNOWN 的评分点按 sigmoid(θ−β) 计入期望分，再按权重加权。计算用的是仓库里的官方实现 `scripts/hardbench_release/score_model_irt_dw2.py`。所以 UNKNOWN 多不会直接把分数拉成 0，但判出率越高，分数越可靠。
- **为什么 Python 环境也要固定**：环境里有没有某个包，会改变裁判看到的证据。例如装了 Pillow，Stage 1 会给每张截图算出和上一帧的像素差，写进裁判 prompt。已跑完的 8 个模型的 Codex 结果都没有这一项（我们抽查过的合作者 API 结果也没有），所以这里固定成不装 Pillow。`requirements-locked.txt` 就是这 8 个模型实际用的环境，每个包的版本都一致。
