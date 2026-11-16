# 跨workspace judge配置核验报告

- 生成时间(UTC): `2026-11-16T03:22:17+00:00`
- 工具: verify_configs.py v1.0.0 (schema config-verifier-report/v1)
- 模式: 纯一致性(无期望矩阵)
- workspaces: **3**（formal:3）
- invocations: **199** | 血统: {"glm":50,"minimax":149}
- 模型×端点组合: 2 | 模型数: 2
- 模型回显核验: 196/199 一致, 不一致 0
- findings: **warn(新) 0** | warn(已知合理) 0 | info 4

## C1 模型回显（请求 vs 回显模型名）

| code | 分类 | 数量 |
|---|---|---|
| `ECHO_MISSING_NONCOMPLETED` | info | 3 |
- info `ECHO_MISSING_NONCOMPLETED` [output-t095-v3] /Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111/output-t095-v3/T095/C10#1/invocations/030242d32c634d8f8312357519527307 — status=running 无回显模型名（失败调用常见）
- info `ECHO_MISSING_NONCOMPLETED` [output-t095-v3] /Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111/output-t095-v3/T095/C10#1/invocations/693bb29eb34849548a061745112f380f — status=running 无回显模型名（失败调用常见）
- info `ECHO_MISSING_NONCOMPLETED` [output-t095-v3] /Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111/output-t095-v3/T095/H02/acquisition-attempts/003/invocations/ff73280062704dcbb4d098771e33503e — status=failed 无回显模型名（失败调用常见）

## C2 端点一致性（endpoint_sha256）

- 无 findings。

## C3 参数实发集

- 无 findings。

## C4 评测器指纹（frozen-parent batch 五元组）

- 无 findings。

## C5 r1/r2 轮次同质性

| code | 分类 | 数量 |
|---|---|---|
| `SINGLE_ROUND_SLOT` | info | 1 |
- info `SINGLE_ROUND_SLOT` [output-glm-t021-trio-v85] parent=C5#7 slot=judgment-0001-a2 — 仅见单轮 2（1 次调用）

## C6 规格文件 sha256 重算

- 无 findings。

## 输入完整性（解析错误等）

- 无 findings。

## workspace 明细

| workspace | 类型 | invocations | 血统(模型) | 端点数 | frozen-parents | warn | info |
|---|---|---|---|---|---|---|---|
| output-glm-t021-trio-v85 | formal | 50 | glm | 1 | 3 | 0 | 1 |
| output-t095-v3 | formal | 129 | minimax | 1 | 9 | 0 | 3 |
| reuse-minimax-judge-only-step-v16 | formal | 20 | minimax | 1 | 2 | 0 | 0 |
