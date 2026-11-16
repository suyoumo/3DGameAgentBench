"""Generate verification/flip-proof-report.json from the replay helpers.

Run:  python3 -I verification/run_flip_proof.py   (from the deliverable root)
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DELIV = HERE.parent
ROOT = DELIV.parent
sys.path.insert(0, str(DELIV))
sys.path.insert(0, str(DELIV / "tests"))

from flip_replay import PRECEDENTS, replay, rebuild_package, simulated_votes  # noqa: E402


def as_row(name: str, result: dict, *, historical: str, expectation: str,
           matches: bool):
    d = result["decision"]
    return {
        "precedent": name,
        "atom_id": result["atom_id"],
        "spec_evidence_kinds": result["spec_evidence_kinds"],
        "atom_class": result["atom_class"],
        "package_id": result["package_id"],
        "package_sha256": result["package_sha256"],
        "package_quote_bytes": result["package_quote_bytes"],
        "replayed_votes": [
            {"vote_id": v["vote_id"], "status": v["status"],
             "failure_basis": v["failure_basis"]} for v in result["votes"]],
        "new_gate_outcome": d.outcome,
        "new_gate_reason": d.reason,
        "vote_admissions": [
            {"vote_id": a.vote_id, "admitted": a.admitted,
             "reason_code": a.reason_code, "escalate": a.escalate}
            for a in d.votes],
        "evidence_package_level": d.evidence_package_level,
        "historical_outcome": historical,
        "expected_direction": expectation,
        "direction_match": matches,
    }


def main() -> int:
    rows = []

    r115 = replay(PRECEDENTS["T115/H01"], task="T115", criterion_id="H01",
                  atom_id="T115.cp10.H01.a01")
    rows.append(as_row(
        "T115/H01 v51 (accepted dual spm-FAIL)", r115,
        historical="terminal FAIL; both code-package votes accepted by the frozen host",
        expectation="FINAL_FAIL_L1 at evidence package level 1",
        matches=(r115["decision"].outcome == "FINAL_FAIL_L1"
                 and r115["decision"].evidence_package_level == 1
                 and all(a.admitted for a in r115["decision"].votes))))

    r099 = replay(PRECEDENTS["T099/H12"], task="T099", criterion_id="H12",
                  atom_id="T099.cp10.H12.review27_cover")
    rows.append(as_row(
        "T099/H12 v65 (accepted dual spm-FAIL)", r099,
        historical="terminal FAIL; both code-package votes accepted by the frozen host",
        expectation="FINAL_FAIL_L1 at evidence package level 1",
        matches=(r099["decision"].outcome == "FINAL_FAIL_L1"
                 and r099["decision"].evidence_package_level == 1
                 and all(a.admitted for a in r099["decision"].votes))))

    pkg011 = rebuild_package(PRECEDENTS["T011/H05"], task="T011",
                             criterion_id="H05", atom_id="T011.cp6.H05.a01")
    r011 = replay(PRECEDENTS["T011/H05"], task="T011", criterion_id="H05",
                  atom_id="T011.cp6.H05.a01",
                  votes=simulated_votes(pkg011, "PASS"))
    rows.append(as_row(
        "T011/H05 v79 (code-only plan rejected invalid_scene_attempt)", r011,
        historical=("review rejection: source-only acquisition fields cannot satisfy "
                    "the {state,image} runtime contract"),
        expectation=("both PASS votes rejected invalid_scene_attempt; ESCALATE_L2"),
        matches=(r011["decision"].outcome == "ESCALATE_L2"
                 and all(not a.admitted for a in r011["decision"].votes)
                 and all(a.reason_code == "invalid_scene_attempt"
                         for a in r011["decision"].votes))))

    pkg115 = rebuild_package(PRECEDENTS["T115/H01"], task="T115",
                             criterion_id="H01", atom_id="T115.cp10.H01.a01")
    rflip = replay(PRECEDENTS["T115/H01"], task="T115", criterion_id="H01",
                   atom_id="T115.cp10.H01.a01",
                   votes=simulated_votes(pkg115, "PASS"))
    rows.append(as_row(
        "counterfactual T115 PASS flip (gate-tightening proof)", rflip,
        historical="no such vote exists (historical votes were FAIL/FAIL)",
        expectation=("hypothetical dual code-PASS must be REJECTED and escalate "
                     "-- proves the gate tightens rather than passing through"),
        matches=(rflip["decision"].outcome == "ESCALATE_L2"
                 and all(a.reason_code == "invalid_scene_attempt"
                         for a in rflip["decision"].votes))))

    report = {
        "schema": "optimization-cascade-evidence-v1/flip-proof-report v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "inputs_readonly": [str(p.relative_to(ROOT)) for p in PRECEDENTS.values()],
        "rows": rows,
        "all_directions_match": all(row["direction_match"] for row in rows),
    }
    target = HERE / "flip-proof-report.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=1),
                      encoding="utf-8")
    print(f"{'PASS' if report['all_directions_match'] else 'FAIL'} "
          f"({sum(r['direction_match'] for r in rows)}/{len(rows)} directions) -> {target}")
    return 0 if report["all_directions_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
