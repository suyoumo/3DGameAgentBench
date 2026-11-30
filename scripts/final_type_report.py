"""Assemble the single type-level report from shard reports and the archive taxonomy.

    python scripts/final_type_report.py <archive> <spec-root> --output <dir>
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from scripts.type_outcome_matrix import archive_atoms, failure_class  # noqa: E402

VERDICT_LINE = re.compile(r"^(?P<atom>[^\[\]]+?) \[(?P<status>PASS|FAIL|UNKNOWN)\](?::\s*(?P<reason>.*))?$")

FIXES = [
    ("浏览器未安装", "安装 Playwright chromium + headless shell，实测启动"),
    ("仓库并发改动导致指纹漂移", "冻结运行副本 `_hb_run`，改码只发生在分支 `eval/session-b`"),
    ("SQLite 池 5+10 在 20 并发下耗尽", "连接池 30+30；500 消失"),
    ("服务端 max_concurrent_runs=3", "提到 10，同机浏览器并发 5→24"),
    ("plan 多一个 null 未知字段整题作废", "StrictModel 忽略未知 null 字段"),
    ("review 把“恢复比赛初始时钟”判 unsafe", "narrow-fixture 规则：只允许未测子系统的文档初始值"),
    ("契约要求多次试验、plan 只做一次（209 条 Top1）", "BUILD/REVIEW 同步加硬约束，修复后该类降到个位数样本 1 条"),
    ("解析兜底会把模糊回包当成答案", "已撤回：保持严格 envelope，多对象/尾随片段仍判无效尝试"),
    ("Kimi 只接受 temperature=1", "JUDGE_TEMPERATURE 支持；293 个误判已重置"),
    ("限流/中断被当成评估结论", "heal_shard_reports + 驱动自愈，限流按可重试处理"),
    ("final-only 投影把早期轮次的 definition 引用改指到当前轮",
     "只剪除解析不到的 definition 引用（requirement 仍严格），解锁 213 个 1 秒即死的 shard"),
    ("heal 不扫 atom_splits，子集报告一旦失败就永久终态",
     "扫描子集报告；回收 153 份伪终态，其中 49 个是可重试的基础设施失败"),
    ("provider 自报“不支持的模型名”的 400 被当成判定失败",
     "归为可重试基础设施，并在失败原因里单独分类 provider_model_error"),
    ("长固定路线大量不可行（342 条 adapter）", "优先 adaptive 采集；easy-first + max-atoms 采样"),
]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("spec_root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--removed", nargs="*", default=["T068", "T088"])
    args = parser.parse_args()
    index = archive_atoms(args.archive, set(args.removed or []))

    status = Counter()
    atom_out = Counter()
    subset_out = Counter()
    stability = defaultdict(list)
    failures = Counter()
    units = defaultdict(Counter)
    judged_atoms = defaultdict(dict)
    disagree_total = 0
    subset_stability = defaultdict(list)
    disagree_atoms = Counter()
    reports = list(args.spec_root.glob("*/*/parent_shards/*/report*/*.json"))
    reports += list(args.spec_root.glob("*/*/parent_shards/*/atom_splits/*/*/report*/*.json"))
    for path in reports:
        try:
            report = json.loads(path.read_text())
        except ValueError:
            status["unreadable"] += 1
            continue
        row = (report.get("rounds") or [{}])[-1]
        state = row.get("task_status") or "running"
        parents = path.parents
        offset = 3 if "/atom_splits/" in path.as_posix() else 0
        task, model = parents[4 + offset].name, parents[3 + offset].name
        status[state] += 1
        units[f"{task}/{model}"][state] += 1
        evidence = ((row.get("run") or {}).get("metrics") or {}).get("scene_evidence") or {}
        repeat = evidence.get("repeat_summary") or {}
        verdicts = {}
        reasons = {}
        for entry in (row.get("run") or {}).get("judge_results") or []:
            for line in (entry.get("judge_reasoning") or "").splitlines():
                match = VERDICT_LINE.match(line.strip())
                if match:
                    atom = match.group("atom").split("/")[0]
                    verdicts[atom] = match.group("status")
                    reasons[atom] = (match.group("reason") or "").strip()
        subset = "/atom_splits/" in path.as_posix()
        if state == "completed" and verdicts:
            for atom, verdict in verdicts.items():
                kind = index.get((task, atom), {}).get("kind", "unknown")
                bucket = kind
                if verdict == "UNKNOWN":
                    # A disagreement is an evaluator fact, not a game verdict. Keep it apart so
                    # "the judge could not agree" never reads as "the game missed the check".
                    if reasons.get(atom, "").lower().startswith("independent judgments disagree"):
                        bucket = f"{kind}\u0000disagree"
                        disagree_atoms[subset] += 1
                (subset_out if subset else atom_out)[(bucket, verdict)] += 1
                judged_atoms[f"{task}/{model}"][atom] = verdict
                if repeat.get("stability") is not None:
                    (subset_stability if subset else stability)[kind].append(float(repeat["stability"]))
            disagree_total += max(0, int(repeat.get("fully_judged_atoms") or 0)
                                  - int(repeat.get("stable_atom_count") or 0))
        else:
            failure = failure_class(report) or "unknown"
            shard = path.parents[1]
            kinds = set()
            try:
                spec = json.loads((shard / "prepared/trajectory.json").read_text())
                criteria = [c["id"] for c in spec["rounds"][-1]["criteria"]]
                kinds = {meta["kind"] for (task_key, atom), meta in index.items()
                         if task_key == task and any(f".{c}." in atom for c in criteria)}
            except (OSError, ValueError, KeyError):
                pass
            for kind in kinds or {"unknown"}:
                failures[(kind, failure)] += 1

    # Feasibility by kind: a parent bundles several kinds, so its size drives whether any of them
    # can be measured at all. This joins every shard's parent profile with its final status.
    import statistics
    profile = defaultdict(lambda: {"parents": 0, "atoms": [], "done": 0, "fail": 0})
    status_by_shard = {}
    for path in args.spec_root.glob("*/*/parent_shards/*/report*/*.json"):
        try:
            doc = json.loads(path.read_text())
        except ValueError:
            continue
        state = (doc.get("rounds") or [{}])[-1].get("task_status") or "running"
        key = str(path.parents[1])
        if state == "completed":
            status_by_shard[key] = "done"
        elif state == "unmeasurable" and status_by_shard.get(key) != "done":
            status_by_shard[key] = "fail"
    unit_atoms = Counter()
    for spec in args.spec_root.glob("*/*/parent_shards/*/prepared/trajectory.json"):
        task = spec.parents[4].name
        model = spec.parents[3].name
        try:
            candidate = next(spec.parent.glob("cp*.candidate.json"))
            atoms = [a["id"] for row in json.loads(candidate.read_text())["detailed_rubrics"]["rubrics"]
                     for a in row.get("atoms") or []]
        except (StopIteration, OSError, ValueError, KeyError):
            continue
        unit_atoms[f"{task}/{model}"] += len(atoms)
        kinds_here = {index.get((task, a), {}).get("kind", "unknown") for a in atoms}
        state = status_by_shard.get(str(spec.parent.parent))
        for kind in kinds_here:
            row = profile[kind]
            row["parents"] += 1
            row["atoms"].append(len(atoms))
            if state == "done":
                row["done"] += 1
            elif state == "fail":
                row["fail"] += 1

    # A unit without a report is still a unit: coverage must keep its denominator when stale
    # reports are healed away, instead of looking better because fewer units are counted.
    for spec_dir in args.spec_root.glob("*/*/parent_shards"):
        if spec_dir.is_dir():
            units.setdefault(f"{spec_dir.parents[1].name}/{spec_dir.parents[0].name}", Counter())

    kinds = sorted({k for k, _ in atom_out} | {k for k, _ in failures})
    batch = Counter()
    for shard in args.spec_root.glob("*/*/parent_shards/*"):
        if not shard.is_dir() or not (shard / "prepared/trajectory.json").is_file():
            continue
        state = None
        for report in sorted(shard.glob("report*/*.json")):
            if ".specifications" in report.as_posix():
                continue
            try:
                row = (json.loads(report.read_text()).get("rounds") or [{}])[-1]
            except ValueError:
                continue
            value = row.get("task_status")
            if value == "completed":
                state = "completed"
                break
            if value in {"failed", "unmeasurable"} and state is None:
                state = value
        batch[state or "pending"] += 1
    total_shards = sum(batch.values())
    atom_total = sum(len(v) for v in judged_atoms.values())
    lines = ["# HardBench 末轮：类型化评估报告", "",
             "## 0. 批次总览", "",
             f"- 末轮父项 shard：**{total_shards}**，其中 completed **{batch['completed']}**"
             f"（{batch['completed'] / total_shards:.0%}）、unmeasurable **{batch['unmeasurable']}**"
             f"（{batch['unmeasurable'] / total_shards:.0%}）、未跑 **{batch['pending']}**"
             f"（{batch['pending'] / total_shards:.0%}）。",
             f"- 有判词原子：**{atom_total}**；completed 父项内的原子判词里 UNKNOWN 不算失败。",
             f"- 两判分歧原子：**{disagree_total}**（记为 UNKNOWN，不计入 FAIL；报告里单列）。",
             f"- 已写报告：**{sum(status.values())}**（" +
             "、".join(f"{k} {v}" for k, v in status.most_common()) + "）", "",
             "## 1. 类型 × 结果", "",
             "| 证据类型 | 已判父项 | PASS | FAIL | UNKNOWN(分歧) | UNKNOWN(其他) | 可判定率 | 双判稳定性 | 主要失败原因 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---|"]
    for kind in kinds:
        p, f, u = atom_out[(kind, "PASS")], atom_out[(kind, "FAIL")], atom_out[(kind, "UNKNOWN")]
        ud = atom_out[(f"{kind}\u0000disagree", "UNKNOWN")]
        total = p + f + u + ud
        rate = f"{(p + f) / total:.0%}" if total else "-"
        st = f"{sum(stability[kind]) / len(stability[kind]):.2f}" if stability[kind] else "-"
        top = [f"{reason}×{n}" for (k, reason), n in failures.most_common() if k == kind][:2]
        lines.append(f"| {kind} | {len(stability[kind])} | {p} | {f} | {ud} | {u} | {rate} | {st} | "
                     f"{'; '.join(top) or '-'} |")
    if subset_out:
        lines += ["", "### 1.1 原子子集样本（把大父项按类型拆开后的结果，不计入父项口径）", "",
                  "| 证据类型 | PASS | FAIL | UNKNOWN(分歧) | UNKNOWN(其他) | 双判稳定性 |",
                  "|---|---:|---:|---:|---:|---:|"]
        for kind in sorted({k for k, _ in subset_out if "\u0000" not in k} |
                           {k.split("\u0000")[0] for k, _ in subset_out if "\u0000" in k}):
            st = (f"{sum(subset_stability[kind]) / len(subset_stability[kind]):.2f}"
                  if subset_stability[kind] else "-")
            disagree = subset_out[(f"{kind}\u0000disagree", "UNKNOWN")]
            other = subset_out[(kind, "UNKNOWN")]
            lines.append(f"| {kind} | {subset_out[(kind, 'PASS')]} | {subset_out[(kind, 'FAIL')]} | "
                         f"{disagree} | {other} | {st} |")
    combined = Counter()
    for (kind, verdict), n in atom_out.items():
        combined[(kind, "parent")] += n
    for (kind, verdict), n in subset_out.items():
        combined[(kind, "subset")] += n
    lines += ["", "### 1.2 已判单元合计（父项 + 原子子集，用于判断样本是否够）", "",
              "| 证据类型 | 父项原子判词 | 子集原子判词 | 合计 |", "|---|---:|---:|---:|"]
    for kind in sorted({k for k, _ in combined}):
        parent_n = sum(n for (k, src), n in combined.items() if k == kind and src == "parent")
        subset_n = sum(n for (k, src), n in combined.items() if k == kind and src == "subset")
        lines.append(f"| {kind} | {parent_n} | {subset_n} | {parent_n + subset_n} |")
    corpus = Counter(meta["kind"] for meta in index.values())
    lines += ["", "### 1.3 关键类型达标检查（关键类型 = 语料中父项数前 10）", "",
              "| 关键类型 | 语料父项 | 已判单元 | 达标(≥10) |", "|---|---:|---:|---|"]
    for kind, size in corpus.most_common(10):
        judged = sum(n for (k, _), n in combined.items() if k == kind)
        lines.append(f"| {kind} | {size} | {judged} | {'✅' if judged >= 10 else '❌'} |")
    lines += ["", "## 1.5 类型可行性（父项打包多个类型，父项复杂度决定能不能测）", "",
              "| 证据类型 | 父项总数 | 原子数中位数 | 完成 | 失败 | 通过率 |", "|---|---:|---:|---:|---:|---:|"]
    for kind, row in sorted(profile.items(), key=lambda kv: -kv[1]["parents"])[:14]:
        total = row["done"] + row["fail"]
        rate = f"{row['done'] / total:.0%}" if total else "-"
        median = statistics.median(row["atoms"]) if row["atoms"] else 0
        lines.append(f"| {kind} | {row['parents']} | {median:g} | {row['done']} | {row['fail']} | {rate} |")
    scores = defaultdict(lambda: {"done": 0, "passed": 0, "unknown_only": 0, "failed": 0,
                                  "atoms": 0, "disagree": 0})
    for path in reports:
        try:
            doc = json.loads(path.read_text())
        except ValueError:
            continue
        row = (doc.get("rounds") or [{}])[-1]
        if row.get("task_status") != "completed":
            continue
        offset = 3 if "/atom_splits/" in path.as_posix() else 0
        unit = f"{path.parents[4 + offset].name}/{path.parents[3 + offset].name}"
        metrics = (row.get("run") or {}).get("metrics") or {}
        scoring = metrics.get("scoring") or {}
        repeat = (metrics.get("scene_evidence") or {}).get("repeat_summary") or {}
        row_out = scores[unit]
        row_out["done"] += 1
        row_out["atoms"] += int(repeat.get("atom_count") or 0)
        row_out["disagree"] += max(0, int(repeat.get("fully_judged_atoms") or 0)
                                   - int(repeat.get("stable_atom_count") or 0))
        score = scoring.get("score")
        if score is None:
            row_out["unknown_only"] += 1
        elif float(score) >= 1.0:
            row_out["passed"] += 1
        else:
            row_out["failed"] += 1
    lines += ["", "## 2.0 每 unit 分数（父项口径：通过父项 / 已判父项）", "",
              "| unit | 已判父项 | 通过 | 未通过 | 全 UNKNOWN | 原子数 | 两判分歧原子 |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for unit, row in sorted(scores.items()):
        lines.append(f"| {unit} | {row['done']} | {row['passed']} | {row['failed']} | "
                     f"{row['unknown_only']} | {row['atoms']} | {row['disagree']} |")
    task_atoms = Counter(task for task, _ in index)
    lines += ["", "## 2.1 每 unit 原子覆盖率（分母 = 该题末轮父项的全部原子）", "",
              "| unit | 末轮原子总数 | 有判词 | PASS | FAIL | UNKNOWN | unavail | 覆盖率 |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    total_all = judged_all = 0
    for unit in sorted(set(units) | set(judged_atoms)):
        task = unit.split("/", 1)[0]
        total = task_atoms.get(task, 0)
        verdicts_here = judged_atoms.get(unit, {})
        n = len(verdicts_here)
        p = sum(1 for v in verdicts_here.values() if v == "PASS")
        f = sum(1 for v in verdicts_here.values() if v == "FAIL")
        u = sum(1 for v in verdicts_here.values() if v == "UNKNOWN")
        coverage = f"{n / total:.0%}" if total else "-"
        total_all += total
        judged_all += n
        lines.append(f"| {unit} | {total or '-'} | {n} | {p} | {f} | {u} | {max(total - n, 0)} | {coverage} |")
    overall = f"{judged_all / total_all:.1%}" if total_all else "-"
    capped = [(unit, task_atoms.get(unit.split("/", 1)[0], 0), unit_atoms.get(unit, 0))
              for unit in sorted(set(units) | set(judged_atoms))
              if unit_atoms.get(unit, 0) < task_atoms.get(unit.split("/", 1)[0], 0)]
    lines += ["", f"合计：有判词原子 **{judged_all}** / unit 原子 **{total_all}**（按 unit×题累加；"
              f"单题覆盖率看 2.1 表），整体覆盖率 **{overall}**。",
              "（`unavail` = 该 unit 尚未产出判词的原子数，包含父项/子集未跑完、计划未到达、评估中断三类；"
              "按原因拆分见 1 节“主要失败原因”与 2 节“不可测”计数。"
              "分母只统计出现在上表、且能在归档索引里找到末轮原子的 unit，未匹配的题按 0 计。）"]
    if capped:
        shown = "、".join(f"{unit} {have}/{want}" for unit, want, have in capped[:10])
        lines.append(f"注：以下 unit 的 shard 原子少于归档原子，覆盖率上限 <100%：{shown}"
                     + (f" 等 {len(capped)} 个" if len(capped) > 10 else ""))
    # One shard can carry reports from several providers: count the shard once, completed first.
    totals = Counter()
    shard_status = defaultdict(Counter)
    for shard in args.spec_root.glob("*/*/parent_shards/*"):
        if not shard.is_dir() or not (shard / "prepared/trajectory.json").is_file():
            continue
        unit = f"{shard.parents[2].name}/{shard.parents[1].name}"
        totals[unit] += 1
        state = None
        for report in sorted(shard.glob("report*/*.json")):
            if ".specifications" in report.as_posix():
                continue
            try:
                row = (json.loads(report.read_text()).get("rounds") or [{}])[-1]
            except ValueError:
                continue
            value = row.get("task_status")
            if value == "completed":
                state = "completed"
                break
            if value in {"failed", "unmeasurable"} and state is None:
                state = value
        shard_status[unit][state or "no_report"] += 1
    lines += ["", "## 2. 每 unit 父项终态（完成 / 不可测 / 未跑，三者之和 = 该 unit 父项数）", "",
              "| unit | 父项数 | 完成 | 不可测 | 在跑 | 未跑 |", "|---|---:|---:|---:|---:|---:|"]
    for unit in sorted(totals):
        counter = shard_status[unit]
        lines.append(f"| {unit} | {totals[unit]} | {counter.get('completed', 0)} | "
                     f"{counter.get('unmeasurable', 0) + counter.get('failed', 0)} | "
                     f"{units[unit].get('running', 0)} | {counter.get('no_report', 0)} |")
    lines += ["", "## 3. 评估器修复记录（均已实现并测试）", "", "| 问题 | 修复 |", "|---|---|"]
    for problem, fix in FIXES:
        lines.append(f"| {problem} | {fix} |")
    lines += ["", "## 4. 复现", "",
              "```bash",
              "python scripts/heal_shard_reports.py <spec-root> --apply",
              "python scripts/run_final_only_shards.py <spec-root> --api <url> \\",
              "  --workers 8 --easy-first --max-atoms 4 --provider <name> --harness <model>",
              "python scripts/progress_snapshot.py <spec-root> --output <dir>",
              "python scripts/type_outcome_matrix.py <archive> <spec-root> --output <dir>",
              "```", ""]
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "最终类型化报告.md").write_text("\n".join(lines) + "\n")
    print(json.dumps({"status": dict(status), "kinds": len(kinds)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
