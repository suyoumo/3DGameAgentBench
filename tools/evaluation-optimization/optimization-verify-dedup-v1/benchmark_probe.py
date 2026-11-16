"""One-actor benchmark probe: verify() cost and invoke_json material cost.

Runs inside a single actor tree (base v61 or derived vd-v1) against a REAL
historical judge work directory, strictly read-only:

* mode=verify  -- times one full frozen-input verification (the frozen v61
  verify() body: evaluator fingerprint + protected inputs + screenshots +
  acquisition + source + game full re-hash) and one incremental verification
  (the vd-v1 body: evaluator stat pinning + cached fingerprint compare +
  protected re-hash + per-tree (size, mtime) stats), then rebuilds the
  historical verify cadence of a fresh completed run
  (1 initial + per slot (1 entry + 2 per attempt)) and totals both worlds.
* mode=material -- replays the historical attempt sequence through the real
  invoke_json in prepare_only mode (returns before any network or write).
  The base actor re-assembles the material for every attempt; the derived
  actor reuses the cached transport across repeats/attempts of one scope.

Zero API, zero credentials, zero writes to the historical directory.
"""
import argparse
import asyncio
from glob import glob
import inspect
import json
import os
from pathlib import Path
import re
import sys
import time

actor = Path(sys.argv[1])
work = Path(sys.argv[2])
mode = sys.argv[3]
sys.path[:0] = [str(actor), str(actor / "runtime_module")]

from scripts import run_full_task_evaluation as driver  # noqa: E402
from app.services import scene_harness  # noqa: E402
from app.services.evidence_contract import (  # noqa: E402
    EVALUATOR_FILES, REPOSITORY, evaluator_fingerprint, file_sha256)


def tree_stats(root):
    root = Path(root)
    if not root.is_dir():
        return {}
    return {p.relative_to(root).as_posix(): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*")) if p.is_file()}


def slots_and_attempts(work):
    rows = []
    for path in sorted(glob(str(work / "slots" / "*.json"))):
        slot = json.loads(Path(path).read_text())
        stem = Path(path).stem
        attempts = sorted(int(m.group(1)) for request in
                          glob(str(work / f"judgment-{stem}-a*-request.json"))
                          if (m := re.fullmatch(rf"judgment-{re.escape(stem)}-a([1-9]\d*)-request.json",
                                                Path(request).name)))
        rows.append({"slot": stem, "scenario_id": slot["scenario_id"],
                     "atom_id": slot["atom_id"], "case_id": slot["case_id"],
                     "attempts": max(attempts or [1])})
    return rows


def measure_verify(work):
    protected = {name: file_sha256(work / name) for name in
                 ("request.json", "plan.json", "runtime.json", "review.json", "interventions.json")
                 if (work / name).is_file()}
    checkpoint = json.loads((work / "request.json").read_text())["checkpoint"]
    frozen = {"evaluator_code_sha256": evaluator_fingerprint()[1],
              "sources": {str(checkpoint): driver.files(work / "source")}}
    image_hashes = driver.files(work / "screenshots")
    expected_game = driver.files(work / "game")
    driver.files(work / "source"), driver.files(work / "game")  # warm the page cache

    def full_verify():
        if evaluator_fingerprint()[1] != frozen["evaluator_code_sha256"]:
            raise ValueError("Evaluator changed during the frozen run")
        if any(file_sha256(work / name) != digest for name, digest in protected.items()):
            raise ValueError("Frozen input changed")
        if driver.files(work / "screenshots") != image_hashes:
            raise ValueError("Frozen screenshots changed")
        if driver.files(work / "source") != frozen["sources"][str(checkpoint)]:
            raise ValueError("Frozen source changed")
        if driver.files(work / "game") != expected_game:
            raise ValueError("Captured game differs from frozen game")

    evaluator_pin = {"stats": None, "fingerprint": frozen["evaluator_code_sha256"]}
    trees = {"screenshots": tree_stats(work / "screenshots"),
             "source": tree_stats(work / "source"), "game": tree_stats(work / "game")}

    def incremental_verify():
        stats = tuple((name, (Path(REPOSITORY / name).stat().st_size,
                              Path(REPOSITORY / name).stat().st_mtime_ns))
                      for name in sorted(EVALUATOR_FILES))
        if evaluator_pin["stats"] != stats:
            evaluator_pin["stats"] = stats
            evaluator_pin["fingerprint"] = evaluator_fingerprint()[1]
        if evaluator_pin["fingerprint"] != frozen["evaluator_code_sha256"]:
            raise ValueError("Evaluator changed during the frozen run")
        if any(file_sha256(work / name) != digest for name, digest in protected.items()):
            raise ValueError("Frozen input changed")
        for label, directory, expected in (
                ("screenshots", work / "screenshots", image_hashes),
                ("source", work / "source", frozen["sources"][str(checkpoint)]),
                ("game", work / "game", expected_game)):
            current = tree_stats(directory)
            if current.keys() != trees[label].keys():
                raise ValueError("frozen tree listing changed")
            for name, status in current.items():
                if trees[label][name] != status and file_sha256(Path(directory) / name) != expected.get(name):
                    raise ValueError("frozen tree content changed")

    full_verify()
    incremental_verify()  # warm both paths once, untimed
    timings = {"full": [], "incremental": []}
    for _ in range(5):
        start = time.perf_counter()
        full_verify()
        timings["full"].append(time.perf_counter() - start)
        start = time.perf_counter()
        incremental_verify()
        timings["incremental"].append(time.perf_counter() - start)
    rows = slots_and_attempts(work)
    attempts = sum(row["attempts"] for row in rows)
    calls = 1 + sum(1 + 2 * row["attempts"] for row in rows)  # v61 cadence, fresh run
    full_ms = 1000 * min(timings["full"])
    incr_ms = 1000 * min(timings["incremental"])
    return {
        "mode": "verify", "actor": str(actor), "work": str(work),
        "slots": len(rows), "attempts": attempts, "verify_calls_v61_cadence": calls,
        "full_verify_ms_best_of_5": round(full_ms, 3),
        "incremental_verify_ms_best_of_5": round(incr_ms, 3),
        "baseline_total_ms": round(calls * full_ms, 1),
        "dedup_total_ms": round((2 * full_ms + (calls - 2 + 1) * incr_ms), 1),
        "note": "dedup cadence = batch-start full + (calls-1) incremental + batch-end full",
    }


def measure_material(work):
    rows = slots_and_attempts(work)
    harness = "deepseek-api+" + json.loads(
        (work / "judgment-0001-r1-a1-process.json").read_text())["model"]
    accepts_cache = "material_cache" in inspect.signature(scene_harness.invoke_json).parameters
    base_prompt = driver.JUDGE_PROMPT

    def call(row, attempt, cache):
        prompt = base_prompt if attempt == 1 else (
            base_prompt + f"\nPrevious response failed host validation. "
            f"Retry {attempt} feedback placeholder; the frozen evidence is unchanged.\n")
        return asyncio.run(scene_harness.invoke_json(
            work, prompt, f"bench-{row['slot']}-a{attempt}", harness, 1,
            scenario_ids=[row["scenario_id"]], atomic_scope=(row["atom_id"], row["case_id"]),
            prepare_only=True, **({"material_cache": cache} if accepts_cache and cache is not None else {})))

    # Byte-equality sanity on this real directory: cached hit == fresh assembly.
    if accepts_cache:
        cache = {}
        first = call(rows[0], 1, cache)
        hit = call(rows[0], 2, cache)
        fresh = call(rows[0], 2, None)
        assert hit["prompt"] == fresh["prompt"] and hit["images"] == fresh["images"], \
            "cached transport is not byte-identical on the historical work directory"
        assert first["prompt"] == call(rows[0], 1, None)["prompt"]
    builds = []
    if accepts_cache:
        original_bundle = scene_harness.source_bundle

        def counted(source_dir, entry):
            builds.append(entry)
            return original_bundle(source_dir, entry)

        scene_harness.source_bundle = counted
    sequence = [(row, attempt) for row in rows for attempt in range(1, row["attempts"] + 1)]
    cache = {} if accepts_cache else None
    per_call = []
    start = time.perf_counter()
    for row, attempt in sequence:
        started = time.perf_counter()
        call(row, attempt, cache)
        per_call.append(round(1000 * (time.perf_counter() - started), 3))
    total = 1000 * (time.perf_counter() - start)
    if accepts_cache:
        scene_harness.source_bundle = original_bundle
    return {
        "mode": "material", "actor": str(actor), "work": str(work),
        "harness": harness, "accepts_material_cache": accepts_cache,
        "attempt_sequence_len": len(sequence),
        "base_assemblies": len(builds) if accepts_cache else len(sequence),
        "cache_entries_after_sequence": len(cache) if cache is not None else None,
        "total_ms": round(total, 1), "per_call_ms": per_call,
    }


if __name__ == "__main__":
    os.environ.pop("JUDGE_API_KEY", None)
    print(json.dumps(measure_verify(work) if mode == "verify" else measure_material(work),
                     ensure_ascii=False, indent=1))
