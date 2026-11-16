# P2-B 规格补强：明文 base_url、prompt_sha256、统一 UTC

- 文档编号：optimization-config-verifier-v1/P2B（HardBench37 评估协议优化 P2-B）
- 生成时间（UTC）：2026-11-16
- 证据基线：hardbench35-final-20261111 ROOT 全量工件（37809 个 invocation `process.json`、
  3051 个 `frozen-parent.json`、顶层协调 JSON），由本目录 `verify_configs.py` 与专项审计
  脚本只读取证；零 API、零凭据。
- 关联交付：`verify_configs.py`（P2-C）已实现对本规格三条款的机器核验。

## 1. 背景

跨 workspace 的 judge 配置核验（P2-C）需要三个可对账字段。当前工件在三个点上
存在"可哈希不可读 / 可选不强制 / 时区不统一"的缺口，导致核验必须依赖启发式或
外部脚本知识。本规格将其升格为 MUST，并给出核验方式。

## 2. 现状取证（本 ROOT）

| 字段 | 现状 | 证据 |
|---|---|---|
| 端点标识 | invocation 仅存 `endpoint_sha256`；明文 base_url 只散落在 launch/preparation 脚本与验收工件中 | `sha256(base_url) == endpoint_sha256` 已在四条真实链路验证：MiniMax `https://api.minimax.cn/anthropic`（13512 调用）、glm `https://open.bigmodel.cn/api/anthropic`（201）、step `https://api.stepfun.com/step_plan/v1`（3124）、deepseek `https://api.deepseek.com`（378） |
| prompt 指纹 | 规格文件（`specifications/*.json`、`step-specifications/*.json`）含 `prompt_sha256`；invocation 级 `process.json.prompt_sha256` 覆盖 37758/37809（99.86%），43 条缺失（旧代工件） | 全量审计；缺集集中在旧代 generation |
| 时间戳 | invocation 级 35648 条带时间戳全部为 `+00:00`（UTC），0 条非 UTC，2153 条无时间戳；顶层协调/验收 JSON 存在 9 个 `+09:00`（验收/账本类）与 3 个 `Z`，179 个 `+00:00` | 全量正则审计（ISO-8601 后缀统计） |

## 3. 规格条款（SHALL）

### S1 明文 base_url 必须随验收工件落盘

1. 任何验收/acceptance/preparation 工件在给出 `endpoint_sha256` 的同一层级 MUST
   同时给出 `endpoint_base_url`（明文）。
2. 约束：`sha256(endpoint_base_url.encode()) == endpoint_sha256`，二者不一致视为
   验收工件无效。
3. 理由：端点哈希只能查重不能查错——无法回答"到底打到了哪个 URL"。明文与哈希
   并存后，误配端点（如把 step 血统的 key 用到 minimax 端点）在验收时即可发现。
4. 核验：`verify_configs.py --expect` 期望矩阵的 `endpoint_base_urls` 字段接收
   明文并自动哈希比对（C2）；不一致输出 `ENDPOINT_UNEXPECTED`（warn）。

### S2 invocation 级 prompt_sha256 MUST 落盘

1. 每次 judge/review/build 模型调用的 `process.json` MUST 含 `prompt_sha256`
   （对实际发送 prompt 字节流的 sha256），与请求体一起持久化。
2. 规格文件内的 `prompt_sha256`（判据 prompt 指纹）与 invocation 级
   `prompt_sha256`（实发 prompt 指纹）是两个字段，MUST 同时存在、不得互相顶替。
3. 旧代工件（无该字段）判为降级证据：可用但 MUST 在核验报告中以 info 级标注
   （本工具 `SENT_PARAMS_SOURCE_MISSING`/降级逻辑同款处理原则）。
4. 核验：字段级存在性检查随 C3 参数实发集一并执行；期望矩阵可钉
   `prompt_sha256` 期望值集合。

### S3 时间戳统一 UTC

1. 本评估协议下一切新生成工件的时间戳 MUST 为 UTC，且 MUST 带显式时区后缀
   `+00:00`（或 `Z`），禁止裸 NAIVE 时间戳与本地时区（如 `+09:00`）。
2. invocation 级已达标（35648/35648 全 UTC）；验收/账本类顶层 JSON 存量 9 个
   `+09:00` 工件（如 `main-provider-acceptance-t151-c5-1-v73.json`），其续写或
   再生成版本 MUST 换算为 UTC；存量不要求改写，但 MUST 在引用处注明
   "本地时区(+09:00)存量"。
3. 理由：跨 workspace 时间对账（调用顺序、重试窗口、账本截止时间）在混合时区
   下会产生 9 小时级错序；统一 UTC 后 `started_at` 排序即真实时序。
4. 核验：本工具报告头部 `generated_at` 恒为 UTC；时间戳一致性审计已内置
   （正则后缀统计，证据见本文件第 2 节）。

## 4. 落地清单

- [x] 期望矩阵支持明文 `endpoint_base_urls`（S1 核验侧）：
      `expect-matrix-hardbench35.json`
- [x] C2/C3 核验实现（`verify_configs.py`，含负向自测 `test_verify_configs.py`）
- [x] 现状取证数字固化于本文件第 2 节（复验命令见 README）
- [ ] 后续新 acceptance/preparation 工件按 S1/S3 生成（属生成侧改造，不在本
      只读交付范围内；本文件为规格依据）

## 5. 与 P2-C 六项核验的对应

| 规格 | 核验项 |
|---|---|
| S1 明文 base_url | C2 端点一致性（`ENDPOINT_UNEXPECTED`/`ENDPOINT_SPLIT`） |
| S2 prompt_sha256 | C3 参数实发集的降级标注（`SENT_PARAMS_SOURCE_MISSING`）与字段存在性 |
| S3 统一 UTC | 报告时间基准 + 账本/验收工件审计口径 |
