# PR #86 审核：冻结原子评分的进度插件与完整用例预算校验

> 审核对象：`suyoumo/3DGameAgentBench#86`，分支 `tony/atomic-progress-plugin-integration`，head `79f75a2`
> 审核日期：2026-10-29
> 结论：**代码可合**。阻塞项只有流程性的（草稿状态 + 缺人工 approve），不是代码问题。

## 1. 变更面

| 项 | 值 |
|---|---|
| 规模 | +2408 / −63，22 个文件 |
| 新增模块 | `app/services/atomic_plugin.py`(239)、`atomic_plugin_runtime.py`(193)、`atomic_plugin_capture.py`(76) |
| 新增测试 | 1128 行，覆盖 api / budget / failures / policy / runtime / timeouts 六个面 |
| 游戏源码改动 | **零**。`git diff --name-only` 中没有任何游戏或数据集文件 |
| CI | 6/6 SUCCESS（unit-tests ×2、native-probe-lifecycle ×4） |
| mergeable / mergeStateStatus | MERGEABLE / BLOCKED（`REVIEW_REQUIRED`），`isDraft: true` |

“不改原始游戏源码”这条 PR 自述成立，已用 diff 文件清单核实，不是只看了描述。

## 2. 三条核心安全不变量：都在代码里

评审的重点不是测试数量，而是这几条不变量是不是**真的被强制执行**，而不是只写在 PR 描述里。

### 2.1 准备动作不能当评分证据

`atomic_plugin_capture.py:40`：

```python
if prep.get("preparation_is_scoring_evidence") is not False:
    raise ...
```

用的是 `is not False` 而不是 `not ...`——**字段缺失也会被拒绝**，默认不通过，方向是对的。
runtime 在 `atomic_plugin_runtime.py:188` 显式写入 `resume_input="real browser click", preparation_is_scoring_evidence=False`。

这条是本次 PR 里最有价值的一条：插件帮忙做的场景准备如果被记成 PASS 证据，整个评分就废了。

### 2.2 五次原生 epoch 的上界

三道独立关卡，覆盖三个不同层次：

| 位置 | 条件 | 拦的场景 |
|---|---|---|
| `atomic_plugin.py:152` | `prior_epoch_upper + navigation_lower > 5` | 单场景，用导航下界兜底 |
| `atomic_plugin.py:176` | `prior + assigned[key] > 5` | 跨场景累加同一 case |
| `atomic_plugin_runtime.py:90` | `prior + used + native_epoch_upper > 5` | 落账本前的最终校验 |

未知预算用 `native_navigation_lower` 兜底而不是当 0，`allocation_basis` 里明确写“navigation lower is not an upper and this record does not establish budget closure”——不假装知道。

### 2.3 持久账本绑定原始源码

`format == "arena-atomic-plugin-epochs/v1"`、`source_sha256`、`entry` 三者任一不符即拒绝；账本是符号链接时直接拒绝。换契约（改 `contract.conditions`）也重置不了配额——`test_same_source_fresh_case_cannot_reset_allocations_by_changing_contract` 覆盖了这条。

恢复路径同样收口：`scene_recovery.py` 里没有 `atomic-start.json` 而请求带了 `atomic_plugin`，直接 `InvalidAttempt`；有文件时逐字节比对 plugin overlay 的 original/installed sha256。恢复不能成为绕过冻结绑定的后门。

## 3. 本次审核发现并修复的瑕疵

`atomic_plugin.py` 原实现：

```python
"budget_within_limit": True if known and prior + native <= 5 else None,
```

`prior + native > 5` 但 `prior + navigation_lower <= 5` 时（例：prior=2、nav=1、native=4），`known` 为真、超限是**确定的**，却报成 `None`（未知）。语义上应区分“未知”与“已知超限”。

可达性：`prior=2, nav=1, native=4` → 3 ≤ 5 通过前置检查，2+4=6 > 5，行会被产出。

影响面：该字段**没有任何生产消费者**（`git grep` 只命中定义处和 `test_atomic_plugin_budget.py:99`）。真正执行预算的是 runtime 里按 `budget_status` 分支重新计算并抛错的逻辑，那里会正确拦住。所以这是报告层的描述性 bug，可利用性为零。

已改为：

```python
"budget_within_limit": (
    None if not known
    else prior_epoch_upper + native_epoch_upper <= 5),
```

并补回归测试 `test_known_budget_over_the_limit_reports_false_not_unknown`：断言该行为 `False`，同时断言 `validate_scenarios` 仍然抛 `across assigned scenes`。

## 4. 验证

- `tests/test_atomic_plugin_budget.py`：14 passed
- 六个 atomic_plugin 测试文件合计：**97 passed**（本地执行）
- 未调用付费模型，未跑真实候选游戏

## 5. 合入建议

**可以合**，条件是走完流程：

1. 作者把 PR 从草稿转为 ready for review；
2. 有一位 reviewer approve（`REVIEW_REQUIRED` 解除后 `BLOCKED` 才会消失）。

代码侧没有拦路的问题。三条安全不变量都是强制实现而非文档承诺，测试不是走过场（覆盖了失败路径、超时、账本损坏、跨场景累加这些真正会出事的分支）。
