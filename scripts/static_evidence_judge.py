"""Offline source-evidence judgments for frozen atomic rubrics; diagnostic only."""
from __future__ import annotations

import argparse
import concurrent.futures
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.deepseek_judge import invoke_deepseek_json
from app.services.judge_provenance import atomic_write_json, bind_accepted, record_host_validation
from app.services.requirement_context import requirement_context_by_atom
from app.services.rubric_specification import effective_weight
from app.services.score_statistics import criterion_tracks, score_tracks
from app.services.judge_repeat_metrics import summarize_repeats, summarize_atoms, first_attempt_for_atom
from app.services.evidence_contract import canonical_hash, evaluator_fingerprint
from app.services.scene_harness import digest_files, project_source_for_model, source_bundle
from app.services.rubric_semantics import CLASSIFICATION_GUIDANCE, evidence_semantics_gap
from scripts.plan_evaluation import plan_specification, verified_plan_rows
from scripts.evidence_routing import evidence_selection, needs_static_code
from app.services.evaluation_identity import (assert_inputs_unchanged, bind_output, build_identity,
    cache_metadata, cached_response, checked_repeats, exclusive_output, immutable_text, source_identity)

SCHEMA = "static-evidence-judge/v1"
VERDICTS = {"PASS", "FAIL", "UNKNOWN"}
EVIDENCE_KINDS = {"code_static", "code_trace", "source_proven_missing", "runtime_only"}
PROMPT = """You are a diagnostic source judge for frozen game atoms. Use only the supplied original source and frozen atom contracts. Do not infer runtime appearance, sound, exact timing or physical outcomes from source. Assess only the explicit source-code evidence obligations in the contract. Runtime or image obligations are assessed separately and cannot be established here. Semantic VISUAL/LOGIC labels do not authorize an evidence channel. PASS requires complete authorized source evidence. FAIL requires a concrete contradiction or a complete source-proven-missing analysis covering every relevant implementation path. Otherwise UNKNOWN. Return exactly one JSON object: {"verdicts":[{"atom_id":"...","verdict":"PASS|FAIL|UNKNOWN","evidence_kind":"code_static|code_trace|source_proven_missing|runtime_only","source_quote":"exact nonempty source excerpt for PASS/FAIL","complete_path_analysis":"required for source_proven_missing","reasoning":"specific evidence or missing evidence"}]}. Every supplied atom_id must occur exactly once. This is offline diagnostic evidence, not a new game run or formal ranking.\n\n"""
PROMPT = PROMPT.rstrip() + " " + CLASSIFICATION_GUIDANCE.strip() + "\n\n"


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, value)


def atoms_for_spec(spec):
    return [(parent, atom) for parent in spec["detailed_rubrics"]["rubrics"] for atom in parent["atoms"]]


def validate_judgment(expected, judgment, original_sources, planned=None):
    if not isinstance(judgment, dict) or not isinstance(judgment.get("verdicts"), list):
        raise ValueError("judge response requires verdicts")
    expected_ids = [atom["id"] for atom in expected]
    rows = judgment["verdicts"]
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("every verdict must be an object with atom_id")
    ids = [row.get("atom_id") for row in rows]
    if Counter(ids) != Counter(expected_ids):
        raise ValueError("judge response must cover every atom exactly once")
    validated = {}
    static_allowed = {atom["id"]: (planned[atom["id"]]["static_code_required"] if planned is not None
                                      else needs_static_code(atom)) for atom in expected}
    atom_map = {atom["id"]: atom for atom in expected}
    for row in rows:
        verdict, kind = row.get("verdict"), row.get("evidence_kind")
        if verdict not in VERDICTS or kind not in EVIDENCE_KINDS:
            raise ValueError("invalid verdict or evidence kind")
        if verdict in {"PASS", "FAIL"} and not static_allowed[row["atom_id"]]:
            raise ValueError("decisive source judgment requires an authorized code evidence obligation")
        if verdict in {"PASS", "FAIL"}:
            atom = atom_map[row["atom_id"]]
            selection = planned[atom["id"]] if planned is not None else evidence_selection(atom)
            gap = evidence_semantics_gap(
                atom, selection.get("selected_evidence", evidence_selection(atom)["selected_evidence"]))
            if gap:
                raise ValueError(gap)
        if kind == "source_proven_missing" and not (row.get("complete_path_analysis") or "").strip():
            raise ValueError("source_proven_missing requires complete_path_analysis")
        quote = row.get("source_quote")
        if verdict in {"PASS", "FAIL"}:
            if not isinstance(quote, str) or not quote.strip():
                raise ValueError("PASS/FAIL requires an exact source quote")
            if not any(quote in text for text in original_sources.values()):
                raise ValueError(f"source quote differs from original source: {quote[:200]!r}")
        validated[row["atom_id"]] = {
            "atom_id": row["atom_id"], "verdict": verdict, "evidence_kind": kind,
            "source_quote": quote, "reasoning": row.get("reasoning") or "",
            "judgment_completed": True,
        }
    return validated


def aggregate_results(spec, repeats):
    atoms = [{"atom_id": atom["id"], **summarize_repeats([run.get(atom["id"]) for run in repeats])}
             for parent in spec["detailed_rubrics"]["rubrics"] for atom in parent["atoms"]]
    return aggregate_atom_summaries(spec, atoms)


def aggregate_atom_summaries(spec, atom_rows):
    """Parent score and measurement completion have different denominators."""
    parent_rows = []
    indexed = {row["atom_id"]: row for row in atom_rows}
    detailed = {parent["criterion_id"]: parent for parent in spec["detailed_rubrics"]["rubrics"]}
    originals = (spec.get("input") or {}).get("rubrics")
    if originals is None:
        originals = [{"id": p["criterion_id"], "weight": p.get("weight")}
                     for p in detailed.values()]
    tracks = criterion_tracks(originals, spec)
    for original in originals:
        parent = detailed.get(original["id"], {"atoms": []})
        parent_atoms = [indexed[atom["id"]] for atom in parent["atoms"]]
        atom_statuses = [row["verdicts"] for row in parent_atoms]
        statuses = [row["verdicts"][0] if row["all_state_agreement"] else "UNKNOWN" for row in parent_atoms]
        if "FAIL" in statuses:
            status = "FAIL"
        elif not statuses or "UNKNOWN" in statuses or parent.get("unresolved"):
            status = "UNKNOWN"
        else:
            status = "PASS"
        parent_rows.append({"criterion_id": original["id"], "weight": effective_weight(original.get("weight")),
                            "rubric_track": tracks[original["id"]],
                            "status": status, "atoms": atom_statuses,
                            "required_atom_ids": [row["atom_id"] for row in parent_atoms],
                            "missing_atom_ids": [row["atom_id"] for row in parent_atoms if not row["judgments_completed"]],
                            "unknown_atom_ids": [row["atom_id"] for row, value in zip(parent_atoms, statuses) if value == "UNKNOWN"],
                            "unstable_atom_ids": [row["atom_id"] for row in parent_atoms
                                                  if row["judgments_completed"] and not row["all_state_agreement"]],
                            "expected_judgments": sum(row["expected_repeats"] for row in parent_atoms),
                            "completed_judgments": sum(row["completed_repeats"] for row in parent_atoms),
                            "judgments_completed": bool(parent_atoms) and all(row["judgments_completed"] for row in parent_atoms),
                            "all_atoms_decisive": bool(statuses) and "UNKNOWN" not in statuses and not parent.get("unresolved"),
                            "unresolved_requirement_count": len(parent.get("unresolved") or [])})
    total = sum(row["weight"] for row in parent_rows)
    measured = sum(row["weight"] for row in parent_rows if row["status"] in {"PASS", "FAIL"})
    passed = sum(row["weight"] for row in parent_rows if row["status"] == "PASS")
    statistics = score_tracks([{**row, "verdict": row["status"],
                                "processing_completed": row["judgments_completed"],
                                "score_eligible": not row["unresolved_requirement_count"]}
                               for row in parent_rows])
    return {
        "score_tracks": statistics,
        "score": statistics["combined"]["score"],
        "score_lower": statistics["combined"]["score_lower"],
        "score_upper": statistics["combined"]["score_upper"],
        "score_exact": statistics["combined"]["score_exact"],
        "score_available": statistics["combined"]["score_available"],
        "grading_policy": statistics["combined"]["grading_policy"],
        "score_scope": "original_parent_rubrics" if "rubrics" in (spec.get("input") or {}) else "declared_detailed_rubrics",
        "score_on_measured_parents": passed / measured if measured else None,
        "weighted_coverage": measured / total if total else 0,
        "parent_decision_coverage": measured / total if total else 0,
        "weighted_judgment_completion": sum(row["weight"] for row in parent_rows if row["judgments_completed"]) / total if total else 0,
        "counts": dict(Counter(row["status"] for row in parent_rows)),
        "parents": parent_rows, "atoms": atom_rows,
        **summarize_atoms(atom_rows),
    }


@exclusive_output
def evaluate_round(config, *, model_call=invoke_deepseek_json):
    repeats = checked_repeats(config)
    chunk_size = config.get("chunk_size", 1)
    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or chunk_size < 1:
        raise ValueError("chunk_size must be a positive integer")
    if chunk_size != 1:
        raise ValueError("grouped judgments require prior calibration; the current plan authorizes single atoms only")
    config = dict(config, chunk_size=chunk_size)
    spec_raw = Path(config["specification"]).read_bytes()
    spec = json.loads(spec_raw.decode("utf-8-sig"))
    requirement_contexts = requirement_context_by_atom(spec)
    source = Path(config["source"]).resolve()
    entry = config.get("entry", "index.html")
    code_hashes, code_sha256 = evaluator_fingerprint()
    source_hashes, source_verification = source_identity(config)
    originals, _ = source_bundle(source, entry)
    projected, projections = project_source_for_model(originals)
    all_expected = atoms_for_spec(spec)
    planned = plan_sha256 = None
    if config.get("plan"):
        plan_raw = Path(config["plan"]).read_bytes()
        plan = json.loads(plan_raw)
        if plan.get("spec_sha256") != hashlib.sha256(spec_raw).hexdigest():
            raise ValueError("static evaluation plan is bound to a different specification")
        planned = verified_plan_rows(spec, plan)
        plan_sha256 = hashlib.sha256(plan_raw).hexdigest()
    if planned is None:
        plan = plan_specification(spec, hashlib.sha256(spec_raw).hexdigest())
        planned = verified_plan_rows(spec, plan)
        plan_sha256 = canonical_hash(plan)
    expected = [(parent, atom) for parent, atom in all_expected
                if (planned[atom["id"]]["route"] == "static_source"
                    or (planned[atom["id"]]["route"] in {"runtime_state", "native_visual"}
                        and planned[atom["id"]]["static_code_required"]))]
    output = Path(config["output"]).resolve()
    output.mkdir(parents=True, exist_ok=True)
    identity = build_identity(config, spec_raw, PROMPT, code_sha256, source_hashes,
                              source_verification=source_verification, plan_sha256=plan_sha256)
    bind_output(output, identity)
    manifest = {
        "schema": SCHEMA, "task": config["task"], "checkpoint": config["checkpoint"],
        "model": config["model"], "judge_model": identity["effective_config"]["judge_model"],
        "reasoning_effort": ("disabled" if identity["effective_config"]["judge_model"].startswith("deepseek")
                             or identity["provider"]["disable_thinking"] == "1"
                             else identity["provider"]["reasoning_effort"] or "not_applicable"),
        "temperature": 0.0, "formal_ranking": False, "admission_status": "diagnostic",
        "evaluator_code_sha256": code_sha256, "evaluator_code_hashes": code_hashes,
        "source": str(source), "entry": entry, "source_sha256": canonical_hash(source_hashes),
        "source_file_hashes": source_hashes, "specification_sha256": hashlib.sha256(
            Path(config["specification"]).read_bytes()).hexdigest(),
        "source_projections": projections, "repeats": repeats,
        "run_identity_sha256": identity["identity_sha256"], "run_identity": identity,
        "chunk_size": chunk_size, "judged_atom_count": len(expected),
        "judged_atom_ids": sorted(atom["id"] for _, atom in expected),
        "evaluation_plan_sha256": plan_sha256,
    }
    write_json(output / "manifest.json", manifest)
    jobs = []
    chunk_size = manifest["chunk_size"]
    for repeat in range(1, manifest["repeats"] + 1):
        for start in range(0, len(expected), chunk_size):
            chunk = expected[start:start + chunk_size]
            jobs.append((repeat, start // chunk_size, chunk))
    material = json.dumps({"source_files": projected, "source_file_sha256": source_hashes}, ensure_ascii=False)

    def run(job):
        repeat, index, chunk = job
        work = output / f"repeat-{repeat:02d}" / f"chunk-{index:03d}"
        work.mkdir(parents=True, exist_ok=True)
        atoms = [{"parent_text": parent["original_text"], **atom,
                  **({"requirement_context": requirement_contexts[atom["id"]]}
                     if atom["id"] in requirement_contexts else {}),
                  "selected_evidence": planned[atom["id"]]["selected_evidence"],
                  "evidence_route": planned[atom["id"]].get("selected_evidence_route")} for parent, atom in chunk]
        prompt = PROMPT + json.dumps({"atoms": atoms, **json.loads(material)}, ensure_ascii=False)
        initial_prompt = prompt
        immutable_text(work / "prompt.txt", prompt)
        cached = work / "judgment.json"
        validation_error = None
        previous = cached_response(cached, identity, initial_prompt)
        def annotated(rows, accepted_attempt=None):
            for atom_id, row in rows.items():
                row["accepted_attempt"] = accepted_attempt
                row["first_attempt"] = first_attempt_for_atom(work, atom_id)
            return rows
        if previous is not None:
            return annotated(validate_judgment([atom for _, atom in chunk], previous, originals, planned),
                             previous.get("accepted_attempt"))
        for attempt in range(1, config.get("max_attempts", 3) + 1):
            if validation_error is not None:
                prompt += ("\nPrevious response failed host validation: " + str(validation_error)
                           + "\nReturn only newly checked output. Every source_quote must be one exact "
                             "contiguous excerpt from the supplied source; do not join separated lines or paraphrase.")
                (work / f"prompt-repair-{attempt}.txt").write_text(prompt, encoding="utf-8")
            try:
                attempt_name = "judgment" if attempt == 1 else f"judgment-repair-{attempt:02d}"
                response = model_call(work, prompt, attempt_name,
                                      manifest["judge_model"], config.get("timeout", 900), [])
            except Exception as error:
                validation_error = error
                (work / f"model-error-{attempt}.txt").write_text(str(error), encoding="utf-8")
                if not getattr(error, "retryable", True) or getattr(error, "kind", None) == "model_mismatch":
                    break
                continue
            write_json(work / f"response-{attempt:02d}.json", response)
            try:
                validated = validate_judgment([atom for _, atom in chunk], response, originals, planned)
            except ValueError as error:
                record_host_validation(work, response, valid=False, error=str(error))
                validation_error = error
                continue
            record_host_validation(work, response, valid=True, normalized=validated)
            document = dict(response) | cache_metadata(identity, initial_prompt) | {"accepted_attempt": attempt}
            write_json(cached, bind_accepted(work, attempt_name, response, document))
            return annotated(validated, attempt)
        write_json(work / "judgment-failure.json", {"error": str(validation_error),
                   "kind": getattr(validation_error, "kind", "validation"), "attempts": attempt})
        return annotated({atom["id"]: {"atom_id": atom["id"], "verdict": "UNKNOWN",
                             "evidence_kind": "runtime_only", "source_quote": None,
                             "reasoning": f"Judge failed host validation after {attempt} attempts: {validation_error}"}
                for _, atom in chunk})

    with concurrent.futures.ThreadPoolExecutor(max_workers=config.get("workers", 2)) as pool:
        rows = list(pool.map(run, jobs))
    by_repeat = [dict() for _ in range(manifest["repeats"])]
    expected_ids = {atom["id"] for _, atom in expected}
    for run in by_repeat:
        for _, atom in all_expected:
            if atom["id"] not in expected_ids:
                reason = ("Offline source evidence cannot establish a visual result."
                          if atom.get("dimension") == "VISUAL"
                          else "Static source judgment is not required by the evaluation plan.")
                run[atom["id"]] = {"atom_id": atom["id"], "verdict": "UNKNOWN",
                                   "evidence_kind": "runtime_only", "reasoning": reason}
    for (repeat, _, chunk), row in zip(jobs, rows, strict=True):
        by_repeat[repeat - 1].update(row)
    assert_inputs_unchanged(config, spec_raw, code_sha256, source_hashes, identity=identity, prompt=PROMPT)
    result = aggregate_results(spec, by_repeat)
    result.update(summarize_atoms([row for row in result["atoms"] if row["atom_id"] in expected_ids]))
    result.update(manifest)
    result["evidence_method"] = "offline_codejudge"
    result["new_game_execution"] = False
    write_json(output / "result.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8-sig"))
    result = evaluate_round(config)
    print(json.dumps({key: result[key] for key in
                      ("task", "checkpoint", "model", "score_on_measured_parents",
                       "weighted_coverage", "counts", "all_state_agreement")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
