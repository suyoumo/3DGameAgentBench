# optimization-verify-dedup-v1 — v3审核B1+B2（判票本地校验CPU去重）

派生 actor：`actor-vd-v1/`（基线：冻结 `actor-evidence-v61`）。实现 v3 匿名代码审核
（`diagnostic-anonymous-code-review-v3/report.json`）的 B1+B2 提案，走 recentEvents 修正链
五步先例（`diagnostic-t009-recentevents-v91-jason`）。**全程零 API、零凭据、零浏览器；
冻结本体不改；对任意新批次生效，无任何本37题硬编码数值。**

## 变更（恰好两个生产文件）

| 文件 | 变更 |
|---|---|
| `scripts/run_full_task_evaluation.py` | B1：verify() 由“每次 attempt 全量重哈希2-3次”改为**批首一次全量 + 批内增量（stat 锁定，只重哈希新/变文件）+ 批末一次全量**；resume 的 cached-slot 全量重验证改为确定性抽样（每第5个job+最后一个job，约20%+2）；批末全量在 build_result 之前收口 |
| `app/services/scene_harness.py` | B2：invoke_json 判票 material 按（冻结输入内容键 + scope 签名）缓存——同批一次组装、多槽切片复用；两级缓存（批内共享 base material + 每 scope 最终 transport）；经 ContextVar（`judgment_material_cache()`）注入，invoke_json 签名向后兼容（新增可选 `material_cache=` 参数） |

判据、prompt 规则、门禁、评分、身份字段、每次调用的 wire 落盘（`{name}-request.json`/
`prompt.txt`）全部不变；缓存只在一次 output-lock 的批内生效，任何内容或 stat 变化即换键重建。

## 五步链

1. **71pin 校验复制**：`derive_actor.py` — 校验 `frozen-actor-v61.json` 全部 71 个 evaluator pin
   无漂移后，按 v81 code-only 白名单复制 761 个文件到 `actor-vd-v1/`，仅两个目标文件可写，
   清单落 `base-copy.json`。
2. **实现**：`patch_scene_harness_v1.py`（锚定式外科手术变换，B2）+ Edit 应用 B1。
3. **零回归**（冻结基线 actor 自己的 .venv python 3.13.12，剥离环境，无凭据继承）：
   - regression-atomic：**352/352**（与 v91 先例基线计数一致）
   - regression-certification：**137/137**（同先例）
   - regression-driver（两个改动文件的端到端套件，16个文件）：**250/250**，
     同一选集在冻结 v61 基线上同样 **250/250**（计数一致）
   - verify-dedup（新增单测）：**11/11**
4. **性能基准**（`benchmark_verify.py`，真实历史 work 目录
   `output-minimax-t009-h03-retry-v33/T009/H03/acquisition-attempts/002`，
   10槽/13次attempt/29张截图12MB，只读、prepare_only、零API）：
   - verify 总耗时：1639.4ms → 272.0ms（**6.03x，-83.4%**；37个校验点，全量44.3ms→增量5.1ms）
   - invoke_json material 总耗时：553.1ms → 204.3ms（**2.71x，-63.1%**；命中≈4ms vs 重建≈24-41ms）
   - 合计：2192.5ms → 476.3ms（**4.6x，-78.3%**）——超出 −60~70% 预期
5. **独立审规格**：`SPEC-REVIEW.md`（源级收窄、语义等价、密钥完备性、篡改矩阵、身份链、
   与提案原文的两处有意偏差及理由）；正式发布件 `verify-dedup-review.json` +
   `actor-fingerprint.json`（`finalize_identity.py` 产出，actor 全部文件已冻结 0444）。

## 身份声明（不与旧回执续接）

派生 actor 仅用于**新批次/新运行**。所有历史 work 目录的 `resume-identity.json` 钉住旧
evaluator 指纹（例：历史 `ab624768…` ≠ vd-v1 `0381bdf7…`），未改动的批首冻结输入校验会
立即拒绝任何旧目录的续跑——旧回执在结构上不可续接。本派生不修改、不延期、不重发任何旧
输出/票据/manifest/配额。

## 复现

```bash
python3 derive_actor.py            # 已执行；拒绝覆盖既有 actor
python3 patch_scene_harness_v1.py  # 已执行（锚定必须唯一，重复运行拒绝）
python3 run_verify_dedup_tests.py verify-dedup|regression-atomic|regression-certification|regression-driver
python3 benchmark_verify.py        # 双 actor 子进程探针，写 benchmark-report.json
python3 run_verify_dedup_tests.py report   # finalize_identity.py
```

目录内容：`actor-vd-v1/`（冻结派生）、`base-copy.json`、`*.patch`、`test_verify_dedup.py`、
`benchmark_probe.py`/`benchmark_verify.py`/`benchmark-report.json`、`actor-fingerprint.json`、
`verify-dedup-review.json`、`*-test-result.json`/`*-tests.xml`、`SPEC-REVIEW.md`。
