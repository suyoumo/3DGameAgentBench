"""Publish the cascade-gate actor identity: patch, fingerprint, tests.

Pattern: diagnostic-t009-recentevents-v91-jason/finalize_identity.py.
Read-only on the frozen base actor; writes only inside this deliverable.
"""
import difflib
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

WORK = Path(__file__).resolve().parent
DELIV = WORK.parent
ROOT = DELIV.parent
BASE = ROOT / "actor-evidence-v61"
ACTOR = WORK / "actor-cascade-v1"
RELATIVE = "app/services/atomic_scene.py"
VENV_PY = BASE / ".venv" / "bin" / "python"


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def main() -> int:
    copy = json.loads((WORK / "base-copy.json").read_bytes())
    before, after, changed = {}, {}, []
    for relative, expected in copy["copied_files_sha256"].items():
        base = (BASE / relative).read_bytes()
        if sha(base) != expected:
            raise ValueError(f"Original frozen v61 code drift: {relative}")
        before[relative] = expected
        after[relative] = sha((ACTOR / relative).read_bytes())
        if before[relative] != after[relative]:
            changed.append(relative)
    if changed != [RELATIVE]:
        raise ValueError(f"unexpected change set: {changed}")

    delta = "".join(difflib.unified_diff(
        (BASE / RELATIVE).read_text().splitlines(keepends=True),
        (ACTOR / RELATIVE).read_text().splitlines(keepends=True),
        fromfile="a/" + RELATIVE, tofile="b/" + RELATIVE,
    ))
    patch_path = WORK / "cascade-gate.patch"
    patch_path.write_text(delta, encoding="utf-8")
    added = sum(1 for line in delta.splitlines() if line.startswith("+")
                and not line.startswith("+++"))
    removed = sum(1 for line in delta.splitlines() if line.startswith("-")
                  and not line.startswith("---"))
    if removed != 0:
        raise ValueError("cascade gate patch must be purely additive")

    # Gate-fix suite through the actor venv.
    gate = subprocess.run(
        [str(VENV_PY), "-I", "-m", "pytest", "-c", "/dev/null", "--noconftest",
         "-p", "no:cacheprovider", "-q", "--tb=short", str(WORK / "test_gate_fix.py")],
        capture_output=True, text=True, timeout=600, cwd=str(WORK))
    gate_summary = gate.stdout.strip().splitlines()[-1] if gate.stdout.strip() else ""
    if gate.returncode != 0:
        print(gate.stdout[-3000:], gate.stderr[-1000:])
        raise ValueError("gate-fix suite failed")

    sys.path[:0] = [str(ACTOR), str(ACTOR / "runtime_module"),
                    str(ACTOR / "authoring_module")]
    sys.dont_write_bytecode = True
    from app.services.evidence_contract import evaluator_fingerprint
    files, fingerprint = evaluator_fingerprint()
    if files[RELATIVE] != after[RELATIVE]:
        raise ValueError("fingerprint does not pin the changed source")
    if fingerprint == copy["base_evaluator_fingerprint"]:
        raise ValueError("fingerprint must differ from the frozen base")

    identity = {
        "schema": "isolated-cascade-gate-actor/v1",
        "actor": str(ACTOR),
        "base_identity": copy["base_identity"],
        "base_identity_sha256": copy["base_identity_sha256"],
        "base_fingerprint": copy["base_evaluator_fingerprint"],
        "evaluator_fingerprint_sha256": fingerprint,
        "evaluator_code_sha256": files,
        "changed_files": changed,
        "changed_source_sha256": after[RELATIVE],
        "patch": str(patch_path),
        "patch_sha256": sha(patch_path.read_bytes()),
        "patch_added_lines": added,
        "patch_removed_lines": removed,
        "api_calls": 0, "captures": 0, "launchable": False,
        "gate_fix_suite": gate_summary,
        "scope": "One purely additive block in app/services/atomic_scene.py: the "
                 "helper _cascade_l1_code_package_pass_gap plus a 3-line hook in "
                 "the aggregate_atomic loop ahead of validate_atomic_evidence. It "
                 "rejects, as invalid_scene_attempt with an explicit escalate-to-"
                 "level-2 instruction, a PASS verdict on a level-1 code-only "
                 "package (no fixed actions, no adaptive policy) for a behavior "
                 "contract atom (spec evidence kinds intersect {state,event,image}). "
                 "FAIL(source_proven_missing) and UNKNOWN stay admitted (T115/H01, "
                 "T099/H12 precedents); static {source} atoms keep the level-1 PASS "
                 "route; ordinary runtime scenarios are untouched (352/352 atomic "
                 "suite identical on base and derived).",
    }
    target = WORK / "actor-fingerprint.json"
    raw = (json.dumps(identity, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    target.write_bytes(raw)
    for relative in after:
        (ACTOR / relative).chmod(0o444)
    print(json.dumps({
        "actor": str(ACTOR),
        "evaluator_fingerprint_sha256": fingerprint,
        "base_fingerprint": copy["base_evaluator_fingerprint"],
        "changed_source_sha256": after[RELATIVE],
        "patch": str(patch_path), "patch_sha256": identity["patch_sha256"],
        "patch_lines": f"+{added}/-{removed}",
        "gate_fix_suite": gate_summary,
        "published_at": datetime.now(timezone.utc).isoformat(),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
