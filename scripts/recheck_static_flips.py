"""Diagnose completed static flips without changing their original adjudication."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.deepseek_judge import invoke_deepseek_json
from app.services.evidence_contract import canonical_hash, evaluator_fingerprint
from app.services.evaluation_identity import (
    assert_inputs_unchanged, bind_output, build_identity, cache_metadata,
    cached_response, checked_repeats, immutable_text, source_identity,
)
from app.services.scene_harness import project_source_for_model, source_bundle
from scripts.merge_evidence_scores import _check_channel, read_channel
from scripts.plan_evaluation import plan_specification, verified_plan_rows
from scripts.static_evidence_judge import PROMPT, atoms_for_spec, validate_judgment, write_json

SCHEMA = "static-flip-recheck/v2"


def recheck_flips(config, *, model_call=invoke_deepseek_json):
    config = dict(config, chunk_size=config.get("chunk_size", 1))
    repeats = checked_repeats(config)
    spec_raw = Path(config["specification"]).read_bytes()
    spec = json.loads(spec_raw.decode("utf-8-sig"))
    spec_sha256 = hashlib.sha256(spec_raw).hexdigest()
    output = Path(config["output"]).resolve()
    previous_path = output / "result.json"
    previous_raw = previous_path.read_bytes()
    previous = read_channel(previous_path)
    source_hashes, source_verification = source_identity(config)
    evaluator_hashes, evaluator_sha256 = evaluator_fingerprint()
    if config.get("plan"):
        plan_raw = Path(config["plan"]).read_bytes()
        plan = json.loads(plan_raw)
        if plan.get("spec_sha256") != spec_sha256:
            raise ValueError("static evaluation plan is bound to a different specification")
        plan_sha256 = hashlib.sha256(plan_raw).hexdigest()
    else:
        plan = plan_specification(spec, spec_sha256)
        plan_sha256 = canonical_hash(plan)
    planned = verified_plan_rows(spec, plan)
    base_identity = build_identity(config, spec_raw, PROMPT, evaluator_sha256, source_hashes,
                                   source_verification=source_verification, plan_sha256=plan_sha256)
    # Compare before creating a directory, replacing a prompt, or calling a judge.
    if previous["run_identity"] != base_identity:
        raise ValueError("previous static result identity differs from current inputs; run a new baseline")
    _check_channel("static", previous, spec_sha256, plan_sha256)
    previous_atoms = {row["atom_id"]: row for row in previous["atoms"]}
    if len(previous_atoms) != len(previous["atoms"]) or set(previous_atoms) != set(planned):
        raise ValueError("previous result must cover every specification atom exactly once")
    selected = []
    for parent, atom in atoms_for_spec(spec):
        route, row = planned[atom["id"]], previous_atoms[atom["id"]]
        static_required = route["route"] == "static_source" or (
            route["route"] in {"runtime_state", "native_visual"} and route["static_code_required"])
        verdicts = row.get("verdicts", [])
        if (static_required and row["judgments_completed"]
                and row["completed_repeats"] == repeats and len(verdicts) == repeats
                and len(set(verdicts)) > 1):
            selected.append((parent, atom))
    identity = {key: value for key, value in base_identity.items() if key != "identity_sha256"}
    identity.update(purpose="static-flip-recheck", previous_result_sha256=hashlib.sha256(previous_raw).hexdigest())
    identity["identity_sha256"] = canonical_hash(identity)
    recheck_output = output / "flip-recheck"
    bind_output(recheck_output, identity)
    originals, _ = source_bundle(Path(config["source"]).resolve(), config.get("entry", "index.html"))
    projected, _ = project_source_for_model(originals)
    material = {"source_files": projected, "source_file_sha256": source_hashes}
    rows = []
    for index, (parent, atom) in enumerate(selected):
        work = recheck_output / f"atom-{index:03d}"
        work.mkdir(parents=True, exist_ok=True)
        atoms = [{"parent_text": parent["original_text"], **atom}]
        prompt = PROMPT + json.dumps({"atoms": atoms, **material}, ensure_ascii=False)
        immutable_text(work / "prompt.txt", prompt)
        # Keep diagnostic caches outside read_channel's repeat judgment namespace.
        cache_path = work / "recheck-cache.json"
        cached = cached_response(cache_path, identity, prompt)
        if cached is not None:
            checked = validate_judgment([atom], cached, originals)[atom["id"]]
        else:
            try:
                response = model_call(work, prompt, "recheck", config.get("judge_model", "deepseek-flash"),
                                      config.get("timeout", 900), [])
                write_json(work / "response.json", response)
                checked = validate_judgment([atom], response, originals)[atom["id"]]
                write_json(cache_path, response | cache_metadata(identity, prompt))
            except Exception as error:
                checked = {"atom_id": atom["id"], "verdict": "UNKNOWN", "evidence_kind": "runtime_only",
                           "source_quote": None, "reasoning": f"Single-atom recheck failed: {type(error).__name__}: {error}",
                           "error": f"{type(error).__name__}: {error}", "judgment_completed": False}
                write_json(work / "failure.json", {"atom_id": atom["id"], "error": checked["error"]})
        rows.append({"atom_id": atom["id"], "criterion_id": parent["criterion_id"],
                     "original_verdicts": previous_atoms[atom["id"]]["verdicts"], "recheck": checked})
    assert_inputs_unchanged(config, spec_raw, evaluator_sha256, source_hashes, identity=base_identity, prompt=PROMPT)
    if previous_path.read_bytes() != previous_raw:
        raise ValueError("previous static result changed during recheck; report was not published")
    # Verify original saved repeats again before publishing a report tied to them.
    if read_channel(previous_path) != previous:
        raise ValueError("previous static judgments changed during recheck; report was not published")
    report = {"schema": SCHEMA, "task": config.get("task"), "checkpoint": config.get("checkpoint"),
              "model": config.get("model"), "judge_model": config.get("judge_model", "deepseek-flash"),
              "specification_sha256": spec_sha256, "source_sha256": canonical_hash(source_hashes),
              "source_file_hashes": source_hashes, "evaluator_code_sha256": evaluator_sha256,
              "evaluator_code_hashes": evaluator_hashes, "run_identity": identity,
              "run_identity_sha256": identity["identity_sha256"],
              "previous_result_sha256": identity["previous_result_sha256"],
              "formal_ranking": False, "new_game_execution": False,
              "changes_original_verdicts": False, "atoms": rows}
    write_json(output / "flip-recheck.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8-sig"))
    report = recheck_flips(config)
    print(json.dumps({"output": str(Path(config["output"]).resolve() / "flip-recheck.json"),
                      "rechecked_atom_count": len(report["atoms"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
