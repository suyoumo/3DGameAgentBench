"""Acceptance report over recorded results: completion, integrity, stability, coverage, plugin effect.

Run: python scripts/acceptance_report.py --id ID [--api URL]
Reads data/acceptance/<ID>/manifest.json and runs.jsonl written by run_acceptance.py, plus each
task's terminal snapshot tasks/<task_id>.json (or GET /api/eval/<task_id> with --api), and writes
report.json and report.md beside them.

It never re-scores. Scores, verdicts and UNKNOWN causes are the ones the server published; this
module does not import the scoring, fusion or judge code, so it cannot arrive at a different
number than the run it describes. What it does compute is coverage, flip rates and set equality
over those published rows.

The four defaults and optional atomic_plugin belong to three families (legacy / scene / checkpoint). Coverage and
stability are reported per variant. The two scenery families compute their aggregate differently,
so the report puts them side by side and labels them non-comparable; it never pools them into one
figure and never ranks models.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx

from app.config import settings
from app.services.evidence_contract import (
    EXTERNAL_JUDGE_MODELS, PROTOCOL_VERSION, canonical_hash, validate_evidence_contract,
)

# checkpoint_judge publishes this vocabulary on every diagnostic row (its UNKNOWN cause axis).
CHECKPOINT_CAUSES = ("plugin", "native_reach", "evidence", "prerequisite", "specification", "test_design")
# atomic_scene publishes `unknown_reason` instead, in a different vocabulary. This is a derivation
# of that vocabulary, not an alias for the checkpoint one: the two are counted and reported apart.
ATOMIC_CAUSES = {
    "unresolved_specification": "specification",
    "unplannable_adapter_route": "native_reach",
    # This planning pass left the test unbound. Its native reachability is still unknown.
    "unplannable_capacity": "test_design",
    "unknown_prerequisite": "prerequisite",
}
ATOMIC_DEFAULT_CAUSE = "evidence"
LEGACY_CAUSE = "unreported"  # the legacy judge publishes no cause axis at all
ALL_CAUSES = (*CHECKPOINT_CAUSES, "unreported")

# Historical variant labels remain readable in archived reports. New acceptance runs emit
# only scene variants; checkpoint labels never make the retired evaluator runnable again.
FAMILIES = {"legacy": "legacy", "atomic": "scene", "atomic_plugin": "scene", "checkpoint_fresh": "checkpoint",
            "checkpoint_bound": "checkpoint"}
FAMILY_NOTE = {
    "legacy": "legacy: parent rubrics only, score = passed/judged.",
    "scene": "scene/atomic: frozen specification, atom cases aggregated per parent, score = earned weight / measured weight.",
    "checkpoint": "checkpoint: one judgment per parent from a grouped plugin start, score = earned weight / measured weight.",
}
FRESH_LOAD = "从头加载"
VERDICTS = ("PASS", "FAIL", "UNKNOWN", "EVALUATION_BLOCKED", "SPEC_UNAVAILABLE")
# Statuses the server may publish on scene_status (UNDISCOVER is the schema's spelling of UNKNOWN).
PUBLISHED_STATUSES = (*VERDICTS, "UNDISCOVER")
JUDGED = ("PASS", "FAIL")
ID_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


# ---------------------------------------------------------------- published rows -> items

def verdict(result: dict) -> str:
    """The published verdict of one judge row, never recomputed."""
    fusion = result.get("fusion") or {}
    status = fusion.get("scene_status")
    if status not in PUBLISHED_STATUSES:
        if result.get("evidence_type") == "adapter_withheld":
            return "EVALUATION_BLOCKED"
        if result.get("evidence_type") == "spec_unavailable":
            return "SPEC_UNAVAILABLE"
        status = {"pass": "PASS", "fail": "FAIL", "unknown": "UNKNOWN"}.get(result.get("status"), "UNKNOWN")
    return "UNKNOWN" if status == "UNDISCOVER" else status


def combine(statuses) -> str:
    """atomic_scene._status / checkpoint_judge.parent_status order, applied to published rows."""
    statuses = set(statuses)
    if "BLOCKED_ADAPTER" in statuses:
        statuses.add("EVALUATION_BLOCKED")
    for status in ("FAIL", "EVALUATION_BLOCKED", "UNKNOWN", "SPEC_UNAVAILABLE", "PASS"):
        if status in statuses:
            return status
    return "UNKNOWN"


def row_cause(row: dict, family: str) -> str | None:
    """The UNKNOWN cause of one diagnostic row, in that family's own vocabulary."""
    if row.get("status") != "UNKNOWN":
        return None
    if family == "checkpoint":
        cause = row.get("unknown_cause")
        return cause if cause in CHECKPOINT_CAUSES else "evidence"
    return ATOMIC_CAUSES.get(row.get("unknown_reason"), ATOMIC_DEFAULT_CAUSE)


def item_record(item_id: str, parent: str, rows: list[dict], family: str, status: str | None = None) -> dict:
    status = status or combine(row.get("status") for row in rows)
    causes = sorted({cause for cause in (row_cause(row, family) for row in rows) if cause})
    starts = sorted({row.get("start") for row in rows}, key=lambda start: (start is not None, start or ""))
    contracts = [row["evidence_contract"] for row in rows if row.get("evidence_contract")]
    modes = sorted({contract.get("evaluation_mode", "invalid") for contract in contracts})
    return {"id": item_id, "parent": parent, "status": status, "unknown_causes": causes,
            "primary_cause": causes[0] if causes else None, "starts": starts,
            "evaluation_mode": modes[0] if len(modes) == 1 else "mixed" if modes else "unreported",
            "evidence_methods": sorted({contract.get("evidence_method", "invalid") for contract in contracts}),
            "admission_statuses": sorted({contract.get("admission_status", "missing") for contract in contracts})}


def run_items(run: dict, variant: str) -> dict[str, dict]:
    """Item rows from the diagnostics each evaluator already published. Nothing is inferred."""
    family = FAMILIES[variant]
    atomic = variant in {"atomic", "atomic_plugin"}
    items: dict[str, dict] = {}
    for result in run.get("judge_results") or []:
        fusion = result.get("fusion") or {}
        rows = fusion.get("diagnostics") or []
        parent = result.get("criterion_id")
        if variant == "legacy":
            items[parent] = item_record(parent, parent, [], family, verdict(result))
        elif atomic:
            groups: dict[str, list[dict]] = {}
            for row in rows:
                groups.setdefault(row.get("atom_id") or row["id"], []).append(row)
            for item_id, group in groups.items():
                items[item_id] = item_record(item_id, parent, group, family)
                if variant == "atomic_plugin":
                    # Preserve the published case diagnostics and evidence links; never synthesize a grade.
                    items[item_id]["cases"] = group
        else:
            # checkpoint_judge publishes exactly one diagnostic per parent criterion.
            for row in rows:
                items[row["id"]] = item_record(row["id"], parent, [row], family)
    return items


def criterion_weights(criteria: list[dict]) -> dict[str, float]:
    """effective_weight: a missing or null weight counts as 1."""
    return {row["id"]: 1.0 if row.get("weight") is None else float(row["weight"]) for row in criteria}


def coverage(items: dict[str, dict], expected: set[str], weights: dict[str, float], *, unpublished_parents=()) -> dict:
    judged = [record for record in items.values() if record["status"] in JUDGED]
    by_parent: dict[str, list[str]] = {}
    for record in items.values():
        by_parent.setdefault(record["parent"], []).append(record["status"])
    parents_judged = {parent for parent, statuses in by_parent.items() if combine(statuses) in JUDGED}
    spec_missing = set(unpublished_parents) | {
        parent for parent, statuses in by_parent.items() if combine(statuses) == "SPEC_UNAVAILABLE"}
    total_weight = sum(weights.values())
    return {
        "items_total": len(expected) or len(items),
        "items_judged": sum(1 for item_id in items if item_id in expected and items[item_id]["status"] in JUDGED),
        "item_coverage": (sum(1 for item_id in items if item_id in expected and items[item_id]["status"] in JUDGED)
                          / len(expected)) if expected else None,
        "parents_total": len(weights),
        "parents_judged": len(parents_judged),
        "parent_coverage": len(parents_judged) / len(weights) if weights else None,
        "weight_judged": sum(weights.get(parent, 1.0) for parent in parents_judged),
        "weight_coverage": (sum(weights.get(parent, 1.0) for parent in parents_judged) / total_weight
                            if total_weight else None),
        "spec_unavailable_weight": (sum(weights.get(parent, 1.0) for parent in spec_missing) / total_weight
                                    if total_weight else None),
        "unknown_by_cause": {cause: sum(1 for record in items.values() if record["primary_cause"] == cause)
                             for cause in ALL_CAUSES},
        "blocked_adapter": sum(1 for record in items.values() if record["status"] == "EVALUATION_BLOCKED"),
        "unexpected_items": sorted(set(items) - expected) if expected else [],
        "missing_items": sorted(expected - set(items)) if expected else [],
    }


# ---------------------------------------------------------------- record checks

def exclusion(row: dict, task: dict | None) -> str | None:
    """None when the run counts; otherwise why it is listed but kept out of every denominator."""
    if not row.get("task_id"):
        return row.get("error") or "not submitted"
    if task is None:
        return row.get("polling_error") or "no terminal task snapshot"
    run = (task.get("runs") or [{}])[0]
    metrics = run.get("metrics") or {}
    if task.get("status") != "completed" or run.get("status") != "completed":
        return (run.get("error") or (metrics.get("evaluation_attempt") or {}).get("error")
                or row.get("polling_error") or f"task {task.get('status')}, run {run.get('status')}")
    return None


def mode_statistics(items: dict[str, dict]) -> dict:
    counts = {}
    for record in items.values():
        mode = record["evaluation_mode"]
        counts[mode] = counts.get(mode, 0) + 1
    total = sum(counts.values())
    return {"counts": counts,
            "ratios": {mode: count / total for mode, count in counts.items()} if total else {}}


def merged_mode_statistics(summaries: list[dict]) -> dict:
    counts = {}
    for summary in summaries:
        for mode, count in summary["evaluation_modes"]["counts"].items():
            counts[mode] = counts.get(mode, 0) + count
    total = sum(counts.values())
    return {"counts": counts,
            "ratios": {mode: count / total for mode, count in counts.items()} if total else {}}


def contract_integrity(manifest: dict, task: dict, metrics: dict) -> list[str]:
    expected_version = manifest.get("evidence_contract_version")
    if not expected_version:
        return []
    evidence = metrics.get("scene_evidence") or {}
    if evidence.get("evidence_contract_version") != expected_version:
        return [f"scene evidence contract {evidence.get('evidence_contract_version')!r} differs from {expected_version!r}"]
    problems = []
    if evidence.get("protocol_version") != PROTOCOL_VERSION:
        problems.append("scene evidence uses a different scoring protocol")
    for key, want in (("judge_harness", manifest.get("judge_harness")),
                      ("reasoning_effort", manifest.get("reasoning_effort"))):
        if evidence.get(key) != want:
            problems.append(f"scene evidence {key} {evidence.get(key)!r} differs from planned {want!r}")
    actual_model, transport = evidence.get("judge_model"), evidence.get("judge_transport")
    harness = manifest.get("judge_harness", "")
    if harness.startswith(("deepseek-api+", "stepfun-api+")):
        expected_model = harness.split("+", 1)[1]
        if actual_model != expected_model:
            problems.append(f"judge_model {actual_model!r} differs from harness model {expected_model!r}")
    elif transport in EXTERNAL_JUDGE_MODELS:
        expected_model = EXTERNAL_JUDGE_MODELS[transport]
        # Earlier accepted records used the full bridge identity as the model name.
        if actual_model not in {expected_model, transport}:
            problems.append(f"judge_model {actual_model!r} differs from external judge model {expected_model!r}")
    elif transport:
        if actual_model != transport:
            problems.append("external judge transport/model identity is inconsistent")
    elif harness.startswith("codex+"):
        expected_model = harness.split("+", 1)[1]
        if actual_model != expected_model:
            problems.append(f"judge_model {actual_model!r} differs from harness model {expected_model!r}")
    elif not actual_model:
        problems.append("scene evidence is missing the actual judge_model")
    if evidence.get("execution_status") != "completed" or evidence.get("admission_status") != "accepted":
        problems.append("scene execution/admission is not completed+accepted")
    if evidence.get("spec_sha256") != manifest.get("rubric_specification_sha256"):
        problems.append("scene evidence specification hash differs from the frozen manifest")
    source_fingerprint = canonical_hash(manifest.get("source_hashes") or {})
    if evidence.get("source_fingerprint_sha256") != source_fingerprint:
        problems.append("scene evidence source fingerprint differs from the frozen source")
    for key in ("plan_sha256", "runtime_sha256", "evaluator_code_sha256"):
        if not evidence.get(key):
            problems.append(f"scene evidence is missing {key}")
    expected_code = manifest.get("evaluation_code_hashes") or {}
    for name, sha in (evidence.get("evaluator_code_hashes") or {}).items():
        if name in expected_code and expected_code[name] != sha:
            problems.append(f"evaluator code changed for {name}")
    for result in (task.get("runs") or [{}])[0].get("judge_results") or []:
        for diagnostic in (result.get("fusion") or {}).get("diagnostics") or []:
            contract = diagnostic.get("evidence_contract")
            item_id = diagnostic.get("id") or diagnostic.get("atom_id") or "unknown"
            if contract is None:
                problems.append(f"{item_id}: missing evidence contract/admission status")
                continue
            try:
                validate_evidence_contract(contract, expected_protocol=PROTOCOL_VERSION)
            except (TypeError, ValueError) as error:
                problems.append(f"{item_id}: invalid evidence contract: {error}")
                continue
            for key, want in (("spec_sha256", manifest.get("rubric_specification_sha256")),
                              ("source_sha256", source_fingerprint),
                              ("plan_sha256", evidence.get("plan_sha256")),
                              ("runtime_sha256", evidence.get("runtime_sha256")),
                              ("evaluator_code_sha256", evidence.get("evaluator_code_sha256")),
                              ("judge_model", evidence.get("judge_model")),
                              ("judge_harness", manifest.get("judge_harness")),
                              ("reasoning_effort", manifest.get("reasoning_effort"))):
                if contract.get(key) != want:
                    problems.append(f"{item_id}: {key} differs from the frozen evaluation")
            if contract.get("observed_verdict") != diagnostic.get("status"):
                problems.append(f"{item_id}: observed verdict differs from the published diagnostic")
            if contract.get("evidence_refs") != diagnostic.get("evidence_refs"):
                problems.append(f"{item_id}: evidence refs differ from the published diagnostic")
            if diagnostic.get("status") in JUDGED and contract.get("admission_status") != "accepted":
                problems.append(f"{item_id}: non-accepted verdict cannot enter formal results")
            expected_execution = "blocked_adapter" if diagnostic.get("status") == "BLOCKED_ADAPTER" else "completed"
            if contract.get("execution_status") != expected_execution:
                problems.append(f"{item_id}: execution status is inconsistent with the observed verdict")
            expected_coverage = 1.0 if diagnostic.get("status") in JUDGED else 0.0
            if contract.get("coverage") != expected_coverage:
                problems.append(f"{item_id}: coverage is inconsistent with the observed verdict")
    return problems


def integrity(row: dict, task: dict, manifest: dict, metrics: dict) -> tuple[list[str], list[str]]:
    """Compare what the server published against what the plan froze. Returns (problems, notes)."""
    problems, notes = [], []
    mode = metrics.get("scoring_mode")
    if mode != row["scoring_mode"]:
        problems.append(f"scoring_mode {mode!r} differs from the planned {row['scoring_mode']!r}")
    published_spec = task.get("rubric_specification_sha256")
    if row["variant"] in {"atomic", "atomic_plugin"}:
        if published_spec != manifest.get("rubric_specification_sha256"):
            problems.append(f"specification hash {published_spec!r} differs from "
                            f"{manifest.get('rubric_specification_sha256')!r}")
        if not (metrics.get("scene_evidence") or {}).get("rubric_specification_sha256"):
            problems.append("scene evidence does not record the specification hash it evaluated")
        problems.extend(contract_integrity(manifest, task, metrics))
    elif published_spec is not None:
        problems.append(f"server recorded a frozen specification ({published_spec}) for a rubric-level variant")
    binding = metrics.get("checkpoint_binding")
    if row["variant"] in {"checkpoint_bound", "atomic_plugin"}:
        planned = manifest.get("checkpoint_binding") or {}
        if not isinstance(binding, dict) or binding.get("job_id") != planned.get("job_id"):
            problems.append("checkpoint binding job differs from the planned plugin job")
        elif binding.get("attempt_id") != planned.get("attempt_id"):
            problems.append("checkpoint binding attempt differs from the planned attempt")
        evidence = ((metrics.get("scene_evidence") or {}).get("atomic_plugin") or {}
                    if row["variant"] == "atomic_plugin" else
                    (metrics.get("checkpoint_evidence") or {}).get("start_binding") or {})
        if not evidence:
            problems.append("the bound run published no start binding")
        else:
            for key, want in (("plugin_job", planned.get("job_id")), ("plugin_attempt", planned.get("attempt_id"))):
                if evidence.get(key) != want:
                    problems.append(f"published start binding {key} {evidence.get(key)!r} differs from {want!r}")
        if row["variant"] == "atomic_plugin":
            if not isinstance(binding, dict) or binding.get("case_policies") != manifest.get("atomic_case_policies"):
                problems.append("atomic case policies differ from the frozen host policies")
            for key, want in (("policies_sha256", manifest.get("atomic_case_policies_sha256")),
                              ("specification_sha256", manifest.get("rubric_specification_sha256")),
                              ("plugin_id", (manifest.get("checkpoint_binding_identity") or {}).get("plugin_id"))):
                if evidence.get(key) != want:
                    problems.append(f"published atomic plugin {key} differs from the frozen binding")
            expected_source = (manifest.get("checkpoint_binding_identity") or {}).get("plugin_source_sha256")
            if expected_source is not None and evidence.get("source_sha256") != expected_source:
                problems.append("published atomic plugin source differs from the frozen game snapshot")
        # The checkpoint tally is the server's own; re-deriving it from the published rows must agree.
        evidence_unknown = ((metrics.get("checkpoint_evidence") or {}).get("unknown_causes")
                            if row["variant"] == "checkpoint_bound" else None)
        if isinstance(evidence_unknown, dict):
            derived = {cause: 0 for cause in CHECKPOINT_CAUSES}
            for result in (task.get("runs") or [{}])[0].get("judge_results") or []:
                for diagnostic in (result.get("fusion") or {}).get("diagnostics") or []:
                    cause = row_cause(diagnostic, "checkpoint")
                    if cause in derived:
                        derived[cause] += 1
            if {key: value for key, value in evidence_unknown.items() if key in derived} != derived:
                problems.append(f"published unknown_causes {evidence_unknown} differ from the published "
                                f"diagnostics ({derived})")
    elif binding:
        problems.append("server recorded a checkpoint binding for an unbound variant")
    if row["variant"] == "legacy":
        for key in ("scene_evidence", "checkpoint_evidence"):
            if metrics.get(key) is not None:
                notes.append(f"legacy run also carries {key}")
    return problems, notes


def run_summary(row: dict, task: dict | None, manifest: dict, weights: dict[str, float]) -> dict:
    reason = exclusion(row, task)
    task = task or {}
    run = (task.get("runs") or [{}])[0]
    metrics = run.get("metrics") or {}
    evidence = metrics.get("checkpoint_evidence") or {}
    atomic_plugin = (metrics.get("scene_evidence") or {}).get("atomic_plugin") or {}
    start_binding = atomic_plugin if row["variant"] == "atomic_plugin" else evidence.get("start_binding") or {}
    summary = {"order": row["order"], "variant": row["variant"], "repeat": row["repeat"],
               "family": FAMILIES[row["variant"]], "scoring_mode": row["scoring_mode"],
               "task_id": row.get("task_id"), "run_id": run.get("id", row.get("run_id")),
               "task_status": task.get("status", row.get("task_status")), "run_status": run.get("status"),
               "score": run.get("score"), "included": reason is None, "excluded_reason": reason,
               "scoring_mode_recorded": metrics.get("scoring_mode"),
               "rubric_specification_sha256": task.get("rubric_specification_sha256"),
               "binding_id": start_binding.get("binding_id"),
               "binding_job": (metrics.get("checkpoint_binding") or {}).get("job_id"),
               "binding_attempt": (metrics.get("checkpoint_binding") or {}).get("attempt_id"),
               "binding_applied": bool(start_binding.get("binding_id")),
               "atomic_plugin": atomic_plugin if row["variant"] == "atomic_plugin" else None,
               "starts": sorted({group.get("start") for group in evidence.get("groups") or []},
                                key=lambda start: (start is not None, start or "")),
               "elapsed_s": row.get("elapsed_s"),
               "integrity_problems": [], "integrity_notes": [],
               "items": {}, "coverage": None}
    if reason is not None:
        return summary
    summary["integrity_problems"], summary["integrity_notes"] = integrity(row, task, manifest, metrics)
    expected = set((manifest.get("expected_item_ids") or {}).get(
        "atoms" if row["variant"] in {"atomic", "atomic_plugin"} else "rubrics") or [])
    summary["items"] = run_items(run, row["variant"])
    if row["variant"] == "atomic_plugin":
        selected = {(item.get("atom_id"), item.get("case_id")): item.get("start")
                    for item in atomic_plugin.get("case_starts") or []}
        for item in summary["items"].values():
            item["selected_case_starts"] = [{"case_id": case.get("case_id"),
                                             "start": selected.get((case.get("atom_id"), case.get("case_id")))}
                                            for case in item["cases"]]
            item["starts"] = sorted({case["start"] for case in item["selected_case_starts"]},
                                    key=lambda start: (start is not None, start or ""))
        summary["starts"] = sorted({start for item in summary["items"].values() for start in item["starts"]},
                                   key=lambda start: (start is not None, start or ""))
    # Unpublished parents have no atomic diagnostics and therefore no item rows.
    unpublished = {r["criterion_id"] for r in run.get("judge_results") or [] if verdict(r) == "SPEC_UNAVAILABLE"}
    summary["coverage"] = coverage(summary["items"], expected, weights, unpublished_parents=unpublished)
    summary["evaluation_modes"] = mode_statistics(summary["items"])
    if manifest.get("evidence_contract_version") and (
            summary["coverage"]["item_coverage"] is None or summary["coverage"]["item_coverage"] < 0.60):
        problems = "judged item coverage below 0.60 cannot be admitted as complete"
        summary["integrity_problems"].append(problems)
    return summary


# ---------------------------------------------------------------- per-variant statistics

def mean(values) -> float | None:
    values = [value for value in values if value is not None]
    return statistics.fmean(values) if values else None


def stability(runs: list[dict], expected: set[str]) -> dict:
    """Repeat-to-repeat agreement over published item verdicts of one variant."""
    if not runs:
        return {"runs": 0, "repeats": [], "attempted_equal": None, "matches_expected": None,
                "differing_ids": [], "flip_rate": None, "flipped": [], "common": 0,
                "cause_changes": [], "judged_equal": None, "judged_jaccard": None,
                "scores": [], "score_spread": None}
    repeats = [run["repeat"] for run in runs]
    sets = [set(run["items"]) for run in runs]
    differing = sorted(set().union(*sets) - set.intersection(*sets)) if runs else []
    attempted_equal = all(item_set == sets[0] for item_set in sets)
    common = set.intersection(*sets) if runs else set()
    flipped = []
    for item_id in sorted(common):
        statuses = [run["items"][item_id]["status"] for run in runs]
        if len(set(statuses)) > 1:
            flipped.append({"id": item_id, "statuses": statuses})
    cause_changes = []
    for item_id in sorted(common):
        causes = [run["items"][item_id]["primary_cause"] for run in runs]
        if len(set(causes)) > 1:
            cause_changes.append({"id": item_id, "causes": causes})
    judged_sets = [{item_id for item_id, record in run["items"].items() if record["status"] in JUDGED}
                   for run in runs]
    union = set().union(*judged_sets)
    judged_jaccard = (len(set.intersection(*judged_sets)) / len(union)) if union else None
    scores = [run["score"] for run in runs]
    known = [score for score in scores if score is not None]
    return {
        "runs": len(runs), "repeats": repeats,
        "attempted_equal": attempted_equal,
        # Every repeat must attempt the planned set: the first one matching while another adds
        # an item is a coverage drift, not a match.
        "matches_expected": all(item_set == expected for item_set in sets) if expected else None,
        "differing_ids": differing,
        "common": len(common),
        "flipped": flipped,
        # A single run cannot flip: 0.0 there would read as perfect stability.
        "flip_rate": (len(flipped) / len(common)) if common and len(runs) >= 2 else None,
        "cause_changes": cause_changes,
        "judged_equal": all(judged == judged_sets[0] for judged in judged_sets),
        "judged_jaccard": judged_jaccard,
        "scores": scores,
        "score_spread": (max(known) - min(known)) if len(known) >= 2 else None,
    }


def variant_summary(variant: str, rows: list[dict], summaries: list[dict], expected: set[str]) -> dict:
    # Filter by variant before anything is counted: an unfiltered list makes every variant
    # report the whole batch's completed runs and compares repeats across variants.
    included = [summary for summary in summaries if summary["included"] and summary["variant"] == variant]
    planned = [row for row in rows if row["variant"] == variant]
    covers = [summary["coverage"] for summary in included if summary["coverage"]]
    return {
        "variant": variant, "family": FAMILIES[variant],
        "scoring_mode": planned[0]["scoring_mode"] if planned else None,
        "planned": len(planned), "completed": len(included),
        "excluded": [{"order": summary["order"], "repeat": summary["repeat"],
                      "reason": summary["excluded_reason"]}
                     for summary in summaries if not summary["included"] and summary["variant"] == variant],
        "integrity_problems": [{"order": summary["order"], "repeat": summary["repeat"], "problem": problem}
                               for summary in included for problem in summary["integrity_problems"]],
        "item_coverage_mean": mean(c["item_coverage"] for c in covers),
        "parent_coverage_mean": mean(c["parent_coverage"] for c in covers),
        "weight_coverage_mean": mean(c["weight_coverage"] for c in covers),
        "spec_unavailable_weight_mean": mean(c["spec_unavailable_weight"] for c in covers),
        "unknown_by_cause_mean": {cause: mean(c["unknown_by_cause"][cause] for c in covers) or 0
                                  for cause in ALL_CAUSES},
        "blocked_adapter_mean": mean(c["blocked_adapter"] for c in covers),
        "evaluation_modes": merged_mode_statistics(included),
        "binding_applied": [summary["binding_applied"] for summary in included
                            if variant in {"checkpoint_bound", "atomic_plugin"}],
        "binding_ids": sorted({summary["binding_id"] for summary in included if summary["binding_id"]}),
        "starts": sorted({start for summary in included for start in summary["starts"]},
                         key=lambda start: (start is not None, start or "")),
        "score_mean": mean(summary["score"] for summary in included),
        "stability": stability(included, expected),
    }


def plugin_effect(fresh_runs: list[dict], bound_runs: list[dict]) -> dict:
    """What a frozen plugin start changed: items that were UNKNOWN(native_reach) and are now judged.

    Takes the included run summaries themselves, not the per-variant aggregates: the comparison is
    per item, and an aggregate never carries item records.
    """
    off_runs = [run for run in fresh_runs if run]
    on_runs = [run for run in bound_runs if run]
    if not off_runs or not on_runs:
        return {"available": False, "moved": 0, "still_unknown": 0, "regressed": 0, "rows": [],
                "binding_consistent": None, "unbound_items_judged": None}
    off, on = off_runs[0], on_runs[0]
    rows, moved, still, regressed = [], 0, 0, 0
    for item_id in sorted(set(off["items"]) & set(on["items"])):
        was = off["items"][item_id]
        now = on["items"][item_id]
        reach_gap = was["status"] == "UNKNOWN" and "native_reach" in was["unknown_causes"]
        is_moved = reach_gap and now["status"] in JUDGED
        moved += is_moved
        still += reach_gap and now["status"] == "UNKNOWN"
        regressed += was["status"] in JUDGED and now["status"] not in JUDGED
        if reach_gap or is_moved:
            rows.append({"id": item_id, "start": ", ".join(start or FRESH_LOAD for start in now["starts"]),
                         "off": was["status"], "on": now["status"], "moved": is_moved})
    # Items with no bound start must still be evaluated by a plain fresh load.
    unbound = [record for run in on_runs for record in run["items"].values()
               if all(start is None for start in record["starts"])]
    return {
        "available": True, "moved": moved, "still_unknown": still, "regressed": regressed, "rows": rows,
        "binding_consistent": len({run["binding_id"] for run in on_runs}) == 1 and all(
            run["binding_applied"] for run in on_runs),
        "unbound_items": len(unbound),
        "unbound_items_judged": (sum(1 for record in unbound if record["status"] in JUDGED) / len(unbound)
                                 if unbound else None),
    }


# ---------------------------------------------------------------- report

def build_report(manifest: dict, rows: list[dict], tasks: dict, *, report_id: str, source: str) -> dict:
    weights = criterion_weights(manifest.get("criteria") or [])
    variants = manifest.get("variants") or []
    summaries = [run_summary(row, tasks.get(row.get("task_id") or ""), manifest, weights) for row in rows]
    summary_by_variant = {variant: variant_summary(
        variant, rows, summaries,
        set((manifest.get("expected_item_ids") or {}).get(
            "atoms" if variant in {"atomic", "atomic_plugin"} else "rubrics") or []))
        for variant in variants}
    completed = [summary for summary in summaries if summary["included"]]
    families = {}
    for variant in variants:
        families.setdefault(FAMILIES[variant], []).append(variant)
    comparable = {family: members for family, members in families.items() if len(members) > 1}
    report = {
        "id": report_id, "source": source, "root": manifest.get("root"), "entry": manifest.get("entry"),
        "repeats": manifest.get("repeats"),
        "judge_harness": manifest.get("judge_harness"), "progress_harness": manifest.get("progress_harness"),
        "evidence_contract_version": manifest.get("evidence_contract_version"),
        "rubric_specification_sha256": manifest.get("rubric_specification_sha256"),
        "rubric_specification_harness": manifest.get("rubric_specification_harness"),
        "checkpoint_binding_identity": manifest.get("checkpoint_binding_identity"),
        "atomic_case_policies_sha256": manifest.get("atomic_case_policies_sha256"),
        "unsupported_combinations": manifest.get("unsupported_combinations") or [],
        "planned": len(rows), "completed": len(completed), "excluded": len(rows) - len(completed),
        "completion": {
            "every_variant_completed": all(summary_by_variant[variant]["completed"] > 0 for variant in variants
                                           if any(row["variant"] == variant for row in rows)),
            "per_variant": {variant: {"planned": summary_by_variant[variant]["planned"],
                                      "completed": summary_by_variant[variant]["completed"]}
                            for variant in variants},
            "binding_applied": summary_by_variant.get("checkpoint_bound", {}).get("binding_applied") or [],
            "atomic_plugin_binding_applied": summary_by_variant.get("atomic_plugin", {}).get("binding_applied") or [],
            "integrity_problems": sum(len(summary_by_variant[variant]["integrity_problems"]) for variant in variants),
        },
        "evaluation_modes": merged_mode_statistics(completed),
        "families": {family: members for family, members in families.items()},
        "comparable_within": comparable,
        "variants": [summary_by_variant[variant] for variant in variants],
        "plugin_effect": plugin_effect(
            [summary for summary in completed if summary["variant"] == "checkpoint_fresh"],
            [summary for summary in completed if summary["variant"] == "checkpoint_bound"])
        if {"checkpoint_fresh", "checkpoint_bound"} <= set(variants) else {"available": False},
        "atomic_plugin_effect": plugin_effect(
            [summary for summary in completed if summary["variant"] == "atomic"],
            [summary for summary in completed if summary["variant"] == "atomic_plugin"])
        if ({"atomic", "atomic_plugin"} <= set(variants)
            and not any(summary["integrity_problems"] for summary in completed
                        if summary["variant"] in {"atomic", "atomic_plugin"})) else {"available": False},
        "runs": [{key: value for key, value in summary.items() if key != "items"} for summary in summaries],
        "items": {str(summary["order"]): summary["items"] for summary in summaries if summary["included"]},
    }
    return report


def pct(value) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def number(value) -> str:
    return "n/a" if value is None else f"{value:g}"


def mode_text(statistics: dict) -> str:
    return ", ".join(f"{mode}={statistics['ratios'][mode]:.1%} ({count})"
                     for mode, count in sorted(statistics["counts"].items())) or "n/a"


def yes(value) -> str:
    return "n/a" if value is None else "yes" if value else "no"


def cell(value) -> str:
    """One markdown table cell: recorded error text may hold pipes or newlines."""
    return "—" if value is None else " ".join(str(value).split()).replace("|", "\\|")


def counts(values: dict | None) -> str:
    if not values:
        return "—"
    return ", ".join(f"{cause}={count:g}" for cause, count in values.items() if count) or "0"


def table(header: list[str], body: list[list[str]]) -> list[str]:
    return ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header),
            *("| " + " | ".join(row) + " |" for row in body)]


def start_text(starts) -> str:
    return ", ".join(FRESH_LOAD if start is None else start for start in starts) or "—"


def render_markdown(report: dict) -> str:
    completion = report["completion"]
    lines = [f"# Acceptance report: {report['id']}", "",
             f"Game `{report['root']}` entry `{report['entry']}` · source: {report['source']}", "",
             f"Judge `{report['judge_harness']}` · progress `{report['progress_harness']}` · repeats "
             f"{report['repeats']} · specification `{report['rubric_specification_sha256'] or '—'}`"
             f" (decomposed by {report['rubric_specification_harness'] or '—'})", "",
             "Scores and verdicts are the recorded ones. This report reads published rows; it never "
             "re-scores and never ranks models."]

    lines += ["", "## Unsupported combinations", ""]
    lines += ([f"- **{item['name']}** (`{item.get('legacy_label', '—')}`): {item['reason']}" for item in
               report["unsupported_combinations"]] or ["None declared."])
    lines += ["", "These are refused rather than mapped onto another scoring mode."]

    lines += ["", "## 1. Run completion", "",
              f"- Planned runs: {report['planned']}; completed: {report['completed']}; excluded: {report['excluded']}",
              f"- Every configured variant completed at least once: {yes(completion['every_variant_completed'])}",
              f"- Integrity problems: {completion['integrity_problems']}"]
    lines += [f"- Plugin binding applied on every bound run: {yes(all(completion['binding_applied']))}"
              if completion["binding_applied"] else "- Plugin binding: not planned"]
    lines += ["", *table(["Variant", "Family", "Scoring mode", "Planned", "Completed", "Excluded", "Binding", "Score mean"],
                         [[v["variant"], v["family"], cell(v["scoring_mode"]), str(v["planned"]), str(v["completed"]),
                           str(len(v["excluded"])),
                           ", ".join(str(flag) for flag in v["binding_applied"]) or "—",
                           number(v["score_mean"])] for v in report["variants"]])]
    excluded = [run for run in report["runs"] if not run["included"]]
    lines += ["", "Excluded runs:", ""]
    lines += table(["#", "Variant", "Repeat", "Reason"],
                   [[str(run["order"]), run["variant"], str(run["repeat"]), cell(run["excluded_reason"])]
                    for run in excluded]) if excluded else ["None."]

    lines += ["", "## 2. Integrity", ""]
    problems = [(v["variant"], item) for v in report["variants"] for item in v["integrity_problems"]]
    if problems:
        lines += table(["Variant", "Run", "Problem"],
                       [[variant, f"#{item['order']} r{item['repeat']}", cell(item["problem"])]
                        for variant, item in problems])
    else:
        lines += ["Every included run published the planned scoring mode, the planned specification hash or "
                  "binding, and the expected item set."]
    lines += ["", *table(["#", "Variant", "r", "Task", "Mode recorded", "Spec hash", "Binding",
                          "Items", "Unexpected", "Missing"],
                         [[str(run["order"]), run["variant"], str(run["repeat"]), cell(run["task_id"]),
                           cell(run["scoring_mode_recorded"]), cell((run["rubric_specification_sha256"] or "—")[:12]),
                           cell(run["binding_id"]), f"{run['coverage']['items_judged']}/{run['coverage']['items_total']}"
                           if run["coverage"] else "—",
                           str(len(run["coverage"]["unexpected_items"])) if run["coverage"] else "—",
                           str(len(run["coverage"]["missing_items"])) if run["coverage"] else "—"]
                          for run in report["runs"] if run["included"]])]

    lines += ["", "## 3. Stability", ""]
    for variant in report["variants"]:
        steady = variant["stability"]
        repeats = [f"r{n}" for n in steady["repeats"]]
        differing = f"; differing: {', '.join(steady['differing_ids'])}" if steady["differing_ids"] else ""
        rate = (f"{len(steady['flipped'])}/{steady['common']} = {pct(steady['flip_rate'])}"
                if steady["flip_rate"] is not None else
                "n/a (fewer than 2 included runs)" if steady["runs"] < 2 else "n/a (no common items)")
        lines += ["", f"### {variant['variant']} ({variant['family']})", "",
                  f"- Attempted item sets equal across repeats: {yes(steady['attempted_equal'])} "
                  f"(matches expected: {yes(steady['matches_expected'])}){differing}",
                  f"- Verdict flip rate: {rate}",
                  f"- Judged sets equal: {yes(steady['judged_equal'])} (Jaccard {number(steady['judged_jaccard'])})",
                  f"- Score per repeat: "
                  f"{', '.join(f'{name} {number(score)}' for name, score in zip(repeats, steady['scores'])) or 'none'}"
                  f" (spread {number(steady['score_spread'])})"]
        if steady["flipped"]:
            lines += ["", *table(["Item", *repeats],
                                 [[item["id"], *item["statuses"]] for item in steady["flipped"]])]
        changes = "; ".join(f"{change['id']}: " + " -> ".join(cause or "?" for cause in change["causes"])
                            for change in steady["cause_changes"]) or "none"
        lines += [f"- UNKNOWN cause changes: {changes}"]

    lines += ["", "## 4. Coverage", "",
              "Item coverage counts items of the expected set; parent and weight coverage count criteria that "
              "reached PASS or FAIL. UNKNOWN columns are mean items per included run, by primary cause.", "",
              *table(["Variant", "Family", "Item coverage", "Parent coverage", "Weight coverage",
                      "SPEC_UNAVAILABLE weight", *(f"UNKNOWN {cause}" for cause in ALL_CAUSES), "Adapter blocked"],
                     [[v["variant"], v["family"], pct(v["item_coverage_mean"]), pct(v["parent_coverage_mean"]),
                       pct(v["weight_coverage_mean"]), pct(v["spec_unavailable_weight_mean"]),
                       *(number(v["unknown_by_cause_mean"][cause]) for cause in ALL_CAUSES),
                       number(v["blocked_adapter_mean"])] for v in report["variants"]])]
    lines += ["", "Adapter-blocked items are reported separately and are never folded into UNKNOWN.",
              "", f"- Evaluation modes overall: {mode_text(report['evaluation_modes'])}"]
    for variant in report["variants"]:
        lines.append(f"- {variant['variant']} evaluation modes: {mode_text(variant['evaluation_modes'])}")

    effect = report["plugin_effect"]
    lines += ["", "## 5. Plugin-start effect", ""]
    if not effect.get("available"):
        lines += ["Both `checkpoint_fresh` and `checkpoint_bound` must complete before this section means anything."]
    else:
        lines += [f"- Binding consistent across bound runs: {yes(effect['binding_consistent'])}",
                  f"- UNKNOWN(native_reach) items that became judged with a bound start: {effect['moved']}",
                  f"- Still UNKNOWN(native_reach): {effect['still_unknown']}",
                  f"- Items that regressed from judged to unjudged: {effect['regressed']}",
                  f"- Unbound items judged by fresh load: "
                  f"{effect.get('unbound_items_judged') if effect.get('unbound_items_judged') is None else pct(effect['unbound_items_judged'])}"
                  f" of {effect.get('unbound_items', '—')}"]
        if effect["rows"]:
            lines += ["", *table(["Item", "Start (bound)", "Fresh", "Bound", "Moved"],
                                 [[item["id"], cell(item["start"]), item["off"], item["on"],
                                   "yes" if item["moved"] else ""] for item in effect["rows"]])]

    atomic_effect = report.get("atomic_plugin_effect") or {}
    if any(v["variant"] == "atomic_plugin" for v in report["variants"]):
        lines += ["", "### Atomic plugin (frozen atom cases)", "",
                  f"- Host policy hash: `{report.get('atomic_case_policies_sha256') or '—'}`",
                  f"- Binding recorded: {completion.get('atomic_plugin_binding_applied') or []}",
                  "A recorded binding identifies the selected package; it does not prove a jump ran or a rubric passed."]
        lines += ["", *table(["Run", "Binding", "Selected starts", "Invoked scenes"],
                              [[str(run["order"]), cell(run["binding_id"]), start_text(run["starts"]),
                                str(sum(bool(scene.get("invoked")) for scene in
                                        (run.get("atomic_plugin") or {}).get("captured_scenes") or []))]
                               for run in report["runs"] if run["variant"] == "atomic_plugin" and run["included"]])]
        if atomic_effect.get("available"):
            lines += [f"- UNKNOWN(native_reach) atoms that became judged: {atomic_effect['moved']}",
                      f"- Atoms that regressed from judged to unjudged: {atomic_effect['regressed']}"]
        else:
            lines += ["No atomic/plugin effect estimate: both `atomic` and `atomic_plugin` must complete."]

    lines += ["", "## 6. Not directly comparable", "",
              *[f"- {FAMILY_NOTE[family]}" for family in report["families"]], "",
              "The scene/atomic route aggregates atom cases into parents from a frozen specification; the "
              "checkpoint route judges each parent from one grouped plugin start. Their trajectory summaries "
              "are different formulas, so the table above puts them side by side without declaring them equal.",
              "",
              f"Comparable within: "
              f"{', '.join(f'{family} ({', '.join(members)})' for family, members in report['comparable_within'].items()) or 'nothing'}."
              " Nothing here is a ranking, and no variant is evidence that one model is better than another."]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- io

def load(directory: Path) -> tuple[dict, list[dict]]:
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in (directory / "runs.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]
    return manifest, rows


def saved_tasks(directory: Path, rows: list[dict]) -> dict:
    tasks = {}
    for row in rows:
        path = directory / "tasks" / f"{row.get('task_id')}.json"
        if row.get("task_id") and path.is_file():
            tasks[row["task_id"]] = json.loads(path.read_text(encoding="utf-8"))
    return tasks


def fetch_tasks(api: str, rows: list[dict]) -> dict:
    """Current results from the API (the same GET the driver polls); saved snapshots are untouched."""
    tasks = {}
    with httpx.Client(base_url=api, trust_env=False, timeout=120) as client:
        for row in rows:
            if not row.get("task_id"):
                continue
            for attempt in range(3):
                try:
                    response = client.get(f"/api/eval/{row['task_id']}")
                    break
                except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
                    if attempt == 2:
                        raise
                    time.sleep(2 ** (attempt + 1))
            response.raise_for_status()
            tasks[row["task_id"]] = response.json()
    return tasks


def write_text(path: Path, text: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--id", required=True, help="Acceptance output id (data/acceptance/<id>)")
    parser.add_argument("--output", type=Path, help="Acceptance output directory (default: data/acceptance/<id>)")
    parser.add_argument("--api", help="Fetch every task from this Arena API instead of the saved tasks/ snapshots")
    args = parser.parse_args(argv)
    if set(args.id) - ID_CHARS:
        parser.error("--id must be alphanumeric (hyphens and underscores allowed)")
    directory = args.output or (settings.data_dir / "acceptance" / args.id)
    try:
        manifest, rows = load(directory)
        tasks = fetch_tasks(args.api, rows) if args.api else saved_tasks(directory, rows)
    except (OSError, ValueError, httpx.HTTPError) as error:
        print(f"Cannot build report: {error}", file=sys.stderr)
        return 1
    report = build_report(manifest, rows, tasks, report_id=args.id,
                          source=f"api {args.api}" if args.api else "saved snapshots")
    write_text(directory / "report.json", json.dumps(report, ensure_ascii=False, indent=2))
    write_text(directory / "report.md", render_markdown(report))
    print(json.dumps({"report": str(directory / "report.md"), "planned": report["planned"],
                      "completed": report["completed"],
                      "integrity_problems": report["completion"]["integrity_problems"]},
                     ensure_ascii=False), flush=True)
    return 0 if report["completed"] == report["planned"] and not report["completion"]["integrity_problems"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
