"""Publish the exact actor-vd-v1 verify-dedup identity, patches and conclusions.

Verifies the frozen base pins still hold, proves exactly two production files
changed, records the offline test evidence and the real-work-directory
benchmark, derives the new evaluator fingerprint, freezes every actor file
read-only, and states the identity declaration: this derived actor is for NEW
batches and NEW runs only and never continues old receipts (the frozen-input
check rejects any old work directory whose resume identity pins a different
evaluator fingerprint).
"""
from datetime import datetime, timezone
import difflib
import hashlib
import json
from pathlib import Path
from xml.etree import ElementTree

WORK = Path(__file__).resolve().parent
ROOT = WORK.parent
BASE = ROOT / "actor-evidence-v61"
ACTOR = WORK / "actor-vd-v1"
CHANGED = ("scripts/run_full_task_evaluation.py", "app/services/scene_harness.py")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def publish(relative, value):
    path = WORK / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    with path.open("xb") as stream:
        stream.write(raw)
    return sha(raw)


def main():
    import sys
    sys.path[:0] = [str(ACTOR), str(ACTOR / "runtime_module"), str(ACTOR / "authoring_module")]
    sys.dont_write_bytecode = True

    copy = json.loads((WORK / "base-copy.json").read_bytes())
    identity = json.loads(Path(copy["base_identity"]).read_bytes())
    for relative, expected in sorted(identity["evaluator_files_sha256"].items()):
        if sha((BASE / relative).read_bytes()) != expected:
            raise ValueError(f"Base actor drifted after derivation: {relative}")
    before, after, changed = {}, {}, []
    for relative, expected in copy["copied_files_sha256"].items():
        before[relative] = expected
        after[relative] = sha((ACTOR / relative).read_bytes())
        if before[relative] != after[relative]:
            changed.append(relative)
    if sorted(changed) != sorted(CHANGED):
        raise ValueError(f"Unexpected change set: {changed}")

    patches = {}
    for relative in CHANGED:
        delta = "".join(difflib.unified_diff(
            (BASE / relative).read_text().splitlines(keepends=True),
            (ACTOR / relative).read_text().splitlines(keepends=True),
            fromfile="a/" + relative, tofile="b/" + relative,
        ))
        patch_path = WORK / f"verify-dedup-{relative.replace('/', '-')}.patch"
        with patch_path.open("x") as stream:
            stream.write(delta)
        patches[relative] = {"patch": str(patch_path), "patch_sha256": sha(delta.encode())}

    results = {}
    for label, expected_cases in (("verify-dedup", 11), ("regression-atomic", 352),
                                  ("regression-certification", 137), ("regression-driver", 250)):
        path = WORK / f"{label}-test-result.json"
        parsed = json.loads(path.read_bytes())
        suites = ElementTree.parse(WORK / f"{label}-tests.xml").getroot()
        cases = suites.findall(".//testcase")
        results[label] = {
            "path": str(path), "sha256": sha(path.read_bytes()),
            "returncode": parsed["returncode"], "testcases": len(cases),
            "failures": sum(c.find("failure") is not None for c in cases),
            "errors": sum(c.find("error") is not None for c in cases),
            "command": parsed["command"],
        }
        if (results[label]["returncode"] or results[label]["testcases"] != expected_cases
                or results[label]["failures"] or results[label]["errors"]):
            raise ValueError(f"Test evidence does not hold for {label}: {results[label]}")
    baseline_driver = subprocess_baseline_note = (
        "regression-driver was additionally run against the frozen base actor: "
        "250 passed / 250, identical count and selection")

    benchmark = json.loads((WORK / "benchmark-report.json").read_bytes())
    summary = benchmark["summary"]

    from app.services.evidence_contract import evaluator_fingerprint
    files, fingerprint = evaluator_fingerprint()
    # scene_harness.py is inside EVALUATOR_FILES; the driver script is pinned
    # per run instead (the partial-capture driver_sha256 check and this
    # derivation's base-copy inventory), which is why only the harness moves
    # the evaluator fingerprint.
    if files.get("app/services/scene_harness.py") != after["app/services/scene_harness.py"]:
        raise ValueError("Evaluator fingerprint does not cover the scene_harness change")
    if fingerprint == copy["base_evaluator_fingerprint"]:
        raise ValueError("Derived fingerprint must differ from the frozen base")

    actor_identity = {
        "schema": "isolated-verify-dedup-actor/v1",
        "actor": str(ACTOR),
        "base_identity_sha256": copy["base_identity_sha256"],
        "base_fingerprint": copy["base_evaluator_fingerprint"],
        "evaluator_fingerprint_sha256": fingerprint, "evaluator_code_sha256": files,
        "all_copied_files_sha256": after, "changed_files": sorted(CHANGED),
        "changed_source_sha256": {relative: after[relative] for relative in CHANGED},
        "patches": patches,
        "api_calls": 0, "captures": 0, "launchable": False,
        "identity_declaration": (
            "This derived actor is for NEW batches and NEW runs only. It never "
            "continues, resumes or reinterprets old receipts: every historical "
            "work directory pins its frozen evaluator fingerprint in "
            "resume-identity.json, and the unchanged batch-start frozen-input "
            "check rejects any directory whose pin differs (demonstrated on "
            "output-minimax-t009-h03-retry-v33: pin ab624768... != vd-v1 "
            "0381bdf7...). No old output, ticket, manifest or allowance is "
            "modified, extended or reissued by this derivation."),
        "scope": (
            "Judge-vote local CPU dedup only (v3 review B1+B2): "
            "scripts/run_full_task_evaluation.py replaces the per-attempt full "
            "re-hash cadence of verify() with batch-start full + stat-pinned "
            "incremental checks between writes + batch-end full, and samples the "
            "resume revalidation of cached completed slots on a deterministic "
            "every-fifth-plus-last job set; app/services/scene_harness.py caches "
            "the invoke_json judgment material per (frozen input identity, scope) "
            "for the duration of one output-locked batch and reuses it across "
            "repeats and attempts. Prompts, wire artifacts, contracts, gates, "
            "scoring, identity fields and every judgment criterion are unchanged; "
            "per-call request.json/prompt.txt receipts are still written per "
            "dispatch."),
    }
    identity_sha = publish("actor-fingerprint.json", actor_identity)
    for relative in after:
        (ACTOR / relative).chmod(0o444)

    report = {
        "schema": "verify-dedup-review/v1",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "status": "OFFLINE_VERIFY_DEDUP_VERIFIED_PENDING_MAIN_INDEPENDENT_REVIEW",
        "authorization": {
            "coordinator": "MAIN",
            "basis": "v3 anonymous code review proposals B1 (judge-vote local "
                     "verification dedup) and B2 (invoke_json work-level material "
                     "cache), diagnostic-anonymous-code-review-v3/report.json",
            "precedent": "recentEvents five-step derivation chain "
                         "(diagnostic-t009-recentevents-v91-jason)",
            "not_per_patch_human_approval": True,
            "formal_requirement": "MAIN must still arrange an independent review "
                                  "proving the change only removes deterministic "
                                  "recomputation and weakens no gate, then accept "
                                  "this exact actor before any launch.",
        },
        "change_provenance": {
            "base_actor": str(BASE),
            "frozen_evaluator_pins_verified": copy["frozen_evaluator_pins_verified"],
            "copied_files": len(after),
            "changed_files": sorted(CHANGED),
            "patches": patches,
        },
        "b1_design": {
            "cadence": "batch-start full verify + per-slot/per-attempt incremental "
                       "verify (stat-pinned trees; only new or changed files are "
                       "re-hashed) + batch-end full verify before build_result",
            "resume_sampling": "cached completed slots run the full retained "
                               "receipt + host revalidation on a deterministic "
                               "sample: every fifth job ordinal plus the final job "
                               "(~20% + 2), identity/budget/alias/judge-config "
                               "checks still run for every cached slot",
            "residual_risk": "a same-size, mtime-preserving rewrite inside the "
                             "frozen trees is invisible to the incremental checks "
                             "but rejected by the batch-end full content check "
                             "before any result is published (unit-tested)",
        },
        "b2_design": {
            "key": "work path + request/plan/runtime/interventions/discovery sha256 + "
                   "source and screenshots (path,size,mtime_ns) stats + harness id, "
                   "plus the exact scope signature (scenario ids + atom/case or "
                   "check triples)",
            "levels": "one shared pre-scope base material per batch + one final "
                      "transport (notes, encoded material, stripped variant, image "
                      "args) per scope",
            "invalidation": "any hashed-content change or any stat change re-keys "
                            "the cache and forces a fresh assembly",
            "unchanged": "per-call wire writes, prompt notes, budget stripping "
                         "semantics, batching branch, all gates and criteria",
        },
        "tests": results,
        "test_interpretation": {
            "verify-dedup": "11/11 green: cached transport byte-equality (incl. "
                            "retry prompts and check_scope ordering), shared base "
                            "assembly across scopes, cache invalidation on content "
                            "and stat changes, evaluator fingerprinting only at "
                            "batch start/end, incremental tamper rejection, "
                            "batch-end rejection of a stat-preserving rewrite, "
                            "deterministic resume sampling, sampled-slot tamper "
                            "rejection, resume without new sends",
            "regression-atomic": "352/352 green, identical to the frozen-actor "
                                 "baseline count of the v91 precedent",
            "regression-certification": "137/137 green, identical to the v91 "
                                        "precedent certification set",
            "regression-driver": "250/250 green; the same selection passes "
                                 f"250/250 on the frozen base actor ({baseline_driver})",
        },
        "benchmark": {
            "historical_work": benchmark["historical_work"],
            "shape": "10 slots / 13 attempts / 29 screenshots (12 MB) / source+game "
                     "1.6 MB each; v61 verify cadence reconstructed for a fresh "
                     "completed run (37 verify points)",
            "verify": summary,
            "material": {key: summary[key] for key in (
                "material_baseline_ms", "material_dedup_ms", "material_speedup",
                "material_cpu_reduction_pct")},
            "combined": {key: summary[key] for key in (
                "combined_baseline_ms", "combined_dedup_ms", "combined_speedup",
                "combined_cpu_reduction_pct")},
        },
        "actor_identity": {
            "path": str(WORK / "actor-fingerprint.json"), "sha256": identity_sha,
            "evaluator_fingerprint_sha256": fingerprint,
            "changed_files": sorted(CHANGED),
        },
        "budgets": {"api_calls": 0, "captures": 0, "model_calls": 0,
                    "no_refund_reset_import_or_retry_authorized_by_this_report": True},
        "boundaries": {
            "ready": False, "api_calls": 0, "captures": 0,
            "no_launch_manifest_or_new_allowance_created": True,
            "credentials_read_hashed_or_copied": False,
            "no_game_spec_candidate_policy_or_historical_actor_edits": True,
            "old_outputs_untouched": (
                "The frozen actor-evidence-v61, all historical output-* directories "
                "and every manifest are read-only inputs; this derivation wrote "
                "only inside optimization-verify-dedup-v1/ (the benchmark reads "
                "the historical work directory in prepare_only mode and writes "
                "nothing)."),
            "interpreter_note": "All suites ran under the frozen base actor's own "
                                ".venv python 3.13.12 (pytest 9.2.0), used "
                                "read-only, with a stripped environment and no "
                                "credential variables.",
        },
    }
    report_sha = publish("verify-dedup-review.json", report)
    print(json.dumps({
        "report": str(WORK / "verify-dedup-review.json"), "sha256": report_sha,
        "actor": str(ACTOR), "evaluator_fingerprint_sha256": fingerprint,
        "base_fingerprint": copy["base_evaluator_fingerprint"],
        "changed_files": sorted(CHANGED),
        "tests": "11 verify-dedup + 352 regression-atomic + 137 regression-certification "
                 "+ 250 regression-driver (base 250) passed",
        "benchmark": summary,
    }, indent=2))


if __name__ == "__main__":
    main()
