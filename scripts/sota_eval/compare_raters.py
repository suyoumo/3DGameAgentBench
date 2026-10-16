#!/usr/bin/env python3
"""Inter-rater comparison: main pipeline judge vs independent re-reviewers.

    compare_raters.py      → reports/rater-agreement.md + rater_agreement.json

Raters: "main" = OUTPUT_DATA/sota_eval/reviews/<KEY>.json as judged (verifier overrides NOT
applied, so every rater is a single judge), plus every folder under independent/<ID>/reviews.
Only complete reviews and letters graded by both raters are compared; INVALID/LOW_EFFORT runs
are excluded as in aggregate.py.  R and G items share ids across raters and are compared item
by item; A items are rater-specific, so only their scores enter the fine score.
"""
import itertools
import json
import os
import statistics
from pathlib import Path

import aggregate as ag
from runtime import report_path

DESKTOP_MD = report_path("rater-agreement.md", "SOTA_EVAL_RATER_REPORT")


def load_rater(folder):
    out = {}
    for path in sorted(folder.glob("*.json")):
        if path.name.endswith(".verify.json"):
            continue
        review = ag.load_json(path, None)
        if review and review.get("candidates") and (review.get("complete") or folder.name == "reviews"):
            out[path.stem] = review
    return out


def cand_scores(cand):
    cum, _ = ag.score(cand.get("should_have", []))
    atomic, _ = ag.score(cand.get("atomic", []))
    general, _ = ag.score(cand.get("general", []))
    return {"cum": cum, "fine": ag.fine_score(cum, atomic, general)}


def verdicts(cand, kind):
    return {i.get("id"): i.get("verdict") for i in cand.get(kind, []) if i.get("verdict")}


def main():
    blind = ag.load_json(ag.OUT / "_private" / "blind_map.json", {})
    audit = ag.load_json(ag.OUT / "run_audit.json", {}).get("runs", {})
    raters = {"main": load_rater(ag.OUT / "reviews")}
    for d in sorted((ag.OUT / "independent").glob("*/reviews")):
        raters[d.parent.name] = load_rater(d)
    names = list(raters)

    def counted(key, letter):
        m = blind.get(key, {}).get(letter)
        return m, audit.get(f"{key}|{m}", {}).get("status") not in ("INVALID", "LOW_EFFORT")

    tasks = {}
    for key in sorted(set().union(*[set(r) for r in raters.values()])):
        have = [n for n in names if key in raters[n]]
        if len(have) < 2:
            continue
        row = {"raters": have, "sota": {}, "rec": {}, "models": {}}
        per_rater = {}
        for n in have:
            per_rater[n] = {m: cand_scores(cand) for letter, cand in raters[n][key]["candidates"].items()
                            for m, ok in [counted(key, letter)] if ok and m}
        # One metric per task for every rater: fine only if all raters graded all three layers.
        metric = "fine" if all(per and all(v["fine"] is not None for v in per.values()) for per in per_rater.values()) else "cum"
        row["metric"] = metric
        for n in have:
            per = per_rater[n]
            vals = {m: (v[metric] if v[metric] is not None else v["cum"]) for m, v in per.items() if v["cum"] is not None}
            strong = [vals[m] for m in ag.STRONG if m in vals]
            sota = max(strong) if strong else None
            spread = max(vals.values()) - min(vals.values()) if len(vals) >= 2 else None
            row["sota"][n] = sota
            row["rec"][n] = ag.recommend(sota, spread, len(vals)).split("（")[0] + ("·区分度" if "区分度大" in ag.recommend(sota, spread, len(vals)) else "")
            row["models"][n] = {m: round(v, 3) for m, v in vals.items()}
        sotas = [s for s in row["sota"].values() if s is not None]
        row["consensus_sota"] = round(statistics.median(sotas), 3) if sotas else None
        row["max_gap"] = round(max(sotas) - min(sotas), 3) if len(sotas) >= 2 else None
        tasks[key] = row

    pair_stats = {}
    for a, b in itertools.combinations(names, 2):
        same = total = pass_same = 0
        for key in set(raters[a]) & set(raters[b]):
            ca, cb = raters[a][key]["candidates"], raters[b][key]["candidates"]
            for letter in set(ca) & set(cb):
                if not counted(key, letter)[1]:
                    continue
                for kind in ("should_have", "general"):
                    va, vb = verdicts(ca[letter], kind), verdicts(cb[letter], kind)
                    for item in set(va) & set(vb):
                        total += 1
                        same += va[item] == vb[item]
                        pass_same += (va[item] == "PASS") == (vb[item] == "PASS")
        if total:
            pair_stats[f"{a}~{b}"] = {"items": total, "exact": round(same / total, 3), "pass_vs_not": round(pass_same / total, 3)}

    (ag.OUT / "rater_agreement.json").write_text(json.dumps({"pairs": pair_stats, "tasks": tasks}, ensure_ascii=False, indent=1))
    both = [t for t in tasks.values() if t["max_gap"] is not None]
    rec_agree = sum(len(set(t["rec"].values())) == 1 for t in tasks.values())
    lines = ["# 独立复评一致性（主流水线初审 vs 独立复评员）", "",
             f"- 评审方：{', '.join(f'{n}（{len(raters[n])} 题）' for n in names)}；至少两方都评完的题：{len(tasks)}。",
             "- 主流水线取**复核前**的原始初审，与独立复评员同为单评审；✗/◐ 候选不参与比较。每题统一口径：参与各方都评了三层时按细粒度分比较，否则一律按 R 分（口径列注明）。",
             "- **共识 SOTA** = 各方 SOTA 的中位数；**分歧** = 各方 SOTA 最大差。", "",
             "## 条目级一致率（R 项 + G 项，同 id 逐条比较）", "", "| 两方 | 可比条目 | 判定完全一致 | PASS/非PASS 一致 |", "|---|---:|---:|---:|"]
    for p, s in pair_stats.items():
        lines.append(f"| {p} | {s['items']} | {s['exact']:.1%} | {s['pass_vs_not']:.1%} |")
    if both:
        lines += ["", f"- 各方 SOTA 平均分歧 {statistics.mean(t['max_gap'] for t in both):.3f}；分歧 >0.10 的题 {sum(t['max_gap'] > 0.10 for t in both)} 道；收录建议完全一致的题 {rec_agree}/{len(tasks)}。"]
    lines += ["", "## 逐题（按分歧从大到小）", "", "| 题 | " + " | ".join(f"{n} SOTA/建议" for n in names) + " | 口径 | 共识 SOTA | 分歧 |", "|---|" + "---|" * len(names) + "---|---:|---:|"]
    for key, t in sorted(tasks.items(), key=lambda kv: -(kv[1]["max_gap"] or 0)):
        cells = [f"{ag.fmt(t['sota'].get(n))} {t['rec'].get(n, '·')}" if n in t["raters"] else "·" for n in names]
        lines.append(f"| {key} | " + " | ".join(cells) + f" | {'细粒度' if t['metric'] == 'fine' else 'R'} | {ag.fmt(t['consensus_sota'])} | {ag.fmt(t['max_gap'])} |")
    DESKTOP_MD.parent.mkdir(parents=True, exist_ok=True)
    tmp = DESKTOP_MD.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, DESKTOP_MD)
    print(f"{len(tasks)} tasks compared -> {DESKTOP_MD}")


if __name__ == "__main__":
    main()
