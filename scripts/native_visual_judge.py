"""Native screenshot evidence and independent visual judgments for frozen atoms."""
from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.deepseek_judge import invoke_deepseek_json
from app.services.evidence_contract import canonical_hash, evaluator_fingerprint
from app.services.scene_harness import digest_files
from scripts.static_evidence_judge import write_json
from scripts.plan_evaluation import plan_specification, verified_plan_rows
from app.services.evaluation_identity import (assert_inputs_unchanged, bind_output, build_identity,
    cache_metadata, cached_response, checked_repeats, evidence_identity, immutable_text, source_identity)

SCHEMA = "native-visual-judge/v1"
VERDICTS = {"PASS", "FAIL", "UNKNOWN"}
MISSING_COVERAGE = re.compile(
    r"never (?:actually )?(?:satisfied|entered|captured|pressed|issued|fired|executed)|"
    r"not (?:captured|exercised|covered|executed)|uncovered|unverified|"
    r"evidence (?:is|was) insufficient|cannot be confirmed|required (?:trigger|branch)[^.]{0,100}"
    r"(?:never|not|missing|absent)|no [a-z0-9_-]+ (?:keypress|press|input)", re.IGNORECASE)


def json_safe(value):
    if isinstance(value, float) and not math.isfinite(value):
        return "Infinity" if value > 0 else "-Infinity" if value < 0 else "NaN"
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    return value
PROMPT = """You are a visual game judge for one frozen atom. Use only the attached real browser screenshots and supplied native state/input records. Do not infer unobserved behavior from source, object names or HUD state alone. Assess only the image obligations in selected_evidence; source-code obligations are checked separately. Unselected evidence_any_of branches are not additional requirements. PASS requires the complete contract and visible evidence. FAIL requires an actual visible counterexample inside the required branch. If the required trigger was not executed or the required branch was not captured, the verdict is UNKNOWN, never FAIL; a different input is not a counterexample. For at-least-once, global, or throughout claims, an early no-event in a short capture is UNKNOWN unless the complete required window was observed. Otherwise UNKNOWN, especially when a required branch or interval was not captured. evidence_snapshots must contain exact strings from allowed_evidence_snapshot_labels (the snapshot label field), never paths, filenames, or invented labels. PASS/FAIL require at least one label; UNKNOWN may use an empty list. Return exactly one JSON object: {"verdict":"PASS|FAIL|UNKNOWN","evidence_snapshots":[],"reasoning":"specific visible evidence and coverage gaps"}. Keep reasoning under 500 characters and cite only decisive snapshots. This is native visual diagnostics, not a full formal trajectory or ranking.\n\n"""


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
    if actions and actions[0].get("kind") == "press" and actions[0].get("key") == "Enter":
        actions = actions[1:]
    metadata = {"action_plan_sha256": hashlib.sha256(plan_raw).hexdigest(),
                "action_plan_content_sha256": plan.get("plan_sha256"),
                "action_plan_uncovered": plan.get("uncovered", []),
                "action_plan_atom_coverage": plan.get("atom_coverage", [])}
    return actions, metadata


def scope_evidence_for_atom(atom_id, evidence, action_plan_metadata=None, enabled=False):
    if not enabled or not action_plan_metadata:
        return evidence, None
    coverage = next((row for row in action_plan_metadata.get("action_plan_atom_coverage", [])
                     if row.get("atom_id") == atom_id), {})
    action_indices = list(coverage.get("covered_action_indices") or [])
    selected = set(action_indices)
    previous = {index - 1 for index in selected if index > 1}
    snapshots = []
    for snapshot in evidence["snapshots"]:
        label = snapshot["label"]
        action = re.fullmatch(r"action-(\d+)", label)
        if (label in {"file-title", "started", "reset"}
                or action and int(action.group(1)) in selected | previous):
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


def validate_visual(atom, result, labels):
    if not isinstance(result, dict) or result.get("verdict") not in VERDICTS:
        raise ValueError("invalid visual verdict")
    refs = result.get("evidence_snapshots") or []
    if any(not isinstance(ref, str) for ref in refs) or set(refs) - labels:
        raise ValueError("visual evidence references an unknown snapshot")
    if result["verdict"] in {"PASS", "FAIL"} and not refs:
        raise ValueError("decisive visual verdict requires an image reference")
    reasoning = result.get("reasoning") or ""
    if result["verdict"] == "FAIL" and MISSING_COVERAGE.search(reasoning):
        raise ValueError("FAIL requires an observed counterexample; an untriggered or uncovered branch is UNKNOWN")
    return {"atom_id": atom["id"], "verdict": result["verdict"],
            "evidence_kind": "native_visual", "evidence_snapshots": refs,
            "reasoning": result.get("reasoning") or "", "judgment_completed": True}


def visual_summary(spec, repeats, evidence_scopes=None, planned=None):
    rows = []
    for parent, atom in visual_atoms(spec, planned):
        states = [run[atom["id"]]["verdict"] for run in repeats]
        row = {"criterion_id": parent["criterion_id"], "atom_id": atom["id"],
               "verdicts": states, "all_state_agreement": len(set(states)) == 1,
               "completed_repeats": sum(bool(run[atom["id"]].get("judgment_completed")) for run in repeats),
               "judgments_completed": all(run[atom["id"]].get("judgment_completed") for run in repeats)}
        scope = (evidence_scopes or {}).get(atom["id"])
        if scope is not None:
            row["evidence_scope"] = scope
        rows.append(row)
    return {"atom_count": len(rows), "stable_atom_count": sum(row["all_state_agreement"] for row in rows),
            "all_state_agreement": sum(row["all_state_agreement"] for row in rows) / len(rows) if rows else None,
            "verdict_counts": dict(Counter(state for row in rows for state in row["verdicts"])),
            "atoms": rows}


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
    source_hashes = digest_files(source)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1280, "height": 720})
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto((source / entry).as_uri(), wait_until="load")
        async def snap(label):
            state = json_safe(await page.evaluate("window.__arena_state || null"))
            path = screenshots / f"{label}.jpg"
            await page.screenshot(path=str(path), type="jpeg", quality=75, full_page=True)
            snapshots.append({"label": label, "path": path.name, "state": state})
        await snap("file-title")
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(400)
        await snap("started")
        inputs = ["Enter", "wait 400ms"]
        configured_actions = config.get("actions")
        actions = ([{"kind": "hold", "key": "w", "ms": 600}]
                   if configured_actions is None else configured_actions)
        for index, action in enumerate(actions, 1):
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
            else:
                raise ValueError("unsupported visual action: " + kind)
            await page.wait_for_timeout(action.get("settle_ms", 250))
            inputs.append(json.dumps(action, ensure_ascii=False))
            await snap(f"action-{index:02d}")
        if config.get("reset", True):
            await page.keyboard.press("r")
            await page.wait_for_timeout(300)
            inputs.append("R")
            await snap("reset")
        await browser.close()
    if digest_files(source) != source_hashes:
        raise ValueError("source changed during native visual capture")
    evidence = {
        "schema": SCHEMA, "task": config["task"], "checkpoint": config["checkpoint"],
        "model": config["model"], "source": str(source), "entry": entry,
        "source_file_hashes": source_hashes, "snapshots": snapshots,
        "inputs": inputs, "page_errors": errors, "new_game_execution": True,
    }
    evidence.update(config.get("action_plan_metadata") or {})
    evidence["evidence_sha256"] = canonical_hash(evidence)
    write_json(output / "evidence.json", evidence)
    return evidence


def evaluate_visual(config, *, model_call=invoke_deepseek_json):
    repeats = checked_repeats(config)
    code_hashes, code_sha256 = evaluator_fingerprint()
    spec_raw = Path(config["specification"]).read_bytes()
    spec = json.loads(spec_raw.decode("utf-8-sig"))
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
        atom_evidence = scoped_evidence[atom["id"]]
        scope = evidence_scopes.get(atom["id"])
        scope_sha256 = scope.get("scope_sha256") if scope else None
        labels = {snapshot["label"] for snapshot in atom_evidence["snapshots"]}
        work = output / atom["id"] / f"repeat-{repeat:02d}"
        work.mkdir(parents=True, exist_ok=True)
        cached = work / "judgment.json"
        prompt = PROMPT + json.dumps({"atom": atom, "parent_text": parent["original_text"],
                                      "selected_evidence": planned[atom["id"]]["selected_evidence"],
                                      "allowed_evidence_snapshot_labels": [row["label"] for row in atom_evidence["snapshots"]],
                                      "evidence": atom_evidence}, ensure_ascii=False)
        initial_prompt = prompt
        immutable_text(work / "prompt.txt", prompt)
        validation_error = None
        previous = cached_response(cached, identity, initial_prompt)
        if previous is not None:
            return validate_visual(atom, previous.get("result"), labels)
        images = [image_dir / snapshot["path"] for snapshot in atom_evidence["snapshots"]]
        for attempt in range(1, 4):
            if validation_error is not None:
                prompt += ("\nPrevious response failed host validation: " + str(validation_error)
                           + "\nUse only these supplied screenshot labels: " + ", ".join(sorted(labels)))
                (work / f"prompt-repair-{attempt}.txt").write_text(prompt, encoding="utf-8")
            try:
                result = model_call(work, prompt, "judgment" if attempt == 1 else f"judgment-repair-{attempt:02d}",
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
                validated = validate_visual(atom, result, labels)
                write_json(cached, {"evidence_sha256": evidence["evidence_sha256"],
                                    "scope_sha256": scope_sha256, "result": validated,
                                    **cache_metadata(identity, initial_prompt)})
                return validated
            except ValueError as error:
                validation_error = error
        write_json(work / "judgment-failure.json", {"error": str(validation_error),
                   "kind": getattr(validation_error, "kind", "validation"), "attempts": attempt})
        return {"atom_id": atom["id"], "verdict": "UNKNOWN", "evidence_kind": "native_visual",
                "evidence_snapshots": [], "reasoning": f"Visual judge failed after {attempt} attempts: {validation_error}"}

    with concurrent.futures.ThreadPoolExecutor(max_workers=config.get("workers", 4)) as pool:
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
