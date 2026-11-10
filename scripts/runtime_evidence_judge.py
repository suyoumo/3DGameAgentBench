"""Judge runtime-required LOGIC atoms from an existing native screenshot/state bundle."""
from __future__ import annotations

import argparse
import concurrent.futures
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.deepseek_judge import invoke_deepseek_json
from app.services.judge_provenance import bind_accepted, record_host_validation
from app.services.judge_repeat_metrics import summarize_repeats, summarize_atoms, first_attempt_for_atom
from app.services.diagnostic_coverage import COVERAGE_PROMPT, required_native_inputs
from app.services.evidence_contract import canonical_hash, evaluator_fingerprint
from app.services.requirement_context import requirement_context_by_atom
from app.services.rubric_semantics import CLASSIFICATION_GUIDANCE
from scripts.evidence_routing import atom_route, needs_static_code
from scripts.native_visual_judge import (evidence_for_judge, resolve_action_plan, scope_evidence_for_atom,
                                         trigger_mapping_for_atom, validate_visual)
from scripts.plan_evaluation import plan_specification, verified_plan_rows
from app.services.evaluation_identity import (assert_inputs_unchanged, bind_output, build_identity,
    cache_metadata, cached_response, checked_repeats, exclusive_output, evidence_identity, immutable_text, source_identity)
from scripts.static_evidence_judge import write_json

SCHEMA = "runtime-evidence-judge/v1"
PROMPT = """You are a runtime evidence judge for one frozen game atom. Use only the supplied real browser screenshots, native state snapshots and recorded inputs. Judge observed behavior, not intended implementation. Assess only the runtime obligations in selected_evidence; source-code obligations are checked separately. Unselected evidence_any_of branches are not additional requirements. PASS requires every contract condition and all required runtime evidence to be present in the captures. FAIL requires a concrete observed counterexample inside the required branch. If the required trigger was not executed or the branch was not captured, the verdict is UNKNOWN, never FAIL; a different input is not a counterexample. For at-least-once, global, or throughout claims, an early no-event in a short capture is UNKNOWN unless the complete required window was observed. Otherwise UNKNOWN. Universal claims require coverage of the relevant captured branches; a normal-case screenshot alone is insufficient. evidence_snapshots must contain exact strings from allowed_evidence_snapshot_labels (the snapshot label field), never paths, filenames, or invented labels. PASS/FAIL require at least one label; UNKNOWN may use an empty list. Return exactly one JSON object: {"verdict":"PASS|FAIL|UNKNOWN","evidence_snapshots":[],"reasoning":"specific observed evidence and remaining coverage gaps"}. Keep reasoning under 500 characters. For an input-triggered before/after comparison, retain both the relevant pre-trigger baseline and post-trigger observations in evidence_snapshots and explain their roles. In that case, coverage.snapshot_labels must be a subset containing only decisive observations after the full required input sequence; keep the baseline in evidence_snapshots instead of deleting it. All existing trigger, branch, window, witness and evidence-reference checks still apply. This is diagnostic runtime evidence, not a formal ranking.\n\n"""


PROMPT = PROMPT.rstrip() + " " + COVERAGE_PROMPT + CLASSIFICATION_GUIDANCE + "\n\n"


def runtime_atoms(spec):
    return [(parent, atom) for parent in spec["detailed_rubrics"]["rubrics"]
            for atom in parent["atoms"] if atom_route(atom) == "runtime_state"]


def runtime_summary(rows):
    summary = summarize_atoms(rows)
    return {**summary, "all_state_agreement": summary["stability"],
            "verdict_counts": dict(Counter(state for row in rows for state in row["verdicts"])),
            "atoms": rows}



@exclusive_output
def evaluate_runtime(config, *, model_call=invoke_deepseek_json):
    repeats = checked_repeats(config)
    code_hashes, code_sha256 = evaluator_fingerprint()
    spec_raw = Path(config["specification"]).read_bytes()
    spec = json.loads(spec_raw.decode("utf-8-sig"))
    requirement_contexts = requirement_context_by_atom(spec)
    plan = plan_sha256 = None
    if config.get("plan"):
        plan_raw = Path(config["plan"]).read_bytes()
        plan = json.loads(plan_raw)
        if plan.get("spec_sha256") != hashlib.sha256(spec_raw).hexdigest():
            raise ValueError("runtime evaluation plan is bound to a different specification")
        plan_sha256 = hashlib.sha256(plan_raw).hexdigest()
    if plan is None:
        plan = plan_specification(spec, hashlib.sha256(spec_raw).hexdigest())
        plan_sha256 = canonical_hash(plan)
    planned = verified_plan_rows(spec, plan)
    action_plan_metadata = None
    if config.get("action_plan"):
        _, action_plan_metadata = resolve_action_plan(config, spec_raw)
    evidence_dir = Path(config["evidence_dir"]).resolve()
    evidence = json.loads((evidence_dir / "evidence.json").read_text())
    output = Path(config["output"]).resolve()
    evidence_sha256 = evidence_identity(evidence_dir, evidence)
    source_hashes, source_verification = source_identity(config, evidence)
    identity = build_identity(config, spec_raw, PROMPT, code_sha256, source_hashes,
                              source_verification=source_verification, evidence_sha256=evidence_sha256,
                              plan_sha256=plan_sha256)
    bind_output(output, identity)
    expected = ([(parent, atom) for parent in spec["detailed_rubrics"]["rubrics"]
                 for atom in parent["atoms"] if planned[atom["id"]]["route"] == "runtime_state"]
                if planned is not None else runtime_atoms(spec))
    scoped_evidence = {}
    evidence_scopes = {}
    for _, atom in expected:
        atom_evidence, scope = scope_evidence_for_atom(
            atom["id"], evidence, action_plan_metadata, config.get("scope_evidence_by_atom", False))
        scoped_evidence[atom["id"]] = atom_evidence
        if scope is not None:
            evidence_scopes[atom["id"]] = scope
    jobs = [(parent, atom, repeat) for parent, atom in expected for repeat in range(1, repeats + 1)]

    def run(job):
        parent, atom, repeat = job
        trigger_mapping = trigger_mapping_for_atom(atom["id"], action_plan_metadata)
        atom_evidence = scoped_evidence[atom["id"]]
        scope = evidence_scopes.get(atom["id"])
        scope_sha256 = scope.get("scope_sha256") if scope else None
        labels = {snapshot["label"] for snapshot in atom_evidence["snapshots"]}
        work = output / atom["id"] / f"repeat-{repeat:02d}"
        work.mkdir(parents=True, exist_ok=True)
        cached = work / "judgment.json"
        try:
            required_inputs = required_native_inputs(atom, trigger_mapping)
        except ValueError as error:
            skipped = {"atom_id": atom["id"], "verdict": "UNKNOWN", "judgment_completed": False,
                       "reasoning": str(error), "failure_kind": "unmapped_trigger",
                       "run_identity_sha256": identity["identity_sha256"], "remote_call_made": False}
            write_json(work / "judgment-skip.json", skipped)
            return skipped
        kinds = set(planned[atom["id"]]["selected_evidence"])
        prompt = PROMPT + json.dumps({"atom": atom, "parent_text": parent["original_text"],
                                      **({"requirement_context": requirement_contexts[atom["id"]]}
                                         if atom["id"] in requirement_contexts else {}),
                                      "selected_evidence": planned[atom["id"]]["selected_evidence"],
                                      "evidence_route": planned[atom["id"]].get("selected_evidence_route"),
                                      "required_native_inputs": required_inputs,
                                      "allowed_evidence_snapshot_labels": [row["label"] for row in atom_evidence["snapshots"]],
                                      "evidence": evidence_for_judge(
                                          atom_evidence, attach_images="image" in kinds)}, ensure_ascii=False)
        initial_prompt = prompt
        immutable_text(work / "prompt.txt", prompt)
        validation_error = None
        previous = cached_response(cached, identity, initial_prompt)
        def annotated(row, accepted_attempt=None):
            return row | {"accepted_attempt": accepted_attempt,
                          "first_attempt": first_attempt_for_atom(work, atom["id"])}
        if previous is not None:
            return annotated(validate_visual(atom, previous.get("result"), labels,
                              evidence=atom_evidence, planned=planned[atom["id"]],
                              trigger_mapping=trigger_mapping), previous.get("accepted_attempt"))
        images = ([evidence_dir / "screenshots" / snapshot["path"] for snapshot in atom_evidence["snapshots"]]
                  if "image" in kinds else [])
        for attempt in range(1, config.get("max_attempts", 3) + 1):
            if validation_error is not None:
                prompt += ("\nPrevious response failed host validation: " + str(validation_error)
                           + "\nUse only these supplied snapshot labels: " + ", ".join(sorted(labels)))
                (work / f"prompt-repair-{attempt}.txt").write_text(prompt, encoding="utf-8")
            try:
                attempt_name = "judgment" if attempt == 1 else f"judgment-repair-{attempt:02d}"
                result = model_call(work, prompt, attempt_name,
                                    config.get("judge_model", "deepseek-flash"), config.get("timeout", 900), images)
            except Exception as error:
                validation_error = error
                (work / f"model-error-{attempt}.txt").write_text(str(error), encoding="utf-8")
                if not getattr(error, "retryable", True) or getattr(error, "kind", None) == "model_mismatch":
                    break
                time.sleep(min(2 * attempt, 10))
                continue
            write_json(work / f"response-{attempt:02d}.json", result)
            try:
                validated = validate_visual(atom, result, labels,
                                            evidence=atom_evidence, planned=planned[atom["id"]],
                                            trigger_mapping=trigger_mapping)
            except ValueError as error:
                record_host_validation(work, result, valid=False, error=str(error))
                validation_error = error
                continue
            record_host_validation(work, result, valid=True, normalized=validated)
            document = {"evidence_sha256": evidence["evidence_sha256"], "scope_sha256": scope_sha256,
                        "result": validated, "accepted_attempt": attempt, **cache_metadata(identity, initial_prompt)}
            write_json(cached, bind_accepted(work, attempt_name, result, document))
            return annotated(validated, attempt)
        write_json(work / "judgment-failure.json", {"error": str(validation_error),
                   "kind": getattr(validation_error, "kind", "validation"), "attempts": attempt})
        return annotated({"atom_id": atom["id"], "verdict": "UNKNOWN", "evidence_kind": "runtime_state",
                "evidence_snapshots": [], "reasoning": f"Runtime judge failed after {attempt} attempts: {validation_error}"})

    with concurrent.futures.ThreadPoolExecutor(max_workers=config.get("workers", 2)) as pool:
        judged = list(pool.map(run, jobs))
    by_repeat = [dict() for _ in range(repeats)]
    for (_, _, repeat), row in zip(jobs, judged, strict=True):
        by_repeat[repeat - 1][row["atom_id"]] = row
    rows = []
    for parent, atom in expected:
        row = {"criterion_id": parent["criterion_id"], "atom_id": atom["id"],
               "dimension": atom.get("dimension"),
               **summarize_repeats([run[atom["id"]] for run in by_repeat]),
               "static_code_required": planned[atom["id"]]["static_code_required"]}
        scope = evidence_scopes.get(atom["id"])
        if scope is not None:
            row["evidence_scope"] = scope
        rows.append(row)
    result = runtime_summary(rows)
    judge_models_used = set()
    for _, atom, repeat in jobs:
        process_path = output / atom["id"] / f"repeat-{repeat:02d}" / "judgment-process.json"
        if (process_path.parent / "judgment.json").exists() and process_path.exists():
            judge_models_used.add(json.loads(process_path.read_text()).get("model", "deepseek-flash"))
    assert_inputs_unchanged(config, spec_raw, code_sha256, source_hashes, evidence_dir, evidence_sha256,
                            identity=identity, prompt=PROMPT)
    result.update({"schema": SCHEMA, "task": config["task"], "checkpoint": config["checkpoint"],
                   "model": config["model"], "judge_model": config.get("judge_model", "deepseek-flash"),
                   "judge_models_used": sorted(judge_models_used),
                   "evaluator_code_sha256": code_sha256, "evaluator_code_hashes": code_hashes,
                   "evidence_dir": str(evidence_dir), "evidence_sha256": evidence_sha256,
                   "run_identity_sha256": identity["identity_sha256"], "run_identity": identity,
                   "repeats": repeats, "action_plan_sha256": identity["action_plan_sha256"],
                   "specification_sha256": identity["specification_sha256"],
                   "source_sha256": canonical_hash(source_hashes),
                   "source_verification": source_verification,
                   "evaluation_plan_sha256": plan_sha256,
                   "source_file_hashes": evidence.get("source_file_hashes", {}),
                   "admission_status": "diagnostic", "formal_ranking": False,
                   "new_game_execution": False,
                   "evidence_new_game_execution": bool(evidence.get("new_game_execution"))})
    write_json(output / "result.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8-sig"))
    result = evaluate_runtime(config)
    print(json.dumps({key: result[key] for key in
                      ("task", "checkpoint", "model", "atom_count", "stable_atom_count",
                       "all_state_agreement", "verdict_counts")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
