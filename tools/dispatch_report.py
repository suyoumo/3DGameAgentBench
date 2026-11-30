"""The answer to "which atoms of which task can actually be evaluated, and by what".

Runs the static triage over every task, converts it to a dispatch plan, and prints one row per
task: how many atoms each channel can take, how many are gaps and why.

This is the planning half of the batch run. It touches no browser and no model, so it can be run
over all 54 tasks in seconds and re-run after any change.
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

SPECS = Path("/Users/yuanhang.xiao/Desktop/游戏bench评估优化/HardBench_54题_5模型/_local_eval_specs")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--triage", type=Path, required=True, help="output of tools/triage_evaluable.py")
    ap.add_argument("--out", type=Path, default=Path("/tmp/dispatch_report.json"))
    args = ap.parse_args()

    from app.services.lean_assertion.dispatch import ROUTING, Plan, classify

    tasks = json.loads(args.triage.read_text(encoding="utf-8"))
    reports, plans = [], []
    for task_row in tasks:
        plan = classify({}, task_row["atoms_detail"], task=task_row["task"])
        plans.append(plan)
        reports.append(plan.summary())

    total_atoms = sum(r["atoms"] for r in reports)
    total_evaluable = sum(r["evaluable"] for r in reports)
    # "Has a channel" is not "will be decided". Each channel's measured decisive rate is applied,
    # because quoting the routing number alone would claim coverage the measurements do not
    # support: visual_agent was 40% decisive, arrival none at all.
    # Measured decisive rate per channel. `static` was 94.2% here until the measurement was
    # redone: 3 of 215 source-only atoms are decidable by a mechanical search (1.4%), and the
    # 94.2% figure had come from counting atoms whose text describes RUNTIME behaviour, which no
    # source search can establish. `state_agent` was missing entirely, so its atoms contributed 0
    # to the projection while `state`'s 80% (also unmeasured) inflated the rest -- wrong in both
    # directions. Anything not listed here is reported as unmeasured rather than assumed.
    MEASURED = {"static": 0.014, "state_agent": None, "state": None,
                "visual_agent": 0.40, "f3": None, "arrival": 0.0}
    projected = sum(int(r["buckets"].get(ch, 0) * rate) for r in reports
                    for ch, rate in MEASURED.items() if rate is not None)
    unmeasured = sum(r["buckets"].get(ch, 0) for r in reports
                     for ch, rate in MEASURED.items() if rate is None)
    bucket_totals = Counter()
    gap_totals = Counter()
    for r in reports:
        bucket_totals.update(r["buckets"])
        gap_totals.update(r["gaps"])

    print(f"tasks            : {len(reports)}")
    print(f"atoms            : {total_atoms}")
    print(f"has a channel    : {total_evaluable}  ({100*total_evaluable/max(total_atoms,1):.1f}%)")
    print(f"projected decided: {projected}  ({100*projected/max(total_atoms,1):.1f}%)"
          f"   <- routing x each channel's MEASURED decisive rate")
    if unmeasured:
        print(f"unmeasured       : {unmeasured} atoms sit on channels with no decisive-rate "
              f"measurement (excluded from the projection, not counted as 0)")
    print()
    print("dispatch by channel (each with its measured basis):")
    for channel, n in bucket_totals.most_common():
        basis = next((b for c, b, ok in ROUTING.values() if c == channel), "")
        rate = MEASURED.get(channel)
        tail = f"  -> projected {int(n*rate)}" if rate is not None else ""
        print(f"  {n:5}  {channel:14} {basis}{tail}")
    print()
    print("gaps (not evaluable, and why):")
    for reason, n in gap_totals.most_common(6):
        print(f"  {n:5}  {reason[:78]}")
    print()
    print(f"{'task':7} {'atoms':>6} {'eval':>5} {'cov':>6}  channels")
    for r in sorted(reports, key=lambda x: -x["coverage"])[:24]:
        chans = " ".join(f"{k}={v}" for k, v in r["buckets"].items() if k != "static")
        print(f"{r['task']:7} {r['atoms']:6} {r['evaluable']:5} "
              f"{100*r['coverage']:5.1f}%  {chans[:60]}")
    print()
    zero = [r["task"] for r in reports if r["evaluable"] == 0]
    if zero:
        print(f"tasks with NO evaluable atom: {zero}")
    args.out.write_text(json.dumps({"reports": reports,
                                    "plans": [{"task": p.task, "buckets": p.buckets,
                                               "gaps": p.gaps} for p in plans]},
                                   ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nreport -> {args.out}")


if __name__ == "__main__":
    main()
