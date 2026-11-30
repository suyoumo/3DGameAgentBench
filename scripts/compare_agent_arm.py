"""Compare the fixed-plan arm (A) with the agent arm (B) on the same atoms.

    python scripts/compare_agent_arm.py <spec-root> <sample.json> <ab-dir>

A: the verdict the shard's own report recorded for the atom (or `missing` when the plan never
bound it). B: the verdict in `<ab-dir>/<atom>/judgment.json`, plus its two-call agreement.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

VERDICT_LINE = re.compile(r"^(?P<atom>[^\[\]]+?) \[(?P<status>PASS|FAIL|UNKNOWN)\]")


def safe_name(atom: str) -> str:
    return atom.replace("/", "_").replace("#", "_")


def fixed_arm(shard: Path, atom_id: str) -> str:
    for report in sorted(shard.glob("report*/*.json")):
        if ".specifications" in report.as_posix():
            continue
        try:
            row = (json.loads(report.read_text()).get("rounds") or [{}])[-1]
        except ValueError:
            continue
        if row.get("task_status") != "completed":
            continue
        for entry in (row.get("run") or {}).get("judge_results") or []:
            for line in (entry.get("judge_reasoning") or "").splitlines():
                match = VERDICT_LINE.match(line.strip())
                if match and match.group("atom").split("/")[0] == atom_id:
                    return match.group("status")
    return "missing"


def main() -> None:
    spec = Path(sys.argv[1])
    samples = json.loads(Path(sys.argv[2]).read_text())
    ab = Path(sys.argv[3])
    rows = []
    for sample in samples:
        shard = spec / sample["task"] / sample["model"] / "parent_shards" / sample["shard"]
        a = fixed_arm(shard, sample["atom"])
        judgment_path = ab / safe_name(sample["atom"]) / "judgment.json"
        b = agreement = None
        if judgment_path.is_file():
            judgment = json.loads(judgment_path.read_text())
            verdicts = [row.get("verdict") for row in judgment.get("verdicts") or []]
            b = verdicts[0] if verdicts else None
            agreement = judgment.get("all_state_agreement")
        rows.append({"atom": sample["atom"], "task": sample["task"], "A": a, "B": b,
                     "agreement": agreement})
    ok_a = sum(1 for row in rows if row["A"] in {"PASS", "FAIL"})
    ok_b = sum(1 for row in rows if row["B"] in {"PASS", "FAIL"})
    agree = [row for row in rows if row["agreement"] is not None]
    print(json.dumps({
        "atoms": len(rows),
        "A_judged": ok_a, "A_rate": round(ok_a / len(rows), 3) if rows else None,
        "B_judged": ok_b, "B_rate": round(ok_b / len(rows), 3) if rows else None,
        "B_agreement": round(sum(1 for row in agree if row["agreement"]) / len(agree), 3) if agree else None,
        "rows": rows}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
