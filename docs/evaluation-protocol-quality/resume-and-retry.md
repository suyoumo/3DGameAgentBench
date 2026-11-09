# 断网续评与整批失败补跑

2026-11-09。适用于整题入口 `scripts/run_full_task_evaluation.py` 和新增批次入口
`scripts/run_full_task_batch.py`。普通网页及历史工具不因此自动获得相同能力。

## 用户会看到什么

100 题中已有 50 题完成，断网后再次运行同一批次：先校验已有记录，复用完成的判词和取证，
继续尚未完成的部分。批次已经走完但有 10 题调用失败：启动一次具名补跑，只调用失败的槽位。
这 10 题内已经完成的子评分点也不会重判。其余 90 题只做本地记录核验，不调用 judge。

`COMPLETED` 表示本批所选范围的判分调用已完成，并不自动等于题目 `READY`。
有效 UNKNOWN、两次独立判断的分歧、缺评、证据能力缺口仍分别统计。
送评前应跳过什么、T145 为什么仍有 UNKNOWN，见[实际对账与处理口径](unknown-intake.md)。

| 情况 | 处理 |
|---|---|
| 已完成且校验通过的 PASS、FAIL 或 UNKNOWN | 复用，不因重启或补跑重判 |
| 完整响应已归档，槽位还没写完 | 校验并恢复这份原始响应，不再次调用 |
| 请求未发送 | 保留原尝试预算，继续执行 |
| 网络、超时、临时服务错误 | 在有限预算内退避重试；耗尽后暂停队列，未发送的槽位不扣预算 |
| 非 JSON、格式或引用校验失败 | 记录原失败，在有限预算内修复；预算用完后保留缺评，其他独立项继续 |
| 鉴权、余额、访问权限故障 | 暂停队列，处理原因后续跑 |
| 输入超限、输出截断 | 不原样循环调用；修复输入或显式改变输出预算后另行恢复 |
| 证据不足或两判分歧形成的有效 UNKNOWN | 不进入“judge 调用失败”补跑清单 |

## 重试次数

新任务未显式配置时，默认首次调用加最多 **3 次自动重试**，即 `max_attempts: 4`。
已有冻结任务仍遵守原先的预算，不在续跑时暗改成 4。
网络和临时服务错误使用有界退避；限流继续遵守传输层记录的 Retry-After。
鉴权、余额、输入错误和输出截断不能靠增大同配置重试次数解决。

全部预算用完后，可以显式启动一次新的失败补跑，默认给每个选中的失败槽位增加 **3 次调用**。
例如原先用了 a1–a4，本次只允许 a5–a7。重启同名补跑不重新充值次数；
确需再补一次时使用新的名称，旧失败、旧预算和成本全部保留。
这限制了单次无效消耗，同时允许网络修复后继续工作，不把缺评永久锁死。

## 单题续跑

```bash
# 首次执行或断点续跑；相同路径与输入会复用原结果。
python scripts/run_full_task_evaluation.py task-manifest.json \
  --output runs/T145 --resume

# 批次完成后，或已用尽预算后，只补失败槽位；同名命令可安全继续。
python scripts/run_full_task_evaluation.py task-manifest.json \
  --output runs/T145 --resume \
  --retry-failed network-restored-1 --extra-attempts 3
```

失败补跑仍会执行此前未发送的必要槽位。它不会把整个失败题目从头再评一次。
父项已经 FAIL 也不跳过其余子项。

## 多题批次

批次在任何 judge 调用前自动保存 `scope-inventories/*.json`，逐项区分 WILL_JUDGE 和
SKIPPED_UNSUPPORTED，列出来源、所需证据、跳过原因和支持范围哈希。后者零调用，
不把图片模糊、取证缺失或判词冲突事后改名为“不支持”。模型不同不改变这套支持范围。

单题也可以在取证和判分前单独导出：

```bash
python scripts/inspect_full_task_scope.py task-manifest.json --output scope-inventory.json
```

批次文件中的路径相对于该 JSON 文件：

```json
{
  "tasks": [
    {"id": "T003", "manifest": "inputs/T003.json", "output": "runs/T003"},
    {"id": "T016", "manifest": "inputs/T016.json", "output": "runs/T016"},
    {"id": "T145", "manifest": "inputs/T145.json", "output": "runs/T145"}
  ]
}
```

```bash
python scripts/run_full_task_batch.py batch.json --output batch-state --resume

python scripts/run_full_task_batch.py batch.json --output batch-state --resume \
  --retry-failed after-batch-1 --extra-attempts 3
```

批次逐题执行，各题沿用自己的 judge 并发预算，不把题目数再乘到端点并发上。
全局服务故障会暂停整批。普通判词无效造成的终态缺评则保留在该题，继续后面的题。
`batch-state/progress.json` 列出完成、待补跑、暂停及尚未开始的题目。

## 保住已完成的评估

- 续跑检查规格、原始源码、计划、截图、运行记录、评估器以及 judge 模型、端点和实际请求参数。
  改模型、温度或输出预算，不能悄悄复用为同配置实验。
- 原始失败响应、请求、tokens 和耗时保留；补跑副本不重复计入成本。没有用量回执时继续标未知。
- 每个输出目录有写锁，避免两个进程或同进程的两个协程同时续跑。
  正常取消时等在途请求归档后再释放锁；突然断电或强制结束仍可能只有不完整回执。
- 对“服务端可能处理过、客户端未拿到有效响应”的请求，无法保证服务端完全没有重复计费。
  系统保留请求身份和未知用量，不伪造成功结果，也不把未知费用补零。
- 调度器升级必须显式登记旧驱动源文件，旧 `frozen-run.json` 不覆盖；
  评估语义或冻结输入变化仍必须另开版本。`--previous-driver` 仅用于这次明确的调度迁移。

## 本次验证

离线测试使用实际请求归档、宿主校验和正式准出读取器，仅替换网络响应。覆盖连续三次失败后恢复、
整批执行完后仅补失败槽位、途中断网后续评、同名补跑不重置预算、有效 UNKNOWN 不重判、
在途成功保留、取消后的响应恢复、同目录并发阻止及配置变更拒绝。
评分后端 `python -m pytest tests -q`：**3,460 passed，31 subtests passed**。
逐项清单与实际恢复快照见[验证记录](resume-recovery-validation.json)；不是视觉准确率认证。

T145 的旧基线在切换前保留了 public 185/186 票、独立末轮 21/146 票。
末轮有 90 个已终态网络失败槽位，另有 35 个未形成终态槽位。
网络恢复使用 `formal-original-final-v5-network-recovery`，保留 v4 基线，
继续 Step-5、32K 输出与并发 2，只补实际缺口。公共第五轮的 32K 截断单列处理。
这些工程能力不代表视觉误判已消除，也不代表 T145 已整题准出。
