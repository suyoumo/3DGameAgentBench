#!/usr/bin/env python3
"""judge_drift — P7 judge 漂移检测的离线基线与比对（零 API / 零凭据 / 零网络）。

设计（P7 最小可行版，手册 5.2；统计口径 v1.1，v1.0 的历史缺陷见 README 第 7 节）：

  锚点 = 历史 975 双判 pair（同一冻结材料、两个独立 judge 调用 r1/r2）。
  噪声锚 = r1 vs r2 的分歧率本身（历史 4.10%）：同一材料、同一时刻、同一配置下
  两次独立判票的天然摆动幅度。这是「双票口径」的噪声（P(r1≠r2)=2p(1-p)≈2p，
  p=单票偏离率）。由它推导单票噪声 p̂ = 噪声锚/2（历史 2.05%）。任何
  「隔期重判」的漂移判定都必须与同口径的噪声比较，否则无法区分真漂移与
  掷票噪声（手册 5.2：修 host validation 假阳/假阴前必须先有漂移基线）。

  三个动作：

  build    从 goal-progress.json + slots + invocations 重建 pair 表并落盘基线
           （总体/分 judge/分任务/时间队列 + Wilson 区间 + 锚点表）。
  compare  对新一波（新的 goal-progress.json 或新 ROOT）重建同口径指标：
           pair 一致率 z 检验；pass 率指标任务内分层（CMH 风险差）检验，
           池化数字仅参考；锚点翻转以锚点为分析单位（r1/r2 聚合为一票），
           双口径检验（锚级 vs 噪声锚；单票 vs p̂）；
           prompt_sha256/actual_model/endpoint_sha256/reasoning_effort/
           evaluator_code_sha256 变化记为 confounded（不算漂移证据）。
  self-check  合成数据自检（测试与操作员冒烟共用）。

判定口径（预注册 v1.1，防 p-hacking）：
  - 决策指标族固定 5 项：pair 一致率 / 任务内分层全票 PASS 率 / 任务内分层
    decisive PASS 率 / 锚级翻转率 vs 噪声锚 / 单票翻转率 vs p̂。
    Bonferroni 族校正：p < 0.05/5 → WARN，p < 0.01/5 → DRIFT。
  - 锚点翻转以锚点为分析单位（同锚 r1/r2 漂移下成簇，不是独立试验）：锚级
    翻转 = 任一新票落出旧票集合；其零假设 = 噪声锚本身（同为双票口径）。
    另报单票口径：n=锚点×2、k=落出旧票集合的新票数、零假设 p̂=噪声锚/2
    （统计量与零假设口径对齐，噪声翻倍可检出）。
  - pass 率指标先任务内分层再合并（CMH 风险差），任务组成变化单独 NOTE 行；
    池化 pass 率对任务组成敏感，仅参考不进判定。
  - confound 字段变化（模型/端点/prompt/推理力度/评估器代码）只输出
    confounded 说明，不计入 DRIFT —— 配置漂移由 P2-C verify_configs 负责。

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

SCHEMA_BASELINE = "judge-drift-baseline/v1.1"
SCHEMA_REPORT = "judge-drift-report/v1.1"
DECISIVE = ("PASS", "FAIL")
SLOT_RE = re.compile(r"^(?P<stem>.+)-r(?P<round>[12])$")
NOT_COLLECTED = "not_collected"
# confound fields joined per round; missing on both sides (None/not_collected)
# are skipped in comparison (r12-106-4 pinning, R14-08)
CONFOUND_FIELDS = ("prompt_sha256", "actual_model", "endpoint_sha256",
                   "reasoning_effort", "evaluator_code_sha256")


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


def cmh_stratified_z(strata):
    """CMH-style stratified two-proportion test (common risk difference = 0).

    strata: iterable of (base_pass, base_n, new_pass, new_n). Each stratum
    contributes its within-stratum risk difference to a pooled numerator with
    hypergeometric-type variance; guards degenerate strata. Returns (z, p).
    Task-mix shifts that leave within-task rates unchanged give z ~= 0.
    """
    num = 0.0
    var = 0.0
    used = 0
    for (a, n1, b, n2) in strata:
        if not n1 or not n2:
            continue
        big_n = n1 + n2
        m = a + b
        num += a - n1 * m / big_n
        if big_n > 1:
            var += n1 * n2 * m * (big_n - m) / (big_n * big_n * (big_n - 1))
        used += 1
    if used == 0 or var <= 0:
        return (0.0, 1.0 if abs(num) < 1e-12 else 0.0)
    z = num / math.sqrt(var)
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
                "reasoning_effort": (proc or {}).get("reasoning_effort"),
                # evaluator code sha is not in process.json/parent_records in
                # the current corpus -> None (surfaced as not_collected)
                "evaluator_code_sha256": (proc or {}).get("evaluator_code_sha256"),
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


def noise_anchor_block(pairs):
    """Two-vote noise anchor plus derived single-vote rate and stratified views.

    disagreement_rate keeps the exact v1 float path (round(1-agreement_rate,6));
    v1.1 adds single_vote_noise_rate (p_hat = anchor/2) and a stratified
    sub-block (decisive-only layer vs pooled, UU share) without changing any
    v1 number.
    """
    stats = pair_mix_stats(pairs)
    n = stats["pairs"]
    d = round(1 - stats["agreement_rate"], 6) if n else None
    mix = stats["mix"]
    both_decisive = stats["both_decisive_pairs"]
    decisive_disagree = mix.get("PASS/FAIL", 0) + mix.get("FAIL/PASS", 0)
    unknown_involving = sum(mix.get(k, 0) for k in (
        "PASS/UNKNOWN", "FAIL/UNKNOWN", "UNKNOWN/PASS", "UNKNOWN/FAIL"))
    return {
        "definition": "r1-vs-r2 disagreement on identical frozen material, same wave",
        "disagreement_rate": d,
        "single_vote_noise_rate": round(d / 2, 6) if d is not None else None,
        "single_vote_derivation": (
            "p_hat = disagreement_rate/2: P(r1!=r2) = 2p(1-p) ~= 2p for small p, "
            "so the two-vote disagreement anchor maps to single-vote noise "
            "p_hat = anchor/2 (see README statistics section)"),
        "stratified": ({
            "both_decisive_pairs": both_decisive,
            "both_decisive_disagreement_rate": (
                round(decisive_disagree / both_decisive, 6) if both_decisive else None),
            "uu_share_of_pairs": round(mix.get("UNKNOWN/UNKNOWN", 0) / n, 6) if n else None,
            "unknown_involving_pairs": unknown_involving,
        } if n else None),
    }


def single_vote_noise_rate(noise_block):
    """Baseline noise block -> single-vote flip rate p_hat (v1 baselines lack it)."""
    if not noise_block:
        return 0.0
    val = noise_block.get("single_vote_noise_rate")
    if isinstance(val, (int, float)) and val > 0:
        return val
    d = noise_block.get("disagreement_rate") or 0.0
    return d / 2 if d else 0.0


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
        "noise_anchor": noise_anchor_block(pairs),
        "anchor_count": len(pairs),
        "problems": problems,
    }


def anchor_table(baseline_pairs):
    def field(round_row, name):
        # v1 fields (prompt_sha256/actual_model) keep their exact v1 values
        # (None when missing) so rebuilt baselines stay byte-stable on old
        # keys; the three new confound fields surface not_collected instead.
        val = round_row.get(name)
        if name in ("prompt_sha256", "actual_model"):
            return val
        return val if val not in (None, "") else NOT_COLLECTED

    rows = []
    for p in baseline_pairs:
        rows.append({
            "anchor": p["anchor"], "r1": p["r1"]["verdict"], "r2": p["r2"]["verdict"],
            "prompt_sha256": p["r1"].get("prompt_sha256"),
            "actual_model": p["r1"].get("actual_model") or p["r1"].get("model"),
            "endpoint_sha256": field(p["r1"], "endpoint_sha256"),
            "reasoning_effort": field(p["r1"], "reasoning_effort"),
            "evaluator_code_sha256": field(p["r1"], "evaluator_code_sha256"),
        })
    return rows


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


def compare_metric(name, base_pass, base_n, new_pass, new_n, family, rows,
                   decision=True, note=None):
    if not base_n or not new_n:
        rows.append({"metric": name, "status": "INSUFFICIENT_DATA", "decision": decision,
                     "baseline": [base_pass, base_n], "new": [new_pass, new_n]})
        return
    _, p = two_proportion_z(base_pass, base_n, new_pass, new_n)
    row = {
        "metric": name,
        "decision": decision,
        "baseline_rate": round(base_pass / base_n, 6),
        "new_rate": round(new_pass / new_n, 6),
        "baseline_n": base_n, "new_n": new_n,
        "z_p_value": round(p, 6),
        "status": _verdict_for(p, family),
    }
    if note:
        row["note"] = note
    rows.append(row)


def stratified_task_test(name, base_by_task, new_by_task, pass_key, n_key, family, rows):
    """CMH-style within-task test for pass-rate metrics (R14-08 fix).

    Only tasks with votes on BOTH sides enter as strata; a task-mix change with
    unchanged within-task rates leaves the pooled risk difference at ~0.
    """
    strata = []
    for task in sorted(set(base_by_task or {}) & set(new_by_task or {})):
        b, n = base_by_task[task], new_by_task[task]
        if b.get(n_key) and n.get(n_key):
            strata.append((b.get(pass_key), b.get(n_key), n.get(pass_key), n.get(n_key)))
    if not strata:
        rows.append({"metric": name, "status": "INSUFFICIENT_DATA", "decision": True,
                     "common_tasks_with_votes": 0})
        return
    _, p = cmh_stratified_z(strata)
    base_tot = sum(s[1] for s in strata)
    new_tot = sum(s[3] for s in strata)
    rows.append({
        "metric": name,
        "decision": True,
        "unit": "within-task risk difference, CMH-pooled over common tasks",
        "common_tasks_with_votes": len(strata),
        "baseline_rate_within_common": round(sum(s[0] for s in strata) / base_tot, 6),
        "new_rate_within_common": round(sum(s[2] for s in strata) / new_tot, 6),
        "baseline_n": base_tot, "new_n": new_tot,
        "cmh_z_p_value": round(p, 6),
        "status": _verdict_for(p, family),
    })


def task_composition_row(base_by_task, new_by_task):
    """Standalone advisory row for task-mix changes (never a drift decision)."""
    def tasks_with_votes(by_task):
        return {t for t, s in (by_task or {}).items() if s.get("vote_votes")}
    base_tasks, new_tasks = tasks_with_votes(base_by_task), tasks_with_votes(new_by_task)
    row = {"metric": "task_composition_change", "decision": False,
           "baseline_tasks": sorted(base_tasks), "new_tasks": sorted(new_tasks)}
    if base_tasks == new_tasks:
        row["status"] = "OK"
        return row
    row["status"] = "NOTE"
    row["baseline_only_tasks"] = sorted(base_tasks - new_tasks)
    row["new_only_tasks"] = sorted(new_tasks - base_tasks)
    row["note"] = ("task composition changed: pooled pass-rate rows are task-mix "
                   "sensitive and are reported for reference only; stratified rows "
                   "compare within common tasks; anchor-flip metrics are unaffected "
                   "(matched anchors only)")
    return row


def _old_anchor_facts(old):
    """Anchor verdict set + confound config from a baseline anchor row/pair."""
    if isinstance(old.get("r1"), str):  # anchor_table row
        verdicts = {old["r1"], old["r2"]}
        config = {f: old.get(f) for f in CONFOUND_FIELDS}
    else:  # full pair dict (older callers)
        verdicts = {old["r1"]["verdict"], old["r2"]["verdict"]}
        config = {f: old["r1"].get(f) for f in CONFOUND_FIELDS}
    return verdicts, config


def _confound_reason(old_config, new_round):
    """First config-field mismatch that could explain a flipped vote, or None."""
    for field in CONFOUND_FIELDS:
        old_val = old_config.get(field)
        if field == "actual_model":
            new_val = new_round.get("actual_model") or new_round.get("model")
        else:
            new_val = new_round.get(field)
        if old_val in (None, "", NOT_COLLECTED) or new_val in (None, "", NOT_COLLECTED):
            continue  # not collected on either side -> cannot compare
        if old_val != new_val:
            return "%s changed (%s -> %s)" % (field, old_val, new_val)
    return None


def compare(baseline, new_gp_path, root, buckets=3):
    new_pairs, problems = collect_pairs(
        (read_json(new_gp_path) or {}).get("parent_records") or [], root)
    new_stats = pair_mix_stats(new_pairs)
    new_by_task = group_stats(new_pairs, lambda p: p["task"])
    rows = []
    family = 5  # pre-registered v1.1 family: agreement, stratified vote-pass,
    # stratified decisive-pass, anchor-level flips, per-vote flips
    # metric 1: pair agreement (decision)
    if new_stats["pairs"] and baseline["pair_stats"]["pairs"]:
        _, p = two_proportion_z(
            baseline["pair_stats"]["agreeing_pairs"], baseline["pair_stats"]["pairs"],
            new_stats["agreeing_pairs"], new_stats["pairs"])
        rows.append({"metric": "pair_agreement_rate",
                     "decision": True,
                     "baseline_rate": baseline["pair_stats"]["agreement_rate"],
                     "new_rate": new_stats["agreement_rate"],
                     "baseline_n": baseline["pair_stats"]["pairs"],
                     "new_n": new_stats["pairs"],
                     "z_p_value": round(p, 6), "status": _verdict_for(p, family)})
    # metric 2/3: vote pass rate (pooled = reference only; stratified = decision)
    compare_metric("vote_pass_rate",
                   baseline["pair_stats"]["vote_pass"], baseline["pair_stats"]["vote_votes"],
                   new_stats["vote_pass"], new_stats["vote_votes"], family, rows,
                   decision=False,
                   note="pooled across tasks: task-mix sensitive, reference only")
    compare_metric("vote_decisive_pass_rate",
                   baseline["pair_stats"]["vote_decisive_pass"],
                   baseline["pair_stats"]["vote_decisive_votes"],
                   new_stats["vote_decisive_pass"],
                   new_stats["vote_decisive_votes"], family, rows,
                   decision=False,
                   note="pooled across tasks: task-mix sensitive, reference only")
    stratified_task_test(
        "vote_pass_rate_stratified_by_task", baseline.get("by_task"), new_by_task,
        "vote_pass", "vote_votes", family, rows)
    stratified_task_test(
        "vote_decisive_pass_rate_stratified_by_task", baseline.get("by_task"), new_by_task,
        "vote_decisive_pass", "vote_decisive_votes", family, rows)
    rows.append(task_composition_row(baseline.get("by_task"), new_by_task))
    # metric 4: anchor flips, anchor-level unit + aligned nulls (R14-06/07 fix)
    base_by_anchor = {p["anchor"]: p for p in baseline.get("anchors", [])} or \
                     {p["anchor"]: p for p in baseline.get("_anchor_rows", [])}
    flips, confounds = [], []
    if base_by_anchor:
        matched = 0  # analysis unit: anchor (r1/r2 aggregate to ONE trial)
        for p in new_pairs:
            old = base_by_anchor.get(p["anchor"])
            if not old:
                continue
            old_verdicts, old_config = _old_anchor_facts(old)
            matched += 1
            # anchor-level flip: any re-judged vote falls outside the old set.
            # Drift flips cluster within an anchor, so both rounds flipping
            # counts once (independence fix); the any-vote statistic has the
            # same two-vote structure as the noise anchor itself.
            outside = [k for k in ("r1", "r2") if p[k]["verdict"] not in old_verdicts]
            if not outside:
                continue
            entry = {"anchor": p["anchor"], "old": sorted(old_verdicts),
                     "new": [p[k]["verdict"] for k in outside],
                     "flipped_rounds": outside}
            reason = None
            for rnd_key in outside:
                reason = _confound_reason(old_config, p[rnd_key])
                if reason:
                    break
            if reason:
                entry["confounded"] = reason
                confounds.append(entry)
            else:
                flips.append(entry)
        noise = baseline["noise_anchor"]["disagreement_rate"] or 0.0
        p_hat = single_vote_noise_rate(baseline.get("noise_anchor"))
        if matched:
            outside_votes = sum(len(e["flipped_rounds"]) for e in flips)
            # primary: anchor-level flips vs the two-vote noise anchor
            p_val = binomial_tail_ge(len(flips), matched, max(noise, 1e-6))
            rows.append({
                "metric": "anchor_flip_rate_vs_noise_anchor",
                "decision": True,
                "unit": "anchor (r1/r2 aggregated; flip = any new vote outside old set)",
                "matched_anchors": matched, "flips": len(flips),
                "confounded_anchors": len(confounds),
                "flip_rate": round(len(flips) / matched, 6),
                "noise_anchor_disagreement_rate": noise,
                "binomial_p_value": round(p_val, 6),
                "status": _verdict_for(p_val, family)})
            # secondary: per-vote flips vs the derived single-vote null p_hat
            p_vote = binomial_tail_ge(outside_votes, matched * 2, max(p_hat, 1e-6))
            rows.append({
                "metric": "anchor_flip_rate_per_vote_vs_single_vote_noise",
                "decision": True,
                "unit": "vote (n = matched anchors x 2; unconfounded outside votes)",
                "matched_votes": matched * 2, "flips": outside_votes,
                "single_vote_noise_rate": p_hat,
                "single_vote_derivation": "p_hat = noise anchor / 2",
                "binomial_p_value": round(p_vote, 6),
                "status": _verdict_for(p_vote, family)})
    worst = max((r["status"] for r in rows if r.get("decision", True)),
                key=lambda s: {"OK": 0, "WARN": 1, "DRIFT": 2}.get(s, 0),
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
    check("9/10 flips vs 4.1% two-vote noise is significant", p < 0.05)
    # CMH stratification (R14-08 fix): mix shift with unchanged within-task
    # rates must not flag; a within-task shift must.
    _, p = cmh_stratified_z([(80, 100, 80, 100), (20, 100, 20, 100)])
    check("cmh identical strata -> p=1", abs(p - 1) < 1e-9)
    _, p = cmh_stratified_z([(80, 100, 90, 100), (20, 100, 35, 100)])
    check("cmh within-stratum shift significant", p < 0.01)
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        def write_wave(name, verdicts, prompt="aa", model="m", endpoint="ep1",
                       effort="high"):
            """Synthetic wave: one parent, N r1/r2 pairs under T1/C1."""
            slots_dir = root / name / "T1" / "C1" / "att" / "slots"
            slots_dir.mkdir(parents=True, exist_ok=True)
            for idx, (v1, v2) in enumerate(verdicts, start=1):
                for rnd, verdict in ((1, v1), (2, v2)):
                    (slots_dir / ("%04d-r%d.json" % (idx, rnd))).write_text(json.dumps({
                        "atom_id": "T1.x.C1.a%02d" % idx, "case_id": "case-1",
                        "scenario_id": "s%d" % idx, "repeat": rnd, "verdict": verdict,
                        "judgment_completed": True,
                        "process": "judgment-%04d-r%d-a1-process.json" % (idx, rnd),
                    }), encoding="utf-8")
                    inv_dir = (root / name / "T1" / "C1" / "att" / "invocations"
                               / ("u%d-%d" % (idx, rnd)))
                    inv_dir.mkdir(parents=True, exist_ok=True)
                    (inv_dir / "process.json").write_text(json.dumps({
                        "name": "judgment-%04d-r%d-a1" % (idx, rnd), "model": model,
                        "actual_model": model, "started_at": "2026-11-01T00:00:00+00:00",
                        "prompt_sha256": prompt, "endpoint_sha256": endpoint,
                        "reasoning_effort": effort}), encoding="utf-8")
            gp_path = root / ("gp-%s.json" % name)
            gp_path.write_text(json.dumps({"parent_records": [{
                "status": "COMPLETED", "output": str(root / name), "task": "T1",
                "parent_id": "C1", "selected_attempt": "att", "judge": model}]}),
                encoding="utf-8")
            return gp_path

        def anchors_of(gp_path):
            return anchor_table(collect_pairs(
                read_json(gp_path)["parent_records"], root)[0])

        def row_of(report, name):
            return next(r for r in report["metrics"] if r["metric"] == name)

        # --- baseline build + confound field capture (fix 4) ---
        gp1 = write_wave("out1", (("PASS", "PASS"),))
        base = build_baseline(gp1, root)
        check("baseline builds one PP pair", base["pair_stats"]["mix"]["PASS/PASS"] == 1)
        check("noise anchor disagreement 0.0",
              base["noise_anchor"]["disagreement_rate"] == 0.0)
        check("single-vote noise = anchor/2 (0 here)",
              base["noise_anchor"]["single_vote_noise_rate"] == 0.0)
        table = anchors_of(gp1)
        check("anchor table carries endpoint/reasoning",
              table[0]["endpoint_sha256"] == "ep1" and table[0]["reasoning_effort"] == "high")
        check("evaluator_code_sha256 surfaced as not_collected",
              table[0]["evaluator_code_sha256"] == NOT_COLLECTED)
        base["anchors"] = table
        report = compare(base, gp1, root)
        check("compare vs itself is OK", report["worst_status"] == "OK")

        # --- anchor-level analysis unit (fix 3): both rounds of the anchor
        # flipping together (correlated drift) count as ONE anchor trial ---
        gp2 = write_wave("out2", (("UNKNOWN", "UNKNOWN"),))
        report2 = compare(base, gp2, root)
        primary2 = row_of(report2, "anchor_flip_rate_vs_noise_anchor")
        secondary2 = row_of(report2, "anchor_flip_rate_per_vote_vs_single_vote_noise")
        check("anchor-level unit counts anchors not votes",
              primary2["matched_anchors"] == 1 and primary2["flips"] == 1)
        check("per-vote row counts outside votes",
              secondary2["matched_votes"] == 2 and secondary2["flips"] == 2)

        # --- noise doubling detectable with aligned null (fix 1) ---
        # baseline noise anchor = 10% (two-vote), single-vote p_hat = 5%;
        # new wave flips 19/200 = 9.5% of votes (< the two-vote anchor), i.e.
        # roughly doubled single-vote noise: old per-vote-vs-anchor null was
        # blind here; the aligned nulls must flag it.
        gp3 = write_wave("out3", (("PASS", "PASS"),) * 90 + (("PASS", "UNKNOWN"),) * 10)
        base3 = build_baseline(gp3, root)
        base3["anchors"] = anchors_of(gp3)
        check("baseline noise anchor 10% / single-vote 5%",
              base3["noise_anchor"]["disagreement_rate"] == 0.1
              and base3["noise_anchor"]["single_vote_noise_rate"] == 0.05)
        gp4 = write_wave("out4", (("PASS", "PASS"),) * 19 + (("UNKNOWN", "PASS"),) * 19
                         + (("PASS", "PASS"),) * 62)
        report3 = compare(base3, gp4, root)
        check("old misaligned null was blind to noise doubling (doc)",
              binomial_tail_ge(19, 200, 0.10) > 0.05)
        check("doubled noise flagged at anchor level",
              row_of(report3, "anchor_flip_rate_vs_noise_anchor")["status"] in ("WARN", "DRIFT"))
        check("doubled noise flagged at per-vote level",
              row_of(report3, "anchor_flip_rate_per_vote_vs_single_vote_noise")["status"]
              in ("WARN", "DRIFT"))
        check("doubled noise raises worst status",
              report3["worst_status"] in ("WARN", "DRIFT"))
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
        print("%-46s %-8s base=%s new=%s" % (
            row["metric"], row["status"],
            row.get("baseline_rate", row.get("baseline_rate_within_common")),
            row.get("new_rate", row.get("new_rate_within_common"))))
    print("worst:", report["worst_status"], "->", out)
    return {"OK": 0, "WARN": 1, "DRIFT": 2}.get(report["worst_status"], 3)


if __name__ == "__main__":
    sys.exit(main())
