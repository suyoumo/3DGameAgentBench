"""Judge a captured pilot through the integrated channels with bounded concurrency."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import shutil
from pathlib import Path
import sys
import time
import tempfile
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.static_evidence_judge import evaluate_round, write_json
from scripts.native_visual_judge import evaluate_visual, resolve_action_plan
from scripts.runtime_evidence_judge import evaluate_runtime
from scripts.merge_evidence_scores import merge_round, read_channel
from scripts.plan_evaluation import plan_specification, verified_plan_rows
from scripts.validate_evaluation import validate
from scripts.release_readiness import evaluate as evaluate_release
from app.services.evidence_contract import canonical_hash
from app.services.evaluation_identity import output_lock
from app.services.evaluation_identity import cached_response, checked_repeats, evidence_identity, source_identity
from app.services.release_artifacts import _parent_scores

CHANNELS = ("static", "visual", "runtime")
INPUT_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError)


def _json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _required_channels(row):
    names = {"static_source": ["static"], "native_visual": ["visual"],
             "runtime_state": ["runtime"], "runtime_unsupported": []}[row["route"]]
    return ["static", *names] if names and row["static_code_required"] and "static" not in names else names


def _check_inputs(config, channel, task, spec_path, plan_path, plan):
    config = dict(config)
    config.setdefault("workers", 2)
    if channel == "static":
        config.setdefault("chunk_size", 1)
    if type(config["workers"]) is not int or not 1 <= config["workers"] <= 2:
        raise ValueError("workers must be an integer from one to two")
    repeats = checked_repeats(config)
    for key in ("task", "checkpoint", "model", "source", "output", "specification", "plan"):
        if not config.get(key):
            raise ValueError(f"missing config field: {key}")
    if config["task"] != task or config["checkpoint"] != plan.get("checkpoint"):
        raise ValueError("config task/checkpoint differs from task directory or plan")
    for key, path in (("specification", spec_path), ("plan", plan_path)):
        if Path(config[key]).read_bytes() != path.read_bytes():
            raise ValueError(f"config {key} differs from task {path.name}")
    source = Path(config["source"])
    if not source.is_dir() or not (source / config.get("entry", "index.html")).is_file():
        raise ValueError(f"source directory/entry is missing: {source}")
    if channel == "runtime" and not config.get("evidence_dir"):
        raise ValueError("missing config field: evidence_dir")
    evidence = evidence_sha = None
    if channel != "static":
        evidence_dir = Path(config.get("evidence_dir", config["output"]))
        evidence = _json(evidence_dir / "evidence.json")
        evidence_sha = evidence_identity(evidence_dir, evidence)
    source_hashes, _ = source_identity(config, evidence)
    actions, action = resolve_action_plan(config, spec_path.read_bytes())
    if channel == "visual" and action is not None:
        config.update(actions=actions, action_plan_metadata=action)
    expected = {"specification_sha256": _sha(spec_path), "evaluation_plan_sha256": _sha(plan_path),
                "source_file_hashes": source_hashes, "evidence_sha256": evidence_sha,
                "action_plan_sha256": (action or {}).get("action_plan_sha256")}
    output = Path(config["output"])
    identity_path = output / "run-identity.json"
    if identity_path.exists():
        identity = _json(identity_path)
        if identity.get("identity_sha256") != canonical_hash({k: v for k, v in identity.items() if k != "identity_sha256"}):
            raise ValueError("saved run identity hash mismatch")
        for key, value in expected.items():
            if identity.get(key) != value:
                raise ValueError(f"saved run {key} differs from actual inputs; use a new output directory")
        # Compare archived inputs, not today's provider environment or evaluator version.
        effective = identity.get("effective_config") or {}
        excluded = {"output", "source", "specification", "evidence_dir", "plan", "action_plan",
                    "capture", "action_plan_metadata", "api_key", "access_token"}
        actual = {k: v for k, v in config.items() if k not in excluded}
        actual.update(judge_model=config.get("judge_model", "deepseek-flash"), repeats=repeats,
                      timeout=config.get("timeout", 900), max_attempts=config.get("max_attempts", 3),
                      navigation_scheme=config.get("navigation_scheme", "http"),
                      initial_wait_ms=config.get("initial_wait_ms", 400),
                      scope_evidence_by_atom=config.get("scope_evidence_by_atom", False))
        if actual != effective:
            raise ValueError("saved run effective configuration differs from channel config")
    elif (output / "result.json").exists() or any(output.rglob("judgment.json")):
        raise ValueError("saved results have no immutable run identity")
    return config, {"status": "VALID", "output": str(output), "repeats": repeats,
                    "source_sha256": canonical_hash(source_hashes), "evidence_sha256": evidence_sha}


def _inspect(root):
    contexts, errors = [], []
    if not root.is_dir():
        return contexts, [f"pilot root is missing: {root}"]
    for task in sorted(p for p in root.iterdir() if p.is_dir()):
        variants = sorted(p for p in task.iterdir() if p.is_dir() and (
            p.name in {"candidate", "negative"} or any(p.glob("*-config.json"))))
        if not variants and not any((task / name).exists() for name in ("specification.json", "evaluation-plan.json")):
            continue
        if not variants:
            errors.append(f"{task.name}: no variant configurations")
        for variant in variants:
            row = {"task": task.name, "variant": variant.name, "errors": [], "channels": {},
                   "_configs": {}, "_planned": {}}
            contexts.append(row)
            try:
                spec_path, plan_path = task / "specification.json", task / "evaluation-plan.json"
                spec, plan = _json(spec_path), _json(plan_path)
                inferred = plan_specification(spec, _sha(spec_path))
                if (plan.get("spec_sha256") != _sha(spec_path) or plan.get("task") != task.name
                        or any(plan.get(key) != inferred[key] for key in ("task", "checkpoint"))):
                    raise ValueError("evaluation plan specification hash/task mismatch")
                row.update(_spec=spec, _plan=plan, _spec_sha=_sha(spec_path), _plan_sha=_sha(plan_path),
                           _planned=verified_plan_rows(spec, plan))
                detailed_ids = {parent["criterion_id"] for parent in spec["detailed_rubrics"]["rubrics"]}
                original_ids = {parent["id"] for parent in (spec.get("input") or {}).get("rubrics", [])}
                row["missing_decomposition_parent_ids"] = sorted(
                    set(inferred["empty_parent_ids"]) | (original_ids - detailed_ids))
                row["scope"] = spec.get("scope") or {"kind": "declared_specification"}
                if not row["_planned"]:
                    raise ValueError("specification has no planned atoms")
                for atom in row["_planned"].values():
                    if atom["errors"]:
                        row["errors"].append(f"plan {atom['atom_id']}: {', '.join(atom['errors'])}")
            except INPUT_ERRORS as error:
                row["errors"].append(f"spec/plan: {error}")
            for channel in CHANNELS:
                if row["_planned"] and not any(channel in _required_channels(p) for p in row["_planned"].values()):
                    row["channels"][channel] = {"status": "NOT_REQUIRED", "result_status": "NOT_REQUIRED",
                                                "required_atoms": 0, "expected_judgments": 0}
                    continue
                path = variant / f"{channel}-config.json"
                try:
                    config = _json(path)
                    if "_spec" not in row:
                        raise ValueError("repair task specification/plan first")
                    config, metadata = _check_inputs(config, channel, task.name, spec_path, plan_path, plan)
                    row["_configs"][channel] = config
                    row["channels"][channel] = metadata
                except INPUT_ERRORS as error:
                    message = f"{channel}: {error}"
                    row["errors"].append(message)
                    row["channels"][channel] = {"status": "INVALID", "reason": str(error)}
            row["planned_atoms"] = len(row["_planned"])
            row["unsupported_atoms"] = sum(p["route"] == "runtime_unsupported" for p in row["_planned"].values())
            for name, metadata in row["channels"].items():
                count = sum(name in _required_channels(p) for p in row["_planned"].values())
                metadata["required_atoms"] = count
                metadata["expected_judgments"] = count * metadata.get("repeats", 2)
            configs = list(row["_configs"].values())
            for field in ("model", "repeats"):
                if len({c.get(field, 2) for c in configs}) > 1:
                    row["errors"].append(f"cross-channel {field} mismatch")
            judges = {name: c.get("judge_model", "deepseek-flash") for name, c in row["_configs"].items()}
            if len(set(judges.values())) > 1 and any((row.get("_plan", {}).get("judge_models_by_channel") or {}).get(name) != judge for name, judge in judges.items()):
                row["errors"].append("different judges require an explicit judge_models_by_channel plan")
            outputs = [str(Path(c["output"]).resolve()) for c in configs]
            if len(set(outputs)) != len(outputs):
                row["errors"].append("channel output directories must be distinct")
            if len({c["source_sha256"] for c in row["channels"].values() if c["status"] == "VALID"}) > 1:
                row["errors"].append("cross-channel source mismatch")
    if not contexts and not errors:
        errors.append("no task/variant configurations found")
    return contexts, errors


def _public(row):
    return {k: v for k, v in row.items() if not k.startswith("_")}


def preflight(root):
    rows, errors = _inspect(Path(root).resolve())
    return {"schema": "judge-quality-pilot-preflight/v1", "remote_calls": 0,
            "endpoint_checked": False, "note": "离线检查文件与身份，0远程调用；不验证端点可用性或余额。",
            "ok": not errors and all(not r["errors"] for r in rows),
            "errors": errors, "rows": [_public(row) for row in rows]}


def _validate_archived(row, channels, merged):
    """Adapt the pilot layout to the existing validator without changing archived files."""
    if "_plan" not in row:
        return None
    with tempfile.TemporaryDirectory(prefix="quality-pilot-report-") as temporary:
        base = Path(temporary)
        for name in ("merged", "spec", "plan", "reference", *CHANNELS):
            (base / name).mkdir()
        plan = dict(row["_plan"], atoms=list(row["_planned"].values()))
        write_json(base / "plan" / "plan.json", plan)
        write_json(base / "spec" / "specification.json", row["_spec"])
        relative = Path(row["task"]) / f"cp{plan['checkpoint']}"
        if merged:
            write_json(base / "merged" / relative / "result.json", merged)
        for name in CHANNELS:
            target = base / name / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if merged and channels[name] is not None:
                target.symlink_to(Path(row["_configs"][name]["output"]).resolve(), target_is_directory=True)
            else:
                # Empty temporary row carries the configured repeat count only, never a verdict.
                write_json(target / "result.json", {"task": row["task"], "checkpoint": plan["checkpoint"],
                    "repeats": row["channels"][name].get("repeats", 2), "atoms": []})
        model = next(iter(row["_configs"].values()), {}).get("model", "unknown")
        return validate(base / "merged", base / "spec", base / "reference", model,
                        base / "static", base / "visual", base / "runtime", base / "plan")


def _conflict_reviews(root, row):
    reviews = []
    for folder in (root, root / row["task"], root / row["task"] / row["variant"]):
        path = folder / "conflict-review.json"
        if not path.exists():
            continue
        try:
            document = _json(path)
            if isinstance(document, dict):
                records = document.get("conflicts", document.get("items", [document]))
            else:
                records = document
            if not isinstance(records, list):
                raise ValueError("conflict records must be a list")
        except INPUT_ERRORS as error:
            row["quality_notes"].append({"status": "invalid", "source_file": str(path), "reason": str(error)})
            continue
        for index, record in enumerate(records):
            try:
                if not isinstance(record, dict) or not record.get("atom_id"):
                    raise ValueError("conflict record requires atom_id")
                if (record.get("task", row["task"]) != row["task"] or
                        record.get("variant", row["variant"]) != row["variant"] or
                        record.get("checkpoint", row.get("_plan", {}).get("checkpoint")) != row.get("_plan", {}).get("checkpoint") or
                        record["atom_id"] not in row["_planned"]):
                    continue
                status = record.get("review_status", record.get("status"))
                if status is not None and not isinstance(status, str):
                    raise ValueError("conflict status must be text")
                verdict = record.get("review_verdict")
                if verdict is not None and (not isinstance(verdict, str) or verdict not in {"PASS", "FAIL", "UNKNOWN"}):
                    raise ValueError("conflict review_verdict must be PASS, FAIL or UNKNOWN")
                reviews.append({**record, "source_file": str(path),
                    "review_status": status, "open_issue": record.get("open_issue", record.get("reason")),
                    "open": status not in {"RESOLVED", "CLOSED"}})
            except INPUT_ERRORS as error:
                row["quality_notes"].append({"status": "invalid", "source_file": str(path),
                                             "record_index": index, "reason": str(error)})
    return reviews


def _reported_atoms(row, merged):
    observed = {atom["atom_id"]: atom for atom in (merged or {}).get("merged_atoms", [])}
    atoms = []
    for aid, planned in row["_planned"].items():
        saved = observed.get(aid, {})
        names = _required_channels(planned)
        judged = saved.get("judgments_completed", False)
        atom = {"atom_id": aid, "route": planned["route"], "verdict": saved.get("verdict", "UNKNOWN"),
                "judgments_completed": judged, "processing_completed": judged,
                "raw_verdicts_by_channel": saved.get("raw_verdicts_by_channel", {}),
                "expected_judgments": sum(row["channels"][name].get("repeats", 2) for name in names),
                "stable": saved.get("all_state_agreement") if judged else None,
                "reasoning": saved.get("reasoning", "Required repeated judgments are missing or failed.")}
        # A recorded capability limit is a completed disposition, not a judge vote.
        # Invalid contracts and unresolved legacy atoms still need repair.
        if (planned["route"] == "runtime_unsupported" and not planned["errors"]
                and not planned.get("unresolved_reason")
                and (set(planned["selected_evidence"]) & {"geometry", "audio", "video"}
                     or planned["claim_type"] in {"exact_geometry", "audio_behavior"})):
            disposition = {"kind": "capability_unavailable", "specification_sha256": row["_spec_sha"],
                           "evaluation_plan_sha256": row["_plan_sha"], "atom_id": aid,
                           "route": planned["route"], "selected_evidence": planned["selected_evidence"],
                           "claim_type": planned["claim_type"]}
            disposition["sha256"] = canonical_hash(disposition)
            atom.update(processing_completed=True, disposition=disposition,
                        reasoning="Required evidence capability is unavailable; no judge verdict was fabricated.")
        atoms.append(atom)
    return atoms


def _scoring_summary(row):
    statuses = {atom["atom_id"]: atom["verdict"] for atom in row["atoms"]}
    exclusions = []
    for review in row["conflict_reviews"]:
        aid = review["atom_id"]
        verdict = statuses[aid]
        mismatch = review.get("review_verdict") in {"PASS", "FAIL", "UNKNOWN"} and review["review_verdict"] != verdict
        if review["open"] or mismatch:
            exclusions.append({"atom_id": aid, "original_verdict": verdict, "score_verdict": "UNKNOWN",
                               "reason": review})
            statuses[aid] = "UNKNOWN"
    row["score_exclusions"] = exclusions
    row["scoring_verdict_counts"] = {v: sum(value == v for value in statuses.values()) for v in ("PASS", "FAIL", "UNKNOWN")}
    row["usable_signal"] = any(value in {"PASS", "FAIL"} for value in statuses.values())
    if "_spec" not in row:
        return
    spec = row["_spec"]
    scope = row["scope"]
    parent_authorized = (scope.get("parent_score_authorized") is not False
                         and scope.get("complete_parent") is not False
                         and scope.get("kind") != "diagnostic_atom_subset")
    if not parent_authorized:
        row["scoring"] = {"scope": scope, "parent_score_authorized": False,
                          "score_scope": scope.get("kind"), "parents": [], "scoped_parent_scores": [],
                          "score": None, "score_lower": None, "score_upper": None,
                          "score_exact": False, "score_scope_complete": False,
                          "reason": "The declared atom subset does not authorize parent scoring."}
        return
    declared_only = "rubrics" not in (spec.get("input") or {})
    if declared_only:
        # Legacy diagnostic archives do not declare a formal original inventory.
        # Use their detailed inventory only for a clearly labelled report interval.
        spec = {**spec, "input": {**(spec.get("input") or {}), "rubrics": [
            {"id": p["criterion_id"], "weight": p.get("weight", 1)} for p in spec["detailed_rubrics"]["rubrics"]]}}
    try:
        row["scoring"] = _parent_scores(spec, {
            "statuses": statuses,
            "ineligible_score_atoms": [item["atom_id"] for item in exclusions],
            "cases": [{"atom_id": a["atom_id"], "judgment_completed": a["judgments_completed"]}
                      for a in row["atoms"]]},
            {a["atom_id"] for a in row["atoms"] if a["processing_completed"]})
        if declared_only:
            row["scoring"]["score_scope"] = "declared_detailed_rubrics"
        row["scoring"].update(scope=scope, parent_score_authorized=True)
    except INPUT_ERRORS as error:
        row["errors"].append(f"parent scoring: {error}")


def _archive_interrupted_channel(root, task, variant, channel, config):
    """Preserve bytes the judge would overwrite when a process has no accepted cache."""
    output = Path(config["output"]).resolve()
    processes = sorted(output.rglob("*process.json"))
    if not processes:
        return None
    identity_path = output / "run-identity.json"
    identity = _json(identity_path) if identity_path.exists() else None
    interrupted = []
    seen_work = set()
    for process in processes:
        work = (process.parent.parent.parent if process.name == "process.json"
                and process.parent.parent.name == "invocations" else process.parent)
        if work in seen_work:
            continue
        seen_work.add(work)
        try:
            saved = _json(work / "judgment.json") if (work / "judgment.json").exists() else None
            if saved:
                if (saved.get("run_identity_sha256") != (identity or {}).get("identity_sha256")
                        or saved.get("input_prompt_sha256") != _sha(work / "prompt.txt")):
                    raise ValueError("cached judgment identity mismatch")
                if (saved.get("judge_provenance") or {}).get("status") == "verified":
                    from app.services.judge_provenance import verify_accepted
                    verify_accepted(work, saved)
            verdicts = (saved or {}).get("verdicts") or [(saved or {}).get("result") or {}]
            accepted = bool(saved) and all(v.get("atom_id") and v.get("verdict") in {"PASS", "FAIL", "UNKNOWN"} for v in verdicts)
        except INPUT_ERRORS:
            accepted = False
        if not accepted:
            interrupted.append(process.relative_to(output).as_posix())
    if not interrupted:
        return None
    created = datetime.now(timezone.utc)
    batch = root.with_name(root.name + "-resume-archives") / (created.strftime("%Y%m%dT%H%M%S.%fZ-") + uuid.uuid4().hex)
    destination = batch / task / variant / channel
    if destination.is_relative_to(output):
        raise ValueError("resume archive must be outside the channel output")
    hashes = lambda directory: {p.relative_to(directory).as_posix(): _sha(p)
                               for p in sorted(directory.rglob("*")) if p.is_file()}
    original_hashes = hashes(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(output, destination)  # copy2: separate files, never hard links
    if hashes(output) != original_hashes or hashes(destination) != original_hashes:
        raise ValueError("resume archive file hash verification failed; judge was not invoked")
    manifest = {"schema": "pilot-resume-archive/v1", "created_at": created.isoformat(),
                "pilot_root": str(root), "task": task, "variant": variant, "channel": channel,
                "source_directory": str(output), "archive_directory": str(destination),
                "original_run_identity": identity, "file_sha256": original_hashes,
                "uncached_processes": interrupted, "copy_verified": True}
    manifest_path = batch / "manifest.json"
    write_json(manifest_path, manifest)
    if _json(manifest_path) != manifest:
        raise ValueError("resume archive manifest verification failed; judge was not invoked")
    return manifest_path


def _resume_archives(root, row):
    archives = []
    for path in sorted(root.with_name(root.name + "-resume-archives").glob("*/manifest.json")):
        try:
            record = _json(path)
            if (record.get("pilot_root"), record.get("task"), record.get("variant")) == (str(root), row["task"], row["variant"]):
                archives.append({"manifest": str(path), "channel": record["channel"],
                                 "archive_directory": record["archive_directory"],
                                 "source_directory": record["source_directory"], "created_at": record["created_at"]})
        except INPUT_ERRORS as error:
            row["errors"].append(f"resume archive index {path}: {error}")
    return archives


def quality_report(root):
    """Read archived judgments; only write quality-status.json/md, never old summaries."""
    root = Path(root).resolve()
    rows, errors = _inspect(root)
    for row in rows:
        channels = {name: None for name in CHANNELS}
        for name, config in row["_configs"].items():
            from app.services.evaluation_record import summarize_evaluation
            try:
                resources = summarize_evaluation(Path(config["output"]))
                row["channels"][name]["resources"] = {
                    "all_recorded": resources["all_recorded"], "record_issues": resources["record_issues"],
                    "scope": "this channel output only; archived prior runs are listed separately",
                }
            except Exception as error:
                row["channels"][name]["resources"] = {"record_issues": [{"error": str(error)}]}
            try:
                channels[name] = read_channel(Path(config["output"]) / "result.json")
                row["channels"][name]["result_status"] = "READ"
            except INPUT_ERRORS as error:
                row["channels"][name]["result_status"] = "MISSING_OR_INVALID"
                row["errors"].append(f"{name} result: {error}")
        merged = None
        if "_spec" in row and any(channels.values()):
            try:
                merged = merge_round(row["_spec"], **channels, plan=row["_plan"],
                                     plan_sha256=row["_plan_sha"], specification_sha256=row["_spec_sha"])
            except INPUT_ERRORS as error:
                row["errors"].append(f"merge verification: {error}")
        validation = _validate_archived(row, channels, merged)
        metrics = validation["tasks"][row["task"]] if validation else {}
        atoms = _reported_atoms(row, merged)
        total, complete = metrics.get("expected_atoms", 0), metrics.get("completed_atoms", 0)
        counts = {v: metrics.get("atom_counts", {}).get(v, 0) for v in ("PASS", "FAIL", "UNKNOWN")}
        unsupported = metrics.get("unsupported_atoms", 0)
        processed = sum(a["processing_completed"] for a in atoms)
        missing_parents = row.get("missing_decomposition_parent_ids", [])
        row.update(atom_count=total, completed_atoms=complete, processed_atoms=processed,
                   missing_atoms=sum(not a["processing_completed"] for a in atoms),
                   unsupported_atoms=unsupported, verdict_counts=counts,
                   capability_unavailable_atoms=sum("disposition" in a for a in atoms),
                   processing_completed=bool(atoms) and processed == len(atoms) and not missing_parents,
                   judgment_completed=bool(atoms) and all(a["judgments_completed"] for a in atoms) and not missing_parents,
                   evidence_coverage=metrics.get("evidence_coverage"),
                   raw_stability={"stable_atoms": metrics.get("stable_atoms", 0), "completed_atoms": complete,
                                  "rate": metrics.get("stability"),
                                  "definitive_atoms": metrics.get("definitive_repeat_atoms", 0),
                                  "definitive_rate": metrics.get("definitive_stability")},
                   admission_status="diagnostic", formal_ranking=False, atoms=atoms, quality_notes=[])
        for name, metadata in row["channels"].items():
            quality = validation["channels"][name] if validation else {}
            metadata.update(expected_judgments=quality.get("expected_judgments", 0),
                            completed_judgments=quality.get("successful_judgments", 0),
                            missing_judgments=quality.get("missing_judgments", 0),
                            stability=quality.get("stability"), flips=quality.get("flips", []))
            for key in ("planned_atoms", "final_stability", "first_attempt_recorded_judgments",
                        "first_attempt_valid_judgments", "first_attempt_validity_rate",
                        "first_attempt_fully_judged_atoms", "first_attempt_stable_atoms",
                        "first_attempt_stability", "first_attempt_pair_completion_rate",
                        "repair_assisted_repeats", "repair_assisted_atoms", "provenance_statuses"):
                metadata[key] = quality.get(key)
        row["resume_archives"] = _resume_archives(root, row)
        row["conflict_reviews"] = _conflict_reviews(root, row)
        _scoring_summary(row)
        open_reviews = [review for review in row["conflict_reviews"] if review["open"]]
        row["independent_review_status"] = "OPEN" if open_reviews else "NO_OPEN_ISSUES_RECORDED"
        row["execution_status"] = "DIAGNOSTIC_COMPLETE" if row["processing_completed"] and not row["errors"] else "INCOMPLETE"
        row["status"] = ("REVIEW_REQUIRED" if row["execution_status"] == "INCOMPLETE" else
                         "DIAGNOSTIC_COMPLETE" if row["usable_signal"] else "INCONCLUSIVE")
        actions = []
        for review in open_reviews:
            actions.append(f"复核 {review['atom_id']} ({review.get('review_status', 'MISSING_STATUS')})："
                           f"{review.get('open_issue') or '补齐独立复核证据'}；保留原判词，争议项计分效果隔离为UNKNOWN。")
        if row["errors"]:
            actions.append("修复列出的文件/身份问题；只补缺评，身份变化须使用新输出目录。")
        if row["missing_atoms"]:
            actions.append("补齐所需通道的独立重复判词，或修复无效评分契约；缺评不计入稳定性。")
        if missing_parents:
            actions.append(f"以下父项尚无可评子项：{', '.join(missing_parents)}；已完成的其他原子保留，补拆分后继续。")
        if unsupported:
            actions.append("不支持的证据保留能力缺口记录与原分母；只有需要该项信号时才补通道或修订评分点。")
        if counts["UNKNOWN"]:
            actions.append("按原子检查触发、分支、观察窗口和判词翻转；补证或复核，UNKNOWN不折算FAIL。")
        if row["quality_notes"]:
            actions.append("附加质量材料存在格式问题，详见quality_notes；修复材料后可重新生成报告。")
        actions.append("正式准出状态见独立release_checks；日常诊断完成与正式计分资格分别报告。")
        row["next_actions"] = actions
    release_checks = []
    locations = {root, *(root / row["task"] for row in rows), *(root / row["task"] / row["variant"] for row in rows)}
    for path in sorted(folder / "release-input.json" for folder in locations if (folder / "release-input.json").exists()):
        try:
            result = evaluate_release(_json(path), base_dir=path.parent)
        except INPUT_ERRORS as error:
            result = {"status": "REVIEW_REQUIRED", "formal_ranking": False, "failed_reasons": [str(error)]}
        release_checks.append({"input": str(path), **{key: value for key, value in result.items()
                              if key in {"status", "task_status", "scope_status", "formal_ranking",
                                         "admission_status", "failed_reasons", "recommended_action",
                                         "scope", "verified_checkpoints"}}})
    report = {"schema": "judge-quality-pilot-status/v1", "root": str(root), "remote_calls": 0,
              "status": "REVIEW_REQUIRED" if errors or any(row["status"] == "REVIEW_REQUIRED" for row in rows)
                        else "DIAGNOSTIC_COMPLETE" if any(row["usable_signal"] for row in rows) else "INCONCLUSIVE",
              "execution_status": "DIAGNOSTIC_COMPLETE" if not errors and rows and all(
                  row["execution_status"] == "DIAGNOSTIC_COMPLETE" for row in rows) else "INCOMPLETE",
              "processing_completed": bool(rows) and not errors and all(row["processing_completed"] for row in rows),
              "judgment_completed": bool(rows) and not errors and all(row["judgment_completed"] for row in rows),
              "usable_signal": any(row["usable_signal"] for row in rows),
              "formal_ranking": False, "admission_status": "diagnostic", "errors": errors,
              "coverage_definition": "(PASS + FAIL) / selected atoms; UNKNOWN remains separate; not semantic requirement coverage",
              "stability_definition": "agreement of saved raw repeats among completed atoms; missing repeats excluded, no majority vote",
              "rows": [_public(row) for row in rows], "release_checks": release_checks}
    if not root.is_dir():
        return report
    write_json(root / "quality-status.json", report)
    lines = ["# 评估试点状态", "", "本报告离线重核验现有判词，未启动远程调用。诊断结果不能自动获得正式计分资格。", "",
             "证据覆盖＝(PASS + FAIL) / 本次所选原子；UNKNOWN单列。不是题面语义覆盖率。最终一致率仅统计有调用凭证且已完成的重复判词；首次响应与修复次数另列。", "",
             "| 题目 / 变体 | 处理 / 实际判分 / 总原子 | 覆盖 | 最终一致率 | 原始 PASS / FAIL / UNKNOWN | 缺评 / 不支持 | 执行 / 独立复核 | 状态 |",
             "|---|---:|---:|---:|---:|---:|---|---|"]
    percent = lambda value: "—" if value is None else f"{value:.1%}"
    for row in rows:
        counts = row["verdict_counts"]
        lines.append(f"| {row['task']} / {row['variant']} | {row['processed_atoms']} / {row['completed_atoms']} / {row['atom_count']} | {percent(row['evidence_coverage'])} | {percent(row['raw_stability']['rate'])} | {counts['PASS']} / {counts['FAIL']} / {counts['UNKNOWN']} | {row['missing_atoms']} / {row['unsupported_atoms']} | {row['execution_status']} / {row['independent_review_status']} | {row['status']} |")
    for row in rows:
        lines.extend(["", f"## {row['task']} / {row['variant']}", ""])
        for name, c in row["channels"].items():
            lines.append(f"- {name}：{c['completed_judgments']}/{c['expected_judgments']} 份所需判词完成；"
                         f"首次有效率 {percent(c['first_attempt_validity_rate'])}（已记录 {c['first_attempt_recorded_judgments']} 份）；"
                         f"首次完整重复组 {c['first_attempt_fully_judged_atoms']}/{c['planned_atoms']}；"
                         f"首次一致率 {percent(c['first_attempt_stability'])}；最终一致率 {percent(c['final_stability'])}；"
                         f"修复后接受 {c['repair_assisted_repeats']} 份。")
            if "all_recorded" in c.get("resources", {}):
                resources = c["resources"]["all_recorded"]
                usage, timing = resources["tokens"]["total_tokens"], resources["timing"]
                lines.append(f"  - 调用记录：{resources['calls']} 次；请求judge "
                             f"{', '.join(resources['requested_models']) or '未记录'}；实际返回 "
                             f"{', '.join(resources['actual_models']) or '未记录'}"
                             f"（{resources['actual_model_unavailable_calls']} 次未知）；"
                             f"已报告tokens {usage['known'] if usage['known'] is not None else '未知'}"
                             f"（{usage['unavailable_calls']} 次用量未知）；"
                             f"调用累计 {timing['call_seconds_sum']} 秒；"
                             f"记录调用跨度 {timing['recorded_call_span_seconds']} 秒。"
                             "包含失败与修复；不是整题端到端耗时，未叠加另列的续跑前归档。")
            elif "resources" in c:
                lines.append("  - 调用统计暂不可用；原评分结论保留，记录问题见resources.record_issues。")
        lines.extend(f"- 续跑前归档（{archive['channel']}）：{archive['archive_directory']}；哈希索引 {archive['manifest']}。" for archive in row["resume_archives"])
        lines.extend(f"- 独立复核：{review['atom_id']} / {review.get('review_status', 'MISSING_STATUS')}；来源 {review['source_file']}。" for review in row["conflict_reviews"])
        lines.extend(f"- 质量材料：{note['source_file']} / {note['reason']}。" for note in row["quality_notes"])
        lines.extend(f"- 计分隔离：{item['atom_id']} 原始{item['original_verdict']}保留，计分UNKNOWN。" for item in row["score_exclusions"])
        if "scoring" in row:
            score = row["scoring"]
            lines.append(f"- 父项得分区间：{percent(score['score_lower'])}–{percent(score['score_upper'])}；"
                         f"确定得分：{percent(score['score'])}；范围：{score['score_scope']}。")
        lines.extend(f"- {error}" for error in row["errors"])
        lines.extend(f"- 下一步：{action}" for action in row["next_actions"])
    lines.extend(["", "## 正式准出核验", ""])
    if not release_checks:
        lines.append("未找到 release-input.json；正式准出未核验。")
    for release in release_checks:
        lines.append(f"- {release['input']}：{release['status']}；formal_ranking={release['formal_ranking']}。")
        lines.extend(f"  - {reason}" for reason in release.get("failed_reasons", []))
    lines.extend(f"- {error}" for error in errors)
    (root / "quality-status.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report


def run(root):
    root = Path(root).resolve()
    checked = preflight(root)
    if not checked["ok"]:
        raise ValueError("Pilot preflight failed: " + json.dumps(checked, ensure_ascii=False))
    try:
        return _run_channels(root)
    finally:
        quality_report(root)


def _run_channels(root):
    rows = []
    preserve_summary = (root / "judgment-summary.json").exists()
    contexts, errors = _inspect(root)
    if errors or any(row["errors"] for row in contexts):
        raise ValueError("Pilot inputs changed after preflight")
    # Sequential channels and variants share a maximum of two live requests.
    for row in contexts:
        variant = root / row["task"] / row["variant"]
        started = time.monotonic()
        channels = {name: None for name in CHANNELS}
        for channel, invoke in (("static", evaluate_round), ("visual", evaluate_visual), ("runtime", evaluate_runtime)):
            if channel not in row["_configs"]:
                continue
            config = row["_configs"][channel]
            with output_lock(config["output"]):
                _archive_interrupted_channel(root, row["task"], row["variant"], channel, config)
                result = invoke(config)
            channels[channel] = read_channel(Path(config["output"]) / "result.json")
            print(json.dumps({"task": row["task"], "variant": row["variant"], "channel": channel,
                              "atoms": result.get("atom_count"), "verdict_counts": result.get("verdict_counts")}), flush=True)
        merged = None
        if any(channels.values()):
            merged = merge_round(row["_spec"], **channels, plan=row["_plan"],
                                 plan_sha256=row["_plan_sha"], specification_sha256=row["_spec_sha"])
            if not (variant / "merged.json").exists():
                write_json(variant / "merged.json", merged)
        rows.append({"task": row["task"], "variant": row["variant"],
                     "elapsed_seconds": round(time.monotonic() - started, 2),
                     "stability": (merged or {}).get("stability"),
                     "definitive_stability": (merged or {}).get("definitive_stability"),
                     "atoms": [{"id": atom["atom_id"], "verdict": atom["verdict"],
                                "raw": atom["raw_verdicts_by_channel"]} for atom in _reported_atoms(row, merged)]})
        if not preserve_summary:
            write_json(root / "judgment-summary.json", {"formal_ranking": False, "rows": rows})
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preflight-only", action="store_true", help="Validate frozen inputs locally; no judging or capture")
    modes.add_argument("--report-only", action="store_true", help="Recheck archived judgments and write quality-status.json/md")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if args.preflight_only:
        report = preflight(root)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1
    if args.report_only:
        report = quality_report(root)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["execution_status"] == "DIAGNOSTIC_COMPLETE" else 1
    run(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
