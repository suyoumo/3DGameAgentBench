# 历史评分与失败复核资料

本目录保留 PR #73 的两份历史评估结果，供后续审计、对照实验和失败原因分析使用。

## 目录

- `golden20-taxonomy-2026-10-09/`：512 个父 rubric 的完整评估汇总，以及发布父项、原子、provenance 和原始结果。
- `golden20-taxonomy-failures-2026-10-10/`：79 个失败 batch 的原始 JSON、failure manifest、canonical request、512 条父 rubric 清单和 batch/context 分析。

## 使用边界

- 这些资料是历史证据，不是当前游戏分数、准确率或新的模型排名。
- 当前评分方法以 `main` 的 scene/atomic 严格评分为主，`checkpoint_judge` 是独立的可选方式。
- 结果中的 4 条一批互相阻塞用于说明历史问题；当前实现已通过父项独立冻结和定向修订改变该行为。
- 默认复核仍为 `strict`。`advisory` 只提供显式可选的非阻断复核，并保留真实语义发现，不伪造 clean approval。
- 不将历史 batch 的模型输出、review 判断或通过率直接当作当前模型或游戏的结论。
- 原始凭据、session、API key、服务器绝对路径和 transport 私密元数据未包含在这些资料中。

## 可复核的问题

- 同一输入下，单父项与多父项 batch 的结构成功率、引用成功率、语义拒绝率、发布率、时延和重试次数是否有显著差异。
- 只读提供同轮兄弟 rubric 作为关系上下文，是否能改善跨父项语义一致性而不扩大目标分母。
- 历史 semantic rejection 中哪些属于真实标准问题，哪些属于需要修订 prompt 或 schema 的问题。

复核时请固定模型、prompt、schema、历史输入、超时、重试和输出校验，避免把 batch size 与上下文长度、模型或运行环境变化混为一谈。
