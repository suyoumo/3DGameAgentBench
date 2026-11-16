# optimization-config-verifier-v1

HardBench37 评估协议优化 **P2-C：跨 workspace judge 配置核验工具**（附 P2-B 规格补强文档）。
工作根目录：`/Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111`。

性质声明：**只读核验件，不是评估启动授权。** 零 API、零凭据、不写任何被核验
workspace；全部输出落在本目录。前任中断教训已吸收：从第一步起增量写盘
（scan-progress.log / invocations-index.jsonl / report.partial.json 逐 workspace 落地，
中断可保留已完成部分）。

## 交付物清单

| 文件 | 说明 |
|---|---|
| `verify_configs.py` | 核验工具（stdlib-only，Python 3.9+） |
| `test_verify_configs.py` | 负向/正向离线自测（合成 workspace，断言六项核验逐项告警 + 已知差异标注不误伤） |
| `expect-matrix-hardbench35.json` | 本 ROOT 三血统期望配置矩阵（schema `config-verifier-expectations/v1`） |
| `known-differences-hardbench35.json` | 已知合理差异表（schema `config-verifier-known-differences/v1`） |
| `P2B-spec-hardening-baseurl-promptsha-utc.md` | P2-B 规格补强：明文 base_url / prompt_sha256 / 统一 UTC（含现状取证） |
| `reports-selfrun-pinned/` | 自验正式报告（期望钉扎 + 已知差异标注模式）：`report.json` / `report.md` / `invocations-index.jsonl` / `scan-progress.log` |
| `reports-selfrun-full/` | 全量基线报告（纯一致性模式，无期望矩阵），留作对照 |
| `reports-smoke/` | 冒烟报告（3 个 workspace） |
| `reports-selfrun-*-console.log` | 运行控制台日志（含每 workspace 扫描行） |

## 六项核验（对每个 workspace 递归发现 `**/invocations/<uuid>/` 与 `**/frozen-parent.json`）

| # | 核验 | 数据源 | 代表告警码 |
|---|---|---|---|
| C1 | 请求 vs 回显模型名 | `process.json`（model, actual_model）→ 回退 `api-response.json`.model | `MODEL_MISMATCH`(warn) / `ECHO_MISSING_COMPLETED` |
| C2 | endpoint_sha256 一致性 + 期望比对；`endpoint_sha256 == sha256(base_url)`，期望可给明文 | `process.json` | `ENDPOINT_SPLIT` / `ENDPOINT_UNEXPECTED` |
| C3 | 参数实发集（`request_parameters.fields` 的 status==sent；旧代回退 `request.json`）vs 血统期望 | `process.json` + `request.json` | `SAMPLING_PARAM_SENT` / `PARAM_VALUE_MISMATCH` / `PARAM_MUST_BE_ABSENT` |
| C4 | evaluator 指纹（manifest/driver/judgment_runner/judgment_migration/evaluator_code 五元组）：workspace 内一致性 + workspace 级 `frozen-batch.json` 比对 + pins | `frozen-parent.json` | `EVALUATOR_SPLIT` / `EVALUATOR_BATCH_MIX`(info) |
| C5 | r1/r2 同质性：judgment 槽位（name 去 `-rN` 段）跨轮 (model, endpoint, transport, 实发参数) 一致 | `process.json` | `R1R2_CONFIG_SPLIT` / `SINGLE_ROUND_SLOT`(info) |
| C6 | spec_sha256：`batch.specifications[T]` vs 规格 JSON 文件字节重算（候选目录 specifications/ 与 step-specifications/ 任一命中即过）+ pins | `frozen-parent.json` + 规格文件 | `SPEC_FILE_MISMATCH` / `SPEC_PIN_MISMATCH` |

分级：warn=配置身份/公平性相关偏差；info=结构性缺失/失败调用可观测性/跨代差异。
期望按**每条 invocation 的血统**解析（混合血统 workspace 不串判）；列表值=跨代际
合法集合，`null`=必须不发，`optional_parameters`=允许缺省。

## 用法

```bash
# 一致性模式（无期望）
python3 verify_configs.py --root <ROOT> --out reports-x

# 期望钉扎 + 已知差异标注 + 三血统聚焦（自验同款）
python3 verify_configs.py --root <ROOT> \
  --expect expect-matrix-hardbench35.json \
  --known known-differences-hardbench35.json \
  --model-filter 'glm*' --model-filter 'MiniMax*' \
  --model-filter 'step-*' --model-filter 'deepseek*' \
  --out reports-x

# 指定 workspace（可重复）
python3 verify_configs.py --workspace wsA --workspace wsB --out reports-x

# 自测（合成夹具，六项核验各造坏例）
python3 -m unittest test_verify_configs
```

退出码：0=无新 warn；1=存在新 warn；2=无可扫描 workspace。

## 自验统计（reports-selfrun-pinned，2026-11-16 UTC）

- 覆盖：**248 workspace**（formal 221 / diagnostic 19 / preparation 6 / smoke 1 / other 1），
  扫描 **32873** invocation，血统聚焦核验 **19547** 条
  （minimax 13525 / step 5098 / glm 246 / deepseek 678；judgment 5943 条），
  核验 **3051** 个 frozen-parent、重算 **42649** 条 spec 条目；耗时 118.6s。
- 端点：三血统 judge 实发端点唯一且符合期望——MiniMax
  `sha256(https://api.minimax.cn/anthropic)`（13512 调用）、glm
  `sha256(https://open.bigmodel.cn/api/anthropic)`（201）、step
  `sha256(https://api.stepfun.com/step_plan/v1)`（3124）、deepseek
  `sha256(https://api.deepseek.com)`（378）。
- **warn(新) = 0；warn(已知合理) = 865；info = 6182。**
- 已知合理 warn 全部落在两类：
  1. 诊断/回归/夹具树 843 条（`diagnostic-*`：合成模型名如 `Model A`/`gpt-test`、
     mock 回显不匹配测试、合成 spec sha/指纹、离线端点）；
  2. 声明的温度实验 22 条（`pending-temperature-v57-lagrange` 16 +
     `output-step2-t151-c5-1-v71` 6，后者 manifest 显式授权
     `temperature=1.0, temperature_scope=All new review and judgment calls`）。
- 正式 output-*/reuse-*/prebuilt- workspace：六项核验**零新 warn**（含 C1 回显
  34/34 不匹配全为夹具、C4 evaluator 代码三元组 workspace 内一致、C5 1619 槽位
  仅 2 个诊断夹具分裂、C6 266 条 spec 不匹配全为合成值）。
- info 构成：失败调用无回显 5528、单轮槽位 189、期望外非采样字段 440、
  多源批次混合（代码三元组一致）10、无 frozen-parent 6、跨传输端点分裂 9。

## P2-B 规格补强摘要（详见 P2B-spec-hardening-baseurl-promptsha-utc.md）

- S1 明文 `endpoint_base_url` 必须随验收工件落盘且与哈希一致（现状：invocation
  只有哈希；本工具期望矩阵已支持明文并自动哈希核验）。
- S2 invocation 级 `prompt_sha256` MUST 落盘（现状 37758/37809=99.86%，43 条旧代
  缺失降级 info）。
- S3 时间戳统一 UTC（invocation 级 35648/35648 已全 UTC；顶层验收/账本 JSON 存量
  9 个 `+09:00` 需在续写时换算）。

## 边界与不作声明的范围

- 工具核验的是**落盘工件之间的一致性**，不重放请求、不接触网络与凭据。
- `diagnostic-*` 全树按已知差异处理（非正式工件），其内部告警不构成正式结论。
- 期望矩阵取值依据全量聚合的正式工件主导实发集 + 脚本中的 base_url 明文；
  血统内跨代际合法差异用列表值显式记录，不静默吞掉。
