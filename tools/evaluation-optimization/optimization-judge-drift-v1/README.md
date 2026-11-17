# optimization-judge-drift-v1 — P7 judge 漂移检测：离线基线（最小可行版）

HardBench37 评估协议优化 **P7 第一件**（手册 5.2：judge 漂移检测，锚点=历史 975 pair）。
本目录交付**零 API 零凭据零网络**可完成的部分：基线计算 + 比对引擎 + 判定口径。
不跑任何真判票；不改任何冻结件；对 ROOT 只读。

## 1. 问题与设计（为什么这样够用）

手册 5.2 的完整方案是「同一冻结材料隔期重判，PASS 率漂移超阈值告警」。
它拆成两半：

- **离线可做（本件）**：从历史 975 pair 重建锚点表与噪声锚，定义预注册判定口径，
  并提供对新一波数据的同口径比对引擎。新一波不需要真 API——它消费的是
  新批次跑完后**本来就会落盘**的 slots/invocations。
- **在线部分（P6-4 验证波之后）**：对锚点子集（建议 5-10%）隔期重判，把重判
  票喂给本件的 `compare`。脚本不需要改，只需要新的 goal-progress.json。

**噪声锚（核心设计）**：r1-vs-r2 分歧率（历史 4.10% = 40/975）是同一冻结材料、
同一时刻、同一配置下两次独立判票的天然摆动。任何隔期重判的翻转率必须先与它
比较——低于噪声锚的"漂移"不可当作信号（手册 5.2：修 host validation 假阳/假阴
前必须先做漂移基线，否则无法区分真改善与噪声）。

**混淆控制**：锚点翻转若伴随 prompt_sha256 或 actual_model 变化，记
`confounded`（配置漂移，归 P2-C verify_configs 管），不计入漂移证据——防止把
"换模型/换 prompt 导致的票变化"误报成 judge 漂移。

**预注册口径（防 p-hacking）**：指标族固定 4 项（pair 一致率 / 全票 PASS 率 /
decisive PASS 率 / 锚点翻转率），Bonferroni 族校正：p<0.05/4 → WARN，
p<0.01/4 → DRIFT。比对之外的切面（分任务等）只进报告不进判定。

## 2. 交付物

| 文件 | 内容 |
| --- | --- |
| `judge_drift.py` | 本体：`build`（基线）/ `compare`（比对）/ `self-check`；纯标准库，python3.9+ |
| `test_judge_drift.py` | 12 项合成测试：统计数学手算核对 / pair 重建 / 漂移检出 / 噪声内不报 / 混淆隔离 / CLI |
| `reports/baseline-hardbench37.json` | **真实基线**（2026-11-17 对正典 goal-progress.json 重算，确定性可复现） |

## 3. 真实基线的关键数字（reports/baseline-hardbench37.json）

与冻结审计口径**零差异重建**（这是本件正确性的最强证据）：

- **975 pairs，一致率 95.897%**（= 正典 judgment_pair_metrics 975/95.90%）；
- mix：PP 496 / UU 350 / FF 89 / 分歧 40（P/U 23、U/F 8、P/F 9）——与
  P5-D attribution ledger 的对级口径复核逐格一致；
- 分 judge 一致率高度稳定：MiniMax 95.95% (790) / glm 96.30% (27) / step 95.57% (158)
  ——跨 judge 的分歧行为同质，噪声锚可共用；
- **噪声锚 disagreement_rate = 0.041026**（4.10%）；
- 时间三队列（按 invocation started_at 等分）：一致率带 [95.08%, 96.62%] 平稳，
  但全票 PASS 率带 [47.5%, 58.5%] ——**约 11pp 的批内时序漂移带**。
  注意：各队列锚点材料不同，该带含任务组合效应，只作参考带；
  同材料的真漂移信号用 compare 的锚点翻转率（同锚点、控制配置混淆）。
- anchors 表：975 行（anchor 键 = task#parent#scenario#case#atom，带 prompt_sha256
  与 actual_model 供混淆检查），problems=0。

## 4. 用法

```bash
cd /Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111

# 自检（含统计数学与端到端合成样例）
python3 -I optimization-judge-drift-v1/judge_drift.py self-check

# 测试套
python3 -I optimization-judge-drift-v1/test_judge_drift.py     # 12/12

# 重建基线（确定性；对 ROOT 只读）
python3 -I optimization-judge-drift-v1/judge_drift.py build \
    --goal-progress goal-progress.json --root . \
    --out optimization-judge-drift-v1/reports/baseline-hardbench37.json

# 新一波判票（重判波或新批次）到来后：
python3 -I optimization-judge-drift-v1/judge_drift.py compare \
    --baseline optimization-judge-drift-v1/reports/baseline-hardbench37.json \
    --goal-progress <新波 goal-progress.json> --root <新ROOT> \
    --out optimization-judge-drift-v1/reports/drift-report.json
# 退出码 0=OK 1=WARN 2=DRIFT 3=用法错
```

compare 的指标族（预注册）：pair_agreement_rate / vote_pass_rate /
vote_decisive_pass_rate / anchor_flip_rate_vs_noise_anchor（二项检验，n=匹配锚点×
2 独立轮）。

## 5. 与 P6-4/P7 其余件的衔接

- **P6-4 验证波**跑完后，其 goal-progress.json 直接可作为 compare 的新波输入
  （零额外成本得到第一份漂移报告）；若验证波含对历史锚点的重判，锚点翻转率
  立即可算。
- **PASS 侧审计抽样**（P7 第二件）：抽样重判的票落盘后同样走 compare——
  两件事共用一个基线与一个判定口径。
- **host validation 假阳/假阴修复**（v8b 的 9+8 条）：修复前先把受影响锚点集
  交给本件算修复前基线，修复后重判同锚点，翻转率即"修复效果 vs 噪声"的判据。

## 6. 已知边界（如实申报）

- 时间队列 PASS 率带含材料组合效应（各队列锚点不同），只能作粗参考带；
  同材料漂移只认锚点翻转指标。
- compare 不按 judge 分层检验（族校正只覆盖预注册 4 项）；分 judge 数字在
  报告的 by_* 节里供人工复核。若验证波只有单一 judge，锚点匹配天然限定在该
  judge 的历史锚点上，混淆有限。
- 基线锚点 = COMPLETED 父项的最终票；被 host 拒收后重试的中间票不进锚点
  （与正典 975 pair 口径一致）。
- 本件只读 `goal-progress.json` / `slots/*.json` / `invocations/*/process.json`；
  产物只写本目录（`--out` 指定处）。
