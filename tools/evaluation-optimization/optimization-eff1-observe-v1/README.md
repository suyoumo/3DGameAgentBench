# optimization-eff1-observe-v1 — EFF-1 双闸排队损失观测（Tier A，零改动）

实现第十轮 v103-forensics 的字段级测量方案（`diagnostic-anonymous-r10-v103-forensics/eff1-measurement-plan.md`）
为只读分析器：对一个（部分）完成的波次输出目录计算 f1-f10 观测表 → M1-M6 预注册指标 → M6 绑定约束判别树。

- **零改动**：不改闸门/driver/冻结件任何代码；只读 process.json、request/attempt mtime、
  launch-state 的 call_ledger 与 send_gate_max_in_flight、validation-status 墙钟、progress 跨度。
- **判别树（预注册，有序）**：限流事件 → provider 限流绑定；M1≥0.8 → rpm 绑定；
  M4=1 且 M3<gate → send_gate 绑定；M3≈1 且跨父项无重叠 → **parent 串行结构墙（非闸门缺陷）**；
  皆否 → provider 时长本身。
- **冒烟**：对 v104（2 调用）正确输出 `parent-serial-structural`。

## 用法

```bash
python3 -I optimization-eff1-observe-v1/eff1_observe.py \
    output-p6wave1-v106 preparation-p6wave1-v106 --json eff1-v106.json
```

## 指标

| 指标 | 含义 |
|---|---|
| M1 | rpm 锁步份额（相邻派发间隔 ∈[0.99,1.10]s 比例） |
| M2 | 门内排队 ms 中位（对 uncontended 基线 21.5ms 的超出） |
| M3 | 有效并行度 = Σduration / span |
| M4 | 闸余量 = max_in_flight / gate |
| M5 | 排队损失下界（含 non-rpm 纯损失分解） |
| M6 | 绑定约束判别（见上） |

Tier B 仪器化（ledger 时间戳等）见测量方案第 4 节，需走 P0-A 模板版本升级，本件不做。

来源：r10 v103-forensics 设计（agent C，2026-11-17）+ v8a E1 发现 + r9 EFF-1 认领。
