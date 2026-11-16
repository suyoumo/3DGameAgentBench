"""Copy the frozen v61 code allowlist for the merged actor; no execution, no
network, no secrets.

P5-A actor merge. The four isolated derivations

* actor-vd-v1      (optimization-verify-dedup-v1/)    B1 verify cadence +
                                                  B2 judgment material cache
* actor-pe-v1      (optimization-prompt-evidence-v1/) P1-A per-atom mandatory
                                                  evidence-kind checklist
* actor-bc-v1      (optimization-builder-contract-v1/) P3-1 builder contract v2
* actor-cascade-v1 (optimization-cascade-evidence-v1/actor-hook/) P3-5 cascade
                                                  host gate

are mutually file-disjoint EXCEPT scene_harness.py, which actor-vd-v1 and
actor-bc-v1 both change in non-overlapping regions (verified by stacking the
two published patches in BOTH orders and comparing bytes). This chain derives
one production actor, actor-merged-v1, from the frozen base actor-evidence-v61
by:

1. this script: verify every evaluator file pinned by frozen-actor-v61.json
   still matches its sha (pinned-source drift is fatal), then copy the v81
   code-only allowlist (the P3-5 convention: code/test/vendor sources only,
   caches excluded at ANY path depth -- no .pyc, 461 files) with only the four
   merged-change files left writable:
       scripts/run_full_task_evaluation.py   (actor-vd-v1 B1)
       app/services/scene_harness.py         (actor-vd-v1 B2 + actor-bc-v1)
       app/services/scene_payload.py         (actor-pe-v1)
       app/services/atomic_scene.py          (actor-cascade-v1)
   The inventory lands in base-copy.json;
2. apply_patches.py: stack the five published patch files (two of them on
   scene_harness.py) after proving both stacking orders converge;
3. adapt_flip_suites.py + run_offline_tests.py: flip proof -- each source
   derivation's own test suite runs against the merged actor -- plus the
   frozen zero-regression suites;
4. finalize_identity.py: publish the merged identity and freeze every actor
   file read-only; MAIN arranges the independent review before any launch.
"""
import hashlib
import json
from pathlib import Path

WORK = Path(__file__).resolve().parent
ROOT = WORK.parent
BASE = ROOT / "actor-evidence-v61"
ACTOR = WORK / "actor-merged-v1"
IDENTITY = BASE / "frozen-actor-v61.json"
WRITABLE = (
    "scripts/run_full_task_evaluation.py",
    "app/services/scene_harness.py",
    "app/services/scene_payload.py",
    "app/services/atomic_scene.py",
)

# The independently reviewed v81 code-only allowlist (P3-5 convention:
# __pycache__ excluded at any depth, so the merged actor ships source only).
ALLOWED_ROOTS = ("app", "scripts", "tests")
ALLOWED_PREFIXES = ("runtime_module/", "authoring_module/arena_authoring/vendor/three/build/")
EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".venv", "data", "results",
                 "sandbox", "docs", "games", "benchmarks", "annotator",
                 "probe_longhorizon", ".planning", ".agents", ".github", ".benchmarks"}


def _on_allowlist(relative: str) -> bool:
    parts = Path(relative).parts
    if any(part in EXCLUDED_DIRS for part in parts):
        return False
    head = parts[0]
    return (head in ALLOWED_ROOTS or relative == "AGENTS.md"
            or relative.startswith(ALLOWED_PREFIXES))


def safe(relative):
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or any(
        part == "data" or part.startswith((".env", ".credentials"))
        for part in path.parts
    ):
        raise ValueError("Forbidden path")
    if not _on_allowlist(relative):
        raise ValueError(f"Not on code-only allowlist: {relative}")
    return path


def inventory():
    """Every allowlisted file of the frozen base actor, pinned by its sha."""
    rows = {}
    for path in sorted(BASE.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(BASE).as_posix()
        if relative.split("/")[0].startswith(".") or not _on_allowlist(relative):
            continue
        rows[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    missing = [relative for relative in WRITABLE if not rows.get(relative)]
    if missing:
        raise ValueError(f"Planned merge files are not on the allowlist: {missing}")
    return rows


def main():
    if ACTOR.exists():
        raise ValueError("Never overwrite an existing isolated actor")
    raw = IDENTITY.read_bytes()
    identity = json.loads(raw)
    frozen = identity["evaluator_files_sha256"]
    for relative, expected in sorted(frozen.items()):
        actual = hashlib.sha256((BASE / relative).read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(f"Pinned source drift: {relative}")
    copied = {}
    for relative, digest in sorted(inventory().items()):
        safe(relative)
        source = BASE / relative
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Base actor changed during copy: {relative}")
        if relative in frozen and digest != frozen[relative]:
            raise ValueError(f"Allowlist file left the frozen pin: {relative}")
        target = ACTOR / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(data)
        if relative not in WRITABLE:
            target.chmod(0o444)
        copied[relative] = digest
    with (WORK / "base-copy.json").open("x") as stream:
        json.dump({
            "base_identity": str(IDENTITY),
            "base_identity_sha256": hashlib.sha256(raw).hexdigest(),
            "base_evaluator_fingerprint": identity["evaluator_fingerprint_sha256"],
            "actor": str(ACTOR), "copied_files_sha256": copied,
            "frozen_evaluator_pins_verified": len(frozen),
            "planned_changed_files": list(WRITABLE),
            "no_api_capture_or_launch": True,
            "excluded": ["data/", ".env*", ".credentials*", "credentials", "old outputs",
                         "games/", "benchmarks/", "annotator/", "probe_longhorizon/",
                         "docs/", "sandbox/", ".venv/", "caches", "__pycache__/ (any depth)"],
        }, stream, indent=2)
        stream.write("\n")
    print(f"Copied {len(copied)} pinned code/test/vendor files to {ACTOR}")
    print(f"Verified {len(frozen)} frozen-actor-v61.json evaluator pins")
    print(f"Writable for the merge edit: {', '.join(WRITABLE)}")


if __name__ == "__main__":
    main()
