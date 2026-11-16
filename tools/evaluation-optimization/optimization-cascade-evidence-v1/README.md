# P3-5 级联取证 v1（optimization-cascade-evidence-v1）

日期：2026-11-16。设计来源：`/Users/yuanhang.xiao/Desktop/HardBench37-评估系统质量审核证据与优化方案-20261116.md` 第三部分 P3 第5条；本目录 `DESIGN-NOTES.md` 为增量决策日志（含匿名系统总审v2两修记录 D8）。
工作根目录：`/Users/yuanhang.xiao/Downloads/评估协议优化/hardbench35-final-20261111`（下文相对路径基于此）。**零API、零凭据、零浏览器；冻结actor与全部历史输出只读。**

## 目标

代码可确定的评分点不做视觉实机取证，但所有评分点仍双判（设计两铁律+三级流程）。预期收益：capture失败面缩~40%+、30MB传输问题基本消失、FAIL方向大部分第1级终结；代价声明：行为类PASS不变快（刻意），终报注明判定级别。

## 交付物清单

| 件 | 路径 | 内容 |
|---|---|---|
| 分类器 | `cascade/classify.py` | spec冻结evidence kinds→static/behavior/uncertain；全集=冻结evidence_routing.KNOWN_KINDS（C1修正），code→source侧、video/audio→行为侧、geometry→uncertain侧 |
| 代码包构造器 | `cascade/code_package.py` | 代码-only证据包：sha钉扎逐字源码引用（构造时子串复验）+合同文本+判读指令+禁令；KB级硬预算（24KiB引用）；包身份=canonical JSON sha256；兼容T115/T099/T011三种历史source_evidence格式 |
| 级联门禁 | `cascade/gate.py` | 选票准入（行为类第1级PASS一律invalid_scene_attempt拒收+escalate；FAIL/UNKNOWN准入）+双判裁决（双FAIL(spm)=终态/静态双PASS=终态/双UNKNOWN/混合=升级）+铁律①（同包双判，跨包配对invalid） |
| 升级路由 | `cascade/route.py` | 升级记录（C2修正：双独立lineage语义，lineage_policy五字段，无跨包导入）；第2级=现行P0-A实机流程零改动 |
| actor层挂载 | `actor-hook/` | recentEvents修正链模式：derive_actor.py（v81 code-only allowlist+sha钉扎，纯增量补丁+29/-0）→ actor-cascade-v1/（派生actor，只读发布）+ cascade-gate.patch + actor-fingerprint.json + test_gate_fix.py（11项，含冻结vs派生子进程语义对照） |
| 验证 | `verification/` + `tests/` + `drills/` | ①翻转证明 ②零回归 ③全语料冒烟 ④端到端离线演练（详见下） |

## 快速使用（全部离线）

```bash
PY=../actor-evidence-v61/.venv/bin/python   # 冻结actor自带venv，只读使用

# 全套测试（86项：单元+门禁矩阵+翻转+全集钉扎+语料冒烟+演练）
$PY -I -m pytest tests/ -q

# actor门禁测试（11项，对派生actor真聚合路径）
cd actor-hook && $PY -I -m pytest test_gate_fix.py -q -p no:cacheprovider

# 三份验证报告重生成
$PY -I verification/run_flip_proof.py        # → verification/flip-proof-report.json
$PY -I verification/run_zero_regression.py   # → verification/zero-regression-report.json
$PY -I verification/run_e2e_drill.py         # → drills/e2e-drill-report.json + escalation-*.json
$PY -I tests/test_corpus_smoke.py            # → verification/corpus-smoke-report.json

# 从头重建派生actor（幂等：先删actor-cascade-v1/与base-copy.json）
cd actor-hook && rm -rf actor-cascade-v1 base-copy.json cascade-gate.patch actor-fingerprint.json
$PY -I derive_actor.py && $PY -I finalize_identity.py
```

## 三级流程与两铁律（实现映射）

- **第1级=代码包**：`build_code_package`构造 → 判票（走派生actor，含门禁补丁）→ `cascade_decide`合成。包体KB级、无浏览器/截图/运行时。
- **终态规则**：双FAIL且两票failure_basis=source_proven_missing → `FINAL_FAIL_L1`（T115/H01、T099/H12先例）；static原子双PASS → `FINAL_PASS_L1`；其余（双UNKNOWN/混合/被拒收）→ `ESCALATE_L2`。
- **铁律①（同包双判）**：`cascade_decide`强制两票package_id+package_sha256一致，否则`invalid_cross_package_pair`。
- **铁律②（证据包级级联）**：升级单位=证据包/父项，由`route_escalation`产出升级记录；两lineage仅记录级链接。
- **第2级=现行实机取证**：P0-A基线launcher流程，本件零改动（见衔接节）。

## 验证结果（2026-11-16，两修后全套重跑）

| 验证 | 结果 | 证据 |
|---|---|---|
| ①翻转证明 | 4/4方向一致 | `verification/flip-proof-report.json`：T115/H01双FAIL(spm)→FINAL_FAIL_L1（历史=终态FAIL✓）；T099/H12同✓；T011/H05 v79代码包PASS→双票invalid_scene_attempt拒收+升级（历史=invalid_scene_attempt拒绝✓）；反事实T115改PASS→拒收（门禁确实收紧✓）。actor层翻转：`test_gate_fix.py`含冻结vs派生子进程对照（冻结actor拒为"unsupported PASS"重试语义、无升级指令；派生actor拒为invalid_scene_attempt+escalate） |
| ②零回归 | ZERO_REGRESSION | `verification/zero-regression-report.json`：冻结base与派生actor全量atomic套（12文件）collect 352=352、执行352 passed=352 passed；补丁纯增量+29/-0（finalize断言removed==0） |
| ③全语料冒烟（C1修验收） | 3598原子零异常 | `verification/corpus-smoke-report.json`：specifications/+step-specifications/共74文件3598原子，kind分布与总审地面真值逐项一致（state 3104/image 2465/source 1232/event 1082/geometry 424/video 71/audio 24），零未知类；13个受影响任务（含T099 H14 video原子）全部正常分类 |
| ④端到端离线演练 | 4/4 PASS | `drills/e2e-drill-report.json`+`escalation-behavior-pass.json`：静态原子（{source}双PASS→L1终态）、行为原子（{source,state}双PASS→拒收+升级记录/双spm FAIL→L1终态/双UNKNOWN→升级）全程离线走通 |
| 全套测试 | 86/86 | `tests/`（含分类器矩阵、包构造预算/防篡改/路径逃逸、门禁准入矩阵、铁律①、路由形状、全集钉扎、语料冒烟、翻转、演练包装） |

## 匿名系统总审v2两修（diagnostic-anonymous-system-review-v2/report.json）

- **C1分类器全集（高危，已修）**：全集=evidence_routing.KNOWN_KINDS（RUNTIME{state,image,hud,console,event}|UNSUPPORTED_RUNTIME{geometry,video,audio}|CODE{code,source}），不再是evidence_contract.py:203引用集。语义映射：code并入static侧、video/audio并入behavior侧（必须实机取证）、geometry保持uncertain侧（不可代码终态）。`tests/test_kind_universe.py`对冻结文件逐字节钉扎；全语料冒烟验收（上表③）。
- **C2升级身份机制（高危，已修）**：删除"identity.imports[]承接"——P0-A身份XOR下不可能（fresh禁导入/frozen逐字节同plan而第2级plan必然不同）。新语义：**两包=两个独立完整lineage**，第2级新起fresh批（own review/capture），零跨包导入；铁律①由gate.py按包执行；升级记录仅做审计+终报级别归属链接。写入`cascade/route.py`（lineage_policy）与`tests/test_route.py`。

## 与P0-A基线launcher的衔接（第4-6步之间插入）

优化文档管线：③P0-B预筛→④P0-A模板实例化→⑤P1-B限流→⑥P1-A派生actor判票。级联改变④-⑥结构（代码包先行）：

1. **第4步实例化时**：先跑`classify_request`/`classify_spec_artifact`读冻结spec，产出逐原子级联计划（static/behavior/uncertain+gate侧）。
2. **第4-5步之间**：`build_code_package`为原子产出第1级包（KB级）；判票用**派生actor**（本件actor-hook产物，evaluator指纹f03db7de…，须先经独立审）；双判槽位两票引用同一package_sha256。
3. **第5步后**：`cascade_decide`合成——`FINAL_*_L1`父项**跳过capture**（不进第2级）；`ESCALATE_L2`父项按现行P0-A流程原样走实机capture+判票（第2级=现行流程本身，零改动）。
4. **身份衔接（C2修正语义）**：第1级代码包自身是完整driver运行（T115式own frozen批+frozen-parent）；升级后第2级是**新起fresh批**，不导入第1级任何回执。升级记录（drills/escalation-*.json形状）只做记录级链接。**终报必须逐判定注明evidence_package_level（1或2）**——CascadeDecision已带该字段。

## 边界与不做清单

- 不修改冻结actor本体（actor-evidence-v61只读；本件产物是隔离派生actor-cascade-v1+补丁，launchable=False，启用前需独立审）。
- 不修改任何历史输出（T115/T099/T011等仅读）。
- 不改动P0-A基线launcher与第2级实机流程任何一行。
- 限流/批量编排/预筛属其他优化件（P1-B/P3-3/P0-B）。
