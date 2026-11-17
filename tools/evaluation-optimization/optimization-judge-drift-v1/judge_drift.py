#!/usr/bin/env python3
"""judge_drift — P7 judge 漂移检测的离线基线与比对（零 API / 零凭据 / 零网络）。

设计（P7 最小可行版，手册 5.2）：

  锚点 = 历史 975 双判 pair（同一冻结材料、两个独立 judge 调用 r1/r2）。
  噪声锚 = r1 vs r2 的分歧率本身（历史 4.10%）：同一材料、同一时刻、同一配置下
  两次独立判票的天然摆动幅度。任何「隔期重判」的漂移判定都必须先与这个
  噪声锚比较，否则无法区分真漂移与掷票噪声（手册 5.2：修 host validation
  假阳/假阴前必须先有漂移基线，同一逻辑）。

三个动作：

  build    从 goal-progress.json + slots + invocations 重建 pair 表并落盘基线
           （总体/分 judge/分任务/时间队列 + Wilson 区间 + 锚点表）。
  compare  对新一波（新的 goal-progress.json 或新 ROOT）重建同口径指标，
           逐指标双比例 z 检验 + 锚点翻转率 vs 噪声锚的二项检验，
           actual_model/prompt_sha256 变化记为 confounded（不算漂移证据）。
  self-check  合成数据自检（测试与操作员冒烟共用）。

判定口径（预注册，防 p-hacking）：
  - 指标级：p < 0.05 → WARN，p < 0.01（经 Bonferroni 校正的族错误率）→ DRIFT；
  - 锚点翻转：翻转率 > 噪声锚 且 二项检验 p < 0.05 → WARN/DRIFT 同上；
  - 任一 confounded 层（模型/端点/prompt 变了）只输出 CONFounded 说明，
    不计入 DRIFT —— 配置漂移由 P2-C verify_configs 负责，两件不抢职责。

退出码：0 = 无告警；1 = WARN；2 = DRIFT；3 = 用法/数据错误。

只读输入：goal-progress.json、output-*/…/slots/*.json、invocations/*/process.json。
全部产物只写本目录（--out 指定处）。Python 3.9+，纯标准库。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

SCHEMA_BASELINE = "judge-drift-baseline/v1"
SCHEMA_REPORT = "judge-drift-report/v1"
DECISIVE = ("PASS", "FAIL")
SLOT_RE = re.compile(r"^(?P<stem>.+)-r(?P<round>[12])$")


# ---------------------------------------------------------------- utilities

def read_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def wilson_interval(passes, total, z=1.96):
    """Wilson score interval for a binomial proportion."""
    if total <= 0:
        return (0.0, 1.0)
    p = passes / total
    denom = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denom
    half = (z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def two_proportion_z(p1_pass, n1, p2_pass, n2):
    """Two-sided two-proportion z-test with pooled variance. Returns (z, p)."""
    if n1 <= 0 or n2 <= 0:
        return (0.0, 1.0)
    p1, p2 = p1_pass / n1, p2_pass / n2
    pooled = (p1_pass + p2_pass) / (n1 + n2)
    se = math.sqrt(pooled * (1 - pooled) * (1 / n1 + 1 / n2))
    if se == 0:
        return (0.0, 1.0 if p1 == p2 else 0.0)
    z = (p1 - p2) / se
    p = 2 * (1 - 0.5 * (1 + math.erf(abs(z) / math.sqrt(2))))
    return (z, p)


def binomial_tail_ge(k, n, p):
    """P(X >= k) for X ~ Bin(n, p) (exact, stable for these sizes)."""
    if k <= 0:
        return 1.0
    if n <= 0 or p >= 1.0:
        return 1.0 if k <= n else 0.0
    q = 1.0 - p
    # log-space accumulation
    log_terms = []
    for i in range(k, n + 1):
        log_terms.append((math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
                          + i * math.log(p) + (n - i) * math.log(q)))
    m = max(log_terms)
    return min(1.0, math.exp(m) * sum(math.exp(t - m) for t in log_terms))


def utc_now():
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------ pair rebuild

def slot_round(path):
    m = SLOT_RE.match(Path(path).stem)
    return int(m.group("round")) if m else None


def invocation_index(work_dir):
    """name -> process.json dict (best-effort; missing fields tolerated)."""
    index = {}
    inv_dir = work_dir / "invocations"
    if not inv_dir.is_dir():
        return index
    for proc_path in sorted(inv_dir.glob("*/process.json")):
        try:
            row = read_json(proc_path)
        except (OSError, ValueError):
            continue
        name = row.get("name")
        if isinstance(name, str):
            index[name] = row
    return index


def collect_pairs(parent_records, root):
    """Rebuild the r1/r2 pair table from goal-progress parent_records.

    Returns (pairs, problems): each pair dict carries verdicts, ids, and the
    joined invocation facts (model/actual_model/started_at/prompt_sha256).
    """
    root = Path(root)
    pairs, problems = [], []
    for rec in parent_records:
        if rec.get("status") != "COMPLETED":
            continue
        output = rec.get("output")
        task, parent, attempt = rec.get("task"), rec.get("parent_id"), rec.get("selected_attempt")
        if not (output and task and parent and attempt):
            problems.append({"parent": f"{task}/{parent}", "reason": "incomplete record"})
            continue
        work_dir = Path(output) / task / parent / attempt
        slots_dir = work_dir / "slots"
        if not slots_dir.is_dir():
            problems.append({"parent": f"{task}/{parent}", "reason": "no slots dir",
                             "work_dir": str(work_dir)})
            continue
        inv = invocation_index(work_dir)
        by_key = defaultdict(dict)
        for slot_path in sorted(slots_dir.glob("*.json")):
            rnd = slot_round(slot_path)
            if rnd is None:
                continue
            try:
                slot = read_json(slot_path)
            except (OSError, ValueError) as exc:
                problems.append({"parent": f"{task}/{parent}", "reason": f"bad slot: {exc}"})
                continue
            if not slot.get("judgment_completed"):
                continue
            verdict = slot.get("verdict")
            if verdict not in ("PASS", "FAIL", "UNKNOWN"):
                continue
            key = (slot.get("scenario_id"), slot.get("case_id"), slot.get("atom_id"))
            proc_name = slot.get("process")
            if isinstance(proc_name, str) and proc_name.endswith("-process.json"):
                proc = inv.get(proc_name[:-len("-process.json")])
            else:
                proc = None
            by_key[key]["r%d" % rnd] = {
                "verdict": verdict,
                "model": (proc or {}).get("model"),
                "actual_model": (proc or {}).get("actual_model"),
                "started_at": (proc or {}).get("started_at"),
                "prompt_sha256": (proc or {}).get("prompt_sha256"),
                "endpoint_sha256": (proc or {}).get("endpoint_sha256"),
            }
        for (scenario, case, atom), rounds in sorted(by_key.items(), key=str):
            if "r1" not in rounds or "r2" not in rounds:
                continue
            pairs.append({
                "anchor": "#".join([task, parent, str(scenario), str(case), str(atom)]),
                "task": task, "parent": parent, "judge_of_record": rec.get("judge"),
                "scenario": scenario, "case": case, "atom": atom,
                "r1": rounds["r1"], "r2": rounds["r2"],
            })
    return pairs, problems


# ------------------------------------------------------------- metrics

def pass_counts(votes):
    total = len(votes)
    passed = sum(1 for v in votes if v == "PASS")
    decisive = sum(1 for v in votes if v in DECISIVE)
    decisive_passed = sum(1 for v in votes if v == "PASS")
    return {"votes": total, "pass": passed, "decisive_votes": decisive,
            "decisive_pass": decisive_passed}


def pair_mix_stats(pairs):
    mix = Counter((p["r1"]["verdict"], p["r2"]["verdict"]) for p in pairs)
    n = len(pairs)
    agreeing = sum(c for (a, b), c in mix.items() if a == b)
    both_decisive = sum(c for (a, b), c in mix.items() if a in DECISIVE and b in DECISIVE)
    votes = [p[k]["verdict"] for p in pairs for k in ("r1", "r2")]
    pc = pass_counts(votes)
    return {
        "pairs": n,
        "mix": {f"{a}/{b}": mix.get((a, b), 0) for a in ("PASS", "FAIL", "UNKNOWN")
                for b in ("PASS", "FAIL", "UNKNOWN")},
        "agreeing_pairs": agreeing,
        "agreement_rate": round(agreeing / n, 6) if n else None,
        "disagreeing_pairs": n - agreeing,
        "both_decisive_pairs": both_decisive,
        "vote_pass_rate": round(pc["pass"] / pc["votes"], 6) if pc["votes"] else None,
        "vote_decisive_pass_rate": (round(pc["decisive_pass"] / pc["decisive_votes"], 6)
                                    if pc["decisive_votes"] else None),
        **{"vote_" + k: v for k, v in pc.items()},
    }


def cohort_split(pairs, buckets=3):
    """Split pairs into time cohorts by max(r1,r2 started_at); None times last."""
    def pair_time(p):
        times = [p[k].get("started_at") or "" for k in ("r1", "r2")]
        return max(times)
    timed = sorted((p for p in pairs if pair_time(p)), key=pair_time)
    untagged = [p for p in pairs if not pair_time(p)]
    cohorts = [[] for _ in range(buckets)]
    for i, p in enumerate(timed):
        cohorts[min(i * buckets // len(timed), buckets - 1) if timed else 0].append(p)
    out = []
    for idx, cohort in enumerate(cohorts):
        stats = pair_mix_stats(cohort) if cohort else {"pairs": 0}
        stats["time_range"] = [pair_time(cohort[0]), pair_time(cohort[-1])] if cohort else None
        out.append(stats)
    if untagged:
        out.append({"label": "no_timestamp", **pair_mix_stats(untagged)})
    return out


def group_stats(pairs, key_fn):
    groups = defaultdict(list)
    for p in pairs:
        k = key_fn(p)
        if k:
            groups[k].append(p)
    return {k: pair_mix_stats(v) for k, v in sorted(groups.items(), key=str)}


def build_baseline(goal_progress_path, root, buckets=3):
    gp = read_json(goal_progress_path)
    records = gp.get("parent_records") or []
    pairs, problems = collect_pairs(records, root)
    if not pairs:
        raise ValueError("no pairs collected (wrong goal-progress or slots layout?)")
    temporal = cohort_split(pairs, buckets)
    return {
        "schema": SCHEMA_BASELINE,
        "source_goal_progress": str(goal_progress_path),
        "pair_stats": pair_mix_stats(pairs),
        "by_judge_of_record": group_stats(pairs, lambda p: p["judge_of_record"]),
        "by_actual_model": group_stats(
            pairs, lambda p: p["r1"].get("actual_model") or p["r1"].get("model")),
        "by_task": group_stats(pairs, lambda p: p["task"]),
        "temporal_cohorts": temporal,
        "temporal_empirical_band": {
            "agreement_rate": [s.get("agreement_rate") for s in temporal if s.get("pairs")],
            "vote_pass_rate": [s.get("vote_pass_rate") for s in temporal if s.get("pairs")],
        },
        "noise_anchor": {
            "definition": "r1-vs-r2 disagreement on identical frozen material, same wave",
            "disagreement_rate": (round(1 - pair_mix_stats(pairs)["agreement_rate"], 6)
                                  if pair_mix_stats(pairs)["pairs"] else None),
        },
        "anchor_count": len(pairs),
        "problems": problems,
    }


def anchor_table(baseline_pairs):
    return [{"anchor": p["anchor"], "r1": p["r1"]["verdict"], "r2": p["r2"]["verdict"],
             "prompt_sha256": p["r1"].get("prompt_sha256"),
             "actual_model": p["r1"].get("actual_model") or p["r1"].get("model")}
            for p in baseline_pairs]


# ------------------------------------------------------------- compare

WARN_P, DRIFT_P = 0.05, 0.01


def _verdict_for(p_value, family_size):
    if p_value is None:
        return "OK"
    if p_value < DRIFT_P / max(1, family_size):
        return "DRIFT"
    if p_value < WARN_P / max(1, family_size):
        return "WARN"
    return "OK"


def compare_metric(name, base_pass, base_n, new_pass, new_n, family, rows):
    if not base_n or not new_n:
        rows.append({"metric": name, "status": "INSUFFICIENT_DATA",
                     "baseline": [base_pass, base_n], "new": [new_pass, new_n]})
        return
    _, p = two_proportion_z(base_pass, base_n, new_pass, new_n)
    rows.append({
        "metric": name,
        "baseline_rate": round(base_pass / base_n, 6),
        "new_rate": round(new_pass / new_n, 6),
        "baseline_n": base_n, "new_n": new_n,
        "z_p_value": round(p, 6),
        "status": _verdict_for(p, family),
    })


def compare(baseline, new_gp_path, root, buckets=3):
    new_pairs, problems = collect_pairs(
        (read_json(new_gp_path) or {}).get("parent_records") or [], root)
    new_stats = pair_mix_stats(new_pairs)
    rows = []
    family = 4  # pre-registered family: agreement, vote-pass, decisive-pass, anchors
    # metric 1: pair agreement
    if new_stats["pairs"] and baseline["pair_stats"]["pairs"]:
        _, p = two_proportion_z(
            baseline["pair_stats"]["agreeing_pairs"], baseline["pair_stats"]["pairs"],
            new_stats["agreeing_pairs"], new_stats["pairs"])
        rows.append({"metric": "pair_agreement_rate",
                     "baseline_rate": baseline["pair_stats"]["agreement_rate"],
                     "new_rate": new_stats["agreement_rate"],
                     "baseline_n": baseline["pair_stats"]["pairs"],
                     "new_n": new_stats["pairs"],
                     "z_p_value": round(p, 6), "status": _verdict_for(p, family)})
    # metric 2/3: vote pass rate (all votes; decisive votes)
    compare_metric("vote_pass_rate",
                   baseline["pair_stats"]["vote_pass"], baseline["pair_stats"]["vote_votes"],
                   new_stats["vote_pass"], new_stats["vote_votes"], family, rows)
    compare_metric("vote_decisive_pass_rate",
                   baseline["pair_stats"]["vote_decisive_pass"],
                   baseline["pair_stats"]["vote_decisive_votes"],
                   new_stats["vote_decisive_pass"], new_stats["vote_decisive_votes"],
                   family, rows)
    # metric 4: anchor flips vs noise anchor
    base_by_anchor = {p["anchor"]: p for p in baseline.get("anchors", [])} or \
                     {p["anchor"]: p for p in baseline.get("_anchor_rows", [])}
    flips, confounds = [], []
    if base_by_anchor:
        matched = 0
        for p in new_pairs:
            old = base_by_anchor.get(p["anchor"])
            if not old:
                continue
            old_verdicts = {old.get("r1"), old.get("r2")} if isinstance(old.get("r1"), str) \
                else {old["r1"]["verdict"], old["r2"]["verdict"]}
            old_prompt = old.get("prompt_sha256") if isinstance(old.get("r1"), str) \
                else old["r1"].get("prompt_sha256")
            old_model = old.get("actual_model")
            # each independent round of the new pair is one re-judged vote on
            # the same frozen anchor material
            for rnd_key in ("r1", "r2"):
                matched += 1
                new_verdict = p[rnd_key]["verdict"]
                if new_verdict in old_verdicts:
                    continue
                entry = {"anchor": p["anchor"], "old": sorted(old_verdicts),
                         "new": new_verdict}
                new_prompt = p[rnd_key].get("prompt_sha256")
                new_model = p[rnd_key].get("actual_model") or p[rnd_key].get("model")
                if new_prompt and old_prompt and new_prompt != old_prompt:
                    entry["confounded"] = "prompt_sha256 changed"
                    confounds.append(entry)
                elif new_model and old_model and new_model != old_model:
                    entry["confounded"] = "actual_model changed (%s -> %s)" % (old_model, new_model)
                    confounds.append(entry)
                else:
                    flips.append(entry)
        noise = baseline["noise_anchor"]["disagreement_rate"] or 0.0
        if matched:
            p_val = binomial_tail_ge(len(flips), matched, max(noise, 1e-6))
            rows.append({
                "metric": "anchor_flip_rate_vs_noise_anchor",
                "matched_anchors": matched, "flips": len(flips),
                "flip_rate": round(len(flips) / matched, 6),
                "noise_anchor_disagreement_rate": noise,
                "binomial_p_value": round(p_val, 6),
                "status": _verdict_for(p_val, family)})
    worst = max((r["status"] for r in rows), key=lambda s: {"OK": 0, "WARN": 1, "DRIFT": 2}.get(s, 0),
                default="OK")
    return {
        "schema": SCHEMA_REPORT,
        "baseline_source": baseline.get("source_goal_progress"),
        "new_source": str(new_gp_path),
        "new_pair_stats": new_stats,
        "metrics": rows,
        "anchor_flips": flips[:200],
        "confounded_anchors": confounds[:200],
        "problems": problems,
        "worst_status": worst,
    }


# ------------------------------------------------------------- self-check

def self_check():
    ok = True

    def check(label, cond):
        nonlocal ok
        print(("  OK  " if cond else "  FAIL") + " " + label)
        ok = ok and cond

    lo, hi = wilson_interval(8, 10)
    check("wilson 8/10 contains 0.8", lo <= 0.8 <= hi)
    z, p = two_proportion_z(8, 10, 8, 10)
    check("identical proportions -> p=1", abs(p - 1) < 1e-9)
    _, p = two_proportion_z(80, 100, 60, 100)
    check("80% vs 60% (n=100) significant", p < 0.01)
    check("binomial tail degenerate", binomial_tail_ge(0, 10, 0.5) == 1.0)
    p = binomial_tail_ge(9, 10, 0.041)
    check("9/10 flips vs 4.1% noise is significant", p < 0.05)
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        slots_dir = root / "out1" / "T1" / "C1" / "att" / "slots"
        slots_dir.mkdir(parents=True)
        for rnd, verdict in ((1, "PASS"), (2, "PASS")):
            (slots_dir / ("0001-r%d.json" % rnd)).write_text(json.dumps({
                "atom_id": "T1.x.C1.a1", "case_id": "case-1", "scenario_id": "s1",
                "repeat": rnd, "verdict": verdict, "judgment_completed": True,
                "process": "judgment-0001-r%d-a1-process.json" % rnd}), encoding="utf-8")
        inv_dir = root / "out1" / "T1" / "C1" / "att" / "invocations" / "u1"
        inv_dir.mkdir(parents=True)
        (inv_dir / "process.json").write_text(json.dumps({
            "name": "judgment-0001-r1-a1", "model": "m", "actual_model": "m",
            "started_at": "2026-11-01T00:00:00+00:00", "prompt_sha256": "aa"}), encoding="utf-8")
        gp = root / "gp.json"
        gp.write_text(json.dumps({"parent_records": [{
            "status": "COMPLETED", "output": str(root / "out1"), "task": "T1",
            "parent_id": "C1", "selected_attempt": "att", "judge": "m"}]}), encoding="utf-8")
        base = build_baseline(gp, root)
        check("baseline builds one PP pair", base["pair_stats"]["mix"]["PASS/PASS"] == 1)
        check("noise anchor disagreement 0.0", base["noise_anchor"]["disagreement_rate"] == 0.0)
        report = compare(base, gp, root)
        check("compare vs itself is OK", report["worst_status"] == "OK")
    print("self-check:", "OK" if ok else "FAILED")
    return 0 if ok else 1


# ------------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description="P7 judge drift offline baseline (zero API)")
    ap.add_argument("action", choices=("build", "compare", "self-check"))
    ap.add_argument("--goal-progress", help="goal-progress.json (build: baseline source; "
                                            "compare: NEW wave source)")
    ap.add_argument("--baseline", help="baseline JSON (compare mode)")
    ap.add_argument("--root", default=".", help="workspace root for slot resolution")
    ap.add_argument("--out", help="output JSON path (default under ./reports/)")
    ap.add_argument("--buckets", type=int, default=3, help="temporal cohort count")
    args = ap.parse_args(argv)

    here = Path(__file__).resolve().parent
    if args.action == "self-check":
        return self_check()

    if not args.goal_progress:
        ap.error("--goal-progress is required for build/compare")
    root = Path(args.root).resolve()

    if args.action == "build":
        baseline = build_baseline(args.goal_progress, root, buckets=args.buckets)
        pairs, _ = collect_pairs(
            (read_json(args.goal_progress) or {}).get("parent_records") or [], root)
        baseline["anchors"] = anchor_table(pairs)
        out = Path(args.out) if args.out else here / "reports" / "baseline.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(baseline, ensure_ascii=False, indent=1), encoding="utf-8")
        ps = baseline["pair_stats"]
        print("baseline: %d pairs, agreement %s, pass %s -> %s" % (
            ps["pairs"], ps["agreement_rate"], ps["vote_pass_rate"], out))
        return 0

    if not args.baseline:
        ap.error("--baseline is required for compare")
    baseline = read_json(args.baseline)
    report = compare(baseline, args.goal_progress, root, buckets=args.buckets)
    out = Path(args.out) if args.out else here / "reports" / "drift-report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    for row in report["metrics"]:
        print("%-34s %-14s base=%s new=%s" % (
            row["metric"], row["status"], row.get("baseline_rate"),
            row.get("new_rate")))
    print("worst:", report["worst_status"], "->", out)
    return {"OK": 0, "WARN": 1, "DRIFT": 2}.get(report["worst_status"], 3)


if __name__ == "__main__":
    sys.exit(main())
