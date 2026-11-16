"""Publish the exact actor-merged-v1 identity, composition proofs and evidence.

Verifies the frozen base pins still hold, proves exactly the four merged
production files changed, recomputes the five-patch composition independently
and compares bytes, proves every single-source file is byte-identical to its
source derivation's published actor, checks the full offline test evidence
(78 flip + 352 atomic + 137 certification), derives the new evaluator
fingerprint, freezes every actor file read-only, and states the identity
declaration: this merged actor is for NEW batches and NEW runs only and never
continues old receipts of any of its source actors.
"""
from datetime import datetime, timezone
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree

WORK = Path(__file__).resolve().parent
ROOT = WORK.parent
BASE = ROOT / "actor-evidence-v61"
ACTOR = WORK / "actor-merged-v1"
PATCH = "/usr/bin/patch"
CHANGED = (
    "scripts/run_full_task_evaluation.py",
    "app/services/scene_harness.py",
    "app/services/scene_payload.py",
    "app/services/atomic_scene.py",
)
SOURCE_ACTORS = {
    "vd": (ROOT / "optimization-verify-dedup-v1", "actor-vd-v1"),
    "pe": (ROOT / "optimization-prompt-evidence-v1", "actor-pe-v1"),
    "bc": (ROOT / "optimization-builder-contract-v1", "actor-bc-v1"),
    "cascade": (ROOT / "optimization-cascade-evidence-v1" / "actor-hook",
                "actor-cascade-v1"),
}
PATCHES = [  # (source dir, patch file, target), in the applied order
    (ROOT / "optimization-verify-dedup-v1",
     "verify-dedup-scripts-run_full_task_evaluation.py.patch",
     "scripts/run_full_task_evaluation.py"),
    (ROOT / "optimization-verify-dedup-v1",
     "verify-dedup-app-services-scene_harness.py.patch",
     "app/services/scene_harness.py"),
    (ROOT / "optimization-builder-contract-v1",
     "builder-contract.patch", "app/services/scene_harness.py"),
    (ROOT / "optimization-prompt-evidence-v1",
     "prompt-fix.patch", "app/services/scene_payload.py"),
    (ROOT / "optimization-cascade-evidence-v1" / "actor-hook",
     "cascade-gate.patch", "app/services/atomic_scene.py"),
]
EXPECTED_TESTS = {
    "flip-vd": 11, "flip-pe": 29, "flip-bc": 27, "flip-cascade": 11,
    "regression-atomic": 352, "regression-certification": 137,
}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def publish(relative, value):
    path = WORK / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    with path.open("xb") as stream:
        stream.write(raw)
    return sha(raw)


def compose_expectation(relative):
    """Independently recompose the merged file from base + its patch stack."""
    with tempfile.TemporaryDirectory(prefix="finalize-compose-") as scratch:
        tree = Path(scratch)
        target = tree / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((BASE / relative).read_bytes())
        target.chmod(0o644)
        for source_dir, patch_name, patch_target in PATCHES:
            if patch_target != relative:
                continue
            result = subprocess.run([PATCH, "-p1", "--batch", "--forward"], cwd=tree,
                                    input=(source_dir / patch_name).read_bytes(),
                                    capture_output=True, timeout=120)
            if result.returncode != 0:
                raise ValueError(f"recomposition failed for {patch_name}: {result.stderr!r}")
        return target.read_bytes()


def main():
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

    composition = {}
    for relative in CHANGED:
        expected = compose_expectation(relative)
        if (ACTOR / relative).read_bytes() != expected:
            raise ValueError(f"Merged {relative} does not equal the independently "
                             "recomposed five-patch stack")
        composition[relative] = sha(expected)
    single_source = {
        "scripts/run_full_task_evaluation.py": SOURCE_ACTORS["vd"],
        "app/services/scene_payload.py": SOURCE_ACTORS["pe"],
        "app/services/atomic_scene.py": SOURCE_ACTORS["cascade"],
    }
    source_actor_identity = {}
    for label, (source_dir, actor_name) in SOURCE_ACTORS.items():
        fingerprint_path = source_dir / "actor-fingerprint.json"
        record = json.loads(fingerprint_path.read_bytes())
        source_actor_identity[label] = {
            "source_directory": str(source_dir),
            "actor": str(source_dir / actor_name),
            "fingerprint_sha256": record["evaluator_fingerprint_sha256"],
            "changed_source_sha256": record.get("changed_source_sha256"),
            "fingerprint_record_sha256": sha(fingerprint_path.read_bytes()),
        }
    for relative, (source_dir, actor_name) in single_source.items():
        if (ACTOR / relative).read_bytes() != (source_dir / actor_name / relative).read_bytes():
            raise ValueError(f"Merged {relative} is not byte-identical to the "
                            f"{actor_name} published actor")
    application = json.loads((WORK / "patch-application.json").read_bytes())
    adaptations = json.loads((WORK / "flip-adaptations.json").read_bytes())

    results = {}
    for label, expected_cases in EXPECTED_TESTS.items():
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

    from app.services.evidence_contract import evaluator_fingerprint
    files, fingerprint = evaluator_fingerprint()
    covered = [relative for relative in CHANGED if relative in files]
    if sorted(covered) != sorted(set(CHANGED) - {"scripts/run_full_task_evaluation.py"}):
        raise ValueError(f"Evaluator fingerprint coverage unexpected: {covered}")
    if fingerprint == copy["base_evaluator_fingerprint"]:
        raise ValueError("Merged fingerprint must differ from the frozen base")
    for label in ("vd", "pe", "bc", "cascade"):
        if fingerprint == source_actor_identity[label]["fingerprint_sha256"]:
            raise ValueError(f"Merged fingerprint must differ from {label}")

    actor_identity = {
        "schema": "merged-production-actor/v1",
        "actor": str(ACTOR),
        "base_identity_sha256": copy["base_identity_sha256"],
        "base_fingerprint": copy["base_evaluator_fingerprint"],
        "evaluator_fingerprint_sha256": fingerprint, "evaluator_code_sha256": files,
        "all_copied_files_sha256": after, "changed_files": sorted(CHANGED),
        "changed_source_sha256": composition,
        "merged_from": source_actor_identity,
        "patches": application["applied"],
        "flip_suite_adaptations": {
            label: {"manifest": str(WORK / "flip-adaptations.json"),
                    "source_sha256": row["source_sha256"],
                    "adapted_sha256": row["adapted_sha256"],
                    "adaptation_count": len(row["replacements"])}
            for label, row in adaptations["suites"].items()},
        "api_calls": 0, "captures": 0, "launchable": False,
        "identity_declaration": (
            "This merged actor is for NEW batches and NEW runs only. It never "
            "continues, resumes or reinterprets old receipts of ANY of its four "
            "source actors or of the frozen base: every historical work directory "
            "pins its frozen evaluator fingerprint in resume-identity.json, and "
            "the unchanged batch-start frozen-input check rejects any directory "
            "whose pin differs. Build-stage receipts of the bc source are "
            "likewise not continuable (BUILD_PROMPT sha changed again through "
            "the vd scene_harness change). No old output, ticket, manifest or "
            "allowance is modified, extended or reissued by this merge."),
        "scope": (
            "Pure merge of four offline-verified derivations (vd B1+B2, pe P1-A, "
            "bc P3-1 builder contract, cascade P3-5 gate): scripts/run_full_task_"
            "evaluation.py and app/services/scene_payload.py and app/services/"
            "atomic_scene.py are byte-identical to their single source actors; "
            "app/services/scene_harness.py carries both the verify-dedup material "
            "cache and the builder contract text (patch order proven convergent). "
            "No fourth semantic is introduced; every prompt, gate, validator and "
            "scoring change present here is exactly one source derivation's "
            "offline-verified change."),
    }
    identity_sha = publish("actor-fingerprint.json", actor_identity)

    report = {
        "schema": "actor-merge-review/v1",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "status": "OFFLINE_ACTOR_MERGE_VERIFIED_PENDING_MAIN_INDEPENDENT_REVIEW",
        "authorization": {
            "coordinator": "MAIN",
            "basis": "P5-A actor merge: four mutually file-disjoint isolated "
                     "derivations (scene_harness.py shared by exactly two of "
                     "them) composed into one production actor",
            "precedent": "recentEvents five-step derivation chain "
                         "(diagnostic-t009-recentevents-v91-jason) and the four "
                         "source chains' own review reports",
            "not_per_merge_human_approval": True,
            "formal_requirement": "MAIN must still arrange an independent review "
                                  "proving the merge is exactly the union of the "
                                  "four offline-verified changes (no fourth "
                                  "semantic, no weakened gate), then accept this "
                                  "exact actor before any launch.",
        },
        "change_provenance": {
            "base_actor": str(BASE),
            "frozen_evaluator_pins_verified": copy["frozen_evaluator_pins_verified"],
            "copied_files": len(after),
            "changed_files": sorted(CHANGED),
            "composition": composition,
            "single_source_files_byte_identical": {
                str(source_dir / actor_name): [relative for relative, (d, _) in
                                               single_source.items() if d == source_dir]
                for label, (source_dir, actor_name) in SOURCE_ACTORS.items()},
            "scene_harness_order_convergence":
                application["preflight"]["scene_harness_orders_converge"],
        },
        "merge_semantics": {
            "run_full_task_evaluation.py": "byte-identical to actor-vd-v1 (B1 verify "
                                           "cadence + resume sampling)",
            "scene_payload.py": "byte-identical to actor-pe-v1 (P1-A per-atom "
                                "mandatory evidence-kind checklist)",
            "atomic_scene.py": "byte-identical to actor-cascade-v1 (P3-5 cascade "
                               "host gate)",
            "scene_harness.py": "actor-vd-v1 B2 material cache + actor-bc-v1 P3-1 "
                                "builder contract v2 text; both stacking orders "
                                "produce identical bytes",
        },
        "flip_proof": {
            "policy": "each source derivation's own test battery re-run against "
                      "the merged actor; adapted copies generated from the source "
                      "files by exact-match anchored replacements only, every "
                      "adaptation enumerated in flip-adaptations.json",
            "adaptation_scope": "ACTOR re-pointing for all four suites; pe/bc "
                                "derivation-fidelity assertions rebased to the "
                                "merged change set (4 files) with byte-intactness "
                                "of each source's own change asserted instead; no "
                                "behavioral flip test modified",
            "results": {label: {"testcases": results[label]["testcases"],
                                "failures": results[label]["failures"],
                                "errors": results[label]["errors"]}
                        for label in ("flip-vd", "flip-pe", "flip-bc", "flip-cascade")},
        },
        "zero_regression": {
            "regression-atomic": f"{results['regression-atomic']['testcases']} passed "
                                 "/ 352 (frozen baseline count)",
            "regression-certification": f"{results['regression-certification']['testcases']}"
                                        " passed / 137 (includes test_scene_harness.py, "
                                        "the file carrying two merged patches)",
        },
        "tests": results,
        "identity": {
            "actor_fingerprint_sha256": sha((WORK / "actor-fingerprint.json").read_bytes()),
            "evaluator_fingerprint_sha256": fingerprint,
            "base_fingerprint": copy["base_evaluator_fingerprint"],
            "source_actor_fingerprints": {
                label: row["fingerprint_sha256"]
                for label, row in source_actor_identity.items()},
        },
    }
    publish("actor-merge-review.json", report)
    for relative in after:
        (ACTOR / relative).chmod(0o444)
    print(f"Merged evaluator fingerprint: {fingerprint}")
    print(f"Changed files: {', '.join(sorted(CHANGED))}")
    print("Flip: 11 + 29 + 27 + 11; regression: 352 + 137; all green")
    print(f"actor-fingerprint.json and actor-merge-review.json published; "
          f"{len(after)} actor files frozen read-only")


if __name__ == "__main__":
    main()
