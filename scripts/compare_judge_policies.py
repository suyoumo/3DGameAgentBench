"""Compare a diagnostic flip recheck without replacing the original repeats."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from app.services.evidence_contract import canonical_hash

IDENTITY_FIELDS = ("judge_model", "specification_sha256", "source_sha256", "evaluator_code_sha256")
VERDICTS = ("PASS", "UNKNOWN", "FAIL")


def counts(values):
    values = list(values)
    if any(value not in VERDICTS for value in values):
        raise ValueError("Unknown verdict in policy comparison")
    return {value: values.count(value) for value in VERDICTS}



def _check_recheck_binding(previous, recheck, previous_raw):
    """Reject stale declared bindings; missing historical bindings stay unverified."""
    previous_sha = hashlib.sha256(previous_raw).hexdigest()
    declared_sha = recheck.get("previous_result_sha256")
    if declared_sha is not None and declared_sha != previous_sha:
        raise ValueError("Recheck previous_result_sha256 mismatch")
    identities = [previous.get("run_identity"), recheck.get("run_identity")]
    for identity in identities:
        if identity is None:
            continue
        if not isinstance(identity, dict) or identity.get("identity_sha256") != canonical_hash(
                {key: value for key, value in identity.items() if key != "identity_sha256"}):
            raise ValueError("Recheck run identity hash mismatch")
    if declared_sha is None or any(identity is None for identity in identities):
        return "legacy_unverified"
    baseline, actual = identities
    expected = {key: value for key, value in baseline.items() if key != "identity_sha256"}
    expected.update(purpose="static-flip-recheck", previous_result_sha256=previous_sha)
    expected["identity_sha256"] = canonical_hash(expected)
    if actual != expected:
        raise ValueError("Recheck full run identity mismatch")
    for document, identity in ((previous, baseline), (recheck, actual)):
        if document.get("run_identity_sha256") != identity["identity_sha256"]:
            raise ValueError("Recheck result/run identity mismatch")
    return "identity_bound"


def compare_policies(config):
    output = Path(config["output"]).resolve()
    previous_raw = (output / "result.json").read_bytes()
    previous = json.loads(previous_raw)
    report = {
        "schema": "flip-policy-comparison/v1", "status": "unavailable",
        **{key: previous.get(key) for key in ("task", "checkpoint", "model", *IDENTITY_FIELDS)},
        "formal_ranking": False, "new_game_execution": False,
        "provenance_status": "unverified", "binding_status": "unavailable",
        "compared_atom_count": 0, "original_verdict_counts": None,
        "original_round_verdict_counts": None, "flip_count": None,
        "recheck_verdict_counts": None, "direction_changes": [],
    }
    path = output / "flip-recheck.json"
    if not path.is_file():
        report["unavailable_reason"] = "flip-recheck.json is missing"
    else:
        recheck = json.loads(path.read_text(encoding="utf-8"))
        for key in IDENTITY_FIELDS:
            if not previous.get(key) or previous[key] != recheck.get(key):
                raise ValueError(f"Recheck identity mismatch: {key}")
        report["binding_status"] = _check_recheck_binding(previous, recheck, previous_raw)
        if report["binding_status"] == "legacy_unverified":
            report["provenance_status"] = "legacy_unverified"
        originals = {row["atom_id"]: row for row in previous["atoms"]}
        rows = recheck["atoms"]
        seen = set()
        for row in rows:
            atom_id = row["atom_id"]
            if atom_id in seen or atom_id not in originals:
                raise ValueError(f"Duplicate or unknown recheck atom: {atom_id}")
            seen.add(atom_id)
            if row["original_verdicts"] != originals[atom_id]["verdicts"]:
                raise ValueError(f"Original repeats changed: {atom_id}")
            if row["recheck"]["atom_id"] != atom_id:
                raise ValueError(f"Recheck atom identity mismatch: {atom_id}")
        repeats = [row["original_verdicts"] for row in rows]
        report.update(
            status="available", compared_atom_count=len(rows),
            original_verdict_counts=counts(v for vs in repeats for v in vs),
            original_round_verdict_counts=[counts(vs[i] for vs in repeats if i < len(vs))
                                           for i in range(max(map(len, repeats), default=0))],
            flip_count=sum(len(set(vs)) > 1 for vs in repeats),
            recheck_verdict_counts=counts(row["recheck"]["verdict"] for row in rows),
            direction_changes=[{
                "atom_id": row["atom_id"], "criterion_id": row["criterion_id"],
                "original_verdicts": row["original_verdicts"],
                "recheck_verdict": row["recheck"]["verdict"],
            } for row in rows if any(v != row["recheck"]["verdict"] for v in row["original_verdicts"])],
        )
    (output / "flip-policy-comparison.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8-sig"))
    report = compare_policies(config)
    print(json.dumps({"output": str(Path(config["output"]).resolve() / "flip-policy-comparison.json"),
                      "status": report["status"], "compared_atom_count": report["compared_atom_count"]}))


if __name__ == "__main__":
    main()
