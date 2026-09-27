#!/usr/bin/env python3
"""Unblind reviews, apply verifier overrides and run-validity flags, classify
tasks by difficulty and discrimination, and write the Desktop progress report.

    aggregate.py            # writes OUTPUT_DATA/sota_eval/summary.json + Desktop md

Scores per candidate (verifier verdicts override judge verdicts):
  cum    = (PASS + 0.5·PARTIAL) / (R items − UNVERIFIABLE)     — final should-have set
  strict = PASS / (R items − UNVERIFIABLE)
  last   = same as cum over the last round's own points
  resid  = number of should-not-have items still present
Runs marked INVALID or LOW_EFFORT by audit_runs.py are shown but excluded from SOTA, spread and means.
SOTA = best valid cum among gpt6/opus5.  Target band for a benchmark task: 0.60–0.75.
Spread (区分度) = max − min valid cum over all candidates of the task.
"""
import json
import os
from datetime import datetime
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "OUTPUT_DATA" / "sota_eval"
DESKTOP_MD = Path.home() / "Desktop" / "长程游戏评测_review进度.md"
STRONG = ["gpt6", "opus5"]
ORDER = ["gpt6", "opus5", "kimik3", "gpt5.6", "deepseek-v4-pro", "qwen3.8max非0902", "deepseek-v4-flash-vision"]
VAL = {"PASS": 1.0, "PARTIAL": 0.5, "FAIL": 0.0}
BANDS = ["太简单(≥0.85)", "偏易(0.75–0.85)", "目标区间(0.60–0.75)", "偏难(0.45–0.60)", "过难/疑似题目问题(<0.45)"]
RECS = ["保留（难度达标）", "保留（区分度大）", "先复核题目/评分点（SOTA 过低）", "数据不足（无有效 gpt6/opus5）", "建议剔除（对 SOTA 偏易且区分度小）"]


def band(s):
    if s is None:
        return "无有效 SOTA 结果"
    for limit, name in zip((0.85, 0.75, 0.60, 0.45), BANDS):
        if s >= limit:
            return name
    return BANDS[-1]


def big_spread(spread, n):
    return spread is not None and ((n >= 3 and spread >= 0.30) or (n == 2 and spread >= 0.40))


def recommend(sota, spread, n_valid):
    if sota is None:
        return RECS[3]
    if sota < 0.45:
        return RECS[2]
    if sota < 0.75:
        return RECS[0]
    return RECS[1] if big_spread(spread, n_valid) else RECS[4]


FINE_WEIGHTS = {"cum": 0.5, "atomic": 0.3, "general": 0.2}


def fine_score(cum, atomic, general):
    """Fine-grained score: rubric R items 50%, prompt-derived atomic items 30%, generic
    engineering checklist 20%; renormalised over the parts present.  None without A/G."""
    parts = {"cum": cum, "atomic": atomic, "general": general}
    if atomic is None and general is None:
        return None
    have = {k: v for k, v in parts.items() if v is not None}
    return round(sum(FINE_WEIGHTS[k] * v for k, v in have.items()) / sum(FINE_WEIGHTS[k] for k in have), 3)


def score(items):
    vals = [VAL[i["verdict"]] for i in items if i.get("verdict") in VAL]
    if not vals:
        return None, None
    return round(sum(vals) / len(vals), 3), round(sum(v == 1.0 for v in vals) / len(vals), 3)


def apply_overrides(review, verify):
    changed = 0
    for c in (verify or {}).get("checks", []):
        cand = review.get("candidates", {}).get(c.get("candidate"))
        if not cand or c.get("agree", True):
            continue
        kind = c.get("kind") if c.get("kind") in ("should_have", "last_round", "should_not_have", "atomic", "general") else "should_have"
        for item in cand.get(kind, []):
            if item.get("id") == c.get("id"):
                if kind == "should_not_have":
                    item["residual"] = c.get("final") == "residual"
                else:
                    item["verdict"] = c.get("final", item.get("verdict"))
                item["verified"] = True
                changed += 1
    return changed


def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return default


def load_reviews(audit):
    blind = load_json(OUT / "_private" / "blind_map.json", {})
    rows = {}
    for path in sorted((OUT / "reviews").glob("*.json")):
        if path.name.endswith(".verify.json"):
            continue
        key = path.stem
        review = load_json(path, None)
        if not review or not review.get("candidates"):
            continue
        verify = load_json(path.with_name(f"{key}.verify.json"), None)
        if verify is None and not review.get("complete"):
            continue  # judge still working on this task; listed under 评审中
        overrides = apply_overrides(review, verify)
        models = {}
        for letter, cand in review["candidates"].items():
            model = blind.get(key, {}).get(letter, f"?{letter}")
            run = audit.get(f"{key}|{model}", {})
            cum, strict = score(cand.get("should_have", []))
            last, _ = score(cand.get("last_round", []))
            atomic, _ = score(cand.get("atomic", []))
            general, _ = score(cand.get("general", []))
            models[model] = {"letter": letter, "cum": cum, "strict": strict, "last": last,
                             "atomic": atomic, "general": general, "fine": fine_score(cum, atomic, general),
                             "resid": sum(bool(i.get("residual")) for i in cand.get("should_not_have", [])),
                             "boot": cand.get("boot"), "summary": cand.get("summary", ""),
                             "fails": [i["id"] for i in cand.get("should_have", []) if i.get("verdict") == "FAIL"],
                             "uncovered": cand.get("uncovered_defects", []),
                             "invalid": "；".join(run.get("invalid", [])) or None,
                             "low_effort": run.get("flags", [""])[0] if run.get("status") == "LOW_EFFORT" else None,
                             "suspect": run.get("flags", []) if run.get("status") == "SUSPECT" else []}
        valid = {m: v for m, v in models.items() if v["cum"] is not None and not v["invalid"] and not v["low_effort"]}
        # Decide on the fine-grained score once every counted candidate has it; else rubric only.
        metric = "fine" if valid and all(v["fine"] is not None for v in valid.values()) else "cum"
        for v in models.values():
            v["score"] = v[metric] if v[metric] is not None else v["cum"]
        strong = [valid[m]["score"] for m in STRONG if m in valid]
        sota = max(strong) if strong else None
        spread = round(max(v["score"] for v in valid.values()) - min(v["score"] for v in valid.values()), 3) if len(valid) >= 2 else None
        low = min(valid.values(), key=lambda v: v["score"]) if len(valid) >= 2 else None
        rq = review.get("rubric_quality", {})
        rows[key] = {"models": models, "verified": verify is not None, "overrides": overrides, "metric": metric,
                     "verify_skipped": bool(verify and verify.get("skipped")),
                     "sota": sota, "band": band(sota), "spread": spread, "n_valid": len(valid),
                     "spread_from_crash": bool(low and low["boot"] == "broken"),
                     "recommend": recommend(sota, spread, len(valid)),
                     "assessment": review.get("task_assessment", ""),
                     "weak_points": rq.get("weak_points", []), "new_points": rq.get("suggested_new_points", []),
                     "verify_notes": (verify or {}).get("notes", "")}
    for key, row in rows.items():
        row.update(tier_for(key, row))
    return rows


TIERS = ["A 保留·难度达标", "B 保留·区分度大", "C 保留·SOTA 有实质缺陷", "D 候补·有缺陷较轻", "剔除·SOTA 基本完美", "待挖掘"]


def tier_for(key, row):
    """Tier a task using the mined weaknesses of its strongest candidates (weakness/<KEY>.json):
    medium/high weaknesses become extra rubric points for every candidate; the adjusted SOTA is
    the strongest candidate's fine score with those points added.  Score-only tiers (A/B) win."""
    rec = row["recommend"]
    base = {"tier": None, "adj_sota": None, "n_high": 0, "n_medium": 0, "top_weak": []}
    if rec.startswith("保留（难度达标"):
        base["tier"] = TIERS[0]
    elif rec.startswith("保留（区分度"):
        base["tier"] = TIERS[1]
    weak = load_json(OUT / "weakness" / f"{key}.json", None)
    if not weak:
        base["tier"] = base["tier"] or (TIERS[5] if row["sota"] is not None else None)
        return base
    review = load_json(OUT / "reviews" / f"{key}.json", {})
    new_points = weak.get("new_points", [])
    strong = weak.get("strong", [])
    by_letter = {v["letter"]: v for v in row["models"].values()}
    adj = []
    for letter in strong:
        cand = review.get("candidates", {}).get(letter, {})
        vals = [VAL[i["verdict"]] for i in cand.get("should_have", []) if i.get("verdict") in VAL]
        vals += [0.0 if letter in (n.get("would_fail") or []) else 1.0 for n in new_points]
        if vals and letter in by_letter:
            v = by_letter[letter]
            adj.append(fine_score(sum(vals) / len(vals), v.get("atomic"), v.get("general")) or sum(vals) / len(vals))
    sev = [w for w in weak.get("weaknesses", []) if w.get("candidate") in strong[:1]]
    base.update(adj_sota=round(max(adj), 3) if adj else None,
                n_high=sum(w.get("severity") == "high" for w in sev),
                n_medium=sum(w.get("severity") == "medium" for w in sev),
                headroom=weak.get("headroom"),
                top_weak=[f"[{w.get('severity')}] {w.get('desc', '')[:70]}" for w in sorted(sev, key=lambda w: w.get("severity") != "high")[:3]])
    if base["tier"]:
        return base
    # Severity, not the diluted adjusted score, decides: a few extra points barely move a 40-item
    # rubric even when they capture game-breaking defects.
    if base["n_high"] >= 1 or base["n_medium"] >= 2:
        base["tier"] = TIERS[2]
    elif base["n_medium"] >= 1 or base.get("headroom") in ("high", "medium"):
        base["tier"] = TIERS[3]
    else:
        base["tier"] = TIERS[4] if row["sota"] is not None else None
    return base


def fmt(v):
    return "—" if v is None else f"{v:.2f}"


def smoke_section():
    path = OUT / "smoke.jsonl"
    if not path.exists():
        return []
    stats = {}
    for line in path.read_text().splitlines():
        r = json.loads(line)
        s = stats.setdefault(r["model"], {"n": 0, "fatal": 0, "err": 0, "blank": 0, "frozen": 0})
        s["n"] += 1
        s["fatal"] += bool(r.get("fatal")) or (r.get("http") or 200) >= 400
        s["err"] += any("pointer lock" not in e for e in r.get("page_errors", []))
        s["blank"] += bool(r.get("blank"))
        s["frozen"] += not r.get("fatal") and r.get("start_diff", 1) < 0.5 and r.get("motion_diff", 1) < 0.5 and not r.get("state_changed")
    out = ["", "## 逐轮冒烟（确定性脚本，所有轮次）", "",
           "加载→3.5s 截图→Enter/Space/点击/按 W→再截图两次。有 JS 异常 = 页面抛未捕获异常（已排除无头浏览器指针锁定的误报）；冻结 = 输入后画面与状态都不变（部分游戏需要特定按键开始，冻结只作线索）。", "",
           "| 模型 | 已测轮次 | 加载失败 | 有 JS 异常 | 白屏 | 冻结 |", "|---|---:|---:|---:|---:|---:|"]
    for m in ORDER:
        if m in stats:
            s = stats[m]
            out.append(f"| {m} | {s['n']} | {s['fatal']} | {s['err']} | {s['blank']} | {s['frozen']} |")
    return out


BATCH_NOTES = {
    "gpt6|1-30题": "**退化运行，不计分**：每轮中位约 44s、末轮代码中位约 12KB、日志里每轮流式思考片段中位仅 5（几乎不推理）；27 题产物为骨架级（✗），T002/T003/T006 跑得久些但推理同样被关低（◐）。",
    "gpt6|91-100题": "**推理强度疑似被设低，不计分（◐）**：每轮思考片段中位 63（gpt6 正常运行 2000+）、每轮约 6 分钟、末轮代码约 52KB；代码量只有同题 opus5 的 0.19、deepseek/qwen 的 0.39。",
    "gpt5.6|1-74题": "**推理强度疑似被设低，不计分（◐）**：每轮思考片段中位 44（同模型 126-187 批次 2273）、每轮约 5 分钟、代码约 54KB（126-187 批次约 30 分钟、100KB）；126-187 批次中用旧版适配器(11.17)跑的 T126–T130 同样如此。",
    "opus5|67-90": "每轮中位约 30 分钟，低于 opus5 其他批次（33–70 分钟），代码仍在 138KB 水平；标 ⚠ 仅作提示。",
}


def validity_section(audit_doc):
    runs = audit_doc.get("runs", {})
    if not runs:
        return []
    out = ["", "## 数据有效性标注（哪些模型的哪些结果可能有问题）", "",
           "由 `audit_runs.py` 对每题×每模型检查：运行时长、代码体积、末轮是否与上一轮相同、导出缺文件、失败重试、混合构建、冒烟异常。"
           "**INVALID** = 运行/导出坏了，不计分（表中 ✗）；**LOW_EFFORT** = 日志显示推理强度被设得极低，产物不代表该模型正常水平，分数照列但不计入 SOTA/区分度/均值（表中 ◐）；**SUSPECT** = 照常计分，但需结合原因阅读（表中 ⚠）。完整清单见 `OUTPUT_DATA/sota_eval/run_audit.md`。", "",
           "| 模型 | 有产物的题 | OK | SUSPECT | LOW_EFFORT | INVALID |", "|---|---:|---:|---:|---:|---:|"]
    for m in ORDER:
        rs = [r for k, r in runs.items() if k.endswith("|" + m)]
        if rs:
            out.append(f"| {m} | {len(rs)} | {sum(r['status'] == 'OK' for r in rs)} | {sum(r['status'] == 'SUSPECT' for r in rs)} | {sum(r['status'] == 'LOW_EFFORT' for r in rs)} | {sum(r['status'] == 'INVALID' for r in rs)} |")
    out += ["", "**批次级结论**（同一模型不同批次的运行投入差异很大，比较时请注意）：", ""]
    for b in audit_doc.get("low_batches", []):
        out.append(f"- `{b}`：{BATCH_NOTES.get(b, '该批次每轮用时明显低于该模型其他批次')}")
    out += ["- `gpt6|35-50题`（实际为 T038–T050）：**推理强度疑似被设低，不计分（◐）**。证据三条互相印证：① 走 `codex-acp 1.10.0` 通道，日志里每轮流式思考片段中位 67，而同一模型同一通道的「用户提交39-53题」是 2720、gpt5.6 的 ACP 批次是 2273；② 末轮代码中位 52KB，只有同题 opus5 的 0.25、deepseek-v4-pro 的 0.38、qwen 的 0.53（gpt6 正常批次分别是 0.8、1.1–1.2、1.3–1.5）；③ T043–T046、T049 每轮只跑 1–7 分钟。产物本身可运行、逐轮正常增长，但不代表 gpt6 的正常水平。（T036/T037 在该文件夹也有一份同样低推理的副本，评测用的是「31-37题」里正常配置的版本。）",
            "- `gpt6|101-144题`：codex 日志头明确记录了推理档位——**T101–T130 为 medium、T143–T144 为 low（◐，只作参考）**，T131–T142 为 high（照常计分）；gpt6「51-80题」日志为 xhigh。medium 批次末轮代码中位 87KB，只有同题 opus5 的 0.31、deepseek 的 0.79（xhigh 批次为 0.78、1.24）。",
            "- **原则**：◐ 低推理/降档运行的分数只作参考，**不用于判断区分度**，也不计入 SOTA 与模型均值；区分度只在正常配置的候选之间计算。",
            "- kimik3：约 20 题的末轮代码与上一轮完全相同——运行日志显示这些轮次其实改写了 `rounds/cpN/index.html`，但导出只收了根目录 `index.html`，真实末轮产物丢失；不计分（✗）。另有若干题 kimik3 在中途轮次同样丢轮（末轮正常的照常计分，标 ⚠）。",
            "- 缺结果：opus5 用户题 U002、U006–U008、U011–U019 只有 prompt 与素材、无产物；gpt6 U048/U051/U053 无任何检查点，U050 只到第 9/12 轮。",
            "- gpt6 T101–T130：导出把 three.js 等共享素材放在 `ws/assets`，评审与冒烟均按原样挂载后评测，不属于缺陷。", "",
            "**其他 INVALID 明细**（不含 gpt6 1-30 退化与 kimik3 丢轮）：", ""]
    for k, r in sorted(runs.items()):
        reason = "；".join(r["invalid"])
        if r["status"] == "INVALID" and "退化运行" not in reason and "完全相同" not in reason and "无任何轮次" not in reason:
            out.append(f"- {k.replace('|', ' / ')}：{reason[:200]}")
    return out


def main():
    index = json.loads((OUT / "artifact_index.json").read_text())["tasks"]
    audit_doc = load_json(OUT / "run_audit.json", {})
    rows = load_reviews(audit_doc.get("runs", {}))
    (OUT / "summary.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    total, reviewed, verified = len(index), len(rows), sum(r["verified"] for r in rows.values())
    count = lambda f: sum(1 for r in rows.values() if f(r))
    lines = ["# 长程游戏数据集：末轮评审进度、难度与区分度", "",
             f"- 题目总数：{total}（187 题集 + 用户提交 2–53 题）；已出结果 {reviewed} 题（其中完成对抗复核 {verified} 题），其余在评审中或排队。",
             "- 评分口径：匿名子 agent 实机游玩 + 代码检视，按供题文档末轮全集（R 项）判 PASS/PARTIAL/FAIL；复核 agent 专门尝试推翻关键判定，复核改判覆盖初审。",
             "- 分数 = (PASS + 0.5×PARTIAL) / 可判条目数。**细粒度分** = 0.5×原评分点(R) + 0.3×prompt 原子需求(A) + 0.2×通用工程质量检查(G)；一题所有计分候选都有细粒度层时按细粒度分判难度/区分度，否则按 R 分（旧结果待补评细粒度层）。**SOTA** = 有效的 gpt6、opus5 中较高分；目标区间 0.60–0.75。",
             "- **◐ 低推理/降档运行只作参考**：不参与 SOTA、区分度和模型均值（gpt6 1-30/35-50/91-100、T101–T130、T143–T144；gpt5.6 1-74 与 T126–T130）。",
             "- 复核列：✓ = 已对抗复核；免 = 结论远离所有阈值、按门槛免复核（前 68 题复核从未改变过收录结论，SOTA 最大变动 0.029）。",
             "- **区分度** = 该题所有正常配置候选的最高分 − 最低分；≥0.30（≥3 个有效候选）或 ≥0.40（仅 2 个）视为区分度大，即便 SOTA 偏高也建议保留。标 † 表示最低分来自打不开/崩溃的产物。",
             "- 生成脚本：`threejs-arena/scripts/sota_eval/`（分支 `eval/sota-difficulty-review`）；明细 `OUTPUT_DATA/sota_eval/summary.json`、`reviews/*.json`、`run_audit.md`。", "",
             "## 收录建议汇总", "", "| 建议 | 题数 |", "|---|---:|"]
    for rec in RECS:
        lines.append(f"| {rec} | {count(lambda r, rec=rec: r['recommend'] == rec)} |")
    lines.append(f"| 尚未评审 | {total - reviewed} |")
    lines += ["", "## SOTA 难度分布", "", "| 区间 | 题数 |", "|---|---:|"]
    for b in BANDS + ["无有效 SOTA 结果"]:
        lines.append(f"| {b} | {count(lambda r, b=b: r['band'] == b)} |")
    lines += ["", "## 各模型均值（已评题，仅有效结果）", "", "| 模型 | 题数 | 末轮全集均分(R) | 严格分(仅PASS) | 末轮当轮均分 | 细粒度均分(有A/G的题) | 平均残留 | 另有 ✗/◐ 不计 |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for m in ORDER:
        vs = [r["models"][m] for r in rows.values() if m in r["models"] and r["models"][m]["cum"] is not None
              and not r["models"][m]["invalid"] and not r["models"][m]["low_effort"]]
        n_inv = sum(1 for r in rows.values() if m in r["models"] and (r["models"][m]["invalid"] or r["models"][m]["low_effort"]))
        if vs or n_inv:
            avg = lambda f: sum(v[f] for v in vs if v[f] is not None) / max(1, sum(v[f] is not None for v in vs))
            fines = [v["fine"] for v in vs if v["fine"] is not None]
            fine_s = f"{sum(fines) / len(fines):.3f}（{len(fines)}题）" if fines else "—"
            lines.append(f"| {m} | {len(vs)} | {avg('cum'):.3f} | {avg('strict'):.3f} | {avg('last'):.3f} | {fine_s} | {avg('resid'):.2f} | {n_inv} |")
    lines += validity_section(audit_doc)
    lines += smoke_section()
    lines += ["", "## 分档保留集（按 SOTA 模型实际缺陷分档）", "",
              "原评分点偏粗会让 SOTA 虚高，所以再按「SOTA 模型实际做得不好的地方」分档：分析 agent 从评审证据中挖出最强候选的实质缺陷（高/中/低严重度，均有证据），"
              "并把中高严重度缺陷写成可直接加入评分标准的新评分点（调整后 SOTA = 加入这些点后最强候选的分数，仅作参考：几条新点在几十条的评分表里会被稀释）。"
              "A/B 档按分数；**C 档 = 最强候选有 ≥1 条高严重度或 ≥2 条中严重度实质缺陷**（原评分点多数没覆盖，加点后可恢复难度）；"
              "D 档 = 仅 1 条中等缺陷或分析员判断仍有提升空间（候补）；其余为剔除。**保留集 = A+B+C（D 为候补）**。", "",
              "| 档位 | 题数 |", "|---|---:|"]
    for t in TIERS:
        lines.append(f"| {t} | {count(lambda r, t=t: r.get('tier') == t)} |")
    for t in TIERS[:4]:
        ks = sorted(k for k, r in rows.items() if r.get("tier") == t)
        if not ks:
            continue
        lines += ["", f"### {t}（{len(ks)} 题）", "", "| 题 | 标题 | SOTA | 调整后 SOTA | 区分度 | 高/中缺陷 | 主要缺陷（最强候选） |", "|---|---|---:|---:|---:|---|---|"]
        for k in ks:
            r = rows[k]
            lines.append(f"| {k} | {index.get(k, {}).get('slug', '')} | {fmt(r['sota'])} | {fmt(r.get('adj_sota'))} | {fmt(r['spread'])} | "
                         f"{r.get('n_high', 0)}/{r.get('n_medium', 0)} | {'；'.join(r.get('top_weak', []))[:220].replace('|', '/')} |")
    lines += ["", "## 逐题结果（按档位、再按 SOTA 分排序）", "",
              "格子 = 细粒度分（R 原评分点分），尚无细粒度层的旧结果显示为 末轮全集分/末轮当轮分；· = 无该模型产物；(x)✗ = 无效运行不计分；(x)◐ = 推理被设低不计分；⚠ = 可疑（原因见下方逐题备注）。", "",
              "| 题 | 标题 | gpt6 | opus5 | kimik3 | gpt5.6 | 其他 | SOTA | 区分度 | 档位 | 建议(仅按分数) | 复核 | 说明 |",
              "|---|---|---:|---:|---:|---:|---|---:|---:|---|---|---|---|"]

    def cell(ms, m):
        if m not in ms:
            return "·"
        v = ms[m]
        if v["invalid"]:
            return f"({fmt(v['cum'])})✗"
        if v["low_effort"]:
            return f"({fmt(v['cum'])})◐"
        body = f"{fmt(v['fine'])}（R{fmt(v['cum'])}）" if v["fine"] is not None else f"{fmt(v['cum'])}/{fmt(v['last'])}"
        return body + ("⚠" if v["suspect"] else "")

    for key, r in sorted(rows.items(), key=lambda kv: (TIERS.index(kv[1]["tier"]) if kv[1].get("tier") in TIERS else 9, kv[1]["sota"] or 0)):
        ms = r["models"]
        others = ", ".join(f"{m}:{cell(ms, m)}" for m in ms if m not in ORDER[:4])
        spread = fmt(r["spread"]) + ("†" if r["spread_from_crash"] else "") if r["spread"] is not None else "—"
        lines.append(f"| {key} | {index.get(key, {}).get('slug', '')} | {cell(ms, 'gpt6')} | {cell(ms, 'opus5')} | {cell(ms, 'kimik3')} | {cell(ms, 'gpt5.6')} | {others} | "
                     f"{fmt(r['sota'])} | {spread} | {r.get('tier') or '—'} | {r['recommend']} | {'免' if r['verify_skipped'] else '✓' if r['verified'] else '…'} | {r['assessment'][:110].replace('|', '/')} |")
    lines += ["", "## 逐题数据备注（✗ / ⚠ 原因）", ""]
    for key, r in sorted(rows.items()):
        notes = [f"{m}：✗ {v['invalid'][:140]}" for m, v in r["models"].items() if v["invalid"]]
        notes += [f"{m}：◐ {v['low_effort'][:100]}" for m, v in r["models"].items() if v["low_effort"] and not v["invalid"]]
        notes += [f"{m}：⚠ {'；'.join(v['suspect'])[:180]}" for m, v in r["models"].items() if v["suspect"] and not v["invalid"]]
        if notes:
            lines.append(f"- **{key}** " + " ｜ ".join(notes).replace("|", "/"))
    lines += ["", "## 评分点质量问题与建议新增（节选，每题最多 3+3 条）", ""]
    for key, r in sorted(rows.items()):
        if not (r["weak_points"] or r["new_points"]):
            continue
        lines.append(f"### {key} {index.get(key, {}).get('slug', '')}")
        for w in r["weak_points"][:3]:
            lines.append(f"- 弱点 {w.get('id', '')}：{w.get('issue', '')}")
        for n in r["new_points"][:3]:
            lines.append(f"- 建议新增：**{n.get('name', '')}** — {n.get('criterion', '')}")
        lines.append("")
    in_progress = [k for k in sorted(index) if k not in rows and (OUT / "reviews" / f"{k}.json").exists()]
    pending = [k for k in sorted(index) if k not in rows and k not in in_progress]
    lines += ["## 评审中（部分结果，未计入统计）", "", ", ".join(in_progress) or "（无）", "",
              "## 尚未开始", "", ", ".join(pending) if pending else "（无）", ""]
    lines[2:2] = record_progress(rows, index)
    tmp = DESKTOP_MD.with_suffix(".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, DESKTOP_MD)
    print(f"reviewed {reviewed}/{total}, verified {verified} -> {DESKTOP_MD}")


def mirror_backup():
    """Keep ~/Desktop/长程游戏评测_备份_最新 in step with the run: copy review files that changed
    plus the small state files, so an interruption loses at most the task in flight."""
    import shutil
    dst = Path.home() / "Desktop" / "长程游戏评测_备份_最新"
    for src in (list((OUT / "reviews").glob("*.json")) + list((OUT / "weakness").glob("*.json"))
                + [OUT / "_private" / "blind_map.json"]):
        target = dst / src.relative_to(OUT)
        if not target.exists() or target.stat().st_mtime < src.stat().st_mtime:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
    for name in ("summary.json", "progress_log.jsonl", "remaining_keys.json", "partial_reviews.json", "pipeline_backlog.json",
                 "run_audit.json", "run_audit.md", "invalid_runs.json", "queue.json"):
        if (OUT / name).exists():
            shutil.copy2(OUT / name, dst / name)


def pipeline_backlog(audit):
    """What the main pipeline still owes, recomputed from files so any agent can resume it:
    finished tasks whose counted candidates lack the fine layer, and fine tasks in the fixed
    ~1/6 leniency-audit sample whose verify was gate-skipped before the audit existed."""
    import hashlib
    blind = load_json(OUT / "_private" / "blind_map.json", {})
    fine_todo, audit_todo = [], []
    for vpath in sorted((OUT / "reviews").glob("*.verify.json")):
        key = vpath.name.split(".")[0]
        review, verify = load_json(OUT / "reviews" / f"{key}.json", {}), load_json(vpath, {})
        dropped = set(load_json(OUT / "stage" / key / "candidates.json", {}).get("dropped_letters", []))
        counted = [L for L in review.get("candidates", {}) if L not in dropped
                   and audit.get(f"{key}|{blind.get(key, {}).get(L)}", {}).get("status") not in ("INVALID", "LOW_EFFORT")]
        if any(not review["candidates"][L].get("atomic") or not review["candidates"][L].get("general") for L in counted):
            fine_todo.append(key)
        elif (verify.get("skipped") and not verify.get("fine_checked")
              and int(hashlib.sha256(key.encode()).hexdigest(), 16) % 6 == 0):
            audit_todo.append(key)
    summary = load_json(OUT / "summary.json", {})
    weakness_todo = []
    for key, row in sorted(summary.items()):
        if key in fine_todo or (OUT / "weakness" / f"{key}.json").exists():
            continue
        strong = sorted(((v.get("score") or 0, v["letter"]) for m, v in row.get("models", {}).items()
                         if m in STRONG and not v.get("invalid") and not v.get("low_effort") and v.get("score") is not None), reverse=True)
        if strong and row.get("verified"):
            weakness_todo.append({"key": key, "strong": [L for _, L in strong]})
    backlog = {"updated": datetime.now().strftime("%Y-%m-%d %H:%M"), "fine_supplement": fine_todo, "audit_verify": audit_todo,
               "weakness_mining": weakness_todo}
    (OUT / "pipeline_backlog.json").write_text(json.dumps(backlog, ensure_ascii=False, indent=1))
    return backlog


def record_progress(rows, index):
    """Called after every verified task: append newly finished tasks to progress_log.jsonl,
    refresh the resume files, and return a status block for the top of the report."""
    log_path = OUT / "progress_log.jsonl"
    logged = {json.loads(l)["key"] for l in log_path.read_text().splitlines()} if log_path.exists() else set()
    fresh = []
    for key, r in rows.items():
        vpath = OUT / "reviews" / f"{key}.verify.json"
        if r["verified"] and key not in logged and vpath.exists():
            fresh.append({"key": key, "verified_at": datetime.fromtimestamp(vpath.stat().st_mtime).strftime("%m-%d %H:%M"),
                          "sota": r["sota"], "spread": r["spread"], "recommend": r["recommend"]})
    with log_path.open("a") as f:
        for e in sorted(fresh, key=lambda e: e["verified_at"]):
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    log = list({e["key"]: e for e in map(json.loads, log_path.read_text().splitlines())}.values())
    queue = load_json(OUT / "queue.json", sorted(index))
    remaining = [k for k in queue if not (OUT / "reviews" / f"{k}.verify.json").exists()]
    partial = [k for k in remaining if (OUT / "reviews" / f"{k}.json").exists()]
    (OUT / "remaining_keys.json").write_text(json.dumps(partial + [k for k in remaining if k not in partial]))
    (OUT / "partial_reviews.json").write_text(json.dumps(partial, ensure_ascii=False))
    backlog = pipeline_backlog(load_json(OUT / "run_audit.json", {}).get("runs", {}))
    mirror_backup()
    recent = log[-10:][::-1]
    return ["", "## 运行状态（每审完一题自动更新）", "",
            f"- 更新时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}；已完成复核 {len(log)} 题，剩余 {len(remaining)} 题（其中有部分结果 {len(partial)} 题：{', '.join(partial) or '无'}）。",
            "- 最近完成：" + ("；".join(f"{e['verified_at']} {e['key']}（SOTA {fmt(e['sota'])}，{e['recommend'].split('（')[0]}）" for e in recent) or "无"),
            f"- 主流水线待办：细粒度补评 {len(backlog['fine_supplement'])} 题、抽检复核 {len(backlog['audit_verify'])} 题、SOTA 缺陷挖掘 {len(backlog['weakness_mining'])} 题（`OUTPUT_DATA/sota_eval/pipeline_backlog.json`；接力方法见桌面 `长程游戏评测_主流水线接力.md`）。",
            "- 完整完成记录：`OUTPUT_DATA/sota_eval/progress_log.jsonl`；续跑队列：`OUTPUT_DATA/sota_eval/remaining_keys.json`（中断后按恢复说明用它重启即可）。", ""]


if __name__ == "__main__":
    main()
