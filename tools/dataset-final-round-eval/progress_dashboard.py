"""Print an offline snapshot of one artifact runner progress.json."""
import argparse
from collections import Counter
import json
from pathlib import Path


def snapshot(progress):
    tasks = {}
    total = Counter()
    for task, row in progress["tasks"].items():
        counts = Counter(parent["status"] for parent in row["parents"])
        active = row.get("current_parents") or ([row["current_parent"]] if row.get("current_parent") else [])
        tasks[task] = {"status": row["status"], "parent_statuses": counts, "current_parents": active}
        total.update(counts)
    return {"run_status": progress["status"], "total_parents": progress["total_parents"],
            "wall_seconds_this_run": progress.get("wall_seconds_this_run"),
            "reported_parents": total.total(), "parent_statuses": total, "tasks": tasks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("progress", type=Path)
    args = parser.parse_args()
    try:
        report = snapshot(json.loads(args.progress.read_bytes()))
    except (OSError, ValueError, AttributeError, KeyError, TypeError) as exc:
        parser.exit(1, f"Cannot read runner progress snapshot: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
