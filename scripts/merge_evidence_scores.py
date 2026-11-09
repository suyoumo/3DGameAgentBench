"""Merge independently judged evidence without hiding flips or changing run identities."""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

from app.services.evidence_contract import canonical_hash
from app.services.judge_repeat_metrics import first_attempt_for_atom, summarize_atoms, summarize_repeats
from app.services.judge_provenance import read_first_invocation, verify_accepted
from scripts.plan_evaluation import plan_specification, verified_plan_rows
from scripts.static_evidence_judge import aggregate_atom_summaries

SCHEMA = "merged-evidence-score/v3"
VERDICTS = {"PASS", "FAIL", "UNKNOWN"}


def _check_invocation_policy(work, verified, identity):
    config = identity.get("effective_config") or {}
    provider = identity.get("provider") or {}
    process = verified["process"]
    if process.get("model") != config.get("judge_model"):
        raise ValueError("saved invocation judge model identity mismatch")
    invocation = Path(work) / "invocations" / verified["invocation_id"]
    request = json.loads((invocation / "request.json").read_bytes())
    if request.get("temperature") != 0 or request.get("response_format") != {"type": "json_object"}:
        raise ValueError("saved invocation request policy mismatch")
    for key in ("endpoint_sha256", "max_output_tokens"):
        if key in provider and process.get(key) != provider[key]:
            raise ValueError(f"saved invocation provider {key} mismatch")
    if "max_output_tokens" in provider and request.get("max_tokens") != provider["max_output_tokens"]:
        raise ValueError("saved invocation request budget mismatch")
    disabled = process["model"].startswith("deepseek") or provider.get("disable_thinking") == "1"
    if disabled and request.get("thinking") != {"type": "disabled"}:
        raise ValueError("saved invocation thinking policy mismatch")
    if not disabled and request.get("reasoning_effort", "") != provider.get("reasoning_effort", ""):
        raise ValueError("saved invocation reasoning policy mismatch")


def _invocation_keys(work, verified):
    process = verified["process"]
    keys = [("invocation", verified["invocation_id"])]
    if process.get("status") == "completed":
        invocation = Path(work) / "invocations" / verified["invocation_id"]
        response_id = json.loads((invocation / "response-wire.bin").read_bytes()).get("id")
        if response_id:
            keys.append(("provider_response", process.get("endpoint_sha256"), process["model"], response_id))
    return keys


def _repeat_number(work, root, expected):
    parts = [part for part in Path(work).relative_to(root).parts if part.startswith("repeat-")]
    if len(parts) != 1:
        raise ValueError("saved judgment has ambiguous repeat identity")
    repeat = int(parts[0].removeprefix("repeat-"))
    if not 1 <= repeat <= expected:
        raise ValueError("saved judgment exceeds the frozen repeat count")
    return repeat


def _initial_job_atoms(work, identity):
    # The three writers append one compact JSON payload after their frozen template.
    prompt = (Path(work) / "prompt.txt").read_text()
    template, separator, material = prompt.rpartition("\n\n")
    if not separator or hashlib.sha256((template + separator).encode()).hexdigest() != identity.get("prompt_sha256"):
        raise ValueError("first invocation prompt template identity mismatch")
    payload = json.loads(material)
    atoms = payload.get("atoms", [payload.get("atom")])
    if not isinstance(atoms, list) or not atoms or any(not isinstance(atom, dict) or not atom.get("id") for atom in atoms):
        raise ValueError("first invocation prompt has no planned atom IDs")
    ids = [atom["id"] for atom in atoms]
    if len(ids) != len(set(ids)):
        raise ValueError("first invocation prompt repeats an atom ID")
    return ids


def _verified_attempt(work, document, identity):
    verified = verify_accepted(work, document)
    _check_invocation_policy(work, verified, identity)
    process = verified["process"]
    invocation = Path(work) / "invocations" / verified["invocation_id"]
    first = read_first_invocation(work)
    if first is None or first["process"].get("prompt_sha256") != document["input_prompt_sha256"]:
        raise ValueError("saved invocation first prompt identity mismatch")
    for key in ("model", "endpoint_sha256", "max_output_tokens", "reasoning_effort", "temperature"):
        if first["process"].get(key) != process.get(key):
            raise ValueError(f"saved invocation first/accepted provider {key} mismatch")
    attempt = document.get("accepted_attempt")
    if type(attempt) is not int or attempt < 1:
        raise ValueError("saved invocation lacks accepted attempt number")
    expected_name = "judgment" if attempt == 1 else f"judgment-repair-{attempt:02d}"
    if process.get("name") != expected_name:
        raise ValueError("saved invocation accepted attempt mismatch")
    initial_prompt = (Path(work) / "prompt.txt").read_bytes()
    actual_prompt = (invocation / "prompt.txt").read_bytes()
    if not actual_prompt.startswith(initial_prompt) or (attempt == 1 and actual_prompt != initial_prompt):
        raise ValueError("saved invocation accepted prompt identity mismatch")
    # Direct CLI resumes restart local attempt numbering; preserve their original failure history.
    histories = [json.loads(path.read_bytes()) for path in (Path(work) / "invocations").glob("*/process.json")]
    histories.sort(key=lambda row: (row.get("started_at", ""), row.get("invocation_id", "")))
    ordinal = next(index for index, row in enumerate(histories, 1)
                   if row.get("invocation_id") == verified["invocation_id"])
    return max(attempt, ordinal), _invocation_keys(work, verified) + _invocation_keys(work, first)


def read_channel(path):
    path = Path(path)
    result = json.loads(path.read_text())
    identity_path = path.parent / "run-identity.json"
    if not identity_path.exists():
        raise ValueError(f"channel has no immutable run identity: {path}")
    identity = json.loads(identity_path.read_text())
    result["run_identity"] = identity
    digest = identity.get("identity_sha256")
    if (digest != canonical_hash({key: value for key, value in identity.items() if key != "identity_sha256"})
            or result.get("run_identity_sha256") != digest):
        raise ValueError("channel run identity hash mismatch")
    expected = (identity.get("effective_config") or {}).get("repeats", 2)
    if type(expected) is not int or expected < 2:
        raise ValueError("channel requires an integer repeat count >= 2")
    atom_ids = {row["atom_id"] for row in result.get("atoms", [])}
    judged_ids = result.get("judged_atom_ids", list(atom_ids))
    if (not isinstance(judged_ids, list) or len(judged_ids) != len(set(judged_ids))
            or not set(judged_ids) <= atom_ids):
        raise ValueError("channel judged_atom_ids must be unique known atoms")
    samples, invocation_repeats, statuses, cached_workdirs = {}, {}, set(), set()

    def register(keys, repeat):
        for key in keys:
            if key in invocation_repeats and invocation_repeats[key] != repeat:
                raise ValueError("one provider invocation cannot certify different repeats")
            invocation_repeats[key] = repeat

    for judgment_path in path.parent.rglob("judgment.json"):
        document = json.loads(judgment_path.read_text())
        if document.get("run_identity_sha256") != digest:
            raise ValueError("saved judgment belongs to another run identity")
        work = judgment_path.parent
        cached_workdirs.add(work)
        prompt_path = work / "prompt.txt"
        if (not prompt_path.exists() or document.get("input_prompt_sha256") !=
                hashlib.sha256(prompt_path.read_bytes()).hexdigest()):
            raise ValueError("saved judgment prompt identity mismatch")
        repeat = _repeat_number(work, path.parent, expected)
        receipt = document.get("judge_provenance")
        status = "legacy_unverified" if receipt is None else receipt.get("status")
        if status == "verified":
            attempt, keys = _verified_attempt(work, document, identity)
            register(keys, repeat)
        elif status in {"legacy_unverified", "unverified"}:
            attempt = None
        else:
            raise ValueError("saved judgment has an invalid provenance receipt")
        statuses.add(status)
        verdict_rows = document.get("verdicts") or [document.get("result") or {}]
        for atom in verdict_rows:
            if atom.get("atom_id") not in judged_ids or atom.get("verdict") not in VERDICTS:
                raise ValueError("saved judgment has an invalid atom verdict")
            key = atom["atom_id"], repeat
            if key in samples:
                raise ValueError("duplicate saved atom/repeat judgment")
            samples[key] = {"verdict": atom["verdict"], "judgment_completed": status == "verified",
                            "accepted_attempt": attempt, "provenance_status": status,
                            "first_attempt": first_attempt_for_atom(work, atom["atom_id"]) if status == "verified" else None}
    first_only = {}
    for prompt_path in path.parent.rglob("prompt.txt"):
        work = prompt_path.parent
        parts = work.relative_to(path.parent).parts
        if work in cached_workdirs or "invocations" in parts or not any(part.startswith("repeat-") for part in parts):
            continue
        first = read_first_invocation(work)
        if first is None:
            continue
        repeat = _repeat_number(work, path.parent, expected)
        if first["process"].get("prompt_sha256") != hashlib.sha256(prompt_path.read_bytes()).hexdigest():
            raise ValueError("first invocation prompt identity mismatch")
        _check_invocation_policy(work, first, identity)
        register(_invocation_keys(work, first), repeat)
        statuses.add("verified")
        for atom_id in _initial_job_atoms(work, identity):
            if atom_id not in judged_ids:
                raise ValueError("first invocation contains an unplanned atom")
            key = atom_id, repeat
            if key in samples or key in first_only:
                raise ValueError("atom/repeat has more than one work directory")
            first_only[key] = first_attempt_for_atom(work, atom_id)
    result["reported_repeat_metrics"] = {key: result.get(key) for key in
        ("stability", "all_state_agreement", "definitive_stability", "successful_judgments", "missing_judgments")}
    for atom in result.get("atoms", []):
        values = _raw_row(atom, expected)
        observations = []
        for repeat, verdict in enumerate(values, 1):
            saved = samples.get((atom["atom_id"], repeat))
            if saved is not None and saved["verdict"] != verdict:
                raise ValueError("channel summary differs from saved judgment")
            observations.append(saved or {"verdict": verdict, "judgment_completed": False,
                                          "first_attempt": first_only.get((atom["atom_id"], repeat))})
        atom.update(summarize_repeats(observations, expected))
        atom["repeat_observations"] = observations
    result.update(summarize_atoms(atom for atom in result.get("atoms", []) if atom["atom_id"] in judged_ids))
    result["provenance_status"] = ("verified" if statuses == {"verified"} else
                                   "legacy_unverified" if statuses == {"legacy_unverified"} else "unverified")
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


def _combine_verdicts(values):
    return "FAIL" if "FAIL" in values else "PASS" if values and all(value == "PASS" for value in values) else "UNKNOWN"


def _combined_repeat_metrics(rows, raw, repeat_count):
    channel_samples = {}
    for name, row in rows.items():
        channel_samples[name] = (row or {}).get("repeat_observations") or [
            {"verdict": verdict or "UNKNOWN", "judgment_completed": bool((row or {}).get("judgments_completed"))}
            for verdict in raw[name]]
    observations = []
    for index in range(repeat_count):
        selected = [values[index] for values in channel_samples.values()]
        complete = bool(selected) and all(row.get("judgment_completed") is True for row in selected)
        firsts = [row.get("first_attempt") for row in selected]
        first = None
        if selected and all(row is not None for row in firsts):
            first = {"valid": all(row["valid"] for row in firsts)}
            if first["valid"]:
                first["verdict"] = _combine_verdicts([row["verdict"] for row in firsts])
        attempts = [row["accepted_attempt"] for row in selected if row.get("accepted_attempt") is not None]
        observations.append({"verdict": _combine_verdicts([row["verdict"] for row in selected]),
                             "judgment_completed": complete, "first_attempt": first,
                             "accepted_attempt": max(attempts) if attempts else None})
    metrics = summarize_repeats(observations, repeat_count)
    per_channel = [summarize_repeats(values, repeat_count) for values in channel_samples.values()]
    # A conjunction can conceal one channel's flip (e.g. FAIL + PASS/FAIL); preserve that flip.
    metrics["all_state_agreement"] = bool(per_channel) and all(row["all_state_agreement"] for row in per_channel)
    metrics["definitive_repeat_sample"] = bool(per_channel) and all(row["definitive_repeat_sample"] for row in per_channel)
    metrics["first_attempt_all_state_agreement"] = bool(per_channel) and all(
        row["first_attempt_all_state_agreement"] for row in per_channel)
    metrics["combined_repeat_verdicts"] = metrics.pop("verdicts")
    return metrics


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
            merged.update(_combined_repeat_metrics(rows, raw, repeat_count))
            scopes = {name: row["evidence_scope"] for name, row in rows.items() if row and row.get("evidence_scope")}
            if scopes:
                merged["evidence_scopes"] = scopes
                merged["evidence_scope"] = next(iter(scopes.values()))
            merged_atoms.append(merged)
    result = aggregate_atom_summaries(spec, merged_atoms)
    completed = [row for row in merged_atoms if row["judgments_completed"]]
    definitive = [row for row in completed if row["definitive_repeat_sample"]]
    result.update(summarize_atoms(merged_atoms))
    result.update({"schema": SCHEMA, "task": anchor["task"], "checkpoint": anchor["checkpoint"],
                   "model": anchor["model"], "specification_sha256": specification_sha256,
                   "source_sha256": anchor["source_sha256"], "evaluation_plan_sha256": plan_sha256,
                   "admission_status": "diagnostic", "formal_ranking": False,
                   "channel_identities": {name: row["run_identity"] for name, row in channels.items()},
                   "repeat_metric_unit": "atom_repeat_across_required_channels",
                   "channel_repeat_metrics": {name: summarize_atoms([
                       atom for atom in row["atoms"] if (
                           planned[atom["atom_id"]]["route"] == {"static": "static_source", "visual": "native_visual", "runtime": "runtime_state"}[name]
                           or (name == "static" and planned[atom["atom_id"]]["static_code_required"]
                               and planned[atom["atom_id"]]["route"] != "runtime_unsupported"))])
                       for name, row in channels.items()
                       if all("expected_repeats" in atom for atom in row.get("atoms", []))},
                   "judge_models_by_channel": {name: row["judge_model"] for name, row in channels.items()},
                   "new_game_execution": any(row.get("new_game_execution") is True for row in channels.values()),
                   "evidence_new_game_execution": any(row.get("evidence_new_game_execution") is True for row in channels.values()),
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
    parser.add_argument("--static", type=Path)
    parser.add_argument("--visual", type=Path)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not any((args.static, args.visual, args.runtime)):
        parser.error("supply at least one evidence channel: --static, --visual, or --runtime")
    spec_raw = args.specification.read_bytes()
    spec = json.loads(spec_raw.decode("utf-8-sig"))
    plan_raw = args.plan.read_bytes() if args.plan else None
    result = merge_round(spec, read_channel(args.static) if args.static else None,
                         read_channel(args.visual) if args.visual else None,
                         read_channel(args.runtime) if args.runtime else None,
                         json.loads(plan_raw) if plan_raw else None,
                         hashlib.sha256(plan_raw).hexdigest() if plan_raw else None,
                         hashlib.sha256(spec_raw).hexdigest())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: result[key] for key in ("task", "checkpoint", "model", "weighted_coverage", "counts", "stability")}))


if __name__ == "__main__":
    main()
