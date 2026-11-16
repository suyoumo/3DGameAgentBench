"""End-to-end offline cascade drill (verification 3).

One static atom and one behavior atom walk the WHOLE cascade offline:
classify -> build+verify code package -> dual simulated judgment ->
host-gate admission -> cascade decision -> escalation routing (behavior
PASS case). Zero API, zero browser, zero credentials; artifacts land in
drills/.

Run:  python3 -I verification/run_e2e_drill.py   (deliverable root)
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DELIV = HERE.parent
sys.path.insert(0, str(DELIV))

from cascade.classify import classify_atom, gate_class  # noqa: E402
from cascade.code_package import build_code_package, verify_code_package  # noqa: E402
from cascade.gate import (  # noqa: E402
    ESCALATE_L2, FINAL_FAIL_L1, FINAL_PASS_L1, INVALID_SCENE_ATTEMPT,
    cascade_decide)
from cascade.route import route_escalation, write_escalation_record  # noqa: E402

DRILLS = DELIV / "drills"
FIXTURES = DRILLS / "_fixtures"

STATIC_ATOM = {
    "id": "DRILL.S1.check.a01", "dimension": "LOGIC", "category": "MECHANICS",
    "contract": {
        "target": {"description": "external script allowlist"},
        "conditions": ["page boot"],
        "input_or_trigger": "static inspection",
        "expected": "no script src outside ./assets/",
        "evidence": [{"kind": "source", "requirement": "cite the script tags"}],
    },
}
BEHAVIOR_ATOM = {
    "id": "DRILL.S1.throw.a01", "dimension": "LOGIC", "category": "MECHANICS",
    "contract": {
        "target": {"description": "focus-loss charge cleanup"},
        "conditions": ["round 10, aim state"],
        "input_or_trigger": "hold Space, blur window",
        "expected": "no stale charge after refocus",
        "evidence": [{"kind": "source", "requirement": "cite the input handlers"},
                     {"kind": "state", "requirement": "charge state after refocus"}],
    },
}

GAME_SOURCE = """<script src="./assets/_shared/three/build/three.min.js"></script>
<script>
window.addEventListener('keydown', function (e) {
  inputQueue.push({ type: 'down', code: e.code });
});
window.addEventListener('blur', function () {
  if (game.spaceHeld) inputQueue.push({ type: 'up', code: 'Space' });
});
function simStep() { processInput(); }
</script>
"""

QUOTES = {
    "static": ['<script src="./assets/_shared/three/build/three.min.js"></script>'],
    "behavior": ["window.addEventListener('keydown', function (e) {\n  inputQueue.push({ type: 'down', code: e.code });\n});",
                 "window.addEventListener('blur', function () {\n  if (game.spaceHeld) inputQueue.push({ type: 'up', code: 'Space' });\n});"],
}


def setup_fixtures() -> Path:
    if FIXTURES.exists():
        shutil.rmtree(FIXTURES)
    (FIXTURES / "source").mkdir(parents=True)
    (FIXTURES / "source" / "index.html").write_text(GAME_SOURCE, encoding="utf-8")
    return FIXTURES


def _ref(quote: str) -> dict:
    digest = hashlib.sha256((FIXTURES / "source" / "index.html").read_bytes()).hexdigest()
    return {"kind": "source", "path": "index.html", "sha256": digest, "quote": quote}


def drill_atom(name: str, atom: dict, quotes: list[str],
               dual_status: str, *, basis: str | None = None) -> dict:
    kinds = [entry["kind"] for entry in atom["contract"]["evidence"]]
    atom_class = classify_atom(kinds)
    package = build_code_package(
        task="DRILL", criterion_id="S1", atom_id=atom["id"], case_id="case-1",
        spec_atom=atom, source_root=FIXTURES / "source",
        source_refs=[_ref(quote) for quote in quotes],
        tests=f"Level-1 code-only analysis drill for {atom['id']}.")
    issues = verify_code_package(package, FIXTURES / "source")
    votes = [
        {"vote_id": "0001-r1", "status": dual_status, "failure_basis": basis,
         "package_id": package["package_id"],
         "package_sha256": package["package_sha256"], "package_level": 1},
        {"vote_id": "0001-r2", "status": dual_status, "failure_basis": basis,
         "package_id": package["package_id"],
         "package_sha256": package["package_sha256"], "package_level": 1},
    ]
    decision = cascade_decide(atom_class, votes, package=package)
    row = {
        "drill": name,
        "atom_id": atom["id"],
        "evidence_kinds": kinds,
        "atom_class": atom_class,
        "gate_class": gate_class(atom_class),
        "package": {"id": package["package_id"],
                    "sha256": package["package_sha256"],
                    "quote_bytes": package["quote_bytes"],
                    "verify_issues": issues},
        "dual_status": dual_status,
        "failure_basis": basis,
        "outcome": decision.outcome,
        "reason": decision.reason,
        "evidence_package_level": decision.evidence_package_level,
        "admissions": [{"vote_id": a.vote_id, "admitted": a.admitted,
                        "reason_code": a.reason_code} for a in decision.votes],
    }
    if decision.escalate:
        record = route_escalation(decision, task="DRILL", parent_id="S1",
                                  votes=votes)
        path = write_escalation_record(
            record, DRILLS / f"escalation-{name}.json")
        row["escalation_record"] = str(path.relative_to(DELIV))
    return row


def main() -> int:
    setup_fixtures()
    checks = []

    row = drill_atom("static-pass", STATIC_ATOM, QUOTES["static"], "PASS")
    checks.append(("static atom dual code PASS -> FINAL_PASS_L1",
                   row["outcome"] == FINAL_PASS_L1
                   and row["evidence_package_level"] == 1
                   and row["package"]["verify_issues"] == []))
    static_pass = row

    row = drill_atom("behavior-pass", BEHAVIOR_ATOM, QUOTES["behavior"], "PASS")
    checks.append(("behavior atom dual code PASS -> rejected+ESCALATE_L2",
                   row["outcome"] == ESCALATE_L2
                   and all(a["reason_code"] == INVALID_SCENE_ATTEMPT
                           for a in row["admissions"] if not a["admitted"])
                   and all(not a["admitted"] for a in row["admissions"])))
    behavior_pass = row

    row = drill_atom("behavior-spm-fail", BEHAVIOR_ATOM, QUOTES["behavior"],
                     "FAIL", basis="source_proven_missing")
    checks.append(("behavior atom dual spm FAIL -> FINAL_FAIL_L1 (T115/T099)",
                   row["outcome"] == FINAL_FAIL_L1
                   and row["evidence_package_level"] == 1))
    behavior_fail = row

    row = drill_atom("behavior-unknown", BEHAVIOR_ATOM, QUOTES["behavior"],
                     "UNKNOWN")
    checks.append(("behavior atom dual UNKNOWN -> ESCALATE_L2",
                   row["outcome"] == ESCALATE_L2
                   and all(a["admitted"] for a in row["admissions"])))
    behavior_unknown = row

    report = {
        "schema": "optimization-cascade-evidence-v1/e2e-drill-report v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "fully offline (zero API / zero browser / zero credentials)",
        "flow": "classify -> build+verify KB-scale code package -> dual votes "
                "-> host-gate admission -> cascade decision -> escalation record",
        "rows": [static_pass, behavior_pass, behavior_fail, behavior_unknown],
        "checks": [{"check": name, "pass": ok} for name, ok in checks],
        "kb_scale_note": {
            "static_quote_bytes": static_pass["package"]["quote_bytes"],
            "behavior_quote_bytes": behavior_pass["package"]["quote_bytes"],
            "budget": 24576,
        },
    }
    ok = all(ok for _name, ok in checks)
    report["verdict"] = "E2E_DRILL_PASS" if ok else "E2E_DRILL_FAIL"
    target = DRILLS / "e2e-drill-report.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=1),
                      encoding="utf-8")
    for name, passed in checks:
        print(f"{'PASS' if passed else 'FAIL'}  {name}")
    print(f"-> {target}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
