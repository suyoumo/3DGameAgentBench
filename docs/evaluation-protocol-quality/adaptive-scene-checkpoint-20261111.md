# 完整 adaptive 场景 checkpoint：第一阶段（2026-11-11）

已在现有 `SceneCheckpointStore` 上增加完整 adaptive 场景的保存、验证和复用。没有新增调度框架，也没有放开部分采证判分。原 U002 失败隔离审查中的第二、三阶段仍未实现。

`scene_checkpoint.py` 的改动集中在四处：

- 场景身份增加 actor 模型、端点哈希、实际参数及相关执行/凭据验证代码的绑定。
- 有 adaptive 场景的新 capture run 使用 CoW 复制原始 `request.json`，核对精确字节，保证 actor 仍收到原合同及原 parent-request 哈希。
- 完整 scene receipt 除原生输入、截图、视频外，纳入原 request 和该场景完整的 `acquisition/<scene>` 文件树，包括 policy、decision、模型请求、原始响应、输入图片及 invocation。提交、重载和 assembly 都使用原有完整场景验证；assembly 额外要求 actor 文件集合与所选 receipt 完全一致。
- 已开始 adaptive acquisition、但没有完成 receipt 的场景禁止自动重跑。即使 actor 文件树丢失，残留 runtime 中的 acquisition 记录也会阻止重新领取 allowance。没有原 checkpoint identity 的旧 actor 记录不被导入。

`run_artifact_validation.py` 仅扩展现有非 plugin checkpoint 启用条件，使 fixed/source/adaptive 组合都可进入该路径。完成的 actor 场景在恢复时不再调用模型；未启动的剩余场景仍按原计划执行。plugin 的排除约束、独立 run 时钟、原子 completion marker、完整计划 assembly、全局截图精确匹配和完整 capture receipt 要求均保留。

未完成 adaptive 场景的活浏览器不会恢复。即便已经消费了 actor 调用，也不能通过新 run 自动获得新预算。完整 runtime 若缺少原子完成凭据，也不能据此补签 receipt。取消或失败仍退出当前采证循环；本阶段没有实现独立场景失败隔离。

验证命令：

```sh
PYTHONDONTWRITEBYTECODE=1 \
/Users/yuanhang.xiao/.codex/worktrees/eval-branch-review/3DGameAgentBench/.venv/bin/python -B \
  -m pytest -q -p no:cacheprovider \
  tests/test_scene_adaptive_checkpoint.py \
  tests/test_artifact_adaptive_checkpoint.py \
  tests/test_scene_checkpoint.py \
  tests/test_scene_adaptive.py \
  tests/test_scene_source_acquisition.py \
  tests/test_artifact_scene_resume.py \
  tests/test_artifact_source_acquisition.py \
  tests/test_artifact_actor_binding.py \
  tests/test_artifact_validation.py
```

结果：**294 passed，84.96 秒**。仅有既有 pytest 插件弃用提示。

新回归验证了两个独立进程恢复后原 actor 场景零新增调用、原 receipt 和 run 文件字节不变、原始 request 与 actor 合同绑定、全部完成凭据在新进程中无需浏览器即可 assembly，以及实际 artifact driver 恢复时不重复 build/review/actor 调用。篡改覆盖 parent/run request、policy、decision、actor 请求/响应/图片、原始 invocation 文件、端点/参数、额外文件、缺失文件与符号链接。

测试使用本地合成游戏及进程内假 provider。没有执行旧 U002 游戏，没有改旧包或预算，没有线上调用；当前正在运行的冻结实验包也未改动。
