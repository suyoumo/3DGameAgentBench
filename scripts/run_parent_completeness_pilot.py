"""T003 native sibling-completeness regression; diagnostic, never whole-task release.

Capture first, review the frozen controls, then judge. No original game is modified.
Each of four siblings receives two independent calls even after another fails.
"""
from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
import difflib
import getpass
import json
import os
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.atomic_scene import JUDGE_PROMPT, aggregate_atomic
from app.services.deepseek_judge import invoke_deepseek_json
from app.services.evidence_contract import canonical_hash, evaluator_fingerprint, file_sha256
from app.services.judge_provenance import atomic_write_json, bind_accepted, record_host_validation
from app.services.judge_provenance import sha256
from app.services.scene_harness import Plan, execute_plan, source_bundle, project_source_for_model
from app.services.rubric_specification import validate_rubric_specification
from scripts.static_evidence_judge import aggregate_results

VARIANTS = ("candidate", "decreasing_timer", "delayed_short", "delayed_long")
POLICY = {"model": "step-5-preview", "base_url": "https://api.stepfun.com/step_plan/v1",
          "max_output_tokens": 32768, "reasoning_effort": "low", "timeout": 600,
          "workers": 2, "repeats": 2, "max_attempts": 2}


def read(path):
    return json.loads(Path(path).read_text())


def inventory(root):
    return {p.relative_to(root).as_posix(): file_sha256(p) for p in sorted(root.rglob("*")) if p.is_file()}


def verify(root, frozen):
    for name, digest in frozen.items():
        if file_sha256(root / name) != digest:
            raise ValueError(f"Frozen input changed: {name}")


def atoms(spec):
    return [a for p in spec["detailed_rubrics"]["rubrics"] for a in p["atoms"]]


def plan_for(spec, wait):
    return Plan.model_validate({"summary": "All four C1#1 siblings, native input and read-only state.",
        "scenarios": [{"id": "start", "criterion_id": "C1#1", "goal": "Observe native ready/start behavior",
            "tests": "Preserve before/after observations; capture end is not a response deadline.",
            "forbidden": ["No state mutation, hooks, synthetic events or internal calls."],
            "source_evidence": ["index.html native Enter handler and window.__arena_state"],
            "boot_js": "window.__arena_state != null", "prepare_js": "null", "ready_js": "true",
            "observe_js": "window.__arena_state || {}", "sample_interval_ms": 100,
            "actions": [{"kind": "wait", "ms": 300}, {"kind": "press", "key": "Enter"},
                        {"kind": "wait", "ms": wait}],
            "atomic_checks": [{"atom_id": a["id"], "case_id": "default"} for a in atoms(spec)]}]})


async def capture(root, source, specification):
    root.mkdir(parents=True, exist_ok=False)
    spec = read(specification)
    validate_rubric_specification(spec)
    if [a["id"] for a in atoms(spec)] != [f"T003.cp1.C1#1.a0{i}" for i in range(1, 5)]:
        raise ValueError("This regression requires the four original T003 C1#1 atoms")
    atomic_write_json(root / "specification.json", spec)
    original = inventory(source)
    fingerprint = evaluator_fingerprint()[1]
    for variant in VARIANTS:
        work = root / variant
        work.mkdir()
        shutil.copytree(source, work / "source")
        page = work / "source/index.html"
        before = page.read_text()
        replacement = (("game.elapsed = game.steps / SIM_HZ;", "game.elapsed = -game.steps / SIM_HZ;")
                       if variant == "decreasing_timer" else
                       ("if (!e.repeat) startRun();", "if (!e.repeat) setTimeout(startRun, 2500);")
                       if variant.startswith("delayed") else None)
        if replacement:
            old, new = replacement
            if before.count(old) != 1:
                raise ValueError("Control mutation anchor is not unique")
            after = before.replace(old, new)
            page.write_text(after)
            (work / "control.patch").write_text("".join(difflib.unified_diff(
                before.splitlines(True), after.splitlines(True), fromfile="original/index.html", tofile="control/index.html")))
        plan = plan_for(spec, 3500 if variant == "delayed_long" else 700)
        plan.check_coverage(spec["input"]["rubrics"], spec)
        atomic_write_json(work / "plan.json", plan.model_dump(mode="json"))
        atomic_write_json(work / "request.json", {"entry": "index.html", "rubric_specification": spec})
        source_before = inventory(work / "source")
        await execute_plan(work / "source", "index.html", plan, work, record_video=False)
        if inventory(source) != original or inventory(work / "source") != source_before:
            raise ValueError("Native execution changed source")
        atomic_write_json(work / "capture-manifest.json", inventory(work))
    if evaluator_fingerprint()[1] != fingerprint:
        raise ValueError("Evaluator changed during capture")
    atomic_write_json(root / "protocol.json", {"schema": "parent-completeness-pilot/v1",
        "created_at": datetime.now(timezone.utc).isoformat(), "policy": POLICY,
        "evaluator_code_sha256": fingerprint, "runner_sha256": file_sha256(Path(__file__)),
        "specification_sha256": file_sha256(root / "specification.json"),
        "source_hashes": original, "planned_judgments": 32,
        "scope": "T003 cp1 C1#1 all four siblings; selected diagnostic regression, not heldout or whole-task READY",
        "controls": {"decreasing_timer": "Single elapsed-time update sign reversal",
                     "delayed_short": "Native Enter schedules original startRun after 2500ms; short observation",
                     "delayed_long": "Same delayed implementation, longer observation"},
        "reference_labels_sent_to_judge": False})
    print(json.dumps({"status": "captured", "variants": len(VARIANTS), "root": str(root)}), flush=True)


def check_frozen(root):
    protocol = read(root / "protocol.json")
    if (protocol["policy"] != POLICY or protocol["evaluator_code_sha256"] != evaluator_fingerprint()[1]
            or protocol["runner_sha256"] != file_sha256(Path(__file__))
            or protocol["specification_sha256"] != file_sha256(root / "specification.json")):
        raise ValueError("Protocol/evaluator identity changed; use a new experiment directory")
    for variant in VARIANTS:
        verify(root / variant, read(root / variant / "capture-manifest.json"))


def judge(root):
    check_frozen(root)
    review = read(root / "reference-review.json")
    if (review.get("protocol_sha256") != file_sha256(root / "protocol.json")
            or not review.get("reviewer") or review.get("status") != "reviewed"):
        raise ValueError("Independent review must bind this frozen experiment")
    spec = read(root / "specification.json")
    jobs = [(variant, atom, repeat) for variant in VARIANTS for atom in atoms(spec) for repeat in (1, 2)]

    def call(job):
        variant, atom, repeat = job
        work = root / variant
        output = work / "judgments" / atom["id"] / f"repeat-{repeat}"
        output.mkdir(parents=True, exist_ok=False)
        runtime = read(work / "runtime.json")
        plan_data = read(work / "plan.json")
        plan_data["scenarios"][0]["atomic_checks"] = [{"atom_id": atom["id"], "case_id": "default"}]
        plan_data["unplannable"] = [{"atom_id": a["id"], "case_id": "default",
            "reason": "Outside this single-call scope only; sibling has independent planned calls."}
            for a in atoms(spec) if a["id"] != atom["id"]]
        plan = Plan.model_validate(plan_data)
        source, omitted = source_bundle(work / "source", "index.html")
        projected, projections = project_source_for_model(source)
        images = [(index, row["screenshot"]) for index, row in enumerate(runtime[0]["events"]) if row.get("screenshot")]
        start = JUDGE_PROMPT.index('Return JSON {"valid":true/false')
        end = JUDGE_PROMPT.index("Each evidence reference", start)
        prompt = JUDGE_PROMPT[:start] + (
            'Return a single FLAT check JSON object: {"atom_id":"fixed id","case_id":"default",'
            '"status":"PASS|FAIL|UNKNOWN","reasoning":"evidence","unknown_reason":null,'
            '"evidence_refs":[],"temporal_evidence":null,"failure_evidence":null}. '
            'Do not return scenarios/checks arrays. Use the required temporal/failure structures below when applicable.\n'
        ) + JUDGE_PROMPT[end:]
        prompt += "\nJudge only this supplied atom. Other siblings have separate calls. No deadline is implied by capture end.\n"
        prompt += json.dumps({"atom": atom, "parent_text": spec["detailed_rubrics"]["rubrics"][0]["original_text"],
            "plan": plan_data, "runtime": runtime, "source": projected, "source_projections": projections,
            "omitted_files": omitted, "images": [{"event_index": index, "path": path} for index, path in images]},
            ensure_ascii=False)
        prompt += (
            '\nFINAL SERIALIZATION RULES: Return only the single flat check object, with the supplied atom_id '
            'and case_id. evidence_refs entries use kind=state|event|geometry|image, NEVER kind=sample. '
            'For a sampled state use {"kind":"state","sample_index":0}; for state inside events use '
            '{"kind":"state","event_index":2}; for a rendered screenshot use {"kind":"image","event_index":2}. '
            'A kind=event reference does NOT also satisfy state or image evidence. Include a separate reference '
            'for each required kind, even if they point to the same event_index. Samples have no images. '
            'For temporal PASS include temporal_evidence with basis and reasoning. Image temporal obligations '
            'need basis=rendered_sequence; state-only sequences may use sampled_state. Sparse frames do not '
            'prove a continuous rendered invariant. No deadline is created by this capture. If the supplied '
            'evidence cannot support the whole obligation, return UNKNOWN with a nonempty unknown_reason. '
            'For FAIL include failure_evidence with all fields specified above, citing only actual contradictions. '
            'Do not produce an answer merely to satisfy a schema: UNKNOWN is a valid completed judgment.\n')
        (output / "prompt.txt").write_text(prompt)
        initial_prompt = prompt
        row = {"variant": variant, "atom_id": atom["id"], "repeat": repeat, "judgment_completed": False,
               "verdict": "UNKNOWN", "first_attempt": {"valid": False}, "attempt_history": []}
        for attempt in range(1, POLICY["max_attempts"] + 1):
            name = "judgment" if attempt == 1 else f"judgment-repair-{attempt:02d}"
            response = None
            try:
                response = invoke_deepseek_json(output, prompt, name, POLICY["model"],
                                               POLICY["timeout"], [work / path for _, path in images])
                atomic_write_json(output / f"provider-check-{attempt:02d}.json", response)
                if response.get("atom_id") != atom["id"] or response.get("case_id") != "default":
                    raise ValueError("Check identity differs from single-atom scope")
                envelope = {"valid": True, "issues": [], "scenarios": [{"id": "start", "checks": [response]}]}
                rows = aggregate_atomic(plan, envelope, spec["input"]["rubrics"], spec, runtime, work)
                diagnostic = next(d for p in rows for d in p.get("diagnostics", []) if d["atom_id"] == atom["id"])
            except Exception as error:
                if response is not None:
                    record_host_validation(output, response, valid=False, error=str(error))
                row["attempt_history"].append({"attempt": attempt, "valid": False,
                    "provider_status": response.get("status") if response is not None else None,
                    "error": f"{type(error).__name__}: {error}"})
                prompt = initial_prompt + "\nPrevious response failed host validation: " + str(error) + (
                    "\nReassess only the same atom and evidence. This is not a request for PASS/FAIL; "
                    "UNKNOWN is valid. Do not invent references or lower evidence requirements.")
                if not getattr(error, "retryable", True):
                    break
                continue
            record_host_validation(output, response, valid=True, normalized=diagnostic)
            document = {"atomic_check": response, "diagnostic": diagnostic,
                        "input_prompt_sha256": sha256(initial_prompt.encode())}
            try:
                atomic_write_json(output / "accepted.json", bind_accepted(output, name, response, document))
            except Exception as error:
                row["attempt_history"].append({"attempt": attempt, "valid": False,
                    "stage": "acceptance_binding", "provider_status": diagnostic["status"],
                    "error": f"{type(error).__name__}: {error}"})
                break
            row["attempt_history"].append({"attempt": attempt, "valid": True, "provider_status": diagnostic["status"]})
            row.update(verdict=diagnostic["status"], judgment_completed=True, accepted_attempt=attempt)
            if attempt == 1:
                row["first_attempt"] = {"valid": True, "verdict": diagnostic["status"]}
            break
        atomic_write_json(output / "slot.json", row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        return row

    with ThreadPoolExecutor(max_workers=POLICY["workers"]) as pool:
        rows = list(pool.map(call, jobs))
    check_frozen(root)
    report = {}
    for variant in VARIANTS:
        selected = [row for row in rows if row["variant"] == variant]
        repeats = [{r["atom_id"]: r for r in selected if r["repeat"] == number} for number in (1, 2)]
        report[variant] = aggregate_results(spec, repeats)
        report[variant]["scope_status"] = "REVIEW_REQUIRED"
        report[variant]["formal_ranking"] = False
    atomic_write_json(root / "results.json", {"protocol_sha256": file_sha256(root / "protocol.json"),
        "slots": rows, "variants": report, "task_status": "REVIEW_REQUIRED",
        "notice": "At most two attempts per independent slot, retained separately; no majority promotion. "
                  "Source/runtime facts still require independent semantic review."})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--specification", type=Path)
    parser.add_argument("--stage", choices=("capture", "judge"), required=True)
    args = parser.parse_args()
    if args.stage == "capture":
        if not args.source or not args.specification:
            parser.error("capture requires --source and --specification")
        asyncio.run(capture(args.output.resolve(), args.source.resolve(), args.specification.resolve()))
    else:
        os.environ.update(JUDGE_BASE_URL=POLICY["base_url"], JUDGE_MAX_OUTPUT_TOKENS=str(POLICY["max_output_tokens"]),
                          JUDGE_REASONING_EFFORT=POLICY["reasoning_effort"], JUDGE_USE_CURL="1",
                          JUDGE_DISABLE_THINKING="", JUDGE_TRANSPORT="")
        if not os.environ.get("JUDGE_API_KEY"):
            os.environ["JUDGE_API_KEY"] = getpass.getpass("Step-5 key (hidden): ")
        try:
            judge(args.output.resolve())
        finally:
            os.environ.pop("JUDGE_API_KEY", None)


if __name__ == "__main__":
    main()
