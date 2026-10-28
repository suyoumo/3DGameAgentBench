# mining-gate：挖掘评分点验收验证器

> 对新增挖掘评分点（mined）做结构预检、统计验收与评分点有效性体检的离线工具。
> 纯标准库，无第三方依赖；不参与 runtime，不 import `app/`。
>
> 规则条文见 [`../../rubric-mined-acceptance-pipeline-zh.md`](../../rubric-mined-acceptance-pipeline-zh.md)（方法论）与
> [`../../mining-acceptance-rule-zh.md`](../../mining-acceptance-rule-zh.md)（可直接交给 agent 执行的规格）。

## 0. 一句话规则

> **每一轮都要有评分；最后一轮，`opus5.5` 和 `opus5` 两个模型的分数都低于 0.65。挖掘点放 public 还是 hidden 不限。**

## 1. 三个命令

```bash
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
GATE=docs/eval-methodology/mining-gate

# ① 评分点有效性体检：先确认这道题的分数可信
python3 $GATE/mining_gate.py audit --task T063 --group 3组
python3 $GATE/mining_gate.py audit --all-tasks          # 全库扫描

# ② 结构预检：mined spec 是否可评分、证据是否真实
python3 $GATE/mining_gate.py stage1 \
  --task T098 --group 5组 \
  --mined /path/to/T098.mined.json

# ③ 统计验收：末轮难度带是否达标
python3 $GATE/mining_gate.py stage2 \
  --task T098 --group 5组 \
  --score-current /path/to/T098.score.mined.json \
  --score-history /path/to/T098.score.json \
  --mined /path/to/T098.mined.json \
  --output /path/to/T098.gate.json
```

退出码：`0` = PASS，`1` = FAIL，`2` = INSUFFICIENT_DATA。

**必须先跑 audit。** 一道题报告末轮 1.000，可能只是 11 个父项里判了 2 个（实测 T063 覆盖率 0.18）。这样的分数不能用来判定挖掘是否有效。

## 2. audit：评分点有效性

回答一个问题：**这道题当前的分数，是否建立在足够的判定覆盖之上。**

对每一轮、每个 SOTA 模型计算：

```text
round_effective_rate = Σ(有 strict 主分的父项 weight) / Σ(声明父项 weight)
```

按严重度分三档，并且**区分三种不同的失效方式**（修复动作完全不同）：

| 失效方式 | 表现 | `next_action` |
|---|---|---|
| `not_run` | 该轮根本没跑（`round_status=not_run`，`parents=[]`） | `rerun_final_round` |
| `unverifiable` | 跑了但判不出（`round_status=unverifiable`） | `fix_rubric_or_evidence_then_rerun` |
| 覆盖率不足 | 判了，但大部分父项是 UNVERIFIABLE/MISSING | `complete_atomic_judgement` |

严重度：末轮覆盖率低于阈值 → `BLOCKER`；中间轮 → `CRITICAL`；全部达标 → `OK`。

## 3. stage1：结构预检

| 检查 | 通过要求 | 失败 |
|---|---|---|
| 文件与题号 | JSON 可读，task/group 匹配 | FAIL |
| 落轮与 track | `hidden_implicit` 仅末轮；`public_sharpened` 的 `source_round` 必须存在 | FAIL |
| ID | parent/atom ID 唯一，不与原规格冲突 | FAIL |
| 原子 | `atoms` 非空，`check/when/do/expect/evidence` 齐全 | FAIL |
| would_fail 结构 | 每父项至少一条 `file + quote` | FAIL |
| **would_fail 可核对** | `file` 是绝对路径且真实存在，`quote` 去掉空白后是该文件子串 | FAIL |
| 精确重复 | 完全重复 ID | FAIL |
| 近似重复 / 数量类别 / 组校验器 | — | WARN |

S1-3 会把引文拿到真实文件里比对，判定书输出 `evidence_verified`。**引用不存在的文件或编造引文会直接 FAIL**——v1 只检查非空，是可伪造的。

## 4. stage2：统计验收

### 4.1 主锚：末轮计数判定

```text
SOTA 组 = ["opus5.5", "opus5"]        # 固定，不按分数挑
对每个 m：m.final = m 自己末轮的 merged 分
below_stretch = [m for m in SOTA if m.final <= 0.65]
```

| 条件 | band | 结果 |
|---|---|---|
| `len(below_stretch) >= 2` | `STRETCH` | PASS（达标） |
| 无模型 > 0.75 | `TARGET` | PASS（`reason=stretch_not_reached`） |
| 无模型 > 0.80 | `WARNING` | PASS + warning |
| 有模型 > 0.80 | `FAIL` | FAIL |

**按个数判，不按平均判。** `opus5.5=0.40, opus5=1.00` 的平均是 0.70 看着达标，但 opus5 满分通过——题目对它没有区分度，判 FAIL。

### 4.2 为什么不用 overall 降分

只挖末轮时 `overall_delta = final_delta / N`，恒被 `public_final / N` 封顶。N≥11 时理论上限 <0.0909，**数学上不可能达到 0.10**。实测 42 题按旧口径只有 4 题可行。`overall` 现在只作诊断，判定书必须输出 `overall_delta_ceiling` 让人看出天花板。

### 4.3 其他硬性条件

- 每题至少 `min_mined_parents=1` 个 mined 父项 → 否则 `INSUFFICIENT_DATA / mined_coverage_below_minimum`；
- mined 有效判定率 `>= 0.60`，不许靠大量 UNVERIFIABLE 制造降分；
- 输入带 `replay_only` / `production_acceptance: false` → `INSUFFICIENT_DATA / replay_only_input`。

## 5. 配置

`gate.yaml`（内容是 JSON，不是 YAML；加 `#` 注释会解析失败）：

```json
{
  "sota_models": ["opus5.5", "opus5"],
  "sota_required_below": 2,
  "stretch_max": 0.65,
  "target_max": 0.75,
  "warning_max": 0.80,
  "min_mined_parents": 1,
  "effective_min": 0.60
}
```

**路径不写死在代码里。** 通过 `--dataset-root`、配置文件或环境变量提供：

```bash
export MINING_GATE_DATASET_ROOT=/path/to/3DGameAgentBench_DataSet
export MINING_GATE_SUGGESTIONS=/path/to/挖掘评分点_逐题建议_YYYYMMDD.md
```

没提供时配置值为 `null`，相关命令会明确报错，不会静默用某个本机路径。

## 6. 判定书字段

- 主锚：`sota_models_requested/used/missing`、`sota_per_model_final`、`below_stretch`、`below_stretch_count`、`above_target`、`above_warning`、`final_band`、`stretch_max/target_max/warning_max`
- 诊断：`public_overall`、`overall`、`overall_delta`、`overall_delta_ceiling`、`round_total`、`affected_rounds`
- 有效性：`public_final_effective_rate`、`S2-1.metrics.mined`
- 溯源：`provenance.inputs[].sha256`、`provenance.config.sha256`、`provenance.replay_only`

`summary` 与 `S2-2.metrics` 两处同名键的值保证一致，Agent 读哪一处都行。

## 7. 测试

```bash
cd docs/eval-methodology/mining-gate
python3 -m unittest discover -s gate_tests -t .
# Ran 50 tests ... OK
```

`gate_tests/`（不是 `tests/`）是为了避免与仓库根的 `tests/` 同名冲突——用 `-t .` 时 Python 会把顶层目录当作包根，同名会导致 `ImportError`。

CI 目前只跑仓库根的两个测试文件，本目录的测试需要手动执行；接入 CI 时在 `.github/workflows/root-tests.yml` 加一行即可。

## 8. 目录

| 文件 | 作用 |
|---|---|
| `mining_gate.py` | CLI 入口（`audit` / `stage1` / `stage2`） |
| `gate_audit.py` | 评分点有效性体检 |
| `gate_stage1.py` | 结构预检（含证据核对） |
| `gate_stage2.py` | 统计验收 |
| `gate_stats.py` | strict 父项计分、加权汇总、末轮计数判定 |
| `gate_data.py` | 数据集/spec 读取与归一化 |
| `gate_config.py` | 配置加载与校验 |
| `gate_common.py` | 报告骨架与哈希 |
| `replay_real_cases.py` | 历史回放（仅演示，不产生生产裁决） |
| `gate_tests/` | 50 个标准库 unittest |
