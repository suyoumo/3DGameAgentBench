"""Run or audit a frozen, independently reviewed diagnostic calibration manifest."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.evidence_contract import canonical_hash, evaluator_fingerprint
from app.services.evaluation_identity import build_identity, checked_repeats, evidence_identity, source_identity
from app.services.judge_provenance import atomic_write_json
from app.services.judge_repeat_metrics import summarize_atoms, summarize_repeats
from app.services.requirement_context import requirement_context_by_atom
from scripts.merge_evidence_scores import read_channel
from scripts.native_visual_judge import PROMPT as VISUAL_PROMPT, evaluate_visual, resolve_action_plan
from scripts.runtime_evidence_judge import PROMPT as RUNTIME_PROMPT, evaluate_runtime
from scripts.static_evidence_judge import PROMPT as STATIC_PROMPT, evaluate_round, write_json
from scripts.plan_evaluation import plan_specification, verified_plan_rows

JUDGES = {"static": evaluate_round, "visual": evaluate_visual, "runtime": evaluate_runtime}
PROMPTS = {"static": STATIC_PROMPT, "visual": VISUAL_PROMPT, "runtime": RUNTIME_PROMPT}
PATH_FIELDS = {"source", "output", "specification", "evidence_dir", "plan", "action_plan"}
REFERENCE_FIELDS = ("id", "task", "task_family", "atom_id", "split", "channel", "expected",
                    "reference_author", "config", "specification", "input_identity")


def _hash_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _hashed_artifact(base, item, description):
    if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not item["path"].strip():
        raise ValueError(f"{description} requires a file path and SHA256")
    path = (base / item["path"]).resolve()
    if not path.is_file() or _hash_file(path) != item.get("sha256"):
        raise ValueError(f"{description} file/hash mismatch")
    return path


def _is_hash(value):
    return isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdef" for char in value)


def _read_config(path):
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(config, dict):
        raise ValueError("calibration config must be an object")
    if set(config) & {"expected", "reference_verdict", "reference_review", "gold_label", "expected_verdict"}:
        raise ValueError("reference labels must not be supplied to the judge config")
    for field in PATH_FIELDS:
        if config.get(field):
            config[field] = str((path.parent / config[field]).resolve())
    checked_repeats(config)
    return config


def reference_sha256(case):
    """The independent review binds its label to this exact case and frozen inputs."""
    return canonical_hash({field: case[field] for field in REFERENCE_FIELDS})


def _snapshot(config, channel, code_sha256):
    if not config.get("source"):
        raise ValueError("calibration requires the actual archived source, not evidence-only hashes")
    spec_raw = Path(config["specification"]).read_bytes()
    spec = json.loads(spec_raw.decode("utf-8-sig"))
    requirement_context_by_atom(spec)
    if config.get("plan"):
        plan_raw = Path(config["plan"]).read_bytes()
        plan = json.loads(plan_raw)
        plan_sha = hashlib.sha256(plan_raw).hexdigest()
        if plan.get("spec_sha256") != hashlib.sha256(spec_raw).hexdigest():
            raise ValueError("calibration plan is bound to another specification")
    else:
        plan = plan_specification(spec, hashlib.sha256(spec_raw).hexdigest())
        plan_sha = canonical_hash(plan)
    planned = verified_plan_rows(spec, plan)
    effective = dict(config)
    if channel == "static":
        chunk_size = config.get("chunk_size", 1)
        if type(chunk_size) is not int or chunk_size != 1:
            raise ValueError("calibration requires independent single-atom judgments")
        effective["chunk_size"] = chunk_size
    if channel in {"visual", "runtime"}:
        actions, metadata = resolve_action_plan(config, spec_raw)
        if channel == "visual" and metadata is not None:
            effective.update(actions=actions, action_plan_metadata=metadata)
    evidence = None
    evidence_sha = None
    if channel != "static":
        if not config.get("evidence_dir") or config.get("capture") is not False:
            raise ValueError("calibration requires frozen evidence_dir and capture=false")
        evidence = json.loads((Path(config["evidence_dir"]) / "evidence.json").read_text())
        evidence_sha = evidence_identity(config["evidence_dir"], evidence)
    source_hashes, verification = source_identity(config, evidence)
    if verification != "verified" or not source_hashes:
        raise ValueError("calibration source must be present and verified")
    identity = build_identity(effective, spec_raw, PROMPTS[channel], code_sha256, source_hashes,
                              source_verification=verification, evidence_sha256=evidence_sha, plan_sha256=plan_sha)
    frozen = {"source_sha256": canonical_hash(source_hashes), "evidence_sha256": evidence_sha,
              "evaluation_plan_sha256": plan_sha, "action_plan_sha256": identity["action_plan_sha256"],
              "run_identity_sha256": identity["identity_sha256"]}
    return frozen, identity, planned


def freeze_input_identity(config, channel):
    """Freeze a config file, or a config mapping whose paths are already resolved."""
    if not isinstance(config, dict):
        config = _read_config(Path(config).resolve())
    return _snapshot(config, channel, evaluator_fingerprint()[1])[0]


def _load_case(base, manifest, case, *, for_run=False):
    config_path = _hashed_artifact(base, case["config"], "calibration config")
    spec_path = _hashed_artifact(base, case["specification"], "calibration specification")
    config = _read_config(config_path)
    if (Path(config["specification"]) != spec_path or config.get("task") != case["task"]
            or config.get("judge_model") != manifest["judge_model"]
            or config.get("repeats", 2) != manifest["repeats"]):
        raise ValueError("calibration configuration differs from frozen manifest")
    frozen, identity, planned = _snapshot(config, case["channel"], manifest["evaluator_code_sha256"])
    inputs = case.get("input_identity") or {}
    if not _is_hash(inputs.get("run_identity_sha256")):
        raise ValueError("calibration requires a frozen run identity")
    for field, value in frozen.items():
        if field == "run_identity_sha256" and not for_run:
            continue  # A historical report does not depend on the current endpoint/environment.
        if field not in inputs or inputs[field] != value:
            raise ValueError(f"calibration {field} changed after reference review")
    expected_ids = {atom_id for atom_id, row in planned.items()
                    if (row["route"] == {"visual": "native_visual", "runtime": "runtime_state"}.get(case["channel"])
                        or case["channel"] == "static" and row["static_code_required"])}
    if expected_ids != {case["atom_id"]}:
        raise ValueError("calibration case must select exactly its one declared atom in the requested channel")
    return config, identity


def load_manifest(path):
    path = Path(path).resolve()
    manifest = json.loads(path.read_text())
    digest = canonical_hash({key: value for key, value in manifest.items() if key != "manifest_sha256"})
    if manifest.get("schema") != "protocol-calibration/v1" or manifest.get("manifest_sha256") != digest:
        raise ValueError("calibration manifest schema/hash mismatch")
    checked_repeats({"repeats": manifest.get("repeats")})
    if not isinstance(manifest.get("judge_model"), str) or not manifest["judge_model"].strip():
        raise ValueError("calibration requires an explicit judge model")
    if not _is_hash(manifest.get("evaluator_code_sha256")):
        raise ValueError("calibration requires a frozen evaluator hash")
    cases = manifest.get("cases") or []
    if not isinstance(cases, list) or not cases:
        raise ValueError("calibration requires nonempty cases")
    ids, outputs, splits = set(), [], defaultdict(dict)
    for case in cases:
        for field in ("id", "task", "task_family", "atom_id", "reference_author"):
            if not isinstance(case.get(field), str) or not case[field].strip() or case[field] != case[field].strip():
                raise ValueError(f"calibration requires a nonempty canonical {field}")
        if case["id"] in ids:
            raise ValueError("calibration requires unique cases")
        ids.add(case["id"])
        if (case.get("channel") not in JUDGES or case.get("expected") not in {"PASS", "FAIL", "UNKNOWN"}
                or case.get("split") not in {"development", "heldout"}):
            raise ValueError("invalid calibration channel, reference or split")
        review = case.get("reference_review") or {}
        reviewer = str(review.get("reviewer") or "").strip()
        if (review.get("status") != "agreed" or not reviewer
                or reviewer.casefold() == case["reference_author"].casefold()
                or review.get("reference_sha256") != reference_sha256(case)):
            raise ValueError("calibration reference requires an independent reviewer bound to these exact inputs and label")
        _hashed_artifact(path.parent, review.get("evidence"), "independent reference review")
        config, _ = _load_case(path.parent, manifest, case)
        output = Path(config["output"])
        if any(output.is_relative_to(other) or other.is_relative_to(output) for other in outputs):
            raise ValueError("calibration cases cannot share or nest output directories")
        outputs.append(output)
        for field in ("source", "evidence_dir"):
            if config.get(field):
                source = Path(config[field])
                if output.is_relative_to(source) or source.is_relative_to(output):
                    raise ValueError("calibration outputs must be separate from frozen inputs")
        for field, value in (("task", case["task"].casefold()), ("task_family", case["task_family"].casefold()),
                             ("source", case["input_identity"]["source_sha256"]),
                             ("evidence", case["input_identity"].get("evidence_sha256"))):
            if value is None:
                continue
            if value in splits[field] and splits[field][value] != case["split"]:
                raise ValueError(f"{field} leaks across development and heldout splits")
            splits[field][value] = case["split"]
    return manifest


def wilson(successes, count):
    if not count:
        return None
    z = 1.959963984540054
    p = successes / count
    scale = 1 + z * z / count
    center = (p + z * z / (2 * count)) / scale
    radius = z * ((p * (1 - p) / count + z * z / (4 * count * count)) ** 0.5) / scale
    return [max(0, center - radius), min(1, center + radius)]


def _receipt(path, manifest, *, create=False):
    receipt_path = path.with_name(path.name + ".run.json")
    receipt = {"schema": "protocol-calibration-run/v1", "manifest_sha256": manifest["manifest_sha256"],
               "evaluator_code_sha256": manifest["evaluator_code_sha256"]}
    if receipt_path.exists():
        if json.loads(receipt_path.read_text()) != receipt:
            raise ValueError("calibration run receipt belongs to another frozen manifest")
    elif create:
        atomic_write_json(receipt_path, receipt, exclusive=True)
    return receipt_path.exists()


def _validate_result(result, case, manifest, current_identity):
    identity = result["run_identity"]
    inputs = case["input_identity"]
    judged_ids = result.get("judged_atom_ids", [atom["atom_id"] for atom in result["atoms"]])
    if set(judged_ids) != {case["atom_id"]}:
        raise ValueError("calibration result judged atoms differ from its frozen single atom")
    if (identity.get("identity_sha256") != inputs["run_identity_sha256"]
            or identity.get("effective_config") != current_identity["effective_config"]):
        raise ValueError("calibration result configuration/run identity differs from the frozen case")
    for field, expected in (("evaluator_code_sha256", manifest["evaluator_code_sha256"]),
                            ("specification_sha256", case["specification"]["sha256"]),
                            ("evaluation_plan_sha256", inputs["evaluation_plan_sha256"]),
                            ("evidence_sha256", inputs["evidence_sha256"]),
                            ("action_plan_sha256", inputs["action_plan_sha256"])):
        if identity.get(field) != expected or result.get(field) != expected:
            raise ValueError(f"calibration result {field} mismatch")
    if (canonical_hash(identity.get("source_file_hashes")) != inputs["source_sha256"]
            or result.get("source_sha256") != inputs["source_sha256"]
            or result.get("judge_model") != manifest["judge_model"]):
        raise ValueError("calibration result input or judge identity mismatch")
    if (identity["effective_config"]["repeats"] != manifest["repeats"]
            or set(result.get("judge_models_used") or []) - {manifest["judge_model"]}):
        raise ValueError("calibration result repeat policy or model mix differs from manifest")


def report(path):
    path = Path(path).resolve()
    manifest = load_manifest(path)
    receipt = _receipt(path, manifest)
    rows, groups = [], defaultdict(list)
    for case in manifest["cases"]:
        config, identity = _load_case(path.parent, manifest, case)
        result_path = Path(config["output"]) / "result.json"
        row = {key: case[key] for key in ("id", "task", "task_family", "split", "channel", "expected")}
        if result_path.exists():
            if not receipt:
                raise ValueError("calibration results lack a pre-execution frozen manifest receipt")
            result = read_channel(result_path)
            _validate_result(result, case, manifest, identity)
            matches = [atom for atom in result["atoms"] if atom["atom_id"] == case["atom_id"]]
            if len(matches) != 1:
                raise ValueError("calibration result does not uniquely identify the frozen atom")
            # Never let result metadata overwrite the independent label/split. Recompute
            # from provenance-verified repeats; host-preflight UNKNOWN is not a judgment.
            row.update(summarize_repeats(matches[0]["repeat_observations"], manifest["repeats"]))
            row["provenance_status"] = result["provenance_status"]
        else:
            row.update(summarize_repeats([], manifest["repeats"]))
            row["provenance_status"] = "pending"
        row["observed"] = (row["verdicts"][0] if row["all_state_agreement"] else
                           "FLIP" if row["judgments_completed"] else
                           "PARTIAL" if row["completed_repeats"] else "UNJUDGED")
        row["production_verdict"] = row["observed"] if row["observed"] in {"PASS", "FAIL", "UNKNOWN"} else "UNKNOWN"
        rows.append(row)
        groups[f"{case['split']}/{case['channel']}"].append(row)
    metrics = {}
    for group, atoms in groups.items():
        counts = Counter(f"{row['expected']}->{row['observed']}" for row in atoms)
        correct = sum(row["expected"] == row["observed"] for row in atoms)
        summary = summarize_atoms(atoms)
        metrics[group] = {**summary, "tasks": sorted({row["task"] for row in atoms}),
            "task_families": sorted({row["task_family"] for row in atoms}),
            "reference_matches": correct, "reference_match_rate_all_planned": correct / len(atoms),
            "reference_match_rate_fully_judged": correct / summary["fully_judged_atoms"] if summary["fully_judged_atoms"] else None,
            "confusion": dict(counts),
            "false_pass": sum(row["observed"] == "PASS" and row["expected"] != "PASS" for row in atoms),
            "false_fail": sum(row["observed"] == "FAIL" and row["expected"] != "FAIL" for row in atoms),
            "first_attempt_stability_wilson95": wilson(summary["first_attempt_stable_atoms"], summary["first_attempt_fully_judged_atoms"]),
            "final_stability_wilson95": wilson(summary["stable_atom_count"], summary["fully_judged_atoms"])}
    return {"schema": "protocol-calibration-report/v1", "manifest_sha256": manifest["manifest_sha256"],
            "formal_ranking": False, "accuracy_claim_supported": False, "groups": metrics, "cases": rows,
            "notes": ["Curated diagnostic probes are not official task scores or population accuracy certification.",
                      "Wilson intervals describe case counts; cases within a task are correlated.",
                      "First-response metrics exclude repairs; missing responses remain in planned completion denominators.",
                      "UNJUDGED/PARTIAL and host-preflight UNKNOWN are not completed judge observations.",
                      "Reference matching among fully judged probes is separate from all-planned protocol yield.",
                      "FLIP is retained for analysis and yields UNKNOWN in production merging."]}


def run(path):
    path = Path(path).resolve()
    manifest = load_manifest(path)
    if evaluator_fingerprint()[1] != manifest["evaluator_code_sha256"]:
        raise ValueError("evaluator changed after calibration was frozen")
    if not _receipt(path, manifest):
        for case in manifest["cases"]:
            config, _ = _load_case(path.parent, manifest, case, for_run=True)
            output = Path(config["output"])
            if any((output / name).exists() for name in ("run-identity.json", "manifest.json", "result.json")) or any(output.rglob("judgment*.json")):
                raise ValueError("existing outputs predate the frozen calibration run; use fresh outputs")
        _receipt(path, manifest, create=True)
    # The evaluator and references are fixed before any development or heldout call.
    for case in sorted(manifest["cases"], key=lambda row: row["split"] != "development"):
        current = load_manifest(path)
        if current["manifest_sha256"] != manifest["manifest_sha256"] or evaluator_fingerprint()[1] != manifest["evaluator_code_sha256"]:
            raise ValueError("manifest/evaluator changed during calibration")
        config, _ = _load_case(path.parent, manifest, case, for_run=True)
        JUDGES[case["channel"]](config)
        if evaluator_fingerprint()[1] != manifest["evaluator_code_sha256"]:
            raise ValueError("evaluator changed during calibration")
        _load_case(path.parent, manifest, case, for_run=True)
        print(json.dumps({"case_finished": case["id"], "channel": case["channel"]}), flush=True)
    if load_manifest(path)["manifest_sha256"] != manifest["manifest_sha256"]:
        raise ValueError("manifest changed during calibration")
    return report(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    write_json(args.output, report(args.manifest) if args.report_only else run(args.manifest))


if __name__ == "__main__":
    main()
