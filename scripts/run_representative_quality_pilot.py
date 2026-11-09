"""Capture bounded, explicitly scoped T003/T016/T108 integration experiments.

Original atoms and source trees are retained. Negative controls are separate copies.
This diagnostic pilot never grants whole-task admission.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import difflib
import hashlib
import json
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.evidence_contract import canonical_hash
from app.services.scene_harness import Plan, digest_files, execute_plan
from scripts.plan_evaluation import plan_specification

CASES = {
    "T003": (1, 1, ["C1#1.a02", "C1#1.a03", "C1#3.a01"]),
    "T016": (1, 1, ["C1#1.a04", "C1#4.a05", "C1#4.a06"]),
    "T108": (8, 5, ["C5#5.r_enter-spawn", "C5#5.r_run-speed", "C5#5.r_english-ui", "C5#5.r_no-randomness"]),
}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def scenario(task, actions, suffix="native"):
    return {"id": f"{task}-{suffix}", "criterion_id": "pilot",
            "goal": "Exercise the frozen representative atoms with native inputs.",
            "tests": "Compare real before/after state, input history and screenshots; uncovered clauses remain UNKNOWN.",
            "forbidden": ["Do not inject game state, invoke game internals, or replace browser input."],
            "source_evidence": ["index.html: original keyboard listener and window.__arena_state export"],
            "boot_js": "window.__arena_state != null", "prepare_js": "null",
            "sample_interval_ms": 100, "actions": actions}


def native_plan(task):
    start = [{"kind": "wait", "ms": 300}, {"kind": "press", "key": "Enter"},
             {"kind": "wait", "ms": 500}]
    if task == "T003":
        actions = start + [{"kind": "press", "key": "a"}, {"kind": "wait", "ms": 400},
                           {"kind": "press", "key": "d"}, {"kind": "wait", "ms": 400}]
        scenes = [scenario(task, actions)]
    elif task == "T016":
        actions = start + [{"kind": "press", "key": "Space"},
                           {"kind": "wait", "ms": 1800}, {"kind": "wait", "ms": 400}]
        scenes = [scenario(task, actions)]
    else:
        scenes = [scenario(task, start + [{"kind": "key_down", "key": key},
                    {"kind": "wait", "ms": 600}, {"kind": "key_up", "key": key}], key)
                  for key in ["w", "a", "s", "d"]]
        for scene in scenes:
            # Plan the read-only projection before capture; retain every captured sample.
            scene["observe_js"] = "(() => { const s = window.__arena_state; return Object.fromEntries(['phase','frame','time','fixedStep','position','velocity','mode','onGround'].map(k => [k,s[k]])); })()"
    return Plan.model_validate({"version": 1, "summary": "Native representative pilot; no injected state.",
                                "scenarios": scenes})


def mutated_source(task, original, destination):
    shutil.copytree(original, destination)
    path = destination / "index.html"
    before = path.read_text(encoding="utf-8")
    replacements = {
        "T003": [("game.phase = 'running';", "game.phase = 'ready';")],
        "T016": [("if (game.phase === 'ready') startMatch();", "if (game.phase === 'ready') { /* control: start disabled */ }")],
        "T108": [("const RUN_SPEED = 6,", "const RUN_SPEED = 3,"),
                 ("</body>", '<div style="position:fixed;top:0;left:0;z-index:99999;background:white;color:black">中文测试</div><script>if (false) { Math.random(); }</script></body>')],
    }[task]
    after = before
    for old, new in replacements:
        if after.count(old) != 1:
            raise ValueError(f"Control anchor is not unique: {task}: {old}")
        after = after.replace(old, new)
    path.write_text(after, encoding="utf-8")
    return "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                        fromfile="original/index.html", tofile="negative/index.html"))


async def capture_pilot(args):
    if args.output.exists():
        raise ValueError("Use a new pilot output directory; evidence is immutable")
    args.output.mkdir(parents=True)
    manifest = {"schema": "representative-quality-pilot/v1", "formal_ranking": False,
                "scope": "selected atoms, not complete tasks", "cases": []}
    for task, (group, checkpoint, suffixes) in CASES.items():
        candidates = list(args.products.glob(f"*/{task}/**/checkpoints/cp{checkpoint}/game"))
        if len(candidates) != 1:
            raise ValueError(f"Expected exactly one source for {task}, found {len(candidates)}")
        original = candidates[0].resolve()
        original_hashes = digest_files(original)
        full_path = args.evidence / f"group{group}/group{group}-opus55/specs/{task}-cp{checkpoint:02}.json"
        full_bytes = full_path.read_bytes()
        full = json.loads(full_bytes)
        scoped = copy.deepcopy(full)
        all_ids, selected_ids = [], []
        parents = []
        for parent in scoped["detailed_rubrics"]["rubrics"]:
            all_ids.extend(a["id"] for a in parent["atoms"])
            parent["atoms"] = [a for a in parent["atoms"] if any(a["id"].endswith(s) for s in suffixes)]
            selected_ids.extend(a["id"] for a in parent["atoms"])
            if parent["atoms"]:
                parents.append(parent)
        if len(selected_ids) != len(suffixes):
            raise ValueError(f"Pilot atom selection mismatch: {task}")
        scoped["detailed_rubrics"]["rubrics"] = parents
        scope = {"full_specification_sha256": hashlib.sha256(full_bytes).hexdigest(),
                 "selected_atom_ids": selected_ids, "excluded_atom_ids": [a for a in all_ids if a not in selected_ids],
                 "whole_task_ready": False, "atom_contracts_changed": False}
        task_dir = args.output / task
        write(task_dir / "scope.json", scope)
        (task_dir / "full-specification.json").write_bytes(full_bytes)
        write(task_dir / "specification.json", scoped)
        spec_path = task_dir / "specification.json"
        evaluation = plan_specification(scoped, hashlib.sha256(spec_path.read_bytes()).hexdigest())
        write(task_dir / "evaluation-plan.json", evaluation)
        plan = native_plan(task)
        write(task_dir / "native-plan.json", plan.model_dump())
        for variant in ["candidate", "negative"]:
            work = task_dir / variant
            work.mkdir()
            source = original
            if variant == "negative":
                source = work / "source"
                patch = mutated_source(task, original, source)
                (work / "control.patch").write_text(patch, encoding="utf-8")
            capture = work / "capture"
            capture.mkdir()
            write(capture / "plan.json", plan.model_dump())
            hashes = digest_files(source)
            runtime = await execute_plan(source, "index.html", plan, capture, record_video=False)
            if runtime is None:
                runtime = json.loads((capture / "runtime.json").read_text())
            snapshots = [{"label": f"{row['id']}-{index:02}", "path": Path(event["screenshot"]).name,
                          "state": event["state"], "event": event}
                         for row in runtime for index, event in enumerate(row["events"])]
            evidence = {"schema": "native-scene-pilot-evidence/v1", "task": task, "checkpoint": checkpoint,
                        "model": "opus5.5", "source_file_hashes": hashes, "snapshots": snapshots,
                        "inputs": [{"scenario": row["id"], "actions": row["actions"]} for row in runtime],
                        "native_runtime": runtime, "native_plan": plan.model_dump(),
                        "page_errors": [error for row in runtime for error in row["errors"]],
                        "new_game_execution": True}
            evidence["evidence_sha256"] = canonical_hash(evidence)
            write(capture / "evidence.json", evidence)
            config = {"task": task, "checkpoint": checkpoint, "model": "opus5.5",
                      "source": str(source), "specification": str(spec_path),
                      "plan": str(task_dir / "evaluation-plan.json"), "evidence_dir": str(capture),
                      "judge_model": args.judge_model, "repeats": 2, "workers": 2,
                      "chunk_size": 1, "timeout": 120, "capture": False}
            for channel in ["static", "visual", "runtime"]:
                write(work / f"{channel}-config.json", config | {"output": str(work / channel)})
            manifest["cases"].append({"task": task, "variant": variant, "source": str(source),
                                      "scope": scope, "page_errors": evidence["page_errors"],
                                      "snapshot_count": len(snapshots)})
            write(args.output / "pilot.json", manifest)
            print(json.dumps({"task": task, "variant": variant, "snapshots": len(snapshots),
                              "page_errors": evidence["page_errors"]}), flush=True)
        if digest_files(original) != original_hashes:
            raise ValueError(f"Original source changed: {task}")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--products", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--judge-model", default="deepseek-flash")
    args = parser.parse_args()
    args.output = args.output.resolve()
    asyncio.run(capture_pilot(args))


if __name__ == "__main__":
    main()
