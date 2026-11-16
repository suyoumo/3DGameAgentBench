"""Stack the five published source-actor patches onto actor-merged-v1.

Publish-once: refuses to run twice. All patch applications go through
/usr/bin/patch --batch (non-interactive) with a --dry-run preflight, and every
step below is re-verified against independent expectations before the actor
directory is touched:

* CONVERGENCE: the two scene_harness.py patches (verify-dedup B2 material
  cache; builder-contract v2 BUILD_PROMPT text) are applied to a scratch copy
  of the frozen base file in BOTH orders; the resulting bytes must be equal
  (no hunk overlap, no context drift) before anything is applied for real.
* SOURCE EQUALITY: each single-patch file (run_full_task_evaluation.py,
  scene_payload.py, atomic_scene.py) is composed in a scratch copy of the
  frozen base file and must be byte-identical to the corresponding isolated
  source actor's published file -- the merged actor contains EXACTLY the
  source derivations' bytes for every file only one source touches.
* FINAL COMPOSITION: after the real application, every merged file must equal
  its independently composed expectation; scene_harness.py must equal
  frozen-base + vd patch + bc patch.

Outputs: patch-application.json and one net unified diff per changed file
(merged-<relative-with-dashes>.patch) for the audit trail.
"""
import difflib
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

WORK = Path(__file__).resolve().parent
ROOT = WORK.parent
BASE = ROOT / "actor-evidence-v61"
ACTOR = WORK / "actor-merged-v1"
PATCH = "/usr/bin/patch"

# (label, source optimization dir, published patch file, actor-relative target)
PATCHES = [
    ("vd-run-full", ROOT / "optimization-verify-dedup-v1",
     "verify-dedup-scripts-run_full_task_evaluation.py.patch",
     "scripts/run_full_task_evaluation.py"),
    ("vd-scene-harness", ROOT / "optimization-verify-dedup-v1",
     "verify-dedup-app-services-scene_harness.py.patch",
     "app/services/scene_harness.py"),
    ("bc-scene-harness", ROOT / "optimization-builder-contract-v1",
     "builder-contract.patch",
     "app/services/scene_harness.py"),
    ("pe-scene-payload", ROOT / "optimization-prompt-evidence-v1",
     "prompt-fix.patch",
     "app/services/scene_payload.py"),
    ("cascade-atomic-scene", ROOT / "optimization-cascade-evidence-v1" / "actor-hook",
     "cascade-gate.patch",
     "app/services/atomic_scene.py"),
]
# Files touched by exactly one source derivation, with that source's actor copy.
SINGLE_SOURCE_EXPECTATIONS = {
    "scripts/run_full_task_evaluation.py":
        ROOT / "optimization-verify-dedup-v1" / "actor-vd-v1",
    "app/services/scene_payload.py":
        ROOT / "optimization-prompt-evidence-v1" / "actor-pe-v1",
    "app/services/atomic_scene.py":
        ROOT / "optimization-cascade-evidence-v1" / "actor-hook" / "actor-cascade-v1",
}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def run_patch(tree: Path, patch_file: Path, dry_run: bool = False):
    command = [PATCH, "-p1", "--batch", "--forward"]
    if dry_run:
        command.append("--dry-run")
    result = subprocess.run(command, cwd=tree, input=patch_file.read_bytes(),
                            capture_output=True, timeout=120)
    if result.returncode != 0:
        raise ValueError(f"patch failed ({'dry-run' if dry_run else 'apply'}): "
                         f"{patch_file.name}: {result.stdout!r} {result.stderr!r}")
    return result.stdout.decode("utf-8", "replace").strip()


def compose_scratch(relative: str, patch_labels):
    """Apply the named patches to a scratch copy of the frozen base file."""
    with tempfile.TemporaryDirectory(prefix="merge-compose-") as scratch:
        tree = Path(scratch)
        target = tree / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((BASE / relative).read_bytes())
        target.chmod(0o644)
        for label in patch_labels:
            entry = next(row for row in PATCHES if row[0] == label)
            run_patch(tree, entry[1] / entry[2])
        return target.read_bytes()


def main():
    if (WORK / "patch-application.json").exists():
        raise ValueError("patch-application.json already published (publish-once)")
    copy = json.loads((WORK / "base-copy.json").read_bytes())
    changed_before = [relative for relative, digest in copy["copied_files_sha256"].items()
                      if sha((ACTOR / relative).read_bytes()) != digest]
    if changed_before:
        raise ValueError(f"Actor already differs from the base copy: {changed_before}")

    record = {"schema": "actor-merge-patch-application/v1", "preflight": {}, "applied": {}}

    # 1. Convergence of the two scene_harness.py patches, both orders.
    order_vd_bc = compose_scratch("app/services/scene_harness.py",
                                  ["vd-scene-harness", "bc-scene-harness"])
    order_bc_vd = compose_scratch("app/services/scene_harness.py",
                                  ["bc-scene-harness", "vd-scene-harness"])
    if order_vd_bc != order_bc_vd:
        raise ValueError("scene_harness.py patches do not converge between orders")
    record["preflight"]["scene_harness_orders_converge"] = True
    record["preflight"]["scene_harness_composed_sha256"] = sha(order_vd_bc)

    # 2. Single-patch files must reproduce the source actors' published bytes.
    for relative, source_actor in SINGLE_SOURCE_EXPECTATIONS.items():
        label = next(row[0] for row in PATCHES if row[3] == relative)
        composed = compose_scratch(relative, [label])
        published = (source_actor / relative).read_bytes()
        if composed != published:
            raise ValueError(f"Composed {relative} differs from the source actor "
                             f"{source_actor.name}")
        record["preflight"][f"{label}_matches_{source_actor.name}"] = True

    # 3. Real application onto the merged actor (dry-run first, then apply).
    for label, source_dir, patch_name, relative in PATCHES:
        patch_file = source_dir / patch_name
        dry = run_patch(ACTOR, patch_file, dry_run=True)
        applied = run_patch(ACTOR, patch_file)
        record["applied"][label] = {
            "patch": str(patch_file), "patch_sha256": sha(patch_file.read_bytes()),
            "target": relative, "dry_run": dry, "applied": applied,
        }

    # 4. Final composition proofs + net diffs.
    expectations = {relative: compose_scratch(relative, [row[0] for row in PATCHES
                                                         if row[3] == relative])
                    for relative in sorted({row[3] for row in PATCHES})}
    changed = []
    for relative, digest in sorted(copy["copied_files_sha256"].items()):
        after = sha((ACTOR / relative).read_bytes())
        if after != digest:
            changed.append(relative)
        if relative in expectations and (ACTOR / relative).read_bytes() != expectations[relative]:
            raise ValueError(f"Merged {relative} does not equal its composed expectation")
    if sorted(changed) != sorted(expectations):
        raise ValueError(f"Unexpected change set: {changed}")
    for relative, source_actor in SINGLE_SOURCE_EXPECTATIONS.items():
        if (ACTOR / relative).read_bytes() != (source_actor / relative).read_bytes():
            raise ValueError(f"Merged {relative} is not byte-identical to the "
                             f"{source_actor.name} source actor")
    record["changed_files"] = sorted(changed)
    record["composed_equals_source_actors"] = sorted(SINGLE_SOURCE_EXPECTATIONS)

    diffs = {}
    for relative in sorted(changed):
        delta = "".join(difflib.unified_diff(
            (BASE / relative).read_text().splitlines(keepends=True),
            (ACTOR / relative).read_text().splitlines(keepends=True),
            fromfile="a/" + relative, tofile="b/" + relative,
        ))
        name = f"merged-{relative.replace('/', '-')}.patch"
        with (WORK / name).open("x") as stream:
            stream.write(delta)
        diffs[relative] = {"diff": str(WORK / name), "diff_sha256": sha(delta.encode()),
                           "merged_sha256": sha((ACTOR / relative).read_bytes())}
    record["net_diffs"] = diffs

    with (WORK / "patch-application.json").open("x") as stream:
        json.dump(record, stream, indent=2)
        stream.write("\n")
    print("Convergence: scene_harness.py vd+bc == bc+vd (both orders)")
    for label in SINGLE_SOURCE_EXPECTATIONS.values():
        print(f"Source equality: {label.name} bytes reproduced")
    print(f"Applied {len(PATCHES)} patches; changed files: {', '.join(record['changed_files'])}")


if __name__ == "__main__":
    main()
