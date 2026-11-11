# 每轮、末轮与跨轮的三套父项计分

更新：2026-11-11。共享算术位于 `app/services/score_statistics.py`；评分来源的可信性仍由各入口校验，不由算术函数认证。以下实际给分口径按用户本次要求更新，历史冻结实验不回写。

## 计分单位与公式

计分单位是冻结原表中的父评分点。子项负责形成父项结论，不因子项拆得更多而增加父项权重。默认权重为 1，显式权重沿用原表；不能把隐藏项百分比与公开项百分比直接平均。

每轮独立产生 `public`、`hidden`、`combined`：

| 字段 | 分母 |
|---|---|
| public | 本轮所有适用公开父项权重之和 |
| hidden | 本轮所有适用隐藏父项权重之和 |
| combined | 本轮公开与隐藏父项权重之和 |

令 W 为原父项总权重，P 为可靠 PASS 权重。**所有兄弟处理完整、UNKNOWN 均来自有效判分时，实际给分为 `P/W`：FAIL 和 UNKNOWN 均不给分。** 原始判词与原因保留，UNKNOWN 不增加已确认 FAIL 数，不通过第三票多数表决消除分歧。父项仍按 AND 聚合：任一有效子项未通过，父项不给分；兄弟继续评完。

`score_available=true` 表示可以按这套给分规则输出 `score`，`grading_policy=pass_only_unknown_zero` 标识版本。`score_exact` 仍表示证据结论是否没有未知，不能把“给分确定”误称为“已证实游戏失败”。令 U 为 UNKNOWN 权重，证据上下界仍为 `P/W` 和 `(P+U)/W`，仅用于解释未知的潜在影响，不再因有效 UNKNOWN 强制隐去实际给分。`measured_score` 只是诊断，不能按每个模型事后的未知集合缩分母。

已知系统不支持的点在进场前跳过，不需要付费取得两张 UNKNOWN；没有 judge 回答、未拆分、未选择、未判完，以及已确认 judge 误判的隔离项，也不能借此规则补成模型零分。原父项和权重继续保留，受这些未决项影响的范围仍不给完整单分数。若按可测子集比较，须事先冻结所有模型共用的集合和权重，另记版本；本次未自动删除任何原评分点。

`score_exact` 取决于逻辑上是否存在未决父项以及处理是否完整，不用浮点上下界相等判断。若某父项有可靠 FAIL，它的上下界可以已经是 0；其他兄弟未处理时仍不发布完整单分数。所有兄弟已形成有效结论，或真实不支持能力已按冻结规格处置后，才报告处理完成。零调用能力处置不冒充真实判断次数。

父项来源按冻结 `rubric_track`、完整 `parent_tracks` 或历史详细表的 `origin=original|hidden` 读取，不猜测 H 前缀。无来源标记的旧公开表保留默认 public。

## 每轮、末轮与跨轮

- `round_scores` 或轨迹 `rounds[].score_tracks`：每轮三套分数和上下界。
- `final_scores`：明确声明的 `final_checkpoint` 那一轮的三套分数。
- `trajectory_scores`：分别对每种轨道的适用轮次等权平均，保持现有跨轮口径。
- 空 hidden 为 N/A，不是 0 或 1；跨轮 hidden 均值只跳过确定不适用的轮次。
- 缺轮是缺口，不能通过只平均已有结果来忽略。缺末轮声明时，不从已有结果的最大轮号推断末轮。

当前隐藏表创作协议只在末轮适用；早轮 hidden 显示 N/A。共享统计器也能处理带明确来源的其他历史混合表，每轮仍保留三种视图。统计器不擅自扩大隐藏题的适用范围。

## 默认 practical 准出中的分离双轨

原来的单规格输入仍可使用。分离 public 和 hidden 的输入形式为：

```json
{
  "task": "T001",
  "final_checkpoint": 2,
  "scope": {"kind": "task"},
  "artifacts": {
    "checkpoints": [
      {
        "checkpoint": 1,
        "tracks": {
          "public": {
            "specification": {"path": "cp1-public.json", "sha256": "<file-sha256>"},
            "candidate": {"...": "原有完整候选归档引用"}
          }
        }
      },
      {
        "checkpoint": 2,
        "tracks": {
          "public": {
            "specification": {"path": "cp2-public.json", "sha256": "<file-sha256>"},
            "candidate": {"...": "原有完整候选归档引用"}
          },
          "hidden": {
            "specification": {"path": "cp2-hidden.json", "sha256": "<file-sha256>"},
            "candidate": {"...": "对应同一游戏产物的完整候选归档引用"}
          }
        }
      }
    ]
  }
}
```

此片段仅展示外层组织，candidate 仍使用现有完整归档格式。文件 SHA256 与 JSON canonical hash 是不同身份，不得混用。

读取器复用现有 provider 原始响应、证据、重复判断和来源链校验；额外核对两轨同轮候选模型与源码一致，hidden 的 `public_specification_hashes` 对应提供的 public 规格 canonical hash。父项和原子不得跨轨重复，同一 provider 响应也不得重复计数。

| 情况 | 处理 |
|---|---|
| 已知隐藏表有未评父项 | 保留它们的原权重与 UNKNOWN |
| 末轮没有提供隐藏表 | `MISSING_TABLE`，隐藏及合并总权重未知，不假装 N/A |
| 确实没有隐藏父项 | 读取 `hidden.empty_authoring` 引用的冻结空表，核验其任务、空表内容、哈希和 public 绑定后为 N/A |
| 已提供的 task_scope 与空表矛盾 | 撤销该轮完整统计，`candidate_score_valid=false`；不能用空表删去已声明的隐藏父项 |
| public 只评局部，hidden 未选 | 保留 hidden 分母，局部 scope 可用不等于整题完成 |
| 缺少可选质量材料 | 列出质量意见，不额外阻止可信判分 |

冻结空表是已有 hidden authoring 的产物，不要求新增逐项认证材料。显式 `strict_certification` 仍沿用原有单规格输入，本次没有扩大其认证语义。

## 实际档案与适用边界

新共享代码对四个旧系列回放了 35 轮：

| 系列 | 末轮 | public 区间 | hidden 区间 | combined 区间 |
|---|---:|---|---|---|
| T003 merged | 9 | [0, 1] | [0, 1] | [0, 1] |
| T016 merged | 6 | [0, 1] | [0, 1] | [0, 1] |
| T108 merged | 10 | [0, 6/7] | [0, 1] | [0, 0.96] |
| T108 merged-single | 10 | [0, 6/7] | [0, 2/3] | [0, 0.72] |

T108 merged-single 末轮为 7 个公开父项各权重 1、6 个隐藏父项各权重 3，总权重 25。公开 1 项 FAIL，隐藏 2 项 FAIL，其余 UNKNOWN，所以合并上界为 `(6 + 4×3)/25 = 0.72`。

另一个 T003 原正式片段只有 cp1 原 8 父项中的 1 项 PASS，整轮区间为 `[0.125, 1]`；缺声明末轮 cp9，`final_scores=null`。

这些是旧标签的数值回放。没有补造旧 provider 链、完成字段或当前协议身份；所有回放正式单分数为空，明确 `legacy_unverified`。它证明数值口径和范围处理符合预期，不证明旧标签正确或新系统已整题自动准出。

复现入口为 `python -m scripts.replay_archived_score_tracks --manifest ... --output ...`。清单、完整报告与原文件哈希保存在本地证据根的 `scoring-followup/shared-code-replay/`，便携指标摘要见 [accuracy-results.json](accuracy-results.json)。

## 验证范围

回归覆盖父项权重、UNKNOWN 原分母、空表/缺表、缺轮/末轮、兄弟未完成、原父表子集及权重篡改、双轨来源不一致和重复响应、轨迹恢复时的规格或源码变化。浏览器轨迹报告同时展示三轨，并区分精确分数、区间、未完成和 N/A。

独立复核额外发现并修复两类问题：已有 case 计数显示缺评而完成标记仍为真；合法空 hidden 与已有非空范围清单冲突却抬高分数。前者保留可靠父 FAIL 的零分区间但撤销完整分数，后者撤销冲突轮的完整统计。没有引入新的必填质量材料。

该计分阶段根 `tests/` 回归为 **2,881 passed、31 subtests passed、2 条现有依赖弃用警告**，耗时 172.65 秒；不包括所有独立子项目。方法文档在桌面与手机 Chromium 视口通过交互、链接、图片和布局检查。测试与历史回放说明工程规则正确性，不能作为 judge 总体准确率认证。

后续普通场景入口已接入独立两判，见 [普通入口实验](native-scene-repeats.md) 和 [最新实测](input-and-timing.md)。该入口仍发布诊断结果，重复一致不自动授予正式排名资格；本计分回放本身没有验证全自动拆分、取证与整题准出。
