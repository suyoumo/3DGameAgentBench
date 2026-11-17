# optimization-actor-merge-v1 — P5-A Actor合成产品化

四个互斥不包含的离线已验证派生 actor 合并为单一生产 actor
`actor-merged-v1/`（基座：冻结 `actor-evidence-v61`，71 pin 校验后复制）。
**全程零 API、零凭据、零浏览器、零 launch；冻结基座与四个源 actor 只读。**

## 合成内容（5 补丁 / 4 文件）

| 文件 | 补丁来源 | 合成语义 |
|---|---|---|
| `scripts/run_full_task_evaluation.py` | actor-vd-v1（B1） | verify 批首全量+批内增量+批末全量；resume 缓存槽确定性抽样 |
| `app/services/scene_harness.py` | actor-vd-v1（B2）+ actor-bc-v1 | 判票 material 两级缓存 **+** BUILD_PROMPT 六条合同 v2（两种叠加顺序字节收敛，`patch-application.json` 预检） |
| `app/services/scene_payload.py` | actor-pe-v1 | 逐 atom `mandatory_evidence_kinds` 判票清单 |
| `app/services/atomic_scene.py` | actor-cascade-v1 | 级联门禁：L1 代码包不得 PASS 行为类 atom（升级语义） |

单源三文件与各自源 actor **逐字节相等**；scene_harness 为唯一双补丁文件。

## 五步链

1. **派生**：`derive_actor.py` — 71 pin 校验 + 461 文件 code-only allowlist
   复制（无 `.pyc`，P3-5 约定），4 目标文件可写，`base-copy.json`。
2. **叠加**：`apply_patches.py` — 收敛预检（vd/bc 两序叠加一致）+ 单源
   等值预检 + `patch -p1` 正式应用 + 独立重组合复核；净 diff 落
   `merged-*.patch`；记录 `patch-application.json`。
3. **翻转证明**：`adapt_flip_suites.py` 生成 `flip/` 适配套件（锚点式
   精确替换，全量枚举于 `flip-adaptations.json`；行为测试零改动）——
   **vd 11/11 + pe 29/29 + bc 27/27 + cascade 11/11 全过**。
4. **零回归**：regression-atomic **352/352**、regression-certification
   **137/137**（含承载双补丁的 `test_scene_harness.py`）。
5. **身份**：`finalize_identity.py` — 指纹/复核/冻结 0444，发布
   `actor-fingerprint.json` 与 `actor-merge-review.json`；独立审规格
   `independent-review-spec.json` 交 MAIN 安排 carson。

## 身份声明（不与任何旧回执续接）

合成 evaluator 指纹 `fa59bb678f1e183f7857bf42e8ae752e88d88a865e2a81640885d0818fef18a6`
（基座 `77717bed…`；源 vd/pe/bc/cascade 各指纹记录于 `merged_from`）。
仅用于**新批次/新运行**；历史 work 目录的 resume 指纹钉与 bc build/review
回执（BUILD_PROMPT sha 已再次变化）在结构上均不可续接。本目录不修改、
不延期、不重发任何旧输出/票据/manifest/配额；`launchable=false`。

## 复现（冻结 actor 自带 venv，只读使用）

```bash
PY=../actor-evidence-v61/.venv/bin/python
$PY -B derive_actor.py            # 步骤1（publish-once）
$PY -B apply_patches.py           # 步骤2（publish-once）
$PY -B adapt_flip_suites.py       # 步骤3a：生成 flip/（publish-once）
$PY -B run_offline_tests.py flip-vd|flip-pe|flip-bc|flip-cascade
$PY -B run_offline_tests.py regression-atomic        # 352/352
$PY -B run_offline_tests.py regression-certification # 137/137
$PY -B run_offline_tests.py report   # finalize：指纹+审阅发布+全只读
```

## 文件

- `design.md` — 设计与适配日志（含翻转套件适配策略、已知取舍）
- `derive_actor.py` / `base-copy.json` — 派生基座
- `apply_patches.py` / `patch-application.json` / `merged-*.patch` — 五补丁叠加与证明
- `adapt_flip_suites.py` / `flip-adaptations.json` / `flip/` — 适配翻转套件
- `run_offline_tests.py` — 分组离线 runner
- `finalize_identity.py` / `actor-fingerprint.json` / `actor-merge-review.json` — 身份与审阅发布
- `independent-review-spec.json` — carson 独立审规格（交 MAIN）
- `actor-merged-v1/` — 合成 actor（461 文件全部只读 0444）

## actor-merged-v2（P6-5 折叠，第九轮审核 ACC-1 修复，2026-11-17）

`apply_p6_fold.py` 把 `optimization-p6-fixes-v1/p6-5-prompt-video-audio.patch` 折叠进生产
actor（v1→v2，单文件 scene_payload.py，publish-once）：

- 变更面校验：v1→v2 恰好一个文件变化；独立合成（scratch 打补丁）与 v2 字节一致 →
  P6-5 的 10 项边界测试传递适用于 v2；
- smoke：v2 快照加载，混合合同 mandatory 不含 video/audio、其余类保持、
  video_pass_requirement 块在场；
- 指纹从 v2 内部重算（evaluator_fingerprint_sha256 变化——scene_payload 是 evaluator
  代码哈希的一部分），全文件冻结只读；
- 指纹文档：`actor-merged-v2-fingerprint.json`（schema merged-production-actor/v2，
  含 folded_from 派生链与验证记录）。

**新批次一律用 v2**：batch-orchestrator step_02 已切换（v2 缺失而 v1 在时
`actor_v2_fold_missing` 失败，绝不静默回退 v1——v1 带 P6-5 缺陷）。身份声明同 v1：仅新
批次新运行，绝不续接任何旧回执。
