"""Native screenshot evidence and independent visual judgments for frozen atoms."""
from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
from collections import Counter
from datetime import datetime, timezone
from contextlib import contextmanager
from functools import partial
from http.server import ThreadingHTTPServer
import threading
from urllib.parse import quote
import uuid
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.deepseek_judge import invoke_deepseek_json
from app.services.judge_provenance import bind_accepted, record_host_validation
from app.services.judge_repeat_metrics import summarize_repeats, summarize_atoms, first_attempt_for_atom
from app.services.diagnostic_coverage import COVERAGE_PROMPT, validate_coverage, required_native_inputs, _matches_input
from app.services.evidence_contract import canonical_hash, evaluator_fingerprint
from app.services.requirement_context import requirement_context_by_atom
from app.services.scene_harness import digest_files, QuietHandler
from app.services.rubric_semantics import CLASSIFICATION_GUIDANCE, evidence_semantics_gap
from scripts.static_evidence_judge import write_json
from scripts.evidence_routing import evidence_selection
from scripts.plan_evaluation import plan_specification, verified_plan_rows
from app.services.evaluation_identity import (assert_inputs_unchanged, bind_output, build_identity,
    cache_metadata, cached_response, checked_repeats, exclusive_output, evidence_identity, immutable_text, source_identity)

SCHEMA = "native-visual-judge/v1"
VERDICTS = {"PASS", "FAIL", "UNKNOWN"}



def json_safe(value):
    if isinstance(value, float) and not math.isfinite(value):
        return "Infinity" if value > 0 else "-Infinity" if value < 0 else "NaN"
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    return value
PROMPT = """You are a visual game judge for one frozen atom. Use only the attached real browser screenshots and supplied native state/input records. Do not infer unobserved behavior from source, object names or HUD state alone. Assess only the image obligations in selected_evidence; source-code obligations are checked separately. Unselected evidence_any_of branches are not additional requirements. PASS requires the complete contract and visible evidence. FAIL requires an actual visible counterexample inside the required branch. If the required trigger was not executed or the required branch was not captured, the verdict is UNKNOWN, never FAIL; a different input is not a counterexample. For at-least-once, global, or throughout claims, an early no-event in a short capture is UNKNOWN unless the complete required window was observed. Otherwise UNKNOWN, especially when a required branch or interval was not captured. evidence_snapshots must contain exact strings from allowed_evidence_snapshot_labels (the snapshot label field), never paths, filenames, or invented labels. PASS/FAIL require at least one label; UNKNOWN may use an empty list. Return exactly one JSON object: {"verdict":"PASS|FAIL|UNKNOWN","evidence_snapshots":[],"reasoning":"specific visible evidence and coverage gaps"}. Keep reasoning under 500 characters. For an input-triggered before/after comparison, retain both the relevant pre-trigger baseline and post-trigger observations in evidence_snapshots and explain their roles. In that case, coverage.snapshot_labels must be a subset containing only decisive observations after the full required input sequence; keep the baseline in evidence_snapshots instead of deleting it. All existing trigger, branch, window, witness and evidence-reference checks still apply. This is native visual diagnostics, not a full formal trajectory or ranking.\n\n"""


PROMPT = PROMPT.rstrip() + " " + COVERAGE_PROMPT + CLASSIFICATION_GUIDANCE + "\n\n"


def visual_atoms(spec, planned=None):
    if planned is None:
        planned = verified_plan_rows(spec, plan_specification(spec, ""))
    return [(parent, atom) for parent in spec["detailed_rubrics"]["rubrics"]
            for atom in parent["atoms"] if planned[atom["id"]]["route"] == "native_visual"]


def resolve_action_plan(config, spec_raw):
    if not config.get("action_plan"):
        return config.get("actions"), None
    plan_raw = Path(config["action_plan"]).read_bytes()
    plan = json.loads(plan_raw)
    if plan.get("spec_sha256") != hashlib.sha256(spec_raw).hexdigest():
        raise ValueError("visual action plan is bound to a different specification")
    actions = [dict(action) for action in plan.get("actions", [])]
    atoms = {atom["id"]: atom for parent in json.loads(spec_raw)["detailed_rubrics"]["rubrics"]
             for atom in parent["atoms"]}
    mapped = set()
    for row in plan.get("atom_coverage", []):
        if row.get("trigger_mapping") is None:
            continue
        atom_id = row.get("atom_id")
        if atom_id not in atoms or atom_id in mapped:
            raise ValueError("trigger mapping must bind one known atom exactly once")
        mapped.add(atom_id)
        required = required_native_inputs(atoms[atom_id], row["trigger_mapping"])
        remaining = iter(actions)
        if any(not any(_matches_input(expected, actual) for actual in remaining) for expected in required):
            raise ValueError("trigger mapping sequence is absent from the frozen action plan")
    metadata = {"action_plan_sha256": hashlib.sha256(plan_raw).hexdigest(),
                "action_plan_content_sha256": plan.get("plan_sha256"),
                "action_plan_uncovered": plan.get("uncovered", []),
                "action_plan_atom_coverage": plan.get("atom_coverage", [])}
    return actions, metadata


def trigger_mapping_for_atom(atom_id, action_plan_metadata):
    return next((row["trigger_mapping"]
                 for row in (action_plan_metadata or {}).get("action_plan_atom_coverage", [])
                 if row.get("atom_id") == atom_id and row.get("trigger_mapping") is not None), None)


def scope_evidence_for_atom(atom_id, evidence, action_plan_metadata=None, enabled=False):
    if not enabled or not action_plan_metadata:
        return evidence, None
    coverage = next((row for row in action_plan_metadata.get("action_plan_atom_coverage", [])
                     if row.get("atom_id") == atom_id), {})
    action_indices = list(coverage.get("covered_action_indices") or [])
    selected = set(action_indices)
    previous = {index - 1 for index in selected if index > 0}
    snapshots = []
    for snapshot in evidence["snapshots"]:
        label = snapshot["label"]
        if "action_plan_index" in snapshot:
            if snapshot["action_plan_index"] in selected | previous:
                snapshots.append(snapshot)
            continue
        action = re.fullmatch(r"action-(\d+)", label)
        # Legacy capture labels are one-based; plan coverage indices are zero-based.
        if (label in {"file-title", "started", "reset"}
                or action and int(action.group(1)) - 1 in selected | previous):
            snapshots.append(snapshot)
    labels = [snapshot["label"] for snapshot in snapshots]
    scope_sha256 = canonical_hash({
        "atom_id": atom_id, "evidence_sha256": evidence["evidence_sha256"],
        "action_plan_sha256": action_plan_metadata.get("action_plan_sha256"),
        "action_plan_content_sha256": action_plan_metadata.get("action_plan_content_sha256"),
        "snapshot_labels": labels})
    scope = {"mode": "atom_actions", "atom_id": atom_id,
             "evidence_sha256": evidence["evidence_sha256"],
             "action_plan_sha256": action_plan_metadata.get("action_plan_sha256"),
             "action_plan_content_sha256": action_plan_metadata.get("action_plan_content_sha256"),
             "covered_action_indices": action_indices, "snapshot_labels": labels,
             "scope_sha256": scope_sha256}
    return dict(evidence, snapshots=snapshots), scope


def evidence_for_judge(evidence, *, attach_images):
    """Keep observations in the prompt; retain local identities only in the audit."""
    projected = {key: evidence[key] for key in (
        "inputs", "snapshots", "console", "events", "page_errors",
        "capture_capabilities", "duration_ms") if key in evidence}
    projected["inputs"] = [
        {key: value for key, value in row.items()
         if key not in {"entry", "source_atom_ids", "input_text_refs", "note"}}
        for row in evidence.get("inputs", [])]
    projected["snapshots"] = [
        {**{key: value for key, value in row.items() if key not in {"path", "image_index"}},
         **({"image_index": index} if attach_images else {})}
        for index, row in enumerate(evidence.get("snapshots", []))]
    if attach_images:
        projected["image_index_description"] = (
            "image_index is the zero-based order of the attached images. "
            "Cite each image using its snapshot label.")
    return projected


def validate_visual(atom, result, labels, *, evidence=None, planned=None, trigger_mapping=None):
    if not isinstance(result, dict) or result.get("verdict") not in VERDICTS:
        raise ValueError("invalid visual verdict")
    refs = result.get("evidence_snapshots") or []
    if any(not isinstance(ref, str) for ref in refs) or set(refs) - labels:
        raise ValueError("visual evidence references an unknown snapshot")
    if result["verdict"] in {"PASS", "FAIL"} and not refs:
        raise ValueError("decisive visual verdict requires an image reference")
    plan = planned or {}
    if result["verdict"] in {"PASS", "FAIL"}:
        selected = plan.get("selected_evidence") or evidence_selection(atom)["selected_evidence"]
        gap = evidence_semantics_gap(atom, selected)
        if gap:
            raise ValueError(gap)
    validate_coverage(atom, result, evidence, plan.get("selected_evidence", ["image"]),
                      plan.get("risks", []), trigger_mapping=trigger_mapping)
    return {"atom_id": atom["id"], "verdict": result["verdict"],
            "evidence_kind": "runtime_state" if plan.get("route") == "runtime_state" else "native_visual",
            "evidence_snapshots": refs,
            "reasoning": result.get("reasoning") or "", "judgment_completed": True,
            "coverage": result.get("coverage"), "failure_evidence": result.get("failure_evidence")}


def visual_summary(spec, repeats, evidence_scopes=None, planned=None):
    rows = []
    for parent, atom in visual_atoms(spec, planned):
        row = {"criterion_id": parent["criterion_id"], "atom_id": atom["id"],
               **summarize_repeats([run[atom["id"]] for run in repeats])}
        scope = (evidence_scopes or {}).get(atom["id"])
        if scope is not None:
            row["evidence_scope"] = scope
        rows.append(row)
    summary = summarize_atoms(rows)
    return {**summary, "all_state_agreement": summary["stability"],
            "verdict_counts": dict(Counter(state for row in rows for state in row["verdicts"])),
            "atoms": rows}



@contextmanager
def native_target(source, entry, scheme="http"):
    if scheme == "file":
        yield (source / entry).as_uri()
        return
    if scheme != "http":
        raise ValueError("navigation_scheme must be http or file")
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(
        QuietHandler, directory=str(source), entry_directory=str((source / entry).parent)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/{quote(entry, safe='/')}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


async def capture(config):
    from playwright.async_api import async_playwright
    source = Path(config["source"]).resolve()
    entry = config.get("entry", "index.html")
    output = Path(config["output"]).resolve()
    output.mkdir(parents=True, exist_ok=True)
    screenshots = output / "screenshots"
    screenshots.mkdir(exist_ok=True)
    snapshots = []
    errors = []
    console = []
    inputs = []
    capture_started = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()
    def elapsed():
        return round((time.monotonic() - started) * 1000, 3)
    source_hashes = digest_files(source)

    with native_target(source, entry, config.get("navigation_scheme", "http")) as target:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            page = await browser.new_page(viewport={"width": 1280, "height": 720})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: console.append({"type": message.type, "text": message.text,
                                                                "at_ms": elapsed()}))
            navigation_start = elapsed()
            await page.goto(target, wait_until="load")
            await page.wait_for_timeout(config.get("initial_wait_ms", 400))
            inputs.append({"kind": "navigation", "entry": entry,
                           "start_ms": navigation_start, "end_ms": elapsed()})
            async def snap(label, action_plan_index=None):
                state_start = elapsed()
                state = json_safe(await page.evaluate("window.__arena_state || null"))
                state_end = elapsed()
                path = screenshots / f"{label}.jpg"
                image_start = elapsed()
                await page.screenshot(path=str(path), type="jpeg", quality=75, full_page=True)
                snapshots.append({"label": label, "path": path.name, "state": state,
                                  "state_start_ms": state_start, "state_end_ms": state_end,
                                  "image_start_ms": image_start, "image_end_ms": elapsed(),
                                  "after_input_index": len(inputs) - 1,
                                  **({"action_plan_index": action_plan_index} if action_plan_index is not None else {})})
            await snap("file-title")
            exact_plan = config.get("action_plan_metadata") is not None
            if not exact_plan:
                input_start = elapsed()
                await page.keyboard.press("Enter")
                inputs.append({"kind": "press", "key": "Enter", "start_ms": input_start, "end_ms": elapsed()})
                input_start = elapsed()
                await page.wait_for_timeout(400)
                inputs.append({"kind": "wait", "ms": 400, "start_ms": input_start, "end_ms": elapsed()})
                await snap("started")
            configured_actions = config.get("actions")
            actions = ([{"kind": "hold", "key": "w", "ms": 600}]
                       if configured_actions is None else configured_actions)
            for index, action in enumerate(actions, 1):
                input_start = elapsed()
                kind, key, milliseconds = action["kind"], action.get("key", ""), action.get("ms", 200)
                if kind == "hold":
                    await page.keyboard.down(key)
                    await page.wait_for_timeout(milliseconds)
                    await page.keyboard.up(key)
                elif kind == "press":
                    await page.keyboard.press(key)
                elif kind == "key_down":
                    await page.keyboard.down(key)
                elif kind == "key_up":
                    await page.keyboard.up(key)
                elif kind == "wait":
                    await page.wait_for_timeout(milliseconds)
                elif kind == "wheel":
                    for field in ("x", "y", "delta_x", "delta_y"):
                        value = action.get(field)
                        if type(value) not in (int, float) or not math.isfinite(value):
                            raise ValueError(f"wheel action requires finite {field}")
                    await page.mouse.move(action["x"], action["y"])
                    await page.mouse.wheel(action["delta_x"], action["delta_y"])
                else:
                    raise ValueError("unsupported visual action: " + kind)
                input_end = elapsed()
                await page.wait_for_timeout(action.get("settle_ms", 250))
                inputs.append({**action, "start_ms": input_start, "end_ms": input_end,
                               "settled_ms": elapsed(), "action_plan_index": index - 1})
                await snap(f"action-{index:02d}", action_plan_index=index - 1)
            if not exact_plan and config.get("reset", True):
                input_start = elapsed()
                await page.keyboard.press("r")
                input_end = elapsed()
                await page.wait_for_timeout(300)
                inputs.append({"kind": "press", "key": "r", "start_ms": input_start,
                               "end_ms": input_end, "settled_ms": elapsed()})
                await snap("reset")
            await browser.close()
    if digest_files(source) != source_hashes:
        raise ValueError("source changed during native visual capture")
    evidence = {
        "schema": SCHEMA, "task": config["task"], "checkpoint": config["checkpoint"],
        "model": config["model"], "source": str(source), "entry": entry,
        "source_file_hashes": source_hashes, "snapshots": snapshots,
        "inputs": inputs, "page_errors": errors, "console": console, "new_game_execution": True,
        "capture_id": uuid.uuid4().hex, "started_at": capture_started,
        "navigation_scheme": config.get("navigation_scheme", "http"),
        "initial_wait_ms": config.get("initial_wait_ms", 400),
        "duration_ms": elapsed(),
        "capture_capabilities": {"endpoint_images": True, "timestamped_sparse_sequence": True,
                                 "native_state": True, "console": True, "game_events": False,
                                 "continuous_visual": False, "continuous_state": False},
    }
    evidence.update(config.get("action_plan_metadata") or {})
    evidence["evidence_sha256"] = canonical_hash(evidence)
    write_json(output / "evidence.json", evidence)
    return evidence


@exclusive_output
def evaluate_visual(config, *, model_call=invoke_deepseek_json):
    repeats = checked_repeats(config)
    code_hashes, code_sha256 = evaluator_fingerprint()
    spec_raw = Path(config["specification"]).read_bytes()
    spec = json.loads(spec_raw.decode("utf-8-sig"))
    requirement_contexts = requirement_context_by_atom(spec)
    plan = plan_specification(spec, hashlib.sha256(spec_raw).hexdigest())
    plan_sha256 = canonical_hash(plan)
    if config.get("plan"):
        plan_raw = Path(config["plan"]).read_bytes()
        plan = json.loads(plan_raw)
        if plan.get("spec_sha256") != hashlib.sha256(spec_raw).hexdigest():
            raise ValueError("visual evaluation plan is bound to a different specification")
        plan_sha256 = hashlib.sha256(plan_raw).hexdigest()
    planned = verified_plan_rows(spec, plan)
    actions, action_plan_metadata = resolve_action_plan(config, spec_raw)
    if action_plan_metadata is not None:
        config = dict(config, actions=actions, action_plan_metadata=action_plan_metadata)
    output = Path(config["output"]).resolve()
    evidence_dir = Path(config.get("evidence_dir", output)).resolve()
    evidence_path = evidence_dir / "evidence.json"
    if not evidence_path.exists() and (not config.get("capture", True) or config.get("evidence_dir")):
        raise ValueError("evidence.json is required in evidence_dir when capture is disabled")
    captured_now = not evidence_path.exists()
    if captured_now and any((output / name).exists() for name in ("run-identity.json", "manifest.json", "result.json")):
        raise ValueError("existing run is missing its evidence; use a new output directory")
    evidence = json.loads(evidence_path.read_text()) if not captured_now else asyncio.run(capture(config))
    evidence_sha256 = evidence_identity(evidence_dir, evidence)
    source_hashes, source_verification = source_identity(config, evidence)
    identity = build_identity(config, spec_raw, PROMPT, code_sha256, source_hashes,
                              source_verification=source_verification, evidence_sha256=evidence_sha256,
                              plan_sha256=plan_sha256)
    bind_output(output, identity)
    expected = visual_atoms(spec, planned)
    scoped_evidence = {}
    evidence_scopes = {}
    for _, atom in expected:
        atom_evidence, scope = scope_evidence_for_atom(
            atom["id"], evidence, action_plan_metadata, config.get("scope_evidence_by_atom", False))
        scoped_evidence[atom["id"]] = atom_evidence
        if scope is not None:
            evidence_scopes[atom["id"]] = scope
    jobs = [(parent, atom, repeat) for parent, atom in expected
            for repeat in range(1, repeats + 1)]
    image_dir = evidence_dir / "screenshots"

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
        prompt = PROMPT + json.dumps({"atom": atom, "parent_text": parent["original_text"],
                                      **({"requirement_context": requirement_contexts[atom["id"]]}
                                         if atom["id"] in requirement_contexts else {}),
                                      "selected_evidence": planned[atom["id"]]["selected_evidence"],
                                      "evidence_route": planned[atom["id"]].get("selected_evidence_route"),
                                      "required_native_inputs": required_inputs,
                                      "allowed_evidence_snapshot_labels": [row["label"] for row in atom_evidence["snapshots"]],
                                      "evidence": evidence_for_judge(atom_evidence, attach_images=True)}, ensure_ascii=False)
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
        images = [image_dir / snapshot["path"] for snapshot in atom_evidence["snapshots"]]
        for attempt in range(1, config.get("max_attempts", 3) + 1):
            if validation_error is not None:
                prompt += ("\nPrevious response failed host validation: " + str(validation_error)
                           + "\nUse only these supplied screenshot labels: " + ", ".join(sorted(labels)))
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
        return annotated({"atom_id": atom["id"], "verdict": "UNKNOWN", "evidence_kind": "native_visual",
                "evidence_snapshots": [], "reasoning": f"Visual judge failed after {attempt} attempts: {validation_error}"})

    with concurrent.futures.ThreadPoolExecutor(max_workers=config.get("workers", 2)) as pool:
        rows = list(pool.map(run, jobs))
    by_repeat = [dict() for _ in range(repeats)]
    for (_, _, repeat), row in zip(jobs, rows, strict=True):
        by_repeat[repeat - 1][row["atom_id"]] = row
    assert_inputs_unchanged(config, spec_raw, code_sha256, source_hashes, evidence_dir, evidence_sha256,
                            identity=identity, prompt=PROMPT)
    result = visual_summary(spec, by_repeat, evidence_scopes, planned)
    judge_models_used = set()
    for _, atom, repeat in jobs:
        process_path = output / atom["id"] / f"repeat-{repeat:02d}" / "judgment-process.json"
        if (process_path.parent / "judgment.json").exists() and process_path.exists():
            judge_models_used.add(json.loads(process_path.read_text()).get("model", "deepseek-flash"))
    result.update({"schema": SCHEMA, "task": config["task"], "checkpoint": config["checkpoint"],
                   "model": config["model"], "judge_model": config.get("judge_model", "deepseek-flash"),
                   "judge_models_used": sorted(judge_models_used),
                   "evaluator_code_sha256": code_sha256, "evaluator_code_hashes": code_hashes,
                   "source_file_hashes": evidence["source_file_hashes"],
                   "evidence_sha256": evidence_sha256, "evidence_dir": str(evidence_dir),
                   "run_identity_sha256": identity["identity_sha256"], "run_identity": identity,
                   "repeats": repeats,
                   "specification_sha256": identity["specification_sha256"],
                   "source_sha256": canonical_hash(source_hashes),
                   "source_verification": source_verification,
                   "evaluation_plan_sha256": plan_sha256,
                   "action_plan_sha256": identity["action_plan_sha256"],
                   "admission_status": "diagnostic", "formal_ranking": False,
                   "new_game_execution": captured_now,
                   "evidence_new_game_execution": bool(evidence.get("new_game_execution"))})
    write_json(output / "result.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--no-capture", action="store_true")
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8-sig"))
    if args.no_capture:
        config["capture"] = False
    result = evaluate_visual(config)
    print(json.dumps({key: result[key] for key in
                      ("task", "checkpoint", "model", "atom_count", "stable_atom_count",
                       "all_state_agreement", "verdict_counts")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
