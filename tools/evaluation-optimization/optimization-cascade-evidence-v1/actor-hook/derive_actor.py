"""Derive the cascade-gate actor from the frozen actor-evidence-v61.

Pattern: diagnostic-t009-recentevents-v91-jason/derive_actor.py (v81
allowlist discipline). Zero API, zero credentials, no execution of the
actor; the frozen actor-evidence-v61 is read-only (pinned-source drift
is fatal) and the derived tree lands inside this deliverable directory.

Derived actor differs from actor-evidence-v61 in exactly one production
file: app/services/atomic_scene.py (P3-5 cascade host gate -- a purely
additive block: one helper function plus a 3-line hook in the
aggregate_atomic loop, before validate_atomic_evidence). No existing
line is modified, so the frozen test suites run byte-identically
(verified in finalize_identity.py by full-suite replay).
"""
import hashlib
import json
from pathlib import Path

WORK = Path(__file__).resolve().parent
DELIV = WORK.parent
ROOT = DELIV.parent
BASE = ROOT / "actor-evidence-v61"
ACTOR = WORK / "actor-cascade-v1"
IDENTITY = BASE / "frozen-actor-v61.json"
RELATIVE = "app/services/atomic_scene.py"

# The independently reviewed v81 code-only allowlist (recentEvents v91
# precedent, unchanged).
ALLOWED_ROOTS = ("app", "scripts", "tests")
ALLOWED_PREFIXES = ("runtime_module/", "authoring_module/arena_authoring/vendor/three/build/")
EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".venv", "data", "results",
                 "sandbox", "docs", "games", "benchmarks", "annotator",
                 "probe_longhorizon", ".planning", ".agents", ".github", ".benchmarks"}


def _on_allowlist(relative: str) -> bool:
    """Allowlist test that excludes caches at ANY path depth (the v91 chain
    inherited a pristine tree; this derivation must be robust to the
    __pycache__ dirs created by read-only test runs against the base)."""
    parts = Path(relative).parts
    if any(part in EXCLUDED_DIRS for part in parts):
        return False
    head = parts[0]
    return (head in ALLOWED_ROOTS or relative == "AGENTS.md"
            or relative.startswith(ALLOWED_PREFIXES))

GATE_FUNCTION = '''

def _cascade_l1_code_package_pass_gap(scenario, atom, check):
    """P3-5 cascade host gate (v1.1, 2026-11-16, review C1 fix): a level-1
    code-only package (no fixed actions and no adaptive policy -- the
    sourceproof shape of T115/H01 v51 and T099/H12 v65) may only FAIL via
    source_proven_missing or report UNKNOWN on a behavior contract atom.
    Behavior kinds are EVERY runtime modality of the frozen contract
    universe (scripts/evidence_routing.py): state/event/image/hud/console
    plus the unsupported video/audio. A code package PASS is structurally
    invalid -- code presence is not runtime proof (T011/H05 v79) -- and
    the parent must escalate to the level-2 live-forensics package."""
    if check.get("status") != "PASS":
        return None
    kinds = {entry.get("kind") for entry in (atom.get("contract") or {}).get("evidence", [])}
    if not (kinds & {"state", "event", "image", "hud", "console", "video", "audio"}):
        return None
    actions = getattr(scenario, "actions", None)
    adaptive = getattr(scenario, "adaptive_policy", None)
    if actions or adaptive is not None:
        return None
    return ("invalid_scene_attempt: level-1 code-only package cannot PASS a behavior "
            f"contract atom (spec evidence kinds {sorted(k for k in kinds if k)}); code "
            "presence is not runtime proof (T011/H05 v79 precedent) -- escalate this "
            "parent to the level-2 live-forensics package")
'''

FUNC_ANCHOR = '''        if gap:
            raise InvalidAttempt(f"unsupported {check['status']}: {gap}")


def aggregate_atomic('''

HOOK_ANCHOR = '''            failure_basis = raw_check.get("failure_basis")
            validate_atomic_evidence(atom, raw_check, resolved, binding=bindings[key],
                                     runtime=records[scenario.id], work=work)'''

HOOK_REPLACEMENT = '''            failure_basis = raw_check.get("failure_basis")
            cascade_gap = _cascade_l1_code_package_pass_gap(scenario, atom, raw_check)
            if cascade_gap:
                raise InvalidAttempt(f"{scenario.id}/{key[0]}/{key[1]}: {cascade_gap}")
            validate_atomic_evidence(atom, raw_check, resolved, binding=bindings[key],
                                     runtime=records[scenario.id], work=work)'''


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
    if not rows.get(RELATIVE):
        raise ValueError("Planned gate-fix file is not on the allowlist")
    return rows


def apply_cascade_gate(source: str) -> str:
    """Insert the additive cascade gate (function + hook) at exact anchors."""
    if source.count(FUNC_ANCHOR) != 1:
        raise ValueError(f"function anchor not unique: {source.count(FUNC_ANCHOR)}")
    if source.count(HOOK_ANCHOR) != 1:
        raise ValueError(f"hook anchor not unique: {source.count(HOOK_ANCHOR)}")
    gate_block = GATE_FUNCTION.rstrip("\n")
    patched = source.replace(
        FUNC_ANCHOR,
        FUNC_ANCHOR.replace("\n\ndef aggregate_atomic(", "\n")
        + gate_block + "\n\n\ndef aggregate_atomic(")
    patched = patched.replace(HOOK_ANCHOR, HOOK_REPLACEMENT)
    # Purely additive proof: every original line survives verbatim.
    original_lines = source.splitlines()
    patched_lines = patched.splitlines()
    walker = iter(patched_lines)
    for line in original_lines:
        for candidate in walker:
            if candidate == line:
                break
        else:
            raise ValueError(f"additivity violated: original line lost: {line!r}")
    return patched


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
        if relative == RELATIVE:
            patched = apply_cascade_gate(data.decode("utf-8")).encode("utf-8")
            with target.open("xb") as stream:
                stream.write(patched)
        else:
            with target.open("xb") as stream:
                stream.write(data)
            target.chmod(0o444)
        # Record the ORIGINAL base sha for every file (the recentEvents v91
        # base-copy semantics): finalize_identity detects the change by
        # comparing the derived tree against these original pins.
        copied[relative] = digest
    import py_compile
    py_compile.compile(str(ACTOR / RELATIVE), doraise=True,
                       cfile=str(WORK / "_atomic_scene_gate.pyc"))
    with (WORK / "base-copy.json").open("x") as stream:
        json.dump({
            "base_identity": str(IDENTITY),
            "base_identity_sha256": hashlib.sha256(raw).hexdigest(),
            "base_evaluator_fingerprint": identity["evaluator_fingerprint_sha256"],
            "actor": str(ACTOR), "copied_files_sha256": copied,
            "frozen_evaluator_pins_verified": len(frozen),
            "changed_files": [RELATIVE],
            "interpreter_note": "Derived actor is import-tested under the frozen base "
                                "actor's own .venv python (used read-only).",
        }, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({
        "actor": str(ACTOR), "copied_files": len(copied),
        "changed": [RELATIVE],
        "gate_only_additive": True,
        "base_fingerprint": identity["evaluator_fingerprint_sha256"],
    }, indent=2))


if __name__ == "__main__":
    main()
