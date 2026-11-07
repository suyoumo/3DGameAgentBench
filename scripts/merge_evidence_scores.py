"""Merge independently judged evidence without hiding flips or changing run identities."""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

from app.services.evidence_contract import canonical_hash
from scripts.plan_evaluation import plan_specification, verified_plan_rows
from scripts.static_evidence_judge import aggregate_results

SCHEMA = "merged-evidence-score/v3"
VERDICTS = {"PASS", "FAIL", "UNKNOWN"}


def read_channel(path):
    path = Path(path)
    result = json.loads(path.read_text())
    identity_path = path.parent / "run-identity.json"
    if not identity_path.exists():
        raise ValueError(f"channel has no immutable run identity: {path}")
    result["run_identity"] = json.loads(identity_path.read_text())
    samples = {}
    for judgment_path in path.parent.rglob("judgment.json"):
        document = json.loads(judgment_path.read_text())
        if document.get("run_identity_sha256") != result.get("run_identity_sha256"):
            raise ValueError("saved judgment belongs to another run identity")
        prompt_path = judgment_path.parent / "prompt.txt"
        if (not prompt_path.exists() or document.get("input_prompt_sha256") !=
                hashlib.sha256(prompt_path.read_bytes()).hexdigest()):
            raise ValueError("saved judgment prompt identity mismatch")
        repeat_parts = [part for part in judgment_path.relative_to(path.parent).parts if part.startswith("repeat-")]
        if len(repeat_parts) != 1:
            raise ValueError("saved judgment has ambiguous repeat identity")
        repeat = int(repeat_parts[0].removeprefix("repeat-"))
        verdict_rows = document.get("verdicts") or [document.get("result") or {}]
        for atom in verdict_rows:
            if not atom.get("atom_id") or atom.get("verdict") not in VERDICTS:
                raise ValueError("saved judgment has an invalid atom verdict")
            key = atom["atom_id"], repeat
            if key in samples:
                raise ValueError("duplicate saved atom/repeat judgment")
            samples[key] = atom["verdict"]
    for atom in result.get("atoms", []):
        values = atom.get("verdicts", [])
        completed = 0
        for repeat, verdict in enumerate(values, 1):
            saved = samples.get((atom["atom_id"], repeat))
            if saved is not None:
                if saved != verdict:
                    raise ValueError("channel summary differs from saved judgment")
                completed += 1
        atom["completed_repeats"] = completed
        atom["judgments_completed"] = completed == len(values) and len(values) >= 2
    return result


def _check_channel(name, row, specification_sha256, plan_sha256):
    identity = row.get("run_identity")
    if not isinstance(identity, dict):
        raise ValueError(f"{name} channel requires its immutable run_identity")
    digest = identity.get("identity_sha256")
    if not digest or digest != canonical_hash({k: v for k, v in identity.items() if k != "identity_sha256"}):
        raise ValueError(f"{name} run identity hash mismatch")
    if row.get("run_identity_sha256") != digest:
        raise ValueError(f"{name} result/run identity mismatch")
    for field, value in (("specification_sha256", specification_sha256),
                         ("evaluation_plan_sha256", plan_sha256)):
        if identity.get(field) != value or row.get(field) != value:
            raise ValueError(f"{name} {field} mismatch")
    config = identity.get("effective_config") or {}
    for field in ("task", "checkpoint", "model", "judge_model"):
        if not row.get(field) or row[field] != config.get(field):
            raise ValueError(f"{name} {field} identity mismatch")
    source_hashes = identity.get("source_file_hashes")
    if not source_hashes or row.get("source_sha256") != canonical_hash(source_hashes):
        raise ValueError(f"{name} source identity mismatch")
    if row.get("source_file_hashes") != source_hashes:
        raise ValueError(f"{name} source file hashes mismatch")
    if row.get("evaluator_code_sha256") != identity.get("evaluator_code_sha256"):
        raise ValueError(f"{name} evaluator identity mismatch")
    if name != "static":
        if not row.get("evidence_sha256") or row["evidence_sha256"] != identity.get("evidence_sha256"):
            raise ValueError(f"{name} evidence identity mismatch")
        if row.get("action_plan_sha256") != identity.get("action_plan_sha256"):
            raise ValueError(f"{name} action plan identity mismatch")
    models = set(row.get("judge_models_used") or [])
    if models - {row["judge_model"]}:
        raise ValueError(f"{name} result silently mixes judge models")
    return config.get("repeats", 2)


def _channel_atoms(row):
    atoms = row.get("atoms", [])
    indexed = {atom["atom_id"]: atom for atom in atoms}
    if len(indexed) != len(atoms):
        raise ValueError("duplicate channel atom IDs")
    return indexed


def _raw_row(row, repeat_count):
    if row is None:
        return [None] * repeat_count
    values = row.get("verdicts")
    if not isinstance(values, list) or len(values) != repeat_count or any(v not in VERDICTS for v in values):
        raise ValueError("channel verdicts do not match the frozen repeat count")
    return values


def merge_round(spec, static, visual, runtime=None, plan=None, plan_sha256=None,
                specification_sha256=None):
    specification_sha256 = specification_sha256 or canonical_hash(spec)
    if plan is None:
        plan = plan_specification(spec, specification_sha256)
    if plan.get("spec_sha256") != specification_sha256:
        raise ValueError("evaluation plan is bound to a different specification")
    plan_sha256 = plan_sha256 or canonical_hash(plan)
    planned = verified_plan_rows(spec, plan)
    channels = {name: row for name, row in (("static", static), ("visual", visual), ("runtime", runtime))
                if row is not None}
    if not channels:
        raise ValueError("no evidence channels supplied")
    repeat_counts = {_check_channel(name, row, specification_sha256, plan_sha256)
                     for name, row in channels.items()}
    if len(repeat_counts) != 1 or next(iter(repeat_counts)) < 2:
        raise ValueError("channels require the same repeat count >= 2")
    repeat_count = next(iter(repeat_counts))
    anchor = next(iter(channels.values()))
    for name, row in channels.items():
        for field in ("task", "checkpoint", "model", "source_sha256"):
            if row[field] != anchor[field]:
                raise ValueError(f"cross-channel {field} mismatch")
    models = {row["judge_model"] for row in channels.values()}
    judge_policy = plan.get("judge_models_by_channel") or {}
    if len(models) > 1 and any(judge_policy.get(name) != row["judge_model"] for name, row in channels.items()):
        raise ValueError("different judges require an explicit judge_models_by_channel plan")
    indexed = {name: _channel_atoms(row) for name, row in channels.items()}
    known_ids = set(planned)
    if any(set(rows) - known_ids for rows in indexed.values()):
        raise ValueError("channel contains atoms outside the specification")
    repeats = [dict() for _ in range(repeat_count)]
    merged_atoms = []
    for parent in spec["detailed_rubrics"]["rubrics"]:
        for atom in parent["atoms"]:
            atom_id = atom["id"]
            selected_plan = planned[atom_id]
            route = selected_plan["route"]
            names = {"static_source": ["static"], "native_visual": ["visual"],
                     "runtime_state": ["runtime"], "runtime_unsupported": []}[route]
            if selected_plan["static_code_required"] and "static" not in names and names:
                names = ["static", *names]
            rows = {name: indexed.get(name, {}).get(atom_id) for name in names}
            raw = {name: _raw_row(row, repeat_count) for name, row in rows.items()}
            complete = bool(names) and all(all(v is not None for v in values) for values in raw.values())
            # Judge fallbacks must not become successful repeated observations.
            complete = complete and all(row.get("judgments_completed", False) for row in rows.values())
            stable = complete and all(len(set(values)) == 1 for values in raw.values())
            directional = complete and all(all(v in {"PASS", "FAIL"} for v in values) for values in raw.values())
            if not complete or not stable:
                verdict = "UNKNOWN"
            elif any(values[0] == "FAIL" for values in raw.values()):
                verdict = "FAIL"
            elif all(values[0] == "PASS" for values in raw.values()):
                verdict = "PASS"
            else:
                verdict = "UNKNOWN"
            reason = ("Required evidence channel is unsupported." if not names else
                      "Required repeated judgments are missing or failed." if not complete else
                      "Repeated judgments disagreed; no majority promotion." if not stable else
                      "All selected evidence requirements were combined without dropping channels.")
            for run in repeats:
                run[atom_id] = {"atom_id": atom_id, "verdict": verdict}
            merged = {"criterion_id": parent["criterion_id"], "atom_id": atom_id,
                      "dimension": atom.get("dimension"), "route": route,
                      "source": "+".join({"static": "static_source", "visual": "native_visual",
                                          "runtime": "runtime_state"}[name] for name in names) or route,
                      "static_code_required": selected_plan["static_code_required"],
                      "selected_evidence": selected_plan["selected_evidence"],
                      "verdict": verdict, "verdicts": [verdict] * repeat_count,
                      "raw_verdicts_by_channel": raw, "judgments_completed": complete,
                      "all_state_agreement": stable, "definitive_repeat_sample": directional,
                      "reasoning": reason, "channel_reasoning": {name: (row or {}).get("reasoning", "") for name, row in rows.items()}}
            scopes = {name: row["evidence_scope"] for name, row in rows.items() if row and row.get("evidence_scope")}
            if scopes:
                merged["evidence_scopes"] = scopes
                merged["evidence_scope"] = next(iter(scopes.values()))
            merged_atoms.append(merged)
    result = aggregate_results(spec, repeats)
    completed = [row for row in merged_atoms if row["judgments_completed"]]
    definitive = [row for row in completed if row["definitive_repeat_sample"]]
    result.update({"schema": SCHEMA, "task": anchor["task"], "checkpoint": anchor["checkpoint"],
                   "model": anchor["model"], "specification_sha256": specification_sha256,
                   "source_sha256": anchor["source_sha256"], "evaluation_plan_sha256": plan_sha256,
                   "admission_status": "diagnostic", "formal_ranking": False,
                   "channel_identities": {name: row["run_identity"] for name, row in channels.items()},
                   "judge_models_by_channel": {name: row["judge_model"] for name, row in channels.items()},
                   "new_game_execution": any(bool(row.get("new_game_execution") or row.get("evidence_new_game_execution")) for row in channels.values()),
                   "route_counts": dict(Counter(row["route"] for row in merged_atoms)),
                   "merged_atoms": merged_atoms, "atoms": merged_atoms,
                   "all_state_agreement": bool(completed) and len(completed) == len(merged_atoms) and all(row["all_state_agreement"] for row in completed),
                   "stability": sum(row["all_state_agreement"] for row in completed) / len(completed) if completed else None,
                   "definitive_stability": sum(row["all_state_agreement"] for row in definitive) / len(definitive) if definitive else None,
                   "completed_atoms": len(completed), "unjudged_atoms": sum(not row["judgments_completed"] and row["route"] != "runtime_unsupported" for row in merged_atoms),
                   "unsupported_atoms": sum(row["route"] == "runtime_unsupported" for row in merged_atoms)})
    return result


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--specification", type=Path, required=True)
    parser.add_argument("--static", type=Path, required=True)
    parser.add_argument("--visual", type=Path)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    spec_raw = args.specification.read_bytes()
    spec = json.loads(spec_raw.decode("utf-8-sig"))
    plan_raw = args.plan.read_bytes() if args.plan else None
    result = merge_round(spec, read_channel(args.static), read_channel(args.visual) if args.visual else None,
                         read_channel(args.runtime) if args.runtime else None,
                         json.loads(plan_raw) if plan_raw else None,
                         hashlib.sha256(plan_raw).hexdigest() if plan_raw else None,
                         hashlib.sha256(spec_raw).hexdigest())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: result[key] for key in ("task", "checkpoint", "model", "weighted_coverage", "counts", "stability")}))


if __name__ == "__main__":
    main()
