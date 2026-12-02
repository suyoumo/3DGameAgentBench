# 历史评分与失败复核资料（已归档至 Git 历史）

本目录原先保存的 PR #73 两份大规模历史评估 dump（`golden20-taxonomy-2026-10-09/` 与 `golden20-taxonomy-failures-2026-10-10/`，共 456 个文件 / ~391k 行 JSON / ~17 MB）已于 2026-12-02 移出活跃工作树以降低仓库体量与 AI Agent 检索噪音。

如需查阅或复现上述历史资料，可直接从 Git 历史检出清理前提交（`7372ddf8`）：

```bash
git checkout 7372ddf8 -- results/golden20-taxonomy-2026-10-09 results/golden20-taxonomy-failures-2026-10-10
```

> 新的评估运行输出请写入工作树外目录（或已忽略的 `/results/*/`），不要直接提交大体积 JSON dump 进入主仓。
