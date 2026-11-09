"""Validate rubric readiness and diagnostic scoring quality for every evaluated task."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.plan_evaluation import plan_specification

SCHEMA = "evaluation-validation/v1"
DECISIVE = {"PASS", "FAIL"}


def load_specs(root):
    documents = [json.loads(path.read_text(encoding="utf-8-sig"))
                 for path in sorted(Path(root).rglob("*.json"))]
    return [document for document in documents if "detailed_rubrics" in document]


def load_reference(directory, model):
    atoms, parents = {}, {}
    for path in sorted(Path(directory).glob("*.score.json")):
        document = json.loads(path.read_text(encoding="utf-8-sig"))
        if document.get("schema_version") == "rubric-scoring/v1":
            for round_row in document.get("rounds", []):
                model_row = (round_row.get("models") or {}).get(model) or {}
                for parent in model_row.get("parents", []):
                    parents[(document["task_key"], round_row["round"], parent["parent_id"])] = parent.get("verdict")
                    for atom in parent.get("atoms", []):
                        atoms[atom["atom_id"]] = atom
        elif document.get("schema_version") == "formal-rubric-cp-batch/v1":
            report = (document.get("model_reports") or {}).get(model) or {}
            validated = {row["checkpoint"] for row in report.get("validated_checkpoint_results", [])}
            for round_row in (report.get("official_trajectory") or {}).get("rounds", []):
                if round_row["checkpoint"] not in validated:
                    continue
                task = document["task_key"]
                for parent in round_row.get("rubrics", []):
                    parents[(task, round_row["checkpoint"], parent["criterion_id"])] = str(parent.get("status", "")).upper()
            for checkpoint in report.get("validated_checkpoint_results", []):
                for parent in checkpoint.get("validated_results", []):
                    for diagnostic in parent.get("diagnostics", []):
                        atom_id = diagnostic.get("atom_id")
                        if not atom_id:
                            continue
                        status = diagnostic.get("status")
                        previous = atoms.get(atom_id, {}).get("verdict")
                        verdict = "FAIL" if "FAIL" in {status, previous} else status
                        atoms[atom_id] = {"verdict": verdict, "evidence": diagnostic.get("reasoning", "")}
    return atoms, parents


def atom_verdict(row):
    return row["verdicts"][0] if len(set(row["verdicts"])) == 1 else "SPLIT"


def comparison_group():
    return {"total": 0, "sample_count": 0, "current_verdicts": Counter(),
            "reference_verdicts": Counter(), "atom_confusion": Counter(),
            "false_pass_count": 0, "false_fail_count": 0}


def verdict_distribution(counts):
    result = {status: counts[status] for status in ("PASS", "FAIL", "UNKNOWN")}
    result.update({status: count for status, count in sorted(counts.items()) if status not in result})
    return result


def calibration_metrics(confusion):
    reference_support = Counter()
    for (current, expected), count in confusion.items():
        reference_support[expected] += count
    ref_fail = reference_support["FAIL"]
    predicted_pass = sum(count for (current, expected), count in confusion.items()
                         if current == "PASS" and expected in DECISIVE)
    return {"reference_support": dict(reference_support),
            "reference_fail_recall": confusion.get(("FAIL", "FAIL"), 0) / ref_fail if ref_fail else None,
            "reference_pass_precision": confusion.get(("PASS", "PASS"), 0) / predicted_pass if predicted_pass else None,
            "reference_fail_abstentions": sum(count for (current, expected), count in confusion.items()
                                             if expected == "FAIL" and current not in DECISIVE),
            "accuracy_claim_supported": False}


def comparison_report(groups):
    result = {}
    for name in sorted(groups):
        bucket = groups[name]
        confusion = bucket["atom_confusion"]
        definitive_count = sum(count for (current, expected), count in confusion.items()
                               if current in DECISIVE and expected in DECISIVE)
        agreement_count = sum(count for (current, expected), count in confusion.items()
                              if current == expected and current in DECISIVE and expected in DECISIVE)
        result[name] = {
            "total": bucket["total"], "sample_count": bucket["sample_count"],
            "current_verdicts": verdict_distribution(bucket["current_verdicts"]),
            "reference_verdicts": verdict_distribution(bucket["reference_verdicts"]),
            "definitive_sample_count": definitive_count,
            "definitive_directional_agreement": (agreement_count / definitive_count
                                                  if definitive_count else None),
            "false_pass_count": bucket["false_pass_count"],
            "false_fail_count": bucket["false_fail_count"],
            **calibration_metrics(confusion),
        }
    return result


def repeat_metrics(atom):
    raw = atom.get("raw_verdicts_by_channel")
    values = list(raw.values()) if isinstance(raw, dict) else [atom.get("verdicts", [])]
    complete = bool(atom.get("judgments_completed")) and bool(values) and all(
        len(states) >= 2 and all(state in {"PASS", "FAIL", "UNKNOWN"} for state in states)
        for states in values)
    stable = complete and all(len(set(states)) == 1 for states in values)
    definitive = complete and all(all(state in DECISIVE for state in states) for states in values)
    return complete, stable, definitive


def channel_quality(root, plans, channel):
    if root is None:
        return None
    result = {"atoms": 0, "stable": 0, "flips": [], "expected_judgments": 0,
              "successful_judgments": 0, "fully_judged_atoms": 0, "stable_judged_atoms": 0,
              "definitive_repeat_atoms": 0, "stable_definitive_atoms": 0, "judge_models": Counter(),
              "first_attempt_recorded_judgments": 0, "first_attempt_valid_judgments": 0,
              "first_attempt_fully_judged_atoms": 0, "first_attempt_stable_atoms": 0,
              "repair_assisted_repeats": 0, "repair_assisted_atoms": 0,
              "provenance_statuses": Counter(), "planned_atoms": 0}
    repeat_counts = {}
    for path in sorted(Path(root).glob("*/cp*/result.json")):
        if (path.parent / "run-identity.json").exists():
            from scripts.merge_evidence_scores import read_channel
            row = read_channel(path)
        else:
            row = json.loads(path.read_text())
            row["provenance_status"] = "legacy_unverified"
            # Historical summary flags alone cannot certify independent provider observations.
            for atom in row.get("atoms", []):
                atom.update(judgments_completed=False, completed_repeats=0,
                            first_attempt_recorded_repeats=0, first_attempt_valid_repeats=0,
                            first_attempt_judgments_completed=False, first_attempt_all_state_agreement=False,
                            repair_assisted_repeats=0)
        result["provenance_statuses"].update([row.get("provenance_status", "unverified")])
        result["judge_models"].update(row.get("judge_models_used") or ([row["judge_model"]] if row.get("judge_model") else []))
        task = row.get("task") or path.parent.parent.name
        checkpoint = row.get("checkpoint", int(path.parent.name.removeprefix("cp")))
        plan = plans.get((task, checkpoint), {})
        repeat_counts[(task, checkpoint)] = row.get("repeats", 2)
        for atom in row.get("atoms", []):
            planned = plan.get(atom["atom_id"], {})
            if channel == "static" and not (planned.get("route") == "static_source" or planned.get("static_code_required")):
                continue
            if channel == "visual" and planned.get("route") != "native_visual":
                continue
            if channel == "runtime" and planned.get("route") != "runtime_state":
                continue
            result["atoms"] += 1
            count = row.get("repeats", len(atom.get("verdicts", [])) or 2)
            complete, stable, definitive = repeat_metrics(atom)
            result["successful_judgments"] += atom.get("completed_repeats", count if complete else 0)
            result["fully_judged_atoms"] += complete
            result["stable"] += stable
            result["stable_judged_atoms"] += stable
            result["definitive_repeat_atoms"] += definitive
            result["stable_definitive_atoms"] += definitive and stable
            result["first_attempt_recorded_judgments"] += atom.get("first_attempt_recorded_repeats", 0)
            result["first_attempt_valid_judgments"] += atom.get("first_attempt_valid_repeats", 0)
            result["first_attempt_fully_judged_atoms"] += bool(atom.get("first_attempt_judgments_completed"))
            result["first_attempt_stable_atoms"] += bool(atom.get("first_attempt_all_state_agreement"))
            result["repair_assisted_repeats"] += atom.get("repair_assisted_repeats", 0)
            result["repair_assisted_atoms"] += atom.get("repair_assisted_repeats", 0) > 0
            if complete and not stable:
                result["flips"].append({"atom_id": atom["atom_id"], "verdicts": atom["verdicts"]})
    for key, plan in plans.items():
        for atom in plan.values():
            needed = (atom.get("route") == "static_source" or atom.get("static_code_required")) if channel == "static" else atom.get("route") == ("native_visual" if channel == "visual" else "runtime_state")
            if needed:
                result["expected_judgments"] += repeat_counts.get(key, 2)
                result["planned_atoms"] += 1
    completed = result["fully_judged_atoms"]
    definitive = result["definitive_repeat_atoms"]
    result["stability"] = result["stable_judged_atoms"] / completed if completed else None
    result["definitive_stability"] = result["stable_definitive_atoms"] / definitive if definitive else None
    result["fallback_atoms"] = result["atoms"] - completed
    result["missing_judgments"] = result["expected_judgments"] - result["successful_judgments"]
    result["final_stability"] = result["stability"]
    expected = result["expected_judgments"]
    first_complete = result["first_attempt_fully_judged_atoms"]
    result["first_attempt_validity_rate"] = (result["first_attempt_valid_judgments"] / expected
        if expected and result["first_attempt_recorded_judgments"] == expected else None)
    result["first_attempt_stability"] = result["first_attempt_stable_atoms"] / first_complete if first_complete else None
    result["first_attempt_pair_completion_rate"] = first_complete / result["planned_atoms"] if result["planned_atoms"] else None
    return result


def validate(merged_root, spec_root, reference_dir, model, static_root=None, visual_root=None,
             runtime_root=None, plan_root=None):
    plans = {}
    if plan_root is not None:
        for path in sorted(Path(plan_root).glob("*.json")):
            plan = json.loads(path.read_text(encoding="utf-8-sig"))
            plans[(plan["task"], plan["checkpoint"])] = {atom["atom_id"]: atom for atom in plan["atoms"]}
    else:
        for spec in load_specs(spec_root):
            first = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["id"]
            task = first.split(".")[0]
            checkpoint = int(first.split(".")[1].removeprefix("cp"))
            plan = plan_specification(spec, "")
            plans[(task, checkpoint)] = {atom["atom_id"]: atom for atom in plan["atoms"]}
    reference_atoms, reference_parents = load_reference(reference_dir, model)
    tasks = defaultdict(lambda: {"rounds": 0, "parent_counts": Counter(), "atom_counts": Counter(),
                                 "route_counts": Counter(), "stable_atoms": 0, "total_atoms": 0,
                                 "passed_weight": 0.0, "failed_weight": 0.0, "unknown_weight": 0.0,
                                 "total_weight": 0.0, "rubric_errors": 0, "rubric_warnings": 0,
                                 "risk_counts": Counter(), "expected_atoms": 0, "completed_atoms": 0,
                                 "definitive_repeat_atoms": 0, "stable_definitive_atoms": 0,
                                 "unsupported_atoms": 0, "unjudged_atoms": 0, "definitive_atoms": 0, "invalid_result_atoms": 0})
    for (task, checkpoint), plan in plans.items():
        tasks[task]["expected_atoms"] += len(plan)
        tasks[task]["unsupported_atoms"] += sum(atom["route"] == "runtime_unsupported" for atom in plan.values())
    seen_rounds = set()
    seen_atoms = set()
    atom_confusion, parent_confusion = Counter(), Counter()
    route_groups, claim_groups = defaultdict(comparison_group), defaultdict(comparison_group)
    false_pass, false_fail = [], []
    for path in sorted(Path(merged_root).glob("*/cp*/result.json")):
        row = json.loads(path.read_text())
        task, checkpoint = row["task"], row["checkpoint"]
        if (task, checkpoint) in seen_rounds:
            raise ValueError("duplicate merged task/checkpoint")
        seen_rounds.add((task, checkpoint))
        bucket = tasks[task]
        bucket["rounds"] += 1
        plan = plans.get((task, checkpoint), {})
        for atom_id, atom in plan.items():
            bucket["rubric_errors"] += bool(atom["errors"])
            bucket["rubric_warnings"] += bool(atom["warnings"])
            bucket["risk_counts"].update(atom["risks"])
        for parent in row["parents"]:
            status = parent["status"]
            weight = parent.get("weight") or 1
            bucket["parent_counts"][status] += 1
            bucket["total_weight"] += weight
            bucket[{"PASS": "passed", "FAIL": "failed", "UNKNOWN": "unknown"}[status] + "_weight"] += weight
            reference = reference_parents.get((task, checkpoint, parent["criterion_id"]))
            if reference:
                parent_confusion[(status, reference)] += 1
        for atom in row["merged_atoms"]:
            key = (task, checkpoint, atom["atom_id"])
            if key in seen_atoms or atom["atom_id"] not in plan:
                raise ValueError("duplicate or unplanned merged atom")
            seen_atoms.add(key)
            current = atom_verdict(atom)
            planned = plan.get(atom["atom_id"], {})
            route = atom.get("route") or planned.get("route")
            claim_type = planned.get("claim_type") or atom.get("claim_type") or "unspecified"
            groups = (route_groups[route or "unspecified"], claim_groups[claim_type])
            for group in groups:
                group["total"] += 1
                group["current_verdicts"][current] += 1
            bucket["atom_counts"][current] += 1
            bucket["route_counts"][route] += 1
            bucket["total_atoms"] += 1
            complete, stable, definitive_sample = repeat_metrics(atom)
            if route == "runtime_unsupported":
                complete = stable = definitive_sample = False
            bucket["definitive_atoms"] += complete and current in DECISIVE
            bucket["invalid_result_atoms"] += not complete and current in DECISIVE
            bucket["completed_atoms"] += complete
            bucket["stable_atoms"] += stable
            bucket["definitive_repeat_atoms"] += definitive_sample
            bucket["stable_definitive_atoms"] += definitive_sample and stable
            reference = reference_atoms.get(atom["atom_id"])
            if not reference:
                continue
            expected = reference["verdict"]
            atom_confusion[(current, expected)] += 1
            for group in groups:
                group["sample_count"] += 1
                group["reference_verdicts"][expected] += 1
                group["atom_confusion"][(current, expected)] += 1
            if current == "PASS" and expected in {"FAIL", "PARTIAL", "UNVERIFIABLE"}:
                false_pass.append({"atom_id": atom["atom_id"], "reference": expected,
                                   "evidence": reference.get("evidence", ""), "route": route,
                                   "current_reasoning": atom.get("reasoning", "")})
                for group in groups:
                    group["false_pass_count"] += 1
            if current == "FAIL" and expected == "PASS":
                false_fail.append({"atom_id": atom["atom_id"], "evidence": reference.get("evidence", ""),
                                   "route": route, "current_reasoning": atom.get("reasoning", "")})
                for group in groups:
                    group["false_fail_count"] += 1
    for (task, checkpoint), plan in plans.items():
        for atom_id, planned in plan.items():
            if (task, checkpoint, atom_id) in seen_atoms:
                continue
            bucket = tasks[task]
            bucket["total_atoms"] += 1
            bucket["atom_counts"]["UNKNOWN"] += 1
            bucket["route_counts"][planned["route"]] += 1
            expected = reference_atoms.get(atom_id, {}).get("verdict")
            groups = (route_groups[planned["route"]], claim_groups[planned.get("claim_type", "unspecified")])
            for group in groups:
                group["total"] += 1
                group["current_verdicts"]["UNKNOWN"] += 1
                if expected:
                    group["sample_count"] += 1
                    group["reference_verdicts"][expected] += 1
                    group["atom_confusion"][("UNKNOWN", expected)] += 1
            if expected:
                atom_confusion[("UNKNOWN", expected)] += 1
    for bucket in tasks.values():
        expected = bucket["expected_atoms"]
        completed = bucket["completed_atoms"]
        definitive_sample = bucket["definitive_repeat_atoms"]
        bucket["unjudged_atoms"] = max(0, expected - bucket["unsupported_atoms"] - completed)
        bucket["completion_rate"] = completed / expected if expected else None
        bucket["evidence_coverage"] = bucket["definitive_atoms"] / expected if expected else None
        bucket["stability"] = bucket["stable_atoms"] / completed if completed else None
        bucket["all_atom_stability"] = bucket["stable_atoms"] / expected if expected else None
        bucket["definitive_stability"] = bucket["stable_definitive_atoms"] / definitive_sample if definitive_sample else None
        measured = bucket["passed_weight"] + bucket["failed_weight"]
        bucket["weighted_coverage"] = measured / bucket["total_weight"] if bucket["total_weight"] else None
        bucket["diagnostic_score_bounds"] = ({"lower": bucket["passed_weight"] / bucket["total_weight"],
                                               "upper": (bucket["passed_weight"] + bucket["unknown_weight"]) / bucket["total_weight"]}
                                              if bucket["total_weight"] else None)
        bucket["score_on_measured_parents"] = (bucket["passed_weight"] / measured if measured else None)
    definitive = [(current, expected) for (current, expected) in atom_confusion
                  if current in DECISIVE and expected in DECISIVE]
    definitive_agreement = (sum(atom_confusion[item] for item in definitive if item[0] == item[1]) /
                            sum(atom_confusion[item] for item in definitive) if definitive else None)
    return {"schema": SCHEMA, "generated_at": datetime.now(timezone.utc).isoformat(), "model": model,
            "admission_status": "diagnostic", "formal_ranking": False,
            "tasks": tasks, "reference_comparison": {
                "atom_confusion": {f"{a}->{b}": count for (a, b), count in atom_confusion.items()},
                "parent_confusion": {f"{a}->{b}": count for (a, b), count in parent_confusion.items()},
                "definitive_atom_agreement": definitive_agreement,
                **calibration_metrics(atom_confusion),
                "false_pass": false_pass, "false_fail": false_fail,
                "by_route": comparison_report(route_groups),
                "by_claim_type": comparison_report(claim_groups)},
            "channels": {"static": channel_quality(static_root, plans, "static"),
                         "visual": channel_quality(visual_root, plans, "visual"),
                         "runtime": channel_quality(runtime_root, plans, "runtime")},
            "notes": ["Reference verdicts are calibration evidence, not absolute truth.",
                      "Group total counts merged atoms; sample_count counts reference-linked atoms; "
                      "definitive_sample_count is the directional-agreement denominator.",
                      "Directional agreement is diagnostic, not accuracy; small or empty samples do not support accuracy claims.",
                      "Stability uses completed original repeats; unsupported and missing judgments are excluded and counted separately.",
                      "Completion and evidence coverage use all planned atoms as the denominator, including unsupported atoms.",
                      "Rubric warnings require review; UNKNOWN is not a game failure."]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--merged-root", type=Path, required=True)
    parser.add_argument("--spec-root", type=Path, required=True)
    parser.add_argument("--reference-dir", type=Path, required=True)
    parser.add_argument("--model", default="opus5.5")
    parser.add_argument("--static-root", type=Path)
    parser.add_argument("--visual-root", type=Path)
    parser.add_argument("--runtime-root", type=Path)
    parser.add_argument("--plan-root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = validate(args.merged_root, args.spec_root, args.reference_dir, args.model,
                      args.static_root, args.visual_root, args.runtime_root, args.plan_root)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=dict) + "\n", encoding="utf-8")
    print(json.dumps({task: {"rounds": bucket["rounds"], "weighted_coverage": bucket["weighted_coverage"],
                             "stability": bucket["stability"]} for task, bucket in report["tasks"].items()},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
