# HardBench37 选择性视频录制策略 v1（optimization-video-policy-v1）

日期：2026-11-16。裁决：用户 2026-11-16 17:00 —— v3 审核 B3「record_video
默认全关」**被否决**（审计回放价值 > 墙钟节省），改为选择性策略：

- **基准三模型 `gpt6astra` / `opus5.5` / `opus5`（饱和判定基准）→ 默认开**
  （它们的整段视频是饱和判定基准的审计回放通道，全语料最高审计价值）；
- **其余模型 → 默认关**（可 CLI/profile 显式覆盖）；关闭只省 capture 墙钟与
  磁盘，**判票必需模态（state/event/image/source）不受影响**，评分零影响
  （契约证实：`actor-evidence-v61/app/services/scene_harness.py:861` ——
  raw video 永不进 build/review/judge）。

策略全文与证据锚点见 `POLICY.md`。

## 交付物清单

| 文件 | 内容 |
|---|---|
| `video_policy.py` | 策略配置模块（纯 stdlib，零 API 零凭据）：模型名→默认 record_video 映射；覆盖优先级 CLI > profile 声明 > 默认；基准模型关视频需 `--allow-benchmark-video-off` 显式确认并记 `audit_downgrade`；decision record（schema `hardbench37-video-policy/v1`，含裁决/契约/语料/审核四锚点）；独立 CLI |
| `launcher_integration.py` | P0-A 基线 launcher 集成 patch：`install(launch_template)` 使 profiles 支持 `record_video` 字段（顶层 + `policy.record_video`，矛盾即拒）、模型名从冻结 manifest `tasks[].model` 权威解析、与冻结 policy 字节矛盾即拒、`--check` 摘要与 main-acceptance 落盘决策、采集边界强制（ON 断言 / OFF 三面一致改写、回执永不谎报）；`run_cli()` 提供带 `--record-video/--no-record-video/--allow-benchmark-video-off` 的入口 |
| `profiles/t092-v97-example-with-record-video.json` | 注解版示例 profile：真实 T092 v94/v97 冻结材料批 + `record_video` 字段示范（被评模型 opus5.5 → 基准 → 开） |
| `POLICY.md` | 策略说明文档：三基准模型视频=审计回放通道的理由、关视频不影响评分的契约/语料证据、集成契约、已知边界、CLI 用法 |
| `test_video_policy.py` | 离线套件 28 项：映射正确性（含钉到 saturated-atom-scope.json required_models）+ CLI 覆盖 + 基准保护 + launcher 集成（字段校验/矛盾拒绝/模型权威/摘要与 acceptance 落盘/采集边界 ON-OFF）+ 冻结证据只读锚定 |
| `README.md` | 本文件 |

## 快速使用

```bash
PY=python3   # 或 ../preparation-minimax-t092-c10-1-v97-poincare/.venv/bin/python

# 1) 策略解析（manifest 作者 / 运维）
$PY video_policy.py --model opus5.5                  # → true（基准，审计回放通道）
$PY video_policy.py --model glm-4.7                  # → false（非基准默认关）
$PY video_policy.py --model glm-4.7 --record-video   # → true（CLI 覆盖，audit_upgrade）
$PY video_policy.py --model opus5 --no-record-video  # → 拒绝 exit 2（基准保护）
$PY video_policy.py --model opus5 --no-record-video --allow-benchmark-video-off
                                                      # → false（audit_downgrade）

# 2) launcher 集成（P0-A launch_template 原文件零改动）
$PY launcher_integration.py --profile profiles/t092-v97-example-with-record-video.json --check
#    原生采纳三行 diff 见 POLICY.md 第三节

# 3) 全套测试
$PY -m pytest test_video_policy.py -q                # 28 passed
```

## 集成方式与先例

按 `optimization-adaptive-throttle-v1/launcher_integration.py` 的先例，本交付
**不改动 P0-A 已交付文件的任何字节**（`launch_template.py` 的
`launcher_template_sha256` 已被 acceptance 记录钉扎，原地修改会使既有
acceptance 模板全部过期）。策略以 `install()` 运行时安装进入 launcher：
`load_profile` / `check_summary` / `expected_acceptance` / `guarded_runner`
四个挂载点与 P0-A 组件正交，卸载即完全还原（测试覆盖 install/uninstall
往返）。采集边界强制复用 launcher 自身的 `patch.object(driver, ...)` 机制
（`guarded_runner` 组件 5/7 同层），不改冻结 actor 的任何磁盘字节。

## 已知边界（如实申报，进 check 摘要）

1. 冻结 `run_artifact_validation.py:845` reuse_capture 只复用
   record_video=True 回执 → 本 driver 世代的 OFF 采集不可被 capture-reuse。
2. 冻结 `run_artifact_validation.py:915` 写入 request.json 的
   record_video:true 字面值不改写（capture-reuse 全字典等式的一部分）；
   每候选权威真相是 capture-completed.json 回执（已如实改写）。

## 自验结果（2026-11-16）

- `test_video_policy.py`：**28 passed**（system python3 与 T092 v97 冻结 venv
  双解释器一致通过，~0.1s）。
- P0-A 套件共存验证：`optimization-launcher-baseline-v1` 目录字节零改动
  （mtime 不变），其离线套件在冻结 venv 下 **18 passed** 不回归。
- 零 API、零凭据、零网络；全部历史工件只读。
