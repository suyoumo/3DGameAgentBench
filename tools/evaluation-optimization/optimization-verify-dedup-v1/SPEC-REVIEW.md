# SPEC-REVIEW — optimization-verify-dedup-v1 独立规格审（第五步）

审对象：`actor-vd-v1/` 相对冻结基线 `actor-evidence-v61` 的**恰好两个**生产文件变更
（`scripts/run_full_task_evaluation.py`、`app/services/scene_harness.py`），对应 v3 审核
B1+B2 提案。本审以“证明只删确定性重复、不弱任何门禁”为标准，逐节给出证据与结论。
裁决：**PASS_FOR_MAIN_ACCEPTANCE**（两处对提案字面的有意偏差见 §6，均给出理由与测试证据）。

## 1. 源级收窄 — 通过

- `base-copy.json` 记录 761 个白名单文件的基线 sha；finalize 时 71 个 evaluator pin 复核
  无漂移；本审独立重读全部 759 个未改动文件，与基线**逐字节一致**（mismatch=[]）。
- `scripts/run_full_task_evaluation.py` diff 恰好 6 个 hunk：两个 import 扩展（只增名字）、
  verify 状态机替换（同错误消息同序）、抽样集合定义、cached-slot 重验证的 if 包裹、
  任务段 `with judgment_material_cache():` 包裹 + 批末全量。无其他语句增删。
- `app/services/scene_harness.py` diff：模块级缓存助手块（ContextVar + 键函数 + 有界
  FIFO）、invoke_json 增加 keyword-only `material_cache=None` 形参、装配段整体包进
  `else:`（纯缩进）、base 缓存 get/put、`judgment_scope` 键改浅拷贝传递、transport
  （notes/encoded/stripped/image_args）捕获与存取。装配段逐行比对：除上述锚点外
  逐字节相同（缩进除外）。
- actor 全部文件已 0444；`actor-fingerprint.json` 记录 evaluator 指纹
  `0381bdf7…`（基线 `77717bed…`，仅 scene_harness.py 在 EVALUATOR_FILES 内移动指纹；
  驱动脚本不在其中，由 partial-capture 的逐运行 `driver_sha256` 与本派生清单钉住）。

## 2. B1 语义审 — 通过（等价收窄，不弱于批末收口）

**保留**：批首（原 :752 位置）仍是**全量**——evaluator 指纹重算比对、protected 全量重哈希、
screenshots/acquisition/source/game 全树 `files()` 内容比对、plugin 代码与外部输入比对 +
`validate_atomic_plugin_capture`；错误消息与检查顺序逐字不变。批末新增一次同等全量，
位于 `gather` 成功之后、`build_result` 之前——任何篡改在结果发布前使整批失败。

**收窄**：批内各校验点（槽入口/attempt 前/attempt 后）改为增量：evaluator 66 文件按
(size, mtime_ns) stat 钉住（stat 变才重哈希指纹；缓存指纹与 frozen pin 的比对每次都做，
故 frozen 侧篡改仍即时可检）；protected 小集合仍逐次全量重哈希；三大树按 stat 清单比对，
仅新增/变更文件重哈希并与冻结 sha 比对，清单增删即报原错误。plugin 深验证只随全量跑。

**残余风险与兜底**：同尺寸+同 mtime 的定向重写对增量不可见，但被批末全量拒绝（单测
`test_batch_end_full_check_rejects_a_stat_preserving_rewrite` 用 `os.utime` 复位 mtime 实证）。
原 44 例篡改矩阵（`test_full_task_local_checks.py`，4校验点×9篡改）不改一字全部通过。

**resume 抽样**：cached 完成槽的全量重验证（retained_judgment+validate_single+比对，
原 :798-803）改为确定性样本：job 序数 `%5==0` 或末位（≈20%+2，任意批大小通用）；
身份/预算/别名/judge 配置检查仍逐槽执行。抽样槽篡改仍拒（单测实证 0001-r1），
非抽样槽跳过的是“重复推导已提交判票”而非任何新授权；v3 提案原文即此设计并建议留哨兵。

## 3. B2 语义审 — 通过（纯函数缓存，键完备）

**键完备性**（`judgment_material_input_key` + `judgment_scope_signature`）：
invoke_json material 装配读的全部磁盘输入为 request/plan/runtime/interventions/discovery
（逐文件 sha256）、source 树与 screenshots 树（(path,size,mtime_ns) stat 指纹）、
`request["entry"]`、harness_id（image_limit/模型解析），加 scope 精确签名（atomic：
scenario+atom/case；check：**保序**三元组——排序会合并不同顺序的 material，已用单测排除；
scenarios：ids 元组）。内容或 stat 任一变化即换键重建（单测：runtime 内容改、source 同
内容重写 mtime 改，均触发重建）。

**确定性**：装配管线全部为纯函数（compact_request_material/compact_source_inventory/
scope_*/project_*/label_judgment_events/remove_source_display_labels/compact_judgment_
material 逐一审计：均返回新 dict，不改入参嵌套）；无时间/随机量进入 material。

**共享 base 不被污染**：atomic/check 路径先 deepcopy 再改；scenarios 路径的
`judgment_scope` 键改为浅拷贝传递（`{**material, ...}`，最终 dict 内容与原逐字节相同）；
装配后对 `material` 的唯一原地写（`material.update(image_material)`）作用于切片后新 dict。

**传输字节等价**：缓存条目 = notes（装配期追加的全部 prompt 注记）+ 全量 encoded +
剥离版 encoded + image_args。命中路径复刻原预算分支（`len(prompt)+len(encoded)>950000`
才用剥离版），重试 prompt 变长翻转预算分支时行为一致。单测与真实历史目录均断言
命中 prompt/与无缓存重建**逐字节相等**。`name=="judgment"` 批处理分支、data_only/
data_images 调用一律不走缓存（原路径原样）。每次调用的 `-request.json`/`prompt.txt`
仍逐次落盘（wire 不变）。缓存 96 条 FIFO 上界，批结束随 ContextVar 释放。

**失败路径等价**：键含全部输入 → 缓存命中当且仅当输入未变 → 原路径会抛的输入形状
校验（atomic_scope/check_scope 形状、截图缺失、预算超限）在首次装配时已执行过且
输入未变，命中时不会遗漏新错误。

## 4. 零回归与基准 — 通过

352/352 atomic、137/137 certification、250/250 driver（基线同选集 250/250）、11/11 新增。
基准（真实历史 work 目录，只读）：verify 37 点 1639.4→272.0ms（6.03x，-83.4%；
全量 44.3ms vs 增量 5.1ms）；material 13 次调用 553.1→204.3ms（2.71x，-63.1%；
命中≈4ms）；合计 -78.3%，超出 −60~70% 预期（该目录截图 12MB 偏重，目录越重去重比越高；
增量/全量单次比 5.1/44.3≈8.7x 是结构性的）。

## 5. 身份链与边界 — 通过

resume-identity 字段与内容不变；evaluator 指纹按设计变化且换绑可检；旧回执不可续接
（历史 pin ≠ vd-v1 指纹，批首即拒，已实证）；零 API/零凭据/零浏览器；历史输出目录只读
（基准走 prepare_only，在任何写之前返回）；冻结本体未动（71 pin + 759 文件复核）。

## 6. 与提案字面的两处有意偏差（记录在案）

1. **批内校验点未删除，改为增量**。提案字面为“首+写后+末”，实现保留原四类校验点
   （槽入口/attempt 前/后）但全部走增量（≈5ms）。理由：(a) 冻结的 44 例校验点篡改矩阵
   是行为规格，删除两点将使 27 例失败——违背零回归硬约束；(b) v3 风险节要求“保留抽样
   哨兵”，增量校验即哨兵的超集；(c) 全量重哈希频次恰为首+末，CPU 目标不受影响。
2. **抽样确定性而非随机**。用序数取模+首末代替随机 10-20%：可复现、可审计、任意批大小
   通用（无本37题数值）。

## 7. 结论

B1+B2 删除的仅为确定性重复计算（同输入同输出的重哈希/重装配/重序列化），判票语义、
门禁强度（批末全量收口）、wire 逐次落盘、身份链均不变；实测判票本地 CPU −78.3%。
**PASS_FOR_MAIN_ACCEPTANCE**，等待 MAIN 安排独立复审后换绑新批次使用。
