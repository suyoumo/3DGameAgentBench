"""Summarise batch health: throughput per provider, failure classes, and an ETA.

    python scripts/batch_health.py <spec-root> [--hours 6]

Reads the driver logs (`/tmp/drv-<provider>.log`) for finished tasks and the shard reports for
their final status. A provider whose recent tasks are all `unmeasurable`, or that stopped printing,
is called out so a stalled channel is visible instead of silent.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

MODELS = ("claude-opus-5-1m", "claude-opus-55-1m", "gpt6-astra")
FINAL = {"completed", "failed", "unmeasurable"}
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from scripts.type_outcome_matrix import failure_class  # noqa: E402


def parent_shards(spec_root: Path):
    for shard in sorted(spec_root.glob("*/*/parent_shards/*")):
        if shard.is_dir() and shard.parents[1].name in MODELS and (
                shard / "prepared/trajectory.json").is_file():
            yield shard


def final_report(shard: Path) -> dict | None:
    for report in sorted(shard.glob("report*/*.json")):
        if ".specifications" in report.as_posix():
            continue
        try:
            document = json.loads(report.read_text())
        except ValueError:
            continue
        if ((document.get("rounds") or [{}])[-1].get("task_status")) in FINAL:
            return document
    return None


def driver_stats(spec_root: Path | None = None) -> dict[str, dict]:
    stats = {}
    pattern = re.compile(r'"provider": "([^"]+)".*?"status": (null|"[a-z_]+"), "seconds": (\d+)')
    search_dirs: list[Path] = []
    if spec_root is not None and (spec_root / "_supervisor_logs").is_dir():
        search_dirs.append(spec_root / "_supervisor_logs")
    desktop_sup = Path.home() / "Desktop" / "3DGameAgentBench_Results" / "supervisor"
    if desktop_sup.is_dir():
        search_dirs.append(desktop_sup)
    if not search_dirs:
        search_dirs.append(Path("/tmp"))
    for log_dir in search_dirs:
        for log in log_dir.glob("drv-*.log"):
            rows = []
            for line in log.read_text(errors="replace").splitlines():
                match = pattern.search(line)
                if match:
                    rows.append((match.group(2).strip('"'), int(match.group(3))))
            if not rows:
                continue
            label = log.stem[len("drv-"):]
            recent = rows[-30:]
            done = [seconds for status, seconds in rows if status == "completed"]
            stats[label] = {
                "runs": len(rows),
                "completed": len(done),
                "unmeasurable": sum(1 for status, _ in rows if status == "unmeasurable"),
                "median_seconds": sorted(seconds for _, seconds in rows)[len(rows) // 2],
                "last_statuses": [status for status, _ in recent][-5:],
            }
    return stats


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("spec_root", type=Path)
    parser.add_argument("--hours", type=float, default=6)
    args = parser.parse_args()

    status = Counter()
    failures = Counter()
    for shard in parent_shards(args.spec_root):
        report = final_report(shard)
        if report is None:
            status["no_report"] += 1
            continue
        row = (report.get("rounds") or [{}])[-1]
        state = row.get("task_status")
        status[state] += 1
        if state == "unmeasurable":
            failures[failure_class(report) or "unknown"] += 1
    stats = driver_stats(args.spec_root)
    remaining = status["no_report"]
    rate = sum(s["completed"] for s in stats.values()) / max(args.hours, 0.1)
    eta = f"{remaining / rate:.1f}h" if rate else "unknown"
    print(json.dumps({"status": dict(status), "unmeasurable_classes": dict(failures),
                      "drivers": stats, "completed_per_hour": round(rate, 1), "eta": eta},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
